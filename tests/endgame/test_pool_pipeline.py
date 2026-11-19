"""The pool build pipeline (SPEC §12.7, DESIGN §4.4) against fakes: no engines, no network."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import chess
import pytest
import zstandard

from chess_trainer import chesscore
from chess_trainer.endgames.pool import Pool, Target, read_pool
from chess_trainer.setfile import encode_position
from endgame_pool import common, pgn
from endgame_pool.candidates import (
    Candidate,
    CandidatesError,
    read_candidates,
    write_candidates,
)
from endgame_pool.common import PROFILES, Profile, sampling_key
from endgame_pool.engine_phase import Bands, MinedEntry, _chunk, run_engines
from endgame_pool.inputs import InputError, MonthInput, load_inputs, open_compressed
from endgame_pool.label import label_of
from endgame_pool.maia_client import WDL
from endgame_pool.mine import mine_month, read_done, read_shard
from endgame_pool.offsets import Offsets, OffsetsError, parse_offsets
from endgame_pool.pgn import Entry, entry_points, header_ok, parse_movetext, split_games
from endgame_pool.rate import (
    BISECT_TO,
    CachedEvaluator,
    Drop,
    rate,
    region_bounds,
    screen,
)
from endgame_pool.selection import build_payload, report, select

DATA = Path(__file__).resolve().parent.parent / "data" / "endgame_pool"
GAMES = DATA / "games.pgn"
MONTH_NAME = "lichess_db_standard_rated_2026-10.pgn.zst"


# --- PGN and entry points -----------------------------------------------------------------------


def fixture_games() -> list[tuple[dict[str, str], str]]:
    return list(split_games(GAMES.read_text(encoding="utf-8").splitlines(keepends=True)))


def test_split_games_skips_a_cut_last_game() -> None:
    text = GAMES.read_text(encoding="utf-8")
    assert len(fixture_games()) == 5
    cut = text[: text.rindex(" 1-0") if text.rstrip().endswith("1-0") else len(text) - 10]
    assert len(list(split_games(cut.splitlines(keepends=True)))) == 4


def test_header_filters() -> None:
    games = fixture_games()
    stats: Counter[str] = Counter()
    kept = [header_ok(headers, stats) for headers, _ in games]
    assert kept == [True, True, True, False, True]
    assert stats["drop_bullet"] == 1
    base = dict(games[0][0])
    for change, reason in [
        ({"Event": "Casual Blitz game"}, "unrated"),
        ({"TimeControl": "-"}, "correspondence"),
        ({"TimeControl": "60+2"}, "bullet"),  # 60 + 80 < 180
        ({"WhiteElo": "599"}, "elo"),
        ({"BlackElo": "2801"}, "elo"),
        ({"Result": "*"}, "result"),
        ({"Termination": "Abandoned"}, "termination"),
        ({"Site": "https://example.org/x"}, "site"),
    ]:
        stats = Counter()
        assert not header_ok({**base, **change}, stats)
        assert stats[f"drop_{reason}"] == 1
    assert header_ok({**base, "TimeControl": "120+2"}, Counter())  # 120 + 80 ≥ 180
    assert header_ok({**base, "Site": "https://lichess.org/Q8ku5wgM"}, Counter())


def test_parse_movetext_reads_clocks_and_skips_annotations() -> None:
    sans, clocks = parse_movetext(
        "1. e4 { [%eval 0.2] [%clk 0:05:00] } 1... e5?! { [%clk 1:00:09] } 2. Nf3 $1 1-0"
    )
    assert sans == ["e4", "e5", "Nf3"]
    assert clocks == [300, 3609, None]


def test_entry_points_of_the_fixture() -> None:
    stats: Counter[str] = Counter()
    found = []
    for headers, movetext in fixture_games():
        if header_ok(headers, stats):
            entries = entry_points(headers, movetext, stats)
            assert len(entries) <= 2
            assert [e.pick for e in entries] == sorted(e.pick for e in entries)
            found += entries
    assert len(found) == 5
    assert stats["drop_castling"] == 1 and stats["drop_per_game_cap"] > 0
    for e in found:
        board = chess.Board(e.fen)
        assert board.halfmove_clock == 0 and board.fullmove_number == 1
        assert not board.castling_rights and not board.is_check()
        assert (e.ply % 2 == 0) == (board.turn == chess.WHITE)
        assert e.key == hashlib.sha256(f"{e.game_id}:{e.ply}".encode("ascii")).digest()


def test_entries_are_the_two_smallest_pick_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    headers, movetext = fixture_games()[0]
    stats: Counter[str] = Counter()
    kept = entry_points(headers, movetext, stats)
    total = stats["entries_quiet"] - stats["drop_clock"] - stats["drop_castling"]
    assert stats["drop_per_game_cap"] == total - 2
    assert len(kept) == 2
    monkeypatch.setattr(pgn, "MAX_ENTRIES_PER_GAME", 99)
    every = entry_points(headers, movetext, Counter())
    assert len(every) == total

    def pick(e: Entry) -> bytes:
        return hashlib.sha256(f"pick:{e.game_id}:{e.ply}".encode("ascii")).digest()

    assert kept == sorted(every, key=pick)[:2]
    assert sorted(every, key=pick)[:2] != sorted(every, key=lambda e: e.key)[:2]


# --- inputs and mining --------------------------------------------------------------------------


def compressed_fixture(tmp_path: Path) -> tuple[Path, bytes]:
    data = zstandard.ZstdCompressor(level=3).compress(GAMES.read_bytes())
    folder = tmp_path / "months"
    folder.mkdir()
    (folder / MONTH_NAME).write_bytes(data)
    return folder, data


def write_inputs(path: Path, month: MonthInput) -> None:
    path.write_text(json.dumps({"months": [month.describe()]}), encoding="utf-8")


def test_load_inputs(tmp_path: Path) -> None:
    month = MonthInput(MONTH_NAME, "a" * 64, 100, "b" * 64)
    path = tmp_path / "inputs.json"
    write_inputs(path, month)
    assert load_inputs(path) == (month,)
    assert month.month == "2026-10" and month.read_sha256 == "b" * 64
    for bad in [
        {"months": []},
        {"months": [{"name": "x.pgn.zst", "sha256": "a" * 64}]},
        {"months": [{"name": MONTH_NAME, "sha256": "A" * 64}]},
        {"months": [{"name": MONTH_NAME, "sha256": "a" * 64, "prefix_bytes": 5}]},
        {"months": [{"name": MONTH_NAME, "sha256": "a" * 64, "extra": 1}]},
        {"months": [{"name": MONTH_NAME, "sha256": "a" * 64}] * 2},
    ]:
        path.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(InputError):
            load_inputs(path)


def test_open_compressed_verifies_a_prefix(tmp_path: Path) -> None:
    folder, data = compressed_fixture(tmp_path)
    prefix = hashlib.sha256(data[:100]).hexdigest()
    month = MonthInput(MONTH_NAME, "0" * 64, 100, prefix)
    with open_compressed(month, folder) as reader:
        assert reader.read(1000) == data[:100]
        reader.drain()
        reader.verify()
    wrong = MonthInput(MONTH_NAME, "0" * 64, 101, prefix)
    with open_compressed(wrong, folder) as reader, pytest.raises(InputError, match="SHA-256"):
        reader.drain()
        reader.verify()
    too_long = MonthInput(MONTH_NAME, "0" * 64, len(data) + 1, prefix)
    with pytest.raises(InputError, match="shorter"), open_compressed(too_long, folder):
        pass
    with pytest.raises(InputError, match="not found"), open_compressed(month, tmp_path):
        pass


def test_mine_month_writes_verified_shards(tmp_path: Path) -> None:
    folder, data = compressed_fixture(tmp_path)
    month = MonthInput(MONTH_NAME, hashlib.sha256(data).hexdigest())
    work = tmp_path / "work"
    mined = mine_month(month, work, folder, jobs=1, log=False)
    assert mined.stats["games"] == 5 and mined.stats["entries"] == 5
    rows = [r for shard in range(common.SHARDS) for r in read_shard(work, month, shard)]
    assert len(rows) == 5
    for row in rows:
        key = sampling_key(str(row["game"]), int(str(row["ply"])))
        assert str(row["key"]) == key.hex()
    assert read_done(work, month) is not None
    assert mine_month(month, work, folder, jobs=1, log=False).stats == mined.stats  # skipped
    bad = MonthInput(MONTH_NAME, "0" * 64)
    with pytest.raises(InputError):
        mine_month(bad, tmp_path / "work2", folder, jobs=1, log=False)
    assert read_done(tmp_path / "work2", bad) is None


# --- rating -------------------------------------------------------------------------------------


class FakeMaia:
    """f(R) for a win target = logistic((R - centre) / 120); draw = win + 0.1."""

    def __init__(self, centres: dict[str, float], wiggle: set[str] | None = None) -> None:
        self.centres = centres
        self.wiggle = wiggle or set()
        self.calls = 0

    def wdl(self, fens: Sequence[str], self_elos: Sequence[int]) -> list[WDL]:
        self.calls += 1
        out = []
        for fen, elo in zip(fens, self_elos, strict=True):
            win = 1 / (1 + math.exp(-(elo - self.centres[fen]) / 120))
            if fen in self.wiggle and 1000 <= elo <= 1400:
                win = 0.1
            draw = min(0.1, 1 - win)
            out.append((win, draw, 1 - win - draw))
        return out


FENS = [
    "8/8/8/4k3/8/8/4P3/4K3 w - - 0 1",
    "8/5k2/8/8/8/2K5/2R5/8 w - - 0 1",
    "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1",
    "8/8/4k3/8/2p5/8/3P4/4K3 w - - 0 1",
    "8/8/4k3/8/8/8/3P4/4K3 b - - 0 1",
]


def test_rate_finds_r50() -> None:
    maia = FakeMaia({FENS[0]: 1234.0, FENS[1]: -200.0, FENS[2]: 3500.0, FENS[3]: 700.0})
    maia.wiggle = {FENS[3]}
    ev = CachedEvaluator(maia)
    items = [(FENS[0], Target.WIN), (FENS[1], Target.WIN), (FENS[2], Target.WIN)]
    items += [(FENS[3], Target.WIN), (FENS[0], Target.DRAW)]
    ratings = rate(ev, items)
    assert ratings[0].drop is None and ratings[0].r50 is not None
    assert abs(ratings[0].r50 - 1234) <= BISECT_TO
    assert ratings[1].drop is Drop.BELOW
    assert ratings[2].drop is Drop.NEVER
    assert ratings[3].drop is Drop.CROSSINGS and ratings[3].crossings == 3
    # Draw: f = win + 0.1, so r50 sits where win = 0.4.
    draw_r50 = 1234 + 120 * math.log(0.4 / 0.6)
    assert ratings[4].r50 is not None and abs(ratings[4].r50 - draw_r50) <= BISECT_TO
    assert maia.calls == 1 + 5  # the grid in one batch, then five bisection steps
    calls = maia.calls
    rate(ev, items)
    assert maia.calls == calls + 0  # all cached


def test_screen_regions() -> None:
    maia = FakeMaia({FENS[0]: 800.0, FENS[1]: 1700.0, FENS[2]: 2200.0, FENS[3]: 2900.0})
    elos = (1400, 2000, 2400)
    regions = screen(CachedEvaluator(maia), FENS[:4], elos)
    assert [r[Target.WIN] for r in regions] == [0, 1, 2, 3]
    assert region_bounds(0, elos) == (None, 1400) and region_bounds(3, elos) == (2400, None)


def test_bands_know_which_regions_are_short() -> None:
    elos = (1400, 2000, 2400)
    bands = Bands(cap=1, offsets=Offsets.starting())
    assert all(bands.region_short(Target.WIN, r, elos) for r in range(4))
    bands.counts = [1] * 9 + [0] * 11  # bands below 1500 full (r50 < 1400, +50 win)
    assert not bands.region_short(Target.WIN, 0, elos)
    assert bands.region_short(Target.WIN, 1, elos)
    bands.counts = [1] * 20
    assert not any(bands.region_short(t, r, elos) for t in Target for r in range(4))


def test_screen_elos_follow_the_counts() -> None:
    bands = Bands(cap=1, offsets=Offsets.starting())
    # all short: stored 600 is reached from raw 500 (win +50), the top from raw 2500
    assert bands.screen_elos() == (400, 2600)
    # 600-999 and 2000-2599 full: short stored 1000-1999 ← raw 900-1949 → grid 800 / 2000
    bands.counts = [1] * 4 + [0] * 10 + [1] * 6
    assert bands.screen_elos() == (800, 2000)
    bands.counts = [1] * 5 + [0] * 9 + [1] * 6  # 1000-1099 full too: raw from 1000
    assert bands.screen_elos() == (1000, 2000)
    bands.counts = [1] * 11 + [0] + [1] * 8  # only 1700-1799: raw 1600-1749
    assert bands.screen_elos() == (1600, 1800)
    elos = bands.screen_elos()
    assert not bands.region_short(Target.WIN, 0, elos)  # r50 < 1600
    assert bands.region_short(Target.WIN, 1, elos)
    assert not bands.region_short(Target.DRAW, 2, elos)  # r50 ≥ 1800


def test_the_screen_skips_positions_headed_for_full_bands() -> None:
    entries = small_entries()[:80]
    easy = {e.fen for e in entries[:40]}
    centres = {e.fen: (300.0 if e.fen in easy else 1700.0) for e in entries}
    labelled: list[str] = []

    class Recording(FakeLabeller):
        def scores(self, fens: Sequence[str]) -> list[int]:
            labelled.extend(fens)
            return [300] * len(fens)  # every position a win

    bands = Bands(cap=99, offsets=Offsets.starting())
    bands.counts = [99] * 20
    bands.counts[11] = 0  # only 1700-1799 short
    tally: Counter[str] = Counter()
    added = _chunk(
        entries, bands, CachedEvaluator(FakeMaia(centres)), Recording(), tally, defaultdict(float)
    )
    assert labelled and not easy & set(labelled)
    assert tally["screened_out"] >= 40 and added


def test_engine_phase_resumes_with_a_lower_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries = small_entries()
    centres = {e.fen: float(_hash(e.fen) % 3200 - 100) for e in entries}
    shards = [(s, entries[s * 60 : (s + 1) * 60]) for s in range((len(entries) + 59) // 60)]
    info = {"model": "5m", "revision": "r", "sha256": "s", "maia3": "0", "torch": "0"}
    folder = tmp_path / "engines"

    def run(labeller: FakeLabeller, factor: float) -> Any:
        monkeypatch.setattr(common, "CANDIDATE_FACTOR", factor)
        profile = Profile("test", tmp_path, tmp_path / "pool.wpend", quota=5)
        return run_engines(
            profile,
            [],
            Offsets.starting(),
            FakeMaia(centres),
            info,
            labeller,
            "Fake 1",
            log=lambda _line: None,
            entries=iter(shards),
            chunk_size=16,
            checkpoint_dir=folder,
        )

    with pytest.raises(RuntimeError):
        run(StoppingLabeller(300), 2)  # cap 10
    before = json.loads((folder / "state.json").read_text(encoding="utf-8"))
    resumed = run(FakeLabeller(), 1.2)  # cap 6
    assert resumed.header["candidate_cap"] == 6
    assert resumed.header["cap_changes"] == [[before["next_shard"], 10, 6]]
    per_band = resumed.header["per_band"]
    assert all(n >= c for n, c in zip(per_band, before["counts"], strict=True))
    assert any(c > 6 for c in before["counts"])  # bands above the new cap keep their extra
    assert all(n == c for n, c in zip(per_band, before["counts"], strict=True) if c >= 6)
    assert len(resumed.candidates) == sum(per_band)
    with pytest.raises(CandidatesError, match="other settings"):
        run(FakeLabeller(), 2)  # a higher cap again: refused


# --- offsets ------------------------------------------------------------------------------------


def test_offsets() -> None:
    offsets = Offsets.starting().with_band(Target.WIN, 1200, 38)
    assert offsets.stored(Target.WIN, 1250) == 1288
    assert offsets.stored(Target.WIN, 1300) == 1350
    assert offsets.stored(Target.DRAW, 1250) == 1350
    assert parse_offsets(offsets.to_json()) == offsets
    assert offsets.metadata() == (
        '{"band_width":100,"draw":{"bands":{},"default":100},"format":1,'
        '"win":{"bands":{"1200":38},"default":50}}'
    )
    for bad in [
        {**offsets.to_json(), "format": 2},
        {**offsets.to_json(), "extra": 1},
        {**offsets.to_json(), "win": {"default": 50, "bands": {"1250": 1}}},
        {**offsets.to_json(), "win": {"default": 50.5, "bands": {}}},
        [],
    ]:
        with pytest.raises(OffsetsError):
            parse_offsets(bad)


def test_committed_offsets_parse() -> None:
    for profile in PROFILES.values():
        parse_offsets(json.loads(profile.offsets_file.read_text(encoding="utf-8")))


# --- the intermediate and selection -------------------------------------------------------------


def candidate(
    fen: str, r50: int, score: int = 300, game: str = "aaaaaaaa", **kw: object
) -> Candidate:
    board = chesscore.Board(fen)
    ply = int(str(kw.get("ply", 0 if board.turn else 1)))
    fields: dict[str, object] = {
        "key": sampling_key(game, ply).hex(),
        "game": game,
        "ply": ply,
        "month": "2026-10",
        "position": encode_position(board).hex(),
        "score": score,
        "r50": r50,
        "crossings": 1,
    }
    fields.update(kw)
    return Candidate(**fields)  # type: ignore[arg-type]


HEADER = {
    "created": "2026-11-06",
    "stockfish": "Stockfish 17.1",
    "maia": {"model": "5m", "revision": common.MAIA_REVISION, "sha256": common.MAIA_SHA256},
    "opponent_elo": 2400,
    "inputs": [{"name": MONTH_NAME, "sha256": "0" * 64}],
}


def test_candidates_round_trip_and_rejection(tmp_path: Path) -> None:
    rows = [candidate(FENS[0], 900, game="bbbbbbbb"), candidate(FENS[1], 1500)]
    path = tmp_path / "c.jsonl.zst"
    write_candidates(path, HEADER, rows)
    header, back = read_candidates(path)
    assert header["format"] == 1 and header["stockfish"] == "Stockfish 17.1"
    assert sorted(back, key=lambda c: c.key) == back and set(back) == set(rows)
    data = path.read_bytes()
    write_candidates(path, HEADER, list(reversed(rows)))
    assert path.read_bytes() == data  # deterministic
    bad_rows: list[object] = [
        {**rows[0].to_json(), "r50": "900"},
        {**rows[0].to_json(), "game": "bad"},
        {**rows[0].to_json(), "position": "00"},
        {**rows[0].to_json(), "extra": 1},
    ]
    for bad in bad_rows:
        common.write_jsonl_zst(path, [{"format": 1}, bad])
        with pytest.raises(CandidatesError):
            read_candidates(path)
    common.write_jsonl_zst(path, [{"format": 2}])
    with pytest.raises(CandidatesError):
        read_candidates(path)


def test_select_applies_drops_duplicates_and_quotas() -> None:
    offsets = Offsets.starting()
    rows = [
        candidate(FENS[0], 900, game="aaaaaaaa"),  # win → 950, band 3
        candidate(FENS[0], 900, game="aaaaaaab", month="2026-09"),  # same id, earlier month
        candidate(FENS[1], 940, game="aaaaaaac"),  # band 3 too: the quota of 1 picks by key
        candidate(FENS[2], 2700, game="aaaaaaad"),  # r50 ≥ 2600
        candidate(FENS[3], 500, game="aaaaaaae"),  # 550 < 600
        candidate(FENS[3], 2560, game="aaaaaaaf"),  # 2610 ≥ 2600
        candidate(FENS[4], 1000, score=120, game="aaaaaaag"),  # grey score
        candidate(FENS[4], 1000, score=0, game="aaaaaaah", crossings=2),
        candidate(FENS[4], 1000, score=-30, game="aaaaaaai"),  # draw → 1100
    ]
    selection = select(rows, offsets, quota=1)
    drops = selection.drops
    assert drops == Counter(
        duplicate=1, r50_top=1, stored_below=1, stored_top=1, label=1, crossings=1, quota=1
    )
    kept = {(p.game_id, p.rating, p.task.target) for p in selection.positions}
    band3 = sorted(
        [r for r in rows[:3] if r.month == "2026-09" or r.game == "aaaaaaac"], key=lambda r: r.key
    )[0]
    assert (band3.game, 950 if band3.r50 == 900 else 990, Target.WIN) in kept
    assert ("aaaaaaai", 1100, Target.DRAW) in kept
    assert len(selection.positions) == 2
    payload, _ = build_payload(HEADER, rows, offsets, 1)
    pool = Pool(payload)
    assert pool.metadata["license"] == "CC0-1.0"
    assert pool.metadata["offsets"] == offsets.metadata()
    assert json.loads(pool.metadata["inputs"]) == HEADER["inputs"]
    assert "| 900-999 |" in report(selection, {"stats": {"entries": 3}}, {"select": 0.1})


# --- the engine phase with fakes ----------------------------------------------------------------


class FakeLabeller:
    def __init__(self) -> None:
        self.seen = 0

    def scores(self, fens: Sequence[str]) -> list[int]:
        self.seen += len(fens)
        return [_hash(fen) % 700 - 200 for fen in fens]


def _hash(text: str) -> int:
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "little")


def small_entries() -> list[MinedEntry]:
    _header, rows = read_candidates(PROFILES["small"].candidates_file)
    return [MinedEntry(r.key, r.game, r.ply, r.month, r.board().fen()) for r in rows]


def test_engine_phase_is_deterministic_and_caps_bands(tmp_path: Path) -> None:
    entries = small_entries()
    centres = {e.fen: float(_hash(e.fen) % 3200 - 100) for e in entries}
    profile = Profile("test", tmp_path, tmp_path / "pool.wpend", quota=3)
    info = {"model": "5m", "revision": "r", "sha256": "s", "maia3": "0", "torch": "0"}

    def run() -> tuple[list[Candidate], dict[str, Any], int]:
        labeller = FakeLabeller()
        result = run_engines(
            profile,
            [],
            Offsets.starting(),
            FakeMaia(centres),
            info,
            labeller,
            "Fake 1",
            log=lambda _line: None,
            entries=iter([(0, entries)]),
            chunk_size=64,
        )
        return result.candidates, result.header, labeller.seen

    candidates, header, seen = run()
    assert run()[0] == candidates
    per_band = Counter(
        (Offsets.starting().stored(label_of(c.score) or Target.WIN, c.r50) - 600) // 100
        for c in candidates
    )
    assert max(per_band.values()) <= 6 and len(per_band) == 20
    stats = header["stats"]
    assert stats["candidates"] == len(candidates) == sum(header["per_band"])
    assert stats["screened_out"] > 0 and seen < len(entries)
    assert stats["complete"] == 1


class StoppingLabeller(FakeLabeller):
    """Fails after `limit` labels: an interrupted run."""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit

    def scores(self, fens: Sequence[str]) -> list[int]:
        if self.seen + len(fens) > self.limit:
            raise RuntimeError("stopped")
        return super().scores(fens)


def test_engine_phase_resumes_from_its_checkpoint(tmp_path: Path) -> None:
    entries = small_entries()
    centres = {e.fen: float(_hash(e.fen) % 3200 - 100) for e in entries}
    shards = [(s, entries[s * 60 : (s + 1) * 60]) for s in range((len(entries) + 59) // 60)]
    profile = Profile("test", tmp_path, tmp_path / "pool.wpend", quota=3)
    info = {"model": "5m", "revision": "r", "sha256": "s", "maia3": "0", "torch": "0"}
    folder = tmp_path / "engines"

    def run(labeller: FakeLabeller, checkpoint: Path | None, name: str = "Fake 1") -> Any:
        return run_engines(
            profile,
            [],
            Offsets.starting(),
            FakeMaia(centres),
            info,
            labeller,
            name,
            log=lambda _line: None,
            entries=iter(shards),
            chunk_size=16,
            checkpoint_dir=checkpoint,
        )

    whole = run(FakeLabeller(), None)
    with pytest.raises(RuntimeError):
        run(StoppingLabeller(150), folder)
    saved = json.loads((folder / "state.json").read_text(encoding="utf-8"))
    assert 0 < saved["next_shard"] < len(shards)
    resumed = run(FakeLabeller(), folder)
    assert resumed.candidates == whole.candidates
    assert resumed.header["per_band"] == whole.header["per_band"]
    assert resumed.header["stats"] == whole.header["stats"]
    with pytest.raises(CandidatesError, match="other settings"):
        run(FakeLabeller(), folder, name="Fake 2")


# --- the committed small pool -------------------------------------------------------------------


def test_the_small_pool() -> None:
    profile = PROFILES["small"]
    pool = read_pool(profile.pool_file)
    pool.validate()
    assert pool.bands.count == 20 and pool.bands.floor == 600 and pool.bands.width == 100
    assert all(1 <= size <= profile.quota for size in pool.bands.sizes)
    assert 300 <= len(pool) <= 20 * profile.quota
    for key in ("license", "source", "created", "maia.model", "maia.revision", "maia.sha256"):
        assert pool.metadata[key]
    assert pool.metadata["maia.sha256"] == common.MAIA_SHA256
    assert pool.metadata["opponent_elo"] == "2400"
    targets: Counter[Target] = Counter()
    for i in range(len(pool)):
        position = pool.position(i)
        assert position.task.user_color == position.board.turn
        assert not position.board.castling_rights
        targets[position.task.target] += 1
    assert targets[Target.WIN] > 0 and targets[Target.DRAW] > 0


# --- the offsets fit's input --------------------------------------------------------------------


def test_fit_reads_and_freezes_the_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fit_endgame_offsets import checkpoint_candidates

    monkeypatch.setattr(common, "WORK_ROOT", tmp_path)
    profile = Profile("test", tmp_path, tmp_path / "pool.wpend", quota=5)
    _header, rows = read_candidates(PROFILES["small"].candidates_file)
    folder = profile.work_dir / "engines"
    folder.mkdir(parents=True)
    common.write_jsonl_zst(folder / "shard-00.jsonl.zst", [c.to_json() for c in rows[10:20]])
    common.write_jsonl_zst(folder / "shard-01.jsonl.zst", [c.to_json() for c in rows[:10]])
    common.write_jsonl_zst(folder / "shard-02.jsonl.zst", [c.to_json() for c in rows[20:30]])
    (folder / "state.json").write_text(json.dumps({"next_shard": 2}), encoding="utf-8")
    snapshot, got = checkpoint_candidates(profile)
    assert got == sorted(rows[:20], key=lambda c: c.key)  # shard 02 is not finished
    (folder / "state.json").write_text(json.dumps({"next_shard": 3}), encoding="utf-8")
    assert checkpoint_candidates(profile) == (snapshot, got)  # frozen


def test_fit_rules_flat_cells_and_the_cap() -> None:
    from fit_endgame_offsets import judge_cell

    # the WP 3b cell win/500: 0.56/0.65/0.65 at 400 attempts per shift extrapolates to -400
    flat = judge_cell([-100, 50, 200], [0.56, 0.65, 0.65], 400)
    assert flat.raw == -400 and flat.extrapolated and flat.flat and flat.offset is None
    assert "flat" in flat.rule()
    falling = judge_cell([-100, 50, 200], [0.6, 0.5, 0.4], 400)
    assert falling.flat and falling.offset is None
    steep = judge_cell([-100, 50, 200], [0.35, 0.5, 0.65], 400)
    assert not steep.flat and steep.offset == 50 and steep.rule() == ""
    high = judge_cell([150, 300, 450], [0.1, 0.25, 0.45], 400)  # extrapolated past +450
    assert not high.flat and high.capped and high.raw > 450 and high.offset == 200
    low = judge_cell([-400, -250, -100], [0.52, 0.7, 0.9], 400)
    assert low.capped and low.offset == -200 and "capped" in low.rule()
    # the same rise is flat with few attempts, not with many
    assert judge_cell([0, 150, 300], [0.45, 0.5, 0.55], 40).flat
    assert not judge_cell([0, 150, 300], [0.45, 0.5, 0.55], 4000).flat


def test_offsets_without_band() -> None:
    offsets = Offsets.starting().with_band(Target.WIN, 500, -400)
    assert offsets.offset(Target.WIN, 550) == -400
    assert offsets.without_band(Target.WIN, 500).offset(Target.WIN, 550) == 50


def test_fit_smooths_the_offsets() -> None:
    from fit_endgame_offsets import smooth_offsets

    offsets = Offsets.starting().with_band(Target.WIN, 700, 200).with_band(Target.DRAW, 500, -200)
    smoothed = smooth_offsets(offsets, range(500, 1000, 100), radius=2)
    # win: 50 50 200 50 50 → the window means 100, 87.5→88, 80, 87.5→88, 100
    assert [smoothed.offset(Target.WIN, b) for b in range(500, 1000, 100)] == [
        100,
        88,
        80,
        88,
        100,
    ]
    # draw: -200 100 100 100 100 → -0, 25, 40, 100, 100
    assert [smoothed.offset(Target.DRAW, b) for b in range(500, 1000, 100)] == [0, 25, 40, 100, 100]
    # every band is written explicitly; bands outside the range keep the default
    assert len(smoothed.bands) == 10 and smoothed.offset(Target.WIN, 1500) == 50

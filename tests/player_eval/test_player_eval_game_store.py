import dataclasses
import json
import logging
import random
import zlib
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import Instant
from chess_trainer.player_eval.cache.game_store import (
    Coverage,
    GameFileError,
    GameStore,
    Month,
    MonthFile,
    MonthValidators,
    count_month,
    decode_month,
    dumps,
    encode_month,
    loads,
)
from chess_trainer.player_eval.models import (
    Account,
    Game,
    LastGames,
    Opening,
    Outcome,
    Platform,
    ReportCriteria,
    Side,
    Termination,
    TimeClass,
    Window,
    WindowKind,
)
from chess_trainer.setfile import decompress
from chess_trainer.settings import AppPaths

ME = Account(Platform.LICHESS, "Me", "me")
DAY_MS = 86_400_000


def ms(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, second, tzinfo=UTC).timestamp()) * 1000


def random_moves(seed: int, plies: int) -> tuple[chesscore.Move, ...]:
    rng = random.Random(seed)
    board = chesscore.Board()
    moves: list[chesscore.Move] = []
    while len(moves) < plies and not board.is_game_over():
        move = rng.choice(sorted(board.legal_moves, key=lambda m: m.uci()))
        board.push(move)
        moves.append(move)
    return tuple(moves)


def make_game(
    game_id: str,
    end_time: int,
    *,
    time_class: TimeClass = TimeClass.BLITZ,
    rated: bool = True,
    plies: int = 40,
    clocks: bool = True,
    white: bool = True,
) -> Game:
    moves = random_moves(zlib.crc32(game_id.encode()), plies)
    me, other = Side("Me", 1500, "win"), Side("Rival", None, "resigned")
    return Game(
        id=game_id,
        platform=Platform.LICHESS,
        white=me if white else other,
        black=other if white else me,
        outcome=Outcome.WIN if white else Outcome.LOSS,
        termination=Termination.RESIGNATION,
        time_class=time_class,
        time_control="180+2",
        rated=rated,
        end_time=end_time,
        opening=Opening("Sicilian Defense: Najdorf", "B90", 10),
        moves=moves,
        clocks=tuple(None if i % 7 == 3 else 18_000 - 37 * i for i in range(len(moves)))
        if clocks
        else (),
    )


# --- file format ---------------------------------------------------------------------------


def test_game_round_trips_losslessly_including_clocks() -> None:
    # a long random game exercises castling, captures, promotions and en passant indices
    long_game = make_game("long", ms(2024, 5, 31, 23, 59, 59), plies=300)
    games = (
        make_game("a", ms(2024, 5, 1)),
        make_game("b", ms(2024, 5, 1), clocks=False, rated=False, white=False),
        long_game,
    )
    month_file = MonthFile(Platform.LICHESS, "me", Month(2024, 5), games)
    decoded = loads(dumps(month_file))
    assert decoded == month_file
    assert decoded.games[2].clocks == long_game.clocks  # centiseconds and missing (None) kept
    assert decoded.games[1].clocks == ()


def test_encoding_is_deterministic_and_sorted() -> None:
    a, b = make_game("a", ms(2024, 5, 2)), make_game("b", ms(2024, 5, 1))
    one = encode_month(MonthFile(Platform.LICHESS, "me", Month(2024, 5), (a, b)))
    two = encode_month(MonthFile(Platform.LICHESS, "me", Month(2024, 5), (b, a)))
    assert one == two
    assert [g.id for g in decode_month(one).games] == ["b", "a"]
    assert one[:4] == b"WPGM" and one[4:6] == bytes((1, 0))


def test_count_month_reads_heads_only() -> None:
    games = (
        make_game("a", ms(2024, 5, 1)),
        make_game("b", ms(2024, 5, 2), time_class=TimeClass.RAPID),
        make_game("c", ms(2024, 5, 3), time_class=TimeClass.RAPID),
    )
    payload = encode_month(MonthFile(Platform.LICHESS, "me", Month(2024, 5), games))
    assert count_month(payload) == {TimeClass.BLITZ: 1, TimeClass.RAPID: 2}


@pytest.mark.parametrize(
    "games",
    [
        (make_game("a", ms(2024, 6, 1)),),  # outside the month
        (make_game("a", ms(2024, 5, 1)), make_game("a", ms(2024, 5, 2))),  # duplicate id
        (make_game("a", ms(2024, 5, 1) + 500),),  # not whole seconds
    ],
)
def test_unencodable_month_files_are_refused(games: tuple[Game, ...]) -> None:
    with pytest.raises(GameFileError):
        encode_month(MonthFile(Platform.LICHESS, "me", Month(2024, 5), games))


def test_illegal_move_is_refused() -> None:
    game = make_game("a", ms(2024, 5, 1))
    bad = dataclasses.replace(game, moves=(chesscore.Move.from_uci("e2e5"),), clocks=())
    with pytest.raises(GameFileError, match="illegal"):
        dumps(MonthFile(Platform.LICHESS, "me", Month(2024, 5), (bad,)))


def _payload() -> bytes:
    games = (make_game("a", ms(2024, 5, 1)), make_game("b", ms(2024, 5, 2)))
    return encode_month(MonthFile(Platform.LICHESS, "me", Month(2024, 5), games))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: b"WPST" + p[4:],  # magic
        lambda p: p[:4] + b"\x02" + p[5:],  # major version
        lambda p: p[:6] + b"\x09" + p[7:],  # platform code
        lambda p: p[:-1],  # truncated
        lambda p: p + b"\x00",  # trailing byte
    ],
)
def test_malformed_payloads_are_rejected(mutate: object) -> None:
    with pytest.raises(GameFileError):
        decode_month(mutate(_payload()))  # type: ignore[operator]


def test_unknown_minor_version_and_record_extension_are_accepted() -> None:
    game = make_game("a", ms(2024, 5, 1), plies=4, clocks=False)
    payload = encode_month(MonthFile(Platform.LICHESS, "me", Month(2024, 5), (game,)))
    # header: magic, version, platform, "me", year, month, count; then the length-prefixed record
    header_len = 4 + 2 + 1 + 3 + 2 + 1 + 1
    record = payload[header_len + 1 :]
    assert payload[header_len] == len(record)
    extended = payload[:5] + b"\x07" + payload[6:header_len] + bytes((len(record) + 2,))
    decoded = decode_month(extended + record + b"\xaa\xbb")
    assert decoded.games == (game,) and decoded.version_minor == 7


def test_corrupt_zstd_is_rejected() -> None:
    data = bytearray(dumps(MonthFile(Platform.LICHESS, "me", Month(2024, 5), ())))
    data[-1] ^= 0xFF  # checksum
    with pytest.raises(GameFileError):
        loads(bytes(data))


# --- coverage ------------------------------------------------------------------------------


def test_coverage_ranges_and_age() -> None:
    coverage = Coverage().extended(1_000, 2_000)
    assert coverage.covers(1_000, 2_001) and not coverage.covers(999, 2_000)
    assert not coverage.covers(1_500, 2_002)
    coverage = coverage.extended(2_001, 3_000).extended(500, 1_000)  # touching, overlapping
    assert (coverage.covered_from_ms, coverage.covered_to_ms) == (500, 3_000)
    with pytest.raises(ValueError, match="contiguous"):
        coverage.extended(3_002, 4_000)
    assert coverage.age_ms(3_000 + 90_000) == 90_000
    assert Coverage().age_ms(5) is None
    assert not Coverage().covers(0, 1)


@pytest.fixture
def store(tmp_path: Path) -> GameStore:
    return GameStore.for_paths(AppPaths.under(tmp_path))


NOW = Instant(ms(2024, 6, 15, 12), 0)


def fill(store: GameStore, count: int, *, start: int, step: int, **kwargs: object) -> None:
    """`count` games, one every `step` ms from `start`, fetched up to NOW."""
    games = [make_game(f"g{start}-{i}", start + i * step, **kwargs) for i in range(count)]  # type: ignore[arg-type]
    store.record_fetch(ME, games, from_ms=start, to_ms=NOW.ts_ms)


def criteria(
    selection: LastGames | Window, time_class: TimeClass = TimeClass.BLITZ
) -> ReportCriteria:
    return ReportCriteria(ME, time_class, selection)


def test_last_n_games_satisfaction(store: GameStore) -> None:
    assert not store.satisfies(criteria(LastGames(40)), NOW, 4)  # nothing cached
    fill(store, 30, start=ms(2024, 6, 1), step=3_600_000)
    assert not store.satisfies(criteria(LastGames(40)), NOW, 4)
    fill(store, 15, start=ms(2024, 5, 20), step=3_600_000)  # extends backwards
    assert store.satisfies(criteria(LastGames(40)), NOW, 4)
    assert not store.satisfies(criteria(LastGames(40), TimeClass.RAPID), NOW, 4)
    last = store.last_games(ME, 40, time_class=TimeClass.BLITZ)
    assert len(last) == 40 and last[-1].end_time == ms(2024, 6, 1) + 29 * 3_600_000
    assert [g.end_time for g in last] == sorted(g.end_time for g in last)
    # account start reached: fewer games are all there is
    store.record_fetch(
        ME, [], from_ms=ms(2024, 1, 1), to_ms=ms(2024, 5, 20), account_start_reached=True
    )
    assert store.satisfies(criteria(LastGames(40), TimeClass.RAPID), NOW, 4)


def test_last_month_satisfaction(store: GameStore) -> None:
    last_month = criteria(Window(WindowKind.MONTH))  # 16 May .. 15 Jun
    fill(store, 10, start=ms(2024, 6, 1), step=DAY_MS)
    assert not store.satisfies(last_month, NOW, 4)
    store.record_fetch(ME, [], from_ms=ms(2024, 5, 16, 4), to_ms=ms(2024, 6, 1))
    assert store.satisfies(last_month, NOW, 4)
    # the window starts at 04:00 local (rollover): an hour earlier is not needed …
    assert store.coverage(ME).covered_from_ms == ms(2024, 5, 16, 4)
    # … but at UTC+2 the window starts at 02:00 UTC, which is not covered
    assert not store.satisfies(last_month, Instant(NOW.ts_ms, 7200), 4)
    # a custom window entirely after the newest fetch is not satisfied
    later = Window(WindowKind.CUSTOM, date(2024, 6, 20), date(2024, 6, 21))
    assert not store.satisfies(criteria(later), Instant(ms(2024, 6, 22), 0), 4)


def test_staleness(store: GameStore) -> None:
    assert store.staleness_ms(ME, NOW.ts_ms) is None
    fill(store, 3, start=ms(2024, 6, 1), step=DAY_MS)
    assert store.staleness_ms(ME, NOW.ts_ms + 3_600_000) == 3_600_000


def test_record_fetch_bookkeeping(store: GameStore) -> None:
    may = make_game("x", ms(2024, 5, 31, 23))
    june = [
        make_game("y", ms(2024, 6, 1)),
        make_game("z", ms(2024, 6, 2), time_class=TimeClass.RAPID),
    ]
    validators = {Month(2024, 6): MonthValidators('"etag-1"', "Sat, 01 Jun 2024 00:00:00 GMT")}
    assert (
        store.record_fetch(
            ME, [may, *june], from_ms=ms(2024, 5, 1), to_ms=NOW.ts_ms, month_validators=validators
        )
        == 3
    )
    assert store.record_fetch(ME, june, from_ms=ms(2024, 6, 1), to_ms=NOW.ts_ms) == 0  # replaced
    coverage = store.coverage(ME)
    assert coverage.high_water_ms == ms(2024, 6, 2)
    assert coverage.cached_counts == {TimeClass.BLITZ: 2, TimeClass.RAPID: 1}
    assert coverage.month_validators == {"2024-06": validators[Month(2024, 6)]}
    assert store.months(ME) == [Month(2024, 5), Month(2024, 6)]
    assert [g.id for g in store.games(ME, start_ms=ms(2024, 6, 1))] == ["y", "z"]
    assert [g.id for g in store.games(ME, time_class=TimeClass.BLITZ)] == ["x", "y"]
    assert store.games(ME, end_ms=ms(2024, 6, 1)) == (may,)
    on_disk = json.loads((store.player_dir(ME) / "coverage.json").read_text(encoding="utf-8"))
    assert on_disk["month_etags"]["2024-06"]["etag"] == '"etag-1"'

    with pytest.raises(ValueError, match="outside"):
        store.record_fetch(
            ME, [make_game("w", ms(2024, 4, 1))], from_ms=ms(2024, 5, 1), to_ms=NOW.ts_ms
        )
    with pytest.raises(ValueError, match="contiguous"):
        store.record_fetch(ME, [], from_ms=ms(2023, 1, 1), to_ms=ms(2023, 2, 1))
    stranger = Account(Platform.LICHESS, "Other", "other")
    with pytest.raises(ValueError):
        store.record_fetch(stranger, june, from_ms=ms(2024, 6, 1), to_ms=NOW.ts_ms)

    store.clear(ME)
    assert store.coverage(ME).empty and store.months(ME) == []


def test_validators_are_kept_only_for_months_held_from_their_start(store: GameStore) -> None:
    june = Month(2024, 6)
    etag = {june: MonthValidators('"june"')}
    # a window starting mid-month: "not modified" would vouch for June 1-9, never fetched
    store.record_fetch(ME, [], from_ms=ms(2024, 6, 10), to_ms=NOW.ts_ms, month_validators=etag)
    assert store.coverage(ME).month_validators == {}
    store.record_fetch(ME, [], from_ms=june.start_ms, to_ms=ms(2024, 6, 10), month_validators=etag)
    assert store.coverage(ME).month_validators == {"2024-06": etag[june]}


def test_validators_of_months_not_held_are_never_sent() -> None:
    held = MonthValidators('"june"')
    stale = MonthValidators('"may"')  # written for a month fetched in part (older versions)
    coverage = Coverage(
        covered_from_ms=ms(2024, 5, 28),
        covered_to_ms=NOW.ts_ms,
        month_validators={"2024-05": stale, "2024-06": held},
    )
    assert coverage.usable_validators() == {Month(2024, 6): held}
    whole = dataclasses.replace(coverage, account_start_reached=True)
    assert whole.usable_validators() == {Month(2024, 5): stale, Month(2024, 6): held}
    assert Coverage(month_validators={"2024-06": held}).usable_validators() == {}


def test_last_games_count_only_games_inside_the_coverage(store: GameStore) -> None:
    fill(store, 30, start=ms(2024, 4, 1), step=3_600_000)
    # a reset (another month file was damaged) empties the coverage; April's file stays
    (store.player_dir(ME) / "coverage.json").unlink()
    store.record_fetch(
        ME,
        [make_game(f"n{i}", ms(2024, 6, 10) + i * 3_600_000) for i in range(10)],
        from_ms=ms(2024, 6, 10),
        to_ms=NOW.ts_ms,
    )
    # June 10 back to April is a gap: April's games are not the most recent before June
    assert store.count_last(ME, 40, time_class=TimeClass.BLITZ) == 10
    assert [g.id for g in store.last_games(ME, 40)] == [f"n{i}" for i in range(10)]
    assert not store.satisfies(criteria(LastGames(20)), NOW, 4)
    assert len(store.games(ME)) == 40  # still cached (and listed)


def test_damaged_month_file_is_dropped_and_coverage_reset(
    store: GameStore, caplog: pytest.LogCaptureFixture
) -> None:
    store.record_fetch(
        ME,
        [make_game("x", ms(2024, 5, 3)), make_game("y", ms(2024, 6, 1))],
        from_ms=ms(2024, 5, 1),
        to_ms=NOW.ts_ms,
    )
    (store.player_dir(ME) / "2024-05.wpgames").write_bytes(b"garbage")
    with caplog.at_level(logging.WARNING):
        assert [g.id for g in store.games(ME)] == ["y"]
    assert "damaged" in caplog.text
    coverage = store.coverage(ME)
    assert coverage.empty and coverage.cached_counts == {TimeClass.BLITZ: 1}
    assert store.months(ME) == [Month(2024, 6)]
    # the next fetch starts a fresh coverage
    store.record_fetch(
        ME, [make_game("x", ms(2024, 5, 3))], from_ms=ms(2024, 5, 1), to_ms=NOW.ts_ms
    )
    assert store.coverage(ME).cached_counts == {TimeClass.BLITZ: 2}


def test_counts_match_the_queries_without_replaying_moves(
    store: GameStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(store, 30, start=ms(2024, 5, 20), step=DAY_MS // 2)
    fill(store, 12, start=ms(2024, 6, 1), step=DAY_MS // 3, time_class=TimeClass.RAPID)
    fill(store, 5, start=ms(2024, 6, 10), step=3_600_000, rated=False)
    queries: list[dict[str, Any]] = [
        {},
        {"time_class": TimeClass.BLITZ},
        {"time_class": TimeClass.RAPID, "rated_only": True},
        {"rated_only": True, "start_ms": ms(2024, 5, 31, 12)},
        {"start_ms": ms(2024, 5, 25), "end_ms": ms(2024, 6, 2)},
        {"time_class": TimeClass.BLITZ, "end_ms": ms(2024, 5, 21)},
    ]
    expected = [len(store.games(ME, **q)) for q in queries]
    last = [(n, q, len(store.last_games(ME, n, **q))) for n in (0, 3, 40, 100) for q in queries[:3]]
    fresh = GameStore(store.root)  # nothing decoded yet

    def replay(*args: object) -> None:
        raise AssertionError("a move was replayed")

    monkeypatch.setattr("chess_trainer.player_eval.cache.game_store._read_game", replay)
    assert [fresh.count_games(ME, **q) for q in queries] == expected
    for n, q, count in last:
        assert fresh.count_last(ME, n, **q) == count
    assert fresh.satisfies(criteria(LastGames(20)), NOW, 4)


def test_newest_heads_page_through_the_months_newest_first(
    store: GameStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(store, 6, start=ms(2024, 4, 25), step=DAY_MS)  # April and May
    fill(store, 4, start=ms(2024, 6, 1), step=DAY_MS, time_class=TimeClass.RAPID, rated=False)
    newest_first = sorted(store.games(ME), key=lambda g: g.end_time, reverse=True)
    fresh = GameStore(store.root)

    def replay(*args: object) -> None:
        raise AssertionError("a move was replayed")

    monkeypatch.setattr("chess_trainer.player_eval.cache.game_store._read_game", replay)
    pages = [fresh.newest_heads(ME, offset, 4) for offset in (0, 4, 8, 12)]
    assert [[h.id for h in page] for page in pages] == [
        [g.id for g in newest_first[0:4]],
        [g.id for g in newest_first[4:8]],
        [g.id for g in newest_first[8:10]],
        [],
    ]
    assert fresh.newest_heads(ME, 0, 0) == () and fresh.newest_heads(ME, -1, 3) == ()
    rapid = [g.id for g in newest_first if g.time_class is TimeClass.RAPID]
    assert [h.id for h in fresh.newest_heads(ME, 1, 2, time_class=TimeClass.RAPID)] == rapid[1:3]
    assert fresh.newest_heads(ME, 0, 4, time_class=TimeClass.BULLET) == ()


def test_game_by_its_head(store: GameStore) -> None:
    fill(store, 3, start=ms(2024, 5, 30), step=DAY_MS)
    head = store.newest_heads(ME, 1, 1)[0]
    game = store.game(ME, head.end_time, head.id)
    assert game is not None and (game.id, game.end_time) == (head.id, head.end_time)
    assert len(game.moves) == 40
    assert store.game(ME, head.end_time, "nope") is None
    assert store.game(ME, head.end_time + 1, head.id) is None
    store.clear(ME)
    assert store.game(ME, head.end_time, head.id) is None


def test_count_drops_a_damaged_month_file(store: GameStore) -> None:
    fill(store, 3, start=ms(2024, 5, 3), step=DAY_MS)
    fill(store, 2, start=ms(2024, 6, 1), step=DAY_MS)
    (store.player_dir(ME) / "2024-05.wpgames").write_bytes(b"garbage")
    assert store.count_games(ME) == 2
    assert store.coverage(ME).empty and store.months(ME) == [Month(2024, 6)]


def test_month_file_in_the_wrong_folder_is_dropped(store: GameStore) -> None:
    store.record_fetch(
        ME, [make_game("x", ms(2024, 5, 3))], from_ms=ms(2024, 5, 1), to_ms=NOW.ts_ms
    )
    path = store.player_dir(ME) / "2024-05.wpgames"
    path.rename(path.with_name("2024-04.wpgames"))
    assert store.games(ME) == ()
    assert store.coverage(ME).empty


@pytest.mark.parametrize("content", ["{", "[]", '{"version": 2}', '{"version": 1}'])
def test_invalid_coverage_file_means_empty(store: GameStore, content: str) -> None:
    path = store.player_dir(ME) / "coverage.json"
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")
    assert store.coverage(ME) == Coverage()


def test_month_helpers() -> None:
    assert Month.of(ms(2024, 12, 31, 23, 59, 59)) == Month(2024, 12)
    assert Month(2024, 12).next() == Month(2025, 1)
    assert Month(2024, 2).end_ms - Month(2024, 2).start_ms == 29 * DAY_MS
    assert Month.parse("2024-13") is None and Month.parse("x") is None
    assert str(Month.parse("2024-02")) == "2024-02"


def test_payload_is_decompressible_by_the_set_codec(store: GameStore) -> None:
    store.record_fetch(
        ME, [make_game("x", ms(2024, 5, 3))], from_ms=ms(2024, 5, 1), to_ms=NOW.ts_ms
    )
    payload = decompress((store.player_dir(ME) / "2024-05.wpgames").read_bytes())
    assert payload.startswith(b"WPGM")

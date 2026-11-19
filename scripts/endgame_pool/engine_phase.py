"""Screen, label and rate the mined entry points into candidates (DESIGN §4.4 steps 3-4).

Entries are processed in sampling-key order (shard 00 … ff, sorted within a shard; months merged),
in chunks. Per chunk: the Maia screen (only once some band is full), Stockfish labels of the
positions whose screen region still holds a band short of its candidate cap, the r50 search of
the win/draw-labelled ones whose region (for their label) still does, and then, in key order,
each rated position joins its band's candidates while the band holds fewer than
`CANDIDATE_FACTOR` * quota. Decisions use the counts at the start of the chunk, so a rerun on the
same inputs and engines makes the same decisions. The phase stops when every band is at its cap
or the entries run out.

The full run takes about a day, so it checkpoints after every shard (`Checkpoint`): the shard's
candidates, then the counts, funnel and timings. A rerun with the same inputs, offsets, quota and
engines resumes after the last finished shard and makes the same decisions as an uninterrupted
run. A rerun with a lower candidate cap also resumes (bands already above it count as full and
keep their extra candidates; the header's `cap_changes` records it); a rerun with anything else
refuses until the checkpoint folder is removed.
"""

from __future__ import annotations

import datetime
import json
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chess_trainer import chesscore
from chess_trainer.endgames.pool import Target
from chess_trainer.setfile.position import encode_position
from endgame_pool.candidates import Candidate, CandidatesError, parse_candidate
from endgame_pool.common import (
    BAND_COUNT,
    BAND_FLOOR,
    BAND_WIDTH,
    LABEL_NODES,
    MAX_R50,
    OPPONENT_ELO,
    SHARDS,
    Profile,
    atomic_write,
    canonical_json,
    read_jsonl_zst,
    write_jsonl_zst,
)
from endgame_pool.inputs import MonthInput
from endgame_pool.label import Labeller, label_of
from endgame_pool.maia_client import Evaluator
from endgame_pool.mine import read_shard
from endgame_pool.offsets import BAND_WIDTH as OFFSET_BAND
from endgame_pool.offsets import Offsets
from endgame_pool.rate import GRID_STEP, CachedEvaluator, ScreenElos, rate, region_bounds, screen

CHUNK = 2048
_TOP = BAND_FLOOR + BAND_COUNT * BAND_WIDTH


@dataclass(frozen=True, slots=True)
class MinedEntry:
    key: str
    game: str
    ply: int
    month: str
    fen: str


def entries_in_order(
    work_dir: Path, months: Sequence[MonthInput], start: int = 0
) -> Iterator[tuple[int, list[MinedEntry]]]:
    """(shard, its entries of every month sorted by key), shard by shard from `start`."""
    for shard in range(start, SHARDS):
        rows = [
            MinedEntry(str(r["key"]), str(r["game"]), int(str(r["ply"])), m.month, str(r["fen"]))
            for m in months
            for r in read_shard(work_dir, m, shard)
        ]
        rows.sort(key=lambda e: e.key)
        yield shard, rows


class Bands:
    """Candidate counts per band and the cap; which screen regions still hold a short band."""

    def __init__(self, cap: int, offsets: Offsets) -> None:
        self.cap = cap
        self.offsets = offsets
        self.counts = [0] * BAND_COUNT

    def full(self, band: int) -> bool:
        return self.counts[band] >= self.cap

    def any_full(self) -> bool:
        return any(self.full(b) for b in range(BAND_COUNT))

    def all_full(self) -> bool:
        return all(self.full(b) for b in range(BAND_COUNT))

    def _stored_span(self, target: Target, r50_low: int, r50_high: int) -> range:
        """The bands a position of `target` with raw r50 in [r50_low, r50_high) may land in."""
        offsets = [
            self.offsets.offset(target, r50)
            for r50 in range(r50_low // OFFSET_BAND * OFFSET_BAND, r50_high, OFFSET_BAND)
        ]
        stored_low = max(BAND_FLOOR, r50_low + min(offsets))
        stored_high = min(_TOP, r50_high + max(offsets))
        if stored_low >= stored_high:
            return range(0)
        return range(
            (stored_low - BAND_FLOOR) // BAND_WIDTH,
            (stored_high - 1 - BAND_FLOOR) // BAND_WIDTH + 1,
        )

    def screen_elos(self) -> ScreenElos:
        """The screen Elos for the current counts: the raw-r50 edges of the short region (every
        100-Elo raw band whose stored ratings, for either target, reach a short band), rounded
        outward to the grid. An edge at 0 is left out (nothing rates below it); the top edge
        is kept up to MAX_R50, where r50 is dropped anyway."""
        relevant = [
            lower
            for lower in range(0, MAX_R50, OFFSET_BAND)
            if any(
                not self.full(b)
                for target in Target
                for b in self._stored_span(target, lower, lower + OFFSET_BAND)
            )
        ]
        if not relevant:
            return (MAX_R50 // GRID_STEP * GRID_STEP,)
        low = relevant[0] // GRID_STEP * GRID_STEP
        high = -(-(relevant[-1] + OFFSET_BAND) // GRID_STEP) * GRID_STEP
        return tuple(e for e in (low, high) if e > 0)

    def region_short(self, target: Target, region: int, elos: ScreenElos) -> bool:
        """Some band that a position of `target` in screen `region` (of `elos`) may land in is
        short."""
        low, high = region_bounds(region, elos)
        r50_low = 0 if low is None else low
        r50_high = MAX_R50 if high is None else high
        if r50_low >= r50_high:
            return False
        return any(not self.full(b) for b in self._stored_span(target, r50_low, r50_high))


@dataclass(slots=True)
class _State:
    next_shard: int
    created: str
    counts: list[int]
    tally: Counter[str]
    seconds: defaultdict[str, float]
    candidates: list[Candidate]
    cap_changes: list[list[int]]
    """[shard, old cap, new cap] for every resume that lowered the candidate cap."""


class Checkpoint:
    """The engine phase's progress in `folder`: `state.json` (the run's settings, the next
    shard, counts, funnel, timings, start date) and `shard-xx.jsonl.zst` (that shard's
    candidates), each written atomically, the shard's candidates before the state."""

    STATE = "state.json"

    def __init__(self, folder: Path, settings: dict[str, Any]) -> None:
        self.folder = folder
        self.settings = settings

    def load(self) -> _State | None:
        """The saved progress, or None for a fresh start; `CandidatesError` when the folder
        holds the progress of a run with other settings or is damaged."""
        path = self.folder / self.STATE
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            saved = data["settings"]
            cap_changes = [[int(x) for x in c] for c in data.get("cap_changes", [])]
            new_cap = self.settings["candidate_cap"]
            lowered = isinstance(saved, dict) and saved.get("candidate_cap", 0) > new_cap
            if lowered and {**saved, "candidate_cap": new_cap} == self.settings:
                cap_changes.append([int(data["next_shard"]), saved["candidate_cap"], new_cap])
            elif saved != self.settings:
                raise CandidatesError(
                    f"{self.folder} holds a run with other settings (inputs, offsets, quota or "
                    "engines): remove that folder to start over"
                )
            candidates = [
                parse_candidate(row)
                for shard in range(data["next_shard"])
                if (self.folder / f"shard-{shard:02x}.jsonl.zst").exists()
                for row in read_jsonl_zst(self.folder / f"shard-{shard:02x}.jsonl.zst")
            ]
            if len(candidates) != sum(data["counts"]):
                raise CandidatesError(f"{self.folder}: shard files do not match the counts")
            return _State(
                int(data["next_shard"]),
                str(data["created"]),
                [int(c) for c in data["counts"]],
                Counter(data["tally"]),
                defaultdict(float, data["seconds"]),
                candidates,
                cap_changes,
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, CandidatesError):
                raise
            raise CandidatesError(f"{self.folder}: damaged checkpoint: {exc!r}") from None

    def save(self, shard: int, added: Sequence[Candidate], state: _State) -> None:
        shard_file = self.folder / f"shard-{shard:02x}.jsonl.zst"
        if added:
            write_jsonl_zst(shard_file, [c.to_json() for c in added])
        else:
            shard_file.unlink(missing_ok=True)
        self.save_state(state)

    def save_state(self, state: _State) -> None:
        data = {
            "settings": self.settings,
            "next_shard": state.next_shard,
            "created": state.created,
            "counts": state.counts,
            "tally": dict(sorted(state.tally.items())),
            "seconds": dict(sorted(state.seconds.items())),
            "cap_changes": state.cap_changes,
        }
        atomic_write(self.folder / self.STATE, (canonical_json(data) + "\n").encode("utf-8"))


@dataclass(frozen=True, slots=True)
class EngineRun:
    header: dict[str, Any]
    candidates: list[Candidate]
    seconds: dict[str, float]


def run_engines(
    profile: Profile,
    months: Sequence[MonthInput],
    offsets: Offsets,
    maia: Evaluator,
    maia_info: dict[str, str],
    labeller: Labeller,
    stockfish_name: str,
    log: Callable[[str], None] = print,
    entries: Iterator[tuple[int, list[MinedEntry]]] | None = None,
    chunk_size: int = CHUNK,
    checkpoint_dir: Path | None = None,
) -> EngineRun:
    """Run (or resume, with `checkpoint_dir`) the engine phase."""
    bands = Bands(profile.candidate_cap, offsets)
    evaluator = CachedEvaluator(maia)
    settings: dict[str, Any] = {
        "stockfish": stockfish_name,
        "label_nodes": LABEL_NODES,
        "maia": {k: maia_info[k] for k in ("model", "revision", "sha256", "maia3", "torch")},
        "opponent_elo": OPPONENT_ELO,
        "inputs": [m.describe() for m in months],
        "quota": profile.quota,
        "candidate_cap": profile.candidate_cap,
        "offsets": offsets.to_json(),
        "chunk": chunk_size,
    }
    checkpoint = Checkpoint(checkpoint_dir, settings) if checkpoint_dir is not None else None
    state = checkpoint.load() if checkpoint is not None else None
    if state is None:
        state = _State(
            0,
            datetime.date.today().isoformat(),
            bands.counts,
            Counter(),
            defaultdict(float),
            [],
            [],
        )
    else:
        log(f"resuming at shard {state.next_shard:02x}: {len(state.candidates):,} candidates")
        for shard, old, new in state.cap_changes:
            log(f"  candidate cap lowered from {old:,} to {new:,} at shard {shard:02x}")
        if checkpoint is not None:
            checkpoint.save_state(state)  # the new settings, even if no shard follows
    bands.counts = state.counts
    tally, seconds, candidates = state.tally, state.seconds, state.candidates
    resumed_seconds = seconds["total"]
    start = time.perf_counter()
    source: Iterator[tuple[int, list[MinedEntry]]]
    if entries is not None:
        source = (item for item in entries if item[0] >= state.next_shard)
    else:
        source = entries_in_order(profile.work_dir, months, state.next_shard)
    for shard, rows in source:
        if bands.all_full():
            break
        tally["shards"] += 1
        added: list[Candidate] = []
        for chunk_start in range(0, len(rows), chunk_size):
            if bands.all_full():
                break
            chunk = rows[chunk_start : chunk_start + chunk_size]
            added += _chunk(chunk, bands, evaluator, labeller, tally, seconds)
        candidates += added
        tally["maia_evaluations"] += evaluator.evaluations
        evaluator.evaluations = 0
        seconds["total"] = resumed_seconds + time.perf_counter() - start
        state.next_shard = shard + 1
        if checkpoint is not None:
            checkpoint.save(shard, added, state)
        log(
            f"shard {shard:02x}: {tally['entries']:,} entries, {len(candidates):,} candidates, "
            f"bands at cap {sum(bands.full(b) for b in range(BAND_COUNT))}/{BAND_COUNT}, "
            f"{seconds['total']:,.0f} s"
        )
    tally["candidates"] = len(candidates)
    tally["complete"] = int(bands.all_full())
    header: dict[str, Any] = {
        "created": state.created,
        "stockfish": stockfish_name,
        "label_nodes": LABEL_NODES,
        "maia": {k: maia_info[k] for k in ("model", "revision", "sha256", "maia3", "torch")},
        "opponent_elo": OPPONENT_ELO,
        "inputs": [m.describe() for m in months],
        "quota": profile.quota,
        "candidate_cap": profile.candidate_cap,
        "offsets": offsets.to_json(),
        "per_band": bands.counts,
        "cap_changes": state.cap_changes,
        "stats": dict(sorted(tally.items())),
    }
    seconds["total"] = resumed_seconds + time.perf_counter() - start
    return EngineRun(header, candidates, dict(seconds))


def _chunk(
    chunk: list[MinedEntry],
    bands: Bands,
    evaluator: CachedEvaluator,
    labeller: Labeller,
    tally: Counter[str],
    seconds: defaultdict[str, float],
) -> list[Candidate]:
    evaluator.clear()
    tally["entries"] += len(chunk)
    regions: list[dict[Target, int]] | None = None
    elos = bands.screen_elos()  # from the counts at the chunk's start
    if bands.any_full():
        t = time.perf_counter()
        regions = screen(evaluator, [e.fen for e in chunk], elos)
        seconds["screen"] += time.perf_counter() - t
        keep = [
            i
            for i, region in enumerate(regions)
            if any(bands.region_short(target, region[target], elos) for target in Target)
        ]
        tally["screened_out"] += len(chunk) - len(keep)
    else:
        keep = list(range(len(chunk)))
    t = time.perf_counter()
    scores = labeller.scores([chunk[i].fen for i in keep])
    seconds["stockfish"] += time.perf_counter() - t
    tally["labelled"] += len(keep)
    to_rate: list[tuple[int, int, Target]] = []
    for i, score in zip(keep, scores, strict=True):
        target = label_of(score)
        if target is None:
            tally["label_dropped"] += 1
            continue
        tally[f"label_{target.name.lower()}"] += 1
        if regions is not None and not bands.region_short(target, regions[i][target], elos):
            tally["screened_full"] += 1
            continue
        to_rate.append((i, score, target))
    t = time.perf_counter()
    ratings = rate(evaluator, [(chunk[i].fen, target) for i, _, target in to_rate])
    seconds["rate"] += time.perf_counter() - t
    tally["rated"] += len(to_rate)
    added: list[Candidate] = []
    for (i, score, target), rating in zip(to_rate, ratings, strict=True):
        if rating.drop is not None or rating.r50 is None:
            tally[f"drop_{rating.drop}"] += 1
            continue
        if rating.r50 >= MAX_R50:
            tally["drop_r50_top"] += 1
            continue
        stored = bands.offsets.stored(target, rating.r50)
        if stored < BAND_FLOOR:
            tally["drop_stored_below"] += 1
            continue
        if stored >= _TOP:
            tally["drop_stored_top"] += 1
            continue
        band = (stored - BAND_FLOOR) // BAND_WIDTH
        if bands.full(band):
            tally["drop_band_full"] += 1
            continue
        bands.counts[band] += 1
        entry = chunk[i]
        position = encode_position(chesscore.Board(entry.fen)).hex()
        added.append(
            Candidate(entry.key, entry.game, entry.ply, entry.month, position, score, rating.r50, 1)
        )
    return added

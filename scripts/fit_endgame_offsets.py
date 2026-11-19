"""Fit the rated-endgames rating offsets by simulation. See SPEC.md §12.7 step 5, DESIGN §3.

For each target (win, draw) and 100-Elo band of the raw r50, positions are taken from the
profile's committed candidates (single crossing; the lowest sampling keys, so a rerun takes the
same ones) and played by `endgame_pool.sim` (Maia-5M as the user, sampling at SelfElo R, OppoElo
2400, against the vetoed sampling opponent, judged by Stockfish) at R = r50 + shift for three
shifts around the band's starting offset (win +50, draw +100: the fit always starts there, not
from offsets.json, so a rerun reproduces offsets.json from the measured cells). The fitted
offset is the shift at which success is 50%, interpolated linearly between the measured shifts
(extrapolated, and flagged, outside them).

Two rules then decide what offsets.json gets (`judge_cell`, SPEC §12.7 step 5):
- **Flat cells fall back to the target's default** (win +50, draw +100): a cell is flat when
  success rises by less than `FLAT_SIGMAS` (3) standard errors from its lowest to its highest
  shift (rise = p_high - p_low; SE = sqrt(p_low(1-p_low)/n + p_high(1-p_high)/n), n attempts per
  shift), falling included. Its slope is too small to tell where 50% lies.
- **Every offset is capped at ±`OFFSET_CAP` (200)**: no cell moves positions more than two bands.
The report's Rule column names the cells that fell back or were capped, with their raw fit.
- **The offsets are then smoothed** (`smooth_offsets`): each band's offset becomes the mean of
  its own and up to `SMOOTH_RADIUS` (2) neighbours on each side (defaults where a band has
  none), rounded. A cell's fit is only good to about ±100 Elo, and jumps between neighbours
  leave stored ratings no raw band maps to (empty stretches in a band); a 5-band mean keeps the
  trend and removes the zig-zag. Every band of the fitted range is then written explicitly.

    .venv/bin/python scripts/fit_endgame_offsets.py [--profile main] [--bands 600,700]
        [--targets win,draw] [--positions 40] [--attempts 10] [--write]

~1,200 attempts per cell (40 positions x 3 shifts x 10) give about ±0.05 success; spike §9.3
measured ~0.45 s per attempt on 10 cores at 50k judge nodes. The judge runs at 50,000 nodes
(`FIT_JUDGE_NODES`), not the app's 150,000: the spike found its checks disagree on 0.7% of
positions, and it is about 3x faster. Without --write it only prints the report; with it,
offsets.json gets the fitted values. The Maia and Stockfish options are those of
build_endgame_pool.py (see its --help).

--from-checkpoint fits on the candidates the engine phase has collected so far (its shard files
in data/endgame_pool/<profile>/engines/), so the fit can run alongside it. The first such run
freezes them in data/endgame_pool/<profile>/fit-candidates.jsonl.zst (with the shard they reach)
and later runs reuse that snapshot; delete it to take a newer one.

A full fit takes hours, so every finished cell is appended to data/endgame_pool/<profile>/fit.jsonl;
a rerun reuses the cells measured with the same candidates, positions, shifts, attempts, judge
nodes and Stockfish (delete the file to remeasure).
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import random
import sys
import time
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from build_endgame_pool import _jobs
from chess_trainer._chess_bridge import board_from_native
from chess_trainer.endgames.pool import Target
from endgame_pool.candidates import Candidate, parse_candidate, read_candidates
from endgame_pool.common import (
    DEV_SYZYGY,
    MAX_R50,
    PROFILES,
    Profile,
    canonical_json,
    read_jsonl_zst,
    write_jsonl_zst,
)
from endgame_pool.label import engine_name, label_of
from endgame_pool.maia_client import MaiaError, MaiaWorker, default_python
from endgame_pool.offsets import Offsets, save_offsets
from endgame_pool.sim import Attempt, JudgePool, run_attempts

SHIFT_STEP = 150
MAX_EXTRAPOLATION = 300
FLAT_SIGMAS = 3.0
"""A cell whose success rises by less than this many standard errors across its shifts is flat."""
OFFSET_CAP = 200
SMOOTH_RADIUS = 2
"""Smoothing window: a band's offset is the mean over this many neighbours on each side."""
FIT_BANDS = range(500, MAX_R50, 100)
"""The raw r50 bands the fit covers (a stored rating of 600 is reachable from raw 500)."""
"""No fitted offset beyond ±200: at most two bands."""
FIT_JUDGE_NODES = 50_000
"""The fit's judge budget (spike: 0.7% disagreement with the app's 150k, ~3x faster)."""


def checkpoint_candidates(profile: Profile) -> tuple[Path, list[Candidate]]:
    """The candidates the engine phase has checkpointed so far, frozen on first use in
    `fit-candidates.jsonl.zst` (header: the shard they reach), in key order."""
    snapshot = profile.work_dir / "fit-candidates.jsonl.zst"
    if not snapshot.exists():
        folder = profile.work_dir / "engines"
        state = json.loads((folder / "state.json").read_text(encoding="utf-8"))
        shards = int(state["next_shard"])
        rows = sorted(
            (
                parse_candidate(row)
                for shard in range(shards)
                if (folder / f"shard-{shard:02x}.jsonl.zst").exists()
                for row in read_jsonl_zst(folder / f"shard-{shard:02x}.jsonl.zst")
            ),
            key=lambda c: c.key,
        )
        header = {"source": "engines checkpoint", "shards": shards, "candidates": len(rows)}
        write_jsonl_zst(snapshot, [header, *(c.to_json() for c in rows)])
    lines = read_jsonl_zst(snapshot)
    header = next(lines)
    rows = [parse_candidate(row) for row in lines]
    print(f"candidates: {snapshot} ({header['candidates']:,} from {header['shards']} shards)")
    return snapshot, rows


def _cells(
    rows: Sequence[Candidate], bands: Sequence[int], targets: Sequence[Target], per_cell: int
) -> dict[tuple[Target, int], list[Candidate]]:
    cells: dict[tuple[Target, int], list[Candidate]] = defaultdict(list)
    for row in rows:  # in key order
        target = label_of(row.score)
        lower = row.r50 // 100 * 100
        if target in targets and lower in bands and row.crossings == 1 and row.r50 < MAX_R50:
            assert target is not None
            if len(cells[(target, lower)]) < per_cell:
                cells[(target, lower)].append(row)
    return cells


def fit_shift(shifts: Sequence[int], success: Sequence[float]) -> tuple[int, bool]:
    """The shift with 50% success (linear between points); flag = extrapolated."""
    pairs = sorted(zip(shifts, success, strict=True))
    for (s0, p0), (s1, p1) in itertools.pairwise(pairs):
        if (p0 - 0.5) * (p1 - 0.5) <= 0 and p0 != p1:
            return round(s0 + (0.5 - p0) * (s1 - s0) / (p1 - p0)), False
    (s0, p0), (s1, p1) = pairs[0], pairs[-1]
    slope = (p1 - p0) / (s1 - s0) if p1 != p0 else 0.0
    middle = pairs[len(pairs) // 2]
    if slope <= 0:
        return middle[0], True
    shift = middle[0] + (0.5 - middle[1]) / slope
    low, high = s0 - MAX_EXTRAPOLATION, s1 + MAX_EXTRAPOLATION
    return round(min(high, max(low, shift))), True


def _done_cells(path: Path) -> dict[str, list[float]]:
    """The success rates of the cells measured so far, by their settings (canonical JSON)."""
    done: dict[str, list[float]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return done
    for line in lines:
        try:
            record = json.loads(line)
            done[canonical_json(record["cell"])] = [float(r) for r in record["rates"]]
        except ValueError, KeyError, TypeError:
            continue  # a line cut by a stop mid-write
    return done


@dataclass(frozen=True, slots=True)
class CellFit:
    raw: int
    """The fitted shift before the rules."""
    extrapolated: bool
    flat: bool
    capped: bool

    @property
    def offset(self) -> int | None:
        """The band's offset; None = the target's default (a flat cell)."""
        if self.flat:
            return None
        return max(-OFFSET_CAP, min(OFFSET_CAP, self.raw))

    def rule(self) -> str:
        if self.flat:
            return f"flat: default (raw {self.raw})"
        if self.capped:
            return f"capped (raw {self.raw})"
        return ""


def is_flat(shifts: Sequence[int], success: Sequence[float], per_shift: int) -> bool:
    """Success rises by less than FLAT_SIGMAS standard errors from the lowest to the highest
    shift (`per_shift` attempts at each)."""
    pairs = sorted(zip(shifts, success, strict=True))
    low, high = pairs[0][1], pairs[-1][1]
    n = max(1, per_shift)
    se = math.sqrt((low * (1 - low) + high * (1 - high)) / n)
    return high - low < FLAT_SIGMAS * max(se, 1 / n)


def judge_cell(shifts: Sequence[int], success: Sequence[float], per_shift: int) -> CellFit:
    """The fit of one cell with the flat and cap rules applied (see the module docstring)."""
    raw, extrapolated = fit_shift(shifts, success)
    flat = is_flat(shifts, success, per_shift)
    return CellFit(raw, extrapolated, flat, not flat and abs(raw) > OFFSET_CAP)


def smooth_offsets(
    offsets: Offsets, lowers: Sequence[int] = FIT_BANDS, radius: int = SMOOTH_RADIUS
) -> Offsets:
    """Each band of `lowers` set to the rounded mean of the offsets of up to `radius` bands on
    each side (fewer at the ends), per target."""
    smoothed = offsets
    for target in Target:
        values = [offsets.offset(target, lower) for lower in lowers]
        for i, lower in enumerate(lowers):
            window = values[max(0, i - radius) : i + radius + 1]
            smoothed = smoothed.with_band(target, lower, round(sum(window) / len(window)))
    return smoothed


def _seed(row: Candidate, rating: int, index: int) -> int:
    digest = hashlib.sha256(f"{row.key}:{rating}:{index}".encode("ascii")).digest()
    return int.from_bytes(digest[:8], "little")


def _row(
    target: Target,
    lower: int,
    positions: int,
    shifts: Sequence[int],
    rates: Sequence[float],
    fit: CellFit,
    current: int,
) -> None:
    mark = " (extrapolated)" if fit.extrapolated else ""
    offset = "default" if fit.offset is None else str(fit.offset)
    print(
        f"| {target.name.lower()} | {lower} | {positions} | "
        f"{'/'.join(map(str, shifts))} | {'/'.join(f'{r:.2f}' for r in rates)} | "
        f"{fit.raw}{mark} | {offset} ({current}) | {fit.rule()} |",
        flush=True,
    )


def _apply(offsets: Offsets, target: Target, lower: int, fit: CellFit) -> Offsets:
    if fit.offset is None:
        return offsets.without_band(target, lower)
    return offsets.with_band(target, lower, fit.offset)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="\n".join((__doc__ or "").splitlines()[2:]),
    )
    parser.add_argument("--profile", choices=sorted(PROFILES), default="main")
    parser.add_argument("--bands", help="raw r50 band lower bounds, e.g. 600,700 (default all)")
    parser.add_argument("--targets", default="win,draw")
    parser.add_argument("--positions", type=int, default=40, help="positions per cell")
    parser.add_argument("--attempts", type=int, default=10, help="per position and shift")
    parser.add_argument("--judge-nodes", type=int, default=FIT_JUDGE_NODES)
    parser.add_argument(
        "--from-checkpoint", action="store_true", help="fit on the engine phase's progress"
    )
    parser.add_argument("--jobs", type=int, default=_jobs())
    parser.add_argument("--stockfish", default="stockfish")
    parser.add_argument("--syzygy", type=Path, default=DEV_SYZYGY)
    parser.add_argument("--maia-python", type=Path)
    parser.add_argument("--maia-threads", type=int, default=0)
    parser.add_argument("--write", action="store_true", help="update offsets.json")
    args = parser.parse_args(argv)
    profile = PROFILES[args.profile]
    bands = [int(b) for b in args.bands.split(",")] if args.bands else list(FIT_BANDS)
    targets = [Target[name.upper()] for name in args.targets.split(",")]
    try:
        if args.from_checkpoint:
            source, rows = checkpoint_candidates(profile)
        else:
            source = profile.candidates_file
            _header, rows = read_candidates(source)
        offsets = Offsets.starting()
        python = args.maia_python or default_python()
        if python is None:
            raise MaiaError("no Maia-3 Python: pass --maia-python or set MAIA3_PYTHON")
        maia = MaiaWorker(python, args.maia_threads)
    except (OSError, ValueError, KeyError, StopIteration, MaiaError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    candidates_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    stockfish = engine_name(args.stockfish)
    progress = profile.work_dir / "fit.jsonl"
    done = _done_cells(progress)
    judge = JudgePool(args.stockfish, args.syzygy, args.jobs, args.judge_nodes)
    cells = _cells(rows, bands, targets, args.positions)
    print("| Target | Band | Positions | Shifts | Success | Fitted | Offset (was) | Rule |")
    print("|---|---|---|---|---|---|---|---|")
    start = time.perf_counter()
    try:
        for (target, lower), positions in sorted(cells.items()):
            current = offsets.offset(target, lower)
            shifts = [current - SHIFT_STEP, current, current + SHIFT_STEP]
            cell = {
                "target": target.name.lower(),
                "band": lower,
                "positions": [row.key for row in positions],
                "shifts": shifts,
                "attempts": args.attempts,
                "judge_nodes": args.judge_nodes,
                "stockfish": stockfish,
                "candidates": candidates_sha,
            }
            per_shift = len(positions) * args.attempts
            if (rates := done.get(canonical_json(cell))) is not None:
                fit = judge_cell(shifts, rates, per_shift)
                _row(target, lower, len(positions), shifts, rates, fit, current)
                offsets = _apply(offsets, target, lower, fit)
                continue
            by_shift: dict[int, list[Attempt]] = {shift: [] for shift in shifts}
            for p, row in enumerate(positions):
                for shift in shifts:
                    rating = max(0, min(3000, row.r50 + shift))
                    for k in range(args.attempts):
                        rng = random.Random(_seed(row, rating, k))
                        board = board_from_native(row.board())  # bridge: removed by card 07b
                        by_shift[shift].append(Attempt(p, target, rating, board, rng))
            run_attempts([a for group in by_shift.values() for a in group], maia, judge)
            rates = [
                sum(bool(a.success) for a in group) / max(1, len(group))
                for group in by_shift.values()
            ]
            fit = judge_cell(shifts, rates, per_shift)
            offsets = _apply(offsets, target, lower, fit)
            progress.parent.mkdir(parents=True, exist_ok=True)
            with progress.open("a", encoding="utf-8") as f:
                f.write(canonical_json({"cell": cell, "rates": rates}) + "\n")
            _row(target, lower, len(positions), shifts, rates, fit, current)
    finally:
        judge.close()
        maia.close()
    print(f"\n{time.perf_counter() - start:,.0f} s, {judge.calls:,} judge checks")
    offsets = smooth_offsets(offsets)
    print(f"\nSmoothed over ±{SMOOTH_RADIUS} bands (raw r50 band: win / draw):\n")
    print(
        " | ".join(
            f"{b}: {offsets.offset(Target.WIN, b)} / {offsets.offset(Target.DRAW, b)}"
            for b in FIT_BANDS
        )
    )
    if args.write:
        save_offsets(profile.offsets_file, offsets)
        print(f"wrote {profile.offsets_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

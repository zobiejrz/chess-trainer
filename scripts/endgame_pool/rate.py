"""Maia screen and r50 search (SPEC §12.7 step 5, DESIGN §3 and §4.4 step 3).

f(R) = P(target result for the side to move) from Maia's value head at (SelfElo R, OppoElo
2400): W for a win target, W + D for a draw target. r50 = the R with f(R) = 0.5, found on a
200-Elo grid over 0-3000 (16 points) and bisected to ≤ 10 Elo inside the bracket of the
crossing (5 more evaluations), then interpolated linearly in that bracket. A curve that crosses
0.5 more than once on the grid (or only downwards) is dropped (`crossings`), one already ≥ 0.5
at 0 is `below` and one still < 0.5 at 3000 is `never`.

The screen evaluates f at a few screen Elos (grid points, so the r50 search reuses them; the
engine phase derives them from the bands still short) for both possible targets before
Stockfish labels a position: f is nearly always monotone, so the number of screen Elos with
f < 0.5 tells the r50 region; a position whose regions (for both targets) only hold full bands
is skipped.
"""

from __future__ import annotations

import enum
from collections.abc import Sequence
from dataclasses import dataclass

from chess_trainer.endgames.pool import Target
from endgame_pool.common import ELO_MAX, ELO_MIN
from endgame_pool.maia_client import WDL, Evaluator

GRID_STEP = 200
GRID = tuple(range(ELO_MIN, ELO_MAX + 1, GRID_STEP))
BISECT_TO = 10
ScreenElos = tuple[int, ...]
"""Ascending grid Elos. Region k of the screen: r50 between elos[k - 1] and elos[k] (open ends)."""


class Drop(enum.StrEnum):
    BELOW = "below"
    NEVER = "never"
    CROSSINGS = "crossings"


@dataclass(frozen=True, slots=True)
class Rating:
    r50: int | None
    crossings: int
    drop: Drop | None


def chance(wdl: WDL, target: Target) -> float:
    win, draw, _loss = wdl
    return win if target is Target.WIN else win + draw


class CachedEvaluator:
    """Batches lookups and remembers every (position, Elo) it evaluated."""

    def __init__(self, evaluator: Evaluator) -> None:
        self._evaluator = evaluator
        self._cache: dict[tuple[str, int], WDL] = {}
        self.evaluations = 0

    def get(self, requests: Sequence[tuple[str, int]]) -> list[WDL]:
        missing = list(dict.fromkeys(r for r in requests if r not in self._cache))
        if missing:
            results = self._evaluator.wdl([fen for fen, _ in missing], [elo for _, elo in missing])
            self._cache.update(zip(missing, results, strict=True))
            self.evaluations += len(missing)
        return [self._cache[r] for r in requests]

    def clear(self) -> None:
        self._cache.clear()


def region_of(curve: Sequence[float]) -> int:
    """The screen region of f at the screen Elos: how many of them have f < 0.5."""
    return sum(1 for f in curve if f < 0.5)


def region_bounds(region: int, elos: ScreenElos) -> tuple[int | None, int | None]:
    """[low, high) r50 bounds of a screen region; None is open."""
    low = elos[region - 1] if region > 0 else None
    high = elos[region] if region < len(elos) else None
    return low, high


def screen(
    evaluator: CachedEvaluator, fens: Sequence[str], elos: ScreenElos
) -> list[dict[Target, int]]:
    """The screen region of each position for both targets, at `elos` (grid points)."""
    assert all(elo in GRID for elo in elos) and list(elos) == sorted(set(elos))
    requests = [(fen, elo) for fen in fens for elo in elos]
    wdls = evaluator.get(requests)
    n = len(elos)
    out = []
    for i in range(len(fens)):
        row = wdls[i * n : (i + 1) * n]
        out.append({t: region_of([chance(w, t) for w in row]) for t in Target})
    return out


def _classify(curve: Sequence[float]) -> tuple[int, int | None]:
    """(crossings, index of the grid bracket [i, i + 1] of the upward crossing, if valid)."""
    above = [f >= 0.5 for f in curve]
    changes = [i for i in range(len(curve) - 1) if above[i] != above[i + 1]]
    if len(changes) == 1 and not above[0]:
        return 1, changes[0]
    return len(changes), None


def rate(evaluator: CachedEvaluator, items: Sequence[tuple[str, Target]]) -> list[Rating]:
    """The r50 of each (position, target), batched across positions."""
    requests = [(fen, elo) for fen, _ in items for elo in GRID]
    wdls = evaluator.get(requests)
    n = len(GRID)
    ratings: list[Rating | None] = [None] * len(items)
    brackets: dict[int, list[float]] = {}  # item → [lo, f(lo), hi, f(hi)]
    for i, (_fen, target) in enumerate(items):
        curve = [chance(w, target) for w in wdls[i * n : (i + 1) * n]]
        crossings, bracket = _classify(curve)
        if bracket is not None:
            lo, hi = GRID[bracket], GRID[bracket + 1]
            brackets[i] = [lo, curve[bracket], hi, curve[bracket + 1]]
        elif crossings == 0:
            drop = Drop.BELOW if curve[0] >= 0.5 else Drop.NEVER
            ratings[i] = Rating(None, 0, drop)
        else:
            ratings[i] = Rating(None, crossings, Drop.CROSSINGS)
    active = [i for i in brackets if brackets[i][2] - brackets[i][0] > BISECT_TO]
    while active:
        mids = {i: int(brackets[i][0] + brackets[i][2]) // 2 for i in active}
        results = evaluator.get([(items[i][0], mids[i]) for i in active])
        for i, wdl in zip(active, results, strict=True):
            f = chance(wdl, items[i][1])
            if f >= 0.5:
                brackets[i][2:] = [mids[i], f]
            else:
                brackets[i][:2] = [mids[i], f]
        active = [i for i in active if brackets[i][2] - brackets[i][0] > BISECT_TO]
    for i, (low, f_low, high, f_high) in brackets.items():
        r50 = low + (0.5 - f_low) * (high - low) / (f_high - f_low)
        ratings[i] = Rating(round(r50), 1, None)
    done = [r for r in ratings if r is not None]
    assert len(done) == len(items)
    return done

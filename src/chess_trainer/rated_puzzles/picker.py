"""Choosing the next rated puzzle. See SPEC.md §17.4.

Pure: the pool's ratings, what was served and a random source. The rated modes aim at the
user's rating plus the mode's offset (as rated endgames, §12.12), practice at a chosen rating;
the target is clamped to the pool's ratings. The window holds the puzzles within `WINDOW` of
the target, widened by `WINDOW` at a time while it holds no puzzle never served, up to
`MAX_WIDTH`; one of the never-served puzzles is chosen uniformly. Only when none is that near
is the least recently served puzzle of the narrowest non-empty window served again.
"""

from __future__ import annotations

import bisect
import random
from collections.abc import Iterable, Mapping, Sequence

from chess_trainer.endgames.picker import MODE_OFFSETS, PRACTICE_MAX, PRACTICE_MIN, PRACTICE_STEP
from chess_trainer.endgames.picker import practice_rating as practice_rating
from chess_trainer.storage.endgame_attempts import Mode
from chess_trainer.storage.puzzle_attempts import PuzzleAttempt

__all__ = [
    "MAX_WIDTH",
    "PRACTICE_MAX",
    "PRACTICE_MIN",
    "PRACTICE_STEP",
    "WINDOW",
    "pick",
    "practice_rating",
    "served",
    "target_rating",
]

WINDOW = 50
MAX_WIDTH = 300
"""How far from the target a never-served puzzle is looked for before one is repeated."""


def target_rating(mode: Mode, rating: int) -> int:
    """The rating a rated mode aims at: the user's serving rating plus the mode's offset."""
    if mode not in MODE_OFFSETS:
        raise ValueError(f"{mode.value} is not a rated mode")
    return rating + MODE_OFFSETS[mode]


def served(attempts: Iterable[PuzzleAttempt], pool_id: object) -> dict[int, int]:
    """Per puzzle index of the pool `pool_id`, the log position of its latest attempt (the
    attempts in log order; a larger position is more recent)."""
    latest: dict[int, int] = {}
    for position, attempt in enumerate(attempts):
        if attempt.pool_id == pool_id:
            latest[attempt.puzzle_index] = position
    return latest


def pick(
    ratings: Sequence[int],
    served: Mapping[int, int],
    target: int,
    rng: random.Random,
    *,
    exclude: int | None = None,
) -> int | None:
    """The index of the next puzzle near `target` (`None` only for an empty pool). `ratings`
    ascend; `served` is `served()`'s; `exclude` (the puzzle just played) is never chosen while
    any other is in reach."""
    if not ratings:
        return None
    clamped = min(ratings[-1], max(ratings[0], target))
    narrowest: range | None = None
    width = WINDOW
    while True:
        low = bisect.bisect_left(ratings, clamped - width)
        high = bisect.bisect_right(ratings, clamped + width)
        window = range(low, high)
        if narrowest is None and any(i != exclude for i in window):
            narrowest = window
        fresh = [i for i in window if i not in served and i != exclude]
        if fresh:
            return rng.choice(fresh)
        if width >= MAX_WIDTH and narrowest is not None:
            break
        if low == 0 and high == len(ratings):
            if narrowest is None:
                return low  # a pool of one puzzle
            break
        width += WINDOW
    return min((i for i in narrowest if i != exclude), key=lambda i: served.get(i, -1))

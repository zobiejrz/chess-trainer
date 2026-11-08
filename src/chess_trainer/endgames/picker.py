"""Choosing the next rated-endgame position. See SPEC.md §12.12; DESIGN §12 of
docs/endgames/DESIGN.md.

Pure: a pool, the attempt rows and a random source. The rated modes aim at the user's rating
plus the mode's offset, practice at a chosen rating; the target is clamped to the pool's
ratings. The window holds the positions within `WINDOW` of the target, widened by `WINDOW` at
a time while it is empty. In the window, in this order of preference: positions never served;
positions served once, at least `REPEAT_DAYS` local days and `REPEAT_ATTEMPTS` attempts ago
(served again in an orientation not used before); failing both, the least recently served
position. One is chosen uniformly among the first kind present, then an orientation and a
32-bit seed. Every attempt row counts as having served its position; a retry does not add a
serving, but it does count as the latest time the position was seen.
"""

from __future__ import annotations

import bisect
import random
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date

from chess_trainer.clock import DEFAULT_ROLLOVER_HOUR, local_day
from chess_trainer.endgames.pool import ORIENTATIONS, Pool
from chess_trainer.storage.endgame_attempts import EndgameAttempt, Mode

MODE_OFFSETS = {Mode.NORMAL: 0, Mode.HARD: 150, Mode.HARDER: 300}
"""Open (DESIGN §18 #2): expected success 50% / 30% / 15%."""
PRACTICE_MIN, PRACTICE_MAX, PRACTICE_STEP = 600, 2600, 25
WINDOW = 50
REPEAT_DAYS = 30
"""Open (DESIGN §18 #6): a position is served a second time only this many local days ..."""
REPEAT_ATTEMPTS = 200
"""... and this many of the user's attempts after it was last seen."""
MAX_SERVINGS = 2
SEED_BITS = 32


def target_rating(mode: Mode, rating: int) -> int:
    """The rating a rated mode aims at: the user's serving rating plus the mode's offset."""
    if mode not in MODE_OFFSETS:
        raise ValueError(f"{mode.value} is not a rated mode")
    return rating + MODE_OFFSETS[mode]


def practice_rating(rating: int) -> int:
    """A practice rating within `PRACTICE_MIN`..`PRACTICE_MAX`, on the `PRACTICE_STEP` grid."""
    clamped = min(PRACTICE_MAX, max(PRACTICE_MIN, rating))
    return PRACTICE_MIN + round((clamped - PRACTICE_MIN) / PRACTICE_STEP) * PRACTICE_STEP


def draw_seed(rng: random.Random) -> int:
    """An opponent seed: 32 random bits."""
    return rng.getrandbits(SEED_BITS)


@dataclass
class Served:
    """What the attempt rows say about one position."""

    servings: int = 0
    """Rows that are not retries (at least 1 once the position has any row)."""
    orientations: set[int] = field(default_factory=set)
    last_day: date | None = None
    last_index: int = -1
    """The log index of its latest row: the least recently served has the smallest."""


@dataclass(frozen=True, slots=True)
class History:
    """The attempt rows as the picker reads them."""

    served: dict[bytes, Served]
    attempts: int

    @classmethod
    def of(
        cls, attempts: Iterable[EndgameAttempt], rollover_hour: int = DEFAULT_ROLLOVER_HOUR
    ) -> History:
        """From the attempt rows in log order."""
        served: dict[bytes, Served] = {}
        count = 0
        for index, attempt in enumerate(attempts):
            entry = served.setdefault(attempt.position_id, Served())
            if attempt.mode is not Mode.RETRY or entry.servings == 0:
                entry.servings += 1
            entry.orientations.add(attempt.orientation)
            entry.last_day = local_day(attempt.ts_ms, attempt.utc_offset_s, rollover_hour)
            entry.last_index = index
            count += 1
        return cls(served, count)


@dataclass(frozen=True, slots=True)
class Pick:
    """The chosen position (its pool index), orientation and opponent seed."""

    index: int
    orientation: int
    seed: int
    target: int
    """The target rating it was chosen for (after clamping)."""


def pick(
    pool: Pool,
    history: History,
    target: int,
    rng: random.Random,
    *,
    today: date,
    seed: int | None = None,
) -> Pick | None:
    """The next position near `target` (None only for an empty pool). `today` is the local day
    (§6.1); `seed`, when given, is used instead of drawing one (the warm spare's, DESIGN §5.1)."""
    ratings = pool.ratings()
    if not ratings:
        return None
    clamped = min(ratings[-1], max(ratings[0], target))
    width = WINDOW
    while True:
        low = bisect.bisect_left(ratings, clamped - width)
        high = bisect.bisect_right(ratings, clamped + width)
        if low < high:
            break
        width += WINDOW
    index, unused = _choose(pool, history, range(low, high), rng, today)
    orientation = rng.choice(sorted(unused) if unused else ORIENTATIONS)
    return Pick(index, orientation, draw_seed(rng) if seed is None else seed, clamped)


def _choose(
    pool: Pool, history: History, window: range, rng: random.Random, today: date
) -> tuple[int, frozenset[int]]:
    """A position of `window` and the orientations it may be served in (empty: any)."""
    fresh: list[int] = []
    again: list[int] = []
    oldest: tuple[int, int] | None = None
    for index in window:
        entry = history.served.get(pool.position_id(index))
        if entry is None:
            fresh.append(index)
            continue
        if _may_repeat(entry, history.attempts, today):
            again.append(index)
        if oldest is None or entry.last_index < oldest[0]:
            oldest = (entry.last_index, index)
    if fresh:
        return rng.choice(fresh), frozenset()
    if again:
        chosen = rng.choice(again)
    else:
        assert oldest is not None
        chosen = oldest[1]
    used = history.served[pool.position_id(chosen)].orientations
    return chosen, frozenset(ORIENTATIONS) - used


def _may_repeat(entry: Served, attempts: int, today: date) -> bool:
    return (
        entry.servings < MAX_SERVINGS
        and entry.last_day is not None
        and (today - entry.last_day).days >= REPEAT_DAYS
        and attempts - 1 - entry.last_index >= REPEAT_ATTEMPTS
    )

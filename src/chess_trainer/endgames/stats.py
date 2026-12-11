"""The endgame statistics page's figures, from the attempt rows. See SPEC.md §12.16; DESIGN §16
of docs/endgames/DESIGN.md.

Pure and derived: the rating history comes from `rating.history`, the rated-endgame streak from
`stats.rated_streak` (SPEC §5.5), everything else from the rows themselves, read again whenever the
page is shown. Rates are ratios (0..1); the page shows them as whole percents where 100% means
exactly 1.0 (`ui.formatting`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from chess_trainer.clock import DEFAULT_ROLLOVER_HOUR, local_day
from chess_trainer.endgames import rating as glicko
from chess_trainer.endgames.pool import Pool
from chess_trainer.stats.streak import Streak, rated_streak
from chess_trainer.storage.endgame_attempts import EndgameAttempt, Mode
from chess_trainer.storage.endgame_attempts import Target as StoredTarget

RECENT = 50
MODES = (Mode.NORMAL, Mode.HARD, Mode.HARDER, Mode.PRACTICE, Mode.RETRY)
TARGETS = (StoredTarget.WIN, StoredTarget.DRAW)


@dataclass(frozen=True, slots=True)
class Figures:
    """Attempts, successes, the success rate and the average position rating of a group."""

    attempts: int = 0
    successes: int = 0
    rating_sum: int = 0

    @property
    def success_rate(self) -> float | None:
        return self.successes / self.attempts if self.attempts else None

    @property
    def average_rating(self) -> float | None:
        return self.rating_sum / self.attempts if self.attempts else None

    def adding(self, attempt: EndgameAttempt) -> Figures:
        return Figures(
            self.attempts + 1,
            self.successes + attempt.success,
            self.rating_sum + attempt.position_rating,
        )


@dataclass(frozen=True, slots=True)
class DayRating:
    """The rating after a local day's last rated attempt, with its RD (the graph's band)."""

    day: date
    rating: float
    rd: float


@dataclass(frozen=True, slots=True)
class RecentAttempt:
    """One of the recent attempts: the row, its local day, for a rated one the rating after it
    and the change (as shown: whole numbers), and whether the pool still holds the position."""

    attempt: EndgameAttempt
    day: date
    rating_after: int | None
    change: int | None
    retryable: bool


@dataclass(frozen=True, slots=True)
class EndgameStats:
    rating: glicko.Rating
    """The current rating, grown by the idle time up to now."""
    peak: int | None
    """The highest rating shown after a rated attempt while the RD was ≤ `PROVISIONAL_RD`."""
    rated: Figures
    streak: Streak
    """The rated-endgame streak (§5.5)."""
    over_time: tuple[DayRating, ...]
    by_mode: dict[Mode, Figures]
    """Every mode of `MODES`, in that order."""
    by_target: dict[StoredTarget, Figures]
    recent: tuple[RecentAttempt, ...]
    """The last `RECENT` attempts, newest first."""

    @property
    def empty(self) -> bool:
        """No attempt yet ("No endgames played yet")."""
        return not self.recent


def endgame_stats(
    attempts: Sequence[EndgameAttempt],
    *,
    now_ms: int,
    rollover_hour: int = DEFAULT_ROLLOVER_HOUR,
    pool: Pool | None = None,
) -> EndgameStats:
    """The page's figures from the attempt rows in log order. Without a `pool` no attempt is
    retryable."""
    points = glicko.history(attempts)
    rated_rows = [a for a in attempts if a.rated]
    after: dict[int, glicko.RatingPoint] = {}
    days: dict[date, DayRating] = {}
    peak: int | None = None
    rated = Figures()
    for row, point in zip(rated_rows, points, strict=True):
        after[id(row)] = point
        rated = rated.adding(row)
        day = local_day(row.ts_ms, row.utc_offset_s, rollover_hour)
        days[day] = DayRating(day, point.rating.rating, point.rating.rd)
        if not point.rating.provisional:
            peak = max(peak or point.rating.shown, point.rating.shown)
    by_mode = {mode: Figures() for mode in MODES}
    by_target = {target: Figures() for target in TARGETS}
    for row in attempts:
        by_mode[row.mode] = by_mode[row.mode].adding(row)
        by_target[row.target] = by_target[row.target].adding(row)
    latest = reversed(attempts[-RECENT:])
    recent = tuple(_recent(row, after.get(id(row)), rollover_hour, pool) for row in latest)
    return EndgameStats(
        rating=glicko.current(points, now_ms),
        peak=peak,
        rated=rated,
        streak=rated_streak(attempts),
        over_time=tuple(days[day] for day in sorted(days)),
        by_mode=by_mode,
        by_target=by_target,
        recent=recent,
    )


def _recent(
    row: EndgameAttempt, point: glicko.RatingPoint | None, rollover_hour: int, pool: Pool | None
) -> RecentAttempt:
    day = local_day(row.ts_ms, row.utc_offset_s, rollover_hour)
    retryable = pool is not None and pool.index_of(row.position_id) is not None
    if point is None:
        return RecentAttempt(row, day, None, None, retryable)
    shown = point.rating.shown
    return RecentAttempt(row, day, shown, shown - point.before.shown, retryable)

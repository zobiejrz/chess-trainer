"""Statistics report: cycles compared, accuracy by rating band and puzzles ranked by weakness.
See SPEC.md §5.5, §8.

Everything is derived from `storage.queries`; nothing is stored. The report is what the
statistics view shows, so the view only formats it.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from chess_trainer.clock import DEFAULT_ROLLOVER_HOUR
from chess_trainer.setfile import PuzzleSet
from chess_trainer.stats.streak import Streak, training_streak
from chess_trainer.storage import EventStore, KnownSet, queries
from chess_trainer.storage.queries import (
    Accuracy,
    CycleComparison,
    CycleSummary,
    DayProgress,
    PuzzleCycleStats,
    RunInfo,
)


class CycleStatus(StrEnum):
    IN_PROGRESS = "in progress"
    COMPLETE = "complete"
    ABANDONED = "abandoned"


def _mean(values: Sequence[int]) -> int | None:
    return round(sum(values) / len(values)) if values else None


@dataclass(frozen=True, slots=True)
class CycleRow:
    """One cycle with the changes against the cycle before it."""

    summary: CycleSummary
    average_time_ms: int | None
    """Mean solve time of the puzzles solved in the cycle; `None` before the first solve."""
    accuracy_delta: float | None
    """Accuracy minus the previous cycle's; `None` for cycle 1 or without solves in either."""
    average_time_delta_ms: int | None
    """Average time minus the previous cycle's; negative is faster."""

    @property
    def cycle(self) -> int:
        """The cycle's number in the event log (unique per set)."""
        return self.summary.cycle

    @property
    def number(self) -> int:
        """The cycle's number within its run, as shown (§6.2)."""
        return self.summary.program_cycle

    @property
    def completion(self) -> float:
        return self.summary.solved / self.summary.puzzle_count

    @property
    def status(self) -> CycleStatus:
        if self.summary.complete:
            return CycleStatus.COMPLETE
        return CycleStatus.ABANDONED if self.summary.abandoned else CycleStatus.IN_PROGRESS


class RatingBand(StrEnum):
    """A puzzle rating band (§5.5), in display order: by rating, then unrated."""

    E = "E"
    """Class E and below: under 1200."""
    D = "D"
    C = "C"
    B = "B"
    A = "A"
    EXPERT = "expert"
    MASTER = "master"
    """2200 and up."""
    UNRATED = "unrated"


_BAND_FLOORS = (
    (2200, RatingBand.MASTER),
    (2000, RatingBand.EXPERT),
    (1800, RatingBand.A),
    (1600, RatingBand.B),
    (1400, RatingBand.C),
    (1200, RatingBand.D),
)


def rating_band(rating: int | None) -> RatingBand:
    """The band of a puzzle rating; `None` (no rating) is `UNRATED`."""
    if rating is None:
        return RatingBand.UNRATED
    return next((band for floor, band in _BAND_FLOORS if rating >= floor), RatingBand.E)


def set_bands(puzzle_set: PuzzleSet) -> tuple[RatingBand, ...]:
    """The bands with at least one puzzle of the set, in order; empty if no puzzle is rated."""
    present = {rating_band(puzzle.rating) for puzzle in puzzle_set.puzzles}
    if present <= {RatingBand.UNRATED}:
        return ()
    return tuple(band for band in RatingBand if band in present)


class PuzzleFilter(StrEnum):
    """Which puzzles the puzzle table lists (§8)."""

    ALL = "all"
    MISSED = "missed"
    """Missed (a wrong attempt) in at least one cycle."""
    MISSED_LAST = "missed_last"
    """Missed in its latest attempt."""
    SLOWER = "slower"
    """Its latest solve was slower than the one before."""


@dataclass(frozen=True, slots=True)
class PuzzleRow:
    """One puzzle across every cycle it was presented in."""

    puzzle_index: int
    section: str
    tier: str
    history: tuple[PuzzleCycleStats, ...]
    """Per cycle, oldest first; never empty."""
    rating: int | None = None

    @property
    def band(self) -> RatingBand:
        return rating_band(self.rating)

    @property
    def attempts(self) -> int:
        """Cycles in which the puzzle was presented."""
        return len(self.history)

    @property
    def missed(self) -> int:
        """Cycles with at least one wrong attempt."""
        return sum(1 for stats in self.history if stats.wrong_attempts)

    @property
    def wrong_attempts(self) -> int:
        return sum(stats.wrong_attempts for stats in self.history)

    @property
    def solve_times(self) -> tuple[tuple[int, int], ...]:
        """`(cycle, solve time ms)` for every cycle the puzzle was solved in."""
        return tuple((s.cycle, s.solve_time_ms) for s in self.history if s.solved)

    @property
    def average_time_ms(self) -> int | None:
        return _mean([ms for _, ms in self.solve_times])

    @property
    def last_time_ms(self) -> int | None:
        times = self.solve_times
        return times[-1][1] if times else None

    @property
    def trend(self) -> float | None:
        """Relative change of the latest solve time against the one before; < 0 is faster."""
        times = self.solve_times
        if len(times) < 2 or times[-2][1] == 0:
            return None
        return (times[-1][1] - times[-2][1]) / times[-2][1]

    @property
    def missed_last(self) -> bool:
        return self.history[-1].wrong_attempts > 0

    @property
    def weakness(self) -> tuple[float, int, int, int]:
        """Sort key, larger is weaker: share of attempts missed, wrong attempts, average time,
        then lower puzzle index first (§8 "weakest first")."""
        return (
            self.missed / self.attempts,
            self.wrong_attempts,
            self.average_time_ms or 0,
            -self.puzzle_index,
        )

    def matches(self, kind: PuzzleFilter, tier: str | None = None) -> bool:
        if tier is not None and self.tier != tier:
            return False
        match kind:
            case PuzzleFilter.ALL:
                return True
            case PuzzleFilter.MISSED:
                return self.missed > 0
            case PuzzleFilter.MISSED_LAST:
                return self.missed_last
            case PuzzleFilter.SLOWER:
                trend = self.trend
                return trend is not None and trend > 0


def weakest(rows: Iterable[PuzzleRow]) -> list[PuzzleRow]:
    """`rows` in the default puzzle-table order, weakest first."""
    return sorted(rows, key=lambda row: row.weakness, reverse=True)


@dataclass(frozen=True, slots=True)
class StatsReport:
    set_id: uuid.UUID
    puzzle_count: int
    tiers: tuple[str, ...]
    cycles: tuple[CycleRow, ...]
    """The selected run's cycles, oldest first; empty before cycle 1 is started."""
    puzzles: tuple[PuzzleRow, ...]
    """Every puzzle with any event in the selected run, in set order."""
    runs: tuple[RunInfo, ...] = ()
    """Every run of the set, oldest first (§5.4)."""
    run: int | None = None
    """The selected run's number; `None` before cycle 1 is started."""
    bands: tuple[RatingBand, ...] = ()
    """The set's rating bands (`set_bands`); empty if no puzzle is rated."""
    streak: Streak = field(default_factory=Streak)
    """The set's training streak, over every run, not only the selected one (§5.5)."""

    def cycle(self, cycle: int) -> CycleRow | None:
        return next((row for row in self.cycles if row.cycle == cycle), None)

    def band_accuracy(self, cycle: int) -> dict[RatingBand, Accuracy]:
        """First-try accuracy of `cycle` per band of `bands`, over the puzzles of the band
        solved in the cycle (§5.5)."""
        first_try = dict.fromkeys(self.bands, 0)
        solved = dict.fromkeys(self.bands, 0)
        for puzzle in self.puzzles:
            band = puzzle.band
            stats = next((s for s in puzzle.history if s.cycle == cycle), None)
            if band in solved and stats is not None and stats.solved:
                solved[band] += 1
                first_try[band] += stats.first_try
        return {band: Accuracy(first_try[band], solved[band]) for band in self.bands}

    def number(self, cycle: int) -> int:
        """The number shown for a cycle of the selected run (its place in the run)."""
        row = self.cycle(cycle)
        return row.number if row is not None else cycle


@dataclass(frozen=True, slots=True)
class CycleDetail:
    """What the statistics view shows about the selected cycle beyond its `CycleRow`."""

    cycle: int
    days: tuple[DayProgress, ...]
    """Local days with activity in the cycle, oldest first."""
    comparison: CycleComparison | None
    """Against the previous cycle; `None` for cycle 1."""


def _cycle_rows(
    summaries: Sequence[CycleSummary], times: Mapping[int, Sequence[int]]
) -> list[CycleRow]:
    rows: list[CycleRow] = []
    for summary in summaries:
        average = _mean(times.get(summary.cycle, ()))
        accuracy_delta = average_delta = None
        if rows:
            before = rows[-1]
            ratio, before_ratio = summary.accuracy.ratio, before.summary.accuracy.ratio
            if ratio is not None and before_ratio is not None:
                accuracy_delta = ratio - before_ratio
            if average is not None and before.average_time_ms is not None:
                average_delta = average - before.average_time_ms
        rows.append(CycleRow(summary, average, accuracy_delta, average_delta))
    return rows


def build_report(
    store: EventStore,
    puzzle_set: PuzzleSet | KnownSet,
    *,
    rollover_hour: int = DEFAULT_ROLLOVER_HOUR,
    run: int | None = None,
) -> StatsReport:
    """The cycle and puzzle statistics of one run of a registered set (default: the latest),
    and the set's training streak over every run.

    A set that is no longer loaded is passed as its `KnownSet`: the figures come from the log
    alone, without sections, tiers or ratings (§8)."""
    set_id = puzzle_set.set_id
    loaded = puzzle_set if isinstance(puzzle_set, PuzzleSet) else None
    runs = queries.runs(store, set_id, rollover_hour=rollover_hour)
    if run is None or not 1 <= run <= len(runs):
        run = runs[-1].number if runs else None
    in_run = set(runs[run - 1].cycles) if run is not None else set()
    summaries = [
        s
        for s in queries.cycle_summaries(store, set_id, rollover_hour=rollover_hour)
        if s.cycle in in_run
    ]
    histories = queries.puzzle_histories(store, set_id)
    times: dict[int, list[int]] = defaultdict(list)
    puzzles = []
    for index, full_history in histories.items():
        history = [stats for stats in full_history if stats.cycle in in_run]
        if not history:
            continue
        for stats in history:
            if stats.solved:
                times[stats.cycle].append(stats.solve_time_ms)
        if loaded is None:
            puzzles.append(PuzzleRow(index, "", "", tuple(history)))
            continue
        section, _ = loaded.section_of(index)
        tier = loaded.tiers[section.tier_index]
        rating = loaded.puzzles[index].rating
        puzzles.append(PuzzleRow(index, section.label, tier, tuple(history), rating))
    return StatsReport(
        set_id=set_id,
        puzzle_count=len(loaded.puzzles) if loaded else store.require_set(set_id).puzzle_count,
        tiers=loaded.tiers if loaded else (),
        cycles=tuple(_cycle_rows(summaries, times)),
        puzzles=tuple(puzzles),
        runs=tuple(runs),
        run=run,
        bands=set_bands(loaded) if loaded else (),
        streak=training_streak(store, set_id),
    )


def cycle_detail(
    store: EventStore,
    set_id: uuid.UUID,
    cycle: int,
    *,
    rollover_hour: int = DEFAULT_ROLLOVER_HOUR,
    previous: int | Literal["auto"] | None = "auto",
) -> CycleDetail:
    """Daily activity of `cycle` and its comparison with `previous` (default: the cycle
    numbered just before it; `None` for none, e.g. the first cycle of a run)."""
    days = queries.daily_progress(store, set_id, cycle, rollover_hour=rollover_hour)
    if previous == "auto":
        previous = cycle - 1 if cycle > 1 else None
    comparison = (
        queries.compare_cycles(store, set_id, previous, cycle, rollover_hour=rollover_hour)
        if previous is not None
        else None
    )
    return CycleDetail(cycle, tuple(days), comparison)

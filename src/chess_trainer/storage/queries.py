"""Metrics derived from the event log. See SPEC.md §5.5.

Nothing here is stored: every function reads events and folds them. Events are fetched per
set and cycle (the `events_by_set` index) and aggregated in Python.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date

from chess_trainer.clock import DEFAULT_ROLLOVER_HOUR, Instant
from chess_trainer.storage.events import (
    PUZZLE_EVENT_TYPES,
    RUN_EVENT_TYPES,
    Event,
    EventStore,
    EventType,
    NoCycleError,
)

# --- result types ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CycleInfo:
    """A `cycle_started` event (§5.4)."""

    cycle: int
    program_cycle: int
    started: Instant
    strategy: Mapping[str, object]
    """Strategy config as recorded at the start; later `schedule_changed` events not applied."""
    planned_start: date | None = None
    """The run's planned start day (first cycle of a run only, §6.2)."""

    def start_day(self, rollover_hour: int) -> date:
        """The planned start day, else the local day the cycle was started (§6.1)."""
        return self.planned_start or self.started.local_day(rollover_hour)


@dataclass(frozen=True, slots=True)
class RunInfo:
    """A run: the cycles from one program cycle 1 to the next run or `run_archived` (§5.4)."""

    number: int
    """1-based, in order."""
    cycles: tuple[int, ...]
    """Cycle numbers of the run, oldest first."""
    start_day: date
    archived: bool
    """Ended by `run_archived` or by a later run."""
    started: Instant
    """When the run was planned: its first `cycle_started`."""
    archived_at: Instant | None = None
    """Its `run_archived`; `None` while active or when only a later run ended it."""
    archive_reason: str | None = None
    """`run_archived`'s `data["reason"]`; `None` without one (recorded before reasons)."""


@dataclass(frozen=True, slots=True)
class PuzzleCycleStats:
    """One puzzle in one cycle."""

    puzzle_index: int
    cycle: int
    presentations: int
    first_solved: Instant | None
    wrong_moves: tuple[str, ...]
    """UCI of every wrong attempt, in order (retries of the same move included)."""
    solve_time_ms: int
    """Σ over presentations of (last event - `puzzle_shown`), each clamped at 0."""

    @property
    def solved(self) -> bool:
        return self.first_solved is not None

    @property
    def wrong_attempts(self) -> int:
        return len(self.wrong_moves)

    @property
    def first_try(self) -> bool:
        """Solved without any wrong attempt in any presentation of the cycle."""
        return self.solved and not self.wrong_moves


@dataclass(frozen=True, slots=True)
class CycleProgress:
    cycle: int
    puzzle_count: int
    solved: int
    next_index: int | None
    """Lowest index not yet solved in the cycle; `None` when the cycle is complete."""

    @property
    def complete(self) -> bool:
        return self.next_index is None


@dataclass(frozen=True, slots=True)
class Accuracy:
    first_try: int
    solved: int

    @property
    def ratio(self) -> float | None:
        """First-try correct / solved; `None` before anything is solved."""
        return self.first_try / self.solved if self.solved else None


@dataclass(frozen=True, slots=True)
class DayProgress:
    """Activity on one local day (§6.1)."""

    day: date
    solved: int
    """Puzzles first solved (within their cycle) on this day."""
    first_try: int
    """Of `solved`, those solved first try."""
    wrong_attempts: int
    solve_time_ms: int
    """Time of presentations started on this day."""


@dataclass(frozen=True, slots=True)
class CycleSummary:
    cycle: int
    program_cycle: int
    started: Instant
    start_day: date
    puzzle_count: int
    solved: int
    first_try: int
    wrong_attempts: int
    solve_time_ms: int
    last_solved: Instant | None
    last_solved_day: date | None
    abandoned: bool
    """Incomplete, and a later cycle has been started or its run archived."""

    @property
    def complete(self) -> bool:
        return self.solved == self.puzzle_count

    @property
    def accuracy(self) -> Accuracy:
        return Accuracy(self.first_try, self.solved)

    @property
    def duration_days(self) -> int | None:
        """Local days from the start to the last solve, both inclusive."""
        if self.last_solved_day is None:
            return None
        return max(1, (self.last_solved_day - self.start_day).days + 1)


@dataclass(frozen=True, slots=True)
class CycleComparison:
    """Cycle-over-cycle comparison of `later` against `earlier`."""

    earlier: CycleSummary
    later: CycleSummary
    common: int
    """Puzzles solved in both cycles; the per-puzzle lists below are drawn from these."""
    faster: tuple[int, ...]
    slower: tuple[int, ...]
    newly_first_try: tuple[int, ...]
    """First try in `later` but not in `earlier`."""
    lost_first_try: tuple[int, ...]
    """First try in `earlier` but not in `later`."""
    solve_time_ms_common: tuple[int, int]
    """Summed solve time over the common puzzles: (earlier, later)."""

    @property
    def solve_time_delta_ms(self) -> int:
        return self.later.solve_time_ms - self.earlier.solve_time_ms

    @property
    def accuracy_delta(self) -> float | None:
        before, after = self.earlier.accuracy.ratio, self.later.accuracy.ratio
        return None if before is None or after is None else after - before

    @property
    def duration_days_delta(self) -> int | None:
        before, after = self.earlier.duration_days, self.later.duration_days
        return None if before is None or after is None else after - before


# --- folding -----------------------------------------------------------------------------


@dataclass(slots=True)
class _Fold:
    presentations: list[tuple[Instant, int]] = field(default_factory=list)  # (shown, ms)
    wrong: list[tuple[Instant, str]] = field(default_factory=list)
    solves: list[Instant] = field(default_factory=list)


def _fold(events: Iterable[Event]) -> dict[int, _Fold]:
    """Group the puzzle events of *one cycle* (in log order) by puzzle index."""
    folds: dict[int, _Fold] = defaultdict(_Fold)
    shown: dict[int, Event] = {}
    last_ts: dict[int, int] = {}
    for event in events:
        assert event.puzzle_index is not None
        fold = folds[event.puzzle_index]
        if event.type is EventType.PUZZLE_SHOWN:
            shown[event.id] = event
            last_ts[event.id] = event.at.ts_ms
            continue
        assert event.shown_id is not None
        last_ts[event.shown_id] = event.at.ts_ms
        if event.type is EventType.MOVE_ATTEMPTED and not event.correct:
            assert event.move_uci is not None
            fold.wrong.append((event.at, event.move_uci))
        elif event.type is EventType.PUZZLE_SOLVED:
            fold.solves.append(event.at)
    for shown_id, event in shown.items():
        assert event.puzzle_index is not None
        duration = max(0, last_ts[shown_id] - event.at.ts_ms)
        folds[event.puzzle_index].presentations.append((event.at, duration))
    return dict(sorted(folds.items()))


def _stats(cycle: int, index: int, fold: _Fold) -> PuzzleCycleStats:
    return PuzzleCycleStats(
        puzzle_index=index,
        cycle=cycle,
        presentations=len(fold.presentations),
        first_solved=fold.solves[0] if fold.solves else None,
        wrong_moves=tuple(uci for _, uci in fold.wrong),
        solve_time_ms=sum(ms for _, ms in fold.presentations),
    )


def _by_cycle(events: Iterable[Event]) -> dict[int, list[Event]]:
    grouped: dict[int, list[Event]] = defaultdict(list)
    for event in events:
        grouped[event.cycle].append(event)
    return dict(sorted(grouped.items()))


def _resolve_cycle(store: EventStore, set_id: uuid.UUID, cycle: int | None) -> int:
    if cycle is not None:
        return cycle
    current = store.current_cycle(set_id)
    if current is None:
        raise NoCycleError(f"set {set_id} has no cycle yet")
    return current


# --- queries -----------------------------------------------------------------------------


def _cycle_info(event: Event) -> CycleInfo:
    assert event.data is not None
    program_cycle = event.data["program_cycle"]
    strategy = event.data["strategy"]
    planned = event.data.get("start_day")
    assert isinstance(program_cycle, int) and isinstance(strategy, Mapping)
    assert planned is None or isinstance(planned, str)
    start = date.fromisoformat(planned) if planned is not None else None
    return CycleInfo(event.cycle, program_cycle, event.at, strategy, start)


def cycles(store: EventStore, set_id: uuid.UUID) -> list[CycleInfo]:
    """Every cycle of the set, oldest first."""
    return [_cycle_info(e) for e in store.events(set_id, types=(EventType.CYCLE_STARTED,))]


def runs(
    store: EventStore, set_id: uuid.UUID, *, rollover_hour: int = DEFAULT_ROLLOVER_HOUR
) -> list[RunInfo]:
    """Every run of the set, oldest first (§5.4): each starts at a `cycle_started` with program
    cycle 1, or the first after a `run_archived`, and ends at the next such event or at
    `run_archived`. Of several `run_archived` after one run's start (a merged log, §5.4), the
    first ends it and the others are ignored."""
    groups: list[_RunGroup] = []
    for event in store.events(set_id, types=RUN_EVENT_TYPES):
        if event.type is EventType.RUN_ARCHIVED:
            if groups and groups[-1].archive is None:
                groups[-1].archive = event
            continue
        info = _cycle_info(event)
        if info.program_cycle == 1 or not groups or groups[-1].archive is not None:
            groups.append(_RunGroup(info.start_day(rollover_hour), event.at))
        groups[-1].cycles.append(info.cycle)
    runs = []
    for number, group in enumerate(groups, 1):
        archive = group.archive
        reason = None if archive is None or archive.data is None else archive.data.get("reason")
        runs.append(
            RunInfo(
                number,
                tuple(group.cycles),
                group.start_day,
                archive is not None or number < len(groups),
                group.started,
                None if archive is None else archive.at,
                reason if isinstance(reason, str) else None,
            )
        )
    return runs


@dataclass(slots=True)
class _RunGroup:
    start_day: date
    started: Instant
    cycles: list[int] = field(default_factory=list)
    archive: Event | None = None


def puzzle_stats(
    store: EventStore, set_id: uuid.UUID, cycle: int | None = None
) -> dict[int, PuzzleCycleStats]:
    """Per-puzzle stats for every puzzle with any event in the cycle (default: current)."""
    cycle = _resolve_cycle(store, set_id, cycle)
    events = store.events(set_id, cycle=cycle, types=PUZZLE_EVENT_TYPES)
    return {index: _stats(cycle, index, fold) for index, fold in _fold(events).items()}


def first_solves(
    store: EventStore, set_id: uuid.UUID, cycle: int | None = None
) -> dict[int, Instant]:
    """When each puzzle was first solved in the cycle (default: current)."""
    return store.first_solves(set_id, _resolve_cycle(store, set_id, cycle))


def progress_of(cycle: int, puzzle_count: int, solves: Mapping[int, Instant]) -> CycleProgress:
    """Solved count and next puzzle of a cycle from its `first_solves`."""
    next_index = next((i for i in range(puzzle_count) if i not in solves), None)
    return CycleProgress(cycle, puzzle_count, len(solves), next_index)


def cycle_progress(store: EventStore, set_id: uuid.UUID, cycle: int | None = None) -> CycleProgress:
    """Solved count and next puzzle of the cycle (default: current)."""
    puzzle_count = store.require_set(set_id).puzzle_count
    cycle = _resolve_cycle(store, set_id, cycle)
    return progress_of(cycle, puzzle_count, store.first_solves(set_id, cycle))


def accuracy(store: EventStore, set_id: uuid.UUID, cycle: int | None = None) -> Accuracy:
    """First-try accuracy of the cycle (default: current)."""
    stats = puzzle_stats(store, set_id, cycle).values()
    return Accuracy(sum(s.first_try for s in stats), sum(s.solved for s in stats))


def wrong_attempts(
    store: EventStore, set_id: uuid.UUID, cycle: int | None = None
) -> dict[int, int]:
    """Wrong attempts per puzzle in the cycle (default: current); puzzles with none omitted."""
    stats = puzzle_stats(store, set_id, cycle).values()
    return {s.puzzle_index: s.wrong_attempts for s in stats if s.wrong_attempts}


def solve_times(store: EventStore, set_id: uuid.UUID, cycle: int | None = None) -> dict[int, int]:
    """Solve time in ms per presented puzzle in the cycle (default: current)."""
    return {s.puzzle_index: s.solve_time_ms for s in puzzle_stats(store, set_id, cycle).values()}


def daily_progress(
    store: EventStore,
    set_id: uuid.UUID,
    cycle: int | None = None,
    *,
    rollover_hour: int = DEFAULT_ROLLOVER_HOUR,
) -> list[DayProgress]:
    """Activity per local day, oldest first; only days with activity are listed.

    With `cycle=None` all cycles are combined (a puzzle solved in two cycles counts twice).
    """
    events = store.events(set_id, cycle=cycle, types=PUZZLE_EVENT_TYPES)
    days: dict[date, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for cycle_events in _by_cycle(events).values():
        for fold in _fold(cycle_events).values():
            if fold.solves:
                day = days[fold.solves[0].local_day(rollover_hour)]
                day[0] += 1
                day[1] += not fold.wrong
            for at, _ in fold.wrong:
                days[at.local_day(rollover_hour)][2] += 1
            for at, ms in fold.presentations:
                days[at.local_day(rollover_hour)][3] += ms
    return [DayProgress(day, *counts) for day, counts in sorted(days.items())]


def puzzle_history(
    store: EventStore, set_id: uuid.UUID, puzzle_index: int
) -> list[PuzzleCycleStats]:
    """One puzzle across cycles, oldest first; cycles where it never appeared are omitted."""
    events = store.events(set_id, puzzle_index=puzzle_index, types=PUZZLE_EVENT_TYPES)
    return [
        _stats(cycle, puzzle_index, _fold(cycle_events)[puzzle_index])
        for cycle, cycle_events in _by_cycle(events).items()
    ]


def puzzle_histories(store: EventStore, set_id: uuid.UUID) -> dict[int, list[PuzzleCycleStats]]:
    """`puzzle_history` of every puzzle with any event, from one read of the log."""
    histories: dict[int, list[PuzzleCycleStats]] = defaultdict(list)
    for cycle, cycle_events in _by_cycle(store.events(set_id, types=PUZZLE_EVENT_TYPES)).items():
        for index, fold in _fold(cycle_events).items():
            histories[index].append(_stats(cycle, index, fold))
    return dict(sorted(histories.items()))


def cycle_summaries(
    store: EventStore, set_id: uuid.UUID, *, rollover_hour: int = DEFAULT_ROLLOVER_HOUR
) -> list[CycleSummary]:
    """A summary of every cycle of the set, oldest first."""
    puzzle_count = store.require_set(set_id).puzzle_count
    infos = cycles(store, set_id)
    by_cycle = _by_cycle(store.events(set_id, types=PUZZLE_EVENT_TYPES))
    archived = store.run_archived(set_id)
    summaries = []
    for info in infos:
        events = by_cycle.get(info.cycle, [])
        stats = [_stats(info.cycle, i, fold) for i, fold in _fold(events).items()]
        solves = [e.at for e in events if e.type is EventType.PUZZLE_SOLVED]
        last_solved = solves[-1] if solves else None
        solved = sum(s.solved for s in stats)
        summaries.append(
            CycleSummary(
                cycle=info.cycle,
                program_cycle=info.program_cycle,
                started=info.started,
                start_day=info.start_day(rollover_hour),
                puzzle_count=puzzle_count,
                solved=solved,
                first_try=sum(s.first_try for s in stats),
                wrong_attempts=sum(s.wrong_attempts for s in stats),
                solve_time_ms=sum(s.solve_time_ms for s in stats),
                last_solved=last_solved,
                last_solved_day=last_solved.local_day(rollover_hour) if last_solved else None,
                abandoned=solved < puzzle_count and (info.cycle != infos[-1].cycle or archived),
            )
        )
    return summaries


def cycle_summary(
    store: EventStore,
    set_id: uuid.UUID,
    cycle: int | None = None,
    *,
    rollover_hour: int = DEFAULT_ROLLOVER_HOUR,
) -> CycleSummary:
    """Summary of one cycle (default: current)."""
    cycle = _resolve_cycle(store, set_id, cycle)
    for summary in cycle_summaries(store, set_id, rollover_hour=rollover_hour):
        if summary.cycle == cycle:
            return summary
    raise NoCycleError(f"set {set_id} has no cycle {cycle}")


def compare_cycles(
    store: EventStore,
    set_id: uuid.UUID,
    earlier: int,
    later: int,
    *,
    rollover_hour: int = DEFAULT_ROLLOVER_HOUR,
) -> CycleComparison:
    """Compare two cycles overall and puzzle by puzzle."""
    summaries = {s.cycle: s for s in cycle_summaries(store, set_id, rollover_hour=rollover_hour)}
    for cycle in (earlier, later):
        if cycle not in summaries:
            raise NoCycleError(f"set {set_id} has no cycle {cycle}")
    before = {i: s for i, s in puzzle_stats(store, set_id, earlier).items() if s.solved}
    after = {i: s for i, s in puzzle_stats(store, set_id, later).items() if s.solved}
    common = sorted(before.keys() & after.keys())
    return CycleComparison(
        earlier=summaries[earlier],
        later=summaries[later],
        common=len(common),
        faster=tuple(i for i in common if after[i].solve_time_ms < before[i].solve_time_ms),
        slower=tuple(i for i in common if after[i].solve_time_ms > before[i].solve_time_ms),
        newly_first_try=tuple(i for i in common if after[i].first_try and not before[i].first_try),
        lost_first_try=tuple(i for i in common if before[i].first_try and not after[i].first_try),
        solve_time_ms_common=(
            sum(before[i].solve_time_ms for i in common),
            sum(after[i].solve_time_ms for i in common),
        ),
    )

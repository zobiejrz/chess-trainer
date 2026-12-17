"""Training on one set: which puzzle comes next, cycle and daily progress, and the set's
training streak. See SPEC.md §5.5, §6, §7.

Puzzles are presented strictly in set order: the next one is the lowest index not yet solved in
the current cycle (§5.5). The daily quota is a target, not a gate (§6.4). Reaching it is
celebrated once per local day per set, recorded as a `goal_reached` event (§5.4, §8). The first
wrong move or hint of each presentation also appends the puzzle's `missed` row, a mistake to
correct (§5.4 *Mistakes*), through the solvers' `MissRecorder`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date

from chess_trainer import chesscore
from chess_trainer.clock import Clock
from chess_trainer.scheduling import (
    CycleManager,
    CycleState,
    DailyQuota,
    Plan,
    Run,
    ScheduleStrategy,
)
from chess_trainer.setfile import PuzzleSet, Section
from chess_trainer.solving.solver import PuzzleSolver
from chess_trainer.stats.streak import Streak, training_streak
from chess_trainer.storage import ArchiveReason, Event, EventStore, EventType, queries


@dataclass(frozen=True, slots=True)
class TrainingStatus:
    """What the panel shows about the set: its cycle and today's progress."""

    cycle: CycleState | None
    """The active run's current cycle; `None` without an active run."""
    quota: DailyQuota | None
    """`None` without a cycle."""
    has_history: bool = False
    """Any cycle was ever started (in this run or an ended one)."""
    finished: bool = False
    """The latest run ended by completing its plan (§6.2); then `cycle` is `None`."""

    @property
    def can_start_cycle(self) -> bool:
        """The current cycle is complete and the plan has more: the next one may start (§6.2:
        never automatically). Without an active run a new run is planned instead (§8)."""
        return self.cycle is not None and self.cycle.complete

    @property
    def needs_plan(self) -> bool:
        """No active run: the set is started by planning a run (§8)."""
        return self.cycle is None

    @property
    def not_started(self) -> bool:
        """The run is planned to start after today."""
        return (
            self.cycle is not None
            and self.quota is not None
            and self.quota.day < self.cycle.start_day
        )

    @property
    def cycle_day(self) -> int | None:
        """Today's 1-based local day of the current cycle (its start day is day 1, §6.1)."""
        if self.cycle is None or self.quota is None:
            return None
        return (self.quota.day - self.cycle.start_day).days + 1


@dataclass(frozen=True, slots=True)
class DailyGoal:
    """Today's figures at the moment the daily quota was reached (§8)."""

    day: date
    quota: int
    solved: int
    """Puzzles first solved today in the current cycle."""
    first_try: int
    """Of `solved`, those solved without a wrong move."""
    solve_time_ms: int
    """Time spent today on the cycle's puzzles."""
    status: TrainingStatus

    @property
    def accuracy(self) -> float | None:
        """First-try accuracy today; `None` before anything is solved."""
        return self.first_try / self.solved if self.solved else None


@dataclass(frozen=True, slots=True)
class PuzzleLocation:
    """Where a puzzle sits in its set, for display (indices are 0-based)."""

    index: int
    count: int
    section: Section
    index_in_section: int
    tier: str


def locate(puzzle_set: PuzzleSet, puzzle_index: int) -> PuzzleLocation:
    """Where puzzle `puzzle_index` sits in `puzzle_set`."""
    section, within = puzzle_set.section_of(puzzle_index)
    return PuzzleLocation(
        index=puzzle_index,
        count=len(puzzle_set.puzzles),
        section=section,
        index_in_section=within,
        tier=puzzle_set.tiers[section.tier_index],
    )


class MissRecorder:
    """The event store as one training presentation's recorder: its first wrong move or hint
    also appends the puzzle's `missed` row, in the same transaction (§5.4 *Mistakes*), so each
    presentation with a mistake records exactly one."""

    def __init__(self, store: EventStore) -> None:
        self._store = store
        self._missed = False

    def record_puzzle_shown(self, set_id: uuid.UUID, puzzle_index: int) -> Event:
        return self._store.record_puzzle_shown(set_id, puzzle_index)

    def record_move(
        self,
        shown_id: int,
        ply: int,
        move: chesscore.Move | str,
        correct: bool,
        *,
        solves: bool = False,
        hint: int | None = None,
        shift_ms: int = 0,
    ) -> tuple[Event, ...]:
        miss = not correct and not self._missed
        events = self._store.record_move(
            shown_id, ply, move, correct, solves=solves, hint=hint, shift_ms=shift_ms, miss=miss
        )
        self._missed = self._missed or miss
        return events


class Trainer:
    """Cycle control and puzzle selection for one loaded set."""

    def __init__(self, store: EventStore, cycles: CycleManager, puzzle_set: PuzzleSet) -> None:
        self._store = store
        self._cycles = cycles
        self.puzzle_set = puzzle_set

    @property
    def set_id(self) -> uuid.UUID:
        return self.puzzle_set.set_id

    @property
    def clock(self) -> Clock:
        """The event log's clock; solve times are measured against it."""
        return self._store.clock

    def status(self) -> TrainingStatus:
        cycle, quota = self._cycles.status(self.set_id)
        history = cycle is not None or self._store.current_cycle(self.set_id) is not None
        finished = cycle is None and history and self._cycles.finished(self.set_id)
        return TrainingStatus(cycle, quota, history, finished)

    def streak(self) -> Streak:
        """The set's training streak over every cycle and run (§5.5). Not part of `status()`,
        which is read far more often: the streak reads the whole set."""
        return training_streak(self._store, self.set_id)

    def status_day(self) -> date:
        """Today's local day (§6.1), e.g. the earliest start day of a new plan."""
        return self._cycles.today()

    def start_run(self, plan: Plan) -> CycleState:
        """Start a new run from `plan` (§6.2); raises `RunInProgressError` while one is active."""
        return self._cycles.start_run(self.set_id, plan)

    def archive_run(self, reason: ArchiveReason) -> None:
        """End the active run: deleted, or its set removed; it stays in the history (§8)."""
        self._cycles.archive_run(self.set_id, reason)

    def change_plan(self, strategy: ScheduleStrategy) -> CycleState | None:
        """Use `strategy` for the current and the remaining cycles of the active run (§6.4);
        `None` when it ended the run (its complete current cycle is now its last, §6.2)."""
        return self._cycles.change_schedule(self.set_id, strategy)

    def runs(self) -> list[Run]:
        return self._cycles.runs(self.set_id)

    def start_cycle(self) -> CycleState:
        """Start cycle 1, or the run's next cycle, with the current strategy (§5.4, §6.2).

        Raises `CycleInProgressError` while the current cycle is incomplete.
        """
        return self._cycles.start_cycle(self.set_id)

    def next_solver(self) -> PuzzleSolver | None:
        """A solver for the next unsolved puzzle; `None` without a cycle or once it is complete.

        Nothing is recorded until the solver's `mark_shown`; its first wrong move or hint is a
        mistake to correct (§5.4 *Mistakes*).
        """
        cycle = self._cycles.state(self.set_id)
        if cycle is None or cycle.next_index is None:
            return None
        index = cycle.next_index
        puzzle = self.puzzle_set.puzzles[index]
        return PuzzleSolver(MissRecorder(self._store), self.set_id, index, puzzle)

    def goal_reached_today(self) -> bool:
        """Whether today's goal for this set has already been celebrated (any cycle)."""
        today = self._cycles.today()
        rollover = self._cycles.rollover_hour
        return any(
            event.at.local_day(rollover) == today
            for event in self._store.events(self.set_id, types=(EventType.GOAL_REACHED,))
        )

    def check_daily_goal(self) -> DailyGoal | None:
        """Call after each solve: the first time on a local day that this set's quota is met
        (a quota of at least one), record `goal_reached` and return today's figures; else
        `None`. So the celebration happens at most once per day per set (§8)."""
        status = self.status()
        quota = status.quota
        if status.cycle is None or quota is None or quota.quota < 1 or not quota.met:
            return None
        if self.goal_reached_today():
            return None
        self._store.record_goal_reached(self.set_id, quota.quota, quota.solved_today)
        rollover = self._cycles.rollover_hour
        days = queries.daily_progress(
            self._store, self.set_id, status.cycle.cycle, rollover_hour=rollover
        )
        today = next((day for day in days if day.day == quota.day), None)
        return DailyGoal(
            day=quota.day,
            quota=quota.quota,
            solved=quota.solved_today,
            first_try=today.first_try if today is not None else 0,
            solve_time_ms=today.solve_time_ms if today is not None else 0,
            status=status,
        )

    def locate(self, puzzle_index: int) -> PuzzleLocation:
        return locate(self.puzzle_set, puzzle_index)

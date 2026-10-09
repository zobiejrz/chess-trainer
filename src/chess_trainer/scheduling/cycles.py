"""Cycle state projection, cycle control and the daily quota. See SPEC.md §6.2 and §6.4.

`CycleManager` is the only code that writes `cycle_started` / `schedule_changed` /
`run_archived`. "Today" comes from the event store's injected clock, shifted by the rollover hour
(§6.1). A run starts from a plan (strategy and start day); archiving it ends it and keeps its
history as a previous run.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

from chess_trainer.clock import DEFAULT_ROLLOVER_HOUR, Instant, check_rollover_hour
from chess_trainer.scheduling.plan import MAX_START_AHEAD_DAYS, Plan
from chess_trainer.scheduling.strategies import (
    QuotaContext,
    ScheduleStrategy,
    StrategyConfigError,
    default_strategy,
    strategy_from_config,
)
from chess_trainer.storage import queries
from chess_trainer.storage.events import (
    SCHEDULE_EVENT_TYPES,
    EventStore,
    EventType,
    NoCycleError,
)


class CycleInProgressError(Exception):
    """The current cycle is incomplete; starting a new one needs an explicit abandon."""


class RunInProgressError(Exception):
    """The set has an active run; archive it before planning a new one."""


class PlanError(ValueError):
    """A plan's start day is out of range (§8: today up to a year ahead)."""


@dataclass(frozen=True, slots=True)
class CycleState:
    """The current cycle of a set, projected from events (§6.2)."""

    set_id: uuid.UUID
    cycle: int
    program_cycle: int
    strategy: ScheduleStrategy
    """From `cycle_started`, overridden by any later `schedule_changed`."""
    started: Instant
    start_day: date
    puzzle_count: int
    solved: int
    next_index: int | None
    """Lowest unsolved index; `None` when the cycle is complete."""

    @property
    def complete(self) -> bool:
        return self.next_index is None

    @property
    def length_days(self) -> int:
        return self.strategy.cycle_length_days(self.program_cycle, self.puzzle_count)

    @property
    def deadline_day(self) -> date:
        return self.start_day + timedelta(days=self.length_days - 1)

    @property
    def program_complete(self) -> bool:
        """The last planned cycle is complete (the user may still continue, §6.3)."""
        planned = self.strategy.planned_cycles
        return planned is not None and self.program_cycle >= planned and self.complete


@dataclass(frozen=True, slots=True)
class DailyQuota:
    """Today's target for the current cycle (§6.4)."""

    day: date
    quota: int
    solved_today: int
    """Puzzles first solved today in this cycle."""
    remaining_at_start: int
    remaining_days: int
    deadline_day: date

    @property
    def left(self) -> int:
        return max(0, self.quota - self.solved_today)

    @property
    def met(self) -> bool:
        return self.solved_today >= self.quota


def _strategy(data: Mapping[str, object] | None) -> ScheduleStrategy:
    config = None if data is None else data.get("strategy")
    if not isinstance(config, Mapping):
        raise StrategyConfigError(f"event has no strategy config: {data!r}")
    return strategy_from_config(config)


class CycleManager:
    """Cycle control and schedule projection for every set in one event store."""

    def __init__(self, store: EventStore, *, rollover_hour: int = DEFAULT_ROLLOVER_HOUR) -> None:
        self._store = store
        self.rollover_hour = rollover_hour

    @property
    def rollover_hour(self) -> int:
        return self._rollover_hour

    @rollover_hour.setter
    def rollover_hour(self, value: int) -> None:
        # Changing it re-derives every local day; nothing is stored per day (§6.1).
        self._rollover_hour = check_rollover_hour(value)

    def today(self) -> date:
        return self._store.clock.now().local_day(self._rollover_hour)

    def state(self, set_id: uuid.UUID) -> CycleState | None:
        """The current cycle of the active run, or `None` without one (no run yet, or the
        last one archived)."""
        found = self._state(set_id)
        return None if found is None else found[0]

    def status(self, set_id: uuid.UUID) -> tuple[CycleState | None, DailyQuota | None]:
        """`state` and, with a cycle, `daily_quota`, reading the log once for both."""
        found = self._state(set_id)
        if found is None:
            return None, None
        return found[0], self._quota(*found)

    def _state(self, set_id: uuid.UUID) -> tuple[CycleState, Mapping[int, Instant]] | None:
        """The current cycle's state and its first solves (which the quota needs too)."""
        cycle = self._store.active_cycle(set_id)
        if cycle is None:
            return None
        events = self._store.events(set_id, cycle=cycle, types=SCHEDULE_EVENT_TYPES)
        started = events[0]
        assert started.type is EventType.CYCLE_STARTED and started.data is not None
        program_cycle = started.data["program_cycle"]
        assert isinstance(program_cycle, int)
        planned = started.data.get("start_day")
        assert planned is None or isinstance(planned, str)
        solves = self._store.first_solves(set_id, cycle)
        progress = queries.progress_of(cycle, self._store.require_set(set_id).puzzle_count, solves)
        state = CycleState(
            set_id=set_id,
            cycle=cycle,
            program_cycle=program_cycle,
            strategy=_strategy(events[-1].data),
            started=started.at,
            start_day=(
                date.fromisoformat(planned)
                if planned is not None
                else started.at.local_day(self._rollover_hour)
            ),
            puzzle_count=progress.puzzle_count,
            solved=progress.solved,
            next_index=progress.next_index,
        )
        return state, solves

    def start_cycle(
        self,
        set_id: uuid.UUID,
        *,
        strategy: ScheduleStrategy | None = None,
        restart_program: bool = False,
        abandon: bool = False,
        start_day: date | None = None,
    ) -> CycleState:
        """Start the next cycle of a set (§5.4, §6.2); never happens automatically.

        Without an active run this starts a new run at program cycle 1, planned to begin on
        `start_day` (default: today). `strategy` defaults to the current one (the book's halving
        for a new run). The program position advances by one unless `restart_program`. If the
        current cycle is incomplete, `abandon=True` is required, otherwise
        `CycleInProgressError` is raised.
        """
        current = self.state(set_id)
        if current is not None and start_day is not None:
            raise PlanError("only a new run has a planned start day")
        if current is None:
            program_cycle = 1
            strategy = strategy or default_strategy()
            self._check_start_day(start_day)
        else:
            if not current.complete and not abandon:
                raise CycleInProgressError(
                    f"cycle {current.cycle} has {current.puzzle_count - current.solved} "
                    "unsolved puzzles; abandon it to start a new one"
                )
            program_cycle = 1 if restart_program else current.program_cycle + 1
            strategy = strategy or current.strategy
        self._store.record_cycle_started(
            set_id, program_cycle, strategy.to_config(), start_day=start_day
        )
        state = self.state(set_id)
        assert state is not None
        return state

    def start_run(self, set_id: uuid.UUID, plan: Plan) -> CycleState:
        """Start a new run from `plan`: cycle 1 with its strategy and start day (§6.2).

        Raises `RunInProgressError` while a run is active (archive it first).
        """
        if self.state(set_id) is not None:
            raise RunInProgressError(f"set {set_id} has an active run; archive it first")
        return self.start_cycle(set_id, strategy=plan.strategy, start_day=plan.start_day)

    def archive_run(self, set_id: uuid.UUID) -> None:
        """End the active run; its cycles stay in the history as a previous run (§5.4)."""
        self._store.record_run_archived(set_id)

    def runs(self, set_id: uuid.UUID) -> list[queries.RunInfo]:
        return queries.runs(self._store, set_id, rollover_hour=self._rollover_hour)

    def _check_start_day(self, start_day: date | None) -> None:
        if start_day is None:
            return
        today = self.today()
        latest = today + timedelta(days=MAX_START_AHEAD_DAYS)
        if not today <= start_day <= latest:
            raise PlanError(f"a run starts between {today} and {latest}: {start_day}")

    def change_schedule(self, set_id: uuid.UUID, strategy: ScheduleStrategy) -> CycleState:
        """Replace the current cycle's strategy from today on (§6.4)."""
        self._store.record_schedule_changed(set_id, strategy.to_config())
        state = self.state(set_id)
        assert state is not None
        return state

    def daily_quota(self, set_id: uuid.UUID) -> DailyQuota:
        """Today's quota and progress for the current cycle; raises `NoCycleError` if none.

        The quota depends only on what was solved before today, so it stays fixed while the
        user solves during the day; a schedule change recomputes it at once.
        """
        found = self._state(set_id)
        if found is None:
            raise NoCycleError(f"set {set_id} has no cycle yet")
        return self._quota(*found)

    def _quota(self, state: CycleState, solves: Mapping[int, Instant]) -> DailyQuota:
        today = self.today()
        solve_days = [at.local_day(self._rollover_hour) for at in solves.values()]
        solved_today = solve_days.count(today)
        remaining = state.puzzle_count - len(solve_days) + solved_today
        remaining_days = max(1, (state.deadline_day - today).days + 1)
        if today < state.start_day:  # planned to start later: nothing is due yet (§6.4)
            return DailyQuota(
                day=today,
                quota=0,
                solved_today=solved_today,
                remaining_at_start=remaining,
                remaining_days=remaining_days,
                deadline_day=state.deadline_day,
            )
        ctx = QuotaContext(
            today=today,
            deadline_day=state.deadline_day,
            remaining=remaining,
            remaining_days=remaining_days,
            puzzle_count=state.puzzle_count,
            program_cycle=state.program_cycle,
        )
        return DailyQuota(
            day=today,
            quota=max(0, state.strategy.daily_quota(ctx)),
            solved_today=solved_today,
            remaining_at_start=remaining,
            remaining_days=remaining_days,
            deadline_day=state.deadline_day,
        )

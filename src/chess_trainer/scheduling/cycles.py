"""Cycle state projection, cycle control and the daily quota. See SPEC.md §6.2 and §6.4.

`CycleManager` is the only code that writes `cycle_started` / `schedule_changed` /
`run_archived`, and deletes runs. "Today" comes from the event store's injected clock, shifted by
the rollover hour (§6.1). A run starts from a plan (strategy and start day) and ends when its last
planned cycle is complete (derived, nothing is written) or when it is archived: deleted by the
user or its set removed. An ended run stays in the history until the user deletes it there.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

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
    ArchiveReason,
    EventStore,
    EventType,
    NoCycleError,
)


class CycleInProgressError(Exception):
    """The current cycle is incomplete; starting a new one needs an explicit abandon."""


class RunInProgressError(Exception):
    """The set has an active run; archive it before planning a new one (or deleting it)."""


class PlanError(ValueError):
    """A plan that cannot be recorded: its start day is out of range (§8: today up to a year
    ahead), or an edit drops cycles the run has already reached (§8)."""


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
        """The last planned cycle is complete: the run has ended (§6.2)."""
        return self.program_cycle >= self.strategy.planned_cycles and self.complete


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


class RunStatus(StrEnum):
    """Where a run stands (§5.4, §6.2)."""

    ACTIVE = "active"
    COMPLETED = "completed"
    """Its last planned cycle is complete."""
    DELETED = "deleted"
    """The user deleted it (or, before reasons were recorded, restarted the set)."""
    SET_REMOVED = "set_removed"
    """The user removed its set from the app."""


@dataclass(frozen=True, slots=True)
class Run:
    """A run of a set with how it stands (§5.4)."""

    info: queries.RunInfo
    status: RunStatus
    planned_cycles: int
    """From the strategy of its last cycle."""
    completed_cycles: int
    ended: Instant | None
    """When it ended: archived, or its last cycle's last first solve; `None` while active."""

    @property
    def number(self) -> int:
        return self.info.number

    @property
    def cycles(self) -> tuple[int, ...]:
        return self.info.cycles

    @property
    def started(self) -> Instant:
        return self.info.started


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
        last one archived or completed)."""
        found = self._state(set_id)
        return None if found is None else found[0]

    def finished(self, set_id: uuid.UUID) -> bool:
        """Whether the set's latest run ended by completing its last planned cycle (§6.2)."""
        found = self._current(set_id)
        return found is not None and self._completed(found[0])

    def status(self, set_id: uuid.UUID) -> tuple[CycleState | None, DailyQuota | None]:
        """`state` and, with a cycle, `daily_quota`, reading the log once for both."""
        found = self._state(set_id)
        if found is None:
            return None, None
        return found[0], self._quota(*found)

    def _state(self, set_id: uuid.UUID) -> tuple[CycleState, Mapping[int, Instant]] | None:
        """The active run's current cycle and its first solves (which the quota needs too)."""
        found = self._current(set_id)
        if found is None or self._completed(found[0]):
            return None
        return found

    def _completed(self, state: CycleState) -> bool:
        """Whether `state`'s run has completed its plan: a cycle at or past its last planned
        one is complete (§5.4). That may be an earlier cycle than the current one: cycles past
        the plan were possible before plans ended (§6.3), and in a merged log a run's program
        cycles can fall: two devices' runs interleave in log order, or one device's run start
        is dropped and its cycles join the other's run (§5.4 *Merged logs*)."""
        planned = state.strategy.planned_cycles
        if state.program_cycle >= planned and state.complete:
            return True
        run = set(queries.runs(self._store, state.set_id)[-1].cycles)
        count = state.puzzle_count
        return any(
            len(self._store.first_solves(state.set_id, info.cycle)) >= count
            for info in queries.cycles(self._store, state.set_id)
            if info.cycle in run and info.cycle != state.cycle and info.program_cycle >= planned
        )

    def _current(self, set_id: uuid.UUID) -> tuple[CycleState, Mapping[int, Instant]] | None:
        """The latest cycle of an unarchived run (completed or not) and its first solves."""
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
        for a new run). The program position advances by one. If the current cycle is
        incomplete, `CycleInProgressError` is raised.

        `abandon` and `restart_program` are test-only; the app never passes them (there is no
        abandoning a cycle and no restarting a run, §6.2). Tests use them to build histories
        older versions wrote: `abandon=True` starts the next cycle over an incomplete one, and
        `restart_program=True` writes program cycle 1 without a `run_archived`, which readers
        treat as a new run with the old one archived (§5.4).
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

    def archive_run(self, set_id: uuid.UUID, reason: ArchiveReason) -> None:
        """End the active run; its cycles stay in the history as an ended run (§5.4)."""
        self._store.record_run_archived(set_id, reason)

    def runs(self, set_id: uuid.UUID) -> list[Run]:
        """Every run of the set with how it stands, oldest first."""
        infos = queries.runs(self._store, set_id, rollover_hour=self._rollover_hour)
        if not infos:
            return []
        count = self._store.require_set(set_id).puzzle_count
        cycle_infos = {info.cycle: info for info in queries.cycles(self._store, set_id)}
        runs = []
        for info in infos:
            last = info.cycles[-1]
            schedule = self._store.events(set_id, cycle=last, types=SCHEDULE_EVENT_TYPES)
            planned = _strategy(schedule[-1].data).planned_cycles
            solves = {cycle: self._store.first_solves(set_id, cycle) for cycle in info.cycles}
            complete = [cycle for cycle in info.cycles if len(solves[cycle]) >= count]
            finishing = [cycle for cycle in complete if cycle_infos[cycle].program_cycle >= planned]
            if info.archive_reason == ArchiveReason.SET_REMOVED:
                status = RunStatus.SET_REMOVED
            elif finishing:
                status = RunStatus.COMPLETED
            elif info.archived:
                status = RunStatus.DELETED
            else:
                status = RunStatus.ACTIVE
            ended = info.archived_at
            if ended is None and status is not RunStatus.ACTIVE:
                cycle = finishing[0] if finishing else last
                times = [*solves[cycle].values()] or [info.started]
                ended = times[-1]  # the last first solve in log order (§5.4)
            runs.append(Run(info, status, planned, len(complete), ended))
        return runs

    def delete_run(self, set_id: uuid.UUID, number: int) -> None:
        """Permanently delete ended run `number` of the set and all its events (§5.1, §8).

        Raises `RunInProgressError` for the active run and `ValueError` for an unknown one."""
        runs = self.runs(set_id)
        if not 1 <= number <= len(runs):
            raise ValueError(f"set {set_id} has no run {number}")
        run = runs[number - 1]
        if run.status is RunStatus.ACTIVE:
            raise RunInProgressError(f"run {number} of set {set_id} is still active")
        before = runs[number - 2] if number >= 2 else None
        # A run ended only by the deleted one starting would become active again (§5.4).
        archive_previous = (
            number == len(runs)
            and before is not None
            and before.status is RunStatus.DELETED
            and before.info.archived_at is None
        )
        self._store.delete_run(set_id, run.cycles, archive_previous=archive_previous)

    def _check_start_day(self, start_day: date | None) -> None:
        if start_day is None:
            return
        today = self.today()
        latest = today + timedelta(days=MAX_START_AHEAD_DAYS)
        if not today <= start_day <= latest:
            raise PlanError(f"a run starts between {today} and {latest}: {start_day}")

    def change_schedule(self, set_id: uuid.UUID, strategy: ScheduleStrategy) -> CycleState | None:
        """Replace the current cycle's strategy from today on (§6.2, §6.4).

        Returns the current cycle, or `None` when the new plan ended the run: its current
        cycle is complete and now the last planned one, so the run is completed (§6.2).
        Raises `PlanError` for a plan with fewer cycles than the current one's number."""
        found = self._state(set_id)
        if found is not None and strategy.planned_cycles < found[0].program_cycle:
            raise PlanError(
                f"a plan of {strategy.planned_cycles} cycles cannot replace the plan of a run "
                f"in cycle {found[0].program_cycle}"
            )
        self._store.record_schedule_changed(set_id, strategy.to_config())
        return self.state(set_id)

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

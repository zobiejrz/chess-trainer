import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

from chess_trainer.clock import ManualClock
from chess_trainer.scheduling import (
    CustomStrategy,
    CycleInProgressError,
    CycleManager,
    CycleState,
    DailyQuota,
    FixedDaysStrategy,
    FixedPerDayStrategy,
    HalvingStrategy,
    PlanError,
    RunStatus,
    StrategyConfigError,
)
from chess_trainer.storage import (
    ArchiveReason,
    EventStore,
    EventType,
    NoCycleError,
    UnknownSetError,
    queries,
)

OCT_3 = date(2026, 10, 3)


@pytest.fixture
def manager(store: EventStore) -> CycleManager:
    return CycleManager(store)


def solve(store: EventStore, set_id: uuid.UUID, *indices: int) -> None:
    for index in indices:
        shown = store.record_puzzle_shown(set_id, index)
        store.record_move(shown.id, 0, "a2a3", True, solves=True)


def solve_next(store: EventStore, set_id: uuid.UUID, count: int) -> None:
    for _ in range(count):
        next_index = queries.cycle_progress(store, set_id).next_index
        assert next_index is not None
        solve(store, set_id, next_index)


def current(manager: CycleManager, set_id: uuid.UUID) -> CycleState:
    state = manager.state(set_id)
    assert state is not None
    return state


def quota(manager: CycleManager, set_id: uuid.UUID) -> tuple[int, int, int]:
    """(quota, solved today, remaining days)."""
    q = manager.daily_quota(set_id)
    return q.quota, q.solved_today, q.remaining_days


# --- cycle state ---------------------------------------------------------------------------


def test_no_cycle(manager: CycleManager, set_id: uuid.UUID) -> None:
    assert manager.state(set_id) is None
    with pytest.raises(NoCycleError):
        manager.daily_quota(set_id)
    with pytest.raises(NoCycleError):
        manager.change_schedule(set_id, HalvingStrategy())


def test_unknown_set(manager: CycleManager) -> None:
    with pytest.raises(UnknownSetError):
        manager.start_cycle(uuid.uuid4())


def test_first_cycle(manager: CycleManager, set_id: uuid.UUID, clock: ManualClock) -> None:
    state = manager.start_cycle(set_id)
    assert (state.set_id, state.cycle, state.program_cycle) == (set_id, 1, 1)
    assert state.strategy == HalvingStrategy()
    assert state.started == clock.now()
    assert state.start_day == OCT_3
    assert state.length_days == 28
    assert state.deadline_day == OCT_3 + timedelta(days=27)
    assert (state.puzzle_count, state.solved, state.next_index) == (10, 0, 0)
    assert not state.complete and not state.program_complete
    assert manager.state(set_id) == state


def test_start_day_uses_rollover(
    manager: CycleManager, set_id: uuid.UUID, clock: ManualClock
) -> None:
    clock.advance(hours=14)  # 02:00 on 4 October
    state = manager.start_cycle(set_id)
    assert state.start_day == OCT_3
    manager.rollover_hour = 0
    assert current(manager, set_id).start_day == OCT_3 + timedelta(days=1)


def test_invalid_rollover(store: EventStore) -> None:
    with pytest.raises(ValueError):
        CycleManager(store, rollover_hour=24)


def test_progress_in_state(manager: CycleManager, store: EventStore, set_id: uuid.UUID) -> None:
    manager.start_cycle(set_id)
    solve(store, set_id, 0, 1, 2)
    state = manager.state(set_id)
    assert state is not None
    assert (state.solved, state.next_index) == (3, 3)


def test_cannot_start_over_an_incomplete_cycle(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_cycle(set_id)
    solve(store, set_id, 0)
    with pytest.raises(CycleInProgressError, match="9 unsolved"):
        manager.start_cycle(set_id)
    assert store.current_cycle(set_id) == 1


def test_abandon(manager: CycleManager, store: EventStore, set_id: uuid.UUID) -> None:
    manager.start_cycle(set_id)
    solve(store, set_id, 0)
    state = manager.start_cycle(set_id, abandon=True)
    assert (state.cycle, state.program_cycle, state.solved) == (2, 2, 0)
    first, _ = queries.cycle_summaries(store, set_id)
    assert first.abandoned


def test_next_cycle_after_completion(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    manager.start_cycle(set_id, strategy=CustomStrategy((5, 3)))
    solve(store, set_id, *range(10))
    assert current(manager, set_id).complete
    clock.advance(days=2)  # rest days are fine; nothing starts automatically
    assert current(manager, set_id).cycle == 1
    state = manager.start_cycle(set_id)
    assert (state.cycle, state.program_cycle) == (2, 2)
    assert state.strategy == CustomStrategy((5, 3))  # carried over
    assert state.start_day == OCT_3 + timedelta(days=2)
    assert state.length_days == 3


def test_restart_program_and_new_strategy(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_cycle(set_id)
    solve(store, set_id, *range(10))
    manager.start_cycle(set_id)
    solve(store, set_id, *range(10))
    state = manager.start_cycle(set_id, restart_program=True, strategy=FixedDaysStrategy(9))
    assert (state.cycle, state.program_cycle, state.length_days) == (3, 1, 9)
    assert state.strategy == FixedDaysStrategy(9)


def test_program_complete(manager: CycleManager, store: EventStore, set_id: uuid.UUID) -> None:
    manager.start_cycle(set_id, strategy=CustomStrategy((2, 1)))
    solve(store, set_id, *range(10))
    assert not current(manager, set_id).program_complete
    manager.start_cycle(set_id)
    solve(store, set_id, *range(9))
    assert not current(manager, set_id).program_complete
    solve(store, set_id, 9)
    assert manager.state(set_id) is None  # the run has ended (§6.2)
    assert manager.finished(set_id)
    state = manager.start_cycle(set_id)  # a new run, not a third cycle
    assert (state.program_cycle, state.cycle) == (1, 3)
    assert not manager.finished(set_id)


def test_a_legacy_run_past_its_plan_has_ended(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    """Continuing past the plan was allowed before plans ended (§6.3): such a run is done."""
    manager.start_cycle(set_id, strategy=CustomStrategy((2,)))
    solve(store, set_id, *range(10))
    store.record_cycle_started(set_id, 2, CustomStrategy((2,)).to_config())  # as it once could
    solve(store, set_id, 0)
    assert manager.state(set_id) is None and manager.finished(set_id)
    [run] = manager.runs(set_id)
    assert (run.status, run.completed_cycles, run.planned_cycles) == (RunStatus.COMPLETED, 1, 1)


def test_a_config_without_cycles_plans_six(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    store.record_cycle_started(set_id, 1, {"kind": "fixed_days", "days": 1})  # recorded long ago
    state = current(manager, set_id)
    assert state.strategy == FixedDaysStrategy(1, 6) and state.strategy.planned_cycles == 6


def test_change_schedule(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    manager.start_cycle(set_id)
    clock.advance(days=3)
    state = manager.change_schedule(set_id, FixedDaysStrategy(5))
    assert state is not None and state.strategy == FixedDaysStrategy(5)
    assert (state.cycle, state.program_cycle, state.start_day) == (1, 1, OCT_3)
    assert state.deadline_day == OCT_3 + timedelta(days=4)
    solve(store, set_id, *range(10))
    assert manager.start_cycle(set_id).strategy == FixedDaysStrategy(5)


def test_change_schedule_ending_with_the_complete_cycle_completes_the_run(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_cycle(set_id, strategy=FixedDaysStrategy(7, 6))
    solve(store, set_id, *range(10))  # cycle 1 complete, cycle 2 not started
    assert manager.change_schedule(set_id, FixedDaysStrategy(7, 1)) is None
    assert manager.state(set_id) is None and manager.finished(set_id)
    [run] = manager.runs(set_id)
    assert run.status is RunStatus.COMPLETED and run.planned_cycles == 1


def test_change_schedule_cannot_drop_the_current_cycle(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_cycle(set_id, strategy=FixedDaysStrategy(7, 6))
    solve(store, set_id, *range(10))
    manager.start_cycle(set_id)  # cycle 2
    with pytest.raises(PlanError, match="cycle 2"):
        manager.change_schedule(set_id, FixedDaysStrategy(7, 1))
    assert store.events(set_id, types=(EventType.SCHEDULE_CHANGED,)) == []
    assert current(manager, set_id).strategy == FixedDaysStrategy(7, 6)


def test_state_survives_reopen(tmp_path: Path, clock: ManualClock) -> None:
    set_id = uuid.uuid4()
    with EventStore.open(tmp_path / "db.sqlite3", clock) as store:
        store.register_set(set_id, bytes(32), "x", 4)
        manager = CycleManager(store)
        manager.start_cycle(set_id, strategy=CustomStrategy((3, 2)))
        manager.change_schedule(set_id, FixedPerDayStrategy(2))
        before = manager.state(set_id)
    with EventStore.open(tmp_path / "db.sqlite3", clock) as store:
        assert CycleManager(store).state(set_id) == before


def test_unknown_strategy_in_log(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    store.record_cycle_started(set_id, 1, {"kind": "from_the_future"})
    with pytest.raises(StrategyConfigError, match="from_the_future"):
        manager.state(set_id)


# --- daily quota (§6.4) --------------------------------------------------------------------


def test_quota_example(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    manager.start_cycle(set_id, strategy=FixedDaysStrategy(5))  # 10 puzzles in 5 days
    assert manager.daily_quota(set_id) == DailyQuota(
        day=OCT_3,
        quota=2,
        solved_today=0,
        remaining_at_start=10,
        remaining_days=5,
        deadline_day=OCT_3 + timedelta(days=4),
    )
    solve_next(store, set_id, 1)
    q = manager.daily_quota(set_id)
    assert (q.quota, q.solved_today, q.left, q.met) == (2, 1, 1, False)
    solve_next(store, set_id, 2)
    q = manager.daily_quota(set_id)
    assert (q.quota, q.solved_today, q.left, q.met) == (2, 3, 0, True)  # fixed during the day

    clock.advance(days=1)  # day 2: 7 left over 4 days
    assert quota(manager, set_id) == (2, 0, 4)
    clock.advance(days=2)  # day 4, nothing done on days 2-3: falling behind raises the quota
    assert quota(manager, set_id) == (4, 0, 2)
    solve_next(store, set_id, 5)
    clock.advance(days=1)  # day 5: 2 left
    assert quota(manager, set_id) == (2, 0, 1)
    clock.advance(days=3)  # past the deadline: everything left, every day
    assert quota(manager, set_id) == (2, 0, 1)
    solve_next(store, set_id, 2)
    q = manager.daily_quota(set_id)
    assert (q.quota, q.solved_today, q.met) == (2, 2, True)
    clock.advance(days=1)  # cycle complete
    assert quota(manager, set_id) == (0, 0, 1)
    assert manager.daily_quota(set_id).met


def test_getting_ahead_lowers_the_quota(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    manager.start_cycle(set_id, strategy=FixedDaysStrategy(5))
    solve_next(store, set_id, 6)
    clock.advance(days=1)
    assert quota(manager, set_id) == (1, 0, 4)


def test_quota_fixed_per_day(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    state = manager.start_cycle(set_id, strategy=FixedPerDayStrategy(4))
    assert state.length_days == 3
    assert quota(manager, set_id) == (4, 0, 3)
    solve_next(store, set_id, 8)
    clock.advance(days=1)
    assert quota(manager, set_id) == (2, 0, 2)  # min(4, remaining)


def test_quota_uses_rollover_hour(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    manager.start_cycle(set_id, strategy=FixedDaysStrategy(5))
    clock.advance(hours=14)  # 02:00 on 4 October: still 3 October
    solve_next(store, set_id, 2)
    q = manager.daily_quota(set_id)
    assert (q.day, q.quota, q.solved_today) == (OCT_3, 2, 2)
    manager.rollover_hour = 0  # now it is 4 October, and those solves were today
    q = manager.daily_quota(set_id)
    assert (q.day, q.remaining_at_start, q.quota, q.solved_today) == (
        OCT_3 + timedelta(days=1),
        10,
        3,  # ceil(10 / 4)
        2,
    )


def test_schedule_change_recomputes_today(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    manager.start_cycle(set_id)  # 28 days
    assert quota(manager, set_id) == (1, 0, 28)
    solve_next(store, set_id, 1)
    manager.change_schedule(set_id, FixedDaysStrategy(2))
    q = manager.daily_quota(set_id)
    assert (q.quota, q.solved_today, q.remaining_at_start) == (5, 1, 10)


def test_quota_per_cycle(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    manager.start_cycle(set_id, strategy=FixedDaysStrategy(1))
    solve_next(store, set_id, 10)
    manager.start_cycle(set_id)  # same day: a fresh cycle has everything remaining
    q = manager.daily_quota(set_id)
    assert (q.quota, q.solved_today, q.remaining_at_start) == (10, 0, 10)


def test_status_is_state_and_quota_in_one_read(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    assert manager.status(set_id) == (None, None)
    manager.start_cycle(set_id, strategy=FixedDaysStrategy(5))
    for _ in range(3):
        solve_next(store, set_id, 2)
        solve(store, set_id, 0)  # solved again: only the first solve counts
        assert manager.status(set_id) == (manager.state(set_id), manager.daily_quota(set_id))
        clock.advance(hours=20)
    manager.archive_run(set_id, ArchiveReason.DELETED)
    assert manager.status(set_id) == (None, None)


def test_first_solves_match_the_events(
    store: EventStore, set_id: uuid.UUID, manager: CycleManager, clock: ManualClock
) -> None:
    manager.start_cycle(set_id)
    solve(store, set_id, 3, 1, 3, 7)
    clock.advance(hours=3)
    solve(store, set_id, 1, 2)
    expected: dict[int, object] = {}
    for event in store.events(set_id, cycle=1, types=(EventType.PUZZLE_SOLVED,)):
        expected.setdefault(event.puzzle_index, event.at)  # type: ignore[arg-type]
    assert store.first_solves(set_id, 1) == expected
    assert list(store.first_solves(set_id, 1)) == [3, 1, 7, 2]  # in the order first solved

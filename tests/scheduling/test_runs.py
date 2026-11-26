"""Runs and plans (SPEC.md §5.1, §5.4, §6.2, §6.4): how runs end, deleting one, and quotas
from a plan."""

import sqlite3
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

from chess_trainer.clock import ManualClock
from chess_trainer.scheduling import (
    CustomStrategy,
    CycleManager,
    CycleState,
    FixedDaysStrategy,
    FixedPerDayStrategy,
    HalvingStrategy,
    Plan,
    PlanError,
    RunInProgressError,
    RunStatus,
)
from chess_trainer.storage import (
    ArchiveReason,
    EventRejectedError,
    EventStore,
    EventType,
    NoCycleError,
    RunArchivedError,
    queries,
    sync_meta,
)

OCT_3 = date(2026, 10, 3)
"""Today in the `clock` fixture (noon, rollover 04:00)."""


@pytest.fixture
def manager(store: EventStore) -> CycleManager:
    return CycleManager(store)


def solve(store: EventStore, set_id: uuid.UUID, *indices: int) -> None:
    for index in indices:
        shown = store.record_puzzle_shown(set_id, index)
        store.record_move(shown.id, 0, "a2a3", True, solves=True)


def current(manager: CycleManager, set_id: uuid.UUID) -> CycleState:
    state = manager.state(set_id)
    assert state is not None
    return state


# --- archiving -----------------------------------------------------------------------------


def test_archiving_ends_the_active_run(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_cycle(set_id)
    solve(store, set_id, 0, 1)
    manager.archive_run(set_id, ArchiveReason.DELETED)
    assert manager.state(set_id) is None
    assert store.active_cycle(set_id) is None and store.current_cycle(set_id) == 1
    assert store.run_archived(set_id)
    [run] = manager.runs(set_id)
    assert run.info.archived and run.cycles == (1,) and run.info.start_day == OCT_3
    assert run.status is RunStatus.DELETED and run.ended == run.info.archived_at
    [event] = store.events(set_id, types=(EventType.RUN_ARCHIVED,))
    assert event.data == {"reason": "deleted"}
    # The history is kept: the archived cycle still has its solves, and counts as abandoned.
    [summary] = queries.cycle_summaries(store, set_id)
    assert summary.solved == 2 and summary.abandoned


def test_an_archived_run_accepts_no_more_progress(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_cycle(set_id)
    shown = store.record_puzzle_shown(set_id, 0)
    manager.archive_run(set_id, ArchiveReason.DELETED)
    with pytest.raises(RunArchivedError):
        store.record_puzzle_shown(set_id, 1)
    with pytest.raises(EventRejectedError, match="no longer current"):
        store.record_move(shown.id, 0, "a2a3", True)
    with pytest.raises(RunArchivedError):
        store.record_schedule_changed(set_id, {"kind": "halving"})
    with pytest.raises(RunArchivedError):
        store.record_goal_reached(set_id, 1, 1)
    with pytest.raises(RunArchivedError):
        manager.archive_run(set_id, ArchiveReason.DELETED)  # already archived
    with pytest.raises(EventRejectedError, match="new run"):
        store.record_cycle_started(set_id, 2, {"kind": "halving"})


def test_archiving_needs_a_run(manager: CycleManager, set_id: uuid.UUID) -> None:
    with pytest.raises(NoCycleError):
        manager.archive_run(set_id, ArchiveReason.DELETED)


def test_a_new_run_starts_after_the_archived_one(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_cycle(set_id)
    solve(store, set_id, *range(10))
    manager.start_cycle(set_id)  # cycle 2 of the run
    manager.archive_run(set_id, ArchiveReason.DELETED)
    state = manager.start_run(set_id, Plan(FixedDaysStrategy(5, 3), OCT_3))
    assert (state.cycle, state.program_cycle, state.solved) == (3, 1, 0)
    assert state.strategy == FixedDaysStrategy(5, 3) and state.length_days == 5
    first, second = manager.runs(set_id)
    assert (first.number, first.cycles, first.status) == (1, (1, 2), RunStatus.DELETED)
    assert (second.number, second.cycles, second.status) == (2, (3,), RunStatus.ACTIVE)
    assert second.ended is None and first.completed_cycles == 1
    assert current(manager, set_id).next_index == 0  # every puzzle again


def test_start_run_refuses_while_a_run_is_active(manager: CycleManager, set_id: uuid.UUID) -> None:
    manager.start_cycle(set_id)
    with pytest.raises(RunInProgressError):
        manager.start_run(set_id, Plan(HalvingStrategy(), OCT_3))


def test_restarting_the_program_also_starts_a_run(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    """Histories from before runs existed: each program cycle 1 began a new run."""
    manager.start_cycle(set_id)
    manager.start_cycle(set_id, abandon=True)
    manager.start_cycle(set_id, abandon=True, restart_program=True)
    first, second = manager.runs(set_id)
    assert first.cycles == (1, 2) and first.status is RunStatus.DELETED
    assert first.info.archived_at is None  # ended only by the next run
    assert second.cycles == (3,) and second.status is RunStatus.ACTIVE


def test_archive_and_runs_survive_reopen(
    tmp_path: Path, clock: ManualClock, set_id: uuid.UUID
) -> None:
    path = tmp_path / "runs.sqlite3"
    with EventStore.open(path, clock) as store:
        store.register_set(set_id, bytes(32), "Ten", 10)
        manager = CycleManager(store)
        manager.start_cycle(set_id)
        manager.archive_run(set_id, ArchiveReason.DELETED)
    with EventStore.open(path, clock) as store:
        manager = CycleManager(store)
        assert manager.state(set_id) is None
        assert [run.status for run in manager.runs(set_id)] == [RunStatus.DELETED]


def test_a_completed_plan_ends_the_run(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    started = clock.now()
    manager.start_run(set_id, Plan(CustomStrategy((3, 1)), OCT_3))
    solve(store, set_id, *range(10))
    manager.start_cycle(set_id)
    clock.advance(hours=2)
    solve(store, set_id, *range(10))
    assert manager.state(set_id) is None and manager.finished(set_id)
    [run] = manager.runs(set_id)
    assert run.status is RunStatus.COMPLETED and not run.info.archived
    assert (run.completed_cycles, run.planned_cycles) == (2, 2)
    assert run.started == started and run.ended == clock.now()
    assert store.events(set_id, types=(EventType.RUN_ARCHIVED,)) == []  # derived, not written
    state = manager.start_run(set_id, Plan(HalvingStrategy(), OCT_3))  # a new run may start
    assert (state.cycle, state.program_cycle) == (3, 1)
    assert [run.status for run in manager.runs(set_id)] == [
        RunStatus.COMPLETED,
        RunStatus.ACTIVE,
    ]


def test_removing_the_set_ends_its_run(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_cycle(set_id)
    manager.archive_run(set_id, ArchiveReason.SET_REMOVED)
    [run] = manager.runs(set_id)
    assert run.status is RunStatus.SET_REMOVED


def test_runs_archived_before_reasons_count_as_deleted(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_cycle(set_id)
    with store._conn:  # an old `run_archived` with empty data, after the cycle in log order
        store._conn.execute(
            "INSERT INTO events (origin, origin_seq, ord, type, ts_ms, utc_offset_s, set_id, "
            "cycle, data) VALUES (?, ?, (SELECT MAX(ord) + 1 FROM events), 'run_archived', 1, "
            "0, ?, 1, '{}')",
            (store.device_id.bytes, sync_meta.take_seq(store._conn), set_id.bytes),
        )
    store._log_changed()  # written behind the store's back, on its own connection
    [run] = manager.runs(set_id)
    assert run.status is RunStatus.DELETED and run.info.archive_reason is None


# --- deleting a run (§5.1) -----------------------------------------------------------------


def test_deleting_a_run_erases_its_events(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_cycle(set_id)
    solve(store, set_id, 0, 1)
    manager.archive_run(set_id, ArchiveReason.DELETED)
    manager.start_run(set_id, Plan(HalvingStrategy(), OCT_3))
    solve(store, set_id, 3)
    manager.archive_run(set_id, ArchiveReason.DELETED)
    manager.start_run(set_id, Plan(HalvingStrategy(), OCT_3))
    manager.delete_run(set_id, 2)
    assert {event.cycle for event in store.events(set_id)} == {1, 3}
    first, second = manager.runs(set_id)
    assert (first.cycles, first.status) == ((1,), RunStatus.DELETED)
    assert (second.cycles, second.status) == ((3,), RunStatus.ACTIVE)
    assert queries.cycle_summaries(store, set_id)[0].solved == 2  # the other runs are intact
    with pytest.raises(sqlite3.Error, match="append-only"), store._conn:  # still append-only
        store._conn.execute("DELETE FROM events")


def test_the_active_run_cannot_be_deleted(manager: CycleManager, set_id: uuid.UUID) -> None:
    manager.start_cycle(set_id)
    with pytest.raises(RunInProgressError):
        manager.delete_run(set_id, 1)
    with pytest.raises(ValueError):
        manager.delete_run(set_id, 2)


def test_deleting_the_latest_run_keeps_an_older_one_ended(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    """A run ended only by the next one starting (before runs were archived) stays ended."""
    manager.start_cycle(set_id)
    solve(store, set_id, 0)
    manager.start_cycle(set_id, abandon=True, restart_program=True)  # as it once could
    manager.archive_run(set_id, ArchiveReason.DELETED)
    manager.delete_run(set_id, 2)
    [run] = manager.runs(set_id)
    assert run.status is RunStatus.DELETED and manager.state(set_id) is None
    assert {event.cycle for event in store.events(set_id)} == {1}


def test_deleting_every_run_leaves_no_history(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_cycle(set_id)
    manager.archive_run(set_id, ArchiveReason.DELETED)
    manager.delete_run(set_id, 1)
    assert manager.runs(set_id) == [] and store.events(set_id) == []
    state = manager.start_run(set_id, Plan(HalvingStrategy(), OCT_3))
    assert (state.cycle, state.program_cycle) == (1, 1)


# --- plans and quotas ----------------------------------------------------------------------


def test_planned_start_day_drives_the_deadline(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    start = OCT_3 + timedelta(days=5)
    state = manager.start_run(set_id, Plan(FixedDaysStrategy(4), start))
    assert state.start_day == start
    assert state.deadline_day == start + timedelta(days=3)
    [run] = manager.runs(set_id)
    assert run.info.start_day == start
    [info] = queries.cycles(store, set_id)
    assert info.planned_start == start


def test_no_quota_before_the_planned_start(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    manager.start_run(set_id, Plan(FixedDaysStrategy(5), OCT_3 + timedelta(days=2)))
    assert manager.daily_quota(set_id).quota == 0
    solve(store, set_id, 0)  # starting early is allowed and counts toward the cycle
    assert manager.daily_quota(set_id).solved_today == 1
    clock.advance(days=2)  # the start day: 9 left over 5 days
    q = manager.daily_quota(set_id)
    assert (q.quota, q.remaining_at_start, q.remaining_days) == (2, 9, 5)


def test_custom_plan_lengths_drive_each_cycles_quota(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    manager.start_run(set_id, Plan(CustomStrategy((5, 2)), OCT_3))
    assert manager.daily_quota(set_id).quota == 2  # 10 puzzles over 5 days
    solve(store, set_id, *range(10))
    clock.advance(days=1)
    state = manager.start_cycle(set_id)
    assert (state.program_cycle, state.length_days) == (2, 2)
    assert manager.daily_quota(set_id).quota == 5  # 10 puzzles over 2 days


def test_fixed_per_day_plan_with_cycles(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    state = manager.start_run(set_id, Plan(FixedPerDayStrategy(3, 4), OCT_3))
    assert state.strategy.planned_cycles == 4 and state.length_days == 4
    assert manager.daily_quota(set_id).quota == 3


def test_editing_the_plan_recomputes_todays_quota(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_run(set_id, Plan(HalvingStrategy(), OCT_3))
    assert manager.daily_quota(set_id).quota == 1  # 10 over 28 days
    state = manager.change_schedule(set_id, CustomStrategy((2, 1)))
    assert state is not None
    assert state.length_days == 2 and state.start_day == OCT_3  # the start stays planned
    assert manager.daily_quota(set_id).quota == 5
    [event] = store.events(set_id, types=(EventType.SCHEDULE_CHANGED,))
    assert event.data == {"strategy": {"kind": "custom", "days": [2, 1]}}


@pytest.mark.parametrize("days", [-1, 366])
def test_start_day_must_be_today_up_to_a_year_ahead(
    manager: CycleManager, set_id: uuid.UUID, days: int
) -> None:
    with pytest.raises(PlanError):
        manager.start_run(set_id, Plan(HalvingStrategy(), OCT_3 + timedelta(days=days)))
    assert manager.state(set_id) is None


def test_only_a_new_run_has_a_start_day(
    manager: CycleManager, store: EventStore, set_id: uuid.UUID
) -> None:
    manager.start_cycle(set_id)
    solve(store, set_id, *range(10))
    with pytest.raises(PlanError):
        manager.start_cycle(set_id, start_day=OCT_3)
    with pytest.raises(EventRejectedError, match="first cycle"):
        store.record_cycle_started(set_id, 2, {"kind": "halving"}, start_day=OCT_3)

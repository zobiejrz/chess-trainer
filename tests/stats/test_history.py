"""The training history (SPEC.md §8): ended runs of every puzzle set, newest first."""

import uuid
from datetime import date

import pytest

from chess_trainer.clock import ManualClock
from chess_trainer.scheduling import (
    CustomStrategy,
    CycleManager,
    HalvingStrategy,
    Plan,
    ScheduleStrategy,
)
from chess_trainer.stats import HistoryStatus, build_history
from chess_trainer.storage import ArchiveReason, EventStore

OCT_3 = date(2026, 10, 3)
A = uuid.UUID("a0000000-0000-4000-8000-000000000001")
B = uuid.UUID("b0000000-0000-4000-8000-000000000002")
OPENING = uuid.UUID("c0000000-0000-4000-8000-000000000003")


@pytest.fixture
def cycles(store: EventStore) -> CycleManager:
    for set_id, name in ((A, "Alpha"), (B, "Beta"), (OPENING, "Caro")):
        store.register_set(set_id, bytes(32), name, 2)
    return CycleManager(store)


def solve(store: EventStore, set_id: uuid.UUID, index: int, *, wrong: bool = False) -> None:
    shown = store.record_puzzle_shown(set_id, index)
    if wrong:
        store.record_move(shown.id, 0, "a2a4", False)
    store.record_move(shown.id, 0, "a2a3", True, solves=True)


def test_nothing_ended_lists_nothing(store: EventStore, cycles: CycleManager) -> None:
    cycles.start_run(A, Plan(HalvingStrategy(), OCT_3))
    assert build_history(store, cycles, loaded={A, B}) == []


def plan(cycles: CycleManager, set_id: uuid.UUID, strategy: ScheduleStrategy | None = None) -> None:
    """Start a run today."""
    cycles.start_run(set_id, Plan(strategy or HalvingStrategy(), cycles.today()))


def test_ended_runs_newest_first(
    store: EventStore, cycles: CycleManager, clock: ManualClock
) -> None:
    started = clock.now()
    plan(cycles, A, CustomStrategy((3,)))
    solve(store, A, 0, wrong=True)
    clock.advance(hours=1)
    solve(store, A, 1)  # the plan's only cycle is complete: the run has ended
    completed_at = clock.now()
    clock.advance(days=1)
    plan(cycles, B)
    clock.advance(hours=1)
    cycles.archive_run(B, ArchiveReason.DELETED)
    clock.advance(days=1)
    plan(cycles, A)  # A's second run
    cycles.archive_run(A, ArchiveReason.SET_REMOVED)

    rows = build_history(store, cycles, loaded={B})
    assert [(row.name, row.run, row.status) for row in rows] == [
        ("Alpha", 2, HistoryStatus.SET_REMOVED),
        ("Beta", 1, HistoryStatus.DELETED),
        ("Alpha", 1, HistoryStatus.COMPLETED),
    ]
    completed = rows[2]
    assert completed.started == started and completed.ended == completed_at
    assert (completed.completed_cycles, completed.planned_cycles) == (1, 1)
    assert completed.last_accuracy is not None and completed.last_accuracy.ratio == 0.5
    assert not completed.loaded and rows[1].loaded
    deleted = rows[1]
    assert (deleted.completed_cycles, deleted.planned_cycles) == (0, 6)
    assert deleted.last_accuracy is None  # nothing solved in its last cycle


def test_an_active_run_of_a_missing_set_is_listed(store: EventStore, cycles: CycleManager) -> None:
    cycles.start_run(A, Plan(HalvingStrategy(), OCT_3))
    solve(store, A, 0)
    [row] = build_history(store, cycles, loaded=set())
    assert row.status is HistoryStatus.SET_MISSING and row.ended is None and not row.loaded
    assert build_history(store, cycles, loaded={A}) == []  # back in the folder: a card again


def test_openings_are_never_listed(store: EventStore, cycles: CycleManager) -> None:
    cycles.start_run(OPENING, Plan(HalvingStrategy(), OCT_3))
    assert build_history(store, cycles, loaded=set(), openings={OPENING}) == []
    # an opening whose file is gone: recognised by its presentations' modes (§14.3)
    shown = store.record_puzzle_shown(OPENING, 0, data={"mode": "learn"})
    store.record_move(shown.id, 0, "a2a3", True, solves=True)
    assert build_history(store, cycles, loaded=set()) == []


def test_a_deleted_run_leaves_the_history(store: EventStore, cycles: CycleManager) -> None:
    cycles.start_run(A, Plan(HalvingStrategy(), OCT_3))
    cycles.archive_run(A, ArchiveReason.DELETED)
    [row] = build_history(store, cycles, loaded={A})
    cycles.delete_run(row.set_id, row.run)
    assert build_history(store, cycles, loaded={A}) == []

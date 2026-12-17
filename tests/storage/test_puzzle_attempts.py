"""Rated-puzzle attempts in the log (SPEC §5.4, §17.3, §16.1): appended with an identity and a
place on the hybrid clock shared with events, read in log order, validated, deleted only by
Erase data, an `erase_all` and Restore, merged as a union."""

import dataclasses
import sqlite3
import uuid
from datetime import UTC, datetime

import pytest

from chess_trainer.clock import ManualClock
from chess_trainer.storage import (
    AttemptError,
    EventStore,
    History,
    Mode,
    Outcome,
    PuzzleAttemptResult,
    PuzzleReason,
)

POOL = uuid.UUID("5c1f0f7e-9d0a-4b8e-a6f4-2f3c8f1d7a91")
SET_ID = uuid.UUID("5e7c0de5-0000-4000-8000-000000000001")
RESULT = PuzzleAttemptResult(
    pool_id=POOL,
    puzzle_index=4242,
    mode=Mode.HARD,
    outcome=Outcome.FAILURE,
    reason=PuzzleReason.MISTAKE,
    puzzle_rating=1180,
    user_rating=1030,
    duration_ms=21_000,
)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(datetime(2026, 11, 23, 12, tzinfo=UTC))


@pytest.fixture
def store(clock: ManualClock) -> EventStore:
    store = EventStore.open(":memory:", clock)
    store.register_set(SET_ID, bytes(32), "Set", 5)
    return store


def test_an_attempt_shares_the_counter_and_the_clock(store: EventStore, clock: ManualClock) -> None:
    event = store.record_cycle_started(SET_ID, 1, {"kind": "halving"})
    clock.advance(seconds=5)
    attempt = store.record_puzzle_attempt(RESULT)
    assert attempt.origin == store.device_id
    assert attempt.origin_seq == event.origin_seq + 1
    assert attempt.ord > event.ord
    assert attempt.ts_ms == clock.now().ts_ms
    assert attempt.rated and attempt.position_rating == 1180 and not attempt.success
    assert store.puzzle_attempts() == [attempt]
    assert store.max_seqs()[store.device_id] == attempt.origin_seq + 1  # its missed row


def test_practice_is_never_rated(store: EventStore) -> None:
    attempt = store.record_puzzle_attempt(
        dataclasses.replace(
            RESULT, mode=Mode.PRACTICE, outcome=Outcome.SUCCESS, reason=PuzzleReason.SOLVED
        )
    )
    assert not attempt.rated


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": Mode.RETRY},
        {"reason": PuzzleReason.SOLVED},
        {"outcome": Outcome.SUCCESS},
        {"puzzle_index": -1},
        {"puzzle_rating": 5001},
        {"duration_ms": -1},
        {"pool_id": b"x" * 16},
    ],
)
def test_bad_values_are_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(AttemptError):
        dataclasses.replace(RESULT, **changes)  # type: ignore[arg-type]


def test_rows_are_append_only(store: EventStore) -> None:
    store.record_puzzle_attempt(RESULT)
    with pytest.raises(sqlite3.IntegrityError):
        store._conn.execute("UPDATE puzzle_attempts SET duration_ms = 1")
    with pytest.raises(sqlite3.IntegrityError):
        store._conn.execute("DELETE FROM puzzle_attempts")


def test_erase_deletes_them(store: EventStore) -> None:
    store.record_puzzle_attempt(RESULT)
    store.erase_history()
    assert store.puzzle_attempts() == []


def test_restore_and_merge(clock: ManualClock) -> None:
    a = EventStore.open(":memory:", clock)
    attempt = a.record_puzzle_attempt(RESULT)
    snapshot = a.snapshot()
    assert snapshot.history.puzzle_attempts == (attempt,)

    b = EventStore.open(":memory:", clock)
    stats = b.merge_history(snapshot.history)
    assert stats.puzzle_attempts_added == 1 and stats.changed
    assert b.puzzle_attempts() == [attempt]
    assert b.merge_history(snapshot.history).puzzle_attempts_added == 0

    c = EventStore.open(":memory:", clock)
    c.replace_history(History(puzzle_attempts=snapshot.history.puzzle_attempts))
    assert c.puzzle_attempts() == [attempt]
    assert c.max_seqs() == {a.device_id: attempt.origin_seq}


def test_an_erase_elsewhere_covers_them(clock: ManualClock) -> None:
    a = EventStore.open(":memory:", clock)
    a.record_puzzle_attempt(RESULT)
    b = EventStore.open(":memory:", clock)
    b.merge_history(a.snapshot().history)
    clock.advance(seconds=1)
    a.erase_history()
    stats = b.merge_history(a.snapshot().history)
    assert stats.tombstones[0].puzzle_attempts == 1
    assert b.puzzle_attempts() == []

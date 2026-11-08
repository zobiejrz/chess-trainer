"""Endgame attempts in the log (SPEC §5.4, §12.10, §16.1; endgames DESIGN §13): appended with an
identity and a place on the hybrid clock shared with events and tombstones, read in log order,
validated before they reach the table."""

import dataclasses
import uuid
from datetime import UTC, datetime

import pytest

from chess_trainer.clock import ManualClock
from chess_trainer.storage import (
    AttemptError,
    AttemptResult,
    EventStore,
    Mode,
    Outcome,
    Reason,
    Target,
    endgame_attempts,
    sync_meta,
)

SET_ID = uuid.UUID("5e7c0de5-0000-4000-8000-000000000001")
RESULT = AttemptResult(
    position_id=bytes(range(16)),
    target=Target.WIN,
    orientation=2,
    seed=123456789,
    mode=Mode.NORMAL,
    outcome=Outcome.SUCCESS,
    reason=Reason.CHANCE,
    position_rating=1450,
    user_rating=1000,
    user_moves=12,
    duration_ms=83_000,
    threshold=85,
)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(datetime(2026, 11, 6, 12, tzinfo=UTC))


@pytest.fixture
def store(clock: ManualClock) -> EventStore:
    store = EventStore.open(":memory:", clock)
    store.register_set(SET_ID, bytes(32), "Set", 5)
    return store


def test_an_attempt_takes_the_next_number_and_the_clock(
    store: EventStore, clock: ManualClock
) -> None:
    event = store.record_cycle_started(SET_ID, 1, {"kind": "halving"})
    clock.advance(seconds=5)
    attempt = store.record_endgame_attempt(RESULT)
    now = clock.now()
    assert attempt.origin == store.device_id
    assert attempt.origin_seq == event.origin_seq + 1
    assert (attempt.ts_ms, attempt.utc_offset_s, attempt.ord) == (
        now.ts_ms,
        now.utc_offset_s,
        now.ts_ms,
    )
    assert attempt.rated and attempt.success
    assert sync_meta.next_seq(store._conn) == attempt.origin_seq + 1
    assert store.endgame_attempts() == [attempt]
    # the next event sorts after it, numbered after it
    shown = store.record_puzzle_shown(SET_ID, 0)
    assert shown.origin_seq == attempt.origin_seq + 1 and shown.log_key > attempt.log_key


def test_the_hybrid_clock_spans_events_and_attempts(store: EventStore, clock: ManualClock) -> None:
    first = store.record_endgame_attempt(RESULT)
    second = store.record_endgame_attempt(RESULT)  # the same millisecond
    assert second.ord == first.ord + 1
    clock.advance(seconds=-60)  # the clock goes back
    event = store.record_cycle_started(SET_ID, 1, {"kind": "halving"})
    third = store.record_endgame_attempt(RESULT)
    assert event.ord == second.ord + 1 and third.ord == event.ord + 1
    assert third.ts_ms < first.ts_ms  # the wall clock as it was
    assert [a.origin_seq for a in store.endgame_attempts()] == [1, 2, 4]


def test_attempts_are_read_in_log_order_not_by_id(store: EventStore) -> None:
    other = uuid.UUID("0b000000-0000-4000-8000-00000000000b")
    mine = store.record_endgame_attempt(RESULT)
    early = dataclasses.replace(mine, origin=other, origin_seq=1, ord=mine.ord - 10)
    tie = dataclasses.replace(mine, origin=other, origin_seq=2)  # same ord: by origin bytes
    endgame_attempts.insert(store._conn, [tie, early])
    order = [early, mine, tie] if store.device_id.bytes < other.bytes else [early, tie, mine]
    assert store.endgame_attempts() == order


def test_a_rated_mode_is_rated_and_the_others_are_not() -> None:
    for mode in Mode:
        result = dataclasses.replace(RESULT, mode=mode)
        assert result.rated is (mode in (Mode.NORMAL, Mode.HARD, Mode.HARDER))


@pytest.mark.parametrize(
    "changes",
    [
        {"position_id": bytes(15)},
        {"target": "win"},
        {"orientation": 4},
        {"orientation": True},
        {"seed": 2**32},
        {"reason": Reason.MISTAKE},
        {"outcome": Outcome.FAILURE},  # its reason is a success's
        {"position_rating": 5001},
        {"user_rating": -1},
        {"user_moves": -1},
        {"duration_ms": -1},
        {"threshold": 49},
        {"threshold": 100},
    ],
)
def test_a_result_the_table_would_reject_is_refused(changes: dict[str, object]) -> None:
    with pytest.raises(AttemptError):
        dataclasses.replace(RESULT, **changes)  # type: ignore[arg-type]


def test_a_stored_attempt_is_rated_only_in_a_rated_mode(store: EventStore) -> None:
    attempt = store.record_endgame_attempt(dataclasses.replace(RESULT, mode=Mode.PRACTICE))
    assert not attempt.rated
    with pytest.raises(AttemptError, match="rated mode"):
        dataclasses.replace(attempt, rated=True)
    with pytest.raises(AttemptError, match="origin_seq"):
        dataclasses.replace(attempt, origin_seq=0)

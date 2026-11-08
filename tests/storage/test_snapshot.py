"""The whole-database read and replace that save files use (SPEC §16.9, §16.11):
`EventStore.snapshot`, `EventStore.replace_history` and `sync_meta.raise_next_seq`."""

import dataclasses
import sqlite3
import uuid

import pytest

from chess_trainer.clock import ManualClock
from chess_trainer.storage import (
    AttemptResult,
    EndgameAttempt,
    EventRejectedError,
    EventStore,
    EventType,
    History,
    KnownSet,
    LogEntry,
    Mode,
    Outcome,
    Reason,
    Target,
    Tombstone,
    TombstoneKind,
    sync_meta,
)
from chess_trainer.storage.db import transaction

HALVING = {"kind": "halving"}
OTHER = uuid.UUID("0f000000-0000-4000-8000-0000000000ff")
"""Another device, whose rows a merge would bring (M2); written with raw SQL here."""
ATTEMPT = AttemptResult(
    position_id=bytes(range(16)),
    target=Target.WIN,
    orientation=1,
    seed=99,
    mode=Mode.NORMAL,
    outcome=Outcome.SUCCESS,
    reason=Reason.CHANCE,
    position_rating=1300,
    user_rating=1000,
    user_moves=6,
    duration_ms=12_000,
    threshold=85,
)


def train(store: EventStore, clock: ManualClock, set_id: uuid.UUID) -> None:
    """A cycle with a wrong move, a hint and two solves, and an endgame attempt."""
    store.record_cycle_started(set_id, 1, HALVING)
    clock.advance(seconds=5)
    shown = store.record_puzzle_shown(set_id, 0)
    clock.advance(seconds=3)
    store.record_move(shown.id, 0, "e2e4", False)
    store.record_move(shown.id, 0, "d2d4", False, hint=1)
    store.record_move(shown.id, 0, "d2d4", True, solves=True)
    clock.advance(seconds=4)
    second = store.record_puzzle_shown(set_id, 1, data={"mode": "learn"})
    store.record_move(second.id, 0, "g1f3", True, solves=True)
    store.record_endgame_attempt(ATTEMPT)


def add_other_device_rows(store: EventStore) -> None:
    """A tombstone and an endgame attempt of another device, as a merge would store them."""
    conn = store._conn
    with transaction(conn):
        conn.execute(
            "INSERT INTO sync_tombstones (origin, origin_seq, ord, kind, set_id, cycles) "
            "VALUES (?, 7, 5, 'delete_run', ?, '[2,3]')",
            (OTHER.bytes, uuid.UUID(int=9).bytes),
        )
        conn.execute(
            "INSERT INTO endgame_attempts (origin, origin_seq, ord, ts_ms, utc_offset_s, "
            "position_id, target, orientation, seed, mode, rated, outcome, reason, "
            "position_rating, user_rating, user_moves, duration_ms, threshold) "
            "VALUES (?, 3, 1, 1, 0, ?, 'draw', 2, 5, 'practice', 0, 'failure', 'mistake', "
            "1500, 1000, 4, 9000, 85)",
            (OTHER.bytes, bytes(16)),
        )


def test_raise_next_seq_never_lowers(store: EventStore) -> None:
    conn = store._conn
    assert sync_meta.next_seq(conn) == 1
    with transaction(conn):
        assert sync_meta.raise_next_seq(conn, 40) == 40
    with transaction(conn):
        assert sync_meta.raise_next_seq(conn, 3) == 40
    assert sync_meta.next_seq(conn) == 40


def test_the_snapshot_holds_the_whole_database(
    store: EventStore, clock: ManualClock, set_id: uuid.UUID
) -> None:
    train(store, clock, set_id)
    add_other_device_rows(store)
    snapshot = store.snapshot()
    assert snapshot.device_id == store.device_id
    assert snapshot.device_name == store.device_name
    assert snapshot.next_seq == sync_meta.next_seq(store._conn)
    history = snapshot.history
    events = [entry.event for entry in history.events]
    assert events == sorted(events, key=lambda e: e.log_key)
    assert events == [store.event(e.id) for e in events]
    by_id = {e.id: e for e in events}
    for entry in history.events:
        shown = entry.event.shown_id
        assert entry.shown_seq == (None if shown is None else by_id[shown].origin_seq)
    assert [k.set_id for k in history.known_sets] == [set_id]
    assert history.tombstones == (
        Tombstone(OTHER, 7, 5, TombstoneKind.DELETE_RUN, uuid.UUID(int=9), (2, 3)),
    )
    attempts = history.endgame_attempts
    assert [a.origin for a in attempts] == [OTHER, store.device_id]  # in log order
    assert attempts == tuple(store.endgame_attempts())
    assert attempts[1].origin_seq == events[-1].origin_seq + 1  # the shared counter
    assert attempts[1].ord > events[-1].ord


def copy_of(history: History) -> History:
    """`history` as another database would hold it: other local ids, no `shown_id`."""
    entries = tuple(
        LogEntry(dataclasses.replace(e.event, id=1000 + n, shown_id=None), e.shown_seq)
        for n, e in enumerate(history.events)
    )
    return dataclasses.replace(history, events=entries)


def test_replace_history_replaces_everything(
    store: EventStore, clock: ManualClock, set_id: uuid.UUID
) -> None:
    train(store, clock, set_id)
    add_other_device_rows(store)
    source = store.snapshot()
    with EventStore.open(":memory:", clock) as target:
        other_set = uuid.UUID(int=77)
        target.register_set(other_set, bytes(32), "Gone", 3)
        target.record_cycle_started(other_set, 1, HALVING)
        before = sync_meta.next_seq(target._conn)
        target.replace_history(copy_of(source.history))

        restored = target.snapshot()
        assert restored.device_id == target.device_id != store.device_id
        assert restored.history == source.history  # ids from 1 in log order, as in the source
        assert [e.event.id for e in restored.history.events] == list(
            range(1, len(source.history.events) + 1)
        )
        assert sync_meta.next_seq(target._conn) == before  # nothing of its own was stored
        assert target.endgame_attempts() == store.endgame_attempts()
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            target._conn.execute("DELETE FROM events")  # the trigger is back
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            target._conn.execute("DELETE FROM endgame_attempts")
        # its next event is its own, after everything restored
        shown = target.record_puzzle_shown(set_id, 2)
        assert shown.origin == target.device_id and shown.origin_seq == before
        assert shown.ord > restored.history.events[-1].event.ord
        assert shown.id == len(source.history.events) + 1


def test_replace_history_raises_next_seq_above_own_records(
    store: EventStore, clock: ManualClock, set_id: uuid.UUID
) -> None:
    train(store, clock, set_id)
    history = store.snapshot().history
    with transaction(store._conn):
        store._conn.execute("UPDATE sync_meta SET value = 2 WHERE key = 'next_seq'")
    own = dataclasses.replace(
        history,
        tombstones=(Tombstone(store.device_id, 30, 10**13, TombstoneKind.ERASE_ALL),),
    )
    store.replace_history(own)
    assert sync_meta.next_seq(store._conn) == 31
    (attempt,) = history.endgame_attempts
    later = dataclasses.replace(attempt, origin_seq=40)
    store.replace_history(dataclasses.replace(history, endgame_attempts=(later,)))
    assert sync_meta.next_seq(store._conn) == 41  # attempts count too
    store.replace_history(History())
    assert sync_meta.next_seq(store._conn) == 41  # never lowered
    assert store.snapshot().history == History()


def attempt_of(store: EventStore, origin_seq: int, ord_: int) -> EndgameAttempt:
    (attempt,) = store.snapshot().history.endgame_attempts
    return dataclasses.replace(attempt, origin_seq=origin_seq, ord=ord_)


@pytest.mark.parametrize("fault", ["order", "repeat", "an event's"])
def test_replace_history_refuses_broken_attempts(
    store: EventStore, clock: ManualClock, set_id: uuid.UUID, fault: str
) -> None:
    train(store, clock, set_id)
    before = store.snapshot()
    first = before.history.events[0].event
    attempts: tuple[EndgameAttempt, ...]
    if fault == "order":
        attempts = (attempt_of(store, 50, 10**13), attempt_of(store, 51, 10**12))
    elif fault == "repeat":
        attempts = (attempt_of(store, 50, 10**12), attempt_of(store, 50, 10**13))
    else:
        attempts = (attempt_of(store, first.origin_seq, 10**13),)
    with pytest.raises(EventRejectedError, match="endgame attempt"):
        store.replace_history(dataclasses.replace(before.history, endgame_attempts=attempts))
    assert store.snapshot() == before


@pytest.mark.parametrize("fault", ["order", "identity", "presentation", "origin"])
def test_replace_history_refuses_a_broken_log(
    store: EventStore, clock: ManualClock, set_id: uuid.UUID, fault: str
) -> None:
    train(store, clock, set_id)
    before = store.snapshot()
    entries = list(before.history.events)
    if fault == "order":
        entries[1], entries[2] = entries[2], entries[1]
    elif fault == "identity":
        first = entries[0].event
        entries[-1] = LogEntry(
            dataclasses.replace(entries[-1].event, origin_seq=first.origin_seq), None
        )
    else:
        move = next(n for n, e in enumerate(entries) if e.event.type is EventType.MOVE_ATTEMPTED)
        if fault == "presentation":
            entries[move] = dataclasses.replace(entries[move], shown_seq=999)
        else:  # the presentation is another origin's: the move's names none of its own
            seq = entries[move].shown_seq
            shown = next(n for n, e in enumerate(entries) if e.event.origin_seq == seq)
            entries[shown] = LogEntry(dataclasses.replace(entries[shown].event, origin=OTHER))
    with pytest.raises(EventRejectedError):
        store.replace_history(dataclasses.replace(before.history, events=tuple(entries)))
    assert store.snapshot() == before


def test_a_row_the_schema_rejects_changes_nothing(
    store: EventStore, clock: ManualClock, set_id: uuid.UUID
) -> None:
    train(store, clock, set_id)
    before = store.snapshot()
    bad = KnownSet(uuid.UUID(int=5), b"short", "Bad digest", 3, 0)
    with pytest.raises(sqlite3.IntegrityError):
        store.replace_history(
            dataclasses.replace(before.history, known_sets=(*before.history.known_sets, bad))
        )
    assert store.snapshot() == before
    store._conn.execute("SELECT 1").fetchone()  # usable: the transaction was rolled back

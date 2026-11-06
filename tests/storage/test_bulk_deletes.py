"""Deleting many events at once (SPEC §5.1): Erase data, Delete run, a merge applying a
tombstone, a restore or undo replacing the log, and the migrations that rebuild `events` run with
foreign keys unenforced and checked before they commit (`storage.db.deleting_transaction`).

Enforced, every deleted event looked up the moves naming it one by one (`shown_id` has no
index): replacing the user's 25,700-event log took 20 s and migration 6 took 15 s. The work is
measured in SQLite virtual-machine steps, which are deterministic: four times the events must cost
about four times the steps, where the per-row lookups cost about sixteen.
"""

from __future__ import annotations

import functools
import sqlite3
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from chess_trainer.clock import Instant, ManualClock
from chess_trainer.storage import (
    Event,
    EventStore,
    EventType,
    History,
    KnownSet,
    LogEntry,
    Tombstone,
    TombstoneKind,
)
from chess_trainer.storage.db import (
    EVENTS_NO_DELETE,
    MIGRATIONS,
    connect,
    deleting_transaction,
    migrate,
    transaction,
)

SET = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000a1")
OTHER = uuid.UUID("0f000000-0000-4000-8000-0000000000ff")
START_MS = 1_793_836_800_000
SMALL, LARGE = 250, 1000
"""Puzzles in the two histories compared (three events each: shown, a move, solved)."""
LINEAR = 6.0
"""Most the larger history may cost relative to the smaller (4 when linear, ~16 quadratic)."""


def history(origin: uuid.UUID, puzzles: int) -> History:
    """A cycle of `puzzles` puzzles of `SET`, each shown, moved and solved, by `origin`."""
    entries: list[LogEntry] = []

    def add(type_: EventType, shown: int | None = None, **columns: object) -> int:
        seq = len(entries) + 1
        at = START_MS + seq * 1000
        event = Event(
            id=0,
            type=type_,
            at=Instant(at, 3600),
            set_id=SET,
            cycle=1,
            origin=origin,
            origin_seq=seq,
            ord=at,
            **columns,  # type: ignore[arg-type]
        )
        entries.append(LogEntry(event, shown))
        return seq

    add(EventType.CYCLE_STARTED, data={"program_cycle": 1, "strategy": {"kind": "halving"}})
    for index in range(puzzles):
        shown = add(EventType.PUZZLE_SHOWN, puzzle_index=index)
        add(
            EventType.MOVE_ATTEMPTED,
            shown,
            puzzle_index=index,
            ply=0,
            move_uci="e2e4",
            correct=True,
        )
        add(EventType.PUZZLE_SOLVED, shown, puzzle_index=index)
    known = KnownSet(SET, b"\x01" * 32, "Set", max(puzzles, 1), START_MS, b"\x01" * 32)
    return History(tuple(entries), (known,))


def steps(conn: sqlite3.Connection, action: Callable[[], object]) -> int:
    """The hundreds of virtual-machine steps SQLite runs for `action`."""
    count = 0

    def tick() -> int:
        nonlocal count
        count += 1
        return 0

    conn.set_progress_handler(tick, 100)
    try:
        action()
    finally:
        conn.set_progress_handler(None, 0)
    return count


def assert_enforced_and_whole(conn: sqlite3.Connection) -> None:
    assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert not conn.in_transaction


def store_with(tmp_path: Path, puzzles: int) -> EventStore:
    clock = ManualClock(datetime(2026, 11, 6, 12, 0, tzinfo=UTC))
    tmp_path.mkdir(parents=True, exist_ok=True)
    store = EventStore.open(tmp_path / "trainer.sqlite3", clock)
    store.replace_history(history(store.device_id, puzzles))
    return store


def replace(store: EventStore, puzzles: int) -> int:
    return steps(store._conn, lambda: store.replace_history(history(store.device_id, puzzles)))


def erase(store: EventStore, _puzzles: int) -> int:
    return steps(store._conn, store.erase_history)


def delete_run(store: EventStore, _puzzles: int) -> int:
    return steps(store._conn, lambda: store.delete_run(SET, [1]))


def merge_erase(store: EventStore, _puzzles: int) -> int:
    """Another device's Erase data, received in a merge."""
    erased = Tombstone(OTHER, 1, START_MS * 2, TombstoneKind.ERASE_ALL)
    known = history(OTHER, 0).known_sets
    return steps(
        store._conn,
        lambda: store.merge_history(History((), known, (erased,))),
    )


@pytest.mark.parametrize("operation", [replace, erase, delete_run, merge_erase])
def test_deleting_many_events_takes_time_in_proportion(
    tmp_path: Path, operation: Callable[[EventStore, int], int]
) -> None:
    costs = []
    for puzzles in (SMALL, LARGE):
        with store_with(tmp_path / str(puzzles), puzzles) as store:
            costs.append(operation(store, puzzles))
            assert_enforced_and_whole(store._conn)
            if operation is not replace:
                assert store._conn.execute("SELECT COUNT(*) FROM events").fetchone() == (0,)
    small, large = costs
    assert large <= LINEAR * max(small, 1), costs


def version_5(path: Path, puzzles: int) -> None:
    """A version-5 database holding `history`'s rows as an older app wrote them."""
    conn = sqlite3.connect(path, isolation_level=None)
    migrate(conn, MIGRATIONS[:5])
    rows, ids = [], {}
    for number, entry in enumerate(history(OTHER, puzzles).events, 1):
        e = entry.event
        ids[e.origin_seq] = number
        rows.append(
            (
                number,
                str(e.type),
                e.at.ts_ms,
                e.at.utc_offset_s,
                e.set_id.bytes,
                e.cycle,
                e.puzzle_index,
                None if entry.shown_seq is None else ids[entry.shown_seq],
                e.ply,
                e.move_uci,
                None if e.correct is None else int(e.correct),
                None if e.data is None else '{"program_cycle":1,"strategy":{"kind":"halving"}}',
            )
        )
    with transaction(conn):
        conn.execute(
            "INSERT INTO known_sets (set_id, digest, name, puzzle_count, first_seen_ms) "
            "VALUES (?, ?, 'Set', ?, ?)",
            (SET.bytes, b"\x01" * 32, max(puzzles, 1), START_MS),
        )
        conn.executemany(f"INSERT INTO events VALUES ({', '.join('?' * 12)})", rows)
    conn.close()


def test_migrating_a_long_history_takes_time_in_proportion(tmp_path: Path) -> None:
    costs = []
    for puzzles in (SMALL, LARGE):
        path = tmp_path / f"v5-{puzzles}.sqlite3"
        version_5(path, puzzles)
        conn = sqlite3.connect(path, isolation_level=None)
        conn.execute("PRAGMA foreign_keys = ON")  # as `connect` opens it
        costs.append(steps(conn, functools.partial(migrate, conn)))
        assert_enforced_and_whole(conn)
        assert conn.execute("PRAGMA user_version").fetchone() == (len(MIGRATIONS),)
        references = conn.execute("SELECT \"table\" FROM pragma_foreign_key_list('events')")
        assert references.fetchall() == [("events",)]  # the rebuilt table still names itself
        conn.close()
    small, large = costs
    assert large <= LINEAR * max(small, 1), costs


def test_a_deleting_transaction_that_breaks_a_reference_changes_nothing(tmp_path: Path) -> None:
    with store_with(tmp_path, 3) as store:
        conn = store._conn
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):  # noqa: SIM117
            with deleting_transaction(conn):
                conn.execute("DROP TRIGGER events_no_delete")
                conn.execute("DELETE FROM events WHERE type = 'puzzle_shown'")  # moves dangle
                conn.execute(EVENTS_NO_DELETE)
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone() == (10,)
        assert_enforced_and_whole(conn)
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM events")  # the trigger is back too


def test_a_failing_migration_leaves_foreign_keys_enforced(tmp_path: Path) -> None:
    path = tmp_path / "trainer.sqlite3"
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    broken = (*MIGRATIONS[:5], "CREATE TABLE known_sets (x);")  # already exists
    with pytest.raises(sqlite3.OperationalError):
        migrate(conn, broken)
    assert conn.execute("PRAGMA user_version").fetchone() == (5,)
    assert_enforced_and_whole(conn)
    conn.close()
    connect(path).close()  # the real migration 6 still runs afterwards

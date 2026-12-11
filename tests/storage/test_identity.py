"""Device identity and log order (SPEC §16.1, §5.2): `sync_meta`, each append's `origin`,
`origin_seq` and `ord`, and reads in log order rather than id order."""

import sqlite3
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from chess_trainer.clock import MAX_TS_MS, ManualClock
from chess_trainer.storage import (
    EventRejectedError,
    EventStore,
    EventType,
    OrdExhaustedError,
    sync_meta,
)
from chess_trainer.storage.db import connect, transaction
from chess_trainer.storage.events import LOG_ORDER, NO_ORIGIN, Event

LOCAL = timezone(timedelta(hours=2))
HALVING = {"kind": "halving"}
OTHER = uuid.UUID("0f000000-0000-4000-8000-0000000000ff")
"""Another device, whose rows only a merge would bring (M2); written with raw SQL here."""


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "trainer.sqlite3"


@pytest.fixture
def other(path: Path, store: EventStore) -> Iterator[sqlite3.Connection]:
    """A second connection to the store's database: its commits are seen as another writer's."""
    conn = sqlite3.connect(path, isolation_level=None)
    yield conn
    conn.close()


def identities(store: EventStore) -> list[tuple[bytes, int, int, int]]:
    return store._conn.execute(
        "SELECT origin, origin_seq, ord, ts_ms FROM events ORDER BY id"
    ).fetchall()


# --- sync_meta ------------------------------------------------------------------------------


def test_a_new_database_has_an_identity(path: Path, clock: ManualClock) -> None:
    with EventStore.open(path, clock) as store:
        assert isinstance(store.device_id, uuid.UUID) and store.device_id != NO_ORIGIN
        assert sync_meta.next_seq(store._conn) == 1
        first = store.device_id
    with EventStore.open(path, clock) as again:
        assert again.device_id == first  # never changes
    with EventStore.open(path.with_name("elsewhere.sqlite3"), clock) as elsewhere:
        assert elsewhere.device_id != first  # random per database


def test_the_device_name_is_the_computers(
    path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("platform.node", lambda: "  study-desktop \n")
    with EventStore.open(path, clock) as store:
        assert store.device_name == "study-desktop"
    monkeypatch.setattr("platform.node", lambda: "renamed")
    with EventStore.open(path, clock) as store:
        assert store.device_name == "study-desktop"  # written once, when missing


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        ("laptop", "laptop"),
        ("  laptop  ", "laptop"),
        ("x" * 80, "x" * 64),
        ("", "This computer"),
        ("   ", "This computer"),
        ("bad\x07name", "This computer"),
        ("Zoë's Mac", "Zoë's Mac"),
    ],
)
def test_the_default_device_name(node: str, expected: str) -> None:
    assert sync_meta.default_device_name(node) == expected


def test_renaming_the_device(store: EventStore, path: Path, clock: ManualClock) -> None:
    store.device_name = "  Travel laptop  "
    assert store.device_name == "Travel laptop"
    for bad in ("", "   ", "x" * 65, "tab\there", "line\nbreak", "lone \ud800"):
        with pytest.raises(sync_meta.DeviceNameError):
            store.device_name = bad
    assert store.device_name == "Travel laptop"
    with EventStore.open(path, clock) as again:
        assert again.device_name == "Travel laptop"


def test_merged_files_are_remembered_per_device(store: EventStore) -> None:
    conn = store._conn
    assert sync_meta.merged(conn, OTHER) is None
    with transaction(conn):
        sync_meta.record_merged(conn, OTHER, 2000)
        sync_meta.record_merged(conn, OTHER, 1000)  # an older file changes nothing
    assert sync_meta.merged(conn, OTHER) == 2000
    keys = [row[0] for row in conn.execute("SELECT key FROM sync_meta ORDER BY key")]
    assert f"merged:{OTHER.hex}" in keys and len(OTHER.hex) == 32


# --- appends: origin, origin_seq, ord (§16.1) ------------------------------------------------


def test_appends_take_consecutive_numbers_and_the_clocks_time(
    store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    started = store.record_cycle_started(set_id, 1, HALVING)
    assert (started.origin, started.origin_seq, started.ord) == (
        store.device_id,
        1,
        clock.now().ts_ms,
    )
    clock.advance(seconds=1)
    shown = store.record_puzzle_shown(set_id, 0)
    assert (shown.origin_seq, shown.ord) == (2, clock.now().ts_ms)
    assert sync_meta.next_seq(store._conn) == 3


def test_ord_strictly_increases_in_one_millisecond_and_when_the_clock_goes_back(
    store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    now = clock.now().ts_ms
    shown = store.record_puzzle_shown(set_id, 0)  # the clock stands still
    store.record_move(shown.id, 0, "e2e4", True, solves=True)  # two events, one transaction
    clock.advance(hours=-3)
    store.record_puzzle_shown(set_id, 1)
    clock.advance(hours=4)
    store.record_puzzle_shown(set_id, 2)
    rows = identities(store)
    assert [seq for _, seq, _, _ in rows] == [1, 2, 3, 4, 5, 6]
    ords = [ord_ for _, _, ord_, _ in rows]
    assert ords == [now, now + 1, now + 2, now + 3, now + 4, clock.now().ts_ms]
    assert rows[4][3] == now - 3 * 3600_000  # ts_ms stays the wall clock
    assert all(ord_ >= ts for _, _, ord_, ts in rows)


def test_ord_stays_above_every_tombstone(
    store: EventStore, set_id: uuid.UUID, clock: ManualClock
) -> None:
    ahead = clock.now().ts_ms + 10_000_000
    store._conn.execute(
        "INSERT INTO sync_tombstones (origin, origin_seq, ord, kind) VALUES (?, 1, ?, ?)",
        (OTHER.bytes, ahead, "erase_all"),
    )
    started = store.record_cycle_started(set_id, 1, HALVING)
    assert started.ord == ahead + 1
    store.erase_history()  # with no event left, the tombstones still bound ord
    [_, erase] = store.tombstones()
    assert (erase.origin, erase.ord) == (store.device_id, ahead + 2)
    restarted = store.record_cycle_started(set_id, 1, HALVING)
    assert restarted.ord == ahead + 3


def test_no_append_takes_an_ord_past_the_year_3000(
    store: EventStore, set_id: uuid.UUID, other: sqlite3.Connection
) -> None:
    """A merged `ord` at the bound leaves no room: appends are refused, so every row stays one a
    save file carries and a backup can still be written and restored (§16.1, §16.4)."""
    store.record_cycle_started(set_id, 1, HALVING)
    insert_other(other, 1, MAX_TS_MS, "schedule_changed", set_id, data="{}")
    before = identities(store)
    with pytest.raises(OrdExhaustedError, match="year 3000"):
        store.record_puzzle_shown(set_id, 0)
    with pytest.raises(OrdExhaustedError):
        store.erase_history()
    assert identities(store) == before  # nothing written, no number taken
    assert sync_meta.next_seq(store._conn) == 2


def test_a_move_on_another_devices_presentation_is_refused(
    store: EventStore, set_id: uuid.UUID, other: sqlite3.Connection, clock: ManualClock
) -> None:
    """`sh` names a presentation of the same origin (§16.5): a merged one cannot take a move."""
    started = store.record_cycle_started(set_id, 1, HALVING)
    foreign = insert_other(other, 1, started.ord + 1, "puzzle_shown", set_id, puzzle_index=0)
    clock.advance(seconds=1)
    with pytest.raises(EventRejectedError, match="another device"):
        store.record_move(foreign, 0, "e2e4", True, solves=True)
    own = store.record_puzzle_shown(set_id, 0)
    assert [e.type for e in store.record_move(own.id, 0, "e2e4", True, solves=True)] == [
        EventType.MOVE_ATTEMPTED,
        EventType.PUZZLE_SOLVED,
    ]


def test_numbers_carry_on_after_an_erase_and_a_reopen(
    store: EventStore, set_id: uuid.UUID, path: Path, clock: ManualClock
) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    store.record_puzzle_shown(set_id, 0)
    store.erase_history()
    again = store.record_cycle_started(set_id, 1, HALVING)
    # ids restart; the device's numbers never do (the erase's tombstone took 3, §16.1)
    assert (again.id, again.origin_seq) == (1, 4)
    store.close()
    with EventStore.open(path, clock) as reopened:
        assert reopened.record_puzzle_shown(set_id, 1).origin_seq == 5


def test_two_writers_on_one_database_never_share_a_number(
    store: EventStore, set_id: uuid.UUID, path: Path, clock: ManualClock
) -> None:
    store.record_cycle_started(set_id, 1, HALVING)
    with EventStore.open(path, clock) as second:  # a second instance of the app
        assert second.device_id == store.device_id
        second.record_puzzle_shown(set_id, 0)
    store.record_puzzle_shown(set_id, 1)
    assert [seq for _, seq, _, _ in identities(store)] == [1, 2, 3]


def test_events_carry_their_identity_and_log_key(store: EventStore, set_id: uuid.UUID) -> None:
    started = store.record_cycle_started(set_id, 1, HALVING)
    [read] = store.events(set_id)
    assert read == started
    assert read.log_key == (read.ord, store.device_id.bytes, 1)
    assert store.event(started.id) == started


def test_an_event_never_stored_has_no_origin() -> None:
    clock = ManualClock(datetime(2026, 10, 3, 12, tzinfo=LOCAL))
    event = Event(1, EventType.PUZZLE_SHOWN, clock.now(), uuid.uuid4(), 1, puzzle_index=0)
    assert (event.origin, event.origin_seq, event.ord) == (NO_ORIGIN, 0, 0)


# --- reads in log order, not id order (§5.2, §5.4) -------------------------------------------


def insert_other(
    conn: sqlite3.Connection, seq: int, ord_: int, type_: str, set_id: uuid.UUID, **columns: object
) -> int:
    """An event of `OTHER`, as a merge would add it: a larger id, any place in the log order."""
    values = {
        "origin": OTHER.bytes,
        "origin_seq": seq,
        "ord": ord_,
        "type": type_,
        "ts_ms": ord_,
        "utc_offset_s": 0,
        "set_id": set_id.bytes,
        "cycle": 1,
        **columns,
    }
    cursor = conn.execute(
        f"INSERT INTO events ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
        tuple(values.values()),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def test_events_are_read_in_log_order(
    store: EventStore, set_id: uuid.UUID, other: sqlite3.Connection, clock: ManualClock
) -> None:
    started = store.record_cycle_started(set_id, 1, HALVING)
    clock.advance(seconds=10)
    shown = store.record_puzzle_shown(set_id, 0)
    between = insert_other(other, 1, started.ord + 5, "schedule_changed", set_id, data="{}")
    assert between > shown.id
    assert [e.id for e in store.events(set_id)] == [started.id, between, shown.id]
    assert [e.origin for e in store.events(set_id)] == [store.device_id, OTHER, store.device_id]


def test_equal_ords_are_ordered_by_origin_bytes_then_number(
    store: EventStore, set_id: uuid.UUID, other: sqlite3.Connection, clock: ManualClock
) -> None:
    started = store.record_cycle_started(set_id, 1, HALVING)
    clock.advance(seconds=10)
    shown = store.record_puzzle_shown(set_id, 0)
    late = insert_other(other, 2, shown.ord, "schedule_changed", set_id, data="{}")
    early = insert_other(other, 1, shown.ord, "schedule_changed", set_id, data="{}")
    order = [e.id for e in store.events(set_id)]
    tied = [(store.device_id.bytes, 2, shown.id), (OTHER.bytes, 1, early), (OTHER.bytes, 2, late)]
    assert order == [started.id] + [event_id for *_, event_id in sorted(tied)]
    rows = store._conn.execute(f"SELECT id FROM events ORDER BY {LOG_ORDER}").fetchall()
    assert [row[0] for row in rows] == order


def test_the_latest_run_event_is_the_latest_in_log_order(
    store: EventStore, set_id: uuid.UUID, other: sqlite3.Connection, clock: ManualClock
) -> None:
    started = store.record_cycle_started(set_id, 1, HALVING)
    clock.advance(minutes=1)
    insert_other(other, 1, started.ord - 1000, "run_archived", set_id, data="{}")  # a larger id
    assert not store.run_archived(set_id)  # it sorts before the cycle: the run goes on
    assert store.active_cycle(set_id) == 1


def test_sets_are_listed_by_their_first_cycle_in_log_order(
    store: EventStore, set_id: uuid.UUID, other: sqlite3.Connection
) -> None:
    second = uuid.UUID("5e7c0de5-0000-4000-8000-000000000020")
    store.register_set(second, bytes(32), "Second", 3)
    started = store.record_cycle_started(set_id, 1, HALVING)
    insert_other(other, 1, started.ord - 1, "cycle_started", second, data="{}")
    assert store.sets_with_runs() == [second, set_id]


def test_first_solves_follow_the_log_order(
    store: EventStore, set_id: uuid.UUID, other: sqlite3.Connection, clock: ManualClock
) -> None:
    started = store.record_cycle_started(set_id, 1, HALVING)
    clock.advance(minutes=10)
    shown = store.record_puzzle_shown(set_id, 0)
    store.record_move(shown.id, 0, "e2e4", True, solves=True)
    theirs = insert_other(other, 1, started.ord + 1, "puzzle_shown", set_id, puzzle_index=0)
    insert_other(
        other, 2, started.ord + 2, "puzzle_solved", set_id, puzzle_index=0, shown_id=theirs
    )
    assert store.first_solves(set_id, 1)[0].ts_ms == started.ord + 2  # theirs came first


def test_solves_and_mistakes_follow_the_log_order(
    store: EventStore, set_id: uuid.UUID, other: sqlite3.Connection, clock: ManualClock
) -> None:
    started = store.record_cycle_started(set_id, 1, HALVING)
    clock.advance(minutes=10)
    shown = store.record_puzzle_shown(set_id, 0)
    store.record_move(shown.id, 0, "e2e4", True, solves=True)
    theirs = insert_other(other, 1, started.ord + 1, "puzzle_shown", set_id, puzzle_index=1)
    insert_other(
        other,
        2,
        started.ord + 2,
        "move_attempted",
        set_id,
        puzzle_index=1,
        shown_id=theirs,
        ply=0,
        move_uci="a2a3",
        correct=0,
    )
    assert store.solves_and_mistakes(set_id) == [(1, 1, False), (1, 0, True)]  # theirs first


def test_connect_alone_gives_a_device_id_but_no_name(path: Path) -> None:
    conn = connect(path)
    assert sync_meta.device_id(conn) != NO_ORIGIN
    assert sync_meta.device_name(conn) is None  # the store writes it on opening
    conn.close()

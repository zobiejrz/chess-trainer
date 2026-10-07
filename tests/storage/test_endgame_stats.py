"""Endgame statistics in the database: aggregates only, migration 4, erase (SPEC §5, §12.12)."""

import sqlite3
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from chess_puzzle_trainer.clock import ManualClock
from chess_puzzle_trainer.endgames import Attempt, EndgameAggregate, Role
from chess_puzzle_trainer.storage import SCHEMA_VERSION, EventStore, endgame_stats
from chess_puzzle_trainer.storage.db import (
    MIGRATIONS,
    SCHEMA_V1,
    SCHEMA_V2,
    SCHEMA_V3,
    connect,
    migrate,
    schema_version,
)

LOCAL = timezone(timedelta(hours=2))
HALVING = {"kind": "halving"}


def attempt(
    *,
    completed: bool = True,
    correct: int = 4,
    attempted: int = 4,
    h1: int = 0,
    h2: int = 0,
    ms: int = 10_000,
    featured: str | None = None,
) -> Attempt:
    return Attempt(completed, correct, attempted, h1, h2, ms, featured)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[EventStore]:
    clock = ManualClock(datetime(2026, 10, 3, 12, tzinfo=LOCAL))
    with EventStore.open(tmp_path / "trainer.sqlite3", clock) as opened:
        yield opened


def test_the_schema_has_the_aggregate_table_and_no_per_attempt_one(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite3")
    assert schema_version(conn) == SCHEMA_VERSION == len(MIGRATIONS) == 5
    columns = [row[1] for row in conn.execute("PRAGMA table_info(endgame_stats)")]
    assert columns == [
        "type_id",
        "role",
        "attempts",
        "completed",
        "failed",
        "total_ms",
        "best_ms",
        "correct_moves",
        "attempted_moves",
        "hints_level1",
        "hints_level2",
        "featured_done",
        "last_practiced_ms",
        "last_utc_offset_s",
        "learned_score",
    ]
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert tables == {"known_sets", "events", "endgame_stats", "sqlite_sequence"}


def test_migration_4_keeps_an_existing_history(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite3"
    old = sqlite3.connect(path, isolation_level=None)
    migrate(old, (SCHEMA_V1, SCHEMA_V2, SCHEMA_V3))
    old.execute(
        "INSERT INTO events (type, ts_ms, utc_offset_s, set_id, cycle, data) "
        "VALUES ('cycle_started', 5, 0, ?, 1, '{}')",
        (bytes(16),),
    )
    before = old.execute("SELECT * FROM events").fetchall()
    old.close()
    conn = connect(path)
    assert schema_version(conn) == SCHEMA_VERSION
    assert conn.execute("SELECT * FROM events").fetchall() == before
    assert conn.execute("SELECT COUNT(*) FROM endgame_stats").fetchone() == (0,)


def test_a_first_attempt_creates_the_aggregate(store: EventStore) -> None:
    assert store.endgame_stats() == []
    result = store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt(correct=4, attempted=5))
    [stored] = store.endgame_stats()
    assert stored == result
    assert (stored.type_id, stored.role, stored.attempts, stored.completed) == (
        "e_kpvk",
        Role.ATTACK,
        1,
        1,
    )
    assert stored.learned == pytest.approx(0.8)
    assert stored.best_ms == 10_000 and stored.total_ms == 10_000


def test_later_attempts_update_the_same_row_not_add_rows(store: EventStore) -> None:
    for correct in (4, 3, 4, 4, 2):
        store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt(correct=correct, attempted=4))
    [row] = store.endgame_stats()  # one row, however many attempts: no history is kept
    assert row.attempts == 5 and row.correct_moves == 17 and row.attempted_moves == 20
    conn = sqlite3.connect(store._conn.execute("PRAGMA database_list").fetchone()[2])
    try:
        assert conn.execute("SELECT COUNT(*) FROM endgame_stats").fetchone() == (1,)
    finally:
        conn.close()


def test_types_and_roles_are_kept_apart(store: EventStore) -> None:
    store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt())
    store.record_endgame_attempt("e_kpvk", Role.DEFEND, attempt(completed=False, correct=1))
    store.record_endgame_attempt("d_kpvk", Role.ATTACK, attempt())
    keys = [(a.type_id, a.role) for a in store.endgame_stats()]
    assert keys == [("d_kpvk", Role.ATTACK), ("e_kpvk", Role.ATTACK), ("e_kpvk", Role.DEFEND)]
    defend = next(a for a in store.endgame_stats() if a.role is Role.DEFEND)
    assert (defend.completed, defend.failed) == (0, 1)


def test_the_aggregate_survives_closing_the_database(tmp_path: Path) -> None:
    path = tmp_path / "trainer.sqlite3"
    clock = ManualClock(datetime(2026, 10, 3, 12, tzinfo=LOCAL))
    with EventStore.open(path, clock) as first:
        first.record_endgame_attempt("c_krpvkr", Role.ATTACK, attempt(h1=2, h2=1, featured="fen"))
    with EventStore.open(path, clock) as second:
        [row] = second.endgame_stats()
        assert (row.hints_level1, row.hints_level2) == (2, 1)
        assert row.featured_done == ("fen",)


def test_the_time_of_the_attempt_is_the_clocks_with_its_utc_offset(store: EventStore) -> None:
    clock = store.clock
    assert isinstance(clock, ManualClock)
    clock.set(datetime(2026, 10, 3, 23, 30, tzinfo=LOCAL))
    row = store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt())
    expected = datetime(2026, 10, 3, 23, 30, tzinfo=LOCAL)
    assert row.last_practiced_ms == int(expected.astimezone(UTC).timestamp() * 1000)
    assert row.last_utc_offset_s == 7200


def test_featured_completion_is_asked_by_type_role_and_fingerprint(store: EventStore) -> None:
    assert not store.is_featured_done("e_kpvk", Role.ATTACK, "fen")
    store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt(completed=False, featured="fen"))
    assert not store.is_featured_done("e_kpvk", Role.ATTACK, "fen")  # a failure completes nothing
    store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt(featured="fen"))
    assert store.is_featured_done("e_kpvk", Role.ATTACK, "fen")
    assert not store.is_featured_done("e_kpvk", Role.DEFEND, "fen")
    assert not store.is_featured_done("d_kpvk", Role.ATTACK, "fen")
    assert not store.is_featured_done("e_kpvk", Role.ATTACK, "other")


def test_a_failed_write_changes_nothing(store: EventStore, monkeypatch: pytest.MonkeyPatch) -> None:
    store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt())
    before = store.endgame_stats()

    def explode(conn: sqlite3.Connection, aggregate: EndgameAggregate) -> None:
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(endgame_stats, "write", explode)
    with pytest.raises(sqlite3.OperationalError):
        store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt())
    monkeypatch.undo()
    assert store.endgame_stats() == before


def test_the_database_refuses_inconsistent_rows(store: EventStore) -> None:
    conn = store._conn
    base = ("t", "attack", 1, 1, 0, 1, 1, 1, 1, 0, 0, "[]", 0, 0, 0.5)
    sql = "INSERT INTO endgame_stats VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    for bad in (
        (*base[:1], "draw", *base[2:]),  # a role that does not exist
        (*base[:2], 2, *base[3:]),  # completed + failed != attempts
        (*base[:-1], 1.5),  # a score above 1
        (*base[:7], 5, 2, *base[9:]),  # more correct moves than attempted moves
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, bad)
    conn.execute(sql, base)  # the consistent one is fine


# --- erase (§5.1, §8) ------------------------------------------------------------------------


def test_erasing_data_deletes_the_endgame_statistics_with_the_events(store: EventStore) -> None:
    set_id = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000e1")
    store.register_set(set_id, bytes(32), "Mine", 3)
    store.record_cycle_started(set_id, program_cycle=1, strategy=HALVING)
    store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt(featured="fen"))
    store.record_endgame_attempt("d_kpvk", Role.DEFEND, attempt())
    store.erase_history()
    assert store.endgame_stats() == []
    assert not store.is_featured_done("e_kpvk", Role.ATTACK, "fen")  # featured progress goes too
    assert store.events(set_id) == []
    assert store.known_set(set_id) is not None  # set identity is kept, as before
    store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt())  # and recording works again
    assert len(store.endgame_stats()) == 1


def test_a_failed_erase_leaves_the_statistics_alone(
    store: EventStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt())
    real = store._conn

    class Failing:
        def __getattr__(self, name: str) -> object:
            return getattr(real, name)

        def execute(self, sql: str) -> sqlite3.Cursor:
            if sql.startswith("DELETE FROM endgame_stats"):
                raise sqlite3.OperationalError("boom")
            return real.execute(sql)

    monkeypatch.setattr(store, "_conn", Failing())
    with pytest.raises(sqlite3.OperationalError):
        store.erase_history()
    monkeypatch.undo()
    assert len(store.endgame_stats()) == 1  # the transaction rolled back

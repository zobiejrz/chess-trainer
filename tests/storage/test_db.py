import sqlite3
from pathlib import Path

import pytest

from chess_trainer.storage.db import (
    MIGRATIONS,
    SCHEMA_V1,
    SCHEMA_V2,
    SCHEMA_VERSION,
    SchemaVersionError,
    connect,
    migrate,
    schema_version,
    transaction,
)

SET_ID = bytes(16)


def insert_cycle_started(conn: sqlite3.Connection) -> int:
    cursor = conn.execute(
        "INSERT INTO events (type, ts_ms, utc_offset_s, set_id, cycle, data) "
        "VALUES ('cycle_started', 0, 0, ?, 1, '{}')",
        (SET_ID,),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def test_new_database(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite3")
    assert schema_version(conn) == SCHEMA_VERSION == 5
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL (§5.2)
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    assert {"known_sets", "events", "events_by_set", "events_no_update"} <= names


def test_reopen_keeps_data_and_skips_migrations(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite3"
    conn = connect(path)
    insert_cycle_started(conn)
    conn.close()
    conn = connect(path)
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1


def test_in_memory_database() -> None:
    conn = connect(":memory:")
    assert schema_version(conn) == SCHEMA_VERSION


def test_newer_schema_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite3"
    conn = connect(path)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(SchemaVersionError, match="newer"):
        connect(path)


def test_failed_migration_rolls_back() -> None:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    broken = "CREATE TABLE half_done (x INTEGER); INSERT INTO no_such_table VALUES (1);"
    with pytest.raises(sqlite3.OperationalError):
        migrate(conn, (SCHEMA_V1, broken))
    assert schema_version(conn) == 1  # migration 1 committed on its own
    assert not conn.in_transaction
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    assert "events" in tables
    assert "half_done" not in tables


def test_migrations_apply_in_order() -> None:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    migrate(conn, (SCHEMA_V1,))
    migrate(conn, (SCHEMA_V1, "CREATE TABLE extra (x INTEGER);"))
    assert schema_version(conn) == 2
    migrate(conn, (SCHEMA_V1, "CREATE TABLE extra (x INTEGER);"))  # nothing pending


def test_events_are_append_only(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite3")
    event_id = insert_cycle_started(conn)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE events SET cycle = 2 WHERE id = ?", (event_id,))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM events")
    assert conn.execute("SELECT cycle FROM events").fetchall() == [(1,)]


@pytest.mark.parametrize(
    ("column", "value"),
    [("type", "'nonsense'"), ("cycle", "0"), ("set_id", "x'00'"), ("correct", "2")],
)
def test_event_checks(tmp_path: Path, column: str, value: str) -> None:
    conn = connect(tmp_path / "db.sqlite3")
    values = {"type": "'puzzle_shown'", "set_id": "zeroblob(16)", "cycle": "1", column: value}
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            f"INSERT INTO events (ts_ms, utc_offset_s, {', '.join(values)}) "
            f"VALUES (0, 0, {', '.join(values.values())})"
        )


def test_shown_id_is_a_foreign_key(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite3")
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute(
            "INSERT INTO events (type, ts_ms, utc_offset_s, set_id, cycle, shown_id) "
            "VALUES ('puzzle_solved', 0, 0, ?, 1, 999)",
            (SET_ID,),
        )


def test_transaction(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite3")
    with pytest.raises(RuntimeError), transaction(conn):
        insert_cycle_started(conn)
        raise RuntimeError
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    with transaction(conn):
        insert_cycle_started(conn)
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    assert not conn.in_transaction


def test_migration_2_adds_goal_reached_and_keeps_every_event(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite3"
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn, (SCHEMA_V1,))
    with pytest.raises(sqlite3.IntegrityError):  # version 1 does not know the type
        conn.execute(
            "INSERT INTO events (type, ts_ms, utc_offset_s, set_id, cycle) "
            "VALUES ('goal_reached', 0, 0, ?, 1)",
            (SET_ID,),
        )
    started = insert_cycle_started(conn)
    shown = conn.execute(
        "INSERT INTO events (type, ts_ms, utc_offset_s, set_id, cycle, puzzle_index) "
        "VALUES ('puzzle_shown', 1, 0, ?, 1, 0)",
        (SET_ID,),
    ).lastrowid
    conn.execute(
        "INSERT INTO events (type, ts_ms, utc_offset_s, set_id, cycle, puzzle_index, shown_id, "
        "ply, move_uci, correct) VALUES ('move_attempted', 2, 0, ?, 1, 0, ?, 0, 'e2e4', 1)",
        (SET_ID, shown),
    )
    before = conn.execute("SELECT * FROM events ORDER BY id").fetchall()
    conn.close()

    conn = connect(path)
    assert schema_version(conn) == SCHEMA_VERSION
    assert conn.execute("SELECT * FROM events ORDER BY id").fetchall() == before
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'events'").fetchone()[0]
    assert "events_new" not in sql and "goal_reached" in sql
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    assert {"events_by_set", "events_no_update", "events_no_delete"} <= names
    assert "events_new" not in names
    goal = conn.execute(
        "INSERT INTO events (type, ts_ms, utc_offset_s, set_id, cycle, data) "
        "VALUES ('goal_reached', 3, 0, ?, 1, '{}')",
        (SET_ID,),
    ).lastrowid
    assert goal == len(before) + 1 and started == 1
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM events")
    with pytest.raises(sqlite3.IntegrityError):  # the self-reference still holds
        conn.execute(
            "INSERT INTO events (type, ts_ms, utc_offset_s, set_id, cycle, puzzle_index, "
            "shown_id, ply, move_uci, correct) "
            "VALUES ('move_attempted', 4, 0, ?, 1, 0, 999, 0, 'e2e4', 1)",
            (SET_ID,),
        )


def test_migration_3_adds_run_archived(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite3"
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn, (SCHEMA_V1, SCHEMA_V2))
    insert_cycle_started(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO events (type, ts_ms, utc_offset_s, set_id, cycle) "
            "VALUES ('run_archived', 1, 0, ?, 1)",
            (SET_ID,),
        )
    conn.close()
    conn = connect(path)
    assert schema_version(conn) == SCHEMA_VERSION
    conn.execute(
        "INSERT INTO events (type, ts_ms, utc_offset_s, set_id, cycle) "
        "VALUES ('run_archived', 1, 0, ?, 1)",
        (SET_ID,),
    )
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE events SET cycle = 2")


def test_migration_5_adds_an_empty_lines_digest(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite3"
    old = sqlite3.connect(path, isolation_level=None)
    migrate(old, MIGRATIONS[:4])
    old.execute(
        "INSERT INTO known_sets (set_id, digest, name, puzzle_count, first_seen_ms) "
        "VALUES (?, ?, 'Old', 3, 7)",
        (SET_ID, bytes(32)),
    )
    old.close()
    conn = connect(path)
    assert conn.execute("SELECT name, puzzle_count, lines_digest FROM known_sets").fetchall() == [
        ("Old", 3, None)
    ]
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE known_sets SET lines_digest = x'00'")

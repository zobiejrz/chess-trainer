"""Migration 9 (SPEC §5.3): the empty `mistakes` log created with its index, checks and triggers,
nothing else changed, no earlier history read into it, the copy made first."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from chess_trainer.clock import ManualClock
from chess_trainer.storage import EventStore
from chess_trainer.storage.db import MIGRATIONS, SCHEMA_VERSION, migrate, schema_version

SET_ID = bytes(range(16))
POOL_ID = bytes(range(16, 32))


def version_8(path: Path) -> None:
    """A version-8 database holding a wrong move in training and a failed rated puzzle: the
    history migration 9 leaves out of the new table."""
    conn = sqlite3.connect(path, isolation_level=None)
    migrate(conn, MIGRATIONS[:8])
    (device,) = conn.execute("SELECT value FROM sync_meta WHERE key = 'device_id'").fetchone()
    common = "origin, origin_seq, ord, ts_ms, utc_offset_s"
    conn.execute(
        f"INSERT INTO events ({common}, type, set_id, cycle, data) "
        "VALUES (?, 1, 5, 5, 0, 'cycle_started', ?, 1, ?)",
        (device, SET_ID, '{"program_cycle":1,"strategy":{"kind":"halving"}}'),
    )
    conn.execute(
        f"INSERT INTO events ({common}, type, set_id, cycle, puzzle_index) "
        "VALUES (?, 2, 6, 6, 0, 'puzzle_shown', ?, 1, 0)",
        (device, SET_ID),
    )
    conn.execute(
        f"INSERT INTO events ({common}, type, set_id, cycle, puzzle_index, shown_id, ply, "
        "move_uci, correct) VALUES (?, 3, 7, 7, 0, 'move_attempted', ?, 1, 0, 2, 0, 'e2e4', 0)",
        (device, SET_ID),
    )
    conn.execute(
        f"INSERT INTO puzzle_attempts ({common}, pool_id, puzzle_index, mode, rated, outcome, "
        "reason, puzzle_rating, user_rating, duration_ms) "
        "VALUES (?, 4, 8, 8, 0, ?, 42, 'normal', 1, 'failure', 'mistake', 1200, 1000, 900)",
        (device, POOL_ID),
    )
    conn.execute("UPDATE sync_meta SET value = 5 WHERE key = 'next_seq'")
    conn.close()


def test_migration_9_creates_the_empty_mistakes_log(tmp_path: Path) -> None:
    path = tmp_path / "trainer.sqlite3"
    version_8(path)
    old = sqlite3.connect(path)
    tables = {
        table: old.execute(f"SELECT * FROM {table}").fetchall()
        for table in ("events", "puzzle_attempts", "endgame_attempts", "known_sets")
    }
    meta = old.execute("SELECT * FROM sync_meta ORDER BY key").fetchall()
    old.close()
    clock = ManualClock(datetime(2026, 12, 16, 12, tzinfo=UTC))
    with EventStore.open(path, clock, backups_dir=tmp_path / "backups") as store:
        conn = store._conn
        assert schema_version(conn) == SCHEMA_VERSION == 9
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert {"mistakes", "mistakes_by_ord", "mistakes_no_update", "mistakes_no_delete"} <= names
        assert store.mistakes() == []  # the failures before it are not read into it
        for table, rows in tables.items():
            assert conn.execute(f"SELECT * FROM {table}").fetchall() == rows
        here = dict(conn.execute("SELECT key, value FROM sync_meta"))
        assert {key: here[key] for key, _ in meta} == dict(meta)  # a name added on opening
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    (backup,) = (tmp_path / "backups").iterdir()
    assert backup.name == "trainer-v8-20261216T120000Z.sqlite3"
    kept = sqlite3.connect(backup)
    assert kept.execute("PRAGMA user_version").fetchone() == (8,)
    assert "mistakes" not in {row[0] for row in kept.execute("SELECT name FROM sqlite_master")}
    assert kept.execute("SELECT * FROM events").fetchall() == tables["events"]
    kept.close()


def test_a_new_database_has_the_table(tmp_path: Path) -> None:
    clock = ManualClock(datetime(2026, 12, 16, tzinfo=UTC))
    with EventStore.open(tmp_path / "new.sqlite3", clock, backups_dir=tmp_path / "b") as store:
        assert store.mistakes() == []
        assert schema_version(store._conn) == 9
    assert not (tmp_path / "b").exists()  # a new database is not copied (§5.2)

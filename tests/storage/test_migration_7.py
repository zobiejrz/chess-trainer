"""Migration 7 (SPEC §5.3; endgames DESIGN §13): `endgame_stats` dropped, `endgame_attempts`
created with its index, checks and triggers, nothing else changed, the copy made first."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from chess_trainer.clock import ManualClock
from chess_trainer.storage import EventStore
from chess_trainer.storage.db import MIGRATIONS, SCHEMA_VERSION, migrate, schema_version

SET_ID = bytes(range(16))
STATS = (
    "origin, type_id, role, attempts, completed, failed, total_ms, best_ms, correct_moves, "
    "attempted_moves, hints_level1, hints_level2, featured_done, last_practiced_ms, "
    "last_utc_offset_s, learned_score"
)
ROW = (
    "origin, origin_seq, ord, ts_ms, utc_offset_s, position_id, target, orientation, seed, "
    "mode, rated, outcome, reason, position_rating, user_rating, user_moves, duration_ms, "
    "threshold"
)
GOOD = {
    "origin": b"\x01" * 16,
    "origin_seq": 1,
    "ord": 10,
    "ts_ms": 10,
    "utc_offset_s": 0,
    "position_id": b"\x02" * 16,
    "target": "win",
    "orientation": 0,
    "seed": 4294967295,
    "mode": "normal",
    "rated": 1,
    "outcome": "success",
    "reason": "chance",
    "position_rating": 1200,
    "user_rating": 1000,
    "user_moves": 0,
    "duration_ms": 0,
    "threshold": 85,
}


def version_6(path: Path) -> None:
    """A version-6 database with an event and a themed endgame row."""
    conn = sqlite3.connect(path, isolation_level=None)
    migrate(conn, MIGRATIONS[:6])
    (device,) = conn.execute("SELECT value FROM sync_meta WHERE key = 'device_id'").fetchone()
    conn.execute(
        "INSERT INTO events (origin, origin_seq, ord, type, ts_ms, utc_offset_s, set_id, cycle, "
        "data) VALUES (?, 1, 5, 'cycle_started', 5, 0, ?, 1, '{}')",
        (device, SET_ID),
    )
    conn.execute(
        f"INSERT INTO endgame_stats ({STATS}) VALUES "
        "(?, 'e_kpvk', 'attack', 1, 1, 0, 9000, 9000, 4, 4, 0, 0, '[]', 5, 0, 1.0)",
        (device,),
    )
    conn.execute("UPDATE sync_meta SET value = 2 WHERE key = 'next_seq'")
    conn.close()


def insert(conn: sqlite3.Connection, **changes: object) -> None:
    row = GOOD | changes
    conn.execute(
        f"INSERT INTO endgame_attempts ({ROW}) VALUES ({', '.join('?' * len(row))})",
        tuple(row.values()),
    )


def test_migration_7_drops_the_endgame_rows_and_keeps_everything_else(tmp_path: Path) -> None:
    path = tmp_path / "trainer.sqlite3"
    version_6(path)
    old = sqlite3.connect(path)
    events = old.execute("SELECT * FROM events").fetchall()
    meta = old.execute("SELECT * FROM sync_meta ORDER BY key").fetchall()
    old.close()
    clock = ManualClock(datetime(2026, 11, 6, 12, tzinfo=UTC))
    with EventStore.open(path, clock, backups_dir=tmp_path / "backups") as store:
        conn = store._conn
        assert schema_version(conn) == SCHEMA_VERSION == 8
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "endgame_stats" not in names
        assert {
            "endgame_attempts",
            "endgame_attempts_by_ord",
            "endgame_attempts_no_update",
            "endgame_attempts_no_delete",
        } <= names
        assert conn.execute("SELECT * FROM events").fetchall() == events
        here = dict(conn.execute("SELECT key, value FROM sync_meta"))
        assert {key: here[key] for key, _ in meta} == dict(meta)  # a name added on opening
        assert store.endgame_attempts() == []
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    (backup,) = (tmp_path / "backups").iterdir()
    assert backup.name == "trainer-v6-20261106T120000Z.sqlite3"
    kept = sqlite3.connect(backup)
    assert kept.execute("SELECT type_id FROM endgame_stats").fetchall() == [("e_kpvk",)]
    kept.close()


@pytest.mark.parametrize(
    "changes",
    [
        {"origin": b"\x01" * 15},
        {"origin_seq": 0},
        {"position_id": b"\x02" * 15},
        {"target": "loss"},
        {"orientation": 4},
        {"seed": -1},
        {"seed": 4294967296},
        {"mode": "blitz"},
        {"rated": 2},
        {"mode": "practice"},  # rated, but not a rated mode
        {"mode": "retry"},
        {"outcome": "draw"},
        {"reason": "mistake"},  # a failure's reason for a success
        {"outcome": "failure", "reason": "chance"},
        {"position_rating": 5001},
        {"user_rating": -1},
        {"user_moves": -1},
        {"duration_ms": -1},
        {"threshold": 49},
        {"threshold": 100},
    ],
)
def test_the_table_checks_its_rows(changes: dict[str, object]) -> None:
    store = EventStore.open(":memory:", ManualClock(datetime(2026, 11, 6, tzinfo=UTC)))
    conn = store._conn
    insert(conn, origin_seq=99)  # the good row is accepted
    with pytest.raises(sqlite3.IntegrityError):
        insert(conn, **changes)


def test_unrated_practice_and_retries_are_accepted_and_identities_are_unique() -> None:
    store = EventStore.open(":memory:", ManualClock(datetime(2026, 11, 6, tzinfo=UTC)))
    conn = store._conn
    insert(conn, origin_seq=1, mode="practice", rated=0)
    insert(conn, origin_seq=2, mode="retry", rated=0, outcome="failure", reason="drawn")
    insert(conn, origin_seq=3, mode="harder", rated=0)  # the flag may say unrated
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        insert(conn, origin_seq=3)


def test_rows_are_never_updated_or_deleted() -> None:
    store = EventStore.open(":memory:", ManualClock(datetime(2026, 11, 6, tzinfo=UTC)))
    conn = store._conn
    insert(conn)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE endgame_attempts SET seed = 0")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM endgame_attempts")

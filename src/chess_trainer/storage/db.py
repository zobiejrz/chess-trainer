"""SQLite connection setup and forward-only schema migrations. See SPEC.md §5.2 and §5.3."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

EVENTS_NO_UPDATE = """CREATE TRIGGER events_no_update BEFORE UPDATE ON events
    BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;"""
EVENTS_NO_DELETE = """CREATE TRIGGER events_no_delete BEFORE DELETE ON events
    BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;"""

SCHEMA_V1 = f"""
CREATE TABLE known_sets (
    set_id        BLOB PRIMARY KEY CHECK (length(set_id) = 16),
    digest        BLOB NOT NULL    CHECK (length(digest) = 32),
    name          TEXT NOT NULL,
    puzzle_count  INTEGER NOT NULL,
    first_seen_ms INTEGER NOT NULL
);

CREATE TABLE events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    type          TEXT    NOT NULL CHECK (type IN (
                      'cycle_started', 'schedule_changed',
                      'puzzle_shown', 'move_attempted', 'puzzle_solved')),
    ts_ms         INTEGER NOT NULL,
    utc_offset_s  INTEGER NOT NULL,
    set_id        BLOB    NOT NULL CHECK (length(set_id) = 16),
    cycle         INTEGER NOT NULL CHECK (cycle >= 1),
    puzzle_index  INTEGER,
    shown_id      INTEGER REFERENCES events(id),
    ply           INTEGER,
    move_uci      TEXT,
    correct       INTEGER CHECK (correct IN (0, 1)),
    data          TEXT
);
CREATE INDEX events_by_set ON events (set_id, cycle, type);

{EVENTS_NO_UPDATE}
{EVENTS_NO_DELETE}
"""

V1_EVENT_TYPES = (
    "cycle_started",
    "schedule_changed",
    "puzzle_shown",
    "move_attempted",
    "puzzle_solved",
)


def rebuild_events(types: tuple[str, ...]) -> str:
    """A migration that rebuilds `events` to allow exactly `types` (SQLite cannot alter a
    CHECK constraint). The new table references itself under its temporary name (renamed along
    with it), so dropping the old one, which drops its triggers first, needs no foreign-key
    pragma; the copy keeps every id."""
    allowed = ", ".join(f"'{t}'" for t in types)
    return f"""
CREATE TABLE events_new (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    type          TEXT    NOT NULL CHECK (type IN ({allowed})),
    ts_ms         INTEGER NOT NULL,
    utc_offset_s  INTEGER NOT NULL,
    set_id        BLOB    NOT NULL CHECK (length(set_id) = 16),
    cycle         INTEGER NOT NULL CHECK (cycle >= 1),
    puzzle_index  INTEGER,
    shown_id      INTEGER REFERENCES events_new(id),
    ply           INTEGER,
    move_uci      TEXT,
    correct       INTEGER CHECK (correct IN (0, 1)),
    data          TEXT
);
INSERT INTO events_new (id, type, ts_ms, utc_offset_s, set_id, cycle, puzzle_index, shown_id,
                        ply, move_uci, correct, data)
    SELECT id, type, ts_ms, utc_offset_s, set_id, cycle, puzzle_index, shown_id,
           ply, move_uci, correct, data FROM events ORDER BY id;
DROP TABLE events;
ALTER TABLE events_new RENAME TO events;
CREATE INDEX events_by_set ON events (set_id, cycle, type);

{EVENTS_NO_UPDATE}
{EVENTS_NO_DELETE}
"""


SCHEMA_V2 = rebuild_events((*V1_EVENT_TYPES, "goal_reached"))
"""Adds the `goal_reached` event type (§5.4)."""
SCHEMA_V3 = rebuild_events((*V1_EVENT_TYPES, "goal_reached", "run_archived"))
"""Adds the `run_archived` event type (§5.4)."""

SCHEMA_V4 = """
CREATE TABLE endgame_stats (
    type_id           TEXT    NOT NULL,
    role              TEXT    NOT NULL CHECK (role IN ('attack', 'defend')),
    attempts          INTEGER NOT NULL CHECK (attempts >= 1),
    completed         INTEGER NOT NULL CHECK (completed >= 0),
    failed            INTEGER NOT NULL CHECK (failed >= 0),
    total_ms          INTEGER NOT NULL CHECK (total_ms >= 0),
    best_ms           INTEGER CHECK (best_ms >= 0),
    correct_moves     INTEGER NOT NULL CHECK (correct_moves >= 0),
    attempted_moves   INTEGER NOT NULL CHECK (attempted_moves >= correct_moves),
    hints_level1      INTEGER NOT NULL CHECK (hints_level1 >= 0),
    hints_level2      INTEGER NOT NULL CHECK (hints_level2 >= 0),
    featured_done     TEXT    NOT NULL,
    last_practiced_ms INTEGER NOT NULL,
    last_utc_offset_s INTEGER NOT NULL,
    learned_score     REAL    NOT NULL CHECK (learned_score BETWEEN 0 AND 1),
    PRIMARY KEY (type_id, role),
    CHECK (completed + failed = attempts)
) WITHOUT ROWID;
"""
"""Adds `endgame_stats`: aggregates per endgame type and role, no individual attempts (§12.12)."""

SCHEMA_V5 = """
ALTER TABLE known_sets ADD COLUMN lines_digest BLOB
    CHECK (lines_digest IS NULL OR length(lines_digest) = 32);
"""
"""Adds `known_sets.lines_digest`, the digest of a set's records (§3.7): a rebuilt file with the
same lines (or, for an opening, more lines appended) keeps its set id."""

MIGRATIONS: tuple[str, ...] = (SCHEMA_V1, SCHEMA_V2, SCHEMA_V3, SCHEMA_V4, SCHEMA_V5)
"""Migration *n* (1-based) brings the schema from version n - 1 to n. Append only."""

SCHEMA_VERSION = len(MIGRATIONS)


class SchemaVersionError(RuntimeError):
    """The database was written by a newer version of the app."""


def connect(path: Path | str) -> sqlite3.Connection:
    """Open (creating if needed) and migrate the event database at `path` (or ":memory:").

    The connection is in autocommit mode; group writes with `transaction`.
    """
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")  # in-memory databases stay "memory"
        # §5.2: with WAL, sync at checkpoints, not on every commit (each move is one)
        conn.execute("PRAGMA synchronous = NORMAL")
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    version: int = conn.execute("PRAGMA user_version").fetchone()[0]
    return version


def migrate(conn: sqlite3.Connection, migrations: tuple[str, ...] = MIGRATIONS) -> None:
    """Apply pending migrations, each in its own transaction together with its version bump."""
    current = schema_version(conn)
    if current > len(migrations):
        raise SchemaVersionError(
            f"database schema version {current} is newer than supported ({len(migrations)})"
        )
    for number in range(current + 1, len(migrations) + 1):
        script = migrations[number - 1]
        try:
            # executescript runs the whole script; BEGIN/COMMIT inside it keep it atomic.
            conn.executescript(
                f"BEGIN IMMEDIATE;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;"
            )
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """A write transaction (`BEGIN IMMEDIATE`), committed on success, rolled back on error."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")

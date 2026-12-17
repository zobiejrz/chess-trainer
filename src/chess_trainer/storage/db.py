"""SQLite connection setup, forward-only schema migrations and the copy made before migrating.
See SPEC.md §5.2, §5.3 and §16.8."""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

from chess_trainer.clock import Clock

_log = logging.getLogger(__name__)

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

SCHEMA_V6 = f"""
CREATE TABLE sync_meta (
    key           TEXT PRIMARY KEY,
    value         BLOB NOT NULL
) WITHOUT ROWID;
INSERT INTO sync_meta (key, value) VALUES ('device_id', randomblob(16));
INSERT INTO sync_meta (key, value) SELECT 'next_seq', COALESCE(MAX(id), 0) + 1 FROM events;

CREATE TABLE events_new (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    origin        BLOB    NOT NULL CHECK (length(origin) = 16),
    origin_seq    INTEGER NOT NULL CHECK (origin_seq >= 1),
    ord           INTEGER NOT NULL,
    type          TEXT    NOT NULL CHECK (type IN (
                      'cycle_started', 'schedule_changed',
                      'puzzle_shown', 'move_attempted', 'puzzle_solved',
                      'goal_reached', 'run_archived')),
    ts_ms         INTEGER NOT NULL,
    utc_offset_s  INTEGER NOT NULL,
    set_id        BLOB    NOT NULL CHECK (length(set_id) = 16),
    cycle         INTEGER NOT NULL CHECK (cycle >= 1),
    puzzle_index  INTEGER,
    shown_id      INTEGER REFERENCES events_new(id),
    ply           INTEGER,
    move_uci      TEXT,
    correct       INTEGER CHECK (correct IN (0, 1)),
    data          TEXT,
    UNIQUE (origin, origin_seq)
);
INSERT INTO events_new (id, origin, origin_seq, ord, type, ts_ms, utc_offset_s, set_id, cycle,
                        puzzle_index, shown_id, ply, move_uci, correct, data)
    SELECT id, (SELECT value FROM sync_meta WHERE key = 'device_id'), id,
           k + MAX(ts_ms - k) OVER (ORDER BY id ROWS UNBOUNDED PRECEDING),
           type, ts_ms, utc_offset_s, set_id, cycle, puzzle_index, shown_id,
           ply, move_uci, correct, data
    FROM (SELECT *, ROW_NUMBER() OVER (ORDER BY id) AS k FROM events)
    ORDER BY id;
DROP TABLE events;
ALTER TABLE events_new RENAME TO events;
CREATE INDEX events_by_set ON events (set_id, cycle, type);
CREATE INDEX events_by_ord ON events (ord, origin, origin_seq);

{EVENTS_NO_UPDATE}
{EVENTS_NO_DELETE}

CREATE TABLE endgame_stats_new (
    origin            BLOB    NOT NULL CHECK (length(origin) = 16),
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
    PRIMARY KEY (origin, type_id, role),
    CHECK (completed + failed = attempts)
) WITHOUT ROWID;
INSERT INTO endgame_stats_new
    SELECT (SELECT value FROM sync_meta WHERE key = 'device_id'), type_id, role, attempts,
           completed, failed, total_ms, best_ms, correct_moves, attempted_moves, hints_level1,
           hints_level2, featured_done, last_practiced_ms, last_utc_offset_s, learned_score
    FROM endgame_stats;
DROP TABLE endgame_stats;
ALTER TABLE endgame_stats_new RENAME TO endgame_stats;

CREATE TABLE sync_tombstones (
    origin        BLOB    NOT NULL CHECK (length(origin) = 16),
    origin_seq    INTEGER NOT NULL CHECK (origin_seq >= 1),
    ord           INTEGER NOT NULL,
    kind          TEXT    NOT NULL CHECK (kind IN ('erase_all', 'delete_run')),
    set_id        BLOB    CHECK (set_id IS NULL OR length(set_id) = 16),
    cycles        TEXT,
    PRIMARY KEY (origin, origin_seq),
    CHECK ((kind = 'erase_all' AND set_id IS NULL AND cycles IS NULL)
        OR (kind = 'delete_run' AND set_id IS NOT NULL AND cycles IS NOT NULL))
) WITHOUT ROWID;
"""
"""Device identity and log order (§16.1): `sync_meta` with this device's random id and its next
sequence number; `events` rebuilt (as in migrations 2 and 3) with `origin`, `origin_seq` and
`ord`, which keep the old `id` order exactly (`ord_k = k + max_{j ≤ k}(ts_ms_j - j)` over the
rows in `id` order, needing SQLite ≥ 3.25 for the windows); `endgame_stats` keyed by origin
first (§12.12); and the empty `sync_tombstones` (§16.3)."""

ENDGAME_ATTEMPTS_NO_DELETE = """CREATE TRIGGER endgame_attempts_no_delete BEFORE DELETE ON
    endgame_attempts BEGIN SELECT RAISE(ABORT, 'endgame attempts are append-only'); END;"""

SCHEMA_V7 = f"""
DROP TABLE endgame_stats;

CREATE TABLE endgame_attempts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    origin          BLOB    NOT NULL CHECK (length(origin) = 16),
    origin_seq      INTEGER NOT NULL CHECK (origin_seq >= 1),
    ord             INTEGER NOT NULL,
    ts_ms           INTEGER NOT NULL,
    utc_offset_s    INTEGER NOT NULL,
    position_id     BLOB    NOT NULL CHECK (length(position_id) = 16),
    target          TEXT    NOT NULL CHECK (target IN ('win', 'draw')),
    orientation     INTEGER NOT NULL CHECK (orientation BETWEEN 0 AND 3),
    seed            INTEGER NOT NULL CHECK (seed BETWEEN 0 AND 4294967295),
    mode            TEXT    NOT NULL
                    CHECK (mode IN ('normal', 'hard', 'harder', 'practice', 'retry')),
    rated           INTEGER NOT NULL CHECK (rated IN (0, 1)),
    outcome         TEXT    NOT NULL CHECK (outcome IN ('success', 'failure')),
    reason          TEXT    NOT NULL,
    position_rating INTEGER NOT NULL CHECK (position_rating BETWEEN 0 AND 5000),
    user_rating     INTEGER NOT NULL CHECK (user_rating BETWEEN 0 AND 5000),
    user_moves      INTEGER NOT NULL CHECK (user_moves >= 0),
    duration_ms     INTEGER NOT NULL CHECK (duration_ms >= 0),
    threshold       INTEGER NOT NULL CHECK (threshold BETWEEN 50 AND 99),
    UNIQUE (origin, origin_seq),
    CHECK (rated = 0 OR mode IN ('normal', 'hard', 'harder')),
    CHECK ((outcome = 'success' AND reason IN ('chance', 'mate', 'held', 'game_end'))
        OR (outcome = 'failure' AND reason IN ('mistake', 'hint', 'stall', 'drawn')))
);
CREATE INDEX endgame_attempts_by_ord ON endgame_attempts (ord, origin, origin_seq);

CREATE TRIGGER endgame_attempts_no_update BEFORE UPDATE ON endgame_attempts
    BEGIN SELECT RAISE(ABORT, 'endgame attempts are append-only'); END;
{ENDGAME_ATTEMPTS_NO_DELETE}
"""
"""Rated endgames (§5.3, §12.10): drops the themed trainer's `endgame_stats` (aggregates that
cannot become attempts; the backup before migrating keeps them) and creates the append-only
`endgame_attempts`, which shares the log order and the device counter with `events` (§16.1)."""

PUZZLE_ATTEMPTS_NO_DELETE = """CREATE TRIGGER puzzle_attempts_no_delete BEFORE DELETE ON
    puzzle_attempts BEGIN SELECT RAISE(ABORT, 'puzzle attempts are append-only'); END;"""

SCHEMA_V8 = f"""
CREATE TABLE puzzle_attempts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    origin          BLOB    NOT NULL CHECK (length(origin) = 16),
    origin_seq      INTEGER NOT NULL CHECK (origin_seq >= 1),
    ord             INTEGER NOT NULL,
    ts_ms           INTEGER NOT NULL,
    utc_offset_s    INTEGER NOT NULL,
    pool_id         BLOB    NOT NULL CHECK (length(pool_id) = 16),
    puzzle_index    INTEGER NOT NULL CHECK (puzzle_index BETWEEN 0 AND 999999),
    mode            TEXT    NOT NULL CHECK (mode IN ('normal', 'hard', 'harder', 'practice')),
    rated           INTEGER NOT NULL CHECK (rated IN (0, 1)),
    outcome         TEXT    NOT NULL CHECK (outcome IN ('success', 'failure')),
    reason          TEXT    NOT NULL,
    puzzle_rating   INTEGER NOT NULL CHECK (puzzle_rating BETWEEN 0 AND 5000),
    user_rating     INTEGER NOT NULL CHECK (user_rating BETWEEN 0 AND 5000),
    duration_ms     INTEGER NOT NULL CHECK (duration_ms >= 0),
    UNIQUE (origin, origin_seq),
    CHECK (rated = 0 OR mode IN ('normal', 'hard', 'harder')),
    CHECK ((outcome = 'success' AND reason = 'solved')
        OR (outcome = 'failure' AND reason IN ('mistake', 'hint')))
);
CREATE INDEX puzzle_attempts_by_ord ON puzzle_attempts (ord, origin, origin_seq);

CREATE TRIGGER puzzle_attempts_no_update BEFORE UPDATE ON puzzle_attempts
    BEGIN SELECT RAISE(ABORT, 'puzzle attempts are append-only'); END;
{PUZZLE_ATTEMPTS_NO_DELETE}
"""
"""Rated puzzles (§5.3, §17.3): the append-only `puzzle_attempts`, which shares the log order
and the device counter with `events` (§16.1)."""

MISTAKES_NO_DELETE = """CREATE TRIGGER mistakes_no_delete BEFORE DELETE ON mistakes
    BEGIN SELECT RAISE(ABORT, 'mistakes are append-only'); END;"""

SCHEMA_V9 = f"""
CREATE TABLE mistakes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    origin       BLOB    NOT NULL CHECK (length(origin) = 16),
    origin_seq   INTEGER NOT NULL CHECK (origin_seq >= 1),
    ord          INTEGER NOT NULL,
    ts_ms        INTEGER NOT NULL,
    utc_offset_s INTEGER NOT NULL,
    kind         TEXT    NOT NULL CHECK (kind IN ('missed', 'corrected', 'cleared')),
    set_id       BLOB    CHECK (set_id IS NULL OR length(set_id) = 16),
    puzzle_index INTEGER CHECK (puzzle_index IS NULL OR puzzle_index BETWEEN 0 AND 999999),
    mode         TEXT    CHECK (mode IS NULL OR mode IN (
                     'training', 'free_play', 'rated', 'practice', 'correct')),
    UNIQUE (origin, origin_seq),
    CHECK ((kind = 'missed'    AND set_id IS NOT NULL AND puzzle_index IS NOT NULL
                               AND mode IS NOT NULL)
        OR (kind = 'corrected' AND set_id IS NOT NULL AND puzzle_index IS NOT NULL
                               AND mode = 'correct')
        OR (kind = 'cleared'   AND puzzle_index IS NULL AND mode IS NULL))
);
CREATE INDEX mistakes_by_ord ON mistakes (ord, origin, origin_seq);

CREATE TRIGGER mistakes_no_update BEFORE UPDATE ON mistakes
    BEGIN SELECT RAISE(ABORT, 'mistakes are append-only'); END;
{MISTAKES_NO_DELETE}
"""
"""Correct mistakes (§5.3, §5.4 *Mistakes*): the append-only `mistakes` log, which shares the
log order and the device counter with `events` (§16.1). It starts empty: no earlier history is
read into it."""

MIGRATIONS: tuple[str, ...] = (
    SCHEMA_V1,
    SCHEMA_V2,
    SCHEMA_V3,
    SCHEMA_V4,
    SCHEMA_V5,
    SCHEMA_V6,
    SCHEMA_V7,
    SCHEMA_V8,
    SCHEMA_V9,
)
"""Migration *n* (1-based) brings the schema from version n - 1 to n. Append only."""

SCHEMA_VERSION = len(MIGRATIONS)

MIGRATION_BACKUPS_KEPT = 3
"""The newest copies made before migrating that are kept (§16.8)."""

_MIGRATION_BACKUP = re.compile(r"trainer-v(\d+)-(\d{8}T\d{6}Z)(?:-([1-9]\d*))?\.sqlite3")
"""`trainer-v{old version}-{stamp}.sqlite3`, `-{n}` before the extension if the name was taken."""


class SchemaVersionError(RuntimeError):
    """The database was written by a newer version of the app."""


class MigrationBackupError(OSError):
    """The copy before migrating could not be written, so nothing was migrated (§5.2, §16.8)."""


def connect(
    path: Path | str, *, backups_dir: Path | None = None, clock: Clock | None = None
) -> sqlite3.Connection:
    """Open (creating if needed) and migrate the event database at `path` (or ":memory:").

    With `backups_dir`, an on-disk database that has migrations pending is first copied there
    (`backup_before_migrating`), timed by `clock`. The connection is in autocommit mode; group
    writes with `transaction`.
    """
    if backups_dir is not None and clock is None:
        raise ValueError("the copy before migrating needs a clock for its name")
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")  # in-memory databases stay "memory"
        # §5.2: with WAL, sync at checkpoints, not on every commit (each move is one)
        conn.execute("PRAGMA synchronous = NORMAL")
        if backups_dir is not None:
            assert clock is not None
            backup_before_migrating(conn, backups_dir, clock.now().ts_ms)
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def backup_stamp(ts_ms: int) -> str:
    """A backup's `{stamp}` (§16.8): the UTC time `ts_ms` as `YYYYMMDDTHHMMSSZ`."""
    return datetime.fromtimestamp(ts_ms / 1000, UTC).strftime("%Y%m%dT%H%M%SZ")


def unused_name(folder: Path, stem: str, suffix: str) -> Path:
    """`folder/{stem}{suffix}`, or with `-2`, `-3`, … before the suffix if that exists (§16.8)."""
    candidate = folder / f"{stem}{suffix}"
    number = 1
    while candidate.exists():
        number += 1
        candidate = folder / f"{stem}-{number}{suffix}"
    return candidate


def backup_before_migrating(conn: sqlite3.Connection, folder: Path, ts_ms: int) -> Path | None:
    """Copy the database with SQLite's backup API before its first pending migration (§5.2):
    only an on-disk database with 1 ≤ `user_version` < `SCHEMA_VERSION`. Returns the copy, or
    `None` when none was needed. Keeps the newest `MIGRATION_BACKUPS_KEPT` copies.

    Raises `MigrationBackupError` if the copy cannot be written; a partial copy is removed.
    """
    version = schema_version(conn)
    on_disk = conn.execute("PRAGMA database_list").fetchone()[2] != ""
    if not on_disk or not 1 <= version < SCHEMA_VERSION:
        return None
    target: Path | None = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        target = unused_name(folder, f"trainer-v{version}-{backup_stamp(ts_ms)}", ".sqlite3")
        copy = sqlite3.connect(target)
        try:
            conn.backup(copy)
            copy.execute("PRAGMA journal_mode = DELETE")  # one self-contained file, not WAL
        finally:
            copy.close()
    except (OSError, sqlite3.Error) as exc:
        if target is not None:
            with suppress(OSError):
                target.unlink(missing_ok=True)
        raise MigrationBackupError(
            f"cannot copy the database to {folder} before migrating it: {exc}"
        ) from exc
    _prune_migration_backups(folder)
    return target


def _prune_migration_backups(folder: Path) -> None:
    """Delete all but the newest `MIGRATION_BACKUPS_KEPT` copies made before migrating (newest:
    by stamp, then number). Nothing else in the folder is touched; a copy that cannot be deleted
    is logged and left."""
    found = []
    for path in folder.glob("trainer-v*-*.sqlite3"):
        match = _MIGRATION_BACKUP.fullmatch(path.name)
        if match is not None and path.is_file():
            found.append((match[2], int(match[3] or 1), path))
    found.sort(reverse=True)
    for _, _, path in found[MIGRATION_BACKUPS_KEPT:]:
        try:
            path.unlink()
        except OSError as exc:
            _log.warning("cannot delete the old database copy %s: %s", path, exc)


def schema_version(conn: sqlite3.Connection) -> int:
    version: int = conn.execute("PRAGMA user_version").fetchone()[0]
    return version


def migrate(conn: sqlite3.Connection, migrations: tuple[str, ...] = MIGRATIONS) -> None:
    """Apply pending migrations, each in its own transaction together with its version bump.

    Foreign keys are not enforced while they run and checked before each commit (SQLite's way
    of rebuilding a table): dropping the old `events` would otherwise look up every row's moves
    one by one (`shown_id` has no index), minutes for a long history (§5.3)."""
    current = schema_version(conn)
    if current > len(migrations):
        raise SchemaVersionError(
            f"database schema version {current} is newer than supported ({len(migrations)})"
        )
    if current == len(migrations):
        return
    with _foreign_keys_unenforced(conn) as check:
        for number in range(current + 1, len(migrations) + 1):
            script = migrations[number - 1]
            try:
                # executescript runs the whole script after the BEGIN, keeping it atomic
                conn.executescript(f"BEGIN IMMEDIATE;\n{script}\n")
                check()
                conn.execute(f"PRAGMA user_version = {number}")
                conn.execute("COMMIT")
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


@contextmanager
def deleting_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """A write transaction that may delete many events (§5.1): foreign keys are not enforced
    in it and are checked (`PRAGMA foreign_key_check`) before it commits, so a violation still
    rolls it back. Enforced, each deleted event would look up its moves one by one (`shown_id`
    has no index): quadratic, 20 s to replace a 25,000-event log."""
    with _foreign_keys_unenforced(conn) as check, transaction(conn):
        yield conn
        check()


@contextmanager
def _foreign_keys_unenforced(conn: sqlite3.Connection) -> Iterator[Callable[[], None]]:
    """Turn foreign-key enforcement off (outside a transaction: the pragma does nothing inside
    one) and back on afterwards; yields the check to run before committing, which raises
    `sqlite3.IntegrityError` for a row whose reference does not hold. A connection that does
    not enforce them is left alone. SQLite before 3.26 would not carry a self-reference along
    when a table is renamed with enforcement off (migrations 2, 3 and 6 do): enforced there."""
    enforced = conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    lifted = enforced and not conn.in_transaction and sqlite3.sqlite_version_info >= (3, 26)

    def check() -> None:
        if lifted and conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise sqlite3.IntegrityError("FOREIGN KEY constraint failed")

    if lifted:
        conn.execute("PRAGMA foreign_keys = OFF")
    try:
        yield check
    finally:
        if lifted:
            conn.execute("PRAGMA foreign_keys = ON")

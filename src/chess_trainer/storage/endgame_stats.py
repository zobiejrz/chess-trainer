"""Endgame statistics aggregates in the database. See SPEC.md §5.3 and §12.12.

One row per device (`origin`, §16.1) and (endgame type, role) with sums only: individual attempts
are never stored (§12.1). The rows are not derived from the event log (there are no events for
endgames), so unlike a cache they cannot be rebuilt: "Erase data" deletes them with the events.
A device writes only its own rows (`write`); readers see every origin's rows combined
(`read_one`, `read_all`, by `endgames.scoring.combine`). The arithmetic of an attempt is
`endgames.scoring.apply_attempt`; this module only reads and writes rows.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from chess_trainer.endgames.codec import Role
from chess_trainer.endgames.scoring import EndgameAggregate, combine
from chess_trainer.storage import sync_meta

_COLUMNS = (
    "type_id, role, attempts, completed, failed, total_ms, best_ms, correct_moves, "
    "attempted_moves, hints_level1, hints_level2, featured_done, last_practiced_ms, "
    "last_utc_offset_s, learned_score"
)


def _role_name(role: Role) -> str:
    return role.name.lower()


def _aggregate(row: tuple[Any, ...]) -> EndgameAggregate:
    (type_id, role, attempts, completed, failed, total_ms, best_ms, correct, attempted) = row[:9]
    (h1, h2, featured, last_ms, last_offset, learned) = row[9:]
    return EndgameAggregate(
        type_id=type_id,
        role=Role[role.upper()],
        attempts=attempts,
        completed=completed,
        failed=failed,
        total_ms=total_ms,
        best_ms=best_ms,
        correct_moves=correct,
        attempted_moves=attempted,
        hints_level1=h1,
        hints_level2=h2,
        featured_done=tuple(json.loads(featured)),
        last_practiced_ms=last_ms,
        last_utc_offset_s=last_offset,
        learned=learned,
    )


def _combined(rows: Iterable[tuple[Any, ...]]) -> list[EndgameAggregate]:
    """`(origin, *columns)` rows combined per (type, role), ordered by type and role."""
    grouped: dict[tuple[str, str], dict[uuid.UUID, EndgameAggregate]] = defaultdict(dict)
    for origin, *columns in rows:
        grouped[columns[0], columns[1]][uuid.UUID(bytes=origin)] = _aggregate(tuple(columns))
    return [combine(grouped[key]) for key in sorted(grouped)]


def read_one(conn: sqlite3.Connection, type_id: str, role: Role) -> EndgameAggregate | None:
    """The combined aggregate of (`type_id`, `role`) over every origin; `None` if none has one."""
    found = _combined(
        conn.execute(
            f"SELECT origin, {_COLUMNS} FROM endgame_stats WHERE type_id = ? AND role = ?",
            (type_id, _role_name(role)),
        )
    )
    return found[0] if found else None


def read_all(conn: sqlite3.Connection) -> list[EndgameAggregate]:
    """Every combined aggregate, ordered by type and role."""
    return _combined(conn.execute(f"SELECT origin, {_COLUMNS} FROM endgame_stats"))


def read_own(conn: sqlite3.Connection, type_id: str, role: Role) -> EndgameAggregate | None:
    """This device's own row of (`type_id`, `role`), if it has one."""
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM endgame_stats WHERE origin = ? AND type_id = ? AND role = ?",
        (sync_meta.device_id(conn).bytes, type_id, _role_name(role)),
    ).fetchone()
    return None if row is None else _aggregate(row)


def read_origin(conn: sqlite3.Connection, origin: uuid.UUID) -> list[EndgameAggregate]:
    """Every row of one origin, ordered by type and role (save files, §16.9, §16.12)."""
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM endgame_stats WHERE origin = ? ORDER BY type_id, role",
        (origin.bytes,),
    )
    return [_aggregate(row) for row in rows]


def read_every_origin(conn: sqlite3.Connection) -> list[tuple[uuid.UUID, EndgameAggregate]]:
    """Every row of every origin, uncombined, ordered by (origin bytes, type, role) as a save
    file holds them (§16.5, §16.9)."""
    rows = conn.execute(
        f"SELECT origin, {_COLUMNS} FROM endgame_stats ORDER BY origin, type_id, role"
    )
    return [(uuid.UUID(bytes=origin), _aggregate(tuple(columns))) for origin, *columns in rows]


def replace_every_origin(
    conn: sqlite3.Connection, rows: Iterable[tuple[uuid.UUID, EndgameAggregate]]
) -> None:
    """Replace the whole table by `rows` (a restore, §16.11). Call inside a transaction."""
    conn.execute("DELETE FROM endgame_stats")
    for origin, aggregate in rows:
        _insert(conn, origin, aggregate)


def _insert(conn: sqlite3.Connection, origin: uuid.UUID, a: EndgameAggregate) -> None:
    conn.execute(
        f"INSERT OR REPLACE INTO endgame_stats (origin, {_COLUMNS}) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            origin.bytes,
            a.type_id,
            _role_name(a.role),
            a.attempts,
            a.completed,
            a.failed,
            a.total_ms,
            a.best_ms,
            a.correct_moves,
            a.attempted_moves,
            a.hints_level1,
            a.hints_level2,
            json.dumps(list(a.featured_done)),
            a.last_practiced_ms,
            a.last_utc_offset_s,
            a.learned,
        ),
    )


def write(conn: sqlite3.Connection, a: EndgameAggregate) -> None:
    """Write this device's row of `a`'s (type, role), replacing it (§12.12)."""
    _insert(conn, sync_meta.device_id(conn), a)


def replace_origin(
    conn: sqlite3.Connection, origin: uuid.UUID, aggregates: Iterable[EndgameAggregate]
) -> None:
    """Replace every row of `origin` by `aggregates` (restore and merge, §16.11, §16.12). Call
    inside a transaction."""
    conn.execute("DELETE FROM endgame_stats WHERE origin = ?", (origin.bytes,))
    for aggregate in aggregates:
        _insert(conn, origin, aggregate)

"""Endgame statistics aggregates in the database. See SPEC.md §5.3 and §12.12.

One row per (endgame type, role) with sums only: individual attempts are never stored (§12.1).
The rows are not derived from the event log (there are no events for endgames), so unlike a cache
they cannot be rebuilt: "Erase data" deletes them with the events. The arithmetic of an attempt
is `endgames.scoring.apply_attempt`; this module only reads and writes rows.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from chess_puzzle_trainer.endgames.codec import Role
from chess_puzzle_trainer.endgames.scoring import EndgameAggregate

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


def read_one(conn: sqlite3.Connection, type_id: str, role: Role) -> EndgameAggregate | None:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM endgame_stats WHERE type_id = ? AND role = ?",
        (type_id, _role_name(role)),
    ).fetchone()
    return None if row is None else _aggregate(row)


def read_all(conn: sqlite3.Connection) -> list[EndgameAggregate]:
    rows = conn.execute(f"SELECT {_COLUMNS} FROM endgame_stats ORDER BY type_id, role").fetchall()
    return [_aggregate(row) for row in rows]


def write(conn: sqlite3.Connection, a: EndgameAggregate) -> None:
    conn.execute(
        f"INSERT OR REPLACE INTO endgame_stats ({_COLUMNS}) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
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

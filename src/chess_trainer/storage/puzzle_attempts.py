"""The `puzzle_attempts` table: one append-only row per decided rated-puzzle attempt. See SPEC.md
§5.3, §5.4 *Puzzle attempts*, §17.3 and §16.1.

The twin of `storage.endgame_attempts`: an attempt belongs to no set or cycle, so it has a table
of its own beside `events`, sharing the log machinery (`origin` and `origin_seq` from this
device's counter, `ord` on the hybrid clock, read in log order `(ord, origin, origin_seq)`). Rows
are never updated and deleted only by Erase data, an `erase_all` tombstone (`delete_before`) and
Restore / Undo (`replace_all`). Every attempt counts: there is no effective-log filtering.

The functions take a connection and write inside the caller's transaction; `EventStore` wraps
them with its clock and device id.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from chess_trainer.storage import sync_meta
from chess_trainer.storage.db import PUZZLE_ATTEMPTS_NO_DELETE
from chess_trainer.storage.endgame_attempts import AttemptError, Mode, Outcome

__all__ = [
    "MODES",
    "Mode",
    "Outcome",
    "PuzzleAttempt",
    "PuzzleAttemptResult",
    "PuzzleReason",
]

MODES = frozenset({Mode.NORMAL, Mode.HARD, Mode.HARDER, Mode.PRACTICE})
"""The modes a puzzle attempt may have (no retry, §17.4)."""


class PuzzleReason(StrEnum):
    """Why the outcome was decided (§17.3)."""

    SOLVED = "solved"
    MISTAKE = "mistake"
    HINT = "hint"


REASONS: dict[Outcome, frozenset[PuzzleReason]] = {
    Outcome.SUCCESS: frozenset({PuzzleReason.SOLVED}),
    Outcome.FAILURE: frozenset({PuzzleReason.MISTAKE, PuzzleReason.HINT}),
}

MAX_RATING = 5000
MAX_INDEX = 999_999
"""A `.wpset` holds at most 1,000,000 puzzles (§3)."""
POOL_ID_BYTES = 16


@dataclass(frozen=True, slots=True)
class PuzzleAttemptResult:
    """What a decided attempt records (§5.4): every column but the log's own and the time.
    `rated` follows the mode."""

    pool_id: uuid.UUID
    puzzle_index: int
    mode: Mode
    outcome: Outcome
    reason: PuzzleReason
    puzzle_rating: int
    user_rating: int
    duration_ms: int

    def __post_init__(self) -> None:
        check_values(
            pool_id=self.pool_id,
            puzzle_index=self.puzzle_index,
            mode=self.mode,
            rated=self.rated,
            outcome=self.outcome,
            reason=self.reason,
            puzzle_rating=self.puzzle_rating,
            user_rating=self.user_rating,
            duration_ms=self.duration_ms,
        )

    @property
    def rated(self) -> bool:
        return self.mode.rated


@dataclass(frozen=True, slots=True)
class PuzzleAttempt:
    """One row of `puzzle_attempts` (§5.3) without its local `id`."""

    origin: uuid.UUID
    origin_seq: int
    ord: int
    ts_ms: int
    utc_offset_s: int
    pool_id: uuid.UUID
    puzzle_index: int
    mode: Mode
    rated: bool
    """What the rating reads (§17.5), not the mode."""
    outcome: Outcome
    reason: PuzzleReason
    puzzle_rating: int
    user_rating: int
    duration_ms: int

    def __post_init__(self) -> None:
        if not self.origin_seq >= 1:
            raise AttemptError(f"origin_seq must be at least 1: {self.origin_seq}")
        check_values(
            pool_id=self.pool_id,
            puzzle_index=self.puzzle_index,
            mode=self.mode,
            rated=self.rated,
            outcome=self.outcome,
            reason=self.reason,
            puzzle_rating=self.puzzle_rating,
            user_rating=self.user_rating,
            duration_ms=self.duration_ms,
        )

    @property
    def identity(self) -> tuple[uuid.UUID, int]:
        """Its global identity, `(origin, origin_seq)` (§16.1)."""
        return (self.origin, self.origin_seq)

    @property
    def log_key(self) -> tuple[int, bytes, int]:
        """Its place in the log order: `(ord, origin bytes, origin_seq)` (§16.1)."""
        return (self.ord, self.origin.bytes, self.origin_seq)

    @property
    def success(self) -> bool:
        return self.outcome is Outcome.SUCCESS

    @property
    def position_rating(self) -> int:
        """The puzzle's rating, under the name `endgames.rating` reads (§17.5)."""
        return self.puzzle_rating


def _int_in(name: str, value: object, low: int, high: int | None = None) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AttemptError(f"{name} must be an integer: {value!r}")
    if value < low or (high is not None and value > high):
        bound = f"at least {low}" if high is None else f"in {low}..{high}"
        raise AttemptError(f"{name} must be {bound}: {value}")


def check_values(
    *,
    pool_id: uuid.UUID,
    puzzle_index: int,
    mode: Mode,
    rated: bool,
    outcome: Outcome,
    reason: PuzzleReason,
    puzzle_rating: int,
    user_rating: int,
    duration_ms: int,
) -> None:
    """The table's checks (§5.3); raises `AttemptError` for the first one that fails."""
    if not isinstance(pool_id, uuid.UUID):
        raise AttemptError(f"pool_id must be a UUID: {pool_id!r}")
    for name, value, kind in (
        ("mode", mode, Mode),
        ("outcome", outcome, Outcome),
        ("reason", reason, PuzzleReason),
    ):
        if not isinstance(value, kind):
            raise AttemptError(f"{name} is not a {kind.__name__}: {value!r}")
    if mode not in MODES:
        raise AttemptError(f"a puzzle attempt has no mode {mode}")
    _int_in("puzzle_index", puzzle_index, 0, MAX_INDEX)
    if not isinstance(rated, bool):
        raise AttemptError(f"rated must be a bool: {rated!r}")
    if rated and not mode.rated:
        raise AttemptError(f"only an attempt of a rated mode is rated, not {mode}")
    if reason not in REASONS[outcome]:
        raise AttemptError(f"{outcome} has no reason {reason}")
    _int_in("puzzle_rating", puzzle_rating, 0, MAX_RATING)
    _int_in("user_rating", user_rating, 0, MAX_RATING)
    _int_in("duration_ms", duration_ms, 0)


# --- the database --------------------------------------------------------------------------

COLUMNS = (
    "origin, origin_seq, ord, ts_ms, utc_offset_s, pool_id, puzzle_index, mode, rated, outcome, "
    "reason, puzzle_rating, user_rating, duration_ms"
)
_INSERT = f"INSERT INTO puzzle_attempts ({COLUMNS}) VALUES ({', '.join('?' * 14)})"
_LOG_ORDER = "ord, origin, origin_seq"


def _row(a: PuzzleAttempt) -> tuple[object, ...]:
    return (
        a.origin.bytes,
        a.origin_seq,
        a.ord,
        a.ts_ms,
        a.utc_offset_s,
        a.pool_id.bytes,
        a.puzzle_index,
        a.mode.value,
        int(a.rated),
        a.outcome.value,
        a.reason.value,
        a.puzzle_rating,
        a.user_rating,
        a.duration_ms,
    )


def _attempt(row: tuple[Any, ...]) -> PuzzleAttempt:
    (origin, seq, ord_, ts, offset, pool, index, mode, rated) = row[:9]
    (outcome, reason, puzzle_rating, user_rating, duration) = row[9:]
    return PuzzleAttempt(
        origin=uuid.UUID(bytes=origin),
        origin_seq=seq,
        ord=ord_,
        ts_ms=ts,
        utc_offset_s=offset,
        pool_id=uuid.UUID(bytes=pool),
        puzzle_index=index,
        mode=Mode(mode),
        rated=bool(rated),
        outcome=Outcome(outcome),
        reason=PuzzleReason(reason),
        puzzle_rating=puzzle_rating,
        user_rating=user_rating,
        duration_ms=duration,
    )


def append(
    conn: sqlite3.Connection,
    origin: uuid.UUID,
    ord_: int,
    ts_ms: int,
    utc_offset_s: int,
    result: PuzzleAttemptResult,
) -> PuzzleAttempt:
    """Append one attempt of this device, numbered from its counter (§16.1). Call inside the
    append's transaction, `ord_` being the hybrid clock's next value."""
    attempt = PuzzleAttempt(
        origin=origin,
        origin_seq=sync_meta.take_seq(conn),
        ord=ord_,
        ts_ms=ts_ms,
        utc_offset_s=utc_offset_s,
        pool_id=result.pool_id,
        puzzle_index=result.puzzle_index,
        mode=result.mode,
        rated=result.rated,
        outcome=result.outcome,
        reason=result.reason,
        puzzle_rating=result.puzzle_rating,
        user_rating=result.user_rating,
        duration_ms=result.duration_ms,
    )
    conn.execute(_INSERT, _row(attempt))
    return attempt


def insert(conn: sqlite3.Connection, attempts: Iterable[PuzzleAttempt]) -> None:
    """Insert attempts as they are, with new local ids (a merge or a restore). Call inside a
    transaction."""
    conn.executemany(_INSERT, [_row(a) for a in attempts])


def read_all(conn: sqlite3.Connection) -> list[PuzzleAttempt]:
    """Every attempt, in log order (§5.2)."""
    return [
        _attempt(row)
        for row in conn.execute(f"SELECT {COLUMNS} FROM puzzle_attempts ORDER BY {_LOG_ORDER}")
    ]


def identities(conn: sqlite3.Connection) -> set[tuple[bytes, int]]:
    """Every attempt's `(origin bytes, origin_seq)`."""
    return {
        (origin, seq)
        for origin, seq in conn.execute("SELECT origin, origin_seq FROM puzzle_attempts")
    }


def count_before(conn: sqlite3.Connection, key: tuple[int, bytes, int]) -> int:
    """How many attempts sort before `key` (what an `erase_all` there covers, §16.3)."""
    (count,) = conn.execute(
        f"SELECT COUNT(*) FROM puzzle_attempts WHERE ({_LOG_ORDER}) < (?, ?, ?)", key
    ).fetchone()
    assert isinstance(count, int)
    return count


def delete_before(conn: sqlite3.Connection, key: tuple[int, bytes, int] | None = None) -> int:
    """Delete every attempt that sorts before `key`, or every attempt with no key (Erase data,
    an `erase_all`, §5.1, §16.3); returns how many. Lifts and restores the delete trigger; call
    inside the deletion's transaction."""
    conn.execute("DROP TRIGGER puzzle_attempts_no_delete")
    if key is None:
        deleted = conn.execute("DELETE FROM puzzle_attempts").rowcount
    else:
        deleted = conn.execute(
            f"DELETE FROM puzzle_attempts WHERE ({_LOG_ORDER}) < (?, ?, ?)", key
        ).rowcount
    conn.execute(PUZZLE_ATTEMPTS_NO_DELETE)
    return deleted


def replace_all(conn: sqlite3.Connection, attempts: Iterable[PuzzleAttempt]) -> None:
    """Replace the whole table by `attempts`, with new ids from 1 (a restore or undo, §16.11).
    Call inside the restore's transaction."""
    delete_before(conn)
    conn.execute("DELETE FROM sqlite_sequence WHERE name = 'puzzle_attempts'")
    insert(conn, attempts)

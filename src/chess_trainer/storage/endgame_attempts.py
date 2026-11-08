"""The `endgame_attempts` table: one append-only row per decided rated-endgame attempt. See SPEC.md
§5.3, §5.4 *Endgame attempts*, §12.10 and §16.1; DESIGN §13 of docs/endgames/DESIGN.md.

An attempt belongs to no set or cycle, so it is a table of its own beside `events`, sharing the
log machinery: `origin` and `origin_seq` from this device's counter (`sync_meta.take_seq`), `ord`
on the hybrid clock over events, attempts and tombstones (the caller's, `EventStore`), read in
log order `(ord, origin, origin_seq)`. Rows are never updated (a trigger forbids it) and deleted
only by the user actions of SPEC §5.1: Erase data and an `erase_all` tombstone (`delete_before`),
Restore and Undo (`replace_all`). `delete_run` never touches them. Every attempt counts: there
is no effective-log filtering (§5.4).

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
from chess_trainer.storage.db import ENDGAME_ATTEMPTS_NO_DELETE


class Target(StrEnum):
    """The result the user plays for (§12.6)."""

    WIN = "win"
    DRAW = "draw"


class Mode(StrEnum):
    """How the attempt was served (§12.12); `retry` replays a position (§12.10)."""

    NORMAL = "normal"
    HARD = "hard"
    HARDER = "harder"
    PRACTICE = "practice"
    RETRY = "retry"

    @property
    def rated(self) -> bool:
        """A rated mode: its attempts count for the rating (§12.11)."""
        return self in RATED_MODES


RATED_MODES = frozenset({Mode.NORMAL, Mode.HARD, Mode.HARDER})


class Outcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"


class Reason(StrEnum):
    """Why the outcome was decided (§12.10): a success's is how completion was first reached."""

    CHANCE = "chance"
    MATE = "mate"
    HELD = "held"
    GAME_END = "game_end"
    MISTAKE = "mistake"
    HINT = "hint"
    STALL = "stall"
    DRAWN = "drawn"


REASONS: dict[Outcome, frozenset[Reason]] = {
    Outcome.SUCCESS: frozenset({Reason.CHANCE, Reason.MATE, Reason.HELD, Reason.GAME_END}),
    Outcome.FAILURE: frozenset({Reason.MISTAKE, Reason.HINT, Reason.STALL, Reason.DRAWN}),
}
"""The reasons each outcome allows (the table's check, §5.3)."""

MAX_SEED = 2**32 - 1
MAX_RATING = 5000
MIN_THRESHOLD, MAX_THRESHOLD = 50, 99
POSITION_ID_BYTES = 16


class AttemptError(ValueError):
    """Values the `endgame_attempts` table's checks reject (§5.3)."""


@dataclass(frozen=True, slots=True)
class AttemptResult:
    """What a decided attempt records (§5.4): every column but the log's own (`origin`,
    `origin_seq`, `ord`) and the time, which the store assigns on append. `rated` follows the
    mode: every attempt of a rated mode is rated, no other is (§5.4)."""

    position_id: bytes
    target: Target
    orientation: int
    seed: int
    mode: Mode
    outcome: Outcome
    reason: Reason
    position_rating: int
    user_rating: int
    user_moves: int
    duration_ms: int
    threshold: int

    def __post_init__(self) -> None:
        check_values(
            position_id=self.position_id,
            target=self.target,
            orientation=self.orientation,
            seed=self.seed,
            mode=self.mode,
            rated=self.rated,
            outcome=self.outcome,
            reason=self.reason,
            position_rating=self.position_rating,
            user_rating=self.user_rating,
            user_moves=self.user_moves,
            duration_ms=self.duration_ms,
            threshold=self.threshold,
        )

    @property
    def rated(self) -> bool:
        return self.mode.rated


@dataclass(frozen=True, slots=True)
class EndgameAttempt:
    """One row of `endgame_attempts` (§5.3) without its local `id`."""

    origin: uuid.UUID
    origin_seq: int
    ord: int
    ts_ms: int
    """When the outcome was decided (the wall clock: days and durations come from it)."""
    utc_offset_s: int
    position_id: bytes
    target: Target
    orientation: int
    seed: int
    mode: Mode
    rated: bool
    """What the rating reads (§12.11), not the mode."""
    outcome: Outcome
    reason: Reason
    position_rating: int
    user_rating: int
    user_moves: int
    duration_ms: int
    threshold: int

    def __post_init__(self) -> None:
        if not self.origin_seq >= 1:
            raise AttemptError(f"origin_seq must be at least 1: {self.origin_seq}")
        check_values(
            position_id=self.position_id,
            target=self.target,
            orientation=self.orientation,
            seed=self.seed,
            mode=self.mode,
            rated=self.rated,
            outcome=self.outcome,
            reason=self.reason,
            position_rating=self.position_rating,
            user_rating=self.user_rating,
            user_moves=self.user_moves,
            duration_ms=self.duration_ms,
            threshold=self.threshold,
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


def _int_in(name: str, value: object, low: int, high: int | None = None) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AttemptError(f"{name} must be an integer: {value!r}")
    if value < low or (high is not None and value > high):
        bound = f"at least {low}" if high is None else f"in {low}..{high}"
        raise AttemptError(f"{name} must be {bound}: {value}")


def check_values(
    *,
    position_id: bytes,
    target: Target,
    orientation: int,
    seed: int,
    mode: Mode,
    rated: bool,
    outcome: Outcome,
    reason: Reason,
    position_rating: int,
    user_rating: int,
    user_moves: int,
    duration_ms: int,
    threshold: int,
) -> None:
    """The table's checks (§5.3); raises `AttemptError` for the first one that fails."""
    if not isinstance(position_id, bytes) or len(position_id) != POSITION_ID_BYTES:
        raise AttemptError(f"position_id must be {POSITION_ID_BYTES} bytes: {position_id!r}")
    for name, value, kind in (
        ("target", target, Target),
        ("mode", mode, Mode),
        ("outcome", outcome, Outcome),
        ("reason", reason, Reason),
    ):
        if not isinstance(value, kind):
            raise AttemptError(f"{name} is not a {kind.__name__}: {value!r}")
    _int_in("orientation", orientation, 0, 3)
    _int_in("seed", seed, 0, MAX_SEED)
    if not isinstance(rated, bool):
        raise AttemptError(f"rated must be a bool: {rated!r}")
    if rated and not mode.rated:
        raise AttemptError(f"only an attempt of a rated mode is rated, not {mode}")
    if reason not in REASONS[outcome]:
        raise AttemptError(f"{outcome} has no reason {reason}")
    _int_in("position_rating", position_rating, 0, MAX_RATING)
    _int_in("user_rating", user_rating, 0, MAX_RATING)
    _int_in("user_moves", user_moves, 0)
    _int_in("duration_ms", duration_ms, 0)
    _int_in("threshold", threshold, MIN_THRESHOLD, MAX_THRESHOLD)


# --- the database --------------------------------------------------------------------------

COLUMNS = (
    "origin, origin_seq, ord, ts_ms, utc_offset_s, position_id, target, orientation, seed, mode, "
    "rated, outcome, reason, position_rating, user_rating, user_moves, duration_ms, threshold"
)
_INSERT = f"INSERT INTO endgame_attempts ({COLUMNS}) VALUES ({', '.join('?' * 18)})"
_LOG_ORDER = "ord, origin, origin_seq"


def _row(a: EndgameAttempt) -> tuple[object, ...]:
    return (
        a.origin.bytes,
        a.origin_seq,
        a.ord,
        a.ts_ms,
        a.utc_offset_s,
        a.position_id,
        a.target.value,
        a.orientation,
        a.seed,
        a.mode.value,
        int(a.rated),
        a.outcome.value,
        a.reason.value,
        a.position_rating,
        a.user_rating,
        a.user_moves,
        a.duration_ms,
        a.threshold,
    )


def _attempt(row: tuple[Any, ...]) -> EndgameAttempt:
    (origin, seq, ord_, ts, offset, position, target, orientation, seed, mode, rated) = row[:11]
    (outcome, reason, position_rating, user_rating, moves, duration, threshold) = row[11:]
    return EndgameAttempt(
        origin=uuid.UUID(bytes=origin),
        origin_seq=seq,
        ord=ord_,
        ts_ms=ts,
        utc_offset_s=offset,
        position_id=position,
        target=Target(target),
        orientation=orientation,
        seed=seed,
        mode=Mode(mode),
        rated=bool(rated),
        outcome=Outcome(outcome),
        reason=Reason(reason),
        position_rating=position_rating,
        user_rating=user_rating,
        user_moves=moves,
        duration_ms=duration,
        threshold=threshold,
    )


def append(
    conn: sqlite3.Connection,
    origin: uuid.UUID,
    ord_: int,
    ts_ms: int,
    utc_offset_s: int,
    result: AttemptResult,
) -> EndgameAttempt:
    """Append one attempt of this device, numbered from its counter (`next_seq` + 1, §16.1).
    Call inside the append's transaction, `ord_` being the hybrid clock's next value."""
    attempt = EndgameAttempt(
        origin=origin,
        origin_seq=sync_meta.take_seq(conn),
        ord=ord_,
        ts_ms=ts_ms,
        utc_offset_s=utc_offset_s,
        position_id=result.position_id,
        target=result.target,
        orientation=result.orientation,
        seed=result.seed,
        mode=result.mode,
        rated=result.rated,
        outcome=result.outcome,
        reason=result.reason,
        position_rating=result.position_rating,
        user_rating=result.user_rating,
        user_moves=result.user_moves,
        duration_ms=result.duration_ms,
        threshold=result.threshold,
    )
    conn.execute(_INSERT, _row(attempt))
    return attempt


def insert(conn: sqlite3.Connection, attempts: Iterable[EndgameAttempt]) -> None:
    """Insert attempts as they are, with new local ids (a merge or a restore, §16.11, §16.12).
    Call inside a transaction."""
    conn.executemany(_INSERT, [_row(a) for a in attempts])


def read_all(conn: sqlite3.Connection) -> list[EndgameAttempt]:
    """Every attempt, in log order (§5.2)."""
    return [
        _attempt(row)
        for row in conn.execute(f"SELECT {COLUMNS} FROM endgame_attempts ORDER BY {_LOG_ORDER}")
    ]


def identities(conn: sqlite3.Connection) -> set[tuple[bytes, int]]:
    """Every attempt's `(origin bytes, origin_seq)`."""
    return {
        (origin, seq)
        for origin, seq in conn.execute("SELECT origin, origin_seq FROM endgame_attempts")
    }


def max_ord(conn: sqlite3.Connection) -> int | None:
    value: int | None = conn.execute("SELECT MAX(ord) FROM endgame_attempts").fetchone()[0]
    return value


def count_before(conn: sqlite3.Connection, key: tuple[int, bytes, int]) -> int:
    """How many attempts sort before `key` (what an `erase_all` there covers, §16.3)."""
    (count,) = conn.execute(
        f"SELECT COUNT(*) FROM endgame_attempts WHERE ({_LOG_ORDER}) < (?, ?, ?)", key
    ).fetchone()
    assert isinstance(count, int)
    return count


def delete_before(conn: sqlite3.Connection, key: tuple[int, bytes, int] | None = None) -> int:
    """Delete every attempt (of any origin) that sorts before `key`, or every attempt with no
    key (Erase data, an `erase_all`, §5.1, §16.3); returns how many. Lifts and restores the
    delete trigger; call inside the deletion's transaction."""
    conn.execute("DROP TRIGGER endgame_attempts_no_delete")
    if key is None:
        deleted = conn.execute("DELETE FROM endgame_attempts").rowcount
    else:
        deleted = conn.execute(
            f"DELETE FROM endgame_attempts WHERE ({_LOG_ORDER}) < (?, ?, ?)", key
        ).rowcount
    conn.execute(ENDGAME_ATTEMPTS_NO_DELETE)
    return deleted


def replace_all(conn: sqlite3.Connection, attempts: Iterable[EndgameAttempt]) -> None:
    """Replace the whole table by `attempts`, inserted in their order with new ids from 1 (a
    restore or undo, §16.11). Call inside the restore's transaction."""
    delete_before(conn)
    conn.execute("DELETE FROM sqlite_sequence WHERE name = 'endgame_attempts'")
    insert(conn, attempts)

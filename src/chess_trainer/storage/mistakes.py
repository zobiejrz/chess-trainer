"""The `mistakes` table: the append-only log of the puzzles to correct. See SPEC.md §5.3, §5.4
*Mistakes* and §16.1.

A puzzle failed anywhere (`missed`) is to be corrected until it is solved perfectly in Correct
mistakes mode (`corrected`); a Clear mistakes action (`cleared`) drops one set's mistakes or
every set's. The list of mistakes is derived from these rows, never stored, so two devices'
logs merge as a union. A row belongs to no cycle, so it has a table of its own beside `events`,
sharing the log machinery (`origin` and `origin_seq` from this device's counter, `ord` on the
hybrid clock, read in log order `(ord, origin, origin_seq)`). Rows are never updated and deleted
only by Erase data, an `erase_all` tombstone (`delete_before`) and Restore / Undo
(`replace_all`): deleting a run, or removing a set, leaves them.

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
from chess_trainer.storage.db import MISTAKES_NO_DELETE

__all__ = ["Mistake", "MistakeError", "MistakeKind", "MistakeMode"]


class MistakeKind(StrEnum):
    """What a row records (§5.4 *Mistakes*)."""

    MISSED = "missed"
    """The puzzle was failed: a wrong move, a hint or Show solution."""
    CORRECTED = "corrected"
    """The puzzle was solved perfectly in Correct mistakes mode."""
    CLEARED = "cleared"
    """A Clear mistakes action: one set's mistakes, or every set's."""


class MistakeMode(StrEnum):
    """Where the puzzle was played (§5.4 *Mistakes*)."""

    TRAINING = "training"
    FREE_PLAY = "free_play"
    RATED = "rated"
    PRACTICE = "practice"
    CORRECT = "correct"


class MistakeError(ValueError):
    """Values the `mistakes` table's checks reject (§5.3)."""


MAX_INDEX = 999_999
"""A `.wpset` holds at most 1,000,000 puzzles (§3)."""


@dataclass(frozen=True, slots=True)
class Mistake:
    """One row of `mistakes` (§5.3) without its local `id`. `set_id`, `puzzle_index` and `mode`
    are `None` where the row has none: a `cleared` row has neither index nor mode, and no set
    when it cleared every set."""

    origin: uuid.UUID
    origin_seq: int
    ord: int
    ts_ms: int
    utc_offset_s: int
    kind: MistakeKind
    set_id: uuid.UUID | None = None
    puzzle_index: int | None = None
    mode: MistakeMode | None = None

    def __post_init__(self) -> None:
        if isinstance(self.origin_seq, bool) or not self.origin_seq >= 1:
            raise MistakeError(f"origin_seq must be at least 1: {self.origin_seq}")
        check_values(
            kind=self.kind, set_id=self.set_id, puzzle_index=self.puzzle_index, mode=self.mode
        )

    @property
    def identity(self) -> tuple[uuid.UUID, int]:
        """Its global identity, `(origin, origin_seq)` (§16.1)."""
        return (self.origin, self.origin_seq)

    @property
    def log_key(self) -> tuple[int, bytes, int]:
        """Its place in the log order: `(ord, origin bytes, origin_seq)` (§16.1)."""
        return (self.ord, self.origin.bytes, self.origin_seq)


def check_values(
    *,
    kind: MistakeKind,
    set_id: uuid.UUID | None,
    puzzle_index: int | None,
    mode: MistakeMode | None,
) -> None:
    """The table's checks (§5.3); raises `MistakeError` for the first one that fails."""
    if not isinstance(kind, MistakeKind):
        raise MistakeError(f"kind is not a MistakeKind: {kind!r}")
    if set_id is not None and not isinstance(set_id, uuid.UUID):
        raise MistakeError(f"set_id must be a UUID: {set_id!r}")
    if puzzle_index is not None and (
        isinstance(puzzle_index, bool)
        or not isinstance(puzzle_index, int)
        or not 0 <= puzzle_index <= MAX_INDEX
    ):
        raise MistakeError(f"puzzle_index must be an integer in 0..{MAX_INDEX}: {puzzle_index!r}")
    if mode is not None and not isinstance(mode, MistakeMode):
        raise MistakeError(f"mode is not a MistakeMode: {mode!r}")
    if kind is MistakeKind.CLEARED:
        if puzzle_index is not None or mode is not None:
            raise MistakeError("a cleared row has no puzzle_index or mode")
        return
    if set_id is None or puzzle_index is None or mode is None:
        raise MistakeError(f"a {kind} row needs set_id, puzzle_index and mode")
    if kind is MistakeKind.CORRECTED and mode is not MistakeMode.CORRECT:
        raise MistakeError(f"a corrected row's mode is correct, not {mode}")


# --- the database --------------------------------------------------------------------------

COLUMNS = "origin, origin_seq, ord, ts_ms, utc_offset_s, kind, set_id, puzzle_index, mode"
_INSERT = f"INSERT INTO mistakes ({COLUMNS}) VALUES ({', '.join('?' * 9)})"
_LOG_ORDER = "ord, origin, origin_seq"


def _row(m: Mistake) -> tuple[object, ...]:
    return (
        m.origin.bytes,
        m.origin_seq,
        m.ord,
        m.ts_ms,
        m.utc_offset_s,
        m.kind.value,
        None if m.set_id is None else m.set_id.bytes,
        m.puzzle_index,
        None if m.mode is None else m.mode.value,
    )


def _mistake(row: tuple[Any, ...]) -> Mistake:
    origin, seq, ord_, ts, offset, kind, set_id, index, mode = row
    return Mistake(
        origin=uuid.UUID(bytes=origin),
        origin_seq=seq,
        ord=ord_,
        ts_ms=ts,
        utc_offset_s=offset,
        kind=MistakeKind(kind),
        set_id=None if set_id is None else uuid.UUID(bytes=set_id),
        puzzle_index=index,
        mode=None if mode is None else MistakeMode(mode),
    )


def append(
    conn: sqlite3.Connection,
    origin: uuid.UUID,
    ord_: int,
    ts_ms: int,
    utc_offset_s: int,
    kind: MistakeKind,
    set_id: uuid.UUID | None,
    puzzle_index: int | None,
    mode: MistakeMode | None,
) -> Mistake:
    """Append one row of this device, numbered from its counter (§16.1). Call inside the
    append's transaction, `ord_` being the hybrid clock's next value. The values are checked
    before the counter is taken."""
    check_values(kind=kind, set_id=set_id, puzzle_index=puzzle_index, mode=mode)
    mistake = Mistake(
        origin=origin,
        origin_seq=sync_meta.take_seq(conn),
        ord=ord_,
        ts_ms=ts_ms,
        utc_offset_s=utc_offset_s,
        kind=kind,
        set_id=set_id,
        puzzle_index=puzzle_index,
        mode=mode,
    )
    conn.execute(_INSERT, _row(mistake))
    return mistake


def insert(conn: sqlite3.Connection, mistakes: Iterable[Mistake]) -> None:
    """Insert rows as they are, with new local ids (a merge or a restore). Call inside a
    transaction."""
    conn.executemany(_INSERT, [_row(m) for m in mistakes])


def read_all(conn: sqlite3.Connection) -> list[Mistake]:
    """Every row, in log order (§5.2)."""
    return [
        _mistake(row)
        for row in conn.execute(f"SELECT {COLUMNS} FROM mistakes ORDER BY {_LOG_ORDER}")
    ]


def identities(conn: sqlite3.Connection) -> set[tuple[bytes, int]]:
    """Every row's `(origin bytes, origin_seq)`."""
    rows = conn.execute("SELECT origin, origin_seq FROM mistakes")
    return {(origin, seq) for origin, seq in rows}


def count_before(conn: sqlite3.Connection, key: tuple[int, bytes, int]) -> int:
    """How many rows sort before `key` (what an `erase_all` there covers, §16.3)."""
    (count,) = conn.execute(
        f"SELECT COUNT(*) FROM mistakes WHERE ({_LOG_ORDER}) < (?, ?, ?)", key
    ).fetchone()
    assert isinstance(count, int)
    return count


def delete_before(conn: sqlite3.Connection, key: tuple[int, bytes, int] | None = None) -> int:
    """Delete every row that sorts before `key`, or every row with no key (Erase data, an
    `erase_all`, §5.1, §16.3); returns how many. Lifts and restores the delete trigger; call
    inside the deletion's transaction."""
    conn.execute("DROP TRIGGER mistakes_no_delete")
    if key is None:
        deleted = conn.execute("DELETE FROM mistakes").rowcount
    else:
        deleted = conn.execute(
            f"DELETE FROM mistakes WHERE ({_LOG_ORDER}) < (?, ?, ?)", key
        ).rowcount
    conn.execute(MISTAKES_NO_DELETE)
    return deleted


def replace_all(conn: sqlite3.Connection, mistakes: Iterable[Mistake]) -> None:
    """Replace the whole table by `mistakes`, with new ids from 1 (a restore or undo, §16.11).
    Call inside the restore's transaction."""
    delete_before(conn)
    conn.execute("DELETE FROM sqlite_sequence WHERE name = 'mistakes'")
    insert(conn, mistakes)

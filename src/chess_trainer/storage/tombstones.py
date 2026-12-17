"""Tombstones: the user's deletions, replayed by merges. See SPEC.md §5.1 and §16.3.

A tombstone records Erase data (`erase_all`) or deleting a run from the History (`delete_run`),
with an identity and a place in the log order like an event's (§16.1). Its *coverage* is
bounded by its key, `(ord, origin, origin_seq)`: an `erase_all` covers every event, every
endgame and puzzle attempt and every mistake row before it; a `delete_run` covers the events of
its set and cycles before it (never an attempt or a mistake row) (cycle numbers are reused after
a deletion, so a later run's events, which sort after it, are not covered); and a covered
presentation takes its moves and solve with it, so no `shown_id` dangles.

`covered` works on any records with the fields of an event and a tombstone (the store's and a
save file's alike); `apply` deletes what a tombstone covers from the database, inside the
caller's transaction with the delete trigger lifted. Tombstones are stored by `store` and never
changed or deleted, except that a restore replaces the table (§16.11).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections import defaultdict
from collections.abc import Iterable
from enum import StrEnum
from typing import Protocol

from chess_trainer.storage import endgame_attempts, mistakes, puzzle_attempts


class TombstoneKind(StrEnum):
    """What a `sync_tombstones` row records (§16.3)."""

    ERASE_ALL = "erase_all"
    DELETE_RUN = "delete_run"


Identity = tuple[uuid.UUID, int]
"""An event's or tombstone's global identity, `(origin, origin_seq)` (§16.1)."""
LogKey = tuple[int, bytes, int]
"""A place in the log order: `(ord, origin bytes, origin_seq)` (§16.1)."""


class CoverableEvent(Protocol):
    """What coverage reads of an event (a save file's `EventRecord`, a `LogEntry`'s view)."""

    @property
    def origin(self) -> uuid.UUID: ...
    @property
    def origin_seq(self) -> int: ...
    @property
    def set_id(self) -> uuid.UUID: ...
    @property
    def cycle(self) -> int: ...
    @property
    def shown_seq(self) -> int | None:
        """The presentation's `origin_seq` (same origin) for a move or solve."""
        ...

    @property
    def log_key(self) -> LogKey: ...


class CoveringTombstone(Protocol):
    @property
    def kind(self) -> TombstoneKind: ...
    @property
    def set_id(self) -> uuid.UUID | None: ...
    @property
    def cycles(self) -> tuple[int, ...] | None: ...
    @property
    def ord(self) -> int: ...
    @property
    def log_key(self) -> LogKey: ...


class Coverage:
    """The union of some tombstones' coverage (§16.3), for asking about events one by one in
    log order (a presentation before its moves)."""

    def __init__(self, tombstones: Iterable[CoveringTombstone]) -> None:
        self._erase: LogKey | None = None
        """The latest `erase_all`'s key: events, attempts and mistake rows before it are
        covered."""
        self._runs: dict[int, list[tuple[frozenset[int], LogKey]]] = defaultdict(list)
        """Per set (`UUID.int`), each `delete_run`'s cycles and key."""
        for t in tombstones:
            if t.kind is TombstoneKind.ERASE_ALL:
                if self._erase is None or t.log_key > self._erase:
                    self._erase = t.log_key
            elif t.set_id is not None and t.cycles:
                self._runs[t.set_id.int].append((frozenset(t.cycles), t.log_key))
        self._covered: set[tuple[int, int]] = set()
        """The covered events' identities, the origin as `UUID.int` (hashed in C)."""
        self.empty = self._erase is None and not self._runs
        """No tombstone that covers anything: `covers` and `covers_attempt` are always false,
        so callers may skip asking."""

    def covers(self, event: CoverableEvent) -> bool:
        """Whether `event` is covered, remembering it if so (its moves and solve follow)."""
        key = event.log_key
        hit = (
            (self._erase is not None and key < self._erase)
            or any(
                event.cycle in cycles and key < bound
                for cycles, bound in self._runs.get(event.set_id.int, ())
            )
            or (
                event.shown_seq is not None and (event.origin.int, event.shown_seq) in self._covered
            )
        )
        if hit:
            self._covered.add((event.origin.int, event.origin_seq))
        return hit

    def covers_attempt(self, key: LogKey) -> bool:
        """Whether an endgame or puzzle attempt or a mistake row (of any origin) at `key` is
        covered: only an `erase_all` after it covers one (§16.3)."""
        return self._erase is not None and key < self._erase


def covered(
    events: Iterable[CoverableEvent], tombstones: Iterable[CoveringTombstone]
) -> set[Identity]:
    """The identities of `events` (in log order) that `tombstones` cover (§16.3); nothing is
    walked when no tombstone covers anything."""
    coverage = Coverage(tombstones)
    if coverage.empty:
        return set()
    return {(e.origin, e.origin_seq) for e in events if coverage.covers(e)}


# --- the database --------------------------------------------------------------------------

_KEY = "(ord, origin, origin_seq)"


def cycles_json(cycles: Iterable[int]) -> str:
    """A `delete_run`'s `cycles` column: a JSON array, ascending (§5.3)."""
    return json.dumps(sorted(set(cycles)), separators=(",", ":"))


def store(
    conn: sqlite3.Connection,
    origin: uuid.UUID,
    origin_seq: int,
    ord_: int,
    kind: TombstoneKind,
    set_id: uuid.UUID | None = None,
    cycles: Iterable[int] | None = None,
) -> bool:
    """Store a tombstone unless one of that identity is here; whether it was new. Call inside
    a transaction."""
    cursor = conn.execute(
        "INSERT INTO sync_tombstones (origin, origin_seq, ord, kind, set_id, cycles) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (origin, origin_seq) DO NOTHING",
        (
            origin.bytes,
            origin_seq,
            ord_,
            str(kind),
            None if set_id is None else set_id.bytes,
            None if cycles is None else cycles_json(cycles),
        ),
    )
    return cursor.rowcount == 1


def _covered_where(
    kind: TombstoneKind, key: LogKey, set_id: uuid.UUID | None, cycles: Iterable[int] | None
) -> tuple[str, list[object]]:
    """The condition (on `events`) of what a tombstone covers directly, without the cascade."""
    params: list[object] = [*key]
    where = f"{_KEY} < (?, ?, ?)"
    if kind is TombstoneKind.DELETE_RUN:
        assert set_id is not None and cycles is not None
        numbers = sorted(set(cycles))
        where += f" AND set_id = ? AND cycle IN ({', '.join('?' * len(numbers))})"
        params += [set_id.bytes, *numbers]
    return where, params


def count_covered(
    conn: sqlite3.Connection,
    kind: TombstoneKind,
    key: LogKey,
    set_id: uuid.UUID | None = None,
    cycles: Iterable[int] | None = None,
) -> int:
    """How many events, endgame and puzzle attempts and mistake rows of the database the
    tombstone would delete (a merge preview, §16.10)."""
    where, params = _covered_where(kind, key, set_id, cycles)
    (count,) = conn.execute(
        f"SELECT COUNT(*) FROM events WHERE {where} OR shown_id IN "
        f"(SELECT id FROM events WHERE {where})",
        params * 2,
    ).fetchone()
    assert isinstance(count, int)
    if kind is TombstoneKind.ERASE_ALL:
        count += endgame_attempts.count_before(conn, key)
        count += puzzle_attempts.count_before(conn, key)
        count += mistakes.count_before(conn, key)
    return count


def apply(
    conn: sqlite3.Connection,
    kind: TombstoneKind,
    key: LogKey,
    set_id: uuid.UUID | None = None,
    cycles: Iterable[int] | None = None,
) -> tuple[int, int, int, int, frozenset[uuid.UUID]]:
    """Delete what a tombstone covers (§16.3): its events with the moves and solves of covered
    presentations and, for an `erase_all`, the endgame and puzzle attempts and the mistake rows
    (of any origin) before it. Returns the events, endgame attempts, puzzle attempts and mistake
    rows deleted and the sets of those events. Call inside a transaction with the events'
    delete trigger lifted (§5.1); the other tables' are lifted here."""
    cycles = None if cycles is None else tuple(cycles)
    where, params = _covered_where(kind, key, set_id, cycles)
    sets = frozenset(
        uuid.UUID(bytes=raw)
        for (raw,) in conn.execute(f"SELECT DISTINCT set_id FROM events WHERE {where}", params)
    )
    events = conn.execute(
        f"DELETE FROM events WHERE {where} OR shown_id IN (SELECT id FROM events WHERE {where})",
        params * 2,
    ).rowcount
    attempts = puzzles = missed = 0
    if kind is TombstoneKind.ERASE_ALL:
        attempts = endgame_attempts.delete_before(conn, key)
        puzzles = puzzle_attempts.delete_before(conn, key)
        missed = mistakes.delete_before(conn, key)
    return events, attempts, puzzles, missed, sets

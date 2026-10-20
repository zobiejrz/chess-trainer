"""Append-only event log and the `known_sets` table. See SPEC.md §3.7, §5.1-§5.4.

`EventStore` is the only writer of the database. Every append derives the cycle number and
timestamp itself and checks the §5.4 rules inside one transaction, so the log stays consistent
no matter what the caller does. Strategy configs are stored as opaque JSON here; decoding them
is the scheduling layer's job.

Reads of `events()` are kept until the log changes: the store is its only writer, so every
append (and `erase_history`, `delete_run`) drops them, and SQLite's `data_version` tells when
another connection (a second instance of the app) committed. The views read the same history again
and again (the statistics several times per refresh), and building `Event`s is most of it.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections import OrderedDict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import chess

from chess_trainer.clock import Clock, Instant
from chess_trainer.endgames.codec import Role
from chess_trainer.endgames.scoring import (
    Attempt,
    EndgameAggregate,
    apply_attempt,
)
from chess_trainer.setfile import Puzzle, lines_digest
from chess_trainer.storage import endgame_stats
from chess_trainer.storage.db import EVENTS_NO_DELETE, connect, transaction


class EventType(StrEnum):
    CYCLE_STARTED = "cycle_started"
    SCHEDULE_CHANGED = "schedule_changed"
    PUZZLE_SHOWN = "puzzle_shown"
    MOVE_ATTEMPTED = "move_attempted"
    PUZZLE_SOLVED = "puzzle_solved"
    GOAL_REACHED = "goal_reached"
    RUN_ARCHIVED = "run_archived"


class ArchiveReason(StrEnum):
    """Why a run was archived (`run_archived`'s `data["reason"]`, §5.4)."""

    DELETED = "deleted"
    """The user deleted the training cycle."""
    SET_REMOVED = "set_removed"
    """The user removed the set from the app."""


PUZZLE_EVENT_TYPES = frozenset(
    {EventType.PUZZLE_SHOWN, EventType.MOVE_ATTEMPTED, EventType.PUZZLE_SOLVED}
)
SCHEDULE_EVENT_TYPES = frozenset({EventType.CYCLE_STARTED, EventType.SCHEDULE_CHANGED})
HINT_LEVELS = (1, 2)
"""The levels of a hint (§7 rule 9): the piece to move, then the piece and the move."""
RUN_EVENT_TYPES = frozenset({EventType.CYCLE_STARTED, EventType.RUN_ARCHIVED})
"""The events that delimit runs (§5.4): a run starts at a `cycle_started` with program cycle 1
and ends at the next one or at `run_archived`."""


@dataclass(frozen=True, slots=True)
class Event:
    """One row of `events`. Columns not used by an event type are `None` (§5.4)."""

    id: int
    type: EventType
    at: Instant
    set_id: uuid.UUID
    cycle: int
    puzzle_index: int | None = None
    shown_id: int | None = None
    ply: int | None = None
    move_uci: str | None = None
    correct: bool | None = None
    data: Mapping[str, object] | None = None


@dataclass(frozen=True, slots=True)
class KnownSet:
    """A set the app has loaded, with the digests of its latest accepted version (§3.7)."""

    set_id: uuid.UUID
    digest: bytes
    name: str
    puzzle_count: int
    first_seen_ms: int
    lines_digest: bytes | None = None
    """Digest of the set's records; `None` until a load could compute it."""


class StorageError(Exception):
    """Base class for event-store errors."""


class UnknownSetError(StorageError):
    """The set has never been registered in `known_sets`."""


class DigestMismatchError(StorageError):
    """A set id was seen before with different content (§3.7)."""


class NoCycleError(StorageError):
    """The set has no cycle yet (§6.2)."""


class EventRejectedError(StorageError):
    """An append would violate the event-log rules of §5.4."""


class RunArchivedError(NoCycleError):
    """The set's latest run is archived: there is no current cycle until a new run starts."""


EVENT_CACHE_SIZE = 64
"""`events()` results kept (least recently used out)."""

_EventsKey = tuple[int, int, uuid.UUID, int | None, frozenset[EventType] | None, int | None]
"""(own write generation, `data_version`, set, cycle, types, puzzle index)."""

_COLUMNS = (
    "id, type, ts_ms, utc_offset_s, set_id, cycle, puzzle_index, shown_id, ply, move_uci, "
    "correct, data"
)


def _row_to_event(row: tuple[Any, ...], known_set: uuid.UUID | None = None) -> Event:
    """`known_set`: the set the query asked for, used as is instead of parsing each row's."""
    (id_, type_, ts_ms, offset, set_id, cycle, index, shown_id, ply, uci, correct, data) = row
    return Event(
        id=id_,
        type=EventType(type_),
        at=Instant(ts_ms, offset),
        set_id=known_set if known_set is not None else uuid.UUID(bytes=set_id),
        cycle=cycle,
        puzzle_index=index,
        shown_id=shown_id,
        ply=ply,
        move_uci=uci,
        correct=None if correct is None else bool(correct),
        data=None if data is None else json.loads(data),
    )


def _json(data: Mapping[str, object]) -> str:
    try:
        return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise EventRejectedError(f"event data is not JSON-serialisable: {exc}") from None


def _uci(move: chess.Move | str) -> str:
    try:
        parsed = move if isinstance(move, chess.Move) else chess.Move.from_uci(move)
    except chess.InvalidMoveError:
        raise EventRejectedError(f"not a UCI move: {move!r}") from None
    if not parsed:
        raise EventRejectedError("the null move cannot be attempted")
    return parsed.uci()


class EventStore:
    """The SQLite event log (§5). Construct with `EventStore.open`."""

    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        """Wrap an already migrated connection (see `storage.db.connect`)."""
        self._conn = conn
        self.clock = clock
        self._generation = 0
        """Bumped by every write of `events` through this store (`_log_changed`)."""
        self._events_cache: OrderedDict[_EventsKey, tuple[Event, ...]] = OrderedDict()

    @classmethod
    def open(cls, path: Path | str, clock: Clock) -> EventStore:
        """Open or create the database at `path` (":memory:" for a throwaway one)."""
        return cls(connect(path), clock)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def erase_history(self) -> None:
        """Permanently delete every event and the endgame statistics: the user's explicit "Erase
        data" (§5.1, §8, §12.12).

        The only way events are ever removed: the whole log at once, never single rows. The
        append-only trigger is lifted and restored inside one transaction, which also empties
        `endgame_stats`; `known_sets` (set identity, not progress) is kept. The file is then
        vacuumed so no deleted row lingers.
        """
        with transaction(self._conn) as conn:
            conn.execute("DROP TRIGGER events_no_delete")
            conn.execute("DELETE FROM events")
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'events'")
            conn.execute(EVENTS_NO_DELETE)
            conn.execute("DELETE FROM endgame_stats")  # not derived from events: erased with them
            self._log_changed()
        self._conn.execute("VACUUM")

    def delete_run(
        self, set_id: uuid.UUID, cycles: Collection[int], *, archive_previous: bool = False
    ) -> None:
        """Permanently delete every event of `set_id` in `cycles` (one run's cycles): the user
        deleting a run from the history (§5.1, §8).

        Besides `erase_history`, the only way events are ever removed: a whole run at once,
        never single rows. The append-only trigger is lifted and restored inside one
        transaction. `archive_previous` then archives the run that has become the set's latest
        (one ended only by the deleted run starting, §5.4), so it does not become active again.
        The file is vacuumed so no deleted row lingers.
        """
        if not cycles:
            return
        numbers = sorted(set(cycles))
        with transaction(self._conn) as conn:
            self.require_set(set_id)
            conn.execute("DROP TRIGGER events_no_delete")
            conn.execute(
                f"DELETE FROM events WHERE set_id = ? AND cycle IN "
                f"({', '.join('?' * len(numbers))})",
                (set_id.bytes, *numbers),
            )
            conn.execute(EVENTS_NO_DELETE)
            self._log_changed()
            latest = self.current_cycle(set_id)
            if archive_previous and latest is not None and not self.run_archived(set_id):
                data = _json({"reason": ArchiveReason.DELETED.value})
                self._insert(EventType.RUN_ARCHIVED, set_id, latest, data=data)
        self._conn.execute("VACUUM")

    # --- endgame statistics (§12.12) ------------------------------------------------------

    def record_endgame_attempt(
        self, type_id: str, role: Role, attempt: Attempt
    ) -> EndgameAggregate:
        """Fold one finished endgame position into the aggregate of (`type_id`, `role`), at the
        clock's time, atomically. Nothing of the attempt itself is kept."""
        now = self.clock.now()
        with transaction(self._conn) as conn:
            current = endgame_stats.read_one(conn, type_id, role) or EndgameAggregate(type_id, role)
            updated = apply_attempt(current, attempt, now.ts_ms, now.utc_offset_s)
            endgame_stats.write(conn, updated)
        return updated

    def endgame_stats(self) -> list[EndgameAggregate]:
        """Every aggregate, ordered by type and role (only those with an attempt exist)."""
        return endgame_stats.read_all(self._conn)

    def is_featured_done(self, type_id: str, role: Role, fingerprint: str) -> bool:
        """Has the user completed this featured position (§12.11)?"""
        found = endgame_stats.read_one(self._conn, type_id, role)
        return found is not None and fingerprint in found.featured_done

    # --- known sets (§3.7) ---------------------------------------------------------------

    def known_set(self, set_id: uuid.UUID) -> KnownSet | None:
        row = self._conn.execute(
            "SELECT digest, name, puzzle_count, first_seen_ms, lines_digest FROM known_sets "
            "WHERE set_id = ?",
            (set_id.bytes,),
        ).fetchone()
        if row is None:
            return None
        digest, name, puzzle_count, first_seen_ms, lines = row
        return KnownSet(set_id, digest, name, puzzle_count, first_seen_ms, lines)

    def register_set(
        self,
        set_id: uuid.UUID,
        digest: bytes,
        name: str,
        puzzle_count: int,
        *,
        lines: Sequence[Puzzle] | None = None,
        allow_append: bool = False,
    ) -> KnownSet:
        """Record a set the first time it is loaded, or accept a later version of it (§3.7).

        With `lines` (the set's puzzles), a version with a different digest is accepted if its
        lines are the known ones, or — with `allow_append` (openings, §14.2) — begin with them;
        the row then takes the new version's digest, name and count. Raises
        `DigestMismatchError` for any other change.
        """
        if len(digest) != 32:
            raise ValueError("digest must be a 32-byte SHA-256")
        if puzzle_count < 1:
            raise ValueError("puzzle count must be ≥ 1")
        if lines is not None and len(lines) != puzzle_count:
            raise ValueError("lines must hold puzzle_count puzzles")
        known = self.known_set(set_id)
        if (
            known is not None
            and known.digest == digest
            and (known.lines_digest is not None or lines is None)
        ):
            return known  # seen as it is (every scan, every set): nothing to write
        with transaction(self._conn):
            known = self.known_set(set_id)
            if known is None:
                self._conn.execute(
                    "INSERT INTO known_sets (set_id, digest, name, puzzle_count, first_seen_ms, "
                    "lines_digest) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        set_id.bytes,
                        digest,
                        name,
                        puzzle_count,
                        self.clock.now().ts_ms,
                        None if lines is None else lines_digest(lines),
                    ),
                )
            elif known.digest == digest:
                if known.lines_digest is None and lines is not None:  # recorded before v5
                    self._conn.execute(
                        "UPDATE known_sets SET lines_digest = ? WHERE set_id = ?",
                        (lines_digest(lines), set_id.bytes),
                    )
            elif self._same_lines(known, lines, allow_append):
                assert lines is not None
                self._conn.execute(
                    "UPDATE known_sets SET digest = ?, name = ?, puzzle_count = ?, "
                    "lines_digest = ? WHERE set_id = ?",
                    (digest, name, puzzle_count, lines_digest(lines), set_id.bytes),
                )
            else:
                raise DigestMismatchError(
                    f"set {set_id} ({name!r}) has different lines than when it was loaded as "
                    f"{known.name!r}; a set whose lines change needs a new set id"
                )
            known = self.known_set(set_id)
        assert known is not None
        return known

    @staticmethod
    def _same_lines(known: KnownSet, lines: Sequence[Puzzle] | None, allow_append: bool) -> bool:
        """Do `lines` keep the known lines: the same, or (`allow_append`) more after them?"""
        if lines is None or known.lines_digest is None:
            return False
        if len(lines) != known.puzzle_count and not (
            allow_append and len(lines) > known.puzzle_count
        ):
            return False
        return lines_digest(lines[: known.puzzle_count]) == known.lines_digest

    def require_set(self, set_id: uuid.UUID) -> KnownSet:
        known = self.known_set(set_id)
        if known is None:
            raise UnknownSetError(f"set {set_id} has not been registered")
        return known

    # --- appends (§5.4) ------------------------------------------------------------------

    def record_cycle_started(
        self,
        set_id: uuid.UUID,
        program_cycle: int,
        strategy: Mapping[str, object],
        *,
        start_day: date | None = None,
    ) -> Event:
        """Start the next cycle of `set_id` (cycle numbers are assigned here: 1, 2, …).

        Program cycle 1 starts a new run, optionally planned to begin on `start_day` (§6.2).
        After an archived run, only a new run may start.
        """
        if isinstance(program_cycle, bool) or program_cycle < 1:
            raise EventRejectedError(f"program cycle must be ≥ 1: {program_cycle!r}")
        if start_day is not None and program_cycle != 1:
            raise EventRejectedError("only the first cycle of a run has a planned start day")
        values: dict[str, object] = {"program_cycle": program_cycle, "strategy": dict(strategy)}
        if start_day is not None:
            values["start_day"] = start_day.isoformat()
        data = _json(values)
        with transaction(self._conn):
            self.require_set(set_id)
            latest = self.current_cycle(set_id)
            if program_cycle != 1 and latest is not None and self.run_archived(set_id):
                raise EventRejectedError("the run is archived; a new run starts at cycle 1")
            return self._insert(EventType.CYCLE_STARTED, set_id, (latest or 0) + 1, data=data)

    def record_run_archived(self, set_id: uuid.UUID, reason: ArchiveReason) -> Event:
        """End the set's current run; its history is kept as an ended run (§5.4, §8)."""
        data = _json({"reason": ArchiveReason(reason).value})
        with transaction(self._conn):
            self.require_set(set_id)
            cycle = self._require_cycle(set_id)
            return self._insert(EventType.RUN_ARCHIVED, set_id, cycle, data=data)

    def record_schedule_changed(self, set_id: uuid.UUID, strategy: Mapping[str, object]) -> Event:
        """Replace the strategy of the current cycle from today on."""
        data = _json({"strategy": dict(strategy)})
        with transaction(self._conn):
            cycle = self._require_cycle(set_id)
            return self._insert(EventType.SCHEDULE_CHANGED, set_id, cycle, data=data)

    def record_goal_reached(self, set_id: uuid.UUID, quota: int, solved_today: int) -> Event:
        """Today's quota was met in the current cycle (§5.4, §8); shown to the user once."""
        for name, value in (("quota", quota), ("solved_today", solved_today)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise EventRejectedError(f"{name} must be an integer ≥ 0: {value!r}")
        data = _json({"quota": quota, "solved_today": solved_today})
        with transaction(self._conn):
            self.require_set(set_id)
            cycle = self._require_cycle(set_id)
            return self._insert(EventType.GOAL_REACHED, set_id, cycle, data=data)

    def record_puzzle_shown(
        self, set_id: uuid.UUID, puzzle_index: int, *, data: Mapping[str, object] | None = None
    ) -> Event:
        """Start a presentation of a puzzle in the current cycle; its id is the `shown_id`.

        `data` tags an opening's presentation with its mode (§14.3)."""
        with transaction(self._conn):
            known = self.require_set(set_id)
            cycle = self._require_cycle(set_id)
            if isinstance(puzzle_index, bool) or not 0 <= puzzle_index < known.puzzle_count:
                raise EventRejectedError(
                    f"puzzle index {puzzle_index!r} out of range 0..{known.puzzle_count - 1}"
                )
            extra = {} if data is None else {"data": _json(data)}
            return self._insert(
                EventType.PUZZLE_SHOWN, set_id, cycle, puzzle_index=puzzle_index, **extra
            )

    def record_move(
        self,
        shown_id: int,
        ply: int,
        move: chess.Move | str,
        correct: bool,
        *,
        solves: bool = False,
        hint: int | None = None,
    ) -> tuple[Event, ...]:
        """Record a legal move in presentation `shown_id`; returns the appended events.

        With `solves=True` (the final correct move) `puzzle_solved` is written in the same
        transaction. `hint` records a hint of that level instead of a move: a wrong attempt
        whose move is the one hinted, with `data = {"hint": level}` (§5.4, §7 rule 9). The
        presentation must belong to the set's current cycle and must not be solved already.
        """
        uci = _uci(move)
        if isinstance(ply, bool) or ply < 0 or ply % 2:
            raise EventRejectedError(f"user moves are at even plies ≥ 0: {ply!r}")
        if solves and not correct:
            raise EventRejectedError("only a correct move can solve a puzzle")
        extra: dict[str, object] = {}
        if hint is not None:
            if isinstance(hint, bool) or hint not in HINT_LEVELS or correct:
                raise EventRejectedError(f"a hint is a wrong attempt of level 1 or 2: {hint!r}")
            extra["data"] = _json({"hint": hint})
        with transaction(self._conn):
            shown = self.event(shown_id)
            if shown is None or shown.type is not EventType.PUZZLE_SHOWN:
                raise EventRejectedError(f"event {shown_id} is not a puzzle_shown event")
            if shown.cycle != self.active_cycle(shown.set_id):
                raise EventRejectedError(
                    f"presentation {shown_id} belongs to cycle {shown.cycle}, which is no "
                    "longer current"
                )
            solved = self._conn.execute(
                "SELECT 1 FROM events WHERE set_id = ? AND cycle = ? AND type = ? "
                "AND shown_id = ? LIMIT 1",
                (shown.set_id.bytes, shown.cycle, EventType.PUZZLE_SOLVED, shown_id),
            ).fetchone()
            if solved is not None:
                raise EventRejectedError(f"presentation {shown_id} is already solved")
            common = {
                "puzzle_index": shown.puzzle_index,
                "shown_id": shown_id,
            }
            events = [
                self._insert(
                    EventType.MOVE_ATTEMPTED,
                    shown.set_id,
                    shown.cycle,
                    ply=ply,
                    move_uci=uci,
                    correct=int(correct),
                    **common,
                    **extra,
                )
            ]
            if solves:
                events.append(
                    self._insert(EventType.PUZZLE_SOLVED, shown.set_id, shown.cycle, **common)
                )
            return tuple(events)

    def _require_cycle(self, set_id: uuid.UUID) -> int:
        cycle = self.current_cycle(set_id)
        if cycle is None:
            raise NoCycleError(f"set {set_id} has no cycle; start cycle 1 first")
        if self.run_archived(set_id):
            raise RunArchivedError(f"set {set_id} has no active run; plan a new one first")
        return cycle

    def _log_changed(self) -> None:
        """The log is (about to be) written: no kept read is current any more."""
        self._generation += 1
        self._events_cache.clear()

    def _insert(self, type_: EventType, set_id: uuid.UUID, cycle: int, **columns: Any) -> Event:
        self._log_changed()
        now = self.clock.now()
        values = {
            "type": str(type_),
            "ts_ms": now.ts_ms,
            "utc_offset_s": now.utc_offset_s,
            "set_id": set_id.bytes,
            "cycle": cycle,
            **columns,
        }
        cursor = self._conn.execute(
            f"INSERT INTO events ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
            tuple(values.values()),
        )
        assert cursor.lastrowid is not None
        event = self.event(cursor.lastrowid)
        assert event is not None
        return event

    # --- reads ---------------------------------------------------------------------------

    def current_cycle(self, set_id: uuid.UUID) -> int | None:
        """Number of the latest cycle of `set_id`, or `None` before cycle 1 is started."""
        cycle: int | None = self._conn.execute(
            "SELECT MAX(cycle) FROM events WHERE set_id = ? AND type = ?",
            (set_id.bytes, EventType.CYCLE_STARTED),
        ).fetchone()[0]
        return cycle

    def run_archived(self, set_id: uuid.UUID) -> bool:
        """Whether the latest run-delimiting event of `set_id` is a `run_archived`."""
        row = self._conn.execute(
            "SELECT type FROM events WHERE set_id = ? AND type IN (?, ?) ORDER BY id DESC LIMIT 1",
            (set_id.bytes, EventType.CYCLE_STARTED, EventType.RUN_ARCHIVED),
        ).fetchone()
        return row is not None and row[0] == EventType.RUN_ARCHIVED

    def active_cycle(self, set_id: uuid.UUID) -> int | None:
        """The current cycle of the active run; `None` without one (none yet, or archived)."""
        cycle = self.current_cycle(set_id)
        return None if cycle is None or self.run_archived(set_id) else cycle

    def sets_with_runs(self) -> list[uuid.UUID]:
        """Every set with a `cycle_started` event, in the order of their first one."""
        rows = self._conn.execute(
            "SELECT set_id FROM events WHERE type = ? GROUP BY set_id ORDER BY MIN(id)",
            (EventType.CYCLE_STARTED,),
        ).fetchall()
        return [uuid.UUID(bytes=row[0]) for row in rows]

    def has_tagged_presentations(self, set_id: uuid.UUID) -> bool:
        """Whether any `puzzle_shown` of the set carries `data`: only an opening's do (§14.3)."""
        row = self._conn.execute(
            "SELECT 1 FROM events WHERE set_id = ? AND type = ? AND data IS NOT NULL LIMIT 1",
            (set_id.bytes, EventType.PUZZLE_SHOWN),
        ).fetchone()
        return row is not None

    def event(self, event_id: int) -> Event | None:
        row = self._conn.execute(
            f"SELECT {_COLUMNS} FROM events WHERE id = ?", (event_id,)
        ).fetchone()
        return None if row is None else _row_to_event(row)

    def events(
        self,
        set_id: uuid.UUID,
        *,
        cycle: int | None = None,
        types: Collection[EventType] | None = None,
        puzzle_index: int | None = None,
    ) -> list[Event]:
        """Events of `set_id` in log order, optionally filtered."""
        if self._conn.in_transaction:  # what it reads may still be rolled back: not kept
            return self._read_events(set_id, cycle, types, puzzle_index)
        version: int = self._conn.execute("PRAGMA data_version").fetchone()[0]
        key = (
            self._generation,
            version,
            set_id,
            cycle,
            None if types is None else frozenset(types),
            puzzle_index,
        )
        cached = self._events_cache.get(key)
        if cached is None:
            cached = tuple(self._read_events(set_id, cycle, types, puzzle_index))
            self._events_cache[key] = cached
            while len(self._events_cache) > EVENT_CACHE_SIZE:
                self._events_cache.popitem(last=False)
        else:
            self._events_cache.move_to_end(key)
        return list(cached)

    def _read_events(
        self,
        set_id: uuid.UUID,
        cycle: int | None,
        types: Collection[EventType] | None,
        puzzle_index: int | None,
    ) -> list[Event]:
        where = ["set_id = ?"]
        params: list[object] = [set_id.bytes]
        if cycle is not None:
            where.append("cycle = ?")
            params.append(cycle)
        if types is not None:
            where.append(f"type IN ({', '.join('?' * len(types))})")
            params.extend(str(t) for t in types)
        if puzzle_index is not None:
            where.append("puzzle_index = ?")
            params.append(puzzle_index)
        rows = self._conn.execute(
            f"SELECT {_COLUMNS} FROM events WHERE {' AND '.join(where)} ORDER BY id", params
        ).fetchall()
        return [_row_to_event(row, set_id) for row in rows]

    def first_solves(self, set_id: uuid.UUID, cycle: int) -> dict[int, Instant]:
        """When each puzzle was first solved in `cycle`: one narrow query, no `Event`s built
        (it is read on every solve and for every set card)."""
        solves: dict[int, Instant] = {}
        for index, ts_ms, offset in self._conn.execute(
            "SELECT puzzle_index, ts_ms, utc_offset_s FROM events "
            "WHERE set_id = ? AND cycle = ? AND type = ? ORDER BY id",
            (set_id.bytes, cycle, EventType.PUZZLE_SOLVED),
        ):
            if index not in solves:
                solves[index] = Instant(ts_ms, offset)
        return solves

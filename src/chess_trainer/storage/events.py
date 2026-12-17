"""Append-only event log and the `known_sets` table. See SPEC.md §3.7, §5.1-§5.4 and §16.1.

`EventStore` is the only writer of the database. Every append derives the cycle number and
timestamp itself and checks the §5.4 rules inside one transaction, so the log stays consistent
no matter what the caller does. Strategy configs are stored as opaque JSON here; decoding them
is the scheduling layer's job.

Every append also gives the event its global identity and place in the log order (§16.1): this
device's id as `origin`, the next number of its counter as `origin_seq`, and `ord`, a hybrid
logical clock above every `ord` in the database. Every read is in log order (`LOG_ORDER`), never
in `id` order: ids are local row ids.

Reads of `events()` (and of `solves_and_mistakes`, the training streak's) are kept until the
log changes: the store is its only writer, so every append (and `erase_history`, `delete_run`,
`replace_history`, `merge_history`) drops them, and SQLite's `data_version` tells when another
connection (a second instance of the app) committed. The views read the same history again and
again (the statistics several times per refresh), and building `Event`s is most of it.

Every reader of a set's events reads its *effective log* (§5.4 *Merged logs*): a merge can
bring two devices' histories of a set, so the first `cycle_started` of each cycle defines it,
events before it (or of a cycle without one) are left out, and so are the moves and solves of a
presentation left out. In a log written by one device it is the whole log.

Endgame attempts (§5.4, §12.10) are rows of their own table (`storage.endgame_attempts`), in
the same log order and numbered from the same counter: `record_endgame_attempt` appends one,
`endgame_attempts` reads them all. Rated-puzzle attempts (§17.3) are the same, in
`storage.puzzle_attempts`: `record_puzzle_attempt`, `puzzle_attempts`. So are the rows of the
mistakes log (§5.4 *Mistakes*), in `storage.mistakes`: `record_mistake` and `clear_mistakes`
append one, `record_move(miss=True)` and a failed `record_puzzle_attempt` one beside what they
record, and `mistakes` reads them all.

Save files (§16.9, §16.11, §16.12) read the whole database with `snapshot`, replace it with
`replace_history` and add another device's history with `merge_history`. Those two (the latter
applying received tombstones, §16.3), `erase_history` and `delete_run` are the only ways rows
of `events` are ever deleted (§5.1); the last two write the tombstone that replays them
elsewhere. Endgame and puzzle attempts and mistake rows are deleted only by the first three
(`delete_run` never touches them).
"""

from __future__ import annotations

import functools
import json
import sqlite3
import uuid
from collections import OrderedDict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from chess_trainer import chesscore
from chess_trainer.clock import MAX_TS_MS, Clock, Instant
from chess_trainer.setfile import Puzzle, lines_digest
from chess_trainer.storage import (
    endgame_attempts,
    mistakes,
    puzzle_attempts,
    sync_meta,
    tombstones,
)
from chess_trainer.storage.db import (
    EVENTS_NO_DELETE,
    connect,
    deleting_transaction,
    transaction,
)
from chess_trainer.storage.endgame_attempts import AttemptResult, EndgameAttempt, Mode, Outcome
from chess_trainer.storage.mistakes import Mistake, MistakeKind, MistakeMode
from chess_trainer.storage.puzzle_attempts import PuzzleAttempt, PuzzleAttemptResult
from chess_trainer.storage.tombstones import TombstoneKind as TombstoneKind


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


NO_ORIGIN = uuid.UUID(int=0)
"""The origin of an event that is never stored (a review's, §7.1)."""


@dataclass(frozen=True, slots=True)
class Event:
    """One row of `events`. Columns not used by an event type are `None` (§5.4)."""

    id: int
    """The local row id (`shown_id` refers to it); not an order (§16.1)."""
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
    origin: uuid.UUID = NO_ORIGIN
    """The device that appended it; with `origin_seq` its global identity (§16.1)."""
    origin_seq: int = 0
    ord: int = 0
    """Its log-order clock (§16.1)."""

    @property
    def log_key(self) -> tuple[int, bytes, int]:
        """Its place in the log order: ascending `(ord, origin bytes, origin_seq)` (§16.1)."""
        return (self.ord, self.origin.bytes, self.origin_seq)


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


@dataclass(frozen=True, slots=True)
class Tombstone:
    """One row of `sync_tombstones` (§16.3): a deletion by the user, with its identity and its
    place in the log order (§16.1)."""

    origin: uuid.UUID
    origin_seq: int
    ord: int
    kind: TombstoneKind
    set_id: uuid.UUID | None = None
    """`delete_run` only: the run's set."""
    cycles: tuple[int, ...] | None = None
    """`delete_run` only: the run's cycles, ascending."""

    @property
    def log_key(self) -> tuple[int, bytes, int]:
        return (self.ord, self.origin.bytes, self.origin_seq)


@dataclass(frozen=True, slots=True)
class LogEntry:
    """An event as it moves between devices (§16.5): `shown_seq` names its presentation by
    the presentation's `origin_seq` (always the same origin), since `shown_id` is a local id."""

    event: Event
    shown_seq: int | None = None


@dataclass(frozen=True, slots=True)
class History:
    """Everything of the database that a save file carries (§16.5) but `sync_meta`: read by
    `EventStore.snapshot`, written by `EventStore.replace_history`."""

    events: tuple[LogEntry, ...] = ()
    """In log order."""
    known_sets: tuple[KnownSet, ...] = ()
    """By set id bytes."""
    tombstones: tuple[Tombstone, ...] = ()
    """In log order."""
    endgame_attempts: tuple[EndgameAttempt, ...] = ()
    """In log order."""
    puzzle_attempts: tuple[PuzzleAttempt, ...] = ()
    """In log order."""
    mistakes: tuple[Mistake, ...] = ()
    """In log order."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    """A consistent read of the whole database (export, §16.9; restore previews, §16.10)."""

    device_id: uuid.UUID
    device_name: str
    next_seq: int
    history: History
    rows: tuple[tuple[Any, ...], ...] = ()
    """With `snapshot(rows=True)`, the events as `SNAPSHOT_ROW_COLUMNS` rows in log order,
    and `history.events` empty: an export makes its records from them, no `Event` built."""


@dataclass(frozen=True, slots=True)
class AppliedTombstone:
    """A tombstone a merge stored, with what applying it deleted here (§16.3, §16.10)."""

    tombstone: Tombstone
    events: int
    """This database's events it deleted."""
    endgame_attempts: int
    """This database's endgame attempts it deleted (an `erase_all` only)."""
    puzzle_attempts: int = 0
    """This database's puzzle attempts it deleted (an `erase_all` only)."""
    mistakes: int = 0
    """This database's mistake rows it deleted (an `erase_all` only)."""


@dataclass(frozen=True, slots=True)
class MergeStats:
    """What `EventStore.merge_history` changed (or, as a dry run, would change) (§16.12)."""

    added: Mapping[uuid.UUID, tuple[int, int]] = field(default_factory=dict)
    """Per set, the events inserted and the `puzzle_solved` among them."""
    covered: int = 0
    """The file's events skipped as covered by a stored tombstone (§16.3)."""
    left_out: Mapping[uuid.UUID, int] = field(default_factory=dict)
    """Per set, the puzzle events skipped for a `puzzle_index` at or above the local set's
    puzzle count, with the moves and solves of their presentations (§16.12)."""
    tombstones: tuple[AppliedTombstone, ...] = ()
    """The tombstones stored, in log order."""
    attempts_added: int = 0
    """The endgame attempts inserted."""
    attempts_covered: int = 0
    """The file's endgame attempts skipped as covered by a stored `erase_all` (§16.3)."""
    puzzle_attempts_added: int = 0
    """The puzzle attempts inserted."""
    puzzle_attempts_covered: int = 0
    """The file's puzzle attempts skipped as covered by a stored `erase_all` (§16.3)."""
    mistakes_added: int = 0
    """The mistake rows inserted."""
    mistakes_covered: int = 0
    """The file's mistake rows skipped as covered by a stored `erase_all` (§16.3)."""
    known_sets_added: tuple[uuid.UUID, ...] = ()
    known_sets_updated: tuple[uuid.UUID, ...] = ()
    """Rows given the file's version (`take_sets`) or a missing lines digest."""
    other_versions: tuple[uuid.UUID, ...] = ()
    """Sets the file knows in another version, not taken: the local row stays (§3.7)."""
    changed_sets: frozenset[uuid.UUID] = frozenset()
    """The sets whose events or known-set row changed."""

    @property
    def events_added(self) -> int:
        return sum(events for events, _ in self.added.values())

    @property
    def changed(self) -> bool:
        """Whether the merge changed anything (other than `merged:<device id>`)."""
        return bool(
            self.added
            or self.tombstones
            or self.attempts_added
            or self.puzzle_attempts_added
            or self.mistakes_added
            or self.known_sets_added
            or self.known_sets_updated
        )


class _DryRun(Exception):
    """Rolls a dry-run merge back, carrying what it did."""

    def __init__(self, stats: MergeStats) -> None:
        super().__init__("dry run")
        self.stats = stats


@dataclass(frozen=True, slots=True)
class _Coverable:
    """An event as tombstone coverage reads it (`tombstones.CoverableEvent`)."""

    event: Event
    shown_seq: int | None

    @property
    def origin(self) -> uuid.UUID:
        return self.event.origin

    @property
    def origin_seq(self) -> int:
        return self.event.origin_seq

    @property
    def set_id(self) -> uuid.UUID:
        return self.event.set_id

    @property
    def cycle(self) -> int:
        return self.event.cycle

    @property
    def log_key(self) -> tuple[int, bytes, int]:
        return self.event.log_key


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


class OrdExhaustedError(StorageError):
    """An append would need an `ord` past `MAX_TS_MS` (§16.1): only a log merged from a damaged
    save file gets there, and restoring a backup or undoing that merge mends it."""


class RunArchivedError(NoCycleError):
    """The set's latest run is archived: there is no current cycle until a new run starts."""


EVENT_CACHE_SIZE = 64
"""`events()` results kept (least recently used out)."""

_EventsKey = tuple[uuid.UUID, int | None, frozenset[EventType] | None, int | None]
"""An `events()` read: (set, cycle, types, puzzle index)."""
_StreakRows = tuple[tuple[int, int, bool], ...]
"""What `solves_and_mistakes` reads: (cycle, puzzle index, solved)."""
type _Kept[K, V] = OrderedDict[tuple[int, int, K], V]
"""Reads kept by (own write generation, `data_version`, the read's own key)."""

_LOG_KEY = ("ord", "origin", "origin_seq")
LOG_ORDER = ", ".join(_LOG_KEY)
"""`ORDER BY` of the log order (§5.2, §16.1): `origin` compares as bytes (a BLOB)."""
LOG_ORDER_DESC = ", ".join(f"{column} DESC" for column in _LOG_KEY)
"""The log order reversed (latest first)."""

_CYCLE_STARTED = EventType.CYCLE_STARTED.value


def _defining(cycle_filter: str = "") -> str:
    """`WITH defining (cycle, d_ord, d_origin, d_seq)`: the key of each cycle's *defining*
    `cycle_started` in the set `:set` (the first in log order, §5.4 *Merged logs*), optionally
    only for the cycles `cycle_filter` (a condition on `cycle`) keeps."""
    return (
        "WITH defining (cycle, d_ord, d_origin, d_seq) AS ("
        "SELECT cycle, ord, origin, origin_seq FROM ("
        "SELECT cycle, ord, origin, origin_seq, ROW_NUMBER() OVER ("
        "PARTITION BY cycle ORDER BY ord, origin, origin_seq) AS n FROM events "
        f"WHERE set_id = :set AND type = '{_CYCLE_STARTED}'{cycle_filter}) WHERE n = 1) "
    )


_EFFECTIVE = (
    "e.set_id = :set "
    "AND (e.ord, e.origin, e.origin_seq) >= (d.d_ord, d.d_origin, d.d_seq) "
    f"AND (e.type != '{_CYCLE_STARTED}' OR (e.origin = d.d_origin AND e.origin_seq = d.d_seq)) "
    "AND (s.id IS NULL OR (s.ord, s.origin, s.origin_seq) >= (d.d_ord, d.d_origin, d.d_seq))"
)
"""The rules of the effective log (§5.4 *Merged logs*) on `events AS e` joined to its cycle's
`defining AS d` (which drops events of a cycle without one) and its presentation `events AS s`:
no `cycle_started` but the defining one (1), nothing before it (2), no move or solve of a
presentation dropped (3; a presentation is never a `cycle_started`, so only rule 2 drops it)."""


def _effective_select(
    columns: str,
    where: Sequence[str] = (),
    *,
    cycle: bool = False,
    descending: bool = False,
    limit: int | None = None,
) -> str:
    """A query of `columns` of `events AS e` over the effective log of the set `:set` (§5.4),
    in log order (or reversed), with the extra conditions `where`; `cycle` restricts it to the
    cycle `:cycle`, the defining events too."""
    order = _PREFIXED_ORDER_DESC if descending else _PREFIXED_ORDER
    return (
        f"{_defining(' AND cycle = :cycle' if cycle else '')}"
        f"SELECT {columns} FROM events AS e JOIN defining AS d ON d.cycle = e.cycle "
        "LEFT JOIN events AS s ON s.id = e.shown_id "
        f"WHERE {' AND '.join((_EFFECTIVE, *where))} ORDER BY {order}"
        + ("" if limit is None else f" LIMIT {int(limit)}")
    )


_ROW_COLUMNS = (
    "type, ts_ms, utc_offset_s, set_id, cycle, puzzle_index, shown_id, ply, move_uci, "
    "correct, data, origin, origin_seq, ord"
)
_COLUMNS = f"id, {_ROW_COLUMNS}"
SNAPSHOT_ROW_COLUMNS = (
    "origin, origin_seq, ord, type, ts_ms, utc_offset_s, set_id, cycle, puzzle_index, "
    "shown_seq, ply, move_uci, correct, data"
)
"""The values of a `Snapshot.rows` row: the columns as stored (`origin` and `set_id` bytes,
`correct` 0 or 1, `data` JSON text), `shown_seq` the presentation's `origin_seq`."""
_SNAPSHOT_ROW_SELECT = (
    "e.origin, e.origin_seq, e.ord, e.type, e.ts_ms, e.utc_offset_s, e.set_id, e.cycle, "
    "e.puzzle_index, shown.origin_seq, e.ply, e.move_uci, e.correct, e.data"
)
_PREFIXED_COLUMNS = ", ".join(f"e.{column}" for column in _COLUMNS.split(", "))
_PREFIXED_ORDER = ", ".join(f"e.{column}" for column in _LOG_KEY)
_PREFIXED_ORDER_DESC = ", ".join(f"e.{column} DESC" for column in _LOG_KEY)


@functools.lru_cache(maxsize=1024)
def _origin(raw: bytes) -> uuid.UUID:
    """The origin or set of a row: few distinct values, parsed once each."""
    return uuid.UUID(bytes=raw)


def _row_to_event(row: tuple[Any, ...], known_set: uuid.UUID | None = None) -> Event:
    """`known_set`: the set the query asked for, used as is instead of parsing each row's."""
    (id_, type_, ts_ms, offset, set_id, cycle, index, shown_id, ply, uci, correct, data) = row[:12]
    origin, origin_seq, ord_ = row[12:]
    return Event(
        id=id_,
        type=EventType(type_),
        at=Instant(ts_ms, offset),
        set_id=known_set if known_set is not None else _origin(set_id),
        cycle=cycle,
        puzzle_index=index,
        shown_id=shown_id,
        ply=ply,
        move_uci=uci,
        correct=None if correct is None else bool(correct),
        data=None if data is None else json.loads(data),
        origin=_origin(origin),
        origin_seq=origin_seq,
        ord=ord_,
    )


def _event_row(id_: int, event: Event, shown_id: int | None) -> tuple[object, ...]:
    """`event` as the values of `_COLUMNS`, with the local `id_` and `shown_id` given."""
    return (
        id_,
        str(event.type),
        event.at.ts_ms,
        event.at.utc_offset_s,
        event.set_id.bytes,
        event.cycle,
        event.puzzle_index,
        shown_id,
        event.ply,
        event.move_uci,
        None if event.correct is None else int(event.correct),
        None if event.data is None else _json(event.data),
        event.origin.bytes,
        event.origin_seq,
        event.ord,
    )


def _known_set_row(k: KnownSet) -> tuple[object, ...]:
    return (k.set_id.bytes, k.digest, k.name, k.puzzle_count, k.first_seen_ms, k.lines_digest)


def _row_to_tombstone(row: tuple[Any, ...]) -> Tombstone:
    origin, origin_seq, ord_, kind, set_id, cycles = row
    return Tombstone(
        origin=_origin(origin),
        origin_seq=origin_seq,
        ord=ord_,
        kind=TombstoneKind(kind),
        set_id=None if set_id is None else uuid.UUID(bytes=set_id),
        cycles=None if cycles is None else tuple(json.loads(cycles)),
    )


def _tombstone_row(t: Tombstone) -> tuple[object, ...]:
    return (
        t.origin.bytes,
        t.origin_seq,
        t.ord,
        str(t.kind),
        None if t.set_id is None else t.set_id.bytes,
        None if t.cycles is None else json.dumps(list(t.cycles), separators=(",", ":")),
    )


def _json(data: Mapping[str, object]) -> str:
    try:
        return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise EventRejectedError(f"event data is not JSON-serialisable: {exc}") from None


def _uci(move: chesscore.Move | str) -> str:
    try:
        parsed = move if isinstance(move, chesscore.Move) else chesscore.Move.from_uci(move)
    except chesscore.InvalidMoveError:
        raise EventRejectedError(f"not a UCI move: {move!r}") from None
    if not parsed:
        raise EventRejectedError("the null move cannot be attempted")
    return parsed.uci()


def _check_attempts(
    attempts: Sequence[EndgameAttempt | PuzzleAttempt | Mistake],
    others: Collection[tuple[uuid.UUID, int]] = (),
    kind: str = "endgame attempt",
) -> None:
    """Attempts or mistake rows (`kind`) in strictly ascending log order, none sharing an
    identity with another or with `others` (the records beside them); raises
    `EventRejectedError`."""
    seen: set[tuple[uuid.UUID, int]] = set()
    for number, attempt in enumerate(attempts, 1):
        if number > 1 and attempt.log_key <= attempts[number - 2].log_key:
            raise EventRejectedError(f"{kind} {number} is not after the one before it")
        if attempt.identity in seen or attempt.identity in others:
            raise EventRejectedError(f"{kind} {number} repeats an identity: {attempt.identity}")
        seen.add(attempt.identity)


class EventStore:
    """The SQLite event log (§5). Construct with `EventStore.open`."""

    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        """Wrap an already migrated connection (see `storage.db.connect`). A database without a
        device name gets the default one (§16.1)."""
        self._conn = conn
        self.clock = clock
        self._generation = 0
        """Bumped by every write of `events` through this store (`_log_changed`)."""
        self._events_cache: _Kept[_EventsKey, tuple[Event, ...]] = OrderedDict()
        self._streak_cache: _Kept[uuid.UUID, _StreakRows] = OrderedDict()
        self._mistakes_cache: _Kept[None, tuple[Mistake, ...]] = OrderedDict()
        self._device_id = sync_meta.device_id(conn)
        if sync_meta.device_name(conn) is None:
            with transaction(conn):
                sync_meta.ensure_device_name(conn, sync_meta.default_device_name())

    @classmethod
    def open(cls, path: Path | str, clock: Clock, *, backups_dir: Path | None = None) -> EventStore:
        """Open or create the database at `path` (":memory:" for a throwaway one). With
        `backups_dir`, a database with migrations pending is copied there first (§5.2)."""
        return cls(connect(path, backups_dir=backups_dir, clock=clock), clock)

    @property
    def device_id(self) -> uuid.UUID:
        """This device's id (§16.1): made by migration 6, never changed."""
        return self._device_id

    @property
    def device_name(self) -> str:
        """This device's name, labelling it in save files (§16.1)."""
        name = sync_meta.device_name(self._conn)
        assert name is not None  # written on opening
        return name

    @device_name.setter
    def device_name(self, name: str) -> None:
        """Rename this device; raises `sync_meta.DeviceNameError` for an invalid name."""
        with transaction(self._conn):
            sync_meta.set_device_name(self._conn, name)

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
        """Permanently delete every event, every endgame and puzzle attempt and every mistake
        row: the user's explicit "Erase data" (§5.1, §8).

        Events are only ever removed in whole groups (this, `delete_run`, a received tombstone
        in `merge_history`, `replace_history`), never as single rows. One transaction writes
        the `erase_all` tombstone that replays the erase on other devices (§16.3), lifts the
        append-only triggers, deletes every event, attempt and mistake row (of any origin) and
        restores the triggers; `known_sets` (set identity, not progress) is kept. The file is
        then vacuumed so no deleted row lingers.
        """
        with deleting_transaction(self._conn) as conn:
            self._log_changed()
            self._write_tombstone(TombstoneKind.ERASE_ALL)
            conn.execute("DROP TRIGGER events_no_delete")
            conn.execute("DELETE FROM events")
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'events'")
            conn.execute(EVENTS_NO_DELETE)
            endgame_attempts.delete_before(conn)
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'endgame_attempts'")
            puzzle_attempts.delete_before(conn)
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'puzzle_attempts'")
            mistakes.delete_before(conn)
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'mistakes'")
        self._conn.execute("VACUUM")

    def delete_run(
        self, set_id: uuid.UUID, cycles: Collection[int], *, archive_previous: bool = False
    ) -> None:
        """Permanently delete every event of `set_id` in `cycles` (one run's cycles): the user
        deleting a run from the history (§5.1, §8).

        Like `erase_history`, it removes a whole group at once, never single rows. One
        transaction writes the `delete_run` tombstone (§16.3), then lifts the append-only
        trigger, deletes and restores it. `archive_previous` then archives the run that has
        become the set's latest (one ended only by the deleted run starting, §5.4), so it does
        not become active again; that `run_archived` comes after the tombstone. The file is
        vacuumed so no deleted row lingers.
        """
        if not cycles:
            return
        numbers = sorted(set(cycles))
        with deleting_transaction(self._conn) as conn:
            self.require_set(set_id)
            self._log_changed()
            self._write_tombstone(TombstoneKind.DELETE_RUN, set_id, numbers)
            conn.execute("DROP TRIGGER events_no_delete")
            conn.execute(
                f"DELETE FROM events WHERE set_id = ? AND cycle IN "
                f"({', '.join('?' * len(numbers))})",
                (set_id.bytes, *numbers),
            )
            conn.execute(EVENTS_NO_DELETE)
            latest = self.current_cycle(set_id)
            if archive_previous and latest is not None and not self.run_archived(set_id):
                data = _json({"reason": ArchiveReason.DELETED.value})
                self._insert(EventType.RUN_ARCHIVED, set_id, latest, data=data)
        self._conn.execute("VACUUM")

    def _write_tombstone(
        self, kind: TombstoneKind, set_id: uuid.UUID | None = None, cycles: Sequence[int] = ()
    ) -> Tombstone:
        """Store a tombstone of this device, numbered and placed as an event is (§16.1), before
        the rows it covers are deleted; call inside that deletion's transaction."""
        now = self.clock.now()
        tombstone = Tombstone(
            origin=self._device_id,
            origin_seq=sync_meta.take_seq(self._conn),
            ord=self._next_ord(now.ts_ms),
            kind=kind,
            set_id=set_id,
            cycles=tuple(cycles) if kind is TombstoneKind.DELETE_RUN else None,
        )
        stored = tombstones.store(
            self._conn,
            tombstone.origin,
            tombstone.origin_seq,
            tombstone.ord,
            kind,
            set_id,
            tombstone.cycles,
        )
        assert stored
        return tombstone

    def tombstones(self) -> list[Tombstone]:
        """Every stored tombstone, in log order (§16.3)."""
        return [
            _row_to_tombstone(row)
            for row in self._conn.execute(
                "SELECT origin, origin_seq, ord, kind, set_id, cycles FROM sync_tombstones "
                f"ORDER BY {LOG_ORDER}"
            )
        ]

    # --- save files (§16.9, §16.11) --------------------------------------------------------

    def snapshot(self, *, rows: bool = False) -> Snapshot:
        """`sync_meta`'s identity, every event in log order (with its presentation's
        `origin_seq`), the known sets, and the tombstones, attempts and mistake rows in log order,
        read in one read transaction so they are consistent (an export, §16.9). With `rows`
        the events are `Snapshot.rows` rather than `LogEntry`s."""
        conn = self._conn
        conn.execute("BEGIN")
        try:
            device_name = sync_meta.device_name(conn)
            assert device_name is not None  # written on opening
            next_seq = sync_meta.next_seq(conn)
            columns = _SNAPSHOT_ROW_SELECT if rows else f"{_PREFIXED_COLUMNS}, shown.origin_seq"
            found = conn.execute(
                f"SELECT {columns} FROM events AS e "
                f"LEFT JOIN events AS shown ON shown.id = e.shown_id ORDER BY {_PREFIXED_ORDER}"
            ).fetchall()
            events = () if rows else tuple(LogEntry(_row_to_event(r[:-1]), r[-1]) for r in found)
            known = tuple(
                KnownSet(uuid.UUID(bytes=set_id), digest, name, count, first_seen, lines)
                for set_id, digest, name, count, first_seen, lines in conn.execute(
                    "SELECT set_id, digest, name, puzzle_count, first_seen_ms, lines_digest "
                    "FROM known_sets ORDER BY set_id"
                )
            )
            tombstones = tuple(
                _row_to_tombstone(row)
                for row in conn.execute(
                    "SELECT origin, origin_seq, ord, kind, set_id, cycles FROM sync_tombstones "
                    f"ORDER BY {LOG_ORDER}"
                )
            )
            attempts = tuple(endgame_attempts.read_all(conn))
            puzzles = tuple(puzzle_attempts.read_all(conn))
            missed = tuple(mistakes.read_all(conn))
        finally:
            conn.execute("COMMIT")  # a read transaction: nothing to roll back
        return Snapshot(
            self._device_id,
            device_name,
            next_seq,
            History(events, known, tombstones, attempts, puzzles, missed),
            tuple(found) if rows else (),
        )

    def replace_history(self, history: History) -> None:
        """Replace every event, the known sets, the tombstones, the attempts and the mistake
        rows by `history`'s: a restore or undo (§5.1, §16.11, §16.13), after its automatic backup.

        One transaction lifts and restores the append-only trigger, deletes every event and
        resets the `events` sequence, then inserts `history.events` in their (log) order with
        new ids from 1, each `shown_seq` mapped to the new id of its presentation, which must
        come earlier and have the same origin; the event's own `id` and `shown_id` are
        ignored. The endgame and puzzle attempts and the mistake rows are replaced likewise, in
        their log order, with new ids.
        `sync_meta` keeps this device's id and name; `next_seq` is raised above every
        own-origin `origin_seq` stored, never lowered. The file is then vacuumed. Raises
        `EventRejectedError` (nothing changed) for events, attempts or mistake rows out of log
        order, a repeated identity or a dangling `shown_seq`; `sqlite3.Error` for a row the
        schema rejects.
        """
        rows: list[tuple[object, ...]] = []
        ids: dict[tuple[uuid.UUID, int], int] = {}
        previous: tuple[int, bytes, int] | None = None
        for number, entry in enumerate(history.events, 1):
            event = entry.event
            if previous is not None and event.log_key <= previous:
                raise EventRejectedError(f"event {number} is not after the one before it")
            previous = event.log_key
            identity = (event.origin, event.origin_seq)
            if identity in ids:
                raise EventRejectedError(f"event {number} repeats an identity: {identity}")
            ids[identity] = number
            shown_id = None
            if entry.shown_seq is not None:
                shown_id = ids.get((event.origin, entry.shown_seq))
                if shown_id is None:
                    raise EventRejectedError(
                        f"event {number} names presentation {entry.shown_seq}, which is not an "
                        "earlier event of its origin"
                    )
            rows.append(_event_row(number, event, shown_id))
        _check_attempts(history.endgame_attempts, ids.keys())
        endgame_ids = {a.identity for a in history.endgame_attempts}
        _check_attempts(history.puzzle_attempts, ids.keys() | endgame_ids, "puzzle attempt")
        attempt_ids = endgame_ids | {a.identity for a in history.puzzle_attempts}
        _check_attempts(history.mistakes, ids.keys() | attempt_ids, "mistake")
        own = [e.event.origin_seq for e in history.events if e.event.origin == self._device_id]
        own += [t.origin_seq for t in history.tombstones if t.origin == self._device_id]
        own += [a.origin_seq for a in history.endgame_attempts if a.origin == self._device_id]
        own += [a.origin_seq for a in history.puzzle_attempts if a.origin == self._device_id]
        own += [m.origin_seq for m in history.mistakes if m.origin == self._device_id]
        with deleting_transaction(self._conn) as conn:
            conn.execute("DROP TRIGGER events_no_delete")
            conn.execute("DELETE FROM events")
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'events'")
            conn.execute(EVENTS_NO_DELETE)
            self._log_changed()
            conn.executemany(
                f"INSERT INTO events ({_COLUMNS}) VALUES ({', '.join('?' * 15)})", rows
            )
            conn.execute("DELETE FROM known_sets")
            conn.executemany(
                "INSERT INTO known_sets (set_id, digest, name, puzzle_count, first_seen_ms, "
                "lines_digest) VALUES (?, ?, ?, ?, ?, ?)",
                [_known_set_row(k) for k in history.known_sets],
            )
            conn.execute("DELETE FROM sync_tombstones")
            conn.executemany(
                "INSERT INTO sync_tombstones (origin, origin_seq, ord, kind, set_id, cycles) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [_tombstone_row(t) for t in history.tombstones],
            )
            endgame_attempts.replace_all(conn, history.endgame_attempts)
            puzzle_attempts.replace_all(conn, history.puzzle_attempts)
            mistakes.replace_all(conn, history.mistakes)
            sync_meta.raise_next_seq(conn, max(own, default=0) + 1)
        self._conn.execute("VACUUM")

    def merge_history(
        self,
        history: History,
        *,
        take_sets: Collection[uuid.UUID] = (),
        merged_from: tuple[uuid.UUID, int] | None = None,
        dry_run: bool = False,
    ) -> MergeStats:
        """Merge another device's `history` (a save file's) into this database, in one
        transaction (§16.12 *Database*):

        - *known sets*: a missing row is inserted as given; one with the local digest changes
          nothing (a local `lines_digest` of `NULL` takes the given one); one with another
          digest is taken (digest, lines digest, name, count; `first_seen_ms` kept) only for
          the sets in `take_sets` (whose file in the save was a newer compatible version),
          else the local row stays (`other_versions`);
        - *tombstones* not stored here are stored and applied (§16.3), in log order;
        - *events*, in log order: one whose identity is here changes nothing; one covered by a
          stored tombstone is skipped, and so is one whose presentation was skipped; a puzzle
          event whose index is not below the local set's puzzle count is skipped
          (`left_out`); every other is inserted with a new local id, its `shown_seq` mapped to
          the local id of its presentation;
        - *endgame attempts*, in log order: one whose identity is here changes nothing; one
          covered by a stored `erase_all` is skipped (`attempts_covered`); every other is
          inserted with a new local id; *puzzle attempts* and *mistake rows* likewise (a
          `delete_run` never covers either);
        - `merged:<device id>` becomes `merged_from`'s `created_ms` if greater.

        The file is vacuumed if anything was deleted. With `dry_run` everything is done and
        then rolled back: what the merge would do, for its preview (§16.10). Raises
        `EventRejectedError` (nothing changed) for events, attempts or mistake rows out of log
        order, a repeated attempt or row, or a presentation that is not an earlier event of its
        origin.
        """
        entries = history.events
        for number in range(1, len(entries)):
            if entries[number].event.log_key <= entries[number - 1].event.log_key:
                raise EventRejectedError(f"event {number + 1} is not after the one before it")
        _check_attempts(history.endgame_attempts)
        _check_attempts(history.puzzle_attempts, kind="puzzle attempt")
        _check_attempts(history.mistakes, kind="mistake")
        try:
            with deleting_transaction(self._conn):  # its tombstones may delete many
                self._log_changed()
                stats = self._merge(history, frozenset(take_sets), merged_from)
                if dry_run:
                    raise _DryRun(stats)
        except _DryRun as done:
            return done.stats
        finally:
            self._log_changed()
        if stats.tombstones:
            self._conn.execute("VACUUM")
        return stats

    def record_merged(self, device: uuid.UUID, created_ms: int) -> None:
        """Remember a save file of `device` created at `created_ms` as merged, or found to hold
        nothing new (`merged:<device id>`, §16.1, §16.14); an older one changes nothing."""
        with transaction(self._conn):
            sync_meta.record_merged(self._conn, device, created_ms)

    def merged(self, device: uuid.UUID) -> int | None:
        """The `created_ms` of the newest save file of `device` merged, or found to hold nothing
        new (§16.1); `None` if none was."""
        return sync_meta.merged(self._conn, device)

    def max_seqs(self) -> dict[uuid.UUID, int]:
        """For every origin with an event, attempt, mistake row or tombstone here, the largest
        `origin_seq` among them: what the transfer folder compares a manifest's `max_seq` with
        (§16.14)."""
        found: dict[uuid.UUID, int] = {}
        tables = ("events", "endgame_attempts", "puzzle_attempts", "mistakes", "sync_tombstones")
        for table in tables:
            rows = self._conn.execute(
                f"SELECT origin, MAX(origin_seq) FROM {table} GROUP BY origin"
            ).fetchall()
            for origin, seq in rows:
                key = uuid.UUID(bytes=origin)
                found[key] = max(found.get(key, 0), seq)
        return found

    def _merge(
        self,
        history: History,
        take_sets: frozenset[uuid.UUID],
        merged_from: tuple[uuid.UUID, int] | None,
    ) -> MergeStats:
        conn = self._conn
        changed: set[uuid.UUID] = set()

        # Known sets (§3.7): the local row wins but for a newer compatible version.
        added_sets: list[uuid.UUID] = []
        updated_sets: list[uuid.UUID] = []
        other_versions: list[uuid.UUID] = []
        for k in history.known_sets:
            local = self.known_set(k.set_id)
            if local is None:
                conn.execute(
                    "INSERT INTO known_sets (set_id, digest, name, puzzle_count, first_seen_ms, "
                    "lines_digest) VALUES (?, ?, ?, ?, ?, ?)",
                    _known_set_row(k),
                )
                added_sets.append(k.set_id)
            elif local.digest == k.digest:
                if local.lines_digest is None and k.lines_digest is not None:
                    conn.execute(
                        "UPDATE known_sets SET lines_digest = ? WHERE set_id = ?",
                        (k.lines_digest, k.set_id.bytes),
                    )
                    updated_sets.append(k.set_id)
                continue
            elif k.set_id in take_sets:
                conn.execute(
                    "UPDATE known_sets SET digest = ?, name = ?, puzzle_count = ?, "
                    "lines_digest = ? WHERE set_id = ?",
                    (k.digest, k.name, k.puzzle_count, k.lines_digest, k.set_id.bytes),
                )
                updated_sets.append(k.set_id)
            else:
                other_versions.append(k.set_id)
                continue
            changed.add(k.set_id)

        # Tombstones (§16.3): store the new ones, and delete what each covers here.
        applied: list[AppliedTombstone] = []
        new = [
            t
            for t in sorted(history.tombstones, key=lambda t: t.log_key)
            if tombstones.store(conn, t.origin, t.origin_seq, t.ord, t.kind, t.set_id, t.cycles)
        ]
        if new:
            conn.execute("DROP TRIGGER events_no_delete")
            for t in new:
                deleted, attempts, puzzles, missed, sets = tombstones.apply(
                    conn, t.kind, t.log_key, t.set_id, t.cycles
                )
                applied.append(AppliedTombstone(t, deleted, attempts, puzzles, missed))
                changed |= sets
            conn.execute(EVENTS_NO_DELETE)
        coverage = tombstones.Coverage(self.tombstones())
        check_coverage = not coverage.empty

        # Events, in log order; a presentation comes before its moves and solve.
        local_ids: dict[tuple[bytes, int], int] = {
            (origin, seq): id_
            for origin, seq, id_ in conn.execute("SELECT origin, origin_seq, id FROM events")
        }
        counts: dict[uuid.UUID, int] = {}
        skipped: set[tuple[bytes, int]] = set()
        added: dict[uuid.UUID, list[int]] = {}
        left_out: dict[uuid.UUID, int] = {}
        covered = 0
        insert = f"INSERT INTO events ({_ROW_COLUMNS}) VALUES ({', '.join('?' * 14)})"
        for number, entry in enumerate(history.events, 1):
            event = entry.event
            origin = event.origin.bytes
            identity = (origin, event.origin_seq)
            if identity in local_ids:
                continue
            if check_coverage and coverage.covers(_Coverable(event, entry.shown_seq)):
                covered += 1
                skipped.add(identity)
                continue
            shown_id = None
            if entry.shown_seq is not None:
                presentation = (origin, entry.shown_seq)
                if presentation in skipped:
                    skipped.add(identity)
                    left_out[event.set_id] = left_out.get(event.set_id, 0) + 1
                    continue
                shown_id = local_ids.get(presentation)
                if shown_id is None:
                    raise EventRejectedError(
                        f"event {number} names presentation {entry.shown_seq}, which is not an "
                        "earlier event of its origin"
                    )
            if event.set_id not in counts:
                counts[event.set_id] = self.require_set(event.set_id).puzzle_count
            if event.puzzle_index is not None and event.puzzle_index >= counts[event.set_id]:
                skipped.add(identity)
                left_out[event.set_id] = left_out.get(event.set_id, 0) + 1
                continue
            cursor = conn.execute(insert, _event_row(0, event, shown_id)[1:])
            assert cursor.lastrowid is not None
            local_ids[identity] = cursor.lastrowid
            tally = added.setdefault(event.set_id, [0, 0])
            tally[0] += 1
            tally[1] += event.type is EventType.PUZZLE_SOLVED
        changed |= added.keys()

        # Endgame attempts, in log order: a union by identity, less what tombstones cover.
        held = endgame_attempts.identities(conn)
        new_attempts: list[EndgameAttempt] = []
        attempts_covered = 0
        for attempt in history.endgame_attempts:
            if (attempt.origin.bytes, attempt.origin_seq) in held:
                continue
            if check_coverage and coverage.covers_attempt(attempt.log_key):
                attempts_covered += 1
                continue
            new_attempts.append(attempt)
        endgame_attempts.insert(conn, new_attempts)

        # Puzzle attempts, likewise.
        held = puzzle_attempts.identities(conn)
        new_puzzles: list[PuzzleAttempt] = []
        puzzles_covered = 0
        for puzzle in history.puzzle_attempts:
            if (puzzle.origin.bytes, puzzle.origin_seq) in held:
                continue
            if check_coverage and coverage.covers_attempt(puzzle.log_key):
                puzzles_covered += 1
                continue
            new_puzzles.append(puzzle)
        puzzle_attempts.insert(conn, new_puzzles)

        # Mistake rows, likewise: only an `erase_all` covers them, never a `delete_run`.
        held = mistakes.identities(conn)
        new_mistakes: list[Mistake] = []
        mistakes_covered = 0
        for mistake in history.mistakes:
            if (mistake.origin.bytes, mistake.origin_seq) in held:
                continue
            if check_coverage and coverage.covers_attempt(mistake.log_key):
                mistakes_covered += 1
                continue
            new_mistakes.append(mistake)
        mistakes.insert(conn, new_mistakes)

        if merged_from is not None:
            sync_meta.record_merged(conn, *merged_from)
        return MergeStats(
            added={set_id: (n, solved) for set_id, (n, solved) in added.items()},
            covered=covered,
            left_out=left_out,
            tombstones=tuple(applied),
            attempts_added=len(new_attempts),
            attempts_covered=attempts_covered,
            puzzle_attempts_added=len(new_puzzles),
            puzzle_attempts_covered=puzzles_covered,
            mistakes_added=len(new_mistakes),
            mistakes_covered=mistakes_covered,
            known_sets_added=tuple(added_sets),
            known_sets_updated=tuple(updated_sets),
            other_versions=tuple(other_versions),
            changed_sets=frozenset(changed),
        )

    # --- endgame attempts (§5.4, §12.10) -------------------------------------------------

    def record_endgame_attempt(self, result: AttemptResult) -> EndgameAttempt:
        """Append one decided endgame attempt in its own transaction, at the clock's time:
        numbered from this device's counter and placed on the hybrid clock like an event
        (§5.4, §16.1)."""
        now = self.clock.now()
        with transaction(self._conn) as conn:
            self._log_changed()
            return endgame_attempts.append(
                conn,
                self._device_id,
                self._next_ord(now.ts_ms),
                now.ts_ms,
                now.utc_offset_s,
                result,
            )

    def endgame_attempts(self) -> list[EndgameAttempt]:
        """Every endgame attempt, of every origin, in log order (§5.2): the rating and the
        endgame statistics are derived from them (§12.11, §12.16)."""
        return endgame_attempts.read_all(self._conn)

    # --- puzzle attempts (§5.4, §17.3) -------------------------------------------------

    def record_puzzle_attempt(self, result: PuzzleAttemptResult) -> PuzzleAttempt:
        """Append one decided rated-puzzle attempt in its own transaction, at the clock's
        time, numbered and placed like an event (§5.4, §16.1). A failure also appends, in the
        same transaction, the `missed` row of the pool's puzzle (mode `practice` for practice,
        else `rated`; §5.4 *Mistakes*)."""
        now = self.clock.now()
        with transaction(self._conn) as conn:
            self._log_changed()
            attempt = puzzle_attempts.append(
                conn,
                self._device_id,
                self._next_ord(now.ts_ms),
                now.ts_ms,
                now.utc_offset_s,
                result,
            )
            if result.outcome is Outcome.FAILURE:
                practice = result.mode is Mode.PRACTICE
                self._append_mistake(
                    MistakeKind.MISSED,
                    result.pool_id,
                    result.puzzle_index,
                    MistakeMode.PRACTICE if practice else MistakeMode.RATED,
                    at=now,
                )
            return attempt

    def puzzle_attempts(self) -> list[PuzzleAttempt]:
        """Every puzzle attempt, of every origin, in log order (§5.2): the puzzle rating is
        derived from them (§17.5)."""
        return puzzle_attempts.read_all(self._conn)

    # --- mistakes (§5.4 Mistakes) --------------------------------------------------------

    def record_mistake(
        self,
        kind: MistakeKind,
        set_id: uuid.UUID | None,
        puzzle_index: int | None,
        mode: MistakeMode | None,
    ) -> Mistake:
        """Append one row of the mistakes log in its own transaction, at the clock's time,
        numbered and placed like an event (§5.4 *Mistakes*, §16.1). `set_id` is a library
        set's or the rated pool's; the values must pass the table's checks (`MistakeError`)."""
        mistakes.check_values(kind=kind, set_id=set_id, puzzle_index=puzzle_index, mode=mode)
        with transaction(self._conn):
            self._log_changed()
            return self._append_mistake(kind, set_id, puzzle_index, mode)

    def clear_mistakes(self, set_id: uuid.UUID | None) -> Mistake:
        """Clear the mistakes of `set_id`, or of every set with `None`: one `cleared` row, after
        which only later `missed` rows count (§5.4 *Mistakes*)."""
        return self.record_mistake(MistakeKind.CLEARED, set_id, None, None)

    def mistakes(self) -> list[Mistake]:
        """Every row of the mistakes log, of every origin, in log order (§5.2): the puzzles to
        correct are derived from them (§5.4 *Mistakes*). Kept as `events()` is."""
        kept: tuple[Mistake, ...] = self._kept(
            self._mistakes_cache, None, lambda: tuple(mistakes.read_all(self._conn))
        )
        return list(kept)

    def _append_mistake(
        self,
        kind: MistakeKind,
        set_id: uuid.UUID | None,
        puzzle_index: int | None,
        mode: MistakeMode | None,
        *,
        at: Instant | None = None,
    ) -> Mistake:
        """Append one row of this device; call inside the append's transaction. Its `ord` is
        the hybrid clock's next value at the clock's time; its `ts_ms` is `at`'s, the time of
        the move or attempt it records, or the clock's."""
        now = self.clock.now()
        stamp = now if at is None else at
        return mistakes.append(
            self._conn,
            self._device_id,
            self._next_ord(now.ts_ms),
            stamp.ts_ms,
            stamp.utc_offset_s,
            kind,
            set_id,
            puzzle_index,
            mode,
        )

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

    def first_seen_ms(self, set_id: uuid.UUID) -> int | None:
        """When the set was first loaded (`known_sets.first_seen_ms`); `None` if it never was
        (§14.10)."""
        row = self._conn.execute(
            "SELECT first_seen_ms FROM known_sets WHERE set_id = ?", (set_id.bytes,)
        ).fetchone()
        return None if row is None else int(row[0])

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
            cycle = self._highest_cycle(set_id) + 1
            return self._insert(EventType.CYCLE_STARTED, set_id, cycle, data=data)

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
            extra: dict[str, Any] = {} if data is None else {"data": _json(data)}
            return self._insert(
                EventType.PUZZLE_SHOWN, set_id, cycle, puzzle_index=puzzle_index, **extra
            )

    def record_move(
        self,
        shown_id: int,
        ply: int,
        move: chesscore.Move | str,
        correct: bool,
        *,
        solves: bool = False,
        hint: int | None = None,
        shift_ms: int = 0,
        miss: bool = False,
    ) -> tuple[Event, ...]:
        """Record a legal move in presentation `shown_id`; returns the appended events.

        With `solves=True` (the final correct move) `puzzle_solved` is written in the same
        transaction. `hint` records a hint of that level instead of a move: a wrong attempt
        whose move is the one hinted, with `data = {"hint": level}` (§5.4, §7 rule 9). The
        presentation must belong to the set's current cycle and must not be solved already.
        `shift_ms` (≥ 0) stamps the events' `ts_ms` that much before the clock's time: the
        time the presentation was paused (§7.4). Their `ord` is not moved back (§16.1).
        `miss` (a wrong move or hint only) also appends, in the same transaction, the `missed`
        row of the presentation's puzzle (mode `training`, the move's `ts_ms`; §5.4 *Mistakes*);
        it is not an event, so it is not returned.
        """
        uci = _uci(move)
        if isinstance(shift_ms, bool) or shift_ms < 0:
            raise EventRejectedError(f"a shift is ≥ 0 ms: {shift_ms!r}")
        if isinstance(ply, bool) or ply < 0 or ply % 2:
            raise EventRejectedError(f"user moves are at even plies ≥ 0: {ply!r}")
        if solves and not correct:
            raise EventRejectedError("only a correct move can solve a puzzle")
        if miss and correct:
            raise EventRejectedError("only a wrong move or a hint is a miss")
        extra: dict[str, object] = {}
        if hint is not None:
            if isinstance(hint, bool) or hint not in HINT_LEVELS or correct:
                raise EventRejectedError(f"a hint is a wrong attempt of level 1 or 2: {hint!r}")
            extra["data"] = _json({"hint": hint})
        with transaction(self._conn):
            shown = self.event(shown_id)
            if shown is None or shown.type is not EventType.PUZZLE_SHOWN:
                raise EventRejectedError(f"event {shown_id} is not a puzzle_shown event")
            if shown.origin != self._device_id:
                # a save file names a presentation within one origin (§16.5 "sh")
                raise EventRejectedError(f"presentation {shown_id} was recorded on another device")
            if shown.cycle != self.active_cycle(shown.set_id) or not self._effective(shown):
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
                    shift_ms=shift_ms,
                    **common,
                    **extra,
                )
            ]
            if solves:
                events.append(
                    self._insert(
                        EventType.PUZZLE_SOLVED,
                        shown.set_id,
                        shown.cycle,
                        shift_ms=shift_ms,
                        **common,
                    )
                )
            if miss:
                self._append_mistake(
                    MistakeKind.MISSED,
                    shown.set_id,
                    shown.puzzle_index,
                    MistakeMode.TRAINING,
                    at=events[0].at,
                )
            return tuple(events)

    def _require_cycle(self, set_id: uuid.UUID) -> int:
        cycle = self.current_cycle(set_id)
        if cycle is None:
            raise NoCycleError(f"set {set_id} has no cycle; start cycle 1 first")
        if self.run_archived(set_id):
            raise RunArchivedError(f"set {set_id} has no active run; plan a new one first")
        return cycle

    def _effective(self, event: Event) -> bool:
        """Whether `event` (not a move or solve) is in its set's effective log (§5.4)."""
        row = self._conn.execute(
            _effective_select("1", ("e.id = :id",), cycle=True, limit=1),
            {"set": event.set_id.bytes, "cycle": event.cycle, "id": event.id},
        ).fetchone()
        return row is not None

    def _log_changed(self) -> None:
        """The log is (about to be) written: no kept read is current any more."""
        self._generation += 1
        self._events_cache.clear()
        self._streak_cache.clear()
        self._mistakes_cache.clear()

    def _insert(
        self, type_: EventType, set_id: uuid.UUID, cycle: int, shift_ms: int = 0, **columns: Any
    ) -> Event:
        """Append one event, its `ts_ms` stamped `shift_ms` before the clock's time (§7.4) but
        its `ord` taken from the clock's time itself, so a pause never moves it back in log
        order (§16.1); call inside the append's transaction, which also takes its `origin_seq`
        and so keeps the counter and the log in step (§16.1)."""
        self._log_changed()
        now = self.clock.now()
        values = {
            "origin": self._device_id.bytes,
            "origin_seq": sync_meta.take_seq(self._conn),
            "ord": self._next_ord(now.ts_ms),
            "type": str(type_),
            "ts_ms": now.ts_ms - shift_ms,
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

    def _next_ord(self, ts_ms: int) -> int:
        """`max(ts_ms, H + 1)`, H the largest `ord` of the events, endgame and puzzle attempts,
        mistake rows and tombstones; `ts_ms` with none (§16.1). Raises `OrdExhaustedError`
        rather than go past `MAX_TS_MS`, so the log never holds a row a save file cannot
        carry."""
        (highest,) = self._conn.execute(
            "SELECT MAX(o) FROM (SELECT MAX(ord) AS o FROM events "
            "UNION ALL SELECT MAX(ord) FROM endgame_attempts "
            "UNION ALL SELECT MAX(ord) FROM puzzle_attempts "
            "UNION ALL SELECT MAX(ord) FROM mistakes "
            "UNION ALL SELECT MAX(ord) FROM sync_tombstones)"
        ).fetchone()
        ord_ = ts_ms if highest is None else max(ts_ms, highest + 1)
        if ord_ > MAX_TS_MS:
            raise OrdExhaustedError(
                f"the log order would pass {MAX_TS_MS} (the year 3000): restore a backup or "
                "undo the last merge"
            )
        return ord_

    # --- reads ---------------------------------------------------------------------------

    def current_cycle(self, set_id: uuid.UUID) -> int | None:
        """The set's latest cycle: that of the last defining `cycle_started` in log order
        (§5.4 *Merged logs*, §6.2); `None` before cycle 1 is started. In a log written by one
        device it is the highest cycle number."""
        for event in reversed(self.events(set_id, types=RUN_EVENT_TYPES)):
            if event.type is EventType.CYCLE_STARTED:
                return event.cycle
        return None

    def _highest_cycle(self, set_id: uuid.UUID) -> int:
        """The highest cycle number of any event of the set (0 without one): a new cycle takes
        the next, so it never shares a number with events already here (§5.4)."""
        (cycle,) = self._conn.execute(
            "SELECT MAX(cycle) FROM events WHERE set_id = ?", (set_id.bytes,)
        ).fetchone()
        return 0 if cycle is None else int(cycle)

    def run_archived(self, set_id: uuid.UUID) -> bool:
        """Whether the latest run-delimiting event of the set's effective log (§5.4) is a
        `run_archived`."""
        delimiters = self.events(set_id, types=RUN_EVENT_TYPES)
        return bool(delimiters) and delimiters[-1].type is EventType.RUN_ARCHIVED

    def active_cycle(self, set_id: uuid.UUID) -> int | None:
        """The current cycle of the active run; `None` without one (none yet, or archived)."""
        cycle = self.current_cycle(set_id)
        return None if cycle is None or self.run_archived(set_id) else cycle

    def sets_with_runs(self) -> list[uuid.UUID]:
        """Every set with a `cycle_started` event, in the log order of their first one. (A
        set's first `cycle_started` is always the first of its cycle, so the effective log,
        §5.4, has the same sets in the same order.)"""
        rows = self._conn.execute(
            f"SELECT set_id FROM events WHERE type = ? ORDER BY {LOG_ORDER}",
            (EventType.CYCLE_STARTED,),
        )
        return [uuid.UUID(bytes=raw) for raw in dict.fromkeys(row[0] for row in rows)]

    def has_tagged_presentations(self, set_id: uuid.UUID) -> bool:
        """Whether any `puzzle_shown` of the set carries `data`: only an opening's do (§14.3)."""
        row = self._conn.execute(
            _effective_select(
                "1",
                (f"e.type = '{EventType.PUZZLE_SHOWN.value}'", "e.data IS NOT NULL"),
                limit=1,
            ),
            {"set": set_id.bytes},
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
        key = (set_id, cycle, None if types is None else frozenset(types), puzzle_index)
        kept: tuple[Event, ...] = self._kept(
            self._events_cache,
            key,
            lambda: tuple(self._read_events(set_id, cycle, types, puzzle_index)),
        )
        return list(kept)

    def _kept[K, V](self, cache: _Kept[K, V], key: K, read: Callable[[], V]) -> V:
        """`read()`, kept in `cache` under `key` until the log changes: this store's writes
        (`_log_changed`) or another connection's commits (`data_version`)."""
        if self._conn.in_transaction:  # what it reads may still be rolled back: not kept
            return read()
        version: int = self._conn.execute("PRAGMA data_version").fetchone()[0]
        full = (self._generation, version, key)
        cached = cache.get(full)
        if cached is None:
            cached = cache[full] = read()
            while len(cache) > EVENT_CACHE_SIZE:
                cache.popitem(last=False)
        else:
            cache.move_to_end(full)
        return cached

    def _read_events(
        self,
        set_id: uuid.UUID,
        cycle: int | None,
        types: Collection[EventType] | None,
        puzzle_index: int | None,
    ) -> list[Event]:
        where: list[str] = []
        params: dict[str, object] = {"set": set_id.bytes}
        if cycle is not None:
            where.append("e.cycle = :cycle")
            params["cycle"] = cycle
        if types is not None:
            names = sorted({str(t) for t in types})
            where.append(f"e.type IN ({', '.join(f':t{n}' for n in range(len(names)))})")
            params |= {f"t{n}": name for n, name in enumerate(names)}
        if puzzle_index is not None:
            where.append("e.puzzle_index = :index")
            params["index"] = puzzle_index
        rows = self._conn.execute(
            _effective_select(_PREFIXED_COLUMNS, where, cycle=cycle is not None), params
        ).fetchall()
        return [_row_to_event(row, set_id) for row in rows]

    def first_solves(self, set_id: uuid.UUID, cycle: int) -> dict[int, Instant]:
        """When each puzzle was first solved in `cycle` (in its effective log, §5.4): one
        narrow query, no `Event`s built (it is read on every solve and for every set card)."""
        solves: dict[int, Instant] = {}
        for index, ts_ms, offset in self._conn.execute(
            _effective_select(
                "e.puzzle_index, e.ts_ms, e.utc_offset_s",
                ("e.cycle = :cycle", f"e.type = '{EventType.PUZZLE_SOLVED.value}'"),
                cycle=True,
            ),
            {"set": set_id.bytes, "cycle": cycle},
        ):
            if index not in solves:
                solves[index] = Instant(ts_ms, offset)
        return solves

    def solves_and_mistakes(self, set_id: uuid.UUID) -> list[tuple[int, int, bool]]:
        """`(cycle, puzzle_index, solved)` of every `puzzle_solved` (`True`) and every wrong
        `move_attempted` (`False`, hints included) of the set's effective log (§5.4), every
        cycle, in log order: what its training streak is derived from (§5.5). One narrow query,
        no `Event`s built, kept as `events()` is (it is read after every solve and mistake, again
        for the next puzzle, and for every set card)."""
        kept: _StreakRows = self._kept(
            self._streak_cache, set_id, lambda: self._read_solves_and_mistakes(set_id)
        )
        return list(kept)

    def _read_solves_and_mistakes(self, set_id: uuid.UUID) -> _StreakRows:
        solved = EventType.PUZZLE_SOLVED.value
        rows = self._conn.execute(
            _effective_select(
                "e.cycle, e.puzzle_index, e.type",
                (
                    f"(e.type = '{solved}' OR "
                    f"(e.type = '{EventType.MOVE_ATTEMPTED.value}' AND e.correct = 0))",
                ),
            ),
            {"set": set_id.bytes},
        )
        return tuple((cycle, index, type_ == solved) for cycle, index, type_ in rows)

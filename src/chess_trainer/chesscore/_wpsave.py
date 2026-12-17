"""The events member of a `.wpsave` save file (native DESIGN §14.7, card 13b): framed and read
by a native fast path, its cross-checks and tallies, and its lines written, each in one call
per member or file with the GIL released (invariant 6). Ids cross as `UUID.int`, event types
as their names; a broken rule is an `EventsError` with `savefile.format`'s message.

The fast path takes only plain event lines (no `d`, nothing unusual) and never fails: every
other line is left to the caller, `savefile.format`, whose Python line reader reads it or
words its error, and gives its view back (`EventsTable.add`)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence

from chess_trainer import _chesscore
from chess_trainer.chesscore._guard import _native

EVENT_TYPES: tuple[str, ...] = tuple(_chesscore.EVENT_TYPES)
"""The event types' names, in the order `EventsTable.rows` gives types by."""

type EventView = tuple[int, int, int, int, int, int | None, str, int | None]
"""What the cross-checks read of an event: `ord`, origin, `s`, set, `c`, `i`, type, `sh`."""
type EventFields = tuple[
    int, int, int, str, int, int, int, int, int | None, int | None, int | None, str | None,
    bool | None,
]  # fmt: skip
"""An `EventRecord`'s fields but `data`, in its order, the ids as `UUID.int`."""
type EventRow = tuple[
    object, int, int, object, int, int, object, int, int | None, int | None, int | None,
    str | None, bool | None, None,
]  # fmt: skip
"""An `EventRecord`'s 14 fields, its ids and type as the objects the caller gave."""


class EventsError(ValueError):
    """A rule of SPEC §16.6 that the records break: `kind` is the rule's (`FRAMING`, `LIMIT`,
    `RECORD`), `member` the member's (`EVENTS`, `KNOWN_SETS`, `TOMBSTONES`,
    `ENDGAME_ATTEMPTS`, `PUZZLE_ATTEMPTS`, `MISTAKES`), `line` from 1; the message is the one
    `savefile.format` reports."""

    FRAMING = 0
    LIMIT = 1
    RECORD = 2
    EVENTS = 0
    KNOWN_SETS = 1
    TOMBSTONES = 2
    ENDGAME_ATTEMPTS = 3
    PUZZLE_ATTEMPTS = 4
    MISTAKES = 5

    def __init__(self, kind: int, member: int, line: int, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.member = member
        self.line = line
        self.message = message


def _error(error: _chesscore.EventsError) -> EventsError:
    kind, member, line, message = error.args
    return EventsError(kind, member, line, message)


class EventsTable:
    """The events member of one file, framed (`decode_events`). Read its lines with `pending`,
    giving each line it yields back with `add`; then `check` once, and `rows` if the records
    are needed."""

    __slots__ = ("_table",)

    def __init__(self, table: _chesscore.EventsTable) -> None:
        self._table = table

    def __len__(self) -> int:
        """The member's number of lines."""
        return len(self._table)

    def pending(self) -> Iterator[tuple[int, int, int]]:
        """Runs the fast path over the lines, the GIL released, and yields each line it does
        not take as `(line, start, end)`: its number from 1 and its bytes' range in the member.
        Each must be given back with `add` before the next is yielded."""
        while (line := _native(self._table.next_pending)) is not None:
            yield line

    def add(self, view: EventView) -> None:
        """Gives back the line `pending` yielded last, as its view (ids as `UUID.int`)."""
        _native(self._table.add, view)

    def check(
        self,
        known_sets: Sequence[tuple[int, int]],
        tombstones: Sequence[tuple[int, int, int]],
        attempts: Sequence[tuple[int, int, int]],
        puzzle_attempts: Sequence[tuple[int, int, int]] = (),
        mistakes: Sequence[tuple[int, int, int]] = (),
    ) -> tuple[list[tuple[int, int]], list[tuple[int, int, int]]]:
        """The cross-checks of SPEC §16.5 once every line is read, the GIL released, in the
        order `savefile.format` made them in Python: `known_sets` as `(set, puzzle_count)` in
        the file's order, `tombstones`, `attempts`, `puzzle_attempts` and `mistakes` as
        `(ord, origin, s)`. Returns the manifest's tallies: `max_seq` as `(origin, s)` and the
        sets as `(set, events, solved)`, each in order of first appearance. Raises `EventsError`
        at the first failed check."""
        try:
            return _native(
                self._table.check, known_sets, tombstones, attempts, puzzle_attempts, mistakes
            )
        except _chesscore.EventsError as error:
            raise _error(error) from None

    def ids(self) -> list[int]:
        """The distinct ids the events name, origins and sets, as `UUID.int`."""
        return _native(self._table.ids)

    def rows(
        self, ids: Sequence[object], types: Sequence[object], start: int, stop: int
    ) -> list[EventRow]:
        """The events the fast path read from the `start`-th to before the `stop`-th (to take
        them in parts), each as `EventRecord`'s fields, with the ids and types as the objects
        `ids` (by the index in `ids()`) and `types` (by the index in `EVENT_TYPES`) hold. The
        lines `pending` yielded are not among them."""
        return _native(self._table.rows, ids, types, start, stop)


def decode_events(content: bytes) -> EventsTable:
    """The table of the events member `content`, framed (SPEC §16.6 rule 3) but no line read
    yet. Raises `EventsError` (`FRAMING` or `LIMIT`) for a member that breaks the rule."""
    try:
        return EventsTable(_native(_chesscore.decode_events, content))
    except _chesscore.EventsError as error:
        raise _error(error) from None


def encode_events(
    rows: list[EventFields], data: Sequence[tuple[int, bytes]], first_line: int = 1
) -> bytes:
    """Lines of the events member's content (SPEC §16.4, §16.5): each row's canonical line, with
    the `d` of the rows `data` names by index (ascending) spliced in as the bytes given, which
    are Python's canonical JSON of the value; `first_line` is the first row's line in the member
    (write a long member in parts, so the GIL is never held long). Raises `EventsError`
    (`LIMIT`) at the first line above 1 MiB, and `TypeError`, `ValueError` or `OverflowError`
    for a row no valid record gives."""
    try:
        return _native(_chesscore.encode_events, rows, data, first_line)
    except _chesscore.EventsError as error:
        raise _error(error) from None

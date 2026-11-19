"""The `.wpset` record codec (native DESIGN §11.12): the records of a payload decoded, or the
lines of records encoded, in one native call with the GIL released (invariant 6). Positions
cross as the decoded-set cache's 14 integers, moves as `from | to << 6 | promotion << 12 |
drop << 15`; a failed check is a `SetRecordError` with the message `setfile` reports."""

from __future__ import annotations

from collections.abc import Sequence

from chess_trainer import _chesscore
from chess_trainer.chesscore._guard import _native
from chess_trainer.chesscore._types import Status

type DecodedRecord = tuple[list[int], int, list[int], int | None, int]
"""A decoded record: the position as 14 integers, the setup move, the solution moves, the
rating or `None`, and the index of its theme mask."""

_INVALID_POSITION = 1
_ILLEGAL_MOVE = 2


class SetRecordError(ValueError):
    """A record that fails a check of SPEC §3.4 to §3.6, or bytes after the last record. The
    message is the one the set codec reports, without the record's `puzzle i: ` prefix."""

    def __init__(self, message: str, puzzle: int | None, ply: int | None, fen: str) -> None:
        super().__init__(message)
        self.puzzle = puzzle
        """The record's index; `None` between records (a length prefix, trailing bytes)."""
        self.ply = ply
        """For an illegal move (encoding): 0 the setup move, `i` the solution's `i`-th."""
        self.fen = fen
        """For an illegal move: the position it is not legal in, as `Board.fen()`."""


def _error(error: _chesscore.RecordError) -> SetRecordError:
    puzzle, kind, text, fen, number = error.args
    if kind == _INVALID_POSITION:
        return SetRecordError(f"invalid position: {fen} ({Status(number)!r})", puzzle, None, "")
    if kind == _ILLEGAL_MOVE:
        return SetRecordError(f"illegal move {text} in {fen}", puzzle, number, fen)
    return SetRecordError(text, puzzle, None, "")


def decode_set_records(
    payload: bytes, start: int, count: int, minor: int, theme_count: int
) -> tuple[list[DecodedRecord], list[bytes]]:
    """Decodes the `count` records that start at offset `start` of `payload` and checks that
    nothing follows them. `minor` is the payload's minor version, `theme_count` the number of
    names in its `themes` key. Returns the records and the distinct theme masks (little-endian
    bytes; index 0, empty, is no themes). Raises `SetRecordError` at the first failed check."""
    try:
        return _native(_chesscore.decode_set_records, payload, start, count, minor, theme_count)
    except _chesscore.RecordError as error:
        raise _error(error) from None


def encode_set_lines(lines: Sequence[tuple[Sequence[int], int, Sequence[int]]]) -> list[bytes]:
    """The line of each record (position, setup move, ply count, solution: SPEC §3.4) from
    `(position as 14 integers, setup move, solution moves)`, checked in order: the ply count,
    the position (valid standard chess), each move legal where it is played. Raises
    `SetRecordError` at the first failed check."""
    try:
        return _native(_chesscore.encode_set_lines, lines)
    except _chesscore.RecordError as error:
        raise _error(error) from None

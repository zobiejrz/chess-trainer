"""Syzygy tablebase probing (native DESIGN §8.8): python-chess's `chess.syzygy` as far as the app
uses it, with its names and values. `Tablebase` (`add_directory`, `probe_wdl`, `probe_dtz`,
`close`), the table-name functions `calc_key`, `all_dependencies` and `is_tablename`, and
`MissingTableError`, a `KeyError`. `probe_root`, which python-chess does not have, gives a
position's DTZ and every legal move's in one native call (the tablebase service's
`classify_moves`).

The probes run in the vendored Fathom (MIT) under one process-wide lock in the native module,
with the GIL released; the values are python-chess's raw WDL and DTZ for the side to move,
blind to the halfmove clock (how they come from Fathom: `rust/core/src/syzygy.rs`). Fathom
never sees a position with castling rights, more than 7 pieces or an invalid board: those raise
before it is called, the first two `KeyError` as in python-chess, an invalid board
`MissingTableError`.

Fathom does not check what it reads from a table, so a damaged file could crash the process.
This module trusts the directory it is given; the app's tablebase service checks every table
against the manifest before it probes (SPEC §12.13).
"""

from __future__ import annotations

import enum
import os
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from types import TracebackType

from chess_trainer import _chesscore
from chess_trainer.chesscore._board import Board
from chess_trainer.chesscore._guard import _native
from chess_trainer.chesscore._types import Move

_SUFFIXES = (".rtbw", ".rtbz")
_MISSING_TABLE = 0
"""`_chesscore.TableError` kind for `MissingTableError` (1: a plain `KeyError`)."""


class MissingTableError(KeyError):
    """A table the probe needs is missing or does not load, or the position is not valid."""


def calc_key(board: Board) -> str:
    """The material key of `board`: White's pieces, `v`, Black's, each `KQRBNP` (`KRPvKR`)."""
    return _native(_chesscore.syzygy_key, board._board)


def all_dependencies(targets: Iterable[str]) -> Iterator[str]:
    """The tables a probe of these materials may read, normalised: their own and those
    reachable by captures and promotions, KvK left out. `ValueError` for a malformed key or one
    of more than 7 pieces (python-chess computes that closure, which grows combinatorially;
    no such table exists)."""
    return iter(_native(_chesscore.syzygy_dependencies, list(targets)))


def is_tablename(
    name: str, *, one_king: bool = True, piece_count: int | None = 7, normalized: bool = True
) -> bool:
    """Whether `name` (without suffix) names a table: two non-empty sides of `KQRBNP`; with
    `one_king` each starting with a king, and not KvK; at most `piece_count` pieces; if
    `normalized`, each side in `KQRBNP` order and the stronger side first (more pieces, then
    stronger pieces)."""
    return _native(_chesscore.syzygy_is_tablename, name, one_king, piece_count, normalized)


class MoveEnd(enum.IntEnum):
    """How the position after a move ends the game, if it does."""

    NONE = 0
    CHECKMATE = 1
    STALEMATE = 2
    INSUFFICIENT_MATERIAL = 3


@dataclass(frozen=True, slots=True)
class RootMove:
    """A legal move of a root probe.

    `dtz` is counted from the root for the mover: 1 for a mate; for a zeroing move (capture or
    pawn move) -1, -101, 0, 101 or 1 when the position it leads to is a win, cursed win, draw,
    blessed loss or loss for the opponent; for any other move the DTZ of the position it leads
    to, negated and one ply further from 0."""

    move: Move
    dtz: int
    zeroing: bool
    end: MoveEnd


@dataclass(frozen=True, slots=True)
class RootProbe:
    """A position's raw DTZ, and its legal moves in `legal_moves` order."""

    dtz: int
    moves: tuple[RootMove, ...]


def _probe[R](function: Callable[[_chesscore.Board], R], board: Board) -> R:
    try:
        return _native(function, board._board)
    except _chesscore.TableError as error:
        kind, message = error.args
        raise (MissingTableError if kind == _MISSING_TABLE else KeyError)(message) from None


class Tablebase:
    """The Syzygy tables of one directory, probed through Fathom. Safe to share between
    threads. Files are opened when a probe first needs them."""

    def __init__(self) -> None:
        self._directory: str | None = None
        self._tables = _native(_chesscore.Tablebase)

    def add_directory(self, directory: str | os.PathLike[str]) -> int:
        """Probe the tables in `directory` (one directory per `Tablebase`). Returns the number
        of table files found (`.rtbw` and `.rtbz` with table names)."""
        path = os.path.abspath(directory)
        if self._directory is not None and self._directory != path:
            raise ValueError(f"a Tablebase reads one directory, not {path!r} too")
        found = sum(
            1
            for name in os.listdir(path)
            if name.endswith(_SUFFIXES) and is_tablename(name[: -len(_SUFFIXES[0])])
        )
        _native(self._tables.close)
        self._tables = _native(_chesscore.Tablebase, path)
        self._directory = path
        return found

    def probe_wdl(self, board: Board) -> int:
        """Raw WDL for the side to move: -2 loss, -1 blessed loss, 0 draw, 1 cursed win, 2 win."""
        return _probe(self._tables.probe_wdl, board)

    def probe_dtz(self, board: Board) -> int:
        """Raw DTZ for the side to move: positive winning, negative losing, 0 drawn; over 100
        (below -100) for a cursed win (blessed loss); -1 when checkmated; possibly one ply short
        of the true distance to the next capture or pawn move."""
        return _probe(self._tables.probe_dtz, board)

    def probe_root(self, board: Board) -> RootProbe:
        """`probe_dtz` and every legal move's `RootMove`, in one probe."""
        dtz, moves = _probe(self._tables.probe_root, board)
        return RootProbe(
            dtz,
            tuple(
                RootMove(Move.from_packed(packed), move_dtz, zeroing, MoveEnd(end))
                for packed, move_dtz, zeroing, end in moves
            ),
        )

    def close(self) -> None:
        _native(self._tables.close)

    def __enter__(self) -> Tablebase:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


def open_tablebase(directory: str | os.PathLike[str]) -> Tablebase:
    """A `Tablebase` on the tables in `directory`."""
    tablebase = Tablebase()
    tablebase.add_directory(directory)
    return tablebase

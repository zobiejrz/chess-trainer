"""Offline Syzygy WDL+DTZ probing with the 50-move rule applied. See SPEC.md §12.3-§12.4.

Results are always from the point of view of the side to move. Positions the tables cannot
judge (castling rights, a needed table missing or not matching the manifest, an invalid board)
come back as `Unsupported`; callers never see `MissingTableError`.

The probes run in Fathom (vendored C) through the chess core's facade, `chesscore.syzygy`.
Fathom does not check what it reads, so a damaged table file could crash the process: before
anything is probed, every table the probe may read (the position's own and every table its
captures and promotions lead to) is checked against the tablebase manifest, size and SHA-256
(SPEC §12.13), once per run for each file. A table that fails is `MISSING_TABLES`, and Fathom
never opens it.

Thread safety: Fathom is reached under one process-wide lock in the native module (the GIL is
released while waiting and probing), and every public method reads a private copy of the
caller's board. The record of checked tables, behind a lock, is the service's only mutable
state, so one instance may be shared between threads.
"""

from __future__ import annotations

import enum
import functools
import hashlib
import os
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

from chess_trainer import chesscore
from chess_trainer.chesscore import syzygy
from chess_trainer.tablebase.manifest import TableFile, load_bundled_manifest

_WDL_SUFFIX = ".rtbw"
_DTZ_SUFFIX = ".rtbz"
_FIFTY_MOVE_PLIES = 100
_MAX_PIECES = 7
"""The most pieces a Syzygy table holds."""
_CHUNK = 1 << 20


class Result(enum.IntEnum):
    """The game-theoretic result for the side to move, under the 50-move rule."""

    LOSS = -1
    DRAW = 0
    WIN = 1

    @property
    def opposite(self) -> Result:
        return Result(-self.value)


class UnsupportedReason(enum.Enum):
    INVALID_POSITION = "invalid position"
    CASTLING_RIGHTS = "castling rights"
    MISSING_TABLES = "missing tables"


@dataclass(frozen=True, slots=True)
class Unsupported:
    """A position the service cannot judge; `detail` names e.g. the missing tables."""

    reason: UnsupportedReason
    detail: str = ""


@dataclass(frozen=True, slots=True)
class MoveEval:
    """One legal move judged for the player making it.

    `dtz` is the signed DTZ the position would have if this move were the best one: positive
    towards a win, negative towards a loss, 0 for a draw. A zeroing move (capture or pawn
    move) counts 1 ply; any other move 1 + the DTZ of the position it leads to. The sign
    follows the tablebase, so a cursed win keeps a positive `dtz` above 100 while `result`
    is `DRAW`. Smaller `dtz` is always preferable: a faster win, or a longer resistance.
    """

    move: chesscore.Move
    result: Result
    dtz: int


@functools.cache
def _required_tables(key: str) -> frozenset[str]:
    """Every table a probe of a position with material `key` may read."""
    return frozenset(syzygy.all_dependencies([key]))


@functools.cache
def _bundled_manifest() -> tuple[TableFile, ...]:
    return load_bundled_manifest()


_digests: dict[tuple[str, int, int], str] = {}
"""SHA-256 of the table files hashed in this run, by path, size and modification time (a file
that changes is hashed again)."""
_digests_lock = threading.Lock()


def _digest(path: Path, size: int, mtime_ns: int) -> str | None:
    """The SHA-256 of the file (hashed once per run), `None` if it cannot be read."""
    key = (str(path), size, mtime_ns)
    with _digests_lock:
        known = _digests.get(key)
    if known is not None:
        return known
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(_CHUNK):
                digest.update(chunk)
    except OSError:
        return None
    with _digests_lock:
        _digests[key] = digest.hexdigest()
    return digest.hexdigest()


def _judge(dtz: int, halfmove_clock: int) -> Result:
    """The result of a raw DTZ value for the side to move at this halfmove clock (§12.5)."""
    if 0 < dtz <= _FIFTY_MOVE_PLIES and halfmove_clock + dtz <= _FIFTY_MOVE_PLIES:
        return Result.WIN
    if 0 > dtz >= -_FIFTY_MOVE_PLIES and halfmove_clock - dtz <= _FIFTY_MOVE_PLIES:
        return Result.LOSS
    return Result.DRAW


def _child_dtz(move: syzygy.RootMove) -> int:
    """The raw DTZ of the position `move` leads to, from the root probe's count (`move.dtz`:
    counted from the root, for the mover). After a non-zeroing move that is exactly the
    child's DTZ, one ply nearer 0 and negated. After a zeroing move the root probe gives only
    the child's WDL (as -1, -101, 0, 101 or 1), so this is a DTZ with the same sign and on the
    same side of 100, which is all that judging it at clock 0 reads."""
    if move.zeroing:
        return -move.dtz
    if move.dtz > 0:
        return 1 - move.dtz
    if move.dtz < 0:
        return -1 - move.dtz
    return 0


def _has_legal_move(board: chesscore.Board) -> bool:
    return any(True for _ in board.generate_legal_moves())


def _work(board: chesscore.Board) -> chesscore.Board:
    """A private copy of `board`'s position, without its move stack (no probe reads the
    history), so that no other thread can change it while a method reads it."""
    return board.copy(stack=False)


class TablebaseService:
    """Probes the Syzygy tables in one directory. Safe to share between threads."""

    def __init__(self, directory: Path, files: Sequence[TableFile] | None = None) -> None:
        """Index the tables in `directory`; the files are opened lazily on first probe, after
        each is checked against `files` (the bundled manifest unless given)."""
        directory = directory.absolute()
        names = os.listdir(directory)
        wdl = {n[: -len(_WDL_SUFFIX)] for n in names if n.endswith(_WDL_SUFFIX)}
        dtz = {n[: -len(_DTZ_SUFFIX)] for n in names if n.endswith(_DTZ_SUFFIX)}
        self._available = frozenset(
            name for name in wdl & dtz if syzygy.is_tablename(name, piece_count=None)
        )
        self._directory = directory
        self._manifest = {f.name: f for f in (_bundled_manifest() if files is None else files)}
        self._lock = threading.Lock()
        self._good_tables: dict[str, bool] = {}
        self._checked_keys: dict[str, Unsupported | None] = {}
        self._tablebase = syzygy.Tablebase()
        self._tablebase.add_directory(directory)

    def close(self) -> None:
        self._tablebase.close()

    def __enter__(self) -> TablebaseService:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    @property
    def tables(self) -> frozenset[str]:
        """Names of the tables with both a WDL and a DTZ file, e.g. `KRPvKR`."""
        return self._available

    # --- support --------------------------------------------------------------------------

    def unsupported(self, board: chesscore.Board) -> Unsupported | None:
        """Why `board` cannot be judged, or None if it can (§12.3)."""
        return self._unsupported(_work(board))

    def _unsupported(self, board: chesscore.Board) -> Unsupported | None:
        if not board.is_valid():
            return Unsupported(UnsupportedReason.INVALID_POSITION)
        if board.castling_rights:
            return Unsupported(UnsupportedReason.CASTLING_RIGHTS)
        if board.is_insufficient_material():
            return None  # a draw whatever the tables hold
        key = syzygy.calc_key(board)
        if len(key) - 1 > _MAX_PIECES:  # no such table, and its closure would take ages
            return Unsupported(UnsupportedReason.MISSING_TABLES, key)
        missing = _required_tables(key) - self._available
        if missing:
            return Unsupported(UnsupportedReason.MISSING_TABLES, ", ".join(sorted(missing)))
        return None

    def supports(self, board: chesscore.Board) -> bool:
        """No castling rights and every table the position needs (captures, promotions)."""
        return self.unsupported(board) is None

    # --- single positions -----------------------------------------------------------------

    def probe_wdl(self, board: chesscore.Board) -> int | Unsupported:
        """Raw Syzygy WDL for the side to move: -2 loss, -1 blessed loss, 0, 1 cursed, 2 win.

        Like the tables themselves it ignores the halfmove clock.
        """
        work = _work(board)
        if (problem := self._unsupported(work)) is not None:
            return problem
        if not _has_legal_move(work):
            return -2 if work.is_check() else 0
        if work.is_insufficient_material():
            return 0
        return self._probe(work, self._tablebase.probe_wdl)

    def probe_dtz(self, board: chesscore.Board) -> int | Unsupported:
        """Raw Syzygy DTZ for the side to move (0 when drawn or over), signed like the tables:
        positive winning, above 100 for a cursed win, negative losing."""
        work = _work(board)
        if (problem := self._unsupported(work)) is not None:
            return problem
        if not _has_legal_move(work) or work.is_insufficient_material():
            return 0
        return self._probe(work, self._tablebase.probe_dtz)

    def result(self, board: chesscore.Board) -> Result | Unsupported:
        """The result for the side to move under the 50-move rule (§12.5).

        A cursed win or blessed loss is a draw, and so is a win or loss whose DTZ plus the
        halfmove clock exceeds 100 plies.
        """
        work = _work(board)
        if (problem := self._unsupported(work)) is not None:
            return problem
        if not _has_legal_move(work):
            return Result.LOSS if work.is_check() else Result.DRAW
        if work.is_insufficient_material():
            return Result.DRAW
        dtz = self._probe(work, self._tablebase.probe_dtz)
        if isinstance(dtz, Unsupported):
            return dtz
        return _judge(dtz, work.halfmove_clock)

    # --- moves ----------------------------------------------------------------------------

    def classify_moves(self, board: chesscore.Board) -> list[MoveEval] | Unsupported:
        """Every legal move with its result for the mover, in `board.legal_moves` order."""
        work = _work(board)
        if (problem := self._unsupported(work)) is not None:
            return problem
        if work.is_insufficient_material():
            # every move leads to a dead position or a stalemate (no mate is possible)
            return [MoveEval(move, Result.DRAW, 0) for move in work.legal_moves]
        if not _has_legal_move(work):
            return []
        probe = self._probe(work, self._tablebase.probe_root)
        if isinstance(probe, Unsupported):
            return probe
        return [self._judge_move(move, work.halfmove_clock) for move in probe.moves]

    def result_preserving_moves(self, board: chesscore.Board) -> list[chesscore.Move] | Unsupported:
        """The moves that keep the mover's result: those achieving the best result (§12.5).

        This equals `result(board)` except where DTZ rounding puts a win exactly on the
        50-move boundary; then the best available result is the honest answer.
        """
        evaluations = self.classify_moves(board)
        if isinstance(evaluations, Unsupported):
            return evaluations
        best = max((e.result for e in evaluations), default=Result.DRAW)
        return [e.move for e in evaluations if e.result is best]

    # --- internals ------------------------------------------------------------------------

    def _probe[T](
        self, board: chesscore.Board, probe: Callable[[chesscore.Board], T]
    ) -> T | Unsupported:
        """Run a probe once every table it may read matches the manifest. A table that does
        not, or that vanished since `unsupported()`, is reported, not raised; so is a panic in
        the prober."""
        if (problem := self._check_tables(syzygy.calc_key(board))) is not None:
            return problem
        try:
            return probe(board)
        except KeyError as exc:  # includes syzygy.MissingTableError
            return Unsupported(UnsupportedReason.MISSING_TABLES, str(exc))
        except chesscore.NativePanicError as exc:
            return Unsupported(UnsupportedReason.MISSING_TABLES, f"NativePanicError: {exc}")

    def _check_tables(self, key: str) -> Unsupported | None:
        """`MISSING_TABLES` naming the tables a probe of material `key` may read whose files do
        not match the manifest (hashed the first time they are needed), or None."""
        with self._lock:
            if key in self._checked_keys:
                return self._checked_keys[key]
            bad = sorted(table for table in _required_tables(key) if not self._table_ok(table))
            problem = Unsupported(UnsupportedReason.MISSING_TABLES, ", ".join(bad)) if bad else None
            self._checked_keys[key] = problem
            return problem

    def _table_ok(self, table: str) -> bool:
        """Both files of `table` are in the manifest with this size and SHA-256."""
        ok = self._good_tables.get(table)
        if ok is None:
            ok = all(self._file_ok(table + suffix) for suffix in (_WDL_SUFFIX, _DTZ_SUFFIX))
            self._good_tables[table] = ok
        return ok

    def _file_ok(self, name: str) -> bool:
        entry = self._manifest.get(name)
        if entry is None:
            return False
        path = self._directory / name
        try:
            stat = path.stat()
        except OSError:
            return False
        if stat.st_size != entry.size:
            return False
        return _digest(path, stat.st_size, stat.st_mtime_ns) == entry.sha256

    @staticmethod
    def _judge_move(move: syzygy.RootMove, halfmove_clock: int) -> MoveEval:
        """Judge `move` from its root probe: on the position it leads to, with the clock after
        it (0 after a zeroing move)."""
        if move.end is syzygy.MoveEnd.CHECKMATE:
            return MoveEval(move.move, Result.WIN, 1)
        if move.end is not syzygy.MoveEnd.NONE:  # stalemate, insufficient material
            return MoveEval(move.move, Result.DRAW, 0)
        clock = 0 if move.zeroing else halfmove_clock + 1
        dtz = _child_dtz(move)
        result = _judge(dtz, clock).opposite
        if dtz == 0:
            return MoveEval(move.move, result, 0)
        if clock == 0:  # a zeroing move: the new phase starts right here
            size = 1 if abs(dtz) <= _FIFTY_MOVE_PLIES else _FIFTY_MOVE_PLIES + 1
        else:
            size = abs(dtz) + 1
        return MoveEval(move.move, result, -size if dtz > 0 else size)

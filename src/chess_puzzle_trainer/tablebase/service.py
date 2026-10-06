"""Offline Syzygy WDL+DTZ probing with the 50-move rule applied. See SPEC.md §12.3-§12.4.

Results are always from the point of view of the side to move. Positions the tables cannot
judge (castling rights, a needed table missing, an invalid board) come back as `Unsupported`;
callers never see python-chess's `MissingTableError`.

Thread safety: python-chess probes are thread-safe on distinct board objects, but `probe_dtz`
pushes and pops moves on its argument, so every public method works on a private copy of the
caller's board. The service holds no other mutable state.
"""

from __future__ import annotations

import enum
import functools
import os
import random
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

import chess
import chess.syzygy

_WDL_SUFFIX = ".rtbw"
_DTZ_SUFFIX = ".rtbz"
_FIFTY_MOVE_PLIES = 100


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

    move: chess.Move
    result: Result
    dtz: int


@functools.cache
def _required_tables(key: str) -> frozenset[str]:
    """Every table python-chess may read to probe a position with material `key`."""
    return frozenset(chess.syzygy.all_dependencies([key]))


def _judge(dtz: int, halfmove_clock: int) -> Result:
    """The result of a raw DTZ value for the side to move at this halfmove clock (§12.5)."""
    if 0 < dtz <= _FIFTY_MOVE_PLIES and halfmove_clock + dtz <= _FIFTY_MOVE_PLIES:
        return Result.WIN
    if 0 > dtz >= -_FIFTY_MOVE_PLIES and halfmove_clock - dtz <= _FIFTY_MOVE_PLIES:
        return Result.LOSS
    return Result.DRAW


def _has_legal_move(board: chess.Board) -> bool:
    return any(True for _ in board.generate_legal_moves())


def _fastest_or_longest(evaluations: list[MoveEval]) -> list[MoveEval]:
    """Of equal-result moves, those with the smallest signed DTZ (§12.7).

    That is the fastest win or the longest resistance; a draw has nothing to rank.
    """
    if evaluations[0].result is Result.DRAW:
        return evaluations
    smallest = min(e.dtz for e in evaluations)
    return [e for e in evaluations if e.dtz == smallest]


class TablebaseService:
    """Probes the Syzygy tables in one directory. Safe to share between threads."""

    def __init__(self, directory: Path) -> None:
        """Index the tables in `directory`; the files are opened lazily on first probe."""
        names = os.listdir(directory)
        wdl = {n[: -len(_WDL_SUFFIX)] for n in names if n.endswith(_WDL_SUFFIX)}
        dtz = {n[: -len(_DTZ_SUFFIX)] for n in names if n.endswith(_DTZ_SUFFIX)}
        self._available = frozenset(
            name for name in wdl & dtz if chess.syzygy.is_tablename(name, piece_count=None)
        )
        self._tablebase = chess.syzygy.Tablebase()
        self._tablebase.add_directory(str(directory))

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

    def unsupported(self, board: chess.Board) -> Unsupported | None:
        """Why `board` cannot be judged, or None if it can (§12.3)."""
        if not board.is_valid():
            return Unsupported(UnsupportedReason.INVALID_POSITION)
        if board.castling_rights:
            return Unsupported(UnsupportedReason.CASTLING_RIGHTS)
        if board.is_insufficient_material():
            return None  # a draw whatever the tables hold
        missing = _required_tables(chess.syzygy.calc_key(board)) - self._available
        if missing:
            return Unsupported(UnsupportedReason.MISSING_TABLES, ", ".join(sorted(missing)))
        return None

    def supports(self, board: chess.Board) -> bool:
        """No castling rights and every table the position needs (captures, promotions)."""
        return self.unsupported(board) is None

    # --- single positions -----------------------------------------------------------------

    def probe_wdl(self, board: chess.Board) -> int | Unsupported:
        """Raw Syzygy WDL for the side to move: -2 loss, -1 blessed loss, 0, 1 cursed, 2 win.

        Like the tables themselves it ignores the halfmove clock.
        """
        if (problem := self.unsupported(board)) is not None:
            return problem
        work = board.copy(stack=False)
        if not _has_legal_move(work):
            return -2 if work.is_check() else 0
        if work.is_insufficient_material():
            return 0
        return self._guard(lambda: self._tablebase.probe_wdl(work))

    def probe_dtz(self, board: chess.Board) -> int | Unsupported:
        """Raw Syzygy DTZ for the side to move, signed like python-chess (0 when drawn or over)."""
        if (problem := self.unsupported(board)) is not None:
            return problem
        work = board.copy(stack=False)
        if not _has_legal_move(work) or work.is_insufficient_material():
            return 0
        return self._guard(lambda: self._tablebase.probe_dtz(work))

    def result(self, board: chess.Board) -> Result | Unsupported:
        """The result for the side to move under the 50-move rule (§12.5).

        A cursed win or blessed loss is a draw, and so is a win or loss whose DTZ plus the
        halfmove clock exceeds 100 plies.
        """
        if (problem := self.unsupported(board)) is not None:
            return problem
        work = board.copy(stack=False)
        if not _has_legal_move(work):
            return Result.LOSS if work.is_check() else Result.DRAW
        if work.is_insufficient_material():
            return Result.DRAW
        dtz = self._guard(lambda: self._tablebase.probe_dtz(work))
        if isinstance(dtz, Unsupported):
            return dtz
        return _judge(dtz, work.halfmove_clock)

    # --- moves ----------------------------------------------------------------------------

    def classify_moves(self, board: chess.Board) -> list[MoveEval] | Unsupported:
        """Every legal move with its result for the mover, in `board.legal_moves` order."""
        if (problem := self.unsupported(board)) is not None:
            return problem
        return self._guard(lambda: self._classify(board.copy(stack=False)))

    def result_preserving_moves(self, board: chess.Board) -> list[chess.Move] | Unsupported:
        """The moves that keep the mover's result: those achieving the best result (§12.5).

        This equals `result(board)` except where DTZ rounding puts a win exactly on the
        50-move boundary; then the best available result is the honest answer.
        """
        evaluations = self.classify_moves(board)
        if isinstance(evaluations, Unsupported):
            return evaluations
        best = max((e.result for e in evaluations), default=Result.DRAW)
        return [e.move for e in evaluations if e.result is best]

    def best_defense(self, board: chess.Board, rng: random.Random) -> MoveEval | Unsupported | None:
        """The longest resistance: best result, then smallest signed DTZ, random tie-break.

        With a losing side to move that is the move holding out longest. None: no legal move.
        """
        evaluations = self.classify_moves(board)
        if isinstance(evaluations, Unsupported):
            return evaluations
        if not evaluations:
            return None
        best = max(e.result for e in evaluations)
        candidates = [e for e in evaluations if e.result is best]
        return rng.choice(_fastest_or_longest(candidates))

    def trickiest_try(
        self, board: chess.Board, rng: random.Random
    ) -> MoveEval | Unsupported | None:
        """The result-preserving move leaving the opponent the most worsening replies (§12.7).

        A reply worsens the opponent's result when it is worse than the best reply they have.
        Ties go to the smaller signed DTZ, then to `rng`. None: no legal move.
        """
        evaluations = self.classify_moves(board)
        if isinstance(evaluations, Unsupported):
            return evaluations
        if not evaluations:
            return None
        best = max(e.result for e in evaluations)
        preserving = [e for e in evaluations if e.result is best]
        scored: list[tuple[int, MoveEval]] = []
        for evaluation in preserving:
            after = board.copy(stack=False)
            after.push(evaluation.move)
            replies = self.classify_moves(after)
            if isinstance(replies, Unsupported):
                return replies
            top = max((r.result for r in replies), default=Result.DRAW)
            scored.append((sum(1 for r in replies if r.result < top), evaluation))
        most = max(score for score, _ in scored)
        tied = [e for score, e in scored if score == most]
        return rng.choice(_fastest_or_longest(tied))

    # --- internals ------------------------------------------------------------------------

    @staticmethod
    def _guard[T](probe: Callable[[], T]) -> T | Unsupported:
        """Run a probe; a table that vanished since `unsupported()` is reported, not raised."""
        try:
            return probe()
        except KeyError as exc:  # includes chess.syzygy.MissingTableError
            return Unsupported(UnsupportedReason.MISSING_TABLES, str(exc))

    def _classify(self, work: chess.Board) -> list[MoveEval]:
        evaluations: list[MoveEval] = []
        for move in list(work.legal_moves):
            work.push(move)
            try:
                evaluations.append(self._judge_move(work, move))
            finally:
                work.pop()
        return evaluations

    def _judge_move(self, child: chess.Board, move: chess.Move) -> MoveEval:
        """Judge `move` from the position `child` it led to (the opponent to move)."""
        if not _has_legal_move(child):
            mate = child.is_check()
            return MoveEval(move, Result.WIN if mate else Result.DRAW, 1 if mate else 0)
        if child.is_insufficient_material():
            return MoveEval(move, Result.DRAW, 0)
        dtz = self._tablebase.probe_dtz(child)
        result = _judge(dtz, child.halfmove_clock).opposite
        if dtz == 0:
            return MoveEval(move, result, 0)
        if child.halfmove_clock == 0:  # a zeroing move: the new phase starts right here
            size = 1 if abs(dtz) <= _FIFTY_MOVE_PLIES else _FIFTY_MOVE_PLIES + 1
        else:
            size = abs(dtz) + 1
        return MoveEval(move, result, -size if dtz > 0 else size)

"""Judging a rated-endgame attempt: checks, mistakes, the opponent's veto, game ends. See SPEC.md
§12.8-§12.10; DESIGN §6, §8, §9 of docs/endgames/DESIGN.md.

Pure rules over `Check` values (a judged position from the user's view), plus `PositionJudge`,
which makes checks: exactly with the tablebase service for ≤ 5 pieces when the tables are
available, else with the Stockfish judge. Game-ending positions are never sent to an engine:
`game_end` decides them (the app applies threefold repetition and the 50-move rule itself,
because Maia does not see them).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from chess_trainer import chesscore
from chess_trainer.endgames.pool import Target
from chess_trainer.engines import EngineProblem, Evaluation, Judge, ProblemKind
from chess_trainer.tablebase.service import MoveEval, Result, TablebaseService, Unsupported

MATE_SCORE = 100_000
"""A mate in n plies scores ±(MATE_SCORE - n); a tablebase win or loss ±MATE_SCORE."""
TB_PIECES = 5
"""The tables are Syzygy 3-4-5: larger positions go to Stockfish without asking the service."""

WIN_LINE = 100
"""A win target's line: half the +200 label, for hysteresis (DESIGN §8)."""
DRAW_LINE = -300
"""A draw target's line: only a move into a clear loss fails a defender (DESIGN §8)."""
DRIFT_MARGIN = 100
"""Below the line already, a further fall of more than this is a mistake (DESIGN §8)."""

WINNING_SCORE = 200
"""The opponent is winning at a user score ≤ -this, losing at ≥ +this (DESIGN §6)."""
VETO_HOLDING = 150
"""A holding opponent's move is vetoed when the user's score after it is ≥ this."""
VETO_WINNING = -100
"""A winning opponent's move is vetoed when the user's score after it is > this."""

FIFTY_MOVE_PLIES = 100
REPETITIONS = 3


@dataclass(frozen=True, slots=True)
class Check:
    """A judged position, from the user's view.

    `score` is centipawns, ±(MATE_SCORE - plies) for a mate, ±MATE_SCORE / 0 for a tablebase
    (or game-over) win / loss / draw. `best` is the judge's best move for the side to move."""

    score: int
    tb: Result | None = None
    """The exact result for the user: from the tablebase service, or a game that is over."""
    mate: int | None = None
    """Plies to mate from Stockfish: positive when the user mates, negative when mated."""
    best: chesscore.Move | None = None

    @property
    def shows_win(self) -> bool:
        """A mate for the user or a tablebase win: an attack's mate completion (§12.10)."""
        return self.tb is Result.WIN or (self.mate is not None and self.mate > 0)


# --- game ends (§12.9) -------------------------------------------------------------------------


class Ending(enum.StrEnum):
    CHECKMATE = "checkmate"
    STALEMATE = "stalemate"
    INSUFFICIENT_MATERIAL = "insufficient_material"
    REPETITION = "repetition"
    FIFTY_MOVES = "fifty_moves"


@dataclass(frozen=True, slots=True)
class GameEnd:
    """How the attempt's game ended, and its result for the user."""

    ending: Ending
    result: Result


def game_end(board: chesscore.Board, user: chesscore.Color) -> GameEnd | None:
    """The end of the game at `board`, or None. Repetition needs `board`'s move stack."""
    if board.is_checkmate():
        return GameEnd(Ending.CHECKMATE, Result.LOSS if board.turn == user else Result.WIN)
    if board.is_stalemate():
        return GameEnd(Ending.STALEMATE, Result.DRAW)
    if board.is_insufficient_material():
        return GameEnd(Ending.INSUFFICIENT_MATERIAL, Result.DRAW)
    if board.is_repetition(REPETITIONS):
        return GameEnd(Ending.REPETITION, Result.DRAW)
    if board.halfmove_clock >= FIFTY_MOVE_PLIES:
        return GameEnd(Ending.FIFTY_MOVES, Result.DRAW)
    return None


def reaches_target(target: Target, result: Result) -> bool:
    """Whether a game result achieves `target`: a win for a win target, at least a draw for a
    draw target."""
    return result is Result.WIN if target is Target.WIN else result is not Result.LOSS


def terminal_check(end: GameEnd) -> Check:
    """The check of a position whose game is over: exact."""
    return Check(int(end.result) * MATE_SCORE, tb=end.result)


# --- mistakes and the veto (§12.8, §12.9) -------------------------------------------------------


def line_of(target: Target) -> int:
    return WIN_LINE if target is Target.WIN else DRAW_LINE


def is_mistake(target: Target, before: Check, after: Check) -> bool:
    """Whether the user's move from `before` to `after` is a mistake (§12.9).

    With tablebase verdicts on both sides, exactly: a win target's mistake loses the win, a draw
    target's loses. Otherwise by score: `after` below the line while `before` was not, or (the
    previous estimate having been optimistic) more than `DRIFT_MARGIN` below `before`."""
    if before.tb is not None and after.tb is not None:
        if target is Target.WIN:
            return before.tb is Result.WIN and after.tb is not Result.WIN
        return before.tb is not Result.LOSS and after.tb is Result.LOSS
    line = line_of(target)
    if after.score >= line:
        return False
    return before.score >= line or after.score < before.score - DRIFT_MARGIN


class Standing(enum.Enum):
    """The opponent's standing at the start of its turn (DESIGN §6)."""

    WINNING = "winning"
    HOLDING = "holding"
    LOSING = "losing"


def standing(before: Check) -> Standing:
    """From the check of the position the opponent moves in (user's view). Mates and tablebase
    results score beyond ±`WINNING_SCORE`, so the score decides alone."""
    if before.score <= -WINNING_SCORE:
        return Standing.WINNING
    if before.score >= WINNING_SCORE:
        return Standing.LOSING
    return Standing.HOLDING


def vetoed(opponent: Standing, after: Check) -> bool:
    """Whether the opponent's move to `after` gives its standing away (§12.8). A tablebase draw
    scores 0, so it is vetoed for a winning opponent and allowed for a holding one."""
    if opponent is Standing.HOLDING:
        return after.score >= VETO_HOLDING
    if opponent is Standing.WINNING:
        return after.score > VETO_WINNING
    return False


def chance_reached(chance: int, threshold: int) -> bool:
    """Whether a chance in permille reaches a threshold in percent."""
    return chance >= threshold * 10


# --- making checks ------------------------------------------------------------------------------


def mate_plies(mate: int) -> int:
    """Stockfish's mate in moves (side to move's view) as signed plies: mate in n is 2n - 1
    plies, mated in n is -2n (mated now, 0)."""
    return 2 * mate - 1 if mate > 0 else 2 * mate


def from_evaluation(evaluation: Evaluation, user_to_move: bool) -> Check | EngineProblem:
    """A Stockfish evaluation (side to move's view) as a check from the user's view."""
    sign = 1 if user_to_move else -1
    if evaluation.mate is not None:
        plies = mate_plies(evaluation.mate)
        score = MATE_SCORE - plies if plies > 0 else -MATE_SCORE - plies
        return Check(sign * score, mate=sign * plies if plies else None, best=evaluation.best)
    if evaluation.cp is None:
        return EngineProblem(ProblemKind.CRASHED, "the judge gave no score")
    return Check(sign * evaluation.cp, best=evaluation.best)


def best_tablebase_move(moves: list[MoveEval]) -> chesscore.Move | None:
    """The result-preserving move with the smallest `dtz` (fastest win, longest resistance)."""
    if not moves:
        return None
    best = max(m.result for m in moves)
    return min((m for m in moves if m.result is best), key=lambda m: m.dtz).move


class PositionJudge:
    """Checks positions for one attempt's side `user` (§12.9): exactly with `tables` when the
    position has ≤ 5 pieces and the tables are there, else with the Stockfish `engine`.

    Only one thread may call it (the engine's rule); `tables` may be shared."""

    def __init__(self, engine: Judge, tables: TablebaseService | None = None) -> None:
        self.engine = engine
        self.tables = tables
        self.calls = 0
        """Engine checks made (tablebase and game-over checks excluded)."""

    def check(self, board: chesscore.Board, user: chesscore.Color) -> Check | EngineProblem:
        """The check of `board` (with its move stack, for repetitions) from `user`'s view."""
        end = game_end(board, user)
        if end is not None:
            return terminal_check(end)
        exact = self._exact(board, user)
        if exact is not None:
            return exact
        self.calls += 1
        evaluation = self.engine.evaluate(board)
        if isinstance(evaluation, EngineProblem):
            return evaluation
        return from_evaluation(evaluation, board.turn == user)

    def check_move(
        self, board: chesscore.Board, move: chesscore.Move, user: chesscore.Color
    ) -> Check | EngineProblem:
        """The check of the position after `move` (`board` is not changed)."""
        child = board.copy()
        child.push(move)
        return self.check(child, user)

    def _exact(self, board: chesscore.Board, user: chesscore.Color) -> Check | None:
        tables = self.tables
        if (
            tables is None
            or chesscore.popcount(board.occupied) > TB_PIECES
            or board.castling_rights
        ):
            return None
        result = tables.result(board)
        moves = tables.classify_moves(board)
        if isinstance(result, Unsupported) or isinstance(moves, Unsupported):
            return None
        mine = result if board.turn == user else result.opposite
        return Check(int(mine) * MATE_SCORE, tb=mine, best=best_tablebase_move(moves))

"""The rules of one endgame position the user plays against the tablebases (Qt-free).

See SPEC.md §12.11. `EndgameSession` judges the user's moves with `classify_moves` on the
position before the move (§12.5): a move that keeps the best result is correct, any other is
refused and the board stays as it was (the view shows it and takes it back). After a correct
move the opponent replies with `choose_reply`: the longest resistance when the user is winning,
the trickiest try when the user defends (§12.7). That call is pure, so a view can run it on a
worker thread between `reply_request()` and `apply_reply()`.

The goal ends the position in success: checkmate, any promotion, reaching the material, or the
Nth correct move of a hold goal; a game that ends by the rules (mate, stalemate, nothing left
to win) after a correct move is a success too. A winning goal with a budget fails when the
budget's last move is made without the goal being met (§12.6). Resigning fails.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from enum import Enum

import chess
import chess.syzygy

from chess_trainer.clock import Clock
from chess_trainer.endgames.codec import Goal, GoalKind, Role
from chess_trainer.endgames.pick import PickedPosition
from chess_trainer.endgames.scoring import Attempt
from chess_trainer.tablebase import MoveEval, Result, TablebaseService, Unsupported

MAX_HINT_LEVEL = 2


class SessionError(Exception):
    """The tablebases cannot judge a position (SPEC §12.3 `Unsupported`): a bug, never expected."""


class Phase(Enum):
    USER_TO_MOVE = "user"
    OPPONENT_TO_MOVE = "opponent"
    OVER = "over"


class Outcome(Enum):
    SUCCESS = "success"
    OUT_OF_MOVES = "out_of_moves"
    RESIGNED = "resigned"


class Verdict(Enum):
    CORRECT = "correct"
    DRAWS = "draws"
    LOSES = "loses"


@dataclass(frozen=True, slots=True)
class MoveReport:
    move: chess.Move
    verdict: Verdict
    result: Result
    """The result for the user after the move (for a wrong move, what it is worth)."""

    @property
    def accepted(self) -> bool:
        return self.verdict is Verdict.CORRECT


@dataclass(frozen=True, slots=True)
class Hint:
    """Level 1: the piece to move (with a featured position's own text, if it has one);
    level 2: that piece and a move of it."""

    level: int
    text_key: str | None = None
    square: chess.Square | None = None
    move: chess.Move | None = None


@dataclass(frozen=True, slots=True)
class Summary:
    outcome: Outcome
    attempts: int
    mistakes: int
    hints_level1: int
    hints_level2: int
    elapsed_ms: int
    user_moves: int
    optimal_length: int
    budget: int | None
    goal: Goal

    @property
    def hints_used(self) -> int:
        return self.hints_level1 + self.hints_level2

    def attempt(self, featured: str | None = None) -> Attempt:
        """What this finished position adds to the statistics (§12.12); `featured`: the
        fingerprint of the featured position, counted as completed on a success."""
        return Attempt(
            completed=self.outcome is Outcome.SUCCESS,
            correct_moves=self.correct_moves,
            attempted_moves=self.attempts,
            hints_level1=self.hints_level1,
            hints_level2=self.hints_level2,
            elapsed_ms=self.elapsed_ms,
            featured=featured,
        )

    @property
    def correct_moves(self) -> int:
        return self.attempts - self.mistakes

    @property
    def accuracy(self) -> float | None:
        """Correct moves over the attempted moves plus the hints, each hint level counting as a
        mistake (§12.12); `None` if no move was made and no hint asked for."""
        if self.attempts == 0 and self.hints_used == 0:
            return None
        return self.attempt().accuracy


@dataclass(frozen=True, slots=True)
class ReplyRequest:
    """Everything `choose_reply` needs, detached from the session (safe to hand to a thread)."""

    board: chess.Board
    role: Role
    seed: int


def _expect[T](value: T | Unsupported) -> T:
    if isinstance(value, Unsupported):
        raise SessionError(f"{value.reason.value}: {value.detail}".rstrip(": "))
    return value


def _ended_by_rule(board: chess.Board) -> bool:
    """Checkmate, stalemate or a dead position: the endings that stop a position (§12.11).
    Repetitions and the move-count rules do not: the tablebases ignore them, and an attacker
    must not draw a won position by shuffling into a fivefold repetition."""
    return board.is_checkmate() or board.is_stalemate() or board.is_insufficient_material()


def choose_reply(
    tb: TablebaseService, board: chess.Board, role: Role, rng: random.Random
) -> chess.Move | None:
    """The opponent's move (§12.7): `best_defense` when the user is winning (`ATTACK`),
    `trickiest_try` when the user defends. `None`: no legal move. Thread-safe."""
    work = board.copy(stack=False)
    chosen = tb.best_defense(work, rng) if role is Role.ATTACK else tb.trickiest_try(work, rng)
    evaluation = _expect(chosen)
    return None if evaluation is None else evaluation.move


class EndgameSession:
    def __init__(
        self,
        tablebases: TablebaseService,
        picked: PickedPosition,
        clock: Clock,
        rng: random.Random | None = None,
    ) -> None:
        self._tb = tablebases
        self._clock = clock
        self._rng = rng or random.Random()
        self.picked = picked
        self.board = picked.board.copy(stack=False)
        self.user_color = picked.user_color
        self.role = picked.role
        self.goal = picked.goal
        self.budget = picked.budget
        self.optimal_length = picked.optimal_length
        self.history: list[chess.Move] = []
        self.user_moves = 0
        self.attempts = 0
        self.mistakes = 0
        self.hints_level1 = 0
        self.hints_level2 = 0
        self.outcome: Outcome | None = None
        self._hint_level = 0
        self._evals: list[MoveEval] | None = None
        self._started_ms = clock.now().ts_ms
        self._ended_ms: int | None = None
        self.phase = (
            Phase.USER_TO_MOVE if self.board.turn == self.user_color else Phase.OPPONENT_TO_MOVE
        )
        if _ended_by_rule(self.board):  # a stored position is never over; be safe
            raise SessionError("the position is already over")
        problem = tablebases.unsupported(self.board)
        if problem is not None:
            raise SessionError(f"{problem.reason.value}: {problem.detail}".rstrip(": "))

    @property
    def hints_used(self) -> int:
        return self.hints_level1 + self.hints_level2

    # --- state ------------------------------------------------------------------------------

    @property
    def over(self) -> bool:
        return self.phase is Phase.OVER

    def elapsed_ms(self) -> int:
        end = self._ended_ms if self._ended_ms is not None else self._clock.now().ts_ms
        return max(0, end - self._started_ms)

    def summary(self) -> Summary:
        if self.outcome is None:
            raise RuntimeError("the position is not over")
        return Summary(
            self.outcome,
            self.attempts,
            self.mistakes,
            self.hints_level1,
            self.hints_level2,
            self.elapsed_ms(),
            self.user_moves,
            self.optimal_length,
            self.budget,
            self.goal,
        )

    # --- the user's move ----------------------------------------------------------------------

    def _evaluations(self) -> list[MoveEval]:
        if self._evals is None:
            self._evals = _expect(self._tb.classify_moves(self.board))
        return self._evals

    def try_move(self, move: chess.Move) -> MoveReport:
        """Judge the user's `move` on the position before it. A correct move is played; a wrong
        one leaves the position as it is (the caller takes it back and asks for a retry)."""
        if self.phase is not Phase.USER_TO_MOVE:
            raise RuntimeError("it is not the user's turn")
        evaluations = self._evaluations()
        mine = next((e for e in evaluations if e.move == move), None)
        if mine is None:
            raise ValueError(f"illegal move {move.uci()} in {self.board.fen()}")
        best = max(e.result for e in evaluations)
        self.attempts += 1
        if mine.result < best:
            self.mistakes += 1
            verdict = Verdict.DRAWS if mine.result is Result.DRAW else Verdict.LOSES
            return MoveReport(move, verdict, mine.result)
        self._push(move)
        self.user_moves += 1
        self._hint_level = 0
        if self._goal_met(move):
            self._finish(Outcome.SUCCESS)
        elif _ended_by_rule(self.board):
            self._finish(Outcome.SUCCESS)  # mate, or a draw the defender was after
        elif self.budget is not None and self.user_moves >= self.budget:
            self._finish(Outcome.OUT_OF_MOVES)
        else:
            self.phase = Phase.OPPONENT_TO_MOVE
        return MoveReport(move, Verdict.CORRECT, mine.result)

    def _goal_met(self, move: chess.Move) -> bool:
        goal = self.goal
        if goal.kind is GoalKind.MATE:
            return self.board.is_checkmate()
        if goal.kind is GoalKind.PROMOTE:
            return move.promotion is not None
        if goal.kind is GoalKind.CONVERT:
            return chess.syzygy.calc_key(self.board) == goal.material
        return self.user_moves >= goal.moves

    def refutation(self, move: chess.Move) -> chess.Move | None:
        """The opponent's best reply to the user's wrong `move`: what makes it wrong."""
        after = self.board.copy(stack=False)
        after.push(move)
        if not any(True for _ in after.generate_legal_moves()):
            return None
        evaluation = _expect(self._tb.best_defense(after, self._rng))
        return None if evaluation is None else evaluation.move

    # --- the opponent -------------------------------------------------------------------------

    def reply_request(self) -> ReplyRequest:
        """What a worker needs to compute the opponent's move for `apply_reply`."""
        if self.phase is not Phase.OPPONENT_TO_MOVE:
            raise RuntimeError("it is not the opponent's turn")
        return ReplyRequest(self.board.copy(stack=False), self.role, self._rng.getrandbits(64))

    def compute_reply(self) -> chess.Move | None:
        """The opponent's move, computed here and now."""
        request = self.reply_request()
        return choose_reply(self._tb, request.board, request.role, random.Random(request.seed))

    def apply_reply(self, move: chess.Move) -> None:
        """Play the opponent's reply; it may end the position (e.g. a drawn ending)."""
        if self.phase is not Phase.OPPONENT_TO_MOVE:
            raise RuntimeError("it is not the opponent's turn")
        if not self.board.is_legal(move):
            raise ValueError(f"illegal reply {move.uci()} in {self.board.fen()}")
        self._push(move)
        if _ended_by_rule(self.board):
            self._finish(Outcome.SUCCESS)
        else:
            self.phase = Phase.USER_TO_MOVE

    # --- hints --------------------------------------------------------------------------------

    def hint(self) -> Hint | None:
        """The next hint for the user's move (§12.11): level 1 shows a piece that has a
        result-preserving move (and, on a featured position with a text, that text), level 2 one
        such move. Asking again repeats level 2. Each level revealed for a move counts once."""
        if self.phase is not Phase.USER_TO_MOVE:
            return None
        evaluations = self._evaluations()
        best = max(e.result for e in evaluations)
        saving = [e for e in evaluations if e.result is best]
        chosen = self._quickest(saving)
        level = min(self._hint_level + 1, MAX_HINT_LEVEL)
        if level > self._hint_level:
            if level == 1:
                self.hints_level1 += 1
            else:
                self.hints_level2 += 1
            self._hint_level = level
        if level == 1:
            return Hint(1, text_key=self.picked.hint_key, square=chosen.move.from_square)
        return Hint(2, square=chosen.move.from_square, move=chosen.move)

    def _quickest(self, saving: list[MoveEval]) -> MoveEval:
        """The move to suggest: one that completes the goal at once, else the smallest DTZ (the
        first of them). DTZ counts plies to the next capture or pawn move, not to the goal, so
        without the first rule a queen sacrifice (equally quick by DTZ) could be preferred to
        mate; this is the rule the optimal lengths and budgets were computed with (§12.9)."""
        finishing = [e for e in saving if self._completes(e.move)]
        return min(finishing or saving, key=lambda e: e.dtz)

    def _completes(self, move: chess.Move) -> bool:
        """Would `move` meet the goal? (A hold goal is only met by counting moves.)"""
        goal = self.goal
        if goal.kind is GoalKind.HOLD:
            return False
        if goal.kind is GoalKind.PROMOTE:
            return move.promotion is not None
        self.board.push(move)
        try:
            if goal.kind is GoalKind.MATE:
                return self.board.is_checkmate()
            return chess.syzygy.calc_key(self.board) == goal.material
        finally:
            self.board.pop()

    # --- ending -------------------------------------------------------------------------------

    def resign(self) -> None:
        if not self.over:
            self._finish(Outcome.RESIGNED)

    def _push(self, move: chess.Move) -> None:
        self.board.push(move)
        self.history.append(move)
        self._evals = None

    def _finish(self, outcome: Outcome) -> None:
        self.outcome = outcome
        self.phase = Phase.OVER
        self._ended_ms = self._clock.now().ts_ms

"""Playing a Pure Endgames position against the Syzygy tables. See SPEC.md §12.19, §12.18.

`Attempt` is the state of one position on the board, Qt-free and cheap: it never probes. The
probes (`prepare`, `turn`) run on the UI's worker thread through a `Tables` (the app's
`TablebaseService`, which applies the 50-move rule): they give the trainee's *options*, every
legal move judged for the trainee, so that `Attempt.judge` decides a move at once.

- **Win cards**: a move must keep the win under the 50-move rule, and must neither repeat the
  position a third time nor let the opponent do so (or reach the 50-move rule) with its reply:
  the opponent would claim the draw. A DTZ can be one ply short of the true distance (SPEC
  §12.3), so a winning move that reaches the 50-move limit exactly is checked by looking ahead
  (`trainee_options`) and counts as a draw when the opponent can hold it off. The trainee
  succeeds by checkmate or, on the Lucena card, by a promotion that keeps the win. When no move
  is left that passes these rules (slow moves walked into a position whose every winning move
  repeats it, or the 50-move rule closes in), the game is a draw and the attempt *fails*
  (`Failure`): it is over, the trainee retries or moves on.
- **Draw cards**: a move must not lose; the trainee succeeds when the game ends drawn
  (stalemate, insufficient material, threefold repetition, the 50-move rule) or after
  `HOLD_MOVES` moves.
- Any other move is a *mistake*, as a wrong puzzle move (SPEC §7 rule 5): it is reported and
  taken back, the trainee tries again from the same position, as often as needed. Slower moves
  that keep the result are fine.
- The opponent plays perfectly: the best result for it, then the smallest DTZ (the fastest
  win, or the longest resistance); when drawing (it attacks on draw cards), the drawing move
  that leaves the trainee the largest share of losing replies. Ties are broken by `rng`.
- A hint (`Attempt.hint`) is the trainee's best option that is not a mistake, by the same
  order. A success without a mistake or a hint is *perfect* (autoplay "On success", §7 rule 6).
"""

from __future__ import annotations

import enum
import random
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from chess_trainer import chesscore
from chess_trainer.pure_endgames import Card, Position, Task
from chess_trainer.tablebase.service import MoveEval, Result, Unsupported

HOLD_MOVES = 25
"""Trainee moves that hold the draw on a draw card."""
FIFTY_MOVE_PLIES = 100
LOOKAHEAD_BUDGET = 200
"""Positions the look-ahead of `trainee_options` may judge per call (a few milliseconds each);
past it, a winning move on the 50-move boundary is taken on the tables' word."""


class Tables(Protocol):
    """What the play needs of the tablebase service."""

    def classify_moves(self, board: chesscore.Board) -> list[MoveEval] | Unsupported: ...


class TablesError(RuntimeError):
    """The tables cannot judge a position (a table missing or damaged): the message says why."""


class Phase(enum.StrEnum):
    PREPARING = "preparing"
    """The trainee's first options are worked out (the first probe checks the table files)."""
    YOUR_MOVE = "your_move"
    THINKING = "thinking"
    """The trainee moved; the opponent's reply is worked out."""
    SUCCESS = "success"
    FAILED = "failed"
    """Win card: no move keeps the win any more; the game is a draw (`Attempt.failure`)."""


class Ending(enum.StrEnum):
    """How an attempt succeeded."""

    CHECKMATE = "checkmate"
    PROMOTED = "promoted"
    """Lucena: a promotion that keeps the win."""
    HELD = "held"
    """Draw card: `HOLD_MOVES` moves that keep the draw."""
    DRAWN = "drawn"
    """Draw card: the game ended drawn."""


class Failure(enum.StrEnum):
    """Why a win card's attempt failed: the trainee has no move left that keeps the win, so the
    game is a draw."""

    REPETITION = "repetition"
    """Every winning move repeats the position a third time or lets the opponent do so."""
    FIFTY_MOVES = "fifty_moves"
    """The 50-move rule ends the game before the win can be completed."""
    NO_WIN = "no_win"
    """Any other reason: no move keeps the win."""


class Mistake(enum.StrEnum):
    """Why a move was taken back."""

    LOST_WIN = "lost_win"
    STALEMATE = "stalemate"
    """Win card: the move stalemates the opponent."""
    FIFTY_MOVES = "fifty_moves"
    """Win card: the win is still there, but no longer inside the 50-move rule."""
    REPETITION = "repetition"
    """Win card: the move repeats the position a third time, or lets the opponent's reply do so
    (or reach the 50-move rule): a draw."""
    LOSING = "losing"
    """Draw card: the move lets the opponent win."""


@dataclass(frozen=True, slots=True)
class TurnResult:
    """The opponent's reply to the trainee's move (`None` when the game is over) and the
    trainee's options after it (empty then)."""

    reply: chesscore.Move | None
    options: tuple[MoveEval, ...]


def _claimable(board: chesscore.Board) -> bool:
    """A draw that may be claimed: threefold repetition, or 50 moves without a capture or pawn
    move."""
    return board.is_repetition(3) or board.halfmove_clock >= FIFTY_MOVE_PLIES


def _over(board: chesscore.Board) -> bool:
    return board.is_game_over() or _claimable(board)


def _opponent_can_claim(board: chesscore.Board) -> bool:
    """Whether a reply of the side to move in `board` reaches a claimable draw (a third
    repetition or the 50-move rule) without mating."""
    for reply in board.legal_moves:
        after = board.copy()
        after.push(reply)
        if not after.is_checkmate() and _claimable(after):
            return True
    return False


def options(tables: Tables, board: chesscore.Board) -> tuple[MoveEval, ...]:
    """Every legal move of the side to move in `board`, judged for it."""
    found = tables.classify_moves(board)
    if isinstance(found, Unsupported):
        detail = f"{found.reason.value}: {found.detail}" if found.detail else found.reason.value
        raise TablesError(detail)
    return tuple(found)


def trainee_options(tables: Tables, board: chesscore.Board) -> tuple[MoveEval, ...]:
    """`options` for the trainee. A DTZ can be one ply short of the true distance (SPEC §12.3),
    so a winning move that reaches the 50-move limit exactly is checked by looking ahead: when
    the opponent can keep it from winning in time it is a draw (its DTZ kept: still a win on the
    board, too slow). The look-ahead stops at `LOOKAHEAD_BUDGET` positions."""
    lookahead = _Lookahead(tables)
    return tuple(
        MoveEval(e.move, Result.DRAW, e.dtz)
        if e.result is Result.WIN and not lookahead.wins_in_time(board, e)
        else e
        for e in options(tables, board)
    )


class _Lookahead:
    """Whether winning moves on the 50-move boundary really win in time, by playing on: every
    reply of the opponent must leave a move that wins in time, until a mate or a capture or pawn
    move (exact again, the clock starts afresh)."""

    def __init__(self, tables: Tables) -> None:
        self._tables = tables
        self._budget = LOOKAHEAD_BUDGET
        self._seen: dict[str, bool] = {}
        """Positions judged, by FEN (the clock included)."""

    def wins_in_time(self, board: chesscore.Board, evaluation: MoveEval) -> bool:
        """Whether `evaluation`, a win by the tables for the side to move in `board`, wins under
        the 50-move rule even if its DTZ is one ply short."""
        child = board.copy(stack=False)
        child.push(evaluation.move)
        if child.is_checkmate() or child.halfmove_clock == 0:
            return True  # exact: mate, or the clock starts again
        if child.halfmove_clock + evaluation.dtz - 1 < FIFTY_MOVE_PLIES:
            return True  # a ply to spare
        return self._holds(child)

    def _holds(self, board: chesscore.Board) -> bool:
        """Whether every reply of the side to move in `board` leaves the other side a move that
        wins in time (true once the budget is spent: the tables are trusted)."""
        key = board.fen()
        if key not in self._seen:
            self._seen[key] = all(self._reply_holds(board, reply) for reply in board.legal_moves)
        return self._seen[key]

    def _reply_holds(self, board: chesscore.Board, reply: chesscore.Move) -> bool:
        after = board.copy(stack=False)
        after.push(reply)
        if after.is_game_over() or after.halfmove_clock >= FIFTY_MOVE_PLIES:
            return False
        if self._budget <= 0:
            return True
        self._budget -= 1
        wins = [e for e in options(self._tables, after) if e.result is Result.WIN]
        wins.sort(key=_dtz)  # the fastest first: it is the likeliest to have a ply to spare
        return any(self.wins_in_time(after, e) for e in wins)


def _dtz(evaluation: MoveEval) -> int:
    return evaluation.dtz


def _rank(evaluation: MoveEval, traps: float = 0.0) -> tuple[int, int, float]:
    """How good a move is for the side playing it: the result, then for a win or loss a smaller
    DTZ (a faster win or a longer resistance); for a draw, a draw that is not lost on the board
    (a negative DTZ: only the 50-move rule saves it) before one that is, then more traps."""
    if evaluation.result is Result.DRAW:
        return (evaluation.result.value, int(evaluation.dtz >= 0), traps)
    return (evaluation.result.value, 0, -evaluation.dtz)


def best_move(choices: Sequence[MoveEval]) -> chesscore.Move:
    """The best of `choices`: the best result, then the smallest DTZ, then UCI order."""
    best = max(_rank(e) for e in choices)
    return min((e.move for e in choices if _rank(e) == best), key=lambda m: m.uci())


def choose_reply(tables: Tables, board: chesscore.Board, rng: random.Random) -> chesscore.Move:
    """The opponent's move in `board` (it is to move; the game is not over)."""
    ranked: list[tuple[tuple[int, int, float], chesscore.Move]] = []
    for evaluation in options(tables, board):
        traps = 0.0
        if evaluation.result is Result.DRAW:
            child = board.copy(stack=False)
            child.push(evaluation.move)
            if not child.is_game_over():
                replies = options(tables, child)
                if replies:
                    losing = sum(1 for r in replies if r.result is Result.LOSS)
                    traps = losing / len(replies)
        ranked.append((_rank(evaluation, traps), evaluation.move))
    best = max(rank for rank, _ in ranked)
    return rng.choice(sorted((m for rank, m in ranked if rank == best), key=lambda m: m.uci()))


def prepare(tables: Tables, board: chesscore.Board) -> tuple[MoveEval, ...]:
    """The trainee's first options (the trainee is to move in `board`)."""
    return trainee_options(tables, board)


def turn(tables: Tables, board: chesscore.Board, rng: random.Random) -> TurnResult:
    """The opponent's reply in `board` (after the trainee's move) and the trainee's options
    after it."""
    if _over(board):
        return TurnResult(None, ())
    reply = choose_reply(tables, board, rng)
    after = board.copy()
    after.push(reply)
    return TurnResult(reply, () if _over(after) else trainee_options(tables, after))


class AttemptError(RuntimeError):
    """A call the attempt's phase does not allow (a bug in the caller)."""


class Attempt:
    """One position of a card on the board, from the trainee's first move to success."""

    def __init__(self, card: Card, position: Position) -> None:
        self.card = card
        self.position = position
        self.board = chesscore.Board(position.fen)
        self.phase = Phase.PREPARING
        self.ending: Ending | None = None
        self.failure: Failure | None = None
        self.mistake: Mistake | None = None
        """The latest move taken back, until the next move stands."""
        self.mistakes = 0
        self.hints = 0
        """Hints given (`hint`)."""
        self.trainee_moves = 0
        self._options: dict[chesscore.Move, MoveEval] = {}

    @property
    def task(self) -> Task:
        return self.card.task

    @property
    def trainee(self) -> chesscore.Color:
        return self.position.trainee

    @property
    def perfect(self) -> bool:
        """Succeeded without a mistake or a hint."""
        return self.phase is Phase.SUCCESS and self.mistakes == 0 and self.hints == 0

    @property
    def options(self) -> tuple[MoveEval, ...]:
        """The trainee's moves, judged for the trainee (while it is their move)."""
        return tuple(self._options.values())

    def ready(self, choices: Sequence[MoveEval]) -> None:
        """The trainee's first options arrived: the trainee moves."""
        if self.phase is not Phase.PREPARING:
            raise AttemptError(f"ready in phase {self.phase}")
        self._offer(choices)

    def _offer(self, choices: Sequence[MoveEval]) -> None:
        """The trainee is to move with `choices`; on a win card with none that keeps the win,
        the attempt fails instead."""
        self._options = {e.move: e for e in choices}
        self.phase = Phase.YOUR_MOVE
        failure = self._dead_end()
        if failure is not None:
            self.failure = failure
            self._options = {}
            self.phase = Phase.FAILED

    def _dead_end(self) -> Failure | None:
        """Why no option passes `judge` on a win card (`None` while one does, and on draw
        cards, where the tables always leave a move that does not lose)."""
        if self.task is not Task.WIN:
            return None
        mistakes: set[Mistake] = set()
        for move in self._options:
            mistake = self._mistake(move)
            if mistake is None:
                return None
            mistakes.add(mistake)
        if Mistake.REPETITION in mistakes:
            return Failure.REPETITION
        if Mistake.FIFTY_MOVES in mistakes:
            return Failure.FIFTY_MOVES
        return Failure.NO_WIN

    def judge(self, move: chesscore.Move) -> Mistake | None:
        """Whether the trainee's `move` is a mistake (nothing changes)."""
        if self.phase is not Phase.YOUR_MOVE:
            raise AttemptError(f"a move in phase {self.phase}")
        return self._mistake(move)

    def hint(self) -> chesscore.Move | None:
        """The trainee's best move that `judge` accepts (`None` when it is not their move); each
        one given counts in `hints`."""
        if self.phase is not Phase.YOUR_MOVE:
            return None
        sound = [e for e in self._options.values() if self._mistake(e.move) is None]
        if not sound:
            return None
        self.hints += 1
        return best_move(sound)

    def _mistake(self, move: chesscore.Move) -> Mistake | None:
        """`judge` without the check of the phase."""
        evaluation = self._options.get(move)
        if evaluation is None:
            raise AttemptError(f"illegal move {move.uci()}")
        child = self.board.copy()
        child.push(move)
        if self.task is Task.DRAW:
            return Mistake.LOSING if evaluation.result is Result.LOSS else None
        if child.is_checkmate():
            return None
        if evaluation.result is not Result.WIN:
            if child.is_stalemate():
                return Mistake.STALEMATE
            # a draw with a DTZ: still a win on the board, but not inside the 50-move rule
            return Mistake.FIFTY_MOVES if evaluation.dtz != 0 else Mistake.LOST_WIN
        if child.is_repetition(3) or _opponent_can_claim(child):
            return Mistake.REPETITION
        return None

    def take_back(self, mistake: Mistake) -> None:
        """A mistake was shown and taken back: the trainee tries again."""
        if self.phase is not Phase.YOUR_MOVE:
            raise AttemptError(f"a mistake in phase {self.phase}")
        self.mistake = mistake
        self.mistakes += 1

    def play(self, move: chesscore.Move) -> chesscore.Board | None:
        """A move that `judge` accepts. Returns the board for `turn` (a copy), or `None` when
        it decided the attempt."""
        if self.judge(move) is not None:
            raise AttemptError(f"{move.uci()} is a mistake")
        self.board.push(move)
        self.trainee_moves += 1
        self.mistake = None
        self._options = {}
        ending = self._ending_after(move)
        if ending is not None:
            self._succeed(ending)
            return None
        self.phase = Phase.THINKING
        return self.board.copy()

    def _ending_after(self, move: chesscore.Move) -> Ending | None:
        """The success the trainee's `move` (just pushed) reaches, if any."""
        if self.board.is_checkmate():
            return Ending.CHECKMATE
        if self.task is Task.WIN and move.promotion is not None and self.card.wins_by_promotion:
            return Ending.PROMOTED
        if self.task is Task.DRAW:
            if _over(self.board):
                return Ending.DRAWN
            if self.trainee_moves >= HOLD_MOVES:
                return Ending.HELD
        return None

    def apply(self, result: TurnResult) -> None:
        """The opponent's reply and the trainee's options after it."""
        if self.phase is not Phase.THINKING:
            raise AttemptError(f"a turn result in phase {self.phase}")
        if result.reply is None:
            raise AttemptError("no reply to a game that goes on")
        self.board.push(result.reply)
        if _over(self.board):
            if self.task is not Task.DRAW:
                raise AttemptError("the opponent ended a won game")
            self._succeed(Ending.DRAWN)
            return
        self._offer(result.options)

    def _succeed(self, ending: Ending) -> None:
        self.ending = ending
        self.phase = Phase.SUCCESS

"""One presentation of one puzzle: the strict-solving state machine. See SPEC.md §7.

The solver owns the position and the expected line and writes every event through a
`SolveRecorder`: the `EventStore` when training (§5.4), a recorder that writes nothing when
reviewing (§7.1). It never waits: the UI animates the setup move and opponent replies and
tells the solver when each step has happened.

- AWAITING_SETUP → `mark_shown` → USER_TO_MOVE
- USER_TO_MOVE → `try_move`: wrong stays; correct → OPPONENT_TO_MOVE; last move → SOLVED
- OPPONENT_TO_MOVE → `play_opponent_reply` → USER_TO_MOVE
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from enum import Enum, auto
from typing import Protocol

import chess

from chess_puzzle_trainer.clock import Instant
from chess_puzzle_trainer.setfile import Puzzle
from chess_puzzle_trainer.storage import Event


class SolveRecorder(Protocol):
    """Where a solver writes its events; `EventStore` is one."""

    def record_puzzle_shown(self, set_id: uuid.UUID, puzzle_index: int) -> Event: ...

    def record_move(
        self,
        shown_id: int,
        ply: int,
        move: chess.Move | str,
        correct: bool,
        *,
        solves: bool = False,
    ) -> Sequence[Event]: ...


class SolvePhase(Enum):
    AWAITING_SETUP = auto()
    """Showing the pre-setup position; the setup move has not been played yet."""
    USER_TO_MOVE = auto()
    OPPONENT_TO_MOVE = auto()
    """A correct user move was played; the opponent's reply is due."""
    SOLVED = auto()


class Verdict(Enum):
    WRONG = auto()
    CORRECT = auto()
    """Correct, and the line continues with an opponent reply."""
    SOLVED = auto()
    """Correct, and it was the last move of the line."""


class SolverStateError(RuntimeError):
    """A solver method was called in a phase where it is not allowed."""


class IllegalMoveError(ValueError):
    """The move is not legal in the current position (never recorded, §7 rule 4)."""


class PuzzleSolver:
    """A single presentation of `puzzle` (index `puzzle_index` of set `set_id`)."""

    def __init__(
        self, store: SolveRecorder, set_id: uuid.UUID, puzzle_index: int, puzzle: Puzzle
    ) -> None:
        self._store = store
        self.set_id = set_id
        self.puzzle_index = puzzle_index
        self.puzzle = puzzle
        self._board = puzzle.position.copy(stack=False)
        self._ply = 0
        self._phase = SolvePhase.AWAITING_SETUP
        self._shown_id: int | None = None
        self._shown_at: Instant | None = None
        self._solved_at: Instant | None = None
        self._wrong_attempts = 0

    # -- state ------------------------------------------------------------------------------

    @property
    def phase(self) -> SolvePhase:
        return self._phase

    @property
    def user_side(self) -> chess.Color:
        return self.puzzle.user_side

    @property
    def setup_move(self) -> chess.Move:
        return self.puzzle.setup_move

    def board(self) -> chess.Board:
        """A copy of the current position (pre-setup until `mark_shown`)."""
        return self._board.copy()

    @property
    def ply(self) -> int:
        """Index into the solution of the next move to be played."""
        return self._ply

    @property
    def expected_move(self) -> chess.Move | None:
        """The solution move due next (either side's); `None` once solved."""
        if self._phase is SolvePhase.SOLVED:
            return None
        return self.puzzle.solution[self._ply]

    @property
    def shown_id(self) -> int | None:
        """Id of this presentation's `puzzle_shown` event, once recorded."""
        return self._shown_id

    @property
    def wrong_attempts(self) -> int:
        """Wrong moves in this presentation."""
        return self._wrong_attempts

    def elapsed_ms(self, now: Instant) -> int:
        """Time spent so far: 0 before shown, frozen at the solving move once solved."""
        if self._shown_at is None:
            return 0
        end = self._solved_at or now
        return max(0, end.ts_ms - self._shown_at.ts_ms)

    # -- transitions ------------------------------------------------------------------------

    def mark_shown(self) -> None:
        """The setup move has been shown: record `puzzle_shown` and hand over to the user."""
        self._require(SolvePhase.AWAITING_SETUP)
        event = self._store.record_puzzle_shown(self.set_id, self.puzzle_index)
        self._board.push(self.puzzle.setup_move)
        self._shown_id = event.id
        self._shown_at = event.at
        self._phase = SolvePhase.USER_TO_MOVE

    def try_move(self, move: chess.Move) -> Verdict:
        """Judge and record a user move by exact equality with the line (§7 rule 5).

        Wrong moves leave the position unchanged so the user retries from it. Raises
        `IllegalMoveError` (nothing recorded) for a move that is not legal here.
        """
        self._require(SolvePhase.USER_TO_MOVE)
        if not self._board.is_legal(move):
            raise IllegalMoveError(f"illegal move {move.uci()} in {self._board.fen()}")
        assert self._shown_id is not None
        expected = self.puzzle.solution[self._ply]
        correct = move == expected
        final = correct and self._ply == len(self.puzzle.solution) - 1
        events = self._store.record_move(self._shown_id, self._ply, move, correct, solves=final)
        if not correct:
            self._wrong_attempts += 1
            return Verdict.WRONG
        self._board.push(move)
        self._ply += 1
        if final:
            self._solved_at = events[-1].at
            self._phase = SolvePhase.SOLVED
            return Verdict.SOLVED
        self._phase = SolvePhase.OPPONENT_TO_MOVE
        return Verdict.CORRECT

    def play_opponent_reply(self) -> chess.Move:
        """Advance past the opponent's reply and return it, for the UI to animate."""
        self._require(SolvePhase.OPPONENT_TO_MOVE)
        reply = self.puzzle.solution[self._ply]
        self._board.push(reply)
        self._ply += 1
        self._phase = SolvePhase.USER_TO_MOVE
        return reply

    def _require(self, phase: SolvePhase) -> None:
        if self._phase is not phase:
            raise SolverStateError(f"expected phase {phase.name}, solver is {self._phase.name}")

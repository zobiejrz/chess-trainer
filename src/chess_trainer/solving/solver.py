"""One presentation of one puzzle: the strict-solving state machine. See SPEC.md §7.

The solver owns the position and the expected line and writes every event through a
`SolveRecorder`: the `EventStore` when training (§5.4), a recorder that writes nothing when
reviewing (§7.1). It never waits: the UI animates the setup move and opponent replies and
tells the solver when each step has happened.

- AWAITING_SETUP → `mark_shown` → USER_TO_MOVE
- USER_TO_MOVE → `try_move`: wrong stays; correct → OPPONENT_TO_MOVE; last move → SOLVED
- USER_TO_MOVE → `hint`: stays (a hint is recorded as a mistake, §7 rule 9)
- OPPONENT_TO_MOVE → `play_opponent_reply` → USER_TO_MOVE
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum, auto
from typing import Protocol

from chess_trainer import chesscore
from chess_trainer.clock import Instant
from chess_trainer.setfile import Puzzle
from chess_trainer.storage import Event


class Pauses:
    """The time a presentation has been paused (§7.4); its later events are stamped that much
    before the clock's time, so durations leave the pauses out."""

    def __init__(self) -> None:
        self._total_ms = 0
        self._since: Instant | None = None

    @property
    def paused(self) -> bool:
        return self._since is not None

    @property
    def total_ms(self) -> int:
        """The time paused before the current pause, if any."""
        return self._total_ms

    def pause(self, now: Instant) -> None:
        if self._since is None:
            self._since = now

    def resume(self, now: Instant) -> None:
        if self._since is not None:
            self._total_ms += max(0, now.ts_ms - self._since.ts_ms)
            self._since = None

    def active(self, now: Instant) -> Instant:
        """`now` with the pauses taken out; while paused, the moment the pause began."""
        moment = self._since or now
        return Instant(moment.ts_ms - self._total_ms, moment.utc_offset_s)


class SolveRecorder(Protocol):
    """Where a solver writes its events; `EventStore` is one."""

    def record_puzzle_shown(self, set_id: uuid.UUID, puzzle_index: int) -> Event: ...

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


MAX_HINT_LEVEL = 2


@dataclass(frozen=True, slots=True)
class Hint:
    """A hint for the user's move (§7 rule 9): level 1 shows the piece to move, level 2 the
    piece and the move."""

    level: int
    move: chesscore.Move

    @property
    def square(self) -> chesscore.Square:
        """The square of the piece to move."""
        return self.move.from_square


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
        self._hints = 0
        self._hint_level = 0
        """The hint level already revealed for the move due (0: none)."""
        self._pauses = Pauses()

    # -- state ------------------------------------------------------------------------------

    @property
    def phase(self) -> SolvePhase:
        return self._phase

    @property
    def user_side(self) -> chesscore.Color:
        return self.puzzle.user_side

    @property
    def setup_move(self) -> chesscore.Move:
        return self.puzzle.setup_move

    def board(self) -> chesscore.Board:
        """A copy of the current position (pre-setup until `mark_shown`)."""
        return self._board.copy()

    @property
    def ply(self) -> int:
        """Index into the solution of the next move to be played."""
        return self._ply

    @property
    def expected_move(self) -> chesscore.Move | None:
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

    @property
    def hints_used(self) -> int:
        """Hint levels revealed in this presentation; each was recorded as a mistake."""
        return self._hints

    def elapsed_ms(self, now: Instant) -> int:
        """Time spent so far: 0 before shown, frozen at the solving move once solved."""
        if self._shown_at is None:
            return 0
        end = self._solved_at or self._pauses.active(now)
        return max(0, end.ts_ms - self._shown_at.ts_ms)

    @property
    def paused(self) -> bool:
        return self._pauses.paused

    def pause(self, now: Instant) -> None:
        """Stop the time (§7.4); only between `puzzle_shown` and the solve, else nothing."""
        if self._shown_at is not None and self._phase is not SolvePhase.SOLVED:
            self._pauses.pause(now)

    def resume(self, now: Instant) -> None:
        self._pauses.resume(now)

    # -- transitions ------------------------------------------------------------------------

    def mark_shown(self) -> None:
        """The setup move has been shown: record `puzzle_shown` and hand over to the user."""
        self._require(SolvePhase.AWAITING_SETUP)
        event = self._store.record_puzzle_shown(self.set_id, self.puzzle_index)
        self._board.push(self.puzzle.setup_move)
        self._shown_id = event.id
        self._shown_at = event.at
        self._phase = SolvePhase.USER_TO_MOVE

    def try_move(self, move: chesscore.Move) -> Verdict:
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
        events = self._store.record_move(
            self._shown_id,
            self._ply,
            move,
            correct,
            solves=final,
            shift_ms=self._pauses.total_ms,
        )
        if not correct:
            self._wrong_attempts += 1
            return Verdict.WRONG
        self._board.push(move)
        self._ply += 1
        self._hint_level = 0
        if final:
            self._solved_at = events[-1].at
            self._phase = SolvePhase.SOLVED
            return Verdict.SOLVED
        self._phase = SolvePhase.OPPONENT_TO_MOVE
        return Verdict.CORRECT

    def hint(self) -> Hint:
        """The next hint for the move due (§7 rule 9): level 1 the piece, level 2 the piece and
        the move. Each level revealed for a move is recorded once, as a wrong attempt with the
        hinted move; asking again repeats level 2 and records nothing."""
        self._require(SolvePhase.USER_TO_MOVE)
        assert self._shown_id is not None
        move = self.puzzle.solution[self._ply]
        level = min(self._hint_level + 1, MAX_HINT_LEVEL)
        if level > self._hint_level:
            self._store.record_move(
                self._shown_id, self._ply, move, False, hint=level, shift_ms=self._pauses.total_ms
            )
            self._hint_level = level
            self._hints += 1
        return Hint(level, move)

    def play_opponent_reply(self) -> chesscore.Move:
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

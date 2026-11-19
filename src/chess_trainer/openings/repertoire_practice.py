"""Repertoire practice: a folder's lines for one side played from the start. See SPEC.md §14.8.

The lines of the chosen openings are pooled into one graph of positions (EPD, so transpositions
meet) with the moves the lines play there, each counted once per line. A game starts where a
random line starts; on the opponent's turn a random line through the position is chosen and its
move played (or the game ends there, if that line ends there), and the user's move is right if
any line plays it in the position. Nothing is recorded: practice never counts towards a line's
progress or the statistics (§14.3).
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Sequence

from chess_trainer import chesscore
from chess_trainer.clock import Clock, Instant
from chess_trainer.openings.training import line_start
from chess_trainer.setfile import PuzzleSet
from chess_trainer.solving import Hint, IllegalMoveError, SolvePhase, SolverStateError, Verdict
from chess_trainer.solving.solver import MAX_HINT_LEVEL, Pauses


class _Pool:
    """Every line's start and, per position, the moves played there and the lines ending there."""

    def __init__(self, sets: Sequence[PuzzleSet]) -> None:
        self.starts: list[chesscore.Board] = []
        self.moves: dict[str, Counter[chesscore.Move]] = {}
        self.ends: Counter[str] = Counter()
        for puzzle_set in sets:
            for puzzle in puzzle_set.puzzles:
                board, line = line_start(puzzle)
                self.starts.append(board.copy(stack=False))
                for move in line:
                    self.moves.setdefault(board.epd(), Counter())[move] += 1
                    board.push(move)
                self.ends[board.epd()] += 1

    def played(self, board: chesscore.Board) -> Counter[chesscore.Move]:
        return self.moves.get(board.epd(), Counter())


class RepertoireSolver:
    """One game of repertoire practice; the transitions are `PuzzleSolver`'s (§7), but the line
    is chosen as it goes and nothing is recorded. Without a setup move (the user moves first)
    `mark_shown` hands over to the user at once."""

    def __init__(
        self,
        pool: _Pool,
        start: chesscore.Board,
        side: chesscore.Color,
        rng: random.Random,
        clock: Clock,
    ) -> None:
        self._pool = pool
        self._rng = rng
        self._clock = clock
        self.user_side = side
        self._board = start.copy(stack=False)
        self._phase = SolvePhase.AWAITING_SETUP
        self.setup_move = self._opponent_move(ending=False) if start.turn != side else None
        self._reply: chesscore.Move | None = None
        self._shown_at: Instant | None = None
        self._solved_at: Instant | None = None
        self._pauses = Pauses()
        self._wrong_attempts = 0
        self._hints = 0
        self._hint_level = 0

    @property
    def phase(self) -> SolvePhase:
        return self._phase

    def board(self) -> chesscore.Board:
        """A copy of the current position (before the setup move until `mark_shown`)."""
        return self._board.copy()

    @property
    def accepted_moves(self) -> frozenset[chesscore.Move]:
        """The user's moves that are right now: those the lines play here (none unless the user
        is to move)."""
        if self._phase is not SolvePhase.USER_TO_MOVE:
            return frozenset()
        return frozenset(self._pool.played(self._board))

    @property
    def expected_move(self) -> chesscore.Move | None:
        """The move shown to the user (the one most lines play here, first seen on a tie) while
        the user is to move, the opponent's reply while it is due, else `None`."""
        if self._phase is SolvePhase.OPPONENT_TO_MOVE:
            return self._reply
        if self._phase is not SolvePhase.USER_TO_MOVE:
            return None
        played = self._pool.played(self._board)
        return max(played, key=lambda move: played[move]) if played else None

    @property
    def wrong_attempts(self) -> int:
        return self._wrong_attempts

    @property
    def hints_used(self) -> int:
        return self._hints

    def elapsed_ms(self, now: Instant) -> int:
        """Time spent so far: 0 before shown, frozen at the last move once the game ended."""
        if self._shown_at is None:
            return 0
        end = self._solved_at or self._pauses.active(now)
        return max(0, end.ts_ms - self._shown_at.ts_ms)

    @property
    def paused(self) -> bool:
        return self._pauses.paused

    def pause(self, now: Instant) -> None:
        """Stop the time (§7.4); only once shown and until the game ends, else nothing."""
        if self._shown_at is not None and self._phase is not SolvePhase.SOLVED:
            self._pauses.pause(now)

    def resume(self, now: Instant) -> None:
        self._pauses.resume(now)

    def mark_shown(self) -> None:
        self._require(SolvePhase.AWAITING_SETUP)
        if self.setup_move is not None:
            self._board.push(self.setup_move)
        self._shown_at = self._clock.now()
        self._phase = SolvePhase.USER_TO_MOVE

    def try_move(self, move: chesscore.Move) -> Verdict:
        """Right if a line plays `move` here; the opponent's reply is then chosen, and the game
        ends if the chosen line ends here. Raises `IllegalMoveError` for an illegal move."""
        self._require(SolvePhase.USER_TO_MOVE)
        if not self._board.is_legal(move):
            raise IllegalMoveError(f"illegal move {move.uci()} in {self._board.fen()}")
        if move not in self._pool.played(self._board):
            self._wrong_attempts += 1
            return Verdict.WRONG
        self._board.push(move)
        self._hint_level = 0
        self._reply = self._opponent_move(ending=True)
        if self._reply is None:
            self._solved_at = self._pauses.active(self._clock.now())
            self._phase = SolvePhase.SOLVED
            return Verdict.SOLVED
        self._phase = SolvePhase.OPPONENT_TO_MOVE
        return Verdict.CORRECT

    def hint(self) -> Hint:
        """Level 1 the piece, level 2 the piece and the move (§7 rule 9); nothing is recorded."""
        self._require(SolvePhase.USER_TO_MOVE)
        move = self.expected_move
        assert move is not None  # every opponent move is followed by a move of its line
        level = min(self._hint_level + 1, MAX_HINT_LEVEL)
        if level > self._hint_level:
            self._hint_level = level
            self._hints += 1
        return Hint(level, move)

    def play_opponent_reply(self) -> chesscore.Move:
        self._require(SolvePhase.OPPONENT_TO_MOVE)
        reply = self._reply
        assert reply is not None
        self._board.push(reply)
        self._reply = None
        self._phase = SolvePhase.USER_TO_MOVE
        return reply

    def _opponent_move(self, *, ending: bool) -> chesscore.Move | None:
        """The move of a random line through the position, `None` if that line ends here (only
        when `ending`), each line weighing the same."""
        played = self._pool.played(self._board)
        options: list[chesscore.Move | None] = list(played)
        weights = [played[move] for move in played]
        if ending and (ends := self._pool.ends[self._board.epd()]):
            options.append(None)
            weights.append(ends)
        if not options:
            return None
        return self._rng.choices(options, weights)[0]

    def _require(self, phase: SolvePhase) -> None:
        if self._phase is not phase:
            raise SolverStateError(f"expected phase {phase.name}, solver is {self._phase.name}")


class RepertoirePractice:
    """Repertoire practice of the openings `sets`, all played by `side` (§14.8)."""

    def __init__(
        self,
        name: str,
        side: chesscore.Color,
        sets: Sequence[PuzzleSet],
        clock: Clock,
        *,
        rng: random.Random | None = None,
    ) -> None:
        """`name` is the folder's; raises `ValueError` without a line or for a line the user
        does not play as `side`."""
        if any(p.user_side != side for s in sets for p in s.puzzles):
            raise ValueError("every line must be played by the practised side")
        self.name = name
        self.side = side
        self.opening_count = len(sets)
        self.clock = clock
        self._pool = _Pool(sets)
        if not self._pool.starts:
            raise ValueError("repertoire practice needs at least one line")
        self._rng = rng or random.Random()

    @property
    def line_count(self) -> int:
        return len(self._pool.starts)

    def next_solver(self) -> RepertoireSolver:
        """A new game from the start of a random line."""
        start = self._rng.choice(self._pool.starts)
        return RepertoireSolver(self._pool, start, self.side, self._rng, self.clock)

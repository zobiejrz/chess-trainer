"""Stepping through the moves played so far in one presentation. See SPEC.md §7.2.

A `MoveHistory` holds the puzzle's pre-setup position and every move shown on the board so far
(the setup move, correct user moves, opponent replies). Wrong moves are never part of it. The
*live* ply is the number of those moves; the *shown* ply is the one the user is looking at,
from 0 (before the setup move) up to the live ply. New moves extend the line without moving the
shown ply, so the caller decides when to return to the live position.
"""

from __future__ import annotations

from chess_trainer import chesscore


class MoveHistory:
    """The moves played from `root`, and which position among them is shown."""

    def __init__(self, root: chesscore.Board) -> None:
        self._root = root.copy(stack=False)
        self._moves: list[chesscore.Move] = []
        self._shown = 0

    @property
    def moves(self) -> tuple[chesscore.Move, ...]:
        return tuple(self._moves)

    @property
    def live_ply(self) -> int:
        """The number of moves played: the ply of the live position."""
        return len(self._moves)

    @property
    def shown_ply(self) -> int:
        """The ply of the position shown (0: before any move)."""
        return self._shown

    @property
    def at_live(self) -> bool:
        return self._shown == len(self._moves)

    @property
    def can_go_back(self) -> bool:
        return self._shown > 0

    @property
    def can_go_forward(self) -> bool:
        return self._shown < len(self._moves)

    def push(self, move: chesscore.Move) -> None:
        """A move was played on the live position; if it was shown, the new one is shown."""
        follow = self.at_live
        self._moves.append(move)
        if follow:
            self._shown = len(self._moves)

    def board(self, ply: int | None = None) -> chesscore.Board:
        """The position after `ply` moves (default: the shown one), with its move stack."""
        if ply is None:
            ply = self._shown
        if not 0 <= ply <= len(self._moves):
            raise IndexError(f"ply {ply} out of range 0..{len(self._moves)}")
        board = self._root.copy(stack=False)
        for move in self._moves[:ply]:
            board.push(move)
        return board

    def go(self, ply: int) -> int:
        """Show the position after `ply` moves, clamped to 0..live; returns the shown ply."""
        self._shown = max(0, min(ply, len(self._moves)))
        return self._shown

    def go_live(self) -> int:
        return self.go(len(self._moves))

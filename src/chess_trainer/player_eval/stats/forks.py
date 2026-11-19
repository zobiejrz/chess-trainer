"""Forks: a move after which the moved piece attacks two or more enemy pieces. SPEC.md §13.10.

Purely geometric: whether the fork is worth playing is left to the engine (`tactics.tally_tactic`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from chess_trainer import chesscore
from chess_trainer.player_eval.stats.tactics import GameTactics, tally_tactic


def forked_piece_type(board: chesscore.Board, move: chesscore.Move) -> chesscore.PieceType | None:
    """The moving piece's type if `move` (legal in `board`) creates a fork, else `None`.
    Leaves `board` unchanged."""
    piece = board.piece_at(move.from_square)
    if piece is None:
        return None
    board.push(move)
    try:
        # the enemy pieces it attacks, as one mask (not a read per square)
        attacked = board.attacks_mask(move.to_square) & board.occupied_co[not piece.color]
        return piece.piece_type if chesscore.popcount(attacked) >= 2 else None
    finally:
        board.pop()


def analyze_forks(games_analysis: Sequence[GameTactics]) -> tuple[Counter[str], Counter[str]]:
    """Found and missed forks per piece name."""
    return tally_tactic(games_analysis, forked_piece_type)

"""Forks: a move after which the moved piece attacks two or more enemy pieces. SPEC.md §13.10.

Ported from the report notebook's `chess_report/forks.py`. Purely geometric: whether the fork
is worth playing is left to the engine (`tactics.tally_tactic`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

import chess

from chess_puzzle_trainer.player_eval.stats.tactics import GameTactics, tally_tactic


def forked_piece_type(board: chess.Board, move: chess.Move) -> chess.PieceType | None:
    """The moving piece's type if `move` (legal in `board`) creates a fork, else `None`.
    Leaves `board` unchanged."""
    piece = board.piece_at(move.from_square)
    if piece is None:
        return None
    board.push(move)
    try:
        attacked_enemy_count = sum(
            1
            for square in board.attacks(move.to_square)
            if (target := board.piece_at(square)) and target.color != piece.color
        )
        return piece.piece_type if attacked_enemy_count >= 2 else None
    finally:
        board.pop()


def analyze_forks(games_analysis: Sequence[GameTactics]) -> tuple[Counter[str], Counter[str]]:
    """Found and missed forks per piece name."""
    return tally_tactic(games_analysis, forked_piece_type)

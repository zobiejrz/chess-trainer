"""Skewers: a sliding piece attacks an enemy piece with a no-more-valuable enemy piece behind
it on the same line. See SPEC.md §13.10.

The pin's shape with the roles flipped: the front piece is attacked and worth at least as much as
the one behind, so it must move and expose it. The front piece may be the king (a skewering check);
the back piece may not (that is a pin).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Sequence

from chess_trainer import chesscore
from chess_trainer.player_eval.stats.tactics import GameTactics, tally_tactic

PIECE_VALUES = {
    chesscore.PAWN: 1,
    chesscore.KNIGHT: 3,
    chesscore.BISHOP: 3,
    chesscore.ROOK: 5,
    chesscore.QUEEN: 9,
    chesscore.KING: 1000,  # always forced to move, so it outranks any back piece
}

DIAGONAL_DIRECTIONS = ((1, 1), (1, -1), (-1, 1), (-1, -1))
ORTHOGONAL_DIRECTIONS = ((1, 0), (-1, 0), (0, 1), (0, -1))
SLIDING_PIECE_DIRECTIONS = {
    chesscore.BISHOP: DIAGONAL_DIRECTIONS,
    chesscore.ROOK: ORTHOGONAL_DIRECTIONS,
    chesscore.QUEEN: DIAGONAL_DIRECTIONS + ORTHOGONAL_DIRECTIONS,
}


def _squares_along_ray(square: chesscore.Square, file_delta: int, rank_delta: int) -> Iterator[int]:
    file_index = chesscore.square_file(square)
    rank_index = chesscore.square_rank(square)
    while True:
        file_index += file_delta
        rank_index += rank_delta
        if not (0 <= file_index <= 7 and 0 <= rank_index <= 7):
            return
        yield chesscore.square(file_index, rank_index)


def skewered_piece_type(board: chesscore.Board, move: chesscore.Move) -> chesscore.PieceType | None:
    """The moving piece's type if `move` (legal in `board`) creates a skewer, else `None`.
    Leaves `board` unchanged. Only bishops, rooks and queens can skewer."""
    piece = board.piece_at(move.from_square)
    if piece is None:
        return None
    directions = SLIDING_PIECE_DIRECTIONS.get(piece.piece_type)
    if directions is None:
        return None

    board.push(move)
    try:
        occupied = board.occupied  # read once: only occupied squares are looked at
        for file_delta, rank_delta in directions:
            front_piece = None
            for square in _squares_along_ray(move.to_square, file_delta, rank_delta):
                if not occupied >> square & 1:
                    continue
                occupant = board.piece_at(square)
                if occupant is None:
                    continue

                if front_piece is None:
                    if occupant.color == piece.color:
                        break  # own piece blocks the ray
                    front_piece = occupant
                    continue

                # the second occupied square: the possible target behind the front piece
                if (
                    occupant.color != piece.color
                    and occupant.piece_type != chesscore.KING
                    and PIECE_VALUES[front_piece.piece_type] >= PIECE_VALUES[occupant.piece_type]
                ):
                    return piece.piece_type
                break

        return None
    finally:
        board.pop()


def analyze_skewers(games_analysis: Sequence[GameTactics]) -> tuple[Counter[str], Counter[str]]:
    """Found and missed skewers per piece name."""
    return tally_tactic(games_analysis, skewered_piece_type)

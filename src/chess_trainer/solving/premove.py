"""Premove candidates: moves queued while it is the opponent's turn. See SPEC.md §7 rule 3a.

A premove is chosen before the opponent has moved, so its legality is unknown until the turn
passes. Candidates are therefore every square the piece could reach by its movement pattern on
an empty board (lichess style): pawn pushes and both diagonals, knight and king jumps, castling
while the king keeps its rights, and full sliding rays. Squares held by the user's own pieces
are included (the opponent may capture there first). Whether the premove is legal is decided
only when it is executed, with `chesscore.Board.is_legal`.
"""

from __future__ import annotations

from chess_trainer import chesscore


def premove_targets(board: chesscore.Board, square: chesscore.Square) -> list[chesscore.Move]:
    """Premove candidates for the piece on `square` (any colour); `[]` for an empty square.

    A pawn reaching the last rank yields one move per promotion piece.
    """
    piece = board.piece_at(square)
    if piece is None:
        return []
    color = piece.color
    targets = _reach(board, square, piece)
    moves: list[chesscore.Move] = []
    last_rank = chesscore.BB_RANK_8 if color == chesscore.WHITE else chesscore.BB_RANK_1
    for target in chesscore.scan_forward(targets & ~chesscore.BB_SQUARES[square]):
        if piece.piece_type == chesscore.PAWN and chesscore.BB_SQUARES[target] & last_rank:
            moves.extend(
                chesscore.Move(square, target, promotion)
                for promotion in (
                    chesscore.QUEEN,
                    chesscore.KNIGHT,
                    chesscore.ROOK,
                    chesscore.BISHOP,
                )
            )
        else:
            moves.append(chesscore.Move(square, target))
    return moves


def _reach(
    board: chesscore.Board, square: chesscore.Square, piece: chesscore.Piece
) -> chesscore.Bitboard:
    color = piece.color
    if piece.piece_type == chesscore.PAWN:
        step = 8 if color == chesscore.WHITE else -8
        reach = chesscore.BB_PAWN_ATTACKS[color][square]
        one = square + step
        if 0 <= one < 64:
            reach |= chesscore.BB_SQUARES[one]
        start_rank = 1 if color == chesscore.WHITE else 6
        if chesscore.square_rank(square) == start_rank:
            reach |= chesscore.BB_SQUARES[square + 2 * step]
        return reach
    if piece.piece_type == chesscore.KNIGHT:
        return chesscore.BB_KNIGHT_ATTACKS[square]
    if piece.piece_type == chesscore.KING:
        reach = chesscore.BB_KING_ATTACKS[square]
        home = chesscore.E1 if color == chesscore.WHITE else chesscore.E8
        if square == home:
            if board.has_kingside_castling_rights(color):
                reach |= chesscore.BB_SQUARES[home + 2]
            if board.has_queenside_castling_rights(color):
                reach |= chesscore.BB_SQUARES[home - 2]
        return reach
    reach = chesscore.BB_EMPTY
    if piece.piece_type in (chesscore.BISHOP, chesscore.QUEEN):
        reach |= chesscore.BB_DIAG_ATTACKS[square][0]
    if piece.piece_type in (chesscore.ROOK, chesscore.QUEEN):
        reach |= chesscore.BB_RANK_ATTACKS[square][0] | chesscore.BB_FILE_ATTACKS[square][0]
    return reach

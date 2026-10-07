"""Premove candidates: moves queued while it is the opponent's turn. See SPEC.md §7 rule 3a.

A premove is chosen before the opponent has moved, so its legality is unknown until the turn
passes. Candidates are therefore every square the piece could reach by its movement pattern on
an empty board (lichess style): pawn pushes and both diagonals, knight and king jumps, castling
while the king keeps its rights, and full sliding rays. Squares held by the user's own pieces
are included (the opponent may capture there first). Whether the premove is legal is decided
only when it is executed, with `chess.Board.is_legal`.
"""

from __future__ import annotations

import chess


def premove_targets(board: chess.Board, square: chess.Square) -> list[chess.Move]:
    """Premove candidates for the piece on `square` (any colour); `[]` for an empty square.

    A pawn reaching the last rank yields one move per promotion piece.
    """
    piece = board.piece_at(square)
    if piece is None:
        return []
    color = piece.color
    targets = _reach(board, square, piece)
    moves: list[chess.Move] = []
    last_rank = chess.BB_RANK_8 if color == chess.WHITE else chess.BB_RANK_1
    for target in chess.scan_forward(targets & ~chess.BB_SQUARES[square]):
        if piece.piece_type == chess.PAWN and chess.BB_SQUARES[target] & last_rank:
            moves.extend(
                chess.Move(square, target, promotion)
                for promotion in (chess.QUEEN, chess.KNIGHT, chess.ROOK, chess.BISHOP)
            )
        else:
            moves.append(chess.Move(square, target))
    return moves


def _reach(board: chess.Board, square: chess.Square, piece: chess.Piece) -> chess.Bitboard:
    color = piece.color
    if piece.piece_type == chess.PAWN:
        step = 8 if color == chess.WHITE else -8
        reach = chess.BB_PAWN_ATTACKS[color][square]
        one = square + step
        if 0 <= one < 64:
            reach |= chess.BB_SQUARES[one]
        start_rank = 1 if color == chess.WHITE else 6
        if chess.square_rank(square) == start_rank:
            reach |= chess.BB_SQUARES[square + 2 * step]
        return reach
    if piece.piece_type == chess.KNIGHT:
        return chess.BB_KNIGHT_ATTACKS[square]
    if piece.piece_type == chess.KING:
        reach = chess.BB_KING_ATTACKS[square]
        home = chess.E1 if color == chess.WHITE else chess.E8
        if square == home:
            if board.has_kingside_castling_rights(color):
                reach |= chess.BB_SQUARES[home + 2]
            if board.has_queenside_castling_rights(color):
                reach |= chess.BB_SQUARES[home - 2]
        return reach
    reach = chess.BB_EMPTY
    if piece.piece_type in (chess.BISHOP, chess.QUEEN):
        reach |= chess.BB_DIAG_ATTACKS[square][0]
    if piece.piece_type in (chess.ROOK, chess.QUEEN):
        reach |= chess.BB_RANK_ATTACKS[square][0] | chess.BB_FILE_ATTACKS[square][0]
    return reach

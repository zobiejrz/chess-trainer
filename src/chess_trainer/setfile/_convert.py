"""Boards and moves as the decoded-set cache's integers (SPEC §4.2, native DESIGN §5.4 row 2).

`storage.set_cache` stores puzzles in this form: a board as `chesscore.Board.to_raw()`'s 14
integers, a move as its packed int without drops (standard chess). They live here because
`storage` imports `setfile`.
"""

from __future__ import annotations

from typing import Any

from chess_trainer import chesscore

_BITBOARD = (1 << 64) - 1
_NO_SQUARE = -1


def board_to_json(board: chesscore.Board) -> list[int]:
    """The board's state as integers: piece and colour bitboards, promoted pieces, side to
    move, castling rights, en passant square (-1: none) and clocks."""
    return list(board.to_raw())


def board_from_json(values: Any) -> chesscore.Board:
    """`board_to_json`'s board; `ValueError` unless the values are a consistent board (each
    square holds at most one piece, the pieces are exactly the coloured squares)."""
    if not isinstance(values, list) or len(values) != 14 or not all(type(v) is int for v in values):
        raise ValueError("not a cached board")
    pawns, knights, bishops, rooks, queens, kings, white, black, promoted = values[:9]
    turn, castling, ep, halfmove, fullmove = values[9:]
    pieces = (pawns, knights, bishops, rooks, queens, kings)
    if not all(0 <= mask <= _BITBOARD for mask in (*pieces, white, black, promoted)):
        raise ValueError("bitboard out of range")
    if sum(mask.bit_count() for mask in pieces) != (white | black).bit_count() or white & black:
        raise ValueError("pieces overlap")
    if pawns | knights | bishops | rooks | queens | kings != white | black:
        raise ValueError("pieces and colours differ")
    if turn not in (0, 1) or not 0 <= castling <= _BITBOARD or not _NO_SQUARE <= ep < 64:
        raise ValueError("bad board state")
    if halfmove < 0 or fullmove < 1:
        raise ValueError("bad clocks")
    return chesscore.Board.from_raw(values)


def move_to_json(move: chesscore.Move) -> int:
    """`from | to << 6 | promotion << 12` (no drops: standard chess)."""
    return move.from_square | move.to_square << 6 | (move.promotion or 0) << 12


def move_from_json(value: Any) -> chesscore.Move:
    if type(value) is not int or not 0 <= value < 7 << 12:
        raise ValueError(f"not a cached move: {value!r}")
    promotion = value >> 12
    if promotion in (chesscore.PAWN, chesscore.KING):
        raise ValueError(f"cannot promote to piece type {promotion}")
    return chesscore.Move.from_packed(value)

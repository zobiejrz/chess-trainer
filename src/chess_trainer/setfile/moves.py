"""Move encoding as an index into the sorted legal moves. See SPEC.md §3.6."""

from __future__ import annotations

from chess_trainer import chesscore
from chess_trainer.setfile.errors import SetFileError


def _sort_key(move: chesscore.Move) -> tuple[int, int, int]:
    return (move.from_square, move.to_square, move.promotion or 0)


def sorted_legal_moves(board: chesscore.Board) -> list[chesscore.Move]:
    """Legal moves of `board` in canonical order."""
    return sorted(board.legal_moves, key=_sort_key)


def encode_move(board: chesscore.Board, move: chesscore.Move) -> int:
    """Index of `move` in `sorted_legal_moves(board)`; raises `SetFileError` if illegal."""
    try:
        return sorted_legal_moves(board).index(move)
    except ValueError:
        raise SetFileError(f"illegal move {move.uci()} in {board.fen()}") from None


def decode_move(board: chesscore.Board, index: int) -> chesscore.Move:
    """Move at `index` of `sorted_legal_moves(board)`; raises `SetFileError` if out of range."""
    moves = sorted_legal_moves(board)
    if not 0 <= index < len(moves):
        raise SetFileError(f"move index {index} out of range ({len(moves)} legal) in {board.fen()}")
    return moves[index]

"""Synthesise a setup move for puzzles given only as the position to solve. See SPEC.md §10.2."""

from __future__ import annotations

from collections.abc import Iterator

import chess

from chess_puzzle_trainer.setfile import encode_position

# Lower is preferred: piece moves read as ordinary manoeuvres, king moves least natural.
_PIECE_PREFERENCE = {
    chess.KNIGHT: 0,
    chess.BISHOP: 1,
    chess.ROOK: 2,
    chess.QUEEN: 3,
    chess.PAWN: 4,
    chess.KING: 5,
}


class NoSetupMoveError(ValueError):
    """No quiet opponent move can lead to the given position."""


def _origins(board: chess.Board, to: chess.Square, piece: chess.Piece) -> Iterator[chess.Square]:
    """Empty squares from which `piece` could have made a quiet move to `to`."""
    if piece.piece_type != chess.PAWN:
        yield from chess.SquareSet(board.attacks_mask(to) & ~board.occupied)
        return
    step = -8 if piece.color == chess.WHITE else 8
    one = to + step
    if board.piece_at(one) is not None:
        return
    yield one
    double_push_rank = 3 if piece.color == chess.WHITE else 4
    if chess.square_rank(to) == double_push_rank and board.piece_at(one + step) is None:
        yield one + step


def synthesize_setup(position: chess.Board) -> tuple[chess.Board, chess.Move]:
    """Return `(pre_setup, setup_move)` such that playing the move reaches `position`.

    Only quiet (non-capture, non-promotion, non-castling) moves are considered, so no
    material is invented. Among the candidates the choice is deterministic: prefer a
    pre-setup position where the mover is not in check, then by piece (N, B, R, Q, P, K),
    then the shortest move, then square numbers. Raises `NoSetupMoveError` if none exists.
    """
    target = encode_position(position)
    mover = not position.turn
    best: tuple[tuple[bool, int, int, int, int], chess.Board, chess.Move] | None = None
    for to in chess.SquareSet(position.occupied_co[mover]):
        piece = position.piece_at(to)
        assert piece is not None
        for origin in _origins(position, to, piece):
            pre = position.copy(stack=False)
            pre.remove_piece_at(to)
            pre.set_piece_at(origin, piece)
            pre.turn = mover
            pre.ep_square = None
            pre.halfmove_clock = 0
            pre.fullmove_number = 1
            move = chess.Move(origin, to)
            if not pre.is_valid() or not pre.is_legal(move):
                continue
            after = pre.copy(stack=False)
            after.push(move)
            if encode_position(after) != target:  # e.g. castling rights or en passant differ
                continue
            key = (
                pre.is_check(),
                _PIECE_PREFERENCE[piece.piece_type],
                chess.square_distance(origin, to),
                origin,
                to,
            )
            if best is None or key < best[0]:
                best = (key, pre, move)
    if best is None:
        raise NoSetupMoveError(f"no quiet setup move leads to {position.fen()}")
    return best[1], best[2]

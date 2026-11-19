"""Temporary adapters between python-chess and the native chess core (native DESIGN §9.3), while
the app moves over card by card. The only module that imports both `chess` and
`chess_trainer.chesscore`; card 11 deletes it.

Every call site carries `# bridge: removed by card NN`, so
`grep -rn "_chess_bridge\\|bridge: removed" src tests scripts` lists them all. Colours, squares,
piece types and bitboards are the same ints on both sides and are never converted.
"""

from __future__ import annotations

from collections.abc import Iterable

import chess
import chess.pgn

from chess_trainer import chesscore


def _raw(board: chess.Board) -> tuple[int, ...]:
    """The 14 integers of `chesscore.Board.from_raw` (the decoded-set cache's form)."""
    return (
        board.pawns,
        board.knights,
        board.bishops,
        board.rooks,
        board.queens,
        board.kings,
        board.occupied_co[chess.WHITE],
        board.occupied_co[chess.BLACK],
        board.promoted,
        int(board.turn),
        board.castling_rights,
        -1 if board.ep_square is None else board.ep_square,
        board.halfmove_clock,
        board.fullmove_number,
    )


def _from_raw(raw: tuple[int, ...]) -> chess.Board:
    pawns, knights, bishops, rooks, queens, kings, white, black, promoted = raw[:9]
    turn, castling, ep, halfmove, fullmove = raw[9:]
    board = chess.Board.empty()
    board.pawns, board.knights, board.bishops = pawns, knights, bishops
    board.rooks, board.queens, board.kings = rooks, queens, kings
    board.occupied_co[chess.WHITE], board.occupied_co[chess.BLACK] = white, black
    board.occupied = white | black
    board.promoted = promoted
    board.turn = bool(turn)
    board.castling_rights = castling
    board.ep_square = None if ep == -1 else ep
    board.halfmove_clock, board.fullmove_number = halfmove, fullmove
    return board


def board_to_native(board: chess.Board) -> chesscore.Board:
    """The same board: its root position exactly (unclean castling rights, promoted marks and
    the en passant square as set included), then its move stack replayed, so repetition
    history survives. `ValueError` for a Chess960 board, which the core does not play."""
    if board.chess960:
        raise ValueError("the native core plays standard chess only")
    native = chesscore.Board.from_raw(_raw(board.root()))
    for move in board.move_stack:
        native.push(move_to_native(move))
    return native


def board_from_native(board: chesscore.Board) -> chess.Board:
    """The same board as python-chess's, the move stack replayed on its root position."""
    stack = board.move_stack
    root = board.copy()
    for _ in stack:
        root.pop()
    result = _from_raw(root.to_raw())
    for move in stack:
        result.push(move_from_native(move))
    return result


def move_to_native(move: chess.Move) -> chesscore.Move:
    """From, to, promotion and drop; the null move stays the null move."""
    return chesscore.Move(move.from_square, move.to_square, move.promotion, move.drop)


def move_from_native(move: chesscore.Move) -> chess.Move:
    return chess.Move(move.from_square, move.to_square, move.promotion, move.drop)


def moves_to_native(moves: Iterable[chess.Move]) -> tuple[chesscore.Move, ...]:
    return tuple(move_to_native(move) for move in moves)


def moves_from_native(moves: Iterable[chesscore.Move]) -> tuple[chess.Move, ...]:
    return tuple(move_from_native(move) for move in moves)


def mainline_to_native(
    game: chess.pgn.Game,
) -> tuple[chesscore.Board, tuple[chesscore.Move, ...]]:
    """A game's starting board (`game.board()`, which raises `ValueError` for a bad `FEN`
    header) and its mainline moves."""
    return board_to_native(game.board()), moves_to_native(game.mainline_moves())

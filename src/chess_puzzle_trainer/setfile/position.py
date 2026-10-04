"""Canonical position encoding. See SPEC.md §3.5."""

from __future__ import annotations

import chess

from chess_puzzle_trainer.setfile.binary import Reader
from chess_puzzle_trainer.setfile.errors import SetFileError

# State byte castling bits, in bit order 1..4.
_CASTLING_ROOKS = (chess.H1, chess.A1, chess.H8, chess.A8)
_VALID_CODES = frozenset(range(1, 7)) | frozenset(range(9, 15))


def piece_code(piece: chess.Piece) -> int:
    return piece.piece_type | (0 if piece.color == chess.WHITE else 8)


def en_passant_candidates(board: chess.Board) -> list[chess.Square]:
    """En passant candidate squares (the *skipped* squares), in ascending file order."""
    us = board.turn
    them = not us
    if us == chess.WHITE:
        pawn_rank, skipped_rank, origin_rank = 4, 5, 6
    else:
        pawn_rank, skipped_rank, origin_rank = 3, 2, 1
    our_pawns = board.pieces_mask(chess.PAWN, us)
    their_pawns = board.pieces_mask(chess.PAWN, them)
    candidates = []
    for file in range(8):
        if not their_pawns & chess.BB_SQUARES[chess.square(file, pawn_rank)]:
            continue
        skipped = chess.square(file, skipped_rank)
        origin = chess.square(file, origin_rank)
        if board.occupied & (chess.BB_SQUARES[skipped] | chess.BB_SQUARES[origin]):
            continue
        neighbours = [f for f in (file - 1, file + 1) if 0 <= f < 8]
        if any(our_pawns & chess.BB_SQUARES[chess.square(f, pawn_rank)] for f in neighbours):
            candidates.append(skipped)
    return candidates


def normalize_board(board: chess.Board) -> chess.Board:
    """Copy `board` without move stack, with clean castling rights and clocks reset.

    The result compares equal (`==`) to `decode_position(encode_position(result))`.
    """
    result = board.copy(stack=False)
    result.castling_rights = result.clean_castling_rights()
    if result.ep_square is not None and not result.has_pseudo_legal_en_passant():
        result.ep_square = None
    result.halfmove_clock = 0
    result.fullmove_number = 1
    return result


def encode_position(board: chess.Board) -> bytes:
    """Encode `board`; raises `SetFileError` if it is not a valid standard-chess position."""
    if type(board) is not chess.Board or board.chess960:
        raise SetFileError("only standard chess positions can be encoded")
    if not board.is_valid():
        raise SetFileError(f"invalid position: {board.fen()} ({board.status()!r})")

    out = bytearray(board.occupied.to_bytes(8, "little"))
    pieces = board.piece_map()
    nibbles = [piece_code(pieces[square]) for square in chess.SquareSet(board.occupied)]
    if len(nibbles) % 2:
        nibbles.append(0)
    out += bytes(lo | (hi << 4) for lo, hi in zip(nibbles[::2], nibbles[1::2], strict=True))

    state = 0 if board.turn == chess.WHITE else 1
    for bit, rook in enumerate(_CASTLING_ROOKS, start=1):
        if board.castling_rights & chess.BB_SQUARES[rook]:
            state |= 1 << bit
    if board.ep_square is not None and board.has_pseudo_legal_en_passant():
        candidates = en_passant_candidates(board)
        if board.ep_square not in candidates:
            raise SetFileError(f"en passant square is not a candidate: {board.fen()}")
        state |= (candidates.index(board.ep_square) + 1) << 5
    out.append(state)
    return bytes(out)


def read_position(reader: Reader) -> chess.Board:
    """Read and fully validate one encoded position."""
    occupancy = reader.u64le()
    squares = list(chess.SquareSet(occupancy))
    packed = reader.take((len(squares) + 1) // 2)
    codes = [nibble for byte in packed for nibble in (byte & 0x0F, byte >> 4)]
    if len(squares) % 2 and codes.pop() != 0:
        raise SetFileError("non-zero padding nibble in position")

    board = chess.Board(None)
    for square, code in zip(squares, codes, strict=True):
        if code not in _VALID_CODES:
            raise SetFileError(f"invalid piece code {code} on {chess.square_name(square)}")
        board.set_piece_at(square, chess.Piece(code & 7, chess.BLACK if code & 8 else chess.WHITE))

    state = reader.u8()
    board.turn = chess.BLACK if state & 1 else chess.WHITE
    board.castling_rights = chess.BB_EMPTY
    for bit, rook in enumerate(_CASTLING_ROOKS, start=1):
        if state & (1 << bit):
            board.castling_rights |= chess.BB_SQUARES[rook]
    if board.castling_rights != board.clean_castling_rights():
        raise SetFileError(f"castling rights are not clean: {board.fen()}")
    ep_index = state >> 5
    if ep_index:
        candidates = en_passant_candidates(board)
        if ep_index > len(candidates):
            raise SetFileError(f"en passant index {ep_index} out of range: {board.fen()}")
        board.ep_square = candidates[ep_index - 1]
    if not board.is_valid():
        raise SetFileError(f"invalid position: {board.fen()} ({board.status()!r})")
    return board


def decode_position(data: bytes) -> chess.Board:
    """Decode a position that occupies all of `data`."""
    reader = Reader(data)
    board = read_position(reader)
    if reader.remaining:
        raise SetFileError("trailing bytes after position")
    return board

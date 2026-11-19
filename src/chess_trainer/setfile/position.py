"""Canonical position encoding. See SPEC.md §3.5."""

from __future__ import annotations

from chess_trainer import chesscore
from chess_trainer.setfile.binary import Reader
from chess_trainer.setfile.errors import SetFileError

# State byte castling bits, in bit order 1..4.
_CASTLING_ROOKS = (chesscore.H1, chesscore.A1, chesscore.H8, chesscore.A8)
_VALID_CODES = frozenset(range(1, 7)) | frozenset(range(9, 15))
_NO_SQUARE = -1


def piece_code(piece: chesscore.Piece) -> int:
    return piece.piece_type | (0 if piece.color == chesscore.WHITE else 8)


def en_passant_candidates(board: chesscore.Board) -> list[chesscore.Square]:
    """En passant candidate squares (the *skipped* squares), in ascending file order."""
    pawns, _, _, _, _, _, white, black, _, turn = board.to_raw()[:10]
    return _candidates(bool(turn), pawns & white, pawns & black, white | black)


def _candidates(
    us: chesscore.Color,
    white_pawns: chesscore.Bitboard,
    black_pawns: chesscore.Bitboard,
    occupied: chesscore.Bitboard,
) -> list[chesscore.Square]:
    if us == chesscore.WHITE:
        pawn_rank, skipped_rank, origin_rank = 4, 5, 6
        our_pawns, their_pawns = white_pawns, black_pawns
    else:
        pawn_rank, skipped_rank, origin_rank = 3, 2, 1
        our_pawns, their_pawns = black_pawns, white_pawns
    candidates = []
    for file in range(8):
        if not their_pawns & chesscore.BB_SQUARES[chesscore.square(file, pawn_rank)]:
            continue
        skipped = chesscore.square(file, skipped_rank)
        origin = chesscore.square(file, origin_rank)
        if occupied & (chesscore.BB_SQUARES[skipped] | chesscore.BB_SQUARES[origin]):
            continue
        neighbours = [f for f in (file - 1, file + 1) if 0 <= f < 8]
        if any(
            our_pawns & chesscore.BB_SQUARES[chesscore.square(f, pawn_rank)] for f in neighbours
        ):
            candidates.append(skipped)
    return candidates


def normalize_board(board: chesscore.Board) -> chesscore.Board:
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


def encode_position(board: chesscore.Board) -> bytes:
    """Encode `board`; raises `SetFileError` if it is not a valid standard-chess position."""
    if type(board) is not chesscore.Board:
        raise SetFileError("only standard chess positions can be encoded")
    if not board.is_valid():
        raise SetFileError(f"invalid position: {board.fen()} ({board.status()!r})")

    pawns, _, _, _, _, _, white, black, _, turn, castling, ep = board.to_raw()[:12]
    occupied = white | black
    out = bytearray(occupied.to_bytes(8, "little"))
    pieces = board.piece_map()
    nibbles = [piece_code(pieces[square]) for square in chesscore.scan_forward(occupied)]
    if len(nibbles) % 2:
        nibbles.append(0)
    out += bytes(lo | (hi << 4) for lo, hi in zip(nibbles[::2], nibbles[1::2], strict=True))

    state = 0 if turn else 1
    for bit, rook in enumerate(_CASTLING_ROOKS, start=1):
        if castling & chesscore.BB_SQUARES[rook]:
            state |= 1 << bit
    if ep != _NO_SQUARE and board.has_pseudo_legal_en_passant():
        candidates = _candidates(bool(turn), pawns & white, pawns & black, occupied)
        if ep not in candidates:
            raise SetFileError(f"en passant square is not a candidate: {board.fen()}")
        state |= (candidates.index(ep) + 1) << 5
    out.append(state)
    return bytes(out)


def read_position(reader: Reader) -> chesscore.Board:
    """Read and fully validate one encoded position."""
    occupancy = reader.u64le()
    squares = list(chesscore.scan_forward(occupancy))
    packed = reader.take((len(squares) + 1) // 2)
    codes = [nibble for byte in packed for nibble in (byte & 0x0F, byte >> 4)]
    if len(squares) % 2 and codes.pop() != 0:
        raise SetFileError("non-zero padding nibble in position")

    by_type = [0] * 7  # by piece type, index 0 unused
    white = black = 0
    for square, code in zip(squares, codes, strict=True):
        if code not in _VALID_CODES:
            raise SetFileError(f"invalid piece code {code} on {chesscore.square_name(square)}")
        mask = chesscore.BB_SQUARES[square]
        by_type[code & 7] |= mask
        if code & 8:
            black |= mask
        else:
            white |= mask

    state = reader.u8()
    castling = chesscore.BB_EMPTY
    for bit, rook in enumerate(_CASTLING_ROOKS, start=1):
        if state & (1 << bit):
            castling |= chesscore.BB_SQUARES[rook]
    turn = 0 if state & 1 else 1
    board = chesscore.Board.from_raw((*by_type[1:], white, black, 0, turn, castling, -1, 0, 1))
    if board.castling_rights != board.clean_castling_rights():
        raise SetFileError(f"castling rights are not clean: {board.fen()}")
    ep_index = state >> 5
    if ep_index:
        candidates = _candidates(bool(turn), by_type[1] & white, by_type[1] & black, white | black)
        if ep_index > len(candidates):
            raise SetFileError(f"en passant index {ep_index} out of range: {board.fen()}")
        board.ep_square = candidates[ep_index - 1]
    if not board.is_valid():
        raise SetFileError(f"invalid position: {board.fen()} ({board.status()!r})")
    return board


def decode_position(data: bytes) -> chesscore.Board:
    """Decode a position that occupies all of `data`."""
    reader = Reader(data)
    board = read_position(reader)
    if reader.remaining:
        raise SetFileError("trailing bytes after position")
    return board

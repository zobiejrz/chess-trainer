"""Colours, piece types, squares, bitboards and their tables, `Move`, `Piece`, `SquareSet` and
`Status` with python-chess's names and values (native DESIGN §9.4, §11.10). Plain Python values
and classes: cheap to build, hashable, no boundary crossing except where noted.

`Move` and `Piece` are immutable and interned: each value exists once, built on first use, so
the board can hand out the legal moves as packed ints and turn each into its `Move` with one
dictionary lookup.
"""

from __future__ import annotations

import enum
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, final

from chess_trainer import _chesscore
from chess_trainer.chesscore._guard import _native

type Color = bool
type PieceType = int
type Square = int
type Bitboard = int

WHITE: Final[Color] = True
BLACK: Final[Color] = False
COLORS: Final = (WHITE, BLACK)

PAWN, KNIGHT, BISHOP, ROOK, QUEEN, KING = range(1, 7)
PIECE_TYPES: Final = range(PAWN, KING + 1)
PIECE_SYMBOLS: Final = (None, "p", "n", "b", "r", "q", "k")
PIECE_NAMES: Final = (None, "pawn", "knight", "bishop", "rook", "queen", "king")

FILE_NAMES: Final = ("a", "b", "c", "d", "e", "f", "g", "h")
RANK_NAMES: Final = ("1", "2", "3", "4", "5", "6", "7", "8")
STARTING_FEN: Final = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"

A1, B1, C1, D1, E1, F1, G1, H1 = range(0, 8)
A2, B2, C2, D2, E2, F2, G2, H2 = range(8, 16)
A3, B3, C3, D3, E3, F3, G3, H3 = range(16, 24)
A4, B4, C4, D4, E4, F4, G4, H4 = range(24, 32)
A5, B5, C5, D5, E5, F5, G5, H5 = range(32, 40)
A6, B6, C6, D6, E6, F6, G6, H6 = range(40, 48)
A7, B7, C7, D7, E7, F7, G7, H7 = range(48, 56)
A8, B8, C8, D8, E8, F8, G8, H8 = range(56, 64)
SQUARES: Final = range(64)
SQUARE_NAMES: Final = tuple(f + r for r in RANK_NAMES for f in FILE_NAMES)
_SQUARE_NUMBERS: Final = {name: square for square, name in enumerate(SQUARE_NAMES)}


def square(file_index: int, rank_index: int) -> Square:
    return rank_index * 8 + file_index


def square_file(square: Square) -> int:
    return square & 7


def square_rank(square: Square) -> int:
    return square >> 3


def square_name(square: Square) -> str:
    return SQUARE_NAMES[square]


def parse_square(name: str) -> Square:
    """The square named `name` (`e4`); `ValueError` for anything else."""
    try:
        return _SQUARE_NUMBERS[name]
    except KeyError:
        raise ValueError(f"invalid square name: {name!r}") from None


def square_distance(a: Square, b: Square) -> int:
    """The number of king steps from `a` to `b`."""
    return max(abs(square_file(a) - square_file(b)), abs(square_rank(a) - square_rank(b)))


def piece_symbol(piece_type: PieceType) -> str:
    """The lowercase letter (`p` … `k`)."""
    symbol = PIECE_SYMBOLS[piece_type] if 1 <= piece_type <= 6 else None
    if symbol is None:
        raise ValueError(f"piece type out of range: {piece_type!r}")
    return symbol


def piece_name(piece_type: PieceType) -> str:
    """`pawn` … `king`."""
    name = PIECE_NAMES[piece_type] if 1 <= piece_type <= 6 else None
    if name is None:
        raise ValueError(f"piece type out of range: {piece_type!r}")
    return name


# --- Bitboards ------------------------------------------------------------------------------

BB_EMPTY: Final[Bitboard] = 0
BB_ALL: Final[Bitboard] = (1 << 64) - 1
BB_SQUARES: Final = tuple(1 << square for square in SQUARES)
BB_A1: Final = BB_SQUARES[A1]
BB_H1: Final = BB_SQUARES[H1]
BB_A8: Final = BB_SQUARES[A8]
BB_H8: Final = BB_SQUARES[H8]
BB_RANK_1: Final[Bitboard] = 0xFF
BB_RANK_8: Final[Bitboard] = 0xFF << 56

_knight, _king, _black_pawn, _white_pawn, _diag, _rank, _file = _native(_chesscore.attack_tables)
BB_KNIGHT_ATTACKS: Final = tuple(_knight)
BB_KING_ATTACKS: Final = tuple(_king)
BB_PAWN_ATTACKS: Final = (tuple(_black_pawn), tuple(_white_pawn))
"""By colour, then square: the squares a pawn of that colour attacks."""


def _empty_board_rays(rays: list[Bitboard]) -> tuple[Mapping[Bitboard, Bitboard], ...]:
    return tuple(MappingProxyType({BB_EMPTY: ray}) for ray in rays)


BB_DIAG_ATTACKS: Final = _empty_board_rays(_diag)
BB_RANK_ATTACKS: Final = _empty_board_rays(_rank)
BB_FILE_ATTACKS: Final = _empty_board_rays(_file)
"""python-chess's slider tables hold the attacks for each occupancy of the slider's lines;
these hold the empty board's only (`BB_FILE_ATTACKS[square][0]`, all the app reads), and any
other key is a `KeyError`."""


def popcount(bb: Bitboard) -> int:
    return bb.bit_count()


def scan_forward(bb: Bitboard) -> Iterator[Square]:
    """The squares of `bb`, ascending."""
    return iter(_native(_chesscore.scan_forward, bb & BB_ALL))


def flip_vertical(bb: Bitboard) -> Bitboard:
    """Ranks reversed (a1 ↔ a8)."""
    return _native(_chesscore.flip_vertical, bb & BB_ALL)


def flip_horizontal(bb: Bitboard) -> Bitboard:
    """Files reversed (a1 ↔ h1)."""
    return _native(_chesscore.flip_horizontal, bb & BB_ALL)


def flip_diagonal(bb: Bitboard) -> Bitboard:
    """Mirrored at the a1-h8 diagonal (b1 ↔ a2)."""
    return _native(_chesscore.flip_diagonal, bb & BB_ALL)


def flip_anti_diagonal(bb: Bitboard) -> Bitboard:
    """Mirrored at the a8-h1 diagonal (a1 ↔ h8)."""
    return _native(_chesscore.flip_anti_diagonal, bb & BB_ALL)


# --- Moves ----------------------------------------------------------------------------------


@final
@dataclass(frozen=True, slots=True, init=False, eq=False, repr=False, match_args=False)
class Move:
    """A move: from and to square, an optional promotion and an optional drop (drops come
    only from UCI text and are never legal). `Move(0, 0)` is the null move, which is falsy
    and writes `0000`. Its packed int (`from | to << 6 | promotion << 12 | drop << 15`) is
    what crosses to the native board."""

    from_square: Square
    to_square: Square
    promotion: PieceType | None
    drop: PieceType | None
    _packed: int
    _uci: str

    def __new__(
        cls,
        from_square: Square,
        to_square: Square,
        promotion: PieceType | None = None,
        drop: PieceType | None = None,
    ) -> Move:
        if not (0 <= from_square < 64 and 0 <= to_square < 64):
            raise ValueError(f"square out of range: {from_square!r}, {to_square!r}")
        packed = from_square | to_square << 6
        if promotion is not None:
            if not 1 <= promotion <= 6:
                raise ValueError(f"piece type out of range: {promotion!r}")
            packed |= promotion << 12
        if drop is not None:
            if not 1 <= drop <= 6:
                raise ValueError(f"piece type out of range: {drop!r}")
            packed |= drop << 15
        return _MOVES[packed]

    @classmethod
    def from_uci(cls, uci: str) -> Move:
        """The move of UCI text (`e2e4`, `e7e8q`, `P@e4`, `0000`); `InvalidMoveError` with
        python-chess's message for anything else."""
        return _MOVES[_native(_chesscore.move_from_uci, uci)]

    @classmethod
    def null(cls) -> Move:
        return _MOVES[0]

    @classmethod
    def from_packed(cls, packed: int) -> Move:
        """The move of a packed int, the form the native codecs and the decoded-set cache use
        (`from | to << 6 | promotion << 12 | drop << 15`); `ValueError` for an int that does
        not unpack."""
        if type(packed) is not int or not 0 <= packed < _PACKED_LIMIT:
            raise ValueError(f"not a packed move: {packed!r}")
        if packed >> 12 & 7 > KING or packed >> 15 > KING:
            raise ValueError(f"not a packed move: {packed!r}")
        return _MOVES[packed]

    @property
    def packed(self) -> int:
        """`from | to << 6 | promotion << 12 | drop << 15` (0 for the null move)."""
        return self._packed

    def uci(self) -> str:
        return self._uci

    def __bool__(self) -> bool:
        return self._packed != 0

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Move):
            return self._packed == other._packed
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self._packed)

    def __str__(self) -> str:
        return self._uci

    def __repr__(self) -> str:
        return f"Move.from_uci({self._uci!r})"

    def __reduce__(self) -> tuple[type[Move], tuple[int, int, int | None, int | None]]:
        return Move, (self.from_square, self.to_square, self.promotion, self.drop)

    def __copy__(self) -> Move:
        return self

    def __deepcopy__(self, memo: object) -> Move:
        return self


def _new_move(packed: int) -> Move:
    move = object.__new__(Move)
    promotion, drop = packed >> 12 & 7, packed >> 15
    for name, value in (
        ("from_square", packed & 63),
        ("to_square", packed >> 6 & 63),
        ("promotion", promotion or None),
        ("drop", drop or None),
        ("_packed", packed),
        ("_uci", _native(_chesscore.move_uci, packed)),
    ):
        object.__setattr__(move, name, value)
    return move


class _Moves(dict[int, Move]):
    """Every `Move` by its packed int, built on first use."""

    def __missing__(self, packed: int) -> Move:
        move = self[packed] = _new_move(packed)
        return move


_MOVES: Final = _Moves()
_PACKED_LIMIT: Final = 1 << 18
"""The packed ints are below this: three 3-bit fields above the two squares' 12 bits."""


# --- Pieces ---------------------------------------------------------------------------------


@final
@dataclass(frozen=True, slots=True, init=False, eq=False, repr=False, match_args=False)
class Piece:
    """A piece type and colour. The native board names a piece by its code: the type plus 8
    for white."""

    piece_type: PieceType
    color: Color
    _code: int
    _symbol: str

    def __new__(cls, piece_type: PieceType, color: Color) -> Piece:
        if not 1 <= piece_type <= 6:
            raise ValueError(f"piece type out of range: {piece_type!r}")
        return _PIECES[piece_type | 8 if color else piece_type]

    @classmethod
    def from_symbol(cls, symbol: str) -> Piece:
        """The piece of a letter: uppercase white, lowercase black (`P`, `n`, …)."""
        try:
            return _BY_SYMBOL[symbol]
        except KeyError:
            raise ValueError(f"invalid piece symbol: {symbol!r}") from None

    def symbol(self) -> str:
        return self._symbol

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Piece):
            return self._code == other._code
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self._code)

    def __str__(self) -> str:
        return self._symbol

    def __repr__(self) -> str:
        return f"Piece.from_symbol({self._symbol!r})"

    def __reduce__(self) -> tuple[type[Piece], tuple[int, bool]]:
        return Piece, (self.piece_type, self.color)

    def __copy__(self) -> Piece:
        return self

    def __deepcopy__(self, memo: object) -> Piece:
        return self


def _new_piece(code: int) -> Piece:
    piece = object.__new__(Piece)
    piece_type, color = code & 7, bool(code & 8)
    symbol = piece_symbol(piece_type)
    for name, value in (
        ("piece_type", piece_type),
        ("color", color),
        ("_code", code),
        ("_symbol", symbol.upper() if color else symbol),
    ):
        object.__setattr__(piece, name, value)
    return piece


_PIECES: Final = {
    code: _new_piece(code) for color in (8, 0) for code in range(color | PAWN, color | KING + 1)
}
_BY_SYMBOL: Final = {piece.symbol(): piece for piece in _PIECES.values()}


# --- Square sets ----------------------------------------------------------------------------


@final
@dataclass(frozen=True, slots=True, init=False, eq=False, repr=False, match_args=False)
class SquareSet:
    """A set of squares as a bitboard: iterates ascending; immutable and hashable."""

    mask: Bitboard

    def __init__(self, squares: Bitboard | Iterable[Square] = BB_EMPTY) -> None:
        if isinstance(squares, int):
            mask = squares & BB_ALL
        else:
            mask = 0
            for square in squares:
                mask |= BB_SQUARES[square]
        object.__setattr__(self, "mask", mask)

    def __iter__(self) -> Iterator[Square]:
        return scan_forward(self.mask)

    def __len__(self) -> int:
        return self.mask.bit_count()

    def __contains__(self, square: object) -> bool:
        return isinstance(square, int) and 0 <= square < 64 and bool(self.mask >> square & 1)

    def __bool__(self) -> bool:
        return bool(self.mask)

    def __int__(self) -> int:
        return self.mask

    def __index__(self) -> int:
        return self.mask

    def __eq__(self, other: object) -> bool:
        if isinstance(other, SquareSet):
            return self.mask == other.mask
        if isinstance(other, int):
            return self.mask == other
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.mask)

    def __or__(self, other: SquareSet | Bitboard) -> SquareSet:
        return SquareSet(self.mask | int(other))

    def __and__(self, other: SquareSet | Bitboard) -> SquareSet:
        return SquareSet(self.mask & int(other))

    def __xor__(self, other: SquareSet | Bitboard) -> SquareSet:
        return SquareSet(self.mask ^ int(other))

    def __sub__(self, other: SquareSet | Bitboard) -> SquareSet:
        return SquareSet(self.mask & ~int(other))

    def __invert__(self) -> SquareSet:
        return SquareSet(~self.mask)

    def __repr__(self) -> str:
        return f"SquareSet({self.mask:#x})"


# --- Status ---------------------------------------------------------------------------------


class Status(enum.IntFlag):
    """What makes a position invalid, python-chess's names and bits in its order: their names
    and `repr` reach the UI (native DESIGN §5.4 row 13)."""

    VALID = 0
    NO_WHITE_KING = 1 << 0
    NO_BLACK_KING = 1 << 1
    TOO_MANY_KINGS = 1 << 2
    TOO_MANY_WHITE_PAWNS = 1 << 3
    TOO_MANY_BLACK_PAWNS = 1 << 4
    PAWNS_ON_BACKRANK = 1 << 5
    TOO_MANY_WHITE_PIECES = 1 << 6
    TOO_MANY_BLACK_PIECES = 1 << 7
    BAD_CASTLING_RIGHTS = 1 << 8
    INVALID_EP_SQUARE = 1 << 9
    OPPOSITE_CHECK = 1 << 10
    EMPTY = 1 << 11
    RACE_CHECK = 1 << 12
    RACE_OVER = 1 << 13
    RACE_MATERIAL = 1 << 14
    TOO_MANY_CHECKERS = 1 << 15
    IMPOSSIBLE_CHECK = 1 << 16


STATUS_VALID: Final = Status.VALID

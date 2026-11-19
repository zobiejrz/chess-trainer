"""`Board`: python-chess's board over the native one (native DESIGN §9.4, §11.10). Every call
goes through `_native`; moves cross as packed ints and come back as interned `Move`s, the legal
moves as one list per call."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from typing import Final, Literal, Self

from chess_trainer import _chesscore
from chess_trainer.chesscore._guard import _native
from chess_trainer.chesscore._types import (
    _MOVES,
    _PIECES,
    BB_ALL,
    BISHOP,
    KING,
    KNIGHT,
    PAWN,
    QUEEN,
    ROOK,
    STARTING_FEN,
    WHITE,
    Bitboard,
    Color,
    Move,
    Piece,
    PieceType,
    Square,
    SquareSet,
    Status,
    flip_anti_diagonal,
    flip_diagonal,
    flip_horizontal,
    flip_vertical,
)

type EnPassantMode = Literal["legal", "fen", "xfen"]
"""When `fen()` and `epd()` write the en passant square: only if a legal capture exists,
whenever it is set, or if a pseudo-legal capture exists."""

_EP_MODES: Final = {"legal": 0, "fen": 1, "xfen": 2}
_FLIPS: Final = (flip_vertical, flip_horizontal, flip_diagonal, flip_anti_diagonal)
"""The facade's own flips, which `transform` hands to the core whole (by index)."""

_move: Final = _MOVES.__getitem__


def _moves(packed: list[int]) -> Iterator[Move]:
    return map(_move, packed)


class LegalMoveGenerator:
    """`board.legal_moves`: iterates the legal moves in python-chess's order (one native call
    per iteration); `in` is `is_legal`, `count()` their number."""

    __slots__ = ("board",)

    def __init__(self, board: Board) -> None:
        self.board = board

    def __iter__(self) -> Iterator[Move]:
        return _moves(_native(self.board._board.legal_moves))

    def __contains__(self, move: object) -> bool:
        return isinstance(move, Move) and self.board.is_legal(move)

    def __bool__(self) -> bool:
        return _native(self.board._board.has_legal_moves)

    def count(self) -> int:
        return _native(self.board._board.count_legal_moves)

    def __repr__(self) -> str:
        return f"<LegalMoveGenerator ({len(list(self))} moves)>"


class Board:
    """A position with its move stack, python-chess's `Board` for standard chess.

    `Board(fen)` raises `ValueError` with python-chess's message for a FEN it refuses;
    `Board(None)` and `Board.empty()` have no pieces. Fields are properties over the native
    board: `occupied_co` (a tuple) and `move_stack` (a list) are fresh copies, and the piece
    bitboards are read-only (`from_raw` builds a board from them).
    """

    __slots__ = ("_board",)
    _board: _chesscore.Board

    def __init__(self, fen: str | None = STARTING_FEN) -> None:
        self._board = _native(_chesscore.Board, fen)

    @classmethod
    def empty(cls) -> Self:
        return cls(None)

    @classmethod
    def from_raw(cls, raw: Iterable[int]) -> Self:
        """The board of the decoded-set cache's 14 integers (SPEC §4.2): the six piece
        bitboards (pawns … kings), `occupied_co[WHITE]`, `occupied_co[BLACK]`, `promoted`,
        `turn` (0/1), `castling_rights`, `ep_square` (-1: none) and the clocks. `ValueError`
        unless they are one board: each square holds at most one piece, the pieces are the
        coloured squares, everything in range."""
        try:
            return cls._wrap(_native(_chesscore.Board.from_raw, list(raw)))
        except (OverflowError, TypeError) as error:
            raise ValueError(f"not a board: {error}") from None

    def to_raw(self) -> tuple[int, ...]:
        """`from_raw`'s 14 integers."""
        return tuple(_native(self._board.to_raw))

    @classmethod
    def _wrap(cls, native: _chesscore.Board) -> Self:
        board = cls.__new__(cls)
        board._board = native
        return board

    def copy(self, *, stack: bool | int = True) -> Self:
        """A copy with the whole move stack, none of it (`stack=False`) or its last `stack`
        moves."""
        keep = (None if stack else 0) if isinstance(stack, bool) else stack
        return self._wrap(_native(self._board.copy, keep))

    def __copy__(self) -> Self:
        return self.copy()

    def __deepcopy__(self, memo: object) -> Self:
        return self.copy()

    def __eq__(self, other: object) -> bool:
        """python-chess's `==`: the move stacks, unclean castling rights, an en passant square
        nobody can take and promoted marks do not count; the clocks do."""
        if isinstance(other, Board):
            return _native(self._board.board_eq, other._board)
        return NotImplemented

    __hash__ = None  # type: ignore[assignment]  # mutable, like python-chess's

    # --- Fields -----------------------------------------------------------------------------

    @property
    def turn(self) -> Color:
        return _native(self._board.turn)

    @turn.setter
    def turn(self, color: Color) -> None:
        _native(self._board.set_turn, bool(color))

    @property
    def castling_rights(self) -> Bitboard:
        """The rook squares that keep a castling right, possibly unclean (as set)."""
        return _native(self._board.castling_rights)

    @castling_rights.setter
    def castling_rights(self, rights: Bitboard) -> None:
        _native(self._board.set_castling_rights, rights)

    @property
    def ep_square(self) -> Square | None:
        """The en passant square as set (after any double push), whether or not a pawn can
        take."""
        return _native(self._board.ep_square)

    @ep_square.setter
    def ep_square(self, square: Square | None) -> None:
        _native(self._board.set_ep_square, square)

    @property
    def halfmove_clock(self) -> int:
        return _native(self._board.halfmove_clock)

    @halfmove_clock.setter
    def halfmove_clock(self, clock: int) -> None:
        _native(self._board.set_halfmove_clock, clock)

    @property
    def fullmove_number(self) -> int:
        return _native(self._board.fullmove_number)

    @fullmove_number.setter
    def fullmove_number(self, number: int) -> None:
        _native(self._board.set_fullmove_number, number)

    @property
    def promoted(self) -> Bitboard:
        """The squares of pieces that promoted (or are marked so with `~` in a FEN)."""
        return _native(self._board.promoted)

    @promoted.setter
    def promoted(self, mask: Bitboard) -> None:
        _native(self._board.set_promoted, mask)

    @property
    def pawns(self) -> Bitboard:
        return _native(self._board.by_type, PAWN)

    @property
    def knights(self) -> Bitboard:
        return _native(self._board.by_type, KNIGHT)

    @property
    def bishops(self) -> Bitboard:
        return _native(self._board.by_type, BISHOP)

    @property
    def rooks(self) -> Bitboard:
        return _native(self._board.by_type, ROOK)

    @property
    def queens(self) -> Bitboard:
        return _native(self._board.by_type, QUEEN)

    @property
    def kings(self) -> Bitboard:
        return _native(self._board.by_type, KING)

    @property
    def occupied(self) -> Bitboard:
        return _native(self._board.occupied)

    @property
    def occupied_co(self) -> tuple[Bitboard, Bitboard]:
        """`occupied_co[color]`: the squares of each colour's pieces."""
        return _native(self._board.occupied_co)

    @property
    def chess960(self) -> bool:
        """Always `False`: the core plays standard chess only."""
        return False

    @property
    def move_stack(self) -> list[Move]:
        """The moves pushed so far, first to last (a copy)."""
        return list(_moves(_native(self._board.move_stack)))

    def ply(self) -> int:
        """Half-moves since the start as the fullmove number and side to move tell it."""
        return _native(self._board.ply)

    # --- The move stack ---------------------------------------------------------------------

    def push(self, move: Move) -> None:
        """Plays `move`, which is not checked for legality, and puts it on the stack."""
        _native(self._board.push, move._packed)

    def pop(self) -> Move:
        """Takes back the last move (`IndexError` if there is none)."""
        packed = _native(self._board.pop)
        if packed is None:
            raise IndexError("pop from empty move stack")
        return _move(packed)

    def peek(self) -> Move:
        """The last move (`IndexError` if there is none)."""
        packed = _native(self._board.peek)
        if packed is None:
            raise IndexError("peek at empty move stack")
        return _move(packed)

    def push_uci(self, uci: str) -> Move:
        return _move(_native(self._board.push_uci, uci))

    def push_san(self, san: str) -> Move:
        return _move(_native(self._board.push_san, san))

    def parse_uci(self, uci: str) -> Move:
        """The legal move of UCI text (`e1h1` castling as `e1g1`, `0000` as the null move);
        `InvalidMoveError` or `IllegalMoveError` with python-chess's message."""
        return _move(_native(self._board.parse_uci, uci))

    def parse_san(self, san: str) -> Move:
        """The legal move of SAN (python-chess's leniency, native DESIGN §11.4);
        `InvalidMoveError`, `IllegalMoveError` or `AmbiguousMoveError`."""
        return _move(_native(self._board.parse_san, san))

    # --- Legal moves ------------------------------------------------------------------------

    @property
    def legal_moves(self) -> LegalMoveGenerator:
        return LegalMoveGenerator(self)

    def generate_legal_moves(
        self, from_mask: Bitboard = BB_ALL, to_mask: Bitboard = BB_ALL
    ) -> Iterator[Move]:
        return _moves(_native(self._board.generate_legal, from_mask & BB_ALL, to_mask & BB_ALL))

    def generate_legal_captures(
        self, from_mask: Bitboard = BB_ALL, to_mask: Bitboard = BB_ALL
    ) -> Iterator[Move]:
        """The legal captures, en passant included, in legal-move order."""
        return _moves(_native(self._board.legal_captures, from_mask & BB_ALL, to_mask & BB_ALL))

    def generate_legal_ep(
        self, from_mask: Bitboard = BB_ALL, to_mask: Bitboard = BB_ALL
    ) -> Iterator[Move]:
        return _moves(_native(self._board.legal_ep, from_mask & BB_ALL, to_mask & BB_ALL))

    def is_legal(self, move: Move) -> bool:
        """Castling given as the king taking its own rook counts; drops and the null move are
        never legal."""
        return _native(self._board.is_legal, move._packed)

    def is_capture(self, move: Move) -> bool:
        return _native(self._board.is_capture, move._packed)

    def is_en_passant(self, move: Move) -> bool:
        return _native(self._board.is_en_passant, move._packed)

    def is_castling(self, move: Move) -> bool:
        return _native(self._board.is_castling, move._packed)

    def is_kingside_castling(self, move: Move) -> bool:
        return _native(self._board.is_kingside_castling, move._packed)

    def is_queenside_castling(self, move: Move) -> bool:
        return _native(self._board.is_queenside_castling, move._packed)

    def is_zeroing(self, move: Move) -> bool:
        """A pawn move or capture: the moves that reset the half-move clock."""
        return _native(self._board.is_zeroing, move._packed)

    def gives_check(self, move: Move) -> bool:
        return _native(self._board.gives_check, move._packed)

    # --- Notation ---------------------------------------------------------------------------

    def san(self, move: Move) -> str:
        """The SAN of a legal move (`--` for the null move)."""
        return _native(self._board.san, move._packed)

    def san_and_push(self, move: Move) -> str:
        return _native(self._board.san_and_push, move._packed)

    def variation_san(self, variation: Iterable[Move]) -> str:
        """A line as SAN with move numbers (`1. e4 e5 2. Nf3`); `IllegalMoveError` naming the
        first move that is not legal where it is played."""
        return _native(self._board.variation_san, [move._packed for move in variation])

    def fen(self, *, en_passant: EnPassantMode = "legal") -> str:
        return _native(self._board.fen, _EP_MODES[en_passant])

    def epd(self, *, en_passant: EnPassantMode = "legal") -> str:
        """The FEN's first four fields."""
        return _native(self._board.epd, _EP_MODES[en_passant])

    def board_fen(self, *, promoted: bool = False) -> str:
        """The FEN's position part, with `~` after promoted pieces if `promoted`."""
        return _native(self._board.board_fen, promoted)

    def unicode(
        self, *, invert_color: bool = False, borders: bool = False, orientation: Color = WHITE
    ) -> str:
        """The board in chess symbols, one rank per line (`⭘` for empty squares); rank 8 on
        top unless `orientation` is black. Borders are not offered."""
        if borders:
            raise NotImplementedError("borders are not offered")
        return _native(self._board.diagram, True, invert_color, orientation)

    def __str__(self) -> str:
        return _native(self._board.diagram, False, False, WHITE)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.fen()!r})"

    # --- State ------------------------------------------------------------------------------

    def is_check(self) -> bool:
        return _native(self._board.is_check)

    def is_checkmate(self) -> bool:
        return _native(self._board.is_checkmate)

    def is_stalemate(self) -> bool:
        return _native(self._board.is_stalemate)

    def is_insufficient_material(self) -> bool:
        return _native(self._board.is_insufficient_material)

    def is_repetition(self, count: int = 3) -> bool:
        """Whether the position occurred `count` times, this one included (pushed moves
        only)."""
        return _native(self._board.is_repetition, count)

    def is_game_over(self) -> bool:
        """Checkmate, stalemate, insufficient material, the 75-move rule or fivefold
        repetition (nothing that needs a claim)."""
        return _native(self._board.is_game_over)

    def status(self) -> Status:
        return Status(_native(self._board.status))

    def is_valid(self) -> bool:
        return _native(self._board.is_valid)

    def clean_castling_rights(self) -> Bitboard:
        """The castling rights standard chess can still use: a corner with its own rook while
        its king stands on e1/e8."""
        return _native(self._board.clean_castling_rights)

    def has_kingside_castling_rights(self, color: Color) -> bool:
        return _native(self._board.has_kingside_castling_rights, bool(color))

    def has_queenside_castling_rights(self, color: Color) -> bool:
        return _native(self._board.has_queenside_castling_rights, bool(color))

    def has_castling_rights(self, color: Color) -> bool:
        return _native(self._board.has_castling_rights, bool(color))

    def has_pseudo_legal_en_passant(self) -> bool:
        return _native(self._board.has_pseudo_legal_en_passant)

    def has_legal_en_passant(self) -> bool:
        return _native(self._board.has_legal_en_passant)

    # --- Pieces -----------------------------------------------------------------------------

    def piece_at(self, square: Square) -> Piece | None:
        code = _native(self._board.piece_at, square)
        return None if code is None else _PIECES[code]

    def piece_type_at(self, square: Square) -> PieceType | None:
        return _native(self._board.piece_type_at, square)

    def color_at(self, square: Square) -> Color | None:
        return _native(self._board.color_at, square)

    def king(self, color: Color) -> Square | None:
        """The square of `color`'s king (the highest one if there are several)."""
        return _native(self._board.king, bool(color))

    def pieces_mask(self, piece_type: PieceType, color: Color) -> Bitboard:
        return _native(self._board.pieces_mask, piece_type, bool(color))

    def pieces(self, piece_type: PieceType, color: Color) -> SquareSet:
        return SquareSet(self.pieces_mask(piece_type, color))

    def piece_map(self, *, mask: Bitboard = BB_ALL) -> dict[Square, Piece]:
        """The pieces on `mask`, from h8 down to a1."""
        return {
            square: _PIECES[code] for square, code in _native(self._board.piece_map, mask & BB_ALL)
        }

    def attacks_mask(self, square: Square) -> Bitboard:
        """The squares the piece on `square` attacks (sliders up to and including their first
        blocker); empty for an empty square."""
        return _native(self._board.attacks_mask, square)

    def attacks(self, square: Square) -> SquareSet:
        return SquareSet(self.attacks_mask(square))

    def set_piece_at(self, square: Square, piece: Piece | None, promoted: bool = False) -> None:
        """Puts `piece` on `square` (or empties it for `None`); clears the move stack."""
        if piece is None:
            _native(self._board.remove_piece_at, square)
        else:
            _native(self._board.set_piece_at, square, piece._code, promoted)

    def remove_piece_at(self, square: Square) -> Piece | None:
        """Takes the piece off `square` and returns it; clears the move stack."""
        code = _native(self._board.remove_piece_at, square)
        return None if code is None else _PIECES[code]

    # --- Transforms -------------------------------------------------------------------------

    def mirror(self) -> Self:
        """Flipped vertically with the colours and the side to move swapped; no move stack."""
        return self._wrap(_native(self._board.mirror))

    def transform(self, f: Callable[[Bitboard], Bitboard]) -> Self:
        """Every bitboard (and the en passant square) mapped through `f`, such as
        `flip_horizontal`; side to move and clocks kept; no move stack."""
        for index, flip in enumerate(_FLIPS):
            if f is flip:
                return self._wrap(_native(self._board.transform, index))
        return self._wrap(_native(self._board.transform_with, lambda bb: f(bb) & BB_ALL))

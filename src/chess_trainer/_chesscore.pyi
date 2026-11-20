"""The compiled module built from `rust/py` (native DESIGN §8.2, §8.5, §11.10). Only the facade
package `chess_trainer.chesscore` imports it; keep this stub in step with `rust/py/src/`
(`python -m mypy.stubtest chess_trainer._chesscore` checks it).

Moves cross as packed ints (`from | to << 6 | promotion << 12 | drop << 15`), pieces as codes
(piece type plus 8 for white), colours as bools (`True` white)."""

from collections.abc import Callable, Sequence
from typing import NoReturn, final

__all__ = [  # PyO3 lists every export
    "Board",
    "MoveError",
    "PanicException",
    "RecordError",
    "TableError",
    "Tablebase",
    "_panic_for_tests",
    "attack_tables",
    "build_id",
    "decode_game_moves",
    "decode_set_records",
    "encode_game_moves",
    "encode_set_lines",
    "flip_anti_diagonal",
    "flip_diagonal",
    "flip_horizontal",
    "flip_vertical",
    "move_from_uci",
    "move_uci",
    "pgn_read_game",
    "pgn_read_mainlines",
    "pgn_tree_sans",
    "scan_forward",
    "syzygy_dependencies",
    "syzygy_is_tablename",
    "syzygy_key",
]

class PanicException(BaseException):
    """PyO3's exception for a Rust panic (`pyo3_runtime.PanicException`), re-exported so the
    facade can catch it."""

class MoveError(Exception):
    """A move the core refused: `args` is `(kind, message)`, kind 0 invalid, 1 illegal,
    2 ambiguous."""

class RecordError(Exception):
    """A `.wpset` record that fails a check (SPEC §3.4 to §3.6): `args` is `(puzzle, kind, text,
    fen, number)`; `puzzle` is the record's index or `None` between records; kind 0: `text` is
    the message; kind 1, an invalid position: `fen` and the status bits in `number`; kind 2, an
    illegal move: `fen`, the move's UCI in `text` and its ply in `number`."""

class TableError(Exception):
    """A Syzygy probe that gives no value: `args` is `(kind, message)`, kind 0 a table missing
    or unreadable (or an invalid position), 1 castling rights or too many pieces."""

def build_id() -> str:
    """The hash of the Rust sources the module was built from (`rust/py/build.rs`)."""

def _panic_for_tests(message: str) -> NoReturn:
    """Test-only: panics with `message`."""

def move_from_uci(uci: str) -> int:
    """`Move.from_uci` as a packed move (`MoveError` with python-chess's message)."""

def move_uci(packed: int) -> str:
    """The UCI text of a packed move (`e2e4`, `e7e8q`, `P@e4`, `0000`)."""

def flip_vertical(bb: int) -> int: ...
def flip_horizontal(bb: int) -> int: ...
def flip_diagonal(bb: int) -> int: ...
def flip_anti_diagonal(bb: int) -> int: ...
def scan_forward(bb: int) -> list[int]:
    """The squares of `bb`, ascending."""

def attack_tables() -> list[list[int]]:
    """The attack tables, each by square: knight, king, black pawn, white pawn, and the
    empty-board diagonal, rank and file rays."""

def decode_set_records(
    payload: bytes, start: int, count: int, minor: int, theme_count: int
) -> tuple[list[tuple[list[int], int, list[int], int | None, int]], list[bytes]]:
    """Decodes the `count` records that start at offset `start` of `payload` (SPEC §3.4) and
    checks that nothing follows them: each `(position as 14 ints, setup move, solution moves,
    rating or None, mask index)`, and the distinct theme masks as bytes (index 0: no themes).
    The GIL is released while the core works."""

def encode_set_lines(lines: Sequence[tuple[Sequence[int], int, Sequence[int]]]) -> list[bytes]:
    """Encodes each record's line (SPEC §3.4) from `(position as 14 ints, setup move,
    solution moves)`; a move that does not unpack is never legal. The GIL is released while
    the core works."""

def encode_game_moves(moves: Sequence[int]) -> bytes:
    """The move indices (SPEC §3.6) of a game from the initial position, one byte per ply
    (`.wpgames`, SPEC §13.4), from its packed moves; one that does not unpack is never legal.
    `RecordError` (kind 2, `puzzle` None) at the first illegal move. The GIL is released while
    the core works."""

def decode_game_moves(indices: bytes) -> list[int]:
    """The packed moves of a game from the initial position whose move indices (SPEC §3.6)
    are `indices`. `RecordError` (kind 0, `puzzle` None) at the first index out of range. The
    GIL is released while the core works."""

type _PgnError = tuple[int, str, str, str]
type _PgnRoot = tuple[int, list[int] | None]
type _PgnGame = tuple[
    list[tuple[str, str]],
    _PgnRoot,
    list[int],
    list[int],
    list[tuple[int, str]],
    list[tuple[int, str]],
    list[tuple[int, int | str]],
    list[_PgnError],
    int,
]

def pgn_read_game(
    text: str, at_eof: bool, headers_only: bool, root: tuple[bool, list[int]] | None = None
) -> _PgnGame | int | None:
    """Reads the game at the start of `text` (native DESIGN §12.3): `None` when the text ends
    inside it and `at_eof` is false; the characters taken when no game comes before the end;
    else `(headers, root, parents, moves, comments, starting comments, NAGs, errors,
    consumed)`. `root` overrides the `FEN` header: `(True, raw)` a position, `(False, ...)` a
    FEN that does not parse. The GIL is released while the core works."""

def pgn_read_mainlines(
    text: str, at_eof: bool
) -> tuple[
    list[
        tuple[
            list[tuple[str, str]],
            _PgnRoot,
            list[int],
            list[float | str | None],
            list[_PgnError],
            str | None,
        ]
    ],
    int,
]:
    """Every complete game of `text` (all if `at_eof`) as `(headers, root, main-line moves,
    main-line clocks, errors, deferred text)`, and the characters they took. The GIL is
    released while the core works."""

def pgn_tree_sans(
    root: list[int], parents: list[int], moves: list[int]
) -> tuple[list[str], list[int], list[bool]]:
    """The SAN of every move of a tree, with the fullmove number and side to move before it;
    `parents[i]` is -1 or an earlier index. The GIL is released while the core works."""

@final
class Board:
    """The core's board with its move stack (`chesscore::Board`)."""

    def __new__(cls, fen: str | None) -> Board:
        """The board of a FEN (`ValueError` with python-chess's message), or empty for
        `None`."""

    @staticmethod
    def from_raw(raw: list[int]) -> Board:
        """The 14 raw integers; `ValueError` unless they are one board."""

    def to_raw(self) -> list[int]: ...
    def copy(self, keep: int | None) -> Board:
        """A copy with the whole move stack (`None`) or its last `keep` moves."""

    def board_eq(self, other: Board) -> bool: ...
    def turn(self) -> bool: ...
    def set_turn(self, white: bool) -> None: ...
    def castling_rights(self) -> int: ...
    def set_castling_rights(self, rights: int) -> None: ...
    def ep_square(self) -> int | None: ...
    def set_ep_square(self, ep_square: int | None) -> None: ...
    def halfmove_clock(self) -> int: ...
    def set_halfmove_clock(self, clock: int) -> None: ...
    def fullmove_number(self) -> int: ...
    def set_fullmove_number(self, number: int) -> None: ...
    def promoted(self) -> int: ...
    def set_promoted(self, mask: int) -> None: ...
    def by_type(self, piece_type: int) -> int: ...
    def occupied(self) -> int: ...
    def occupied_co(self) -> tuple[int, int]:
        """`(black, white)`."""

    def ply(self) -> int: ...
    def move_stack(self) -> list[int]: ...
    def push(self, packed: int) -> None: ...
    def push_many(self, moves: list[int]) -> None:
        """Plays the moves in order, none checked for legality."""

    def pop(self) -> int | None: ...
    def peek(self) -> int | None: ...
    def legal_moves(self) -> list[int]: ...
    def generate_legal(self, from_mask: int, to_mask: int) -> list[int]: ...
    def legal_captures(self, from_mask: int, to_mask: int) -> list[int]: ...
    def legal_ep(self, from_mask: int, to_mask: int) -> list[int]: ...
    def count_legal_moves(self) -> int: ...
    def has_legal_moves(self) -> bool: ...
    def is_legal(self, packed: int) -> bool: ...
    def is_capture(self, packed: int) -> bool: ...
    def is_en_passant(self, packed: int) -> bool: ...
    def is_castling(self, packed: int) -> bool: ...
    def is_kingside_castling(self, packed: int) -> bool: ...
    def is_queenside_castling(self, packed: int) -> bool: ...
    def is_zeroing(self, packed: int) -> bool: ...
    def gives_check(self, packed: int) -> bool: ...
    def san(self, packed: int) -> str: ...
    def san_and_push(self, packed: int) -> str: ...
    def variation_san(self, line: list[int]) -> str: ...
    def parse_uci(self, uci: str) -> int: ...
    def push_uci(self, uci: str) -> int: ...
    def parse_san(self, san: str) -> int: ...
    def push_san(self, san: str) -> int: ...
    def fen(self, mode: int) -> str:
        """`mode`: 0 legal, 1 fen, 2 xfen (when the en passant square is written)."""

    def epd(self, mode: int) -> str: ...
    def board_fen(self, promoted: bool) -> str: ...
    def diagram(self, unicode: bool, invert_color: bool, white: bool) -> str: ...
    def is_check(self) -> bool: ...
    def is_checkmate(self) -> bool: ...
    def is_stalemate(self) -> bool: ...
    def is_insufficient_material(self) -> bool: ...
    def is_repetition(self, count: int) -> bool: ...
    def is_game_over(self) -> bool: ...
    def status(self) -> int: ...
    def is_valid(self) -> bool: ...
    def clean_castling_rights(self) -> int: ...
    def has_pseudo_legal_en_passant(self) -> bool: ...
    def has_legal_en_passant(self) -> bool: ...
    def has_kingside_castling_rights(self, white: bool) -> bool: ...
    def has_queenside_castling_rights(self, white: bool) -> bool: ...
    def has_castling_rights(self, white: bool) -> bool: ...
    def piece_at(self, square: int) -> int | None: ...
    def piece_type_at(self, square: int) -> int | None: ...
    def color_at(self, square: int) -> bool | None: ...
    def king(self, white: bool) -> int | None: ...
    def pieces_mask(self, piece_type: int, white: bool) -> int: ...
    def piece_map(self, mask: int) -> list[tuple[int, int]]: ...
    def attacks_mask(self, square: int) -> int: ...
    def set_piece_at(self, square: int, piece: int, promoted: bool) -> None: ...
    def remove_piece_at(self, square: int) -> int | None: ...
    def mirror(self) -> Board: ...
    def transform(self, flip: int) -> Board:
        """By one of the core's flips: 0 vertical, 1 horizontal, 2 diagonal, 3 anti-diagonal."""

    def transform_with(self, f: Callable[[int], int]) -> Board: ...

@final
class Tablebase:
    """The Syzygy tables of one directory (none: no tables), probed through Fathom; probes
    release the GIL and may run from several threads."""

    def __new__(cls, directory: str | None = None) -> Tablebase: ...
    def close(self) -> None:
        """Ends the use of the tables (probes then fail); the last open one frees Fathom's maps."""

    def probe_wdl(self, board: Board) -> int:
        """The raw WDL for the side to move (`TableError`)."""

    def probe_dtz(self, board: Board) -> int:
        """The raw DTZ for the side to move (`TableError`)."""

    def probe_root(self, board: Board) -> tuple[int, list[tuple[int, int, bool, int]]]:
        """The raw DTZ and, in `legal_moves` order, every legal move as `(packed move, DTZ from
        the root for the mover, zeroing, end)`, end 0 none, 1 checkmate, 2 stalemate,
        3 insufficient material (`TableError`)."""

def syzygy_key(board: Board) -> str:
    """python-chess's `calc_key(board)`: `KRPvKR`."""

def syzygy_dependencies(targets: Sequence[str]) -> list[str]:
    """python-chess's `all_dependencies(targets)`, sorted (`ValueError` for a malformed key)."""

def syzygy_is_tablename(
    name: str, one_king: bool, piece_count: int | None, normalized: bool
) -> bool:
    """python-chess's `is_tablename(name, one_king=…, piece_count=…, normalized=…)`."""

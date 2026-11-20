"""PGN reading and writing (native DESIGN §12): the part of python-chess's `chess.pgn` the app
uses (§5.2) with the same names, over the native reader (`chesscore::pgn`).

- `read_game` and `read_headers` read one game from a text stream, line by line, so the stream
  ends up right after the game (the blank line that ends it included) whatever kind of stream it
  is; `analysis.files.list_games` relies on those offsets. Each game is one native call with the
  GIL released (two when the headers end with a blank line), and the tree is built from its flat
  result without further native calls (invariant 6).
- `Game`, `GameNode`, `ChildNode` and `Headers` are the tree; every walk over it is iterative,
  so a variation nested 100,000 deep reads, writes and walks (invariant 5).
- `StringExporter` writes python-chess's PGN byte for byte (§5.4 row 11): the SAN of the whole
  tree comes from one native call, the layout is Python. `tree_sans` gives the same SAN (with
  move numbers) to the analysis board's move list.
- `read_mainlines` is the bulk path (setbuild, chess.com archives, the pool splitter,
  `build_eco.py`): many games per native call, only headers, root, main line, clocks and errors.
- `Arrow` is the value type of `[%cal]` / `[%csl]` (python-chess's `chess.svg.Arrow`).

The `Variant` header: `Headers.is_supported_variant` decides which values this reader plays:
python-chess's names for standard chess and for Chess960 (which python-chess played on its
standard board, so the core plays it as standard chess), ignoring case. A game whose `Variant`
names anything else is read as standard chess with `unsupported variant: …` first in its errors,
and its `board()` raises `ValueError`. A subclass of `Headers` may accept more spellings:
`read_game(stream, Game=…)` with a `Game` subclass whose headers are that subclass applies it
while reading (native DESIGN §12.7).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, MutableMapping
from dataclasses import dataclass
from typing import Final, Protocol, Self, overload

from chess_trainer import _chesscore
from chess_trainer.chesscore._board import Board
from chess_trainer.chesscore._guard import (
    AmbiguousMoveError,
    IllegalMoveError,
    InvalidMoveError,
    _native,
)
from chess_trainer.chesscore._types import _MOVES, SQUARE_NAMES, STARTING_FEN, Move, Square

__all__ = [
    "CHESS960_VARIANTS",
    "STANDARD_VARIANTS",
    "TAG_ROSTER",
    "UNBALANCED_MESSAGE",
    "Arrow",
    "ChildNode",
    "ChunkReader",
    "Game",
    "GameNode",
    "Headers",
    "LineReader",
    "MainlineGame",
    "StringExporter",
    "read_game",
    "read_headers",
    "read_mainlines",
    "tree_sans",
]

TAG_ROSTER: Final = ("Event", "Site", "Date", "Round", "White", "Black", "Result")
"""The Seven Tag Roster, which headers list first, in this order."""
_UNKNOWN: Final = {
    "Event": "?",
    "Site": "?",
    "Date": "????.??.??",
    "Round": "?",
    "White": "?",
    "Black": "?",
    "Result": "*",
}
_ROSTER: Final = frozenset(TAG_ROSTER)
STANDARD_VARIANTS: Final = frozenset(
    {"standard", "chess", "classical", "normal", "illegal", "from position"}
)
"""The `Variant` values (lowercased) that name standard chess, as python-chess read them."""
CHESS960_VARIANTS: Final = frozenset(
    {"chess960", "chess 960", "fischerandom", "fischerrandom", "fischer random"}
)
"""The `Variant` values (lowercased) that name Chess960, which python-chess played on its
standard board; this reader plays them as standard chess (native DESIGN §12.7)."""

_move: Final = _MOVES.__getitem__


class LineReader(Protocol):
    """What `read_game` and `read_headers` read from: any text stream (`readline()`)."""

    def readline(self) -> str: ...


class ChunkReader(Protocol):
    """What `read_mainlines` reads from: any text stream (`read(size)`)."""

    def read(self, size: int, /) -> str: ...


# --- Headers --------------------------------------------------------------------------------


class Headers(MutableMapping[str, str]):
    """A game's tag pairs: the Seven Tag Roster first (in roster order, those present), then
    the others in the order they were added. `Headers()` starts with the roster's unknown
    values; `Headers(data)` holds only `data`."""

    __slots__ = ("_tags",)

    def __init__(
        self,
        data: Mapping[str, str] | Iterable[tuple[str, str]] | None = None,
        **kwargs: str,
    ) -> None:
        self._tags: dict[str, str] = dict(_UNKNOWN) if data is None else {}
        if data is not None:
            self.update(data)
        self.update(kwargs)

    def __getitem__(self, key: str) -> str:
        return self._tags[key]

    def __setitem__(self, key: str, value: str) -> None:
        self._tags[key] = value

    def __delitem__(self, key: str) -> None:
        del self._tags[key]

    def __contains__(self, key: object) -> bool:
        return key in self._tags

    def __iter__(self) -> Iterator[str]:
        tags = self._tags
        for key in TAG_ROSTER:
            if key in tags:
                yield key
        for key in tags:
            if key not in _ROSTER:
                yield key

    def __len__(self) -> int:
        return len(self._tags)

    def copy(self) -> Self:
        headers = type(self)({})
        headers._tags = dict(self._tags)
        return headers

    def __repr__(self) -> str:
        pairs = ", ".join(f"{key}={value!r}" for key, value in self.items())
        return f"{type(self).__name__}({pairs})"

    def is_supported_variant(self) -> bool:
        """The `Variant` header is missing or names a variant this reader plays: standard chess
        (`STANDARD_VARIANTS`) or Chess960 (`CHESS960_VARIANTS`, played as standard chess),
        ignoring case. Override to accept more spellings (native DESIGN §12.7)."""
        variant = self._tags.get("Variant")
        if variant is None:
            return True
        name = variant.lower()
        return name in STANDARD_VARIANTS or name in CHESS960_VARIANTS

    def is_chess960(self) -> bool:
        """The `Variant` header names Chess960 (`CHESS960_VARIANTS`, ignoring case)."""
        variant = self._tags.get("Variant")
        return variant is not None and variant.lower() in CHESS960_VARIANTS

    def board(self) -> Board:
        """The starting position: the `FEN` header's, else the initial one. `ValueError` for a
        `Variant` this reader does not play (`is_supported_variant`) or a `FEN` that does not
        parse (the core's message)."""
        if not self.is_supported_variant():
            raise ValueError(f"unsupported variant: {self._tags['Variant']}")
        fen = self._tags.get("FEN")
        return Board() if fen is None else Board(fen)


# --- Comment commands -----------------------------------------------------------------------

_CLOCK: Final = re.compile(r"\[%clk\s(\d+):(\d+):(\d+(?:\.\d*)?)\]")
_SHAPE: Final = r"[RGYB][a-h][1-8](?:[a-h][1-8])?"
_ARROWS: Final = re.compile(rf"\[%(?:csl|cal)\s({_SHAPE}(?:,{_SHAPE})*)\]")
_COLORS: Final = {"G": "green", "R": "red", "Y": "yellow", "B": "blue"}
_LETTERS: Final = {color: letter for letter, color in _COLORS.items()}


def _clock(comment: str) -> float | None:
    match = _CLOCK.search(comment)
    if match is None:
        return None
    return int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])


def _clock_text(seconds: float) -> str:
    """`[%clk h:mm:ss.fff]` with the fraction's trailing zeros dropped; hours, minutes and
    seconds are split before the seconds are rounded (59.9999 s writes `0:00:60`)."""
    seconds = max(0, seconds)
    hours = int(seconds // 3600)
    minutes = int(seconds % 3600 // 60)
    text = f"{seconds % 60:06.3f}".rstrip("0").rstrip(".")
    return f"[%clk {hours}:{minutes:02d}:{text}]"


_SEPARATED: Final = (" ", "\n")
"""What already separates a command written next to a comment's text."""


def _drop_command(match: re.Match[str]) -> str:
    """A removed command takes at most one whitespace character from each side, and gives one
    back (the one after it) when it had both."""
    return match[2] if match[1] and match[2] else ""


class Arrow:
    """An arrow (`tail` ≠ `head`) or a highlighted square (`tail` = `head`) of `[%cal]` /
    `[%csl]`, coloured green, red, yellow or blue."""

    __slots__ = ("color", "head", "tail")

    def __init__(self, tail: Square, head: Square, *, color: str = "green") -> None:
        self.tail = tail
        self.head = head
        self.color = color

    def pgn(self) -> str:
        """`Ga1h8`; a colour other than the four is written green."""
        letter = _LETTERS.get(self.color, "G")
        if self.tail == self.head:
            return f"{letter}{SQUARE_NAMES[self.tail]}"
        return f"{letter}{SQUARE_NAMES[self.tail]}{SQUARE_NAMES[self.head]}"

    @classmethod
    def from_pgn(cls, text: str) -> Self:
        """The arrow of `Ga1h8` or `Re4`; `ValueError` otherwise."""
        match = re.fullmatch(_SHAPE, text)
        if match is None:
            raise ValueError(f"invalid arrow: {text!r}")
        tail = SQUARE_NAMES.index(text[1:3])
        head = SQUARE_NAMES.index(text[3:5]) if len(text) == 5 else tail
        return cls(tail, head, color=_COLORS[text[0]])

    def __str__(self) -> str:
        return self.pgn()

    def __repr__(self) -> str:
        tail, head = SQUARE_NAMES[self.tail].upper(), SQUARE_NAMES[self.head].upper()
        return f"Arrow({tail}, {head}, color={self.color!r})"


# --- The tree -------------------------------------------------------------------------------


class GameNode:
    """A node of a game tree: the game itself (`Game`) or a move (`ChildNode`). `variations`
    are the moves that follow, the main one first."""

    __slots__ = ("comment", "move", "nags", "parent", "starting_comment", "variations")

    parent: GameNode | None
    move: Move | None

    def __init__(self) -> None:
        self.parent = None
        self.move = None
        self.variations: list[ChildNode] = []
        self.comment = ""
        self.starting_comment = ""
        self.nags: set[int] = set()

    # --- Where the node is ------------------------------------------------------------------

    def game(self) -> Game:
        node: GameNode = self
        while node.parent is not None:
            node = node.parent
        if not isinstance(node, Game):
            raise TypeError("the node is not in a game")
        return node

    def root(self) -> GameNode:
        node: GameNode = self
        while node.parent is not None:
            node = node.parent
        return node

    def _path_moves(self) -> list[Move]:
        moves: list[Move] = []
        node: GameNode = self
        while node.parent is not None and node.move is not None:
            moves.append(node.move)
            node = node.parent
        moves.reverse()
        return moves

    def board(self) -> Board:
        """The position at this node, with the moves from the start on its stack."""
        root = self.root()
        board = root.board() if isinstance(root, Game) else Board()
        moves = self._path_moves()
        if moves:
            _native(board._board.push_many, [move._packed for move in moves])
        return board

    def ply(self) -> int:
        return len(self._path_moves())

    def end(self) -> GameNode:
        """The last node of the main continuation from here."""
        node: GameNode = self
        while node.variations:
            node = node.variations[0]
        return node

    def is_end(self) -> bool:
        return not self.variations

    def is_main_variation(self) -> bool:
        """The first of its parent's variations (the game counts)."""
        parent = self.parent
        return parent is None or not parent.variations or parent.variations[0] is self

    def is_mainline(self) -> bool:
        """Every node from the game to this one is its parent's first variation."""
        node: GameNode = self
        while node.parent is not None:
            if node.parent.variations[0] is not node:
                return False
            node = node.parent
        return True

    def mainline(self) -> Iterator[ChildNode]:
        """The main continuation from here, this node excluded."""
        node: GameNode = self
        while node.variations:
            child = node.variations[0]
            yield child
            node = child

    def mainline_moves(self) -> Iterator[Move]:
        for node in self.mainline():
            yield node.move

    # --- Editing ----------------------------------------------------------------------------

    def _child(self, child: ChildNode | Move) -> ChildNode:
        if isinstance(child, ChildNode):
            if child.parent is self:
                for variation in self.variations:
                    if variation is child:
                        return variation
        else:
            for variation in self.variations:
                if variation.move == child:
                    return variation
        raise KeyError(child)

    def variation(self, move: ChildNode | Move | int) -> ChildNode:
        if isinstance(move, int):
            return self.variations[move]
        return self._child(move)

    def has_variation(self, move: ChildNode | Move) -> bool:
        try:
            self._child(move)
        except KeyError:
            return False
        return True

    def add_variation(
        self,
        move: Move,
        *,
        comment: str = "",
        starting_comment: str = "",
        nags: Iterable[int] = (),
    ) -> ChildNode:
        """Adds `move` (not checked for legality) as the last variation."""
        node = ChildNode(self, move, comment=comment, starting_comment=starting_comment, nags=nags)
        self.variations.append(node)
        return node

    def add_main_variation(
        self, move: Move, *, comment: str = "", nags: Iterable[int] = ()
    ) -> ChildNode:
        node = ChildNode(self, move, comment=comment, nags=nags)
        self.variations.insert(0, node)
        return node

    def promote_to_main(self, move: ChildNode | Move) -> None:
        """Makes that variation the first."""
        node = self._child(move)
        self.variations.remove(node)
        self.variations.insert(0, node)

    def promote(self, move: ChildNode | Move) -> None:
        """Moves that variation one place up."""
        node = self._child(move)
        index = self.variations.index(node)
        if index > 0:
            variations = self.variations
            variations[index - 1], variations[index] = variations[index], variations[index - 1]

    def demote(self, move: ChildNode | Move) -> None:
        """Moves that variation one place down."""
        node = self._child(move)
        index = self.variations.index(node)
        if index < len(self.variations) - 1:
            variations = self.variations
            variations[index + 1], variations[index] = variations[index], variations[index + 1]

    def remove_variation(self, move: ChildNode | Move) -> None:
        self.variations.remove(self._child(move))

    # --- Comment commands -------------------------------------------------------------------

    def clock(self) -> float | None:
        """The seconds of the comment's first `[%clk h:mm:ss(.f)]`, else `None`."""
        return _clock(self.comment)

    def set_clock(self, seconds: float) -> None:
        """Replaces the comment's first `[%clk]` with `seconds` (to the millisecond), or adds
        one at its end."""
        command = _clock_text(seconds)
        match = _CLOCK.search(self.comment)
        if match is None:
            comment = self.comment
            if comment and not comment.endswith(_SEPARATED):
                comment += " "
            self.comment = comment + command
        else:
            self.comment = self.comment[: match.start()] + command + self.comment[match.end() :]

    def arrows(self) -> list[Arrow]:
        """The comment's `[%csl]` and `[%cal]` shapes, in the order they are written."""
        arrows: list[Arrow] = []
        for match in _ARROWS.finditer(self.comment):
            for item in match[1].split(","):
                arrows.append(Arrow.from_pgn(item))
        return arrows

    def set_arrows(self, arrows: Iterable[Arrow]) -> None:
        """Drops the comment's `[%csl]`/`[%cal]` commands and writes `arrows` first:
        highlighted squares, then arrows, `[%csl …][%cal …]`."""
        squares: list[str] = []
        lines: list[str] = []
        for arrow in arrows:
            (squares if arrow.tail == arrow.head else lines).append(arrow.pgn())
        command = ""
        if squares:
            command += f"[%csl {','.join(squares)}]"
        if lines:
            command += f"[%cal {','.join(lines)}]"
        rest = _ARROW_REMOVAL.sub(_drop_command, self.comment)
        if command and rest and not rest.startswith(_SEPARATED):
            command += " "
        self.comment = command + rest


_ARROW_REMOVAL: Final = re.compile(rf"(\s?)\[%(?:csl|cal)\s{_SHAPE}(?:,{_SHAPE})*\](\s?)")


class ChildNode(GameNode):
    """A move of a game tree."""

    __slots__ = ()

    parent: GameNode
    move: Move

    def __init__(
        self,
        parent: GameNode,
        move: Move,
        *,
        comment: str = "",
        starting_comment: str = "",
        nags: Iterable[int] = (),
    ) -> None:
        self.parent = parent
        self.move = move
        self.variations = []
        self.comment = comment
        self.starting_comment = starting_comment
        self.nags = set(nags)

    def san(self) -> str:
        """The move's SAN in its parent's position."""
        return self.parent.board().san(self.move)

    def uci(self) -> str:
        return self.move.uci()

    def __repr__(self) -> str:
        return f"<ChildNode {self.move.uci()}>"


class Game(GameNode):
    """A game: its headers, the tree of moves from its starting position, and the errors met
    while reading it (exceptions; moves after one in its line were dropped)."""

    __slots__ = ("errors", "headers")

    def __init__(
        self, headers: Mapping[str, str] | Iterable[tuple[str, str]] | None = None
    ) -> None:
        super().__init__()
        self.headers = Headers(headers)
        self.errors: list[Exception] = []

    def board(self) -> Board:
        """The starting position (`Headers.board`)."""
        return self.headers.board()

    def setup(self, board: Board | str) -> None:
        """Starts the game from `board` (or a FEN): `FEN` and `SetUp "1"` headers, none for the
        initial position; any `Variant` header goes."""
        fen = (board if isinstance(board, Board) else Board(board)).fen()
        self.headers.pop("Variant", None)
        if fen == STARTING_FEN:
            self.headers.pop("FEN", None)
            self.headers.pop("SetUp", None)
        else:
            self.headers["FEN"] = fen
            self.headers["SetUp"] = "1"

    def accept(self, exporter: StringExporter) -> str:
        """The game's PGN as `exporter` writes it (only `StringExporter` is offered)."""
        return exporter._export(self)

    def __str__(self) -> str:
        return self.accept(StringExporter(columns=None))

    def __repr__(self) -> str:
        return f"<Game ({self.headers.get('White', '?')} vs. {self.headers.get('Black', '?')})>"


# --- Writing --------------------------------------------------------------------------------


def _sans(game: Game, variations: bool) -> dict[int, tuple[str, int, bool]]:
    """SAN, fullmove number and side to move (`True`: White) of every node of `game` (only the
    main line's without `variations`), by `id`, from one native call. `ValueError` as
    `game.board()`."""
    root = game.board()
    order: list[ChildNode] = []
    index: dict[int, int] = {}
    stack: list[GameNode] = [game]
    while stack:
        node = stack.pop()
        children = node.variations if variations else node.variations[:1]
        for child in reversed(children):
            stack.append(child)
        if isinstance(node, ChildNode):
            index[id(node)] = len(order)
            order.append(node)
    parents = [index.get(id(node.parent), -1) for node in order]
    moves = [node.move._packed for node in order]
    sans, numbers, turns = _native(_chesscore.pgn_tree_sans, list(root.to_raw()), parents, moves)
    return {
        id(node): (san, number, turn)
        for node, san, number, turn in zip(order, sans, numbers, turns, strict=True)
    }


def tree_sans(game: Game) -> dict[ChildNode, tuple[str, int, bool]]:
    """Every move of `game`: its SAN (`ChildNode.san()`), the fullmove number and whether
    White makes it (its parent's `board()`), from one native call however large the tree
    (`san()` replays the moves from the start for each node). `ValueError` as `game.board()`."""
    info = _sans(game, True)
    result: dict[ChildNode, tuple[str, int, bool]] = {}
    stack: list[GameNode] = [game]
    while stack:
        node = stack.pop()
        stack.extend(node.variations)
        if isinstance(node, ChildNode):
            result[node] = info[id(node)]
    return result


_LINE: Final = 0
_VARIATION: Final = 1
_TOKEN: Final = 2


def _comment_token(text: str) -> str:
    return "{ " + text.replace("}", "").strip() + " }"


class StringExporter:
    """python-chess's PGN text (native DESIGN §5.4 row 11, §12.6): the headers, a blank line,
    then the movetext ending in the `Result` header's value (`*` without one), the whole text
    right-stripped. Tokens are separated by a space; one goes to the next line when its line
    would reach `columns` (so lines hold at most `columns - 1` characters, counting a token's
    own newlines; a longer token stands alone; `None` is one line). `comments` covers comments
    and NAGs."""

    __slots__ = ("columns", "comments", "headers", "variations")

    def __init__(
        self,
        *,
        columns: int | None = 80,
        headers: bool = True,
        comments: bool = True,
        variations: bool = True,
    ) -> None:
        self.columns = columns
        self.headers = headers
        self.comments = comments
        self.variations = variations

    def _movetext(self, game: Game) -> list[str]:
        info = _sans(game, self.variations)
        comments = self.comments
        tokens: list[str] = []
        if comments and game.comment:
            tokens.append(_comment_token(game.comment))

        def move(node: ChildNode, force: bool) -> bool:
            """Writes the move; whether the next black move needs its number."""
            if comments and node.starting_comment:
                tokens.append(_comment_token(node.starting_comment))
                force = True
            san, number, white = info[id(node)]
            if white:
                tokens.append(f"{number}.")
            elif force:
                tokens.append(f"{number}...")
            tokens.append(san)
            if comments:
                tokens.extend(f"${nag}" for nag in sorted(node.nags))
                if node.comment:
                    tokens.append(_comment_token(node.comment))
                    return True
            return False

        # Work items, last first: (_LINE, node, force) writes what follows `node` (its main
        # move, the other variations, then on), force saying whether a black move needs its
        # number; (_VARIATION, node) opens a variation with that move; (_TOKEN, text) writes a
        # token. Nothing recurses, however deep the variations nest.
        stack: list[tuple[int, GameNode | str, bool]] = [(_LINE, game, True)]
        while stack:
            kind, item, force = stack.pop()
            if kind == _TOKEN:
                assert isinstance(item, str)
                tokens.append(item)
                continue
            assert isinstance(item, GameNode)
            if kind == _VARIATION:
                assert isinstance(item, ChildNode)
                tokens.append("(")
                stack.append((_LINE, item, move(item, True)))
                continue
            if not item.variations:
                continue
            main = item.variations[0]
            force = move(main, force)
            others = item.variations[1:] if self.variations else []
            stack.append((_LINE, main, force or bool(others)))
            for other in reversed(others):
                stack.append((_TOKEN, ")", False))
                stack.append((_VARIATION, other, False))
        return tokens

    def _export(self, game: Game) -> str:
        lines: list[str] = []
        if self.headers:
            lines.extend(f'[{key} "{value}"]' for key, value in game.headers.items())
            if lines:
                lines.append("")
        tokens = self._movetext(game)
        tokens.append(game.headers.get("Result", "*"))
        lines.extend(self._wrap(tokens))
        return "\n".join(lines).rstrip()

    def _wrap(self, tokens: list[str]) -> list[str]:
        if self.columns is None:
            return [" ".join(tokens)]
        lines: list[str] = []
        line = ""
        for token in tokens:
            if not line:
                line = token
            elif len(line) + 1 + len(token) >= self.columns:
                lines.append(line)
                line = token
            else:
                line += " " + token
        lines.append(line)
        return lines

    def __repr__(self) -> str:
        return f"<StringExporter columns={self.columns}>"


# --- Reading --------------------------------------------------------------------------------

_SAN_INVALID: Final = 0
_SAN_ILLEGAL: Final = 1
_SAN_AMBIGUOUS: Final = 2
_SAN_NO_MATCH: Final = 3
_SAN_MISSING_PROMOTION: Final = 4
_UNBALANCED: Final = 5
_ROOT_OK: Final = 0
_ROOT_DEFERRED: Final = 2

UNBALANCED_MESSAGE: Final = "unbalanced variation: no current move"
"""A node operation after a `)` too many (native DESIGN §12.4)."""

type _ErrorRecord = tuple[int, str, str, str]
type _GameRecord = tuple[
    list[tuple[str, str]],
    tuple[int, list[int] | None],
    list[int],
    list[int],
    list[tuple[int, str]],
    list[tuple[int, str]],
    list[tuple[int, int | str]],
    list[_ErrorRecord],
    int,
]


def _move_error(record: _ErrorRecord) -> Exception:
    """A recorded move error as the exception python-chess recorded, with its message."""
    kind, token, fen, message = record
    if kind == _SAN_INVALID:
        return InvalidMoveError(f"invalid san: {token!r}")
    if kind == _SAN_ILLEGAL:
        return IllegalMoveError(f"illegal san: {token!r} in {fen}")
    if kind == _SAN_AMBIGUOUS:
        return AmbiguousMoveError(f"ambiguous san: {token!r} in {fen}")
    if kind == _SAN_NO_MATCH:
        return IllegalMoveError(message)
    if kind == _SAN_MISSING_PROMOTION:
        return IllegalMoveError(f"missing promotion piece type: {token!r} in {fen}")
    assert kind == _UNBALANCED
    return ValueError(UNBALANCED_MESSAGE)


def _header_errors(headers: Headers, root_ok: bool) -> list[Exception]:
    """The errors of the headers, first in a game's errors: an unsupported `Variant`, then a
    `FEN` that does not parse (the core's `ValueError`, as `Board(fen)` raises it)."""
    errors: list[Exception] = []
    if not headers.is_supported_variant():
        errors.append(ValueError(f"unsupported variant: {headers['Variant']}"))
    if not root_ok:
        try:
            Board(headers.get("FEN", ""))
        except ValueError as error:
            errors.append(error)
    return errors


def _root_override(headers: Mapping[str, str]) -> tuple[bool, list[int]]:
    """The root of a `FEN` header whose clocks only Python's `int()` can judge."""
    try:
        return True, list(Board(headers.get("FEN", "")).to_raw())
    except ValueError:
        return False, []


def _build[G: Game](game_class: type[G], record: _GameRecord) -> G:
    headers, (root_kind, _), parents, moves, comments, starting, nags, errors, _ = record
    game = game_class()
    for name, tag in headers:
        game.headers[name] = tag
    nodes: list[GameNode] = [game]
    append = nodes.append
    for parent_index, packed in zip(parents, moves, strict=True):
        parent = nodes[parent_index]
        child = ChildNode(parent, _move(packed))
        parent.variations.append(child)
        append(child)
    for index, text in comments:
        nodes[index].comment = text
    for index, text in starting:
        nodes[index].starting_comment = text
    for index, value in nags:
        nodes[index].nags.add(int(value))
    game.errors = _header_errors(game.headers, root_kind == _ROOT_OK)
    game.errors.extend(_move_error(error) for error in errors)
    return game


def _game_text(handle: LineReader, headers_only: bool) -> _GameRecord | None:
    """Reads the next game's lines from `handle` (the stream ends up right after them) and the
    game they hold as the native record; `None` when the stream ends first. The first line read
    loses its byte-order marks."""
    line = handle.readline().lstrip("\ufeff")
    while True:
        if line and not line.isspace() and line[0] not in "%;":
            break
        line = handle.readline()
        if not line:
            return None
    lines = [line]
    while True:
        line = handle.readline()
        if line:
            lines.append(line)
            if not line.isspace():
                continue
        text = "".join(lines)
        record = _native(_chesscore.pgn_read_game, text, not line, headers_only)
        if record is None:
            continue
        if isinstance(record, int):
            return None
        if record[1][0] == _ROOT_DEFERRED:
            override = _root_override(dict(record[0]))
            again = _native(_chesscore.pgn_read_game, text, True, headers_only, override)
            assert again is not None and not isinstance(again, int)
            record = again
        return record


@overload
def read_game(handle: LineReader) -> Game | None: ...
@overload
def read_game[G: Game](handle: LineReader, *, Game: type[G]) -> G | None: ...
def read_game(handle: LineReader, *, Game: type[Game] = Game) -> Game | None:
    """The next game of `handle`, or `None` at its end. Never raises for the text: what does
    not parse is in the game's `errors` (native DESIGN §12.2). `Game` may be a subclass whose
    headers accept more `Variant` spellings (§12.7)."""
    record = _game_text(handle, headers_only=False)
    return None if record is None else _build(Game, record)


def read_headers(handle: LineReader) -> Headers | None:
    """The next game's headers (only those written, roster first), skipping its movetext;
    `None` at the end of `handle`."""
    record = _game_text(handle, headers_only=True)
    return None if record is None else Headers(record[0])


@dataclass(frozen=True, slots=True)
class MainlineGame:
    """A game of the bulk path (§12.3): what `read_game` would give for its headers, errors,
    main line and clocks, without the tree."""

    headers: Headers
    """With the roster's unknown values, as `Game.headers`."""
    errors: tuple[Exception, ...]
    moves: tuple[Move, ...]
    """The main line (`Game.mainline_moves()`)."""
    clocks: tuple[float | None, ...]
    """`clock()` of each main-line move."""
    _root: Board | None

    def board(self) -> Board:
        """The starting position (a copy), as `Game.board()`; `ValueError` likewise."""
        if self._root is None or not self.headers.is_supported_variant():
            return self.headers.board()
        return self._root.copy()


def _mainline_game(
    headers: list[tuple[str, str]],
    root: tuple[int, list[int] | None],
    moves: list[int],
    clocks: list[float | str | None],
    errors: list[_ErrorRecord],
) -> MainlineGame:
    game_headers = Headers()
    for key, value in headers:
        game_headers[key] = value
    root_kind, raw = root
    board = Board.from_raw(raw) if root_kind == _ROOT_OK and raw is not None else None
    all_errors = _header_errors(game_headers, root_kind == _ROOT_OK)
    all_errors.extend(_move_error(error) for error in errors)
    return MainlineGame(
        game_headers,
        tuple(all_errors),
        tuple(map(_move, moves)),
        tuple(_clock(c) if isinstance(c, str) else c for c in clocks),
        board,
    )


def read_mainlines(
    handle: ChunkReader | str, *, chunk_chars: int = 1 << 20
) -> Iterator[MainlineGame]:
    """Every game of a text or stream, in order, as `MainlineGame`s: many games per native
    call (invariant 6), the stream read `chunk_chars` at a time (more while one game does not
    fit)."""
    if isinstance(handle, str):
        yield from _mainlines(handle, True)[0]
        return
    pending = ""
    size = chunk_chars
    while True:
        text = handle.read(size)
        at_eof = not text
        pending += text
        games, consumed = _mainlines(pending, at_eof)
        yield from games
        if at_eof:
            return
        pending = pending[consumed:]
        size = chunk_chars if games else size * 2


def _mainlines(text: str, at_eof: bool) -> tuple[list[MainlineGame], int]:
    """The complete games of `text` (all at the end of the input) and the characters they
    took."""
    records, consumed = _native(_chesscore.pgn_read_mainlines, text, at_eof)
    games: list[MainlineGame] = []
    for headers, root, moves, clocks, errors, deferred in records:
        if deferred is None:
            games.append(_mainline_game(headers, root, moves, clocks, errors))
            continue
        override = _root_override(dict(headers))
        record = _native(_chesscore.pgn_read_game, deferred, True, False, override)
        assert record is not None and not isinstance(record, int)
        game = _build(Game, record)
        games.append(
            MainlineGame(
                game.headers,
                tuple(game.errors),
                tuple(game.mainline_moves()),
                tuple(node.clock() for node in game.mainline()),
                None,
            )
        )
    return games, consumed

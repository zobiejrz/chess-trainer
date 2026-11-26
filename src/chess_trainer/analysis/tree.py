"""The analysis board's game tree: moves, variations, comments, NAGs, shapes. SPEC.md §15.2.

A thin layer over the core's PGN game tree (`chesscore.pgn.Game`, native DESIGN §12): nodes are
addressed by their *path* (the child indices from the root), edits are undoable (each keeps the
PGN text before it, so an undo restores the tree exactly), and comment commands (`[%cal]`,
`[%clk]`, …) stay out of the comment text the user edits. Nothing here imports Qt or recurses on
the tree's depth.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import TextIO

from chess_trainer import chesscore
from chess_trainer.chesscore import pgn

NodePath = tuple[int, ...]
"""Child indices from the root: `()` is the root, `(0, 0)` the main line's second move."""

MAX_UNDO = 500

MOVE_NAGS = (1, 2, 3, 4, 5, 6)
"""`!`, `?`, `!!`, `??`, `!?`, `?!`: at most one per move."""
POSITION_NAGS = (10, 13, 14, 15, 16, 17, 18, 19)
"""`=`, `∞`, `⩲`, `⩱`, `±`, `∓`, `+-`, `-+` (with minus signs): at most one per move."""
NAG_GLYPHS = {
    1: "!",
    2: "?",
    3: "!!",
    4: "??",
    5: "!?",
    6: "?!",
    10: "=",
    13: "∞",
    14: "⩲",
    15: "⩱",
    16: "±",
    17: "∓",
    18: "+\u2212",
    19: "\u2212+",
}

_COMMAND = re.compile(r"\[%[^\]]*\]")

ROSTER_UNKNOWN = {
    "Event": "?",
    "Site": "?",
    "Date": "????.??.??",
    "Round": "?",
    "White": "?",
    "Black": "?",
    "Result": "*",
}
"""The Seven Tag Roster, always written (§15.1), with the values that stand for unknown."""

INFO_HEADERS = (
    "White",
    "Black",
    "WhiteElo",
    "BlackElo",
    "Event",
    "Site",
    "Date",
    "Round",
    "Result",
    "TimeControl",
)
"""The headers the game-info dialog edits (§15.2)."""
UNKNOWN_VALUES = frozenset({"?", "????.??.??"})


STANDARD_VARIANTS = frozenset({"", "standard", "chess", "from position"})


def is_standard(variant: str) -> bool:
    """A `Variant` header's value names standard chess (§15.1): empty, `Standard`, `Chess` or
    `From Position`, ignoring case and surrounding whitespace."""
    return variant.strip().casefold() in STANDARD_VARIANTS


class AnalysisHeaders(pgn.Headers):
    """Headers that play every standard `Variant` (`is_standard`) as standard chess, its value
    kept as written, besides the names the reader plays itself. The reader ignores only case in
    the name: other spellings (`" Standard "`, `""`) would get an `unsupported variant` error and
    a board that raises (native DESIGN §5.6, §12.7)."""

    __slots__ = ()

    def is_supported_variant(self) -> bool:
        return is_standard(self.get("Variant", "")) or super().is_supported_variant()


class AnalysisGame(pgn.Game):
    """A game whose headers are `AnalysisHeaders`: every game read from a text (`read_game`),
    and `line_game`'s, which copies the tree's headers for "Copy PGN from here"."""

    __slots__ = ()

    def __init__(
        self, headers: Mapping[str, str] | Iterable[tuple[str, str]] | None = None
    ) -> None:
        super().__init__(headers)
        self.headers = AnalysisHeaders(self.headers)


def read_game(stream: TextIO) -> AnalysisGame | None:
    """The next game of `stream`, `AnalysisHeaders` applying while it is read; `None` at the
    end."""
    return pgn.read_game(stream, Game=AnalysisGame)


def header_value(headers: Mapping[str, str], key: str) -> str:
    """A header's value, empty when missing or unknown (`?`)."""
    value = headers.get(key, "")
    return "" if value in UNKNOWN_VALUES else value


def player(headers: Mapping[str, str], color: chesscore.Color) -> tuple[str, str]:
    """A side's name (empty if unknown) and rating (empty unless a number)."""
    side = "White" if color == chesscore.WHITE else "Black"
    rating = headers.get(f"{side}Elo", "")
    return header_value(headers, side), rating if rating.isdigit() else ""


Shape = tuple[chesscore.Square, chesscore.Square, str]
"""An arrow `(from, to, colour)`, or a highlight when both squares are the same; colours are
`pgn.Arrow`'s: green, red, blue, yellow."""
SHAPE_COLORS = ("green", "red", "blue", "yellow")


def comment_text(comment: str) -> str:
    """A comment without its commands, as the user sees and edits it."""
    return " ".join(_COMMAND.sub(" ", comment).split())


def with_comment_text(comment: str, text: str) -> str:
    """`comment` with its text replaced by `text`, its commands kept (in front).

    A `}` is dropped, as the PGN writer drops it (a brace comment cannot hold one, §15.1): the
    tree then holds what a save and every undo (which re-reads the PGN) give back.
    """
    commands = " ".join(_COMMAND.findall(comment))
    text = " ".join(text.replace("}", "").split())
    return f"{commands} {text}".strip()


def nag_suffix(nags: Iterable[int]) -> str:
    """The glyphs after a move's SAN: its move assessment right after it (`e4!?`), then the
    position's and any other NAG (as `$n`) each after a space (`e4!? ±`)."""
    text = "".join(NAG_GLYPHS[nag] for nag in sorted(nags) if nag in MOVE_NAGS)
    for nag in sorted(nag for nag in nags if nag not in MOVE_NAGS):
        text += " " + NAG_GLYPHS.get(nag, f"${nag}")
    return text


class AnalysisTree:
    """One analysis: a game tree with undo and redo."""

    def __init__(self, game: pgn.Game | None = None) -> None:
        self.game = game if game is not None else pgn.Game()
        self._undo: list[tuple[str, NodePath]] = []
        self._redo: list[tuple[str, NodePath]] = []
        self.changed = False
        """An edit was made since the analysis was opened or saved (§15.1)."""

    # -- reading ------------------------------------------------------------------------------

    def node(self, path: Sequence[int]) -> pgn.GameNode:
        """The node at `path`; `IndexError` if there is none."""
        node: pgn.GameNode = self.game
        for index in path:
            node = node.variations[index]
        return node

    def has(self, path: Sequence[int]) -> bool:
        try:
            self.node(path)
        except IndexError:
            return False
        return True

    @staticmethod
    def path_of(node: pgn.GameNode) -> NodePath:
        path: list[int] = []
        while isinstance(node, pgn.ChildNode):
            path.append(node.parent.variations.index(node))
            node = node.parent
        return tuple(reversed(path))

    def board(self, path: Sequence[int]) -> chesscore.Board:
        """The position at `path`, with the moves from the root on its stack (repetitions)."""
        return self.node(path).board()

    def moves(self, path: Sequence[int]) -> list[chesscore.Move]:
        """The moves from the root to `path`."""
        node = self.node(path)
        moves: list[chesscore.Move] = []
        while isinstance(node, pgn.ChildNode):
            moves.append(node.move)
            node = node.parent
        return moves[::-1]

    def nodes(self) -> Iterator[pgn.GameNode]:
        """Every node, depth first, the main continuation before the variations."""
        stack: list[pgn.GameNode] = [self.game]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node.variations))

    def pgn(self) -> str:
        exporter = pgn.StringExporter(headers=True, variations=True, comments=True)
        return self.game.accept(exporter) + "\n"

    # -- navigation ---------------------------------------------------------------------------

    @staticmethod
    def parent(path: NodePath) -> NodePath:
        return path[:-1]

    def forward(self, path: NodePath) -> NodePath:
        """The main continuation of `path` (itself at the end of its line)."""
        return (*path, 0) if self.node(path).variations else path

    def line_end(self, path: NodePath) -> NodePath:
        """The end of `path`'s line: its main continuations followed to the last."""
        node = self.node(path)
        tail: list[int] = []
        while node.variations:
            node = node.variations[0]
            tail.append(0)
        return (*path, *tail)

    def sibling(self, path: NodePath, step: int) -> NodePath:
        """The previous (`step` -1) or next (+1) alternative to `path`'s move, if any."""
        if not path:
            return path
        count = len(self.node(path[:-1]).variations)
        index = path[-1] + step
        return (*path[:-1], index) if 0 <= index < count else path

    # -- edits --------------------------------------------------------------------------------

    def play(self, path: NodePath, move: chesscore.Move) -> NodePath:
        """Go to the child of `path` that plays `move`, adding it (last) when there is none."""
        return self.play_line(path, [move])

    def play_line(self, path: NodePath, moves: Sequence[chesscore.Move]) -> NodePath:
        """Play `moves` from `path`, following the children that play them and adding the rest
        as one new variation (one undo step); the path after the last move."""
        board = self.board(path)
        for move in moves:
            if not board.is_legal(move):
                raise ValueError(f"illegal move {move.uci()} after {path}")
            board.push(move)
        node = self.node(path)
        added = False
        for move in moves:
            child = next((c for c in node.variations if c.move == move), None)
            if child is None:
                if not added:
                    self._checkpoint(path)
                    added = True
                child = node.add_variation(move)
            node = child
        return self.path_of(node)

    def promote(self, path: NodePath) -> NodePath:
        """Move the variation `path` lies in one place up at its branch; the new path."""
        for depth in range(len(path) - 1, -1, -1):
            if path[depth] > 0:
                self._checkpoint(path)
                parent = self.node(path[:depth])
                index = path[depth]
                variations = parent.variations
                variations[index - 1], variations[index] = variations[index], variations[index - 1]
                return (*path[:depth], index - 1, *path[depth + 1 :])
        return path

    def make_main_line(self, path: NodePath) -> NodePath:
        """Make every node on the path from the root the first of its siblings."""
        if not any(path):
            return path
        self._checkpoint(path)
        node = self.node(path)
        while isinstance(node, pgn.ChildNode):
            node.parent.promote_to_main(node)
            node = node.parent
        return (0,) * len(path)

    def delete(self, path: NodePath) -> NodePath:
        """Remove the node at `path` and everything after it; its parent's path."""
        if not path:
            return path
        self._checkpoint(path)
        node = self.node(path)
        assert isinstance(node, pgn.ChildNode)
        node.parent.remove_variation(node)
        return path[:-1]

    def set_comment(self, path: NodePath, text: str) -> None:
        """Replace the comment's text (after the move; the root's is the game's)."""
        node = self.node(path)
        comment = with_comment_text(node.comment, text)
        if comment != node.comment:
            self._checkpoint(path)
            node.comment = comment

    def toggle_nag(self, path: NodePath, nag: int) -> None:
        """Set `nag` in its group (replacing the group's other one), or clear it if set."""
        node = self.node(path)
        group = MOVE_NAGS if nag in MOVE_NAGS else POSITION_NAGS if nag in POSITION_NAGS else ()
        if not path or not group:
            raise ValueError(f"no NAG {nag} at {path}")
        self._checkpoint(path)
        had = nag in node.nags
        node.nags.difference_update(group)
        if not had:
            node.nags.add(nag)

    def shapes(self, path: NodePath) -> list[Shape]:
        return [(a.tail, a.head, a.color) for a in self.node(path).arrows()]

    def set_shapes(self, path: NodePath, shapes: Iterable[Shape]) -> None:
        """The node's arrows and highlights (`[%cal]` / `[%csl]`); unknown colours dropped."""
        node = self.node(path)
        arrows = [pgn.Arrow(t, h, color=c) for t, h, c in shapes if c in SHAPE_COLORS]
        if [(a.tail, a.head, a.color) for a in arrows] == self.shapes(path):
            return
        self._checkpoint(path)
        node.set_arrows(arrows)

    def set_headers(self, headers: Mapping[str, str]) -> None:
        """Set headers; an empty value removes one, or for the Seven Tag Roster restores its
        unknown value (`?`, `????.??.??`, `*`). The others are kept."""
        values = {k: v.strip() or ROSTER_UNKNOWN.get(k, "") for k, v in headers.items()}
        current = self.game.headers
        if all(current.get(k, "") == v for k, v in values.items()):
            return
        self._checkpoint(())
        for key, value in values.items():
            if value:
                current[key] = value
            elif key in current:
                del current[key]

    # -- undo -----------------------------------------------------------------------------------

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self, shown: NodePath) -> NodePath | None:
        """Undo the last edit; the path it was made at (`None`: nothing to undo)."""
        return self._swap(self._undo, self._redo, shown)

    def redo(self, shown: NodePath) -> NodePath | None:
        return self._swap(self._redo, self._undo, shown)

    def _swap(
        self,
        source: list[tuple[str, NodePath]],
        target: list[tuple[str, NodePath]],
        shown: NodePath,
    ) -> NodePath | None:
        if not source:
            return None
        text, path = source.pop()
        target.append((self.pgn(), shown))
        game = read_game(io.StringIO(text))
        assert game is not None
        self.game = game
        self.changed = True
        return path if self.has(path) else ()

    def _checkpoint(self, path: NodePath) -> None:
        self._undo.append((self.pgn(), path))
        del self._undo[:-MAX_UNDO]
        self._redo.clear()
        self.changed = True

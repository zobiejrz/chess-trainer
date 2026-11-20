"""The analysis board's move text. See SPEC.md §15.3.

The main line flows as text; a move with one alternative is followed by it inline, in
parentheses; a move with two or more ends the row, each alternative gets a row of its own one
level deeper, and the main line goes on in a new row. Comments follow their move, muted; comment
commands are never shown. Rendered as rich text in a `QTextBrowser`: every move is a link to its
node, the shown one highlighted and kept in view.

Nothing here recurses on the tree's depth (the layout keeps the lines it is inside on a stack of
its own), and the moves' SAN and numbers come from one call for the whole tree (`tree_sans`), so
a variation nested thousands deep renders too.
"""

from __future__ import annotations

import html
from collections.abc import Iterator
from dataclasses import dataclass, field

from PySide6.QtCore import QPoint, QUrl, Signal
from PySide6.QtGui import QContextMenuEvent, QPalette, QTextCursor
from PySide6.QtWidgets import QFrame, QTextBrowser, QWidget

from chess_trainer.analysis import AnalysisTree, NodePath, comment_text, nag_suffix
from chess_trainer.chesscore import pgn

INDENT_PX = 14
"""Each level of variation rows is indented by this much."""


HREF_FORMAT = "n:{}"
"""A move's link: its number in the move text, in reading order (`MoveText` keeps the nodes, so
a link's length does not grow with the move's depth)."""
MAIN_STYLE = "font-weight:600"
CURRENT_STYLE = ";background-color:{};color:{}"


def href_number(href: str) -> int | None:
    """The move number of a link's `href`; `None` for anything else."""
    prefix = HREF_FORMAT.format("")
    body = href[len(prefix) :]
    if not href.startswith(prefix) or not body.isascii() or not body.isdigit():
        return None
    return int(body)


@dataclass
class _Row:
    depth: int
    parts: list[str] = field(default_factory=list)


class _Builder:
    """Lays the tree out as rows of HTML fragments (see the module)."""

    def __init__(
        self,
        game: pgn.Game,
        current: pgn.GameNode | None,
        highlight: tuple[str, str],
        muted: str,
    ) -> None:
        self.rows: list[_Row] = []
        self.row = _Row(0)
        self.nodes: list[pgn.ChildNode] = []
        """The moves linked, by their number (`HREF_FORMAT`)."""
        self.current: int | None = None
        """The number of the `current` move (`None`: the start is shown)."""
        self._game = game
        self._sans = pgn.tree_sans(game)
        self._current = current
        self._highlight = highlight
        self._muted = muted
        self._opening = False
        """The next part opens a parenthesis."""

    def build(self) -> str:
        game = self._game
        self._comment(game.comment)
        if game.variations:
            lines = [self._line(game, 0, 0, main=True)]
            while lines:  # each line yields the alternatives it opens, laid out before it goes on
                opened = next(lines[-1], None)
                if opened is None:
                    lines.pop()
                else:
                    parent, index, depth = opened
                    lines.append(self._line(parent, index, depth, main=False))
        self._flush()
        return "".join(
            f'<div style="margin-left:{row.depth * INDENT_PX}px">{" ".join(row.parts)}</div>'
            for row in self.rows
            if row.parts
        )

    def _flush(self) -> None:
        self.rows.append(self.row)

    def _add(self, part: str) -> None:
        if self._opening:
            part, self._opening = "(" + part, False
        self.row.parts.append(part)

    def _close(self) -> None:
        if self.row.parts:
            self.row.parts[-1] += ")"
        else:
            self.row.parts.append(")")

    def _comment(self, comment: str) -> bool:
        text = comment_text(comment)
        if text:
            self.row.parts.append(f'<span style="color:{self._muted}">{html.escape(text)}</span>')
        return bool(text)

    def _move(self, node: pgn.ChildNode, numbered: bool, main: bool) -> None:
        san, number, white = self._sans[node]
        prefix = f"{number}. " if white else f"{number}… " if numbered else ""
        text = html.escape(prefix + san + nag_suffix(node.nags))
        style = MAIN_STYLE if main else ""
        if node is self._current:
            style += CURRENT_STYLE.format(*self._highlight)
            self.current = len(self.nodes)
        href = HREF_FORMAT.format(len(self.nodes))
        self.nodes.append(node)
        self._add(f'<a href="{href}" style="{style}">{text}</a>')

    def _line(
        self, parent: pgn.GameNode, index: int, depth: int, *, main: bool
    ) -> Iterator[tuple[pgn.GameNode, int, int]]:
        """`parent.variations[index]` and its main continuations, with their alternatives: each
        alternative line is yielded as `(parent, index, depth)` and laid out by the caller
        before this line goes on."""
        node = parent.variations[index]
        numbered = True
        first = True
        while True:
            self._move(node, numbered, main)
            numbered = self._comment(node.comment)
            # a side line's own alternatives (its siblings) are laid out by the caller
            alternatives = range(1, len(parent.variations)) if index == 0 or not first else ()
            first = False
            if len(alternatives) == 1:
                self._opening = True
                yield parent, 1, depth
                self._close()
                numbered = True
            elif alternatives:
                self._flush()
                for alternative in alternatives:
                    self.row = _Row(depth + 1)
                    yield parent, alternative, depth + 1
                    self._flush()
                self.row = _Row(depth)
                numbered = True
            if not node.variations:
                return
            parent, node, index = node, node.variations[0], 0


def _render(
    tree: AnalysisTree, current: NodePath, highlight: tuple[str, str], muted: str
) -> tuple[str, list[pgn.ChildNode], int | None]:
    """The rich text, the moves linked (by number) and the number of the `current` move."""
    shown = tree.node(current) if tree.has(current) else None
    builder = _Builder(tree.game, shown, highlight, muted)
    text = builder.build()
    return text, builder.nodes, builder.current


def move_text_html(
    tree: AnalysisTree, current: NodePath, highlight: tuple[str, str], muted: str
) -> str:
    """The tree as rich text, the node at `current` in `highlight`'s (background, text)
    colours."""
    return _render(tree, current, highlight, muted)[0]


class MoveText(QTextBrowser):
    """Shows the move text; a click on a move asks for its node (`node_chosen`), a right-click
    for its menu (`menu_requested`)."""

    node_chosen = Signal(object)
    """The clicked move's `NodePath`."""
    menu_requested = Signal(object, QPoint)
    """A move's `NodePath` and the global position of the right-click."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("moveText")
        self.setOpenLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.anchorClicked.connect(self._on_anchor)
        self._current: NodePath = ()
        self._nodes: list[pgn.ChildNode] = []
        """The moves shown, by their link's number."""

    def show_tree(self, tree: AnalysisTree, current: NodePath) -> None:
        """Render `tree`, keep the scroll position and bring `current` into view."""
        palette = self.palette()
        text = palette.color(QPalette.ColorRole.Text).name()
        muted = palette.color(QPalette.ColorRole.PlaceholderText).name()
        highlight = (
            palette.color(QPalette.ColorRole.Highlight).name(),
            palette.color(QPalette.ColorRole.HighlightedText).name(),
        )
        self.document().setDefaultStyleSheet(f"a {{ text-decoration: none; color: {text}; }}")
        scroll = self.verticalScrollBar().value()
        html_text, self._nodes, number = _render(tree, current, highlight, muted)
        self.setHtml(html_text)
        self.verticalScrollBar().setValue(scroll)
        self._current = current
        self._reveal(None if number is None else HREF_FORMAT.format(number))

    def _reveal(self, href: str | None) -> None:
        """Scroll as little as needed to show the move linked to `href` (none: the top)."""
        block = self.document().begin()
        while href is not None and block.isValid():
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                if fragment.isValid() and fragment.charFormat().anchorHref() == href:
                    cursor = QTextCursor(self.document())
                    cursor.setPosition(fragment.position())
                    self.setTextCursor(cursor)
                    self.ensureCursorVisible()
                    return
                it += 1
            block = block.next()
        if not self._current:
            self.verticalScrollBar().setValue(0)

    def _path(self, href: str) -> NodePath | None:
        """The path of the move linked to `href`, if any."""
        number = href_number(href)
        if number is None or number >= len(self._nodes):
            return None
        try:
            return AnalysisTree.path_of(self._nodes[number])
        except ValueError:  # no longer in the tree (the text is redrawn after every edit)
            return None

    def _on_anchor(self, url: QUrl) -> None:
        path = self._path(url.toString())
        if path is not None:
            self.node_chosen.emit(path)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        path = self._path(self.anchorAt(event.pos()))
        if path is not None and path:
            self.menu_requested.emit(path, event.globalPos())

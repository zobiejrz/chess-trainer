"""The analysis board's move text. See SPEC.md §15.3.

The main line flows as text; a move with one alternative is followed by it inline, in
parentheses; a move with two or more ends the row, each alternative gets a row of its own one
level deeper, and the main line goes on in a new row. Comments follow their move, muted; comment
commands are never shown. Rendered as rich text in a `QTextBrowser`: every move is a link to its
node's path, the shown one highlighted and kept in view.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field

import chess.pgn
from PySide6.QtCore import QPoint, QUrl, Signal
from PySide6.QtGui import QContextMenuEvent, QPalette, QTextCursor
from PySide6.QtWidgets import QFrame, QTextBrowser, QWidget

from chess_trainer.analysis import AnalysisTree, NodePath, comment_text, nag_suffix

INDENT_PX = 14
"""Each level of variation rows is indented by this much."""


HREF_FORMAT = "n:{}"
"""A move's link: its node's path, child indices joined by dots."""
MAIN_STYLE = "font-weight:600"
CURRENT_STYLE = ";background-color:{};color:{}"


def path_href(path: NodePath) -> str:
    return HREF_FORMAT.format(".".join(map(str, path)))


def href_path(href: str) -> NodePath | None:
    prefix = HREF_FORMAT.format("")
    if not href.startswith(prefix):
        return None
    body = href[len(prefix) :]
    try:
        return tuple(int(part) for part in body.split(".")) if body else ()
    except ValueError:
        return None


@dataclass
class _Row:
    depth: int
    parts: list[str] = field(default_factory=list)


class _Builder:
    """Lays the tree out as rows of HTML fragments (see the module)."""

    def __init__(self, current: NodePath, highlight: tuple[str, str], muted: str) -> None:
        self.rows: list[_Row] = []
        self.row = _Row(0)
        self._current = current
        self._highlight = highlight
        self._muted = muted
        self._opening = False
        """The next part opens a parenthesis."""

    def build(self, game: chess.pgn.Game) -> str:
        self._comment(game.comment)
        if game.variations:
            self._line(game, 0, 0, main=True)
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

    def _move(self, node: chess.pgn.ChildNode, numbered: bool, main: bool) -> None:
        board = node.parent.board()
        number = board.fullmove_number
        prefix = f"{number}. " if board.turn == chess.WHITE else f"{number}… " if numbered else ""
        text = html.escape(prefix + node.san() + nag_suffix(node.nags))
        path = AnalysisTree.path_of(node)
        style = MAIN_STYLE if main else ""
        if path == self._current:
            style += CURRENT_STYLE.format(*self._highlight)
        self._add(f'<a href="{path_href(path)}" style="{style}">{text}</a>')

    def _line(self, parent: chess.pgn.GameNode, index: int, depth: int, *, main: bool) -> None:
        """`parent.variations[index]` and its main continuations, with their alternatives."""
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
                self._line(parent, 1, depth, main=False)
                self._close()
                numbered = True
            elif alternatives:
                self._flush()
                for alternative in alternatives:
                    self.row = _Row(depth + 1)
                    self._line(parent, alternative, depth + 1, main=False)
                    self._flush()
                self.row = _Row(depth)
                numbered = True
            if not node.variations:
                return
            parent, node, index = node, node.variations[0], 0


def move_text_html(
    tree: AnalysisTree, current: NodePath, highlight: tuple[str, str], muted: str
) -> str:
    """The tree as rich text, the node at `current` in `highlight`'s (background, text)
    colours."""
    return _Builder(current, highlight, muted).build(tree.game)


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
        self.setHtml(move_text_html(tree, current, highlight, muted))
        self.verticalScrollBar().setValue(scroll)
        self._current = current
        self._reveal(path_href(current))

    def _reveal(self, href: str) -> None:
        """Scroll as little as needed to show the move linked to `href` (none: the top)."""
        block = self.document().begin()
        while block.isValid():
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

    def _on_anchor(self, url: QUrl) -> None:
        path = href_path(url.toString())
        if path is not None:
            self.node_chosen.emit(path)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        path = href_path(self.anchorAt(event.pos()))
        if path is not None and path:
            self.menu_requested.emit(path, event.globalPos())

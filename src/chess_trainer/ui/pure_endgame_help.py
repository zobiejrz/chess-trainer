"""The "?" window of a Pure Endgames card: how to win (or hold) it, briefly, with diagrams. See
SPEC.md §12.19.

Each card has a few steps: a paragraph and, where a picture helps, a diagram (a thumbnail in the
user's board colours and pieces, `ui/mini_board.py`) captioned with the side to move, or
"Checkmate" / "Stalemate". The window is modal, scrolls, and has only a Close button.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import chesscore
from chess_trainer.i18n import tr, tr_key
from chess_trainer.pure_endgames import Card
from chess_trainer.ui.mini_board import MiniBoards
from chess_trainer.ui.pure_endgames_section import card_goal, card_name
from chess_trainer.ui.theme import BoardTheme

WIDTH, HEIGHT = 620, 640
DIAGRAM = 168
"""A diagram's side in logical pixels."""

_STYLE = """
#helpTitle { font-size: 20px; font-weight: 600; }
#diagramCaption { color: palette(placeholder-text); font-size: 12px; }
"""


@dataclass(frozen=True, slots=True)
class HelpStep:
    """A paragraph (a message key) and an optional diagram (a FEN)."""

    text: str
    fen: str | None = None


HELP: dict[str, tuple[HelpStep, ...]] = {
    "kqk": (
        HelpStep(tr_key("pure_endgames.help.kqk.1"), fen="8/8/8/3k4/8/2Q5/8/4K3 w - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.kqk.2"), fen="4k3/Q7/8/8/8/8/8/4K3 w - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.kqk.3"), fen="4k3/4Q3/4K3/8/8/8/8/8 b - - 0 1"),
    ),
    "krk": (
        HelpStep(tr_key("pure_endgames.help.krk.1"), fen="8/8/8/4k3/R7/8/8/4K3 w - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.krk.2"), fen="8/8/4k3/R7/4K3/8/8/8 w - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.krk.3"), fen="R3k3/8/4K3/8/8/8/8/8 b - - 0 1"),
    ),
    "kpk_win": (
        HelpStep(tr_key("pure_endgames.help.kpk_win.1")),
        HelpStep(tr_key("pure_endgames.help.kpk_win.2"), fen="4k3/8/4K3/4P3/8/8/8/8 b - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.kpk_win.3"), fen="4k3/8/4K3/8/4P3/8/8/8 w - - 0 1"),
    ),
    "kpk_draw": (
        HelpStep(tr_key("pure_endgames.help.kpk_draw.1")),
        HelpStep(tr_key("pure_endgames.help.kpk_draw.2"), fen="8/4k3/8/4K3/4P3/8/8/8 w - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.kpk_draw.3"), fen="4k3/4P3/4K3/8/8/8/8/8 b - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.kpk_draw.4")),
    ),
    "kqkp": (
        HelpStep(tr_key("pure_endgames.help.kqkp.1"), fen="8/8/8/8/8/3Q4/3p4/3k2K1 w - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.kqkp.2")),
    ),
    "krkp": (
        HelpStep(tr_key("pure_endgames.help.krkp.1"), fen="4R3/8/8/8/2K2k2/4p3/8/8 w - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.krkp.2")),
    ),
    "kbbk": (
        HelpStep(tr_key("pure_endgames.help.kbbk.1"), fen="8/8/4k3/8/3BB3/8/8/4K3 w - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.kbbk.2")),
        HelpStep(tr_key("pure_endgames.help.kbbk.3"), fen="7k/5B2/6K1/4B3/8/8/8/8 b - - 0 1"),
    ),
    "kbnk": (
        HelpStep(tr_key("pure_endgames.help.kbnk.1")),
        HelpStep(tr_key("pure_endgames.help.kbnk.2")),
        HelpStep(tr_key("pure_endgames.help.kbnk.3"), fen="7k/8/6KN/4B3/8/8/8/8 b - - 0 1"),
    ),
    "krrk": (
        HelpStep(tr_key("pure_endgames.help.krrk.1"), fen="8/8/8/4k3/R7/1R6/8/4K3 w - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.krrk.2")),
        HelpStep(tr_key("pure_endgames.help.krrk.3"), fen="1R2k3/R7/8/8/8/8/8/4K3 b - - 0 1"),
    ),
    "kqrk": (
        HelpStep(tr_key("pure_endgames.help.kqrk.1"), fen="8/8/8/4k3/R7/1Q6/8/4K3 w - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.kqrk.2"), fen="R3k3/1Q6/8/8/8/8/8/4K3 b - - 0 1"),
    ),
    "kqkr": (
        HelpStep(tr_key("pure_endgames.help.kqkr.1"), fen="8/8/3k4/8/2r5/8/4Q3/4K3 w - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.kqkr.2")),
    ),
    "lucena": (
        HelpStep(tr_key("pure_endgames.help.lucena.1"), fen="3K4/3P1k2/8/8/8/8/r7/4R3 w - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.lucena.2")),
    ),
    "philidor": (
        HelpStep(tr_key("pure_endgames.help.philidor.1"), fen="4k3/R7/1r6/3KP3/8/8/8/8 b - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.philidor.2"), fen="4k3/R7/4P3/3K4/8/8/8/1r6 w - - 0 1"),
    ),
    "vancura": (
        HelpStep(tr_key("pure_endgames.help.vancura.1"), fen="R7/6k1/P4r2/8/8/8/1K6/8 b - - 0 1"),
        HelpStep(tr_key("pure_endgames.help.vancura.2")),
    ),
}
"""Each card's steps, by card id (a card without any shows only its goal)."""

type HelpViewer = Callable[[Card, BoardTheme], None]
"""Shows the help of a card in a theme (tests replace the modal dialog)."""


def diagram_caption(board: chesscore.Board) -> str:
    if board.is_checkmate():
        return tr("pure_endgames.help.checkmate")
    if board.is_stalemate():
        return tr("pure_endgames.help.stalemate")
    if board.turn == chesscore.WHITE:
        return tr("pure_endgames.help.white_to_move")
    return tr("pure_endgames.help.black_to_move")


def qt_help_viewer(parent: QWidget) -> HelpViewer:
    """Shows the modal help window over `parent`."""

    def show(card: Card, theme: BoardTheme) -> None:
        PureEndgameHelpDialog(card, theme, parent).exec()

    return show


def _label(text: str, name: str | None = None) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    if name is not None:
        label.setObjectName(name)
    return label


class PureEndgameHelpDialog(QDialog):
    """How to play one card. `paragraphs` and `diagrams` hold the step widgets, in order."""

    def __init__(self, card: Card, theme: BoardTheme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        name = card_name(card)
        self.setWindowTitle(tr("pure_endgames.help.title", name=name))
        self.setStyleSheet(_STYLE)
        self.resize(WIDTH, HEIGHT)
        self.paragraphs: list[QLabel] = []
        self.diagrams: list[QLabel] = []
        boards = MiniBoards(theme)
        # the dialog is not on a screen yet: its parent's pixel ratio (else the primary screen's)
        screen = parent.screen() if parent is not None else self.screen()
        ratio = screen.devicePixelRatio() if screen is not None else self.devicePixelRatioF()

        column = QWidget()
        column_layout = QVBoxLayout(column)
        column_layout.setContentsMargins(20, 16, 20, 16)
        column_layout.setSpacing(14)
        self.title_label = _label(name, "helpTitle")
        self.goal_label = _label(card_goal(card), "muted")
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(self.title_label)
        heading.addWidget(self.goal_label)
        column_layout.addLayout(heading)
        for step in HELP.get(card.id, ()):
            paragraph = _label(tr(step.text))
            paragraph.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            self.paragraphs.append(paragraph)
            if step.fen is None:
                column_layout.addWidget(paragraph)
                continue
            board = chesscore.Board(step.fen)
            diagram = QLabel()
            diagram.setPixmap(boards.pixmap(board, DIAGRAM, ratio))
            diagram.setFixedSize(DIAGRAM, DIAGRAM)
            self.diagrams.append(diagram)
            caption = _label(diagram_caption(board), "diagramCaption")
            caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
            picture = QVBoxLayout()
            picture.setSpacing(4)
            picture.addWidget(diagram)
            picture.addWidget(caption)
            picture.addStretch(1)
            row = QHBoxLayout()
            row.setSpacing(16)
            row.addLayout(picture)
            row.addWidget(paragraph, 1)
            column_layout.addLayout(row)
        column_layout.addStretch(1)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setWidget(column)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        self.close_button = buttons.button(QDialogButtonBox.StandardButton.Close)
        self.close_button.setText(tr("pure_endgames.help.close"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 12)
        layout.addWidget(self.scroll_area, 1)
        button_row = QHBoxLayout()
        button_row.setContentsMargins(20, 0, 20, 0)
        button_row.addWidget(buttons)
        layout.addLayout(button_row)

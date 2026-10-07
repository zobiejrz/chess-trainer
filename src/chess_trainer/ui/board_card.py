"""Cards with a board thumbnail on a scrolling page of cards. See SPEC.md §12.13 and §14.4.

Shared by the endgame and the opening training pages: a card is a fixed-width frame with a static
board thumbnail and a name of up to two lines over whatever the page adds below; the page is a
centred column of at most `MAX_PAGE_WIDTH` that scrolls vertically.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

THUMBNAIL = 168
"""Side of a card's board thumbnail, in logical pixels."""
CARD_PADDING = 12
MAX_PAGE_WIDTH = 1240


class BoardCard(QFrame):
    """A card: the thumbnail and the name; subclasses add to `body` below them."""

    def __init__(self, object_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setFixedWidth(THUMBNAIL + 2 * CARD_PADDING)
        self.board_label = QLabel()
        self.board_label.setFixedSize(THUMBNAIL, THUMBNAIL)
        self.name_label = QLabel()
        self.name_label.setObjectName("cardName")
        self.name_label.setWordWrap(True)
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.name_label.setFixedHeight(2 * self.name_label.fontMetrics().lineSpacing() + 2)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(CARD_PADDING, CARD_PADDING, CARD_PADDING, CARD_PADDING)
        self.body.setSpacing(8)
        self.body.addWidget(self.board_label)
        self.body.addWidget(self.name_label)


def card_page() -> tuple[QScrollArea, QVBoxLayout]:
    """A vertically scrolling page whose content is a centred column; returns the scroll area
    and the column's layout (margins and spacing set, nothing in it yet)."""
    column = QWidget()
    column.setMaximumWidth(MAX_PAGE_WIDTH)
    column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
    column_layout = QVBoxLayout(column)
    column_layout.setContentsMargins(24, 24, 24, 24)
    column_layout.setSpacing(8)
    content = QWidget()
    # The centring row's minimum height is the column's height at its *minimum* width (one card
    # per line), which the scroll area would stretch the page to; ignore it so the page is as
    # tall as its height for the viewport's width (the layout's heightForWidth).
    content.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
    centre = QHBoxLayout(content)
    centre.setContentsMargins(0, 0, 0, 0)
    centre.addStretch(1)
    centre.addWidget(column, 100)
    centre.addStretch(1)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidget(content)
    return scroll, column_layout

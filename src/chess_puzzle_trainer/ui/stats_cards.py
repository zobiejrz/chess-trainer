"""A statistics page of cards under group headings, sortable. See SPEC.md §8, §12.12, §14.6.

The shared frame of the endgame and the opening statistics pages: a back button, a title and a
caption, a "Sort by" selector with a button that reverses the order, and a vertically scrolling
list with one heading per group and under it one card per row, whose figures wrap onto further
lines rather than scrolling sideways. A subclass reads its rows and turns them into headings and
card texts; every text is rebuilt after a language switch (§8.1).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from chess_puzzle_trainer.i18n import tr
from chess_puzzle_trainer.ui.flow_layout import FlowLayout
from chess_puzzle_trainer.ui.i18n import Texts, on_language_changed
from chess_puzzle_trainer.ui.widgets import ComboBox

_STYLE = """
#title { font-size: 22px; font-weight: 600; }
#empty { font-size: 15px; color: palette(placeholder-text); }
#endgameRow { border: 1px solid palette(mid); border-radius: 6px; background: palette(base); }
#endgameName { font-weight: 600; }
#bandHeading { font-size: 15px; font-weight: 600; padding-top: 6px; }
#cellValue { font-size: 15px; }
"""

CELL_WIDTH = 104
"""Every figure of a card has this width, so the figures of different cards line up."""


def _label(text: str = "", name: str | None = None) -> QLabel:
    label = QLabel(text)
    if name is not None:
        label.setObjectName(name)
    label.setWordWrap(True)
    return label


@dataclass(frozen=True, slots=True)
class PageKeys:
    """The page's own texts (message keys)."""

    back: str
    back_tip: str
    title: str
    caption: str
    empty: str
    sort_by: str
    order_tip: str


@dataclass(frozen=True, slots=True)
class CardText:
    """What one card shows: name, task (beside the name), then the figures."""

    name: str
    task: str
    figures: Sequence[str]


class StatsCell(QWidget):
    """One figure with its small caption above it."""

    def __init__(self, caption: str, value: str, tip: str) -> None:
        super().__init__()
        self.caption = _label(caption, "caption")
        self.caption.setWordWrap(False)
        self.value = _label(value, "cellValue")
        self.value.setWordWrap(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.caption)
        layout.addWidget(self.value)
        self.setFixedWidth(CELL_WIDTH)
        self.setToolTip(tip)


class StatsCard(QFrame):
    """One row: its name, the task, and the figures wrapping onto as many lines as the width
    needs. `headers` and `tips` are the message keys of every column, name and task first."""

    def __init__(
        self,
        name: str,
        task: str,
        figures: Sequence[str],
        headers: Sequence[str],
        tips: Sequence[str],
    ) -> None:
        super().__init__()
        self.setObjectName("endgameRow")
        self.name = name
        self.task = task
        self.figures = list(figures)
        self.name_label = _label(name, "endgameName")
        self.task_label = _label(task, "muted")
        self.name_label.setToolTip(tr(tips[0]))
        self.task_label.setToolTip(tr(tips[1]))
        title = QHBoxLayout()
        title.setContentsMargins(0, 0, 0, 0)
        title.setSpacing(12)
        title.addWidget(self.name_label, 1)
        title.addWidget(self.task_label, 0, Qt.AlignmentFlag.AlignRight)
        self.cells = [
            StatsCell(tr(headers[2 + i]), value, tr(tips[2 + i])) for i, value in enumerate(figures)
        ]
        flow = FlowLayout(h_spacing=8, v_spacing=6)
        for cell in self.cells:
            flow.addWidget(cell)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(6)
        layout.addLayout(title)
        layout.addLayout(flow)

    def texts(self) -> list[str]:
        """Name, task, then the figures: what the page's columns name."""
        return [self.name, self.task, *self.figures]

    def rows_of_figures(self) -> int:
        """How many lines the figures are on now."""
        return len({cell.y() for cell in self.cells})


class StatsCardsView(QWidget):
    """The page frame; the back button emits `back_requested`. Subclasses implement
    `_read_rows`, `_has_rows` and `_sections`, and may override `_card`."""

    back_requested = Signal()

    def __init__(
        self,
        keys: PageKeys,
        columns: Sequence[Enum],
        headers: Sequence[str],
        tips: Sequence[str],
        descending_first: frozenset[Enum],
        default_sort: Enum,
        parent: QWidget | None = None,
    ) -> None:
        """`columns` are what the cards can be sorted by, name and task first, with their
        `headers` and `tips` (message keys); `descending_first` start with the biggest."""
        super().__init__(parent)
        self._columns = tuple(columns)
        self._headers = tuple(headers)
        self._tips = tuple(tips)
        self._descending_first = descending_first
        self._sort: tuple[Enum, bool] = (default_sort, default_sort in descending_first)
        """The sort column and whether it is descending."""
        self._cards: list[tuple[str, list[StatsCard]]] = []
        self._texts = Texts()

        self.back_button = QPushButton()
        self._texts.bind(self.back_button.setText, keys.back)
        self.back_button.setObjectName("backButton")
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.setShortcut(QKeySequence(QKeySequence.StandardKey.Back))
        self._texts.bind(self.back_button.setToolTip, keys.back_tip)
        self.back_button.clicked.connect(lambda: self.back_requested.emit())
        self.title_label = _label(name="title")
        self._texts.bind(self.title_label.setText, keys.title)
        self.caption_label = _label(name="muted")
        self._texts.bind(self.caption_label.setText, keys.caption)
        self.empty_label = _label("", "empty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._texts.bind(self.empty_label.setText, keys.empty)

        self.sort_combo = ComboBox()
        for column in self._columns:
            self.sort_combo.addItem("", column)
        self.sort_combo.activated.connect(self._on_sort_chosen)
        self.order_button = QPushButton()
        self.order_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.order_button.clicked.connect(self._reverse_sort)
        self._texts.bind(self.order_button.setToolTip, keys.order_tip)
        sort_label = QLabel()
        self._texts.bind(sort_label.setText, keys.sort_by)
        self.sort_bar = QWidget()
        bar = QHBoxLayout(self.sort_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        bar.addWidget(sort_label)
        bar.addWidget(self.sort_combo)
        bar.addWidget(self.order_button)
        bar.addStretch(1)

        # The rows are cards whose figures wrap onto further lines: no sideways scrolling.
        self.list_widget = QWidget()
        self.list_layout = QVBoxLayout(self.list_widget)
        self.list_layout.setContentsMargins(0, 0, 12, 12)
        self.list_layout.setSpacing(8)
        self.list_scroll = QScrollArea()
        self.list_scroll.setWidgetResizable(True)
        self.list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_scroll.setWidget(self.list_widget)
        self._sync_sort_controls()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 16)
        layout.setSpacing(4)
        layout.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.title_label)
        layout.addWidget(self.caption_label)
        layout.addSpacing(8)
        layout.addWidget(self.sort_bar)
        layout.addSpacing(4)
        layout.addWidget(self.empty_label, 1)
        layout.addWidget(self.list_scroll, 1)
        self.setStyleSheet(_STYLE)
        on_language_changed(self, self.retranslate)

    # -- for subclasses ---------------------------------------------------------------------

    def _read_rows(self) -> None:
        """Re-read the rows (a storage error is logged and gives none)."""
        raise NotImplementedError

    def _has_rows(self) -> bool:
        raise NotImplementedError

    def _sections(self, column: Enum, descending: bool) -> list[tuple[str, list[CardText]]]:
        """The headings in order, each with its cards' texts sorted by `column`."""
        raise NotImplementedError

    def _card(self, text: CardText) -> StatsCard:
        return StatsCard(text.name, text.task, text.figures, self._headers, self._tips)

    # -- public -----------------------------------------------------------------------------

    @property
    def cards(self) -> list[tuple[str, list[StatsCard]]]:
        """The group headings as shown, each with its row cards in order."""
        return self._cards

    @property
    def sort(self) -> tuple[Enum, bool]:
        """The sort column and whether it is descending."""
        return self._sort

    def retranslate(self) -> None:
        """Show every text in the current language (§8.1)."""
        self._texts.apply()
        self._sync_sort_controls()
        self._fill()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        """Re-read the rows; keeps the sort."""
        self._read_rows()
        self._fill()

    def sort_by(self, column: Enum, descending: bool | None = None) -> None:
        """Sort each group by `column` (its natural direction unless `descending` is given)."""
        if descending is None:
            descending = column in self._descending_first
        self._sort = (column, descending)
        self._sync_sort_controls()
        self._fill()

    # -- internals --------------------------------------------------------------------------

    def _on_sort_chosen(self, index: int) -> None:
        self.sort_by(self.sort_combo.itemData(index))

    def _reverse_sort(self) -> None:
        column, descending = self._sort
        self.sort_by(column, not descending)

    def _sync_sort_controls(self) -> None:
        column, descending = self._sort
        for index, key in enumerate(self._headers):
            self.sort_combo.setItemText(index, tr(key))
        self.sort_combo.blockSignals(True)
        self.sort_combo.setCurrentIndex(self._columns.index(column))
        self.sort_combo.blockSignals(False)
        self.order_button.setText("▼" if descending else "▲")

    def _clear_list(self) -> None:
        layout = self.list_layout
        while (item := layout.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _fill(self) -> None:
        column, descending = self._sort
        has_rows = self._has_rows()
        sections = self._sections(column, descending)
        self._clear_list()
        self._cards = []
        self.empty_label.setVisible(not has_rows)
        self.list_scroll.setVisible(has_rows)
        self.sort_bar.setVisible(has_rows)
        self.caption_label.setVisible(has_rows)
        for heading, texts in sections:
            self.list_layout.addWidget(_label(heading, "bandHeading"))
            cards = []
            for text in texts:
                card = self._card(text)
                self.list_layout.addWidget(card)
                cards.append(card)
            self._cards.append((heading, cards))
        self.list_layout.addStretch(1)

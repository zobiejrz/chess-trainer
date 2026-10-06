"""The endgame statistics page, opened from endgame training. See SPEC.md §8 and §12.12.

A thin view over the Qt-free `stats` endgame rows: one heading per rating band and under it one
card per endgame type and task, its figures wrapping onto further lines rather than scrolling
sideways. A "Sort by" selector orders the cards within each band; the button beside it reverses
the order. The figures are reread each time the page is shown, and every text is rebuilt after
a language switch (§8.1).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterable, Sequence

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

from chess_puzzle_trainer.clock import Instant
from chess_puzzle_trainer.endgames import BANDS, EndgameAggregate, Role, load_index
from chess_puzzle_trainer.i18n import format_day_month_year, tr, tr_key
from chess_puzzle_trainer.settings import SettingsStore
from chess_puzzle_trainer.stats import (
    BandGroup,
    EndgameColumn,
    EndgameRow,
    build_rows,
    group_by_band,
)
from chess_puzzle_trainer.storage import StorageError
from chess_puzzle_trainer.ui.flow_layout import FlowLayout
from chess_puzzle_trainer.ui.formatting import format_score
from chess_puzzle_trainer.ui.i18n import Texts, on_language_changed
from chess_puzzle_trainer.ui.stats_view import format_time
from chess_puzzle_trainer.ui.widgets import ComboBox

_log = logging.getLogger(__name__)

_STYLE = """
#title { font-size: 22px; font-weight: 600; }
#empty { font-size: 15px; color: palette(placeholder-text); }
#endgameRow { border: 1px solid palette(mid); border-radius: 6px; background: palette(base); }
#endgameName { font-weight: 600; }
#bandHeading { font-size: 15px; font-weight: 600; padding-top: 6px; }
#cellValue { font-size: 15px; }
"""

Statistics = Callable[[], Iterable[EndgameAggregate]]

ENDGAME_COLUMNS = (
    EndgameColumn.NAME,
    EndgameColumn.ROLE,
    EndgameColumn.ATTEMPTS,
    EndgameColumn.COMPLETED,
    EndgameColumn.FAILED,
    EndgameColumn.ACCURACY,
    EndgameColumn.LEARNED,
    EndgameColumn.AVERAGE_TIME,
    EndgameColumn.BEST_TIME,
    EndgameColumn.HINTS,
    EndgameColumn.FEATURED,
    EndgameColumn.LAST,
)
ENDGAME_HEADERS = (
    tr_key("endgames.stats.column.name"),
    tr_key("endgames.stats.column.role"),
    tr_key("endgames.stats.column.attempts"),
    tr_key("endgames.stats.column.completed"),
    tr_key("endgames.stats.column.failed"),
    tr_key("endgames.stats.column.accuracy"),
    tr_key("endgames.stats.column.learned"),
    tr_key("endgames.stats.column.average_time"),
    tr_key("endgames.stats.column.best_time"),
    tr_key("endgames.stats.column.hints"),
    tr_key("endgames.stats.column.featured"),
    tr_key("endgames.stats.column.last"),
)
ENDGAME_HEADER_TIPS = (
    tr_key("endgames.stats.column_tip.name"),
    tr_key("endgames.stats.column_tip.role"),
    tr_key("endgames.stats.column_tip.attempts"),
    tr_key("endgames.stats.column_tip.completed"),
    tr_key("endgames.stats.column_tip.failed"),
    tr_key("endgames.stats.column_tip.accuracy"),
    tr_key("endgames.stats.column_tip.learned"),
    tr_key("endgames.stats.column_tip.average_time"),
    tr_key("endgames.stats.column_tip.best_time"),
    tr_key("endgames.stats.column_tip.hints"),
    tr_key("endgames.stats.column_tip.featured"),
    tr_key("endgames.stats.column_tip.last"),
)
ENDGAME_BAND_KEYS = dict(
    zip(
        BANDS,
        (
            tr_key("endgames.stats.band.unrated"),
            tr_key("endgames.stats.band.E"),
            tr_key("endgames.stats.band.D"),
            tr_key("endgames.stats.band.C"),
            tr_key("endgames.stats.band.B"),
            tr_key("endgames.stats.band.A"),
            tr_key("endgames.stats.band.expert"),
        ),
        strict=True,
    )
)
DESCENDING_FIRST = frozenset(
    {
        EndgameColumn.ATTEMPTS,
        EndgameColumn.COMPLETED,
        EndgameColumn.FAILED,
        EndgameColumn.HINTS,
        EndgameColumn.FEATURED,
        EndgameColumn.LAST,
    }
)
"""Columns whose first click puts the biggest first; the others start with the weakest or
quickest (learned score, accuracy and times ascending, names alphabetically)."""


ENDGAME_ROLE_KEYS = {
    Role.ATTACK: tr_key("endgames.stats.role_attack"),
    Role.DEFEND: tr_key("endgames.stats.role_defend"),
}


def endgame_role_text(role: Role) -> str:
    return tr(ENDGAME_ROLE_KEYS[role])


def _label(text: str = "", name: str | None = None) -> QLabel:
    label = QLabel(text)
    if name is not None:
        label.setObjectName(name)
    label.setWordWrap(True)
    return label


CELL_WIDTH = 104
"""Every figure of a card has this width, so the figures of different cards line up."""


class EndgameCell(QWidget):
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


class EndgameStatsCard(QFrame):
    """One endgame type and task: its name, the task, and the figures wrapping onto as many
    lines as the width needs."""

    def __init__(self, name: str, task: str, figures: Sequence[str]) -> None:
        super().__init__()
        self.setObjectName("endgameRow")
        self.name = name
        self.task = task
        self.figures = list(figures)
        self.name_label = _label(name, "endgameName")
        self.task_label = _label(task, "muted")
        self.name_label.setToolTip(tr(ENDGAME_HEADER_TIPS[0]))
        self.task_label.setToolTip(tr(ENDGAME_HEADER_TIPS[1]))
        title = QHBoxLayout()
        title.setContentsMargins(0, 0, 0, 0)
        title.setSpacing(12)
        title.addWidget(self.name_label, 1)
        title.addWidget(self.task_label, 0, Qt.AlignmentFlag.AlignRight)
        self.cells = [
            EndgameCell(tr(ENDGAME_HEADERS[2 + i]), value, tr(ENDGAME_HEADER_TIPS[2 + i]))
            for i, value in enumerate(figures)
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
        """Name, task, then the figures: what `ENDGAME_COLUMNS` names."""
        return [self.name, self.task, *self.figures]

    def rows_of_figures(self) -> int:
        """How many lines the figures are on now."""
        return len({cell.y() for cell in self.cells})


class EndgameStatsView(QWidget):
    """The endgame statistics (§12.12); the back button emits `back_requested`."""

    back_requested = Signal()

    def __init__(
        self, statistics: Statistics, settings: SettingsStore, parent: QWidget | None = None
    ) -> None:
        """`statistics` reads the endgame aggregates (§12.12)."""
        super().__init__(parent)
        self._statistics = statistics
        self._settings = settings
        self._sort = (EndgameColumn.LEARNED, False)
        """The sort column and whether it is descending."""
        self._groups: list[BandGroup] = []
        self._cards: list[tuple[str, list[EndgameStatsCard]]] = []
        self._rows: list[EndgameRow] = []
        self._texts = Texts()

        self.back_button = QPushButton()
        self._texts.bind(self.back_button.setText, "endgames.stats.back")
        self.back_button.setObjectName("backButton")
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.setShortcut(QKeySequence(QKeySequence.StandardKey.Back))
        self._texts.bind(self.back_button.setToolTip, "endgames.stats.back_tip")
        self.back_button.clicked.connect(lambda: self.back_requested.emit())
        self.title_label = _label(name="title")
        self._texts.bind(self.title_label.setText, "endgames.stats.title")
        self.caption_label = _label(name="muted")
        self._texts.bind(self.caption_label.setText, "endgames.stats.caption")
        self.empty_label = _label("", "empty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._texts.bind(self.empty_label.setText, "endgames.stats.empty")

        self.sort_combo = ComboBox()
        for column in ENDGAME_COLUMNS:
            self.sort_combo.addItem("", column)
        self.sort_combo.activated.connect(self._on_sort_chosen)
        self.order_button = QPushButton()
        self.order_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.order_button.clicked.connect(self._reverse_sort)
        self._texts.bind(self.order_button.setToolTip, "endgames.stats.order_tip")
        sort_label = QLabel()
        self._texts.bind(sort_label.setText, "endgames.stats.sort_by")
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
        self._fill()
        on_language_changed(self, self.retranslate)

    # -- public -----------------------------------------------------------------------------

    @property
    def groups(self) -> list[BandGroup]:
        """The rows as shown: bands in order, each sorted by the chosen column."""
        return self._groups

    @property
    def cards(self) -> list[tuple[str, list[EndgameStatsCard]]]:
        """The band headings as shown, each with its row cards in order."""
        return self._cards

    @property
    def sort(self) -> tuple[EndgameColumn, bool]:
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
        """Re-read the endgame aggregates; keeps the sort."""
        try:
            aggregates = list(self._statistics())
        except (sqlite3.Error, StorageError):
            _log.exception("reading the endgame statistics failed")
            aggregates = []
        self._rows = build_rows(aggregates, load_index())
        self._fill()

    def sort_by(self, column: EndgameColumn, descending: bool | None = None) -> None:
        """Sort each band by `column` (its natural direction unless `descending` is given)."""
        if descending is None:
            descending = column in DESCENDING_FIRST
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
        for index, key in enumerate(ENDGAME_HEADERS):
            self.sort_combo.setItemText(index, tr(key))
        self.sort_combo.blockSignals(True)
        self.sort_combo.setCurrentIndex(ENDGAME_COLUMNS.index(column))
        self.sort_combo.blockSignals(False)
        self.order_button.setText("▼" if descending else "▲")

    @staticmethod
    def _name(row: EndgameRow) -> str:
        return tr(row.name_key) if row.name_key is not None else row.type_id

    def _figures(self, aggregate: EndgameAggregate) -> list[str]:
        """The cells after the name and task, in `ENDGAME_COLUMNS[2:]` order."""
        rollover = self._settings.current.rollover_hour
        day = Instant(aggregate.last_practiced_ms, aggregate.last_utc_offset_s).local_day(rollover)
        return [
            f"{aggregate.attempts:,}",
            f"{aggregate.completed:,}",
            f"{aggregate.failed:,}",
            format_score(aggregate.accuracy),
            format_score(aggregate.learned),
            format_time(aggregate.average_ms),
            format_time(aggregate.best_ms),
            f"{aggregate.hints_used:,}",
            f"{len(aggregate.featured_done):,}",
            format_day_month_year(day),
        ]

    def _clear_list(self) -> None:
        layout = self.list_layout
        while (item := layout.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _fill(self) -> None:
        column, descending = self._sort
        rows = self._rows
        self._groups = group_by_band(rows, column, descending=descending, name=self._name)
        self._clear_list()
        self._cards = []
        self.empty_label.setVisible(not rows)
        self.list_scroll.setVisible(bool(rows))
        self.sort_bar.setVisible(bool(rows))
        self.caption_label.setVisible(bool(rows))
        for group in self._groups:
            heading = (
                tr(ENDGAME_BAND_KEYS[group.band]) if group.band else tr("endgames.stats.other")
            )
            self.list_layout.addWidget(_label(heading, "bandHeading"))
            cards = []
            for row in group.rows:
                card = EndgameStatsCard(
                    self._name(row), endgame_role_text(row.role), self._figures(row.aggregate)
                )
                self.list_layout.addWidget(card)
                cards.append(card)
            self._cards.append((heading, cards))
        self.list_layout.addStretch(1)

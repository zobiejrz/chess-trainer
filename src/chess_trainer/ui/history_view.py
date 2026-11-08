"""The History page: the ended training cycles of every puzzle set. See SPEC.md §8.

A table, newest first: the set, when the run started and ended, its cycles, its status and the
accuracy of its last cycle. Clicking a row emits `run_requested(HistoryRow)` (the window shows
that run's statistics); each row's "Delete…" asks first, then deletes the run's data for good
through the injected `delete`. The rows come from the injected `rows` (the Qt-free
`stats.build_history`) and are read again each time the page is shown.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import format_day_month_year, format_day_month_year_time, tr, tr_key
from chess_trainer.stats import HistoryRow, HistoryStatus
from chess_trainer.storage import StorageError
from chess_trainer.ui.back import BackButton, BackLabel
from chess_trainer.ui.dialogs import Dialogs, QtDialogs
from chess_trainer.ui.i18n import Texts, on_language_changed

_STYLE = """
#title { font-size: 22px; font-weight: 600; }
#empty { font-size: 15px; color: palette(placeholder-text); }
"""

COLUMN_KEYS = (
    tr_key("history.column.set"),
    tr_key("history.column.started"),
    tr_key("history.column.ended"),
    tr_key("history.column.cycles"),
    tr_key("history.column.status"),
    tr_key("history.column.accuracy"),
)
"""The headers of the columns but the last, which holds each row's delete button."""
SET, STARTED, ENDED, CYCLES, STATUS, ACCURACY, DELETE = range(len(COLUMN_KEYS) + 1)
COLUMNS = DELETE + 1
STATUS_KEYS = {
    HistoryStatus.COMPLETED: tr_key("history.status.completed"),
    HistoryStatus.DELETED: tr_key("history.status.deleted"),
    HistoryStatus.SET_REMOVED: tr_key("history.status.set_removed"),
    HistoryStatus.SET_MISSING: tr_key("history.status.set_missing"),
}
BACK_HOME = BackLabel(tr_key("common.back_home"), tr_key("common.back_home_tip"))


def accuracy_text(row: HistoryRow) -> str:
    ratio = None if row.last_accuracy is None else row.last_accuracy.ratio
    return "—" if ratio is None else f"{ratio:.0%}"


def row_texts(row: HistoryRow) -> list[str]:
    """The texts of a row's columns, the delete column's empty."""
    ended = "—" if row.ended is None else format_day_month_year(row.ended.local_time().date())
    return [
        row.name,
        format_day_month_year_time(row.started.local_time()),
        ended,
        tr("history.cycles", completed=row.completed_cycles, planned=row.planned_cycles),
        tr(STATUS_KEYS[row.status]),
        accuracy_text(row),
        "",
    ]


class HistoryView(QWidget):
    """Every ended run, newest first (§8); the back button emits `back_requested`."""

    back_requested = Signal()
    run_requested = Signal(object)
    """A row was clicked: show that run's statistics (a `HistoryRow`)."""

    def __init__(
        self,
        rows: Callable[[], list[HistoryRow]],
        delete: Callable[[HistoryRow], None],
        *,
        dialogs: Dialogs | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """`rows` reads the history; `delete` deletes one run's data (§5.1)."""
        super().__init__(parent)
        self._read = rows
        self._delete = delete
        self._dialogs: Dialogs = dialogs or QtDialogs(self)
        self._rows: list[HistoryRow] = []
        self._texts = Texts()

        self.back_button = BackButton(BACK_HOME)
        self.back_button.clicked.connect(lambda: self.back_requested.emit())
        self.title_label = QLabel()
        self.title_label.setObjectName("title")
        self._texts.bind(self.title_label.setText, "history.title")
        self.subtitle_label = QLabel()
        self.subtitle_label.setObjectName("muted")
        self.subtitle_label.setWordWrap(True)
        self._texts.bind(self.subtitle_label.setText, "history.subtitle")

        self.table = QTableWidget(0, COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setMouseTracking(True)
        self.table.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(SET, QHeaderView.ResizeMode.Stretch)
        self.table.cellClicked.connect(self._on_cell)
        self.table.cellActivated.connect(self._on_cell)
        self.empty_label = QLabel()
        self.empty_label.setObjectName("empty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._texts.bind(self.empty_label.setText, "history.empty")
        self._body = QStackedWidget()
        self._body.addWidget(self.empty_label)
        self._body.addWidget(self.table)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 16)
        layout.setSpacing(4)
        layout.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.title_label)
        layout.addWidget(self.subtitle_label)
        layout.addSpacing(8)
        layout.addWidget(self._body, 1)
        self.setStyleSheet(_STYLE)
        self.retranslate()
        on_language_changed(self, self.retranslate)

    # -- public -----------------------------------------------------------------------------

    def rows(self) -> list[HistoryRow]:
        """The rows shown, in display order."""
        return list(self._rows)

    def texts(self) -> list[list[str]]:
        """Each row's column texts, as shown."""
        return [
            [self._text(row, column) for column in range(COLUMNS)]
            for row in range(self.table.rowCount())
        ]

    def delete_button(self, row: int) -> QPushButton:
        button = self.table.cellWidget(row, DELETE)
        assert isinstance(button, QPushButton)
        return button

    def refresh(self) -> None:
        """Read the history again and show it."""
        self._rows = self._read()
        table = self.table
        table.setRowCount(len(self._rows))
        for number, row in enumerate(self._rows):
            tip = "" if row.loaded else tr("history.not_loaded_tip")
            for column, text in enumerate(row_texts(row)):
                item = QTableWidgetItem(text)
                item.setToolTip(tip)
                table.setItem(number, column, item)
            button = QPushButton(tr("history.delete"))
            button.setToolTip(tr("history.delete_tip"))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, row=row: self.delete_run(row))
            table.setCellWidget(number, DELETE, button)
        self._body.setCurrentWidget(self.table if self._rows else self.empty_label)

    def open_row(self, row: int) -> None:
        """Ask for the statistics of the run in table row `row`."""
        if 0 <= row < len(self._rows):
            self.run_requested.emit(self._rows[row])

    def delete_run(self, row: HistoryRow) -> bool:
        """Ask, then delete the run's data for good (§5.1, §8); whether it was deleted."""
        if not self._dialogs.confirm(
            tr("history.delete_title"),
            tr("history.delete_text", set=row.name),
            tr("history.delete_confirm"),
        ):
            return False
        try:
            self._delete(row)
        except (sqlite3.Error, StorageError, ValueError) as exc:
            self._dialogs.error(tr("history.delete_failed_title"), str(exc))
            self.refresh()
            return False
        self.refresh()
        return True

    def retranslate(self) -> None:
        """Show every text in the current language (§8.1)."""
        self._texts.apply()
        self.table.setHorizontalHeaderLabels([*(tr(key) for key in COLUMN_KEYS), ""])
        if self.isVisible():
            self.refresh()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()

    # -- internals --------------------------------------------------------------------------

    def _text(self, row: int, column: int) -> str:
        item = self.table.item(row, column)
        return "" if item is None else item.text()

    def _on_cell(self, row: int, column: int) -> None:
        if column != DELETE:
            self.open_row(row)

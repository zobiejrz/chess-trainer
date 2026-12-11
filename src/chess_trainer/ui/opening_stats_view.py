"""The opening statistics: a table of openings and, per opening, a table of its lines.
See SPEC.md §14.6.

`OpeningStatsView` lists every loaded opening with its learn and practice progress, its practice
streak and the two-layer bar; clicking a row asks for that opening's `OpeningLineStatsView`, which
tabulates each line's learn attempts and its practice window (the latest 30 practice attempts).
Every figure is derived from the event log and read again each time a page is shown.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterable, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import format_day_month_year, tr, tr_key
from chess_trainer.openings import (
    PRACTICE_WINDOW,
    Opening,
    OpeningProgress,
    line_san,
    sort_key,
)
from chess_trainer.settings import SettingsStore
from chess_trainer.storage import StorageError
from chess_trainer.ui.back import BackButton, BackLabel
from chess_trainer.ui.dual_progress import DualProgressBar
from chess_trainer.ui.formatting import SIDE_NAMES, format_score
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.stats_view import format_time

_log = logging.getLogger(__name__)

_STYLE = """
#title { font-size: 22px; font-weight: 600; }
#empty { font-size: 15px; color: palette(placeholder-text); }
"""

Openings = Callable[[], Iterable[Opening]]
Progress = Callable[[Opening], OpeningProgress]

OPENING_HEADERS = (
    tr_key("openings.stats.column.name"),
    tr_key("openings.stats.column.side"),
    tr_key("openings.stats.column.lines"),
    tr_key("openings.stats.column.learned"),
    tr_key("openings.stats.column.practice"),
    tr_key("openings.stats.column.streak"),
    tr_key("openings.stats.column.progress"),
)
STREAK_COLUMN = 5
BAR_COLUMN = 6
LINE_HEADERS = (
    tr_key("openings.lines.column.number"),
    tr_key("openings.lines.column.line"),
    tr_key("openings.lines.column.learn_attempts"),
    tr_key("openings.lines.column.learned"),
    tr_key("openings.lines.column.practice"),
    tr_key("openings.lines.column.clean"),
    tr_key("openings.lines.column.score"),
    tr_key("openings.lines.column.mistakes"),
    tr_key("openings.lines.column.average_time"),
    tr_key("openings.lines.column.best_time"),
    tr_key("openings.lines.column.recent"),
    tr_key("openings.lines.column.last"),
)
LINE_TIPS = (
    tr_key("openings.lines.column_tip.number"),
    tr_key("openings.lines.column_tip.line"),
    tr_key("openings.lines.column_tip.learn_attempts"),
    tr_key("openings.lines.column_tip.learned"),
    tr_key("openings.lines.column_tip.practice"),
    tr_key("openings.lines.column_tip.clean"),
    tr_key("openings.lines.column_tip.score"),
    tr_key("openings.lines.column_tip.mistakes"),
    tr_key("openings.lines.column_tip.average_time"),
    tr_key("openings.lines.column_tip.best_time"),
    tr_key("openings.lines.column_tip.recent"),
    tr_key("openings.lines.column_tip.last"),
)
CLEAN_MARK = "✓"
MISTAKE_MARK = "✗"
NONE_MARK = "—"


class SortItem(QTableWidgetItem):
    """A read-only cell that sorts by its key (numbers as numbers), not by its text."""

    def __init__(self, text: str, key: float | str | tuple[object, ...]) -> None:
        super().__init__(text)
        self.key = key
        self.setFlags(self.flags() & ~Qt.ItemFlag.ItemIsEditable)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, SortItem):
            return bool(self.key < other.key)  # type: ignore[operator]
        return super().__lt__(other)


def _with_tip(item: SortItem, tip: str) -> SortItem:
    item.setToolTip(tip)
    return item


class _Page(QWidget):
    """Back button, title, caption and a sortable table; subclasses fill the table."""

    back_requested = Signal()

    def __init__(self, back: str, back_tip: str, columns: int, parent: QWidget | None) -> None:
        super().__init__(parent)
        self._texts = Texts()
        self.back_button = BackButton(BackLabel(back, back_tip))
        self.back_button.clicked.connect(lambda: self.back_requested.emit())
        self.title_label = QLabel()
        self.title_label.setObjectName("title")
        self.caption_label = QLabel()
        self.caption_label.setObjectName("muted")
        self.caption_label.setWordWrap(True)
        self.empty_label = QLabel()
        self.empty_label.setObjectName("empty")
        self.empty_label.setWordWrap(True)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table = QTableWidget(0, columns)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 16)
        layout.setSpacing(4)
        layout.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.title_label)
        layout.addWidget(self.caption_label)
        layout.addSpacing(8)
        layout.addWidget(self.empty_label, 1)
        layout.addWidget(self.table, 1)
        self.setStyleSheet(_STYLE)
        on_language_changed(self, self.retranslate)

    def retranslate(self) -> None:
        self._texts.apply()
        self.refresh()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        raise NotImplementedError

    def _set_rows(
        self,
        rows: Sequence[Sequence[SortItem]],
        headers: Sequence[str],
        tips: Sequence[str] = (),
    ) -> None:
        table = self.table
        table.setSortingEnabled(False)
        table.clearContents()
        table.setRowCount(len(rows))
        table.setHorizontalHeaderLabels([tr(key) for key in headers])
        for c, key in enumerate(tips):
            header = table.horizontalHeaderItem(c)
            if header is not None:
                header.setToolTip(tr(key))
        for r, row in enumerate(rows):
            for c, item in enumerate(row):
                table.setItem(r, c, item)
        self.empty_label.setVisible(not rows)
        table.setVisible(bool(rows))

    def texts(self) -> list[list[str]]:
        """The table's cells as shown, row by row."""
        table = self.table
        return [
            [
                item.text() if (item := table.item(r, c)) is not None else ""
                for c in range(table.columnCount())
            ]
            for r in range(table.rowCount())
        ]


class OpeningStatsView(_Page):
    """Every opening with its learn and practice progress and practice streak (§14.6); a click
    on a row emits `opening_requested`."""

    opening_requested = Signal(object)
    """The `Opening` whose line statistics to show."""

    def __init__(
        self, openings: Openings, progress: Progress, parent: QWidget | None = None
    ) -> None:
        super().__init__(
            tr_key("openings.stats.back"),
            tr_key("openings.stats.back_tip"),
            len(OPENING_HEADERS),
            parent,
        )
        self._openings = openings
        self._progress = progress
        self._rows: list[tuple[Opening, OpeningProgress]] = []
        self._texts.bind(self.title_label.setText, "openings.stats.title")
        self._texts.bind(self.caption_label.setText, "openings.stats.caption")
        self._texts.bind(self.empty_label.setText, "openings.stats.empty")
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(BAR_COLUMN, QHeaderView.ResizeMode.Stretch)
        self.table.cellClicked.connect(self._on_clicked)
        self.table.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.apply()

    @property
    def openings(self) -> list[Opening]:
        """The rows as shown, top to bottom."""
        return [self._rows[self._position(r)][0] for r in range(self.table.rowCount())]

    def bar(self, row: int) -> DualProgressBar:
        cell = self.table.cellWidget(row, BAR_COLUMN)
        bar = None if cell is None else cell.findChild(DualProgressBar)
        assert isinstance(bar, DualProgressBar)
        return bar

    def refresh(self) -> None:
        try:
            openings = sorted(self._openings(), key=lambda o: (not o.side, sort_key(o)))
            self._rows = [(o, self._progress(o)) for o in openings]
        except sqlite3.Error, StorageError:
            _log.exception("reading the opening statistics failed")
            self._rows = []
        rows = []
        for position, (opening, p) in enumerate(self._rows):
            name = SortItem(opening.name, (not opening.side, *sort_key(opening)))
            name.setData(Qt.ItemDataRole.UserRole, position)
            learned = tr("openings.learned_count", learned=p.learned_count, count=len(p.lines))
            rows.append(
                [
                    name,
                    SortItem(tr(SIDE_NAMES[opening.side]), int(not opening.side)),
                    SortItem(f"{opening.line_count:,}", opening.line_count),
                    SortItem(learned, p.learn),
                    SortItem(format_score(p.practice), p.practice),
                    SortItem(
                        tr("openings.stats.streak", current=p.streak.current, best=p.streak.best),
                        (p.streak.current, p.streak.best),
                    ),
                    SortItem("", (p.learn, p.practice)),
                ]
            )
        self._set_rows(rows, OPENING_HEADERS)
        header = self.table.horizontalHeaderItem(STREAK_COLUMN)
        if header is not None:
            header.setToolTip(tr("streak.opening_tip"))
        for r in range(self.table.rowCount()):
            p = self._rows[self._position(r)][1]
            bar = DualProgressBar()
            bar.set_values(p.learn, p.practice)
            cell = QWidget()  # the bar centred in its cell, with some room around it
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(8, 0, 8, 0)
            cell_layout.addWidget(bar, 1, Qt.AlignmentFlag.AlignVCenter)
            self.table.setCellWidget(r, BAR_COLUMN, cell)
        self.table.setSortingEnabled(True)

    def _position(self, row: int) -> int:
        item = self.table.item(row, 0)
        assert item is not None
        position = item.data(Qt.ItemDataRole.UserRole)
        assert isinstance(position, int)
        return position

    def _on_clicked(self, row: int, _column: int) -> None:
        self.opening_requested.emit(self._rows[self._position(row)][0])


class OpeningLineStatsView(_Page):
    """One opening's lines with their learn attempts and practice window (§14.6)."""

    def __init__(
        self, progress: Progress, settings: SettingsStore, parent: QWidget | None = None
    ) -> None:
        super().__init__(
            tr_key("openings.lines.back"),
            tr_key("openings.lines.back_tip"),
            len(LINE_HEADERS),
            parent,
        )
        self._progress = progress
        self._settings = settings
        self._opening: Opening | None = None
        self._names: tuple[str, ...] = ()
        self._texts.bind(self.caption_label.setText, "openings.lines.caption")
        self._texts.bind(self.empty_label.setText, "openings.lines.empty")
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._texts.apply()

    @property
    def opening(self) -> Opening | None:
        return self._opening

    def show_opening(self, opening: Opening) -> None:
        self._opening = opening
        self._names = tuple(line_san(p) for p in opening.puzzle_set.puzzles)
        self.refresh()

    def refresh(self) -> None:
        opening = self._opening
        if opening is None:
            self._set_rows([], LINE_HEADERS)
            return
        self.title_label.setText(tr("openings.lines.title", name=opening.name))
        try:
            progress = self._progress(opening)
        except sqlite3.Error, StorageError:
            _log.exception("reading the line statistics of %s failed", opening.name)
            self._set_rows([], LINE_HEADERS)
            return
        rollover = self._settings.current.rollover_hour
        slowest = float("inf")
        rows = []
        for line, name in zip(progress.lines, self._names, strict=True):
            window = line.practice
            clean = sum(a.clean for a in window)
            last = line.last_practiced
            rows.append(
                [
                    SortItem(f"{line.index + 1}", line.index),
                    _with_tip(SortItem(name, line.index), name),
                    SortItem(f"{line.learn_attempts:,}", line.learn_attempts),
                    SortItem(CLEAN_MARK if line.learned else "", int(line.learned)),
                    SortItem(
                        tr("openings.lines.window", count=len(window), size=PRACTICE_WINDOW),
                        len(window),
                    ),
                    SortItem(f"{clean:,}", clean),
                    SortItem(
                        format_score(line.practice_score) if window else NONE_MARK,
                        line.practice_score,
                    ),
                    SortItem(f"{line.mistakes:,}", line.mistakes),
                    SortItem(
                        format_time(line.average_ms),
                        slowest if line.average_ms is None else line.average_ms,
                    ),
                    SortItem(
                        format_time(line.best_ms), slowest if line.best_ms is None else line.best_ms
                    ),
                    SortItem(
                        "".join(CLEAN_MARK if a.clean else MISTAKE_MARK for a in window),
                        line.practice_score,
                    ),
                    SortItem(
                        NONE_MARK
                        if last is None
                        else format_day_month_year(last.local_day(rollover)),
                        -1 if last is None else last.ts_ms,
                    ),
                ]
            )
        self._set_rows(rows, LINE_HEADERS, LINE_TIPS)
        self.table.setSortingEnabled(True)

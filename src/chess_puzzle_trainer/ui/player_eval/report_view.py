"""One report, rendered from its JSON alone. See SPEC.md §13.14, §13.15.

Lays out `report_text.report_document(report)`: the header, banners ("N of M requested
games", warnings, another statistics version) and one block per statistic — its title,
notes (small sample, the notebook's method note), tables, and its chart, drawn by
`player_eval.charts` in a worker thread; a section without enough games says what it would
need. Nothing is recomputed from games: the view is a pure function of the report and the
language. **Save as PDF…** asks where (default "<date> <username> report.pdf") and writes
the same document with `player_eval.pdf`, in a worker thread.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt, Signal, Slot
from PySide6.QtGui import QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chess_puzzle_trainer.i18n import tr
from chess_puzzle_trainer.player_eval.charts import render_charts
from chess_puzzle_trainer.player_eval.http import FetchContext
from chess_puzzle_trainer.player_eval.pdf import write_pdf
from chess_puzzle_trainer.player_eval.report_schema import ReportJson
from chess_puzzle_trainer.player_eval.report_text import (
    ENGINE_SECTIONS,
    Block,
    Note,
    Table,
    pdf_file_name,
    report_document,
)
from chess_puzzle_trainer.ui.i18n import Texts
from chess_puzzle_trainer.ui.player_eval.fetch_worker import FetchTask

_log = logging.getLogger(__name__)

CHART_WIDTH = 860
PDF_EXTENSION = "pdf"
"""Charts are scaled down to at most this many pixels wide."""
NOTE_STYLES = {
    "warning": "warning",
    "method": "muted",
    "caption": "caption",
    "insufficient": "insufficient",
    "muted": "muted",
    "subtitle": "subTitle",
}

ChoosePdf = Callable[[str], str | None]
"""`(suggested path)` → where to save the PDF, or `None` if cancelled."""

__all__ = ["ENGINE_SECTIONS", "ChoosePdf", "ReportView", "SectionBlock"]


def qt_choose_pdf(parent: QWidget) -> ChoosePdf:
    def choose(suggested: str) -> str | None:
        name, _ = QFileDialog.getSaveFileName(
            parent, tr("player_eval.pdf.save_title"), suggested, tr("player_eval.pdf.filter")
        )
        return name or None

    return choose


def documents_dir() -> Path:
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    return Path(location) if location else Path.home()


# --- widgets -------------------------------------------------------------------------------


def _label(text: str = "", name: str = "", *, wrap: bool = True) -> QLabel:
    label = QLabel(text)
    if name:
        label.setObjectName(name)
    label.setWordWrap(wrap)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _table(table: Table) -> QTableWidget:
    """A read-only table as tall as its rows (the page scrolls, not the table)."""
    widget = QTableWidget(len(table.rows), len(table.headers))
    widget.setHorizontalHeaderLabels(table.headers)
    widget.verticalHeader().setVisible(False)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    widget.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    for r, row in enumerate(table.rows):
        for c, text in enumerate(row):
            item = QTableWidgetItem(text)
            if c > 0:
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            widget.setItem(r, c, item)
    header = widget.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    header.setStretchLastSection(True)
    widget.resizeRowsToContents()
    # the header's hint: before the table is shown its height is still 0
    rows_height = sum(widget.rowHeight(r) for r in range(len(table.rows)))
    widget.setFixedHeight(header.sizeHint().height() + rows_height + 2 * widget.frameWidth() + 2)
    return widget


def _tree(table: Table) -> QTreeWidget:
    """Rows with level 1 folded under the row above (an opening's variations)."""
    tree = QTreeWidget()
    tree.setHeaderLabels(table.headers)
    tree.setRootIsDecorated(True)
    tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    parent: QTreeWidgetItem | None = None
    for row, level in zip(table.rows, table.levels, strict=True):
        item = QTreeWidgetItem(row)
        if level and parent is not None:
            parent.addChild(item)
        else:
            tree.addTopLevelItem(item)
            parent = item
    tree.expandAll()
    for column in range(tree.columnCount()):
        tree.resizeColumnToContents(column)
    row_height = max(tree.sizeHintForRow(0) if table.rows else 20, 18)
    tree.setFixedHeight(tree.header().sizeHint().height() + len(table.rows) * row_height + 8)
    return tree


class SectionBlock(QFrame):
    """One statistic: title, notes, and its content or why there is none."""

    def __init__(self, block: Block, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = block.key
        self.state = block.state
        self.setObjectName("reportSection")
        self.title = _label(block.title, "sectionTitle")
        self.notes: list[QLabel] = []
        self.chart: QLabel | None = None
        self.chart_name: str | None = None
        self.tables: list[QTableWidget | QTreeWidget] = []
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(0, 8, 0, 8)
        self.layout_.setSpacing(6)
        self.layout_.addWidget(self.title)
        for note in block.notes:
            self.add_note(note)
        for table in block.tables:
            if table.subtitle is not None:
                self.add_note(Note(table.subtitle, "subtitle"))
            if not table.rows:
                self.add_note(Note(tr("player_eval.chart.no_games"), "muted"))
                continue
            widget = _tree(table) if any(table.levels) else _table(table)
            self.tables.append(widget)
            self.layout_.addWidget(widget)
        for note in block.trailing:
            self.add_note(note)
        if block.chart is not None:
            self.chart_name = block.chart
            self.chart = _label(tr("player_eval.view.drawing"), "muted", wrap=False)
            self.layout_.addWidget(self.chart)

    def add_note(self, note: Note) -> QLabel:
        label = _label(note.text, NOTE_STYLES[note.kind])
        self.notes.append(label)
        self.layout_.addWidget(label)
        return label

    def set_chart(self, png: bytes | None) -> None:
        if self.chart is None:
            return
        pixmap = QPixmap()
        if png is None or not pixmap.loadFromData(png):
            self.chart.setText(tr("player_eval.view.chart_failed"))
            return
        if pixmap.width() > CHART_WIDTH:
            pixmap = pixmap.scaledToWidth(CHART_WIDTH, Qt.TransformationMode.SmoothTransformation)
        self.chart.setPixmap(pixmap)
        self.chart.setFixedSize(pixmap.size())  # a chart is never squeezed


class ReportView(QWidget):
    back_requested = Signal()
    charts_ready = Signal()
    pdf_saved = Signal(object)
    """The `Path` a PDF was written to."""
    pdf_finished = Signal()
    """Saving a PDF ended (saved or failed)."""

    def __init__(
        self, *, choose_pdf: ChoosePdf | None = None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._texts = Texts()
        self._choose_pdf = choose_pdf or qt_choose_pdf(self)
        self.report_id: uuid.UUID | None = None
        self.report: ReportJson | None = None
        self.blocks: dict[str, SectionBlock] = {}
        self.charts: dict[str, bytes] = {}
        self._task: FetchTask | None = None
        self._pdf_task: FetchTask | None = None
        self._pending = 0

        self.back_button = QPushButton()
        self._texts.bind(self.back_button.setText, "player_eval.view.back")
        self.back_button.setAutoDefault(False)
        self.back_button.clicked.connect(self.back_requested)
        self.save_button = QPushButton()
        self._texts.bind(self.save_button.setText, "player_eval.pdf.save")
        self.save_button.setAutoDefault(False)
        self.save_button.clicked.connect(self.save_pdf)
        self.save_status = _label("", "muted", wrap=False)
        top = QHBoxLayout()
        top.addWidget(self.back_button)
        top.addStretch(1)
        top.addWidget(self.save_status)
        top.addWidget(self.save_button)
        self.title = _label("", "title")
        self.meta = _label("", "muted")
        self.banners: list[QLabel] = []
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(4)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addLayout(top)
        layout.addWidget(self.title)
        layout.addWidget(self.meta)
        self.banner_box = QVBoxLayout()
        layout.addLayout(self.banner_box)
        layout.addWidget(self.body)
        layout.addStretch(1)

    # --- showing a report ------------------------------------------------------------------

    @property
    def charts_pending(self) -> bool:
        return self._pending > 0

    @property
    def saving(self) -> bool:
        return self._pdf_task is not None

    def show_report(self, report_id: uuid.UUID, report: ReportJson) -> None:
        """Render `report` (and draw its charts in a worker thread)."""
        self.shutdown()
        self.report_id, self.report = report_id, report
        self.charts = {}
        document = report_document(report)
        self.title.setText(document.title)
        self.meta.setText("\n".join(document.meta_lines))
        self._clear()
        for banner in document.banners:
            label = _label(banner.text, "banner" if banner.kind == "warning" else "muted")
            self.banners.append(label)
            self.banner_box.addWidget(label)
        for block in document.blocks:
            widget = SectionBlock(block)
            self.blocks[block.key] = widget
            self.body_layout.addWidget(widget)
        self.save_status.setText("")
        self.save_button.setEnabled(True)
        self._fit()
        self._draw_charts(report)

    def _clear(self) -> None:
        for label in self.banners:
            label.deleteLater()
        self.banners = []
        for block in self.blocks.values():
            block.deleteLater()
        self.blocks = {}

    def _fit(self) -> None:
        """Keep the whole report's height as the minimum: a scroll area around the view
        must scroll, never squeeze charts and wrapped notes together."""
        layout = self.layout()
        if layout is None:
            return
        layout.invalidate()  # new chart and table sizes may not have reached the layout yet
        layout.activate()
        width = max(self.width(), CHART_WIDTH)
        height = layout.totalMinimumSize().height()
        if layout.hasHeightForWidth():
            height = max(height, layout.totalHeightForWidth(width))
        if self.minimumHeight() != height:
            self.setMinimumHeight(height)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit()

    # --- charts ----------------------------------------------------------------------------

    def _draw_charts(self, report: ReportJson) -> None:
        wanted = [b for b in self.blocks.values() if b.chart is not None]
        if not wanted:
            self.charts_ready.emit()
            return
        sections = report["sections"]

        def job(ctx: FetchContext) -> object:
            return render_charts(sections)

        task = FetchTask(job, self)
        task.worker.finished.connect(self._on_charts)
        task.worker.error.connect(self._on_charts_failed)
        task.done.connect(self._on_task_done)
        self._task = task
        self._pending = len(wanted)
        task.start()

    @Slot(object)
    def _on_charts(self, charts: object) -> None:
        assert isinstance(charts, dict)
        self.charts = charts
        for block in self.blocks.values():
            if block.chart_name is not None:
                block.set_chart(charts.get(block.chart_name))
        self._pending = 0
        self._fit()
        self.charts_ready.emit()

    @Slot(object)
    def _on_charts_failed(self, _error: object) -> None:
        for block in self.blocks.values():
            block.set_chart(None)
        self._pending = 0
        self.charts_ready.emit()

    @Slot()
    def _on_task_done(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.deleteLater()

    # --- the PDF ---------------------------------------------------------------------------

    def save_pdf(self) -> None:
        """Ask where, then write the report as a PDF in a worker thread."""
        report = self.report
        if report is None or self.saving:
            return
        suggested = documents_dir() / pdf_file_name(report["meta"])
        chosen = self._choose_pdf(str(suggested))
        if not chosen:
            return
        path = Path(chosen)
        if path.suffix.lower()[1:] != PDF_EXTENSION:
            path = path.with_name(f"{path.name}.{PDF_EXTENSION}")
        charts = dict(self.charts) or None  # drawn again if they are not ready yet

        def job(ctx: FetchContext) -> object:
            write_pdf(path, report, charts)
            return path

        task = FetchTask(job, self)
        task.worker.finished.connect(self._on_pdf_saved)
        task.worker.error.connect(self._on_pdf_failed)
        task.done.connect(self._on_pdf_done)
        self._pdf_task = task
        self.save_button.setEnabled(False)
        self.save_status.setText(tr("player_eval.pdf.saving"))
        task.start()

    @Slot(object)
    def _on_pdf_saved(self, path: object) -> None:
        self.save_status.setText(tr("player_eval.pdf.saved", path=str(path)))
        self.pdf_saved.emit(path)

    @Slot(object)
    def _on_pdf_failed(self, error: object) -> None:
        _log.warning("saving the report PDF failed: %r", error)
        self.save_status.setText(tr("player_eval.pdf.failed", error=str(error)))

    @Slot()
    def _on_pdf_done(self) -> None:
        task, self._pdf_task = self._pdf_task, None
        if task is not None:
            task.deleteLater()
        self.save_button.setEnabled(self.report is not None)
        self.pdf_finished.emit()

    def shutdown(self) -> None:
        for task in (self._task, self._pdf_task):
            if task is not None:
                task.shutdown()
        self._task = None
        self._pending = 0

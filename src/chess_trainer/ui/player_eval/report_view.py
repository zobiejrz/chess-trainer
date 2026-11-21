"""One report, rendered from its JSON alone. See SPEC.md §13.14, §13.15.

Lays out `report_text.report_document(report)`: the header, banners ("N of M requested
games", warnings, another statistics version) and one block per statistic — its title,
notes (small sample, the method note), tables, and its chart, drawn as SVG by
`player_eval.svg_charts` and rendered with QtSvg in a worker thread, centred and on the app's
own background colours (drawn again when the palette changes). Each chart is shown as soon as
it is drawn; the charts of the last few reports are kept (as SVG) per colours and language, so
a report opened again shows them at once. A section without enough games says what it would
need. Nothing is recomputed from games: the view is a pure function of the report and the
language. **Save as PDF…** asks where (default "<date> <username> report.pdf") and writes
the same document with `player_eval.pdf` (charts on white paper), in a worker thread.
**Generate Puzzles** (§13.16) opens `GeneratePuzzlesDialog`, which searches the report's games
for the user's missed tactics in a worker thread and saves them as a new puzzle set.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from pathlib import Path

from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QRect,
    QRectF,
    QSize,
    QStandardPaths,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtGui import QImage, QPainter, QPalette, QPixmap, QResizeEvent
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import current_language, tr
from chess_trainer.player_eval.chart_data import ChartStyle
from chess_trainer.player_eval.engine_pass import engine_config_from_settings
from chess_trainer.player_eval.http import FetchContext
from chess_trainer.player_eval.missed_tactics import (
    UNAVAILABLE_KEYS,
    GeneratedPuzzles,
    PuzzleProgress,
    Unavailable,
    default_set_name,
    generate_from_report,
    save_puzzle_set,
    unavailable_reason,
)
from chess_trainer.player_eval.report_schema import ReportJson
from chess_trainer.player_eval.report_text import (
    ENGINE_SECTIONS,
    Block,
    Note,
    Table,
    pdf_file_name,
    report_document,
)
from chess_trainer.player_eval.services import PlayerEvalServices
from chess_trainer.storage import SetEntry
from chess_trainer.ui.i18n import Texts
from chess_trainer.ui.player_eval.fetch_worker import FetchTask
from chess_trainer.ui.player_eval.puzzles_dialog import GeneratePuzzlesDialog

_log = logging.getLogger(__name__)

CHART_WIDTH = 860
"""Charts are drawn this many pixels wide, and scaled down in a narrower view."""
MIN_CHART_WIDTH = 160
ZERO_WIDTH_SPACE = "\u200b"
SAVE_BUTTON_MARGIN = 12
"""Pixels between **Save as PDF…** and the view's right edge."""
PDF_EXTENSION = "pdf"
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


HEADER_PADDING = 4
"""Fusion's horizontal margin inside a header section."""
MIN_COLUMN_WIDTH = 44
"""Columns shrink to no less than this in a narrow view (their text wraps)."""


def _fit_columns(view: QTableWidget | QTreeWidget) -> None:
    """Columns at their natural widths (the last one stretched) when they fit the view's
    width; else shrunk in proportion, wrapping their text: a table never scrolls sideways."""
    header = view.header() if isinstance(view, QTreeWidget) else view.horizontalHeader()
    count = header.count()
    if not count:
        return
    natural = [
        max(header.sectionSizeHint(c), view.sizeHintForColumn(c), MIN_COLUMN_WIDTH)
        for c in range(count)
    ]
    available = view.viewport().width()
    if sum(natural) <= available:
        widths = natural
    else:
        floor = min(MIN_COLUMN_WIDTH, available // count)
        spare = max(0, available - floor * count)
        extra = [n - floor for n in natural]
        widths = [floor + spare * e // max(1, sum(extra)) for e in extra]
    header.setStretchLastSection(sum(natural) <= available)
    for column, width in enumerate(widths):
        header.resizeSection(column, width)


class _WrapHeader(QHeaderView):
    """A horizontal header as tall as its labels wrapped at their sections' widths."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        model = self.model()
        if model is None:
            return hint
        metrics = self.fontMetrics()
        flags = Qt.TextFlag.TextWordWrap
        tallest = metrics.height()
        for section in range(self.count()):
            text = str(model.headerData(section, Qt.Orientation.Horizontal) or "")
            width = max(self.sectionSize(section) - 2 * HEADER_PADDING, 1)
            bounds = metrics.boundingRect(QRect(0, 0, width, 10_000), flags, text)
            tallest = max(tallest, bounds.height())
        return QSize(hint.width(), hint.height() - metrics.height() + tallest)


class ReportTable(QTableWidget):
    """A read-only table as tall as its rows (the page scrolls, not the table), as wide as
    the view."""

    def __init__(self, table: Table) -> None:
        super().__init__(len(table.rows), len(table.headers))
        self.setHorizontalHeaderLabels(table.headers)
        self.verticalHeader().setVisible(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrap(True)
        for r, row in enumerate(table.rows):
            for c, text in enumerate(row):
                item = QTableWidgetItem(text)
                if c > 0:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                self.setItem(r, c, item)
        header = _WrapHeader(self)
        self.setHorizontalHeader(header)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap)
        self.setMinimumWidth(0)
        self._fit()

    def minimumSizeHint(self) -> QSize:
        return QSize(MIN_CHART_WIDTH, super().minimumSizeHint().height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        _fit_columns(self)
        self.resizeRowsToContents()
        header = self.horizontalHeader()
        # the header's hint: before the table is shown its height is still 0
        rows_height = sum(self.rowHeight(r) for r in range(self.rowCount()))
        height = header.sizeHint().height() + rows_height + 2 * self.frameWidth() + 2
        if self.height() != height or self.minimumHeight() != height:
            self.setFixedHeight(height)


class _WrapDelegate(QStyledItemDelegate):
    """Rows as tall as their text wrapped at the column's width (a tree view does not do
    that by itself)."""

    def __init__(self, tree: QTreeWidget) -> None:
        super().__init__(tree)
        self._tree = tree

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        hint = super().sizeHint(option, index)
        width = self._tree.columnWidth(index.column())
        if index.column() == 0:
            depth = 0
            parent = index.parent()
            while parent.isValid():
                depth, parent = depth + 1, parent.parent()
            width -= self._tree.indentation() * (depth + 1)
        text = str(index.data() or "")
        metrics = option.fontMetrics
        advance = metrics.horizontalAdvance(text)
        available = width - (hint.width() - advance)  # the item's own margins
        if advance <= available:
            return hint
        flags = Qt.TextFlag.TextWordWrap
        bounds = metrics.boundingRect(QRect(0, 0, max(available, 1), 10_000), flags, text)
        return QSize(hint.width(), hint.height() - metrics.height() + bounds.height())


class ReportTree(QTreeWidget):
    """Rows with level 1 folded under the row above (an opening's variations); as tall as
    its rows and as wide as the view, like `ReportTable`."""

    def __init__(self, table: Table) -> None:
        super().__init__()
        self.setHeaderLabels(table.headers)
        self.setRootIsDecorated(True)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrap(True)
        self.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.setUniformRowHeights(False)
        self.setItemDelegate(_WrapDelegate(self))
        parent: QTreeWidgetItem | None = None
        for row, level in zip(table.rows, table.levels, strict=True):
            item = QTreeWidgetItem(row)
            if level and parent is not None:
                parent.addChild(item)
            else:
                self.addTopLevelItem(item)
                parent = item
        self.expandAll()
        header = _WrapHeader(self)
        self.setHeader(header)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap)
        self._rows = len(table.rows)
        self._fit()

    def minimumSizeHint(self) -> QSize:
        return QSize(MIN_CHART_WIDTH, super().minimumSizeHint().height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def _items(self) -> list[QTreeWidgetItem]:
        items = []
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            if top is not None:
                items.append(top)
                items.extend(c for j in range(top.childCount()) if (c := top.child(j)))
        return items

    def _fit(self) -> None:
        _fit_columns(self)
        self.doItemsLayout()  # row heights for the new column widths
        rows_height = sum(
            max(self.rowHeight(self.indexFromItem(item)), 18) for item in self._items()
        )
        height = self.header().sizeHint().height() + rows_height + 2 * self.frameWidth() + 4
        if self.height() != height or self.minimumHeight() != height:
            self.setFixedHeight(height)


class ChartLabel(QLabel):
    """A chart as wide as the view allows (at most its own width), centred, its height
    following its width; text ("Drawing the chart…", a failure) until it has one. Never
    wider than the view: the report scrolls only vertically."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setObjectName("muted")
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.setWordWrap(True)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._source: QPixmap | None = None

    def set_chart(self, pixmap: QPixmap) -> None:
        self._source = pixmap
        self._rescale()
        self.updateGeometry()

    def setText(self, text: str) -> None:
        self._source = None
        super().setText(text)
        self.updateGeometry()

    def _shown_width(self, width: int) -> int:
        assert self._source is not None
        return max(1, min(width, self._source.width()))

    def hasHeightForWidth(self) -> bool:
        return self._source is not None or super().hasHeightForWidth()

    def heightForWidth(self, width: int) -> int:
        source = self._source
        if source is None:
            return super().heightForWidth(width)
        return round(source.height() * self._shown_width(width) / source.width())

    def sizeHint(self) -> QSize:
        return super().sizeHint() if self._source is None else self._source.size()

    def minimumSizeHint(self) -> QSize:
        if self._source is None:
            return super().minimumSizeHint()
        return QSize(MIN_CHART_WIDTH, self.heightForWidth(MIN_CHART_WIDTH))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._rescale()

    def _rescale(self) -> None:
        source = self._source
        if source is None:
            return
        width = self._shown_width(self.width())
        shown = self.pixmap()
        if shown.isNull() or shown.width() != width:
            mode = Qt.TransformationMode.SmoothTransformation
            super().setPixmap(
                source if width == source.width() else source.scaledToWidth(width, mode)
            )


class SectionBlock(QFrame):
    """One statistic: title, notes, and its content or why there is none."""

    def __init__(self, block: Block, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = block.key
        self.state = block.state
        self.setObjectName("reportSection")
        self.title = _label(block.title, "sectionTitle")
        self.notes: list[QLabel] = []
        self.chart: ChartLabel | None = None
        self.chart_name: str | None = None
        self._svg: bytes | None = None
        """The chart shown (`set_chart`)."""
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
            widget = ReportTree(table) if any(table.levels) else ReportTable(table)
            self.tables.append(widget)
            self.layout_.addWidget(widget)
        for note in block.trailing:
            self.add_note(note)
        if block.chart is not None:
            self.chart_name = block.chart
            self.chart = ChartLabel(tr("player_eval.view.drawing"))
            self.layout_.addWidget(self.chart)

    def add_note(self, note: Note) -> QLabel:
        label = _label(note.text, NOTE_STYLES[note.kind])
        self.notes.append(label)
        self.layout_.addWidget(label)
        return label

    def set_chart(self, svg: bytes | None, image: QImage | None = None) -> None:
        """Show the chart `svg` (`None`: it could not be drawn), from `image` when it was
        rendered already (in the drawing thread), else rendered now."""
        if self.chart is None or (svg is not None and svg is self._svg):
            return
        self._svg = svg
        if svg is not None and image is None:
            image = render_svg(svg, CHART_WIDTH)
        if svg is None or image is None:
            self.chart.setText(tr("player_eval.view.chart_failed"))
            return
        self.chart.set_chart(QPixmap.fromImage(image))


def render_svg(svg: bytes, width: int) -> QImage | None:
    """`svg` rendered `width` pixels wide, its height following; `None` if it does not render.
    A `QImage`, unlike a `QPixmap`, may be painted outside the GUI thread."""
    renderer = QSvgRenderer(QByteArray(svg))
    box = renderer.viewBoxF()
    if not renderer.isValid() or box.width() <= 0 or box.height() <= 0:
        return None
    height = max(1, round(width * box.height() / box.width()))
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, width, height))
    painter.end()
    return image


def breakable_path(path: object) -> str:
    """`path` with a zero-width space after each separator, so a label can wrap it."""
    text = str(path)
    for separator in {"/", "\\"}:
        text = text.replace(separator, separator + ZERO_WIDTH_SPACE)
    return text


def chart_style(palette: QPalette) -> ChartStyle:
    """Charts drawn on the window colour (the report has no card behind it), in its text
    colours."""
    role = QPalette.ColorRole
    return ChartStyle(
        background=palette.color(role.Window).name(),
        text=palette.color(role.WindowText).name(),
        muted=palette.color(role.PlaceholderText).name(),
    )


CHART_CACHE_SIZE = 8
"""Reports whose charts are kept (per colours and language)."""

ChartKey = tuple[str, ChartStyle, str]
"""(digest of the report's sections, colours, language code)."""


def chart_key(sections: Mapping[str, object], style: ChartStyle) -> ChartKey:
    """What a report's charts depend on: its sections (not its id: the content decides),
    the colours they are drawn in and the language of their labels."""
    text = json.dumps(sections, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return digest, style, current_language().code


class _ChartSignals(QObject):
    """Carries each chart from the drawing thread to the view's thread."""

    drawn = Signal(object, object, str, object, object)
    """(the task, its `ChartStyle`, the chart's name, its SVG bytes, the `QImage` they render
    to, or `None`)."""


class ReportView(QWidget):
    back_requested = Signal()
    charts_ready = Signal()
    pdf_saved = Signal(object)
    """The `Path` a PDF was written to."""
    pdf_finished = Signal()
    """Saving a PDF ended (saved or failed)."""
    puzzles_created = Signal(object)
    """The `SetEntry` of a puzzle set made from the report."""

    def __init__(
        self,
        *,
        choose_pdf: ChoosePdf | None = None,
        services: PlayerEvalServices | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Without `services` (or their set library) **Generate Puzzles** says there is no
        engine."""
        super().__init__(parent)
        self._texts = Texts()
        self._choose_pdf = choose_pdf  # the Qt dialog made when asked: its closure holds `self`
        self._services = services
        self.report_busy: Callable[[], bool] = lambda: False
        """Whether a report job (or cache update) is running: no puzzles meanwhile."""
        self.puzzle_dialog: GeneratePuzzlesDialog | None = None
        self._puzzle_tasks: list[FetchTask] = []
        self.report_id: uuid.UUID | None = None
        self.report: ReportJson | None = None
        self.blocks: dict[str, SectionBlock] = {}
        self.charts: dict[str, bytes] = {}
        """The SVG of each chart shown."""
        self.charts_style: ChartStyle | None = None
        """The style `charts` were drawn in."""
        self._task: FetchTask | None = None
        self._pdf_task: FetchTask | None = None
        self._pending = 0
        self._chart_cache: OrderedDict[ChartKey, dict[str, bytes]] = OrderedDict()
        self._chart_signals = _ChartSignals(self)
        self._chart_signals.drawn.connect(self._on_chart_drawn)

        self.back_button = QPushButton()
        self._texts.bind(self.back_button.setText, "player_eval.view.back")
        self.back_button.setAutoDefault(False)
        self.back_button.clicked.connect(self.back_requested)
        self.save_button = QPushButton()
        self._texts.bind(self.save_button.setText, "player_eval.pdf.save")
        self.save_button.setAutoDefault(False)
        self.save_button.clicked.connect(self.save_pdf)
        self.puzzles_button = QPushButton()
        self._texts.bind(self.puzzles_button.setText, "player_eval.puzzles.button")
        self.puzzles_button.setAutoDefault(False)
        self.puzzles_button.clicked.connect(self.generate_puzzles)
        self.save_status = _label("", "muted")  # own line, wrapped: a long path stays narrow
        self.save_status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        # wraps at any width: an unbreakable path is cut rather than widening the view
        self.save_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top = QHBoxLayout()
        top.addWidget(self.back_button)
        top.addStretch(1)
        top.addWidget(self.puzzles_button)
        top.addWidget(self.save_button)
        top.addSpacing(SAVE_BUTTON_MARGIN)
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
        layout.addWidget(self.save_status)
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

    def show_report(
        self, report_id: uuid.UUID, report: ReportJson, *, shown: ReportJson | None = None
    ) -> None:
        """Render `report` (and draw its charts in a worker thread). `shown` is the report as
        the screen shows it (streamer mode, §13.3); the PDF is always made from `report`."""
        self.shutdown()
        self.report_id, self.report = report_id, report
        self.charts, self.charts_style = {}, None
        document = report_document(shown if shown is not None else report)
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

    def _fit(self, *, invalidate: bool = True) -> None:
        """Keep the whole report's height as the minimum: a scroll area around the view
        must scroll, never squeeze charts and wrapped notes together.

        `invalidate=False` only measures again: for a `LayoutRequest`, which Qt sends after
        invalidating the layout itself. Invalidating a shown widget's layout posts another
        `LayoutRequest`, so doing it there would refit without end."""
        layout = self.layout()
        if layout is None:
            return
        if invalidate:
            layout.invalidate()  # new chart and table sizes may not have reached the layout yet
        layout.activate()
        width = self.width()
        height = layout.totalMinimumSize().height()
        if layout.hasHeightForWidth():
            height = max(height, layout.totalHeightForWidth(width))
        if self.minimumHeight() != height:
            self.setMinimumHeight(height)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit()

    def event(self, event: QEvent) -> bool:
        handled = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest:
            self._fit(invalidate=False)  # a table's rows wrapped (or unwrapped) at a new width
        return handled

    # --- charts ----------------------------------------------------------------------------

    def _draw_charts(self, report: ReportJson) -> None:
        wanted = [b for b in self.blocks.values() if b.chart is not None]
        if not wanted:
            self.charts_ready.emit()
            return
        sections = report["sections"]
        style = chart_style(self.palette())
        key = chart_key(sections, style)
        cached = self._chart_cache.get(key)
        if cached is not None:
            self._chart_cache.move_to_end(key)
            self._show_charts(style, cached)
            return
        signals = self._chart_signals
        holder: list[FetchTask] = []

        def job(ctx: FetchContext) -> object:
            from chess_trainer.player_eval.svg_charts import iter_charts  # not at startup

            charts = {}
            for name, svg in iter_charts(sections, style):
                charts[name] = svg
                image = render_svg(svg, CHART_WIDTH)
                with contextlib.suppress(RuntimeError):  # the view is gone
                    signals.drawn.emit(holder[0], style, name, svg, image)
                ctx.check_cancel()  # another report or the list: stop before the next chart
            return style, charts, key

        task = FetchTask(job, self)
        holder.append(task)
        task.worker.finished.connect(self._on_charts)
        task.worker.error.connect(self._on_charts_failed)
        task.done.connect(self._on_task_done)
        self._task = task
        self._pending = len(wanted)
        task.start()

    @Slot(object, object, str, object, object)
    def _on_chart_drawn(
        self, task: object, style: object, name: str, svg: object, image: object
    ) -> None:
        """One chart is drawn: show it now, before the others."""
        if task is not self._task or style != chart_style(self.palette()):
            return
        assert isinstance(svg, bytes) and (image is None or isinstance(image, QImage))
        for block in self.blocks.values():
            if block.chart_name == name:
                block.set_chart(svg if image is not None else None, image)
        self._fit()

    @Slot(object)
    def _on_charts(self, result: object) -> None:
        assert isinstance(result, tuple)
        if self._task is None or self.sender() is not self._task.worker:
            return  # a task stopped by `shutdown` (another report shown)
        style, charts, key = result
        if style != chart_style(self.palette()):
            return  # the palette changed meanwhile: drawn again when this task is done
        self._chart_cache[key] = charts
        while len(self._chart_cache) > CHART_CACHE_SIZE:
            self._chart_cache.popitem(last=False)
        self._show_charts(style, charts)

    def _show_charts(self, style: ChartStyle, charts: dict[str, bytes]) -> None:
        self.charts, self.charts_style = charts, style
        for block in self.blocks.values():
            if block.chart_name is not None:
                block.set_chart(charts.get(block.chart_name))
        self._pending = 0
        self._fit()
        self.charts_ready.emit()

    @Slot(object)
    def _on_charts_failed(self, _error: object) -> None:
        if self._task is None or self.sender() is not self._task.worker:
            return
        for block in self.blocks.values():
            block.set_chart(None)
        self._pending = 0
        self.charts_ready.emit()

    @Slot()
    def _on_task_done(self) -> None:
        task = self.sender()
        if task is not None:
            task.deleteLater()
        if task is not self._task:
            return  # stopped by `shutdown`: a newer task may be running
        self._task = None
        if (self._pending or self._charts_stale()) and self.report is not None:
            self._draw_charts(self.report)

    def _charts_stale(self) -> bool:
        """Whether the charts shown were drawn for another palette."""
        return self.charts_style is not None and self.charts_style != chart_style(self.palette())

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() != QEvent.Type.PaletteChange:
            return
        if self._charts_stale() and self._task is None and self.report is not None:
            self._draw_charts(self.report)  # a running draw checks the palette when it ends

    # --- the PDF ---------------------------------------------------------------------------

    def save_pdf(self) -> None:
        """Ask where, then write the report as a PDF in a worker thread."""
        report = self.report
        if report is None or self.saving:
            return
        suggested = documents_dir() / pdf_file_name(report["meta"])
        chosen = (self._choose_pdf or qt_choose_pdf(self))(str(suggested))
        if not chosen:
            return
        path = Path(chosen)
        if path.suffix.lower()[1:] != PDF_EXTENSION:
            path = path.with_name(f"{path.name}.{PDF_EXTENSION}")

        def job(ctx: FetchContext) -> object:
            from chess_trainer.player_eval.pdf import write_pdf  # fpdf2: not at startup

            write_pdf(path, report)  # charts drawn again, on the PDF's white paper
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
        self.save_status.setText(tr("player_eval.pdf.saved", path=breakable_path(path)))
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

    # --- puzzles ---------------------------------------------------------------------------

    def generate_puzzles(self) -> None:
        """Open the Generate Puzzles dialog: why not, or search the report's games."""
        report, report_id = self.report, self.report_id
        if report is None or self.puzzle_dialog is not None:
            return
        services = self._services
        library = services.set_library if services is not None else None
        default_name = default_set_name(report)

        def save(result: GeneratedPuzzles, name: str) -> SetEntry:
            assert library is not None
            return save_puzzle_set(
                library, result, name, default_name=default_name, report_id=report_id
            )

        dialog = GeneratePuzzlesDialog(default_name, save, self)
        dialog.created.connect(self._on_puzzles_created)
        dialog.finished.connect(self._on_puzzle_dialog_finished)
        self.puzzle_dialog = dialog
        problem = self._puzzle_problem(report)
        if problem is not None:
            dialog.show_unavailable(problem)
        else:
            assert services is not None  # `_puzzle_problem` says why without them
            config = engine_config_from_settings(services.settings.current)
            factory = services.puzzle_engine_factory

            def generate(
                cancel: threading.Event, progress: Callable[[PuzzleProgress], None]
            ) -> GeneratedPuzzles:
                analyses = services.open_analyses()  # in the worker thread that uses it
                try:
                    return generate_from_report(
                        report,
                        services.games,
                        analyses,
                        config,
                        cancel=cancel,
                        progress=progress,
                        engine_factory=factory,
                    )
                finally:
                    analyses.close()

            task = dialog.start(generate, self)
            task.done.connect(self._on_puzzle_task_done)
            self._puzzle_tasks.append(task)
        dialog.open()

    def _puzzle_problem(self, report: ReportJson) -> str | None:
        """Why the dialog cannot search now (the caches are only read by the search)."""
        services = self._services
        if services is None or services.set_library is None:
            return tr(UNAVAILABLE_KEYS[Unavailable.NO_ENGINE])
        reason = unavailable_reason(report, engine_config_from_settings(services.settings.current))
        if reason is not None:
            return tr(UNAVAILABLE_KEYS[reason])
        if self.report_busy():
            return tr("player_eval.puzzles.busy")
        return None

    @Slot(object)
    def _on_puzzles_created(self, entry: object) -> None:
        assert isinstance(entry, SetEntry)
        pset = entry.puzzle_set
        self.save_status.setText(
            tr("player_eval.puzzles.created", name=pset.name, count=len(pset.puzzles))
        )
        self.puzzles_created.emit(entry)

    @Slot()
    def _on_puzzle_dialog_finished(self) -> None:
        dialog, self.puzzle_dialog = self.puzzle_dialog, None
        if dialog is not None:
            dialog.deleteLater()

    @Slot()
    def _on_puzzle_task_done(self) -> None:
        task = self.sender()
        if isinstance(task, FetchTask) and task in self._puzzle_tasks:
            self._puzzle_tasks.remove(task)
            task.deleteLater()

    @property
    def generating(self) -> bool:
        """Whether a puzzle search is still running (also one cancelled and winding down)."""
        return bool(self._puzzle_tasks)

    def shutdown(self) -> None:
        """Stop drawing, saving and generating (another report, the list, closing)."""
        if self.puzzle_dialog is not None:
            self.puzzle_dialog.reject()
        for task in (self._task, self._pdf_task, *self._puzzle_tasks):
            if task is not None:
                task.shutdown()
        self._task = None
        self._pending = 0

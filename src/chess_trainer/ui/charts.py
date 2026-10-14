"""Small custom-painted charts for the statistics view. See SPEC.md §8.

Charts are painted with `QPainter` (QtCharts is not part of PySide6-Essentials): one-series
column charts with a hover tooltip per column and an optional reference marker per column, and a
sparkline item delegate for table cells.
Text uses the palette's text colours; only marks wear the accent colour.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QPointF,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPalette,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolTip,
    QWidget,
)

from chess_trainer.i18n import tr
from chess_trainer.ui.appearance import BAD, GREEN
from chess_trainer.ui.i18n import on_language_changed

SLOWER = BAD
"""End dot of a sparkline whose last value went up (slower)."""

BAR_MAX_WIDTH = 24
BAR_RADIUS = 4
MARKER_OVERHANG = 4
"""How far a column's marker reaches past each side of the column."""
GAP = 8
TICK_COUNT = 4

SPARKLINE_ROLE = int(Qt.ItemDataRole.UserRole) + 1
"""Item data role holding a sequence of numbers for `SparklineDelegate`."""


SECOND_STEPS = (1, 2, 5, 10, 15, 20, 30, 60, 120, 300, 600, 900, 1200, 1800, 3600, 7200)
"""Tick steps for durations in seconds: whole seconds, minutes and hours."""


def nice_ticks(
    maximum: float, count: int = TICK_COUNT, steps: Sequence[float] | None = None
) -> list[float]:
    """Evenly spaced round tick values from 0 to at least `maximum` (about `count` steps).

    The step is the smallest of `steps` that is large enough; by default (or beyond the
    largest of `steps`) a 1, 2, 2.5 or 5 times a power of ten.
    """
    if maximum <= 0 or not math.isfinite(maximum):
        return [0.0, float(steps[0]) if steps else 1.0]
    raw = maximum / count
    step = next((s for s in steps or () if s >= raw), None)
    if step is None:
        magnitude = 10 ** math.floor(math.log10(raw))
        step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    return [i * step for i in range(math.ceil(maximum / step - 1e-9) + 1)]


@dataclass(frozen=True, slots=True)
class Bar:
    label: str
    """Category label under the column."""
    value: float
    tooltip: str = ""
    marker: float | None = None
    """A reference value (e.g. the previous cycle's), drawn as a line across the column."""
    cap: str | None = None
    """The text on the column's cap; default the formatted value."""


def _muted(palette: QPalette) -> QColor:
    return palette.color(QPalette.ColorRole.PlaceholderText)


def _grid(palette: QPalette) -> QColor:
    colour = QColor(palette.color(QPalette.ColorRole.WindowText))
    colour.setAlphaF(0.12)
    return colour


class BarChart(QWidget):
    """A one-series column chart; clicking a column emits `bar_clicked(index)`.

    The highlighted column (or the last one, or every column with `label_all`) gets a value
    label on its cap; the other columns are drawn lighter while a column is highlighted.
    """

    bar_clicked = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._bars: list[Bar] = []
        self._format: Callable[[float], str] = lambda value: f"{value:,.0f}"
        self._steps: Sequence[float] | None = None
        self._highlight: int | None = None
        self._label_all = False
        self._hover: int | None = None
        self._empty_text: str | None = None
        """`None`: the generic "no data" message, in the current language."""
        self.setMouseTracking(True)
        self.setMinimumHeight(160)
        on_language_changed(self, self.update)

    def sizeHint(self) -> QSize:
        return QSize(360, 200)

    def set_bars(
        self,
        bars: Sequence[Bar],
        *,
        format_value: Callable[[float], str] | None = None,
        tick_steps: Sequence[float] | None = None,
        highlight: int | None = None,
        label_all: bool = False,
    ) -> None:
        """Show `bars`; `format_value` and `tick_steps` (see `nice_ticks`) persist until
        replaced. `label_all` labels every column's cap, not only the highlighted one."""
        self._bars = list(bars)
        self._label_all = label_all
        if format_value is not None:
            self._format = format_value
        if tick_steps is not None:
            self._steps = tick_steps
        self._highlight = highlight if highlight is not None and highlight < len(bars) else None
        self._hover = None
        self.update()

    def set_highlight(self, index: int | None) -> None:
        self._highlight = index if index is not None and index < len(self._bars) else None
        self.update()

    def set_empty_text(self, text: str) -> None:
        self._empty_text = text
        self.update()

    def bars(self) -> list[Bar]:
        return list(self._bars)

    def highlight(self) -> int | None:
        return self._highlight

    # -- geometry ---------------------------------------------------------------------------

    def _ticks(self) -> list[float]:
        values = [bar.value for bar in self._bars]
        values += [bar.marker for bar in self._bars if bar.marker is not None]
        return nice_ticks(max(values, default=0.0), steps=self._steps)

    def plot_rect(self) -> QRectF:
        """The area columns are drawn in (inside the axis labels)."""
        metrics = self.fontMetrics()
        label_width = max(metrics.horizontalAdvance(self._format(t)) for t in self._ticks())
        top = metrics.height() + 4  # room for the cap label
        bottom = metrics.height() + 6
        return QRectF(
            label_width + GAP,
            top,
            max(1.0, self.width() - label_width - GAP - 2),
            max(1.0, self.height() - top - bottom),
        )

    def _slot(self, plot: QRectF) -> float:
        return plot.width() / max(1, len(self._bars))

    def bar_rect(self, index: int) -> QRectF:
        plot = self.plot_rect()
        slot = self._slot(plot)
        width = min(BAR_MAX_WIDTH, max(2.0, slot * 0.6))
        top_value = self._ticks()[-1]
        height = plot.height() * max(0.0, self._bars[index].value) / top_value
        x = plot.left() + slot * index + (slot - width) / 2
        return QRectF(x, plot.bottom() - height, width, height)

    def marker_y(self, index: int) -> float | None:
        """The height of column `index`'s marker line; `None` without a marker."""
        marker = self._bars[index].marker
        if marker is None:
            return None
        plot = self.plot_rect()
        return plot.bottom() - plot.height() * max(0.0, marker) / self._ticks()[-1]

    def bar_at(self, pos: QPoint | QPointF) -> int | None:
        """The column whose slot (full plot height) contains `pos`."""
        if not self._bars:
            return None
        plot = self.plot_rect()
        if not (plot.left() <= pos.x() < plot.right() and 0 <= pos.y() <= plot.bottom()):
            return None
        index = int((pos.x() - plot.left()) // self._slot(plot))
        return index if 0 <= index < len(self._bars) else None

    # -- events -----------------------------------------------------------------------------

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        index = self.bar_at(event.position())
        if index != self._hover:
            self._hover = index
            self.update()
        if index is None:
            QToolTip.hideText()
        else:
            bar = self._bars[index]
            text = bar.tooltip or f"{bar.label}: {self._format(bar.value)}"
            QToolTip.showText(event.globalPosition().toPoint(), text, self)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hover = None
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        index = self.bar_at(event.position())
        if index is not None and event.button() == Qt.MouseButton.LeftButton:
            self.bar_clicked.emit(index)
        super().mousePressEvent(event)

    # -- painting ---------------------------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        metrics = self.fontMetrics()
        if not self._bars:
            painter.setPen(_muted(palette))
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, self._empty_text or tr("charts.no_data")
            )
            return

        plot = self.plot_rect()
        ticks = self._ticks()
        for tick in ticks:
            y = round(plot.bottom() - plot.height() * tick / ticks[-1]) + 0.5
            painter.setPen(QPen(_grid(palette), 1))
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(_muted(palette))
            text_rect = QRectF(0, y - metrics.height() / 2, plot.left() - GAP, metrics.height())
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                self._format(tick),
            )

        accent = QColor(GREEN)
        faded = QColor(accent)
        faded.setAlphaF(0.4)
        painter.setPen(Qt.PenStyle.NoPen)
        for index in range(len(self._bars)):
            emphasised = self._highlight is None or index in (self._highlight, self._hover)
            painter.setBrush(accent if emphasised else faded)
            painter.drawPath(_column_path(self.bar_rect(index)))

        marker_colour = QColor(palette.color(QPalette.ColorRole.WindowText))
        marker_colour.setAlphaF(0.75)
        pen = QPen(marker_colour, 2)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        painter.setPen(pen)
        for index in range(len(self._bars)):
            marker = self.marker_y(index)
            if marker is not None:
                column = self.bar_rect(index)
                left, right = column.left() - MARKER_OVERHANG, column.right() + MARKER_OVERHANG
                painter.drawLine(QPointF(left, marker), QPointF(right, marker))

        self._paint_labels(painter, plot)

    def _paint_labels(self, painter: QPainter, plot: QRectF) -> None:
        palette = self.palette()
        metrics = self.fontMetrics()
        slot = self._slot(plot)
        widest = max(metrics.horizontalAdvance(bar.label) for bar in self._bars) + GAP
        every = max(1, math.ceil(widest / slot))
        painter.setPen(_muted(palette))
        for index, bar in enumerate(self._bars):
            # Label every n-th column so labels never collide; always label the last one.
            if index % every and index != len(self._bars) - 1:
                continue
            if index != len(self._bars) - 1 and len(self._bars) - 1 - index < every:
                continue
            centre = plot.left() + slot * (index + 0.5)
            rect = QRectF(centre - widest / 2, plot.bottom() + 4, widest, metrics.height())
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, bar.label)

        if self._label_all:
            labelled = list(range(len(self._bars)))
        else:
            labelled = [self._highlight if self._highlight is not None else len(self._bars) - 1]
        painter.setPen(palette.color(QPalette.ColorRole.WindowText))
        for index in labelled:
            bar = self._bars[index]
            column = self.bar_rect(index)
            top = column.top()
            marker = self.marker_y(index)
            if marker is not None:
                top = min(top, marker - 1)
            text = bar.cap if bar.cap is not None else self._format(bar.value)
            width = metrics.horizontalAdvance(text) + GAP
            rect = QRectF(
                column.center().x() - width / 2, top - metrics.height() - 2, width, metrics.height()
            )
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)


def _column_path(rect: QRectF) -> QPainterPath:
    """A column with rounded top corners and a square base."""
    path = QPainterPath()
    if rect.height() <= 0:
        return path
    radius = min(BAR_RADIUS, rect.width() / 2, rect.height())
    path.moveTo(rect.left(), rect.bottom())
    path.lineTo(rect.left(), rect.top() + radius)
    path.quadTo(rect.left(), rect.top(), rect.left() + radius, rect.top())
    path.lineTo(rect.right() - radius, rect.top())
    path.quadTo(rect.right(), rect.top(), rect.right(), rect.top() + radius)
    path.lineTo(rect.right(), rect.bottom())
    path.closeSubpath()
    return path


# --- sparkline ------------------------------------------------------------------------------

SPARKLINE_WIDTH = 64


def sparkline_points(values: Sequence[float], rect: QRectF) -> list[QPointF]:
    """`values` spread across `rect`, the smallest at the bottom and the largest at the top."""
    if not values:
        return []
    low, high = min(values), max(values)
    span = high - low
    step = rect.width() / (len(values) - 1) if len(values) > 1 else 0.0
    points = []
    for i, value in enumerate(values):
        fraction = (value - low) / span if span else 0.5
        x = rect.left() + step * i if len(values) > 1 else rect.center().x()
        points.append(QPointF(x, rect.bottom() - fraction * rect.height()))
    return points


class SparklineDelegate(QStyledItemDelegate):
    """Paints the cell's `SPARKLINE_ROLE` values as a line on the left, its text on the right.

    The end dot is green when the last value is lower than the one before (faster) and red
    when it is higher; the text carries the same information, so colour is never alone.
    """

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        values = index.data(SPARKLINE_ROLE)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        text = opt.text
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        rect = QRectF(opt.rect).adjusted(6, 0, -6, 0)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        text_role = QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if values:
            line_rect = QRectF(rect.left(), rect.top() + 6, SPARKLINE_WIDTH, rect.height() - 12)
            points = sparkline_points(list(values), line_rect.adjusted(3, 3, -3, -3))
            line = QColor(opt.palette.color(text_role))
            line.setAlphaF(0.55)
            pen = QPen(line, 1.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawPolyline(points)
            if len(values) > 1 and values[-1] != values[-2]:
                end = QColor(GREEN if values[-1] < values[-2] else SLOWER)
            else:
                end = line
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(end)
            painter.drawEllipse(points[-1], 3, 3)
        painter.setPen(opt.palette.color(text_role))
        painter.drawText(rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)
        painter.restore()

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        size = super().sizeHint(option, index)
        return QSize(size.width() + SPARKLINE_WIDTH + 12, size.height())

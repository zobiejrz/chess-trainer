"""The rated-endgames statistics page. See SPEC.md §12.16, §8; DESIGN §16 of
docs/endgames/DESIGN.md.

Every figure comes from the attempt rows (`endgames.stats.endgame_stats`), read again whenever the
page is shown and after Erase data, a restore, merge or undo: the current rating ± RD, the peak, the
rated attempts and their success rate, the rated-endgame streak (§5.5); the rating over time (the
rating after each local day's last rated attempt, with a band of ± RD); the attempts by mode and by
target; the last 50 attempts, each with Retry while the pool still holds its position. The page
scrolls vertically, each part a card; "No endgames played yet" before any attempt.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from datetime import date

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPalette,
    QPen,
    QPolygonF,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.clock import Clock
from chess_trainer.endgames.pool import Pool
from chess_trainer.endgames.stats import (
    MODES,
    TARGETS,
    DayRating,
    EndgameStats,
    Figures,
    endgame_stats,
)
from chess_trainer.i18n import format_day_month, format_day_month_year, tr, tr_key
from chess_trainer.settings import SettingsStore
from chess_trainer.stats import Streak
from chess_trainer.storage import EndgameAttempt, EventStore, Mode, StorageError
from chess_trainer.storage import Target as StoredTarget
from chess_trainer.ui.appearance import GREEN
from chess_trainer.ui.back import BackButton, BackLabel
from chess_trainer.ui.charts import nice_ticks
from chess_trainer.ui.endgame_session_view import OUTCOMES, REASONS, format_change
from chess_trainer.ui.endgame_view import PoolSource, rating_text
from chess_trainer.ui.formatting import format_score
from chess_trainer.ui.i18n import Texts, on_language_changed

_log = logging.getLogger(__name__)

_STYLE = """
#title { font-size: 22px; font-weight: 600; }
#statsCard { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
#cardTitle { font-size: 16px; font-weight: 600; }
#figure { font-size: 22px; font-weight: 600; }
#header { font-weight: 600; }
#empty { font-size: 15px; color: palette(placeholder-text); }
"""

MODE_NAMES = {
    Mode.NORMAL: tr_key("endgames.mode.normal"),
    Mode.HARD: tr_key("endgames.mode.hard"),
    Mode.HARDER: tr_key("endgames.mode.harder"),
    Mode.PRACTICE: tr_key("endgames.mode.practice"),
    Mode.RETRY: tr_key("endgames.mode.retry"),
}
TARGET_NAMES = {
    StoredTarget.WIN: tr_key("endgames.target.win"),
    StoredTarget.DRAW: tr_key("endgames.target.draw"),
}
GROUP_HEADERS = (
    tr_key("endgames.stats.column.attempts"),
    tr_key("endgames.stats.column.successes"),
    tr_key("endgames.stats.column.rate"),
    tr_key("endgames.stats.column.average"),
)
RECENT_HEADERS = (
    tr_key("endgames.stats.column.date"),
    tr_key("endgames.stats.column.mode"),
    tr_key("endgames.stats.column.target"),
    tr_key("endgames.stats.column.rating"),
    tr_key("endgames.stats.column.outcome"),
    tr_key("endgames.stats.column.change"),
)
PAGE_WIDTH = 960
CHART_PAD = 8
CHART_TICKS = 4


def _label(text: str = "", name: str | None = None) -> QLabel:
    label = QLabel(text)
    if name is not None:
        label.setObjectName(name)
    return label


def _card(title_key: str, texts: Texts) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("statsCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(16, 12, 16, 16)
    layout.setSpacing(8)
    title = _label(name="cardTitle")
    texts.bind(title.setText, title_key)
    layout.addWidget(title)
    return card, layout


def _rate(figures: Figures) -> str:
    rate = figures.success_rate
    return "—" if rate is None else format_score(rate)


def _streak(streak: Streak) -> str:
    """The streak figure: the current streak and the best, or that it is a new best."""
    if streak.new_best:
        return tr("endgames.stats.streak_new_best", current=streak.current)
    return tr("endgames.stats.streak_value", current=streak.current, best=streak.best)


def _average(figures: Figures) -> str:
    average = figures.average_rating
    return "—" if average is None else str(round(average))


def _scrolling_column() -> tuple[QScrollArea, QVBoxLayout]:
    """A vertically scrolling page whose content is a centred column of at most `PAGE_WIDTH`,
    as tall as its cards need (never squeezed into the window)."""
    column = QWidget()
    column.setMaximumWidth(PAGE_WIDTH)
    column_layout = QVBoxLayout(column)
    column_layout.setContentsMargins(24, 24, 24, 24)
    column_layout.setSpacing(12)
    content = QWidget()
    centre = QHBoxLayout(content)
    centre.setContentsMargins(0, 0, 0, 0)
    centre.addStretch(1)
    centre.addWidget(column, 100)
    centre.addStretch(1)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidget(content)
    return scroll, column_layout


class RatingChart(QWidget):
    """The rating after each day's last rated attempt as a line, with a band of ± RD."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.points: tuple[DayRating, ...] = ()
        self.setMinimumHeight(200)
        on_language_changed(self, self.update)

    def set_points(self, points: Sequence[DayRating]) -> None:
        self.points = tuple(points)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(560, 220)

    def value_range(self) -> tuple[float, float, list[float]]:
        """The lowest and highest value shown and the tick values between them."""
        low = min(p.rating - p.rd for p in self.points)
        high = max(p.rating + p.rd for p in self.points)
        span = nice_ticks(max(1.0, high - low), CHART_TICKS)
        step = span[1] - span[0]
        bottom = step * (low // step)
        ticks = [bottom + i * step for i in range(len(span) + 2)]
        ticks = [t for t in ticks if t <= high + step]
        return ticks[0], ticks[-1], ticks

    def plot_rect(self) -> QRectF:
        metrics = self.fontMetrics()
        left = metrics.horizontalAdvance("0000") + 2 * CHART_PAD
        bottom = metrics.height() + CHART_PAD
        return QRectF(
            left, CHART_PAD, self.width() - left - CHART_PAD, self.height() - bottom - CHART_PAD
        )

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        muted = palette.color(QPalette.ColorRole.PlaceholderText)
        if not self.points:
            painter.setPen(muted)
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, tr("endgames.stats.no_rated")
            )
            return
        plot = self.plot_rect()
        low, high, ticks = self.value_range()
        metrics = self.fontMetrics()

        def y_of(value: float) -> float:
            return plot.bottom() - plot.height() * (value - low) / max(1.0, high - low)

        count = len(self.points)

        def x_of(index: int) -> float:
            return (
                plot.center().x()
                if count == 1
                else plot.left() + plot.width() * index / (count - 1)
            )

        grid = QColor(palette.color(QPalette.ColorRole.WindowText))
        grid.setAlphaF(0.12)
        for tick in ticks:
            y = round(y_of(tick)) + 0.5
            painter.setPen(QPen(grid, 1))
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(muted)
            painter.drawText(
                QRectF(0, y - metrics.height() / 2, plot.left() - CHART_PAD, metrics.height()),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                f"{tick:.0f}",
            )
        band = QPolygonF(
            [QPointF(x_of(i), y_of(p.rating + p.rd)) for i, p in enumerate(self.points)]
            + [
                QPointF(x_of(i), y_of(p.rating - p.rd))
                for i, p in reversed(list(enumerate(self.points)))
            ]
        )
        fill = QColor(GREEN)
        fill.setAlphaF(0.18)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        if count == 1:  # one day: its ± RD as a short bar
            only = self.points[0]
            top, bottom = y_of(only.rating + only.rd), y_of(only.rating - only.rd)
            painter.drawRoundedRect(QRectF(x_of(0) - 6, top, 12, bottom - top), 3, 3)
        else:
            painter.drawPolygon(band)
        line = QPainterPath()
        for i, point in enumerate(self.points):
            at = QPointF(x_of(i), y_of(point.rating))
            if i == 0:
                line.moveTo(at)
            else:
                line.lineTo(at)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(GREEN), 2))
        painter.drawPath(line)
        if count == 1:
            painter.setBrush(QColor(GREEN))
            painter.drawEllipse(QPointF(x_of(0), y_of(self.points[0].rating)), 3, 3)
        painter.setPen(muted)
        first, last = self.points[0].day, self.points[-1].day
        text_y = plot.bottom() + 4
        painter.drawText(
            QRectF(plot.left(), text_y, plot.width(), metrics.height()),
            Qt.AlignmentFlag.AlignLeft,
            format_day_month(first),
        )
        if count > 1:
            painter.drawText(
                QRectF(plot.left(), text_y, plot.width(), metrics.height()),
                Qt.AlignmentFlag.AlignRight,
                format_day_month(last),
            )


class EndgameStatsView(QWidget):
    """The endgame statistics (§12.16)."""

    back_requested = Signal()
    retry_requested = Signal(object)
    """An `EndgameAttempt` to replay (mode `retry`)."""

    def __init__(
        self,
        store: EventStore,
        settings: SettingsStore,
        pool: PoolSource,
        parent: QWidget | None = None,
        *,
        clock: Clock | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._settings = settings
        self._pool = pool
        self._clock = clock or store.clock
        self._texts = Texts()
        self.stats: EndgameStats | None = None
        self.retry_buttons: list[tuple[QPushButton, EndgameAttempt]] = []
        self._stale = True
        self._build()
        self.setStyleSheet(_STYLE)
        on_language_changed(self, self.retranslate)

    def _build(self) -> None:
        self.back_button = BackButton(
            BackLabel(tr_key("endgames.stats.back"), tr_key("endgames.stats.back_tip"))
        )
        self.back_button.clicked.connect(self.back_requested.emit)
        self.title_label = _label(name="title")
        self._texts.bind(self.title_label.setText, tr_key("endgames.stats.title"))
        self.empty_label = _label(name="empty")
        self._texts.bind(self.empty_label.setText, tr_key("endgames.stats.empty"))

        self.rating_card, rating = _card(tr_key("endgames.stats.rating_title"), self._texts)
        self.figures = QGridLayout()
        self.figures.setHorizontalSpacing(24)
        rating.addLayout(self.figures)
        self.chart_card, chart = _card(tr_key("endgames.stats.chart_title"), self._texts)
        self.chart = RatingChart()
        chart.addWidget(self.chart)
        self.mode_card, mode = _card(tr_key("endgames.stats.by_mode"), self._texts)
        self.mode_grid = QGridLayout()
        mode.addLayout(self.mode_grid)
        self.target_card, target = _card(tr_key("endgames.stats.by_target"), self._texts)
        self.target_grid = QGridLayout()
        target.addLayout(self.target_grid)
        self.recent_card, recent = _card(tr_key("endgames.stats.recent"), self._texts)
        self.recent_grid = QGridLayout()
        self.recent_grid.setHorizontalSpacing(14)
        recent.addLayout(self.recent_grid)

        self.scroll_area, column = _scrolling_column()
        column.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        column.addWidget(self.title_label)
        column.addWidget(self.empty_label)
        for card in (
            self.rating_card,
            self.chart_card,
            self.mode_card,
            self.target_card,
            self.recent_card,
        ):
            column.addWidget(card)
        column.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.scroll_area)

    # --- data ---------------------------------------------------------------------------------

    def refresh(self) -> None:
        """Read the attempt rows again and show them."""
        loaded = self._pool.loaded
        pool = loaded if isinstance(loaded, Pool) else None
        if loaded is None:
            found = self._pool.get()  # read once in a run; usually the page has read it already
            pool = found if isinstance(found, Pool) else None
        try:
            rows = self._store.endgame_attempts()
        except sqlite3.Error, StorageError:
            _log.exception("reading the endgame attempts failed")
            rows = []
        self.stats = endgame_stats(
            rows,
            now_ms=self._clock.now().ts_ms,
            rollover_hour=self._settings.current.rollover_hour,
            pool=pool,
        )
        self._stale = False
        self._show()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()

    def retranslate(self) -> None:
        self._texts.apply()
        self.back_button.retranslate()
        if self.stats is not None:
            self._show()

    # --- display ------------------------------------------------------------------------------

    @staticmethod
    def _clear(grid: QGridLayout) -> None:
        while grid.count():
            item = grid.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()

    def _show(self) -> None:
        stats = self.stats
        assert stats is not None
        empty = stats.empty
        self.empty_label.setVisible(empty)
        for card in (
            self.rating_card,
            self.chart_card,
            self.mode_card,
            self.target_card,
            self.recent_card,
        ):
            card.setVisible(not empty)
        self._show_figures(stats)
        self.chart.set_points(stats.over_time)
        self._show_groups(self.mode_grid, [(tr(MODE_NAMES[m]), stats.by_mode[m]) for m in MODES])
        self._show_groups(
            self.target_grid, [(tr(TARGET_NAMES[t]), stats.by_target[t]) for t in TARGETS]
        )
        self._show_recent(stats)

    def _show_figures(self, stats: EndgameStats) -> None:
        self._clear(self.figures)
        rating = stats.rating
        cells: tuple[tuple[str, str, str], ...] = (
            (
                tr_key("endgames.stats.current"),
                tr("endgames.stats.rating_rd", rating=rating_text(rating), rd=round(rating.rd)),
                "",
            ),
            (
                tr_key("endgames.stats.peak"),
                "—" if stats.peak is None else str(stats.peak),
                "",
            ),
            (tr_key("endgames.stats.rated_attempts"), str(stats.rated.attempts), ""),
            (tr_key("endgames.stats.success_rate"), _rate(stats.rated), ""),
            (
                tr_key("endgames.stats.streak"),
                _streak(stats.streak),
                tr("streak.endgame_tip"),
            ),
        )
        for column, (key, value, tip) in enumerate(cells):
            caption = _label(tr(key), "muted")
            figure = _label(value, "figure")
            for widget in (caption, figure):
                widget.setToolTip(tip)
            self.figures.addWidget(caption, 0, column)
            self.figures.addWidget(figure, 1, column)

    def _show_groups(self, grid: QGridLayout, groups: list[tuple[str, Figures]]) -> None:
        self._clear(grid)
        for column, key in enumerate(GROUP_HEADERS, start=1):
            grid.addWidget(_label(tr(key), "header"), 0, column, Qt.AlignmentFlag.AlignRight)
        for row, (name, figures) in enumerate(groups, start=1):
            grid.addWidget(_label(name), row, 0)
            values = (
                str(figures.attempts),
                str(figures.successes),
                _rate(figures),
                _average(figures),
            )
            for column, value in enumerate(values, start=1):
                grid.addWidget(_label(value), row, column, Qt.AlignmentFlag.AlignRight)
        grid.setColumnStretch(0, 1)

    def _show_recent(self, stats: EndgameStats) -> None:
        self._clear(self.recent_grid)
        self.retry_buttons = []
        for column, key in enumerate(RECENT_HEADERS):
            self.recent_grid.addWidget(_label(tr(key), "header"), 0, column)
        today = self._clock.now().local_day(self._settings.current.rollover_hour)
        for row, recent in enumerate(stats.recent, start=1):
            attempt = recent.attempt
            outcome = tr(
                "endgames.stats.outcome",
                outcome=tr(OUTCOMES[attempt.outcome]),
                reason=tr(REASONS[attempt.reason]),
            )
            change = "" if recent.change is None else format_change(recent.change)
            values = (
                self._day_text(recent.day, today),
                tr(MODE_NAMES[attempt.mode]),
                tr(TARGET_NAMES[attempt.target]),
                str(attempt.position_rating),
                outcome,
                change,
            )
            for column, value in enumerate(values):
                self.recent_grid.addWidget(_label(value), row, column)
            if recent.retryable:
                button = QPushButton(tr("endgames.stats.retry"))
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(lambda _=False, a=attempt: self.retry_requested.emit(a))
                self.recent_grid.addWidget(button, row, len(values))
                self.retry_buttons.append((button, attempt))
        self.recent_grid.setColumnStretch(4, 1)

    @staticmethod
    def _day_text(day: date, today: date) -> str:
        return format_day_month(day) if day.year == today.year else format_day_month_year(day)

    def set_piece_sets(self, _piece_sets: object) -> None:
        """The page has no boards."""

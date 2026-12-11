"""The statistics view: one run's cycles compared, and puzzles ranked by weakness. See SPEC.md §8.

A thin view over the Qt-free `stats` report. It shows one run: the active run (a card's Statistics)
or an ended one (the History page); the back button returns to where it was opened from. A set that
is no longer loaded is shown from the log alone: no tiers, no rating bands and no replay. The
*Cycles* tab summarises the selected cycle (tiles, and the set's training streak over every run,
§5.5), lists every cycle, charts average time, accuracy, daily activity and accuracy by rating band
(against the cycle before), and compares the selected cycle with the one before. The *Puzzles* tab
is a sortable, filterable table, weakest puzzles first; each row's play button emits
`review_requested` to replay the puzzle without recording anything (§7.1). Leaving the view for a
review keeps its tab, scroll position, sort and filter. Every text is rebuilt after a language
switch (§8.1).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtGui import QPainter, QPainterPath, QPalette, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import (
    format_day_month,
    format_day_month_year,
    format_weekday_day_month,
    tr,
    tr_key,
)
from chess_trainer.setfile import PuzzleSet
from chess_trainer.settings import SettingsStore
from chess_trainer.stats import (
    CycleDetail,
    CycleRow,
    CycleStatus,
    PuzzleFilter,
    PuzzleRow,
    RatingBand,
    StatsReport,
    Streak,
    build_report,
    cycle_detail,
)
from chess_trainer.storage import EventStore, KnownSet
from chess_trainer.storage.queries import Accuracy
from chess_trainer.ui.back import BackButton, BackLabel
from chess_trainer.ui.charts import (
    SECOND_STEPS,
    SPARKLINE_ROLE,
    Bar,
    BarChart,
    SparklineDelegate,
)
from chess_trainer.ui.formatting import format_elapsed
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.widgets import ComboBox

BACK_HOME = BackLabel(tr_key("common.back_home"), tr_key("common.back_home_tip"))

_STYLE = """
#title { font-size: 22px; font-weight: 600; }
#tile { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
#tileValue { font-size: 22px; font-weight: 600; }
#empty { font-size: 15px; color: palette(placeholder-text); }
"""

FILTER_KEYS = {
    PuzzleFilter.ALL: tr_key("stats.filter_all"),
    PuzzleFilter.MISSED: tr_key("stats.filter_missed"),
    PuzzleFilter.MISSED_LAST: tr_key("stats.filter_missed_last"),
    PuzzleFilter.SLOWER: tr_key("stats.filter_slower"),
}
STATUS_KEYS = {
    CycleStatus.IN_PROGRESS: tr_key("stats.status.in_progress"),
    CycleStatus.COMPLETE: tr_key("stats.status.complete"),
    CycleStatus.ABANDONED: tr_key("stats.status.abandoned"),
}
BAND_KEYS = {
    RatingBand.E: (tr_key("stats.band.E"), tr_key("stats.band_range.E")),
    RatingBand.D: (tr_key("stats.band.D"), tr_key("stats.band_range.D")),
    RatingBand.C: (tr_key("stats.band.C"), tr_key("stats.band_range.C")),
    RatingBand.B: (tr_key("stats.band.B"), tr_key("stats.band_range.B")),
    RatingBand.A: (tr_key("stats.band.A"), tr_key("stats.band_range.A")),
    RatingBand.EXPERT: (tr_key("stats.band.expert"), tr_key("stats.band_range.expert")),
    RatingBand.MASTER: (tr_key("stats.band.master"), tr_key("stats.band_range.master")),
    RatingBand.UNRATED: (tr_key("stats.band.unrated"), tr_key("stats.band_range.unrated")),
}
"""Per rating band: its name under the column and its rating range in the tooltip."""


# --- formatting (pure, so it is easy to test) ----------------------------------------------


def format_time(milliseconds: int | None) -> str:
    return "—" if milliseconds is None else format_elapsed(milliseconds)


def format_percent(ratio: float | None) -> str:
    return "—" if ratio is None else f"{ratio:.0%}"


def format_time_delta(delta_ms: int | None) -> str:
    """`▼ 0:08` (faster), `▲ 0:08` (slower), `±0:00`; empty without a comparison."""
    if delta_ms is None:
        return ""
    if abs(delta_ms) < 1000:
        return "±0:00"
    return f"{'▼' if delta_ms < 0 else '▲'} {format_elapsed(abs(delta_ms))}"


def format_points_delta(delta: float | None) -> str:
    """Accuracy change in percentage points: `▲ 6 pts`, `▼ 3 pts`, `±0 pts`."""
    if delta is None:
        return ""
    points = round(delta * 100)
    if points == 0:
        return tr("stats.points_zero")
    return tr("stats.points_delta", arrow="▲" if points > 0 else "▼", points=abs(points))


def format_trend(trend: float | None) -> str:
    """Change of the latest solve time: `-35%` is faster, `+12%` slower."""
    if trend is None:
        return "—"
    percent = round(trend * 100)
    if percent == 0:
        return "±0%"
    return f"{'-' if percent < 0 else '+'}{abs(percent)}%"


def _label(text: str = "", name: str | None = None) -> QLabel:
    label = QLabel(text)
    if name is not None:
        label.setObjectName(name)
    label.setWordWrap(True)
    return label


# --- puzzle table ---------------------------------------------------------------------------

_NUMERIC = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
_TEXT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter


class PuzzleColumn:
    PUZZLE, SECTION, ATTEMPTS, MISSED, WRONG, AVERAGE, LAST, TREND, PLAY = range(9)


_HEADERS = (
    tr_key("stats.column.puzzle"),
    tr_key("stats.column.section"),
    tr_key("stats.column.attempts"),
    tr_key("stats.column.missed"),
    tr_key("stats.column.wrong"),
    tr_key("stats.column.average"),
    tr_key("stats.column.last"),
    tr_key("stats.column.trend"),
    tr_key("stats.column.review"),
)
_HEADER_TIPS = (
    tr_key("stats.column_tip.puzzle"),
    tr_key("stats.column_tip.section"),
    tr_key("stats.column_tip.attempts"),
    tr_key("stats.column_tip.missed"),
    tr_key("stats.column_tip.wrong"),
    tr_key("stats.column_tip.average"),
    tr_key("stats.column_tip.last"),
    tr_key("stats.column_tip.trend"),
    tr_key("stats.column_tip.review"),
)

SortKey = tuple[float | int, ...]


def _sort_key(row: PuzzleRow, column: int) -> SortKey:
    index = row.puzzle_index
    match column:
        case PuzzleColumn.ATTEMPTS:
            return (row.attempts, -index)
        case PuzzleColumn.MISSED:
            return row.weakness
        case PuzzleColumn.WRONG:
            return (row.wrong_attempts, -index)
        case PuzzleColumn.AVERAGE:
            return (row.average_time_ms or 0, -index)
        case PuzzleColumn.LAST:
            return (row.last_time_ms or 0, -index)
        case PuzzleColumn.TREND:
            trend = row.trend
            return (trend is not None, trend or 0.0, -index)
        case _:  # puzzle and section follow set order
            return (index,)


class PuzzleTableModel(QAbstractTableModel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[PuzzleRow] = []
        self._numbers: Mapping[int, int] = {}
        self._keys: dict[int, list[SortKey]] = {}
        """Each sorted column's keys, by row: computed once per `set_rows`, not per comparison
        (a row's figures are derived from its history every time they are asked for)."""

    def set_rows(self, rows: Sequence[PuzzleRow], numbers: Mapping[int, int] | None = None) -> None:
        """Show `rows`; `numbers` maps cycles to the numbers shown (their place in the run)."""
        self.beginResetModel()
        self._rows = list(rows)
        self._numbers = numbers or {}
        self._keys = {}
        self.endResetModel()

    def row(self, row: int) -> PuzzleRow:
        return self._rows[row]

    def retranslate(self) -> None:
        """Tell the views that every text changed (a language switch)."""
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(_HEADERS) - 1)
        if self._rows:
            last = self.index(len(self._rows) - 1, len(_HEADERS) - 1)
            self.dataChanged.emit(self.index(0, 0), last)

    def sort_key(self, row: int, column: int) -> SortKey:
        keys = self._keys.get(column)
        if keys is None:
            keys = self._keys[column] = [_sort_key(r, column) for r in self._rows]
        return keys[row]

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex | None = None) -> int:
        return 0 if parent is not None and parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex | None = None) -> int:
        return 0 if parent is not None and parent.isValid() else len(_HEADERS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> object:
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return tr(_HEADERS[section])
        if role == Qt.ItemDataRole.ToolTipRole:
            return tr(_HEADER_TIPS[section])
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return _TEXT if section <= PuzzleColumn.SECTION else _NUMERIC
        return None

    def data(
        self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole
    ) -> object:
        if not index.isValid():
            return None
        row, column = self._rows[index.row()], index.column()
        if column == PuzzleColumn.PLAY:
            if role in (Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
                return tr("review.play_tip", number=row.puzzle_index + 1)
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return self._text(row, column)
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return _TEXT if column <= PuzzleColumn.SECTION else _NUMERIC
        if role == Qt.ItemDataRole.ToolTipRole and column in (
            PuzzleColumn.AVERAGE,
            PuzzleColumn.LAST,
            PuzzleColumn.TREND,
        ):
            times = row.solve_times
            if not times:
                return tr("stats.not_solved")
            return "\n".join(
                tr(
                    "stats.cycle_time",
                    cycle=self._numbers.get(cycle, cycle),
                    time=format_elapsed(ms),
                )
                for cycle, ms in times
            )
        if role == SPARKLINE_ROLE and column == PuzzleColumn.TREND:
            return [ms for _, ms in row.solve_times]
        return None

    @staticmethod
    def _text(row: PuzzleRow, column: int) -> str:
        match column:
            case PuzzleColumn.PUZZLE:
                return tr("common.puzzle_number", number=row.puzzle_index + 1)
            case PuzzleColumn.SECTION:
                return row.section
            case PuzzleColumn.ATTEMPTS:
                return str(row.attempts)
            case PuzzleColumn.MISSED:
                return tr("stats.missed_of", missed=row.missed, attempts=row.attempts)
            case PuzzleColumn.WRONG:
                return str(row.wrong_attempts)
            case PuzzleColumn.AVERAGE:
                return format_time(row.average_time_ms)
            case PuzzleColumn.LAST:
                return format_time(row.last_time_ms)
            case _:
                return format_trend(row.trend)


class PuzzleFilterProxy(QSortFilterProxyModel):
    """Filters by `PuzzleFilter` and tier; sorts by the report's keys (§8)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = PuzzleFilter.ALL
        self._tier: str | None = None

    def set_filter(self, kind: PuzzleFilter, tier: str | None) -> None:
        if not hasattr(self, "endFilterChange"):  # Qt < 6.10
            self._kind, self._tier = kind, tier
            self.invalidateRowsFilter()
            return
        self.beginFilterChange()
        self._kind, self._tier = kind, tier
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def _model(self) -> PuzzleTableModel:
        model = self.sourceModel()
        assert isinstance(model, PuzzleTableModel)
        return model

    def filterAcceptsRow(
        self, source_row: int, source_parent: QModelIndex | QPersistentModelIndex
    ) -> bool:
        return self._model().row(source_row).matches(self._kind, self._tier)

    def lessThan(
        self,
        source_left: QModelIndex | QPersistentModelIndex,
        source_right: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        model = self._model()
        left = model.sort_key(source_left.row(), source_left.column())
        return left < model.sort_key(source_right.row(), source_right.column())

    def puzzle_indices(self) -> list[int]:
        """Puzzle indices of the visible rows, in display order."""
        model = self._model()
        return [
            model.row(self.mapToSource(self.index(r, 0)).row()).puzzle_index
            for r in range(self.rowCount())
        ]


class PlayButtonDelegate(QStyledItemDelegate):
    """Paints the play column's button: a triangle in the accent colour (§8)."""

    SIZE = 12

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        centre = opt.rect.center()
        half = self.SIZE / 2
        path = QPainterPath()
        path.moveTo(centre.x() - half * 0.8, centre.y() - half)
        path.lineTo(centre.x() + half, centre.y())
        path.lineTo(centre.x() - half * 0.8, centre.y() + half)
        path.closeSubpath()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        role = QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Highlight
        painter.setBrush(opt.palette.color(role))
        painter.drawPath(path)
        painter.restore()


# --- cycles tab -----------------------------------------------------------------------------


class StatTile(QFrame):
    """A labelled figure with an optional change line; `caption_key` names the label."""

    def __init__(self, caption_key: str) -> None:
        super().__init__()
        self.setObjectName("tile")
        self.caption_label = _label(name="caption")
        self._texts = Texts()
        self._texts.bind(lambda text: self.caption_label.setText(text.upper()), caption_key)
        on_language_changed(self, self._texts.apply)
        self.value_label = _label(name="tileValue")
        self.note_label = _label(name="muted")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(2)
        layout.addWidget(self.caption_label)
        layout.addWidget(self.value_label)
        layout.addWidget(self.note_label)

    def set(self, value: str, note: str = "") -> None:
        self.value_label.setText(value)
        self.note_label.setText(note)


class CycleColumn:
    CYCLE, STARTED, STATUS, SOLVED, ACCURACY, AVERAGE, TIME, DAYS, WRONG = range(9)


_CYCLE_HEADERS = (
    tr_key("stats.column.cycle"),
    tr_key("stats.column.started"),
    tr_key("stats.column.status"),
    tr_key("stats.column.solved"),
    tr_key("stats.column.accuracy"),
    tr_key("stats.column.average"),
    tr_key("stats.column.time"),
    tr_key("stats.column.days"),
    tr_key("stats.column.wrong"),
)


def status_text(status: CycleStatus) -> str:
    """`in progress`, `complete` or `abandoned`, in the current language."""
    return tr(STATUS_KEYS[status])


def cycle_cells(row: CycleRow) -> list[str]:
    """The cycle table's texts for one cycle; changes are against the previous cycle."""
    summary = row.summary
    accuracy = format_percent(summary.accuracy.ratio)
    if row.accuracy_delta is not None:
        accuracy += f"  {format_points_delta(row.accuracy_delta)}"
    average = format_time(row.average_time_ms)
    if row.average_time_delta_ms is not None:
        average += f"  {format_time_delta(row.average_time_delta_ms)}"
    days = summary.duration_days
    status = status_text(row.status)
    return [
        str(row.number),
        format_day_month_year(summary.start_day),
        status[:1].upper() + status[1:],
        f"{summary.solved:,} / {summary.puzzle_count:,}",
        accuracy,
        average,
        format_time(summary.solve_time_ms),
        "—" if days is None else str(days),
        f"{summary.wrong_attempts:,}",
    ]


def comparison_lines(detail: CycleDetail) -> list[str]:
    """The cycle-over-cycle comparison as sentences; empty for cycle 1."""
    comparison = detail.comparison
    if comparison is None:
        return []
    earlier, later = comparison.earlier.program_cycle, comparison.later.program_cycle
    if comparison.common == 0:
        return [tr("stats.comparison_none", earlier=earlier, cycle=later)]
    before, after = comparison.solve_time_ms_common
    change = f" ({format_trend((after - before) / before)})" if before else ""
    return [
        tr(
            "stats.comparison_common",
            count=comparison.common,
            faster=len(comparison.faster),
            slower=len(comparison.slower),
        ),
        tr(
            "stats.comparison_time",
            before=format_elapsed(before),
            after=format_elapsed(after),
            change=change,
        ),
        tr(
            "stats.comparison_first_try",
            newly=len(comparison.newly_first_try),
            lost=len(comparison.lost_first_try),
        ),
    ]


def band_bars(report: StatsReport, cycle: CycleRow, previous: CycleRow | None) -> list[Bar]:
    """One column per rating band: `cycle`'s first-try accuracy in percent, with `previous`'s
    as the marker. A band with nothing solved has an empty column and a dash on its cap."""
    accuracy = report.band_accuracy(cycle.cycle)
    before = report.band_accuracy(previous.cycle) if previous is not None else {}

    def line(number: int, figures: Accuracy) -> str:
        if figures.ratio is None:
            return tr("stats.band_tip_none", cycle=number)
        return tr(
            "stats.band_tip_cycle",
            cycle=number,
            percent=format_percent(figures.ratio),
            first_try=figures.first_try,
            solved=figures.solved,
        )

    bars = []
    for band in report.bands:
        name, rating_range = BAND_KEYS[band]
        lines = [tr("stats.band_tip_name", band=tr(name), range=tr(rating_range))]
        lines.append(line(cycle.number, accuracy[band]))
        ratio = accuracy[band].ratio
        marker = None
        if previous is not None:
            lines.append(line(previous.number, before[band]))
            before_ratio = before[band].ratio
            marker = None if before_ratio is None else 100 * before_ratio
        bars.append(
            Bar(
                tr(name),
                100 * (ratio or 0),
                "\n".join(lines),
                marker=marker,
                cap=format_percent(ratio),
            )
        )
    return bars


class StatsView(QWidget):
    """Statistics of one run of one set (§8); the back button emits `back_requested`."""

    back_requested = Signal()
    review_requested = Signal(int)
    """The user asked to replay the puzzle with this index (§7.1)."""

    def __init__(
        self, store: EventStore, settings: SettingsStore, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._settings = settings
        self._puzzle_set: PuzzleSet | KnownSet | None = None
        self._report: StatsReport | None = None
        self._selected: int | None = None
        self._detail: CycleDetail | None = None
        self._texts = Texts()
        self._stale = False
        """The language changed while the view was hidden."""

        self.back_button = BackButton(BACK_HOME)
        self.back_button.clicked.connect(lambda: self.back_requested.emit())
        self.title_label = _label("", "title")
        self.subtitle_label = _label("", "muted")
        self.missing_label = _label("", "muted")
        self._texts.bind(self.missing_label.setText, "stats.set_missing")
        self.missing_label.hide()
        self._run: int | None = None
        """The run shown; `None` for the latest."""

        self.empty_label = _label("", "empty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_cycles_tab(), "")
        self.tabs.addTab(self._build_puzzles_tab(), "")
        self._texts.bind(lambda text: self.tabs.setTabText(0, text), "stats.tab_cycles")
        self._texts.bind(lambda text: self.tabs.setTabText(1, text), "stats.tab_puzzles")
        self._body = QStackedWidget()
        self._body.addWidget(self.empty_label)
        self._body.addWidget(self.tabs)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 16)
        layout.setSpacing(4)
        layout.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.title_label)
        layout.addWidget(self.subtitle_label)
        layout.addWidget(self.missing_label)
        layout.addSpacing(8)
        layout.addWidget(self._body, 1)
        self.setStyleSheet(_STYLE)
        on_language_changed(self, self.retranslate)

    def _build_cycles_tab(self) -> QWidget:
        self.completion_tile = StatTile(tr_key("stats.tile_completion"))
        self.accuracy_tile = StatTile(tr_key("stats.tile_accuracy"))
        self.average_tile = StatTile(tr_key("stats.tile_average"))
        self.time_tile = StatTile(tr_key("stats.tile_time"))
        self.streak_tile = StatTile(tr_key("stats.tile_streak"))
        self._texts.bind(self.streak_tile.setToolTip, "streak.training_tip")
        tiles = QHBoxLayout()
        tiles.setSpacing(12)
        for tile in (
            self.completion_tile,
            self.accuracy_tile,
            self.average_tile,
            self.time_tile,
            self.streak_tile,
        ):
            tiles.addWidget(tile, 1)

        self.cycle_table = QTableWidget(0, len(_CYCLE_HEADERS))
        self._set_cycle_headers()
        self.cycle_table.verticalHeader().setVisible(False)
        self.cycle_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cycle_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.cycle_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.cycle_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.cycle_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cycle_table.itemSelectionChanged.connect(self._on_cycle_row_selected)

        self.average_chart = BarChart()
        self.accuracy_chart = BarChart()
        self.daily_chart = BarChart()
        self._texts.bind(self.daily_chart.set_empty_text, "stats.daily_empty")
        self.average_chart.bar_clicked.connect(self._on_cycle_bar_clicked)
        self.accuracy_chart.bar_clicked.connect(self._on_cycle_bar_clicked)
        charts = QGridLayout()
        charts.setHorizontalSpacing(24)
        charts.setVerticalSpacing(4)
        average_caption = _label(name="caption")
        self._texts.bind(average_caption.setText, "stats.chart_average")
        accuracy_caption = _label(name="caption")
        self._texts.bind(accuracy_caption.setText, "stats.chart_accuracy")
        charts.addWidget(average_caption, 0, 0)
        charts.addWidget(accuracy_caption, 0, 1)
        charts.addWidget(self.average_chart, 1, 0)
        charts.addWidget(self.accuracy_chart, 1, 1)

        self.daily_caption = _label("", "caption")
        self.band_caption = _label("", "caption")
        self.band_chart = BarChart()
        self.comparison_caption = _label("", "caption")
        self.comparison_label = _label()
        self.comparison_label.setTextFormat(Qt.TextFormat.PlainText)

        column = QWidget()
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 12, 12, 12)
        layout.setSpacing(8)
        layout.addLayout(tiles)
        layout.addSpacing(8)
        all_cycles_caption = _label(name="caption")
        self._texts.bind(all_cycles_caption.setText, "stats.all_cycles")
        layout.addWidget(all_cycles_caption)
        layout.addWidget(self.cycle_table)
        layout.addSpacing(8)
        layout.addLayout(charts)
        layout.addSpacing(8)
        layout.addWidget(self.daily_caption)
        layout.addWidget(self.daily_chart)
        self.band_spacer = QWidget()
        self.band_spacer.setFixedHeight(8)
        layout.addWidget(self.band_spacer)
        layout.addWidget(self.band_caption)
        layout.addWidget(self.band_chart)
        layout.addSpacing(8)
        layout.addWidget(self.comparison_caption)
        layout.addWidget(self.comparison_label)
        layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(column)
        return scroll

    def _build_puzzles_tab(self) -> QWidget:
        self.filter_combo = ComboBox()
        for kind, key in FILTER_KEYS.items():
            self.filter_combo.addItem(tr(key), kind)
        self.tier_combo = ComboBox()
        self.weakest_button = QPushButton()
        self._texts.bind(self.weakest_button.setText, "stats.weakest")
        self._texts.bind(self.weakest_button.setToolTip, "stats.weakest_tip")
        self.weakest_button.clicked.connect(self.sort_weakest_first)
        self.count_label = _label(name="muted")
        self.filter_combo.currentIndexChanged.connect(self._apply_filter)
        self.tier_combo.currentIndexChanged.connect(self._apply_filter)
        filters = QHBoxLayout()
        filters.setSpacing(8)
        show_label = QLabel()
        self._texts.bind(show_label.setText, "stats.show")
        filters.addWidget(show_label)
        filters.addWidget(self.filter_combo)
        filters.addWidget(self.tier_combo)
        filters.addWidget(self.weakest_button)
        filters.addStretch(1)
        filters.addWidget(self.count_label)

        self.puzzle_model = PuzzleTableModel(self)
        self.puzzle_proxy = PuzzleFilterProxy(self)
        self.puzzle_proxy.setSourceModel(self.puzzle_model)
        self.puzzle_table = QTableView()
        self.puzzle_table.setModel(self.puzzle_proxy)
        self.puzzle_table.setSortingEnabled(True)
        self.puzzle_table.verticalHeader().setVisible(False)
        self.puzzle_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.puzzle_table.setAlternatingRowColors(True)
        self.puzzle_table.setItemDelegateForColumn(
            PuzzleColumn.TREND, SparklineDelegate(self.puzzle_table)
        )
        self.puzzle_table.setItemDelegateForColumn(
            PuzzleColumn.PLAY, PlayButtonDelegate(self.puzzle_table)
        )
        self.puzzle_table.setMouseTracking(True)
        self.puzzle_table.clicked.connect(self._on_puzzle_clicked)
        self.puzzle_table.entered.connect(self._on_puzzle_hovered)
        header = self.puzzle_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(PuzzleColumn.SECTION, QHeaderView.ResizeMode.Stretch)
        header.setSortIndicatorShown(True)

        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(filters)
        layout.addWidget(self.puzzle_table, 1)
        self.sort_weakest_first()
        return tab

    # -- public -----------------------------------------------------------------------------

    @property
    def puzzle_set(self) -> PuzzleSet | None:
        """The set shown, if it is loaded (its puzzles can be replayed)."""
        return self._puzzle_set if isinstance(self._puzzle_set, PuzzleSet) else None

    @property
    def run(self) -> int | None:
        """The number of the run shown; `None` for the latest."""
        return self._run

    def set_back(self, label: BackLabel) -> None:
        """Name the page the back button returns to."""
        self.back_button.set_label(label)

    @property
    def report(self) -> StatsReport | None:
        return self._report

    @property
    def selected_cycle(self) -> int | None:
        return self._selected

    @property
    def detail(self) -> CycleDetail | None:
        return self._detail

    def retranslate(self) -> None:
        """Show every text in the current language (§8.1)."""
        self._texts.apply()
        self._set_cycle_headers()
        for index, key in enumerate(FILTER_KEYS.values()):
            self.filter_combo.setItemText(index, tr(key))
        if self.tier_combo.count():
            self.tier_combo.setItemText(0, tr("stats.all_tiers"))
        self.puzzle_model.retranslate()
        self._stale = not self.isVisible()
        if not self._stale and self._puzzle_set is not None:
            self.refresh()  # figures are re-read when the view is next shown otherwise

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._stale:
            self.retranslate()

    def show_set(self, puzzle_set: PuzzleSet | KnownSet, *, run: int | None = None) -> None:
        """Show run `run` of the set (default: the latest), its latest cycle selected and the
        Cycles tab open. A set that is not loaded is passed as its `KnownSet`."""
        self._puzzle_set = puzzle_set
        self._selected = None
        loaded = isinstance(puzzle_set, PuzzleSet)
        self.puzzle_table.setColumnHidden(PuzzleColumn.PLAY, not loaded)
        self.missing_label.setVisible(not loaded)
        tiers = puzzle_set.tiers if isinstance(puzzle_set, PuzzleSet) else ()
        self.tabs.setCurrentIndex(0)
        self.filter_combo.setCurrentIndex(0)
        self.tier_combo.blockSignals(True)
        self.tier_combo.clear()
        self.tier_combo.addItem(tr("stats.all_tiers"), None)
        for tier in tiers:
            self.tier_combo.addItem(tier, tier)
        self.tier_combo.setVisible(len(tiers) > 1)
        self.tier_combo.blockSignals(False)
        self.sort_weakest_first()
        self._run = run
        self.refresh()

    def refresh(self) -> None:
        """Re-read the event log; keeps the selected run and cycle if they still exist."""
        if self._puzzle_set is None:
            return
        rollover = self._settings.current.rollover_hour
        report = build_report(self._store, self._puzzle_set, rollover_hour=rollover, run=self._run)
        self._report = report
        self.title_label.setText(self._puzzle_set.name)
        self.subtitle_label.setText(
            tr(
                "stats.subtitle",
                puzzles=tr("stats.puzzles", count=report.puzzle_count),
                cycles=tr("stats.cycles", count=len(report.cycles)),
            )
        )
        if not report.cycles:
            self._selected = self._detail = None
            self.puzzle_model.set_rows([])
            self.empty_label.setText(tr("stats.empty"))
            self._body.setCurrentWidget(self.empty_label)
            return
        self._body.setCurrentWidget(self.tabs)
        self._fill_streak_tile(report.streak)
        self._fill_cycle_table(report.cycles)
        self._fill_cycle_charts(report.cycles)
        self.puzzle_model.set_rows(report.puzzles, {row.cycle: row.number for row in report.cycles})
        self._update_count()
        selected = self._selected
        if selected is None or report.cycle(selected) is None:
            selected = report.cycles[-1].cycle
        self._selected = None
        self.select_cycle(selected)

    def select_cycle(self, cycle: int) -> None:
        """Show `cycle` in the tiles, the daily chart and the comparison."""
        report = self._report
        assert self._puzzle_set is not None and report is not None
        row = report.cycle(cycle)
        if row is None or cycle == self._selected:
            return
        self._selected = cycle
        position = report.cycles.index(row)
        self.cycle_table.blockSignals(True)
        self.cycle_table.selectRow(position)
        self.cycle_table.blockSignals(False)
        self.average_chart.set_highlight(position)
        self.accuracy_chart.set_highlight(position)
        self._fill_tiles(row)

        rollover = self._settings.current.rollover_hour
        previous = report.cycles[position - 1].cycle if position > 0 else None
        detail = cycle_detail(
            self._store, report.set_id, cycle, rollover_hour=rollover, previous=previous
        )
        self._detail = detail
        self.daily_caption.setText(tr("stats.daily_caption", cycle=row.number))
        self.daily_chart.set_bars(
            [
                Bar(
                    format_day_month(day.day),
                    day.solved,
                    tr(
                        "stats.day_tip",
                        date=format_weekday_day_month(day.day),
                        solved=day.solved,
                        first_try=day.first_try,
                        wrong=day.wrong_attempts,
                        time=format_elapsed(day.solve_time_ms),
                    ),
                )
                for day in detail.days
            ],
            format_value=lambda value: f"{value:,.0f}",
        )
        self._fill_band_chart(row, report.cycles[position - 1] if position > 0 else None)
        lines = comparison_lines(detail)
        self.comparison_caption.setVisible(bool(lines))
        self.comparison_label.setVisible(bool(lines))
        if detail.comparison is not None:
            self.comparison_caption.setText(
                tr(
                    "stats.comparison_caption",
                    cycle=row.number,
                    earlier=detail.comparison.earlier.program_cycle,
                )
            )
        self.comparison_label.setText("\n".join(lines))

    def sort_weakest_first(self) -> None:
        self.puzzle_table.sortByColumn(PuzzleColumn.MISSED, Qt.SortOrder.DescendingOrder)

    def review_puzzle_at(self, row: int) -> None:
        """Ask to replay the puzzle in table row `row` (display order)."""
        source = self.puzzle_proxy.mapToSource(self.puzzle_proxy.index(row, 0))
        self.review_requested.emit(self.puzzle_model.row(source.row()).puzzle_index)

    def set_puzzle_filter(self, kind: PuzzleFilter, tier: str | None = None) -> None:
        self.filter_combo.setCurrentIndex(self.filter_combo.findData(kind))
        self.tier_combo.setCurrentIndex(max(0, self.tier_combo.findData(tier)))
        self._apply_filter()

    # -- internals --------------------------------------------------------------------------

    def _fill_tiles(self, row: CycleRow) -> None:
        summary = row.summary
        previous = row.number - 1
        self.completion_tile.set(
            format_percent(row.completion),
            f"{summary.solved:,} / {summary.puzzle_count:,} · {status_text(row.status)}",
        )
        accuracy = summary.accuracy
        note = tr("stats.first_try_of", first_try=accuracy.first_try, solved=accuracy.solved)
        if row.accuracy_delta is not None:
            delta = format_points_delta(row.accuracy_delta)
            note = tr("stats.delta_vs", delta=delta, cycle=previous)
        self.accuracy_tile.set(format_percent(accuracy.ratio), note)
        self.average_tile.set(
            format_time(row.average_time_ms),
            tr("stats.delta_vs", delta=format_time_delta(row.average_time_delta_ms), cycle=previous)
            if row.average_time_delta_ms is not None
            else tr("stats.per_solved"),
        )
        days = summary.duration_days
        self.time_tile.set(
            format_time(summary.solve_time_ms),
            "" if days is None else tr("stats.over_days", count=days),
        )

    def _fill_streak_tile(self, streak: Streak) -> None:
        """The set's training streak over every run, whichever cycle is selected (§5.5)."""
        note = (
            tr("stats.streak_new_best")
            if streak.new_best
            else tr("stats.streak_note", best=streak.best)
        )
        self.streak_tile.set(f"{streak.current:,}", note)

    def _fill_band_chart(self, row: CycleRow, previous: CycleRow | None) -> None:
        """Accuracy by rating band in `row`'s cycle against `previous`'s; hidden for a set
        without ratings."""
        report = self._report
        assert report is not None
        shown = bool(report.bands)
        for widget in (self.band_spacer, self.band_caption, self.band_chart):
            widget.setVisible(shown)
        if not shown:
            return
        if previous is None:
            caption = tr("stats.band_caption", cycle=row.number)
        else:
            caption = tr("stats.band_caption_vs", cycle=row.number, earlier=previous.number)
        self.band_caption.setText(caption)
        self.band_chart.set_bars(
            band_bars(report, row, previous),
            format_value=lambda value: f"{value:.0f}%",
            label_all=True,
        )

    def _set_cycle_headers(self) -> None:
        self.cycle_table.setHorizontalHeaderLabels([tr(key) for key in _CYCLE_HEADERS])

    def _fill_cycle_table(self, rows: Sequence[CycleRow]) -> None:
        table = self.cycle_table
        table.blockSignals(True)
        table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for column, text in enumerate(cycle_cells(row)):
                item = QTableWidgetItem(text)
                numeric = column not in (CycleColumn.STARTED, CycleColumn.STATUS)
                item.setTextAlignment(_NUMERIC if numeric else _TEXT)
                table.setItem(r, column, item)
        table.blockSignals(False)
        table.resizeRowsToContents()
        height = table.horizontalHeader().height() + 2 * table.frameWidth()
        height += sum(table.rowHeight(r) for r in range(len(rows)))
        table.setFixedHeight(height)
        table.resizeColumnsToContents()
        width = 2 * table.frameWidth() + sum(
            table.columnWidth(c) for c in range(len(_CYCLE_HEADERS))
        )
        table.setMaximumWidth(width)

    def _fill_cycle_charts(self, rows: Sequence[CycleRow]) -> None:
        def bars(value: Callable[[CycleRow], float], text: Callable[[CycleRow], str]) -> list[Bar]:
            return [
                Bar(
                    tr("stats.bar_cycle", cycle=row.number),
                    value(row),
                    tr("stats.bar_cycle_tip", cycle=row.number, text=text(row)),
                )
                for row in rows
            ]

        self.average_chart.set_bars(
            bars(
                lambda row: (row.average_time_ms or 0) / 1000,
                lambda row: tr("stats.per_puzzle", time=format_time(row.average_time_ms)),
            ),
            format_value=lambda seconds: format_elapsed(round(seconds * 1000)),
            tick_steps=SECOND_STEPS,
        )
        self.accuracy_chart.set_bars(
            bars(
                lambda row: 100 * (row.summary.accuracy.ratio or 0),
                lambda row: tr(
                    "stats.first_try_percent", percent=format_percent(row.summary.accuracy.ratio)
                ),
            ),
            format_value=lambda value: f"{value:.0f}%",
        )

    def _on_cycle_row_selected(self) -> None:
        rows = self.cycle_table.selectionModel().selectedRows()
        if rows and self._report is not None:
            self.select_cycle(self._report.cycles[rows[0].row()].cycle)

    def _on_cycle_bar_clicked(self, position: int) -> None:
        if self._report is not None:
            self.select_cycle(self._report.cycles[position].cycle)

    def _on_puzzle_clicked(self, index: QModelIndex) -> None:
        if index.column() == PuzzleColumn.PLAY and self.puzzle_set is not None:
            self.review_puzzle_at(index.row())

    def _on_puzzle_hovered(self, index: QModelIndex) -> None:
        viewport = self.puzzle_table.viewport()
        if index.column() == PuzzleColumn.PLAY:
            viewport.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            viewport.unsetCursor()

    def _apply_filter(self) -> None:
        kind = self.filter_combo.currentData()
        tier = self.tier_combo.currentData()
        self.puzzle_proxy.set_filter(
            PuzzleFilter(kind) if kind is not None else PuzzleFilter.ALL,
            tier if isinstance(tier, str) else None,
        )
        self._update_count()

    def _update_count(self) -> None:
        shown, total = self.puzzle_proxy.rowCount(), self.puzzle_model.rowCount()
        self.count_label.setText(
            tr("stats.count", count=shown)
            if shown == total
            else tr("stats.count_filtered", count=shown, total=total)
        )

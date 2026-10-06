"""The statistics view: cycles compared, and puzzles ranked by weakness. See SPEC.md §8.

A thin view over the Qt-free `stats` report. The *Cycles* tab summarises the selected cycle
(tiles), lists every cycle, charts average time, accuracy and daily activity, and compares the
selected cycle with the one before. The *Puzzles* tab is a sortable, filterable table, weakest
puzzles first; each row's play button emits `review_requested` to replay the puzzle without
recording anything (§7.1). Leaving the view for a review keeps its tab, scroll position, sort
and filter. Every text is rebuilt after a language switch (§8.1).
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
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QShowEvent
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

from chess_puzzle_trainer.clock import Instant
from chess_puzzle_trainer.endgames import BANDS, EndgameAggregate, Role, load_index
from chess_puzzle_trainer.i18n import (
    format_day_month,
    format_day_month_year,
    format_weekday_day_month,
    tr,
    tr_key,
)
from chess_puzzle_trainer.setfile import PuzzleSet
from chess_puzzle_trainer.settings import SettingsStore
from chess_puzzle_trainer.stats import (
    BandGroup,
    CycleDetail,
    CycleRow,
    CycleStatus,
    EndgameColumn,
    EndgameRow,
    PuzzleFilter,
    PuzzleRow,
    StatsReport,
    build_report,
    build_rows,
    cycle_detail,
    group_by_band,
)
from chess_puzzle_trainer.storage import EventStore
from chess_puzzle_trainer.ui.appearance import ACCENT
from chess_puzzle_trainer.ui.charts import (
    SECOND_STEPS,
    SPARKLINE_ROLE,
    Bar,
    BarChart,
    SparklineDelegate,
)
from chess_puzzle_trainer.ui.flow_layout import FlowLayout
from chess_puzzle_trainer.ui.formatting import format_elapsed, format_score
from chess_puzzle_trainer.ui.i18n import Texts, on_language_changed
from chess_puzzle_trainer.ui.widgets import ComboBox

_STYLE = """
#title { font-size: 22px; font-weight: 600; }
#tile { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
#tileValue { font-size: 22px; font-weight: 600; }
#empty { font-size: 15px; color: palette(placeholder-text); }
#endgameRow { border: 1px solid palette(mid); border-radius: 6px; background: palette(base); }
#endgameName { font-weight: 600; }
#bandHeading { font-size: 15px; font-weight: 600; padding-top: 6px; }
#cellValue { font-size: 15px; }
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


# --- endgame table ----------------------------------------------------------------------------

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
    tr_key("stats.endgames.column.name"),
    tr_key("stats.endgames.column.role"),
    tr_key("stats.endgames.column.attempts"),
    tr_key("stats.endgames.column.completed"),
    tr_key("stats.endgames.column.failed"),
    tr_key("stats.endgames.column.accuracy"),
    tr_key("stats.endgames.column.learned"),
    tr_key("stats.endgames.column.average_time"),
    tr_key("stats.endgames.column.best_time"),
    tr_key("stats.endgames.column.hints"),
    tr_key("stats.endgames.column.featured"),
    tr_key("stats.endgames.column.last"),
)
ENDGAME_HEADER_TIPS = (
    tr_key("stats.endgames.column_tip.name"),
    tr_key("stats.endgames.column_tip.role"),
    tr_key("stats.endgames.column_tip.attempts"),
    tr_key("stats.endgames.column_tip.completed"),
    tr_key("stats.endgames.column_tip.failed"),
    tr_key("stats.endgames.column_tip.accuracy"),
    tr_key("stats.endgames.column_tip.learned"),
    tr_key("stats.endgames.column_tip.average_time"),
    tr_key("stats.endgames.column_tip.best_time"),
    tr_key("stats.endgames.column_tip.hints"),
    tr_key("stats.endgames.column_tip.featured"),
    tr_key("stats.endgames.column_tip.last"),
)
ENDGAME_BAND_KEYS = dict(
    zip(
        BANDS,
        (
            tr_key("stats.endgames.band.unrated"),
            tr_key("stats.endgames.band.E"),
            tr_key("stats.endgames.band.D"),
            tr_key("stats.endgames.band.C"),
            tr_key("stats.endgames.band.B"),
            tr_key("stats.endgames.band.A"),
            tr_key("stats.endgames.band.expert"),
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
    Role.ATTACK: tr_key("stats.endgames.role_attack"),
    Role.DEFEND: tr_key("stats.endgames.role_defend"),
}


def endgame_role_text(role: Role) -> str:
    return tr(ENDGAME_ROLE_KEYS[role])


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


class EndgameCard(QFrame):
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

    def set_rows(self, rows: Sequence[PuzzleRow], numbers: Mapping[int, int] | None = None) -> None:
        """Show `rows`; `numbers` maps cycles to the numbers shown (their place in the run)."""
        self.beginResetModel()
        self._rows = list(rows)
        self._numbers = numbers or {}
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
        return _sort_key(self._rows[row], column)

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
        painter.setBrush(QColor(ACCENT))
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


class StatsView(QWidget):
    """Statistics of one set (§8); the back button emits `home_requested`."""

    home_requested = Signal()
    review_requested = Signal(int)
    """The user asked to replay the puzzle with this index (§7.1)."""

    def __init__(
        self, store: EventStore, settings: SettingsStore, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._settings = settings
        self._puzzle_set: PuzzleSet | None = None
        self._report: StatsReport | None = None
        self._selected: int | None = None
        self._detail: CycleDetail | None = None
        self._endgame_sort = (EndgameColumn.LEARNED, False)
        """The endgame table's sort column and whether it is descending."""
        self._endgame_groups: list[BandGroup] = []
        self._endgame_cards: list[tuple[str, list[EndgameCard]]] = []
        self._endgame_rows: list[EndgameRow] = []
        self._texts = Texts()
        self._stale = False
        """The language changed while the view was hidden."""

        self.back_button = QPushButton()
        self._texts.bind(self.back_button.setText, "common.back_home")
        self.back_button.setObjectName("backButton")
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.setShortcut(QKeySequence(QKeySequence.StandardKey.Back))
        self._texts.bind(self.back_button.setToolTip, "common.back_home_tip")
        self.back_button.clicked.connect(lambda: self.home_requested.emit())
        self.title_label = _label("", "title")
        self.subtitle_label = _label("", "muted")
        self._run: int | None = None
        """The run shown; `None` for the latest."""
        self.run_combo = ComboBox()
        self._texts.bind(self.run_combo.setToolTip, "stats.run_tip")
        self.run_combo.activated.connect(self._on_run_chosen)

        self.empty_label = _label("", "empty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_cycles_tab(), "")
        self.tabs.addTab(self._build_puzzles_tab(), "")
        self.tabs.addTab(self._build_endgames_tab(), "")
        self._texts.bind(lambda text: self.tabs.setTabText(0, text), "stats.tab_cycles")
        self._texts.bind(lambda text: self.tabs.setTabText(1, text), "stats.tab_puzzles")
        self._texts.bind(lambda text: self.tabs.setTabText(2, text), "stats.tab_endgames")
        self._body = QStackedWidget()
        self._body.addWidget(self.empty_label)
        self._body.addWidget(self.tabs)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 16)
        layout.setSpacing(4)
        layout.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.title_label)
        layout.addWidget(self.subtitle_label)
        layout.addWidget(self.run_combo, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addSpacing(8)
        layout.addWidget(self._body, 1)
        self.setStyleSheet(_STYLE)
        on_language_changed(self, self.retranslate)

    def _build_cycles_tab(self) -> QWidget:
        self.completion_tile = StatTile(tr_key("stats.tile_completion"))
        self.accuracy_tile = StatTile(tr_key("stats.tile_accuracy"))
        self.average_tile = StatTile(tr_key("stats.tile_average"))
        self.time_tile = StatTile(tr_key("stats.tile_time"))
        tiles = QHBoxLayout()
        tiles.setSpacing(12)
        for tile in (self.completion_tile, self.accuracy_tile, self.average_tile, self.time_tile):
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

    def _build_endgames_tab(self) -> QWidget:
        self.endgames_caption = _label(name="muted")
        self._texts.bind(self.endgames_caption.setText, "stats.endgames.caption")
        self.endgames_empty = _label("", "empty")
        self.endgames_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._texts.bind(self.endgames_empty.setText, "stats.endgames.empty")

        self.endgame_sort_combo = ComboBox()
        for column in ENDGAME_COLUMNS:
            self.endgame_sort_combo.addItem("", column)
        self.endgame_sort_combo.activated.connect(self._on_endgame_sort_chosen)
        self.endgame_order_button = QPushButton()
        self.endgame_order_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.endgame_order_button.clicked.connect(self._reverse_endgame_sort)
        self._texts.bind(self.endgame_order_button.setToolTip, "stats.endgames.order_tip")
        sort_label = QLabel()
        self._texts.bind(sort_label.setText, "stats.endgames.sort_by")
        self.endgame_sort_bar = QWidget()
        bar = QHBoxLayout(self.endgame_sort_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        bar.addWidget(sort_label)
        bar.addWidget(self.endgame_sort_combo)
        bar.addWidget(self.endgame_order_button)
        bar.addStretch(1)

        # The rows are cards whose figures wrap onto further lines: no sideways scrolling.
        self.endgame_list = QWidget()
        self.endgame_list_layout = QVBoxLayout(self.endgame_list)
        self.endgame_list_layout.setContentsMargins(0, 0, 12, 12)
        self.endgame_list_layout.setSpacing(8)
        self.endgame_scroll = QScrollArea()
        self.endgame_scroll.setWidgetResizable(True)
        self.endgame_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.endgame_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.endgame_scroll.setWidget(self.endgame_list)
        self._sync_endgame_sort_controls()

        tab = self.endgames_tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.endgames_caption)
        layout.addWidget(self.endgame_sort_bar)
        layout.addWidget(self.endgames_empty, 1)
        layout.addWidget(self.endgame_scroll, 1)
        return tab

    # -- public -----------------------------------------------------------------------------

    @property
    def puzzle_set(self) -> PuzzleSet | None:
        """The set shown, if any."""
        return self._puzzle_set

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
        self._sync_endgame_sort_controls()
        self._fill_endgames()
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

    def show_set(self, puzzle_set: PuzzleSet) -> None:
        """Show `puzzle_set`'s statistics, its latest cycle selected and the Cycles tab open."""
        self._puzzle_set = puzzle_set
        self._selected = None
        self.tabs.setCurrentIndex(0)
        self.filter_combo.setCurrentIndex(0)
        self.tier_combo.blockSignals(True)
        self.tier_combo.clear()
        self.tier_combo.addItem(tr("stats.all_tiers"), None)
        for tier in puzzle_set.tiers:
            self.tier_combo.addItem(tier, tier)
        self.tier_combo.setVisible(len(puzzle_set.tiers) > 1)
        self.tier_combo.blockSignals(False)
        self.sort_weakest_first()
        self._run = None
        self.refresh()

    def show_run(self, run: int) -> None:
        """Show one run of the set (an earlier, archived run or the latest)."""
        if run != self._run:
            self._run = run
            self._selected = None
            self.refresh()

    def refresh(self) -> None:
        """Re-read the event log; keeps the selected run and cycle if they still exist."""
        if self._puzzle_set is None:
            return
        rollover = self._settings.current.rollover_hour
        report = build_report(self._store, self._puzzle_set, rollover_hour=rollover, run=self._run)
        self._report = report
        has_endgames = self.refresh_endgames()
        self._fill_runs(report)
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
            if has_endgames:  # nothing to show of the set, but the endgame figures are not its
                self.tabs.setTabVisible(0, False)
                self.tabs.setTabVisible(1, False)
                self.tabs.setCurrentWidget(self.endgames_tab)
                self._body.setCurrentWidget(self.tabs)
            else:
                self.empty_label.setText(tr("stats.empty"))
                self._body.setCurrentWidget(self.empty_label)
            return
        self.tabs.setTabVisible(0, True)
        self.tabs.setTabVisible(1, True)
        self._body.setCurrentWidget(self.tabs)
        self._fill_cycle_table(report.cycles)
        self._fill_cycle_charts(report.cycles)
        self.puzzle_model.set_rows(report.puzzles, {row.cycle: row.number for row in report.cycles})
        self._update_count()
        selected = self._selected
        if selected is None or report.cycle(selected) is None:
            selected = report.cycles[-1].cycle
        self._selected = None
        self.select_cycle(selected)

    # -- endgames (§12.12) --------------------------------------------------------------------

    @property
    def endgame_groups(self) -> list[BandGroup]:
        """The endgame rows as shown: bands in order, each sorted by the chosen column."""
        return self._endgame_groups

    @property
    def endgame_sort(self) -> tuple[EndgameColumn, bool]:
        """The sort column and whether it is descending."""
        return self._endgame_sort

    def refresh_endgames(self) -> bool:
        """Re-read the endgame aggregates into the Endgames tab; whether there are any."""
        aggregates = self._store.endgame_stats()
        self._endgame_rows = build_rows(aggregates, load_index())
        self._fill_endgames()
        return bool(aggregates)

    @property
    def endgame_cards(self) -> list[tuple[str, list[EndgameCard]]]:
        """The band headings as shown, each with its row cards in order."""
        return self._endgame_cards

    def sort_endgames(self, column: EndgameColumn, descending: bool | None = None) -> None:
        """Sort each band by `column` (its natural direction unless `descending` is given)."""
        if descending is None:
            descending = column in DESCENDING_FIRST
        self._endgame_sort = (column, descending)
        self._sync_endgame_sort_controls()
        self._fill_endgames()

    def _on_endgame_sort_chosen(self, index: int) -> None:
        self.sort_endgames(self.endgame_sort_combo.itemData(index))

    def _reverse_endgame_sort(self) -> None:
        column, descending = self._endgame_sort
        self.sort_endgames(column, not descending)

    def _sync_endgame_sort_controls(self) -> None:
        column, descending = self._endgame_sort
        for index, key in enumerate(ENDGAME_HEADERS):
            self.endgame_sort_combo.setItemText(index, tr(key))
        self.endgame_sort_combo.blockSignals(True)
        self.endgame_sort_combo.setCurrentIndex(ENDGAME_COLUMNS.index(column))
        self.endgame_sort_combo.blockSignals(False)
        self.endgame_order_button.setText("\u25bc" if descending else "\u25b2")

    def _endgame_name(self, row_name_key: str | None, type_id: str) -> str:
        return tr(row_name_key) if row_name_key is not None else type_id

    def _endgame_figures(self, aggregate: EndgameAggregate) -> list[str]:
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

    def _clear_endgame_list(self) -> None:
        layout = self.endgame_list_layout
        while (item := layout.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _fill_endgames(self) -> None:
        column, descending = self._endgame_sort
        rows = self._endgame_rows
        self._endgame_groups = group_by_band(
            rows,
            column,
            descending=descending,
            name=lambda row: self._endgame_name(row.name_key, row.type_id),
        )
        self._clear_endgame_list()
        self._endgame_cards = []
        self.endgames_empty.setVisible(not rows)
        self.endgame_scroll.setVisible(bool(rows))
        self.endgame_sort_bar.setVisible(bool(rows))
        self.endgames_caption.setVisible(bool(rows))
        for group in self._endgame_groups:
            heading = (
                tr(ENDGAME_BAND_KEYS[group.band]) if group.band else tr("stats.endgames.other")
            )
            heading_label = _label(heading, "bandHeading")
            self.endgame_list_layout.addWidget(heading_label)
            cards = []
            for row in group.rows:
                card = EndgameCard(
                    self._endgame_name(row.name_key, row.type_id),
                    endgame_role_text(row.role),
                    self._endgame_figures(row.aggregate),
                )
                self.endgame_list_layout.addWidget(card)
                cards.append(card)
            self._endgame_cards.append((heading, cards))
        self.endgame_list_layout.addStretch(1)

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

    def _fill_runs(self, report: StatsReport) -> None:
        """List the runs (shown only when there are several), the selected one current."""
        self.run_combo.blockSignals(True)
        self.run_combo.clear()
        for run in report.runs:
            start = format_day_month_year(run.start_day)
            key = tr_key("stats.run_archived") if run.archived else tr_key("stats.run_current")
            self.run_combo.addItem(tr(key, number=run.number, date=start), run.number)
        self.run_combo.setCurrentIndex(max(0, self.run_combo.findData(report.run)))
        self.run_combo.setVisible(len(report.runs) > 1)
        self.run_combo.blockSignals(False)

    def _on_run_chosen(self, index: int) -> None:
        run = self.run_combo.itemData(index)
        if isinstance(run, int):
            self.show_run(run)

    def _on_cycle_row_selected(self) -> None:
        rows = self.cycle_table.selectionModel().selectedRows()
        if rows and self._report is not None:
            self.select_cycle(self._report.cycles[rows[0].row()].cycle)

    def _on_cycle_bar_clicked(self, position: int) -> None:
        if self._report is not None:
            self.select_cycle(self._report.cycles[position].cycle)

    def _on_puzzle_clicked(self, index: QModelIndex) -> None:
        if index.column() == PuzzleColumn.PLAY:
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

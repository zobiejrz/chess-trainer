"""The "Plan your cycles" dialog: strategy, one row per cycle, start day. See SPEC.md §6.3, §8.

Picking a strategy fills the table from it (`scheduling.plan_rows`): each cycle's length in days
and the puzzles a day that follow. Editing a length turns the plan into a custom one. Starting a
set (or restarting it) opens the dialog for a new run; "Edit plan" opens it for the active run,
where the cycles already done and the start day are fixed. The dialog only edits values; the
home screen records the plan.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QBrush, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDateEdit,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from chess_puzzle_trainer.i18n import format_day_month_year, tr, tr_key
from chess_puzzle_trainer.scheduling import (
    MAX_CYCLES,
    MAX_START_AHEAD_DAYS,
    CustomStrategy,
    FixedDaysStrategy,
    FixedPerDayStrategy,
    HalvingStrategy,
    Plan,
    PlannedCycle,
    ScheduleStrategy,
    custom_plan,
    end_day,
    plan_rows,
    preset,
    total_days,
)
from chess_puzzle_trainer.scheduling.plan import per_day
from chess_puzzle_trainer.scheduling.strategies import MAX_DAYS, MAX_PER_DAY
from chess_puzzle_trainer.ui.widgets import ComboBox

STRATEGY_KEYS = {
    HalvingStrategy.kind: tr_key("plan.strategy_halving"),
    FixedDaysStrategy.kind: tr_key("plan.strategy_fixed_days"),
    FixedPerDayStrategy.kind: tr_key("plan.strategy_fixed_per_day"),
    CustomStrategy.kind: tr_key("plan.strategy_custom"),
}
"""The strategies offered, in this order; the book's halving is the default."""
_NUMERIC = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


class PlanColumn:
    CYCLE, DAYS, PER_DAY = range(3)


@dataclass(frozen=True, slots=True)
class PlanRequest:
    """What the dialog is opened with."""

    set_name: str
    puzzle_count: int
    today: date
    strategy: ScheduleStrategy = field(default_factory=HalvingStrategy)
    start_day: date | None = None
    """Default: `today`."""
    first_editable: int = 1
    """Rows before this program cycle are done and read-only (editing an active run)."""
    editing: bool = False
    """Editing the active run: the start day is fixed."""


PlanChooser = Callable[[PlanRequest], Plan | None]
"""Shows the dialog for a request; the confirmed plan, or `None` if cancelled."""


class PlanDialog(QDialog):
    def __init__(self, request: PlanRequest, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.request = request
        self._strategy = request.strategy
        self._filling = False
        self.setWindowTitle(tr("plan.edit_title") if request.editing else tr("plan.title"))
        self.setModal(True)

        intro = QLabel(tr("plan.intro", set=request.set_name, count=request.puzzle_count))
        intro.setObjectName("muted")
        intro.setWordWrap(True)

        self.strategy_combo = ComboBox()
        for kind, key in STRATEGY_KEYS.items():
            self.strategy_combo.addItem(tr(key), kind)
        self.strategy_combo.activated.connect(self._on_strategy_chosen)
        self.days_spin = self._spin(1, MAX_DAYS, tr("plan.days_suffix"))
        self.days_spin.valueChanged.connect(self._on_parameters_changed)
        self.per_day_spin = self._spin(1, MAX_PER_DAY, tr("plan.per_day_suffix"))
        self.per_day_spin.valueChanged.connect(self._on_parameters_changed)
        self.cycles_spin = self._spin(1, MAX_CYCLES, tr("plan.cycles_suffix"))
        self.cycles_spin.valueChanged.connect(self._on_parameters_changed)
        self.add_button = QPushButton(tr("plan.add_cycle"))
        self.add_button.clicked.connect(self._add_cycle)
        self.remove_button = QPushButton(tr("plan.remove_cycle"))
        self.remove_button.clicked.connect(self._remove_cycle)
        parameters = QHBoxLayout()
        parameters.setContentsMargins(0, 0, 0, 0)
        for widget in (
            self.days_spin,
            self.per_day_spin,
            self.cycles_spin,
            self.add_button,
            self.remove_button,
        ):
            parameters.addWidget(widget)
        parameters.addStretch(1)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(
            [tr("plan.column_cycle"), tr("plan.column_days"), tr("plan.column_per_day")]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setToolTip(tr("plan.table_tip"))
        self.table.itemChanged.connect(self._on_row_edited)

        self.start_edit = QDateEdit()
        self.start_edit.setCalendarPopup(True)
        start = request.start_day or request.today
        self.start_edit.setMinimumDate(_qdate(min(start, request.today)))  # a past run's start
        self.start_edit.setMaximumDate(_qdate(request.today + timedelta(days=MAX_START_AHEAD_DAYS)))
        self.start_edit.setDate(_qdate(start))
        self.start_edit.setEnabled(not request.editing)
        self.start_edit.dateChanged.connect(lambda _date: self._update_summary())

        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        note = QLabel(tr("plan.summary_note"))
        note.setObjectName("muted")
        note.setWordWrap(True)

        form = QFormLayout()
        form.addRow(tr("plan.strategy"), self.strategy_combo)
        form.addRow("", parameters)
        form.addRow(tr("plan.start_day"), self.start_edit)

        self.cancel_button = QPushButton(tr("common.cancel"))
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        self.save_button = QPushButton(
            tr("plan.save_changes") if request.editing else tr("plan.save")
        )
        self.save_button.setObjectName("primaryButton")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.save_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(10)
        layout.addWidget(intro)
        layout.addLayout(form)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.summary_label)
        layout.addWidget(note)
        layout.addLayout(buttons)
        self.resize(520, 560)
        self._show_strategy()

    # -- public -----------------------------------------------------------------------------

    @property
    def strategy(self) -> ScheduleStrategy:
        return self._strategy

    def plan(self) -> Plan:
        return Plan(self._strategy, _pydate(self.start_edit.date()))

    def rows(self) -> list[PlannedCycle]:
        """The rows shown: the plan's cycles, and at least up to the first editable one."""
        rows = plan_rows(self._strategy, self.request.puzzle_count)
        while len(rows) < self.request.first_editable:
            days = self._strategy.cycle_length_days(len(rows) + 1, self.request.puzzle_count)
            count = self.request.puzzle_count
            rows.append(PlannedCycle(len(rows) + 1, days, per_day(self._strategy, days, count)))
        return rows

    def set_row_days(self, row: int, days: int) -> None:
        """Edit a cycle's length as the user would (switches to a custom plan)."""
        item = self.table.item(row, PlanColumn.DAYS)
        assert item is not None
        item.setText(str(days))

    # -- internals --------------------------------------------------------------------------

    @staticmethod
    def _spin(minimum: int, maximum: int, suffix: str) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setSuffix(suffix)
        spin.setKeyboardTracking(False)
        return spin

    def _set(self, strategy: ScheduleStrategy) -> None:
        self._strategy = strategy
        self._show_strategy()

    def _on_strategy_chosen(self, index: int) -> None:
        kind = self.strategy_combo.itemData(index)
        if not isinstance(kind, str) or kind == self._strategy.kind:
            return
        if kind == CustomStrategy.kind:  # start from the lengths shown
            self._set(custom_plan([row.days for row in self.rows()]))
        else:
            self._set(preset(kind))

    def _on_parameters_changed(self) -> None:
        if self._filling:
            return
        cycles = self.cycles_spin.value()
        if isinstance(self._strategy, FixedDaysStrategy):
            self._set(FixedDaysStrategy(self.days_spin.value(), cycles))
        elif isinstance(self._strategy, FixedPerDayStrategy):
            self._set(FixedPerDayStrategy(self.per_day_spin.value(), cycles))

    def _on_row_edited(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != PlanColumn.DAYS:
            return
        days = [row.days for row in self.rows()]
        try:
            value = int(item.text())
        except ValueError:
            value = 0
        if 1 <= value <= MAX_DAYS:
            days[item.row()] = value
            self._set(custom_plan(days))
        else:
            self._show_strategy()  # not a valid length: show the old one again

    def _add_cycle(self) -> None:
        days = [row.days for row in self.rows()]
        if len(days) < MAX_CYCLES:
            self._set(custom_plan([*days, days[-1]]))

    def _remove_cycle(self) -> None:
        days = [row.days for row in self.rows()]
        if len(days) > max(1, self.request.first_editable):
            self._set(custom_plan(days[:-1]))

    def _show_strategy(self) -> None:
        """Show the strategy in the picker, its parameters and the table."""
        strategy = self._strategy
        self._filling = True
        try:
            self.strategy_combo.setCurrentIndex(self.strategy_combo.findData(strategy.kind))
            fixed_days = isinstance(strategy, FixedDaysStrategy)
            fixed_per_day = isinstance(strategy, FixedPerDayStrategy)
            custom = isinstance(strategy, CustomStrategy)
            self.days_spin.setVisible(fixed_days)
            self.per_day_spin.setVisible(fixed_per_day)
            self.cycles_spin.setVisible(fixed_days or fixed_per_day)
            self.add_button.setVisible(custom)
            self.remove_button.setVisible(custom)
            if isinstance(strategy, FixedDaysStrategy):
                self.days_spin.setValue(strategy.days)
            if isinstance(strategy, FixedPerDayStrategy):
                self.per_day_spin.setValue(strategy.per_day)
            if fixed_days or fixed_per_day:
                self.cycles_spin.setValue(len(self.rows()))
            self._fill_table()
        finally:
            self._filling = False
        self._update_summary()

    def _fill_table(self) -> None:
        rows = self.rows()
        self.table.setRowCount(len(rows))
        done = QBrush(self.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text))
        for r, row in enumerate(rows):
            editable = row.number >= self.request.first_editable
            for column, value in enumerate((row.number, row.days, row.per_day)):
                item = QTableWidgetItem(str(value))
                item.setTextAlignment(_NUMERIC)
                flags = Qt.ItemFlag.ItemIsEnabled
                if column == PlanColumn.DAYS and editable:
                    flags |= Qt.ItemFlag.ItemIsEditable
                    item.setToolTip(tr("plan.days_tip"))
                if not editable:
                    item.setForeground(done)
                    item.setToolTip(tr("plan.done_tip"))
                item.setFlags(flags)
                self.table.setItem(r, column, item)
        self.remove_button.setEnabled(len(rows) > max(1, self.request.first_editable))
        self.add_button.setEnabled(len(rows) < MAX_CYCLES)

    def _update_summary(self) -> None:
        rows = self.rows()
        start = _pydate(self.start_edit.date())
        self.summary_label.setText(
            tr(
                "plan.summary",
                cycles=tr("plan.cycle_count", count=len(rows)),
                days=tr("plan.day_count", count=total_days(rows)),
                start=format_day_month_year(start),
                end=format_day_month_year(end_day(start, rows)),
            )
        )


def _qdate(day: date) -> QDate:
    return QDate(day.year, day.month, day.day)


def _pydate(day: QDate) -> date:
    return date(day.year(), day.month(), day.day())


def qt_plan_chooser(parent: QWidget) -> PlanChooser:
    def choose(request: PlanRequest) -> Plan | None:
        dialog = PlanDialog(request, parent)
        try:
            return dialog.plan() if dialog.exec() == QDialog.DialogCode.Accepted else None
        finally:
            dialog.deleteLater()

    return choose

"""The daily-goal popup: congratulations, today's figures and cycle progress. See SPEC.md §8.

Shown modally by the solving view when a solve completes today's quota for the first time that
day (`Trainer.check_daily_goal`). "Keep going" (also closing the popup) returns to solving;
"Done for today" goes back to the home screen.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum

from PySide6.QtCore import Qt
from PySide6.QtGui import QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import tr, tr_key
from chess_trainer.solving import DailyGoal
from chess_trainer.ui.formatting import format_elapsed

_STYLE = """
#goalHeading { font-size: 22px; font-weight: 600; }
#goalValue { font-size: 22px; font-weight: 600; }
#goalStats { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
"""


class GoalChoice(Enum):
    KEEP_GOING = "keep_going"
    DONE = "done"


def _label(text: str = "", name: str | None = None) -> QLabel:
    label = QLabel(text)
    if name is not None:
        label.setObjectName(name)
    label.setWordWrap(True)
    return label


class GoalDialog(QDialog):
    """The congratulations popup for `goal` in the set named `set_name`."""

    def __init__(self, goal: DailyGoal, set_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("goal.title"))
        self.setModal(True)
        self.choice = GoalChoice.KEEP_GOING

        self.heading_label = _label(tr("goal.heading"), "goalHeading")
        self.message_label = _label(tr("goal.message", count=goal.quota, set=set_name))

        accuracy = goal.accuracy
        self.solved_value = _label(f"{goal.solved:,}", "goalValue")
        self.accuracy_value = _label("—" if accuracy is None else f"{accuracy:.0%}", "goalValue")
        self.time_value = _label(format_elapsed(goal.solve_time_ms), "goalValue")
        stats = QFrame()
        stats.setObjectName("goalStats")
        grid = QGridLayout(stats)
        grid.setContentsMargins(16, 12, 16, 12)
        grid.setHorizontalSpacing(24)
        for column, (key, value) in enumerate(
            (
                (tr_key("goal.solved"), self.solved_value),
                (tr_key("goal.accuracy"), self.accuracy_value),
                (tr_key("goal.time"), self.time_value),
            )
        ):
            grid.addWidget(_label(tr(key), "muted"), 0, column)
            grid.addWidget(value, 1, column)

        cycle = goal.status.cycle
        self.cycle_label = _label()
        self.cycle_day_label = _label(name="muted")
        self.cycle_bar = QProgressBar()
        self.cycle_bar.setTextVisible(False)
        self.cycle_bar.setFixedHeight(6)
        if cycle is not None:
            self.cycle_label.setText(
                tr(
                    "goal.cycle_progress",
                    cycle=cycle.program_cycle,
                    solved=cycle.solved,
                    total=cycle.puzzle_count,
                )
            )
            self.cycle_bar.setRange(0, max(1, cycle.puzzle_count))
            self.cycle_bar.setValue(cycle.solved)
            day = goal.status.cycle_day
            if cycle.complete:
                self.cycle_day_label.setText(tr("goal.cycle_complete", cycle=cycle.program_cycle))
            elif day is not None:
                self.cycle_day_label.setText(
                    tr("goal.cycle_day", day=day, length=cycle.length_days)
                )
        self.note_label = _label(tr("goal.keep_going_note"), "muted")
        if cycle is None or cycle.complete:
            self.note_label.hide()

        self.done_button = QPushButton(tr("goal.done"))
        self.done_button.setAutoDefault(False)
        self.done_button.clicked.connect(self._done)
        self.keep_going_button = QPushButton(tr("goal.keep_going"))
        self.keep_going_button.setObjectName("primaryButton")
        self.keep_going_button.setDefault(True)
        self.keep_going_button.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.done_button)
        buttons.addWidget(self.keep_going_button)

        self._layout = layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 20)
        layout.setSpacing(10)
        layout.addWidget(self.heading_label, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.message_label)
        layout.addSpacing(6)
        layout.addWidget(_label(tr("goal.today"), "caption"))
        layout.addWidget(stats)
        layout.addSpacing(6)
        layout.addWidget(_label(tr("goal.cycle"), "caption"))
        layout.addWidget(self.cycle_label)
        layout.addWidget(self.cycle_bar)
        layout.addWidget(self.cycle_day_label)
        layout.addSpacing(6)
        layout.addWidget(self.note_label)
        layout.addSpacing(8)
        layout.addLayout(buttons)
        self.setStyleSheet(_STYLE)
        self.setMinimumWidth(420)

    def showEvent(self, event: QShowEvent) -> None:
        self._fit_height()
        super().showEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit_height()

    def _fit_height(self) -> None:
        """Keep the wrapped text whole: Qt's minimum window height ignores height-for-width,
        and some window systems (Wayland with fractional scaling) size the dialog down to it."""
        needed = self._layout.totalHeightForWidth(self.width())
        if needed > 0 and needed != self.minimumHeight():
            self.setMinimumHeight(needed)

    def _done(self) -> None:
        self.choice = GoalChoice.DONE
        self.accept()


GoalPopup = Callable[[DailyGoal, str], GoalChoice]
"""`(goal, set name)` → what the user chose."""


def qt_goal_popup(parent: QWidget) -> GoalPopup:
    def show(goal: DailyGoal, set_name: str) -> GoalChoice:
        dialog = GoalDialog(goal, set_name, parent)
        try:
            dialog.exec()
            return dialog.choice
        finally:
            dialog.deleteLater()

    return show

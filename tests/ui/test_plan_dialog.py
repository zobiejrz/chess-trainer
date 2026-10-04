"""The "Plan your cycles" dialog (SPEC.md §8)."""

from datetime import date, timedelta

import pytest
from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.scheduling import (
    CustomStrategy,
    FixedDaysStrategy,
    FixedPerDayStrategy,
    HalvingStrategy,
    Plan,
)
from chess_puzzle_trainer.ui.plan_dialog import (
    PlanColumn,
    PlanDialog,
    PlanRequest,
    qt_plan_chooser,
)

TODAY = date(2026, 10, 3)


def make(qtbot: QtBot, **options: object) -> PlanDialog:
    request = PlanRequest("Woodpecker", 500, TODAY, **options)  # type: ignore[arg-type]
    dialog = PlanDialog(request)
    qtbot.addWidget(dialog)
    return dialog


def cell(dialog: PlanDialog, row: int, column: int) -> str:
    item = dialog.table.item(row, column)
    assert item is not None
    return item.text()


def table(dialog: PlanDialog) -> list[tuple[str, str, str]]:
    return [
        (cell(dialog, r, 0), cell(dialog, r, 1), cell(dialog, r, 2))
        for r in range(dialog.table.rowCount())
    ]


def choose(dialog: PlanDialog, kind: str) -> None:
    index = dialog.strategy_combo.findData(kind)
    dialog.strategy_combo.setCurrentIndex(index)
    dialog.strategy_combo.activated.emit(index)


def test_defaults_to_the_book_halving_from_today(qtbot: QtBot) -> None:
    dialog = make(qtbot)
    assert dialog.windowTitle() == "Plan your cycles"
    assert dialog.strategy_combo.currentData() == "halving"
    assert table(dialog) == [
        ("1", "28", "18"),
        ("2", "14", "36"),
        ("3", "7", "72"),
        ("4", "4", "125"),
        ("5", "2", "250"),
        ("6", "1", "500"),
    ]
    assert dialog.start_edit.date() == QDate(2026, 10, 3)
    assert dialog.start_edit.minimumDate() == QDate(2026, 10, 3)  # never in the past
    assert dialog.summary_label.text() == (
        "6 cycles · 56 days in total · from 3 Oct 2026 to about 27 Nov 2026"
    )
    assert dialog.plan() == Plan(HalvingStrategy(), TODAY)
    assert dialog.days_spin.isHidden() and dialog.add_button.isHidden()


def test_fixed_days_and_cycle_count(qtbot: QtBot) -> None:
    dialog = make(qtbot)
    choose(dialog, "fixed_days")
    assert not dialog.days_spin.isHidden() and not dialog.cycles_spin.isHidden()
    assert dialog.per_day_spin.isHidden()
    dialog.days_spin.setValue(10)
    dialog.cycles_spin.setValue(3)
    assert dialog.strategy == FixedDaysStrategy(10, 3)
    assert table(dialog) == [("1", "10", "50"), ("2", "10", "50"), ("3", "10", "50")]
    assert dialog.summary_label.text().startswith("3 cycles · 30 days in total")


def test_fixed_per_day(qtbot: QtBot) -> None:
    dialog = make(qtbot)
    choose(dialog, "fixed_per_day")
    dialog.per_day_spin.setValue(100)
    dialog.cycles_spin.setValue(2)
    assert dialog.strategy == FixedPerDayStrategy(100, 2)
    assert table(dialog) == [("1", "5", "100"), ("2", "5", "100")]


def test_editing_a_row_switches_to_custom(qtbot: QtBot) -> None:
    dialog = make(qtbot)
    dialog.set_row_days(0, 20)
    assert dialog.strategy_combo.currentData() == "custom"
    assert dialog.strategy == CustomStrategy((20, 14, 7, 4, 2, 1))
    assert table(dialog)[0] == ("1", "20", "25")
    assert not dialog.add_button.isHidden()
    dialog.add_button.click()
    assert dialog.strategy == CustomStrategy((20, 14, 7, 4, 2, 1, 1))
    dialog.remove_button.click()
    dialog.remove_button.click()
    assert dialog.strategy == CustomStrategy((20, 14, 7, 4, 2))
    assert dialog.summary_label.text().startswith("5 cycles · 47 days in total")


def test_invalid_row_values_are_undone(qtbot: QtBot) -> None:
    dialog = make(qtbot)
    for text in ("0", "x", "99999"):
        dialog.table.item(1, PlanColumn.DAYS).setText(text)  # type: ignore[union-attr]
        assert dialog.strategy == HalvingStrategy()
        assert table(dialog)[1] == ("2", "14", "36")


def test_only_days_are_editable(qtbot: QtBot) -> None:
    dialog = make(qtbot)
    flags = [dialog.table.item(0, c).flags() for c in range(3)]  # type: ignore[union-attr]
    assert [bool(f & Qt.ItemFlag.ItemIsEditable) for f in flags] == [False, True, False]


def test_choosing_custom_starts_from_the_lengths_shown(qtbot: QtBot) -> None:
    dialog = make(qtbot)
    choose(dialog, "fixed_days")
    dialog.days_spin.setValue(9)
    choose(dialog, "custom")
    assert dialog.strategy == CustomStrategy((9,) * 6)


def test_start_date(qtbot: QtBot) -> None:
    dialog = make(qtbot)
    dialog.start_edit.setDate(QDate(2026, 10, 10))
    assert dialog.plan().start_day == date(2026, 10, 10)
    assert "from 10 Oct 2026" in dialog.summary_label.text()
    assert dialog.start_edit.maximumDate() == QDate(2027, 10, 3)


def test_editing_an_active_run(qtbot: QtBot) -> None:
    dialog = make(
        qtbot,
        strategy=HalvingStrategy(),
        start_day=TODAY - timedelta(days=30),
        first_editable=3,
        editing=True,
    )
    assert dialog.windowTitle() == "Edit plan" and dialog.save_button.text() == "Save changes"
    assert not dialog.start_edit.isEnabled()
    assert dialog.plan().start_day == TODAY - timedelta(days=30)  # the run's own start
    assert "from 3 Sep 2026" in dialog.summary_label.text()
    done = dialog.table.item(1, PlanColumn.DAYS)
    current = dialog.table.item(2, PlanColumn.DAYS)
    assert done is not None and current is not None
    assert not done.flags() & Qt.ItemFlag.ItemIsEditable  # cycles already done
    assert current.flags() & Qt.ItemFlag.ItemIsEditable
    dialog.set_row_days(2, 3)
    assert dialog.strategy == CustomStrategy((28, 14, 3, 4, 2, 1))
    for _ in range(5):
        dialog.remove_button.click()  # never below the current cycle
    assert dialog.strategy == CustomStrategy((28, 14, 3))
    assert not dialog.remove_button.isEnabled()


def test_editing_past_the_end_of_the_plan_shows_the_current_cycle(qtbot: QtBot) -> None:
    dialog = make(qtbot, strategy=CustomStrategy((5, 2)), first_editable=4, editing=True)
    assert [row[1] for row in table(dialog)] == ["5", "2", "2", "2"]


@pytest.mark.parametrize("accept", [True, False])
def test_qt_chooser(qtbot: QtBot, accept: bool) -> None:
    parent = make(qtbot)

    def answer() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, PlanDialog)
        (dialog.save_button if accept else dialog.cancel_button).click()

    QTimer.singleShot(0, answer)
    result = qt_plan_chooser(parent)(PlanRequest("Woodpecker", 500, TODAY))
    assert result == (Plan(HalvingStrategy(), TODAY) if accept else None)

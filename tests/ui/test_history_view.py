import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from pytestqt.qtbot import QtBot

from chess_trainer.clock import Instant
from chess_trainer.stats import HistoryRow, HistoryStatus
from chess_trainer.storage import StorageError
from chess_trainer.storage.queries import Accuracy
from chess_trainer.ui.history_view import HistoryView

A = uuid.UUID("a0000000-0000-4000-8000-000000000001")
B = uuid.UUID("b0000000-0000-4000-8000-000000000002")


def at(day: int, hour: int, minute: int = 0) -> Instant:
    return Instant.from_datetime(datetime(2026, 10, day, hour, minute, tzinfo=UTC))


COMPLETED = HistoryRow(
    A, "Alpha", 1, HistoryStatus.COMPLETED, at(3, 9, 5), at(20, 18), 6, 6, Accuracy(9, 10), True
)
MISSING = HistoryRow(B, "Beta", 2, HistoryStatus.SET_MISSING, at(5, 14), None, 1, 6, None, False)


class FakeDialogs:
    def __init__(self) -> None:
        self.answers: list[bool] = []
        self.questions: list[str] = []
        self.errors: list[str] = []

    def choose_set_file(self) -> None:
        return None

    def confirm(self, title: str, text: str, action: str) -> bool:
        self.questions.append(text)
        return self.answers.pop(0)

    def error(self, title: str, text: str) -> None:
        self.errors.append(text)

    def info(self, title: str, text: str) -> None:
        self.errors.append(text)


class History:
    """Stands in for the event log: the rows, and the runs deleted."""

    def __init__(self) -> None:
        self.rows = [MISSING, COMPLETED]
        self.deleted: list[HistoryRow] = []
        self.fail = False

    def read(self) -> list[HistoryRow]:
        return list(self.rows)

    def delete(self, row: HistoryRow) -> None:
        if self.fail:
            raise StorageError("disk full")
        self.deleted.append(row)
        self.rows.remove(row)


@pytest.fixture
def history() -> History:
    return History()


@pytest.fixture
def dialogs() -> FakeDialogs:
    return FakeDialogs()


@pytest.fixture
def view(qtbot: QtBot, history: History, dialogs: FakeDialogs) -> Iterator[HistoryView]:
    widget = HistoryView(history.read, history.delete, dialogs=dialogs)
    qtbot.addWidget(widget)
    widget.resize(900, 500)
    widget.show()
    yield widget


def test_rows_newest_first_as_given(view: HistoryView) -> None:
    assert view.title_label.text() == "History"
    assert view.back_button.text() == "← Puzzle sets"
    assert view.texts() == [
        ["Beta", "5 Oct 2026, 14:00", "—", "1 / 6", "Set file missing", "—", ""],
        ["Alpha", "3 Oct 2026, 09:05", "20 Oct 2026", "6 / 6", "Completed", "90%", ""],
    ]
    headers = [view.table.horizontalHeaderItem(c).text() for c in range(5)]  # type: ignore[union-attr]
    assert headers == ["Set", "Started", "Ended", "Cycles", "Status"]
    item = view.table.item(0, 0)
    assert item is not None and "replayed" in item.toolTip()  # Beta's file is gone


def test_clicking_a_row_asks_for_its_statistics(qtbot: QtBot, view: HistoryView) -> None:
    with qtbot.waitSignal(view.run_requested) as requested:
        view.table.cellClicked.emit(1, 2)
    assert requested.args == [COMPLETED]
    with qtbot.assertNotEmitted(view.run_requested):
        view.table.cellClicked.emit(1, 6)  # the delete column


def test_delete_asks_first(view: HistoryView, history: History, dialogs: FakeDialogs) -> None:
    dialogs.answers = [False]
    view.delete_button(1).click()
    assert "“Alpha”" in dialogs.questions[-1] and "cannot be undone" in dialogs.questions[-1]
    assert history.deleted == [] and len(view.rows()) == 2
    dialogs.answers = [True]
    view.delete_button(1).click()
    assert history.deleted == [COMPLETED] and view.rows() == [MISSING]


def test_a_failed_delete_is_reported(
    view: HistoryView, history: History, dialogs: FakeDialogs
) -> None:
    history.fail = True
    dialogs.answers = [True]
    assert not view.delete_run(COMPLETED)
    assert dialogs.errors == ["disk full"] and len(view.rows()) == 2


def test_empty(view: HistoryView, history: History) -> None:
    history.rows = []
    view.refresh()
    assert view.empty_label.isVisible() and not view.table.isVisible()
    assert view.empty_label.text() == "No training cycle has ended yet."


def test_the_back_button(qtbot: QtBot, view: HistoryView) -> None:
    with qtbot.waitSignal(view.back_requested):
        view.back_button.click()

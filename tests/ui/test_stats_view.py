import dataclasses
import uuid
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeySequence, QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot

from chess_trainer import chesscore
from chess_trainer.clock import Instant, ManualClock
from chess_trainer.i18n import set_language, tr_key
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, normalize_board
from chess_trainer.settings import SettingsStore
from chess_trainer.stats import CycleDetail, CycleRow, PuzzleFilter, PuzzleRow
from chess_trainer.storage import ArchiveReason, EventStore
from chess_trainer.storage.queries import CycleComparison, CycleSummary, PuzzleCycleStats
from chess_trainer.ui.back import BackLabel
from chess_trainer.ui.charts import SPARKLINE_ROLE
from chess_trainer.ui.stats_view import (
    PuzzleColumn,
    PuzzleTableModel,
    StatsView,
    comparison_lines,
    cycle_cells,
    format_points_delta,
    format_time_delta,
    format_trend,
)

HALVING = {"kind": "halving"}
SET_ID = uuid.UUID("5e7c0de5-0000-4000-8000-000000000016")
PUZZLE = Puzzle(
    normalize_board(chesscore.Board()),
    chesscore.Move.from_uci("e2e4"),
    (chesscore.Move.from_uci("e7e5"),),
)


def click(widget: QWidget, pos: QPointF) -> None:
    press(widget, pos)
    event = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        pos,
        widget.mapToGlobal(pos),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier(0),
    )
    QApplication.sendEvent(widget, event)


def press(widget: QWidget, pos: QPointF) -> None:
    left = Qt.MouseButton.LeftButton
    event = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        pos,
        widget.mapToGlobal(pos),
        left,
        left,
        Qt.KeyboardModifier(0),
    )
    QApplication.sendEvent(widget, event)


@pytest.fixture
def puzzle_set(store: EventStore) -> PuzzleSet:
    """Six puzzles in two tiers (Easy 0-3, Hard 4-5); registered."""
    puzzle_set = PuzzleSet(
        SET_ID,
        "Six",
        ("Easy", "Hard"),
        (Section("Easy 1", 0, 4), Section("Hard 1", 1, 2)),
        (PUZZLE,) * 6,
    )
    store.register_set(SET_ID, bytes(32), puzzle_set.name, 6)
    return puzzle_set


@pytest.fixture
def view(qtbot: QtBot, store: EventStore, tmp_path: Path) -> StatsView:
    view = StatsView(store, SettingsStore(tmp_path / "settings.json"))
    qtbot.addWidget(view)
    view.resize(1000, 700)
    view.show()
    return view


def play(
    store: EventStore, clock: ManualClock, index: int, *, wrong: Sequence[str] = (), seconds: float
) -> None:
    shown = store.record_puzzle_shown(SET_ID, index)
    step = seconds / (len(wrong) + 1)
    for uci in wrong:
        clock.advance(seconds=step)
        store.record_move(shown.id, 0, uci, False)
    clock.advance(seconds=step)
    store.record_move(shown.id, 0, "e7e5", True, solves=True)


@pytest.fixture
def history(store: EventStore, clock: ManualClock, puzzle_set: PuzzleSet) -> None:
    """Cycle 1 complete over two days, cycle 2 in progress (puzzles 0-3)."""
    store.record_cycle_started(SET_ID, 1, HALVING)
    play(store, clock, 0, seconds=30)
    play(store, clock, 1, wrong=["h2h3"], seconds=60)
    play(store, clock, 2, seconds=40)
    clock.advance(days=1)
    play(store, clock, 3, seconds=20)
    play(store, clock, 4, wrong=["h2h3", "g2g3"], seconds=90)
    play(store, clock, 5, seconds=50)
    clock.advance(days=1)
    store.record_cycle_started(SET_ID, 2, HALVING)
    play(store, clock, 0, seconds=10)
    play(store, clock, 1, seconds=30)
    play(store, clock, 2, wrong=["h2h3"], seconds=50)
    play(store, clock, 3, seconds=10)


def test_empty_state(view: StatsView, puzzle_set: PuzzleSet) -> None:
    view.show_set(puzzle_set)
    assert view.title_label.text() == "Six"
    assert "0 cycles" in view.subtitle_label.text()
    assert view.empty_label.isVisible() and not view.tabs.isVisible()
    assert "Start cycle 1" in view.empty_label.text()
    assert view.selected_cycle is None and view.puzzle_model.rowCount() == 0


@pytest.mark.usefixtures("history")
def test_cycles_tab(view: StatsView, puzzle_set: PuzzleSet) -> None:
    view.show_set(puzzle_set)
    assert view.tabs.isVisible() and view.tabs.currentIndex() == 0
    assert view.selected_cycle == 2
    table = view.cycle_table
    assert table.rowCount() == 2
    cells = [
        [str(table.model().index(r, c).data()) for c in range(table.columnCount())]
        for r in range(2)
    ]
    assert cells[0][:4] == ["1", "3 Oct 2026", "Complete", "6 / 6"]
    assert cells[1][:4] == ["2", "5 Oct 2026", "In progress", "4 / 6"]
    assert cells[1][4] == "75%  ▲ 8 pts"  # 3/4 against 4/6
    assert cells[1][5] == "0:25  ▼ 0:23"  # 25 s against 48.3 s
    assert table.selectionModel().selectedRows()[0].row() == 1

    assert view.completion_tile.value_label.text() == "67%"
    assert "in progress" in view.completion_tile.note_label.text()
    assert view.accuracy_tile.note_label.text() == "▲ 8 pts vs cycle 1"
    assert view.average_tile.value_label.text() == "0:25"

    assert [b.label for b in view.average_chart.bars()] == ["C1", "C2"]
    assert view.average_chart.highlight() == 1 and view.accuracy_chart.highlight() == 1
    assert [b.value for b in view.accuracy_chart.bars()] == pytest.approx([400 / 6, 75])
    assert [b.value for b in view.daily_chart.bars()] == [4]
    assert view.daily_caption.text() == "PUZZLES SOLVED PER DAY, CYCLE 2"
    assert view.comparison_label.isVisible()
    assert view.comparison_caption.text() == "CYCLE 2 COMPARED WITH CYCLE 1"
    assert "faster on 3, slower on 1" in view.comparison_label.text()
    assert not view.band_chart.isVisible()  # no puzzle is rated


@pytest.mark.usefixtures("history")
def test_accuracy_by_rating_band(view: StatsView, puzzle_set: PuzzleSet) -> None:
    ratings = (1300, 1350, 1700, 1750, 2250, None)
    puzzles = tuple(dataclasses.replace(PUZZLE, rating=rating) for rating in ratings)
    view.show_set(dataclasses.replace(puzzle_set, puzzles=puzzles))
    assert view.band_chart.isVisible()
    assert view.band_caption.text() == (
        "FIRST-TRY ACCURACY BY PUZZLE RATING, CYCLE 2 (LINES: CYCLE 1)"
    )
    bars = view.band_chart.bars()
    assert [b.label for b in bars] == ["Class D", "Class B", "Master", "Unrated"]
    assert [b.value for b in bars] == pytest.approx([100, 50, 0, 0])
    assert [b.marker for b in bars] == pytest.approx([50, 100, 0, 100])
    assert [b.cap for b in bars] == ["100%", "50%", "—", "—"]
    assert bars[2].tooltip.splitlines() == [
        "Master · 2200 and up",
        "Cycle 2: nothing solved yet",
        "Cycle 1: 0% first try (0 of 1 solved)",
    ]

    view.select_cycle(1)
    assert view.band_caption.text() == "FIRST-TRY ACCURACY BY PUZZLE RATING, CYCLE 1"
    bars = view.band_chart.bars()
    assert [b.value for b in bars] == pytest.approx([50, 100, 0, 100])
    assert [b.marker for b in bars] == [None] * 4
    assert bars[0].tooltip.splitlines() == [
        "Class D · 1200\u20131399",
        "Cycle 1: 50% first try (1 of 2 solved)",
    ]


def test_the_streak_tile_spans_every_run(
    view: StatsView, store: EventStore, clock: ManualClock, puzzle_set: PuzzleSet, history: None
) -> None:
    """The set's training streak over every run, whichever cycle or run is shown (§5.5)."""
    view.show_set(puzzle_set)
    tile = view.streak_tile
    assert tile.caption_label.text() == "STREAK"
    assert (tile.value_label.text(), tile.note_label.text()) == ("1", "Best 3 · every run")
    assert tile.toolTip().startswith("Puzzles of this set solved in a row")
    view.cycle_table.selectRow(0)
    assert tile.value_label.text() == "1"  # not per cycle
    play(store, clock, 4, seconds=10)
    play(store, clock, 5, seconds=10)
    view.refresh()
    assert (tile.value_label.text(), tile.note_label.text()) == ("3", "Best 3 · every run")
    store.record_run_archived(SET_ID, ArchiveReason.DELETED)
    store.record_cycle_started(SET_ID, 1, HALVING)
    play(store, clock, 0, seconds=10)
    view.show_set(puzzle_set, run=1)  # an earlier run shows the same streak
    assert (tile.value_label.text(), tile.note_label.text()) == ("4", "New best!")


@pytest.mark.usefixtures("history")
def test_selecting_a_cycle(view: StatsView, puzzle_set: PuzzleSet) -> None:
    view.show_set(puzzle_set)
    view.cycle_table.selectRow(0)
    assert view.selected_cycle == 1
    assert view.average_chart.highlight() == 0
    assert [b.value for b in view.daily_chart.bars()] == [3, 3]
    assert not view.comparison_label.isVisible()
    assert view.accuracy_tile.note_label.text() == "4 of 6 first try"
    assert view.time_tile.note_label.text() == "over 2 days"

    press(view.accuracy_chart, view.accuracy_chart.bar_rect(1).center())
    assert view.selected_cycle == 2
    assert view.cycle_table.selectionModel().selectedRows()[0].row() == 1


@pytest.mark.usefixtures("history")
def test_refresh_keeps_the_selected_cycle(
    view: StatsView, puzzle_set: PuzzleSet, store: EventStore, clock: ManualClock
) -> None:
    view.show_set(puzzle_set)
    view.select_cycle(1)
    play(store, clock, 4, seconds=10)
    view.refresh()
    assert view.selected_cycle == 1
    view.select_cycle(2)
    assert [b.value for b in view.daily_chart.bars()] == [5]
    view.show_set(puzzle_set)  # a fresh visit selects the latest cycle
    assert view.selected_cycle == 2


@pytest.mark.usefixtures("history")
def test_puzzle_table_weakest_first(view: StatsView, puzzle_set: PuzzleSet) -> None:
    view.show_set(puzzle_set)
    proxy = view.puzzle_proxy
    # Missed 1 of 1 (4); missed 1 of 2, tied on wrong moves and time (1 before 2); never
    # missed, slowest first (5, 0, 3).
    assert proxy.puzzle_indices() == [4, 1, 2, 5, 0, 3]
    assert view.count_label.text() == "6 puzzles"

    def text(row: int, column: int) -> str:
        return str(proxy.index(row, column).data())

    assert [text(0, c) for c in range(8)] == [
        "#5", "Hard 1", "1", "1 of 1", "2", "1:30", "1:30", "—",
    ]  # fmt: skip
    assert [text(1, c) for c in range(8)] == [
        "#2", "Easy 1", "2", "1 of 2", "1", "0:45", "0:30", "-50%",
    ]  # fmt: skip
    trend = proxy.index(1, PuzzleColumn.TREND)
    assert trend.data(SPARKLINE_ROLE) == [60_000, 30_000]
    assert trend.data(Qt.ItemDataRole.ToolTipRole) == "Cycle 1: 1:00\nCycle 2: 0:30"

    view.puzzle_table.sortByColumn(PuzzleColumn.PUZZLE, Qt.SortOrder.AscendingOrder)
    assert proxy.puzzle_indices() == [0, 1, 2, 3, 4, 5]
    view.puzzle_table.sortByColumn(PuzzleColumn.TREND, Qt.SortOrder.DescendingOrder)
    assert proxy.puzzle_indices() == [2, 1, 3, 0, 4, 5]  # +25%, -50%, -50%, -67%, none
    view.weakest_button.click()
    assert proxy.puzzle_indices()[0] == 4


@pytest.mark.usefixtures("history")
def test_puzzle_filters(view: StatsView, puzzle_set: PuzzleSet) -> None:
    view.show_set(puzzle_set)
    assert not view.tier_combo.isHidden()
    view.set_puzzle_filter(PuzzleFilter.MISSED)
    assert sorted(view.puzzle_proxy.puzzle_indices()) == [1, 2, 4]
    assert view.count_label.text() == "3 puzzles of 6"
    view.set_puzzle_filter(PuzzleFilter.MISSED, "Hard")
    assert view.puzzle_proxy.puzzle_indices() == [4]
    assert view.count_label.text() == "1 puzzle of 6"
    view.set_puzzle_filter(PuzzleFilter.SLOWER)
    assert view.puzzle_proxy.puzzle_indices() == [2]
    view.set_puzzle_filter(PuzzleFilter.MISSED_LAST)
    assert view.puzzle_proxy.puzzle_indices() == [4, 2]
    view.show_set(puzzle_set)  # a fresh visit resets the filters
    assert view.puzzle_proxy.rowCount() == 6


@pytest.mark.usefixtures("history")
def test_play_button_requests_a_review_of_its_row(
    qtbot: QtBot, view: StatsView, puzzle_set: PuzzleSet
) -> None:
    view.show_set(puzzle_set)
    view.tabs.setCurrentIndex(1)
    view.set_puzzle_filter(PuzzleFilter.MISSED)  # weakest first: 4, 1, 2
    table = view.puzzle_table
    play = view.puzzle_proxy.index(1, PuzzleColumn.PLAY)
    assert play.data(Qt.ItemDataRole.ToolTipRole) == "Replay puzzle #2 without recording anything"
    assert play.data() is None
    with qtbot.waitSignal(view.review_requested) as signal:
        click(table.viewport(), QPointF(table.visualRect(play).center()))
    assert signal.args == [1]
    other = table.visualRect(view.puzzle_proxy.index(1, PuzzleColumn.PUZZLE)).center()
    with qtbot.assertNotEmitted(view.review_requested):
        click(table.viewport(), QPointF(other))


def test_back_button(qtbot: QtBot, view: StatsView) -> None:
    with qtbot.waitSignal(view.back_requested):
        view.back_button.click()
    view.set_back(BackLabel(tr_key("history.back")))
    assert view.back_button.text() == "← History"


def test_the_back_shortcut_survives_a_language_switch(view: StatsView, german: Path) -> None:
    """`setText` replaces a button's shortcut: a new language must not drop Back (§8)."""
    set_language("de")
    set_language("en")
    assert view.back_button.text() == "← Puzzle sets"
    assert view.back_button.shortcut() == QKeySequence(QKeySequence.StandardKey.Back)


def test_formatting() -> None:
    assert format_time_delta(None) == ""
    assert format_time_delta(-8_400) == "▼ 0:08"
    assert format_time_delta(65_000) == "▲ 1:05"
    assert format_time_delta(400) == "±0:00"
    assert format_points_delta(None) == ""
    assert format_points_delta(0.061) == "▲ 6 pts"
    assert format_points_delta(-0.03) == "▼ 3 pts"
    assert format_points_delta(0.001) == "±0 pts"
    assert format_trend(None) == "—"
    assert format_trend(-0.354) == "-35%"
    assert format_trend(0.12) == "+12%"
    assert format_trend(0.001) == "±0%"


def _summary(cycle: int, solved: int, *, first_try: int = 0) -> CycleSummary:
    return CycleSummary(
        cycle=cycle,
        program_cycle=cycle,
        started=Instant(0, 0),
        start_day=date(2026, 10, 3),
        puzzle_count=10,
        solved=solved,
        first_try=first_try,
        wrong_attempts=0,
        solve_time_ms=0,
        last_solved=None,
        last_solved_day=None,
        abandoned=False,
    )


def test_cycle_cells_without_solves() -> None:
    cells = cycle_cells(CycleRow(_summary(1, 0), None, None, None))
    assert cells[3:] == ["0 / 10", "—", "—", "0:00", "—", "0"]


def test_comparison_lines() -> None:
    assert comparison_lines(CycleDetail(1, (), None)) == []
    nothing_common = CycleComparison(_summary(1, 3), _summary(2, 0), 0, (), (), (), (), (0, 0))
    assert comparison_lines(CycleDetail(2, (), nothing_common)) == [
        "No puzzle has been solved in both cycle 1 and cycle 2 yet."
    ]
    common = CycleComparison(
        _summary(1, 3), _summary(2, 3), 3, (0, 1), (2,), (1,), (), (90_000, 60_000)
    )
    assert comparison_lines(CycleDetail(2, (), common)) == [
        "3 puzzles solved in both cycles: faster on 2, slower on 1.",
        "Time on those puzzles: 1:30 → 1:00 (-33%).",
        "Newly solved first try: 1 · no longer first try: 0.",
    ]


# --- runs -----------------------------------------------------------------------------------


def test_one_run_is_shown(
    view: StatsView, store: EventStore, clock: ManualClock, puzzle_set: PuzzleSet, history: None
) -> None:
    """A card shows its active run (the latest); the History any ended one (§8)."""
    store.record_run_archived(SET_ID, ArchiveReason.DELETED)
    clock.advance(days=1)
    store.record_cycle_started(SET_ID, 1, HALVING)  # run 2, cycle 3 in the log
    play(store, clock, 0, seconds=12)
    view.show_set(puzzle_set)
    assert view.report is not None and view.report.run == 2 and view.run is None
    assert view.cycle_table.rowCount() == 1
    first = view.cycle_table.item(0, 0)
    assert first is not None and first.text() == "1"  # numbered within the run
    assert view.selected_cycle == 3
    assert view.comparison_label.isHidden()  # nothing to compare with in this run

    view.show_set(puzzle_set, run=1)
    assert view.report is not None and view.report.run == 1 and view.run == 1
    assert view.cycle_table.rowCount() == 2
    assert view.selected_cycle == 2
    assert view.daily_caption.text() == "PUZZLES SOLVED PER DAY, CYCLE 2"
    view.refresh()  # stays on the chosen run
    assert view.report is not None and view.report.run == 1


def test_a_set_that_is_not_loaded(
    view: StatsView, store: EventStore, puzzle_set: PuzzleSet, history: None
) -> None:
    """Its file is gone: shown from the log, without replay (§8)."""
    view.show_set(puzzle_set)
    assert view.missing_label.isHidden()
    assert not view.puzzle_table.isColumnHidden(PuzzleColumn.PLAY)
    view.show_set(store.require_set(SET_ID))
    assert view.puzzle_set is None
    assert view.title_label.text() == puzzle_set.name
    assert view.missing_label.isVisible() and "replayed" in view.missing_label.text()
    assert view.puzzle_table.isColumnHidden(PuzzleColumn.PLAY)
    assert view.tier_combo.isHidden()
    assert view.cycle_table.rowCount() == 2


def _row(index: int, wrong: int) -> PuzzleRow:
    stats = PuzzleCycleStats(index, 1, 1, Instant(0, 0), ("e2e4",) * wrong, 1000)
    return PuzzleRow(index, "A", "Easy", (stats,))


def test_sort_keys_are_taken_afresh_for_new_rows(qtbot: QtBot) -> None:
    model = PuzzleTableModel()
    model.set_rows([_row(0, 3), _row(1, 1)])
    assert model.sort_key(0, PuzzleColumn.WRONG) > model.sort_key(1, PuzzleColumn.WRONG)
    model.set_rows([_row(0, 0), _row(1, 1)])  # a refresh: puzzle 1 is now the weaker
    assert model.sort_key(0, PuzzleColumn.WRONG) < model.sort_key(1, PuzzleColumn.WRONG)

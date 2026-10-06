"""The Endgames tab of the statistics view (SPEC §8, §12.12)."""

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import chess
import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.clock import ManualClock
from chess_puzzle_trainer.endgames import Attempt, Role, load_index
from chess_puzzle_trainer.i18n import set_language
from chess_puzzle_trainer.setfile import Puzzle, PuzzleSet, Section, normalize_board
from chess_puzzle_trainer.settings import SettingsStore
from chess_puzzle_trainer.stats import EndgameColumn
from chess_puzzle_trainer.storage import EventStore
from chess_puzzle_trainer.ui.formatting import format_score
from chess_puzzle_trainer.ui.stats_view import ENDGAME_COLUMNS, EndgameCard, StatsView

SET_ID = uuid.UUID("5e7c0de5-0000-4000-8000-0000000000e2")
PUZZLE = Puzzle(
    normalize_board(chess.Board()), chess.Move.from_uci("e2e4"), (chess.Move.from_uci("e7e5"),)
)
LOCAL = timezone(timedelta(hours=2))


def attempt(
    *,
    completed: bool = True,
    correct: int = 4,
    attempted: int = 4,
    h1: int = 0,
    h2: int = 0,
    ms: int = 10_000,
    featured: str | None = None,
) -> Attempt:
    return Attempt(completed, correct, attempted, h1, h2, ms, featured)


@pytest.fixture
def puzzle_set(store: EventStore) -> PuzzleSet:
    puzzle_set = PuzzleSet(SET_ID, "One", ("All",), (Section("All", 0, 1),), (PUZZLE,))
    store.register_set(SET_ID, bytes(32), puzzle_set.name, 1)
    return puzzle_set


@pytest.fixture
def view(qtbot: QtBot, store: EventStore, tmp_path: Path) -> StatsView:
    widget = StatsView(store, SettingsStore(tmp_path / "settings.json"))
    qtbot.addWidget(widget)
    widget.resize(1100, 700)
    widget.show()
    return widget


def shown(view: StatsView) -> list[tuple[str, list[list[str]]]]:
    """The list as text: each band heading with its cards' cells (name, task, figures)."""
    return [(heading, [card.texts() for card in cards]) for heading, cards in view.endgame_cards]


@pytest.fixture
def played(store: EventStore, clock: ManualClock) -> None:
    """Three types over two bands; one with both tasks."""
    store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt(correct=4, attempted=5, h1=1))
    store.record_endgame_attempt("e_kpvk", Role.ATTACK, attempt(ms=6_000))
    store.record_endgame_attempt(
        "e_kpvk", Role.DEFEND, attempt(completed=False, correct=1, attempted=4)
    )
    store.record_endgame_attempt("c_krpvkr", Role.ATTACK, attempt(h2=1, featured="fen"))
    store.record_endgame_attempt("unrated_kqvk", Role.ATTACK, attempt())


def test_the_tab_lists_every_type_and_task_grouped_by_band(
    view: StatsView, puzzle_set: PuzzleSet, played: None
) -> None:
    view.show_set(puzzle_set)
    assert view.tabs.tabText(2) == "Endgames"
    headings = [band for band, _ in shown(view)]
    assert headings == ["Unrated", "Class E · 1000\u20131199", "Class C · 1400\u20131599"]
    unrated, e_band, c_band = (rows for _, rows in shown(view))
    assert [r[0] for r in unrated] == ["King and queen against king"]
    assert sorted(r[1] for r in e_band) == ["Hold the draw", "Win"]
    assert all(r[0] == "King and pawn against king: the basics" for r in e_band)
    assert [r[0] for r in c_band] == ["Rook and pawn against rook: Lucena and Philidor"]


def test_a_row_shows_the_aggregate_figures(
    view: StatsView, puzzle_set: PuzzleSet, played: None
) -> None:
    view.show_set(puzzle_set)
    [_, (_, e_band), _] = shown(view)
    win = next(r for r in e_band if r[1] == "Win")
    # name, task, attempts, completed, failed, accuracy, learned, avg time, best time, hints,
    # featured, last practiced
    assert win[2:5] == ["2", "2", "0"]
    assert win[5] == format_score(8 / (9 + 0.5))
    assert win[7] == "0:08" and win[8] == "0:06"  # (10 + 6) / 2 s on average; best 6 s
    assert win[9] == "1" and win[10] == "0"
    defend = next(r for r in e_band if r[1] == "Hold the draw")
    assert defend[2:5] == ["1", "0", "1"] and defend[8] == "—"  # failed: no best time
    [_, _, (_, c_band)] = shown(view)
    assert c_band[0][9] == "1" and c_band[0][10] == "1"  # one level-2 hint; one featured done


def test_a_score_is_never_rounded_up_to_100_percent() -> None:
    assert format_score(1.0) == "100%"
    assert format_score(0.996) == "99%" and format_score(0.9999) == "99%"
    assert format_score(0.0) == "0%" and format_score(0.505) == "50%"


def test_perfect_attempts_without_hints_show_100_and_a_hint_does_not(
    view: StatsView, puzzle_set: PuzzleSet, store: EventStore
) -> None:
    for _ in range(3):
        store.record_endgame_attempt("unrated_kqvk", Role.ATTACK, attempt())
    view.show_set(puzzle_set)
    [(_, [row])] = shown(view)
    assert row[5] == "100%" and row[6] == "100%"
    store.record_endgame_attempt("unrated_kqvk", Role.ATTACK, attempt(h1=1))
    view.refresh()
    [(_, [row])] = shown(view)
    assert row[6] != "100%" and row[5] != "100%"


def choose_sort(view: StatsView, column: EndgameColumn) -> None:
    index = view.endgame_sort_combo.findData(column)
    assert index >= 0
    view.endgame_sort_combo.activated.emit(index)


def test_choosing_a_sort_orders_each_band_and_the_button_reverses_it(
    view: StatsView, puzzle_set: PuzzleSet, played: None
) -> None:
    view.show_set(puzzle_set)
    assert view.endgame_sort == (EndgameColumn.LEARNED, False)  # weakest first by default
    assert view.endgame_sort_combo.currentText() == "Learned"
    assert view.endgame_order_button.text() == "\u25b2"
    [_, (_, e_band), _] = shown(view)
    assert [r[1] for r in e_band] == ["Hold the draw", "Win"]  # the failing task is weaker
    choose_sort(view, EndgameColumn.ATTEMPTS)
    assert view.endgame_sort == (EndgameColumn.ATTEMPTS, True)  # most attempts first
    assert view.endgame_order_button.text() == "\u25bc"
    assert [r[1] for r in shown(view)[1][1]] == ["Win", "Hold the draw"]
    view.endgame_order_button.click()
    assert view.endgame_sort == (EndgameColumn.ATTEMPTS, False)
    assert [r[1] for r in shown(view)[1][1]] == ["Hold the draw", "Win"]
    # the band order never changes
    assert [b for b, _ in shown(view)] == [
        "Unrated",
        "Class E \u00b7 1000\u20131199",
        "Class C \u00b7 1400\u20131599",
    ]


@pytest.mark.parametrize(
    "column",
    [
        EndgameColumn.LEARNED,
        EndgameColumn.ACCURACY,
        EndgameColumn.AVERAGE_TIME,
        EndgameColumn.ATTEMPTS,
    ],
)
def test_the_four_asked_for_sorts_work(
    view: StatsView, puzzle_set: PuzzleSet, played: None, column: EndgameColumn
) -> None:
    view.show_set(puzzle_set)
    choose_sort(view, column)
    assert view.endgame_sort[0] is column
    assert view.endgame_sort_combo.currentData() is column
    view.sort_endgames(column, descending=True)
    assert view.endgame_sort == (column, True)
    assert view.endgame_order_button.text() == "\u25bc"


def test_every_figure_can_be_sorted_by(
    view: StatsView, puzzle_set: PuzzleSet, played: None
) -> None:
    view.show_set(puzzle_set)
    assert [
        view.endgame_sort_combo.itemData(i) for i in range(view.endgame_sort_combo.count())
    ] == list(ENDGAME_COLUMNS)
    for column in ENDGAME_COLUMNS:
        choose_sort(view, column)
        assert view.endgame_sort[0] is column


# --- rows wrap instead of scrolling sideways ---------------------------------------------------


def card_of(view: StatsView) -> EndgameCard:
    return view.endgame_cards[1][1][0]  # the first row of Class E


def test_the_figures_of_a_row_wrap_onto_more_lines_when_the_window_is_narrow(
    qtbot: QtBot, view: StatsView, puzzle_set: PuzzleSet, played: None
) -> None:
    view.show_set(puzzle_set)
    view.resize(1500, 700)
    qtbot.wait(20)
    wide = card_of(view)
    assert wide.rows_of_figures() == 1  # all ten figures fit on one line
    wide_height = wide.height()
    view.resize(560, 700)
    qtbot.wait(20)
    narrow = card_of(view)
    assert narrow.rows_of_figures() >= 3
    assert narrow.height() > wide_height  # the row grew taller instead of wider
    assert not view.endgame_scroll.horizontalScrollBar().isVisible()
    viewport = view.endgame_scroll.viewport()
    assert viewport is not None
    for cell in narrow.cells:  # nothing is cut off at the right
        right = cell.mapTo(viewport, cell.rect().topRight()).x()
        assert right <= viewport.width()


def test_there_is_no_horizontal_scrollbar_at_any_width(
    qtbot: QtBot, view: StatsView, puzzle_set: PuzzleSet, played: None
) -> None:
    view.show_set(puzzle_set)
    for width in (1400, 1000, 760, 520, 420):
        view.resize(width, 700)
        qtbot.wait(20)
        assert not view.endgame_scroll.horizontalScrollBar().isVisible(), width
        assert (
            view.endgame_scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )


def test_the_figures_keep_their_order_and_captions_when_they_wrap(
    qtbot: QtBot, view: StatsView, puzzle_set: PuzzleSet, played: None
) -> None:
    view.show_set(puzzle_set)
    view.resize(500, 700)
    qtbot.wait(20)
    card = card_of(view)
    assert [c.caption.text() for c in card.cells] == [
        "Attempts",
        "Completed",
        "Failed",
        "Accuracy",
        "Learned",
        "Avg time",
        "Best time",
        "Hints",
        "Featured",
        "Last practiced",
    ]
    assert [c.value.text() for c in card.cells] == card.figures
    positions = [(c.y(), c.x()) for c in card.cells]
    assert positions == sorted(positions)  # reading order: left to right, then down
    assert card.cells[0].toolTip().startswith("Positions finished")


def test_the_tab_shows_a_message_while_nothing_was_played(
    view: StatsView, puzzle_set: PuzzleSet, store: EventStore, clock: ManualClock
) -> None:
    store.record_cycle_started(SET_ID, 1, {"kind": "halving"})
    view.show_set(puzzle_set)
    view.tabs.setCurrentIndex(2)
    assert view.endgames_empty.isVisible() and not view.endgame_scroll.isVisible()
    assert "No endgame positions finished yet" in view.endgames_empty.text()


def test_a_set_without_cycles_still_offers_the_endgame_figures(
    view: StatsView, puzzle_set: PuzzleSet, played: None
) -> None:
    view.show_set(puzzle_set)  # no cycle was ever started
    assert view.tabs.isVisible() and view.tabs.currentIndex() == 2
    assert not view.tabs.isTabVisible(0) and not view.tabs.isTabVisible(1)
    assert view.endgame_scroll.isVisible()


def test_a_set_without_cycles_and_without_endgames_keeps_its_empty_message(
    view: StatsView, puzzle_set: PuzzleSet
) -> None:
    view.show_set(puzzle_set)
    assert view.empty_label.isVisible() and not view.tabs.isVisible()


def test_the_tab_follows_new_attempts_and_the_language(
    view: StatsView, puzzle_set: PuzzleSet, store: EventStore, played: None, german: Path
) -> None:
    view.show_set(puzzle_set)
    before = sum(len(rows) for _, rows in shown(view))
    store.record_endgame_attempt("a_krvkb", Role.DEFEND, attempt())
    view.refresh()
    assert sum(len(rows) for _, rows in shown(view)) == before + 1
    assert any(heading == "Class A · 1800\u20131999" for heading, _ in shown(view))
    set_language("de")  # the partial German has none of these texts: English is the fallback
    view.retranslate()
    assert view.tabs.tabText(2) == "Endgames"
    set_language("en")


def test_a_type_no_longer_in_the_catalog_is_shown_under_other(
    view: StatsView, puzzle_set: PuzzleSet, store: EventStore
) -> None:
    store.record_endgame_attempt("retired_type", Role.ATTACK, attempt())
    view.show_set(puzzle_set)
    [(heading, [row])] = shown(view)
    assert heading == "Other" and row[0] == "retired_type"


def test_the_last_practiced_day_uses_the_local_day_of_the_attempt(
    view: StatsView, puzzle_set: PuzzleSet, store: EventStore
) -> None:
    clock = store.clock
    assert isinstance(clock, ManualClock)
    clock.set(datetime(2026, 10, 3, 22, 30, tzinfo=LOCAL))
    store.record_endgame_attempt("unrated_kqvk", Role.ATTACK, attempt())
    view.show_set(puzzle_set)
    [(_, [row])] = shown(view)
    assert "3" in row[11] and "2026" in row[11]


def test_every_catalog_type_has_a_band_heading_text() -> None:
    set_language("en")
    from chess_puzzle_trainer.i18n import tr
    from chess_puzzle_trainer.ui.stats_view import ENDGAME_BAND_KEYS

    assert {e.band for e in load_index()} == set(ENDGAME_BAND_KEYS)
    assert all(tr(key) != key for key in ENDGAME_BAND_KEYS.values())

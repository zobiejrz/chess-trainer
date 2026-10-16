"""The endgame statistics page (SPEC §8, §12.12)."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from pytestqt.qtbot import QtBot

from chess_trainer.clock import ManualClock
from chess_trainer.endgames import Attempt, Role, load_index
from chess_trainer.i18n import set_language
from chess_trainer.settings import SettingsStore
from chess_trainer.stats import EndgameColumn
from chess_trainer.storage import EventStore
from chess_trainer.ui.endgame_stats_view import (
    ENDGAME_COLUMNS,
    EndgameStatsCard,
    EndgameStatsView,
)
from chess_trainer.ui.formatting import format_score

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
def view(qtbot: QtBot, store: EventStore, tmp_path: Path) -> EndgameStatsView:
    widget = EndgameStatsView(store.endgame_stats, SettingsStore(tmp_path / "settings.json"))
    qtbot.addWidget(widget)
    widget.resize(1100, 700)
    widget.show()
    return widget


def shown(view: EndgameStatsView) -> list[tuple[str, list[list[str]]]]:
    """The list as text: each band heading with its cards' cells (name, task, figures)."""
    return [(heading, [card.texts() for card in cards]) for heading, cards in view.cards]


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


def test_the_page_lists_every_type_and_task_grouped_by_band(
    view: EndgameStatsView, played: None
) -> None:
    view.refresh()
    assert view.title_label.text() == "Endgame statistics"
    headings = [band for band, _ in shown(view)]
    assert headings == ["Unrated", "Class E · 1000\u20131199", "Class C · 1400\u20131599"]
    unrated, e_band, c_band = (rows for _, rows in shown(view))
    assert [r[0] for r in unrated] == ["King and queen against king"]
    assert sorted(r[1] for r in e_band) == ["Hold the draw", "Win"]
    assert all(r[0] == "King and pawn against king: the basics" for r in e_band)
    assert [r[0] for r in c_band] == ["Rook and pawn against rook: Lucena and Philidor"]


def test_a_row_shows_the_aggregate_figures(view: EndgameStatsView, played: None) -> None:
    view.refresh()
    [_, (_, e_band), _] = shown(view)
    win = next(r for r in e_band if r[1] == "Win")
    # name, task, attempts, completed, failed, accuracy, learned, avg time, best time, hints,
    # featured, last practiced
    assert win[2:5] == ["2", "2", "0"]
    assert win[5] == format_score(8 / (9 + 1))  # the hint counts as a mistake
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
    view: EndgameStatsView, store: EventStore
) -> None:
    for _ in range(3):
        store.record_endgame_attempt("unrated_kqvk", Role.ATTACK, attempt())
    view.refresh()
    [(_, [row])] = shown(view)
    assert row[5] == "100%" and row[6] == "100%"
    store.record_endgame_attempt("unrated_kqvk", Role.ATTACK, attempt(h1=1))
    view.refresh()
    [(_, [row])] = shown(view)
    assert row[6] != "100%" and row[5] != "100%"


def choose_sort(view: EndgameStatsView, column: EndgameColumn) -> None:
    index = view.sort_combo.findData(column)
    assert index >= 0
    view.sort_combo.activated.emit(index)


def test_choosing_a_sort_orders_each_band_and_the_button_reverses_it(
    view: EndgameStatsView, played: None
) -> None:
    view.refresh()
    assert view.sort == (EndgameColumn.LEARNED, False)  # weakest first by default
    assert view.sort_combo.currentText() == "Learned"
    assert view.order_button.text() == "\u25b2"
    [_, (_, e_band), _] = shown(view)
    assert [r[1] for r in e_band] == ["Hold the draw", "Win"]  # the failing task is weaker
    choose_sort(view, EndgameColumn.ATTEMPTS)
    assert view.sort == (EndgameColumn.ATTEMPTS, True)  # most attempts first
    assert view.order_button.text() == "\u25bc"
    assert [r[1] for r in shown(view)[1][1]] == ["Win", "Hold the draw"]
    view.order_button.click()
    assert view.sort == (EndgameColumn.ATTEMPTS, False)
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
    view: EndgameStatsView, played: None, column: EndgameColumn
) -> None:
    view.refresh()
    choose_sort(view, column)
    assert view.sort[0] is column
    assert view.sort_combo.currentData() is column
    view.sort_by(column, descending=True)
    assert view.sort == (column, True)
    assert view.order_button.text() == "\u25bc"


def test_every_figure_can_be_sorted_by(view: EndgameStatsView, played: None) -> None:
    view.refresh()
    assert [view.sort_combo.itemData(i) for i in range(view.sort_combo.count())] == list(
        ENDGAME_COLUMNS
    )
    for column in ENDGAME_COLUMNS:
        choose_sort(view, column)
        assert view.sort[0] is column


# --- rows wrap instead of scrolling sideways ---------------------------------------------------


def card_of(view: EndgameStatsView) -> EndgameStatsCard:
    card = view.cards[1][1][0]  # the first row of Class E
    assert isinstance(card, EndgameStatsCard)
    return card


def test_the_figures_of_a_row_wrap_onto_more_lines_when_the_window_is_narrow(
    qtbot: QtBot, view: EndgameStatsView, played: None
) -> None:
    view.refresh()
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
    assert not view.list_scroll.horizontalScrollBar().isVisible()
    viewport = view.list_scroll.viewport()
    assert viewport is not None
    for cell in narrow.cells:  # nothing is cut off at the right
        right = cell.mapTo(viewport, cell.rect().topRight()).x()
        assert right <= viewport.width()


def test_there_is_no_horizontal_scrollbar_at_any_width(
    qtbot: QtBot, view: EndgameStatsView, played: None
) -> None:
    view.refresh()
    for width in (1400, 1000, 760, 520, 420):
        view.resize(width, 700)
        qtbot.wait(20)
        assert not view.list_scroll.horizontalScrollBar().isVisible(), width
        assert view.list_scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff


def test_the_figures_keep_their_order_and_captions_when_they_wrap(
    qtbot: QtBot, view: EndgameStatsView, played: None
) -> None:
    view.refresh()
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


def test_the_page_shows_a_message_while_nothing_was_played(
    view: EndgameStatsView,
) -> None:
    view.refresh()
    assert view.empty_label.isVisible() and not view.list_scroll.isVisible()
    assert not view.sort_bar.isVisible()
    assert "No endgame positions finished yet" in view.empty_label.text()


def test_the_page_rereads_the_figures_when_shown(
    qtbot: QtBot, view: EndgameStatsView, store: EventStore
) -> None:
    view.hide()
    store.record_endgame_attempt("unrated_kqvk", Role.ATTACK, attempt())
    view.show()
    assert [row[0] for _, rows in shown(view) for row in rows] == ["King and queen against king"]


def test_the_back_button_asks_for_endgame_training(
    qtbot: QtBot, view: EndgameStatsView, german: Path
) -> None:
    assert view.back_button.text() == "\u2190 Endgame training"
    set_language("de")  # a new language keeps the platform Back shortcut
    set_language("en")
    assert view.back_button.shortcut() == QKeySequence(QKeySequence.StandardKey.Back)
    with qtbot.waitSignal(view.back_requested):
        view.back_button.click()


def test_the_page_follows_new_attempts_and_the_language(
    view: EndgameStatsView, store: EventStore, played: None, german: Path
) -> None:
    view.refresh()
    before = sum(len(rows) for _, rows in shown(view))
    store.record_endgame_attempt("a_krvkb", Role.DEFEND, attempt())
    view.refresh()
    assert sum(len(rows) for _, rows in shown(view)) == before + 1
    assert any(heading == "Class A · 1800\u20131999" for heading, _ in shown(view))
    set_language("de")  # the partial German has none of these texts: English is the fallback
    view.retranslate()
    assert view.title_label.text() == "Endgame statistics"
    set_language("en")


def test_a_type_no_longer_in_the_catalog_is_shown_under_other(
    view: EndgameStatsView, store: EventStore
) -> None:
    store.record_endgame_attempt("retired_type", Role.ATTACK, attempt())
    view.refresh()
    [(heading, [row])] = shown(view)
    assert heading == "Other" and row[0] == "retired_type"


def test_the_last_practiced_day_uses_the_local_day_of_the_attempt(
    view: EndgameStatsView, store: EventStore
) -> None:
    clock = store.clock
    assert isinstance(clock, ManualClock)
    clock.set(datetime(2026, 10, 3, 22, 30, tzinfo=LOCAL))
    store.record_endgame_attempt("unrated_kqvk", Role.ATTACK, attempt())
    view.refresh()
    [(_, [row])] = shown(view)
    assert "3" in row[11] and "2026" in row[11]


def test_every_catalog_type_has_a_band_heading_text() -> None:
    set_language("en")
    from chess_trainer.i18n import tr
    from chess_trainer.ui.endgame_stats_view import ENDGAME_BAND_KEYS

    assert {e.band for e in load_index()} == set(ENDGAME_BAND_KEYS)
    assert all(tr(key) != key for key in ENDGAME_BAND_KEYS.values())

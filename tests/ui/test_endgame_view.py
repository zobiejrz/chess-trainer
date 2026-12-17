"""The endgame page: the Rated endgames section (two rows), with its pool and engine checks in a
worker (src/chess_trainer/ui/endgame_view.py, SPEC §12.14)."""

from __future__ import annotations

import datetime
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QWidget
from pytestqt.qtbot import QtBot

from chess_trainer.clock import ManualClock
from chess_trainer.endgames.pool import Pool, PoolProblem, load_pool
from chess_trainer.engines import EngineProblem, ProblemKind
from chess_trainer.engines.status import MaiaStatus, StockfishStatus, TablebaseStatus
from chess_trainer.settings import SettingsStore
from chess_trainer.storage import (
    AttemptResult,
    EventStore,
    Mode,
    Outcome,
    Reason,
    Target,
)
from chess_trainer.ui.endgame_view import EndgameView, PoolSource, Requirement, rating_text

SMALL_POOL = Path(__file__).resolve().parent.parent / "data" / "endgame_pool" / "small.wpend"
NOW = datetime.datetime(2026, 11, 7, 12, tzinfo=datetime.UTC)
STOCKFISH = StockfishStatus(Path("/usr/bin/stockfish"), "Stockfish 17", True)
MAIA = MaiaStatus(Path("/opt/maia3-uci"), Path("/cache/maia3-5m.pt"))


class Checks:
    """Engine checks that answer at once (or wait for `release`), counting their calls."""

    def __init__(self) -> None:
        self.stockfish: StockfishStatus | EngineProblem = STOCKFISH
        self.maia: MaiaStatus | EngineProblem = MAIA
        self.calls: list[tuple[str | None, str | None]] = []
        self.release = threading.Event()
        self.release.set()
        self.tables = TablebaseStatus(Path("/tb"), 290, 290)

    def check_tables(self, path: str | None) -> TablebaseStatus:
        return self.tables

    def check_stockfish(self, path: str | None) -> StockfishStatus | EngineProblem:
        self.release.wait(5)
        return self.stockfish

    def check_maia(self, path: str | None, judge_threads: int) -> MaiaStatus | EngineProblem:
        self.calls.append((path, None))
        return self.maia


class Harness:
    def __init__(self, qtbot: QtBot, tmp_path: Path) -> None:
        self.qtbot = qtbot
        self.store = EventStore.open(tmp_path / "log.db", ManualClock(NOW))
        self.settings = SettingsStore(None)
        self.checks = Checks()
        self.pool = PoolSource(SMALL_POOL)

    def view(self) -> EndgameView:
        view = EndgameView(
            self.store,
            self.settings,
            self.pool,
            check_stockfish=self.checks.check_stockfish,
            check_maia=self.checks.check_maia,
            check_tables=self.checks.check_tables,
        )
        self.qtbot.addWidget(view)
        view.resize(900, 700)
        view.show()
        return view

    def checked(self, view: EndgameView) -> None:
        self.qtbot.waitUntil(
            lambda: not view.checking and view.maia_result is not None, timeout=5000
        )


@pytest.fixture
def harness(qtbot: QtBot, tmp_path: Path) -> Iterator[Harness]:
    found = Harness(qtbot, tmp_path)
    yield found
    found.store.close()


def visible(widget: QWidget) -> bool:
    return widget.isVisibleTo(widget.window())


def test_the_section_shows_a_rated_row_and_a_practice_row(harness: Harness) -> None:
    view = harness.view()
    harness.checked(view)
    assert view.title_label.text() == "Rated endgames"
    assert view.stats_button.text() == "Statistics"
    card = view.card
    assert card.objectName() == "setTable"
    assert [row.objectName() for row in (card.rated_row, card.practice_row)] == ["setRow"] * 2
    assert card.rated_name.text() == "Endgame rating"
    assert card.practice_name.text() == "Practice at a fixed rating"
    assert card.rated_row.isAncestorOf(view.play_button)
    assert card.rated_row.isAncestorOf(view.mode_buttons[Mode.HARD])
    assert card.practice_row.isAncestorOf(view.practice_spin)
    assert card.practice_row.isAncestorOf(view.practice_button)
    assert card.correct_row is None and card.correct_button is None  # puzzles only (§17.6)
    assert [b.objectName() for b in view.mode_buttons.values()] == ["segment"] * 3
    assert view.play_button.accessibleName() == "Play rated endgames"
    assert view.rated_section.isAncestorOf(view.stats_button)
    assert view.sections.indexOf(view.notice) == 0  # the downloads notice leads the page
    assert view.sections.indexOf(view.rated_section) == 1
    assert view.sections.indexOf(view.pure_section) == 2
    later = QLabel("later")
    view.add_section(later)
    assert view.sections.indexOf(later) == 3


def test_the_rated_row_is_twice_its_natural_height(harness: Harness) -> None:
    view = harness.view()
    harness.checked(view)
    row = view.card.rated_row
    layout = row.layout()
    assert layout is not None
    harness.qtbot.waitUntil(
        lambda: row.height() == 2 * layout.totalHeightForWidth(row.width()), timeout=2000
    )
    assert view.card.practice_row.height() < row.height()


def test_with_both_engines_the_card_offers_play_and_practice(harness: Harness) -> None:
    view = harness.view()
    harness.checked(view)
    assert view.ready and isinstance(view.pool_result, Pool)
    assert view.rating_label.text() == "1000?"
    assert "350" in view.rating_label.toolTip()
    assert view.play_button.isEnabled() and view.practice_button.isEnabled()
    assert not visible(view.notice) and not visible(view.engines_button)
    assert view.practice_spin.value() == 1000
    assert view.mode is Mode.NORMAL
    assert view.mode_buttons[Mode.HARD].toolTip().startswith("Positions 150 above")


def test_play_and_practice_ask_for_the_session(harness: Harness) -> None:
    view = harness.view()
    harness.checked(view)
    asked: list[tuple[object, object]] = []
    view.play_requested.connect(lambda mode, rating: asked.append((mode, rating)))
    view.mode_buttons[Mode.HARDER].click()
    view.play_button.click()
    view.practice_spin.setValue(1612)  # snapped to the 25 grid
    view.practice_button.click()
    assert asked == [(Mode.HARDER, None), (Mode.PRACTICE, 1600)]
    assert view.mode is Mode.HARDER  # kept for the run


def test_while_checking_play_waits(harness: Harness) -> None:
    harness.checks.release.clear()
    view = harness.view()
    harness.qtbot.waitUntil(lambda: isinstance(view.pool_result, Pool), timeout=5000)
    assert view.checking
    assert visible(view.notice)
    assert view.requirements_label.text() == "Checking the downloads endgame training needs…"
    assert view.requirement_rows[Requirement.STOCKFISH][2].text() == "Checking…"
    assert not view.play_button.isEnabled() and not view.practice_button.isEnabled()
    assert view.stats_button.isEnabled()
    harness.checks.release.set()
    harness.checked(view)
    assert view.play_button.isEnabled() and not visible(view.notice)


def test_a_missing_engine_is_named_with_set_up_engines(harness: Harness) -> None:
    harness.checks.maia = EngineProblem(ProblemKind.NOT_FOUND, "maia3-uci is not on PATH")
    view = harness.view()
    harness.checked(view)
    assert view.requirements_label.text() == (
        "Endgame training needs three downloads (2 of 3 ready)"
    )
    mark, name, state = view.requirement_rows[Requirement.MAIA]
    assert (mark.text(), name.text()) == ("✗", "Maia-3")
    assert "Maia-3 was not found" in state.text()
    assert view.requirement_rows[Requirement.STOCKFISH][0].text() == "✓"
    assert view.requirement_rows[Requirement.STOCKFISH][2].text() == "Stockfish 17 found"
    assert visible(view.engines_button) and not view.play_button.isEnabled()
    assert not view.practice_button.isEnabled()
    assert view.stats_button.isEnabled()
    with harness.qtbot.waitSignal(view.engines_requested):
        view.engines_button.click()


def test_changing_the_engine_settings_checks_again(harness: Harness) -> None:
    harness.checks.maia = EngineProblem(ProblemKind.NOT_FOUND, "maia3-uci is not on PATH")
    view = harness.view()
    harness.checked(view)
    assert not view.ready
    harness.checks.maia = MAIA
    harness.settings.update(maia_path="/opt/maia3-uci")
    harness.checked(view)
    assert view.ready
    assert [path for path, _ in harness.checks.calls] == [None, "/opt/maia3-uci"]
    harness.settings.update(sound_volume=50)  # not an engine setting: no new check
    harness.checked(view)
    assert len(harness.checks.calls) == 2


def test_a_missing_engine_is_checked_again_when_the_page_shows_or_the_app_is_active(
    harness: Harness,
) -> None:
    harness.checks.stockfish = EngineProblem(ProblemKind.NOT_FOUND, "stockfish is not on PATH")
    harness.checks.tables = TablebaseStatus(Path("/tb"), 212, 290)
    view = harness.view()
    harness.checked(view)
    assert not view.ready and view.engine_missing
    view.hide()
    view.show()  # the user left the page and came back, nothing installed
    harness.checked(view)
    assert len(harness.checks.calls) == 2 and not view.ready
    # installed in a terminal and the tables copied in, the page shown all along
    harness.checks.stockfish = STOCKFISH
    harness.checks.tables = TablebaseStatus(Path("/tb"), 290, 290)
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    harness.checked(view)
    assert view.ready and len(harness.checks.calls) == 3
    view.hide()
    view.show()  # nothing missing: no new check
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    harness.checked(view)
    assert len(harness.checks.calls) == 3


def test_a_pool_that_does_not_read_asks_to_reinstall(harness: Harness, tmp_path: Path) -> None:
    harness.pool = PoolSource(tmp_path / "pool.wpend")  # not built yet
    view = harness.view()
    harness.checked(view)
    assert isinstance(view.pool_result, PoolProblem)
    text = view.status_label.text()
    assert text.startswith("Rated endgames are unavailable") and "reinstall" in text
    assert not view.play_button.isEnabled() and not visible(view.engines_button)
    assert not any(button.isEnabled() for button in view.mode_buttons.values())
    assert view.stats_button.isEnabled()


def test_the_rating_follows_the_attempts(harness: Harness) -> None:
    view = harness.view()
    harness.checked(view)
    pool = load_pool(SMALL_POOL)
    assert isinstance(pool, Pool)
    for index in range(12):
        harness.store.record_endgame_attempt(
            AttemptResult(
                position_id=pool.position_id(index),
                target=Target.WIN,
                orientation=0,
                seed=index,
                mode=Mode.NORMAL,
                outcome=Outcome.SUCCESS,
                reason=Reason.CHANCE,
                position_rating=1400,
                user_rating=1000,
                user_moves=5,
                duration_ms=1000,
                threshold=85,
            )
        )
    view.refresh()
    assert view.rating.shown > 1000
    assert view.rating_label.text() == rating_text(view.rating)
    assert view.practice_spin.value() % 25 == 0 and view.practice_spin.value() > 1000


def record(harness: Harness, mode: Mode, success: bool, seed: int = 0) -> None:
    pool = load_pool(SMALL_POOL)
    assert isinstance(pool, Pool)
    harness.store.record_endgame_attempt(
        AttemptResult(
            position_id=pool.position_id(0),
            target=Target.WIN,
            orientation=0,
            seed=seed,
            mode=mode,
            outcome=Outcome.SUCCESS if success else Outcome.FAILURE,
            reason=Reason.CHANCE if success else Reason.MISTAKE,
            position_rating=1000,
            user_rating=1000,
            user_moves=5,
            duration_ms=1000,
            threshold=85,
        )
    )


def test_the_card_shows_the_rated_streak_once_there_is_one(harness: Harness) -> None:
    """§12.14, §5.5: rated successes in a row; practice and retries count for neither."""
    view = harness.view()
    harness.checked(view)
    assert not visible(view.streak_label)  # no streak yet
    record(harness, Mode.PRACTICE, True)
    view.refresh()
    assert not visible(view.streak_label)
    record(harness, Mode.NORMAL, True)
    record(harness, Mode.HARD, True)
    record(harness, Mode.RETRY, False)
    view.refresh()
    assert visible(view.streak_label) and view.streak_label.text() == "Streak 2 · best 2"
    assert view.streak_label.toolTip().startswith("Rated endgames won or held in a row")
    record(harness, Mode.HARDER, False)
    view.refresh()
    assert view.streak_label.text() == "Streak 0 · best 2"


def test_statistics_is_always_offered(harness: Harness) -> None:
    view = harness.view()
    with harness.qtbot.waitSignal(view.stats_requested):
        view.stats_button.click()
    harness.checked(view)


def test_disabled_play_buttons_ask_for_nothing(harness: Harness) -> None:
    harness.checks.stockfish = EngineProblem(ProblemKind.NOT_FOUND, "stockfish is not on PATH")
    view = harness.view()
    harness.checked(view)
    asked: list[tuple[object, object]] = []
    view.play_requested.connect(lambda mode, rating: asked.append((mode, rating)))
    view.play()
    view.practice()
    assert asked == []


def test_missing_tables_block_the_whole_page_and_show_progress(harness: Harness) -> None:
    harness.checks.tables = TablebaseStatus(Path("/tb"), 212, 290)
    view = harness.view()
    harness.checked(view)
    assert visible(view.notice)
    assert view.requirements_label.text() == (
        "Endgame training needs three downloads (2 of 3 ready)"
    )
    mark, _name, state = view.requirement_rows[Requirement.TABLES]
    assert (mark.text(), state.text()) == ("✗", "212 of 290 files")
    assert not view.play_button.isEnabled() and not view.practice_button.isEnabled()
    cards = view.pure_section.cards
    assert cards and not any(card.play_button.isEnabled() for card in cards)
    assert cards[0].play_button.toolTip().startswith("Needs the downloads")
    # the download finishes in the Engines tab while the page stays shown behind the dialog
    harness.checks.tables = TablebaseStatus(Path("/tb"), 290, 290)
    view.recount_tables()
    assert not visible(view.notice)
    assert view.play_button.isEnabled()
    assert all(card.play_button.isEnabled() for card in cards)
    assert view.requirement_rows[Requirement.TABLES][2].text() == "All 290 files"


def test_pure_endgames_need_the_downloads_but_not_the_pool(
    harness: Harness, tmp_path: Path
) -> None:
    harness.pool = PoolSource(tmp_path / "pool.wpend")  # rated endgames cannot be played
    view = harness.view()
    harness.checked(view)
    assert not view.play_button.isEnabled()
    assert all(card.play_button.isEnabled() for card in view.pure_section.cards)
    assert not visible(view.requirements)  # the downloads are fine: only the pool's problem

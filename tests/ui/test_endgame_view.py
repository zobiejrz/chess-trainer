"""The endgame page: the Rated endgames section (two rows), with its pool and engine checks in a
worker (src/chess_trainer/ui/endgame_view.py, SPEC §12.14)."""

from __future__ import annotations

import datetime
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QLabel, QWidget
from pytestqt.qtbot import QtBot

from chess_trainer.clock import ManualClock
from chess_trainer.endgames.pool import Pool, PoolProblem, load_pool
from chess_trainer.engines import EngineProblem, ProblemKind
from chess_trainer.engines.status import MaiaStatus, StockfishStatus
from chess_trainer.settings import SettingsStore
from chess_trainer.storage import (
    AttemptResult,
    EventStore,
    Mode,
    Outcome,
    Reason,
    Target,
)
from chess_trainer.ui.endgame_view import EndgameView, PoolSource, rating_text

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
    assert [b.objectName() for b in view.mode_buttons.values()] == ["segment"] * 3
    assert view.play_button.accessibleName() == "Play rated endgames"
    assert view.rated_section.isAncestorOf(view.stats_button)
    assert view.sections.indexOf(view.rated_section) == 0
    later = QLabel("later")
    view.add_section(later)
    assert view.sections.indexOf(later) == 1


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
    assert view.status_label.text() == "Checking the engines…"
    assert not view.play_button.isEnabled() and not view.practice_button.isEnabled()
    assert view.stats_button.isEnabled()
    harness.checks.release.set()
    harness.checked(view)
    assert view.play_button.isEnabled() and not visible(view.notice)


def test_a_missing_engine_is_named_with_set_up_engines(harness: Harness) -> None:
    harness.checks.maia = EngineProblem(ProblemKind.NOT_FOUND, "maia3-uci is not on PATH")
    view = harness.view()
    harness.checked(view)
    text = view.status_label.text()
    assert "need Stockfish and Maia-3" in text and "Maia-3 was not found" in text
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

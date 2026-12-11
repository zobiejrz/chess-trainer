"""The endgame statistics page (src/chess_trainer/ui/endgame_stats_view.py, SPEC §12.16)."""

from __future__ import annotations

import datetime
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QLabel, QWidget
from pytestqt.qtbot import QtBot

from chess_trainer.clock import ManualClock
from chess_trainer.endgames.pool import Pool, load_pool
from chess_trainer.settings import SettingsStore
from chess_trainer.storage import (
    AttemptResult,
    EndgameAttempt,
    EventStore,
    Mode,
    Outcome,
    Reason,
    Target,
)
from chess_trainer.ui.endgame_stats_view import EndgameStatsView, RatingChart
from chess_trainer.ui.endgame_view import PoolSource

SMALL_POOL = Path(__file__).resolve().parent.parent / "data" / "endgame_pool" / "small.wpend"
START = datetime.datetime(2026, 11, 1, 12, tzinfo=datetime.UTC)


class Harness:
    def __init__(self, qtbot: QtBot, tmp_path: Path) -> None:
        self.qtbot = qtbot
        self.clock = ManualClock(START)
        self.store = EventStore.open(tmp_path / "log.db", self.clock)
        self.settings = SettingsStore(None)
        pool = load_pool(SMALL_POOL)
        assert isinstance(pool, Pool)
        self.pool = pool

    def record(
        self, index: int, mode: Mode, outcome: Outcome, *, days: int = 0, rating: int = 1000
    ) -> None:
        self.clock.set(START + datetime.timedelta(days=days))
        success = outcome is Outcome.SUCCESS
        self.store.record_endgame_attempt(
            AttemptResult(
                position_id=self.pool.position_id(index),
                target=Target.WIN if self.pool.task(index).target.value == 0 else Target.DRAW,
                orientation=1,
                seed=index,
                mode=mode,
                outcome=outcome,
                reason=Reason.CHANCE if success else Reason.MISTAKE,
                position_rating=rating,
                user_rating=1000,
                user_moves=6,
                duration_ms=20_000,
                threshold=85,
            )
        )

    def view(self, pool: PoolSource | None = None) -> EndgameStatsView:
        view = EndgameStatsView(
            self.store, self.settings, pool or PoolSource(SMALL_POOL), clock=self.clock
        )
        self.qtbot.addWidget(view)
        view.resize(900, 800)
        view.show()
        return view


@pytest.fixture
def harness(qtbot: QtBot, tmp_path: Path) -> Iterator[Harness]:
    found = Harness(qtbot, tmp_path)
    yield found
    found.store.close()


def texts(widget: QWidget) -> list[str]:
    return [label.text() for label in widget.findChildren(QLabel) if label.text()]


def test_before_any_attempt_it_says_so(harness: Harness) -> None:
    view = harness.view()
    assert view.empty_label.isVisible()
    assert view.empty_label.text() == "No endgames played yet."
    assert not view.rating_card.isVisible() and not view.recent_card.isVisible()


def test_the_figures_tables_and_recent_attempts(harness: Harness) -> None:
    harness.record(0, Mode.NORMAL, Outcome.SUCCESS, days=0)
    harness.record(1, Mode.HARD, Outcome.FAILURE, days=1, rating=1200)
    harness.record(2, Mode.PRACTICE, Outcome.SUCCESS, days=1)
    harness.record(0, Mode.RETRY, Outcome.FAILURE, days=2)
    view = harness.view()
    stats = view.stats
    assert stats is not None and not stats.empty
    assert not view.empty_label.isVisible()
    rating = texts(view.rating_card)
    assert "Rated attempts" in rating and "2" in rating and "50%" in rating
    assert any("± " in t and t.endswith(str(round(stats.rating.rd))) for t in rating)
    assert "Streak" in rating and "0 · best 1" in rating  # Normal won, Hard lost (§5.5)
    streak = next(
        label for label in view.rating_card.findChildren(QLabel) if label.text() == "0 · best 1"
    )
    assert streak.toolTip().startswith("Rated endgames won or held in a row")
    modes = texts(view.mode_card)
    for name in ("Normal", "Hard", "Harder", "Practice", "Retry"):
        assert name in modes
    assert "1200" in modes  # Hard's average position rating
    assert "Win" in texts(view.target_card) or "Draw" in texts(view.target_card)
    recent = texts(view.recent_card)
    assert recent.count("Failure: mistake") == 2 and recent.count("Success: chance reached") == 2
    assert len(view.retry_buttons) == 4
    assert view.retry_buttons[0][1].mode is Mode.RETRY  # newest first
    assert len(view.chart.points) == 2  # two days with rated attempts


def test_a_new_best_streak_says_so(harness: Harness) -> None:
    for index, outcome in enumerate((Outcome.SUCCESS, Outcome.FAILURE, Outcome.SUCCESS)):
        harness.record(index, Mode.NORMAL, outcome)
    harness.record(0, Mode.HARDER, Outcome.SUCCESS)
    view = harness.view()
    assert "2 · new best!" in texts(view.rating_card)


def test_retry_asks_for_the_attempt(harness: Harness) -> None:
    harness.record(3, Mode.NORMAL, Outcome.FAILURE)
    view = harness.view()
    asked: list[EndgameAttempt] = []
    view.retry_requested.connect(asked.append)
    button, attempt = view.retry_buttons[0]
    button.click()
    assert asked == [attempt] and attempt.position_id == harness.pool.position_id(3)


def test_without_the_pool_there_is_no_retry(harness: Harness, tmp_path: Path) -> None:
    harness.record(3, Mode.NORMAL, Outcome.FAILURE)
    view = harness.view(PoolSource(tmp_path / "missing.wpend"))
    assert view.retry_buttons == []
    assert "Failure: mistake" in texts(view.recent_card)


def test_the_page_is_read_again_when_shown(harness: Harness) -> None:
    view = harness.view()
    assert view.stats is not None and view.stats.empty
    harness.record(0, Mode.NORMAL, Outcome.SUCCESS)
    view.hide()
    view.show()
    assert view.stats is not None and not view.stats.empty


def test_the_chart_paints_a_band_around_the_line(harness: Harness, qtbot: QtBot) -> None:
    for day in range(5):
        harness.record(day, Mode.NORMAL, Outcome.SUCCESS if day % 2 else Outcome.FAILURE, days=day)
    view = harness.view()
    chart: RatingChart = view.chart
    low, high, ticks = chart.value_range()
    assert low <= min(p.rating - p.rd for p in chart.points)
    assert high >= max(p.rating + p.rd for p in chart.points)
    assert ticks == sorted(ticks)
    chart.grab()
    empty = RatingChart()
    qtbot.addWidget(empty)
    empty.grab()  # "No rated attempts yet"

"""The rated-endgames session view (src/chess_trainer/ui/endgame_session_view.py, SPEC §12.15).

Engines are the fakes of `tests/engines/fakes.py`, on the view's real worker thread; the pool is a
tiny one written here, so the position (and its target) is known.
"""

from __future__ import annotations

import datetime
import random
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
import shiboken6
from fakes import FakeJudge, FakeMaiaLauncher
from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QThread
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from chess_trainer import chesscore
from chess_trainer.analysis import Opened
from chess_trainer.clock import ManualClock
from chess_trainer.endgames.attempt import Phase
from chess_trainer.endgames.pool import PoolPosition, PoolProblem, Target, Task, dumps
from chess_trainer.endgames.turn import SessionEngines
from chess_trainer.engines import EngineProblem, Evaluation, ProblemKind
from chess_trainer.pieceset import scan_piece_sets
from chess_trainer.settings import Settings, SettingsStore
from chess_trainer.storage import EventStore, Mode, Outcome, Reason
from chess_trainer.ui.annotations import AnnotationColor
from chess_trainer.ui.endgame_session_view import (
    ChanceMeter,
    EndgameSessionView,
    Page,
    format_change,
    format_score,
)
from chess_trainer.ui.endgame_view import PoolSource
from chess_trainer.ui.sound import Sound, SoundService

M = chesscore.Move.from_uci
KQK = "k7/8/1K6/8/8/8/8/6Q1 w - - 0 1"
"""White to play and win (Qg8# is mate in one)."""
KPK = "8/8/8/4k3/8/8/4P3/4K3 w - - 0 1"
"""White to play and hold the draw (here: anything holds)."""
WIN_RATING, DRAW_RATING = 1000, 2000
INSTANT = Settings(animation_ms=0, opponent_reply_delay_ms=0, wrong_move_display_ms=0)
NOW = datetime.datetime(2026, 11, 7, 12, tzinfo=datetime.UTC)


def write_pool(path: Path, *positions: tuple[str, Target, int]) -> Path:
    records = [
        PoolPosition(chesscore.Board(fen), Task(target, chesscore.WHITE), rating, "Q8ku5wgM", 40)
        for fen, target, rating in positions
    ]
    path.write_bytes(
        dumps({"license": "CC0-1.0"}, records, band_floor=600, band_width=100, band_count=20)
    )
    return path


class FirstChoice(random.Random):
    """Chooses the first item: orientation 0, so the user plays White as stored."""

    def choice(self, seq: Sequence[Any]) -> Any:  # type: ignore[override]
        return seq[0]


class UserView:
    """A judge's evaluations given from White's (the user's) view: `score` centipawns, or
    `mate` moves to mate for White."""

    def __init__(self) -> None:
        self.score = 0
        self.mate: int | None = None

    def __call__(self, board: chesscore.Board) -> Evaluation:
        sign = 1 if board.turn == chesscore.WHITE else -1
        best = min(board.legal_moves, key=lambda m: m.uci())
        if self.mate is not None:
            return Evaluation(mate=sign * self.mate, best=best)
        return Evaluation(cp=sign * self.score, best=best)


class Recorder:
    def __init__(self) -> None:
        self.played: list[Sound] = []

    def play(self, sound: Sound, gain: float = 1.0) -> None:
        self.played.append(sound)


class Harness:
    def __init__(self, qtbot: QtBot, tmp_path: Path) -> None:
        self.qtbot = qtbot
        self.pool_path = write_pool(
            tmp_path / "pool.wpend", (KQK, Target.WIN, WIN_RATING), (KPK, Target.DRAW, DRAW_RATING)
        )
        self.store = EventStore.open(tmp_path / "log.db", ManualClock(NOW))
        self.settings = SettingsStore(None, INSTANT)
        self.judge_view = UserView()
        self.judge_problem: EngineProblem | None = None
        self.launcher = FakeMaiaLauncher()
        self.started: list[SessionEngines] = []
        self.sounds = Recorder()

    def engines(self, _settings: Settings) -> SessionEngines | EngineProblem:
        judge = FakeJudge(self.judge_view, problem=self.judge_problem)
        engines = SessionEngines(judge, self.launcher)
        self.started.append(engines)
        return engines

    def view(self, pool: PoolSource | None = None) -> EndgameSessionView:
        sound = SoundService(lambda: self.settings.current, self.sounds)
        view = EndgameSessionView(
            self.store,
            pool or PoolSource(self.pool_path),
            self.engines,
            self.settings,
            sound,
            scan_piece_sets(None),
            clock=ManualClock(NOW),
            rng=FirstChoice(7),
            monotonic_ms=lambda: 0,
        )
        self.qtbot.addWidget(view)
        view.resize(1000, 640)
        view.show()
        return view


@pytest.fixture
def harness(qtbot: QtBot, tmp_path: Path) -> Iterator[Harness]:
    found = Harness(qtbot, tmp_path)
    yield found
    found.store.close()


def click(view: EndgameSessionView, square: chesscore.Square) -> None:
    board = view.board
    pos = QPointF(board.square_rect(square).center())
    for kind, buttons in (
        (QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
        (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton),
    ):
        event = QMouseEvent(
            kind,
            pos,
            board.mapToGlobal(pos),
            Qt.MouseButton.LeftButton,
            buttons,
            Qt.KeyboardModifier(0),
        )
        QApplication.sendEvent(board, event)


def play(view: EndgameSessionView, uci: str) -> None:
    move = M(uci)
    click(view, move.from_square)
    click(view, move.to_square)


def users_turn(qtbot: QtBot, view: EndgameSessionView) -> None:
    def ready() -> bool:
        attempt = view.attempt
        return attempt is not None and attempt.phase in (Phase.USER_TO_MOVE, Phase.GAME_OVER)

    qtbot.waitUntil(ready, timeout=5000)


def page(view: EndgameSessionView) -> Page:
    return list(Page)[view.pages.currentIndex()]


def start(
    harness: Harness, mode: Mode = Mode.PRACTICE, rating: int | None = WIN_RATING
) -> EndgameSessionView:
    view = harness.view()
    view.start(mode, rating)
    users_turn(harness.qtbot, view)
    return view


# --- formats ---------------------------------------------------------------------------------


def test_rating_changes_and_scores_are_formatted_for_the_panel() -> None:
    from chess_trainer.endgames.judge import Check

    assert [format_change(c) for c in (18, -5, 0)] == ["+18", "-5", "±0"]
    assert format_score(Check(40)) == "+0.4"
    assert format_score(Check(-250)) == "-2.5"
    assert format_score(Check(99_997, mate=3)) == "#2"
    assert format_score(Check(-99_996, mate=-4)) == "#-2"
    assert format_score(Check(100_000, tb=__import__("chess_trainer").tablebase.Result.WIN)) is None


def test_the_chance_meter_shows_a_dash_before_the_first_reading(qtbot: QtBot) -> None:
    meter = ChanceMeter()
    qtbot.addWidget(meter)
    meter.set_values(None, 85)
    assert meter.text() == "—"
    meter.set_values(912, 85)
    assert meter.text() == "91%"
    assert "85%" in meter.toolTip()
    meter.grab()  # paints without errors


# --- an attempt ------------------------------------------------------------------------------


def test_a_position_shows_its_task_rating_and_waits_for_the_users_move(harness: Harness) -> None:
    view = start(harness)
    assert page(view) is Page.PLAY
    assert view.mode_label.text() == "Practice · 1000"
    assert view.task_label.text() == "White to play and win"
    assert view.rating_label.text() == "Position rated 1000"
    assert view.chance_meter.text() == "—"
    assert view.status_label.text() == "Your move"
    assert not view.held_label.isVisible()
    assert view.board.is_interactive()
    assert view.board.orientation() == chesscore.WHITE
    assert harness.launcher.seeds == [view.attempt.serving.seed]  # type: ignore[union-attr]


def test_a_mate_shown_completes_and_next_records_the_success(harness: Harness) -> None:
    harness.judge_view.mate = 3
    view = start(harness)
    play(view, "g1g2")
    users_turn(harness.qtbot, view)
    attempt = view.attempt
    assert attempt is not None and attempt.completed is Reason.MATE
    assert view.status_label.text() == "Complete — press Next, or play on"
    assert view.next_button.isEnabled()
    assert harness.store.endgame_attempts() == []  # not decided until Next
    with harness.qtbot.waitSignal(view.recorded):
        view.next_button.click()
    (row,) = harness.store.endgame_attempts()
    assert (row.mode, row.outcome, row.reason, row.rated) == (
        Mode.PRACTICE,
        Outcome.SUCCESS,
        Reason.MATE,
        False,
    )
    assert row.position_rating == WIN_RATING and row.user_rating == WIN_RATING
    users_turn(harness.qtbot, view)  # the next position (the only one near 1000 again)
    assert view.result_label.text() == "Last position: Success: mate found"
    # the warm spare was started with the next attempt's seed and taken
    assert harness.launcher.seeds[-1] == view.attempt.serving.seed  # type: ignore[union-attr]


def test_a_rated_attempt_shows_the_new_rating_and_its_change(harness: Harness) -> None:
    view = start(harness, Mode.NORMAL, None)
    assert view.mode_label.text() == "Rated · Normal"
    play(view, "g1g8")  # mate: the game ends with the target result
    attempt = view.attempt
    assert attempt is not None and attempt.phase is Phase.GAME_OVER
    (row,) = harness.store.endgame_attempts()
    assert (row.outcome, row.reason, row.rated) == (Outcome.SUCCESS, Reason.GAME_END, True)
    assert view.status_label.text() == "Checkmate"
    assert view.result_label.text().startswith("Success: game over · 1")
    assert "(+" in view.result_label.text()
    assert Sound.SOLVED in harness.sounds.played


def test_a_rated_session_shows_the_rated_streak(harness: Harness) -> None:
    """§12.15, §5.5: the streak line in the rated modes, read from the log; practice hides it."""
    view = start(harness, Mode.NORMAL, None)
    streak = view.streak_label
    assert streak.isVisibleTo(view) and streak.text() == "Streak 0 · best 0"
    assert streak.toolTip().startswith("Rated endgames won or held in a row")
    play(view, "g1g8")  # mate: a rated success
    assert streak.text() == "Streak 1 · best 1"
    view.start(Mode.PRACTICE, WIN_RATING)
    users_turn(harness.qtbot, view)
    assert not streak.isVisibleTo(view)
    view.hint_button.click()  # a practice failure: the streak is untouched
    view.start(Mode.HARD, None)
    users_turn(harness.qtbot, view)
    assert streak.isVisibleTo(view) and streak.text() == "Streak 1 · best 1"
    view.hint_button.click()  # fails the rated attempt
    assert streak.text() == "Streak 0 · best 1"
    assert [(r.mode, r.outcome) for r in harness.store.endgame_attempts()] == [
        (Mode.NORMAL, Outcome.SUCCESS),
        (Mode.PRACTICE, Outcome.FAILURE),
        (Mode.HARD, Outcome.FAILURE),
    ]


def test_a_draw_target_shows_held_moves_and_completes_on_the_chance(harness: Harness) -> None:
    view = start(harness, Mode.PRACTICE, DRAW_RATING)
    assert view.task_label.text() == "White to play and hold the draw"
    assert view.held_label.isVisible() and view.held_label.text() == "Held 0 of 10"
    play(view, "e1d1")
    users_turn(harness.qtbot, view)
    attempt = view.attempt
    assert attempt is not None and attempt.completed is Reason.CHANCE
    assert view.chance_meter.text() == "100%"
    assert view.held_label.text() == "Held 1 of 10"


def test_a_mistake_fails_the_attempt_and_offers_take_back(harness: Harness) -> None:
    harness.judge_view.score = 300
    view = start(harness)
    harness.judge_view.score = -300  # the move throws the win away
    play(view, "g1g7")
    users_turn(harness.qtbot, view)
    attempt = view.attempt
    assert attempt is not None and attempt.failed
    assert view.status_label.text() == "Mistake: that move gives up the win (-3.0)"
    (row,) = harness.store.endgame_attempts()
    assert (row.outcome, row.reason) == (Outcome.FAILURE, Reason.MISTAKE)
    assert view.take_back_button.isVisible() and view.take_back_button.isEnabled()
    assert view.result_label.text() == "Failure: mistake"
    harness.judge_view.score = 300
    view.take_back_button.click()
    assert view.board.board().fen() == KQK
    assert view.status_label.text() == "Failed — you can keep playing (unrated)"
    assert len(harness.store.endgame_attempts()) == 1  # nothing more is recorded


def test_a_hint_fails_the_attempt_then_shows_the_move(harness: Harness) -> None:
    view = start(harness)
    view.hint_button.click()
    (row,) = harness.store.endgame_attempts()
    assert (row.outcome, row.reason) == (Outcome.FAILURE, Reason.HINT)
    best = min(chesscore.Board(KQK).legal_moves, key=lambda m: m.uci())
    annotations = view.board.annotations()
    assert annotations.highlights == {best.from_square: AnnotationColor.YELLOW}
    view.hint_button.click()
    assert (best.from_square, best.to_square) in annotations.arrows
    assert not view.hint_button.isEnabled()
    assert len(harness.store.endgame_attempts()) == 1


def test_leaving_records_a_completed_attempt_but_not_an_open_one(harness: Harness) -> None:
    view = start(harness)
    with harness.qtbot.waitSignal(view.back_requested):
        view.back_button.click()
    assert harness.store.endgame_attempts() == []  # left before completion
    assert harness.started[0].judge.engine.closed  # type: ignore[attr-defined]
    harness.judge_view.mate = 3
    view.start(Mode.PRACTICE, WIN_RATING)
    users_turn(harness.qtbot, view)
    play(view, "g1g2")
    users_turn(harness.qtbot, view)
    view.shutdown()  # another page, or the window closing
    (row,) = harness.store.endgame_attempts()
    assert (row.outcome, row.reason) == (Outcome.SUCCESS, Reason.MATE)


def test_each_session_frees_its_worker(harness: Harness) -> None:
    """A stopped worker thread, its worker and its request signals are freed: session after
    session leaves nothing behind on the view."""
    view = harness.view()
    workers: list[QObject] = []
    for _ in range(3):
        view.start(Mode.PRACTICE, WIN_RATING)
        users_turn(harness.qtbot, view)
        assert view._thread is not None
        workers.append(view._thread.worker)
        view.shutdown()
    harness.qtbot.waitUntil(lambda: not view.findChildren(QThread))
    assert not [child for child in view.children() if type(child).__name__ == "_Requests"]
    assert not any(shiboken6.isValid(worker) for worker in workers)


def test_retry_replays_the_position_with_its_seed(harness: Harness) -> None:
    view = start(harness)
    first = view.attempt
    assert first is not None
    view.retry_button.click()
    users_turn(harness.qtbot, view)
    again = view.attempt
    assert again is not None and again is not first
    assert again.serving.mode is Mode.RETRY and again.serving.seed == first.serving.seed
    assert view.mode_label.text() == "Retry"
    assert harness.launcher.seeds[-1] == first.serving.seed


def test_a_retry_from_the_statistics_returns_there(harness: Harness) -> None:
    harness.judge_view.mate = 3
    view = start(harness)
    play(view, "g1g8")
    (row,) = harness.store.endgame_attempts()
    view.set_back(from_stats=True)
    view.start_retry(row)
    users_turn(harness.qtbot, view)
    assert view.attempt is not None and view.attempt.serving.mode is Mode.RETRY
    assert view.back_button.text() == "← Endgame statistics"
    play(view, "g1g2")
    users_turn(harness.qtbot, view)
    with harness.qtbot.waitSignal(view.back_requested):
        view.next_button.click()  # Next returns to the statistics
    rows = harness.store.endgame_attempts()
    assert [r.mode for r in rows] == [Mode.PRACTICE, Mode.RETRY]


def test_open_in_analysis_board_names_the_lichess_game(harness: Harness) -> None:
    harness.judge_view.mate = 3
    view = start(harness)
    play(view, "g1g2")
    users_turn(harness.qtbot, view)
    found: list[Opened] = []
    view.analysis_requested.connect(found.append)
    view.analysis_button.click()
    (opened,) = found
    assert opened.game.headers["Site"] == "https://lichess.org/Q8ku5wgM"
    assert opened.game.headers["Event"] == "Rated endgame"
    assert opened.name == "Endgame 1000"
    assert len(opened.node) == 2 and opened.orientation == chesscore.WHITE


# --- failures --------------------------------------------------------------------------------


def test_an_engine_failure_ends_in_an_error_page_unrecorded(harness: Harness) -> None:
    harness.judge_problem = EngineProblem(ProblemKind.CRASHED, "segfault")
    view = harness.view()
    view.start(Mode.NORMAL)
    harness.qtbot.waitUntil(lambda: page(view) is Page.ERROR, timeout=5000)
    assert "An engine stopped working (segfault)" in view.error_text.text()
    assert view.error_engines_button.isVisible()
    assert harness.store.endgame_attempts() == []
    with harness.qtbot.waitSignal(view.engines_requested):
        view.error_engines_button.click()
    with harness.qtbot.waitSignal(view.back_requested):
        view.error_back_button.click()


def test_engines_that_do_not_start_end_in_an_error_page(harness: Harness) -> None:
    def no_engines(_settings: Settings) -> EngineProblem:
        return EngineProblem(ProblemKind.NOT_FOUND, "stockfish is not on PATH")

    view = harness.view()
    view._engine_factory = no_engines
    view.start(Mode.NORMAL)
    harness.qtbot.waitUntil(lambda: page(view) is Page.ERROR, timeout=5000)
    assert "was not found" in view.error_text.text()


def test_an_unreadable_pool_ends_in_an_error_page(harness: Harness, tmp_path: Path) -> None:
    def broken(path: Path) -> PoolProblem:
        return PoolProblem(path, "bad magic")

    view = harness.view(PoolSource(tmp_path / "missing.wpend", broken))
    view.start(Mode.NORMAL)
    assert page(view) is Page.ERROR
    assert "bad magic" in view.error_text.text() and "reinstall" in view.error_text.text()
    assert not view.error_engines_button.isVisible()
    assert harness.started == []


def test_a_result_of_an_earlier_attempt_is_dropped(harness: Harness) -> None:
    view = start(harness)
    attempt = view.attempt
    assert attempt is not None
    view._on_turn_done(view._token - 1, EngineProblem(ProblemKind.CRASHED, "late"))
    assert page(view) is Page.PLAY and view.attempt is attempt

import dataclasses
import random
import shutil
import sqlite3
import uuid
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt, QTimer
from PySide6.QtGui import QKeyEvent, QKeySequence, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
from pytestqt.qtbot import QtBot

from chess_trainer import chesscore
from chess_trainer.analysis import Opened
from chess_trainer.clock import ManualClock
from chess_trainer.mistakes import CorrectionPlay
from chess_trainer.pieceset import scan_piece_sets
from chess_trainer.pieceset.folder import bundled_pieces_root
from chess_trainer.rated_puzzles import Pool, RatedPlay
from chess_trainer.scheduling import CustomStrategy, CycleManager, Plan
from chess_trainer.setfile import PuzzleSet, Section
from chess_trainer.settings import Autoplay, AutoplayKind, BoardColours, Settings, SettingsStore
from chess_trainer.solving import (
    DailyGoal,
    FreePlay,
    ReviewSession,
    SolvePhase,
    Trainer,
    TrainingStatus,
)
from chess_trainer.storage import (
    ArchiveReason,
    EventStore,
    EventType,
    MistakeKind,
    MistakeMode,
    Mode,
    PuzzleReason,
    queries,
)
from chess_trainer.ui.annotations import AnnotationColor
from chess_trainer.ui.board import SquareMark
from chess_trainer.ui.formatting import format_elapsed
from chess_trainer.ui.goal_dialog import GoalChoice, GoalDialog
from chess_trainer.ui.solving_view import SolvingView
from chess_trainer.ui.sound import Sound, SoundService

M = chesscore.Move.from_uci
INSTANT = Settings(
    animation_ms=0,
    setup_move_delay_ms=0,
    opponent_reply_delay_ms=0,
    wrong_move_display_ms=0,
    autoplay_puzzles=Autoplay.OFF,
    autoplay_openings=Autoplay.OFF,
)
"""Every step happens synchronously, so tests need no waiting."""


class Recorder:
    def __init__(self) -> None:
        self.played: list[Sound] = []

    def play(self, sound: Sound, gain: float = 1.0) -> None:
        self.played.append(sound)


@pytest.fixture
def settings() -> SettingsStore:
    return SettingsStore(None, INSTANT)


@pytest.fixture
def sounds() -> Recorder:
    return Recorder()


class Popup:
    """Stands in for the daily-goal popup: records each goal and gives `answer`."""

    def __init__(self) -> None:
        self.answer = GoalChoice.KEEP_GOING
        self.shown: list[tuple[DailyGoal, str]] = []

    def __call__(self, goal: DailyGoal, set_name: str) -> GoalChoice:
        self.shown.append((goal, set_name))
        return self.answer


@pytest.fixture
def popup() -> Popup:
    return Popup()


class Confirmer:
    """Stands in for `Dialogs.confirm`: records each question and gives `answer`."""

    def __init__(self) -> None:
        self.answer = True
        self.asked: list[tuple[str, str, str]] = []

    def __call__(self, title: str, text: str, action: str) -> bool:
        self.asked.append((title, text, action))
        return self.answer


@pytest.fixture
def confirm() -> Confirmer:
    return Confirmer()


@pytest.fixture
def view(
    qtbot: QtBot,
    trainer: Trainer,
    settings: SettingsStore,
    sounds: Recorder,
    popup: Popup,
    confirm: Confirmer,
) -> SolvingView:
    service = SoundService(lambda: settings.current, sounds)
    widget = SolvingView(
        trainer, settings, service, scan_piece_sets(None), goal_popup=popup, confirm=confirm
    )
    qtbot.addWidget(widget)
    widget.resize(900, 600)
    widget.show()
    widget.load_next()
    return widget


def click(view: SolvingView, square: chesscore.Square) -> None:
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


def play(view: SolvingView, uci: str) -> None:
    move = M(uci)
    click(view, move.from_square)
    click(view, move.to_square)
    if move.promotion is not None:
        rects = dict(view.board.promotion_rects())
        pos = QPointF(rects[move.promotion].center())
        for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
            event = QMouseEvent(
                kind,
                pos,
                view.board.mapToGlobal(pos),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier(0),
            )
            QApplication.sendEvent(view.board, event)


def attempts(store: EventStore, puzzle_set: PuzzleSet) -> list[tuple[str, bool]]:
    events = store.events(puzzle_set.set_id, types=[EventType.MOVE_ATTEMPTED])
    return [(e.move_uci or "", bool(e.correct)) for e in events]


def start(view: SolvingView) -> None:
    """Start a run (as the home screen does after planning) and present its first puzzle."""
    view.trainer.start_cycle()
    view.load_next()


def solve_cycle(view: SolvingView) -> None:
    """Solve the rest of the current cycle, pressing Next between puzzles."""
    while (solver := view.solver) is not None:
        for uci in SOLUTIONS[solver.puzzle_index]:
            play(view, uci)
        if not view.next_button.isEnabled():
            break
        view.next_button.click()


def test_without_a_run_points_to_the_plan(view: SolvingView) -> None:
    assert view.solver is None
    assert view.status_text() == "Plan your cycles on the home screen to begin"
    assert not view.start_cycle_button.isVisible()  # runs are planned on the home screen (§8)
    assert not view.board.is_interactive()
    assert not view.next_button.isEnabled()


def test_cycle_label_counts_within_the_run(view: SolvingView) -> None:
    start(view)
    assert view.cycle_label.text().startswith("Cycle 1 of 6 · due ")
    view.trainer.archive_run(ArchiveReason.DELETED)
    view.trainer.start_cycle()  # a new run: cycle 2 in the log, cycle 1 of the run
    view.load_next()
    assert view.cycle_label.text().startswith("Cycle 1 of 6 · due ")


def test_the_last_planned_cycle_ends_the_run(view: SolvingView, popup: Popup) -> None:
    trainer = view.trainer
    trainer.start_run(Plan(CustomStrategy((2,)), trainer.status_day()))
    view.load_next()
    for _ in range(3):
        solver = view.solver
        assert solver is not None
        for uci in SOLUTIONS[solver.puzzle_index]:
            play(view, uci)
        if view.next_button.isEnabled():
            view.next_button.click()
    assert view.status_text() == "Training cycle complete!"
    assert view.cycle_label.text() == "Training cycle complete · see the History"
    assert not view.next_button.isEnabled() and not view.start_cycle_button.isVisible()
    assert popup.shown == []  # the run has ended: no daily goal any more
    view.load_next()  # coming back to it: nothing to solve
    assert view.solver is None and view.status_text() == "Training cycle complete!"


def test_training_shows_the_sets_streak(view: SolvingView) -> None:
    """The panel's streak line follows every solve and recorded wrong move (§5.5, §8)."""
    start(view)
    assert view.streak_label.isVisible() and view.streak_label.text() == "Streak 0 · best 0"
    assert view.streak_label.toolTip() == (
        "Puzzles of this set solved in a row without a wrong move or hint, over every cycle and run"
    )
    for uci in SOLUTIONS[0]:
        play(view, uci)
    assert view.streak_label.text() == "Streak 1 · best 1"
    view.next_button.click()
    play(view, "a2a3")  # wrong: the streak breaks at once
    assert view.streak_label.text() == "Streak 0 · best 1"
    for uci in SOLUTIONS[1]:
        play(view, uci)  # solved after a mistake: neither extends nor breaks it
    assert view.streak_label.text() == "Streak 0 · best 1"


def test_a_hint_breaks_the_streak(view: SolvingView) -> None:
    start(view)
    for uci in SOLUTIONS[0]:
        play(view, uci)
    view.next_button.click()
    view.hint_button.click()
    assert view.streak_label.text() == "Streak 0 · best 1"


def test_a_longer_streak_is_a_new_best(view: SolvingView) -> None:
    start(view)
    for index, wrong in ((0, None), (1, "a2a3"), (2, None)):
        if wrong is not None:
            play(view, wrong)
        for uci in SOLUTIONS[index]:
            play(view, uci)
        if view.next_button.isEnabled():
            view.next_button.click()
    assert view.streak_label.text() == "Streak 1 · best 1"  # a tie is no new best
    view.start_cycle_button.click()  # the streak goes on into the next cycle
    for uci in SOLUTIONS[0]:
        play(view, uci)
    assert view.streak_label.text() == "Streak 2 · new best!"


def test_the_streak_is_shown_in_training_only(
    view: SolvingView, clock: ManualClock, puzzle_set: PuzzleSet
) -> None:
    start(view)
    assert view.streak_label.isVisible()
    review(view, clock)
    assert not view.streak_label.isVisible()
    view.load_next()  # back to training
    assert view.streak_label.isVisible()
    free_play(view, puzzle_set, clock)
    assert not view.streak_label.isVisible()


def test_starting_the_next_cycle_asks_first(view: SolvingView, confirm: Confirmer) -> None:
    """A started cycle cannot be undone, so "Start cycle n" asks first; Cancel changes nothing
    (§8)."""
    start(view)
    solve_cycle(view)
    assert view.status_text() == "Cycle 1 complete!"
    confirm.answer = False
    view.start_cycle_button.click()
    assert confirm.asked == [
        (
            "Start cycle 2",
            "Start cycle 2 of “Three puzzles” now?\n\nYou will have 14 days, starting today, to"
            " solve every puzzle again. A started cycle cannot be undone.",
            "Start cycle 2",
        )
    ]
    cycle = view.trainer.status().cycle
    assert cycle is not None and cycle.program_cycle == 1 and cycle.complete
    assert view.status_text() == "Cycle 1 complete!" and view.start_cycle_button.isVisible()
    confirm.answer = True
    view.start_cycle_button.click()
    cycle = view.trainer.status().cycle
    assert cycle is not None and cycle.program_cycle == 2
    assert view.solver is not None and view.solver.puzzle_index == 0
    assert not view.start_cycle_button.isVisible()


def test_the_next_cycle_question_cancels_on_enter(
    qtbot: QtBot, trainer: Trainer, settings: SettingsStore, sounds: Recorder, popup: Popup
) -> None:
    """The real question box: Cancel is its default button, so Enter starts nothing (§8)."""
    service = SoundService(lambda: settings.current, sounds)
    view = SolvingView(trainer, settings, service, scan_piece_sets(None), goal_popup=popup)
    qtbot.addWidget(view)
    view.show()
    start(view)
    solve_cycle(view)
    seen: list[str] = []

    def answer() -> None:
        box = QApplication.activeModalWidget()
        assert isinstance(box, QMessageBox)
        seen.extend((box.windowTitle(), box.defaultButton().text()))
        QTest.keyClick(box, Qt.Key.Key_Return)

    QTimer.singleShot(0, answer)
    view.start_cycle_button.click()
    assert seen == ["Start cycle 2", "Cancel"]
    cycle = trainer.status().cycle
    assert cycle is not None and cycle.program_cycle == 1 and cycle.complete
    assert view.start_cycle_button.isVisible()


def test_start_cycle_presents_first_puzzle(
    view: SolvingView, store: EventStore, puzzle_set: PuzzleSet, sounds: Recorder
) -> None:
    start(view)
    solver = view.solver
    assert solver is not None and solver.puzzle_index == 0
    assert solver.phase is SolvePhase.USER_TO_MOVE
    assert view.board.board().peek() == M("e2e4")  # setup move played
    assert view.board.orientation() == chesscore.BLACK
    assert view.board.is_interactive()
    assert view.status_text() == "Your move"
    assert not view.start_cycle_button.isVisible()
    assert view.today_label.text() == "0 / 1"
    assert view.puzzle_label.text() == "#1 of 3"
    assert view.section_label.text() == "Easy 1 · #1"
    assert view.rating_label.isVisible() and view.rating_label.text() == "Rated 1500"
    assert sounds.played == [Sound.MOVE]
    shown = store.events(puzzle_set.set_id, types=[EventType.PUZZLE_SHOWN])
    assert [e.puzzle_index for e in shown] == [0]


def test_wrong_move_is_shown_taken_back_and_retried(
    view: SolvingView, store: EventStore, puzzle_set: PuzzleSet, sounds: Recorder
) -> None:
    start(view)
    position = view.board.board().fen()
    play(view, "e7e5")
    assert view.status_text() == "Wrong — try again"
    assert view.board.board().fen() == position
    assert view.board.is_interactive()
    assert sounds.played[-1] is Sound.WRONG
    play(view, "e7e6")
    play(view, "d7d5")
    assert attempts(store, puzzle_set) == [("e7e5", False), ("e7e6", False), ("d7d5", True)]


def test_wrong_move_marks_square_during_display(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore
) -> None:
    start(view)
    settings.update(wrong_move_display_ms=50)
    play(view, "e7e5")
    assert view.board.marks() == {chesscore.E5: SquareMark.WRONG}
    qtbot.waitUntil(lambda: not view.board.is_animating())
    assert view.board.marks() == {}
    assert view.board.board().piece_at(chesscore.E7) == chesscore.Piece(
        chesscore.PAWN, chesscore.BLACK
    )


def test_solving_plays_replies_and_shows_success(
    view: SolvingView, store: EventStore, puzzle_set: PuzzleSet, sounds: Recorder
) -> None:
    start(view)
    play(view, "d7d5")
    assert view.board.board().peek() == M("e4d5")  # opponent's reply played automatically
    assert view.status_text() == "Your move"
    play(view, "d8d5")
    assert view.status_text() == "Solved"
    assert view.next_button.isEnabled()
    assert not view.board.is_interactive()
    assert view.board.marks() == {chesscore.D5: SquareMark.CORRECT}
    assert view.today_label.text() == "1 / 1"
    # setup, user, reply, then the last (capturing) move together with the success chime
    assert sounds.played == [Sound.MOVE, Sound.MOVE, Sound.CAPTURE, Sound.CAPTURE, Sound.SOLVED]
    solved = store.events(puzzle_set.set_id, types=[EventType.PUZZLE_SOLVED])
    assert [e.puzzle_index for e in solved] == [0]


def test_next_loads_the_following_puzzle(view: SolvingView) -> None:
    start(view)
    for uci in ("d7d5", "d8d5"):
        play(view, uci)
    view.next_button.click()
    solver = view.solver
    assert solver is not None and solver.puzzle_index == 1
    assert view.board.orientation() == chesscore.WHITE
    assert view.status_text() == "Your move"
    assert not view.next_button.isEnabled()
    assert not view.rating_label.isVisible()  # an unrated puzzle shows no rating


def test_auto_advance(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore, popup: Popup
) -> None:
    settings.update(autoplay_puzzles=Autoplay.COMPLETION, auto_advance_delay_ms=0)
    start(view)
    for uci in ("d7d5", "d8d5"):
        play(view, uci)
    # The first solve meets today's quota of 1: the goal popup comes first, then the advance.
    qtbot.waitUntil(lambda: view.solver is not None and view.solver.puzzle_index == 1)
    assert len(popup.shown) == 1


def test_autoplay_on_success_goes_on_after_a_perfect_solve(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore, popup: Popup
) -> None:
    settings.update(autoplay_puzzles=Autoplay.SUCCESS, auto_advance_delay_ms=0)
    solve_first(view)  # the goal popup (keep going), then the advance
    qtbot.waitUntil(lambda: view.solver is not None and view.solver.puzzle_index == 1)
    assert len(popup.shown) == 1


def test_autoplay_on_success_waits_after_a_wrong_move_until_the_choice_changes(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore, popup: Popup
) -> None:
    settings.update(autoplay_puzzles=Autoplay.SUCCESS, auto_advance_delay_ms=0)
    start(view)
    for uci in ("e7e5", "d7d5", "d8d5"):  # a wrong move first
        play(view, uci)
    qtbot.waitUntil(lambda: bool(popup.shown))
    qtbot.wait(30)
    solver = view.solver
    assert solver is not None and solver.puzzle_index == 0 and view.next_button.isEnabled()
    view.autoplay_box.choose(Autoplay.COMPLETION)  # applies to the solved puzzle at once
    qtbot.waitUntil(lambda: view.solver is not solver)
    assert settings.current.autoplay_puzzles is Autoplay.COMPLETION


def test_autoplay_off_waits_for_next(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore, popup: Popup
) -> None:
    settings.update(autoplay_puzzles=Autoplay.OFF, auto_advance_delay_ms=0)
    solve_first(view)
    qtbot.waitUntil(lambda: bool(popup.shown))
    qtbot.wait(30)
    assert view.solver is not None and view.solver.puzzle_index == 0


def test_turning_autoplay_off_cancels_the_pending_advance(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore, popup: Popup
) -> None:
    settings.update(autoplay_puzzles=Autoplay.COMPLETION, auto_advance_delay_ms=40)
    solve_first(view)
    qtbot.waitUntil(lambda: bool(popup.shown))
    view.autoplay_box.combo.activated.emit(0)  # Off, before the delay has passed
    assert settings.current.autoplay_puzzles is Autoplay.OFF
    qtbot.wait(100)
    assert view.solver is not None and view.solver.puzzle_index == 0


def test_the_autoplay_box_shows_the_puzzles_setting(
    view: SolvingView, settings: SettingsStore, clock: ManualClock
) -> None:
    settings.update(autoplay_puzzles=Autoplay.SUCCESS)
    start(view)
    box = view.autoplay_box
    assert box.isVisible() and box.kind is AutoplayKind.PUZZLES
    assert box.combo.currentText() == "On success"
    settings.update(autoplay_puzzles=Autoplay.OFF)  # changed elsewhere (a restore)
    assert box.combo.currentText() == "Off"
    review(view, clock)
    assert not box.isVisible()  # a review never goes on by itself


def test_under_promotion_through_picker(view: SolvingView, store: EventStore) -> None:
    start(view)
    for uci in ("d7d5", "d8d5"):
        play(view, uci)
    view.load_next()
    for uci in ("g1f3", "f1b5"):
        play(view, uci)
    view.load_next()
    play(view, "g7g8q")
    assert view.status_text() == "Wrong — try again"
    play(view, "g7g8n")
    assert view.status_text() == "Cycle 1 complete!"
    assert view.start_cycle_button.text() == "Start cycle 2"
    assert view.start_cycle_button.isVisible()
    assert not view.next_button.isEnabled()


def test_delays_are_honoured(
    qtbot: QtBot,
    view: SolvingView,
    settings: SettingsStore,
    store: EventStore,
    puzzle_set: PuzzleSet,
) -> None:
    settings.update(setup_move_delay_ms=40, opponent_reply_delay_ms=40)
    start(view)
    assert view.board.board().fen() == chesscore.STARTING_FEN  # setup move not yet played
    assert not view.board.is_interactive()
    assert store.events(puzzle_set.set_id, types=[EventType.PUZZLE_SHOWN]) == []
    qtbot.waitUntil(view.board.is_interactive)
    assert view.board.board().peek() == M("e2e4")
    play(view, "d7d5")
    assert not view.board.is_interactive()
    assert view.board.board().turn == chesscore.WHITE  # reply pending
    qtbot.waitUntil(view.board.is_interactive)
    assert view.board.board().peek() == M("e4d5")


def test_animated_moves_finish_before_the_reply_delay(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore
) -> None:
    settings.update(animation_ms=30)
    start(view)
    qtbot.waitUntil(view.board.is_interactive)
    play(view, "d7d5")  # click-click animates the user's move
    assert view.board.is_animating()
    qtbot.waitUntil(lambda: view.board.is_interactive() and not view.board.is_animating())
    assert view.board.board().peek() == M("e4d5")


def test_timer_counts_and_freezes_on_solve(view: SolvingView, clock: ManualClock) -> None:
    start(view)
    clock.advance(seconds=65)
    view._update_timer()
    assert view.timer_label.text() == "1:05"
    play(view, "d7d5")
    play(view, "d8d5")
    clock.advance(minutes=10)
    view._update_timer()
    assert view.timer_label.text() == "1:05"


def test_sounds_follow_the_setting(
    view: SolvingView, settings: SettingsStore, sounds: Recorder
) -> None:
    settings.update(sound_enabled=False)
    start(view)
    play(view, "e7e5")
    assert sounds.played == []


def test_settings_apply_to_the_board(view: SolvingView, settings: SettingsStore) -> None:
    settings.update(animation_ms=120, board_theme=BoardColours("#ffffff", "#000000"))
    assert view.board.animation_ms() == 120
    assert view.board.theme().dark == "#000000"


def test_storage_error_stops_the_puzzle(
    view: SolvingView, store: EventStore, puzzle_set: PuzzleSet
) -> None:
    start(view)
    CycleManager(store).start_cycle(puzzle_set.set_id, abandon=True)  # e.g. another window
    play(view, "d7d5")
    assert view.status_text().startswith("Could not record:")
    assert not view.board.is_interactive()


def test_database_error_stops_the_puzzle(
    view: SolvingView, store: EventStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    start(view)

    def full(*_args: object, **_kwargs: object) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(store, "record_move", full)
    play(view, "d7d5")
    assert view.status_text().startswith("Could not record:")
    assert not view.board.is_interactive()


@pytest.mark.parametrize(
    ("ms", "text"), [(0, "0:00"), (59_999, "0:59"), (61_000, "1:01"), (3_725_000, "1:02:05")]
)
def test_format_elapsed(ms: int, text: str) -> None:
    assert format_elapsed(ms) == text


def test_board_and_panel_are_one_centred_group(view: SolvingView) -> None:
    view.resize(1200, 700)
    board, panel = view.board.geometry(), view.panel.geometry()
    assert board.width() == board.height()
    assert panel.left() > board.right()
    assert panel.top() == board.top() and panel.height() == board.height()
    left_space, right_space = board.left(), view.width() - panel.right()
    assert abs(left_space - right_space) <= 2
    assert view.minimumSizeHint().width() > panel.width() + view.board.minimumWidth()


def test_new_piece_sets_apply_to_the_board(
    view: SolvingView, settings: SettingsStore, tmp_path: Path
) -> None:
    settings.update(piece_set="mine")  # not installed yet: the default is shown
    assert view.board.theme().piece_set.id == "cburnett"
    folder = tmp_path / "pieces" / "mine"
    shutil.copytree(Path(str(bundled_pieces_root().joinpath("cburnett"))), folder)
    view.set_piece_sets(scan_piece_sets(tmp_path / "pieces"))
    assert view.board.theme().piece_set.id == "mine"


# --- daily goal popup (§8) -------------------------------------------------------------------


def solve_first(view: SolvingView) -> None:
    """Start cycle 1 (quota 1 a day) and solve its first puzzle."""
    start(view)
    for uci in ("d7d5", "d8d5"):
        play(view, uci)


def test_goal_popup_after_the_quota_is_met(
    qtbot: QtBot, view: SolvingView, sounds: Recorder, popup: Popup
) -> None:
    solve_first(view)
    qtbot.waitUntil(lambda: bool(popup.shown))
    [(goal, set_name)] = popup.shown
    assert set_name == "Three puzzles"
    assert (goal.quota, goal.solved, goal.first_try) == (1, 1, 1)
    assert sounds.played[-2:] == [Sound.SOLVED, Sound.GOAL]
    assert view.next_button.isEnabled()  # "Keep going": the panel carries on


def test_goal_popup_waits_for_the_last_move_animation(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore, popup: Popup
) -> None:
    start(view)
    play(view, "d7d5")
    settings.update(animation_ms=150)  # only the final move animates
    play(view, "d8d5")
    assert view.board.is_animating()
    qtbot.wait(20)
    assert popup.shown == []  # not while the last move is still moving
    qtbot.waitUntil(lambda: bool(popup.shown))
    assert not view.board.is_animating()


def test_goal_popup_is_shown_once_a_day(
    qtbot: QtBot, view: SolvingView, popup: Popup, clock: ManualClock
) -> None:
    solve_first(view)
    qtbot.waitUntil(lambda: bool(popup.shown))
    view.load_next()
    for uci in ("g1f3", "f1b5"):  # an extra puzzle the same day
        play(view, uci)
    qtbot.wait(20)
    assert len(popup.shown) == 1
    clock.advance(days=1)
    view.load_next()
    play(view, "g7g8n")  # the next day's quota (and the cycle) is done
    qtbot.waitUntil(lambda: len(popup.shown) == 2)
    goal = popup.shown[1][0]
    assert goal.status.cycle is not None and goal.status.cycle.complete


def test_done_for_today_goes_home(qtbot: QtBot, view: SolvingView, popup: Popup) -> None:
    popup.answer = GoalChoice.DONE
    with qtbot.waitSignal(view.home_requested, timeout=1000):
        solve_first(view)


def test_keep_going_continues_with_auto_advance(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore, popup: Popup
) -> None:
    settings.update(autoplay_puzzles=Autoplay.COMPLETION, auto_advance_delay_ms=0)
    home: list[bool] = []
    view.home_requested.connect(lambda: home.append(True))
    solve_first(view)
    qtbot.waitUntil(lambda: view.solver is not None and view.solver.puzzle_index == 1)
    assert home == []


def test_progress_is_read_again_only_for_the_rollover_hour(
    view: SolvingView, settings: SettingsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    start(view)
    reads: list[None] = []
    status = view.trainer.status

    def counted() -> TrainingStatus:
        reads.append(None)
        return status()

    monkeypatch.setattr(view.trainer, "status", counted)
    settings.update(sound_volume=5, animation_ms=0, show_coordinates=False)
    assert reads == []
    settings.update(rollover_hour=2)
    assert len(reads) == 1


def test_goal_sound_follows_the_setting(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore, sounds: Recorder, popup: Popup
) -> None:
    settings.update(sound_enabled=False)
    solve_first(view)
    qtbot.waitUntil(lambda: bool(popup.shown))
    assert sounds.played == []


def test_leaving_before_the_popup_cancels_it(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore, popup: Popup
) -> None:
    start(view)
    play(view, "d7d5")
    settings.update(animation_ms=150)
    play(view, "d8d5")
    assert view.board.is_animating()
    view.shutdown()  # e.g. back to the home screen during the last move
    qtbot.wait(300)
    assert popup.shown == []


def test_goal_dialog_shows_todays_figures(qtbot: QtBot, trainer: Trainer) -> None:
    trainer.start_cycle()
    status = trainer.status()
    goal = DailyGoal(status.quota.day, 3, 4, 3, 125_000, status)  # type: ignore[union-attr]
    dialog = GoalDialog(goal, "Three puzzles")
    qtbot.addWidget(dialog)
    assert dialog.heading_label.text() == "Congratulations!"
    assert (
        dialog.message_label.text() == "You reached today's goal of 3 puzzles in “Three puzzles”."
    )
    assert dialog.solved_value.text() == "4"
    assert dialog.accuracy_value.text() == "75%"
    assert dialog.time_value.text() == "2:05"
    assert dialog.cycle_label.text() == "Cycle 1 · 0 / 3 solved"
    assert dialog.cycle_day_label.text() == "Day 1 of 28"
    assert not dialog.note_label.isHidden()
    assert dialog.keep_going_button.isDefault()
    dialog.done_button.click()
    assert dialog.choice is GoalChoice.DONE


def test_goal_dialog_cannot_be_shorter_than_its_wrapped_text(
    qtbot: QtBot, trainer: Trainer
) -> None:
    trainer.start_cycle()
    status = trainer.status()
    goal = DailyGoal(status.quota.day, 3, 4, 3, 125_000, status)  # type: ignore[union-attr]
    dialog = GoalDialog(goal, "A set with a rather long name that wraps")
    qtbot.addWidget(dialog)
    dialog.show()
    layout = dialog.layout()
    assert layout is not None
    for width in (dialog.width(), 600):
        dialog.resize(width, 100)
        assert dialog.minimumHeight() == layout.totalHeightForWidth(width)
        assert dialog.height() >= layout.totalHeightForWidth(width)


# -- Premoves (§7 rule 3a) -------------------------------------------------------------------


def moves_events(store: EventStore, puzzle_set: PuzzleSet) -> list[int]:
    """Times (UTC epoch ms) of the recorded move attempts."""
    events = store.events(puzzle_set.set_id, types=[EventType.MOVE_ATTEMPTED])
    return [e.at.ts_ms for e in events]


def last_move(view: SolvingView) -> chesscore.Move | None:
    stack = view.board.board().move_stack
    return stack[-1] if stack else None


def right_click(widget: QWidget, pos: QPointF) -> None:
    event = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        pos,
        widget.mapToGlobal(pos),
        Qt.MouseButton.RightButton,
        Qt.MouseButton.RightButton,
        Qt.KeyboardModifier(0),
    )
    QApplication.sendEvent(widget, event)


def test_premove_during_setup_delay_runs_when_shown_and_is_timed_then(
    qtbot: QtBot,
    view: SolvingView,
    settings: SettingsStore,
    store: EventStore,
    puzzle_set: PuzzleSet,
    clock: ManualClock,
) -> None:
    settings.update(setup_move_delay_ms=50)
    start(view)
    assert view.solver is not None and view.solver.phase is SolvePhase.AWAITING_SETUP
    play(view, "d7d5")  # queued: the setup move has not even been played
    assert view.board.premove() == M("d7d5")
    assert attempts(store, puzzle_set) == []
    clock.advance(seconds=3)
    executed_at = clock.now().ts_ms
    qtbot.waitUntil(lambda: last_move(view) == M("e4d5"))  # judged, reply played
    assert attempts(store, puzzle_set) == [("d7d5", True)]
    assert moves_events(store, puzzle_set) == [executed_at]  # timed at execution
    assert view.status_text() == "Your move"
    assert view.board.premove() is None


def test_wrong_premove_counts_as_a_wrong_attempt(
    qtbot: QtBot,
    view: SolvingView,
    settings: SettingsStore,
    store: EventStore,
    puzzle_set: PuzzleSet,
    sounds: Recorder,
) -> None:
    start(view)
    settings.update(opponent_reply_delay_ms=50)
    play(view, "d7d5")
    play(view, "d8d6")  # premove during the reply delay; the line wants Qxd5
    qtbot.waitUntil(lambda: len(attempts(store, puzzle_set)) == 2)
    assert attempts(store, puzzle_set) == [("d7d5", True), ("d8d6", False)]
    assert view.status_text() == "Wrong — try again"
    assert sounds.played[-1] is Sound.WRONG
    assert view.board.board().peek() == M("e4d5")  # taken back
    play(view, "d8d5")
    assert view.status_text() == "Solved"


def test_illegal_premove_is_silently_discarded(
    qtbot: QtBot,
    view: SolvingView,
    settings: SettingsStore,
    store: EventStore,
    puzzle_set: PuzzleSet,
) -> None:
    start(view)
    settings.update(opponent_reply_delay_ms=50)
    play(view, "d7d5")
    play(view, "d8d4")  # will be blocked by the pawn that recaptures on d5
    assert view.board.premove() == M("d8d4")
    qtbot.waitUntil(lambda: last_move(view) == M("e4d5"))
    assert view.board.premove() is None
    assert attempts(store, puzzle_set) == [("d7d5", True)]
    assert view.status_text() == "Your move"
    assert view.board.is_interactive()


def test_new_premove_replaces_the_queued_one(
    qtbot: QtBot,
    view: SolvingView,
    settings: SettingsStore,
    store: EventStore,
    puzzle_set: PuzzleSet,
) -> None:
    settings.update(setup_move_delay_ms=50)
    start(view)
    play(view, "e7e5")
    play(view, "d7d5")
    qtbot.waitUntil(lambda: bool(attempts(store, puzzle_set)))
    assert attempts(store, puzzle_set) == [("d7d5", True)]


def test_cancelled_premove_is_not_played(
    qtbot: QtBot,
    view: SolvingView,
    settings: SettingsStore,
    store: EventStore,
    puzzle_set: PuzzleSet,
) -> None:
    settings.update(setup_move_delay_ms=50)
    start(view)
    play(view, "d7d5")
    right_click(view, QPointF(view.panel.geometry().center()))  # outside the board
    assert view.board.premove() is None
    play(view, "d7d5")
    event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier(0))
    QApplication.sendEvent(view.board, event)
    assert view.board.premove() is None
    qtbot.waitUntil(lambda: view.solver is not None and view.status_text() == "Your move")
    assert attempts(store, puzzle_set) == []


def test_promotion_premove_through_picker(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore
) -> None:
    start(view)
    for uci in ("d7d5", "d8d5"):
        play(view, uci)
    view.load_next()
    for uci in ("g1f3", "f1b5"):
        play(view, uci)
    settings.update(setup_move_delay_ms=50)
    view.load_next()
    play(view, "g7g8n")  # the picker opens for the premove too
    assert view.board.premove() == M("g7g8n")
    qtbot.waitUntil(lambda: view.status_text() == "Cycle 1 complete!")
    assert view.board.premove_color() is None  # nothing left to premove


def test_premoves_follow_the_setting(
    qtbot: QtBot,
    view: SolvingView,
    settings: SettingsStore,
    store: EventStore,
    puzzle_set: PuzzleSet,
) -> None:
    settings.update(setup_move_delay_ms=50, premoves=False)
    start(view)
    assert view.board.premove_color() is None
    play(view, "d7d5")
    assert view.board.premove() is None
    settings.update(premoves=True)
    assert view.board.premove_color() == chesscore.BLACK
    play(view, "d7d5")
    settings.update(premoves=False)  # switching off drops the queued premove
    assert view.board.premove() is None
    qtbot.waitUntil(lambda: view.status_text() == "Your move")
    assert attempts(store, puzzle_set) == []


# -- Annotations (§8) ------------------------------------------------------------------------


def annotate(view: SolvingView) -> None:
    view.board.annotations().toggle_arrow(chesscore.D8, chesscore.D5, AnnotationColor.GREEN)


def test_annotations_survive_the_reply_until_the_user_moves(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore
) -> None:
    start(view)
    settings.update(opponent_reply_delay_ms=50)
    play(view, "d7d5")
    annotate(view)  # drawn while waiting for the reply
    qtbot.waitUntil(lambda: last_move(view) == M("e4d5"))
    assert view.board.annotations()
    play(view, "d8d6")  # a wrong move is still a move
    assert not view.board.annotations()


def test_premove_executed_by_the_view_clears_annotations(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore
) -> None:
    settings.update(setup_move_delay_ms=50)
    start(view)
    play(view, "d7d5")
    annotate(view)
    qtbot.waitUntil(lambda: last_move(view) == M("e4d5"))
    assert not view.board.annotations()


def test_new_puzzle_clears_annotations(view: SolvingView) -> None:
    start(view)
    annotate(view)
    view.load_next()  # presented afresh
    assert not view.board.annotations()


# -- hints (§7 rule 9) ------------------------------------------------------------------------


def hint_events(store: EventStore, puzzle_set: PuzzleSet) -> list[tuple[str, bool, object]]:
    events = store.events(puzzle_set.set_id, types=[EventType.MOVE_ATTEMPTED])
    return [(e.move_uci or "", bool(e.correct), e.data) for e in events]


def test_hint_highlights_the_piece_then_draws_the_move_and_counts_as_a_mistake(
    view: SolvingView, store: EventStore, puzzle_set: PuzzleSet
) -> None:
    assert not view.hint_button.isEnabled()  # nothing to solve
    start(view)
    assert view.hint_button.isVisible() and view.hint_button.isEnabled()
    assert view.hint_button.text() == "Hint"
    annotate(view)  # the hint replaces the user's annotations
    view.hint_button.click()
    annotations = view.board.annotations()
    assert (
        annotations.highlights == {chesscore.D7: AnnotationColor.YELLOW} and not annotations.arrows
    )
    view.hint_button.click()
    annotations = view.board.annotations()
    assert annotations.highlights == {chesscore.D7: AnnotationColor.YELLOW}
    assert annotations.arrows == {(chesscore.D7, chesscore.D5): AnnotationColor.BLUE}
    view.hint_button.click()  # again: shown again, not counted again
    assert hint_events(store, puzzle_set) == [
        ("d7d5", False, {"hint": 1}),
        ("d7d5", False, {"hint": 2}),
    ]
    play(view, "d7d5")
    assert not view.board.annotations()  # the user's move clears the hint
    view.hint_button.click()  # the next move starts at level 1 again
    assert view.board.annotations().highlights == {chesscore.D8: AnnotationColor.YELLOW}
    assert not view.board.annotations().arrows
    play(view, "d8d5")
    assert view.status_text() == "Solved"
    assert not view.hint_button.isEnabled()
    stats = queries.puzzle_stats(store, puzzle_set.set_id)[0]
    assert stats.solved and not stats.first_try and stats.wrong_attempts == 3


def test_hint_is_only_offered_on_the_users_turn_at_the_live_position(
    view: SolvingView, settings: SettingsStore
) -> None:
    settings.update(setup_move_delay_ms=10_000)
    start(view)
    assert not view.hint_button.isEnabled()  # before the setup move
    settings.update(setup_move_delay_ms=0)
    view.load_next()
    assert view.hint_button.isEnabled()
    view.previous_button.click()
    assert not view.hint_button.isEnabled()  # browsing
    view.hint_button.click()
    assert not view.board.annotations()
    view.last_button.click()
    assert view.hint_button.isEnabled()


def test_hint_in_review_records_nothing(
    view: SolvingView, clock: ManualClock, store: EventStore, puzzle_set: PuzzleSet
) -> None:
    start(view)
    before = all_events(store, puzzle_set)
    review(view, clock)
    assert view.hint_button.isVisible() and view.hint_button.isEnabled()
    view.hint_button.click()
    view.hint_button.click()
    assert view.board.annotations().arrows == {(chesscore.D7, chesscore.D5): AnnotationColor.BLUE}
    assert all_events(store, puzzle_set) == before
    view.show_solution()
    assert not view.hint_button.isEnabled()


# -- review (§7.1) ---------------------------------------------------------------------------


def review(view: SolvingView, clock: ManualClock, index: int = 0) -> ReviewSession:
    session = ReviewSession(view.trainer.puzzle_set, index, clock)
    view.start_review(session)
    return session


def all_events(store: EventStore, puzzle_set: PuzzleSet) -> list[object]:
    return list(store.events(puzzle_set.set_id))


def test_review_panel(view: SolvingView, clock: ManualClock) -> None:
    start(view)
    review(view, clock, 1)
    assert view.review_label.isVisible()
    assert view.review_label.text() == "Review · #2 · Three puzzles"
    assert view.review_note.text() == "Practice only: nothing is recorded"
    assert view.back_button.text() == "← Statistics"
    for widget in (view.cycle_label, view.today_label, view.next_button, view.start_cycle_button):
        assert not widget.isVisible()
    assert view.show_solution_button.isVisible() and view.reset_button.isVisible()
    assert not view.stats_button.isVisible()
    assert view.puzzle_label.text() == "#2 of 3"
    assert view.board.orientation() == chesscore.WHITE
    assert view.status_text() == "Your move"
    assert view.board.premove_color() == chesscore.WHITE
    view.retranslate()
    assert view.back_button.text() == "← Statistics"


def test_review_opens_the_puzzle_in_the_analysis_board(
    qtbot: QtBot, view: SolvingView, clock: ManualClock
) -> None:
    start(view)
    assert not view.analysis_button.isVisible()  # not while training
    review(view, clock, 1)
    assert view.analysis_button.isVisible()
    history = view.history
    assert history is not None
    with qtbot.waitSignal(view.analysis_requested, timeout=1000) as blocker:
        view.analysis_button.click()
    opened = blocker.args[0]
    assert isinstance(opened, Opened)
    assert [m.uci() for m in opened.game.mainline_moves()] == [m.uci() for m in history.moves]
    assert opened.node == (0,) * history.shown_ply
    assert opened.name == "Three puzzles 2" and opened.game.headers["Round"] == "2"


def test_review_records_nothing_and_stays_on_the_puzzle(
    qtbot: QtBot,
    view: SolvingView,
    clock: ManualClock,
    settings: SettingsStore,
    store: EventStore,
    puzzle_set: PuzzleSet,
    popup: Popup,
    sounds: Recorder,
) -> None:
    settings.update(autoplay_puzzles=Autoplay.COMPLETION, auto_advance_delay_ms=0)
    start(view)
    before = all_events(store, puzzle_set)
    review(view, clock)
    position = view.board.board().fen()
    play(view, "e7e5")
    assert view.status_text() == "Wrong — try again"
    assert view.board.board().fen() == position  # taken back
    assert sounds.played[-1:] == [Sound.WRONG]
    play(view, "d7d5")
    assert view.board.board().peek() == M("e4d5")
    play(view, "d8d5")
    assert view.status_text() == "Solved"
    assert sounds.played[-1:] == [Sound.SOLVED]
    qtbot.wait(20)
    solver = view.solver
    assert solver is not None and solver.puzzle_index == 0  # no next puzzle
    assert popup.shown == []  # today's quota of 1 would have been met
    assert view.stats_button.isVisible() and view.reset_button.isVisible()
    assert not view.show_solution_button.isVisible()
    assert all_events(store, puzzle_set) == before


def test_review_reset_replays_from_the_start(view: SolvingView, clock: ManualClock) -> None:
    review(view, clock)
    play(view, "d7d5")
    play(view, "d8d5")
    view.reset_button.click()
    solver = view.solver
    assert solver is not None and solver.phase is SolvePhase.USER_TO_MOVE and solver.ply == 0
    assert view.board.board().peek() == M("e2e4")
    assert view.board.is_interactive()
    assert view.show_solution_button.isVisible() and not view.stats_button.isVisible()


def test_show_solution_plays_the_rest_of_the_line(
    view: SolvingView, clock: ManualClock, store: EventStore, puzzle_set: PuzzleSet
) -> None:
    start(view)
    before = all_events(store, puzzle_set)
    review(view, clock)
    play(view, "d7d5")
    view.show_solution_button.click()
    assert [m.uci() for m in view.board.board().move_stack[-3:]] == ["d7d5", "e4d5", "d8d5"]
    assert view.status_text() == "Solution shown"
    assert not view.board.is_interactive()
    assert view.board.premove_color() is None
    assert view.stats_button.isVisible()
    assert all_events(store, puzzle_set) == before


@pytest.mark.parametrize("moves", [(), ("d7d5",)])
def test_show_solution_at_the_animation_pace(
    qtbot: QtBot,
    view: SolvingView,
    clock: ManualClock,
    settings: SettingsStore,
    moves: tuple[str, ...],
) -> None:
    """From before the setup move, or while the opponent's reply is pending."""
    settings.update(animation_ms=20, setup_move_delay_ms=200, opponent_reply_delay_ms=30)
    review(view, clock)
    if moves:
        qtbot.waitUntil(lambda: view.board.is_interactive())
        for uci in moves:
            play(view, uci)
    view.show_solution_button.click()
    assert not view.show_solution_button.isEnabled()
    assert view.status_text() == "Showing the solution"
    qtbot.waitUntil(lambda: view.status_text() == "Solution shown", timeout=3000)
    qtbot.waitUntil(lambda: not view.board.is_animating())
    board = view.board.board()
    assert [m.uci() for m in board.move_stack] == ["e2e4", "d7d5", "e4d5", "d8d5"]


def test_review_back_buttons_and_leaving(
    qtbot: QtBot, view: SolvingView, clock: ManualClock
) -> None:
    start(view)
    review(view, clock, 2)
    with qtbot.waitSignal(view.stats_requested):
        view.back_button.click()
    play(view, "g7g8n")
    with qtbot.waitSignal(view.stats_requested):
        view.stats_button.click()
    view.end_review()
    assert view.review is None and view.solver is None
    assert not view.review_label.isVisible() and not view.reset_button.isVisible()
    view.load_next()
    assert view.cycle_label.isVisible() and view.next_button.isVisible()
    assert view.back_button.text() == "← Puzzle sets"
    with qtbot.waitSignal(view.home_requested):
        view.back_button.click()


def test_load_next_ends_a_review(view: SolvingView, clock: ManualClock) -> None:
    start(view)
    review(view, clock, 2)
    view.load_next()
    assert view.review is None
    solver = view.solver
    assert solver is not None and solver.puzzle_index == 0
    assert view.set_label.text() == "Three puzzles" and view.today_label.isVisible()


# -- move navigation (§7.2) ------------------------------------------------------------------


def nav_state(view: SolvingView) -> tuple[bool, bool, bool, bool]:
    buttons = (view.first_button, view.previous_button, view.forward_button, view.last_button)
    return tuple(button.isEnabled() for button in buttons)  # type: ignore[return-value]


def stack(view: SolvingView) -> list[str]:
    return [move.uci() for move in view.board.board().move_stack]


# --- free play (§7.3) ------------------------------------------------------------------------

SOLUTIONS = {0: ("d7d5", "d8d5"), 1: ("g1f3", "f1b5"), 2: ("g7g8n",)}
"""The user's moves of each puzzle of the `puzzle_set` fixture."""


def free_play(view: SolvingView, puzzle_set: PuzzleSet, clock: ManualClock) -> FreePlay:
    session = FreePlay(puzzle_set, clock, random.Random(3))
    view.set_free_play(session)
    view.load_next()
    return session


def solve(view: SolvingView) -> None:
    solver = view.solver
    assert solver is not None
    for uci in SOLUTIONS[solver.puzzle_index]:
        play(view, uci)


def test_free_play_panel(view: SolvingView, puzzle_set: PuzzleSet, clock: ManualClock) -> None:
    start(view)
    free_play(view, puzzle_set, clock)
    assert view.free_play is not None and view.review is None
    assert view.review_label.text() == "Free play" and view.review_note.isVisible()
    assert view.set_label.text() == "Three puzzles"
    assert view.practice_label.text() == "1 of 3 puzzles this round"
    assert not view.cycle_label.isVisible() and not view.start_cycle_button.isVisible()
    assert view.puzzle_label.isVisible() and view.section_label.isVisible()
    assert view.analysis_button.isVisible() and not view.reset_button.isVisible()
    assert view.show_solution_button.isVisible() and not view.stats_button.isVisible()
    assert view.back_button.text() == "← Puzzle sets"
    assert view.board.is_interactive()

    view.set_trainer(view.trainer)  # back to training: the cycle panel again
    view.load_next()
    assert view.free_play is None
    assert view.cycle_label.isVisible() and not view.review_label.isVisible()
    assert not view.show_solution_button.isVisible() and not view.analysis_button.isVisible()


def test_free_play_goes_round_the_set_and_records_nothing(
    qtbot: QtBot,
    view: SolvingView,
    settings: SettingsStore,
    store: EventStore,
    puzzle_set: PuzzleSet,
    clock: ManualClock,
    popup: Popup,
) -> None:
    settings.update(autoplay_puzzles=Autoplay.COMPLETION, auto_advance_delay_ms=0)
    start(view)  # a run with a quota of 1: free play still never meets it
    session = free_play(view, puzzle_set, clock)
    seen: list[int] = []
    for number in (1, 2, 3):
        solver = view.solver
        assert solver is not None
        seen.append(solver.puzzle_index)
        assert view.practice_label.text() == f"{number} of 3 puzzles this round"
        solve(view)
        assert view.solver is not solver  # auto-advanced at once (no delay)
    assert sorted(seen) == [0, 1, 2]
    assert session.round == 2 and view.practice_label.text() == "1 of 3 puzzles this round"
    assert attempts(store, puzzle_set) == [] and popup.shown == []


def test_free_play_autoplay_on_success_waits_after_a_hint(
    qtbot: QtBot,
    view: SolvingView,
    settings: SettingsStore,
    puzzle_set: PuzzleSet,
    clock: ManualClock,
) -> None:
    settings.update(autoplay_puzzles=Autoplay.SUCCESS, auto_advance_delay_ms=0)
    free_play(view, puzzle_set, clock)
    solver = view.solver
    assert solver is not None
    qtbot.waitUntil(lambda: view.hint_button.isEnabled())
    view.hint_button.click()
    solve(view)
    assert solver.phase is SolvePhase.SOLVED
    qtbot.wait(30)
    assert view.solver is solver and view.next_button.isEnabled()  # no autoplay
    view.next_button.click()
    next_solver = view.solver
    assert next_solver is not None and next_solver is not solver
    solve(view)  # perfect: autoplay
    qtbot.waitUntil(lambda: view.solver is not next_solver)


def test_free_play_show_solution_waits_for_next(
    qtbot: QtBot,
    view: SolvingView,
    settings: SettingsStore,
    puzzle_set: PuzzleSet,
    clock: ManualClock,
) -> None:
    settings.update(autoplay_puzzles=Autoplay.COMPLETION, auto_advance_delay_ms=0)
    free_play(view, puzzle_set, clock)
    solver = view.solver
    assert solver is not None and not view.next_button.isEnabled()
    view.show_solution_button.click()
    qtbot.waitUntil(lambda: solver.phase is SolvePhase.SOLVED)
    assert view.status_text() == "Solution shown"
    assert view.solver is solver and view.next_button.isEnabled()  # no auto-advance
    assert not view.show_solution_button.isVisible()
    with qtbot.waitSignal(view.analysis_requested, timeout=1000) as blocker:
        view.analysis_button.click()
    assert blocker.args[0].name == f"Three puzzles {solver.puzzle_index + 1}"
    view.next_button.click()
    assert view.solver is not solver and view.show_solution_button.isVisible()


def test_nav_buttons_form_a_centred_row_above_next(view: SolvingView) -> None:
    start(view)
    buttons = (view.first_button, view.previous_button, view.forward_button, view.last_button)
    tops = {button.geometry().top() for button in buttons}
    assert len(tops) == 1
    lefts = [button.geometry().left() for button in buttons]
    assert lefts == sorted(lefts)
    row_centre = (buttons[0].geometry().left() + buttons[-1].geometry().right()) / 2
    assert abs(row_centre - view.next_button.geometry().center().x()) <= 2
    assert buttons[0].geometry().bottom() < view.next_button.geometry().top()
    assert view.first_button.toolTip() == "First move (Home)"


def test_nav_buttons_follow_the_shown_position(view: SolvingView) -> None:
    assert nav_state(view) == (False, False, False, False)  # nothing to solve
    start(view)
    assert nav_state(view) == (True, True, False, False)  # at the live position
    view.previous_button.click()
    assert stack(view) == []  # before the setup move
    assert nav_state(view) == (False, False, True, True)
    assert not view.board.is_interactive()
    play(view, "d7d5")  # the board takes no moves away from the live position
    assert view.solver is not None and view.solver.ply == 0
    view.forward_button.click()
    assert stack(view) == ["e2e4"]
    assert nav_state(view) == (True, True, False, False)
    assert view.board.is_interactive()
    play(view, "d7d5")
    assert stack(view) == ["e2e4", "d7d5", "e4d5"]
    view.first_button.click()
    view.forward_button.click()
    assert stack(view) == ["e2e4"]
    assert nav_state(view) == (True, True, True, True)  # in the middle
    view.last_button.click()
    assert stack(view) == ["e2e4", "d7d5", "e4d5"]
    assert nav_state(view) == (True, True, False, False)
    assert view.board.is_interactive()


def test_navigation_plays_the_sound_of_the_move_stepped_over(
    view: SolvingView, sounds: Recorder
) -> None:
    start(view)
    play(view, "d7d5")
    sounds.played.clear()
    view.previous_button.click()  # takes back e4xd5
    view.previous_button.click()  # takes back d7d5
    view.forward_button.click()  # d7d5 again
    view.last_button.click()  # lands on e4xd5
    view.first_button.click()  # from the live position: back over e2e4 first
    assert sounds.played == [Sound.CAPTURE, Sound.MOVE, Sound.MOVE, Sound.CAPTURE, Sound.MOVE]


def test_solved_puzzle_can_be_stepped_to_its_end(view: SolvingView) -> None:
    start(view)
    for uci in ("d7d5", "d8d5"):
        play(view, uci)
    assert nav_state(view) == (True, True, False, False)
    view.first_button.click()
    assert stack(view) == [] and nav_state(view) == (False, False, True, True)
    view.last_button.click()
    assert stack(view) == ["e2e4", "d7d5", "e4d5", "d8d5"]
    assert not view.board.is_interactive()  # still solved
    assert view.next_button.isEnabled()


def test_navigating_a_solved_puzzle_stops_the_auto_advance(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore
) -> None:
    settings.update(autoplay_puzzles=Autoplay.COMPLETION, auto_advance_delay_ms=0)
    start(view)
    for uci in ("d7d5", "d8d5"):
        play(view, uci)
    view.previous_button.click()
    qtbot.wait(30)  # the goal popup comes and goes; no advance follows
    assert view.solver is not None and view.solver.puzzle_index == 0
    view.next_button.click()
    assert view.solver.puzzle_index == 1


def test_a_reply_while_browsing_returns_to_the_live_position(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore
) -> None:
    start(view)
    settings.update(opponent_reply_delay_ms=50)
    play(view, "d7d5")
    view.first_button.click()
    assert stack(view) == []
    qtbot.waitUntil(lambda: stack(view) == ["e2e4", "d7d5", "e4d5"])
    assert nav_state(view) == (True, True, False, False)
    assert view.board.is_interactive()
    assert view.status_text() == "Your move"


def test_no_premoves_away_from_the_live_position(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore
) -> None:
    start(view)
    settings.update(opponent_reply_delay_ms=50)
    play(view, "d7d5")
    play(view, "d8d6")  # premoved while the reply is due
    assert view.board.premove() == M("d8d6")
    view.previous_button.click()
    assert view.board.premove() is None
    assert view.board.premove_color() is None
    view.last_button.click()
    assert view.board.premove_color() == chesscore.BLACK


def test_navigation_keeps_the_annotations(view: SolvingView) -> None:
    start(view)
    annotate(view)
    view.previous_button.click()
    view.forward_button.click()
    assert view.board.annotations()


def test_new_puzzle_resets_the_navigation(qtbot: QtBot, view: SolvingView) -> None:
    start(view)
    view.previous_button.click()
    view.load_next()
    assert stack(view) == ["e2e4"]
    assert nav_state(view) == (True, True, False, False)
    assert view.board.is_interactive()


def test_navigation_in_review(view: SolvingView, clock: ManualClock) -> None:
    review(view, clock)
    assert view.first_button.isVisible()
    play(view, "d7d5")
    view.first_button.click()
    assert stack(view) == [] and nav_state(view) == (False, False, True, True)
    view.show_solution_button.click()  # returns to the live position, then reveals
    assert stack(view) == ["e2e4", "d7d5", "e4d5", "d8d5"]
    assert view.status_text() == "Solution shown"
    view.previous_button.click()
    assert stack(view) == ["e2e4", "d7d5", "e4d5"]
    view.reset_button.click()
    assert stack(view) == ["e2e4"] and nav_state(view) == (True, True, False, False)


def test_nav_buttons_have_keyboard_shortcuts(view: SolvingView) -> None:
    keys = {
        view.first_button: Qt.Key.Key_Home,
        view.previous_button: Qt.Key.Key_Left,
        view.forward_button: Qt.Key.Key_Right,
        view.last_button: Qt.Key.Key_End,
    }
    for button, key in keys.items():
        assert button.shortcut() == QKeySequence(key)


def test_pause_hides_the_board_and_leaves_the_pause_out_of_the_time(
    view: SolvingView, store: EventStore, puzzle_set: PuzzleSet, clock: ManualClock
) -> None:
    start(view)
    clock.advance(seconds=4)
    view.pause_button.click()
    assert view.paused and view.board.is_paused()
    assert not view.hint_button.isEnabled() and view.pause_button.isEnabled()
    play(view, "d7d5")  # the hidden board takes no moves
    assert attempts(store, puzzle_set) == []
    clock.advance(minutes=3)
    view._update_timer()
    assert view.timer_label.text() == format_elapsed(4_000)
    view.pause_button.click()
    assert not view.paused and not view.board.is_paused()
    assert view.hint_button.isEnabled()
    clock.advance(seconds=1)
    play(view, "d7d5")
    play(view, "d8d5")
    assert queries.solve_times(store, puzzle_set.set_id) == {0: 5_000}
    assert not view.pause_button.isEnabled()  # solved: nothing to pause


def test_the_info_button_pauses_and_the_puzzle_stays_paused(
    view: SolvingView, clock: ManualClock
) -> None:
    """§7.4, §8: "i" pauses as the pause button does, then asks for the About; the puzzle is
    still paused when it is answered and after, until the pause button resumes it."""
    start(view)
    assert view.info_button.isVisible() and not view.analysis_button.isVisible()
    paused_when_asked: list[bool] = []
    view.info_requested.connect(lambda: paused_when_asked.append(view.paused))
    clock.advance(seconds=2)
    view.info_button.click()
    assert paused_when_asked == [True]
    assert view.paused and view.board.is_paused() and not view.hint_button.isEnabled()
    assert view.info_button.isEnabled()  # a paused puzzle's About can be shown again
    clock.advance(minutes=1)
    view.info_button.click()
    assert paused_when_asked == [True, True] and view.paused
    view.pause_button.click()
    assert not view.paused
    view._update_timer()
    assert view.timer_label.text() == format_elapsed(2_000)


def test_the_info_button_without_a_puzzle_to_pause(
    view: SolvingView, puzzle_set: PuzzleSet, clock: ManualClock
) -> None:
    """Solved (nothing to pause): "i" only asks for the About. In free play it is left of
    *Open in analysis board*."""
    free_play(view, puzzle_set, clock)
    assert view.info_button.isVisible() and view.analysis_button.isVisible()
    assert view.info_button.x() < view.analysis_button.x()
    solve(view)
    asked: list[bool] = []
    view.info_requested.connect(lambda: asked.append(view.paused))
    view.info_button.click()
    assert asked == [False] and not view.paused


def test_a_pause_before_the_setup_move_holds_it(
    view: SolvingView, settings: SettingsStore, qtbot: QtBot
) -> None:
    settings.update(setup_move_delay_ms=50)
    start(view)
    view.pause()
    assert view.paused
    qtbot.wait(120)
    solver = view.solver
    assert solver is not None and solver.phase is SolvePhase.AWAITING_SETUP
    view.resume()
    qtbot.waitUntil(lambda: solver.phase is SolvePhase.USER_TO_MOVE)


def test_leaving_the_application_pauses(view: SolvingView) -> None:
    start(view)
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    assert view.paused
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    assert view.paused  # only the button resumes
    view.load_next()
    assert not view.paused and not view.board.is_paused()


# --- rated puzzles (§17) ------------------------------------------------------------------


def rated_play(
    view: SolvingView, puzzle_set: PuzzleSet, store: EventStore, mode: Mode = Mode.NORMAL
) -> RatedPlay:
    """Rated puzzles over a pool of the set's first puzzle at three ratings."""
    first = dataclasses.replace(puzzle_set.puzzles[0], rating=None)
    puzzles = tuple(dataclasses.replace(first, rating=r) for r in (950, 1000, 1050))
    pool = Pool.of(
        dataclasses.replace(puzzle_set, sections=(Section("All", 0, 3),), puzzles=puzzles)
    )
    practice_at = 1000 if mode is Mode.PRACTICE else None
    session = RatedPlay(pool, store, mode, practice_at=practice_at, rng=random.Random(1))
    view.set_free_play(session)
    view.load_next()
    return session


def test_rated_puzzles_record_the_first_mistake_and_show_the_rating(
    view: SolvingView, puzzle_set: PuzzleSet, store: EventStore
) -> None:
    session = rated_play(view, puzzle_set, store, Mode.HARD)
    assert view.review_label.text() == "Rated puzzles · Hard"
    assert view.practice_label.text() == "1 puzzle played\nStreak 0 · best 0"
    assert not view.review_note.isVisible() and not view.analysis_button.isVisible()
    assert not view.puzzle_label.isVisible() and not view.section_label.isVisible()
    assert not view.info_button.isVisible() and view.rating_label.isVisible()
    play(view, "a7a6")  # wrong: decided
    [attempt] = store.puzzle_attempts()
    assert attempt.reason is PuzzleReason.MISTAKE and attempt.mode is Mode.HARD
    assert session.decision is not None
    assert view.practice_label.text().splitlines()[1].startswith("Failed · rating ")
    assert view.practice_label.text().splitlines()[2] == "Streak 0 · best 0"
    for uci in SOLUTIONS[0]:  # play goes on, unrated
        play(view, uci)
    assert len(store.puzzle_attempts()) == 1


def test_rated_show_solution_is_a_failure(
    qtbot: QtBot, view: SolvingView, puzzle_set: PuzzleSet, store: EventStore
) -> None:
    rated_play(view, puzzle_set, store)
    solver = view.solver
    assert solver is not None
    view.show_solution_button.click()
    qtbot.waitUntil(lambda: solver.phase is SolvePhase.SOLVED)
    [attempt] = store.puzzle_attempts()
    assert attempt.reason is PuzzleReason.HINT


def test_practice_is_labelled_and_unrated(
    view: SolvingView, puzzle_set: PuzzleSet, store: EventStore
) -> None:
    rated_play(view, puzzle_set, store, Mode.PRACTICE)
    assert view.review_label.text() == "Practice · 1000"
    for uci in SOLUTIONS[0]:
        play(view, uci)
    [attempt] = store.puzzle_attempts()
    assert not attempt.rated
    assert view.practice_label.text().splitlines()[1] == "Solved"
    assert "Streak" not in view.practice_label.text()  # practice has no streak (§5.5)
    assert not view.streak_label.isVisible()


def test_rated_runs_show_the_rated_streak(
    view: SolvingView, puzzle_set: PuzzleSet, store: EventStore
) -> None:
    rated_play(view, puzzle_set, store)
    assert not view.streak_label.isVisible()  # the training streak is not shown

    def finish(*, wrong: bool = False) -> str:
        if wrong:
            play(view, "a7a6")
        for uci in SOLUTIONS[0]:
            play(view, uci)
        last = view.practice_label.text().splitlines()[-1]
        view.next_button.click()
        return last

    assert finish() == "Streak 1 · best 1"
    assert finish(wrong=True) == "Streak 0 · best 1"
    assert finish() == "Streak 1 · best 1"
    assert finish() == "Streak 2 · new best!"


def test_rated_show_solution_before_the_setup_move_is_a_failure(
    qtbot: QtBot,
    view: SolvingView,
    puzzle_set: PuzzleSet,
    store: EventStore,
    settings: SettingsStore,
) -> None:
    settings.update(setup_move_delay_ms=200)
    rated_play(view, puzzle_set, store)
    solver = view.solver
    assert solver is not None and solver.phase is SolvePhase.AWAITING_SETUP
    view.show_solution_button.click()
    qtbot.waitUntil(lambda: solver.phase is SolvePhase.SOLVED)
    [attempt] = store.puzzle_attempts()
    assert attempt.reason is PuzzleReason.HINT and not attempt.success


def test_rated_show_solution_that_cannot_be_recorded_stops_the_puzzle(
    view: SolvingView, puzzle_set: PuzzleSet, store: EventStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    rated_play(view, puzzle_set, store)
    assert view.solver is not None and view.solver.phase is SolvePhase.USER_TO_MOVE

    def fail(*_args: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, "record_puzzle_attempt", fail)
    view.show_solution_button.click()
    assert view.status_text() == "Could not record: disk I/O error"
    assert not view.board.is_interactive()


# --- Correct mistakes (§7.5) ----------------------------------------------------------------


def missed(store: EventStore, set_id: uuid.UUID, *indexes: int) -> None:
    for index in indexes:
        store.record_mistake(MistakeKind.MISSED, set_id, index, MistakeMode.TRAINING)


def correction(
    view: SolvingView, puzzle_set: PuzzleSet, store: EventStore, *, rated_pool: bool = False
) -> CorrectionPlay:
    session = CorrectionPlay(puzzle_set, store, rated_pool=rated_pool)
    view.set_free_play(session)
    view.load_next()
    return session


def test_free_play_records_its_mistakes_only(
    qtbot: QtBot, view: SolvingView, puzzle_set: PuzzleSet, store: EventStore, clock: ManualClock
) -> None:
    view.set_free_play(FreePlay(puzzle_set, clock, random.Random(3), store=store))
    view.load_next()
    assert view.review_note.text() == (
        "Training cycles are not affected; mistakes go to Correct mistakes"
    )
    solver = view.solver
    assert solver is not None
    view.show_solution_button.click()  # a failure, for any free play
    qtbot.waitUntil(lambda: solver.phase is SolvePhase.SOLVED)
    [mistake] = store.mistakes()
    assert (mistake.puzzle_index, mistake.mode) == (solver.puzzle_index, MistakeMode.FREE_PLAY)
    assert attempts(store, puzzle_set) == [] and store.puzzle_attempts() == []


def test_correcting_a_sets_mistakes(
    view: SolvingView, puzzle_set: PuzzleSet, store: EventStore
) -> None:
    missed(store, puzzle_set.set_id, 2, 0)
    session = correction(view, puzzle_set, store)
    assert view.review_label.text() == "Correct mistakes"
    assert view.review_note.text() == (
        "A puzzle solved without a mistake, hint or Show solution is corrected"
    )
    assert view.practice_label.text() == "2 mistakes left"
    assert view.puzzle_label.isVisible() and view.puzzle_label.text() == "#3 of 3"
    assert view.info_button.isVisible() and view.analysis_button.isVisible()
    assert not view.cycle_label.isVisible() and not view.streak_label.isVisible()
    play(view, "g7g8q")  # wrong: not yet
    assert view.practice_label.text() == "2 mistakes left\nNot yet: it comes back later"
    play(view, "g7g8n")
    assert view.next_button.isEnabled()
    view.next_button.click()
    assert view.solver is not None and view.solver.puzzle_index == 0
    solve(view)  # perfect: corrected
    assert view.practice_label.text() == "1 mistake left\nCorrected"
    assert view.status_text() == "Solved" and view.next_button.isEnabled()
    view.next_button.click()
    assert view.solver is not None and view.solver.puzzle_index == 2  # back in round 2
    solve(view)
    assert view.status_text() == "All mistakes corrected!"
    assert not view.next_button.isEnabled()
    assert view.practice_label.text() == "0 mistakes left\nCorrected"
    assert session.remaining == 0
    assert attempts(store, puzzle_set) == []  # no events: no cycle, quota or statistics


def test_a_correction_with_nothing_left_is_done(
    view: SolvingView, puzzle_set: PuzzleSet, store: EventStore
) -> None:
    missed(store, puzzle_set.set_id, 1)
    correction(view, puzzle_set, store)
    store.clear_mistakes(None)  # Settings > Data, meanwhile
    view.load_next()
    assert view.solver is None
    assert view.status_text() == "All mistakes corrected!"
    assert not view.next_button.isEnabled() and not view.show_solution_button.isVisible()
    assert not view.hint_button.isEnabled()
    assert view.practice_label.text() == "0 mistakes left"


def test_correcting_the_rated_pools_mistakes(
    view: SolvingView, puzzle_set: PuzzleSet, store: EventStore
) -> None:
    store.record_mistake(MistakeKind.MISSED, puzzle_set.set_id, 0, MistakeMode.RATED)
    correction(view, puzzle_set, store, rated_pool=True)
    assert view.review_label.text() == "Correct mistakes · Rated puzzles"
    assert not view.puzzle_label.isVisible() and not view.section_label.isVisible()
    assert not view.info_button.isVisible() and not view.analysis_button.isVisible()
    assert view.rating_label.isVisible() and view.review_note.isVisible()
    solve(view)
    assert view.status_text() == "All mistakes corrected!"
    assert store.puzzle_attempts() == []  # no rating, no streak


def test_a_correction_show_solution_keeps_the_mistake(
    qtbot: QtBot, view: SolvingView, puzzle_set: PuzzleSet, store: EventStore
) -> None:
    missed(store, puzzle_set.set_id, 1)
    session = correction(view, puzzle_set, store)
    solver = view.solver
    assert solver is not None
    view.show_solution_button.click()
    qtbot.waitUntil(lambda: solver.phase is SolvePhase.SOLVED)
    assert view.practice_label.text() == "1 mistake left\nNot yet: it comes back later"
    assert view.next_button.isEnabled() and session.remaining == 1
    view.next_button.click()
    assert view.solver is not None and view.solver.puzzle_index == 1  # the only one: again

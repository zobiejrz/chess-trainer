import shutil
from pathlib import Path

import chess
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.clock import ManualClock
from chess_puzzle_trainer.pieceset import scan_piece_sets
from chess_puzzle_trainer.pieceset.folder import bundled_pieces_root
from chess_puzzle_trainer.scheduling import CycleManager
from chess_puzzle_trainer.setfile import PuzzleSet
from chess_puzzle_trainer.settings import BoardColours, Settings, SettingsStore
from chess_puzzle_trainer.solving import DailyGoal, SolvePhase, Trainer
from chess_puzzle_trainer.storage import EventStore, EventType
from chess_puzzle_trainer.ui.board import SquareMark
from chess_puzzle_trainer.ui.formatting import format_elapsed
from chess_puzzle_trainer.ui.goal_dialog import GoalChoice, GoalDialog
from chess_puzzle_trainer.ui.solving_view import SolvingView
from chess_puzzle_trainer.ui.sound import Sound, SoundService

M = chess.Move.from_uci
INSTANT = Settings(
    animation_ms=0,
    setup_move_delay_ms=0,
    opponent_reply_delay_ms=0,
    wrong_move_display_ms=0,
    auto_advance=False,
)
"""Every step happens synchronously, so tests need no waiting."""


class Recorder:
    def __init__(self) -> None:
        self.played: list[Sound] = []

    def play(self, sound: Sound) -> None:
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


@pytest.fixture
def view(
    qtbot: QtBot, trainer: Trainer, settings: SettingsStore, sounds: Recorder, popup: Popup
) -> SolvingView:
    service = SoundService(lambda: settings.current, sounds)
    widget = SolvingView(trainer, settings, service, scan_piece_sets(None), goal_popup=popup)
    qtbot.addWidget(widget)
    widget.resize(900, 600)
    widget.show()
    widget.load_next()
    return widget


def click(view: SolvingView, square: chess.Square) -> None:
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


def test_without_a_run_points_to_the_plan(view: SolvingView) -> None:
    assert view.solver is None
    assert view.status_text() == "Plan your cycles on the home screen to begin"
    assert not view.start_cycle_button.isVisible()  # runs are planned on the home screen (§8)
    assert not view.board.is_interactive()
    assert not view.next_button.isEnabled()


def test_cycle_label_counts_within_the_run(view: SolvingView) -> None:
    start(view)
    assert view.cycle_label.text().startswith("Cycle 1 of 6 · due ")
    view.trainer.archive_run()
    view.trainer.start_cycle()  # a new run: cycle 2 in the log, cycle 1 of the run
    view.load_next()
    assert view.cycle_label.text().startswith("Cycle 1 of 6 · due ")


def test_start_cycle_presents_first_puzzle(
    view: SolvingView, store: EventStore, puzzle_set: PuzzleSet, sounds: Recorder
) -> None:
    start(view)
    solver = view.solver
    assert solver is not None and solver.puzzle_index == 0
    assert solver.phase is SolvePhase.USER_TO_MOVE
    assert view.board.board().peek() == M("e2e4")  # setup move played
    assert view.board.orientation() == chess.BLACK
    assert view.board.is_interactive()
    assert view.status_text() == "Your move"
    assert not view.start_cycle_button.isVisible()
    assert view.today_label.text() == "0 / 1"
    assert view.puzzle_label.text() == "#1 of 3"
    assert view.section_label.text() == "Easy 1 · #1"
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
    assert view.board.marks() == {chess.E5: SquareMark.WRONG}
    qtbot.waitUntil(lambda: not view.board.is_animating())
    assert view.board.marks() == {}
    assert view.board.board().piece_at(chess.E7) == chess.Piece(chess.PAWN, chess.BLACK)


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
    assert view.board.marks() == {chess.D5: SquareMark.CORRECT}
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
    assert view.board.orientation() == chess.WHITE
    assert view.status_text() == "Your move"
    assert not view.next_button.isEnabled()


def test_auto_advance(
    qtbot: QtBot, view: SolvingView, settings: SettingsStore, popup: Popup
) -> None:
    settings.update(auto_advance=True, auto_advance_delay_ms=0)
    start(view)
    for uci in ("d7d5", "d8d5"):
        play(view, uci)
    # The first solve meets today's quota of 1: the goal popup comes first, then the advance.
    qtbot.waitUntil(lambda: view.solver is not None and view.solver.puzzle_index == 1)
    assert len(popup.shown) == 1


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
    assert view.board.board().fen() == chess.STARTING_FEN  # setup move not yet played
    assert not view.board.is_interactive()
    assert store.events(puzzle_set.set_id, types=[EventType.PUZZLE_SHOWN]) == []
    qtbot.waitUntil(view.board.is_interactive)
    assert view.board.board().peek() == M("e2e4")
    play(view, "d7d5")
    assert not view.board.is_interactive()
    assert view.board.board().turn == chess.WHITE  # reply pending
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


def test_gear_button_requests_settings(qtbot: QtBot, view: SolvingView) -> None:
    with qtbot.waitSignal(view.settings_requested, timeout=1000):
        view.settings_button.click()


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
    settings.update(auto_advance=True, auto_advance_delay_ms=0)
    home: list[bool] = []
    view.home_requested.connect(lambda: home.append(True))
    solve_first(view)
    qtbot.waitUntil(lambda: view.solver is not None and view.solver.puzzle_index == 1)
    assert home == []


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

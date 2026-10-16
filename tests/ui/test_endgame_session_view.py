"""The endgame session view (src/chess_trainer/ui/endgame_session_view.py)."""

import logging
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

import chess
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeySequence, QMouseEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from chess_trainer.analysis import Opened
from chess_trainer.clock import ManualClock
from chess_trainer.endgames import (
    Attempt,
    Choice,
    EndgameEntry,
    EndgameFile,
    EndgamePosition,
    Goal,
    GoalKind,
    Phase,
    PositionSelector,
    Role,
    transform,
)
from chess_trainer.i18n import set_language
from chess_trainer.pieceset import scan_piece_sets
from chess_trainer.settings import Settings, SettingsStore
from chess_trainer.tablebase import TablebaseService
from chess_trainer.ui import endgame_session_view as module
from chess_trainer.ui.annotations import AnnotationColor
from chess_trainer.ui.board import SquareMark
from chess_trainer.ui.endgame_session_view import (
    MIN_REPLY_DELAY_MS,
    EndgameSessionView,
    Page,
    describe_material,
)
from chess_trainer.ui.sound import Sound, SoundService

M = chess.Move.from_uci
KPK_WIN = "7k/8/8/P7/1K6/8/8/8 w - - 0 1"
KPK_DRAW = "8/2K5/8/Pk6/8/8/8/8 b - - 0 1"
KQK_MATE = "k7/8/1K6/8/8/8/8/6Q1 w - - 0 1"
INSTANT = Settings(animation_ms=0, opponent_reply_delay_ms=0, wrong_move_display_ms=0)
PROMOTE = Goal(GoalKind.PROMOTE, piece=chess.QUEEN)
HOLD2 = Goal(GoalKind.HOLD, moves=2)

ENTRY = EndgameEntry(
    "demo", "E", "endgames.e_kpvk.name", "endgames.e_kpvk.description", KPK_WIN, "demo.wpend"
)


def stored(
    fen: str,
    role: Role,
    goal: Goal,
    budget: int | None,
    optimal: int,
    *,
    hint_key: str | None = None,
    featured: bool = False,
) -> EndgamePosition:
    return EndgamePosition(
        chess.Board(fen), "theme", role, goal, optimal, budget, featured, hint_key
    )


FILE = EndgameFile(
    "demo",
    1,
    (
        stored(KPK_WIN, Role.ATTACK, PROMOTE, 9, 7),
        stored(KQK_MATE, Role.ATTACK, Goal(GoalKind.MATE), 3, 1),
        stored(KPK_DRAW, Role.DEFEND, HOLD2, None, 2),
    ),
)


class Recorder:
    def __init__(self) -> None:
        self.played: list[Sound] = []

    def play(self, sound: Sound, gain: float = 1.0) -> None:
        self.played.append(sound)


class FixedSelector(PositionSelector):
    """Always the same stored position (index), with chosen flip and swap."""

    def __init__(self, index: int = 0, *, flip: bool = False, swap: bool = False) -> None:
        super().__init__(lambda type_id, role, fingerprint: False)
        self.index, self.flip, self.swap = index, flip, swap

    def next(self, endgame: EndgameFile, role: Role) -> Choice:
        position = endgame.positions[self.index]
        return Choice(
            endgame.template_id,
            self.index,
            position,
            transform(position, flip=self.flip, swap=self.swap),
            position.board.fen(),
        )


def catalog(type_id: str) -> tuple[EndgameEntry, EndgameFile]:
    if type_id != "demo":
        raise LookupError(f"unknown endgame type {type_id!r}")
    return ENTRY, FILE


class Statistics:
    """Stands in for the endgame statistics: the attempts the view recorded."""

    def __init__(self) -> None:
        self.attempts: list[tuple[str, Role, Attempt]] = []

    def __call__(self, type_id: str, role: Role, attempt: Attempt) -> None:
        self.attempts.append((type_id, role, attempt))


def make_view(
    qtbot: QtBot,
    service: Callable[[], TablebaseService],
    selector: PositionSelector | None = None,
    sounds: Recorder | None = None,
    settings: Settings = INSTANT,
    record: Callable[[str, Role, Attempt], object] | None = None,
) -> EndgameSessionView:
    store = SettingsStore(None, settings)
    sound_service = SoundService(lambda: store.current, sounds or Recorder())
    view = EndgameSessionView(
        service,
        selector or FixedSelector(),
        record or Statistics(),
        store,
        sound_service,
        scan_piece_sets(None),
        clock=ManualClock(
            __import__("datetime").datetime(2026, 10, 3, 12, tzinfo=__import__("datetime").UTC)
        ),
        catalog=catalog,
        rng=__import__("random").Random(3),
    )
    qtbot.addWidget(view)
    view.resize(1000, 640)
    view.show()
    return view


@pytest.fixture
def sounds() -> Recorder:
    return Recorder()


@pytest.fixture
def start(
    qtbot: QtBot, tb: TablebaseService, sounds: Recorder
) -> Callable[..., EndgameSessionView]:
    def go(
        index: int = 0, role: Role = Role.ATTACK, *, settings: Settings = INSTANT, **flags: bool
    ) -> EndgameSessionView:
        view = make_view(qtbot, lambda: tb, FixedSelector(index, **flags), sounds, settings)
        view.start("demo", role)
        return view

    return go


def click(view: EndgameSessionView, square: chess.Square) -> None:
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


def phase_of(view: EndgameSessionView) -> Phase | None:
    return view.session.phase if view.session is not None else None


def wait_for_turn(qtbot: QtBot, view: EndgameSessionView) -> None:
    qtbot.waitUntil(lambda: phase_of(view) is not Phase.OPPONENT_TO_MOVE, timeout=8000)


def page(view: EndgameSessionView) -> Page:
    return list(Page)[view.pages.currentIndex()]


# --- starting --------------------------------------------------------------------------


def test_a_position_shows_the_task_the_goal_and_waits_for_the_users_move(
    start: Callable[..., EndgameSessionView],
) -> None:
    view = start()
    assert page(view) is Page.PLAY
    assert view.name_label.text() == "King and pawn against king: the basics"
    assert view.task_label.text() == "Your task: win"
    assert view.goal_label.text() == "Goal: promote the pawn"
    assert view.moves_label.text() == "0 of 9 moves"
    assert view.status_label.text() == "Your move"
    assert view.board.is_interactive() and view.board.orientation() == chess.WHITE
    assert view.board.board().fen() == chess.Board(KPK_WIN).fen()
    assert view.hint_button.isEnabled() and not view.why_button.isVisible()


def test_the_board_follows_the_users_side_after_a_colour_swap(
    start: Callable[..., EndgameSessionView],
) -> None:
    view = start(swap=True)
    assert view.board.orientation() == chess.BLACK
    assert view.session is not None and view.session.user_color == chess.BLACK
    view = start(2, Role.DEFEND)  # the defender plays Black
    assert view.board.orientation() == chess.BLACK
    assert view.task_label.text() == "Your task: hold the draw"
    assert view.goal_label.text() == "Goal: keep the result for 2 moves"


def test_a_goal_of_reaching_a_material_names_it() -> None:
    assert describe_material("KQvKR") == "K+Q vs K+R"
    assert describe_material("KvK") == "K vs K"


# --- the opponent ----------------------------------------------------------------------


def test_a_correct_move_is_kept_and_the_opponent_answers_after_a_pause_without_blocking_the_ui(
    qtbot: QtBot, start: Callable[..., EndgameSessionView]
) -> None:
    view = start()
    began = time.monotonic()
    play(view, "b4c5")
    assert view.board.board().piece_at(chess.C5) == chess.Piece(chess.KING, chess.WHITE)
    assert view.board.marks()[chess.C5] is SquareMark.CORRECT
    assert view.status_label.text() == "Your opponent is thinking…"
    assert not view.board.is_interactive()  # locked while it thinks
    assert not view.hint_button.isEnabled()
    assert view.board.premove_color() == chess.WHITE  # but premoves are welcome
    wait_for_turn(qtbot, view)
    assert time.monotonic() - began >= MIN_REPLY_DELAY_MS / 1000 * 0.9
    assert view.status_label.text() == "Your move" and view.board.is_interactive()
    assert view.board.board().turn == chess.WHITE and len(view.board.board().move_stack) == 2
    assert view.moves_label.text() == "1 of 9 moves"


def test_the_ui_stays_responsive_while_the_opponent_thinks(
    qtbot: QtBot, start: Callable[..., EndgameSessionView]
) -> None:
    view = start()
    play(view, "b4c5")
    qtbot.wait(450)  # the event loop keeps running: the timer ticks and the view repaints
    assert view.status_label.text() in {"Your opponent is thinking…", "Your move"}
    view.resize(1100, 700)  # the event loop is running: resizing is handled at once
    assert view.board.width() > 0


def test_a_premove_made_while_the_opponent_thinks_is_played_when_the_turn_passes(
    qtbot: QtBot, start: Callable[..., EndgameSessionView]
) -> None:
    view = start()
    play(view, "b4c5")
    play(view, "c5d6")  # the king cannot move yet: it is queued as a premove
    assert view.board.premove() == M("c5d6")
    wait_for_turn(qtbot, view)
    qtbot.waitUntil(lambda: view.session is not None and view.session.user_moves == 2, timeout=3000)
    assert view.board.premove() is None


def test_the_reply_follows_the_policy_of_the_role(
    qtbot: QtBot, tb: TablebaseService, start: Callable[..., EndgameSessionView]
) -> None:
    view = start(2, Role.DEFEND)
    play(view, "b5a6")
    wait_for_turn(qtbot, view)
    assert view.session is not None and len(view.session.history) == 2  # the opponent answered


# --- mistakes --------------------------------------------------------------------------


def test_a_wrong_move_is_named_marked_taken_back_and_retried(
    qtbot: QtBot, start: Callable[..., EndgameSessionView], sounds: Recorder
) -> None:
    view = start(1)
    play(view, "g1g3")  # Qg3 only draws
    assert view.status_label.text() == "That move draws"
    assert view.status_label.property("tone") == "bad"
    assert sounds.played[-1] is Sound.WRONG
    assert view.board.board().fen() == chess.Board(KQK_MATE).fen()  # taken back
    assert view.session is not None and view.session.mistakes == 1 and view.session.user_moves == 0
    assert view.why_button.isVisible() and view.board.is_interactive()
    play(view, "g1g8")  # the retry
    assert page(view) is Page.RESULT


def test_a_move_that_loses_says_so(qtbot: QtBot, start: Callable[..., EndgameSessionView]) -> None:
    view = start(2, Role.DEFEND)
    play(view, "b5c5")
    assert view.status_label.text() == "That move loses"


def test_show_why_draws_the_refuting_reply_as_an_arrow_and_then_clears_it(
    qtbot: QtBot, start: Callable[..., EndgameSessionView], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "WHY_DISPLAY_MS", 200)
    view = start(2, Role.DEFEND)
    play(view, "b5c5")
    view.why_button.click()
    arrows = view.board.annotations().arrows
    assert len(arrows) == 1
    [((origin, target), colour)] = arrows.items()
    assert colour is AnnotationColor.RED
    assert view.session is not None
    after = view.session.board.copy()
    after.push(M("b5c5"))
    assert after.is_legal(chess.Move(origin, target))  # a real reply to the mistake
    qtbot.waitUntil(lambda: not view.board.annotations().arrows, timeout=2000)


def test_the_arrow_goes_when_the_user_moves_on(
    qtbot: QtBot, start: Callable[..., EndgameSessionView]
) -> None:
    view = start(2, Role.DEFEND)
    play(view, "b5c5")
    view.why_button.click()
    assert view.board.annotations().arrows
    play(view, "b5a6")  # the correct move
    assert not view.board.annotations().arrows and not view.why_button.isVisible()


# --- hints -----------------------------------------------------------------------------


def test_hints_highlight_a_piece_then_show_a_move_and_are_counted(
    qtbot: QtBot, start: Callable[..., EndgameSessionView]
) -> None:
    view = start()
    view.hint_button.click()
    annotations = view.board.annotations()
    assert (
        list(annotations.highlights.values()) == [AnnotationColor.YELLOW] and not annotations.arrows
    )
    [square] = annotations.highlights
    view.hint_button.click()
    [((origin, target), colour)] = view.board.annotations().arrows.items()
    assert colour is AnnotationColor.BLUE and origin == square
    assert view.session is not None and view.session.hints_used == 2
    play(view, chess.Move(origin, target).uci())  # the hinted move is accepted
    assert view.session.user_moves == 1


def test_a_featured_positions_own_text_comes_with_the_first_hint(
    qtbot: QtBot, tb: TablebaseService
) -> None:
    key = "endgames.krpkr_lucena.hint_bridge"
    position = stored(KPK_WIN, Role.ATTACK, PROMOTE, 9, 7, hint_key=key, featured=True)
    selector = FixedSelector()
    selector.next = lambda endgame, role: Choice(  # type: ignore[method-assign]
        "demo", 0, position, transform(position, flip=False, swap=False), position.board.fen()
    )
    view = make_view(qtbot, lambda: tb, selector)
    view.start("demo", Role.ATTACK)
    assert not view.hint_label.isVisible()
    view.hint_button.click()
    assert view.hint_label.isVisible() and view.hint_label.text().startswith("Build the bridge")
    assert view.board.annotations().highlights  # the piece is still shown
    view.hint_button.click()
    assert view.board.annotations().arrows  # level 2 is still a move


# --- the end ---------------------------------------------------------------------------


def test_success_shows_the_summary_and_the_three_buttons(
    qtbot: QtBot, start: Callable[..., EndgameSessionView], sounds: Recorder
) -> None:
    view = start(1)
    view.hint_button.click()
    play(view, "g1g3")  # one mistake
    play(view, "g1g8")  # mate
    assert page(view) is Page.RESULT
    assert view.result_title.text() == "Position solved"
    assert view.accuracy_label.text() == "Accuracy: 33%"  # the hint counts as a mistake
    assert view.hints_label.text() == "Hints used: 1"
    assert view.time_label.text() == "Time: 0:00"
    assert view.result_moves_label.text() == "Moves: 1 (optimal: 1)"
    assert [b.text() for b in (view.next_button, view.retry_button, view.result_back_button)] == [
        "Next position",
        "Retry this position",
        "Back",
    ]
    assert sounds.played[-1] is Sound.SOLVED
    assert not view.board.is_interactive()


def test_next_position_asks_the_selector_and_retry_replays_the_same_one(
    qtbot: QtBot, start: Callable[..., EndgameSessionView]
) -> None:
    view = start(1)
    play(view, "g1g8")
    view.retry_button.click()
    assert page(view) is Page.PLAY
    assert view.board.board().fen() == chess.Board(KQK_MATE).fen()
    assert view.session is not None and view.session.attempts == 0  # fresh counters
    play(view, "g1g8")
    view.next_button.click()
    assert page(view) is Page.PLAY and view.session is not None and view.session.outcome is None


def test_the_position_opens_in_the_analysis_board(
    qtbot: QtBot, start: Callable[..., EndgameSessionView]
) -> None:
    view = start(1)
    session = view.session
    assert session is not None
    play(view, "g1g8")  # mate: the summary has the button too
    with qtbot.waitSignal(view.analysis_requested, timeout=1000) as blocker:
        view.result_analysis_button.click()
    opened = blocker.args[0]
    assert isinstance(opened, Opened)
    assert opened.game.board() == session.picked.board
    assert [m.uci() for m in opened.game.mainline_moves()] == ["g1g8"]
    assert opened.node == (0,) and opened.orientation == view.board.orientation()


def test_back_leaves_the_session(qtbot: QtBot, start: Callable[..., EndgameSessionView]) -> None:
    view = start(1)
    play(view, "g1g8")
    with qtbot.waitSignal(view.back_requested, timeout=1000):
        view.result_back_button.click()
    with qtbot.waitSignal(view.back_requested, timeout=1000):
        view.back_button.click()


def test_a_finished_position_is_recorded_once_with_its_figures(
    qtbot: QtBot, tb: TablebaseService
) -> None:
    statistics = Statistics()
    view = make_view(qtbot, lambda: tb, FixedSelector(1), record=statistics)
    view.start("demo", Role.ATTACK)
    view.hint_button.click()  # one level-1 hint
    play(view, "g1g3")  # one mistake
    play(view, "g1g8")  # mate
    [(type_id, role, attempt)] = statistics.attempts
    assert (type_id, role) == ("demo", Role.ATTACK)
    assert attempt.completed and (attempt.correct_moves, attempt.attempted_moves) == (1, 2)
    assert (attempt.hints_level1, attempt.hints_level2) == (1, 0)
    assert attempt.featured is None  # an ordinary position
    assert attempt.accuracy == 1 / (2 + 1)


def test_resigning_and_running_out_of_moves_are_recorded_as_failures(
    qtbot: QtBot, tb: TablebaseService
) -> None:
    statistics = Statistics()
    view = make_view(qtbot, lambda: tb, FixedSelector(), record=statistics)
    view.start("demo", Role.ATTACK)
    view.resign_button.click()
    [(_, _, attempt)] = statistics.attempts
    assert not attempt.completed and attempt.attempted_moves == 0 and attempt.accuracy == 0.0


def test_a_position_left_unfinished_is_not_recorded(qtbot: QtBot, tb: TablebaseService) -> None:
    statistics = Statistics()
    view = make_view(qtbot, lambda: tb, FixedSelector(), record=statistics)
    view.start("demo", Role.ATTACK)
    play(view, "b4c5")
    view.shutdown()
    assert statistics.attempts == []


def test_a_completed_featured_position_is_recorded_with_its_fingerprint(
    qtbot: QtBot, tb: TablebaseService
) -> None:
    featured = stored(KQK_MATE, Role.ATTACK, Goal(GoalKind.MATE), 3, 1, featured=True)
    statistics = Statistics()
    selector = FixedSelector(1)
    selector.next = lambda endgame, role: Choice(  # type: ignore[method-assign]
        "demo", 1, featured, transform(featured, flip=False, swap=True), featured.board.fen()
    )
    view = make_view(qtbot, lambda: tb, selector, record=statistics)
    view.start("demo", Role.ATTACK)
    play(view, "g8g1")  # the colour-swapped mate: Black's queen takes the mirrored route
    [(_, _, attempt)] = statistics.attempts
    assert attempt.completed and attempt.featured == featured.board.fen()


def test_a_failing_statistics_store_does_not_break_the_summary(
    qtbot: QtBot, tb: TablebaseService, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(type_id: str, role: Role, attempt: Attempt) -> None:
        raise sqlite3.OperationalError("disk full")

    view = make_view(qtbot, lambda: tb, FixedSelector(1), record=broken)
    view.start("demo", Role.ATTACK)
    with caplog.at_level(logging.ERROR):
        play(view, "g1g8")
    assert page(view) is Page.RESULT and view.result_title.text() == "Position solved"
    assert any("could not record" in r.message for r in caplog.records)


def test_running_out_of_the_budget_explains_it(
    qtbot: QtBot, tb: TablebaseService, sounds: Recorder
) -> None:
    tight = EndgameFile("demo", 1, (stored(KPK_WIN, Role.ATTACK, PROMOTE, 1, 7),))
    view = make_view(qtbot, lambda: tb, FixedSelector(), sounds)
    view._catalog = lambda type_id: (ENTRY, tight)
    view.start("demo", Role.ATTACK)
    play(view, "b4c5")  # right, but too slow for a budget of one move
    assert page(view) is Page.RESULT
    assert view.result_title.text() == "Out of moves"
    assert view.result_text.text() == (
        "Out of moves: optimal was 7, budget was 1. The win was still there, but too slow."
    )
    assert sounds.played[-1] is Sound.WRONG


def test_resigning_ends_the_position(
    qtbot: QtBot, start: Callable[..., EndgameSessionView]
) -> None:
    view = start()
    view.resign_button.click()
    assert page(view) is Page.RESULT and view.result_title.text() == "You resigned"
    assert view.accuracy_label.text() == "Accuracy: no moves played"


def test_holding_the_draw_for_the_goal_moves_succeeds(
    qtbot: QtBot, start: Callable[..., EndgameSessionView]
) -> None:
    view = start(2, Role.DEFEND)
    play(view, "b5a6")
    wait_for_turn(qtbot, view)
    assert page(view) is Page.PLAY and view.moves_label.text() == "1 of 2 moves"
    view.hint_button.click()
    view.hint_button.click()
    [((origin, target), _)] = view.board.annotations().arrows.items()
    play(view, chess.Move(origin, target).uci())
    qtbot.waitUntil(lambda: page(view) is Page.RESULT, timeout=3000)
    assert view.result_title.text() == "Position solved"
    assert view.result_moves_label.text() == "Moves: 2 of 2"


def test_a_position_that_starts_with_the_opponents_move_lets_it_play_first(
    qtbot: QtBot, tb: TablebaseService
) -> None:
    opponent_first = EndgameFile(
        "demo", 1, (stored(KPK_WIN.replace(" w ", " b "), Role.ATTACK, PROMOTE, 9, 7),)
    )
    view = make_view(qtbot, lambda: tb)
    view._catalog = lambda type_id: (ENTRY, opponent_first)
    view.start("demo", Role.ATTACK)
    assert (
        view.status_label.text() == "Your opponent is thinking…" and not view.board.is_interactive()
    )
    wait_for_turn(qtbot, view)
    assert view.status_label.text() == "Your move" and view.board.is_interactive()


# --- robustness ------------------------------------------------------------------------


def test_missing_tables_end_in_a_clear_error_with_back_and_a_log_entry(
    qtbot: QtBot, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    empty = TablebaseService(tmp_path)
    view = make_view(qtbot, lambda: empty)
    with caplog.at_level(logging.ERROR):
        view.start("demo", Role.ATTACK)
    assert page(view) is Page.ERROR
    assert view.error_title.text() == "This position cannot be played"
    assert "missing tables" in view.error_text.text() and "bug in the app" in view.error_text.text()
    assert not view.board.is_interactive()
    assert any("endgame session stopped" in r.message for r in caplog.records)
    with qtbot.waitSignal(view.back_requested, timeout=1000):
        view.error_back_button.click()


def test_a_tablebase_gap_found_midway_is_an_error_not_a_crash(
    qtbot: QtBot, tb: TablebaseService, caplog: pytest.LogCaptureFixture
) -> None:
    class Gappy:
        """The real service until the opponent has to reply."""

        def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
            return getattr(tb, name)

        def best_defense(self, board: chess.Board, rng: object):  # type: ignore[no-untyped-def]
            raise RuntimeError("table KQvK vanished")

    view = make_view(qtbot, lambda: Gappy())  # type: ignore[arg-type,return-value]
    view.start("demo", Role.ATTACK)
    with caplog.at_level(logging.ERROR):
        play(view, "b4c5")
        qtbot.waitUntil(lambda: page(view) is Page.ERROR, timeout=5000)
    assert "table KQvK vanished" in view.error_text.text()


def test_an_unknown_type_or_unopenable_service_is_an_error(
    qtbot: QtBot, tb: TablebaseService
) -> None:
    view = make_view(qtbot, lambda: tb)
    view.start("nonsense", Role.ATTACK)
    assert page(view) is Page.ERROR and "nonsense" in view.error_text.text()

    def unavailable() -> TablebaseService:
        raise FileNotFoundError("the tablebases are incomplete")

    other = make_view(qtbot, unavailable)
    other.start("demo", Role.ATTACK)
    assert page(other) is Page.ERROR and "incomplete" in other.error_text.text()


def test_shutdown_discards_a_reply_that_is_still_coming(
    qtbot: QtBot, start: Callable[..., EndgameSessionView]
) -> None:
    view = start()
    play(view, "b4c5")
    view.shutdown()
    qtbot.wait(700)
    assert view.session is None and not view.board.is_interactive()
    assert view.board.board().fen().startswith("7k/8/8/P1K5/8")  # nothing was played after it


def test_texts_follow_the_language(
    qtbot: QtBot, start: Callable[..., EndgameSessionView], german: Path
) -> None:
    view = start()
    assert view.status_label.text() == "Your move" and view.resign_button.text() == "Resign"
    set_language("de")
    assert view.status_label.text() == "Du bist am Zug"
    assert view.resign_button.text() == "Aufgeben"
    set_language("en")
    assert view.status_label.text() == "Your move"
    back = QKeySequence(QKeySequence.StandardKey.Back)  # kept through the new texts
    for button in (view.back_button, view.result_back_button, view.error_back_button):
        assert button.shortcut() == back


def test_every_page_renders(qtbot: QtBot, start: Callable[..., EndgameSessionView]) -> None:
    view = start(1)
    assert not view.grab().isNull()
    play(view, "g1g8")
    assert not view.grab().isNull()

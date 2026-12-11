"""The endgame page's Pure Endgames section and the play view
(src/chess_trainer/ui/pure_endgames_section.py, pure_endgame_view.py; SPEC §12.14, §12.19). The
tables are a fake (`FakeTables`) on the view's real worker thread."""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from dataclasses import replace

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QThread
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QPushButton
from pytestqt.qtbot import QtBot

from chess_trainer import chesscore
from chess_trainer.pieceset import scan_piece_sets
from chess_trainer.pure_endgames import (
    Card,
    Position,
    PureEndgames,
    PureEndgamesError,
    Task,
    load_positions,
)
from chess_trainer.pure_endgames.play import Ending, Failure, Mistake, Phase
from chess_trainer.settings import Autoplay, AutoplayKind, Settings, SettingsStore
from chess_trainer.stats import Streak
from chess_trainer.tablebase.service import MoveEval, Result
from chess_trainer.ui.pure_endgame_help import HELP, PureEndgameHelpDialog
from chess_trainer.ui.pure_endgame_view import PureEndgameView
from chess_trainer.ui.pure_endgames_section import (
    CARD_NAMES,
    LEVELS,
    Level,
    Mark,
    PureCard,
    PureEndgamesSection,
    mark_for,
    ordered,
    thumbnail_fen,
)
from chess_trainer.ui.solving_view import Tone
from chess_trainer.ui.sound import Sound, SoundService
from chess_trainer.ui.theme import default_theme

M = chesscore.Move.from_uci
KRK = "7k/8/6K1/8/8/8/8/R7 w - - 0 1"
"""Ra8# mates at once."""
KQK = "7k/4Q3/6K1/8/8/8/8/8 w - - 0 1"
"""Qf7?? stalemates, Qe8# mates."""
INSTANT = Settings(animation_ms=0, opponent_reply_delay_ms=0, wrong_move_display_ms=0)


def positions(*fens: str) -> PureEndgames:
    card = Card(
        "krk",
        "KRvK",
        Task.WIN,
        tuple(Position(fen, chesscore.WHITE, "test", 0) for fen in fens),
    )
    return PureEndgames((card,), {})


class Recorder:
    def __init__(self) -> None:
        self.played: list[Sound] = []

    def play(self, sound: Sound, gain: float = 1.0) -> None:
        self.played.append(sound)


class FakeTables:
    """Every move a win for White (DTZ 10) and a loss for Black (DTZ -10), but a mate (a win
    in 1), a stalemate (a draw) and the moves in `draws` (a draw for the mover)."""

    def __init__(self, draws: frozenset[str] = frozenset()) -> None:
        self.draws = draws

    def classify_moves(self, board: chesscore.Board) -> list[MoveEval]:
        out = []
        for m in board.legal_moves:
            child = board.copy(stack=False)
            child.push(m)
            if child.is_checkmate():
                out.append(MoveEval(m, Result.WIN, 1))
            elif child.is_stalemate() or m.uci() in self.draws:
                out.append(MoveEval(m, Result.DRAW, 0))
            elif board.turn == chesscore.WHITE:
                out.append(MoveEval(m, Result.WIN, 10))
            else:
                out.append(MoveEval(m, Result.LOSS, -10))
        return out


@pytest.fixture
def make_view(qtbot: QtBot) -> Iterator[object]:
    views: list[PureEndgameView] = []

    def make(
        *fens: str,
        tables: Callable[[Settings], object] | None = None,
        settings: Settings = INSTANT,
    ) -> PureEndgameView:
        store = SettingsStore(None, settings)
        recorder = Recorder()
        helped: list[str] = []
        view = PureEndgameView(
            lambda: positions(*fens),
            tables or (lambda _settings: FakeTables()),  # type: ignore[arg-type]
            store,
            SoundService(lambda: store.current, recorder),
            scan_piece_sets(None),
            rng=random.Random(0),
            help_viewer=lambda card, theme: helped.append(card.id),
        )
        view.recorder = recorder  # type: ignore[attr-defined]
        view.helped = helped  # type: ignore[attr-defined]
        qtbot.addWidget(view)
        view.resize(1100, 700)
        views.append(view)
        return view

    yield make
    for view in views:
        view.shutdown()


def click(view: PureEndgameView, square: chesscore.Square) -> None:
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


def move(view: PureEndgameView, uci: str) -> None:
    m = M(uci)
    click(view, m.from_square)
    click(view, m.to_square)


def ready(qtbot: QtBot, view: PureEndgameView) -> None:
    qtbot.waitUntil(lambda: view.attempt is not None and view.attempt.phase is Phase.YOUR_MOVE)


# --- the section ------------------------------------------------------------------------------


def test_the_section_shows_every_bundled_card(qtbot: QtBot) -> None:
    section = PureEndgamesSection(load_positions, default_theme())
    qtbot.addWidget(section)
    ids = [card.card.id for card in section.cards]
    assert sorted(ids) == sorted(card.id for card in load_positions().cards)
    assert set(ids) == set(LEVELS)  # every bundled card has a level
    assert section.title.text() == "Pure Endgames"
    first = section.cards[0]
    assert first.name_label.text() == "Two Rooks vs King"  # the easiest first
    assert first.goal_label.text() == "The ladder mate"
    assert first.pips.difficulty == 1 and first.pips.toolTip() == "Difficulty 1 of 5"
    with qtbot.waitSignal(section.play_requested) as blocker:
        section.cards[-1].play_button.click()
    assert blocker.args == ["kqkr"]  # the hardest last


def test_cards_go_easiest_first() -> None:
    levels = [LEVELS[card.id] for card in ordered(load_positions().cards)]
    assert levels == sorted(levels, key=lambda level: (level.difficulty, level.learn_by))
    assert all(1 <= level.difficulty <= 5 for level in levels)


def test_the_endgame_rating_badges_the_cards(qtbot: QtBot) -> None:
    section = PureEndgamesSection(load_positions, default_theme())
    qtbot.addWidget(section)
    assert all(card.mark is None for card in section.cards)
    section.set_rating(1100)
    marks = {card.card.id: card.mark for card in section.cards}
    assert marks["krk"] is Mark.SHOULD_KNOW and marks["kpk_draw"] is Mark.SHOULD_KNOW
    assert marks["kqkp"] is Mark.NEXT and marks["krkp"] is Mark.NEXT  # 1300, 1400
    assert marks["lucena"] is None and marks["kqkr"] is None  # beyond the next 300
    card = next(c for c in section.cards if c.card.id == "kqkp")
    assert card.badge.text() == "Next to learn"
    section.set_rating(None)
    assert all(card.mark is None for card in section.cards)


def test_mark_for() -> None:
    level = Level(3, 1500)
    assert mark_for(level, 1500) is Mark.SHOULD_KNOW
    assert mark_for(level, 1200) is Mark.NEXT
    assert mark_for(level, 1199) is None
    assert mark_for(None, 1500) is None and mark_for(level, None) is None


def test_a_file_that_does_not_read_shows_the_reason(qtbot: QtBot) -> None:
    def broken() -> PureEndgames:
        raise PureEndgamesError("not JSON")

    section = PureEndgamesSection(broken, default_theme())
    qtbot.addWidget(section)
    assert section.cards == []
    assert "not JSON" in section.problem_label.text()
    assert not section.problem_label.isHidden()


# --- the play view ----------------------------------------------------------------------------

KR_OPEN = "8/8/8/3k4/8/8/8/K1R5 w - - 0 1"
"""K+R v K: the opponent replies."""


def test_a_mate_succeeds(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KRK)  # type: ignore[operator]
    view.start("krk")
    assert view.status()[0] == "Preparing the endgame…"
    ready(qtbot, view)
    assert view.task_label.text() == "White to play and win"
    assert view.progress_text() == "0 moves"
    move(view, "a1a8")
    assert view.attempt.ending is Ending.CHECKMATE
    assert view.status_label.text() == "Checkmate"
    assert Sound.SOLVED in view.recorder.played


def test_a_mistake_is_shown_and_taken_back(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KQK)  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    move(view, "e7f7")  # stalemate
    assert view.attempt.mistake is Mistake.STALEMATE
    assert view.status() == ("That move stalemates: try again", Tone.BAD)
    assert Sound.WRONG in view.recorder.played
    qtbot.waitUntil(lambda: not view.board.board().move_stack)  # animated back
    assert view.attempt.phase is Phase.YOUR_MOVE and view.board.is_interactive()
    assert not view.first_button.isEnabled()  # a wrong move is not in the history
    move(view, "e7e8")
    assert view.attempt.ending is Ending.CHECKMATE


def test_a_lost_win_is_named(qtbot: QtBot, make_view: object) -> None:
    view = make_view(  # type: ignore[operator]
        KR_OPEN, tables=lambda _settings: FakeTables(frozenset({"c1c5"}))
    )
    view.start("krk")
    ready(qtbot, view)
    move(view, "c1c5")
    assert view.status()[0] == "That move gives up the win: try again"


def test_a_position_with_no_winning_move_left_is_a_failed_draw(
    qtbot: QtBot, make_view: object
) -> None:
    """Two plies before the 50-move rule no move can win in time (the fake tables count every
    rook move a win in 10): the game is a draw and the position failed; the board takes no
    moves, nothing advances by itself, and Retry plays it again."""
    view = make_view("8/8/8/3k4/8/8/8/K1R5 w - - 98 50")  # type: ignore[operator]
    view.start("krk")
    qtbot.waitUntil(lambda: view.attempt is not None and view.attempt.phase is Phase.FAILED)
    assert view.attempt.failure is Failure.FIFTY_MOVES
    assert view.status() == (
        "Draw by the 50-move rule: the win can no longer be completed in time. Position failed",
        Tone.BAD,
    )
    assert Sound.WRONG in view.recorder.played
    assert not view.board.is_interactive() and not view.hint_button.isEnabled()
    assert view.retry_button.isEnabled() and view.next_button.isEnabled()
    first = view.attempt
    view.retry()
    assert view.attempt is not first and view.attempt.phase is Phase.FAILED


def test_the_opponent_replies_on_the_worker(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KR_OPEN)  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    move(view, "c1c2")
    assert view.status() == ("Correct", Tone.GOOD)
    qtbot.waitUntil(lambda: view.attempt.phase is Phase.YOUR_MOVE)
    assert len(view.attempt.board.move_stack) == 2
    assert view.progress_text() == "1 move"
    assert view.status()[0] == "Your move"


def test_retry_and_next(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KRK, KQK)  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    first = view.attempt.position
    move(view, "a1a8" if first.fen == KRK else "e7e8")
    view.retry_button.click()
    assert view.attempt.position is first
    assert view.attempt.phase is Phase.YOUR_MOVE  # no probe
    view.next_button.click()
    assert view.attempt.position is not first
    ready(qtbot, view)


def solve(view: PureEndgameView) -> None:
    move(view, "a1a8" if view.attempt.position.fen == KRK else "e7e8")  # type: ignore[union-attr]


def test_the_streak_counts_perfect_positions_since_the_card_was_opened(
    qtbot: QtBot, make_view: object
) -> None:
    """§12.19: a hint breaks it, a position left unfinished does neither, and opening the card
    starts again; it lives in memory only."""
    view = make_view(KRK, KQK)  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    streak = view.streak_label
    assert streak.isVisibleTo(view) and streak.text() == "Streak 0 · best 0"
    assert streak.toolTip().endswith("not saved")
    for expected in ("Streak 1 · best 1", "Streak 2 · best 2"):
        solve(view)
        assert streak.text() == expected
        view.next_button.click()
        ready(qtbot, view)
    view.next_button.click()  # left unfinished
    ready(qtbot, view)
    assert streak.text() == "Streak 2 · best 2"
    view.hint_button.click()
    assert streak.text() == "Streak 0 · best 2"
    solve(view)  # not perfect: no hit
    assert streak.text() == "Streak 0 · best 2"
    view.retry_button.click()
    solve(view)
    assert streak.text() == "Streak 1 · best 2"
    view.start("krk")  # the card opened again
    ready(qtbot, view)
    assert view.streak == Streak() and streak.text() == "Streak 0 · best 0"


def test_a_mistake_or_a_failed_position_breaks_the_streak(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KQK)  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    move(view, "e7e8")
    view.next_button.click()
    ready(qtbot, view)
    assert view.streak == Streak(1, 1, 0)
    move(view, "e7f7")  # stalemates: taken back
    assert view.streak == Streak(0, 1, 1) and view.streak_label.text() == "Streak 0 · best 1"

    # no move can win in time (as in test_a_position_with_no_winning_move_left_is_a_failed_draw)
    dead_end = "8/8/8/3k4/8/8/8/K1R5 w - - 98 50"
    failed = make_view(KRK, dead_end)  # type: ignore[operator]
    failed.start("krk")

    def served(phase: Phase) -> bool:
        return failed.attempt is not None and failed.attempt.phase is phase

    qtbot.waitUntil(lambda: served(Phase.YOUR_MOVE) or served(Phase.FAILED))
    if failed.attempt.position.fen == dead_end:
        failed.next_button.click()  # KRK first
        ready(qtbot, failed)
    move(failed, "a1a8")
    assert failed.streak == Streak(1, 1, 0)
    failed.next_button.click()
    qtbot.waitUntil(lambda: served(Phase.FAILED))
    assert failed.streak == Streak(0, 1, 1)


def autoplay(mode: Autoplay) -> Settings:
    return INSTANT.replace(autoplay_endgames=mode, auto_advance_delay_ms=0)


def test_autoplay_on_completion_serves_the_next_position(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KRK, KQK, settings=autoplay(Autoplay.COMPLETION))  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    first = view.attempt.position
    view.hint_button.click()  # not perfect: on completion it goes on all the same
    move(view, "a1a8" if first.fen == KRK else "e7e8")
    qtbot.waitUntil(lambda: view.attempt.position is not first)


def test_autoplay_on_success_serves_the_next_position_after_a_perfect_one(
    qtbot: QtBot, make_view: object
) -> None:
    view = make_view(KRK, settings=autoplay(Autoplay.SUCCESS))  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    first = view.attempt
    move(view, "a1a8")
    qtbot.waitUntil(lambda: view.attempt is not first)


@pytest.mark.parametrize("hint", [False, True])
def test_autoplay_on_success_waits_after_a_mistake_or_a_hint(
    qtbot: QtBot, make_view: object, hint: bool
) -> None:
    view = make_view(KQK, settings=autoplay(Autoplay.SUCCESS))  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    first = view.attempt
    if hint:
        view.hint_button.click()
    else:
        move(view, "e7f7")  # stalemates: taken back
        qtbot.waitUntil(lambda: view.board.is_interactive())
    move(view, "e7e8")
    assert first.phase is Phase.SUCCESS and not first.perfect
    qtbot.wait(30)
    assert view.attempt is first and view.next_button.isEnabled()
    view.autoplay_box.choose(Autoplay.COMPLETION)  # a new choice applies at once
    qtbot.waitUntil(lambda: view.attempt is not first)


def test_autoplay_off_waits_for_next_position(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KRK, settings=autoplay(Autoplay.OFF))  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    first = view.attempt
    move(view, "a1a8")
    qtbot.wait(30)
    assert view.attempt is first
    view.next_button.click()
    assert view.attempt is not first


def test_the_autoplay_box_shows_and_saves_the_endgames_setting(
    qtbot: QtBot, make_view: object
) -> None:
    view = make_view(KRK, settings=autoplay(Autoplay.SUCCESS))  # type: ignore[operator]
    box = view.autoplay_box
    assert box.kind is AutoplayKind.ENDGAMES and box.value() is Autoplay.SUCCESS
    texts = [box.combo.itemText(row) for row in range(box.combo.count())]
    assert texts == ["Off", "On success", "On completion"]
    assert box.combo.currentText() == "On success"
    box.combo.activated.emit(0)
    assert box.value() is Autoplay.OFF


def test_leaving_stops_the_worker(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KRK)  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    with qtbot.waitSignal(view.back_requested):
        view.back_button.click()
    assert view.attempt is None
    assert view._thread is None


def test_each_card_played_frees_its_worker(qtbot: QtBot, make_view: object) -> None:
    """A stopped worker thread, its worker and its request signals are freed: playing card
    after card leaves nothing behind on the view."""
    view = make_view(KRK)  # type: ignore[operator]
    workers: list[QObject] = []
    for _ in range(3):
        view.start("krk")
        ready(qtbot, view)
        assert view._thread is not None
        workers.append(view._thread.worker)
        view.shutdown()
    qtbot.waitUntil(lambda: not view.findChildren(QThread))
    assert not [child for child in view.children() if type(child).__name__ == "_Requests"]
    assert not any(shiboken6.isValid(worker) for worker in workers)


def test_an_unknown_card_or_missing_tables_show_a_message(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KRK)  # type: ignore[operator]
    view.start("nope")
    assert view.attempt is None
    assert view.status()[0].startswith("This position cannot be played")
    missing = make_view(KRK, tables=lambda _settings: "no tables here")  # type: ignore[operator]
    missing.start("krk")
    qtbot.waitUntil(lambda: missing._error is not None)
    assert missing.status() == ("This position cannot be played (no tables here).", Tone.BAD)


def test_the_analysis_button_sends_the_moves(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KR_OPEN)  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    move(view, "c1c2")
    qtbot.waitUntil(lambda: view.attempt.phase is Phase.YOUR_MOVE)
    with qtbot.waitSignal(view.analysis_requested) as blocker:
        view.analysis_button.click()
    opened = blocker.args[0]
    assert opened.name == "Pure endgame: Rook vs King"
    assert len(opened.node) == 2  # the position after both moves is shown


def test_a_premove_is_played_after_the_reply(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KR_OPEN)  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    move(view, "c1c2")
    assert view.attempt.phase is Phase.THINKING
    assert view.board.premove_color() == chesscore.WHITE
    move(view, "a1a2")  # entered while the opponent thinks
    assert view.board.premove() == M("a1a2")
    qtbot.waitUntil(lambda: len(view.attempt.board.move_stack) >= 3)
    assert view.attempt.board.move_stack[2] == M("a1a2")
    assert view.board.premove() is None


def test_no_premoves_when_they_are_off(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KR_OPEN)  # type: ignore[operator]
    view._settings.update(premoves=False)
    view.start("krk")
    ready(qtbot, view)
    move(view, "c1c2")
    assert view.board.premove_color() is None


def test_navigation_steps_through_the_moves(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KR_OPEN)  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    assert not any(b.isEnabled() for b in view._nav_buttons())
    move(view, "c1c2")
    qtbot.waitUntil(lambda: view.attempt.phase is Phase.YOUR_MOVE)
    assert view.first_button.isEnabled() and not view.last_button.isEnabled()
    view.previous_button.click()
    assert view.board.board().move_stack == view.attempt.board.move_stack[:1]
    assert not view.board.is_interactive() and view.board.premove_color() is None
    assert not view.hint_button.isEnabled()
    view.first_button.click()
    assert not view.board.board().move_stack
    view.forward_button.click()
    view.last_button.click()
    assert view.board.board().move_stack == view.attempt.board.move_stack
    assert view.board.is_interactive() and view.hint_button.isEnabled()


def test_a_reply_returns_the_board_to_the_live_position(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KR_OPEN)  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    move(view, "c1c2")
    view.go_to_first()  # while the opponent thinks
    qtbot.waitUntil(lambda: view.attempt.phase is Phase.YOUR_MOVE)
    assert len(view.board.board().move_stack) == 2
    assert view.board.is_interactive()


def test_the_hint_shows_the_piece_then_the_move(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KRK)  # type: ignore[operator]
    view.start("krk")
    ready(qtbot, view)
    view.hint_button.click()
    annotations = view.board.annotations()
    assert annotations.highlights and not annotations.arrows
    view.hint_button.click()
    assert view.board.annotations().arrows
    assert not view.hint_button.isEnabled()
    move(view, "a1a8")  # the hint (the mate) costs nothing
    assert view.attempt.ending is Ending.CHECKMATE


def test_the_help_button_opens_the_cards_help(qtbot: QtBot, make_view: object) -> None:
    view = make_view(KRK)  # type: ignore[operator]
    assert not view.help_button.isEnabled()
    view.start("krk")
    view.help_button.click()
    assert view.helped == ["krk"]


def test_every_card_has_help_with_valid_diagrams() -> None:
    assert set(HELP) == set(CARD_NAMES)
    for steps in HELP.values():
        for step in steps:
            if step.fen is not None:
                assert chesscore.Board(step.fen).is_valid(), step.fen


@pytest.mark.parametrize("card_id", sorted(HELP))
def test_the_help_window_shows_the_steps_and_only_close(qtbot: QtBot, card_id: str) -> None:
    card = Card(card_id, "KvK", Task.WIN, ())
    dialog = PureEndgameHelpDialog(card, default_theme())
    qtbot.addWidget(dialog)
    steps = HELP[card_id]
    assert len(dialog.paragraphs) == len(steps)
    assert len(dialog.diagrams) == sum(step.fen is not None for step in steps)
    assert dialog.title_label.text() == dialog.windowTitle().removeprefix("How to play: ")
    buttons = dialog.findChildren(QPushButton)
    assert buttons == [dialog.close_button] and dialog.close_button.text() == "Close"
    with qtbot.waitSignal(dialog.rejected):
        dialog.close_button.click()


def test_every_card_shows_its_textbook_position(qtbot: QtBot) -> None:
    section = PureEndgamesSection(load_positions, default_theme())
    qtbot.addWidget(section)
    for card in section.cards:
        assert card.thumbnail_board is not None, card.card.id
        assert card.thumbnail_board.fen() == thumbnail_fen(card.card.id)
        assert not card.thumbnail.pixmap().isNull()
    first = section.cards[0].thumbnail.pixmap().cacheKey()
    dark = replace(default_theme(), light="#888888", dark="#222222")
    section.set_theme(dark)
    assert section.cards[0].thumbnail.pixmap().cacheKey() != first  # painted again


def test_every_card_is_laid_out_the_same_at_any_width(qtbot: QtBot) -> None:
    section = PureEndgamesSection(load_positions, default_theme())
    qtbot.addWidget(section)
    section.set_rating(1100)  # some cards badged, some not
    section.show()

    def layout(card: PureCard) -> tuple[object, ...]:
        parts = (
            card.thumbnail,
            card.name_label,
            card.goal_label,
            card.pips,
            card.badge,
            card.play_button,
        )
        return (card.size().toTuple(), *(part.geometry().getRect() for part in parts))

    def layouts() -> set[tuple[object, ...]]:
        return {layout(card) for card in section.cards}

    for width in (720, 400):
        section.resize(width, 2000)
        qtbot.wait(10)
        found = layouts()
        assert len(found) == 1, width
    badges = {card.badge.size().toTuple() for card in section.cards}
    assert len(badges) == 1  # one size for both texts


def test_thumbnails_follow_the_screens_pixel_ratio(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Painted for the screen the card is on: sharp on a 2x screen, again after a move."""
    section = PureEndgamesSection(load_positions, default_theme())
    qtbot.addWidget(section)
    section.show()
    card = section.cards[0]
    assert card._painted_ratio == card.devicePixelRatioF()
    monkeypatch.setattr(PureCard, "devicePixelRatioF", lambda _self: 2.0)  # on a 2x screen now
    QApplication.sendEvent(card, QEvent(QEvent.Type.DevicePixelRatioChange))
    # what was painted (QLabel.pixmap() converts to the label's own, 1x, screen)
    assert card._painted_ratio == 2.0
    assert card.thumbnail_board is not None
    painted = section._boards.pixmap(card.thumbnail_board, card.thumbnail.width(), 2.0)
    assert painted.width() == 2 * card.thumbnail.width() and painted.devicePixelRatio() == 2.0

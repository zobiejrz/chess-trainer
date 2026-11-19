import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from chess_trainer import chesscore
from chess_trainer.ui.annotations import AnnotationColor
from chess_trainer.ui.board import (
    ChessBoardWidget,
    SquareMark,
    _move_pairs,
    _transition,
    annotation_color,
)
from chess_trainer.ui.theme import default_theme

LEFT = Qt.MouseButton.LeftButton
NO_BUTTON = Qt.MouseButton.NoButton
PROMOTION_FEN = "1n5k/P7/8/8/8/8/8/K7 w - - 0 1"


@pytest.fixture
def widget(qtbot: QtBot) -> ChessBoardWidget:
    board = ChessBoardWidget(default_theme())
    qtbot.addWidget(board)
    board.resize(400, 400)
    board.set_animation_ms(0)
    return board


def send(
    widget: ChessBoardWidget,
    kind: QEvent.Type,
    pos: QPointF,
    button: Qt.MouseButton = LEFT,
    buttons: Qt.MouseButton = LEFT,
) -> None:
    event = QMouseEvent(kind, pos, widget.mapToGlobal(pos), button, buttons, Qt.KeyboardModifier(0))
    QApplication.sendEvent(widget, event)


def centre(widget: ChessBoardWidget, square: chesscore.Square) -> QPointF:
    return QPointF(widget.square_rect(square).center())


def click(widget: ChessBoardWidget, square: chesscore.Square) -> None:
    pos = centre(widget, square)
    send(widget, QEvent.Type.MouseButtonPress, pos)
    send(widget, QEvent.Type.MouseButtonRelease, pos, buttons=NO_BUTTON)


def drag(
    widget: ChessBoardWidget, from_square: chesscore.Square, to_square: chesscore.Square
) -> None:
    start, end = centre(widget, from_square), centre(widget, to_square)
    send(widget, QEvent.Type.MouseButtonPress, start)
    send(widget, QEvent.Type.MouseMove, (start + end) / 2, NO_BUTTON)
    send(widget, QEvent.Type.MouseMove, end, NO_BUTTON)
    send(widget, QEvent.Type.MouseButtonRelease, end, buttons=NO_BUTTON)


def record_moves(widget: ChessBoardWidget) -> list[chesscore.Move]:
    moves: list[chesscore.Move] = []
    widget.move_made.connect(moves.append)
    return moves


# -- Geometry --------------------------------------------------------------------------------


@pytest.mark.parametrize("orientation", chesscore.COLORS)
def test_square_geometry_round_trips(
    widget: ChessBoardWidget, orientation: chesscore.Color
) -> None:
    widget.set_orientation(orientation)
    for square in chesscore.SQUARES:
        assert widget.square_at(centre(widget, square)) == square
    bottom_left = widget.square_at(QPointF(widget.board_rect().bottomLeft()) + QPointF(1, -1))
    assert bottom_left == (chesscore.A1 if orientation == chesscore.WHITE else chesscore.H8)


def test_board_stays_square_and_centred(widget: ChessBoardWidget) -> None:
    widget.resize(500, 300)
    assert widget.square_size() == 37
    assert widget.board_rect().getRect() == (102, 2, 296, 296)
    assert widget.square_at(QPointF(10, 150)) is None
    assert widget.heightForWidth(321) == 321


def test_orientation_defaults_to_side_to_move(widget: ChessBoardWidget) -> None:
    board = chesscore.Board()
    board.push_uci("e2e4")
    widget.set_board(board)
    assert widget.orientation() == chesscore.BLACK
    widget.set_board(board, orientation=chesscore.WHITE)
    assert widget.orientation() == chesscore.WHITE
    widget.flip()
    assert widget.orientation() == chesscore.BLACK


# -- User input ------------------------------------------------------------------------------


def test_click_click_move(widget: ChessBoardWidget) -> None:
    moves = record_moves(widget)
    click(widget, chesscore.G1)
    assert widget.selected_square() == chesscore.G1
    click(widget, chesscore.F3)
    assert moves == [chesscore.Move.from_uci("g1f3")]
    assert widget.board().peek() == moves[0]
    assert widget.selected_square() is None


def test_click_selected_piece_again_deselects(widget: ChessBoardWidget) -> None:
    click(widget, chesscore.E2)
    click(widget, chesscore.E2)
    assert widget.selected_square() is None


def test_click_elsewhere_deselects_and_other_piece_reselects(widget: ChessBoardWidget) -> None:
    click(widget, chesscore.E2)
    click(widget, chesscore.D2)
    assert widget.selected_square() == chesscore.D2
    click(widget, chesscore.E5)
    assert widget.selected_square() is None


def test_only_side_to_move_can_be_selected(widget: ChessBoardWidget) -> None:
    click(widget, chesscore.E7)
    assert widget.selected_square() is None


def test_drag_and_drop_move(widget: ChessBoardWidget) -> None:
    moves = record_moves(widget)
    drag(widget, chesscore.E2, chesscore.E4)
    assert moves == [chesscore.Move.from_uci("e2e4")]
    assert not widget.is_animating()


def test_illegal_drop_snaps_back(widget: ChessBoardWidget) -> None:
    moves = record_moves(widget)
    drag(widget, chesscore.E2, chesscore.E5)
    assert moves == []
    assert widget.board() == chesscore.Board()
    assert widget.selected_square() is None


def test_drop_on_origin_keeps_selection(widget: ChessBoardWidget) -> None:
    start = centre(widget, chesscore.E2)
    send(widget, QEvent.Type.MouseButtonPress, start)
    send(widget, QEvent.Type.MouseMove, start + QPointF(30, 0), NO_BUTTON)
    send(widget, QEvent.Type.MouseButtonRelease, start, buttons=NO_BUTTON)
    assert widget.selected_square() == chesscore.E2


def test_non_interactive_ignores_input(widget: ChessBoardWidget) -> None:
    moves = record_moves(widget)
    widget.set_interactive(False)
    drag(widget, chesscore.E2, chesscore.E4)
    click(widget, chesscore.E2)
    assert moves == []
    assert widget.selected_square() is None


def test_right_click_cancels_selection(widget: ChessBoardWidget) -> None:
    click(widget, chesscore.E2)
    right = Qt.MouseButton.RightButton
    send(widget, QEvent.Type.MouseButtonPress, centre(widget, chesscore.E4), right, right)
    assert widget.selected_square() is None


# -- Promotion -------------------------------------------------------------------------------


def test_promotion_by_drag_opens_picker(widget: ChessBoardWidget) -> None:
    widget.set_board(chesscore.Board(PROMOTION_FEN))
    moves = record_moves(widget)
    drag(widget, chesscore.A7, chesscore.A8)
    assert widget.is_promotion_pending()
    assert moves == []
    rects = widget.promotion_rects()
    assert [piece_type for piece_type, _ in rects] == [
        chesscore.QUEEN,
        chesscore.KNIGHT,
        chesscore.ROOK,
        chesscore.BISHOP,
    ]
    assert rects[0][1] == widget.square_rect(chesscore.A8)
    assert rects[3][1] == widget.square_rect(chesscore.A5)
    send(widget, QEvent.Type.MouseButtonPress, QPointF(rects[1][1].center()))
    assert moves == [chesscore.Move.from_uci("a7a8n")]
    assert not widget.is_promotion_pending()


def test_promotion_capture_by_click(widget: ChessBoardWidget) -> None:
    widget.set_board(chesscore.Board(PROMOTION_FEN))
    moves = record_moves(widget)
    click(widget, chesscore.A7)
    click(widget, chesscore.B8)
    rook = dict(widget.promotion_rects())[chesscore.ROOK]
    send(widget, QEvent.Type.MouseButtonPress, QPointF(rook.center()))
    assert moves == [chesscore.Move.from_uci("a7b8r")]


def test_promotion_picker_grows_from_bottom_when_promoting_downwards(
    widget: ChessBoardWidget,
) -> None:
    widget.set_board(chesscore.Board("8/8/8/8/8/7k/p7/7K b - - 0 1"), orientation=chesscore.WHITE)
    drag(widget, chesscore.A2, chesscore.A1)
    rects = widget.promotion_rects()
    assert rects[0][1] == widget.square_rect(chesscore.A1)
    assert rects[3][1] == widget.square_rect(chesscore.A4)


def test_promotion_cancelled_by_clicking_outside(widget: ChessBoardWidget) -> None:
    widget.set_board(chesscore.Board(PROMOTION_FEN))
    moves = record_moves(widget)
    drag(widget, chesscore.A7, chesscore.A8)
    click(widget, chesscore.H1)
    assert not widget.is_promotion_pending()
    assert moves == []
    assert widget.board() == chesscore.Board(PROMOTION_FEN)


def test_promotion_cancelled_by_escape(widget: ChessBoardWidget) -> None:
    widget.set_board(chesscore.Board(PROMOTION_FEN))
    drag(widget, chesscore.A7, chesscore.A8)
    escape = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier(0))
    QApplication.sendEvent(widget, escape)
    assert not widget.is_promotion_pending()


# -- Programmatic moves and animation --------------------------------------------------------


def test_play_move_animates_then_signals(qtbot: QtBot, widget: ChessBoardWidget) -> None:
    widget.set_animation_ms(30)
    with qtbot.waitSignal(widget.animation_finished, timeout=2000):
        widget.play_move(chesscore.Move.from_uci("e2e4"))
        assert widget.is_animating()
        assert widget.board().peek() == chesscore.Move.from_uci("e2e4")
    assert not widget.is_animating()


def test_unanimated_moves_signal_synchronously(widget: ChessBoardWidget) -> None:
    finished: list[bool] = []
    widget.animation_finished.connect(lambda: finished.append(True))
    widget.set_animation_ms(500)
    widget.play_move(chesscore.Move.from_uci("e2e4"), animate=False)
    assert finished == [True]
    assert not widget.is_animating()


def test_play_illegal_move_raises(widget: ChessBoardWidget) -> None:
    with pytest.raises(ValueError, match="illegal move e2e5"):
        widget.play_move(chesscore.Move.from_uci("e2e5"))


def test_moves_queue_in_order(qtbot: QtBot, widget: ChessBoardWidget) -> None:
    widget.set_animation_ms(20)
    finished: list[bool] = []
    widget.animation_finished.connect(lambda: finished.append(True))
    for uci in ("e2e4", "e7e5", "g1f3"):
        widget.play_move(chesscore.Move.from_uci(uci))
    qtbot.waitUntil(lambda: not widget.is_animating(), timeout=2000)
    assert finished == [True]
    assert [move.uci() for move in widget.board().move_stack] == ["e2e4", "e7e5", "g1f3"]


def test_input_completes_running_animation(widget: ChessBoardWidget) -> None:
    widget.set_animation_ms(60_000)
    finished: list[bool] = []
    widget.animation_finished.connect(lambda: finished.append(True))
    widget.play_move(chesscore.Move.from_uci("e2e4"))
    widget.play_move(chesscore.Move.from_uci("e7e5"))
    click(widget, chesscore.G1)
    assert not widget.is_animating()
    assert finished == [True]
    assert widget.selected_square() == chesscore.G1


def test_reject_move_shows_wrong_then_takes_back(qtbot: QtBot, widget: ChessBoardWidget) -> None:
    widget.set_animation_ms(20)
    moves = record_moves(widget)
    widget.move_made.connect(lambda move: widget.reject_move(100))
    drag(widget, chesscore.E2, chesscore.E4)
    assert moves == [chesscore.Move.from_uci("e2e4")]
    assert widget.board() == chesscore.Board()  # logically taken back at once
    qtbot.waitUntil(lambda: widget.marks() == {chesscore.E4: SquareMark.WRONG}, timeout=1000)
    with qtbot.waitSignal(widget.animation_finished, timeout=2000):
        pass
    assert widget.marks() == {}
    assert widget.board() == chesscore.Board()


def test_reject_without_move_raises(widget: ChessBoardWidget) -> None:
    with pytest.raises(IndexError):
        widget.reject_move(100)


def test_undo_move(widget: ChessBoardWidget) -> None:
    widget.play_move(chesscore.Move.from_uci("e2e4"))
    assert widget.undo_move() == chesscore.Move.from_uci("e2e4")
    assert widget.board() == chesscore.Board()
    with pytest.raises(IndexError):
        widget.undo_move()


def test_set_board_discards_queue_silently(widget: ChessBoardWidget) -> None:
    widget.set_animation_ms(60_000)
    finished: list[bool] = []
    widget.animation_finished.connect(lambda: finished.append(True))
    widget.play_move(chesscore.Move.from_uci("e2e4"))
    widget.set_mark(chesscore.E4, SquareMark.CORRECT)
    widget.set_board(chesscore.Board())
    assert not widget.is_animating()
    assert finished == []
    assert widget.marks() == {}


def test_programmatic_move_cancels_selection(widget: ChessBoardWidget) -> None:
    click(widget, chesscore.E2)
    widget.play_move(chesscore.Move.from_uci("g1f3"))
    assert widget.selected_square() is None


def test_last_move_falls_back_to_given_move(widget: ChessBoardWidget) -> None:
    setup = chesscore.Move.from_uci("e2e4")
    board = chesscore.Board()
    board.push(setup)
    widget.set_board(chesscore.Board(board.fen()), last_move=setup)
    assert widget._last_move(widget.board()) == setup
    widget.play_move(chesscore.Move.from_uci("e7e5"))
    assert widget._last_move(widget.board()) == chesscore.Move.from_uci("e7e5")
    widget.undo_move()
    assert widget._last_move(widget.board()) == setup


# -- Transitions -----------------------------------------------------------------------------


def _forward(fen: str, uci: str) -> tuple[chesscore.Board, chesscore.Board, chesscore.Move]:
    before = chesscore.Board(fen)
    move = chesscore.Move.from_uci(uci)
    after = before.copy()
    after.push(move)
    return before, after, move


def test_transition_castling_moves_rook() -> None:
    before, after, move = _forward("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", "e1c1")
    transition = _transition(before, after, _move_pairs(before, move))
    assert {(a, b) for _, a, b in transition.movers} == {
        (chesscore.E1, chesscore.C1),
        (chesscore.A1, chesscore.D1),
    }
    assert transition.fade_out == ()
    assert transition.fade_in == frozenset()


def test_transition_en_passant_fades_captured_pawn() -> None:
    before, after, move = _forward("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "e5d6")
    transition = _transition(before, after, _move_pairs(before, move))
    assert transition.fade_out == (
        (chesscore.Piece(chesscore.PAWN, chesscore.BLACK), chesscore.D5),
    )


def test_transition_reverse_capture_fades_piece_back_in() -> None:
    before, after, move = _forward(PROMOTION_FEN, "a7b8q")
    reverse = [(b, a) for a, b in _move_pairs(before, move)]
    transition = _transition(after, before, reverse)
    assert transition.movers == (
        (chesscore.Piece(chesscore.QUEEN, chesscore.WHITE), chesscore.B8, chesscore.A7),
    )
    assert transition.fade_in == frozenset({chesscore.B8})


def test_paints_every_state(widget: ChessBoardWidget) -> None:
    mate = "r1bqkb1r/pppp1Qpp/2n2n2/4p3/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 0 4"
    widget.set_board(chesscore.Board(mate))
    widget.set_mark(chesscore.F7, SquareMark.CORRECT)
    assert not widget.grab().isNull()
    widget.set_board(chesscore.Board(PROMOTION_FEN))
    click(widget, chesscore.A7)
    assert not widget.grab().isNull()
    send(widget, QEvent.Type.MouseButtonPress, centre(widget, chesscore.A7))
    send(widget, QEvent.Type.MouseMove, centre(widget, chesscore.B5), NO_BUTTON)
    assert not widget.grab().isNull()
    send(widget, QEvent.Type.MouseButtonRelease, centre(widget, chesscore.A8), buttons=NO_BUTTON)
    assert not widget.grab().isNull()
    widget.set_board(chesscore.Board())
    widget.set_animation_ms(60_000)
    widget.play_move(chesscore.Move.from_uci("e2e4"))
    assert not widget.grab().isNull()


def test_capture_targets_are_marked_including_en_passant(widget: ChessBoardWidget) -> None:
    # 1.e4 d5 2.e5 f5: exf6 e.p. captures on an empty square, e6 is a quiet push.
    widget.set_board(
        chesscore.Board("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3")
    )
    click(widget, chesscore.E5)
    assert widget.legal_targets() == {chesscore.E6: False, chesscore.F6: True}


# -- Premoves (SPEC §7 rule 3a) --------------------------------------------------------------

M = chesscore.Move.from_uci
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"


@pytest.fixture
def premoving(widget: ChessBoardWidget) -> ChessBoardWidget:
    """Black to move; White (at the bottom) may premove and has no other input."""
    widget.set_board(chesscore.Board(AFTER_E4), orientation=chesscore.WHITE)
    widget.set_interactive(False)
    widget.set_premove_color(chesscore.WHITE)
    return widget


def press_key(widget: ChessBoardWidget, key: Qt.Key) -> None:
    event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier(0))
    QApplication.sendEvent(widget, event)


def test_premove_by_click_is_queued_not_played(premoving: ChessBoardWidget) -> None:
    moves = record_moves(premoving)
    click(premoving, chesscore.G1)
    assert premoving.selected_square() == chesscore.G1
    assert premoving.legal_targets() == {
        chesscore.E2: False,
        chesscore.F3: False,
        chesscore.H3: False,
    }
    click(premoving, chesscore.F3)
    assert premoving.premove() == M("g1f3")
    assert moves == []
    assert premoving.board() == chesscore.Board(AFTER_E4)
    assert premoving.selected_square() is None


def test_premove_by_drag_onto_own_piece(premoving: ChessBoardWidget) -> None:
    drag(premoving, chesscore.D1, chesscore.D2)  # a recapture on d2, should Black take there
    assert premoving.premove() == M("d1d2")


def test_clicking_own_piece_while_premoving_selects_it(premoving: ChessBoardWidget) -> None:
    click(premoving, chesscore.D1)
    click(premoving, chesscore.D2)
    assert premoving.premove() is None
    assert premoving.selected_square() == chesscore.D2


def test_only_premove_side_can_premove(widget: ChessBoardWidget) -> None:
    widget.set_board(chesscore.Board(AFTER_E4), orientation=chesscore.WHITE)
    widget.set_interactive(False)
    click(widget, chesscore.G1)  # no premove side
    assert widget.selected_square() is None
    widget.set_premove_color(chesscore.WHITE)
    click(widget, chesscore.G8)  # the side to move, while input is blocked
    assert widget.selected_square() is None


def test_new_premove_replaces_old(premoving: ChessBoardWidget) -> None:
    click(premoving, chesscore.G1)
    click(premoving, chesscore.F3)
    drag(premoving, chesscore.D2, chesscore.D4)
    assert premoving.premove() == M("d2d4")


@pytest.mark.parametrize("cancel", ["right_click", "escape"])
def test_premove_cancelled(premoving: ChessBoardWidget, cancel: str) -> None:
    click(premoving, chesscore.G1)
    click(premoving, chesscore.F3)
    if cancel == "right_click":
        pos = centre(premoving, chesscore.A5)  # anywhere
        send(premoving, QEvent.Type.MouseButtonPress, pos, Qt.MouseButton.RightButton)
    else:
        press_key(premoving, Qt.Key.Key_Escape)
    assert premoving.premove() is None


def test_premove_cleared_by_new_position_or_disabling(premoving: ChessBoardWidget) -> None:
    click(premoving, chesscore.G1)
    click(premoving, chesscore.F3)
    premoving.set_premove_color(None)
    assert premoving.premove() is None
    premoving.set_premove_color(chesscore.WHITE)
    click(premoving, chesscore.G1)
    click(premoving, chesscore.F3)
    premoving.set_board(chesscore.Board(AFTER_E4))
    assert premoving.premove() is None


def test_premove_during_animation_lets_it_run(widget: ChessBoardWidget) -> None:
    widget.set_animation_ms(60_000)
    widget.set_interactive(False)
    widget.set_premove_color(chesscore.WHITE)
    widget.play_move(M("e2e4"))  # White's own move still sliding; Black is to move
    click(widget, chesscore.G1)
    click(widget, chesscore.F3)
    assert widget.is_animating()
    assert widget.premove() == M("g1f3")
    assert not widget.grab().isNull()  # premove highlight and piece drawn mid-animation


def test_execute_legal_premove_plays_it(premoving: ChessBoardWidget) -> None:
    moves = record_moves(premoving)
    click(premoving, chesscore.G1)
    click(premoving, chesscore.F3)
    assert not premoving.grab().isNull()
    premoving.play_move(M("e7e5"))
    premoving.set_interactive(True)
    assert premoving.execute_premove() == M("g1f3")
    assert moves == [M("g1f3")]
    assert premoving.board().peek() == M("g1f3")
    assert premoving.premove() is None


def test_execute_completes_the_reply_animation(premoving: ChessBoardWidget) -> None:
    premoving.set_animation_ms(60_000)
    drag(premoving, chesscore.G1, chesscore.F3)
    premoving.play_move(M("e7e5"))
    premoving.set_interactive(True)
    assert premoving.is_animating()
    assert premoving.execute_premove() == M("g1f3")
    assert not premoving.is_animating()


def test_execute_illegal_premove_discards_it(premoving: ChessBoardWidget) -> None:
    moves = record_moves(premoving)
    drag(premoving, chesscore.E4, chesscore.D5)  # exd5 needs a black piece on d5
    premoving.play_move(M("e7e5"))
    premoving.set_interactive(True)
    assert premoving.execute_premove() is None
    assert moves == [] and premoving.premove() is None
    assert premoving.board().peek() == M("e7e5")


def test_execute_waits_for_the_turn_and_input(premoving: ChessBoardWidget) -> None:
    drag(premoving, chesscore.G1, chesscore.F3)
    assert premoving.execute_premove() is None  # still Black's turn: dropped
    drag(premoving, chesscore.G1, chesscore.F3)
    premoving.play_move(M("e7e5"))
    assert premoving.execute_premove() is None  # input blocked
    assert premoving.board().peek() == M("e7e5")


def test_blocked_input_on_own_turn_premoves(widget: ChessBoardWidget) -> None:
    """E.g. while the setup move animates: the user's turn, but no moves yet."""
    widget.set_interactive(False)
    widget.set_premove_color(chesscore.WHITE)
    moves = record_moves(widget)
    click(widget, chesscore.G1)
    assert widget.legal_targets() == {chesscore.E2: False, chesscore.F3: False, chesscore.H3: False}
    widget.set_interactive(True)  # the selection becomes a real one
    assert widget.legal_targets() == {chesscore.F3: False, chesscore.H3: False}
    click(widget, chesscore.F3)
    assert moves == [M("g1f3")] and widget.premove() is None


def test_premove_capture_target_is_a_ring(premoving: ChessBoardWidget) -> None:
    premoving.set_board(chesscore.Board("4k3/8/8/3p4/4P3/8/8/4K3 b - - 0 1"))
    click(premoving, chesscore.E4)
    assert premoving.legal_targets() == {
        chesscore.E5: False,
        chesscore.D5: True,
        chesscore.F5: False,
    }


def test_promotion_premove_uses_the_picker(premoving: ChessBoardWidget) -> None:
    premoving.set_board(
        chesscore.Board("4k3/6P1/8/8/8/8/8/4K3 b - - 0 1"), orientation=chesscore.WHITE
    )
    drag(premoving, chesscore.G7, chesscore.G8)
    assert premoving.is_promotion_pending() and premoving.premove() is None
    assert not premoving.grab().isNull()
    rects = dict(premoving.promotion_rects())
    pos = QPointF(rects[chesscore.KNIGHT].center())
    send(premoving, QEvent.Type.MouseButtonPress, pos)
    assert premoving.premove() == M("g7g8n")
    assert not premoving.is_promotion_pending()
    assert not premoving.grab().isNull()


def test_selection_carries_over_when_the_turn_passes(premoving: ChessBoardWidget) -> None:
    moves = record_moves(premoving)
    click(premoving, chesscore.F1)
    assert chesscore.A6 in premoving.legal_targets()  # a premove target through the e2 pawn
    premoving.play_move(M("e7e5"))
    premoving.set_interactive(True)
    assert premoving.selected_square() == chesscore.F1
    assert set(premoving.legal_targets()) == {
        chesscore.E2,
        chesscore.D3,
        chesscore.C4,
        chesscore.B5,
        chesscore.A6,
    }
    click(premoving, chesscore.C4)
    assert moves == [M("f1c4")] and premoving.premove() is None


# -- Annotations (§8) ------------------------------------------------------------------------

RIGHT = Qt.MouseButton.RightButton
MOD = Qt.KeyboardModifier


def right_drag(
    widget: ChessBoardWidget,
    from_square: chesscore.Square,
    to_square: chesscore.Square,
    modifiers: Qt.KeyboardModifier = MOD.NoModifier,
) -> None:
    start, end = centre(widget, from_square), centre(widget, to_square)
    for kind, pos, buttons in (
        (QEvent.Type.MouseButtonPress, start, RIGHT),
        (QEvent.Type.MouseMove, end, RIGHT),
        (QEvent.Type.MouseButtonRelease, end, NO_BUTTON),
    ):
        button = NO_BUTTON if kind == QEvent.Type.MouseMove else RIGHT
        event = QMouseEvent(kind, pos, widget.mapToGlobal(pos), button, buttons, modifiers)
        QApplication.sendEvent(widget, event)


def test_right_drag_draws_arrow_and_repeat_removes_it(widget: ChessBoardWidget) -> None:
    right_drag(widget, chesscore.G1, chesscore.F3)
    assert widget.annotations().arrows == {(chesscore.G1, chesscore.F3): AnnotationColor.GREEN}
    assert not widget.grab().isNull()
    right_drag(widget, chesscore.G1, chesscore.F3)
    assert not widget.annotations()


def test_right_click_toggles_highlight(widget: ChessBoardWidget) -> None:
    right_drag(widget, chesscore.D5, chesscore.D5)
    assert widget.annotations().highlights == {chesscore.D5: AnnotationColor.GREEN}
    right_drag(widget, chesscore.D5, chesscore.D5)
    assert not widget.annotations()


def test_arrow_preview_while_dragging(widget: ChessBoardWidget) -> None:
    start, end = centre(widget, chesscore.E2), centre(widget, chesscore.E4)
    send(widget, QEvent.Type.MouseButtonPress, start, RIGHT, RIGHT)
    send(widget, QEvent.Type.MouseMove, end, NO_BUTTON, RIGHT)
    assert not widget.grab().isNull()
    assert not widget.annotations()  # only on release
    send(widget, QEvent.Type.MouseButtonRelease, QPointF(-5, -5), RIGHT, NO_BUTTON)
    assert not widget.annotations()  # released off the board


@pytest.mark.parametrize(
    ("modifiers", "color"),
    [
        (MOD.NoModifier, AnnotationColor.GREEN),
        (MOD.ShiftModifier, AnnotationColor.RED),
        (MOD.AltModifier, AnnotationColor.BLUE),
        (MOD.ControlModifier, AnnotationColor.YELLOW),
        (MOD.MetaModifier, AnnotationColor.YELLOW),  # the Control key on macOS
        (MOD.ShiftModifier | MOD.ControlModifier, AnnotationColor.RED),
    ],
)
def test_modifiers_pick_colour(
    widget: ChessBoardWidget, modifiers: Qt.KeyboardModifier, color: AnnotationColor
) -> None:
    assert annotation_color(modifiers) is color
    right_drag(widget, chesscore.E2, chesscore.E4, modifiers)
    right_drag(widget, chesscore.D5, chesscore.D5, modifiers)
    assert widget.annotations().arrows == {(chesscore.E2, chesscore.E4): color}
    assert widget.annotations().highlights == {chesscore.D5: color}


def test_same_arrow_in_another_colour_recolours(widget: ChessBoardWidget) -> None:
    right_drag(widget, chesscore.E2, chesscore.E4)
    right_drag(widget, chesscore.E2, chesscore.E4, MOD.ShiftModifier)
    assert widget.annotations().arrows == {(chesscore.E2, chesscore.E4): AnnotationColor.RED}


def test_left_click_clears_annotations(widget: ChessBoardWidget) -> None:
    widget.set_interactive(False)  # even when the board takes no moves
    right_drag(widget, chesscore.E2, chesscore.E4)
    right_drag(widget, chesscore.D5, chesscore.D5)
    click(widget, chesscore.A5)
    assert not widget.annotations()


def test_user_move_clears_annotations(widget: ChessBoardWidget) -> None:
    right_drag(widget, chesscore.E2, chesscore.E4)
    drag(widget, chesscore.E2, chesscore.E4)
    assert not widget.annotations()


def test_executed_premove_clears_annotations(premoving: ChessBoardWidget) -> None:
    drag(premoving, chesscore.G1, chesscore.F3)  # queue a premove
    premoving.annotations().toggle_highlight(chesscore.D5, AnnotationColor.GREEN)  # no right-click:
    premoving.play_move(chesscore.Move.from_uci("e7e5"))  # that would cancel the premove
    assert premoving.annotations()  # the opponent's move keeps them
    premoving.set_interactive(True)
    assert premoving.execute_premove() == chesscore.Move.from_uci("g1f3")
    assert not premoving.annotations()


def test_opponent_moves_keep_annotations(widget: ChessBoardWidget) -> None:
    right_drag(widget, chesscore.E2, chesscore.E4)
    widget.play_move(chesscore.Move.from_uci("e2e4"))
    widget.play_move(chesscore.Move.from_uci("e7e5"))
    widget.undo_move()
    assert widget.annotations().arrows == {(chesscore.E2, chesscore.E4): AnnotationColor.GREEN}


def test_new_position_clears_annotations(widget: ChessBoardWidget) -> None:
    right_drag(widget, chesscore.E2, chesscore.E4)
    widget.set_board(chesscore.Board())
    assert not widget.annotations()


def test_fixed_arrows_stay_until_replaced_or_a_new_position(widget: ChessBoardWidget) -> None:
    widget.set_interactive(False)
    fixed = [
        (chesscore.E7, chesscore.E5, AnnotationColor.RED),
        (chesscore.D2, chesscore.D4, AnnotationColor.GREEN),
    ]
    widget.set_fixed_arrows([*fixed, (chesscore.A1, chesscore.A1, AnnotationColor.BLUE)])
    assert widget.fixed_arrows() == fixed  # an arrow needs two squares
    assert not widget.annotations()  # not the user's
    right_drag(widget, chesscore.E7, chesscore.E5, MOD.ShiftModifier)  # the user's own, on top
    assert widget.annotations().arrows == {(chesscore.E7, chesscore.E5): AnnotationColor.RED}
    right_drag(widget, chesscore.E7, chesscore.E5, MOD.ShiftModifier)
    click(widget, chesscore.A5)
    assert widget.fixed_arrows() == fixed and not widget.annotations()
    assert not widget.grab().isNull()
    widget.set_fixed_arrows([])
    assert widget.fixed_arrows() == []
    widget.set_fixed_arrows(fixed)
    widget.set_board(chesscore.Board())
    assert widget.fixed_arrows() == []


def test_right_click_with_premove_only_cancels_it(premoving: ChessBoardWidget) -> None:
    drag(premoving, chesscore.G1, chesscore.F3)
    right_drag(premoving, chesscore.D5, chesscore.D5)
    assert premoving.premove() is None
    assert not premoving.annotations()
    right_drag(premoving, chesscore.D5, chesscore.D5)  # nothing pending now: draws
    assert premoving.annotations().highlights == {chesscore.D5: AnnotationColor.GREEN}

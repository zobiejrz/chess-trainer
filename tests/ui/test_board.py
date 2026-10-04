import chess
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.ui.board import (
    ChessBoardWidget,
    SquareMark,
    _move_pairs,
    _transition,
)
from chess_puzzle_trainer.ui.theme import default_theme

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


def centre(widget: ChessBoardWidget, square: chess.Square) -> QPointF:
    return QPointF(widget.square_rect(square).center())


def click(widget: ChessBoardWidget, square: chess.Square) -> None:
    pos = centre(widget, square)
    send(widget, QEvent.Type.MouseButtonPress, pos)
    send(widget, QEvent.Type.MouseButtonRelease, pos, buttons=NO_BUTTON)


def drag(widget: ChessBoardWidget, from_square: chess.Square, to_square: chess.Square) -> None:
    start, end = centre(widget, from_square), centre(widget, to_square)
    send(widget, QEvent.Type.MouseButtonPress, start)
    send(widget, QEvent.Type.MouseMove, (start + end) / 2, NO_BUTTON)
    send(widget, QEvent.Type.MouseMove, end, NO_BUTTON)
    send(widget, QEvent.Type.MouseButtonRelease, end, buttons=NO_BUTTON)


def record_moves(widget: ChessBoardWidget) -> list[chess.Move]:
    moves: list[chess.Move] = []
    widget.move_made.connect(moves.append)
    return moves


# -- Geometry --------------------------------------------------------------------------------


@pytest.mark.parametrize("orientation", chess.COLORS)
def test_square_geometry_round_trips(widget: ChessBoardWidget, orientation: chess.Color) -> None:
    widget.set_orientation(orientation)
    for square in chess.SQUARES:
        assert widget.square_at(centre(widget, square)) == square
    bottom_left = widget.square_at(QPointF(widget.board_rect().bottomLeft()) + QPointF(1, -1))
    assert bottom_left == (chess.A1 if orientation == chess.WHITE else chess.H8)


def test_board_stays_square_and_centred(widget: ChessBoardWidget) -> None:
    widget.resize(500, 300)
    assert widget.square_size() == 37
    assert widget.board_rect().getRect() == (102, 2, 296, 296)
    assert widget.square_at(QPointF(10, 150)) is None
    assert widget.heightForWidth(321) == 321


def test_orientation_defaults_to_side_to_move(widget: ChessBoardWidget) -> None:
    board = chess.Board()
    board.push_uci("e2e4")
    widget.set_board(board)
    assert widget.orientation() == chess.BLACK
    widget.set_board(board, orientation=chess.WHITE)
    assert widget.orientation() == chess.WHITE
    widget.flip()
    assert widget.orientation() == chess.BLACK


# -- User input ------------------------------------------------------------------------------


def test_click_click_move(widget: ChessBoardWidget) -> None:
    moves = record_moves(widget)
    click(widget, chess.G1)
    assert widget.selected_square() == chess.G1
    click(widget, chess.F3)
    assert moves == [chess.Move.from_uci("g1f3")]
    assert widget.board().peek() == moves[0]
    assert widget.selected_square() is None


def test_click_selected_piece_again_deselects(widget: ChessBoardWidget) -> None:
    click(widget, chess.E2)
    click(widget, chess.E2)
    assert widget.selected_square() is None


def test_click_elsewhere_deselects_and_other_piece_reselects(widget: ChessBoardWidget) -> None:
    click(widget, chess.E2)
    click(widget, chess.D2)
    assert widget.selected_square() == chess.D2
    click(widget, chess.E5)
    assert widget.selected_square() is None


def test_only_side_to_move_can_be_selected(widget: ChessBoardWidget) -> None:
    click(widget, chess.E7)
    assert widget.selected_square() is None


def test_drag_and_drop_move(widget: ChessBoardWidget) -> None:
    moves = record_moves(widget)
    drag(widget, chess.E2, chess.E4)
    assert moves == [chess.Move.from_uci("e2e4")]
    assert not widget.is_animating()


def test_illegal_drop_snaps_back(widget: ChessBoardWidget) -> None:
    moves = record_moves(widget)
    drag(widget, chess.E2, chess.E5)
    assert moves == []
    assert widget.board() == chess.Board()
    assert widget.selected_square() is None


def test_drop_on_origin_keeps_selection(widget: ChessBoardWidget) -> None:
    start = centre(widget, chess.E2)
    send(widget, QEvent.Type.MouseButtonPress, start)
    send(widget, QEvent.Type.MouseMove, start + QPointF(30, 0), NO_BUTTON)
    send(widget, QEvent.Type.MouseButtonRelease, start, buttons=NO_BUTTON)
    assert widget.selected_square() == chess.E2


def test_non_interactive_ignores_input(widget: ChessBoardWidget) -> None:
    moves = record_moves(widget)
    widget.set_interactive(False)
    drag(widget, chess.E2, chess.E4)
    click(widget, chess.E2)
    assert moves == []
    assert widget.selected_square() is None


def test_right_click_cancels_selection(widget: ChessBoardWidget) -> None:
    click(widget, chess.E2)
    right = Qt.MouseButton.RightButton
    send(widget, QEvent.Type.MouseButtonPress, centre(widget, chess.E4), right, right)
    assert widget.selected_square() is None


# -- Promotion -------------------------------------------------------------------------------


def test_promotion_by_drag_opens_picker(widget: ChessBoardWidget) -> None:
    widget.set_board(chess.Board(PROMOTION_FEN))
    moves = record_moves(widget)
    drag(widget, chess.A7, chess.A8)
    assert widget.is_promotion_pending()
    assert moves == []
    rects = widget.promotion_rects()
    assert [piece_type for piece_type, _ in rects] == [
        chess.QUEEN,
        chess.KNIGHT,
        chess.ROOK,
        chess.BISHOP,
    ]
    assert rects[0][1] == widget.square_rect(chess.A8)
    assert rects[3][1] == widget.square_rect(chess.A5)
    send(widget, QEvent.Type.MouseButtonPress, QPointF(rects[1][1].center()))
    assert moves == [chess.Move.from_uci("a7a8n")]
    assert not widget.is_promotion_pending()


def test_promotion_capture_by_click(widget: ChessBoardWidget) -> None:
    widget.set_board(chess.Board(PROMOTION_FEN))
    moves = record_moves(widget)
    click(widget, chess.A7)
    click(widget, chess.B8)
    rook = dict(widget.promotion_rects())[chess.ROOK]
    send(widget, QEvent.Type.MouseButtonPress, QPointF(rook.center()))
    assert moves == [chess.Move.from_uci("a7b8r")]


def test_promotion_picker_grows_from_bottom_when_promoting_downwards(
    widget: ChessBoardWidget,
) -> None:
    widget.set_board(chess.Board("8/8/8/8/8/7k/p7/7K b - - 0 1"), orientation=chess.WHITE)
    drag(widget, chess.A2, chess.A1)
    rects = widget.promotion_rects()
    assert rects[0][1] == widget.square_rect(chess.A1)
    assert rects[3][1] == widget.square_rect(chess.A4)


def test_promotion_cancelled_by_clicking_outside(widget: ChessBoardWidget) -> None:
    widget.set_board(chess.Board(PROMOTION_FEN))
    moves = record_moves(widget)
    drag(widget, chess.A7, chess.A8)
    click(widget, chess.H1)
    assert not widget.is_promotion_pending()
    assert moves == []
    assert widget.board() == chess.Board(PROMOTION_FEN)


def test_promotion_cancelled_by_escape(widget: ChessBoardWidget) -> None:
    widget.set_board(chess.Board(PROMOTION_FEN))
    drag(widget, chess.A7, chess.A8)
    escape = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier(0))
    QApplication.sendEvent(widget, escape)
    assert not widget.is_promotion_pending()


# -- Programmatic moves and animation --------------------------------------------------------


def test_play_move_animates_then_signals(qtbot: QtBot, widget: ChessBoardWidget) -> None:
    widget.set_animation_ms(30)
    with qtbot.waitSignal(widget.animation_finished, timeout=2000):
        widget.play_move(chess.Move.from_uci("e2e4"))
        assert widget.is_animating()
        assert widget.board().peek() == chess.Move.from_uci("e2e4")
    assert not widget.is_animating()


def test_unanimated_moves_signal_synchronously(widget: ChessBoardWidget) -> None:
    finished: list[bool] = []
    widget.animation_finished.connect(lambda: finished.append(True))
    widget.set_animation_ms(500)
    widget.play_move(chess.Move.from_uci("e2e4"), animate=False)
    assert finished == [True]
    assert not widget.is_animating()


def test_play_illegal_move_raises(widget: ChessBoardWidget) -> None:
    with pytest.raises(ValueError, match="illegal move e2e5"):
        widget.play_move(chess.Move.from_uci("e2e5"))


def test_moves_queue_in_order(qtbot: QtBot, widget: ChessBoardWidget) -> None:
    widget.set_animation_ms(20)
    finished: list[bool] = []
    widget.animation_finished.connect(lambda: finished.append(True))
    for uci in ("e2e4", "e7e5", "g1f3"):
        widget.play_move(chess.Move.from_uci(uci))
    qtbot.waitUntil(lambda: not widget.is_animating(), timeout=2000)
    assert finished == [True]
    assert [move.uci() for move in widget.board().move_stack] == ["e2e4", "e7e5", "g1f3"]


def test_input_completes_running_animation(widget: ChessBoardWidget) -> None:
    widget.set_animation_ms(60_000)
    finished: list[bool] = []
    widget.animation_finished.connect(lambda: finished.append(True))
    widget.play_move(chess.Move.from_uci("e2e4"))
    widget.play_move(chess.Move.from_uci("e7e5"))
    click(widget, chess.G1)
    assert not widget.is_animating()
    assert finished == [True]
    assert widget.selected_square() == chess.G1


def test_reject_move_shows_wrong_then_takes_back(qtbot: QtBot, widget: ChessBoardWidget) -> None:
    widget.set_animation_ms(20)
    moves = record_moves(widget)
    widget.move_made.connect(lambda move: widget.reject_move(100))
    drag(widget, chess.E2, chess.E4)
    assert moves == [chess.Move.from_uci("e2e4")]
    assert widget.board() == chess.Board()  # logically taken back at once
    qtbot.waitUntil(lambda: widget.marks() == {chess.E4: SquareMark.WRONG}, timeout=1000)
    with qtbot.waitSignal(widget.animation_finished, timeout=2000):
        pass
    assert widget.marks() == {}
    assert widget.board() == chess.Board()


def test_reject_without_move_raises(widget: ChessBoardWidget) -> None:
    with pytest.raises(IndexError):
        widget.reject_move(100)


def test_undo_move(widget: ChessBoardWidget) -> None:
    widget.play_move(chess.Move.from_uci("e2e4"))
    assert widget.undo_move() == chess.Move.from_uci("e2e4")
    assert widget.board() == chess.Board()
    with pytest.raises(IndexError):
        widget.undo_move()


def test_set_board_discards_queue_silently(widget: ChessBoardWidget) -> None:
    widget.set_animation_ms(60_000)
    finished: list[bool] = []
    widget.animation_finished.connect(lambda: finished.append(True))
    widget.play_move(chess.Move.from_uci("e2e4"))
    widget.set_mark(chess.E4, SquareMark.CORRECT)
    widget.set_board(chess.Board())
    assert not widget.is_animating()
    assert finished == []
    assert widget.marks() == {}


def test_programmatic_move_cancels_selection(widget: ChessBoardWidget) -> None:
    click(widget, chess.E2)
    widget.play_move(chess.Move.from_uci("g1f3"))
    assert widget.selected_square() is None


def test_last_move_falls_back_to_given_move(widget: ChessBoardWidget) -> None:
    setup = chess.Move.from_uci("e2e4")
    board = chess.Board()
    board.push(setup)
    widget.set_board(chess.Board(board.fen()), last_move=setup)
    assert widget._last_move(widget.board()) == setup
    widget.play_move(chess.Move.from_uci("e7e5"))
    assert widget._last_move(widget.board()) == chess.Move.from_uci("e7e5")
    widget.undo_move()
    assert widget._last_move(widget.board()) == setup


# -- Transitions -----------------------------------------------------------------------------


def _forward(fen: str, uci: str) -> tuple[chess.Board, chess.Board, chess.Move]:
    before = chess.Board(fen)
    move = chess.Move.from_uci(uci)
    after = before.copy()
    after.push(move)
    return before, after, move


def test_transition_castling_moves_rook() -> None:
    before, after, move = _forward("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", "e1c1")
    transition = _transition(before, after, _move_pairs(before, move))
    assert {(a, b) for _, a, b in transition.movers} == {(chess.E1, chess.C1), (chess.A1, chess.D1)}
    assert transition.fade_out == ()
    assert transition.fade_in == frozenset()


def test_transition_en_passant_fades_captured_pawn() -> None:
    before, after, move = _forward("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "e5d6")
    transition = _transition(before, after, _move_pairs(before, move))
    assert transition.fade_out == ((chess.Piece(chess.PAWN, chess.BLACK), chess.D5),)


def test_transition_reverse_capture_fades_piece_back_in() -> None:
    before, after, move = _forward(PROMOTION_FEN, "a7b8q")
    reverse = [(b, a) for a, b in _move_pairs(before, move)]
    transition = _transition(after, before, reverse)
    assert transition.movers == ((chess.Piece(chess.QUEEN, chess.WHITE), chess.B8, chess.A7),)
    assert transition.fade_in == frozenset({chess.B8})


def test_paints_every_state(widget: ChessBoardWidget) -> None:
    mate = "r1bqkb1r/pppp1Qpp/2n2n2/4p3/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 0 4"
    widget.set_board(chess.Board(mate))
    widget.set_mark(chess.F7, SquareMark.CORRECT)
    assert not widget.grab().isNull()
    widget.set_board(chess.Board(PROMOTION_FEN))
    click(widget, chess.A7)
    assert not widget.grab().isNull()
    send(widget, QEvent.Type.MouseButtonPress, centre(widget, chess.A7))
    send(widget, QEvent.Type.MouseMove, centre(widget, chess.B5), NO_BUTTON)
    assert not widget.grab().isNull()
    send(widget, QEvent.Type.MouseButtonRelease, centre(widget, chess.A8), buttons=NO_BUTTON)
    assert not widget.grab().isNull()
    widget.set_board(chess.Board())
    widget.set_animation_ms(60_000)
    widget.play_move(chess.Move.from_uci("e2e4"))
    assert not widget.grab().isNull()


def test_capture_targets_are_marked_including_en_passant(widget: ChessBoardWidget) -> None:
    # 1.e4 d5 2.e5 f5: exf6 e.p. captures on an empty square, e6 is a quiet push.
    widget.set_board(chess.Board("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3"))
    click(widget, chess.E5)
    assert widget.legal_targets() == {chess.E6: False, chess.F6: True}

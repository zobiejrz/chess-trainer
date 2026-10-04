"""Interactive chess board widget. See SPEC.md §7 (input) and §8 (board, animation).

The widget shows a `chess.Board` and lets the user move the side to move by click-click or
drag-and-drop. It knows nothing about puzzles: every legal user move is applied to its board
and emitted as `move_made`; the caller decides what follows, e.g. `reject_move` for a wrong
move or `play_move` for the opponent's reply.

Programmatic changes (`play_move`, `undo_move`, `reject_move`) are queued and run one after
another, animated over `animation_ms`. `animation_finished` is emitted each time the queue
drains (synchronously when nothing needed to wait). Mouse input during an animation first
completes the queue instantly, so no input is dropped.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum

import chess
from PySide6.QtCore import (
    QEasingCurve,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget

from chess_puzzle_trainer.ui.pieces import PiecePixmaps
from chess_puzzle_trainer.ui.theme import BoardTheme

PROMOTION_PIECES = (chess.QUEEN, chess.KNIGHT, chess.ROOK, chess.BISHOP)
"""Promotion picker order, starting on the promotion square."""
CORNER_RADIUS = 0.05
"""Board corner radius, as a fraction of the square size."""


class SquareMark(Enum):
    """A coloured overlay on a square: the wrong / correct flashes of SPEC §8."""

    WRONG = "wrong"
    CORRECT = "correct"


@dataclass(frozen=True, slots=True)
class _Palette:
    light: QColor
    dark: QColor
    last_move: QColor
    selected: QColor
    legal_move: QColor
    check: QColor
    wrong: QColor
    correct: QColor

    @classmethod
    def of(cls, theme: BoardTheme) -> _Palette:
        return cls(
            QColor(theme.light),
            QColor(theme.dark),
            QColor(theme.last_move),
            QColor(theme.selected),
            QColor(theme.legal_move),
            QColor(theme.check),
            QColor(theme.wrong),
            QColor(theme.correct),
        )


@dataclass(frozen=True, slots=True)
class _Transition:
    """A display change to `after`: `movers` slide, captured pieces fade out or back in."""

    after: chess.Board
    movers: tuple[tuple[chess.Piece, chess.Square, chess.Square], ...]
    fade_out: tuple[tuple[chess.Piece, chess.Square], ...]
    fade_in: frozenset[chess.Square]
    hidden: frozenset[chess.Square]
    """Mover destinations: drawn by the movers, not from `after`."""


def _transition(
    before: chess.Board, after: chess.Board, pairs: Iterable[tuple[chess.Square, chess.Square]]
) -> _Transition:
    movers = tuple((piece, a, b) for a, b in pairs if (piece := before.piece_at(a)) is not None)
    origins = {a for _, a, _ in movers}
    hidden = frozenset(b for _, _, b in movers)
    fade_out = tuple(
        (piece, square)
        for square, piece in before.piece_map().items()
        if square not in origins and after.piece_at(square) != piece
    )
    fade_in = frozenset(
        square
        for square, piece in after.piece_map().items()
        if square not in hidden and before.piece_at(square) != piece
    )
    return _Transition(after.copy(), movers, fade_out, fade_in, hidden)


def _move_pairs(board: chess.Board, move: chess.Move) -> list[tuple[chess.Square, chess.Square]]:
    """(from, to) of every piece `move` slides on `board`: the piece, plus the castling rook."""
    pairs = [(move.from_square, move.to_square)]
    if board.is_castling(move):
        rank = chess.square_rank(move.from_square)
        if board.is_kingside_castling(move):
            pairs.append((chess.square(7, rank), chess.square(5, rank)))
        else:
            pairs.append((chess.square(0, rank), chess.square(3, rank)))
    return pairs


@dataclass(frozen=True, slots=True)
class _Step:
    duration_ms: int
    transition: _Transition | None = None
    """`None` for a pause."""
    on_start: Callable[[], None] | None = None


@dataclass(slots=True)
class _Press:
    square: chess.Square
    pos: QPointF
    was_selected: bool
    dragging: bool = False


@dataclass(frozen=True, slots=True)
class _Promotion:
    from_square: chess.Square
    to_square: chess.Square
    animate: bool
    """Click-click (animate when chosen) rather than a drop (pawn already shown on target)."""


class ChessBoardWidget(QWidget):
    """A square chess board that keeps its aspect ratio inside any widget size."""

    move_made = Signal(object)
    """A legal user move (`chess.Move`), already applied to the board."""
    animation_finished = Signal()
    """The animation queue drained."""

    def __init__(self, theme: BoardTheme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = theme
        self._palette = _Palette.of(theme)
        self._pixmaps = PiecePixmaps(theme.piece_set)
        self._board = chess.Board()
        self._shown = self._board.copy()
        self._base_ply = 0
        self._base_last_move: chess.Move | None = None
        self._orientation = chess.WHITE
        self._interactive = True
        self._show_coordinates = True
        self._show_legal_moves = True
        self._highlight_last_move = True
        self._animation_ms = 200
        self._marks: dict[chess.Square, SquareMark] = {}
        self._selected: chess.Square | None = None
        self._targets: dict[chess.Square, list[chess.Move]] = {}
        self._press: _Press | None = None
        self._drag_pos: QPointF | None = None
        self._promotion: _Promotion | None = None

        self._queue: deque[_Step] = deque()
        self._current: _Step | None = None
        self._transition: _Transition | None = None
        self._progress = 0.0
        self._draining = False
        self._pending_signal = False
        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._on_progress)
        self._animation.finished.connect(self._on_step_done)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_step_done)

        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setMinimumSize(160, 160)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    # -- State ------------------------------------------------------------------------------

    def board(self) -> chess.Board:
        """A copy of the board, including moves still being animated."""
        return self._board.copy()

    def set_board(
        self,
        board: chess.Board,
        *,
        orientation: chess.Color | None = None,
        last_move: chess.Move | None = None,
    ) -> None:
        """Show `board` (copied) at once, discarding queued animations without a signal.

        `orientation` is the side shown at the bottom; it defaults to the side to move. For a
        puzzle's pre-setup position pass the user side (`Puzzle.user_side`). `last_move` is
        highlighted until a move is played; it defaults to the board's last move, if any.
        """
        self._stop_animations()
        self._cancel_input()
        self._board = board.copy()
        self._shown = board.copy()
        self._base_ply = len(board.move_stack)
        if last_move is None and board.move_stack:
            last_move = board.peek()
        self._base_last_move = last_move
        self._orientation = board.turn if orientation is None else orientation
        self._marks.clear()
        self.update()

    def orientation(self) -> chess.Color:
        return self._orientation

    def set_orientation(self, color: chess.Color) -> None:
        self._orientation = color
        self.update()

    def flip(self) -> None:
        self.set_orientation(not self._orientation)

    def theme(self) -> BoardTheme:
        return self._theme

    def set_theme(self, theme: BoardTheme) -> None:
        if theme.piece_set != self._pixmaps.piece_set:
            self._pixmaps = PiecePixmaps(theme.piece_set)
        self._theme = theme
        self._palette = _Palette.of(theme)
        self.update()

    def is_interactive(self) -> bool:
        return self._interactive

    def set_interactive(self, interactive: bool) -> None:
        """Allow or block user moves; blocking also cancels a selection, drag or picker."""
        self._interactive = interactive
        if not interactive:
            self._cancel_input()
            self.unsetCursor()
        self.update()

    def animation_ms(self) -> int:
        return self._animation_ms

    def set_animation_ms(self, milliseconds: int) -> None:
        """Duration of each move animation; 0 disables animation."""
        if milliseconds < 0:
            raise ValueError("animation duration must not be negative")
        self._animation_ms = milliseconds

    def set_show_coordinates(self, show: bool) -> None:
        self._show_coordinates = show
        self.update()

    def set_show_legal_moves(self, show: bool) -> None:
        self._show_legal_moves = show
        self.update()

    def set_highlight_last_move(self, highlight: bool) -> None:
        self._highlight_last_move = highlight
        self.update()

    def selected_square(self) -> chess.Square | None:
        return self._selected

    def legal_targets(self) -> dict[chess.Square, bool]:
        """Target squares of the selected piece, each with whether moving there captures.

        Captures are drawn as rings, other moves as dots (§8); en passant counts as a capture
        although its target square is empty.
        """
        return {square: self._board.is_capture(moves[0]) for square, moves in self._targets.items()}

    def is_promotion_pending(self) -> bool:
        return self._promotion is not None

    def set_mark(self, square: chess.Square, mark: SquareMark | None) -> None:
        """Overlay `square` with `mark` (or remove its mark) until changed or `set_board`."""
        if mark is None:
            self._marks.pop(square, None)
        else:
            self._marks[square] = mark
        self.update()

    def clear_marks(self) -> None:
        self._marks.clear()
        self.update()

    def marks(self) -> dict[chess.Square, SquareMark]:
        return dict(self._marks)

    # -- Programmatic moves ----------------------------------------------------------------

    def play_move(self, move: chess.Move, *, animate: bool = True) -> None:
        """Play a legal `move` for either side (e.g. a setup move or opponent reply)."""
        if not self._board.is_legal(move):
            raise ValueError(f"illegal move {move.uci()} in {self._board.fen()}")
        self._cancel_input()
        before = self._board.copy()
        self._board.push(move)
        transition = _transition(before, self._board, _move_pairs(before, move))
        self._enqueue(_Step(self._duration(animate), transition))

    def undo_move(self, *, animate: bool = True) -> chess.Move:
        """Take back the last move, animating it in reverse. Raises `IndexError` if none."""
        return self._undo(self._duration(animate))

    def reject_move(self, display_ms: int) -> chess.Move:
        """Mark the last move wrong for `display_ms`, then animate it back (SPEC §7 rule 5).

        Raises `IndexError` if there is no move to take back.
        """
        if not self._board.move_stack:
            raise IndexError("no move to reject")
        self._cancel_input()
        square = self._board.peek().to_square

        def show_wrong() -> None:
            self._marks[square] = SquareMark.WRONG

        def hide_wrong() -> None:
            if self._marks.get(square) is SquareMark.WRONG:
                del self._marks[square]

        self._enqueue(_Step(max(0, display_ms), on_start=show_wrong))
        return self._undo(self._animation_ms, on_start=hide_wrong)

    def is_animating(self) -> bool:
        return self._current is not None

    def finish_animations(self) -> None:
        """Complete every queued animation and pause instantly."""
        if self._current is None:
            return
        self._animation.stop()
        self._timer.stop()
        self._complete_step()
        self._drain(instant=True)

    def _duration(self, animate: bool) -> int:
        return self._animation_ms if animate else 0

    def _undo(self, duration_ms: int, on_start: Callable[[], None] | None = None) -> chess.Move:
        before = self._board.copy()
        move = self._board.pop()
        self._cancel_input()
        pairs = [(b, a) for a, b in _move_pairs(self._board, move)]
        self._enqueue(_Step(duration_ms, _transition(before, self._board, pairs), on_start))
        return move

    # -- Animation queue -------------------------------------------------------------------

    def _enqueue(self, step: _Step) -> None:
        self._queue.append(step)
        self._drain()

    def _drain(self, *, instant: bool = False) -> None:
        if self._draining:
            return
        self._draining = True
        try:
            while self._current is None and self._queue:
                self._pending_signal = True
                self._start(self._queue.popleft(), instant)
        finally:
            self._draining = False
        if self._current is None and self._pending_signal:
            self._pending_signal = False
            self.update()
            self.animation_finished.emit()

    def _start(self, step: _Step, instant: bool) -> None:
        if step.on_start is not None:
            step.on_start()
        self._transition = step.transition
        self._progress = 0.0
        self._current = step
        if instant or step.duration_ms <= 0:
            self._complete_step()
        elif step.transition is not None:
            self._animation.setDuration(step.duration_ms)
            self._animation.start()
        else:
            self._timer.start(step.duration_ms)
        self.update()

    def _complete_step(self) -> None:
        if self._transition is not None:
            self._shown = self._transition.after
        self._transition = None
        self._current = None
        self.update()

    def _stop_animations(self) -> None:
        self._animation.stop()
        self._timer.stop()
        self._queue.clear()
        self._current = None
        self._transition = None
        self._pending_signal = False

    def _on_progress(self, value: float) -> None:
        self._progress = float(value)
        self.update()

    def _on_step_done(self) -> None:
        self._complete_step()
        self._drain()

    # -- Geometry --------------------------------------------------------------------------

    def sizeHint(self) -> QSize:
        return QSize(480, 480)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return width

    def square_size(self) -> int:
        return max(1, min(self.width(), self.height()) // 8)

    def board_rect(self) -> QRect:
        side = 8 * self.square_size()
        return QRect((self.width() - side) // 2, (self.height() - side) // 2, side, side)

    def _cell(self, square: chess.Square) -> tuple[int, int]:
        """(column, row) of `square` on screen, (0, 0) being the top-left square."""
        file, rank = chess.square_file(square), chess.square_rank(square)
        return (file, 7 - rank) if self._orientation == chess.WHITE else (7 - file, rank)

    def _square_of_cell(self, column: int, row: int) -> chess.Square:
        if self._orientation == chess.WHITE:
            return chess.square(column, 7 - row)
        return chess.square(7 - column, row)

    def _cell_rect(self, column: int, row: int) -> QRect:
        size, origin = self.square_size(), self.board_rect().topLeft()
        return QRect(origin.x() + column * size, origin.y() + row * size, size, size)

    def square_rect(self, square: chess.Square) -> QRect:
        return self._cell_rect(*self._cell(square))

    def square_at(self, pos: QPointF) -> chess.Square | None:
        size, origin = self.square_size(), self.board_rect().topLeft()
        column = math.floor((pos.x() - origin.x()) / size)
        row = math.floor((pos.y() - origin.y()) / size)
        if not (0 <= column < 8 and 0 <= row < 8):
            return None
        return self._square_of_cell(column, row)

    def promotion_rects(self) -> list[tuple[chess.PieceType, QRect]]:
        """The open promotion picker's choices: a column from the promotion square inwards."""
        if self._promotion is None:
            return []
        column, row = self._cell(self._promotion.to_square)
        step = 1 if row == 0 else -1
        return [
            (piece_type, self._cell_rect(column, row + i * step))
            for i, piece_type in enumerate(PROMOTION_PIECES)
        ]

    # -- Input -----------------------------------------------------------------------------

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if event.button() == Qt.MouseButton.RightButton:
            self._cancel_input()
            self.update()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._promotion is not None:
            self._click_promotion(pos)
            return
        if not self._interactive:
            return
        self.finish_animations()
        if not self._interactive:  # an animation_finished handler may have blocked input
            return
        square = self.square_at(pos)
        if square is not None and self._selected is not None and square in self._targets:
            self._user_move(self._selected, square, animate=True)
        elif square is not None and self._is_movable(square):
            was_selected = square == self._selected
            self._select(square)
            self._press = _Press(square, pos, was_selected)
        else:
            self._deselect()
        self._update_cursor(pos)
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        press = self._press
        if press is not None:
            distance = (pos - press.pos).manhattanLength()
            if not press.dragging and distance >= QApplication.startDragDistance():
                press.dragging = True
            if press.dragging:
                self._drag_pos = pos
                self.update()
        self._update_cursor(pos)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        press, self._press = self._press, None
        if press is None:
            return
        if press.dragging:
            self._drag_pos = None
            square = self.square_at(pos)
            if square is not None and square in self._targets:
                self._user_move(press.square, square, animate=False)
            elif square != press.square:
                self._deselect()  # illegal drop: the piece snaps back
        elif press.was_selected:
            self._deselect()
        self._update_cursor(pos)
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and (
            self._selected is not None or self._promotion is not None
        ):
            self._cancel_input()
            self.update()
        else:
            super().keyPressEvent(event)

    def _is_movable(self, square: chess.Square) -> bool:
        piece = self._board.piece_at(square)
        return (
            self._interactive
            and self._promotion is None
            and piece is not None
            and piece.color == self._board.turn
        )

    def _select(self, square: chess.Square) -> None:
        self._selected = square
        self._targets = {}
        for move in self._board.legal_moves:
            if move.from_square == square:
                self._targets.setdefault(move.to_square, []).append(move)

    def _deselect(self) -> None:
        self._selected = None
        self._targets = {}

    def _cancel_input(self) -> None:
        self._press = None
        self._drag_pos = None
        self._promotion = None
        self._deselect()

    def _user_move(self, from_square: chess.Square, to_square: chess.Square, animate: bool) -> None:
        moves = self._targets[to_square]
        if moves[0].promotion is not None:
            self._promotion = _Promotion(from_square, to_square, animate)
            self.update()
        else:
            self._commit(moves[0], animate)

    def _click_promotion(self, pos: QPointF) -> None:
        promotion = self._promotion
        assert promotion is not None
        for piece_type, rect in self.promotion_rects():
            if QRectF(rect).contains(pos):
                move = chess.Move(promotion.from_square, promotion.to_square, piece_type)
                self._commit(move, promotion.animate)
                return
        self._cancel_input()  # clicking outside the picker cancels the move
        self.update()

    def _commit(self, move: chess.Move, animate: bool) -> None:
        self._cancel_input()
        before = self._board.copy()
        self._board.push(move)
        transition = _transition(before, self._board, _move_pairs(before, move))
        if self.is_animating() or (animate and self._animation_ms > 0):
            self._enqueue(_Step(self._duration(animate), transition))
        else:
            self._shown = transition.after
        self.update()
        self.move_made.emit(move)

    def _update_cursor(self, pos: QPointF) -> None:
        if self._press is not None and self._press.dragging:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        square = self.square_at(pos)
        if square is not None and (self._is_movable(square) or square in self._targets):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()

    # -- Painting --------------------------------------------------------------------------

    def _last_move(self, state: chess.Board) -> chess.Move | None:
        if len(state.move_stack) == self._base_ply:
            return self._base_last_move
        return state.peek() if state.move_stack else None

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        state = self._transition.after if self._transition is not None else self._shown
        corners = QPainterPath()
        radius = max(2.0, self.square_size() * CORNER_RADIUS)
        corners.addRoundedRect(QRectF(self.board_rect()), radius, radius)
        painter.setClipPath(corners)
        self._paint_squares(painter, state)
        if self._show_coordinates:
            self._paint_coordinates(painter)
        painter.setClipping(False)
        self._paint_pieces(painter)
        if self._show_legal_moves and self._promotion is None:
            self._paint_legal_moves(painter)
        if self._press is not None and self._drag_pos is not None:
            piece = self._board.piece_at(self._press.square)
            if piece is not None:
                size = self.square_size()
                corner = self._drag_pos - QPointF(size / 2, size / 2)
                painter.drawPixmap(corner, self._pixmap(piece, size))
        if self._promotion is not None:
            self._paint_promotion(painter)
        painter.end()

    def _paint_squares(self, painter: QPainter, state: chess.Board) -> None:
        palette = self._palette
        for square in chess.SQUARES:
            light = (chess.square_file(square) + chess.square_rank(square)) % 2 == 1
            painter.fillRect(self.square_rect(square), palette.light if light else palette.dark)
        last_move = self._last_move(state)
        if self._highlight_last_move and last_move is not None:
            for square in (last_move.from_square, last_move.to_square):
                painter.fillRect(self.square_rect(square), palette.last_move)
        for square, mark in self._marks.items():
            color = palette.wrong if mark is SquareMark.WRONG else palette.correct
            painter.fillRect(self.square_rect(square), color)
        if self._selected is not None:
            painter.fillRect(self.square_rect(self._selected), palette.selected)
        if self._drag_pos is not None:
            hover = self.square_at(self._drag_pos)
            if hover is not None and hover in self._targets:
                painter.fillRect(self.square_rect(hover), palette.selected)
        king = state.king(state.turn)
        if king is not None and state.is_check():
            rect = QRectF(self.square_rect(king))
            gradient = QRadialGradient(rect.center(), rect.width() * 0.6)
            edge = QColor(palette.check)
            edge.setAlpha(0)
            gradient.setColorAt(0.0, palette.check)
            gradient.setColorAt(0.25, palette.check)
            gradient.setColorAt(0.9, edge)
            painter.fillRect(rect, gradient)

    def _paint_coordinates(self, painter: QPainter) -> None:
        """Rank numbers down the left edge, file letters along the bottom (lichess style)."""
        size = self.square_size()
        font = QFont(self.font())
        font.setPixelSize(max(8, round(size * 0.2)))
        font.setBold(True)
        painter.setFont(font)
        margin = max(2, size // 20)
        align = Qt.AlignmentFlag

        def label(column: int, row: int, text: str, alignment: Qt.AlignmentFlag) -> None:
            square = self._square_of_cell(column, row)
            light = (chess.square_file(square) + chess.square_rank(square)) % 2 == 1
            painter.setPen(self._palette.dark if light else self._palette.light)
            rect = self._cell_rect(column, row).adjusted(margin, 0, -margin, 0)
            painter.drawText(rect, alignment, text)

        for row in range(8):
            rank = chess.square_rank(self._square_of_cell(0, row))
            label(0, row, chess.RANK_NAMES[rank], align.AlignLeft | align.AlignTop)
        for column in range(8):
            file = chess.square_file(self._square_of_cell(column, 7))
            label(column, 7, chess.FILE_NAMES[file], align.AlignRight | align.AlignBottom)

    def _pixmap(self, piece: chess.Piece, size: int) -> QPixmap:
        return self._pixmaps.pixmap(piece, size, self.devicePixelRatioF())

    def _paint_pieces(self, painter: QPainter) -> None:
        size = self.square_size()

        def draw(piece: chess.Piece, corner: QPointF, opacity: float = 1.0) -> None:
            painter.setOpacity(opacity)
            painter.drawPixmap(corner, self._pixmap(piece, size))

        def corner(square: chess.Square) -> QPointF:
            return QPointF(self.square_rect(square).topLeft())

        transition, progress = self._transition, self._progress
        if transition is None:
            hidden: set[chess.Square] = set()
            if self._press is not None and self._press.dragging:
                hidden.add(self._press.square)
            promotion = self._promotion
            if promotion is not None and not promotion.animate:
                hidden |= {promotion.from_square, promotion.to_square}
            for square, piece in self._shown.piece_map().items():
                if square not in hidden:
                    draw(piece, corner(square))
            if promotion is not None and not promotion.animate:
                pawn = self._board.piece_at(promotion.from_square)
                if pawn is not None:
                    draw(pawn, corner(promotion.to_square))
        else:
            for square, piece in transition.after.piece_map().items():
                if square not in transition.hidden:
                    draw(piece, corner(square), progress if square in transition.fade_in else 1.0)
            for piece, square in transition.fade_out:
                draw(piece, corner(square), 1.0 - progress)
            for piece, a, b in transition.movers:
                draw(piece, corner(a) + (corner(b) - corner(a)) * progress)
        painter.setOpacity(1.0)

    def _paint_legal_moves(self, painter: QPainter) -> None:
        size = self.square_size()
        color = self._palette.legal_move
        for square, capture in self.legal_targets().items():
            rect = QRectF(self.square_rect(square))
            if capture:
                width = size * 0.08
                painter.setPen(QPen(color, width))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                inset = width / 2 + size * 0.02
                painter.drawEllipse(rect.adjusted(inset, inset, -inset, -inset))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                radius = size * 0.15
                painter.drawEllipse(rect.center(), radius, radius)

    def _paint_promotion(self, painter: QPainter) -> None:
        promotion = self._promotion
        assert promotion is not None
        painter.fillRect(self.board_rect(), QColor(0, 0, 0, 110))
        color = self._board.turn
        size = self.square_size()
        painter.setPen(Qt.PenStyle.NoPen)
        for piece_type, rect in self.promotion_rects():
            area = QRectF(rect)
            gradient = QRadialGradient(area.center(), area.width() / 2)
            gradient.setColorAt(0.0, QColor("#ffffff"))
            gradient.setColorAt(1.0, QColor("#a8a8a8"))
            painter.setBrush(gradient)
            painter.drawEllipse(area.adjusted(2, 2, -2, -2))
            inner = round(size * 0.8)
            offset = (size - inner) / 2
            pixmap = self._pixmap(chess.Piece(piece_type, color), inner)
            painter.drawPixmap(area.topLeft() + QPointF(offset, offset), pixmap)

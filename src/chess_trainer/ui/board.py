"""Interactive chess board widget. See SPEC.md §7 (input) and §8 (board, animation).

The widget shows a `chesscore.Board` and lets the user move the side to move by click-click or
drag-and-drop. It knows nothing about puzzles: every legal user move is applied to its board
and emitted as `move_made`; the caller decides what follows, e.g. `reject_move` for a wrong
move or `play_move` for the opponent's reply.

Programmatic changes (`play_move`, `undo_move`, `reject_move`) are queued and run one after
another, animated over `animation_ms`. `animation_finished` is emitted each time the queue
drains (synchronously when nothing needed to wait). Mouse input during an animation first
completes the queue instantly, so no input is dropped.

Premoves (§7 rule 3a): with `set_premove_color`, the pieces of that colour can also be moved
while they cannot move for real: on the other side's turn or while input is blocked, including
during animations. The move is not played but
queued as the one premove (shown on its target square, a new one replaces it; right-click or
Escape cancels it). The caller runs it with `execute_premove` once the turn passes.

Annotations (§8): right-drag draws an arrow, a right-click on one square toggles a highlight,
in the colour of the modifier held at the press (`annotation_color`). A left-click, a user move
(an executed premove included) and `set_board` clear them; programmatic moves do not. Fixed
arrows (`set_fixed_arrows`) are the caller's: drawn below the user's, the user cannot remove
them; they stay until replaced or `set_board`.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum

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
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPaintEvent,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget

from chess_trainer import chesscore
from chess_trainer.solving import premove_targets
from chess_trainer.ui.annotations import AnnotationColor, Annotations, arrow_squares
from chess_trainer.ui.pieces import PiecePixmaps
from chess_trainer.ui.theme import BoardTheme

PROMOTION_PIECES = (chesscore.QUEEN, chesscore.KNIGHT, chesscore.ROOK, chesscore.BISHOP)
"""Promotion picker order, starting on the promotion square."""
CORNER_RADIUS = 0.05
"""Board corner radius, as a fraction of the square size."""
PAUSE_BLUR_PIXELS = 12
"""The paused board's blur: the empty board is shrunk to this many pixels a side, then
stretched back smoothly."""
PAUSE_TINT = QColor(255, 255, 255, 70)
PAUSE_DISC = QColor(0, 0, 0, 80)
PAUSE_BARS = QColor(255, 255, 255, 235)


ANNOTATION_COLOURS = {
    AnnotationColor.GREEN: "#15781b",
    AnnotationColor.RED: "#882020",
    AnnotationColor.BLUE: "#003088",
    AnnotationColor.YELLOW: "#e68f00",
    AnnotationColor.BROWN: "#7b5a36",
}
"""Annotation colours (lichess's, and a brown for the book's fixed arrows); drawn translucent,
see `ARROW_ALPHA` / `HIGHLIGHT_ALPHA`."""
ARROW_ALPHA = 0.7
HIGHLIGHT_ALPHA = 0.5


def annotation_color(modifiers: Qt.KeyboardModifier) -> AnnotationColor:
    """The annotation colour for the held modifiers (§8): none green, Shift red, Alt (Option
    on macOS) blue, Ctrl (Command on macOS; the Control key too) yellow. With several held,
    the first in that order wins."""
    mod = Qt.KeyboardModifier
    if modifiers & mod.ShiftModifier:
        return AnnotationColor.RED
    if modifiers & mod.AltModifier:
        return AnnotationColor.BLUE
    if modifiers & (mod.ControlModifier | mod.MetaModifier):
        return AnnotationColor.YELLOW
    return AnnotationColor.GREEN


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
    premove: QColor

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
            QColor(theme.premove),
        )


@dataclass(frozen=True, slots=True)
class _Transition:
    """A display change to `after`: `movers` slide, captured pieces fade out or back in."""

    after: chesscore.Board
    ply: int
    """The moves on `after`'s stack (painting never reads the stack, which is copied on access)."""
    movers: tuple[tuple[chesscore.Piece, chesscore.Square, chesscore.Square], ...]
    fade_out: tuple[tuple[chesscore.Piece, chesscore.Square], ...]
    fade_in: frozenset[chesscore.Square]
    hidden: frozenset[chesscore.Square]
    """Mover destinations: drawn by the movers, not from `after`."""


def _transition(
    before: chesscore.Board,
    after: chesscore.Board,
    pairs: Iterable[tuple[chesscore.Square, chesscore.Square]],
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
    ply = len(after.move_stack)
    return _Transition(after.copy(), ply, movers, fade_out, fade_in, hidden)


def _move_pairs(
    board: chesscore.Board, move: chesscore.Move
) -> list[tuple[chesscore.Square, chesscore.Square]]:
    """(from, to) of every piece `move` slides on `board`: the piece, plus the castling rook."""
    pairs = [(move.from_square, move.to_square)]
    if board.is_castling(move):
        rank = chesscore.square_rank(move.from_square)
        if board.is_kingside_castling(move):
            pairs.append((chesscore.square(7, rank), chesscore.square(5, rank)))
        else:
            pairs.append((chesscore.square(0, rank), chesscore.square(3, rank)))
    return pairs


@dataclass(frozen=True, slots=True)
class _Step:
    duration_ms: int
    transition: _Transition | None = None
    """`None` for a pause."""
    on_start: Callable[[], None] | None = None


@dataclass(slots=True)
class _Press:
    square: chesscore.Square
    pos: QPointF
    was_selected: bool
    dragging: bool = False


@dataclass(slots=True)
class _Drawing:
    """A right-button annotation being drawn."""

    start: chesscore.Square
    color: AnnotationColor
    current: chesscore.Square | None


@dataclass(frozen=True, slots=True)
class _Promotion:
    from_square: chesscore.Square
    to_square: chesscore.Square
    animate: bool
    """Click-click (animate when chosen) rather than a drop (pawn already shown on target)."""


class ChessBoardWidget(QWidget):
    """A square chess board that keeps its aspect ratio inside any widget size."""

    move_made = Signal(object)
    """A legal user move (`chesscore.Move`), already applied to the board (also an executed
    premove)."""
    animation_finished = Signal()
    """The animation queue drained."""
    annotations_changed = Signal()
    """The user drew, removed or (by a left-click) cleared arrows or highlights."""

    def __init__(self, theme: BoardTheme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = theme
        self._palette = _Palette.of(theme)
        self._pixmaps = PiecePixmaps(theme.piece_set)
        self._board = chesscore.Board()
        self._shown = self._board.copy()
        self._shown_ply = 0
        """The moves on `_shown`'s stack, kept so painting never builds the stack list."""
        self._base_ply = 0
        self._base_last_move: chesscore.Move | None = None
        self._orientation = chesscore.WHITE
        self._interactive = True
        self._paused = False
        self._show_coordinates = True
        self._show_legal_moves = True
        self._highlight_last_move = True
        self._animation_ms = 200
        self._marks: dict[chesscore.Square, SquareMark] = {}
        self._selected: chesscore.Square | None = None
        self._targets: dict[chesscore.Square, list[chesscore.Move]] = {}
        self._press: _Press | None = None
        self._drag_pos: QPointF | None = None
        self._promotion: _Promotion | None = None
        self._premove_color: chesscore.Color | None = None
        self._premove: chesscore.Move | None = None
        self._annotations = Annotations()
        self._fixed_arrows: list[tuple[chesscore.Square, chesscore.Square, AnnotationColor]] = []
        self._drawing: _Drawing | None = None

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

    def board(self) -> chesscore.Board:
        """A copy of the board, including moves still being animated."""
        return self._board.copy()

    def set_board(
        self,
        board: chesscore.Board,
        *,
        orientation: chesscore.Color | None = None,
        last_move: chesscore.Move | None = None,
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
        stack = board.move_stack
        self._shown_ply = self._base_ply = len(stack)
        if last_move is None and stack:
            last_move = stack[-1]
        self._base_last_move = last_move
        self._orientation = board.turn if orientation is None else orientation
        self._marks.clear()
        self._premove = None
        self._annotations.clear()
        self._fixed_arrows.clear()
        self._drawing = None
        self.update()

    def orientation(self) -> chesscore.Color:
        return self._orientation

    def set_orientation(self, color: chesscore.Color) -> None:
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
        """Allow or block user moves; blocking also cancels a selection, drag or picker unless
        it can go on as a premove (a premove being entered becomes a move when allowed)."""
        self._interactive = interactive
        self._refresh_selection()
        if not interactive:
            self.unsetCursor()
        self.update()

    def is_paused(self) -> bool:
        return self._paused

    def set_paused(self, paused: bool) -> None:
        """Hide the position behind a blurred empty board with a pause symbol (SPEC §7.4); no
        input meanwhile, and a selection or premove is dropped. Finish animations first."""
        if paused == self._paused:
            return
        self._paused = paused
        if paused:
            self._cancel_input()
            self._premove = None
            self.unsetCursor()
        self.update()

    def premove_color(self) -> chesscore.Color | None:
        return self._premove_color

    def set_premove_color(self, color: chesscore.Color | None) -> None:
        """Let the user premove `color`'s pieces while the other side is to move (`None`:
        no premoves). A change cancels the premove and any premove being entered."""
        if color == self._premove_color:
            return
        self._premove_color = color
        self._premove = None
        if self._selected is not None or self._promotion is not None:
            self._refresh_selection()
        self.update()

    def annotations(self) -> Annotations:
        """The arrows and highlights drawn by the user (the live state; call `update` after
        changing it directly)."""
        return self._annotations

    def clear_annotations(self) -> None:
        if self._annotations.clear():
            self.update()

    def fixed_arrows(self) -> list[tuple[chesscore.Square, chesscore.Square, AnnotationColor]]:
        return list(self._fixed_arrows)

    def set_fixed_arrows(
        self, arrows: Iterable[tuple[chesscore.Square, chesscore.Square, AnnotationColor]]
    ) -> None:
        """Show `(from, to, colour)` arrows that the user cannot remove (a left-click or a
        right-drag leaves them), until replaced or `set_board`."""
        arrows = [arrow for arrow in arrows if arrow[0] != arrow[1]]
        if arrows != self._fixed_arrows:
            self._fixed_arrows = arrows
            self.update()

    def premove(self) -> chesscore.Move | None:
        """The queued premove, if any."""
        return self._premove

    def cancel_premove(self) -> None:
        if self._premove is not None:
            self._premove = None
            self.update()

    def execute_premove(self) -> chesscore.Move | None:
        """Play the queued premove now, as if the user had just made it, and return it.

        The premove is dropped either way. Nothing happens (`None`) unless the board accepts
        input, it is the premove side's turn and the move is legal in the current position.
        Running animations are completed first: the premove lands at once.
        """
        move, self._premove = self._premove, None
        if move is None:
            return None
        self.update()
        if not self._premove_playable(move):
            return None
        self.finish_animations()
        if not self._premove_playable(move):  # an animation_finished handler changed the board
            return None
        self._commit(move, animate=False)
        return move

    def _premove_playable(self, move: chesscore.Move) -> bool:
        return (
            self._interactive
            and self._premove_color == self._board.turn
            and self._board.is_legal(move)
        )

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

    def selected_square(self) -> chesscore.Square | None:
        return self._selected

    def legal_targets(self) -> dict[chesscore.Square, bool]:
        """Target squares of the selected piece, each with whether moving there captures.

        Captures are drawn as rings, other moves as dots (§8); en passant counts as a capture
        although its target square is empty. For a premove the targets are its candidates
        (§7 rule 3a), a capture being a square held by the opponent now.
        """
        if self._selected is not None and self._is_premovable(self._selected):
            mover = self._board.color_at(self._selected)
            return {
                square: self._board.color_at(square) not in (None, mover)
                for square in self._targets
            }
        return {square: self._board.is_capture(moves[0]) for square, moves in self._targets.items()}

    def is_promotion_pending(self) -> bool:
        return self._promotion is not None

    def set_mark(self, square: chesscore.Square, mark: SquareMark | None) -> None:
        """Overlay `square` with `mark` (or remove its mark) until changed or `set_board`."""
        if mark is None:
            self._marks.pop(square, None)
        else:
            self._marks[square] = mark
        self.update()

    def clear_marks(self) -> None:
        self._marks.clear()
        self.update()

    def marks(self) -> dict[chesscore.Square, SquareMark]:
        return dict(self._marks)

    # -- Programmatic moves ----------------------------------------------------------------

    def play_move(self, move: chesscore.Move, *, animate: bool = True) -> None:
        """Play a legal `move` for either side (e.g. a setup move or opponent reply)."""
        if not self._board.is_legal(move):
            raise ValueError(f"illegal move {move.uci()} in {self._board.fen()}")
        before = self._board.copy()
        self._board.push(move)
        self._refresh_selection()  # a premove being entered may now be a move
        transition = _transition(before, self._board, _move_pairs(before, move))
        self._enqueue(_Step(self._duration(animate), transition))

    def undo_move(self, *, animate: bool = True) -> chesscore.Move:
        """Take back the last move, animating it in reverse. Raises `IndexError` if none."""
        return self._undo(self._duration(animate))

    def reject_move(self, display_ms: int) -> chesscore.Move:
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

    def _undo(self, duration_ms: int, on_start: Callable[[], None] | None = None) -> chesscore.Move:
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
            self._shown, self._shown_ply = self._transition.after, self._transition.ply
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

    def _cell(self, square: chesscore.Square) -> tuple[int, int]:
        """(column, row) of `square` on screen, (0, 0) being the top-left square."""
        file, rank = chesscore.square_file(square), chesscore.square_rank(square)
        return (file, 7 - rank) if self._orientation == chesscore.WHITE else (7 - file, rank)

    def _square_of_cell(self, column: int, row: int) -> chesscore.Square:
        if self._orientation == chesscore.WHITE:
            return chesscore.square(column, 7 - row)
        return chesscore.square(7 - column, row)

    def _cell_rect(self, column: int, row: int) -> QRect:
        size, origin = self.square_size(), self.board_rect().topLeft()
        return QRect(origin.x() + column * size, origin.y() + row * size, size, size)

    def square_rect(self, square: chesscore.Square) -> QRect:
        return self._cell_rect(*self._cell(square))

    def square_at(self, pos: QPointF) -> chesscore.Square | None:
        size, origin = self.square_size(), self.board_rect().topLeft()
        column = math.floor((pos.x() - origin.x()) / size)
        row = math.floor((pos.y() - origin.y()) / size)
        if not (0 <= column < 8 and 0 <= row < 8):
            return None
        return self._square_of_cell(column, row)

    def promotion_rects(self) -> list[tuple[chesscore.PieceType, QRect]]:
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
        if self._paused:
            return
        pos = event.position()
        if event.button() == Qt.MouseButton.RightButton:
            self._cancel_input()
            if self._premove is not None:
                self.cancel_premove()  # and no annotation
            else:
                square = self.square_at(pos)
                if square is not None:
                    self._drawing = _Drawing(square, annotation_color(event.modifiers()), square)
            self.update()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._drawing = None
        if self._annotations.clear():
            self.update()
            self.annotations_changed.emit()
        if self._promotion is not None:
            self._click_promotion(pos)
            return
        if not self._accepts_input():
            return
        if not self._premoving():  # a premove lets the opponent's move animate on
            self.finish_animations()
            if not self._accepts_input():  # an animation_finished handler may block input
                return
        square = self.square_at(pos)
        if square is not None and self._selected is not None and self._is_click_target(square):
            self._user_move(self._selected, square, animate=True)
        elif square is not None and (self._is_movable(square) or self._is_premovable(square)):
            was_selected = square == self._selected
            self._select(square)
            self._press = _Press(square, pos, was_selected)
        else:
            self._deselect()
        self._update_cursor(pos)
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._paused:
            return
        pos = event.position()
        drawing = self._drawing
        if drawing is not None:
            square = self.square_at(pos)
            if square != drawing.current:
                drawing.current = square
                self.update()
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
        if self._paused:
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._finish_drawing(self.square_at(event.position()))
            return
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

    def _finish_drawing(self, square: chesscore.Square | None) -> None:
        drawing, self._drawing = self._drawing, None
        if drawing is None or square is None:  # released off the board: nothing drawn
            self.update()
            return
        if square == drawing.start:
            self._annotations.toggle_highlight(square, drawing.color)
        else:
            self._annotations.toggle_arrow(drawing.start, square, drawing.color)
        self.update()
        self.annotations_changed.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and (
            self._selected is not None or self._promotion is not None or self._premove is not None
        ):
            self._cancel_input()
            self.cancel_premove()
            self.update()
        else:
            super().keyPressEvent(event)

    def _is_click_target(self, square: chesscore.Square) -> bool:
        """A click on a target plays (or premoves) there; for a premove, clicking one of the
        user's own pieces selects it instead (dropping on it premoves a recapture)."""
        if square not in self._targets:
            return False
        return not (self._premoving() and self._board.color_at(square) == self._premove_color)

    def _premoving(self) -> bool:
        """Whether input now enters a premove: the premove side cannot move for real."""
        color = self._premove_color
        return color is not None and (color != self._board.turn or not self._interactive)

    def _accepts_input(self) -> bool:
        return self._interactive or self._premoving()

    def _is_movable(self, square: chesscore.Square) -> bool:
        piece = self._board.piece_at(square)
        return (
            self._interactive
            and self._promotion is None
            and piece is not None
            and piece.color == self._board.turn
        )

    def _is_premovable(self, square: chesscore.Square) -> bool:
        return (
            self._premoving()
            and self._promotion is None
            and self._board.color_at(square) == self._premove_color
        )

    def _select(self, square: chesscore.Square) -> None:
        self._selected = square
        self._targets = {}
        premove = self._is_premovable(square)
        moves = premove_targets(self._board, square) if premove else self._board.legal_moves
        for move in moves:
            if move.from_square == square:
                self._targets.setdefault(move.to_square, []).append(move)

    def _refresh_selection(self) -> None:
        """After the position or the premove side changed: keep a selection whose piece can
        still move (with fresh targets), else cancel the input."""
        square = self._selected
        if self._promotion is not None:
            mover = self._board.color_at(self._promotion.from_square)
            movable = self._interactive and mover == self._board.turn
            if not (movable or (self._premoving() and mover == self._premove_color)):
                self._cancel_input()
        elif square is not None and (self._is_movable(square) or self._is_premovable(square)):
            self._select(square)
        else:
            self._cancel_input()

    def _deselect(self) -> None:
        self._selected = None
        self._targets = {}

    def _cancel_input(self) -> None:
        self._press = None
        self._drag_pos = None
        self._promotion = None
        self._deselect()

    def _user_move(
        self, from_square: chesscore.Square, to_square: chesscore.Square, animate: bool
    ) -> None:
        moves = self._targets[to_square]
        if moves[0].promotion is not None:
            self._promotion = _Promotion(from_square, to_square, animate)
            self.update()
        else:
            self._finish(moves[0], animate)

    def _click_promotion(self, pos: QPointF) -> None:
        promotion = self._promotion
        assert promotion is not None
        for piece_type, rect in self.promotion_rects():
            if QRectF(rect).contains(pos):
                move = chesscore.Move(promotion.from_square, promotion.to_square, piece_type)
                self._finish(move, promotion.animate)
                return
        self._cancel_input()  # clicking outside the picker cancels the move
        self.update()

    def _finish(self, move: chesscore.Move, animate: bool) -> None:
        """The user completed `move`: play it on their turn, else queue it as the premove."""
        mover = self._board.color_at(move.from_square)
        if self._interactive and mover is not None and mover == self._board.turn:
            if self._board.is_legal(move):
                self._commit(move, animate)
            else:
                self._cancel_input()
                self.update()
        elif mover is not None and mover == self._premove_color:
            self._cancel_input()
            self._premove = move  # replaces any earlier premove
            self.update()
        else:
            self._cancel_input()
            self.update()

    def _commit(self, move: chesscore.Move, animate: bool) -> None:
        self._cancel_input()
        self._annotations.clear()  # a user move clears the annotations
        before = self._board.copy()
        self._board.push(move)
        transition = _transition(before, self._board, _move_pairs(before, move))
        if self.is_animating() or (animate and self._animation_ms > 0):
            self._enqueue(_Step(self._duration(animate), transition))
        else:
            self._shown, self._shown_ply = transition.after, transition.ply
        self.update()
        self.move_made.emit(move)

    def _update_cursor(self, pos: QPointF) -> None:
        if self._press is not None and self._press.dragging:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        square = self.square_at(pos)
        movable = square is not None and (self._is_movable(square) or self._is_premovable(square))
        if movable or square in self._targets:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()

    # -- Painting --------------------------------------------------------------------------

    def _last_move(self, state: chesscore.Board, ply: int | None = None) -> chesscore.Move | None:
        """The move to highlight on `state`; `ply` is the length of its stack when known (reading
        `move_stack` builds the list)."""
        if ply is None:
            ply = len(state.move_stack)
        if ply == self._base_ply:
            return self._base_last_move
        return state.peek() if ply else None

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        transition = self._transition
        state = transition.after if transition is not None else self._shown
        ply = transition.ply if transition is not None else self._shown_ply
        corners = QPainterPath()
        radius = max(2.0, self.square_size() * CORNER_RADIUS)
        corners.addRoundedRect(QRectF(self.board_rect()), radius, radius)
        painter.setClipPath(corners)
        if self._paused:
            self._paint_paused(painter)
            painter.end()
            return
        self._paint_squares(painter, state, ply)
        if self._show_coordinates:
            self._paint_coordinates(painter)
        painter.setClipping(False)
        self._paint_pieces(painter)
        self._paint_arrows(painter)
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

    def _paint_squares(self, painter: QPainter, state: chesscore.Board, ply: int) -> None:
        palette = self._palette
        for square in chesscore.SQUARES:
            light = (chesscore.square_file(square) + chesscore.square_rank(square)) % 2 == 1
            painter.fillRect(self.square_rect(square), palette.light if light else palette.dark)
        last_move = self._last_move(state, ply)
        if self._highlight_last_move and last_move is not None:
            for square in (last_move.from_square, last_move.to_square):
                painter.fillRect(self.square_rect(square), palette.last_move)
        for square, mark in self._marks.items():
            color = palette.wrong if mark is SquareMark.WRONG else palette.correct
            painter.fillRect(self.square_rect(square), color)
        if self._premove is not None:
            for square in (self._premove.from_square, self._premove.to_square):
                painter.fillRect(self.square_rect(square), palette.premove)
        for square, annotation in self._annotations.highlights.items():
            color = QColor(ANNOTATION_COLOURS[annotation])
            color.setAlphaF(HIGHLIGHT_ALPHA)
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

    def _paint_paused(self, painter: QPainter) -> None:
        """The empty board blurred, frosted, with a pause symbol in the middle (SPEC §7.4)."""
        palette = self._palette
        cell = 4
        image = QImage(8 * cell, 8 * cell, QImage.Format.Format_ARGB32_Premultiplied)
        squares = QPainter(image)
        for column in range(8):
            for row in range(8):
                colour = palette.light if (column + row) % 2 == 0 else palette.dark
                squares.fillRect(column * cell, row * cell, cell, cell, colour)
        squares.end()
        blurred = image.scaled(
            PAUSE_BLUR_PIXELS,
            PAUSE_BLUR_PIXELS,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        rect = QRectF(self.board_rect())
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(rect, blurred)
        painter.fillRect(rect, PAUSE_TINT)
        side = rect.width()
        centre = rect.center()
        radius = side * 0.17
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(PAUSE_DISC)
        painter.drawEllipse(centre, radius, radius)
        width, height, gap = side * 0.045, side * 0.15, side * 0.04
        painter.setBrush(PAUSE_BARS)
        for left in (centre.x() - gap / 2 - width, centre.x() + gap / 2):
            bar = QRectF(left, centre.y() - height / 2, width, height)
            painter.drawRoundedRect(bar, width / 3, width / 3)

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
            light = (chesscore.square_file(square) + chesscore.square_rank(square)) % 2 == 1
            painter.setPen(self._palette.dark if light else self._palette.light)
            rect = self._cell_rect(column, row).adjusted(margin, 0, -margin, 0)
            painter.drawText(rect, alignment, text)

        for row in range(8):
            rank = chesscore.square_rank(self._square_of_cell(0, row))
            label(0, row, chesscore.RANK_NAMES[rank], align.AlignLeft | align.AlignTop)
        for column in range(8):
            file = chesscore.square_file(self._square_of_cell(column, 7))
            label(column, 7, chesscore.FILE_NAMES[file], align.AlignRight | align.AlignBottom)

    def _pixmap(self, piece: chesscore.Piece, size: int) -> QPixmap:
        return self._pixmaps.pixmap(piece, size, self.devicePixelRatioF())

    def _paint_pieces(self, painter: QPainter) -> None:
        size = self.square_size()

        def draw(piece: chesscore.Piece, corner: QPointF, opacity: float = 1.0) -> None:
            painter.setOpacity(opacity)
            painter.drawPixmap(corner, self._pixmap(piece, size))

        def corner(square: chesscore.Square) -> QPointF:
            return QPointF(self.square_rect(square).topLeft())

        transition, progress = self._transition, self._progress
        premove = self._premove
        premove_piece = self._premove_piece()
        premoved: set[chesscore.Square] = set()
        if premove is not None and premove_piece is not None:
            premoved = {premove.from_square, premove.to_square}
        if transition is None:
            hidden = set(premoved)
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
                if square not in transition.hidden and square not in premoved:
                    draw(piece, corner(square), progress if square in transition.fade_in else 1.0)
            for piece, square in transition.fade_out:
                if square not in premoved:
                    draw(piece, corner(square), 1.0 - progress)
            for piece, a, b in transition.movers:
                draw(piece, corner(a) + (corner(b) - corner(a)) * progress)
        if premove is not None and premove_piece is not None:
            draw(premove_piece, corner(premove.to_square))
        painter.setOpacity(1.0)

    def _paint_arrows(self, painter: QPainter) -> None:
        """The fixed arrows, the drawn ones, then the one being drawn, translucent above the
        pieces."""
        arrows = [((a, b), color) for a, b, color in self._fixed_arrows]
        arrows += self._annotations.arrows.items()
        drawing = self._drawing
        if drawing is not None and drawing.current not in (None, drawing.start):
            assert drawing.current is not None
            arrows.append(((drawing.start, drawing.current), drawing.color))
        for (from_square, to_square), annotation in arrows:
            color = QColor(ANNOTATION_COLOURS[annotation])
            color.setAlphaF(ARROW_ALPHA)
            painter.fillPath(self.arrow_path(from_square, to_square), color)

    def arrow_path(
        self, from_square: chesscore.Square, to_square: chesscore.Square
    ) -> QPainterPath:
        """The outline of an arrow (L-shaped for a knight jump), filled as one shape so
        overlapping parts do not darken."""
        size = self.square_size()
        points = [
            QPointF(self.square_rect(sq).center()) for sq in arrow_squares(from_square, to_square)
        ]
        width, head_length, head_width = size * 0.16, size * 0.4, size * 0.4
        tip = points[-1]
        base = points[-2]
        direction = tip - base
        length = math.hypot(direction.x(), direction.y())
        unit = direction / length
        normal = QPointF(-unit.y(), unit.x())
        neck = tip - unit * head_length
        shaft = QPainterPath(points[0])
        for point in points[1:-1]:
            shaft.lineTo(point)
        shaft.lineTo(neck + unit * 1.0)  # a hair into the head so they join
        stroker = QPainterPathStroker()
        stroker.setWidth(width)
        stroker.setCapStyle(Qt.PenCapStyle.FlatCap)
        stroker.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        head = QPainterPath(tip)
        head.lineTo(neck + normal * (head_width / 2))
        head.lineTo(neck - normal * (head_width / 2))
        head.closeSubpath()
        return stroker.createStroke(shaft).united(head).simplified()

    def _premove_piece(self) -> chesscore.Piece | None:
        """The piece drawn on the premove's target square (the promoted piece for a
        promotion); `None` once the premoved piece is gone (e.g. captured)."""
        premove = self._premove
        if premove is None:
            return None
        piece = self._board.piece_at(premove.from_square)
        if piece is None or piece.color != self._premove_color:
            return None
        if premove.promotion is not None:
            return chesscore.Piece(premove.promotion, piece.color)
        return piece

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
        mover = self._board.color_at(promotion.from_square)
        color = self._board.turn if mover is None else mover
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
            pixmap = self._pixmap(chesscore.Piece(piece_type, color), inner)
            painter.drawPixmap(area.topLeft() + QPointF(offset, offset), pixmap)

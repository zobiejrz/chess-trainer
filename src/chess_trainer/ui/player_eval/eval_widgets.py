"""The analysis board's evaluation bar and graph. See SPEC.md §13.12.

`EvalBar` stands beside the board: White's share from White's side of the board, Black's from
the other, by White's winning chances (§13.10's curve), with the score at the leading side's
end; it slides to a new value. `EvalGraph` plots White's winning chances against the ply: the
area under the curve light, above it dark, the shown ply marked. Hovering marks the ply under
the pointer and shows its score at once as a tooltip; clicking emits `ply_chosen`; reviewed
moves can be marked with coloured dots on the curve (`set_markers`). `EvalProgress` takes the
graph's place while the positions are being searched, and stands under it as one small line
of text while the quick preview's evals are deepened. `ReviewTable` counts each side's moves
by class (`player_eval.move_review`), in the classes' colours (the *book* row only while a
book is chosen); `AccuracyTable` gives each side's
accuracy per phase and over the game, its columns lined up with the review table's.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import (
    QColor,
    QEnterEvent,
    QFont,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QGridLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import chesscore
from chess_trainer.i18n import tr, tr_key
from chess_trainer.player_eval.live_eval import mate_in, white_win_percent
from chess_trainer.player_eval.move_review import Accuracies, MoveKind, Phase, ReviewCounts
from chess_trainer.player_eval.positions import PositionEval

BAR_WIDTH = 22
GRAPH_HEIGHT = 110
COMPACT_PROGRESS_PADDING = 4
"""Above and below the compact progress's one line, together."""
WHITE_SIDE = QColor("#f4f3f1")
BLACK_SIDE = QColor("#403d39")
MIDLINE = QColor(128, 128, 128, 140)
HOVER_LINE = QColor("#e0a030")
"""The hovered ply's line on the graph (amber, visible on both halves)."""
SLIDE_MS = 220
MARKER_RADIUS = 3.5
MARKER_OUTLINE = QColor(0, 0, 0, 120)
HEADER_WIDTH = 96
"""The widest a player's name may be at the top of the review and accuracy tables."""
VALUE_WIDTH = 44
"""The narrowest a side's column may be in those tables (so that theirs line up)."""
DOT_SIZE = 10

REVIEW_COLORS = {
    MoveKind.BRILLIANT: QColor("#1baca6"),
    MoveKind.GREAT: QColor("#5c8bb0"),
    MoveKind.BEST: QColor("#7fa650"),
    MoveKind.EXCELLENT: QColor("#96bc4b"),
    MoveKind.GOOD: QColor("#97af8b"),
    MoveKind.BOOK: QColor("#a88865"),
    MoveKind.INACCURACY: QColor("#e8b730"),
    MoveKind.MISTAKE: QColor("#f08c2c"),
    MoveKind.MISS: QColor("#ff7769"),
    MoveKind.BLUNDER: QColor("#e02f1f"),
}
"""Each class's colour (chess.com's hues): the table's dots, the graph's and the move text
(where *book* marks only the last book move)."""
REVIEW_SYMBOLS = {
    MoveKind.BRILLIANT: "!!",
    MoveKind.GREAT: "!",
    MoveKind.BEST: "\N{BLACK STAR}",
    MoveKind.INACCURACY: "?!",
    MoveKind.MISTAKE: "?",
    MoveKind.MISS: "\N{MULTIPLICATION X}",
    MoveKind.BLUNDER: "??",
}
"""The annotation symbol after a move of the class in the move text."""
REVIEW_KEYS = {
    MoveKind.BRILLIANT: tr_key("player_eval.review.brilliant"),
    MoveKind.GREAT: tr_key("player_eval.review.great"),
    MoveKind.BEST: tr_key("player_eval.review.best"),
    MoveKind.EXCELLENT: tr_key("player_eval.review.excellent"),
    MoveKind.GOOD: tr_key("player_eval.review.good"),
    MoveKind.BOOK: tr_key("player_eval.review.book"),
    MoveKind.INACCURACY: tr_key("player_eval.review.inaccuracy"),
    MoveKind.MISTAKE: tr_key("player_eval.review.mistake"),
    MoveKind.MISS: tr_key("player_eval.review.miss"),
    MoveKind.BLUNDER: tr_key("player_eval.review.blunder"),
}
PHASE_KEYS = {
    Phase.OPENING: tr_key("player_eval.accuracy.opening"),
    Phase.MIDDLEGAME: tr_key("player_eval.accuracy.middlegame"),
    Phase.ENDGAME: tr_key("player_eval.accuracy.endgame"),
    Phase.OVERALL: tr_key("player_eval.accuracy.overall"),
}


def format_eval(white_cp: int) -> str:
    """`+1.3`, `-0.4`, `#3` (White mates in 3), `#-2`, `#` (mate on the board)."""
    mate = mate_in(white_cp)
    if mate is None:
        return tr("player_eval.eval.pawns", pawns=white_cp / 100)
    if mate == 0:
        return tr("player_eval.eval.mated")
    return tr("player_eval.eval.mate", moves=mate)


class EvalBar(QWidget):
    """White's winning chances as a vertical bar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(BAR_WIDTH)
        self._white_bottom = True
        self._value: PositionEval | None = None
        self._shown_percent = 50.0
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(SLIDE_MS)
        self._slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide.valueChanged.connect(self._on_slide)

    @property
    def value(self) -> PositionEval | None:
        return self._value

    @property
    def text(self) -> str:
        """The score shown ("" while unknown)."""
        return "" if self._value is None else format_eval(self._value.white_cp)

    def set_orientation(self, color: chesscore.Color) -> None:
        """`color` is the side at the bottom of the board."""
        self._white_bottom = color == chesscore.WHITE
        self.update()

    def set_value(self, value: PositionEval | None, *, animate: bool = True) -> None:
        """Show `value`; `None` keeps the bar where it is, without a score."""
        self._value = value
        if value is not None:
            target = white_win_percent(value.white_cp)
            self._slide.stop()
            if animate and self.isVisible():
                self._slide.setStartValue(self._shown_percent)
                self._slide.setEndValue(target)
                self._slide.start()
            else:
                self._shown_percent = target
        self.setToolTip(self.text)
        self.update()

    def reset(self) -> None:
        self._slide.stop()
        self._value = None
        self._shown_percent = 50.0
        self.setToolTip("")
        self.update()

    def _on_slide(self, value: object) -> None:
        if isinstance(value, float):
            self._shown_percent = value
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(rect, 3, 3)
        painter.setClipPath(clip)
        painter.fillRect(rect, BLACK_SIDE)
        white = rect.height() * self._shown_percent / 100
        top = rect.bottom() - white if self._white_bottom else rect.top()
        painter.fillRect(QRectF(rect.left(), top, rect.width(), white), WHITE_SIDE)
        painter.setPen(QPen(MIDLINE, 1))
        painter.drawLine(
            QPointF(rect.left(), rect.center().y()), QPointF(rect.right(), rect.center().y())
        )
        text = self.text
        if text:
            font = QFont(self.font())
            font.setPixelSize(9)
            font.setBold(True)
            painter.setFont(font)
            white_leads = self._value is not None and self._value.white_cp >= 0
            at_bottom = white_leads == self._white_bottom
            painter.setPen(BLACK_SIDE if white_leads else WHITE_SIDE)
            box = QRectF(rect.left(), rect.top() + 3, rect.width(), rect.height() - 6)
            align = Qt.AlignmentFlag.AlignBottom if at_bottom else Qt.AlignmentFlag.AlignTop
            painter.drawText(box, Qt.AlignmentFlag.AlignHCenter | align, text)
        painter.end()

    def sizeHint(self) -> QSize:
        return QSize(BAR_WIDTH, 400)


class EvalGraph(QWidget):
    """White's winning chances against the ply."""

    ply_chosen = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(GRAPH_HEIGHT)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._evals: tuple[PositionEval | None, ...] = ()
        self._labels: Callable[[int], str] = str
        self._current = 0
        self._hover: int | None = None
        self._markers: dict[int, QColor] = {}

    @property
    def hover(self) -> int | None:
        return self._hover

    @property
    def markers(self) -> dict[int, QColor]:
        return dict(self._markers)

    def set_markers(self, markers: Mapping[int, QColor]) -> None:
        """A dot of the colour on the curve at each ply (the position after the move)."""
        self._markers = dict(markers)
        self.update()

    def set_evals(
        self, evals: Sequence[PositionEval | None], labels: Callable[[int], str] = str
    ) -> None:
        """One eval per position; `labels(ply)` names a position in the tooltip."""
        self._evals = tuple(evals)
        self._labels = labels
        self._hover = None
        self.update()

    def set_current(self, ply: int) -> None:
        self._current = ply
        self.update()

    def ply_at(self, x: float) -> int | None:
        """The ply nearest to `x` (widget coordinates)."""
        count = len(self._evals)
        if count == 0:
            return None
        if count == 1:
            return 0
        step = self.width() / (count - 1)
        return max(0, min(count - 1, round(x / step)))

    def tooltip(self, ply: int) -> str:
        value = self._evals[ply] if 0 <= ply < len(self._evals) else None
        score = "" if value is None else format_eval(value.white_cp)
        return tr("player_eval.eval.tooltip", position=self._labels(ply), score=score)

    def _x(self, ply: int) -> float:
        count = len(self._evals)
        return 0.0 if count < 2 else ply * self.width() / (count - 1)

    def _y(self, value: PositionEval | None) -> float:
        percent = 50.0 if value is None else white_win_percent(value.white_cp)
        return (1 - percent / 100) * (self.height() - 1)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(rect, 4, 4)
        painter.setClipPath(clip)
        painter.fillRect(rect, BLACK_SIDE)
        if self._evals:
            area = QPainterPath(QPointF(0, rect.bottom()))
            for ply, value in enumerate(self._evals):
                area.lineTo(QPointF(self._x(ply), self._y(value)))
            area.lineTo(QPointF(self._x(len(self._evals) - 1), rect.bottom()))
            area.closeSubpath()
            painter.fillPath(area, WHITE_SIDE)
        painter.setPen(QPen(MIDLINE, 1))
        middle = rect.center().y()
        painter.drawLine(QPointF(rect.left(), middle), QPointF(rect.right(), middle))
        if self._evals:
            accent = self.palette().highlight().color()
            painter.setPen(QPen(accent, 2))
            x = self._x(self._current)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            if self._hover is not None:
                painter.setPen(QPen(HOVER_LINE, 1, Qt.PenStyle.DashLine))
                x = self._x(self._hover)
                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            self._paint_markers(painter)
        painter.end()

    def _paint_markers(self, painter: QPainter) -> None:
        """The dots, kept whole inside the graph."""
        painter.setPen(QPen(MARKER_OUTLINE, 1))
        inset = MARKER_RADIUS + 1
        right, bottom = self.width() - inset, self.height() - inset
        for ply, color in sorted(self._markers.items()):
            if not 0 <= ply < len(self._evals):
                continue
            painter.setBrush(color)
            x = min(max(self._x(ply), inset), right)
            y = min(max(self._y(self._evals[ply]), inset), bottom)
            painter.drawEllipse(QPointF(x, y), MARKER_RADIUS, MARKER_RADIUS)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        ply = self.ply_at(event.position().x())
        if ply != self._hover:
            self._hover = ply
            self.update()
        if ply is not None:
            QToolTip.showText(event.globalPosition().toPoint(), self.tooltip(ply), self)
        super().mouseMoveEvent(event)

    def enterEvent(self, event: QEnterEvent) -> None:
        self.mouseMoveEvent(
            QMouseEvent(
                QMouseEvent.Type.MouseMove,
                event.position(),
                event.globalPosition(),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        super().enterEvent(event)

    def leaveEvent(self, event: object) -> None:
        self._hover = None
        QToolTip.hideText()
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            ply = self.ply_at(event.position().x())
            if ply is not None:
                self.ply_chosen.emit(ply)
        super().mousePressEvent(event)


class EvalProgress(QWidget):
    """The graph's place while searching: a bar of the positions done and the time left; or,
    if the engine cannot run, why. Compact (`set_compact`) under the graph: one small line of
    text, no bar, cut short (whole in its tooltip) if the panel is too narrow."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = ""
        self._compact = False
        self._bar_wanted = True
        self.setFixedHeight(GRAPH_HEIGHT)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.label = QLabel()
        self.label.setObjectName("muted")
        self.label.setWordWrap(True)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.addStretch(1)
        layout.addWidget(self.label)
        layout.addWidget(self.bar)
        layout.addStretch(1)

    def set_compact(self, compact: bool) -> None:
        if compact == self._compact:
            return
        self._compact = compact
        label = self.label
        label.setProperty("compact", compact)
        label.setWordWrap(not compact)
        # Ignored: a long line never widens the panel; it is cut short instead.
        horizontal = QSizePolicy.Policy.Ignored if compact else QSizePolicy.Policy.Preferred
        label.setSizePolicy(horizontal, QSizePolicy.Policy.Preferred)
        style = label.style()
        style.unpolish(label)
        style.polish(label)
        label.ensurePolished()
        self.bar.setVisible(self._bar_wanted and not compact)
        height = label.fontMetrics().height() + COMPACT_PROGRESS_PADDING
        self.setFixedHeight(height if compact else GRAPH_HEIGHT)
        self._show_text()

    def show_progress(
        self, done: int, total: int, seconds_left: float | None, *, deepening: bool = False
    ) -> None:
        """`deepening`: the preview's evals stand, the full-depth searches go on."""
        self._bar_wanted = True
        self.bar.setVisible(not self._compact)
        if total <= 0:
            self.bar.setRange(0, 0)
        else:
            self.bar.setRange(0, total)
            self.bar.setValue(min(done, total))
        if seconds_left is None:
            key = (
                tr_key("player_eval.eval.deepening")
                if deepening
                else tr_key("player_eval.eval.starting")
            )
            self._set_text(tr(key))
        else:
            key = (
                tr_key("player_eval.eval.deepening_left")
                if deepening
                else tr_key("player_eval.eval.seconds_left")
            )
            self._set_text(tr(key, count=max(1, round(seconds_left))))

    def show_problem(self, text: str) -> None:
        self._bar_wanted = False
        self.bar.setVisible(False)
        self._set_text(text)

    def _set_text(self, text: str) -> None:
        self._text = text
        self._show_text()

    def _show_text(self) -> None:
        text = self._text
        if self._compact and self.label.width() > 0:
            text = self.label.fontMetrics().elidedText(
                text, Qt.TextElideMode.ElideRight, self.label.width()
            )
        self.label.setText(text)
        self.label.setToolTip(self._text if text != self._text else "")

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._show_text()


class _Dot(QWidget):
    """A small filled circle in a class's colour."""

    def __init__(self, color: QColor, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = color
        self.setFixedSize(DOT_SIZE, DOT_SIZE)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        painter.end()


def _cell(name: str, align: Qt.AlignmentFlag) -> QLabel:
    label = QLabel()
    label.setObjectName(name)
    label.setAlignment(align | Qt.AlignmentFlag.AlignVCenter)
    if name == "reviewHeader":
        label.setMaximumWidth(HEADER_WIDTH)
    return label


class _SidesTable(QWidget):
    """A grid of a dot column, a name column and White's then Black's column, headed by the
    players' names."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.grid = grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(0)
        grid.setColumnStretch(1, 1)
        grid.setColumnMinimumWidth(0, DOT_SIZE)
        grid.setColumnMinimumWidth(2, VALUE_WIDTH)
        grid.setColumnMinimumWidth(3, VALUE_WIDTH)
        self.white_header = _cell("reviewHeader", Qt.AlignmentFlag.AlignRight)
        self.black_header = _cell("reviewHeader", Qt.AlignmentFlag.AlignRight)
        grid.addWidget(self.white_header, 0, 2)
        grid.addWidget(self.black_header, 0, 3)

    def set_players(self, white: str, black: str) -> None:
        """The columns' names, elided to `HEADER_WIDTH` (whole in the tooltip)."""
        for label, name in ((self.white_header, white), (self.black_header, black)):
            metrics = label.fontMetrics()
            label.setText(metrics.elidedText(name, Qt.TextElideMode.ElideRight, HEADER_WIDTH))
            label.setToolTip(name)


class ReviewTable(_SidesTable):
    """Each class's count, one row per class (best first), White's then Black's column; the
    *book* row only with `set_book_shown`."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("reviewTable")
        grid = self.grid
        self.names: dict[MoveKind, QLabel] = {}
        self.counts: dict[MoveKind, tuple[QLabel, QLabel]] = {}
        self._book_row: tuple[QWidget, ...] = ()
        for row, kind in enumerate(MoveKind, start=1):
            dot = _Dot(REVIEW_COLORS[kind])
            grid.addWidget(dot, row, 0, Qt.AlignmentFlag.AlignVCenter)
            self.names[kind] = _cell("reviewName", Qt.AlignmentFlag.AlignLeft)
            grid.addWidget(self.names[kind], row, 1)
            white = _cell("reviewCount", Qt.AlignmentFlag.AlignRight)
            black = _cell("reviewCount", Qt.AlignmentFlag.AlignRight)
            grid.addWidget(white, row, 2)
            grid.addWidget(black, row, 3)
            self.counts[kind] = (white, black)
            if kind is MoveKind.BOOK:
                self._book_row = (dot, self.names[kind], white, black)
        self.set_book_shown(False)
        self.retranslate()

    @property
    def book_shown(self) -> bool:
        return not self.names[MoveKind.BOOK].isHidden()

    def set_book_shown(self, shown: bool) -> None:
        for widget in self._book_row:
            widget.setVisible(shown)

    def set_counts(self, counts: ReviewCounts) -> None:
        for kind, (white, black) in self.counts.items():
            white.setText(tr("player_eval.review.count", count=counts.white[kind]))
            black.setText(tr("player_eval.review.count", count=counts.black[kind]))

    def retranslate(self) -> None:
        for kind, label in self.names.items():
            label.setText(tr(REVIEW_KEYS[kind]))


class AccuracyTable(_SidesTable):
    """Each side's accuracy in the opening, the middlegame and the endgame, then over the game
    (bold); "—" where the side made no move."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("accuracyTable")
        grid = self.grid
        self.title = _cell("accuracyTitle", Qt.AlignmentFlag.AlignLeft)
        grid.addWidget(self.title, 0, 0, 1, 2)
        self.names: dict[Phase, QLabel] = {}
        self.values: dict[Phase, tuple[QLabel, QLabel]] = {}
        for row, phase in enumerate(Phase, start=1):
            name = "accuracyOverall" if phase is Phase.OVERALL else "reviewName"
            self.names[phase] = _cell(name, Qt.AlignmentFlag.AlignLeft)
            grid.addWidget(self.names[phase], row, 1)
            value = "accuracyOverall" if phase is Phase.OVERALL else "reviewCount"
            white = _cell(value, Qt.AlignmentFlag.AlignRight)
            black = _cell(value, Qt.AlignmentFlag.AlignRight)
            grid.addWidget(white, row, 2)
            grid.addWidget(black, row, 3)
            self.values[phase] = (white, black)
        self.retranslate()

    def set_accuracies(self, accuracies: Accuracies) -> None:
        for phase, (white, black) in self.values.items():
            white.setText(_accuracy_text(accuracies.white[phase]))
            black.setText(_accuracy_text(accuracies.black[phase]))

    def retranslate(self) -> None:
        self.title.setText(tr("player_eval.accuracy.title"))
        for phase, label in self.names.items():
            label.setText(tr(PHASE_KEYS[phase]))


def _accuracy_text(accuracy: float | None) -> str:
    if accuracy is None:
        return tr("player_eval.accuracy.none")
    return tr("player_eval.accuracy.value", accuracy=accuracy)

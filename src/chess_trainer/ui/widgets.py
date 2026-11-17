"""Small painted controls that look alike in the light and dark themes, and a wrapping layout.
See SPEC.md §8.

The controls draw themselves from the palette instead of relying on image files in style sheets,
so they need no assets and follow a theme change at once.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from PySide6.QtCore import (
    QEasingCurve,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPalette,
    QPen,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QLayout,
    QLayoutItem,
    QListView,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

TOGGLE_ANIMATION_MS = 120
POPUP_ROWS = 16
"""A `GroupedComboBox`'s list is at most as tall as this many one-line rows before it scrolls."""
POPUP_CHARS = 64
"""Average characters a `GroupedComboBox`'s list is wide at most before its rows wrap."""
POPUP_SCREEN_MARGIN = 8
ROW_PADDING = QSize(8, 4)
"""Space left and right, above and below a `GroupedComboBox` row's text."""
WRAP_INDENT_CHARS = 3
"""Average characters a wrapped row's continuation lines are indented by."""
RULE_HEIGHT = 9


class ComboBox(QComboBox):
    """A combo box with a painted chevron (the `QComboBox[chevron="true"]` style rules)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("chevron", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(self.palette().color(QPalette.ColorRole.PlaceholderText), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        centre = QPointF(self.width() - 14, self.height() / 2)
        chevron = QPainterPath(centre + QPointF(-4, -2))
        chevron.lineTo(centre + QPointF(0, 2))
        chevron.lineTo(centre + QPointF(4, -2))
        painter.drawPath(chevron)
        painter.end()


class GroupedComboBox(ComboBox):
    """A `ComboBox` whose items can be grouped under headers (bold, muted, not selectable; an
    empty header is a rule). Its list drops below the box at most `POPUP_ROWS` one-line rows tall
    and `POPUP_CHARS` characters wide (never narrower than the box) and scrolls only vertically:
    a row too long for the width wraps, its continuation lines indented. A row wraps only before
    a word matching `wrap_before` (any word when `None`)."""

    def __init__(
        self, parent: QWidget | None = None, *, wrap_before: re.Pattern[str] | None = None
    ) -> None:
        super().__init__(parent)
        # the style sheet's popup mode sizes the list to the screen and ignores the row limit
        self.setStyleSheet("QComboBox { combobox-popup: 0; }")
        view = QListView(self)
        self.setView(view)
        self._delegate = _GroupedDelegate(view, wrap_before)
        self.setItemDelegate(self._delegate)
        view.setResizeMode(QListView.ResizeMode.Adjust)  # rows re-wrap to a new width
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        view.setMouseTracking(True)
        self.setMaxVisibleItems(POPUP_ROWS)

    def add_header(self, text: str) -> None:
        """Append a header row: `text` above the items that follow, or a rule when empty."""
        self.addItem(text)
        model = self.model()
        assert isinstance(model, QStandardItemModel)
        item = model.item(self.count() - 1)
        item.setFlags(Qt.ItemFlag.NoItemFlags)

    def is_header(self, row: int) -> bool:
        return _is_header(self.model().index(row, 0))

    def showPopup(self) -> None:
        super().showPopup()
        view = self.view()
        popup = view.parentWidget()
        if popup is None:
            return
        delegate = self._delegate
        rows = [self.model().index(row, 0) for row in range(self.count())]
        frame = QSize(popup.width() - view.width(), popup.height() - view.height())
        screen = self.screen().availableGeometry()
        widest = min(
            self.fontMetrics().averageCharWidth() * POPUP_CHARS,
            screen.width() - 2 * POPUP_SCREEN_MARGIN,
        )
        natural = max((delegate.natural_width(index) for index in rows), default=0)
        width = max(self.width(), min(natural + frame.width(), widest))
        tallest = POPUP_ROWS * delegate.line_row_height()
        text_width = width - frame.width()
        content = sum(delegate.row_height(index, text_width) for index in rows)
        if content > tallest:  # the scroll bar takes some width: the rows wrap to the rest
            text_width -= view.verticalScrollBar().sizeHint().width()
        height = min(content, tallest) + frame.height()

        left = self.mapToGlobal(QPoint(0, 0)).x()
        left = min(left, screen.right() + 1 - POPUP_SCREEN_MARGIN - width)
        left = max(left, screen.left() + POPUP_SCREEN_MARGIN)
        top = self.mapToGlobal(QPoint(0, 0)).y()
        below = top + self.height()
        if below + height <= screen.bottom() + 1:
            y = below
        elif top - height >= screen.top():
            y = top - height
        else:
            y = max(screen.top(), screen.bottom() + 1 - height)
        popup.setGeometry(left, y, width, height)
        view.doItemsLayout()
        view.scrollTo(view.currentIndex())


def wrap_lines(
    text: str,
    fits: Callable[[str, bool], bool],
    wrap_before: re.Pattern[str] | None = None,
) -> list[str]:
    """`text` in lines: a line breaks only between words, before a word matching `wrap_before`
    (any word when `None`), and takes as many words as `fits(line, continuation)` allows. A
    piece that fits nowhere gets a line of its own."""
    pieces: list[str] = []
    for word in text.split(" "):
        if pieces and (wrap_before is None or wrap_before.match(word)):
            pieces.append(word)
        elif pieces:
            pieces[-1] = f"{pieces[-1]} {word}"
        else:
            pieces.append(word)
    lines: list[str] = []
    for piece in pieces:
        if lines and fits(f"{lines[-1]} {piece}", len(lines) > 1):
            lines[-1] = f"{lines[-1]} {piece}"
        else:
            lines.append(piece)
    return lines


def _is_header(index: QModelIndex | QPersistentModelIndex) -> bool:
    return index.isValid() and not index.flags() & Qt.ItemFlag.ItemIsEnabled


def _is_rule(index: QModelIndex | QPersistentModelIndex) -> bool:
    return _is_header(index) and not index.data()


class _GroupedDelegate(QStyledItemDelegate):
    """Paints a `GroupedComboBox`'s rows: wrapped to the list's width with indented continuation
    lines, headers bold in the muted colour, an empty header as a rule."""

    def __init__(self, view: QListView, wrap_before: re.Pattern[str] | None) -> None:
        super().__init__(view)
        self._view = view
        self._wrap_before = wrap_before

    def initStyleOption(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        super().initStyleOption(option, index)
        if _is_header(index):  # font and palette are copies: changed, then set back
            font = option.font
            font.setBold(True)
            option.font = font
            palette = option.palette
            muted = palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.PlaceholderText)
            palette.setColor(QPalette.ColorRole.Text, muted)  # every colour group
            option.palette = palette

    def _font(self, index: QModelIndex | QPersistentModelIndex) -> QFont:
        font = QFont(self._view.font())
        font.setBold(_is_header(index))
        return font

    def lines(self, index: QModelIndex | QPersistentModelIndex, text_width: int) -> list[str]:
        """The row's text in lines for a list `text_width` wide (padding included)."""
        metrics = QFontMetrics(self._font(index))
        room = text_width - 2 * ROW_PADDING.width()
        indent = metrics.averageCharWidth() * WRAP_INDENT_CHARS

        def fits(line: str, continuation: bool) -> bool:
            return metrics.horizontalAdvance(line) <= room - (indent if continuation else 0)

        return wrap_lines(str(index.data() or ""), fits, self._wrap_before)

    def natural_width(self, index: QModelIndex | QPersistentModelIndex) -> int:
        """The row's width on one line."""
        text = str(index.data() or "")
        return QFontMetrics(self._font(index)).horizontalAdvance(text) + 2 * ROW_PADDING.width()

    def line_row_height(self) -> int:
        """The height of a row of one line."""
        return QFontMetrics(self._view.font()).lineSpacing() + 2 * ROW_PADDING.height()

    def row_height(self, index: QModelIndex | QPersistentModelIndex, text_width: int) -> int:
        if _is_rule(index):
            return RULE_HEIGHT
        spacing = QFontMetrics(self._font(index)).lineSpacing()
        return len(self.lines(index, text_width)) * spacing + 2 * ROW_PADDING.height()

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        width = self._view.viewport().width()  # never wider: nothing to scroll sideways
        return QSize(width, self.row_height(index, width))

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        rect = opt.rect
        palette = opt.palette
        painter.save()
        if _is_rule(index):
            painter.setPen(QPen(palette.color(QPalette.ColorRole.PlaceholderText), 1))
            y = rect.center().y()
            painter.drawLine(
                rect.left() + ROW_PADDING.width(), y, rect.right() - ROW_PADDING.width(), y
            )
            painter.restore()
            return
        opt.text = ""  # the style draws the background and selection, the text is wrapped here
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        role = QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
        painter.setPen(palette.color(role))
        font = self._font(index)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        indent = metrics.averageCharWidth() * WRAP_INDENT_CHARS
        y = rect.top() + ROW_PADDING.height()
        for number, line in enumerate(self.lines(index, rect.width())):
            x = rect.left() + ROW_PADDING.width() + (indent if number else 0)
            line_rect = QRect(x, y, rect.right() - x, metrics.lineSpacing())
            painter.drawText(line_rect, Qt.AlignmentFlag.AlignVCenter, line)
            y += metrics.lineSpacing()
        painter.restore()


class Toggle(QCheckBox):
    """An on/off switch with its label on the right; behaves exactly like a `QCheckBox`."""

    TRACK = QSize(34, 18)
    SPACING = 10

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._position = 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(TOGGLE_ANIMATION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._on_progress)
        self.toggled.connect(self._on_toggled)

    def sizeHint(self) -> QSize:
        text = self.fontMetrics().horizontalAdvance(self.text())
        height = max(self.TRACK.height(), self.fontMetrics().height()) + 4
        return QSize(self.TRACK.width() + (self.SPACING + text if self.text() else 0) + 2, height)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def hitButton(self, pos: QPoint) -> bool:
        return self.rect().contains(pos)

    def _on_toggled(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        self._animation.stop()
        if not self.isVisible():
            self._position = target
            self.update()
            return
        self._animation.setStartValue(self._position)
        self._animation.setEndValue(target)
        self._animation.start()

    def _on_progress(self, value: object) -> None:
        if isinstance(value, float):
            self._position = value
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        palette = self.palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(1, (self.height() - self.TRACK.height()) / 2, *self.TRACK.toTuple())
        radius = track.height() / 2
        off = palette.color(QPalette.ColorRole.Mid)
        on = palette.color(QPalette.ColorRole.Highlight)
        if not self.isEnabled():
            on.setAlphaF(0.45)
        colour = QColor.fromRgbF(
            off.redF() + (on.redF() - off.redF()) * self._position,
            off.greenF() + (on.greenF() - off.greenF()) * self._position,
            off.blueF() + (on.blueF() - off.blueF()) * self._position,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colour)
        painter.drawRoundedRect(track, radius, radius)
        knob = track.height() - 4
        x = track.left() + 2 + (track.width() - knob - 4) * self._position
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(QRectF(x, track.top() + 2, knob, knob))
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(on, 1.5))
            ring = track.adjusted(-1.5, -1.5, 1.5, 1.5)
            painter.drawRoundedRect(ring, radius + 1.5, radius + 1.5)
        if self.text():
            role = QPalette.ColorRole.WindowText
            group = QPalette.ColorGroup.Normal if self.isEnabled() else QPalette.ColorGroup.Disabled
            painter.setPen(palette.color(group, role))
            text_rect = self.rect().adjusted(int(track.right()) + self.SPACING, 0, 0, 0)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter, self.text())
        painter.end()


class FlowLayout(QLayout):
    """Lays its items out left to right and wraps them onto further lines when the width runs
    out, like words in a paragraph; its height follows its width. With `uniform_height` every
    item is as tall as the tallest, so cards of different kinds line up."""

    def __init__(
        self, parent: QWidget | None = None, spacing: int = 12, *, uniform_height: bool = False
    ) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._spacing = spacing
        self._uniform_height = uniform_height
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def spacing(self) -> int:
        return self._spacing

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        """As wide as the widest item: anything narrower would cut it."""
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _arrange(self, rect: QRect, *, move: bool) -> int:
        """Place the items in `rect` (when `move`); the height they need."""
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x, y, line_height = area.x(), area.y(), 0
        tallest = max((i.sizeHint().height() for i in self._items), default=0)
        for item in self._items:
            hint = item.sizeHint()
            if self._uniform_height:
                hint.setHeight(tallest)
            if x > area.x() and x + hint.width() > area.right() + 1:
                x, y = area.x(), y + line_height + self._spacing
                line_height = 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()

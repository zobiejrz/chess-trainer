"""Small painted controls that look alike in the light and dark themes. See SPEC.md §8.

They draw themselves from the palette instead of relying on image files in style sheets, so
they need no assets and follow a theme change at once.
"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPaintEvent, QPalette, QPen
from PySide6.QtWidgets import QCheckBox, QComboBox, QWidget

from chess_puzzle_trainer.ui.appearance import ACCENT

TOGGLE_ANIMATION_MS = 120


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
        on = QColor(ACCENT)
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

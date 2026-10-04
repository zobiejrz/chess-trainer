"""Icons painted in code, so they follow the palette and need no asset files, plus the app icon.

See SPEC.md §4.1 (bundled resources) and §8.
"""

from __future__ import annotations

from enum import Enum
from importlib import resources

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QIcon,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPalette,
    QPen,
    QPixmap,
    QTransform,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QStyle, QStyleOptionToolButton, QToolButton, QWidget

from chess_puzzle_trainer.i18n import tr_key
from chess_puzzle_trainer.ui.i18n import Texts, on_language_changed

GEAR_TEETH = 8
EYEDROPPER_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">
<g stroke-linecap="round" stroke-linejoin="round">
<g stroke="#262421" stroke-opacity="0.55" fill="#262421" fill-opacity="0.55" stroke-width="4.5">
<path d="M5 19L14 10"/><path d="M11.5 7.5L16.5 12.5"/><circle cx="17.2" cy="6.8" r="2.6"/>
</g>
<g stroke="#ffffff" fill="#ffffff" stroke-width="2">
<path d="M5 19L14 10"/><path d="M11.5 7.5L16.5 12.5"/><circle cx="17.2" cy="6.8" r="2.6"/>
</g>
</g>
</svg>"""
"""An eyedropper, white with a soft dark outline so it shows on any square colour."""


def app_icon_data() -> bytes:
    """The bundled app icon (`resources/icons/app.png`), read through `importlib.resources`."""
    folder = resources.files("chess_puzzle_trainer.resources").joinpath("icons")
    return folder.joinpath("app.png").read_bytes()


def app_icon() -> QIcon:
    """The window and About icon; empty if the bundled image cannot be read."""
    pixmap = QPixmap()
    try:
        pixmap.loadFromData(app_icon_data())
    except OSError:
        return QIcon()
    return QIcon(pixmap)


def gear_path(rect: QRectF) -> QPainterPath:
    """A cog with `GEAR_TEETH` teeth and a hole, filling `rect` (centred, square)."""
    side = min(rect.width(), rect.height())
    outer = side / 2
    body = outer * 0.74
    hole = outer * 0.3
    tooth_width = outer * 0.36
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    path.addEllipse(QPointF(0, 0), body, body)
    tooth = QPainterPath()
    tooth.addRoundedRect(
        QRectF(-tooth_width / 2, -outer, tooth_width, outer - body * 0.5),
        tooth_width * 0.2,
        tooth_width * 0.2,
    )
    for index in range(GEAR_TEETH):
        turn = QTransform().rotate(index * 360 / GEAR_TEETH)
        path = path.united(turn.map(tooth))
    centre = QPainterPath()
    centre.addEllipse(QPointF(0, 0), hole, hole)
    path = path.subtracted(centre)
    return QTransform().translate(rect.center().x(), rect.center().y()).map(path)


class GearButton(QToolButton):
    """A flat gear button in the palette's button-text colour (`#iconButton` style)."""

    ICON_SIZE = 18

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("iconButton")
        self._texts = Texts()
        self._texts.bind(self.setToolTip, "common.settings")
        self._texts.bind(self.setAccessibleName, "common.settings")
        on_language_changed(self, self._texts.apply)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAutoRaise(True)

    def sizeHint(self) -> QSize:
        side = self.ICON_SIZE + 12
        return QSize(side, side)

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        painter = QPainter(self)
        self.style().drawPrimitive(
            QStyle.PrimitiveElement.PE_PanelButtonTool, option, painter, self
        )
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.palette().color(QPalette.ColorRole.ButtonText))
        side = float(self.ICON_SIZE)
        centre = QRectF(self.rect()).center()
        painter.drawPath(
            gear_path(QRectF(centre.x() - side / 2, centre.y() - side / 2, side, side))
        )
        painter.end()


class NavIcon(Enum):
    """The move-navigation arrows (§8 Panel)."""

    FIRST = "first"
    PREVIOUS = "previous"
    NEXT = "next"
    LAST = "last"


NAV_TIPS = {
    NavIcon.FIRST: tr_key("solving.nav_first"),
    NavIcon.PREVIOUS: tr_key("solving.nav_previous"),
    NavIcon.NEXT: tr_key("solving.nav_next"),
    NavIcon.LAST: tr_key("solving.nav_last"),
}
"""Tooltip and accessible name of each navigation button."""


def nav_path(icon: NavIcon, rect: QRectF) -> QPainterPath:
    """`icon` as strokes inside `rect`: a chevron, with a bar at the end for first and last."""
    half = min(rect.width(), rect.height()) * 0.32
    direction = -1 if icon in (NavIcon.FIRST, NavIcon.PREVIOUS) else 1
    shift = 0.0
    path = QPainterPath()
    if icon in (NavIcon.FIRST, NavIcon.LAST):
        shift = -direction * half * 0.25
        bar = direction * half * 0.75
        path.moveTo(bar, -half)
        path.lineTo(bar, half)
    path.moveTo(shift - direction * half * 0.5, -half)
    path.lineTo(shift + direction * half * 0.5, 0)
    path.lineTo(shift - direction * half * 0.5, half)
    return QTransform().translate(rect.center().x(), rect.center().y()).map(path)


class NavButton(QToolButton):
    """A flat arrow button for stepping through a puzzle's moves (`#iconButton` style); greyed
    out while disabled."""

    ICON_SIZE = 18

    def __init__(self, icon: NavIcon, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.icon_kind = icon
        self.setObjectName("iconButton")
        self._texts = Texts()
        self._texts.bind(self.setToolTip, NAV_TIPS[icon])
        self._texts.bind(self.setAccessibleName, NAV_TIPS[icon])
        on_language_changed(self, self._texts.apply)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoRaise(True)

    def sizeHint(self) -> QSize:
        return QSize(self.ICON_SIZE + 26, self.ICON_SIZE + 12)

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        painter = QPainter(self)
        self.style().drawPrimitive(
            QStyle.PrimitiveElement.PE_PanelButtonTool, option, painter, self
        )
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        group = QPalette.ColorGroup.Active if self.isEnabled() else QPalette.ColorGroup.Disabled
        pen = QPen(self.palette().color(group, QPalette.ColorRole.ButtonText), 2.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        side = float(self.ICON_SIZE)
        centre = QRectF(self.rect()).center()
        rect = QRectF(centre.x() - side / 2, centre.y() - side / 2, side, side)
        painter.drawPath(nav_path(self.icon_kind, rect))
        painter.end()


def draw_eyedropper(painter: QPainter, rect: QRectF) -> None:
    """Paint the eyedropper icon into `rect`."""
    QSvgRenderer(QByteArray(EYEDROPPER_SVG)).render(painter, rect)

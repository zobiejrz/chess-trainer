"""Icons drawn in code (painter paths and inline SVG), so they follow the palette and need no
asset files, plus the app icon. See SPEC.md §4.1 (bundled resources) and §8.
"""

from __future__ import annotations

import functools
import math
import sys
from enum import Enum
from importlib import resources

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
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
from PySide6.QtWidgets import (
    QPushButton,
    QStyle,
    QStyleOptionToolButton,
    QToolButton,
    QWidget,
)

from chess_trainer import WINDOWS_ICON_SCALE
from chess_trainer.i18n import tr_key
from chess_trainer.ui.appearance import GREEN
from chess_trainer.ui.i18n import Texts, on_language_changed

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
    folder = resources.files("chess_trainer.resources").joinpath("icons")
    return folder.joinpath("app.png").read_bytes()


_APP_ICON: list[QIcon] = []
"""The decoded app icon, once read (the About dialog shows it every time it opens)."""


def app_icon() -> QIcon:
    """The window and About icon; empty if the bundled image cannot be read."""
    if _APP_ICON:
        return QIcon(_APP_ICON[0])
    pixmap = QPixmap()
    try:
        pixmap.loadFromData(app_icon_data())
    except OSError:
        return QIcon()
    _APP_ICON.append(QIcon(pixmap))
    return QIcon(pixmap)


def window_icon(platform: str = sys.platform) -> QIcon:
    """The windows' (and taskbar's) icon: the app icon, on Windows within a transparent margin
    (`WINDOWS_ICON_SCALE`, SPEC §4.1), as the build's `.ico` is."""
    icon = app_icon()
    if platform != "win32" or icon.isNull():
        return icon
    source = icon.pixmap(icon.availableSizes()[0])
    padded = QPixmap(source.size())
    padded.fill(Qt.GlobalColor.transparent)
    inner = source.size() * WINDOWS_ICON_SCALE
    target = QRectF(
        (source.width() - inner.width()) / 2,
        (source.height() - inner.height()) / 2,
        inner.width(),
        inner.height(),
    )
    painter = QPainter(padded)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawPixmap(target, source, QRectF(source.rect()))
    painter.end()
    return QIcon(padded)


class SidebarIcon(Enum):
    """The sidebar's icons (§8 Navigation)."""

    PUZZLE_SETS = "puzzle_sets"
    OPENINGS = "openings"
    ENDGAMES = "endgames"
    PLAYER_EVAL = "player_eval"
    ANALYSIS = "analysis"
    SETTINGS = "settings"
    HELP = "help"


def _gear_outline(teeth: int = 8) -> bytes:
    """SVG path data of a cog outline in a 24 x 24 box: flat-topped teeth joined by arcs."""
    outer, inner, half_top, half_base = 10.0, 7.4, 9.0, 15.0
    step = 360 / teeth

    def point(radius: float, degrees: float) -> bytes:
        angle = math.radians(degrees - 90)
        return b"%.2f %.2f" % (12 + radius * math.cos(angle), 12 + radius * math.sin(angle))

    parts = [b"M" + point(inner, -half_base)]
    for index in range(teeth):
        centre = index * step
        parts.append(b"L" + point(outer, centre - half_top))
        parts.append(b"L" + point(outer, centre + half_top))
        parts.append(b"L" + point(inner, centre + half_base))
        arc = b"A%g %g 0 0 1 " % (inner, inner)
        parts.append(arc + point(inner, centre + step - half_base))
    return b" ".join(parts) + b"Z"


_SVG_HEAD = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
    b'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
)
SIDEBAR_SVG: dict[SidebarIcon, bytes] = {
    # A jigsaw piece: knobs on the top and right edges.
    SidebarIcon.PUZZLE_SETS: _SVG_HEAD
    + b'<path d="M4.5 8.5H8.8A2.6 2.6 0 1 1 13.2 8.5H17V12.3A2.6 2.6 0 1 1 17 16.7V20.5H4.5Z"/>'
    b"</svg>",
    # An open book: two pages from a spine, a repertoire to learn.
    SidebarIcon.OPENINGS: _SVG_HEAD
    + b'<path d="M12 6.5C9.8 4.9 6.6 4.5 3 5V18.5C6.6 18 9.8 18.4 12 20'
    b'C14.2 18.4 17.4 18 21 18.5V5C17.4 4.5 14.2 4.9 12 6.5Z"/><path d="M12 6.5V20"/></svg>',
    # A king: cross, crown and base.
    SidebarIcon.ENDGAMES: _SVG_HEAD + b'<path d="M12 2.5V7M9.8 4.7H14.2"/>'
    b'<path d="M7.2 18C5.8 15.6 3.6 13.4 5 10.8C6.5 8.2 9.8 9 12 12'
    b'C14.2 9 17.5 8.2 19 10.8C20.4 13.4 18.2 15.6 16.8 18Z"/>'
    b'<path d="M6.5 21.2H17.5"/></svg>',
    # A bar chart with a rising trend line: statistics on the player's games.
    SidebarIcon.PLAYER_EVAL: _SVG_HEAD + b'<path d="M3.5 20.5H20.5"/>'
    b'<path d="M6.5 20.5V14.5M11 20.5V11M15.5 20.5V13M20 20.5V8.5"/>'
    b'<path d="M4.5 10.5L9.5 6L13.5 8.5L19.5 3.5M16.2 3.5H19.5V6.8"/></svg>',
    # A magnifying glass: the analysis board.
    SidebarIcon.ANALYSIS: _SVG_HEAD + b'<circle cx="10.5" cy="10.5" r="6.5"/>'
    b'<path d="M15.3 15.3L20.5 20.5"/></svg>',
    SidebarIcon.SETTINGS: _SVG_HEAD
    + b'<path d="'
    + _gear_outline()
    + b'"/><circle cx="12" cy="12" r="3"/></svg>',
    # A question mark in a circle.
    SidebarIcon.HELP: _SVG_HEAD + b'<circle cx="12" cy="12" r="9.5"/>'
    b'<path d="M9.3 9.4A2.8 2.8 0 1 1 13.3 11.9C12.5 12.4 12 13 12 13.9V14.3"/>'
    b'<circle cx="12" cy="17.4" r="1.1" fill="currentColor" stroke="none"/></svg>',
}
"""Line icons on a 24 x 24 grid; `currentColor` is replaced by the colour they are drawn in."""


def sidebar_svg(icon: SidebarIcon, colour: QColor) -> bytes:
    """`icon`'s SVG drawn in `colour` (opaque `#rrggbb`)."""
    return SIDEBAR_SVG[icon].replace(b"currentColor", colour.name().encode())


@functools.lru_cache(maxsize=64)
def _renderer(icon: SidebarIcon, colour: str) -> QSvgRenderer:
    return QSvgRenderer(QByteArray(sidebar_svg(icon, QColor(colour))))


def draw_sidebar_icon(painter: QPainter, icon: SidebarIcon, rect: QRectF, colour: QColor) -> None:
    """Paint `icon` into `rect` in `colour`, so it follows the light or dark palette."""
    _renderer(icon, colour.name()).render(painter, rect)


def sidebar_icon(icon: SidebarIcon, colour: QColor, size: int = 16) -> QIcon:
    """`icon` in `colour` as a `size`-pixel `QIcon` (drawn at 2x for high-DPI screens)."""
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.setDevicePixelRatio(2.0)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    draw_sidebar_icon(painter, icon, QRectF(0, 0, size, size), colour)
    painter.end()
    return QIcon(pixmap)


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


class AnalysisButton(QToolButton):
    """A flat magnifying-glass button: "Open in analysis board" (§15.6)."""

    ICON_SIZE = 18

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("iconButton")
        self._texts = Texts()
        self._texts.bind(self.setToolTip, "analysis.open_in_analysis")
        self._texts.bind(self.setAccessibleName, "analysis.open_in_analysis")
        on_language_changed(self, self._texts.apply)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoRaise(True)

    def sizeHint(self) -> QSize:
        return QSize(self.ICON_SIZE + 12, self.ICON_SIZE + 12)

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        painter = QPainter(self)
        self.style().drawPrimitive(
            QStyle.PrimitiveElement.PE_PanelButtonTool, option, painter, self
        )
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = float(self.ICON_SIZE)
        centre = QRectF(self.rect()).center()
        rect = QRectF(centre.x() - side / 2, centre.y() - side / 2, side, side)
        colour = self.palette().color(QPalette.ColorRole.ButtonText)
        draw_sidebar_icon(painter, SidebarIcon.ANALYSIS, rect, colour)
        painter.end()


def draw_info(painter: QPainter, rect: QRectF, colour: QColor) -> None:
    """An "i" in a circle outline filling `rect`."""
    side = min(rect.width(), rect.height())
    centre = rect.center()
    pen = QPen(colour, max(1.4, side * 0.09))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    radius = side / 2 - pen.widthF() / 2
    painter.drawEllipse(centre, radius, radius)
    pen.setWidthF(max(1.6, side * 0.12))
    painter.setPen(pen)
    stem = QRectF(centre.x(), centre.y() - side * 0.04, 0, side * 0.3)
    painter.drawLine(stem.topLeft(), stem.bottomLeft())
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(colour)
    dot = side * 0.075
    painter.drawEllipse(QRectF(centre.x() - dot, centre.y() - side * 0.26 - dot, 2 * dot, 2 * dot))


class InfoButton(QToolButton):
    """A flat "i" button, as `AnalysisButton`: the About of the opening, folder or set being
    solved (§8, §14.10)."""

    ICON_SIZE = AnalysisButton.ICON_SIZE

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("iconButton")
        self._texts = Texts()
        self._texts.bind(self.setToolTip, "set_info.info_tip")
        self._texts.bind(self.setAccessibleName, "set_info.info_name")
        on_language_changed(self, self._texts.apply)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoRaise(True)

    def sizeHint(self) -> QSize:
        return QSize(self.ICON_SIZE + 12, self.ICON_SIZE + 12)

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        painter = QPainter(self)
        self.style().drawPrimitive(
            QStyle.PrimitiveElement.PE_PanelButtonTool, option, painter, self
        )
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = float(self.ICON_SIZE)
        centre = QRectF(self.rect()).center()
        rect = QRectF(centre.x() - side / 2, centre.y() - side / 2, side, side)
        draw_info(painter, rect, self.palette().color(QPalette.ColorRole.ButtonText))
        painter.end()


def draw_help(painter: QPainter, rect: QRectF, colour: QColor) -> None:
    """A question mark in a circle outline filling `rect` (drawn, so no font is involved)."""
    side = min(rect.width(), rect.height())
    centre = rect.center()
    pen = QPen(colour, max(1.4, side * 0.09))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    radius = side / 2 - pen.widthF() / 2
    painter.drawEllipse(centre, radius, radius)
    pen.setWidthF(max(1.6, side * 0.11))
    painter.setPen(pen)
    hook = side * 0.14
    bowl = QRectF(centre.x() - hook, centre.y() - side * 0.27, 2 * hook, 2 * hook)
    path = QPainterPath()
    path.arcMoveTo(bowl, 160)
    path.arcTo(bowl, 160, -230)
    path.lineTo(centre.x(), centre.y() + side * 0.07)
    painter.drawPath(path)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(colour)
    dot = side * 0.07
    painter.drawEllipse(QRectF(centre.x() - dot, centre.y() + side * 0.22 - dot, 2 * dot, 2 * dot))


class HelpButton(QToolButton):
    """A flat "?" button, as `InfoButton`: how to play what is on the board. The page sets the
    tooltip and accessible name."""

    ICON_SIZE = AnalysisButton.ICON_SIZE

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("iconButton")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoRaise(True)

    def sizeHint(self) -> QSize:
        return QSize(self.ICON_SIZE + 12, self.ICON_SIZE + 12)

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        painter = QPainter(self)
        self.style().drawPrimitive(
            QStyle.PrimitiveElement.PE_PanelButtonTool, option, painter, self
        )
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = float(self.ICON_SIZE)
        centre = QRectF(self.rect()).center()
        rect = QRectF(centre.x() - side / 2, centre.y() - side / 2, side, side)
        draw_help(painter, rect, self.palette().color(QPalette.ColorRole.ButtonText))
        painter.end()


def play_path(rect: QRectF) -> QPainterPath:
    """A play triangle pointing right, centred (by its area) in `rect`."""
    half = min(rect.width(), rect.height()) / 2
    centre = rect.center()
    left = centre.x() - half * 0.7
    path = QPainterPath()
    path.moveTo(left, centre.y() - half)
    path.lineTo(centre.x() + half * 0.9, centre.y())
    path.lineTo(left, centre.y() + half)
    path.closeSubpath()
    return path


class PlayButton(QToolButton):
    """A round green button with a white play triangle (the home screen's puzzle sets, §8):
    lighter under the mouse, darker while pressed, ringed while it has keyboard focus. The page
    sets the tooltip and accessible name."""

    SIDE = 30
    ICON_SIZE = 10

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("playButton")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAutoRaise(True)
        self.setFixedSize(self.SIDE, self.SIDE)

    def sizeHint(self) -> QSize:
        return QSize(self.SIDE, self.SIDE)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fill = QColor(GREEN)
        if not self.isEnabled():
            fill.setAlphaF(0.35)
        elif self.isDown():
            fill = fill.darker(115)
        elif self.underMouse():
            fill = fill.lighter(112)
        circle = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        if self.hasFocus():
            painter.setPen(QPen(self.palette().color(QPalette.ColorRole.Highlight), 2))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawEllipse(circle)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#ffffff"))
        self._paint_glyph(painter, circle)
        painter.end()

    def _paint_glyph(self, painter: QPainter, circle: QRectF) -> None:
        side = float(self.ICON_SIZE)
        centre = circle.center()
        rect = QRectF(centre.x() - side / 2 + 1, centre.y() - side / 2, side, side)
        painter.drawPath(play_path(rect))


class PauseButton(PlayButton):
    """The solving page's pause / resume toggle (§7.4): a pause symbol while the puzzle runs, a
    play triangle while it is paused. The page sets the tooltip and accessible name."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._paused = False

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self.update()

    def _paint_glyph(self, painter: QPainter, circle: QRectF) -> None:
        if self._paused:
            super()._paint_glyph(painter, circle)
            return
        centre = circle.center()
        width, height, gap = 3.0, float(self.ICON_SIZE), 3.0
        for left in (centre.x() - gap / 2 - width, centre.x() + gap / 2):
            painter.drawRoundedRect(QRectF(left, centre.y() - height / 2, width, height), 1, 1)


def draw_eyedropper(painter: QPainter, rect: QRectF) -> None:
    """Paint the eyedropper icon into `rect`."""
    QSvgRenderer(QByteArray(EYEDROPPER_SVG)).render(painter, rect)


PLATFORM_COLOURS = {"chess.com": "#6f9a3c", "lichess": "#4f4b47"}
"""Badge colours per platform (`Platform` values): a plain badge, not the sites' logos."""


def platform_icon(platform: str, size: int = 20, gap: int = 0) -> QIcon:
    """A small rounded badge in the platform's colour with a white pawn, followed by `gap`
    pixels of blank space (room before the text beside it)."""
    pixmap = QPixmap((size + gap) * 2, size * 2)  # drawn at 2x for high-DPI screens
    pixmap.setDevicePixelRatio(2.0)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(PLATFORM_COLOURS.get(platform, "#808080")))
    painter.drawRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)
    scale = size / 24
    pawn = QPainterPath()
    pawn.addEllipse(QRectF(9 * scale, 4.2 * scale, 6 * scale, 6 * scale))
    pawn.moveTo(9.6 * scale, 11.2 * scale)
    pawn.lineTo(14.4 * scale, 11.2 * scale)
    pawn.lineTo(16.2 * scale, 17.4 * scale)
    pawn.lineTo(7.8 * scale, 17.4 * scale)
    pawn.closeSubpath()
    pawn.addRoundedRect(QRectF(6.2 * scale, 17.8 * scale, 11.6 * scale, 2.6 * scale), scale, scale)
    painter.setBrush(QColor("#ffffff"))
    painter.drawPath(pawn)
    painter.end()
    return QIcon(pixmap)


def pin_path(rect: QRectF) -> QPainterPath:
    """A push pin leaning right, inside `rect`: a head, a body and the needle."""
    path = QPainterPath()
    path.moveTo(8.5, 3)
    path.lineTo(15.5, 3)
    path.moveTo(10, 3)
    path.lineTo(9.5, 10)
    path.lineTo(6.5, 13.5)
    path.lineTo(17.5, 13.5)
    path.lineTo(14.5, 10)
    path.lineTo(14, 3)
    path.moveTo(12, 13.5)
    path.lineTo(12, 21)
    scale = min(rect.width(), rect.height()) / 24
    transform = QTransform().translate(rect.center().x(), rect.center().y())
    transform = transform.rotate(30).scale(scale, scale).translate(-12, -12)
    return transform.map(path)


def draw_pin(painter: QPainter, rect: QRectF, colour: QColor, pinned: bool) -> None:
    """The pin icon in `colour`, filled when `pinned`, an outline otherwise."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(colour, max(1.2, rect.width() / 12))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(colour if pinned else Qt.BrushStyle.NoBrush)
    painter.drawPath(pin_path(rect))
    painter.restore()


def plus_path(rect: QRectF) -> QPainterPath:
    """A plus sign as two strokes centred in `rect`."""
    half = min(rect.width(), rect.height()) / 2
    centre = rect.center()
    path = QPainterPath()
    path.moveTo(centre.x() - half, centre.y())
    path.lineTo(centre.x() + half, centre.y())
    path.moveTo(centre.x(), centre.y() - half)
    path.lineTo(centre.x(), centre.y() + half)
    return path


class AddButton(QPushButton):
    """A square push button showing a plus sign instead of text (the opening pages' "+",
    §14.4, §14.9), as tall as a text button of its style. The page sets the tooltip and
    accessible name."""

    ICON_SIZE = 14

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:
        height = super().sizeHint().height()  # an empty text still counts a line's height
        return QSize(height, height)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        group = QPalette.ColorGroup.Active if self.isEnabled() else QPalette.ColorGroup.Disabled
        pen = QPen(self.palette().color(group, QPalette.ColorRole.ButtonText), 2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        side = float(self.ICON_SIZE)
        centre = QRectF(self.rect()).center()
        rect = QRectF(centre.x() - side / 2, centre.y() - side / 2, side, side)
        painter.drawPath(plus_path(rect))
        painter.end()


PIN_COLOUR = "#d9534f"
"""A pinned item's pin."""


class PinButton(QToolButton):
    """A checkable pin: filled and red while the item is pinned, a faint outline otherwise
    (§14.9). The page sets the tooltip."""

    ICON_SIZE = 18

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("pinButton")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoRaise(True)
        self.setFixedSize(self.ICON_SIZE + 10, self.ICON_SIZE + 10)

    def sizeHint(self) -> QSize:
        return QSize(self.ICON_SIZE + 10, self.ICON_SIZE + 10)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        back = self.palette().color(QPalette.ColorRole.Base)
        back.setAlpha(230 if self.underMouse() or self.isChecked() else 170)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(back)
        painter.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        side = float(self.ICON_SIZE)
        centre = QRectF(self.rect()).center()
        rect = QRectF(centre.x() - side / 2, centre.y() - side / 2, side, side)
        colour = (
            QColor(PIN_COLOUR)
            if self.isChecked()
            else self.palette().color(QPalette.ColorRole.ButtonText)
        )
        draw_pin(painter, rect, colour, self.isChecked())
        painter.end()

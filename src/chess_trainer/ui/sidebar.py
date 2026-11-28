"""The main window's left sidebar: the pages, and the settings and help buttons. See SPEC.md §8.

The pages are listed at the top as icon + label items, the current one marked with a filled
background, an accent bar and a bold label; a thin divider sets Evaluation apart from the
training pages above it; the settings gear and the question mark (About)
sit at the bottom. The sidebar collapses to its icons (labels move to the tooltips) while a
puzzle is on the board. Tab reaches the items, the arrow keys move between them and Space,
Return or Enter activate one; activating a page only asks for it (`page_requested`), the
window decides what shows and calls `set_current`. A dot on the settings button marks a newer
release of the app (§18); its tooltip says so.
"""

from __future__ import annotations

from enum import Enum

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QFocusEvent, QFont, QKeyEvent, QPainter, QPaintEvent, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QBoxLayout,
    QButtonGroup,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import tr, tr_key
from chess_trainer.ui.i18n import on_language_changed
from chess_trainer.ui.icons import SidebarIcon, draw_sidebar_icon


class Page(Enum):
    """The top-level pages the sidebar lists, in order."""

    PUZZLE_SETS = "puzzle_sets"
    OPENINGS = "openings"
    ENDGAMES = "endgames"
    PLAYER_EVAL = "player_eval"
    ANALYSIS = "analysis"


PAGE_ICONS = {
    Page.PUZZLE_SETS: SidebarIcon.PUZZLE_SETS,
    Page.OPENINGS: SidebarIcon.OPENINGS,
    Page.ENDGAMES: SidebarIcon.ENDGAMES,
    Page.PLAYER_EVAL: SidebarIcon.PLAYER_EVAL,
    Page.ANALYSIS: SidebarIcon.ANALYSIS,
}
DIVIDER_BEFORE = frozenset({Page.PLAYER_EVAL})
"""Pages with a divider above them, separating them from the training pages."""
PAGE_LABELS = {
    Page.PUZZLE_SETS: tr_key("sidebar.puzzle_sets"),
    Page.OPENINGS: tr_key("sidebar.openings"),
    Page.ENDGAMES: tr_key("sidebar.endgames"),
    Page.PLAYER_EVAL: tr_key("sidebar.player_eval"),
    Page.ANALYSIS: tr_key("sidebar.analysis"),
}


KEYBOARD_FOCUS = (
    Qt.FocusReason.TabFocusReason,
    Qt.FocusReason.BacktabFocusReason,
    Qt.FocusReason.ShortcutFocusReason,
)
"""Focus reasons that show the focus ring (not a click, nor the window opening)."""


class SidebarButton(QAbstractButton):
    """A flat sidebar item: an icon in the palette's button-text colour and, for page items
    while there is room, a label beside it."""

    HEIGHT = 40
    ICON_SIZE = 20
    ICON_BOX = 44
    """Width of the square-ish area the icon is centred in (also an icon-only button's width)."""
    MIN_LABEL_WIDTH = 24
    """Narrower than this, the label is not drawn (while the sidebar collapses)."""

    step_focus = Signal(int)
    """An arrow key asked to move the focus to the previous (-1) or next (+1) item."""

    def __init__(
        self, icon: SidebarIcon, key: str, *, labelled: bool, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.icon_kind = icon
        self.key = key
        self.labelled = labelled
        self._show_label = labelled
        self._focus_ring = False
        """The focus came from the keyboard, so it is shown."""
        self._badge_key: str | None = None
        """The dot's message (tooltip and accessible description); `None`: no dot."""
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        if labelled:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.setMinimumWidth(self.ICON_BOX)
        else:
            self.setFixedSize(self.ICON_BOX, self.HEIGHT)
        self.retranslate()

    def label(self) -> str:
        return tr(self.key)

    def set_label_shown(self, shown: bool) -> None:
        """Show the label beside the icon (expanded) or as the tooltip (collapsed)."""
        self._show_label = self.labelled and shown
        self.retranslate()
        self.update()

    def label_shown(self) -> bool:
        return self._show_label

    def set_badge(self, key: str | None) -> None:
        """Show a dot on the icon that the message `key` explains, or none (`None`)."""
        if key != self._badge_key:
            self._badge_key = key
            self.retranslate()
            self.update()

    @property
    def badge(self) -> str | None:
        return self._badge_key

    def retranslate(self) -> None:
        self.setAccessibleName(self.label())
        badge = "" if self._badge_key is None else tr(self._badge_key)
        self.setAccessibleDescription(badge)
        tip = "" if self._show_label else self.label()
        self.setToolTip("\n".join(part for part in (tip, badge) if part))

    def sizeHint(self) -> QSize:
        if not self.labelled:
            return QSize(self.ICON_BOX, self.HEIGHT)
        width = self.ICON_BOX + self.fontMetrics().horizontalAdvance(self.label()) + 16
        return QSize(width, self.HEIGHT)

    def focusInEvent(self, event: QFocusEvent) -> None:
        if event.reason() != Qt.FocusReason.ActiveWindowFocusReason:
            self._focus_ring = event.reason() in KEYBOARD_FOCUS
        super().focusInEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.step_focus.emit(-1 if key == Qt.Key.Key_Up else 1)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        palette = self.palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        background = None
        if self.isChecked() or self.isDown():
            background = palette.color(QPalette.ColorRole.Dark)
        elif self.underMouse():
            background = palette.color(QPalette.ColorRole.Midlight)
        if background is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(background)
            painter.drawRoundedRect(rect, 6, 6)
        accent = palette.color(QPalette.ColorRole.Accent)
        if self.isChecked():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawRoundedRect(QRectF(rect.left(), rect.center().y() - 9, 3, 18), 1.5, 1.5)
        if self.hasFocus() and self._focus_ring:
            painter.setPen(QPen(accent, 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(0.75, 0.75, -0.75, -0.75), 6, 6)

        group = QPalette.ColorGroup.Active if self.isEnabled() else QPalette.ColorGroup.Disabled
        colour = palette.color(group, QPalette.ColorRole.ButtonText)
        side = float(self.ICON_SIZE)
        centre_y = rect.center().y()
        icon_rect = QRectF((self.ICON_BOX - side) / 2, centre_y - side / 2, side, side)
        draw_sidebar_icon(painter, self.icon_kind, icon_rect, colour)
        if self._badge_key is not None:
            radius = 3.5
            centre = QPointF(icon_rect.right() - radius + 2, icon_rect.top() + radius - 2)
            painter.setPen(QPen(palette.color(QPalette.ColorRole.Window), 1.5))
            painter.setBrush(accent)
            painter.drawEllipse(centre, radius, radius)

        room = self.width() - self.ICON_BOX - 8
        if self._show_label and room >= self.MIN_LABEL_WIDTH:
            font = QFont(self.font())
            font.setBold(self.isChecked())
            painter.setFont(font)
            painter.setPen(colour)
            text = painter.fontMetrics().elidedText(self.label(), Qt.TextElideMode.ElideRight, room)
            painter.drawText(
                QRectF(self.ICON_BOX, rect.top(), room, rect.height()),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                text,
            )
        painter.end()


class SidebarDivider(QWidget):
    """A thin horizontal line between groups of page items."""

    HEIGHT = 9

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.Mid))
        y = self.height() // 2
        painter.drawLine(6, y, self.width() - 7, y)
        painter.end()


class Sidebar(QWidget):
    """The page list and the settings and help buttons, down the window's left edge."""

    EXPANDED_WIDTH = 200
    COLLAPSED_WIDTH = SidebarButton.ICON_BOX + 16
    ANIMATION_MS = 160

    page_requested = Signal(object)
    """A page item was activated (`Page`); also when it is already the current page."""
    settings_requested = Signal()
    about_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sidebar")
        self._collapsed = False
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.page_buttons: dict[Page, SidebarButton] = {}
        for page in Page:
            button = SidebarButton(PAGE_ICONS[page], PAGE_LABELS[page], labelled=True)
            button.setCheckable(True)
            button.clicked.connect(lambda _checked=False, page=page: self._on_page(page))
            self._group.addButton(button)
            self.page_buttons[page] = button
        self.settings_button = SidebarButton(
            SidebarIcon.SETTINGS, tr_key("common.settings"), labelled=False
        )
        self.settings_button.clicked.connect(lambda: self.settings_requested.emit())
        self.help_button = SidebarButton(SidebarIcon.HELP, tr_key("sidebar.about"), labelled=False)
        self.help_button.clicked.connect(lambda: self.about_requested.emit())
        for button in self.buttons():
            button.step_focus.connect(lambda step, button=button: self._step_focus(button, step))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 12, 8, 12)
        layout.setSpacing(4)
        self.dividers: list[SidebarDivider] = []
        for page, button in self.page_buttons.items():
            if page in DIVIDER_BEFORE:
                divider = SidebarDivider()
                self.dividers.append(divider)
                layout.addWidget(divider)
            layout.addWidget(button)
        layout.addStretch(1)
        self._bottom = QWidget()
        self._bottom_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self._bottom)
        self._bottom_layout.setContentsMargins(0, 0, 0, 0)
        self._bottom_layout.setSpacing(4)
        self._bottom_layout.addWidget(self.settings_button)
        self._bottom_layout.addWidget(self.help_button)
        layout.addWidget(self._bottom, 0, Qt.AlignmentFlag.AlignLeft)

        self._animation = QVariantAnimation(self)
        self._animation.setDuration(self.ANIMATION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(lambda width: self.setFixedWidth(int(width)))
        self._animation.finished.connect(self._settle)
        self.setFixedWidth(self.EXPANDED_WIDTH)
        self._settle()
        on_language_changed(self, self.retranslate)

    def buttons(self) -> list[SidebarButton]:
        """Every item in focus order: the pages, then settings and help."""
        return [*self.page_buttons.values(), self.settings_button, self.help_button]

    def current_page(self) -> Page | None:
        return next((page for page, b in self.page_buttons.items() if b.isChecked()), None)

    def set_current(self, page: Page) -> None:
        """Mark `page` as the one showing."""
        self.page_buttons[page].setChecked(True)

    @property
    def collapsed(self) -> bool:
        """Whether the sidebar shows (or is collapsing to) its icons only."""
        return self._collapsed

    def set_collapsed(self, collapsed: bool, *, animate: bool = True) -> None:
        """Collapse to the icons, or expand to icons and labels; animated unless `animate` is
        false (or the sidebar is hidden)."""
        if collapsed == self._collapsed:
            return
        self._collapsed = collapsed
        target = self.COLLAPSED_WIDTH if collapsed else self.EXPANDED_WIDTH
        self._animation.stop()
        if collapsed:  # stack the bottom buttons now, so they fit while the sidebar narrows
            self._arrange_bottom()
        else:  # labels fade in as room appears
            for button in self.page_buttons.values():
                button.set_label_shown(True)
        if animate and self.isVisible():
            self._animation.setStartValue(self.width())
            self._animation.setEndValue(target)
            self._animation.start()
        else:
            self.setFixedWidth(target)
            self._settle()

    def retranslate(self) -> None:
        for button in self.buttons():
            button.retranslate()
            button.update()

    def _settle(self) -> None:
        """Lay the sidebar out for its final width."""
        self._arrange_bottom()
        for button in self.page_buttons.values():
            button.set_label_shown(not self._collapsed)

    def _arrange_bottom(self) -> None:
        self._bottom_layout.setDirection(
            QBoxLayout.Direction.TopToBottom
            if self._collapsed
            else QBoxLayout.Direction.LeftToRight
        )

    def _on_page(self, page: Page) -> None:
        self.page_requested.emit(page)

    def _step_focus(self, button: SidebarButton, step: int) -> None:
        items = self.buttons()
        items[(items.index(button) + step) % len(items)].setFocus(Qt.FocusReason.TabFocusReason)

    def paintEvent(self, event: QPaintEvent) -> None:
        palette = self.palette()
        painter = QPainter(self)
        painter.fillRect(self.rect(), palette.color(QPalette.ColorRole.Base))
        painter.setPen(palette.color(QPalette.ColorRole.Mid))
        right = self.width() - 1
        painter.drawLine(right, 0, right, self.height())
        painter.end()

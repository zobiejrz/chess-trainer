"""The settings dialog: look, language, board, moves and sound. See SPEC.md §8, §9.1, §9.2.

The settings are grouped in tabs: General, Board, Moves and Evaluation; the buttons below them
act on every tab. Controls edit a `SettingsDraft`; nothing is saved or applied until Apply, and
the Apply button is enabled only while something is pending. Reset loads the defaults as
pending edits; closing with pending edits asks whether to apply or discard them. A small
preview board on the Board tab shows the pending colours, piece set and animation speed.
Settings saved elsewhere show up in every control the user has not edited. The dialog is not
modal, so the board stays usable behind it. Installed piece sets are rescanned whenever the
dialog is shown and whenever the user piece-set folder changes. The Evaluation tab lists the
user's accounts (edited at once, outside Apply), the download policy and the Stockfish engine
(§13.3, §13.10, §13.11). The General tab's User Agent section edits the username and email
sent with every request to Chess.com and Lichess (§13.7). The danger zone, on the General
tab, erases all training history after a confirmation.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from functools import partial
from pathlib import Path
from typing import Any

import chess
from PySide6.QtCore import QFileSystemWatcher, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPolygonF,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QBoxLayout,
    QButtonGroup,
    QColorDialog,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import (
    DEFAULT_LANGUAGE,
    available_languages,
    tr,
    tr_key,
    translator,
)
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.player_eval.engine_pass import EngineConfig
from chess_trainer.player_eval.http import (
    UserAgentError,
    UserAgentProblem,
    build_user_agent,
    user_agent_pieces,
)
from chess_trainer.player_eval.models import Account
from chess_trainer.player_eval.players import Validator
from chess_trainer.settings import (
    BOARD_PRESETS,
    AppTheme,
    BoardColours,
    BoardPreset,
    DownloadPolicy,
    Settings,
    SettingsDraft,
    SettingsStore,
    preset_for,
)
from chess_trainer.settings.model import (
    MAX_ENGINE_COUNT,
    MAX_ENGINE_DEPTH,
    MAX_ENGINE_THREADS,
    MAX_SOUND_VOLUME,
    MAX_USER_AGENT_FIELD_CHARS,
)
from chess_trainer.ui.appearance import BAD
from chess_trainer.ui.board import ChessBoardWidget
from chess_trainer.ui.dialogs import QtDialogs
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import draw_eyedropper
from chess_trainer.ui.player_eval.labels import USER_AGENT_PROBLEM_KEYS
from chess_trainer.ui.player_eval.player_list import AskRemove, PlayerListWidget
from chess_trainer.ui.player_eval.players import PlayerRegistry
from chess_trainer.ui.theme import board_theme
from chess_trainer.ui.widgets import ComboBox, Toggle

ColourChooser = Callable[[str, str], str | None]
"""`(title, initial "#rrggbb")` → the chosen `#rrggbb`, or `None` if cancelled."""
Confirm = Callable[[str, str, str], bool]
"""`(title, text, action)` → whether the user accepted; Cancel is the default."""

PREVIEW_SIZE = 248
RESCAN_DELAY_MS = 250
PREVIEW_MOVES = ("e2e4", "e7e5", "g1f3", "b8c6", "f1c4", "g8f6")
"""An Italian Game; the last move is replayed to show the animation speed."""
THEME_KEYS = {
    AppTheme.SYSTEM: tr_key("settings.theme_system"),
    AppTheme.LIGHT: tr_key("settings.theme_light"),
    AppTheme.DARK: tr_key("settings.theme_dark"),
}
DOWNLOAD_KEYS = {
    DownloadPolicy.ASK: (
        tr_key("player_eval.settings.download_ask"),
        tr_key("player_eval.settings.download_ask_tip"),
    ),
    DownloadPolicy.ALWAYS: (
        tr_key("player_eval.settings.download_always"),
        tr_key("player_eval.settings.download_always_tip"),
    ),
    DownloadPolicy.NEVER: (
        tr_key("player_eval.settings.download_never"),
        tr_key("player_eval.settings.download_never_tip"),
    ),
}
EngineChooser = Callable[[str], str | None]
"""`(title)` → the chosen engine executable, or `None` if cancelled."""


class SettingsTab(Enum):
    """The dialog's tabs, left to right; the value is the tab's index."""

    GENERAL = 0
    BOARD = 1
    MOVES = 2
    EVALUATION = 3


TAB_KEYS = {
    SettingsTab.GENERAL: tr_key("settings.general"),
    SettingsTab.BOARD: tr_key("settings.board"),
    SettingsTab.MOVES: tr_key("settings.moves"),
    SettingsTab.EVALUATION: tr_key("player_eval.settings.title"),
}

_STYLE = f"""
#sectionTitle {{ font-size: 15px; font-weight: 600; }}
#dangerTitle {{ font-size: 15px; font-weight: 600; color: {BAD}; }}
#segment {{ padding: 6px 16px; border-radius: 0; }}
#segment:checked {{ color: palette(highlighted-text); background: palette(highlight);
                    border-color: palette(highlight); }}
#segment[position="first"] {{ border-top-left-radius: 6px; border-bottom-left-radius: 6px; }}
#segment[position="last"] {{ border-top-right-radius: 6px; border-bottom-right-radius: 6px; }}
#problems {{ color: {BAD}; }}
#swatch {{ border: none; background: transparent; }}
"""


def format_ms(milliseconds: int, zero: str) -> str:
    """`zero` for 0, `350 ms` below a second, `1.5 s` from a second on."""
    if milliseconds <= 0:
        return zero
    if milliseconds < 1000:
        return tr("settings.milliseconds", value=milliseconds)
    return tr("settings.seconds", value=milliseconds / 1000)


def qt_colour_chooser(parent: QWidget) -> ColourChooser:
    def choose(title: str, initial: str) -> str | None:
        colour = QColorDialog.getColor(QColor(initial), parent, title)
        return colour.name() if colour.isValid() else None

    return choose


def qt_engine_chooser(parent: QWidget) -> EngineChooser:
    def choose(title: str) -> str | None:
        name, _ = QFileDialog.getOpenFileName(parent, title)
        return name or None

    return choose


def open_in_file_manager(path: Path) -> bool:
    path.mkdir(parents=True, exist_ok=True)
    return QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def _section(texts: Texts, key: str) -> QLabel:
    label = QLabel()
    label.setObjectName("sectionTitle")
    texts.bind(label.setText, key)
    return label


def _muted() -> QLabel:
    label = QLabel()
    label.setObjectName("muted")
    label.setWordWrap(True)
    return label


class MsSlider(QWidget):
    """A duration slider in `step_ms` steps with its value beside it.

    `committed(ms)` fires when the user lets go of the handle or uses the keyboard, not while
    dragging, so the settings file is not rewritten on every pixel. Values above the slider's
    range (possible in a hand-edited file) are shown as they are and left alone until moved.
    `zero_key` is the message shown for 0.
    """

    committed = Signal(int)

    def __init__(self, maximum_ms: int, step_ms: int, zero_key: str) -> None:
        super().__init__()
        self._step = step_ms
        self._zero = zero_key
        self._value = 0
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, maximum_ms // step_ms)
        self.slider.setPageStep(max(1, 500 // step_ms))
        self.slider.setTracking(False)
        self.slider.valueChanged.connect(self._on_committed)
        self.slider.sliderMoved.connect(lambda steps: self._show(steps * self._step))
        self.value_label = QLabel()
        self.value_label.setMinimumWidth(56)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.value_label)
        on_language_changed(self, self.retranslate)

    def retranslate(self) -> None:
        self._show(self._value)

    @property
    def value_ms(self) -> int:
        return self._value

    def set_value_ms(self, milliseconds: int) -> None:
        """Show `milliseconds` without emitting `committed`."""
        self._value = milliseconds
        self.slider.blockSignals(True)
        self.slider.setValue(round(milliseconds / self._step))
        self.slider.blockSignals(False)
        self._show(milliseconds)

    def _show(self, milliseconds: int) -> None:
        self.value_label.setText(format_ms(milliseconds, tr(self._zero)))

    def _on_committed(self, steps: int) -> None:
        self._value = steps * self._step
        self._show(self._value)
        self.committed.emit(self._value)


DIMMED_OPACITY = 0.4


class VolumeSlider(QWidget):
    """The `sound_volume` slider (percent) with its value beside it.

    Like `MsSlider`, `committed(volume)` fires on release or keyboard, not while dragging;
    `pressed` fires when the handle is grabbed. While sound is off the slider is dimmed but
    stays usable (§8): moving it turns sound back on.
    """

    committed = Signal(int)
    pressed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._value = MAX_SOUND_VOLUME
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, MAX_SOUND_VOLUME)
        self.slider.setSingleStep(5)
        self.slider.setPageStep(10)
        self.slider.setTracking(False)
        self.slider.valueChanged.connect(self._on_committed)
        self.slider.sliderMoved.connect(self._show)
        self.slider.sliderPressed.connect(self.pressed)
        self.value_label = QLabel()
        self.value_label.setMinimumWidth(56)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._opacity = QGraphicsOpacityEffect(self)
        self._opacity.setOpacity(1.0)
        self.setGraphicsEffect(self._opacity)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.value_label)
        on_language_changed(self, self.retranslate)

    def retranslate(self) -> None:
        self._show(self._value)

    @property
    def value(self) -> int:
        return self._value

    @property
    def dimmed(self) -> bool:
        return self._opacity.opacity() < 1.0

    def set_value(self, volume: int) -> None:
        """Show `volume` without emitting `committed`."""
        self._value = volume
        self.slider.blockSignals(True)
        self.slider.setValue(volume)
        self.slider.blockSignals(False)
        self._show(volume)

    def set_dimmed(self, dimmed: bool) -> None:
        """Look disabled (sound is off) without blocking input."""
        self._opacity.setOpacity(DIMMED_OPACITY if dimmed else 1.0)

    def _show(self, volume: int) -> None:
        self.value_label.setText(tr("settings.percent", value=volume))

    def _on_committed(self, volume: int) -> None:
        self._value = volume
        self._show(volume)
        self.committed.emit(volume)


class Swatch(QToolButton):
    """A checkable two-by-two board-colour sample; the checked one has an accent ring."""

    SIDE = 36

    def __init__(self, preset: BoardPreset) -> None:
        super().__init__()
        self.preset = preset
        self.setObjectName("swatch")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.SIDE + 6, self.SIDE + 6)
        self.retranslate()
        on_language_changed(self, self.retranslate)

    def retranslate(self) -> None:
        name = self.preset.name
        self.setToolTip(name)
        self.setAccessibleName(tr("settings.preset_board", preset=name))

    def sizeHint(self) -> QSize:
        return QSize(self.SIDE + 6, self.SIDE + 6)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        if self.isChecked() or self.underMouse():
            colour = (
                self.palette().highlight().color()
                if self.isChecked()
                else self.palette().mid().color()
            )
            painter.setPen(colour)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            pen = painter.pen()
            pen.setWidthF(2.5)
            painter.setPen(pen)
            painter.drawRoundedRect(outer, 7, 7)
        inner = outer.adjusted(3, 3, -3, -3)
        clip = QPainterPath()
        clip.addRoundedRect(inner, 4, 4)
        painter.setClipPath(clip)
        half_w, half_h = inner.width() / 2, inner.height() / 2
        colours = self.preset.colours
        for column in range(2):
            for row in range(2):
                light = (column + row) % 2 == 0
                cell = QRectF(inner.x() + column * half_w, inner.y() + row * half_h, half_w, half_h)
                painter.fillRect(cell, QColor(colours.light if light else colours.dark))
        painter.end()


class CustomSwatch(Swatch):
    """The custom-colours option: the custom pair split diagonally, with an eyedropper."""

    def __init__(self) -> None:
        super().__init__(BOARD_PRESETS[0])
        self._colours = BoardColours()

    def retranslate(self) -> None:
        self.setToolTip(tr("settings.custom_colours"))
        self.setAccessibleName(tr("settings.custom_colours"))

    @property
    def colours(self) -> BoardColours:
        return self._colours

    def set_colours(self, colours: BoardColours) -> None:
        self._colours = colours
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        if self.isChecked() or self.underMouse():
            pen = painter.pen()
            palette = self.palette()
            pen.setColor(palette.highlight().color() if self.isChecked() else palette.mid().color())
            pen.setWidthF(2.5)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(outer, 7, 7)
        inner = outer.adjusted(3, 3, -3, -3)
        clip = QPainterPath()
        clip.addRoundedRect(inner, 4, 4)
        painter.setClipPath(clip)
        painter.fillRect(inner, QColor(self._colours.dark))
        light = QPolygonF([inner.topLeft(), inner.topRight(), inner.bottomLeft()])
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._colours.light))
        painter.drawPolygon(light)
        icon = inner.width() * 0.62
        centre = inner.center()
        draw_eyedropper(
            painter, QRectF(centre - QPointF(icon / 2, icon / 2), QSize(int(icon), int(icon)))
        )
        painter.end()


class ColourButton(QPushButton):
    """A button showing a square colour; clicking it asks for a new one."""

    def __init__(self) -> None:
        super().__init__()
        self._colour = "#000000"
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    @property
    def colour(self) -> str:
        return self._colour

    def set_colour(self, colour: str) -> None:
        self._colour = colour
        self.setToolTip(colour)
        self.update()

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(hint.width() + 22, hint.height())

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = 14.0
        chip = QRectF(10, (self.height() - side) / 2, side, side)
        painter.setPen(self.palette().mid().color())
        painter.setBrush(QColor(self._colour))
        painter.drawRoundedRect(chip, 3, 3)
        painter.end()


class ColourSlot(Enum):
    """One of the custom colours; the value is its `BoardColours` field."""

    LIGHT = "light"
    DARK = "dark"
    ACCENT = "accent"


_COLOUR_TITLES = {
    ColourSlot.LIGHT: tr_key("settings.light_colour_title"),
    ColourSlot.DARK: tr_key("settings.dark_colour_title"),
    ColourSlot.ACCENT: tr_key("settings.accent_colour_title"),
}


class CloseChoice(Enum):
    """The answer to "Closing will discard your changes"."""

    APPLY = "apply"
    DISCARD = "discard"
    CANCEL = "cancel"


def qt_ask_close(parent: QWidget) -> Callable[[], CloseChoice]:
    def ask() -> CloseChoice:
        box = QMessageBox(
            QMessageBox.Icon.Warning,
            tr("settings.discard_title"),
            tr("settings.discard_text"),
            parent=parent,
        )
        apply = box.addButton(tr("settings.apply"), QMessageBox.ButtonRole.AcceptRole)
        discard = box.addButton(tr("settings.discard"), QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(tr("common.cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is apply:
            return CloseChoice.APPLY
        if clicked is discard:
            return CloseChoice.DISCARD
        return CloseChoice.CANCEL

    return ask


class SettingsDialog(QDialog):
    """Every user-facing setting of §9.1 except the active set and the day rollover."""

    def __init__(
        self,
        settings: SettingsStore,
        piece_sets: Callable[[], PieceSetScan],
        *,
        pieces_dir: Path | None = None,
        choose_colour: ColourChooser | None = None,
        open_folder: Callable[[Path], object] = open_in_file_manager,
        erase_data: Callable[[], object] | None = None,
        confirm: Confirm | None = None,
        ask_close: Callable[[], CloseChoice] | None = None,
        players: PlayerRegistry | None = None,
        validate_player: Validator | None = None,
        delete_player_data: Callable[[Account], object] | None = None,
        ask_remove_player: AskRemove | None = None,
        choose_engine: EngineChooser | None = None,
        preview_sound: Callable[[int], object] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """`piece_sets` rescans the installed piece sets; `pieces_dir` is the user folder;
        `erase_data` deletes the training history (no Erase button without it). `players`
        and `validate_player` enable the player list; `delete_player_data` removes a
        player's cached games and reports when the user asks for it. `preview_sound` plays
        a sound at the volume (percent) the slider was set to."""
        super().__init__(parent)
        self._texts = Texts()
        self._texts.bind(self.setWindowTitle, "common.settings")
        self.setModal(False)
        self._settings = settings
        self._draft = SettingsDraft(settings.current)
        self._rescan_piece_sets = piece_sets
        self._scan = piece_sets()
        self._pieces_dir = pieces_dir
        self._choose_colour = choose_colour or qt_colour_chooser(self)
        self._open_folder = open_folder
        self._erase_data = erase_data
        self._confirm = confirm or QtDialogs(self).confirm
        self._ask_close = ask_close or qt_ask_close(self)
        self._players = players
        self._validate_player = validate_player
        self._delete_player_data = delete_player_data
        self._ask_remove_player = ask_remove_player
        self._choose_engine = choose_engine or qt_engine_chooser(self)
        self._preview_sound = preview_sound
        self._syncing = False

        self.preview = ChessBoardWidget(board_theme(settings.current, self._scan))
        self.preview.setFixedSize(PREVIEW_SIZE, PREVIEW_SIZE)
        self.preview.set_interactive(False)
        self.preview.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._preview_position()

        general = QVBoxLayout()
        general.addLayout(self._build_appearance())
        general.addWidget(self._rule())
        general.addLayout(self._build_sound())
        general.addWidget(self._rule())
        general.addLayout(self._build_user_agent())
        danger_rule = self._rule()
        general.addWidget(danger_rule)
        general.addLayout(self._build_danger_zone())
        danger_rule.setVisible(self._erase_data is not None)

        preview_column = QVBoxLayout()
        preview_column.addWidget(self.preview)
        preview_label = _muted()
        self._texts.bind(preview_label.setText, "settings.preview")
        preview_column.addWidget(preview_label, 0, Qt.AlignmentFlag.AlignHCenter)
        preview_column.addStretch(1)
        board = QHBoxLayout()
        board.setSpacing(24)
        board.addLayout(preview_column)
        board.addLayout(self._build_board(), 1)

        self.tabs = QTabWidget()
        for tab, content in (
            (SettingsTab.GENERAL, general),
            (SettingsTab.BOARD, board),
            (SettingsTab.MOVES, self._build_moves()),
            (SettingsTab.EVALUATION, self._build_player_eval()),
        ):
            self.tabs.addTab(self._page(content), "")
            self._texts.bind(partial(self.tabs.setTabText, tab.value), TAB_KEYS[tab])

        self.reset_button = QPushButton()
        self._texts.bind(self.reset_button.setText, "settings.reset")
        self._texts.bind(self.reset_button.setToolTip, "settings.reset_tip")
        self.reset_button.clicked.connect(self.reset)
        self.apply_button = QPushButton()
        self._texts.bind(self.apply_button.setText, "settings.apply")
        self.apply_button.setObjectName("primaryButton")
        self.apply_button.setDefault(True)
        self.apply_button.clicked.connect(self.apply)
        self.close_button = QPushButton()
        self._texts.bind(self.close_button.setText, "common.close")
        self.close_button.setAutoDefault(False)
        self.close_button.clicked.connect(self.close)
        footer = QHBoxLayout()
        footer.addWidget(self.reset_button)
        footer.addStretch(1)
        footer.addWidget(self.apply_button)
        footer.addWidget(self.close_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 16)
        layout.setSpacing(16)
        layout.addWidget(self.tabs, 1)
        layout.addLayout(footer)
        self.setStyleSheet(_STYLE)
        self.resize(780, 620)

        self._rescan = QTimer(self)
        self._rescan.setSingleShot(True)
        self._rescan.setInterval(RESCAN_DELAY_MS)
        self._rescan.timeout.connect(self.reload_piece_sets)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(lambda _path: self._rescan.start())

        self._fill_piece_sets()
        self._show_draft()
        unsubscribe = settings.subscribe(self._on_saved)
        self.destroyed.connect(lambda: unsubscribe())
        on_language_changed(self, self.retranslate)

    # -- sections ---------------------------------------------------------------------------

    @staticmethod
    def _page(content: QBoxLayout) -> QScrollArea:
        """A tab: `content` at the top, scrolling down (never sideways) when it is too tall."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addLayout(content)
        layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        scrollbar = scroll.verticalScrollBar().sizeHint().width()
        scroll.setMinimumWidth(page.minimumSizeHint().width() + scrollbar)
        return scroll

    @staticmethod
    def _rule() -> QFrame:
        rule = QFrame()
        rule.setFrameShape(QFrame.Shape.HLine)
        rule.setFrameShadow(QFrame.Shadow.Plain)
        rule.setStyleSheet("color: palette(mid);")
        return rule

    def _row(self, form: QFormLayout, key: str, field: QWidget | QHBoxLayout | QVBoxLayout) -> None:
        """Add `field` to `form` under the label message `key` (empty: no label)."""
        label = QLabel()
        if key:
            self._texts.bind(label.setText, key)
        form.addRow(label, field)

    @staticmethod
    def _form() -> QFormLayout:
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        return form

    def _build_appearance(self) -> QVBoxLayout:
        self.theme_group = QButtonGroup(self)
        self.theme_group.setExclusive(True)
        self.theme_buttons: dict[AppTheme, QPushButton] = {}
        segments = QHBoxLayout()
        segments.setSpacing(0)
        themes = list(AppTheme)
        for index, theme in enumerate(themes):
            button = QPushButton()
            self._texts.bind(button.setText, THEME_KEYS[theme])
            button.setObjectName("segment")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if index == 0:
                button.setProperty("position", "first")
            elif index == len(themes) - 1:
                button.setProperty("position", "last")
            self.theme_group.addButton(button)
            self.theme_buttons[theme] = button
            segments.addWidget(button)
            button.clicked.connect(lambda _checked, t=theme: self._edit(app_theme=t))
        segments.addStretch(1)
        self.language_combo = ComboBox()
        self.language_combo.setMinimumContentsLength(14)
        self.language_combo.activated.connect(self._on_language_chosen)
        language_row = QHBoxLayout()
        language_row.addWidget(self.language_combo)
        language_row.addStretch(1)
        self.streamer_box = Toggle()
        self._texts.bind(self.streamer_box.setText, "player_eval.settings.streamer_hide")
        self._texts.bind(self.streamer_box.setToolTip, "player_eval.settings.streamer_tip")
        self.streamer_box.toggled.connect(lambda on: self._edit(streamer_mode=on))
        form = self._form()
        self._row(form, tr_key("settings.theme"), segments)
        self._row(form, tr_key("settings.language"), language_row)
        self._row(form, tr_key("player_eval.settings.streamer"), self.streamer_box)
        column = QVBoxLayout()
        column.addWidget(_section(self._texts, tr_key("settings.appearance")))
        column.addLayout(form)
        return column

    def _build_board(self) -> QVBoxLayout:
        self.swatches = [Swatch(preset) for preset in BOARD_PRESETS]
        swatch_row = QHBoxLayout()
        swatch_row.setSpacing(2)
        for swatch in self.swatches:
            swatch.clicked.connect(lambda _checked, s=swatch: self._choose_preset(s.preset))
            swatch_row.addWidget(swatch)
        self.custom_swatch = CustomSwatch()
        self.custom_swatch.clicked.connect(self._choose_custom)
        swatch_row.addWidget(self.custom_swatch)
        swatch_row.addStretch(1)
        self.preset_label = _muted()

        self.light_button = ColourButton()
        self._texts.bind(self.light_button.setText, "settings.light_squares")
        self.dark_button = ColourButton()
        self._texts.bind(self.dark_button.setText, "settings.dark_squares")
        self.accent_button = ColourButton()
        self._texts.bind(self.accent_button.setText, "settings.accent_colour")
        self.light_button.clicked.connect(lambda: self._pick_colour(ColourSlot.LIGHT))
        self.dark_button.clicked.connect(lambda: self._pick_colour(ColourSlot.DARK))
        self.accent_button.clicked.connect(lambda: self._pick_colour(ColourSlot.ACCENT))
        self.custom_row = QWidget()
        custom_row = QHBoxLayout(self.custom_row)
        custom_row.setContentsMargins(0, 0, 0, 0)
        custom_row.addWidget(self.light_button)
        custom_row.addWidget(self.dark_button)
        custom_row.addWidget(self.accent_button)
        custom_row.addStretch(1)

        self.piece_combo = ComboBox()
        self.piece_combo.setMinimumContentsLength(14)
        self.piece_combo.activated.connect(self._on_piece_set_chosen)
        self.open_pieces_button = QPushButton()
        self._texts.bind(self.open_pieces_button.setText, "settings.open_folder")
        self._texts.bind(self.open_pieces_button.setToolTip, "settings.open_folder_tip")
        self.open_pieces_button.setEnabled(self._pieces_dir is not None)
        self.open_pieces_button.clicked.connect(self._open_pieces_folder)
        piece_row = QHBoxLayout()
        piece_row.addWidget(self.piece_combo, 1)
        piece_row.addWidget(self.open_pieces_button)
        self.piece_info = _muted()
        self.piece_problems = QLabel()
        self.piece_problems.setObjectName("problems")
        self.piece_problems.setWordWrap(True)

        self.coordinates_box = Toggle()
        self._texts.bind(self.coordinates_box.setText, "settings.show_coordinates")
        self.last_move_box = Toggle()
        self._texts.bind(self.last_move_box.setText, "settings.highlight_last_move")
        self.legal_moves_box = Toggle()
        self._texts.bind(self.legal_moves_box.setText, "settings.show_legal_moves")
        for box, name in (
            (self.coordinates_box, "show_coordinates"),
            (self.last_move_box, "highlight_last_move"),
            (self.legal_moves_box, "show_legal_moves"),
        ):
            box.toggled.connect(lambda on, n=name: self._edit(**{n: on}))

        form = self._form()
        colours = QVBoxLayout()
        colours.setSpacing(6)
        colours.addLayout(swatch_row)
        colours.addWidget(self.preset_label)
        colours.addWidget(self.custom_row)
        self._row(form, tr_key("settings.colours"), colours)
        pieces = QVBoxLayout()
        pieces.setSpacing(4)
        pieces.addLayout(piece_row)
        pieces.addWidget(self.piece_info)
        pieces.addWidget(self.piece_problems)
        self._row(form, tr_key("settings.pieces"), pieces)
        toggles = QVBoxLayout()
        toggles.setSpacing(6)
        toggles.addWidget(self.coordinates_box)
        toggles.addWidget(self.last_move_box)
        toggles.addWidget(self.legal_moves_box)
        self._row(form, tr_key("settings.show"), toggles)
        column = QVBoxLayout()
        column.addLayout(form)
        return column

    def _build_moves(self) -> QVBoxLayout:
        off, instant = tr_key("settings.off"), tr_key("settings.instant")
        self.animation_slider = MsSlider(1000, 25, off)
        self.animation_slider.committed.connect(self._on_animation_committed)
        self.setup_slider = MsSlider(3000, 100, instant)
        self.setup_slider.committed.connect(lambda ms: self._edit(setup_move_delay_ms=ms))
        self.reply_slider = MsSlider(3000, 100, instant)
        self.reply_slider.committed.connect(lambda ms: self._edit(opponent_reply_delay_ms=ms))
        self.premoves_box = Toggle()
        self._texts.bind(self.premoves_box.setText, "settings.allow_premoves")
        self._texts.bind(self.premoves_box.setToolTip, "settings.allow_premoves_tip")
        self.premoves_box.toggled.connect(lambda on: self._edit(premoves=on))
        self.auto_advance_box = Toggle()
        self._texts.bind(self.auto_advance_box.setText, "settings.auto_advance")
        self.auto_advance_box.toggled.connect(lambda on: self._edit(auto_advance=on))
        self.advance_slider = MsSlider(5000, 100, instant)
        self.advance_slider.committed.connect(lambda ms: self._edit(auto_advance_delay_ms=ms))

        form = self._form()
        self._row(form, tr_key("settings.animation"), self.animation_slider)
        self._row(form, tr_key("settings.setup_delay"), self.setup_slider)
        self._row(form, tr_key("settings.reply_delay"), self.reply_slider)
        self._row(form, tr_key("settings.premoves"), self.premoves_box)
        self._row(form, tr_key("settings.after_solving"), self.auto_advance_box)
        self._row(form, "", self.advance_slider)
        note = _muted()
        self._texts.bind(note.setText, "settings.moves_note")
        column = QVBoxLayout()
        column.addWidget(note)
        column.addLayout(form)
        return column

    def _build_sound(self) -> QVBoxLayout:
        self.sound_box = Toggle()
        self._texts.bind(self.sound_box.setText, "settings.play_sounds")
        self.sound_box.toggled.connect(lambda on: self._edit(sound_enabled=on))
        self.volume_slider = VolumeSlider()
        self.volume_slider.pressed.connect(lambda: self._edit(sound_enabled=True))
        self.volume_slider.committed.connect(self._on_volume_committed)
        form = self._form()
        self._row(form, tr_key("settings.sound"), self.sound_box)
        self._row(form, tr_key("settings.volume"), self.volume_slider)
        column = QVBoxLayout()
        column.addWidget(_section(self._texts, tr_key("settings.sound")))
        column.addLayout(form)
        return column

    def _build_user_agent(self) -> QVBoxLayout:
        self.ua_username_edit = self._user_agent_edit(
            tr_key("settings.ua_username"),
            tr_key("settings.ua_username_hint"),
            lambda text: self._edit(user_agent_username=text),
        )
        self.ua_email_edit = self._user_agent_edit(
            tr_key("settings.ua_email"),
            tr_key("settings.ua_email_hint"),
            lambda text: self._edit(user_agent_email=text),
        )
        before, between, after = user_agent_pieces()
        line = QHBoxLayout()
        line.setSpacing(4)
        for piece in (before, self.ua_username_edit, between, self.ua_email_edit, after):
            line.addWidget(QLabel(piece) if isinstance(piece, str) else piece)
        note = _muted()
        self._texts.bind(note.setText, "settings.ua_note")
        self.ua_problem = QLabel()
        self.ua_problem.setObjectName("problems")
        self.ua_problem.setWordWrap(True)
        field = QVBoxLayout()
        field.setSpacing(4)
        field.addLayout(line)
        field.addWidget(self.ua_problem)
        field.addWidget(note)
        form = self._form()
        self._row(form, "", field)
        column = QVBoxLayout()
        column.addWidget(_section(self._texts, tr_key("settings.user_agent")))
        column.addLayout(form)
        return column

    def _user_agent_edit(self, name: str, hint: str, edit: Callable[[str], None]) -> QLineEdit:
        """A User-Agent field (accessible name and hint text are message keys); it edits the
        draft as the user types."""
        line_edit = QLineEdit()
        line_edit.setMaxLength(MAX_USER_AGENT_FIELD_CHARS)
        line_edit.setMinimumWidth(110)
        self._texts.bind(line_edit.setPlaceholderText, hint)
        self._texts.bind(line_edit.setAccessibleName, name)
        line_edit.textEdited.connect(edit)
        return line_edit

    def _show_user_agent(self, values: Settings) -> None:
        """The draft's username and email in their fields (unless typed as is) and, when one
        has characters the User-Agent cannot carry, the problem."""
        for line_edit, text in (
            (self.ua_username_edit, values.user_agent_username),
            (self.ua_email_edit, values.user_agent_email),
        ):
            if line_edit.text() != text:
                line_edit.setText(text)
        problem = None
        try:
            build_user_agent(values.user_agent_username, values.user_agent_email)
        except UserAgentError as exc:
            problem = exc.problem
        bad = problem in (UserAgentProblem.BAD_USERNAME, UserAgentProblem.BAD_EMAIL)
        self.ua_problem.setText(tr(USER_AGENT_PROBLEM_KEYS[problem]) if bad and problem else "")
        self.ua_problem.setVisible(bad)

    def _segments(
        self, choices: dict[Any, tuple[str, str]], edit: Callable[[Any], None]
    ) -> tuple[QButtonGroup, dict[Any, QPushButton], QHBoxLayout]:
        """A segmented control: one checkable button per choice (label key, tooltip key)."""
        group = QButtonGroup(self)
        group.setExclusive(True)
        buttons: dict[Any, QPushButton] = {}
        row = QHBoxLayout()
        row.setSpacing(0)
        for index, (choice, (label, tip)) in enumerate(choices.items()):
            button = QPushButton()
            self._texts.bind(button.setText, label)
            if tip:
                self._texts.bind(button.setToolTip, tip)
            button.setObjectName("segment")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if index == 0:
                button.setProperty("position", "first")
            elif index == len(choices) - 1:
                button.setProperty("position", "last")
            group.addButton(button)
            buttons[choice] = button
            row.addWidget(button)
            button.clicked.connect(lambda _checked, c=choice: edit(c))
        row.addStretch(1)
        return group, buttons, row

    def _build_player_eval(self) -> QVBoxLayout:
        form = self._form()
        self.player_list: PlayerListWidget | None = None
        if self._players is not None and self._validate_player is not None:
            self.player_list = PlayerListWidget(
                self._players,
                self._validate_player,
                ask_remove=self._ask_remove_player,
                delete_data=self._delete_player_data,
            )
            self._row(form, tr_key("player_eval.settings.players"), self.player_list)

        self.download_group, self.download_buttons, download_row = self._segments(
            DOWNLOAD_KEYS, lambda policy: self._edit(player_eval_download=policy)
        )
        self._row(form, tr_key("player_eval.settings.downloads"), download_row)

        self.engine_path_edit = QLineEdit()
        self._texts.bind(
            self.engine_path_edit.setPlaceholderText, "player_eval.settings.engine_auto"
        )
        self._texts.bind(self.engine_path_edit.setAccessibleName, "player_eval.settings.engine")
        self.engine_path_edit.setClearButtonEnabled(True)
        self.engine_path_edit.editingFinished.connect(self._on_engine_path_edited)
        self.engine_browse_button = QPushButton()
        self._texts.bind(self.engine_browse_button.setText, "player_eval.settings.engine_browse")
        self.engine_browse_button.setAutoDefault(False)
        self.engine_browse_button.clicked.connect(self._browse_engine)
        path_row = QHBoxLayout()
        path_row.addWidget(self.engine_path_edit, 1)
        path_row.addWidget(self.engine_browse_button)
        self.engine_status = _muted()
        engine = QVBoxLayout()
        engine.setSpacing(4)
        engine.addLayout(path_row)
        engine.addWidget(self.engine_status)
        self._row(form, tr_key("player_eval.settings.engine"), engine)

        self.engine_count_spin = QSpinBox()
        self.engine_count_spin.setRange(0, MAX_ENGINE_COUNT)
        self._texts.bind(self.engine_count_spin.setSpecialValueText, "player_eval.settings.auto")
        self._texts.bind(self.engine_count_spin.setToolTip, "player_eval.settings.engines_tip")
        self.engine_count_spin.valueChanged.connect(lambda n: self._edit(engine_count=n))
        self.engine_threads_spin = QSpinBox()
        self.engine_threads_spin.setRange(0, MAX_ENGINE_THREADS)
        self._texts.bind(self.engine_threads_spin.setSpecialValueText, "player_eval.settings.auto")
        self._texts.bind(self.engine_threads_spin.setToolTip, "player_eval.settings.threads_tip")
        self.engine_threads_spin.valueChanged.connect(lambda n: self._edit(engine_threads=n))
        self.engine_depth_spin = QSpinBox()
        self.engine_depth_spin.setRange(1, MAX_ENGINE_DEPTH)
        self._texts.bind(self.engine_depth_spin.setToolTip, "player_eval.settings.depth_tip")
        self.engine_depth_spin.valueChanged.connect(lambda n: self._edit(engine_depth=n))
        for key, spin in (
            (tr_key("player_eval.settings.engines"), self.engine_count_spin),
            (tr_key("player_eval.settings.threads"), self.engine_threads_spin),
            (tr_key("player_eval.settings.depth"), self.engine_depth_spin),
        ):
            row = QHBoxLayout()
            row.addWidget(spin)
            row.addStretch(1)
            self._row(form, key, row)

        note = _muted()
        self._texts.bind(note.setText, "player_eval.settings.note")
        column = QVBoxLayout()
        column.addWidget(note)
        column.addLayout(form)
        return column

    def current_tab(self) -> SettingsTab:
        return SettingsTab(self.tabs.currentIndex())

    def show_tab(self, tab: SettingsTab) -> None:
        self.tabs.setCurrentIndex(tab.value)

    def show_players(self) -> None:
        """Show the Evaluation tab and focus the player list (or, without players, the
        username field)."""
        self.show_tab(SettingsTab.EVALUATION)
        page = self.tabs.currentWidget()
        assert isinstance(page, QScrollArea)
        page.verticalScrollBar().setValue(0)  # the player list is at the top
        players = self.player_list
        if players is not None:
            target = players.list if players.players else players.add_widget.username
            target.setFocus(Qt.FocusReason.OtherFocusReason)

    def show_user_agent(self) -> None:
        """Show the General tab's User Agent section and focus its first empty field (the
        username when both are filled in)."""
        self.show_tab(SettingsTab.GENERAL)
        page = self.tabs.currentWidget()
        assert isinstance(page, QScrollArea)
        page.ensureWidgetVisible(self.ua_email_edit)
        username, email = self.ua_username_edit, self.ua_email_edit
        target = email if username.text().strip() and not email.text().strip() else username
        target.setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_engine_path_edited(self) -> None:
        self.engine_path_edit.setModified(False)
        text = self.engine_path_edit.text().strip()
        self._edit(engine_path=text or None)

    def _browse_engine(self) -> None:
        chosen = self._choose_engine(tr("player_eval.settings.engine_choose_title"))
        if chosen:
            self.engine_path_edit.setModified(False)
            self._edit(engine_path=chosen)

    def _show_engine_status(self, values: Settings) -> None:
        config = EngineConfig(path=values.engine_path)
        found = config.engine_path()
        if found is not None:
            self.engine_status.setText(tr("player_eval.settings.engine_found", path=found))
        elif values.engine_path:
            self.engine_status.setText(tr("player_eval.settings.engine_missing_file"))
        else:
            self.engine_status.setText(tr("player_eval.settings.engine_missing"))

    def _build_danger_zone(self) -> QVBoxLayout:
        title = QLabel()
        title.setObjectName("dangerTitle")
        self._texts.bind(title.setText, "settings.danger_zone")
        note = _muted()
        self._texts.bind(note.setText, "settings.erase_note")
        self.erase_button = QPushButton()
        self.erase_button.setObjectName("dangerButton")
        self.erase_button.setAutoDefault(False)
        self._texts.bind(self.erase_button.setText, "settings.erase")
        self.erase_button.clicked.connect(self.erase_data)
        row = QHBoxLayout()
        row.addWidget(note, 1)
        row.addWidget(self.erase_button, 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.addWidget(title)
        column.addLayout(row)
        visible = self._erase_data is not None
        for widget in (title, note, self.erase_button):
            widget.setVisible(visible)
        return column

    # -- pending changes --------------------------------------------------------------------

    @property
    def draft(self) -> SettingsDraft:
        return self._draft

    @property
    def pending(self) -> bool:
        """Whether there are edits that Apply would save."""
        return self._draft.pending

    def apply(self) -> None:
        """Save and apply the pending edits."""
        self._draft.apply(self._settings)
        self._show_draft()

    def reset(self) -> None:
        """Load the default values into the form as pending edits (saved only by Apply)."""
        self._draft.reset()
        self._show_draft()

    def discard(self) -> None:
        """Drop the pending edits; the form shows the saved settings again."""
        self._draft.discard()
        self._show_draft()

    def confirm_close(self) -> bool:
        """Whether the dialog may close: with pending edits, ask to apply or discard them."""
        if not self._draft.pending:
            return True
        choice = self._ask_close()
        if choice is CloseChoice.APPLY:
            self.apply()
        elif choice is CloseChoice.DISCARD:
            self.discard()
        return choice is not CloseChoice.CANCEL

    def reject(self) -> None:
        """Close button, window close and Escape all end here; pending edits are asked about."""
        if self.confirm_close():
            super().reject()

    def erase_data(self) -> None:
        """Ask "Are you sure?" (Cancel by default), then erase the training history."""
        if self._erase_data is None:
            return
        if self._confirm(tr("settings.erase"), tr("settings.erase_text"), tr("settings.erase")):
            self._erase_data()

    # -- state ------------------------------------------------------------------------------

    def _show_draft(self) -> None:
        """Show the draft in every control without editing it."""
        values = self._draft.values
        custom = self._draft.custom_selected
        self._syncing = True
        try:
            self.theme_buttons[values.app_theme].setChecked(True)
            self._select_language(values.language)
            preset = None if custom else preset_for(values.board_theme)
            for swatch in self.swatches:
                swatch.setChecked(swatch.preset == preset)
            self.custom_swatch.setChecked(custom)
            self.custom_swatch.set_colours(self._draft.custom_colours)
            self.preset_label.setText(
                tr("settings.custom_colours") if preset is None else preset.name
            )
            self.custom_row.setVisible(custom)
            self.light_button.set_colour(values.board_theme.light)
            self.dark_button.set_colour(values.board_theme.dark)
            self.accent_button.set_colour(values.board_theme.accent)
            self._select_piece_set(values.piece_set)
            self.coordinates_box.setChecked(values.show_coordinates)
            self.last_move_box.setChecked(values.highlight_last_move)
            self.legal_moves_box.setChecked(values.show_legal_moves)
            self.animation_slider.set_value_ms(values.animation_ms)
            self.setup_slider.set_value_ms(values.setup_move_delay_ms)
            self.reply_slider.set_value_ms(values.opponent_reply_delay_ms)
            self.premoves_box.setChecked(values.premoves)
            self.auto_advance_box.setChecked(values.auto_advance)
            self.advance_slider.set_value_ms(values.auto_advance_delay_ms)
            self.advance_slider.setEnabled(values.auto_advance)
            self.sound_box.setChecked(values.sound_enabled)
            self.volume_slider.set_value(values.sound_volume)
            self.volume_slider.set_dimmed(not values.sound_enabled)
            self.streamer_box.setChecked(values.streamer_mode)
            self._show_user_agent(values)
            self.download_buttons[values.player_eval_download].setChecked(True)
            # a path being typed is kept until editing finishes
            typing = self.engine_path_edit.isModified()
            if not typing and self.engine_path_edit.text() != (values.engine_path or ""):
                self.engine_path_edit.setText(values.engine_path or "")
            self.engine_count_spin.setValue(values.engine_count)
            self.engine_threads_spin.setValue(values.engine_threads)
            self.engine_depth_spin.setValue(values.engine_depth)
            self._show_engine_status(values)
        finally:
            self._syncing = False
        self.apply_button.setEnabled(self._draft.pending)
        self.preview.set_theme(board_theme(values, self._scan))
        self.preview.set_show_coordinates(values.show_coordinates)
        self.preview.set_highlight_last_move(values.highlight_last_move)
        self.preview.set_animation_ms(values.animation_ms)

    def _on_saved(self, saved: Settings) -> None:
        """Settings were saved (here or elsewhere): unedited controls follow them."""
        self._draft.rebase(saved)
        self._show_draft()

    def retranslate(self) -> None:
        """Show every text in the current language (§8.1)."""
        self._texts.apply()
        self.reload_piece_sets()

    def reload_piece_sets(self) -> PieceSetScan:
        """Rescan the installed piece sets and list them."""
        self._rescan.stop()
        self._scan = self._rescan_piece_sets()
        self._fill_piece_sets()
        self._show_draft()
        return self._scan

    def piece_set_ids(self) -> list[str]:
        return [self.piece_combo.itemData(i) for i in range(self.piece_combo.count())]

    def language_codes(self) -> list[str]:
        return [self.language_combo.itemData(i) for i in range(self.language_combo.count())]

    def _edit(self, **changes: object) -> None:
        if not self._syncing:
            self._draft.set(**changes)
            self._show_draft()

    def _on_volume_committed(self, volume: int) -> None:
        """A new volume turns sound back on (§8) and plays a sample at it."""
        self._edit(sound_volume=volume, sound_enabled=True)
        if self._preview_sound is not None:
            self._preview_sound(volume)

    def _choose_preset(self, preset: BoardPreset) -> None:
        self._draft.select_preset(preset)
        self._show_draft()

    def _choose_custom(self) -> None:
        self._draft.select_custom()
        self._show_draft()

    def _fill_piece_sets(self) -> None:
        self.piece_combo.blockSignals(True)
        self.piece_combo.clear()
        for piece_set in self._scan.sets.values():
            label = (
                piece_set.name
                if piece_set.bundled
                else tr("settings.installed", name=piece_set.name)
            )
            self.piece_combo.addItem(label, piece_set.id)
        self.piece_combo.blockSignals(False)
        problems = [f"{p.name}: {p.message}" for p in self._scan.problems]
        self.piece_problems.setText(
            tr("settings.not_loaded", problems="\n".join(problems)) if problems else ""
        )
        self.piece_problems.setVisible(bool(problems))
        self._fill_languages()

    def _fill_languages(self) -> None:
        self.language_combo.blockSignals(True)
        self.language_combo.clear()
        for language in available_languages():
            self.language_combo.addItem(language.name, language.code)
        self.language_combo.blockSignals(False)

    def _select_language(self, code: str) -> None:
        """Select the configured language, or English if it is not available (not written)."""
        shown = code if translator().is_available(code) else DEFAULT_LANGUAGE
        self.language_combo.setCurrentIndex(self.language_combo.findData(shown))

    def _on_language_chosen(self, index: int) -> None:
        code = self.language_combo.itemData(index)
        if isinstance(code, str):
            self._edit(language=code)

    def _select_piece_set(self, piece_set_id: str) -> None:
        """Select the configured set, or the default it falls back to (not written back)."""
        shown = self._scan.resolve(piece_set_id)
        self.piece_combo.setCurrentIndex(self.piece_combo.findData(shown.id))
        credit = [tr("settings.by_author", author=shown.author)] if shown.author else []
        credit.append(shown.license)
        self.piece_info.setText(" · ".join(credit))

    def _on_piece_set_chosen(self, index: int) -> None:
        piece_set_id = self.piece_combo.itemData(index)
        if isinstance(piece_set_id, str):
            self._edit(piece_set=piece_set_id)

    def _pick_colour(self, slot: ColourSlot) -> None:
        initial = getattr(self._draft.custom_colours, slot.value)
        chosen = self._choose_colour(tr(_COLOUR_TITLES[slot]), initial)
        if chosen is None or chosen.lower() == initial.lower():
            return
        self._draft.set_custom_colour(**{slot.value: chosen.lower()})
        self._show_draft()

    def _open_pieces_folder(self) -> None:
        if self._pieces_dir is not None:
            self._open_folder(self._pieces_dir)

    def _on_animation_committed(self, milliseconds: int) -> None:
        self._edit(animation_ms=milliseconds)
        self._preview_position(replay=True)

    def _preview_position(self, *, replay: bool = False) -> None:
        """The preview position; with `replay`, its last move is animated again."""
        board = chess.Board()
        for uci in PREVIEW_MOVES[:-1]:
            board.push_uci(uci)
        last = chess.Move.from_uci(PREVIEW_MOVES[-1])
        if replay:
            self.preview.set_board(board, orientation=chess.WHITE)
            self.preview.play_move(last)
        else:
            board.push(last)
            self.preview.set_board(board, orientation=chess.WHITE)

    def showEvent(self, event: QShowEvent) -> None:
        folder = self._pieces_dir
        watched = self._watcher.directories()
        if folder is not None and folder.is_dir() and str(folder) not in watched:
            self._watcher.addPath(str(folder))
        self.reload_piece_sets()
        super().showEvent(event)

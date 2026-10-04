"""The application's light and dark looks. See SPEC.md §8 (appearance) and §9.1 (`app_theme`).

Every platform gets the same Fusion style with our own palette and a small application-wide
style sheet, so the app looks alike on macOS, Windows and Linux: neutral greys, cards on a
slightly darker window, one green accent. `Appearance` applies the configured theme and
follows the operating system's colour scheme while `app_theme` is `system`.

Views style their own object names with `palette(...)` references; changing the application
style sheet re-polishes every widget, so those references pick up the new palette too.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from chess_puzzle_trainer.settings import AppTheme, Settings, SettingsStore

ACCENT = "#629924"
"""The app's green: primary buttons, progress bars, chart marks."""
ACCENT_HOVER = "#6fab29"
ACCENT_PRESSED = "#568520"
ON_ACCENT = "#ffffff"
BAD = "#c33c3c"
"""Wrong-move red."""
STYLE_NAME = "Fusion"


@dataclass(frozen=True, slots=True)
class Scheme:
    """The neutral colours of one theme."""

    window: str
    """Window background, behind cards and the board."""
    card: str
    """Cards, the side panel, inputs."""
    card_alt: str
    """Alternating rows, the neutral status line."""
    text: str
    muted: str
    border: str
    button: str
    button_hover: str
    button_pressed: str
    track: str
    """Empty part of progress bars and sliders."""
    link: str


LIGHT = Scheme(
    window="#efeeec",
    card="#ffffff",
    card_alt="#f5f4f2",
    text="#262421",
    muted="#76726d",
    border="#d8d5d1",
    button="#ffffff",
    button_hover="#f1efec",
    button_pressed="#e4e1dd",
    track="#e5e3e0",
    link="#3f7d1d",
)
DARK = Scheme(
    window="#302e2b",
    card="#262421",
    card_alt="#3a3734",
    text="#ebe9e6",
    muted="#9d9994",
    border="#46433f",
    button="#3d3a36",
    button_hover="#48453f",
    button_pressed="#524e48",
    track="#45423e",
    link="#9cc766",
)


def is_dark(theme: AppTheme, system: Qt.ColorScheme) -> bool:
    """Whether `theme` means the dark look, given the system's colour scheme."""
    if theme is AppTheme.SYSTEM:
        return system == Qt.ColorScheme.Dark
    return theme is AppTheme.DARK


def scheme_for(dark: bool) -> Scheme:
    return DARK if dark else LIGHT


def make_palette(scheme: Scheme) -> QPalette:
    role, group = QPalette.ColorRole, QPalette.ColorGroup
    palette = QPalette()
    colours = {
        role.Window: scheme.window,
        role.WindowText: scheme.text,
        role.Base: scheme.card,
        role.AlternateBase: scheme.card_alt,
        role.Text: scheme.text,
        role.PlaceholderText: scheme.muted,
        role.Button: scheme.button,
        role.ButtonText: scheme.text,
        role.BrightText: ON_ACCENT,
        role.ToolTipBase: scheme.card,
        role.ToolTipText: scheme.text,
        role.Light: scheme.button_hover,
        role.Midlight: scheme.button_hover,
        role.Mid: scheme.border,
        role.Dark: scheme.button_pressed,
        role.Shadow: "#000000",
        role.Highlight: ACCENT,
        role.HighlightedText: ON_ACCENT,
        role.Link: scheme.link,
        role.LinkVisited: scheme.link,
        role.Accent: ACCENT,
    }
    for colour_role, colour in colours.items():
        palette.setColor(colour_role, QColor(colour))
    for colour_role in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(group.Disabled, colour_role, QColor(scheme.muted))
    return palette


def make_style_sheet(scheme: Scheme) -> str:
    """Application-wide rules: controls, and the object names shared by the views."""
    s = scheme
    return f"""
QToolTip {{ color: {s.text}; background: {s.card}; border: 1px solid {s.border};
           padding: 4px 6px; }}
QPushButton {{ padding: 6px 14px; border-radius: 6px; border: 1px solid {s.border};
              background: {s.button}; color: {s.text}; }}
QPushButton:hover {{ background: {s.button_hover}; }}
QPushButton:pressed, QPushButton:checked {{ background: {s.button_pressed}; }}
QPushButton:disabled {{ color: {s.muted}; background: {s.card_alt}; }}
QPushButton:focus {{ border-color: {ACCENT}; }}
QComboBox {{ padding: 5px 10px; border-radius: 6px; border: 1px solid {s.border};
            background: {s.button}; color: {s.text}; }}
QComboBox:hover {{ background: {s.button_hover}; }}
QComboBox:focus {{ border-color: {ACCENT}; }}
QComboBox[chevron="true"]::drop-down {{ border: none; width: 26px; }}
QComboBox[chevron="true"]::down-arrow {{ image: none; }}
QComboBox QAbstractItemView {{ color: {s.text}; background: {s.card};
                              border: 1px solid {s.border}; outline: none;
                              selection-color: {ON_ACCENT}; selection-background-color: {ACCENT}; }}
QSlider::groove:horizontal {{ height: 4px; border-radius: 2px; background: {s.track}; }}
QSlider::sub-page:horizontal {{ border-radius: 2px; background: {ACCENT}; }}
QSlider::handle:horizontal {{ width: 16px; margin: -6px 0; border-radius: 8px;
                             background: {ON_ACCENT}; border: 1px solid {s.border}; }}
QSlider::groove:horizontal:disabled, QSlider::sub-page:horizontal:disabled
    {{ background: {s.track}; }}
QProgressBar {{ border: none; border-radius: 3px; background: {s.track}; }}
QProgressBar::chunk {{ border-radius: 3px; background: {ACCENT}; }}
QScrollArea {{ background: transparent; }}
#primaryButton {{ font-size: 14px; font-weight: 600; padding: 9px 18px; border: none;
                 color: {ON_ACCENT}; background: {ACCENT}; }}
#primaryButton:hover {{ background: {ACCENT_HOVER}; }}
#primaryButton:pressed {{ background: {ACCENT_PRESSED}; }}
#primaryButton:disabled {{ color: {s.muted}; background: {s.card_alt}; }}
#primaryButton:focus {{ border: 2px solid {s.text}; }}
#backButton {{ text-align: left; padding: 4px 0; border: none; background: transparent;
              color: {s.link}; }}
#backButton:hover {{ text-decoration: underline; }}
#iconButton {{ padding: 4px; border: none; border-radius: 6px; background: transparent; }}
#iconButton:hover {{ background: {s.button_hover}; }}
#iconButton:pressed {{ background: {s.button_pressed}; }}
#caption {{ font-size: 11px; font-weight: 700; color: {s.muted}; }}
#muted {{ color: {s.muted}; }}
"""


class Appearance(QObject):
    """Keeps the application's look in line with `app_theme` and the system colour scheme."""

    def __init__(self, app: QApplication, settings: SettingsStore) -> None:
        super().__init__(app)
        self._app = app
        self._theme = settings.current.app_theme
        self._dark: bool | None = None
        app.setStyle(STYLE_NAME)
        self.apply()
        unsubscribe = settings.subscribe(self._on_settings)
        self.destroyed.connect(lambda: unsubscribe())
        app.styleHints().colorSchemeChanged.connect(self._on_color_scheme)

    @property
    def dark(self) -> bool:
        """Whether the dark look is showing."""
        return bool(self._dark)

    def apply(self) -> None:
        """Show the look for the current theme and system scheme (if it changed)."""
        dark = is_dark(self._theme, self._app.styleHints().colorScheme())
        if dark == self._dark:
            return
        self._dark = dark
        scheme = scheme_for(dark)
        self._app.setPalette(make_palette(scheme))
        self._app.setStyleSheet(make_style_sheet(scheme))

    def _on_color_scheme(self, _scheme: Qt.ColorScheme) -> None:
        self.apply()

    def _on_settings(self, settings: Settings) -> None:
        self._theme = settings.app_theme
        self.apply()

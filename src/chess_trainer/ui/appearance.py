"""The application's light and dark looks. See SPEC.md §8 (appearance) and §9.1 (`app_theme`).

Every platform gets the same Fusion style with our own palette and a small application-wide
style sheet, so the app looks alike on macOS, Windows and Linux: neutral greys, cards on a
slightly darker window, one accent. The accent is the board theme's accent colour (§9.1:
a preset's dark squares, or the custom accent): the sidebar's current tab, primary buttons,
selections, toggles, sliders and focus rings. Progress bars, charts and "correct" stay
`GREEN`. `Appearance` applies the configured theme and accent and follows the operating
system's colour scheme while `app_theme` is `system`.

The accent reaches widgets as the palette's `Highlight` / `Accent` (text on it:
`HighlightedText`); style sheets use `palette(highlight)`, painting code the palette role.

Views style their own object names with `palette(...)` references; changing the application
style sheet re-polishes every widget, so those references pick up the new palette too.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from chess_trainer.settings import AppTheme, BoardColours, Settings, SettingsStore

GREEN = "#629924"
"""Progress bars, chart marks and the "correct" status."""
DEFAULT_ACCENT = BoardColours().accent
ON_ACCENT = "#ffffff"
"""Text on a dark accent."""
ON_LIGHT_ACCENT = "#262421"
"""Text on a light accent."""
LIGHT_ACCENT_LUMINANCE = 0.6
"""Accents brighter than this (relative luminance, 0 to 1) get dark text."""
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


def on_accent(accent: str) -> str:
    """The text colour that reads on `accent`."""
    colour = QColor(accent)
    luminance = 0.2126 * colour.redF() + 0.7152 * colour.greenF() + 0.0722 * colour.blueF()
    return ON_LIGHT_ACCENT if luminance > LIGHT_ACCENT_LUMINANCE else ON_ACCENT


def make_palette(scheme: Scheme, accent: str = DEFAULT_ACCENT) -> QPalette:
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
        role.BrightText: "#ffffff",
        role.ToolTipBase: scheme.card,
        role.ToolTipText: scheme.text,
        role.Light: scheme.button_hover,
        role.Midlight: scheme.button_hover,
        role.Mid: scheme.border,
        role.Dark: scheme.button_pressed,
        role.Shadow: "#000000",
        role.Highlight: accent,
        role.HighlightedText: on_accent(accent),
        role.Link: scheme.link,
        role.LinkVisited: scheme.link,
        role.Accent: accent,
    }
    for colour_role, colour in colours.items():
        palette.setColor(colour_role, QColor(colour))
    for colour_role in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(group.Disabled, colour_role, QColor(scheme.muted))
    return palette


def make_style_sheet(scheme: Scheme, accent: str = DEFAULT_ACCENT) -> str:
    """Application-wide rules: controls, and the object names shared by the views."""
    s = scheme
    on = on_accent(accent)
    hover = QColor(accent).lighter(112).name()
    pressed = QColor(accent).darker(112).name()
    return f"""
QToolTip {{ color: {s.text}; background: {s.card}; border: 1px solid {s.border};
           padding: 4px 6px; }}
QPushButton {{ padding: 6px 14px; border-radius: 6px; border: 1px solid {s.border};
              background: {s.button}; color: {s.text}; }}
QPushButton:hover {{ background: {s.button_hover}; }}
QPushButton:pressed, QPushButton:checked {{ background: {s.button_pressed}; }}
QPushButton:disabled {{ color: {s.muted}; background: {s.card_alt}; }}
QPushButton:focus {{ border-color: {accent}; }}
QComboBox {{ padding: 5px 10px; border-radius: 6px; border: 1px solid {s.border};
            background: {s.button}; color: {s.text}; }}
QComboBox:hover {{ background: {s.button_hover}; }}
QComboBox:focus {{ border-color: {accent}; }}
QComboBox[chevron="true"]::drop-down {{ border: none; width: 26px; }}
QComboBox[chevron="true"]::down-arrow {{ image: none; }}
QComboBox QAbstractItemView {{ color: {s.text}; background: {s.card};
                              border: 1px solid {s.border}; outline: none;
                              selection-color: {on}; selection-background-color: {accent}; }}
QSlider::groove:horizontal {{ height: 4px; border-radius: 2px; background: {s.track}; }}
QSlider::sub-page:horizontal {{ border-radius: 2px; background: {accent}; }}
QSlider::handle:horizontal {{ width: 16px; margin: -6px 0; border-radius: 8px;
                             background: #ffffff; border: 1px solid {s.border}; }}
QSlider::groove:horizontal:disabled, QSlider::sub-page:horizontal:disabled
    {{ background: {s.track}; }}
QProgressBar {{ border: none; border-radius: 3px; background: {s.track}; }}
QProgressBar::chunk {{ border-radius: 3px; background: {GREEN}; }}
QScrollArea {{ background: transparent; }}
#primaryButton {{ font-size: 14px; font-weight: 600; padding: 9px 18px;
                 border: 2px solid transparent; color: {on}; background: {accent}; }}
#primaryButton:hover {{ background: {hover}; }}
#primaryButton:pressed {{ background: {pressed}; }}
#primaryButton:disabled {{ color: {s.muted}; background: {s.card_alt}; }}
#primaryButton:focus {{ border: 2px solid {s.text}; }}
#backButton {{ text-align: left; padding: 4px 0; border: none; background: transparent;
              color: {s.link}; }}
#backButton:hover {{ text-decoration: underline; }}
#dangerButton {{ color: {BAD}; border-color: {BAD}; }}
#dangerButton:hover {{ color: #ffffff; background: {BAD}; }}
#iconButton {{ padding: 4px; border: none; border-radius: 6px; background: transparent; }}
#iconButton:hover {{ background: {s.button_hover}; }}
#iconButton:pressed {{ background: {s.button_pressed}; }}
#caption {{ font-size: 11px; font-weight: 700; color: {s.muted}; }}
#muted {{ color: {s.muted}; }}
#muted[compact="true"] {{ font-size: 11px; }}
"""


class Appearance(QObject):
    """Keeps the application's look in line with `app_theme`, the board theme's accent and
    the system colour scheme."""

    def __init__(self, app: QApplication, settings: SettingsStore) -> None:
        super().__init__(app)
        self._app = app
        self._theme = settings.current.app_theme
        self._accent = settings.current.board_theme.accent
        self._shown: tuple[bool, str] | None = None
        app.setStyle(STYLE_NAME)
        self.apply()
        unsubscribe = settings.subscribe(self._on_settings)
        self.destroyed.connect(lambda: unsubscribe())
        app.styleHints().colorSchemeChanged.connect(self._on_color_scheme)

    @property
    def dark(self) -> bool:
        """Whether the dark look is showing."""
        return self._shown is not None and self._shown[0]

    @property
    def accent(self) -> str:
        """The accent colour showing."""
        return self._accent

    def apply(self) -> None:
        """Show the look for the current theme, accent and system scheme (if it changed)."""
        dark = is_dark(self._theme, self._app.styleHints().colorScheme())
        if (dark, self._accent) == self._shown:
            return
        self._shown = (dark, self._accent)
        scheme = scheme_for(dark)
        self._app.setPalette(make_palette(scheme, self._accent))
        self._app.setStyleSheet(make_style_sheet(scheme, self._accent))

    def _on_color_scheme(self, _scheme: Qt.ColorScheme) -> None:
        self.apply()

    def _on_settings(self, settings: Settings) -> None:
        self._theme = settings.app_theme
        self._accent = settings.board_theme.accent
        self.apply()

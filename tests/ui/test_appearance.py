from collections.abc import Iterator

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QLabel
from pytestqt.qtbot import QtBot
from shiboken6 import Shiboken

from chess_trainer.settings import BOARD_PRESETS, AppTheme, BoardColours, Settings, SettingsStore
from chess_trainer.ui.appearance import (
    DARK,
    GREEN,
    LIGHT,
    Appearance,
    is_dark,
    make_palette,
    make_style_sheet,
    on_accent,
)


@pytest.fixture
def app(qapp: QApplication) -> Iterator[QApplication]:
    """The test application, with its look restored afterwards."""
    style, palette, sheet = qapp.style().name(), qapp.palette(), qapp.styleSheet()
    yield qapp
    qapp.setStyle(style)
    qapp.setPalette(palette)
    qapp.setStyleSheet(sheet)


@pytest.fixture
def store() -> SettingsStore:
    return SettingsStore(None, Settings(app_theme=AppTheme.LIGHT))


@pytest.fixture
def appearance(app: QApplication, store: SettingsStore) -> Iterator[Appearance]:
    appearance = Appearance(app, store)
    yield appearance
    Shiboken.delete(appearance)


def window_colour(app: QApplication) -> str:
    return app.palette().color(QPalette.ColorRole.Window).name()


@pytest.mark.parametrize(
    ("theme", "system", "dark"),
    [
        (AppTheme.LIGHT, Qt.ColorScheme.Dark, False),
        (AppTheme.DARK, Qt.ColorScheme.Light, True),
        (AppTheme.SYSTEM, Qt.ColorScheme.Dark, True),
        (AppTheme.SYSTEM, Qt.ColorScheme.Light, False),
        (AppTheme.SYSTEM, Qt.ColorScheme.Unknown, False),
    ],
)
def test_is_dark(theme: AppTheme, system: Qt.ColorScheme, dark: bool) -> None:
    assert is_dark(theme, system) is dark


def test_palettes_have_readable_text(app: QApplication) -> None:
    for scheme in (LIGHT, DARK):
        palette = make_palette(scheme)
        text = palette.color(QPalette.ColorRole.WindowText).lightnessF()
        window = palette.color(QPalette.ColorRole.Window).lightnessF()
        assert abs(text - window) > 0.6
        assert palette.color(QPalette.ColorRole.PlaceholderText) == QColor(scheme.muted)
    assert make_style_sheet(LIGHT) != make_style_sheet(DARK)


def test_applies_the_configured_theme_live(
    app: QApplication, store: SettingsStore, appearance: Appearance
) -> None:
    assert not appearance.dark
    assert window_colour(app) == LIGHT.window
    store.update(app_theme=AppTheme.DARK)
    assert appearance.dark
    assert window_colour(app) == DARK.window
    assert DARK.card in app.styleSheet()
    store.update(app_theme=AppTheme.SYSTEM)
    assert appearance.dark is is_dark(AppTheme.SYSTEM, app.styleHints().colorScheme())


def test_restyles_existing_widgets(
    qtbot: QtBot, app: QApplication, store: SettingsStore, appearance: Appearance
) -> None:
    label = QLabel("text")
    qtbot.addWidget(label)
    label.show()
    store.update(app_theme=AppTheme.DARK)
    assert label.palette().color(QPalette.ColorRole.WindowText) == QColor(DARK.text)
    store.update(app_theme=AppTheme.LIGHT)
    assert label.palette().color(QPalette.ColorRole.WindowText) == QColor(LIGHT.text)


def test_stops_following_settings_once_deleted(app: QApplication, store: SettingsStore) -> None:
    appearance = Appearance(app, store)
    Shiboken.delete(appearance)
    store.update(app_theme=AppTheme.DARK)  # no listener left on the deleted object
    assert window_colour(app) == LIGHT.window


def accent_colour(app: QApplication) -> str:
    return app.palette().color(QPalette.ColorRole.Accent).name()


def test_accent_follows_the_board_theme(
    app: QApplication, store: SettingsStore, appearance: Appearance
) -> None:
    assert accent_colour(app) == Settings().board_theme.dark
    brown = BOARD_PRESETS[1].colours
    store.update(board_theme=brown)
    assert accent_colour(app) == brown.dark == appearance.accent
    assert app.palette().color(QPalette.ColorRole.Highlight).name() == brown.dark
    assert brown.dark in app.styleSheet()
    store.update(board_theme=BoardColours("#ffffff", "#000000", "#ff8800"))
    assert accent_colour(app) == "#ff8800"


def test_text_on_the_accent_reads() -> None:
    assert on_accent("#3584e4") == "#ffffff"
    assert on_accent("#f0f0f0") != "#ffffff"


def test_progress_bars_stay_green() -> None:
    assert f"QProgressBar::chunk {{ border-radius: 3px; background: {GREEN}; }}" in (
        make_style_sheet(LIGHT, "#3584e4")
    )

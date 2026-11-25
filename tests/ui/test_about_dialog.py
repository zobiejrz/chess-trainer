from pathlib import Path

from pytestqt.qtbot import QtBot

from chess_trainer import WINDOWS_ICON_SCALE
from chess_trainer.about import Credit
from chess_trainer.ui.about_dialog import AboutDialog, credits_html
from chess_trainer.ui.icons import app_icon, app_icon_data, window_icon

ASSET = Credit("Pieces: <Mine>", "Piece set", "CC0-1.0", "A & B", ("https://example.org/x",))
LIBRARY = Credit("lib", "1.0", "MIT", sources=("a citation",))
ENGINE = Credit("Engine", "Installed by you", "GPL-3.0-or-later", "Devs", ("https://e.org",))


def test_credits_html_escapes_text_and_links_urls() -> None:
    html = credits_html([ASSET], [LIBRARY])
    assert "Pieces: &lt;Mine&gt;" in html and "By A &amp; B" in html
    assert '<a href="https://example.org/x">https://example.org/x</a>' in html
    assert "Source: a citation" in html and '<a href="a citation"' not in html
    assert html.index("Bundled assets") < html.index("Pieces") < html.index("Libraries")
    assert "Not included" not in html


def test_credits_html_lists_what_is_not_shipped_last() -> None:
    html = credits_html([ASSET], [LIBRARY], [ENGINE])
    heading = html.index("Not included: engines and data you install")
    assert html.index("Libraries") < html.index("lib") < heading < html.index("Engine")


def test_dialog_shows_credits_and_folders(qtbot: QtBot, tmp_path: Path) -> None:
    folder = tmp_path / "sets"
    dialog = AboutDialog([ASSET], [LIBRARY], [("Puzzle sets folder", folder)], [ENGINE])
    qtbot.addWidget(dialog)
    text = dialog.credits.toPlainText()
    assert "Pieces: <Mine>" in text and "Licence: MIT" in text
    assert "Engine" in text and "Licence: GPL-3.0-or-later" in text
    assert str(folder) in dialog.folders_label.text()
    assert dialog.folders_label.isVisibleTo(dialog)


def test_app_icon_is_a_square_png() -> None:
    assert app_icon_data().startswith(b"\x89PNG\r\n\x1a\n")
    icon = app_icon()
    assert not icon.isNull()
    size = icon.availableSizes()[0]
    assert size.width() == size.height() >= 256


def test_the_window_icon_has_a_margin_only_on_windows() -> None:
    assert window_icon("linux").cacheKey() == app_icon().cacheKey()
    assert window_icon("darwin").cacheKey() == app_icon().cacheKey()
    icon = window_icon("win32")
    size = icon.availableSizes()[0]
    image = icon.pixmap(size).toImage()
    margin = round(size.width() * (1 - WINDOWS_ICON_SCALE) / 2)
    assert image.pixelColor(margin // 2, size.height() // 2).alpha() == 0  # inside the margin
    assert image.pixelColor(size.width() // 2, size.height() // 2).alpha() == 255

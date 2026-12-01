from pathlib import Path

from pytestqt.qtbot import QtBot

from chess_trainer import COPYRIGHT, LICENSE_URL, WINDOWS_ICON_SCALE
from chess_trainer.about import Credit
from chess_trainer.ui.about_dialog import AboutDialog, credits_html, legal_html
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


def test_the_legal_notice_names_copyright_licence_warranty_and_source() -> None:
    """GPL-3.0 §5(d): the copyright, that the program is under the GPL (with a link to the
    text), that there is no warranty, and where its source is (SPEC §8)."""
    html = legal_html("https://example.org/source")
    assert html.startswith("Copyright © 2026 zobiejrz<br>") and COPYRIGHT in html
    assert "GNU General Public License, version 3 or (at your option) any later" in html
    assert "ABSOLUTELY NO WARRANTY" in html
    assert f'<a href="{LICENSE_URL}">GNU General Public License</a>' in html
    assert '<a href="https://example.org/source">Source code</a>' in html


def test_the_legal_notice_has_no_source_link_until_the_source_is_published() -> None:
    html = legal_html("")
    assert LICENSE_URL in html and "Source code" not in html


def test_dialog_shows_credits_and_folders(qtbot: QtBot, tmp_path: Path) -> None:
    folder = tmp_path / "sets"
    dialog = AboutDialog([ASSET], [LIBRARY], [("Puzzle sets folder", folder)], [ENGINE])
    qtbot.addWidget(dialog)
    text = dialog.credits.toPlainText()
    assert "Pieces: <Mine>" in text and "Licence: MIT" in text
    assert "Engine" in text and "Licence: GPL-3.0-or-later" in text
    assert str(folder) in dialog.folders_label.text()
    assert dialog.folders_label.isVisibleTo(dialog)
    assert COPYRIGHT in dialog.legal_label.text() and dialog.legal_label.openExternalLinks()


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

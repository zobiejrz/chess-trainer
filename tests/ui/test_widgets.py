import pytest
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.ui.icons import SidebarIcon, draw_sidebar_icon, sidebar_svg
from chess_puzzle_trainer.ui.widgets import ComboBox, Toggle


@pytest.mark.parametrize("icon", list(SidebarIcon))
def test_sidebar_icons_are_valid_svg_in_the_given_colour(qtbot: QtBot, icon: SidebarIcon) -> None:
    svg = sidebar_svg(icon, QColor("#123456"))
    assert b"currentColor" not in svg and b"#123456" in svg
    assert QSvgRenderer(QByteArray(svg)).isValid()


def test_sidebar_icons_follow_the_colour(qtbot: QtBot) -> None:
    def drawn(colour: str) -> set[int]:
        image = QImage(24, 24, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        draw_sidebar_icon(painter, SidebarIcon.SETTINGS, QRectF(0, 0, 24, 24), QColor(colour))
        painter.end()
        return {
            image.pixelColor(x, y).rgb()
            for x in range(24)
            for y in range(24)
            if image.pixelColor(x, y).alpha() == 255
        }

    assert drawn("#ff0000") == {QColor("#ff0000").rgb()}
    assert drawn("#ebe9e6") == {QColor("#ebe9e6").rgb()}


def test_toggle_is_a_checkbox(qtbot: QtBot) -> None:
    toggle = Toggle("Play sounds")
    qtbot.addWidget(toggle)
    toggle.show()
    seen: list[bool] = []
    toggle.toggled.connect(seen.append)
    assert toggle.hitButton(toggle.rect().bottomRight())  # the label is clickable too
    toggle.click()
    assert toggle.isChecked() and seen == [True]
    toggle.setEnabled(False)
    assert not toggle.grab().isNull()
    assert toggle.sizeHint().width() > Toggle.TRACK.width()


def test_combo_box_paints_its_own_chevron(qtbot: QtBot) -> None:
    combo = ComboBox()
    qtbot.addWidget(combo)
    combo.addItems(["One", "Two"])
    assert combo.property("chevron") is True
    assert not combo.grab().isNull()

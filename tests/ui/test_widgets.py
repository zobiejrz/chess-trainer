import pytest
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
from pytestqt.qtbot import QtBot

from chess_trainer.openings import MOVE_NUMBER
from chess_trainer.ui.icons import SidebarIcon, draw_sidebar_icon, sidebar_svg
from chess_trainer.ui.widgets import (
    POPUP_CHARS,
    POPUP_ROWS,
    ROW_PADDING,
    ComboBox,
    GroupedComboBox,
    Toggle,
    wrap_lines,
)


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


def test_grouped_combo_box_headers_cannot_be_chosen(qtbot: QtBot) -> None:
    combo = GroupedComboBox()
    qtbot.addWidget(combo)
    combo.add_header("1. e4 e5")
    combo.addItems(["#1 · 2. Nf3", "#2 · 2. Bc4"])
    combo.add_header("")  # a rule
    combo.addItem("#3 · 1. d4 d5")
    assert [combo.is_header(row) for row in range(5)] == [True, False, False, True, False]
    flags = combo.model().flags(combo.model().index(0, 0))
    assert not flags & Qt.ItemFlag.ItemIsEnabled and not flags & Qt.ItemFlag.ItemIsSelectable
    combo.show()
    combo.showPopup()
    popup = combo.view().parentWidget()
    assert popup is not None and not popup.grab().isNull()  # headers and the rule paint
    combo.hidePopup()


def test_grouped_combo_box_list_is_bounded_and_wraps_instead_of_scrolling_sideways(
    qtbot: QtBot,
) -> None:
    combo = GroupedComboBox(wrap_before=MOVE_NUMBER)
    qtbot.addWidget(combo)
    combo.resize(200, 30)
    combo.show()
    combo.addItems(["Short", "Shorter"])
    combo.showPopup()
    view = combo.view()
    popup = view.parentWidget()
    assert popup is not None
    assert popup.width() == combo.width()  # never narrower than the box
    one_line = QFontMetrics(view.font()).lineSpacing() + 2 * ROW_PADDING.height()
    assert view.visualRect(combo.model().index(0, 0)).height() == one_line
    assert view.verticalScrollBar().maximum() == 0  # two rows: nothing to scroll
    combo.hidePopup()

    combo.clear()
    combo.addItems([f"#{n} · " + "2. Nf3 Nc6 3. Bb5 a6 4. Ba4 Nf6 " * 6 for n in range(60)])
    combo.setCurrentIndex(40)
    combo.showPopup()
    assert combo.width() < popup.width() <= combo.fontMetrics().averageCharWidth() * POPUP_CHARS
    assert view.horizontalScrollBarPolicy() is Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert view.horizontalScrollBar().maximum() == 0
    assert view.visualRect(combo.model().index(0, 0)).width() <= view.viewport().width()
    assert view.visualRect(combo.model().index(0, 0)).height() > one_line  # wrapped
    assert view.viewport().height() <= POPUP_ROWS * one_line
    assert view.verticalScrollBar().maximum() > 0
    assert view.visualRect(combo.model().index(40, 0)).intersects(view.viewport().rect())
    assert not popup.grab().isNull()
    combo.hidePopup()


def test_wrap_lines_breaks_only_before_a_move_number() -> None:
    def fits(line: str, continuation: bool) -> bool:  # continuation lines are indented
        return len(line) <= (14 if continuation else 18)

    text = "#7 · 8...Kg8 9. Bc4+ e6 10. g4 b5"
    assert wrap_lines(text, fits, MOVE_NUMBER) == ["#7 · 8...Kg8", "9. Bc4+ e6", "10. g4 b5"]
    assert wrap_lines(text, lambda line, _: True, MOVE_NUMBER) == [text]
    # a move that fits nowhere gets a line of its own, never split
    assert wrap_lines("1. e4 c5 2. Nf3", lambda line, _: len(line) <= 3, MOVE_NUMBER) == [
        "1. e4 c5",
        "2. Nf3",
    ]
    assert wrap_lines("a b c", lambda line, _: len(line) <= 3) == ["a b", "c"]  # any word

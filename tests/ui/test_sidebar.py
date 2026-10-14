from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from chess_trainer.i18n import set_language
from chess_trainer.ui.sidebar import Page, Sidebar


def make_sidebar(qtbot: QtBot) -> Sidebar:
    sidebar = Sidebar()
    qtbot.addWidget(sidebar)
    sidebar.resize(Sidebar.EXPANDED_WIDTH, 500)
    sidebar.show()
    return sidebar


def test_pages_on_top_with_labels_and_icon_buttons_below(qtbot: QtBot) -> None:
    sidebar = make_sidebar(qtbot)
    puzzles, endgames = sidebar.page_buttons[Page.PUZZLE_SETS], sidebar.page_buttons[Page.ENDGAMES]
    assert [b.accessibleName() for b in sidebar.buttons()] == [
        "Puzzle sets",
        "Opening training",
        "Endgame training",
        "Evaluation",
        "Analysis",
        "Settings",
        "About",
    ]
    assert puzzles.label_shown() and puzzles.toolTip() == ""
    assert sidebar.settings_button.toolTip() == "Settings"
    assert sidebar.help_button.toolTip() == "About"
    openings = sidebar.page_buttons[Page.OPENINGS]
    assert puzzles.geometry().top() < openings.geometry().top() < endgames.geometry().top()
    (divider,) = sidebar.dividers  # sets Evaluation and Analysis apart from the training pages
    evaluation = sidebar.page_buttons[Page.PLAYER_EVAL]
    analysis = sidebar.page_buttons[Page.ANALYSIS]
    assert endgames.geometry().bottom() < divider.geometry().top()
    assert divider.geometry().bottom() < evaluation.geometry().top()
    assert evaluation.geometry().bottom() <= analysis.geometry().top()
    bottom = sidebar.settings_button.mapTo(sidebar, sidebar.settings_button.rect().topLeft())
    assert bottom.y() > sidebar.height() / 2  # bottom-aligned
    assert not sidebar.grab().isNull()


def test_page_items_request_pages_and_show_the_current_one(qtbot: QtBot) -> None:
    sidebar = make_sidebar(qtbot)
    seen: list[Page] = []
    sidebar.page_requested.connect(seen.append)
    sidebar.set_current(Page.PUZZLE_SETS)
    assert sidebar.current_page() is Page.PUZZLE_SETS
    sidebar.page_buttons[Page.ENDGAMES].click()
    sidebar.page_buttons[Page.ENDGAMES].click()  # already current: still asked for
    assert seen == [Page.ENDGAMES, Page.ENDGAMES]
    sidebar.set_current(Page.PUZZLE_SETS)
    assert sidebar.page_buttons[Page.PUZZLE_SETS].isChecked()
    assert not sidebar.page_buttons[Page.ENDGAMES].isChecked()


def test_settings_and_help_buttons_emit(qtbot: QtBot) -> None:
    sidebar = make_sidebar(qtbot)
    with qtbot.waitSignal(sidebar.settings_requested, timeout=1000):
        sidebar.settings_button.click()
    with qtbot.waitSignal(sidebar.about_requested, timeout=1000):
        sidebar.help_button.click()


def test_keyboard_moves_focus_and_activates(qtbot: QtBot) -> None:
    sidebar = make_sidebar(qtbot)
    puzzles, endgames = sidebar.page_buttons[Page.PUZZLE_SETS], sidebar.page_buttons[Page.ENDGAMES]
    openings = sidebar.page_buttons[Page.OPENINGS]
    assert puzzles.focusPolicy() & Qt.FocusPolicy.TabFocus
    puzzles.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(puzzles, Qt.Key.Key_Down)
    assert sidebar.focusWidget() is openings
    QTest.keyClick(openings, Qt.Key.Key_Down)
    assert sidebar.focusWidget() is endgames
    QTest.keyClick(endgames, Qt.Key.Key_Up)
    QTest.keyClick(openings, Qt.Key.Key_Up)
    QTest.keyClick(puzzles, Qt.Key.Key_Up)  # wraps round to the last item
    assert sidebar.focusWidget() is sidebar.help_button
    endgames.setFocus(Qt.FocusReason.TabFocusReason)
    with qtbot.waitSignal(sidebar.page_requested, timeout=1000) as blocker:
        QTest.keyClick(endgames, Qt.Key.Key_Return)
    assert blocker.args == [Page.ENDGAMES]
    with qtbot.waitSignal(sidebar.page_requested, timeout=1000):
        QTest.keyClick(endgames, Qt.Key.Key_Space)


def test_collapse_shows_icons_only_with_tooltips(qtbot: QtBot) -> None:
    sidebar = make_sidebar(qtbot)
    puzzles = sidebar.page_buttons[Page.PUZZLE_SETS]
    sidebar.set_collapsed(True, animate=False)
    assert sidebar.collapsed and sidebar.width() == Sidebar.COLLAPSED_WIDTH
    assert not puzzles.label_shown() and puzzles.toolTip() == "Puzzle sets"
    settings, help_button = sidebar.settings_button, sidebar.help_button
    assert help_button.geometry().top() > settings.geometry().top()  # stacked
    assert not sidebar.grab().isNull()
    sidebar.set_collapsed(False)  # animated
    qtbot.waitUntil(lambda: sidebar.width() == Sidebar.EXPANDED_WIDTH, timeout=2000)
    assert puzzles.label_shown() and puzzles.toolTip() == ""
    qtbot.waitUntil(lambda: help_button.geometry().left() > settings.geometry().left())


def test_texts_follow_the_language(qtbot: QtBot, german: Path) -> None:
    sidebar = make_sidebar(qtbot)
    set_language("de")
    assert sidebar.settings_button.toolTip() == "Einstellungen"
    assert sidebar.settings_button.accessibleName() == "Einstellungen"
    set_language("en")
    assert sidebar.settings_button.toolTip() == "Settings"

"""The scrolling page of cards shared by the endgame and opening pages (SPEC §12.13, §14.4)."""

from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from chess_trainer.ui.board_card import card_page
from chess_trainer.ui.widgets import FlowLayout


def test_page_scrolls_only_as_far_as_its_wrapped_cards(qtbot: QtBot) -> None:
    scroll, column = card_page()
    qtbot.addWidget(scroll)
    cards = FlowLayout(spacing=12)
    for _ in range(16):
        card = QWidget()
        card.setFixedSize(200, 260)
        cards.addWidget(card)
    column.addLayout(cards)
    column.addStretch(1)
    scroll.resize(1100, 700)
    scroll.show()
    qtbot.waitExposed(scroll)

    content = scroll.widget()
    assert content is not None
    needed = content.heightForWidth(scroll.viewport().width())
    assert needed < 16 * 260  # the cards share lines
    qtbot.waitUntil(lambda: content.height() == needed)
    assert scroll.verticalScrollBar().maximum() == needed - scroll.viewport().height()

    scroll.resize(1300, 2000)  # everything fits: no scrolling at all
    qtbot.waitUntil(lambda: scroll.verticalScrollBar().maximum() == 0)


def test_uniform_height_makes_every_card_as_tall_as_the_tallest(qtbot: QtBot) -> None:
    host = QWidget()
    qtbot.addWidget(host)
    cards = FlowLayout(host, spacing=12, uniform_height=True)
    widgets = []
    for height in (200, 260, 230):
        card = QWidget()
        card.setMinimumSize(200, height)
        cards.addWidget(card)
        widgets.append(card)
    host.resize(500, 800)  # wraps: two cards on the first line, one on the second
    host.show()
    qtbot.waitExposed(host)
    qtbot.waitUntil(lambda: [c.height() for c in widgets] == [260, 260, 260])
    assert widgets[2].y() == 260 + 12

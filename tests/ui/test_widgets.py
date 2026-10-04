from PySide6.QtCore import QPointF, QRectF
from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.ui.icons import GearButton, gear_path
from chess_puzzle_trainer.ui.widgets import ComboBox, Toggle


def test_gear_path_fills_its_rect_and_has_a_hole() -> None:
    rect = QRectF(10, 10, 20, 20)
    path = gear_path(rect)
    bounds = path.boundingRect()
    assert rect.adjusted(-0.5, -0.5, 0.5, 0.5).contains(bounds)
    assert bounds.width() > 18
    assert not path.contains(rect.center())  # the hole
    assert path.contains(rect.center() + QPointF(0, 5.5))  # the body, between hole and teeth


def test_gear_button_paints(qtbot: QtBot) -> None:
    button = GearButton()
    qtbot.addWidget(button)
    assert button.accessibleName() == "Settings"
    assert not button.grab().isNull()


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

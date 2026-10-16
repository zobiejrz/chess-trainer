"""Back navigation in opening training: the trail of places (SPEC §14.9)."""

import uuid

from PySide6.QtGui import QKeySequence
from pytestqt.qtbot import QtBot

from chess_trainer.openings import OpeningFolder
from chess_trainer.ui.back import BackButton
from chess_trainer.ui.opening_trail import Crumb, Place, Trail

WEEKEND = OpeningFolder(uuid.uuid4(), "Weekend", ())
BLITZ = OpeningFolder(uuid.uuid4(), "Blitz", ())


def places(trail: Trail) -> list[str]:
    return [c.folder.name if c.folder is not None else c.place.value for c in trail.crumbs]


def test_back_steps_down_one_place_at_a_time_and_names_it() -> None:
    trail = Trail()
    assert places(trail) == ["main"] and trail.back_label().text() == "← Opening training"
    trail.go(Crumb(Place.FOLDERS))
    assert trail.back_label().text() == "← Opening training"
    trail.go(Crumb(Place.FOLDER, folder=WEEKEND))
    assert trail.back_label().text() == "← Folders"
    trail.go(Crumb(Place.TRAINING))
    assert trail.back_label().text() == "← Weekend"
    assert trail.back_label().tip() == "Back to the folder Weekend"
    assert trail.back() == Crumb(Place.FOLDER, folder=WEEKEND)
    assert trail.back().place is Place.FOLDERS
    assert trail.back().place is Place.MAIN
    assert trail.back().place is Place.MAIN  # the bottom stays


def test_a_place_already_in_the_trail_is_gone_back_to() -> None:
    trail = Trail()
    trail.go(Crumb(Place.FOLDER, folder=WEEKEND))
    trail.go(Crumb(Place.FOLDER, folder=BLITZ))  # another folder: stacked
    assert places(trail) == ["main", "Weekend", "Blitz"]
    trail.go(Crumb(Place.FOLDER, folder=WEEKEND))  # back to it, not twice
    assert places(trail) == ["main", "Weekend"]
    trail.go(Crumb(Place.STATS))
    trail.go(Crumb(Place.MAIN))
    assert places(trail) == ["main"]
    trail.reset()
    assert places(trail) == ["main"]


def test_a_renamed_folder_is_named_by_its_new_name() -> None:
    trail = Trail()
    trail.go(Crumb(Place.FOLDER, folder=WEEKEND))
    trail.go(Crumb(Place.TRAINING))
    trail.rename(OpeningFolder(WEEKEND.id, "Club", ()))
    assert trail.back_label().text() == "← Club"
    trail.rename(OpeningFolder(BLITZ.id, "Other", ()))  # not in the trail: nothing
    assert places(trail) == ["main", "Club", "training"]


def test_a_back_button_keeps_the_back_shortcut_and_shows_an_ampersand(qtbot: QtBot) -> None:
    trail = Trail()
    trail.go(Crumb(Place.FOLDER, folder=OpeningFolder(uuid.uuid4(), "Rock & Roll", ())))
    trail.go(Crumb(Place.TRAINING))
    button = BackButton(trail.back_label())
    qtbot.addWidget(button)
    assert button.text() == "← Rock && Roll"  # "&&" shows one "&", not a mnemonic
    assert button.shortcut() == QKeySequence(QKeySequence.StandardKey.Back)
    button.set_label(Crumb(Place.STATS).back_label())
    assert button.text() == "← Opening statistics"
    assert button.shortcut() == QKeySequence(QKeySequence.StandardKey.Back)

"""Where back goes in opening training: the pages the user came through. See SPEC.md §14.9.

Opening training is a stack of places (`Trail`): the opening training page at the bottom, then
whatever was opened from there (a library, a folder's page, the statistics, an opening's line
statistics, training). Back steps down one place at a time, and each back button names the place
below its page ("← Folders", "← Weekend"). Opening a place that is already in the trail goes
back to it instead of stacking it twice, so the trail never grows without end.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import Enum

from chess_trainer.i18n import tr_key
from chess_trainer.openings import Opening, OpeningFolder
from chess_trainer.ui.back import BackLabel


class Place(Enum):
    MAIN = "main"
    """The opening training page."""
    OPENINGS = "openings"
    """The openings library."""
    FOLDERS = "folders"
    """The folders library."""
    FOLDER = "folder"
    STATS = "stats"
    LINES = "lines"
    """An opening's line statistics."""
    TRAINING = "training"
    """The solving view: an opening, or a folder's repertoire practice."""


BACK_LABELS = {
    Place.MAIN: BackLabel(tr_key("openings.back"), tr_key("openings.back_tip")),
    Place.OPENINGS: BackLabel(
        tr_key("openings.library.back_openings"), tr_key("openings.library.back_openings_tip")
    ),
    Place.FOLDERS: BackLabel(
        tr_key("openings.library.back_folders"), tr_key("openings.library.back_folders_tip")
    ),
    Place.STATS: BackLabel(tr_key("openings.lines.back"), tr_key("openings.lines.back_tip")),
}
"""The back button's text back to each place (a folder's page names the folder)."""


@dataclass(frozen=True, slots=True)
class Crumb:
    """A place in the trail, with the folder or opening it shows."""

    place: Place
    folder: OpeningFolder | None = None
    opening: Opening | None = None

    def same(self, other: Crumb) -> bool:
        """Whether both are the same page showing the same folder or opening."""
        return self._key() == other._key()

    def _key(self) -> tuple[Place, uuid.UUID | None, uuid.UUID | None]:
        folder = None if self.folder is None else self.folder.id
        opening = None if self.opening is None else self.opening.set_id
        return (self.place, folder, opening)

    def back_label(self) -> BackLabel:
        """A back button's text and tooltip back to this place."""
        if self.place is Place.FOLDER and self.folder is not None:
            return BackLabel(
                tr_key("openings.folder_page.back"),
                tr_key("openings.folder_page.back_tip"),
                params={"name": self.folder.name},
            )
        return BACK_LABELS.get(self.place, BACK_LABELS[Place.MAIN])


class Trail:
    """The places from the opening training page to the one shown, bottom first."""

    def __init__(self) -> None:
        self._crumbs: list[Crumb] = [Crumb(Place.MAIN)]

    @property
    def crumbs(self) -> tuple[Crumb, ...]:
        return tuple(self._crumbs)

    @property
    def current(self) -> Crumb:
        return self._crumbs[-1]

    def reset(self) -> None:
        """Back to the opening training page alone (the sidebar's "Opening training")."""
        self._crumbs = [Crumb(Place.MAIN)]

    def go(self, crumb: Crumb) -> None:
        """Open `crumb` from the current place; if it is in the trail already, the places above
        it are left."""
        same = next((i for i, c in enumerate(self._crumbs) if c.same(crumb)), None)
        if same is not None:
            del self._crumbs[same:]
        self._crumbs.append(crumb)
        if self._crumbs[0].place is not Place.MAIN:
            self._crumbs.insert(0, Crumb(Place.MAIN))

    def back(self) -> Crumb:
        """Leave the current place; the one below it (the opening training page stays)."""
        if len(self._crumbs) > 1:
            self._crumbs.pop()
        return self.current

    def back_label(self) -> BackLabel:
        """The current page's back button: back to the place below it."""
        below = self._crumbs[-2] if len(self._crumbs) > 1 else self._crumbs[0]
        return below.back_label()

    def rename(self, folder: OpeningFolder) -> None:
        """The folder as saved now (its name may have changed), wherever it is in the trail."""
        self._crumbs = [
            Crumb(c.place, folder, c.opening)
            if c.folder is not None and c.folder.id == folder.id
            else c
            for c in self._crumbs
        ]

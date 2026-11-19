"""Opening folders and pins: `openings.json`, and which openings conflict. See SPEC.md §14.7.

A folder has an id, a name and a list of opening set ids; it is kept with the others and with
the pins (folders and openings in the order the user put them) in `openings.json` in the
openings folder. A folder's icon is `icons/<id>.png` beside it (this module only works out its
path, writes the bytes it is given and deletes it; images are made in the UI). An old
`folders.json` is converted once and then deleted. Two openings *conflict* when a position where
the user is to move occurs in both and they play different moves there, so a folder never holds
two answers to the same position.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

from chess_trainer import chesscore
from chess_trainer.openings.library import Opening, OpeningScan
from chess_trainer.openings.training import line_start
from chess_trainer.setfile import PuzzleSet

_log = logging.getLogger(__name__)

OPENINGS_FILE = "openings.json"
"""The folders' and pins' file name, in the openings folder (§4.1)."""
LEGACY_FOLDERS_FILE = "folders.json"
"""The folders' file before pins and ids; converted to `OPENINGS_FILE`, then deleted."""
ICONS_DIR = "icons"
"""The folders' icons, `<id>.png`, in the openings folder (the scan of §14.2 does not recurse)."""
ICON_SUFFIX = ".png"
FORMAT = 1
MAX_NAME_LENGTH = 100


class FolderError(Exception):
    """The file cannot be read or written, or a change to it is not valid."""


class NameProblem(Enum):
    EMPTY = "empty"
    TOO_LONG = "too_long"
    TAKEN = "taken"


@dataclass(frozen=True, slots=True)
class OpeningFolder:
    id: uuid.UUID
    """Never changes, so pins and the icon follow a renamed folder."""
    name: str
    set_ids: tuple[uuid.UUID, ...]
    """The openings in the folder, in the order they were chosen."""


class PinKind(Enum):
    FOLDER = "folder"
    OPENING = "opening"


@dataclass(frozen=True, slots=True)
class Pin:
    """A pinned folder (by its id) or opening (by its set id)."""

    kind: PinKind
    id: uuid.UUID

    @classmethod
    def folder(cls, folder_id: uuid.UUID) -> Pin:
        return cls(PinKind.FOLDER, folder_id)

    @classmethod
    def opening(cls, set_id: uuid.UUID) -> Pin:
        return cls(PinKind.OPENING, set_id)


@dataclass(frozen=True, slots=True)
class FolderScan:
    folders: tuple[OpeningFolder, ...]
    """Sorted by name (case-folded)."""
    pins: tuple[Pin, ...] = ()
    """In display order; never a pin to a folder that is not in `folders`."""
    problem: str | None = None
    """Why the file could not be read; the folders and pins are then empty."""

    def get(self, folder_id: uuid.UUID) -> OpeningFolder | None:
        return next((f for f in self.folders if f.id == folder_id), None)


def clean_name(name: str) -> str:
    """The name as stored: surrounding white space removed."""
    return name.strip()


def name_problem(name: str, folders: Iterable[OpeningFolder]) -> NameProblem | None:
    """Why `name` cannot name a folder beside `folders`: empty, too long, or taken
    (case-insensitively)."""
    name = clean_name(name)
    if not name:
        return NameProblem.EMPTY
    if len(name) > MAX_NAME_LENGTH:
        return NameProblem.TOO_LONG
    if any(folder.name.casefold() == name.casefold() for folder in folders):
        return NameProblem.TAKEN
    return None


def _uuid(value: object, what: str) -> uuid.UUID:
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a string")
    try:
        return uuid.UUID(value)
    except ValueError:
        raise ValueError(f"bad {what} {value!r}") from None


def _folder_from_json(data: object, folder_id: uuid.UUID | None) -> OpeningFolder:
    """One folder; its `id` is read from `data` unless `folder_id` is given (the old format)."""
    if not isinstance(data, dict):
        raise ValueError("a folder must be an object")
    name, ids = data.get("name"), data.get("openings")
    if not isinstance(name, str) or not clean_name(name) or clean_name(name) != name:
        raise ValueError(f"bad folder name {name!r}")
    if folder_id is None:
        folder_id = _uuid(data.get("id"), f"folder {name!r}: id")
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError(f"folder {name!r}: 'openings' must be a list of set ids")
    try:
        set_ids = tuple(uuid.UUID(i) for i in ids)
    except ValueError:
        raise ValueError(f"folder {name!r}: bad set id") from None
    if len(set(set_ids)) != len(set_ids):
        raise ValueError(f"folder {name!r}: an opening is listed twice")
    return OpeningFolder(folder_id, name, set_ids)


def _folders_from_json(
    entries: object, new_id: Callable[[], uuid.UUID] | None
) -> tuple[OpeningFolder, ...]:
    """The folders, sorted; with `new_id` (the old format) each gets a new id."""
    if not isinstance(entries, list):
        raise ValueError("'folders' must be a list")
    folders: list[OpeningFolder] = []
    names: set[str] = set()
    ids: set[uuid.UUID] = set()
    for entry in entries:
        folder = _folder_from_json(entry, None if new_id is None else new_id())
        if folder.name.casefold() in names:
            raise ValueError(f"two folders are named {folder.name!r}")
        if folder.id in ids:
            raise ValueError(f"two folders have the id {folder.id}")
        names.add(folder.name.casefold())
        ids.add(folder.id)
        folders.append(folder)
    return tuple(sorted(folders, key=_by_name))


def _pin_from_json(data: object) -> Pin:
    kinds = {kind.value: kind for kind in PinKind}
    if not isinstance(data, dict) or len(data) != 1 or next(iter(data)) not in kinds:
        raise ValueError("a pin must be an object with one key, 'folder' or 'opening'")
    [(key, value)] = data.items()
    return Pin(kinds[key], _uuid(value, f"pinned {key} id"))


def _by_name(folder: OpeningFolder) -> tuple[str, str]:
    return (folder.name.casefold(), folder.name)


def openings_from_json(data: object) -> FolderScan:
    """Parse `openings.json`; raises `ValueError` if it is not valid. Its pins are as written
    (a pin to a folder that is not there is not an error: `FolderStore.load` drops it)."""
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError(f"not an openings file of format {FORMAT}")
    folders = _folders_from_json(data.get("folders"), None)
    entries = data.get("pins")
    if not isinstance(entries, list):
        raise ValueError("'pins' must be a list")
    pins = tuple(_pin_from_json(entry) for entry in entries)
    if len(set(pins)) != len(pins):
        raise ValueError("an item is pinned twice")
    return FolderScan(folders, pins)


def legacy_folders_from_json(
    data: object, new_id: Callable[[], uuid.UUID] = uuid.uuid4
) -> tuple[OpeningFolder, ...]:
    """Parse an old `folders.json` (`{"format": 1, "folders": [{"name", "openings"}]}`), giving
    each folder a new id; raises `ValueError` if it is not valid."""
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError(f"not a folders file of format {FORMAT}")
    return _folders_from_json(data.get("folders"), new_id)


def openings_to_json(
    folders: Iterable[OpeningFolder], pins: Iterable[Pin] = ()
) -> dict[str, object]:
    return {
        "format": FORMAT,
        "pins": [{pin.kind.value: str(pin.id)} for pin in pins],
        "folders": [
            {"id": str(f.id), "name": f.name, "openings": [str(set_id) for set_id in f.set_ids]}
            for f in folders
        ],
    }


def _live(scan: FolderScan) -> FolderScan:
    """Without the pins to folders that are not there."""
    ids = {f.id for f in scan.folders}
    pins = tuple(p for p in scan.pins if p.kind is PinKind.OPENING or p.id in ids)
    return scan if pins == scan.pins else replace(scan, pins=pins)


def _valid(
    name: str, set_ids: Sequence[uuid.UUID], others: Iterable[OpeningFolder]
) -> tuple[str, tuple[uuid.UUID, ...]]:
    """The name and openings as stored, or `FolderError` if they are not valid."""
    if (problem := name_problem(name, others)) is not None:
        raise FolderError(f"folder name {name!r}: {problem.value}")
    if not set_ids:
        raise FolderError("a folder needs at least one opening")
    return clean_name(name), tuple(dict.fromkeys(set_ids))


def _write_atomically(path: Path, data: bytes) -> None:
    """A temp file (a dot file, which the scan of §14.2 ignores) in the same directory, then
    `os.replace`; raises `OSError`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class FolderStore:
    """`openings.json` and the folders' icons in the openings folder (§14.7). The file is
    user-editable, so anything wrong with it is a `problem`, and it is then never written."""

    def __init__(self, directory: Path, *, new_id: Callable[[], uuid.UUID] = uuid.uuid4) -> None:
        """`directory` is the openings folder; `new_id` makes the id of a new folder."""
        self.directory = directory
        self._new_id = new_id

    @property
    def path(self) -> Path:
        return self.directory / OPENINGS_FILE

    @property
    def legacy_path(self) -> Path:
        return self.directory / LEGACY_FOLDERS_FILE

    @property
    def icons_dir(self) -> Path:
        return self.directory / ICONS_DIR

    def icon_path(self, folder_id: uuid.UUID) -> Path:
        """Where the folder's icon is; the folder has one if the file exists."""
        return self.icons_dir / f"{folder_id}{ICON_SUFFIX}"

    # --- reading ---------------------------------------------------------------------------

    def load(self) -> FolderScan:
        """The folders and pins; a missing file has none (after converting an old
        `folders.json`), a damaged one none and a problem."""
        return _live(self._load())

    def _load(self) -> FolderScan:
        """As `load`, but with the pins as the file has them."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self._migrate()
        except (OSError, UnicodeDecodeError) as exc:
            return FolderScan((), (), str(exc))
        try:
            scan = openings_from_json(json.loads(text))
        except ValueError as exc:  # JSONDecodeError is a ValueError
            return FolderScan((), (), str(exc))
        if self.legacy_path.exists():  # converted before, but not deleted then
            self._delete_legacy(f"{OPENINGS_FILE} is there")
        return scan

    def _migrate(self) -> FolderScan:
        """Convert `folders.json` (if any): each folder gets a new id, nothing is pinned; write
        `openings.json`, then delete `folders.json`. An invalid one is deleted (no folders)."""
        legacy = self.legacy_path
        try:
            text = legacy.read_text(encoding="utf-8")
            folders = legacy_folders_from_json(json.loads(text), self._new_id)
        except FileNotFoundError:
            return FolderScan(())
        except OSError as exc:  # it may be fine: keep it and try again next time
            _log.warning("cannot read %s, kept for now: %s", legacy, exc)
            return FolderScan(())
        except ValueError as exc:  # UnicodeDecodeError and JSONDecodeError are ValueErrors
            _log.warning("%s is not valid (%s); starting without opening folders", legacy, exc)
            self._delete_legacy("it is not valid")
            return FolderScan(())
        try:
            self._save(folders, ())
        except FolderError as exc:
            _log.warning("cannot convert %s to %s: %s", legacy, OPENINGS_FILE, exc)
            return FolderScan((), (), f"cannot convert {LEGACY_FOLDERS_FILE}: {exc}")
        _log.info("converted %s to %s: %d folders", legacy, OPENINGS_FILE, len(folders))
        self._delete_legacy("it was converted")
        return FolderScan(folders)

    def _delete_legacy(self, why: str) -> None:
        try:
            self.legacy_path.unlink(missing_ok=True)
        except OSError as exc:
            _log.warning("cannot delete %s (%s): %s", self.legacy_path, why, exc)
        else:
            _log.info("deleted %s: %s", self.legacy_path, why)

    def _readable(self) -> FolderScan:
        """The folders and pins, or `FolderError` if the file cannot be read (it is never
        overwritten)."""
        scan = self.load()
        if scan.problem is not None:
            raise FolderError(f"{self.path.name}: {scan.problem}")
        return scan

    def _existing(self, scan: FolderScan, folder_id: uuid.UUID) -> OpeningFolder:
        found = scan.get(folder_id)
        if found is None:
            raise FolderError(f"there is no folder with the id {folder_id}")
        return found

    # --- folders ---------------------------------------------------------------------------

    def create(self, name: str, set_ids: Sequence[uuid.UUID]) -> OpeningFolder:
        """Add a folder (with a new id) and save; raises `FolderError` if the name is not valid,
        no opening is chosen, or the file cannot be read (it is then left as it is) or
        written."""
        scan = self._readable()
        folder = OpeningFolder(self._new_id(), *_valid(name, set_ids, scan.folders))
        self._save((*scan.folders, folder), scan.pins)
        _log.info("opening folder %r created with %d openings", folder.name, len(folder.set_ids))
        return folder

    def update(
        self, folder_id: uuid.UUID, name: str, set_ids: Sequence[uuid.UUID]
    ) -> OpeningFolder:
        """Give the folder `name` and `set_ids` (it keeps its id, pin and icon) and save;
        raises `FolderError` as `create` does, and if there is no such folder (any more)."""
        scan = self._readable()
        old = self._existing(scan, folder_id)
        others = [f for f in scan.folders if f is not old]
        folder = OpeningFolder(old.id, *_valid(name, set_ids, others))
        self._save((*others, folder), scan.pins)
        _log.info(
            "opening folder %r saved as %r with %d openings",
            old.name,
            folder.name,
            len(folder.set_ids),
        )
        return folder

    def rename(self, folder_id: uuid.UUID, name: str) -> OpeningFolder:
        """Rename the folder (its id, openings, pin and icon stay) and save; raises
        `FolderError` for a name that is not valid, a missing folder or a file that cannot be
        read or written."""
        scan = self._readable()
        old = self._existing(scan, folder_id)
        others = [f for f in scan.folders if f is not old]
        if (problem := name_problem(name, others)) is not None:
            raise FolderError(f"folder name {name!r}: {problem.value}")
        folder = replace(old, name=clean_name(name))
        self._save((*others, folder), scan.pins)
        _log.info("opening folder %r renamed to %r", old.name, folder.name)
        return folder

    def delete(self, folder_id: uuid.UUID) -> None:
        """Remove the folder, its pin and its icon (its openings and their progress are
        untouched) and save; raises `FolderError` if there is no such folder or the file cannot
        be read or written. An icon that cannot be deleted is only logged."""
        scan = self._readable()
        old = self._existing(scan, folder_id)
        self._save(
            (f for f in scan.folders if f is not old),
            (p for p in scan.pins if p != Pin.folder(old.id)),
        )
        _log.info("opening folder %r deleted", old.name)
        try:
            self.icon_path(old.id).unlink(missing_ok=True)
        except OSError as exc:
            _log.warning("cannot delete the icon of the deleted folder %r: %s", old.name, exc)

    # --- icons -----------------------------------------------------------------------------

    def save_icon(self, folder_id: uuid.UUID, png: bytes) -> Path:
        """Write the folder's icon (PNG bytes, made by the caller) atomically; its path. Raises
        `FolderError` if there is no such folder or the file cannot be read or written."""
        self._existing(self._readable(), folder_id)
        path = self.icon_path(folder_id)
        try:
            _write_atomically(path, png)
        except OSError as exc:
            raise FolderError(str(exc)) from exc
        _log.info("icon of opening folder %s saved", folder_id)
        return path

    def remove_icon(self, folder_id: uuid.UUID) -> None:
        """Delete the folder's icon (nothing to do without one); `FolderError` if it cannot."""
        try:
            self.icon_path(folder_id).unlink(missing_ok=True)
        except OSError as exc:
            raise FolderError(str(exc)) from exc
        _log.info("icon of opening folder %s removed", folder_id)

    # --- pins ------------------------------------------------------------------------------

    def pin(self, pin: Pin, index: int | None = None) -> tuple[Pin, ...]:
        """Pin a folder or an opening at `index` (default: last; clamped) and save; a pinned item
        stays where it is. The pins; raises `FolderError` for a folder that is not there or a
        file that cannot be read or written."""
        scan = self._readable()
        if pin.kind is PinKind.FOLDER:
            self._existing(scan, pin.id)
        if pin in scan.pins:
            return scan.pins
        pins = list(scan.pins)
        pins.insert(len(pins) if index is None else max(0, min(index, len(pins))), pin)
        self._save(scan.folders, pins)
        return tuple(pins)

    def unpin(self, pin: Pin) -> tuple[Pin, ...]:
        """Remove the pin (nothing to do if it is not pinned) and save; the pins."""
        scan = self._readable()
        if pin not in scan.pins:
            return scan.pins
        pins = tuple(p for p in scan.pins if p != pin)
        self._save(scan.folders, pins)
        return pins

    def move_pin(self, pin: Pin, index: int) -> tuple[Pin, ...]:
        """Move a pin so it is at `index` (clamped) and save; the pins. Raises `FolderError` if
        it is not pinned."""
        scan = self._readable()
        if pin not in scan.pins:
            raise FolderError(f"{pin.kind.value} {pin.id} is not pinned")
        pins = [p for p in scan.pins if p != pin]
        pins.insert(max(0, min(index, len(pins))), pin)
        if tuple(pins) != scan.pins:
            self._save(scan.folders, pins)
        return tuple(pins)

    def prune(self, openings: OpeningScan) -> FolderScan:
        """Remove the pins to folders that are not there and to openings that are not loaded
        and save if one went; the folders and pins. Opening pins are all kept when the scan
        cannot tell which openings are there: the folder could not be listed, or a file failed
        to load without a set id (it may be a pinned opening). A pinned opening whose file
        failed to load with a known set id is kept too. Saving that fails is only logged."""
        raw = self._load()
        if raw.problem is not None:
            return raw
        scan = _live(raw)
        known = openings.listed and all(p.set_id is not None for p in openings.problems)
        if known:
            present = {o.set_id for o in openings.openings}
            present |= {p.set_id for p in openings.problems if p.set_id is not None}
            pins = tuple(p for p in scan.pins if p.kind is PinKind.FOLDER or p.id in present)
            scan = replace(scan, pins=pins)
        if scan.pins != raw.pins:
            _log.info("removed %d pins to missing items", len(raw.pins) - len(scan.pins))
            try:
                self._save(scan.folders, scan.pins)
            except FolderError as exc:
                _log.warning("cannot save the pruned pins: %s", exc)
        return scan

    # --- writing ---------------------------------------------------------------------------

    def _save(self, folders: Iterable[OpeningFolder], pins: Iterable[Pin]) -> None:
        """Write the file atomically, the folders sorted by name."""
        data = openings_to_json(sorted(folders, key=_by_name), pins)
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        try:
            _write_atomically(self.path, text.encode("utf-8"))
        except OSError as exc:
            raise FolderError(str(exc)) from exc


# --- conflicts -------------------------------------------------------------------------------

Repertoire = Mapping[str, frozenset[chesscore.Move]]
"""The user's moves in an opening, by position (EPD) where the user is to move."""


def repertoire(puzzle_set: PuzzleSet, side: chesscore.Color) -> Repertoire:
    """Every position of `side` to move in the set's lines with the moves played there. A White
    line's first move counts too (it is played before the line's pre-setup position, §14.1)."""
    moves: dict[str, set[chesscore.Move]] = {}
    for puzzle in puzzle_set.puzzles:
        board, line = line_start(puzzle)
        for move in line:
            if board.turn == side:
                moves.setdefault(board.epd(), set()).add(move)
            board.push(move)
    return {position: frozenset(played) for position, played in moves.items()}


def repertoires_conflict(a: Repertoire, b: Repertoire) -> bool:
    """Whether a position of both is answered differently (by transposition too)."""
    small, large = (a, b) if len(a) <= len(b) else (b, a)
    return any(position in large and moves != large[position] for position, moves in small.items())


def conflicts(openings: Sequence[Opening]) -> dict[uuid.UUID, frozenset[uuid.UUID]]:
    """For each opening, the openings it conflicts with (only openings of the same side can)."""
    repertoires = {o.set_id: repertoire(o.puzzle_set, o.side) for o in openings}
    found: dict[uuid.UUID, set[uuid.UUID]] = {o.set_id: set() for o in openings}
    for i, a in enumerate(openings):
        for b in openings[i + 1 :]:
            if a.side == b.side and repertoires_conflict(
                repertoires[a.set_id], repertoires[b.set_id]
            ):
                found[a.set_id].add(b.set_id)
                found[b.set_id].add(a.set_id)
    return {set_id: frozenset(others) for set_id, others in found.items()}


def conflicts_with(opening: Opening, others: Iterable[Opening]) -> frozenset[uuid.UUID]:
    """The openings among `others` that conflict with `opening` (as `conflicts`, for one)."""
    mine = repertoire(opening.puzzle_set, opening.side)
    return frozenset(
        other.set_id
        for other in others
        if other.set_id != opening.set_id
        and other.side == opening.side
        and repertoires_conflict(mine, repertoire(other.puzzle_set, other.side))
    )

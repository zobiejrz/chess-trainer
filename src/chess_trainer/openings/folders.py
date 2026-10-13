"""Opening folders: named selections of openings, and which openings conflict. See SPEC.md §14.7.

A folder is a name and a list of opening set ids, kept with the others in `folders.json` in the
openings folder. Two openings *conflict* when a position where the user is to move occurs in both
and they play different moves there, so a folder never holds two answers to the same position.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import chess

from chess_trainer.openings.library import Opening
from chess_trainer.openings.training import line_start
from chess_trainer.setfile import PuzzleSet

_log = logging.getLogger(__name__)

FOLDERS_FILE = "folders.json"
"""The folders' file name, in the openings folder (§4.1)."""
FORMAT = 1
MAX_NAME_LENGTH = 100


class FolderError(Exception):
    """The folders file cannot be read or written, or a new folder is not valid."""


class NameProblem(Enum):
    EMPTY = "empty"
    TOO_LONG = "too_long"
    TAKEN = "taken"


@dataclass(frozen=True, slots=True)
class OpeningFolder:
    name: str
    set_ids: tuple[uuid.UUID, ...]
    """The openings in the folder, in the order they were chosen."""


@dataclass(frozen=True, slots=True)
class FolderScan:
    folders: tuple[OpeningFolder, ...]
    """Sorted by name (case-folded)."""
    problem: str | None = None
    """Why the file could not be read; the folders are then empty."""


def clean_name(name: str) -> str:
    """The name as stored: surrounding white space removed."""
    return name.strip()


def name_problem(name: str, folders: Iterable[OpeningFolder]) -> NameProblem | None:
    """Why `name` cannot name a new folder: empty, too long, or taken (case-insensitively)."""
    name = clean_name(name)
    if not name:
        return NameProblem.EMPTY
    if len(name) > MAX_NAME_LENGTH:
        return NameProblem.TOO_LONG
    if any(folder.name.casefold() == name.casefold() for folder in folders):
        return NameProblem.TAKEN
    return None


def _folder_from_json(data: object) -> OpeningFolder:
    if not isinstance(data, dict):
        raise ValueError("a folder must be an object")
    name, ids = data.get("name"), data.get("openings")
    if not isinstance(name, str) or not clean_name(name) or clean_name(name) != name:
        raise ValueError(f"bad folder name {name!r}")
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError(f"folder {name!r}: 'openings' must be a list of set ids")
    try:
        set_ids = tuple(uuid.UUID(i) for i in ids)
    except ValueError:
        raise ValueError(f"folder {name!r}: bad set id") from None
    if len(set(set_ids)) != len(set_ids):
        raise ValueError(f"folder {name!r}: an opening is listed twice")
    return OpeningFolder(name, set_ids)


def _by_name(folder: OpeningFolder) -> tuple[str, str]:
    return (folder.name.casefold(), folder.name)


def folders_from_json(data: object) -> tuple[OpeningFolder, ...]:
    """Parse the file's content; raises `ValueError` if it is not a valid folders file."""
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError(f"not a folders file of format {FORMAT}")
    entries = data.get("folders")
    if not isinstance(entries, list):
        raise ValueError("'folders' must be a list")
    folders: list[OpeningFolder] = []
    for entry in entries:
        folder = _folder_from_json(entry)
        if name_problem(folder.name, folders) is NameProblem.TAKEN:
            raise ValueError(f"two folders are named {folder.name!r}")
        folders.append(folder)
    return tuple(sorted(folders, key=_by_name))


def folders_to_json(folders: Iterable[OpeningFolder]) -> dict[str, object]:
    return {
        "format": FORMAT,
        "folders": [
            {"name": f.name, "openings": [str(set_id) for set_id in f.set_ids]} for f in folders
        ],
    }


def _named(name: str, folders: Iterable[OpeningFolder]) -> OpeningFolder:
    found = next((f for f in folders if f.name == name), None)
    if found is None:
        raise FolderError(f"there is no folder named {name!r}")
    return found


def _valid_folder(
    name: str, set_ids: Sequence[uuid.UUID], others: Iterable[OpeningFolder]
) -> OpeningFolder:
    """The folder as stored, or `FolderError` if its name or openings are not valid."""
    if (problem := name_problem(name, others)) is not None:
        raise FolderError(f"folder name {name!r}: {problem.value}")
    if not set_ids:
        raise FolderError("a folder needs at least one opening")
    return OpeningFolder(clean_name(name), tuple(dict.fromkeys(set_ids)))


class FolderStore:
    """The folders file (§14.7). User-editable, so anything wrong with it is a `problem`."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> FolderScan:
        """The folders; a missing file has none, a damaged one none and a problem."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return FolderScan(())
        except (OSError, UnicodeDecodeError) as exc:
            return FolderScan((), str(exc))
        try:
            return FolderScan(folders_from_json(json.loads(text)))
        except ValueError as exc:  # JSONDecodeError is a ValueError
            return FolderScan((), str(exc))

    def create(self, name: str, set_ids: Sequence[uuid.UUID]) -> OpeningFolder:
        """Add a folder and save; raises `FolderError` if the name is not valid, no opening is
        chosen, or the file cannot be read (it is then left as it is) or written."""
        folders = self._readable()
        folder = _valid_folder(name, set_ids, folders)
        self._save(sorted((*folders, folder), key=_by_name))
        _log.info("opening folder %r created with %d openings", folder.name, len(folder.set_ids))
        return folder

    def update(self, name: str, new_name: str, set_ids: Sequence[uuid.UUID]) -> OpeningFolder:
        """Rename the folder `name` and give it `set_ids`, and save; raises `FolderError` as
        `create` does, and if there is no folder `name` (any more)."""
        folders = self._readable()
        old = _named(name, folders)
        others = [f for f in folders if f is not old]
        folder = _valid_folder(new_name, set_ids, others)
        self._save(sorted((*others, folder), key=_by_name))
        _log.info(
            "opening folder %r saved as %r with %d openings",
            old.name,
            folder.name,
            len(folder.set_ids),
        )
        return folder

    def delete(self, name: str) -> None:
        """Remove the folder `name` (its openings and their progress are untouched) and save;
        raises `FolderError` if there is no such folder or the file cannot be read or written."""
        folders = self._readable()
        old = _named(name, folders)
        self._save(f for f in folders if f is not old)
        _log.info("opening folder %r deleted", old.name)

    def _readable(self) -> tuple[OpeningFolder, ...]:
        """The folders, or `FolderError` if the file cannot be read (it is never overwritten)."""
        scan = self.load()
        if scan.problem is not None:
            raise FolderError(f"{self.path.name}: {scan.problem}")
        return scan.folders

    def _save(self, folders: Iterable[OpeningFolder]) -> None:
        """Write the file atomically: a temp file (a dot file, which the scan ignores, §14.2)
        in the same directory, then `os.replace`."""
        text = json.dumps(folders_to_json(folders), indent=2, ensure_ascii=False) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(
                dir=self.path.parent, prefix=f".{self.path.name}.", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError as exc:
            raise FolderError(str(exc)) from exc


# --- conflicts -------------------------------------------------------------------------------

Repertoire = Mapping[str, frozenset[chess.Move]]
"""The user's moves in an opening, by position (EPD) where the user is to move."""


def repertoire(puzzle_set: PuzzleSet, side: chess.Color) -> Repertoire:
    """Every position of `side` to move in the set's lines with the moves played there. A White
    line's first move counts too (it is played before the line's pre-setup position, §14.1)."""
    moves: dict[str, set[chess.Move]] = {}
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

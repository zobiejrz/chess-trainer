"""Opening files: the metadata that makes a set an opening, loading, grouping by side.
See SPEC.md §14.1, §14.2 and §14.4.

An opening is an ordinary `.wpset` file whose metadata names the side the user plays. The files
are loaded by the puzzle-set library (`SetLibrary`) with the bundled openings as its bundled sets
and `check_opening` refusing a file that is not an opening, so every rule of §4.2 (problems, id
collisions, digests) applies unchanged.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from chess_trainer import chesscore
from chess_trainer.setfile import PuzzleSet, SetFileError
from chess_trainer.storage import EventStore, SetEntry, SetLibrary, SetProblem
from chess_trainer.storage.library import SET_SUFFIX
from chess_trainer.storage.set_cache import DecodedSetCache

SIDE_KEY = "opening.side"
FEN_KEY = "opening.fen"
SIDES = {"white": chesscore.WHITE, "black": chesscore.BLACK}


def read_bundled_openings() -> tuple[bytes, ...]:
    """The bundled openings' file bytes in file-name order, read through `importlib.resources`
    (§4.1, §14.2)."""
    folder = resources.files("chess_trainer.resources").joinpath("openings")
    files = sorted(
        (item for item in folder.iterdir() if item.name.lower().endswith(SET_SUFFIX)),
        key=lambda item: item.name,
    )
    return tuple(item.read_bytes() for item in files)


def opening_side(puzzle_set: PuzzleSet) -> chesscore.Color:
    """The side the user plays; raises `SetFileError` if the set is not an opening (§14.1)."""
    value = puzzle_set.metadata.get(SIDE_KEY)
    if value not in SIDES:
        raise SetFileError(f"not an opening: {SIDE_KEY!r} must be 'white' or 'black'")
    side = SIDES[value]
    for index, line in enumerate(puzzle_set.puzzles):
        if line.user_side != side:
            raise SetFileError(f"line {index + 1} is not played by {value}")
    return side


def representative_board(puzzle_set: PuzzleSet) -> chesscore.Board:
    """The card's board: `opening.fen`, else the first line after its setup move."""
    fen = puzzle_set.metadata.get(FEN_KEY)
    if fen is None:
        return puzzle_set.puzzles[0].puzzle_board()
    try:
        return chesscore.Board(fen)
    except ValueError as exc:
        raise SetFileError(f"bad {FEN_KEY}: {exc}") from None


def check_opening(puzzle_set: PuzzleSet) -> None:
    """`SetLibrary`'s `accept` check: raise `SetFileError` unless the set is an opening."""
    opening_side(puzzle_set)
    representative_board(puzzle_set)


@dataclass(frozen=True, slots=True)
class Opening:
    """A loaded opening: its set and what its card shows."""

    entry: SetEntry
    side: chesscore.Color
    fen: str
    """The representative position (§14.1)."""

    @classmethod
    def of(cls, entry: SetEntry) -> Opening:
        pset = entry.puzzle_set
        return cls(entry, opening_side(pset), representative_board(pset).fen())

    @property
    def set_id(self) -> uuid.UUID:
        return self.entry.set_id

    @property
    def name(self) -> str:
        return self.entry.name

    @property
    def puzzle_set(self) -> PuzzleSet:
        return self.entry.puzzle_set

    @property
    def bundled(self) -> bool:
        """Built into the app (no file in the openings folder; cannot be removed)."""
        return self.entry.bundled

    @property
    def line_count(self) -> int:
        return len(self.entry.puzzle_set.puzzles)

    @property
    def board(self) -> chesscore.Board:
        """The representative position (a fresh board)."""
        return chesscore.Board(self.fen)


@dataclass(frozen=True, slots=True)
class OpeningScan:
    openings: tuple[Opening, ...]
    """The bundled openings, then the folder's in file-name order."""
    problems: tuple[SetProblem, ...]
    listed: bool = True
    """Whether the openings folder could be listed; if not, there are no openings at all."""


class OpeningLibrary:
    """The bundled openings plus every opening file in `openings_dir` (§14.2)."""

    def __init__(
        self,
        openings_dir: Path,
        store: EventStore,
        *,
        bundled: Callable[[], Sequence[bytes]] | None = read_bundled_openings,
        cache: DecodedSetCache | None = None,
    ) -> None:
        """`bundled` reads the bundled openings' bytes (`None`: none); `cache` keeps decoded
        files between runs (§4.2)."""
        self._library = SetLibrary(
            openings_dir,
            store,
            bundled=bundled,
            accept=check_opening,
            allow_append=True,
            cache=cache,
        )

    @property
    def directory(self) -> Path:
        return self._library.sets_dir

    def first_seen_ms(self, set_id: uuid.UUID) -> int | None:
        """When the opening was first loaded (epoch ms); `None` if never (§14.10)."""
        return self._library.first_seen_ms(set_id)

    def bundled(self) -> tuple[Opening, ...]:
        """The bundled openings; raises `SetFileError` for a broken install."""
        return tuple(Opening.of(entry) for entry in self._library.bundled_entries())

    def scan(self) -> OpeningScan:
        """(Re)scan the folder (created if missing); never raises for a bad user file, only
        for a broken install (a bundled opening that does not load)."""
        scan = self._library.scan()
        return OpeningScan(
            tuple(Opening.of(entry) for entry in scan.sets), scan.problems, scan.listed
        )


@dataclass(frozen=True, slots=True)
class SideGroup:
    side: chesscore.Color
    openings: tuple[Opening, ...]


def sort_key(opening: Opening) -> tuple[str, str]:
    """Alphabetical by name (case-folded), then by id for a stable order."""
    return (opening.name.casefold(), str(opening.set_id))


def by_side(openings: Iterable[Opening]) -> tuple[SideGroup, ...]:
    """White's openings, then Black's, each sorted alphabetically; an empty side is left out."""
    openings = tuple(openings)
    groups = (
        SideGroup(side, tuple(sorted((o for o in openings if o.side == side), key=sort_key)))
        for side in (chesscore.WHITE, chesscore.BLACK)
    )
    return tuple(group for group in groups if group.openings)

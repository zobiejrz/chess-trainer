"""What the About dialog of an opening or an opening folder shows. See SPEC.md §14.10.

An opening's About is its set's (`storage.set_info`) plus its side, its representative FEN and
its ECO names (§15.5): the *trunk*, the deepest named position on the moves every line shares
from the initial position, and the names the lines reach. A folder's About counts its openings
and their lines and names its files. Nothing here imports Qt.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from chess_trainer import chesscore
from chess_trainer.openings.folders import FolderStore, OpeningFolder
from chess_trainer.openings.library import Opening
from chess_trainer.openings.training import line_start
from chess_trainer.setfile import PuzzleSet
from chess_trainer.storage.set_info import SetInfo, set_info

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class EcoName:
    name: str
    """"ECO Name", e.g. "C65 Ruy Lopez: Berlin Defense"."""
    lines: int
    """The lines whose deepest named position it is."""


@dataclass(frozen=True, slots=True)
class EcoInfo:
    trunk: str | None
    """The deepest name on the moves every line from the initial position shares; `None` if
    none."""
    reached: tuple[EcoName, ...]
    """Each name a line ends on (its deepest), in the order of the first line reaching it."""


@dataclass(frozen=True, slots=True)
class OpeningInfo:
    set: SetInfo
    side: chesscore.Color
    fen: str
    """The representative position (§14.1)."""
    eco: EcoInfo

    @property
    def name(self) -> str:
        return self.set.name


@dataclass(frozen=True, slots=True)
class FolderInfo:
    folder_id: uuid.UUID
    name: str
    loaded: int
    """The folder's openings that are loaded."""
    missing: int
    """The folder's openings that are not (their file is gone or does not load)."""
    white_lines: int
    black_lines: int
    icon: Path | None
    """The folder's icon file; `None` without one."""
    file: Path
    """`openings.json`."""
    directory: Path
    """The openings folder."""

    @property
    def lines(self) -> int:
        return self.white_lines + self.black_lines


def _from_initial(board: chesscore.Board) -> bool:
    """Whether a line starts at the initial position (as `line_start` compares positions)."""
    initial = chesscore.Board()
    return board.board_fen() == initial.board_fen() and board.turn == initial.turn


def eco_info(puzzle_set: PuzzleSet) -> EcoInfo:
    """The trunk and the names reached by an opening's lines. A White line's first move is
    inferred as repertoire practice does (`line_start`, §14.8); a line that does not start at
    the initial position then is left out of the trunk, but its own positions name it."""
    from chess_trainer.analysis.eco import opening_name  # the analysis package: when asked

    trunk: list[chesscore.Move] | None = None
    reached: Counter[str] = Counter()
    for puzzle in puzzle_set.puzzles:
        board, moves = line_start(puzzle)
        if (name := opening_name(board, moves)) is not None:
            reached[name] += 1
        if not _from_initial(board):
            continue
        if trunk is None:
            trunk = list(moves)
        else:
            shared = 0
            for a, b in zip(trunk, moves, strict=False):
                if a != b:
                    break
                shared += 1
            del trunk[shared:]
    trunk_name = None if trunk is None else opening_name(chesscore.Board(), trunk)
    return EcoInfo(trunk_name, tuple(EcoName(name, count) for name, count in reached.items()))


def opening_info(opening: Opening, first_seen: Callable[[uuid.UUID], int | None]) -> OpeningInfo:
    """The About of a loaded opening; `first_seen` reads `known_sets`."""
    return OpeningInfo(
        set_info(opening.entry, first_seen), opening.side, opening.fen, eco_info(opening.puzzle_set)
    )


def _icon(store: FolderStore, folder_id: uuid.UUID) -> Path | None:
    path = store.icon_path(folder_id)
    try:
        return path if path.is_file() else None
    except OSError as exc:
        _log.warning("cannot read the icon %s: %s", path, exc)
        return None


def folder_info(
    folder: OpeningFolder, openings: Sequence[Opening], store: FolderStore
) -> FolderInfo:
    """The About of a folder; `openings` are the loaded openings (all of them)."""
    loaded = {o.set_id: o for o in openings}
    held = [loaded[set_id] for set_id in folder.set_ids if set_id in loaded]
    white = sum(o.line_count for o in held if o.side == chesscore.WHITE)
    black = sum(o.line_count for o in held if o.side == chesscore.BLACK)
    return FolderInfo(
        folder.id,
        folder.name,
        len(held),
        len(folder.set_ids) - len(held),
        white,
        black,
        _icon(store, folder.id),
        store.path,
        store.directory,
    )

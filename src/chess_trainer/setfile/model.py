"""In-memory puzzle-set types. See SPEC.md §2 and §3.3, §3.4."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field

from chess_trainer import chesscore


@dataclass(frozen=True, slots=True, eq=True)
class Puzzle:
    """One puzzle: pre-setup position, the opponent's setup move, the solution line, and the
    rating and themes where the source has them.

    `position` is shared, not copied; callers must not mutate it (use `.copy()`).
    """

    position: chesscore.Board
    setup_move: chesscore.Move
    solution: tuple[chesscore.Move, ...]
    rating: int | None = None
    """Puzzle rating (e.g. Lichess's), `None` if unknown (§3.4)."""
    themes: tuple[str, ...] = ()
    """Theme names, sorted ascending and without duplicates (§3.3 `themes`)."""

    @property
    def user_side(self) -> chesscore.Color:
        """The side the user plays: the side to move after the setup move."""
        return not self.position.turn

    def puzzle_board(self) -> chesscore.Board:
        """A fresh board at the position after the setup move."""
        board = self.position.copy(stack=False)
        board.push(self.setup_move)
        return board


@dataclass(frozen=True, slots=True)
class Section:
    """A contiguous run of `count` puzzles in tier `tier_index`."""

    label: str
    tier_index: int
    count: int


@dataclass(frozen=True, slots=True)
class PuzzleSet:
    """A decoded `.wpset`. Puzzle order is meaningful and must be preserved."""

    set_id: uuid.UUID
    name: str
    tiers: tuple[str, ...]
    sections: tuple[Section, ...]
    puzzles: tuple[Puzzle, ...]
    metadata: Mapping[str, str] = field(default_factory=dict)
    version_minor: int = 0
    """Minor version as read from the file; writers always emit the current minor."""

    def section_of(self, puzzle_index: int) -> tuple[Section, int]:
        """The section containing `puzzle_index` and the 0-based index within it."""
        if not 0 <= puzzle_index < len(self.puzzles):
            raise IndexError(puzzle_index)
        start = 0
        for section in self.sections:
            if puzzle_index < start + section.count:
                return section, puzzle_index - start
            start += section.count
        raise IndexError(puzzle_index)  # unreachable for a valid set

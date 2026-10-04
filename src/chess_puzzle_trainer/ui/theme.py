"""Board theme: square and highlight colours plus the piece set. See SPEC.md §8, §9.1.

Colours are Qt colour strings: `#RRGGBB` for opaque colours, `#AARRGGBB` (alpha first, as
`QColor` parses it) for translucent overlays.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from PySide6.QtGui import QColor

from chess_puzzle_trainer.pieceset import PieceSet, PieceSetScan, bundled_piece_set
from chess_puzzle_trainer.settings import Settings


@dataclass(frozen=True, slots=True)
class BoardTheme:
    piece_set: PieceSet
    light: str = "#f0d9b5"
    dark: str = "#b58863"
    last_move: str = "#699bc700"
    selected: str = "#8014551e"
    legal_move: str = "#8014551e"
    """Legal-move dots and capture rings."""
    check: str = "#ffff0000"
    """Centre of the radial glow on a king in check."""
    wrong: str = "#a0dc2828"
    correct: str = "#a028a050"
    premove: str = "#80141e55"
    """From and to squares of a queued premove."""

    def __post_init__(self) -> None:
        for field in dataclasses.fields(self):
            value = getattr(self, field.name)
            if isinstance(value, str) and not QColor.isValidColorName(value):
                raise ValueError(f"BoardTheme.{field.name}: invalid colour {value!r}")


def default_theme() -> BoardTheme:
    """Lichess-style brown board with the bundled default piece set."""
    return BoardTheme(bundled_piece_set())


def board_theme(settings: Settings, piece_sets: PieceSetScan) -> BoardTheme:
    """The configured colours and piece set; an unavailable set falls back to the default."""
    colours = settings.board_theme
    return BoardTheme(piece_sets.resolve(settings.piece_set), colours.light, colours.dark)

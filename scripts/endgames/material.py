"""Syzygy material notation (`KRPvKR`) and the piece slots a template places."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

import chess

LETTERS = "KQRBNP"  # Syzygy order
_TYPE_OF = {
    "K": chess.KING,
    "Q": chess.QUEEN,
    "R": chess.ROOK,
    "B": chess.BISHOP,
    "N": chess.KNIGHT,
    "P": chess.PAWN,
}
_PATTERN = re.compile(r"K([QRBNP]*)vK([QRBNP]*)")
MAX_PIECES = 5


class MaterialError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Material:
    """Pieces of both sides, kings included, e.g. White `KRP` against Black `KR`."""

    white: str
    black: str

    @property
    def text(self) -> str:
        return f"{self.white}v{self.black}"

    @property
    def piece_count(self) -> int:
        return len(self.white) + len(self.black)

    @property
    def symmetric(self) -> bool:
        return self.white == self.black

    def counts(self, color: chess.Color) -> Counter[int]:
        letters = self.white if color == chess.WHITE else self.black
        return Counter(_TYPE_OF[letter] for letter in letters)

    def matches(self, board: chess.Board) -> bool:
        """True iff exactly these pieces stand on `board` (White's `white`, Black's `black`)."""
        return all(
            self.counts(color)
            == Counter(
                piece.piece_type for piece in board.piece_map().values() if piece.color == color
            )
            for color in chess.COLORS
        )


def parse_material(text: str) -> Material:
    """`KRPvKR` → Material; letters are normalised to Syzygy order (K, Q, R, B, N, P)."""
    match = _PATTERN.fullmatch(text)
    if match is None:
        raise MaterialError(f"not Syzygy material notation: {text!r}")
    sides = ["K" + "".join(sorted(group, key=LETTERS.index)) for group in match.groups()]
    material = Material(sides[0], sides[1])
    if material.piece_count > MAX_PIECES:
        raise MaterialError(f"more than {MAX_PIECES} pieces: {text!r}")
    return material


def slots_of(material: Material) -> dict[str, chess.Piece]:
    """Name every piece a placement positions: `wK`, `bR`, and `wB1`, `wB2` for twins."""
    slots: dict[str, chess.Piece] = {}
    for color in chess.COLORS:
        prefix = "w" if color == chess.WHITE else "b"
        for piece_type, count in material.counts(color).items():
            letter = chess.piece_symbol(piece_type).upper()
            for index in range(count):
                name = f"{prefix}{letter}{index + 1 if count > 1 else ''}"
                slots[name] = chess.Piece(piece_type, color)
    return slots

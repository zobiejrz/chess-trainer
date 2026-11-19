"""Board annotations: user-drawn arrows and square highlights. See SPEC.md §8 (board annotations).

Qt-free state behind `ChessBoardWidget`: drawing an arrow or highlight that is already there in
the same colour removes it; in another colour it is recoloured. Arrows are keyed by their
(from, to) squares, highlights by their square.
"""

from __future__ import annotations

from enum import Enum

from chess_trainer import chesscore


class AnnotationColor(Enum):
    """Annotation colours, picked by the modifier held while drawing (§8); brown only for
    fixed arrows (the analysis board's book, §13.12), never drawn by the user."""

    GREEN = "green"
    RED = "red"
    BLUE = "blue"
    YELLOW = "yellow"
    BROWN = "brown"


class Annotations:
    """The arrows and highlights on a board."""

    def __init__(self) -> None:
        self._arrows: dict[tuple[chesscore.Square, chesscore.Square], AnnotationColor] = {}
        self._highlights: dict[chesscore.Square, AnnotationColor] = {}

    @property
    def arrows(self) -> dict[tuple[chesscore.Square, chesscore.Square], AnnotationColor]:
        """A copy: (from, to) → colour, in drawing order."""
        return dict(self._arrows)

    @property
    def highlights(self) -> dict[chesscore.Square, AnnotationColor]:
        """A copy: square → colour."""
        return dict(self._highlights)

    def __bool__(self) -> bool:
        return bool(self._arrows or self._highlights)

    def toggle_arrow(
        self, from_square: chesscore.Square, to_square: chesscore.Square, color: AnnotationColor
    ) -> None:
        """Draw an arrow; the same arrow in the same colour is removed instead."""
        if from_square == to_square:
            raise ValueError("an arrow needs two different squares")
        _toggle(self._arrows, (from_square, to_square), color)

    def toggle_highlight(self, square: chesscore.Square, color: AnnotationColor) -> None:
        """Highlight a square; the same highlight in the same colour is removed instead."""
        _toggle(self._highlights, square, color)

    def clear(self) -> bool:
        """Remove every annotation; returns whether there was any."""
        had = bool(self)
        self._arrows.clear()
        self._highlights.clear()
        return had


def _toggle[K](items: dict[K, AnnotationColor], key: K, color: AnnotationColor) -> None:
    if items.get(key) is color:
        del items[key]
    else:
        items.pop(key, None)  # a recoloured annotation moves to the top
        items[key] = color


def is_knight_jump(from_square: chesscore.Square, to_square: chesscore.Square) -> bool:
    return bool(chesscore.BB_KNIGHT_ATTACKS[from_square] & chesscore.BB_SQUARES[to_square])


def arrow_squares(
    from_square: chesscore.Square, to_square: chesscore.Square
) -> list[chesscore.Square]:
    """The squares an arrow runs through: straight, or L-shaped for a knight jump, which
    goes along its long leg first and turns on the corner square."""
    if not is_knight_jump(from_square, to_square):
        return [from_square, to_square]
    file_step = abs(chesscore.square_file(to_square) - chesscore.square_file(from_square))
    if file_step > 1:
        corner = chesscore.square(
            chesscore.square_file(to_square), chesscore.square_rank(from_square)
        )
    else:
        corner = chesscore.square(
            chesscore.square_file(from_square), chesscore.square_rank(to_square)
        )
    return [from_square, corner, to_square]

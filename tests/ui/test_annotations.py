import pytest

from chess_trainer import chesscore
from chess_trainer.ui.annotations import (
    AnnotationColor,
    Annotations,
    arrow_squares,
    is_knight_jump,
)

GREEN, RED = AnnotationColor.GREEN, AnnotationColor.RED


def test_starts_empty() -> None:
    annotations = Annotations()
    assert not annotations
    assert annotations.arrows == {} and annotations.highlights == {}


def test_repeating_an_arrow_removes_it() -> None:
    annotations = Annotations()
    annotations.toggle_arrow(chesscore.E2, chesscore.E4, GREEN)
    assert annotations.arrows == {(chesscore.E2, chesscore.E4): GREEN}
    annotations.toggle_arrow(chesscore.E4, chesscore.E2, GREEN)  # the reverse is another arrow
    assert len(annotations.arrows) == 2
    annotations.toggle_arrow(chesscore.E2, chesscore.E4, GREEN)
    assert annotations.arrows == {(chesscore.E4, chesscore.E2): GREEN}


def test_repeating_a_highlight_removes_it() -> None:
    annotations = Annotations()
    annotations.toggle_highlight(chesscore.D5, GREEN)
    assert annotations.highlights == {chesscore.D5: GREEN}
    annotations.toggle_highlight(chesscore.D5, GREEN)
    assert not annotations


def test_other_colour_recolours() -> None:
    annotations = Annotations()
    annotations.toggle_arrow(chesscore.E2, chesscore.E4, GREEN)
    annotations.toggle_arrow(chesscore.G1, chesscore.F3, GREEN)
    annotations.toggle_arrow(chesscore.E2, chesscore.E4, RED)
    assert annotations.arrows == {
        (chesscore.G1, chesscore.F3): GREEN,
        (chesscore.E2, chesscore.E4): RED,
    }
    assert list(annotations.arrows)[-1] == (chesscore.E2, chesscore.E4)  # now drawn on top
    annotations.toggle_highlight(chesscore.D5, GREEN)
    annotations.toggle_highlight(chesscore.D5, RED)
    assert annotations.highlights == {chesscore.D5: RED}


def test_arrow_needs_two_squares() -> None:
    with pytest.raises(ValueError):
        Annotations().toggle_arrow(chesscore.E2, chesscore.E2, GREEN)


def test_clear_reports_whether_anything_was_removed() -> None:
    annotations = Annotations()
    assert not annotations.clear()
    annotations.toggle_arrow(chesscore.E2, chesscore.E4, GREEN)
    annotations.toggle_highlight(chesscore.D5, RED)
    assert annotations.clear()
    assert not annotations


def test_knight_arrows_turn_on_the_long_leg() -> None:
    assert is_knight_jump(chesscore.G1, chesscore.F3) and not is_knight_jump(
        chesscore.G1, chesscore.G3
    )
    assert arrow_squares(chesscore.G1, chesscore.F3) == [chesscore.G1, chesscore.G3, chesscore.F3]
    assert arrow_squares(chesscore.B1, chesscore.D2) == [chesscore.B1, chesscore.D1, chesscore.D2]
    assert arrow_squares(chesscore.E2, chesscore.E4) == [chesscore.E2, chesscore.E4]
    assert arrow_squares(chesscore.F1, chesscore.B5) == [chesscore.F1, chesscore.B5]

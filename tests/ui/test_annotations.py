import chess
import pytest

from chess_puzzle_trainer.ui.annotations import (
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
    annotations.toggle_arrow(chess.E2, chess.E4, GREEN)
    assert annotations.arrows == {(chess.E2, chess.E4): GREEN}
    annotations.toggle_arrow(chess.E4, chess.E2, GREEN)  # the reverse is another arrow
    assert len(annotations.arrows) == 2
    annotations.toggle_arrow(chess.E2, chess.E4, GREEN)
    assert annotations.arrows == {(chess.E4, chess.E2): GREEN}


def test_repeating_a_highlight_removes_it() -> None:
    annotations = Annotations()
    annotations.toggle_highlight(chess.D5, GREEN)
    assert annotations.highlights == {chess.D5: GREEN}
    annotations.toggle_highlight(chess.D5, GREEN)
    assert not annotations


def test_other_colour_recolours() -> None:
    annotations = Annotations()
    annotations.toggle_arrow(chess.E2, chess.E4, GREEN)
    annotations.toggle_arrow(chess.G1, chess.F3, GREEN)
    annotations.toggle_arrow(chess.E2, chess.E4, RED)
    assert annotations.arrows == {(chess.G1, chess.F3): GREEN, (chess.E2, chess.E4): RED}
    assert list(annotations.arrows)[-1] == (chess.E2, chess.E4)  # now drawn on top
    annotations.toggle_highlight(chess.D5, GREEN)
    annotations.toggle_highlight(chess.D5, RED)
    assert annotations.highlights == {chess.D5: RED}


def test_arrow_needs_two_squares() -> None:
    with pytest.raises(ValueError):
        Annotations().toggle_arrow(chess.E2, chess.E2, GREEN)


def test_clear_reports_whether_anything_was_removed() -> None:
    annotations = Annotations()
    assert not annotations.clear()
    annotations.toggle_arrow(chess.E2, chess.E4, GREEN)
    annotations.toggle_highlight(chess.D5, RED)
    assert annotations.clear()
    assert not annotations


def test_knight_arrows_turn_on_the_long_leg() -> None:
    assert is_knight_jump(chess.G1, chess.F3) and not is_knight_jump(chess.G1, chess.G3)
    assert arrow_squares(chess.G1, chess.F3) == [chess.G1, chess.G3, chess.F3]
    assert arrow_squares(chess.B1, chess.D2) == [chess.B1, chess.D1, chess.D2]
    assert arrow_squares(chess.E2, chess.E4) == [chess.E2, chess.E4]
    assert arrow_squares(chess.F1, chess.B5) == [chess.F1, chess.B5]

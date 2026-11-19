import dataclasses

import pytest
from pytestqt.qtbot import QtBot

from chess_trainer import chesscore
from chess_trainer.pieceset import ImageFormat, PieceImage, bundled_piece_set
from chess_trainer.ui.pieces import PiecePixmaps, render_problems
from chess_trainer.ui.theme import BoardTheme, default_theme


def test_default_theme(qtbot: QtBot) -> None:
    theme = default_theme()
    assert theme.piece_set.id == "cburnett"
    assert (theme.light, theme.dark) == ("#f6f5f4", "#3584e4")


def test_invalid_colour_rejected(qtbot: QtBot) -> None:
    with pytest.raises(ValueError, match=r"BoardTheme\.dark: invalid colour 'mud'"):
        BoardTheme(bundled_piece_set(), dark="mud")


def test_cburnett_renders_in_qt(qtbot: QtBot) -> None:
    assert render_problems(bundled_piece_set()) == []


def test_render_problems_reports_unreadable_png(qtbot: QtBot) -> None:
    piece_set = bundled_piece_set()
    broken = PieceImage("wK.png", ImageFormat.PNG, b"\x89PNG\r\n\x1a\n")
    piece_set = dataclasses.replace(piece_set, images={**piece_set.images, "wK": broken})
    assert render_problems(piece_set) == ["wK: Qt cannot render 'wK.png'"]
    assert render_problems(piece_set) == ["wK: Qt cannot render 'wK.png'"]  # remembered
    fixed = dataclasses.replace(piece_set, images=bundled_piece_set().images)
    assert render_problems(fixed) == []


def test_pixmaps_are_cached_per_size_and_ratio(qtbot: QtBot) -> None:
    pixmaps = PiecePixmaps(bundled_piece_set())
    knight = chesscore.Piece(chesscore.KNIGHT, chesscore.WHITE)
    small = pixmaps.pixmap(knight, 40)
    assert (small.width(), small.height()) == (40, 40)
    assert pixmaps.pixmap(knight, 40) is small
    retina = pixmaps.pixmap(knight, 40, 2.0)
    assert (retina.width(), retina.devicePixelRatio()) == (80, 2.0)
    for color in chesscore.COLORS:
        for piece_type in chesscore.PIECE_TYPES:
            image = pixmaps.pixmap(chesscore.Piece(piece_type, color), 64).toImage()
            assert any(image.pixelColor(x, 40).alpha() > 0 for x in range(64))  # not blank

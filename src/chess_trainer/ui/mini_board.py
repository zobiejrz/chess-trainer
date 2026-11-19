"""Static board thumbnails in the user's board colours and piece set. See SPEC.md §12.13.

A thumbnail is painted once into a pixmap and cached by position, size and device pixel ratio.
Changing the board theme (colours or piece set) drops the cache, so every thumbnail is painted
again in the new look. No interaction, no animation, no coordinates.
"""

from __future__ import annotations

import chess
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPixmap

from chess_trainer import chesscore
from chess_trainer._chess_bridge import board_from_native
from chess_trainer.ui.pieces import PiecePixmaps
from chess_trainer.ui.theme import BoardTheme

CORNER_RADIUS = 4.0


def theme_key(theme: BoardTheme) -> tuple[str, str, str, bool]:
    """What a thumbnail's look depends on (comparing whole piece sets would compare images)."""
    return (theme.piece_set.id, theme.light, theme.dark, theme.piece_set.bundled)


class MiniBoards:
    """Thumbnail pixmaps for one board theme."""

    def __init__(self, theme: BoardTheme) -> None:
        self._theme = theme
        self._pieces = PiecePixmaps(theme.piece_set)
        self._cache: dict[tuple[str, int, float, chess.Color], QPixmap] = {}
        self.renders = 0
        """Thumbnails painted so far (cache misses)."""

    @property
    def theme(self) -> BoardTheme:
        return self._theme

    def set_theme(self, theme: BoardTheme) -> bool:
        """Use `theme`; whether the look changed (the cached thumbnails are then dropped)."""
        if theme_key(theme) == theme_key(self._theme):
            return False
        self._theme = theme
        self._pieces = PiecePixmaps(theme.piece_set)
        self._cache.clear()
        return True

    def pixmap(
        self,
        board: chesscore.Board,
        size: int,
        device_ratio: float = 1.0,
        orientation: chess.Color = chess.WHITE,
    ) -> QPixmap:
        """`board` as a square of `size` logical pixels, `orientation` at the bottom."""
        key = (board.board_fen(), size, device_ratio, orientation)
        cached = self._cache.get(key)
        if cached is None:
            painted = board_from_native(board)  # bridge: removed by card 07a
            cached = self._cache[key] = self._render(painted, size, device_ratio, orientation)
            self.renders += 1
        return cached

    def _render(
        self, board: chess.Board, size: int, device_ratio: float, orientation: chess.Color
    ) -> QPixmap:
        pixmap = QPixmap(max(1, round(size * device_ratio)), max(1, round(size * device_ratio)))
        pixmap.setDevicePixelRatio(device_ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        square = size / 8
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, size, size), CORNER_RADIUS, CORNER_RADIUS)
        painter.setClipPath(clip)
        light, dark = QColor(self._theme.light), QColor(self._theme.dark)
        piece_size = max(1, round(square))
        for sq in chess.SQUARES:
            column = chess.square_file(sq) if orientation else 7 - chess.square_file(sq)
            row = 7 - chess.square_rank(sq) if orientation else chess.square_rank(sq)
            rect = QRectF(column * square, row * square, square, square)
            is_light = (chess.square_file(sq) + chess.square_rank(sq)) % 2 == 1
            painter.fillRect(rect, light if is_light else dark)
            piece = board.piece_at(sq)
            if piece is not None:
                image = self._pieces.pixmap(piece, piece_size, device_ratio)
                painter.drawPixmap(rect, image, QRectF(image.rect()))
        painter.end()
        return pixmap

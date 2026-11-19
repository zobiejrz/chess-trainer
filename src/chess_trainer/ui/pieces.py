"""Piece images rendered to pixmaps, cached per size. See SPEC.md §8, §9.2.

`scan_renderable` is asked again whenever the settings or the About dialog open; it scans the
folders again only when the user folder changed (a stamp of its folders' and files' names,
sizes and modification times) or the language did (the problems are translated). The bundled
sets cannot change while the app runs.
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from chess_trainer import chesscore
from chess_trainer.i18n import current_language, tr
from chess_trainer.pieceset import (
    PIECE_KEYS,
    ImageFormat,
    PieceImage,
    PieceSet,
    PieceSetProblem,
    PieceSetScan,
    piece_key,
    scan_piece_sets,
)


def _render(image: PieceImage, pixels: int) -> QImage:
    canvas = QImage(pixels, pixels, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    if image.format is ImageFormat.SVG:
        renderer = QSvgRenderer(QByteArray(image.data))
        size = renderer.viewBoxF().size()
        if size.isEmpty():
            size = renderer.defaultSize().toSizeF()
        scale = pixels / max(size.width(), size.height(), 1e-9)
        width, height = size.width() * scale, size.height() * scale
        renderer.render(painter, QRectF((pixels - width) / 2, (pixels - height) / 2, width, height))
    else:
        source = QImage.fromData(image.data)
        painter.drawImage(QRectF(0, 0, pixels, pixels), source)
    painter.end()
    return canvas


_LOADABLE: dict[tuple[ImageFormat, bytes], bool] = {}
"""Whether Qt can load an image, by format and content: rescanning (the About dialog, the
settings) asks Qt only about images it has not seen."""
_MAX_LOADABLE = 4096


def _loadable(image: PieceImage) -> bool:
    key = (image.format, image.data)
    known = _LOADABLE.get(key)
    if known is None:
        if len(_LOADABLE) >= _MAX_LOADABLE:
            _LOADABLE.clear()
        if image.format is ImageFormat.SVG:
            known = bool(QSvgRenderer(QByteArray(image.data)).isValid())
        else:
            known = not QImage.fromData(image.data).isNull()
        _LOADABLE[key] = known
    return known


def render_problems(piece_set: PieceSet) -> list[str]:
    """Keys whose image Qt cannot load (SVG Tiny 1.2 renderer / PNG reader), with reasons."""
    problems = []
    for key in PIECE_KEYS:
        image = piece_set.images[key]
        valid = _loadable(image)
        if not valid:
            problems.append(tr("settings.cannot_render", piece=key, file=image.file_name))
    return problems


type _Stamp = tuple[tuple[str, str, int, int], ...]

_SCANS: dict[Path | None, tuple[_Stamp, str, PieceSetScan]] = {}
"""The last scan per user folder, with the folder's stamp and the language it was made in."""


def _stamp(user_dir: Path | None) -> _Stamp | None:
    """Every folder and file of `user_dir` and its piece-set folders, with size and mtime;
    `None` if it cannot be read (then it is scanned every time, which reports the problem)."""
    if user_dir is None:
        return ()
    entries: list[tuple[str, str, int, int]] = []
    try:
        if not user_dir.is_dir():
            return ()
        with os.scandir(user_dir) as top:
            for entry in top:
                stat = entry.stat()
                entries.append((entry.name, "", stat.st_size, stat.st_mtime_ns))
                if entry.is_dir():
                    with os.scandir(entry.path) as files:
                        for file in files:
                            info = file.stat()
                            entries.append((entry.name, file.name, info.st_size, info.st_mtime_ns))
    except OSError:
        return None
    return tuple(sorted(entries))


def scan_renderable(user_dir: Path | None) -> PieceSetScan:
    """`scan_piece_sets(user_dir)` without the sets Qt cannot render; those become problems.

    The same scan object again while neither the user folder nor the language changed."""
    stamp, language = _stamp(user_dir), current_language().code
    known = _SCANS.get(user_dir)
    if stamp is not None and known is not None and known[:2] == (stamp, language):
        return known[2]
    scan = _scan_renderable(user_dir)
    if stamp is not None:
        _SCANS[user_dir] = (stamp, language, scan)
    return scan


def _scan_renderable(user_dir: Path | None) -> PieceSetScan:
    scan = scan_piece_sets(user_dir)
    sets: dict[str, PieceSet] = {}
    problems = list(scan.problems)
    for piece_set_id, piece_set in scan.sets.items():
        reasons = render_problems(piece_set)
        if not reasons:
            sets[piece_set_id] = piece_set
            continue
        folder = None if piece_set.bundled or user_dir is None else user_dir / piece_set_id
        problems.append(PieceSetProblem(piece_set_id, folder, "; ".join(reasons)))
    return PieceSetScan(sets, tuple(problems))


class PiecePixmaps:
    """Pixmaps for one piece set, rendered on demand and cached per size and device ratio."""

    def __init__(self, piece_set: PieceSet) -> None:
        self.piece_set = piece_set
        self._cache: dict[tuple[str, int, float], QPixmap] = {}

    def pixmap(self, piece: chesscore.Piece, size: int, device_ratio: float = 1.0) -> QPixmap:
        """`piece` filling a square of `size` logical pixels."""
        key = piece_key(piece)
        pixels = max(1, round(size * device_ratio))
        cache_key = (key, size, device_ratio)
        cached = self._cache.get(cache_key)
        if cached is None:
            if len(self._cache) >= 4 * len(PIECE_KEYS):
                self._cache.clear()  # resizing: drop stale sizes
            cached = QPixmap.fromImage(_render(self.piece_set.images[key], pixels))
            cached.setDevicePixelRatio(device_ratio)
            self._cache[cache_key] = cached
        return cached

"""Render the app icon `resources/icons/app.png` from `scripts/app_icon.png`. See SPEC.md §4.1.

The icon is original to this project (CC0-1.0, `resources/icons/LICENSE.md`): a white knight
on blue, drawn by hand. `scripts/app_icon.png` is the drawing, a full square; this script cuts
it to the rounded square of `scripts/app_icon_shape.svg` (alpha mask) and scales it. Replace
the drawing and run this script to change the icon; the app window, the About dialog and the
builds (`packaging/build.py`) pick up the PNG. Rendering uses Qt, so the output is
deterministic for a given Qt version.

    .venv/bin/python scripts/build_app_icon.py [--size 1024] [--drawing scripts/app_icon.png]
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent.parent
DRAWING_PATH = ROOT / "scripts" / "app_icon.png"
SHAPE_PATH = ROOT / "scripts" / "app_icon_shape.svg"
ICON_PATH = ROOT / "src" / "chess_trainer" / "resources" / "icons" / "app.png"
DEFAULT_SIZE = 1024


def _blank(size: int) -> QImage:
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    return image


def render_png(drawing: QImage, shape: bytes, size: int) -> QImage:
    """`drawing` scaled into a transparent `size` x `size` ARGB image and cut to `shape` (an
    SVG whose filled area is kept)."""
    if not 1 <= size <= 4096:
        raise ValueError(f"size must be in 1..4096: {size}")
    if drawing.isNull() or drawing.width() != drawing.height():
        raise ValueError("the drawing must be a square image")
    renderer = QSvgRenderer(shape)
    if not renderer.isValid():
        raise ValueError("the shape is not a valid SVG")
    image = _blank(size)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawImage(QRectF(0, 0, size, size), drawing)
    painter.end()
    mask = _blank(size)
    painter = QPainter(mask)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    painter = QPainter(image)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    painter.drawImage(0, 0, mask)
    painter.end()
    return image.convertToFormat(QImage.Format.Format_ARGB32)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--size", type=int, default=DEFAULT_SIZE, help="edge length in pixels")
    parser.add_argument("--drawing", type=Path, default=DRAWING_PATH, help="source drawing")
    parser.add_argument("--shape", type=Path, default=SHAPE_PATH, help="outline SVG")
    parser.add_argument("-o", "--output", type=Path, default=ICON_PATH)
    args = parser.parse_args(argv)
    drawing = QImage(str(args.drawing))
    image = render_png(drawing, args.shape.read_bytes(), args.size)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not image.save(str(args.output)):
        raise OSError(f"could not write {args.output}")
    print(f"wrote {args.output} ({args.size}x{args.size}, {args.output.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

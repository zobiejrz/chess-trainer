"""Render the app icon `resources/icons/app.png` from `scripts/app_icon.svg`. See SPEC.md §4.1.

The icon is original to this project (CC0-1.0, `resources/icons/LICENSE.md`): a white knight
on a blue rounded square. Edit the SVG and run this script to change it; the app window, the
About dialog and the builds (`packaging/build.py`) pick up the PNG. Rendering uses QtSvg, so
the output is deterministic for a given Qt version. QtSvg ignores `clipPath`, so the outer
group's clip path (the rounded square) is applied here as an alpha mask.

    .venv/bin/python scripts/build_app_icon.py [--size 1024] [--svg scripts/app_icon.svg]
"""

from __future__ import annotations

import argparse
import xml.etree.ElementTree as ET
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent.parent
SVG_PATH = ROOT / "scripts" / "app_icon.svg"
ICON_PATH = ROOT / "src" / "chess_trainer" / "resources" / "icons" / "app.png"
DEFAULT_SIZE = 1024
SVG_NS = "http://www.w3.org/2000/svg"


def _paint(svg: bytes, size: int) -> QImage:
    renderer = QSvgRenderer(svg)
    if not renderer.isValid():
        raise ValueError("not a valid SVG")
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    return image


def clip_mask_svg(svg: bytes) -> bytes | None:
    """An SVG filling the shapes of `svg`'s first `clipPath` in black, or `None` if it has none."""
    root = ET.fromstring(svg)
    clip = root.find(f".//{{{SVG_NS}}}clipPath")
    if clip is None:
        return None
    mask = ET.Element(f"{{{SVG_NS}}}svg", {k: v for k, v in root.attrib.items()})
    for shape in clip:
        shape.set("fill", "#000000")
        mask.append(shape)
    return ET.tostring(mask)


def render_png(svg: bytes, size: int) -> QImage:
    """`svg` rendered into a transparent `size` x `size` ARGB image."""
    if not 1 <= size <= 4096:
        raise ValueError(f"size must be in 1..4096: {size}")
    image = _paint(svg, size)
    mask_svg = clip_mask_svg(svg)
    if mask_svg is not None:
        painter = QPainter(image)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        painter.drawImage(0, 0, _paint(mask_svg, size))
        painter.end()
    return image.convertToFormat(QImage.Format.Format_ARGB32)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--size", type=int, default=DEFAULT_SIZE, help="edge length in pixels")
    parser.add_argument("--svg", type=Path, default=SVG_PATH, help="source SVG")
    parser.add_argument("-o", "--output", type=Path, default=ICON_PATH)
    args = parser.parse_args(argv)
    image = render_png(args.svg.read_bytes(), args.size)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not image.save(str(args.output)):
        raise OSError(f"could not write {args.output}")
    print(f"wrote {args.output} ({args.size}x{args.size}, {args.output.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

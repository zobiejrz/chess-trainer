"""Write the placeholder app icon: a solid green square PNG. See SPEC.md §4.1, §9.3.

The icon is original to this project (CC0-1.0, `resources/icons/LICENSE.md`). It is a
placeholder: replace `resources/icons/app.png` with any square PNG (1024 px recommended) and
the app window and the PyInstaller builds pick it up; delete this script then, or keep it for
the colour. Output is deterministic (same arguments, same bytes), using only the standard
library.

    .venv/bin/python scripts/build_app_icon.py [--size 1024] [--colour "#629924"]
"""

from __future__ import annotations

import argparse
import re
import struct
import zlib
from pathlib import Path

ICON_PATH = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "chess_puzzle_trainer"
    / "resources"
    / "icons"
    / "app.png"
)
DEFAULT_SIZE = 1024
DEFAULT_COLOUR = "#629924"
"""The app's accent green (`ui.appearance.ACCENT`)."""


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def solid_png(size: int, rgb: tuple[int, int, int]) -> bytes:
    """An opaque `size` x `size` 8-bit RGB PNG filled with `rgb`."""
    if not 1 <= size <= 4096:
        raise ValueError(f"size must be in 1..4096: {size}")
    row = b"\x00" + bytes(rgb) * size  # filter type 0 (None) per scanline
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)  # 8-bit truecolour
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(row * size, 9))
        + _chunk(b"IEND", b"")
    )


def parse_colour(text: str) -> tuple[int, int, int]:
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", text):
        raise argparse.ArgumentTypeError(f"expected #rrggbb, got {text!r}")
    value = int(text[1:], 16)
    return (value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--size", type=int, default=DEFAULT_SIZE, help="edge length in pixels")
    parser.add_argument("--colour", type=parse_colour, default=parse_colour(DEFAULT_COLOUR))
    parser.add_argument("-o", "--output", type=Path, default=ICON_PATH)
    args = parser.parse_args(argv)
    data = solid_png(args.size, args.colour)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(data)
    print(f"wrote {args.output} ({args.size}x{args.size}, {len(data):,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""The charts' text: the bundled DejaVu Sans, measured and outlined with fontTools. See SPEC.md
§13.14.

Text is laid out as Matplotlib laid it out: glyph advances plus the pair kerning of the font's
`kern` table, a line as tall as the ink of "lp" (or the text's own ink, when taller), widths
from the advances. The SVG draws each glyph as its outline (`outline`), so the text drawn is the
text measured on every platform, with no font to install or find.
"""

from __future__ import annotations

import functools
import io
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

FONT_FILES = {False: "DejaVuSans.ttf", True: "DejaVuSans-Bold.ttf"}
"""`bold` → the bundled file in `resources/fonts` (licence in its `LICENSE.md`)."""
LINE_SAMPLE = "lp"
"""Text whose ink sets the least height of a line (Matplotlib's rule)."""

_lock = threading.Lock()
"""fontTools loads glyphs lazily, and charts may be drawn in two threads (view and PDF)."""


def _number(value: float) -> str:
    """A font-unit coordinate: an integer, or a half where TrueType implies a point."""
    return f"{value:g}"


@dataclass(frozen=True, slots=True)
class Run:
    """A piece of text set at `scale` times the label's size, its baseline `rise` ems above the
    label's, `gap` ems after the previous run (superscripts: Matplotlib's mathtext)."""

    text: str
    scale: float = 1.0
    rise: float = 0.0
    gap: float = 0.0


@dataclass(frozen=True, slots=True)
class Placed:
    """One glyph of a laid-out text: its face, glyph name, and origin in points from the
    text's origin (y up), at `size` points."""

    bold: bool
    glyph: str
    x: float
    y: float
    size: float


@dataclass(frozen=True, slots=True)
class Layout:
    """A laid-out text in points: its glyphs, advance width, and the line's ascent and
    descent above and below the baseline."""

    glyphs: tuple[Placed, ...]
    width: float
    ascent: float
    descent: float

    @property
    def height(self) -> float:
        return self.ascent + self.descent


class Face:
    """One font file: its character map, advances, kerning, ink bounds and outlines, in font
    units."""

    def __init__(self, data: bytes, bold: bool) -> None:
        self.bold = bold
        self._font = TTFont(io.BytesIO(data), lazy=True)
        self.units = float(self._font["head"].unitsPerEm)
        self._cmap: dict[int, str] = self._font.getBestCmap()
        self._advances: dict[str, tuple[int, int]] = self._font["hmtx"].metrics
        self._kerning: dict[tuple[str, str], int] = {}
        if "kern" in self._font:
            for table in self._font["kern"].kernTables:
                if getattr(table, "format", None) == 0:
                    self._kerning.update(table.kernTable)
        self._glyphs = self._font.getGlyphSet()
        self._glyf = self._font["glyf"]
        self._bounds: dict[str, tuple[float, float]] = {}
        self._outlines: dict[str, str] = {}
        sample = [self.glyph(char) for char in LINE_SAMPLE]
        self.line_ascent = max(self.bounds(name)[0] for name in sample)
        self.line_descent = max(self.bounds(name)[1] for name in sample)

    def glyph(self, char: str) -> str:
        """The glyph drawn for `char` (`.notdef`, the empty box, when the font lacks it)."""
        return self._cmap.get(ord(char), ".notdef")

    def advance(self, glyph: str) -> int:
        return self._advances[glyph][0]

    def kerning(self, left: str, right: str) -> int:
        return self._kerning.get((left, right), 0)

    def bounds(self, glyph: str) -> tuple[float, float]:
        """The glyph's ink above and below the baseline (font units, never negative)."""
        found = self._bounds.get(glyph)
        if found is None:
            with _lock:
                data = self._glyf[glyph]
                if data.numberOfContours == 0:
                    found = (0.0, 0.0)
                else:
                    if not hasattr(data, "yMax"):
                        data.recalcBounds(self._glyf)
                    found = (max(0.0, float(data.yMax)), max(0.0, -float(data.yMin)))
            self._bounds[glyph] = found
        return found

    def outline(self, glyph: str) -> str:
        """The glyph's outline as SVG path data in font units, y down (empty for a space)."""
        found = self._outlines.get(glyph)
        if found is None:
            with _lock:
                pen = SVGPathPen(self._glyphs, ntos=_number)
                self._glyphs[glyph].draw(TransformPen(pen, (1, 0, 0, -1, 0, 0)))
                found = pen.getCommands()
            self._outlines[glyph] = found
        return found


@functools.cache
def face(bold: bool = False) -> Face:
    with _lock:
        data = (
            resources.files("chess_trainer.resources") / "fonts" / FONT_FILES[bold]
        ).read_bytes()
    return Face(data, bold)


def layout(runs: Sequence[Run] | str, size: float, bold: bool = False) -> Layout:
    """Lay out `runs` (or plain text) at `size` points: glyph origins, the advance width, and
    the line's ascent and descent (Matplotlib's: from the larger height and the larger descent
    of the text's ink and of "lp")."""
    if isinstance(runs, str):
        runs = (Run(runs),)
    font = face(bold)
    scale = size / font.units
    glyphs: list[Placed] = []
    x = 0.0
    ascent = descent = 0.0  # the text's own ink
    for run in runs:
        run_size = size * run.scale
        unit = run_size / font.units
        rise = run.rise * size
        x += run.gap * size
        previous: str | None = None
        for char in run.text:
            name = font.glyph(char)
            if previous is not None:
                x += font.kerning(previous, name) * unit
            glyphs.append(Placed(bold, name, x, rise, run_size))
            above, below = font.bounds(name)
            ascent = max(ascent, above * unit + rise)
            descent = max(descent, below * unit - rise)
            x += font.advance(name) * unit
            previous = name
    line_ascent, line_descent = font.line_ascent * scale, font.line_descent * scale
    height = max(ascent + descent, line_ascent + line_descent)
    descent = max(descent, line_descent)
    return Layout(tuple(glyphs), x, height - descent, descent)

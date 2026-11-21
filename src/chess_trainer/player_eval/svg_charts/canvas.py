"""SVG output for the charts. See SPEC.md §13.14.

A `Canvas` collects shapes in points (1/72 in; y down) and writes one SVG document whose bytes
depend only on what was drawn: numbers have two decimals at most (`num`), definitions are
numbered in the order of first use. Text is drawn as glyph outlines (`fonts.Face.outline`),
defined once per glyph and placed with `<use>`; each text is a group whose `aria-label` holds
it. Hatching is a `<pattern>` over the shape's colour. Nothing is clipped by the renderer
(QtSvg ignores `clipPath`): shapes are cut to the axes before they are drawn.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from xml.sax.saxutils import quoteattr

from chess_trainer.player_eval.svg_charts.fonts import Layout, Run, face, layout

HATCH_COLOR = "#ffffff"
"""Hatching stays white on every background, on the mark's own colour."""
HATCH_WIDTH = 1.0
_HATCHES = {
    # Matplotlib's density 6: lines 12 pt apart across, dots on a staggered 6 pt grid.
    "//": (
        12,
        12,
        f'<path d="M-2 2L2 -2M0 12L12 0M10 14L14 10" stroke="{HATCH_COLOR}" '
        f'stroke-width="{HATCH_WIDTH:g}" fill="none"/>',
    ),
    "..": (
        6,
        12,
        "".join(
            f'<circle cx="{x}" cy="{y}" r="1.1" fill="{HATCH_COLOR}"/>'
            for x, y in ((0, 0), (6, 0), (3, 6), (0, 12), (6, 12))
        ),
    ),
}
_HATCH_IDS = {"//": "hatch-slash", "..": "hatch-dots"}


def num(value: float) -> str:
    """A coordinate: at most two decimals, no trailing zeros, never "-0"."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _scale(value: float) -> str:
    return f"{value:.6g}"


@dataclass(frozen=True, slots=True)
class Box:
    """A rectangle in points, y down."""

    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    def union(self, other: Box | None) -> Box:
        if other is None:
            return self
        return Box(
            min(self.x0, other.x0),
            min(self.y0, other.y0),
            max(self.x1, other.x1),
            max(self.y1, other.y1),
        )

    def padded(self, pad: float) -> Box:
        return Box(self.x0 - pad, self.y0 - pad, self.x1 + pad, self.y1 + pad)

    def overlaps(self, other: Box) -> bool:
        return (
            self.x0 < other.x1 and other.x0 < self.x1 and self.y0 < other.y1 and other.y0 < self.y1
        )

    def contains(self, x: float, y: float) -> bool:
        return self.x0 < x < self.x1 and self.y0 < y < self.y1


def _attrs(**values: str | None) -> str:
    return "".join(
        f" {name.rstrip('_').replace('_', '-')}={quoteattr(value)}"
        for name, value in values.items()
        if value is not None
    )


def _paint(
    fill: str | None, stroke: str | None, width: float, opacity: float, dash: Sequence[float]
) -> str:
    return _attrs(
        fill=fill or "none",
        fill_opacity=num(opacity) if opacity != 1 else None,
        stroke=stroke if stroke and width > 0 else None,
        stroke_width=num(width) if stroke and width > 0 else None,
        stroke_dasharray=" ".join(num(d) for d in dash) if stroke and dash else None,
    )


ALIGN_X = {"left": 0.0, "center": 0.5, "right": 1.0}


class Canvas:
    """Shapes and texts, in drawing order, and the extent of what counts for the crop."""

    def __init__(self) -> None:
        self._body: list[str] = []
        self._glyphs: dict[tuple[bool, str], str | None] = {}
        """(bold, glyph name) → its definition's id (`None`: no ink, a space)."""
        self._outlines: list[str] = []
        self._hatches: list[str] = []
        self.extent: Box | None = None
        """What the saved chart must show (Matplotlib's tight bounding box)."""

    def include(self, box: Box) -> None:
        self.extent = box.union(self.extent)

    # --- shapes --------------------------------------------------------------------------

    def _hatch(self, hatch: str) -> str:
        if hatch not in self._hatches:
            self._hatches.append(hatch)
        return f"url(#{_HATCH_IDS[hatch]})"

    def path(
        self,
        data: str,
        *,
        fill: str | None = None,
        stroke: str | None = None,
        width: float = 0.0,
        hatch: str | None = None,
        opacity: float = 1.0,
        dash: Sequence[float] = (),
        cap: str = "butt",
        join: str = "round",
    ) -> None:
        """A path filled with `fill`, then `hatch`, then outlined with `stroke`."""
        line = _attrs(
            stroke_linecap=cap if stroke and cap != "butt" else None,
            stroke_linejoin=join if stroke and join != "miter" else None,
        )
        if hatch is None:
            self._body.append(
                f'<path d="{data}"{_paint(fill, stroke, width, opacity, dash)}{line}/>'
            )
            return
        if fill is not None:
            self._body.append(f'<path d="{data}"{_paint(fill, None, 0, opacity, ())}/>')
        self._body.append(f'<path d="{data}" fill="{self._hatch(hatch)}"/>')
        if stroke is not None and width > 0:
            self._body.append(f'<path d="{data}"{_paint(None, stroke, width, 1, dash)}{line}/>')

    def rect(
        self,
        box: Box,
        *,
        fill: str | None = None,
        stroke: str | None = None,
        width: float = 0.0,
        hatch: str | None = None,
        opacity: float = 1.0,
    ) -> None:
        if box.width <= 0 or box.height <= 0:
            return
        data = f"M{num(box.x0)} {num(box.y0)}H{num(box.x1)}V{num(box.y1)}H{num(box.x0)}Z"
        self.path(data, fill=fill, stroke=stroke, width=width, hatch=hatch, opacity=opacity)

    def polyline(
        self,
        points: Sequence[tuple[float, float]],
        *,
        stroke: str,
        width: float,
        dash: Sequence[float] = (),
        cap: str = "butt",
    ) -> None:
        if len(points) < 2:
            return
        data = "M" + "L".join(f"{num(x)} {num(y)}" for x, y in points)
        self.path(data, stroke=stroke, width=width, dash=dash, cap=cap)

    def circle(
        self, x: float, y: float, radius: float, *, fill: str, stroke: str, width: float
    ) -> None:
        self._body.append(
            f'<circle cx="{num(x)}" cy="{num(y)}" r="{num(radius)}"'
            f"{_paint(fill, stroke, width, 1, ())}/>"
        )

    # --- text ----------------------------------------------------------------------------

    def text(
        self,
        text: str | Sequence[Run] | Layout,
        x: float,
        y: float,
        *,
        size: float = 10.0,
        color: str,
        bold: bool = False,
        ha: str = "left",
        va: str = "baseline",
        rotation: float = 0.0,
        anchor_mode: bool = False,
        label: str | None = None,
        css: str | None = None,
        include: bool = True,
    ) -> Box:
        """Draw `text` at (x, y) aligned as Matplotlib aligns it: the box of the text (its
        advance width, and the line's ascent and descent) is rotated `rotation` degrees
        counter-clockwise, then its bounding box is aligned by `ha` and `va`; with
        `anchor_mode` it is aligned first and rotated about (x, y) (Matplotlib's
        `rotation_mode="anchor"`). Returns the rotated box's bounds."""
        laid = text if isinstance(text, Layout) else layout(text, size, bold)
        angle = math.radians(rotation)
        cos, sin = math.cos(angle), math.sin(angle)

        def turn(px: float, py: float) -> tuple[float, float]:  # y up
            return px * cos - py * sin, px * sin + py * cos

        corners = [turn(cx, cy) for cx in (0.0, laid.width) for cy in (-laid.descent, laid.ascent)]
        if anchor_mode:
            ox = -laid.width * ALIGN_X[ha]
            oy = _baseline_offset(laid, va)
            dx, dy = turn(ox, oy)
        else:
            xs = [cx for cx, _ in corners]
            ys = [cy for _, cy in corners]
            dx = -(min(xs) + (max(xs) - min(xs)) * ALIGN_X[ha])
            if rotation == 0:
                dy = _baseline_offset(laid, va)
            else:
                dy = {"top": -max(ys), "bottom": -min(ys), "baseline": 0.0}.get(
                    va, -(min(ys) + max(ys)) / 2
                )
        origin_x, origin_y = x + dx, y - dy
        bounds = Box(
            origin_x + min(cx for cx, _ in corners),
            origin_y - max(cy for _, cy in corners),
            origin_x + max(cx for cx, _ in corners),
            origin_y - min(cy for _, cy in corners),
        )
        if include:
            self.include(bounds)
        uses = []
        for glyph in laid.glyphs:
            key = (glyph.bold, glyph.glyph)
            if key not in self._glyphs:
                outline = face(glyph.bold).outline(glyph.glyph)
                ident = f"g{len(self._outlines)}" if outline else None
                self._glyphs[key] = ident
                if ident is not None:
                    self._outlines.append(f'<path id="{ident}" d="{outline}"/>')
            ident = self._glyphs[key]
            if ident is None:
                continue
            scale = _scale(glyph.size / face(glyph.bold).units)
            uses.append(
                f'<use xlink:href="#{ident}" transform="matrix({scale} 0 0 {scale} '
                f'{num(glyph.x)} {num(-glyph.y)})"/>'
            )
        spoken = label if label is not None else _plain(text)
        turned = f" rotate({num(-rotation)})" if rotation else ""
        self._body.append(
            f"<g{_attrs(aria_label=spoken, class_=css)} fill={quoteattr(color)} "
            f'transform="translate({num(origin_x)} {num(origin_y)}){turned}">'
            + "".join(uses)
            + "</g>"
        )
        return bounds

    # --- the document --------------------------------------------------------------------

    def svg(self, background: str, pad: float) -> bytes:
        """The document: everything drawn, on `background`, cropped to `extent` and `pad`."""
        box = (self.extent or Box(0, 0, 1, 1)).padded(pad)
        view = f"{num(box.x0)} {num(box.y0)} {num(box.width)} {num(box.height)}"
        defs = [self._pattern(hatch) for hatch in self._hatches] + self._outlines
        parts = [
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            f'width="{num(box.width)}pt" height="{num(box.height)}pt" viewBox="{view}">',
            f"<defs>{''.join(defs)}</defs>" if defs else "",
            f'<rect class="background" x="{num(box.x0)}" y="{num(box.y0)}" '
            f'width="{num(box.width)}" height="{num(box.height)}" fill={quoteattr(background)}/>',
            *self._body,
            "</svg>\n",
        ]
        return "\n".join(part for part in parts if part).encode("utf-8")

    @staticmethod
    def _pattern(hatch: str) -> str:
        width, height, content = _HATCHES[hatch]
        return (
            f'<pattern id="{_HATCH_IDS[hatch]}" patternUnits="userSpaceOnUse" '
            f'width="{width}" height="{height}">{content}</pattern>'
        )


def _baseline_offset(laid: Layout, va: str) -> float:
    """How far the baseline sits above (y up) the anchor for unrotated text."""
    if va == "top":
        return -laid.ascent
    if va == "bottom":
        return laid.descent
    if va == "center":
        return (laid.descent - laid.ascent) / 2
    if va == "center_baseline":
        return -laid.ascent / 2
    return 0.0


def _plain(text: str | Sequence[Run] | Layout) -> str:
    if isinstance(text, str):
        return text
    if isinstance(text, Layout):
        return ""
    return "".join(run.text for run in text)

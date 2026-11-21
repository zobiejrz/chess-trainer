"""Axes for the SVG charts: scales, ticks, legends and layout, drawn as Matplotlib drew the
report charts (its defaults, its tick locators and formatters, its tight layout). See SPEC.md
§13.14.

Sizes are in points, as Matplotlib's are; a figure is `width` by `height` inches. `Figure.svg`
lays the axes out twice, as `Figure.tight_layout` did: the decorations (tick labels, axis
labels, titles, legends) measured around the default subplot boxes give the margins and the
gap between two axes; then the chart is drawn in the boxes that leaves and cropped to what it
shows plus 0.1 in (`savefig(bbox_inches="tight")`).
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from chess_trainer.player_eval.chart_data import MUTED, PAPER, ChartStyle
from chess_trainer.player_eval.svg_charts.canvas import Box, Canvas, num
from chess_trainer.player_eval.svg_charts.fonts import Layout, Run, layout

INCH = 72.0
FONT_SIZE = 10.0
"""Matplotlib's default text size; tick labels, axis labels and legends use it."""
TITLE_SIZE = 12.0
TICK_LENGTH, TICK_WIDTH, TICK_PAD = 3.5, 0.8, 3.5
MINOR_LENGTH, MINOR_WIDTH, MINOR_PAD = 2.0, 0.6, 3.4
SPINE_WIDTH = 0.8
LABEL_PAD = 4.0
TITLE_PAD = 6.0
MARGIN = 0.05
"""Autoscaled limits leave this share of the data's range on each side."""
LAYOUT_PAD = 1.08 * FONT_SIZE
SAVE_PAD = 0.1 * INCH
SUBPLOT = (0.125, 0.11, 0.9, 0.88)
"""Matplotlib's default subplot box (left, bottom, right, top), figure fractions, y up."""
WSPACE = 0.2
DASHES = {"--": (3.7, 1.6), ":": (1.0, 1.65)}
"""Dash patterns per point of line width."""
MINUS = "\u2212"
SUBTLE = "#555555"
"""Small secondary labels (`n=` counts) on `PAPER`."""


@dataclass(frozen=True, slots=True)
class Inks:
    """The colours of a `ChartStyle`, by role: marks name a role or give a colour."""

    background: str
    text: str
    muted: str
    subtle: str

    @classmethod
    def of(cls, style: ChartStyle) -> Inks:
        """On `PAPER` the `n=` counts are darker than the notes; elsewhere both are muted."""
        if style == PAPER:
            return cls(style.background, style.text, MUTED, SUBTLE)
        return cls(style.background, style.text, style.muted, style.muted)

    def __call__(self, color: str) -> str:
        roles = {
            "background": self.background,
            "text": self.text,
            "muted": self.muted,
            "subtle": self.subtle,
        }
        return roles.get(color, color)


# --- marks -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Bar:
    """A bar from (x0, y0) to (x1, y1) in data units; its bottom is a sticky edge."""

    x0: float
    x1: float
    y0: float
    y1: float
    fill: str
    hatch: str | None = None
    edge: str | None = None
    edge_width: float = 0.0
    zorder: float = 1.0


@dataclass(frozen=True, slots=True)
class Line:
    xs: tuple[float, ...]
    ys: tuple[float, ...]
    color: str
    width: float = 1.5
    dash: str | None = None
    marker: float = 0.0
    """The diameter of round markers at the points (none at 0)."""
    zorder: float = 2.0


@dataclass(frozen=True, slots=True)
class HLine:
    """A line across the axes at `y`."""

    y: float
    color: str
    width: float
    dash: str | None = None
    zorder: float = 2.0


@dataclass(frozen=True, slots=True)
class Band:
    """The area between `lows` and `highs` (`fill_between`)."""

    xs: tuple[float, ...]
    lows: tuple[float, ...]
    highs: tuple[float, ...]
    color: str
    alpha: float
    zorder: float = 1.0


@dataclass(frozen=True, slots=True)
class ErrorBars:
    """Vertical whiskers from `lows` to `highs` at `xs`, capped `capsize` points each side."""

    xs: tuple[float, ...]
    lows: tuple[float, ...]
    highs: tuple[float, ...]
    capsize: float
    color: str = "text"
    width: float = 1.0
    zorder: float = 2.0


@dataclass(frozen=True, slots=True)
class Label:
    """Text at (x, y) in data units, `dy` points higher."""

    x: float
    y: float
    text: str
    size: float = FONT_SIZE
    ha: str = "left"
    va: str = "baseline"
    color: str = "text"
    bold: bool = False
    dy: float = 0.0
    css: str | None = None
    zorder: float = 3.0


Mark = Bar | Line | HLine | Band | ErrorBars | Label


@dataclass(frozen=True, slots=True)
class Wedge:
    size: float
    fill: str
    hatch: str | None


@dataclass(frozen=True, slots=True)
class Pie:
    """A donut (`ax.pie(…, startangle=90, wedgeprops={"width": 0.4, …})`): wedges counter-
    clockwise from the top, radius 1 in limits of ±1.25, outlined in the background."""

    wedges: tuple[Wedge, ...]
    ring: float = 0.4
    edge_width: float = 1.5


# --- legends -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Handle:
    """What a legend entry shows: a patch (`fill`, `hatch`, edge), a line (dashes and a
    marker) or a band (`fill` at `alpha`)."""

    kind: str
    color: str
    hatch: str | None = None
    edge: str | None = None
    edge_width: float = 0.0
    width: float = 1.5
    dash: str | None = None
    marker: float = 0.0
    alpha: float = 1.0


@dataclass(slots=True)
class Legend:
    entries: list[tuple[Handle, str]]
    size: float = FONT_SIZE
    loc: str = "best"
    anchor: tuple[float, float] | None = None
    """`bbox_to_anchor` as a point (axes or figure fractions, y up); else the axes' box."""
    ncol: int = 1


LEGEND_CODES = {
    "upper right": "NE",
    "upper left": "NW",
    "lower left": "SW",
    "lower right": "SE",
    "right": "E",
    "center left": "W",
    "center right": "E",
    "lower center": "S",
    "upper center": "N",
    "center": "C",
}
"""In the order `loc="best"` tries them."""


@dataclass(frozen=True, slots=True)
class _Item:
    handle: Handle
    text: Layout
    label: str
    x: float
    baseline: float


def _legend_layout(legend: Legend) -> tuple[float, float, list[_Item]]:
    """The legend's width, height and entries (offsets from its top left), as Matplotlib
    packs them: columns of entries (handle, gap, text) on shared baselines."""
    size = legend.size
    pad = 0.4 * size
    texts = [(handle, layout(label, size), label) for handle, label in legend.entries]
    count = len(texts)
    ncol = max(1, min(legend.ncol, count))
    columns, start = [], 0
    for index in range(ncol):
        length = count // ncol + (1 if index < count % ncol else 0)
        columns.append(texts[start : start + length])
        start += length
    first_ascent = max(
        max(0.7 * size, text.ascent) for column in columns for _h, text, _l in column[:1]
    )
    items: list[_Item] = []
    x = pad
    bottom = 0.0
    for column in columns:
        baseline = pad + first_ascent
        width = 0.0
        for row, (handle, text, label) in enumerate(column):
            ascent = max(0.7 * size, text.ascent)
            if row:
                baseline += 0.5 * size + ascent
            items.append(_Item(handle, text, label, x, baseline))
            baseline += text.descent
            width = max(width, 2.8 * size + text.width)
        bottom = max(bottom, baseline)
        x += width + 2.0 * size
    return x - 2.0 * size + pad, bottom + pad, items


def _anchored(code: str, width: float, height: float, parent: Box, pad: float) -> Box:
    """A box `width` by `height` placed in `parent` (shrunk by `pad`) at compass point `code`."""
    inner = Box(parent.x0 + pad, parent.y0 + pad, parent.x1 - pad, parent.y1 - pad)
    if "W" in code:
        x0 = inner.x0
    elif "E" in code:
        x0 = inner.x1 - width
    else:
        x0 = (inner.x0 + inner.x1 - width) / 2
    if "N" in code:
        y0 = inner.y0
    elif "S" in code:
        y0 = inner.y1 - height
    else:
        y0 = (inner.y0 + inner.y1 - height) / 2
    return Box(x0, y0, x0 + width, y0 + height)


def _draw_legend(canvas: Canvas, legend: Legend, box: Box, inks: Inks) -> None:
    size = legend.size
    _w, _h, items = _legend_layout(legend)
    canvas.include(box)
    for item in items:
        x, baseline = box.x0 + item.x, box.y0 + item.baseline
        handle = item.handle
        patch = Box(x, baseline - 0.7 * size, x + 2.0 * size, baseline)
        if handle.kind == "line":
            y = baseline - 0.35 * size
            canvas.polyline(
                [(patch.x0, y), (patch.x1, y)],
                stroke=inks(handle.color),
                width=handle.width,
                dash=_dashes(handle.dash, handle.width),
                cap="butt" if handle.dash else "square",
            )
            if handle.marker:
                canvas.circle(
                    (patch.x0 + patch.x1) / 2,
                    y,
                    handle.marker / 2,
                    fill=inks(handle.color),
                    stroke=inks(handle.color),
                    width=1.0,
                )
        else:
            canvas.rect(
                patch,
                fill=inks(handle.color),
                hatch=handle.hatch,
                stroke=inks(handle.edge) if handle.edge else None,
                width=handle.edge_width,
                opacity=handle.alpha,
            )
        canvas.text(
            item.text, x + 2.8 * size, baseline, color=inks.text, label=item.label, include=False
        )


def _dashes(dash: str | None, width: float) -> tuple[float, ...]:
    return tuple(d * width for d in DASHES[dash]) if dash else ()


# --- ticks -------------------------------------------------------------------------------

_STEPS = (0.1, 0.2, 0.25, 0.5, 1.0, 2.0, 2.5, 5.0, 10.0, 20.0)
"""`MaxNLocator(steps=[1, 2, 2.5, 5, 10])`, extended a decade down and one step up."""


def _edge_tolerance(step: float, offset: float) -> float:
    if offset > 0:
        return min(0.4999, max(1e-10, 10 ** (math.log10(offset / step) - 12)))
    return 1e-10


def max_n_ticks(lo: float, hi: float, nbins: int) -> list[float]:
    """Matplotlib's `MaxNLocator` (the `AutoLocator`): at most `nbins` intervals of a nice
    step covering [lo, hi], with at least two ticks inside."""
    span = hi - lo
    mean = (hi + lo) / 2
    offset = 0.0
    if abs(mean) / span >= 100:
        offset = math.copysign(10 ** math.floor(math.log10(abs(mean))), mean)
    scale = 10 ** math.floor(math.log10(span / nbins))
    low_v, high_v = lo - offset, hi - offset
    raw = (high_v - low_v) / nbins
    steps = [s * scale for s in _STEPS]
    first = next(i for i, step in enumerate(steps) if step >= raw)
    tolerance_offset = abs(offset)
    ticks: list[float] = []
    for step in reversed(steps[: first + 1]):
        best = (low_v // step) * step
        tol = _edge_tolerance(step, tolerance_offset)
        d, m = divmod(low_v - best, step)
        low = d + 1 if abs(m / step - 1) < tol else d
        d, m = divmod(high_v - best, step)
        high = d if abs(m / step) < tol else d + 1
        ticks = [n * step + best for n in range(int(low), int(high) + 1)]
        if sum(1 for t in ticks if low_v <= t <= high_v) >= 2:
            break
    return [t + offset for t in ticks]


def scalar_labels(ticks: Sequence[float]) -> list[str]:
    """Matplotlib's `ScalarFormatter`: one number of decimals for all ticks, enough to tell
    them apart, with a true minus sign (the charts' values never need its offset or
    scientific notation)."""
    if not ticks:
        return []
    span = max(ticks) - min(ticks) or max(abs(t) for t in ticks) or 1.0
    magnitude = math.floor(math.log10(span))
    decimals = max(0, 3 - magnitude)
    threshold = 1e-3 * 10**magnitude
    while decimals >= 0:
        if max(abs(t - round(t, decimals)) for t in ticks) < threshold:
            decimals -= 1
        else:
            break
    decimals += 1
    return [f"{t:.{decimals}f}".replace("-", MINUS) for t in ticks]


def _superscript(exponent: int) -> Run:
    return Run(str(exponent).replace("-", MINUS), scale=0.7, rise=0.413, gap=0.0096)


def log_ticks(
    lo: float, hi: float, space: int
) -> tuple[list[float], list[float], dict[float, list[Run]]]:
    """Matplotlib's log axis: decades (`LogLocator`) and 2…9 between them, labelled by
    `LogFormatterSciNotation` (powers of ten; with fewer than two decades in view also 2, 3, 4
    and 6 times them)."""
    low, high = math.log10(lo), math.log10(hi)
    decades = high - low
    if math.floor(high) - math.floor(math.nextafter(low, -math.inf)) > 1:
        shown = {1}
    elif decades > 0.4:
        shown = {1, 2, 3, 4, 6, 10}
    else:
        shown = set(range(1, 11))
    first, last = math.floor(low), math.ceil(high)
    count = math.floor(high) - math.ceil(low)
    stride = max(math.ceil(count / (max(2, min(space, 9)) - 1)), 1)
    majors = [10.0**k for k in range(first, last + 1) if k % stride == 0]
    minors = [c * 10.0**k for k in range(first, last + 1) for c in range(2, 10)]
    labels: dict[float, list[Run]] = {}
    for value in [*majors, *minors]:
        exponent = math.floor(math.log10(value) + 1e-9)
        coefficient = round(value / 10.0**exponent)
        if coefficient not in shown:
            continue
        if coefficient == 1:
            labels[value] = [Run("10"), _superscript(exponent)]
        else:
            labels[value] = [
                Run(f"{coefficient:g}"),
                Run("\u00d7", gap=0.1949),
                Run("10", gap=0.1949),
                _superscript(exponent),
            ]
    return majors, minors, labels


_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
_DATE_FREQS: tuple[tuple[str, float, int, tuple[int, ...]], ...] = (
    # (frequency, unit in days, most ticks, intervals): AutoDateLocator's defaults
    (
        "year",
        365.0,
        11,
        (1, 2, 4, 5, 10, 20, 40, 50, 100, 200, 400, 500, 1000, 2000, 4000, 5000, 10000),
    ),
    ("month", 30.0, 12, (1, 2, 3, 4, 6)),
    ("day", 1.0, 11, (1, 2, 4, 7, 14)),  # 4, not 3: no ticks on the 31st and the 1st
    ("hour", 1 / 24, 12, (1, 2, 3, 4, 6, 12)),
    ("minute", 1 / 1440, 11, (1, 5, 10, 15, 30)),
    ("second", 1 / 86400, 11, (1, 5, 10, 15, 30)),
)
_MICROSECOND_INTERVALS = (
    *(1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000),
    *(10000, 20000, 50000, 100000, 200000, 500000, 1000000),
)
_MIN_DATE_TICKS = 5


def _day(value: float) -> dt.datetime:
    return _EPOCH + dt.timedelta(days=value)


def _days(moment: dt.datetime) -> float:
    return (moment - _EPOCH) / dt.timedelta(days=1)


def date_ticks(lo: float, hi: float) -> tuple[list[float], list[str]]:
    """Matplotlib's `AutoDateLocator` and `AutoDateFormatter` (UTC) on an axis of days since
    1970: the coarsest frequency with at least 5 ticks, its first interval with at most the
    frequency's most ticks, at round values (1st of the month, midnight …)."""
    start, stop = _day(lo), _day(hi)
    span = stop - start
    months = (stop.year - start.year) * 12 + stop.month - start.month
    if (stop.day, stop.time()) < (start.day, start.time()):
        months -= 1
    hours = span.days * 24 + span.seconds // 3600
    counts = {
        "year": months // 12,
        "month": months,
        "day": span.days,
        "hour": hours,
        "minute": hours * 60 + span.seconds % 3600 // 60,
        "second": math.floor(span.total_seconds()),
    }
    freq, interval = "", 1
    for name, _unit, most, intervals in _DATE_FREQS:
        if counts[name] < _MIN_DATE_TICKS:
            continue
        freq = name
        interval = next((i for i in intervals if counts[name] <= i * (most - 1)), intervals[-1])
        break
    if not freq:
        return _microsecond_ticks(lo, hi, span)
    moments = _date_moments(freq, interval, start, stop)
    fields = {
        "year": "{0.year:04d}",
        "month": "{0.year:04d}-{0.month:02d}",
        "day": "{0.year:04d}-{0.month:02d}-{0.day:02d}",
        "hour": "{0.month:02d}-{0.day:02d} {0.hour:02d}",
        "minute": "{0.day:02d} {0.hour:02d}:{0.minute:02d}",
        "second": "{0.hour:02d}:{0.minute:02d}:{0.second:02d}",
    }
    return [_days(m) for m in moments], [fields[freq].format(m) for m in moments]


def _microsecond_ticks(lo: float, hi: float, span: dt.timedelta) -> tuple[list[float], list[str]]:
    """Matplotlib's `MicrosecondLocator`, for less than five seconds: multiples of a step."""
    micros = math.floor(span.total_seconds() * 1e6)
    step = next((i for i in _MICROSECOND_INTERVALS if micros <= i * 7), _MICROSECOND_INTERVALS[-1])
    per_day = 86_400e6
    first, last = math.ceil(lo * per_day / step), math.floor(hi * per_day / step)
    values = [n * step / per_day for n in range(first, last + 1)][:1000]
    labels = [f"{m.minute:02d}:{m.second:02d}.{m.microsecond:06d}" for m in map(_day, values)]
    return values, labels


def _date_moments(
    freq: str, interval: int, start: dt.datetime, stop: dt.datetime
) -> list[dt.datetime]:
    if freq == "year":
        year = start.year - start.year % interval
        found = []
        while year <= stop.year:
            moment = dt.datetime(year, 1, 1, tzinfo=dt.UTC)
            if start <= moment <= stop:
                found.append(moment)
            year += interval
        return found
    if freq == "month":
        allowed = set(range(1, 13)[::interval])
        moment = dt.datetime(start.year, start.month, 1, tzinfo=dt.UTC)
        found = []
        while moment <= stop:
            if moment >= start and moment.month in allowed:
                found.append(moment)
            moment = dt.datetime(
                moment.year + moment.month // 12, moment.month % 12 + 1, 1, tzinfo=dt.UTC
            )
        return found
    step, attribute, allowed_values = {
        "day": (dt.timedelta(days=1), "day", range(1, 32)),
        "hour": (dt.timedelta(hours=1), "hour", range(0, 24)),
        "minute": (dt.timedelta(minutes=1), "minute", range(0, 60)),
        "second": (dt.timedelta(seconds=1), "second", range(0, 60)),
    }[freq]
    allowed = set(allowed_values[::interval])
    if freq == "day" and interval == 7:
        allowed = {1, 8, 15, 22}
    elif freq == "day" and interval == 14:
        allowed = {1, 15}
    floor = {
        "day": start.replace(hour=0, minute=0, second=0, microsecond=0),
        "hour": start.replace(minute=0, second=0, microsecond=0),
        "minute": start.replace(second=0, microsecond=0),
        "second": start.replace(microsecond=0),
    }[freq]
    found = []
    moment = floor
    while moment <= stop and len(found) < 1000:
        if moment >= start and getattr(moment, attribute) in allowed:
            found.append(moment)
        moment += step
    return found


# --- axes --------------------------------------------------------------------------------


@dataclass(slots=True)
class Axis:
    scale: str = "linear"
    """"linear", "log" or "date" (days since 1970, UTC)."""
    limits: tuple[float, float] | None = None
    ticks: Sequence[float] | None = None
    labels: Sequence[str] | None = None
    label_size: float = FONT_SIZE
    rotation: float = 0.0
    ha: str = "center"
    title: str | None = None


@dataclass(frozen=True, slots=True)
class _Tick:
    value: float
    label: str | Sequence[Run]
    minor: bool = False


def _nonsingular(lo: float, hi: float) -> tuple[float, float]:
    if hi - lo <= max(abs(lo), abs(hi)) * 1e-15:
        if lo == hi == 0:
            return -0.05, 0.05
        return lo - 0.05 * abs(lo), hi + 0.05 * abs(hi)
    return lo, hi


@dataclass(slots=True)
class Axes:
    x: Axis = field(default_factory=Axis)
    y: Axis = field(default_factory=Axis)
    marks: list[Mark] = field(default_factory=list)
    title: str | None = None
    legend: Legend | None = None
    frame: bool = True
    """Spines, ticks and axis labels (`ax.axis("off")` clears it)."""
    tidy: bool = False
    """No top and right spines."""
    note: str | None = None
    """Text in the middle of an empty chart."""
    pie: Pie | None = None
    _lines: list[list[tuple[float, float]]] = field(default_factory=list, repr=False)
    """Where the drawn lines run and the drawn bars and texts are, for `loc="best"`."""
    _boxes: list[Box] = field(default_factory=list, repr=False)

    def add(self, *marks: Mark) -> None:
        self.marks.extend(marks)

    # --- limits ------------------------------------------------------------------------

    def _extent(self, horizontal: bool) -> tuple[float, float, list[float]] | None:
        values: list[float] = []
        sticky: list[float] = []
        for mark in self.marks:
            if isinstance(mark, Bar):
                values += [mark.x0, mark.x1] if horizontal else [mark.y0, mark.y1]
                if not horizontal:
                    sticky.append(mark.y0)
            elif isinstance(mark, Line):
                values += mark.xs if horizontal else mark.ys
            elif isinstance(mark, HLine) and not horizontal:
                values.append(mark.y)
            elif isinstance(mark, Band | ErrorBars):
                values += mark.xs if horizontal else [*mark.lows, *mark.highs]
        if not values:
            return None
        return min(values), max(values), sticky

    def limits(self, horizontal: bool) -> tuple[float, float]:
        axis = self.x if horizontal else self.y
        if axis.limits is not None:
            return axis.limits
        found = self._extent(horizontal)
        if found is None:
            low, high = 0.0, 1.0
            if axis.ticks:
                low, high = min(low, *axis.ticks), max(high, *axis.ticks)
            return low, high
        low, high, sticky = found
        if axis.scale == "date" and high - low < 1e-6:
            return low - 730.0, high + 730.0
        low, high = _nonsingular(low, high)
        delta = (high - low) * MARGIN
        new_low, new_high = low - delta, high + delta
        tolerance = 1e-5 * max(abs(low), abs(high), high - low)  # the margin stops at a sticky edge
        below = [s for s in sticky if s < low + tolerance]
        above = [s for s in sticky if s > high - tolerance]
        if below:
            new_low = max(new_low, max(below))
        if above:
            new_high = min(new_high, min(above))
        return new_low, new_high

    # --- ticks -------------------------------------------------------------------------

    def _ticks(self, horizontal: bool, length: float, limits: tuple[float, float]) -> list[_Tick]:
        axis = self.x if horizontal else self.y
        lo, hi = limits
        tolerance = (hi - lo) * 1e-10

        def inside(value: float) -> bool:
            return lo - tolerance <= value <= hi + tolerance

        if axis.ticks is not None:
            labels = axis.labels if axis.labels is not None else scalar_labels(axis.ticks)
            return [_Tick(v, t) for v, t in zip(axis.ticks, labels, strict=True) if inside(v)]
        space = int(length // (FONT_SIZE * (3 if horizontal else 2)))
        if axis.scale == "date":
            values, texts = date_ticks(lo, hi)
            return [_Tick(v, t) for v, t in zip(values, texts, strict=True) if inside(v)]
        if axis.scale == "log":
            majors, minors, runs = log_ticks(lo, hi, space)
            log_lo, log_hi = math.log10(lo), math.log10(hi)
            near = (log_hi - log_lo) * 1e-10

            def in_log(value: float) -> bool:
                return log_lo - near <= math.log10(value) <= log_hi + near

            return [_Tick(v, runs.get(v, ""), False) for v in majors if in_log(v)] + [
                _Tick(v, runs.get(v, ""), True) for v in minors if in_log(v)
            ]
        values = max_n_ticks(lo, hi, max(1, min(space, 9)))
        return [
            _Tick(v, t) for v, t in zip(values, scalar_labels(values), strict=True) if inside(v)
        ]

    # --- drawing -----------------------------------------------------------------------

    def draw(self, canvas: Canvas, cell: Box, inks: Inks) -> Box:
        """Draw in `cell`; return what the axes show (Matplotlib's tight bounding box)."""
        outer, canvas.extent = canvas.extent, None
        self._lines, self._boxes = [], []
        if self.pie is not None:
            side = min(cell.width, cell.height)
            x0 = (cell.x0 + cell.x1 - side) / 2
            y0 = (cell.y0 + cell.y1 - side) / 2
            box = Box(x0, y0, x0 + side, y0 + side)
            canvas.include(box)
            self._draw_pie(canvas, box, inks)
        else:
            box = cell
            canvas.include(box)
            if self.frame:
                self._draw_frame(canvas, box, inks)
            elif self.note is not None:
                canvas.text(
                    self.note,
                    (box.x0 + box.x1) / 2,
                    (box.y0 + box.y1) / 2,
                    color=inks.muted,
                    ha="center",
                    va="center",
                )
        if self.title is not None:
            canvas.text(
                self.title,
                (box.x0 + box.x1) / 2,
                box.y0 - TITLE_PAD,
                size=TITLE_SIZE,
                bold=True,
                color=inks.text,
                ha="center",
            )
        if self.legend is not None:
            self._place_legend(canvas, box, inks)
        tight = canvas.extent or box
        canvas.extent = tight.union(outer)
        return tight

    def _draw_frame(self, canvas: Canvas, box: Box, inks: Inks) -> None:
        xlim, ylim = self.limits(True), self.limits(False)
        X, Y = (
            _mapper(box.x0, box.width, xlim, self.x.scale),
            _mapper(box.y1, -box.height, ylim, self.y.scale),
        )
        marks = sorted(enumerate(self.marks), key=lambda pair: (pair[1].zorder, pair[0]))
        drawn_axis = drawn_spines = False
        for _index, mark in marks:
            if not drawn_axis and mark.zorder > 1.5:
                self._draw_axis(canvas, box, xlim, ylim, X, Y, inks)
                drawn_axis = True
            if not drawn_spines and mark.zorder > 2.5:
                self._draw_spines(canvas, box, inks)
                drawn_spines = True
            self._draw_mark(canvas, mark, box, X, Y, inks)
        if not drawn_axis:
            self._draw_axis(canvas, box, xlim, ylim, X, Y, inks)
        if not drawn_spines:
            self._draw_spines(canvas, box, inks)

    def _draw_axis(
        self,
        canvas: Canvas,
        box: Box,
        xlim: tuple[float, float],
        ylim: tuple[float, float],
        X: Callable[[float], float],
        Y: Callable[[float], float],
        inks: Inks,
    ) -> None:
        x_ticks = self._ticks(True, box.width, xlim)
        y_ticks = self._ticks(False, box.height, ylim)
        for minor in (False, True):
            marks = [
                f"M{num(X(t.value))} {num(box.y1)}v{num(TICK_LENGTH)}"
                for t in x_ticks
                if t.minor == minor
            ]
            length = MINOR_LENGTH if minor else TICK_LENGTH
            marks += [
                f"M{num(box.x0)} {num(Y(t.value))}h{num(-length)}"
                for t in y_ticks
                if t.minor == minor
            ]
            if marks:
                canvas.path(
                    "".join(marks), stroke=inks.text, width=MINOR_WIDTH if minor else TICK_WIDTH
                )
        below = box.y1
        for tick in x_ticks:
            if tick.label:
                bounds = canvas.text(
                    tick.label,
                    X(tick.value),
                    box.y1 + TICK_LENGTH + TICK_PAD,
                    size=self.x.label_size,
                    color=inks.text,
                    ha=self.x.ha,
                    va="top",
                    rotation=self.x.rotation,
                )
                below = max(below, bounds.y1)
        left = box.x0
        for tick in y_ticks:
            if tick.label:
                gap = (MINOR_LENGTH + MINOR_PAD) if tick.minor else (TICK_LENGTH + TICK_PAD)
                bounds = canvas.text(
                    tick.label,
                    box.x0 - gap,
                    Y(tick.value),
                    size=self.y.label_size,
                    color=inks.text,
                    ha="right",
                    va="center_baseline",
                )
                left = min(left, bounds.x0)
        if self.x.title is not None:
            canvas.text(
                self.x.title,
                (box.x0 + box.x1) / 2,
                below + LABEL_PAD,
                color=inks.text,
                ha="center",
                va="top",
            )
        if self.y.title is not None:
            canvas.text(
                self.y.title,
                left - LABEL_PAD,
                (box.y0 + box.y1) / 2,
                color=inks.text,
                ha="center",
                va="bottom",
                rotation=90,
                anchor_mode=True,
            )

    def _draw_spines(self, canvas: Canvas, box: Box, inks: Inks) -> None:
        sides = [
            (box.x0, box.y1, box.x0, box.y0),
            (box.x0, box.y1, box.x1, box.y1),
        ]
        if not self.tidy:
            sides += [(box.x1, box.y1, box.x1, box.y0), (box.x0, box.y0, box.x1, box.y0)]
        data = "".join(f"M{num(a)} {num(b)}L{num(c)} {num(d)}" for a, b, c, d in sides)
        canvas.path(data, stroke=inks.text, width=SPINE_WIDTH, cap="square")

    def _draw_mark(
        self,
        canvas: Canvas,
        mark: Mark,
        box: Box,
        X: Callable[[float], float],
        Y: Callable[[float], float],
        inks: Inks,
    ) -> None:
        if isinstance(mark, Bar):
            left, right = sorted((X(mark.x0), X(mark.x1)))
            top, bottom = sorted((Y(mark.y1), Y(mark.y0)))
            shape = Box(
                max(left, box.x0), max(top, box.y0), min(right, box.x1), min(bottom, box.y1)
            )
            canvas.rect(
                shape,
                fill=inks(mark.fill),
                hatch=mark.hatch,
                stroke=inks(mark.edge) if mark.edge else None,
                width=mark.edge_width,
            )
            self._boxes.append(Box(left, top, right, bottom))
        elif isinstance(mark, Line):
            points = [(X(x), Y(y)) for x, y in zip(mark.xs, mark.ys, strict=True)]
            canvas.polyline(
                points,
                stroke=inks(mark.color),
                width=mark.width,
                dash=_dashes(mark.dash, mark.width),
                cap="butt" if mark.dash else "square",
            )
            if mark.marker:
                color = inks(mark.color)
                for px, py in points:
                    canvas.circle(px, py, mark.marker / 2, fill=color, stroke=color, width=1.0)
            self._lines.append(points)
        elif isinstance(mark, HLine):
            y = Y(mark.y)
            points = [(box.x0, y), (box.x1, y)]
            canvas.polyline(
                points,
                stroke=inks(mark.color),
                width=mark.width,
                dash=_dashes(mark.dash, mark.width),
                cap="butt" if mark.dash else "square",
            )
            self._lines.append(points)
        elif isinstance(mark, Band):
            lows = [(X(x), Y(y)) for x, y in zip(mark.xs, mark.lows, strict=True)]
            highs = [(X(x), Y(y)) for x, y in zip(mark.xs, mark.highs, strict=True)]
            outline = [highs[0], *lows, highs[-1], *reversed(highs)]
            data = (
                "M" + "L".join(f"{num(px)} {num(py)}" for px, py in [*lows, *reversed(highs)]) + "Z"
            )
            canvas.path(data, fill=inks(mark.color), opacity=mark.alpha)
            self._lines.append(outline)
        elif isinstance(mark, ErrorBars):
            segments = []
            for x, low, high in zip(mark.xs, mark.lows, mark.highs, strict=True):
                px, top, bottom = X(x), Y(high), Y(low)
                segments.append(f"M{num(px)} {num(min(bottom, box.y1))}V{num(max(top, box.y0))}")
                for py in (bottom, top):
                    if box.y0 - 0.01 <= py <= box.y1 + 0.01:  # a cap outside the axes is cut
                        segments.append(
                            f"M{num(px - mark.capsize)} {num(py)}h{num(2 * mark.capsize)}"
                        )
            canvas.path("".join(segments), stroke=inks(mark.color), width=mark.width)
        elif isinstance(mark, Label):
            bounds = canvas.text(
                mark.text,
                X(mark.x),
                Y(mark.y) - mark.dy,
                size=mark.size,
                color=inks(mark.color),
                bold=mark.bold,
                ha=mark.ha,
                va=mark.va,
                css=mark.css,
            )
            self._boxes.append(bounds)

    def _draw_pie(self, canvas: Canvas, box: Box, inks: Inks) -> None:
        assert self.pie is not None
        pie = self.pie
        radius = box.width / 2.5
        cx, cy = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2
        inner = radius * (1 - pie.ring)
        total = sum(w.size for w in pie.wedges)
        angle = 90.0
        for wedge in pie.wedges:
            sweep = 360.0 * wedge.size / total
            canvas.path(
                _ring_sector(cx, cy, radius, inner, angle, angle + sweep),
                fill=wedge.fill,
                hatch=wedge.hatch,
                stroke=inks.background,
                width=pie.edge_width,
                join="miter",
            )
            angle += sweep

    def _place_legend(self, canvas: Canvas, box: Box, inks: Inks) -> None:
        legend = self.legend
        assert legend is not None
        width, height, _items = _legend_layout(legend)
        pad = 0.5 * legend.size
        if legend.anchor is not None:
            ax, ay = legend.anchor
            px, py = box.x0 + ax * box.width, box.y1 - ay * box.height
            parent = Box(px, py, px, py)
        else:
            parent = box
        if legend.loc == "best":
            placed = self._best(width, height, parent, pad)
        else:
            placed = _anchored(LEGEND_CODES[legend.loc], width, height, parent, pad)
        _draw_legend(canvas, legend, placed, inks)

    def _best(self, width: float, height: float, parent: Box, pad: float) -> Box:
        """Matplotlib's `loc="best"`: the first place, in `LEGEND_CODES` order, that covers
        the fewest line points, bars, texts and line segments."""
        best: tuple[int, int, Box] | None = None
        for order, code in enumerate(LEGEND_CODES.values()):
            candidate = _anchored(code, width, height, parent, pad)
            badness = sum(
                sum(1 for px, py in points if candidate.contains(px, py)) for points in self._lines
            )
            badness += sum(1 for other in self._boxes if candidate.overlaps(other))
            badness += sum(1 for points in self._lines if _crosses(points, candidate))
            if best is None or (badness, order) < best[:2]:
                best = (badness, order, candidate)
            if badness == 0:
                break
        assert best is not None
        return best[2]


def _crosses(points: Sequence[tuple[float, float]], box: Box) -> bool:
    """Whether a segment of the polyline touches the box (Matplotlib's separating-axis test)."""
    cx, cy = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2
    w, h = box.width, box.height
    for (x1, y1), (x2, y2) in itertools.pairwise(points):
        if (
            abs(x1 + x2 - 2 * cx) < abs(x1 - x2) + w
            and abs(y1 + y2 - 2 * cy) < abs(y1 - y2) + h
            and 2 * abs((x1 - cx) * (y1 - y2) - (y1 - cy) * (x1 - x2))
            < w * abs(y1 - y2) + h * abs(x1 - x2)
        ):
            return True
    return False


def _mapper(
    origin: float, extent: float, limits: tuple[float, float], scale: str
) -> Callable[[float], float]:
    lo, hi = limits
    if scale == "log":
        log_lo, log_span = math.log10(lo), math.log10(hi) - math.log10(lo)

        def to_log(value: float) -> float:
            if value <= 0:
                return origin - math.copysign(1e6, extent)
            return origin + (math.log10(value) - log_lo) / log_span * extent

        return to_log

    def to_linear(value: float) -> float:
        return origin + (value - lo) / (hi - lo) * extent

    return to_linear


def _ring_sector(cx: float, cy: float, outer: float, inner: float, start: float, end: float) -> str:
    """A donut wedge from `start` to `end` degrees, counter-clockwise from the +x axis."""
    if end - start >= 359.999:
        half = start + 180
        return _ring_sector(cx, cy, outer, inner, start, half) + _ring_sector(
            cx, cy, outer, inner, half, end
        )

    def at(angle: float, radius: float) -> str:
        theta = math.radians(angle)
        return f"{num(cx + radius * math.cos(theta))} {num(cy - radius * math.sin(theta))}"

    large = 1 if end - start > 180 else 0
    return (
        f"M{at(start, outer)}A{num(outer)} {num(outer)} 0 {large} 0 {at(end, outer)}"
        f"L{at(end, inner)}A{num(inner)} {num(inner)} 0 {large} 1 {at(start, inner)}Z"
    )


# --- figures -----------------------------------------------------------------------------


@dataclass(slots=True)
class Figure:
    """`cols` axes side by side on a figure `width` by `height` inches."""

    width: float
    height: float
    cols: int = 1
    axes: list[Axes] = field(default_factory=list)
    legend: Legend | None = None
    """A figure legend, anchored in figure fractions."""
    rect: tuple[float, float, float, float] | None = None
    """`tight_layout(rect=…)`: the share of the figure (left, bottom, right, top) the axes
    and their decorations fill."""
    bottom: float = SUBPLOT[1]
    """The default subplot box's bottom (`autofmt_xdate` raises it to 0.2)."""

    def __post_init__(self) -> None:
        if not self.axes:
            self.axes = [Axes() for _ in range(self.cols)]

    def svg(self, style: ChartStyle) -> bytes:
        inks = Inks.of(style)
        width, height = self.width * INCH, self.height * INCH
        left, _bottom, right, top = SUBPLOT
        cells = self._cells(
            left * width, (1 - top) * height, right * width, (1 - self.bottom) * height, WSPACE
        )
        tights = [ax.draw(Canvas(), cell, inks) for ax, cell in zip(self.axes, cells, strict=True)]
        cells = self._tight(cells, tights)
        canvas = Canvas()
        for ax, cell in zip(self.axes, cells, strict=True):
            ax.draw(canvas, cell, inks)
        if self.legend is not None:
            legend = self.legend
            w, h, _items = _legend_layout(legend)
            ax_, ay = legend.anchor or (0.5, 0.5)
            point = Box(ax_ * width, (1 - ay) * height, ax_ * width, (1 - ay) * height)
            placed = _anchored(LEGEND_CODES[legend.loc], w, h, point, 0.5 * legend.size)
            _draw_legend(canvas, legend, placed, inks)
        return canvas.svg(inks.background, SAVE_PAD)

    def _cells(self, x0: float, y0: float, x1: float, y1: float, wspace: float) -> list[Box]:
        cell = (x1 - x0) / (self.cols + wspace * (self.cols - 1))
        gap = wspace * cell
        return [
            Box(x0 + i * (cell + gap), y0, x0 + i * (cell + gap) + cell, y1)
            for i in range(self.cols)
        ]

    def _tight(self, cells: list[Box], tights: list[Box]) -> list[Box]:
        """Matplotlib's `tight_layout`: margins and the gap between axes from the decorations
        around the first boxes, so they fit with `LAYOUT_PAD` to spare."""
        width, height = self.width * INCH, self.height * INCH
        lefts = [c.x0 - t.x0 for c, t in zip(cells, tights, strict=True)]
        rights = [t.x1 - c.x1 for c, t in zip(cells, tights, strict=True)]
        left = max(lefts[0], 0) + LAYOUT_PAD
        right = max(rights[-1], 0) + LAYOUT_PAD
        top = max(max(c.y0 - t.y0 for c, t in zip(cells, tights, strict=True)), 0) + LAYOUT_PAD
        bottom = max(max(t.y1 - c.y1 for c, t in zip(cells, tights, strict=True)), 0) + LAYOUT_PAD
        if self.rect is not None:
            r_left, r_bottom, r_right, r_top = self.rect
            left += r_left * width
            bottom += r_bottom * height
            right += (1 - r_right) * width
            top += (1 - r_top) * height
        gap = 0.0
        if self.cols > 1:
            gap = max(rights[i] + lefts[i + 1] for i in range(self.cols - 1)) + LAYOUT_PAD
        cell = (width - left - right - gap * (self.cols - 1)) / self.cols
        return [
            Box(left + i * (cell + gap), top, left + i * (cell + gap) + cell, height - bottom)
            for i in range(self.cols)
        ]

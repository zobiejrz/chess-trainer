"""The report charts as SVG, drawn from the report JSON's sections alone. See SPEC.md §13.14.

Bar, line, stacked and donut charts with hatches and confidence whiskers; each function takes
a report section (§13.9, §13.10) and returns the bytes of an SVG document. The design is the
one the charts had when Matplotlib drew them: the same figure sizes, colours, hatching,
whiskers, log axis, date axis, legends, titles and empty states. Every label goes through
`tr()`, so a chart is drawn in the current language. A `ChartStyle` sets the background and
the neutral inks (titles, labels, axes, whiskers; notes and `n=` counts muted) so a chart sits
on the app's own background; labels on coloured marks stay black, hatching white. The default,
`PAPER`, is black on white. No Qt: charts can be drawn in a worker thread.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from chess_trainer.i18n import tr, tr_key
from chess_trainer.i18n.catalog import WEEKDAY_KEYS
from chess_trainer.player_eval.chart_data import (
    CHART_SECTIONS,
    PAPER,
    ChartStyle,
    Section,
    all_time_peak,
    peak_rating,
)
from chess_trainer.player_eval.svg_charts.plot import (
    Axes,
    Band,
    Bar,
    ErrorBars,
    Figure,
    Handle,
    HLine,
    Label,
    Legend,
    Line,
    Pie,
    Wedge,
)

__all__ = [
    "CHARTS",
    "PAPER",
    "ChartStyle",
    "advantage_chart",
    "all_time_peak",
    "iter_charts",
    "mistakes_chart",
    "peak_fits",
    "peak_rating",
    "rating_trend_chart",
    "render_charts",
    "schedule_chart",
    "tactic_chart",
    "termination_chart",
    "time_management_chart",
]

OUTCOME_COLORS = {"win": "#2e7d32", "loss": "#c62828", "draw": "#9e9e9e"}
OUTCOME_HATCHES: dict[str, str | None] = {"win": None, "draw": "..", "loss": "//"}
"""A shape cue next to the colour: red and green are easily confused."""
OPPONENT_HATCH = "//"
TREND_COLORS = {"up": OUTCOME_COLORS["win"], "down": OUTCOME_COLORS["loss"], "flat": "#757575"}
MISTAKE_COLORS = {"inaccuracy": "#fdd835", "mistake": "#fb8c00", "blunder": "#e53935"}
MISTAKE_CLASSES = ("inaccuracy", "mistake", "blunder")
TIME_BAR_COLOR = "#1565c0"
RATING_COLOR = "#1565c0"
PEAK_COLOR = "#f9a825"
LEGEND_GREY = "#9e9e9e"
ON_MARK_COLOR = "#000000"
COUNT_COLOR = "#ffffff"
PIECES = ("pawn", "knight", "bishop", "rook", "queen", "king")
PHASE_GROUPS = ("overall", "opening", "middlegame", "endgame")
ON_MARK = "on-mark"
"""The class of black text drawn on a coloured mark, which stays black in every style."""
EDGE = "background"
"""The white outlines between marks: the background colour."""
MS_PER_DAY = 86_400_000

REASON_KEYS = {
    "checkmate": tr_key("player_eval.chart.reason_checkmate"),
    "resignation": tr_key("player_eval.chart.reason_resignation"),
    "timeout": tr_key("player_eval.chart.reason_timeout"),
    "abandonment": tr_key("player_eval.chart.reason_abandonment"),
    "draw": tr_key("player_eval.chart.reason_draw"),
    "other": tr_key("player_eval.chart.reason_other"),
}
OUTCOME_KEYS = {
    "win": tr_key("player_eval.chart.win"),
    "draw": tr_key("player_eval.chart.draw"),
    "loss": tr_key("player_eval.chart.loss"),
}
PIECE_KEYS = {
    "pawn": tr_key("player_eval.chart.pawn"),
    "knight": tr_key("player_eval.chart.knight"),
    "bishop": tr_key("player_eval.chart.bishop"),
    "rook": tr_key("player_eval.chart.rook"),
    "queen": tr_key("player_eval.chart.queen"),
    "king": tr_key("player_eval.chart.king"),
}
CLASS_KEYS = {
    "inaccuracy": tr_key("player_eval.chart.inaccuracy"),
    "mistake": tr_key("player_eval.chart.mistake"),
    "blunder": tr_key("player_eval.chart.blunder"),
}
PHASE_KEYS = {
    "overall": tr_key("player_eval.chart.overall"),
    "opening": tr_key("player_eval.chart.opening"),
    "middlegame": tr_key("player_eval.chart.middlegame"),
    "endgame": tr_key("player_eval.chart.endgame"),
}
TIME_OF_DAY_KEYS = (
    tr_key("player_eval.chart.night"),
    tr_key("player_eval.chart.morning"),
    tr_key("player_eval.chart.afternoon"),
    tr_key("player_eval.chart.evening"),
)


def _empty(ax: Axes, key: str) -> None:
    ax.note = tr(key)
    ax.frame = False


def _bar_label(value: float) -> str:
    """`Axes.bar_label`'s default text."""
    return f"{value:g}"


def _patch(color: str, hatch: str | None = None, width: float = 1.0) -> Handle:
    return Handle(
        "patch", color, hatch=hatch, edge=EDGE if hatch or width else None, edge_width=width
    )


# --- terminations (donuts) -----------------------------------------------------------------


def _slice_label(reason: str, outcome: str) -> str:
    if reason == "draw":
        return tr(REASON_KEYS["draw"])
    return tr(
        "player_eval.chart.reason_outcome",
        reason=tr(REASON_KEYS.get(reason, REASON_KEYS["other"])),
        outcome=tr(OUTCOME_KEYS[outcome]),
    )


def _draw_termination_donut(ax: Axes, counts: Mapping[tuple[str, str], int], title: str) -> None:
    ax.title = title
    if not counts:
        _empty(ax, tr_key("player_eval.chart.no_games"))
        return
    items = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    total = sum(count for _, count in items)
    wedges = tuple(
        Wedge(count, OUTCOME_COLORS.get(outcome, "#9e9e9e"), OUTCOME_HATCHES.get(outcome))
        for (_, outcome), count in items
    )
    ax.pie = Pie(wedges)
    ax.legend = Legend(
        [
            (
                Handle("patch", w.fill, hatch=w.hatch, edge=EDGE, edge_width=1.5),
                tr(
                    "player_eval.chart.slice",
                    label=_slice_label(reason, outcome),
                    count=count,
                    share=f"{count / total:.0%}",
                ),
            )
            for w, ((reason, outcome), count) in zip(wedges, items, strict=True)
        ],
        size=8,
        loc="center left",
        anchor=(1.0, 0.5),
    )


def termination_chart(section: Section, style: ChartStyle = PAPER) -> bytes:
    """Donuts of how the games ended, as White and as Black (section `terminations`)."""
    by_color: dict[str, dict[tuple[str, str], int]] = {"white": {}, "black": {}}
    for row in section["rows"]:
        by_color[row["color"]][(row["reason"], row["outcome"])] = row["games"]
    fig = Figure(11, 4.6, cols=2)
    _draw_termination_donut(fig.axes[0], by_color["white"], tr("player_eval.chart.as_white"))
    _draw_termination_donut(fig.axes[1], by_color["black"], tr("player_eval.chart.as_black"))
    return fig.svg(style)


# --- tactics (found vs missed) -------------------------------------------------------------


def tactic_chart(section: Section, style: ChartStyle = PAPER) -> bytes:
    """Found vs missed per piece (sections `forks`, `skewers`)."""
    rows = {row["piece"]: row for row in section["rows"]}
    pieces = [p for p in PIECES if p in rows and (rows[p]["found"] or rows[p]["missed"])]
    fig = Figure(9, 4.4)
    ax = fig.axes[0]
    if not pieces:
        _empty(ax, tr_key("player_eval.chart.no_tactics"))
        return fig.svg(style)
    width = 0.35
    for position, piece in enumerate(pieces):
        for key, offset, color, hatch in (
            ("found", -width / 2, OUTCOME_COLORS["win"], None),
            ("missed", width / 2, OUTCOME_COLORS["loss"], OPPONENT_HATCH),
        ):
            x, value = position + offset, rows[piece][key]
            ax.add(
                Bar(
                    x - width / 2,
                    x + width / 2,
                    0,
                    value,
                    color,
                    hatch=hatch,
                    edge=EDGE if hatch else None,
                    edge_width=0.5 if hatch else 0.0,
                )
            )
    for position, piece in enumerate(pieces):
        for key, offset in (("found", -width / 2), ("missed", width / 2)):
            value = rows[piece][key]
            ax.add(
                Label(
                    position + offset,
                    value,
                    _bar_label(value),
                    size=9,
                    ha="center",
                    va="bottom",
                    dy=2,
                )
            )
    ax.x.ticks = list(range(len(pieces)))
    ax.x.labels = [tr(PIECE_KEYS[p]) for p in pieces]
    ax.y.title = tr("player_eval.chart.count")
    ax.legend = Legend(
        [
            (Handle("patch", OUTCOME_COLORS["win"]), tr("player_eval.chart.found")),
            (_patch(OUTCOME_COLORS["loss"], OPPONENT_HATCH, 0.5), tr("player_eval.chart.missed")),
        ]
    )
    ax.tidy = True
    return fig.svg(style)


# --- advantage and resourcefulness ---------------------------------------------------------


def _threshold_label(threshold: float) -> str:
    text = f"{abs(threshold):g}"
    return f"{text}+" if threshold > 0 else f"-{text}"


def _draw_conversion_bars(
    ax: Axes, rows: Sequence[Section], converted_label: str, remainder_label: str, title: str
) -> None:
    """One bar per threshold: converted share (green) and the rest (red), with a Wilson
    whisker on the conversion rate. Thresholds are cumulative pools; `n=` is per pool."""
    ax.title = title
    width = 0.6
    converted_pct: list[float] = []
    lows: list[float] = []
    highs: list[float] = []
    for position, row in enumerate(rows):
        games, converted = row["games"], row["converted"]
        pct = converted / games * 100 if games else 0.0
        converted_pct.append(pct)
        ci = row.get("rate_ci")
        lows.append(ci[0] * 100 if ci else pct)
        highs.append(ci[1] * 100 if ci else pct)
        left, right = position - width / 2, position + width / 2
        ax.add(Bar(left, right, 0, pct, OUTCOME_COLORS["win"]))
    for position, row in enumerate(rows):
        pct = converted_pct[position]
        rest = 100 - pct if row["games"] else 0.0
        ax.add(
            Bar(
                position - width / 2,
                position + width / 2,
                pct,
                pct + rest,
                OUTCOME_COLORS["loss"],
                hatch=OPPONENT_HATCH,
                edge=EDGE,
                edge_width=0.5,
            )
        )
    # off the centreline, where the percentage label sits
    ax.add(
        ErrorBars(
            tuple(p + width * 0.3 for p in range(len(rows))), tuple(lows), tuple(highs), capsize=4
        )
    )
    for position, row in enumerate(rows):
        pct = converted_pct[position]
        if row["games"]:
            ax.add(Label(position, pct + 2, f"{pct:.0f}%", size=9, ha="center", va="bottom"))
        else:
            ax.add(
                Label(
                    position,
                    2,
                    tr("player_eval.chart.na"),
                    size=9,
                    ha="center",
                    va="bottom",
                    color="muted",
                )
            )
        ax.add(
            Label(
                position,
                106,
                tr("player_eval.chart.n", n=row["games"]),
                size=8,
                ha="center",
                va="bottom",
                color="subtle",
            )
        )
    ax.x.ticks = list(range(len(rows)))
    ax.x.labels = [_threshold_label(row["threshold"]) for row in rows]
    ax.x.label_size = 9
    ax.y.limits = (0, 118)
    ax.y.title = tr("player_eval.chart.percent_of_games")
    ax.legend = Legend(
        [
            (Handle("patch", OUTCOME_COLORS["win"]), converted_label),
            (_patch(OUTCOME_COLORS["loss"], OPPONENT_HATCH, 0.5), remainder_label),
        ],
        size=9,
        loc="upper center",
        anchor=(0.5, -0.16),
        ncol=2,
    )
    ax.tidy = True


def advantage_chart(section: Section, style: ChartStyle = PAPER) -> bytes:
    """Advantage capitalization and resourcefulness (section `advantage`)."""
    fig = Figure(12, 5.2, cols=2)
    _draw_conversion_bars(
        fig.axes[0],
        section["capitalization"],
        tr("player_eval.chart.won"),
        tr("player_eval.chart.drew_or_lost"),
        tr("player_eval.chart.capitalization"),
    )
    fig.axes[0].x.title = tr("player_eval.chart.peak_advantage")
    _draw_conversion_bars(
        fig.axes[1],
        section["resourcefulness"],
        tr("player_eval.chart.drew_or_won"),
        tr("player_eval.chart.lost"),
        tr("player_eval.chart.resourcefulness"),
    )
    fig.axes[1].x.title = tr("player_eval.chart.peak_disadvantage")
    return fig.svg(style)


# --- mistakes by phase ---------------------------------------------------------------------


def _mistake_bounds(phases: Section) -> tuple[float, float]:
    """A log-scale range: under the smallest segment, over the largest stack."""
    values = [
        phases[key][who][c]
        for key in PHASE_GROUPS
        for who in ("user", "opponent")
        for c in MISTAKE_CLASSES
    ]
    nonzero = [v for v in values if v > 0]
    if not nonzero:
        return 0.01, 1.0
    totals = [
        sum(phases[key][who][c] for c in MISTAKE_CLASSES)
        for key in PHASE_GROUPS
        for who in ("user", "opponent")
    ]
    ymin = max(1e-3, min(nonzero) * 0.2)
    return ymin, max(max(totals) * 1.3, ymin * 10)


MIN_LABEL_LOG_GAP = 0.09
"""Least gap (decades) between labels on one stack, so thin neighbours stay legible."""


def _bar_limits(lefts: Sequence[float], rights: Sequence[float]) -> tuple[float, float]:
    """The x limits Matplotlib's autoscale gives these bars (with or without data)."""
    low, high = min(lefts), max(rights)
    margin = (high - low) * 0.05
    return low - margin, high + margin


def mistakes_chart(section: Section, style: ChartStyle = PAPER) -> bytes:
    """Average inaccuracies, mistakes and blunders per game, by phase, the player (solid)
    against the opponents (hatched), stacked mildest first on a log scale, with a whisker
    on each total (section `mistakes_by_phase`)."""
    phases = section["phases"]
    width = 0.35
    ymin, ymax = _mistake_bounds(phases)
    fig = Figure(9, 5)
    ax = fig.axes[0]
    ax.y.scale = "log"
    ax.y.limits = (ymin, ymax)
    for who, offset, hatch in (("user", -width / 2, None), ("opponent", width / 2, OPPONENT_HATCH)):
        for position, key in enumerate(PHASE_GROUPS):
            x = position + offset
            bottom = 0.0
            labels: list[list[Any]] = []  # [log y, text, va, size, class]
            for c in MISTAKE_CLASSES:
                value = phases[key][who][c]
                if value <= 0:
                    continue
                top = bottom + value
                ax.add(
                    Bar(
                        x - width / 2,
                        x + width / 2,
                        bottom,
                        top,
                        MISTAKE_COLORS[c],
                        hatch=hatch,
                        edge=EDGE,
                        edge_width=0.5,
                    )
                )
                # centred in the segment's log-scale span (its bottom is drawn at ymin)
                log_y = 0.5 * (math.log10(max(bottom, ymin)) + math.log10(top))
                labels.append([log_y, f"{value:.2f}", "center", 8, ON_MARK])
                bottom = top
            total_ci = phases[key][f"{who}_total_ci"]
            if total_ci:
                lower = max(total_ci[0], ymin)
                upper = max(total_ci[1], lower)
                y = max(bottom, ymin)
                ax.add(
                    ErrorBars(
                        (x + width * 0.28,), (min(y, lower),), (max(y, upper),), capsize=3, zorder=3
                    )
                )
            total_y = math.log10(bottom * 1.04) if bottom > 0 else math.log10(ymin)
            labels.append([total_y, f"{bottom:.2f}", "bottom", 9, None])
            for i in range(1, len(labels)):
                labels[i][0] = max(labels[i][0], labels[i - 1][0] + MIN_LABEL_LOG_GAP)
            for log_y, text, va, size, css in labels:
                ax.add(
                    Label(
                        x,
                        10**log_y,
                        text,
                        size=size,
                        ha="center",
                        va=va,
                        color=ON_MARK_COLOR if css else "text",
                        css=css,
                    )
                )
    ax.x.limits = _bar_limits(
        [p - width for p in range(len(PHASE_GROUPS))], [p + width for p in range(len(PHASE_GROUPS))]
    )
    ax.x.ticks = list(range(len(PHASE_GROUPS)))
    ax.x.labels = [tr(PHASE_KEYS[key]) for key in PHASE_GROUPS]
    ax.y.title = tr("player_eval.chart.mistakes_axis")
    ax.legend = Legend(
        [(_patch(MISTAKE_COLORS[c]), tr(CLASS_KEYS[c])) for c in MISTAKE_CLASSES]
        + [
            (_patch(LEGEND_GREY), tr("player_eval.chart.player")),
            (_patch(LEGEND_GREY, OPPONENT_HATCH), tr("player_eval.chart.opponents")),
        ],
        size=9,
        loc="upper center",
        anchor=(0.5, -0.1),
        ncol=5,
    )
    ax.tidy = True
    return fig.svg(style)


# --- time per move -------------------------------------------------------------------------


def time_management_chart(section: Section, style: ChartStyle = PAPER) -> bytes:
    """Average seconds per move by phase, player vs opponents, with t whiskers
    (section `time_by_phase`)."""
    phases = section["phases"]
    width = 0.35
    fig = Figure(9, 5)
    ax = fig.axes[0]
    for who, offset, hatch in (("user", -width / 2, None), ("opponent", width / 2, OPPONENT_HATCH)):
        values, lows, highs = [], [], []
        for key in PHASE_GROUPS:
            data = phases[key][who]
            value = data["mean_s"]
            values.append(value)
            ci = data.get("ci")
            lows.append(ci[0] if ci else value)
            highs.append(ci[1] if ci else value)
        xs = [p + offset for p in range(len(PHASE_GROUPS))]
        for x, value in zip(xs, values, strict=True):
            ax.add(
                Bar(
                    x - width / 2,
                    x + width / 2,
                    0,
                    value,
                    TIME_BAR_COLOR,
                    hatch=hatch,
                    edge=EDGE,
                    edge_width=1.0,
                )
            )
        ax.add(ErrorBars(tuple(x + width * 0.3 for x in xs), tuple(lows), tuple(highs), capsize=3))
        for x, value in zip(xs, values, strict=True):
            ax.add(
                Label(
                    x,
                    value,
                    tr("player_eval.chart.seconds", value=value),
                    size=9,
                    ha="center",
                    va="bottom",
                    dy=8,
                )
            )
    ax.x.ticks = list(range(len(PHASE_GROUPS)))
    ax.x.labels = [tr(PHASE_KEYS[key]) for key in PHASE_GROUPS]
    ax.y.title = tr("player_eval.chart.seconds_axis")
    ax.legend = Legend(
        [
            (_patch(TIME_BAR_COLOR), tr("player_eval.chart.player")),
            (_patch(TIME_BAR_COLOR, OPPONENT_HATCH), tr("player_eval.chart.opponents")),
        ],
        loc="upper center",
        anchor=(0.5, -0.1),
        ncol=2,
    )
    ax.tidy = True
    return fig.svg(style)


# --- schedule ------------------------------------------------------------------------------


def _draw_wdl_bars(ax: Axes, rows: Sequence[Section], labels: Sequence[str], title: str) -> None:
    """One 100%-stacked win/draw/loss bar per bucket (an empty bucket says n/a), the counts
    inside, and a Wilson whisker on the win rate."""
    ax.title = title
    width = 0.8
    shares: list[tuple[float, float, float]] = []
    lows: list[float] = []
    highs: list[float] = []
    for row in rows:
        games = row["games"]
        win = row["win"] / games * 100 if games else 0.0
        draw = row["draw"] / games * 100 if games else 0.0
        loss = row["loss"] / games * 100 if games else 0.0
        shares.append((win, draw, loss))
        ci = row.get("win_rate_ci")
        lows.append(ci[0] * 100 if ci else win)
        highs.append(ci[1] * 100 if ci else win)
    for outcome, index in (("win", 0), ("draw", 1), ("loss", 2)):
        for position, share in enumerate(shares):
            bottom = sum(share[:index])
            hatched = OUTCOME_HATCHES[outcome]
            ax.add(
                Bar(
                    position - width / 2,
                    position + width / 2,
                    bottom,
                    bottom + share[index],
                    OUTCOME_COLORS[outcome],
                    hatch=hatched,
                    edge=EDGE if hatched else None,
                    edge_width=0.5 if hatched else 0.0,
                )
            )
    ax.add(
        ErrorBars(tuple(float(p) for p in range(len(rows))), tuple(lows), tuple(highs), capsize=4)
    )
    for position, row in enumerate(rows):
        win, draw, _loss = shares[position]
        segments = (
            (row["win"], 0.0, win),
            (row["draw"], win, win + draw),
            (row["loss"], win + draw, 100.0),
        )
        for count, bottom, top in segments:
            if count:
                ax.add(
                    Label(
                        position,
                        (bottom + top) / 2,
                        str(count),
                        size=8,
                        ha="center",
                        va="center",
                        bold=True,
                        color=COUNT_COLOR,
                    )
                )
        if row["games"]:
            ax.add(
                Label(
                    position,
                    103,
                    tr("player_eval.chart.n", n=row["games"]),
                    size=8,
                    ha="center",
                    va="bottom",
                    color="subtle",
                )
            )
        else:
            ax.add(
                Label(
                    position,
                    2,
                    tr("player_eval.chart.na"),
                    size=9,
                    ha="center",
                    va="bottom",
                    color="muted",
                )
            )
    ax.x.ticks = list(range(len(rows)))
    ax.x.labels = list(labels)
    ax.x.label_size = 8
    ax.x.rotation = 25
    ax.x.ha = "right"
    ax.y.limits = (0, 112)
    ax.y.title = tr("player_eval.chart.percent_of_games")
    ax.tidy = True


def schedule_chart(day_of_week: Section, time_of_day: Section, style: ChartStyle = PAPER) -> bytes:
    """Win/draw/loss by weekday and by quarter of the day (sections `day_of_week`,
    `time_of_day`)."""
    fig = Figure(12, 5.4, cols=2, rect=(0, 0.05, 1, 1))
    _draw_wdl_bars(
        fig.axes[0],
        day_of_week["rows"],
        [tr(key) for key in WEEKDAY_KEYS],
        tr("player_eval.chart.by_weekday"),
    )
    _draw_wdl_bars(
        fig.axes[1],
        time_of_day["rows"],
        [tr(key) for key in TIME_OF_DAY_KEYS],
        tr("player_eval.chart.by_time_of_day"),
    )
    fig.legend = Legend(
        [
            (Handle("patch", OUTCOME_COLORS["win"]), tr(OUTCOME_KEYS["win"])),
            (_patch(OUTCOME_COLORS["draw"], "..", 0.5), tr(OUTCOME_KEYS["draw"])),
            (_patch(OUTCOME_COLORS["loss"], OPPONENT_HATCH, 0.5), tr(OUTCOME_KEYS["loss"])),
        ],
        loc="lower center",
        anchor=(0.5, -0.02),
        ncol=3,
    )
    return fig.svg(style)


# --- rating trend --------------------------------------------------------------------------


PEAK_ROOM = 0.25
"""How far above the data (a share of its range) the all-time peak line may sit; higher, it
is named in the legend only, so the ratings are not flattened."""


def peak_fits(section: Section, peak: int) -> bool:
    """Whether a peak line at `peak` stays within `PEAK_ROOM` above the ratings and band."""
    ratings = [rating for _ms, rating in section["points"]]
    trend = section["trend"]
    lows = [*ratings, *(trend.get("fitted_lower") or ())]
    top = max(*ratings, *(trend.get("fitted_upper") or ()))
    return bool(peak <= top + PEAK_ROOM * max(top - min(lows), 1))


def rating_trend_chart(section: Section, style: ChartStyle = PAPER) -> bytes:
    """The rating after each game, the line of best fit with its 95% band (uncertainty in
    the trend, not the spread of games), and the peak of the sample (section
    `rating_history`). The peak is the all-time peak when the report records it: a line
    when it fits near the data, else only named in the legend."""
    points = section["points"]
    trend = section["trend"]
    dates = tuple(ms / MS_PER_DAY for ms, _ in points)  # days since 1970-01-01, UTC
    ratings = tuple(float(rating) for _, rating in points)
    color = TREND_COLORS[trend["direction"]]
    fig = Figure(10, 4.6, bottom=0.2)
    ax = fig.axes[0]
    entries: list[tuple[Handle, str]] = []
    ax.add(Line(dates, ratings, RATING_COLOR, width=1, marker=4))
    entries.append(
        (Handle("line", RATING_COLOR, width=1, marker=4), tr("player_eval.chart.rating"))
    )
    ax.add(Line(dates, tuple(trend["fitted"]), color, width=2, dash="--"))
    entries.append((Handle("line", color, width=2, dash="--"), tr("player_eval.chart.trend")))
    if trend.get("fitted_lower") is not None and trend.get("fitted_upper") is not None:
        ax.add(Band(dates, tuple(trend["fitted_lower"]), tuple(trend["fitted_upper"]), color, 0.15))
        entries.append((Handle("band", color, alpha=0.15), tr("player_eval.chart.trend_ci")))
    peak_handle = Handle("line", PEAK_COLOR, width=1.5, dash=":")
    all_time = all_time_peak(section)
    if all_time is None:
        peak = peak_rating(section)
        ax.add(HLine(peak, PEAK_COLOR, 1.5, ":"))
        entries.append((peak_handle, tr("player_eval.chart.peak", rating=peak)))
    elif peak_fits(section, all_time):
        ax.add(HLine(all_time, PEAK_COLOR, 1.5, ":"))
        entries.append((peak_handle, tr("player_eval.chart.peak_all_time", rating=all_time)))
    else:
        entries.append((peak_handle, tr("player_eval.chart.peak_all_time_above", rating=all_time)))
    ax.x.scale = "date"
    ax.x.rotation = 30
    ax.x.ha = "right"
    ax.y.title = tr("player_eval.chart.rating")
    ax.legend = Legend(entries, size=9)
    ax.tidy = True
    return fig.svg(style)


# --- every chart of a report ---------------------------------------------------------------

_DRAW: dict[str, Callable[..., bytes]] = {
    "terminations": termination_chart,
    "rating_history": rating_trend_chart,
    "time_by_phase": time_management_chart,
    "schedule": schedule_chart,
    "forks": tactic_chart,
    "skewers": tactic_chart,
    "advantage": advantage_chart,
    "mistakes_by_phase": mistakes_chart,
}
CHARTS: dict[str, tuple[tuple[str, ...], Callable[..., bytes]]] = {
    name: (needed, _DRAW[name]) for name, needed in CHART_SECTIONS.items()
}
"""Chart name → (the sections it is drawn from, the function)."""


def iter_charts(
    sections: Mapping[str, Section], style: ChartStyle = PAPER
) -> Iterator[tuple[str, bytes]]:
    """`(name, SVG bytes)` of every chart whose sections are all present and `ok`, in report
    order, each as soon as it is drawn."""
    for name, (needed, draw) in CHARTS.items():
        parts = [sections.get(key) for key in needed]
        if all(part is not None and part.get("status") == "ok" for part in parts):
            yield name, draw(*parts, style=style)


def render_charts(sections: Mapping[str, Section], style: ChartStyle = PAPER) -> dict[str, bytes]:
    """SVG bytes of every chart whose sections are all present and `ok`."""
    return dict(iter_charts(sections, style))

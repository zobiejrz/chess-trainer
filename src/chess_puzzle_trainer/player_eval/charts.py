"""Report charts, drawn from the report JSON's sections alone. See SPEC.md §13.14.

Ported from the report notebook's `chess_report/charts.py`: same chart types, colours,
hatches and confidence whiskers, but each function takes a report section (§13.9, §13.10)
and returns PNG bytes. Drawn with matplotlib's object API and the Agg canvas (no `pyplot`,
no global state, no Qt), so charts can be drawn in a worker thread. Every label goes through
`tr()`, so a report renders in the current language. A `ChartStyle` recolours a chart's
background and neutral inks so it sits on the app's own background (light or dark); the
default, `PAPER`, is the white page of the PDF.
"""

from __future__ import annotations

import io
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from matplotlib.axes import Axes
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import Collection
from matplotlib.colors import same_color, to_rgba
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.text import Text

from chess_puzzle_trainer.i18n import tr, tr_key
from chess_puzzle_trainer.i18n.catalog import WEEKDAY_KEYS

Section = Mapping[str, Any]

DPI = 110
OUTCOME_COLORS = {"win": "#2e7d32", "loss": "#c62828", "draw": "#9e9e9e"}
OUTCOME_HATCHES: dict[str, str | None] = {"win": None, "draw": "..", "loss": "//"}
"""A shape cue next to the colour: red and green are easily confused."""
OPPONENT_HATCH = "//"
TREND_COLORS = {"up": OUTCOME_COLORS["win"], "down": OUTCOME_COLORS["loss"], "flat": "#757575"}
MISTAKE_COLORS = {"inaccuracy": "#fdd835", "mistake": "#fb8c00", "blunder": "#e53935"}
MISTAKE_CLASSES = ("inaccuracy", "mistake", "blunder")
TIME_BAR_COLOR = "#1565c0"
PEAK_COLOR = "#f9a825"
PIECES = ("pawn", "knight", "bishop", "rook", "queen", "king")
PHASE_GROUPS = ("overall", "opening", "middlegame", "endgame")
MUTED = "#888888"
SUBTLE = "#555555"
"""Small secondary labels (`n=` counts)."""
ON_MARK = "on_mark"
"""The gid of black text drawn on a coloured mark, which stays black in every style."""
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


@dataclass(frozen=True, slots=True)
class ChartStyle:
    """The colours a chart is drawn on and with, apart from its data colours."""

    background: str
    text: str
    """Titles, labels, axes, ticks and whiskers (drawn black on `PAPER`)."""
    muted: str
    """"n/a" and empty-chart notes, and the `n=` counts."""


PAPER = ChartStyle(background="#ffffff", text="#000000", muted=MUTED)
"""The PDF's white page: charts exactly as the notebook draws them."""


def _same(color: Any, target: str) -> bool:
    return bool(same_color(color, target))


def _recolor(fig: Figure, style: ChartStyle) -> None:
    """Move a chart drawn for `PAPER` onto `style`: the background, black ink, grey notes,
    and the white outlines between marks (their hatching stays white)."""
    fig.set_facecolor(style.background)
    for ax in fig.axes:
        ax.set_facecolor(style.background)
        for spine in ax.spines.values():
            spine.set_edgecolor(style.text)
        ax.tick_params(colors=style.text, which="both")
    for text in fig.findobj(Text):
        color = text.get_color()
        if text.get_gid() == ON_MARK:
            continue
        if _same(color, PAPER.text):
            text.set_color(style.text)
        elif _same(color, MUTED) or _same(color, SUBTLE):
            text.set_color(style.muted)
    for line in fig.findobj(Line2D):
        if _same(line.get_color(), PAPER.text):
            line.set_color(style.text)
        if _same(line.get_markeredgecolor(), PAPER.text):
            line.set_markeredgecolor(style.text)  # an error bar's caps
    for collection in fig.findobj(Collection):
        edges = collection.get_edgecolor()
        if len(edges) and all(_same(edge, PAPER.text) for edge in edges):
            collection.set_edgecolor(style.text)
    for patch in fig.findobj(Patch):
        if patch.get_fill() and _same(patch.get_edgecolor(), PAPER.background):
            patch.set_hatchcolor(to_rgba(PAPER.background))
            patch.set_edgecolor(style.background)


def _png(fig: Figure, style: ChartStyle = PAPER) -> bytes:
    if style != PAPER:
        _recolor(fig, style)
    FigureCanvasAgg(fig)
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", dpi=DPI, bbox_inches="tight", facecolor=style.background)
    return buffer.getvalue()


def _tidy(ax: Axes) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)


def _empty(ax: Axes, key: str) -> None:
    ax.text(0.5, 0.5, tr(key), ha="center", va="center", fontsize=10, color=MUTED)
    ax.axis("off")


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
    ax.set_title(title, fontsize=12, fontweight="bold")
    if not counts:
        _empty(ax, tr_key("player_eval.chart.no_games"))
        return
    items = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    sizes = [count for _, count in items]
    total = sum(sizes)
    wedges, *_ = ax.pie(
        sizes,
        colors=[OUTCOME_COLORS.get(outcome, "#9e9e9e") for (_, outcome), _ in items],
        startangle=90,
        wedgeprops={"width": 0.4, "edgecolor": "white", "linewidth": 1.5},
    )
    for wedge, ((_, outcome), _) in zip(wedges, items, strict=True):
        hatch = OUTCOME_HATCHES.get(outcome)
        if hatch:
            wedge.set_hatch(hatch)
    labels = [
        tr(
            "player_eval.chart.slice",
            label=_slice_label(reason, outcome),
            count=count,
            share=f"{count / total:.0%}",
        )
        for (reason, outcome), count in items
    ]
    ax.legend(
        wedges, labels, loc="center left", bbox_to_anchor=(1.0, 0.5), fontsize=8, frameon=False
    )


def termination_chart(section: Section, style: ChartStyle = PAPER) -> bytes:
    """Donuts of how the games ended, as White and as Black (section `terminations`)."""
    by_color: dict[str, dict[tuple[str, str], int]] = {"white": {}, "black": {}}
    for row in section["rows"]:
        by_color[row["color"]][(row["reason"], row["outcome"])] = row["games"]
    fig = Figure(figsize=(11, 4.6))
    axes = fig.subplots(1, 2)
    _draw_termination_donut(axes[0], by_color["white"], tr("player_eval.chart.as_white"))
    _draw_termination_donut(axes[1], by_color["black"], tr("player_eval.chart.as_black"))
    fig.tight_layout()
    return _png(fig, style)


# --- tactics (found vs missed) -------------------------------------------------------------


def tactic_chart(section: Section, style: ChartStyle = PAPER) -> bytes:
    """Found vs missed per piece (sections `forks`, `skewers`)."""
    rows = {row["piece"]: row for row in section["rows"]}
    pieces = [p for p in PIECES if p in rows and (rows[p]["found"] or rows[p]["missed"])]
    fig = Figure(figsize=(9, 4.4))
    ax = fig.subplots()
    if not pieces:
        _empty(ax, tr_key("player_eval.chart.no_tactics"))
    else:
        positions = list(range(len(pieces)))
        width = 0.35
        found = ax.bar(
            [p - width / 2 for p in positions],
            [rows[p]["found"] for p in pieces],
            width=width,
            label=tr("player_eval.chart.found"),
            color=OUTCOME_COLORS["win"],
        )
        missed = ax.bar(
            [p + width / 2 for p in positions],
            [rows[p]["missed"] for p in pieces],
            width=width,
            label=tr("player_eval.chart.missed"),
            color=OUTCOME_COLORS["loss"],
            hatch=OPPONENT_HATCH,
            edgecolor="white",
            linewidth=0.5,
        )
        ax.bar_label(found, padding=2, fontsize=9)
        ax.bar_label(missed, padding=2, fontsize=9)
        ax.set_xticks(positions)
        ax.set_xticklabels([tr(PIECE_KEYS[p]) for p in pieces])
        ax.set_ylabel(tr("player_eval.chart.count"))
        ax.legend(frameon=False)
        _tidy(ax)
    fig.tight_layout()
    return _png(fig, style)


# --- advantage and resourcefulness ---------------------------------------------------------


def _threshold_label(threshold: float) -> str:
    text = f"{abs(threshold):g}"
    return f"{text}+" if threshold > 0 else f"-{text}"


def _draw_conversion_bars(
    ax: Axes, rows: Sequence[Section], converted_label: str, remainder_label: str, title: str
) -> None:
    """One bar per threshold: converted share (green) and the rest (red), with a Wilson
    whisker on the conversion rate. Thresholds are cumulative pools; `n=` is per pool."""
    ax.set_title(title, fontsize=12, fontweight="bold")
    positions = list(range(len(rows)))
    converted_pct, remainder_pct, low_err, high_err = [], [], [], []
    for row in rows:
        games, converted = row["games"], row["converted"]
        pct = converted / games * 100 if games else 0.0
        converted_pct.append(pct)
        remainder_pct.append(100 - pct if games else 0.0)
        ci = row.get("rate_ci")
        low_err.append(pct - ci[0] * 100 if ci else 0.0)
        high_err.append(ci[1] * 100 - pct if ci else 0.0)
    width = 0.6
    ax.bar(
        positions, converted_pct, width=width, color=OUTCOME_COLORS["win"], label=converted_label
    )
    ax.bar(
        positions,
        remainder_pct,
        width=width,
        bottom=converted_pct,
        color=OUTCOME_COLORS["loss"],
        label=remainder_label,
        hatch=OPPONENT_HATCH,
        edgecolor="white",
        linewidth=0.5,
    )
    # off the centreline, where the percentage label sits
    ax.errorbar(
        [p + width * 0.3 for p in positions],
        converted_pct,
        yerr=[low_err, high_err],
        fmt="none",
        ecolor="black",
        elinewidth=1,
        capsize=4,
        capthick=1,
    )
    for position, pct, row in zip(positions, converted_pct, rows, strict=True):
        if row["games"]:
            ax.text(position, pct + 2, f"{pct:.0f}%", ha="center", va="bottom", fontsize=9)
        else:
            ax.text(
                position,
                2,
                tr("player_eval.chart.na"),
                ha="center",
                va="bottom",
                fontsize=9,
                color=MUTED,
            )
        ax.text(
            position,
            106,
            tr("player_eval.chart.n", n=row["games"]),
            ha="center",
            va="bottom",
            fontsize=8,
            color=SUBTLE,
        )
    ax.set_xticks(positions)
    ax.set_xticklabels([_threshold_label(row["threshold"]) for row in rows], fontsize=9)
    ax.set_ylim(0, 118)
    ax.set_ylabel(tr("player_eval.chart.percent_of_games"))
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.16), ncol=2, fontsize=9, frameon=False)
    _tidy(ax)


def advantage_chart(section: Section, style: ChartStyle = PAPER) -> bytes:
    """Advantage capitalization and resourcefulness (section `advantage`)."""
    fig = Figure(figsize=(12, 5.2))
    axes = fig.subplots(1, 2)
    _draw_conversion_bars(
        axes[0],
        section["capitalization"],
        tr("player_eval.chart.won"),
        tr("player_eval.chart.drew_or_lost"),
        tr("player_eval.chart.capitalization"),
    )
    axes[0].set_xlabel(tr("player_eval.chart.peak_advantage"))
    _draw_conversion_bars(
        axes[1],
        section["resourcefulness"],
        tr("player_eval.chart.drew_or_won"),
        tr("player_eval.chart.lost"),
        tr("player_eval.chart.resourcefulness"),
    )
    axes[1].set_xlabel(tr("player_eval.chart.peak_disadvantage"))
    fig.tight_layout()
    return _png(fig, style)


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


def mistakes_chart(section: Section, style: ChartStyle = PAPER) -> bytes:
    """Average inaccuracies, mistakes and blunders per game, by phase, the player (solid)
    against the opponents (hatched), stacked mildest first on a log scale, with a whisker
    on each total (section `mistakes_by_phase`)."""
    phases = section["phases"]
    positions = list(range(len(PHASE_GROUPS)))
    width = 0.35
    ymin, ymax = _mistake_bounds(phases)
    fig = Figure(figsize=(9, 5))
    ax = fig.subplots()
    ax.set_yscale("log")
    ax.set_ylim(ymin, ymax)
    for who, offset, hatch in (("user", -width / 2, None), ("opponent", width / 2, OPPONENT_HATCH)):
        for position, key in zip(positions, PHASE_GROUPS, strict=True):
            x = position + offset
            bottom = 0.0
            labels: list[list[Any]] = []  # [log y, text, va, size, gid]
            for c in MISTAKE_CLASSES:
                value = phases[key][who][c]
                if value <= 0:
                    continue
                top = bottom + value
                ax.bar(
                    x,
                    value,
                    width=width,
                    bottom=bottom,
                    color=MISTAKE_COLORS[c],
                    hatch=hatch,
                    edgecolor="white",
                    linewidth=0.5,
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
                ax.errorbar(
                    [x + width * 0.28],
                    [y],
                    yerr=[[max(0.0, y - lower)], [max(0.0, upper - y)]],
                    fmt="none",
                    ecolor="black",
                    elinewidth=1,
                    capsize=3,
                    capthick=1,
                    zorder=3,
                )
            total_y = math.log10(bottom * 1.04) if bottom > 0 else math.log10(ymin)
            labels.append([total_y, f"{bottom:.2f}", "bottom", 9, None])
            for i in range(1, len(labels)):
                labels[i][0] = max(labels[i][0], labels[i - 1][0] + MIN_LABEL_LOG_GAP)
            for log_y, text, va, size, gid in labels:
                ax.text(x, 10**log_y, text, ha="center", va=va, fontsize=size, gid=gid)
    handles = [
        Patch(facecolor=MISTAKE_COLORS[c], edgecolor="white", label=tr(CLASS_KEYS[c]))
        for c in MISTAKE_CLASSES
    ] + [
        Patch(facecolor="#9e9e9e", edgecolor="white", label=tr("player_eval.chart.player")),
        Patch(
            facecolor="#9e9e9e",
            edgecolor="white",
            hatch=OPPONENT_HATCH,
            label=tr("player_eval.chart.opponents"),
        ),
    ]
    ax.set_xticks(positions)
    ax.set_xticklabels([tr(PHASE_KEYS[key]) for key in PHASE_GROUPS])
    ax.set_ylabel(tr("player_eval.chart.mistakes_axis"))
    ax.legend(
        handles=handles,
        frameon=False,
        loc="upper center",
        bbox_to_anchor=(0.5, -0.1),
        ncol=5,
        fontsize=9,
    )
    _tidy(ax)
    fig.tight_layout()
    return _png(fig, style)


# --- time per move -------------------------------------------------------------------------


def time_management_chart(section: Section, style: ChartStyle = PAPER) -> bytes:
    """Average seconds per move by phase, player vs opponents, with t whiskers
    (section `time_by_phase`)."""
    phases = section["phases"]
    positions = list(range(len(PHASE_GROUPS)))
    width = 0.35

    def series(who: str) -> tuple[list[float], list[float], list[float]]:
        values, low, high = [], [], []
        for key in PHASE_GROUPS:
            data = phases[key][who]
            value = data["mean_s"]
            values.append(value)
            ci = data.get("ci")
            low.append(value - ci[0] if ci else 0.0)
            high.append(ci[1] - value if ci else 0.0)
        return values, low, high

    fig = Figure(figsize=(9, 5))
    ax = fig.subplots()
    for who, offset, hatch in (("user", -width / 2, None), ("opponent", width / 2, OPPONENT_HATCH)):
        values, low, high = series(who)
        xs = [p + offset for p in positions]
        bars = ax.bar(xs, values, width=width, color=TIME_BAR_COLOR, hatch=hatch, edgecolor="white")
        ax.errorbar(
            [x + width * 0.3 for x in xs],
            values,
            yerr=[low, high],
            fmt="none",
            ecolor="black",
            elinewidth=1,
            capsize=3,
            capthick=1,
        )
        ax.bar_label(
            bars,
            labels=[tr("player_eval.chart.seconds", value=v) for v in values],
            padding=8,
            fontsize=9,
        )
    ax.set_xticks(positions)
    ax.set_xticklabels([tr(PHASE_KEYS[key]) for key in PHASE_GROUPS])
    ax.set_ylabel(tr("player_eval.chart.seconds_axis"))
    ax.legend(
        handles=[
            Patch(
                facecolor=TIME_BAR_COLOR, edgecolor="white", label=tr("player_eval.chart.player")
            ),
            Patch(
                facecolor=TIME_BAR_COLOR,
                edgecolor="white",
                hatch=OPPONENT_HATCH,
                label=tr("player_eval.chart.opponents"),
            ),
        ],
        loc="upper center",
        bbox_to_anchor=(0.5, -0.1),
        ncol=2,
        frameon=False,
    )
    _tidy(ax)
    fig.tight_layout()
    return _png(fig, style)


# --- schedule ------------------------------------------------------------------------------


def _draw_wdl_bars(ax: Axes, rows: Sequence[Section], labels: Sequence[str], title: str) -> None:
    """One 100%-stacked win/draw/loss bar per bucket (an empty bucket says n/a), the counts
    inside, and a Wilson whisker on the win rate."""
    ax.set_title(title, fontsize=12, fontweight="bold")
    positions = list(range(len(rows)))
    win_pct, draw_pct, loss_pct, low_err, high_err = [], [], [], [], []
    for row in rows:
        games = row["games"]
        win = row["win"] / games * 100 if games else 0.0
        win_pct.append(win)
        draw_pct.append(row["draw"] / games * 100 if games else 0.0)
        loss_pct.append(row["loss"] / games * 100 if games else 0.0)
        ci = row.get("win_rate_ci")
        low_err.append(win - ci[0] * 100 if ci else 0.0)
        high_err.append(ci[1] * 100 - win if ci else 0.0)
    ax.bar(positions, win_pct, color=OUTCOME_COLORS["win"], label=tr(OUTCOME_KEYS["win"]))
    ax.bar(
        positions,
        draw_pct,
        bottom=win_pct,
        color=OUTCOME_COLORS["draw"],
        label=tr(OUTCOME_KEYS["draw"]),
        hatch="..",
        edgecolor="white",
        linewidth=0.5,
    )
    ax.bar(
        positions,
        loss_pct,
        bottom=[w + d for w, d in zip(win_pct, draw_pct, strict=True)],
        color=OUTCOME_COLORS["loss"],
        label=tr(OUTCOME_KEYS["loss"]),
        hatch=OPPONENT_HATCH,
        edgecolor="white",
        linewidth=0.5,
    )
    ax.errorbar(
        positions,
        win_pct,
        yerr=[low_err, high_err],
        fmt="none",
        ecolor="black",
        elinewidth=1,
        capsize=4,
        capthick=1,
    )
    for position, row in zip(positions, rows, strict=True):
        segments = (
            (row["win"], 0.0, win_pct[position]),
            (row["draw"], win_pct[position], win_pct[position] + draw_pct[position]),
            (row["loss"], win_pct[position] + draw_pct[position], 100.0),
        )
        for count, bottom, top in segments:
            if count:
                ax.text(
                    position,
                    (bottom + top) / 2,
                    str(count),
                    ha="center",
                    va="center",
                    fontsize=8,
                    fontweight="bold",
                    color="white",
                )
        if row["games"]:
            ax.text(
                position,
                103,
                tr("player_eval.chart.n", n=row["games"]),
                ha="center",
                va="bottom",
                fontsize=8,
                color=SUBTLE,
            )
        else:
            ax.text(
                position,
                2,
                tr("player_eval.chart.na"),
                ha="center",
                va="bottom",
                fontsize=9,
                color=MUTED,
            )
    ax.set_xticks(positions)
    ax.set_xticklabels(labels, fontsize=8, rotation=25, ha="right")
    ax.set_ylim(0, 112)
    ax.set_ylabel(tr("player_eval.chart.percent_of_games"))
    _tidy(ax)


def schedule_chart(day_of_week: Section, time_of_day: Section, style: ChartStyle = PAPER) -> bytes:
    """Win/draw/loss by weekday and by quarter of the day (sections `day_of_week`,
    `time_of_day`)."""
    fig = Figure(figsize=(12, 5.4))
    axes = fig.subplots(1, 2)
    _draw_wdl_bars(
        axes[0],
        day_of_week["rows"],
        [tr(key) for key in WEEKDAY_KEYS],
        tr("player_eval.chart.by_weekday"),
    )
    _draw_wdl_bars(
        axes[1],
        time_of_day["rows"],
        [tr(key) for key in TIME_OF_DAY_KEYS],
        tr("player_eval.chart.by_time_of_day"),
    )
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(
        handles, labels, loc="lower center", ncol=3, frameon=False, bbox_to_anchor=(0.5, -0.02)
    )
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    return _png(fig, style)


# --- rating trend --------------------------------------------------------------------------


PEAK_ROOM = 0.25
"""How far above the data (a share of its range) the all-time peak line may sit; higher, it
is named in the legend only, so the ratings are not flattened."""


def peak_rating(section: Section) -> int:
    return int(max(rating for _ms, rating in section["points"]))


def all_time_peak(section: Section) -> int | None:
    """The player's all-time best for the time control (never below this sample's peak);
    `None` when the report does not record it (made without a cached profile, or older)."""
    best = section.get("all_time_best")
    if not isinstance(best, int) or isinstance(best, bool):
        return None
    return max(best, peak_rating(section))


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
    dates = [ms / MS_PER_DAY for ms, _ in points]  # matplotlib's dates: days since 1970-01-01
    ratings = [rating for _, rating in points]
    color = TREND_COLORS[trend["direction"]]
    fig = Figure(figsize=(10, 4.6))
    ax = fig.subplots()
    ax.plot(
        dates,
        ratings,
        marker="o",
        markersize=4,
        linewidth=1,
        color="#1565c0",
        label=tr("player_eval.chart.rating"),
    )
    ax.plot(
        dates,
        trend["fitted"],
        linestyle="--",
        linewidth=2,
        color=color,
        label=tr("player_eval.chart.trend"),
    )
    if trend.get("fitted_lower") is not None and trend.get("fitted_upper") is not None:
        ax.fill_between(
            dates,
            trend["fitted_lower"],
            trend["fitted_upper"],
            color=color,
            alpha=0.15,
            label=tr("player_eval.chart.trend_ci"),
        )
    peak_style: dict[str, Any] = {"linestyle": ":", "linewidth": 1.5, "color": PEAK_COLOR}
    extra: list[Line2D] = []
    all_time = all_time_peak(section)
    if all_time is None:
        peak = peak_rating(section)
        ax.axhline(peak, label=tr("player_eval.chart.peak", rating=peak), **peak_style)
    else:
        if peak_fits(section, all_time):
            label = tr("player_eval.chart.peak_all_time", rating=all_time)
            ax.axhline(all_time, label=label, **peak_style)
        else:
            label = tr("player_eval.chart.peak_all_time_above", rating=all_time)
            extra.append(Line2D([], [], label=label, **peak_style))
    ax.xaxis_date()
    ax.set_ylabel(tr("player_eval.chart.rating"))
    handles, labels = ax.get_legend_handles_labels()
    handles += extra
    labels += [line.get_label() for line in extra]
    ax.legend(handles, labels, frameon=False, loc="best", fontsize=9)
    _tidy(ax)
    fig.autofmt_xdate()
    fig.tight_layout()
    return _png(fig, style)


# --- every chart of a report ---------------------------------------------------------------

CHARTS: dict[str, tuple[tuple[str, ...], Callable[..., bytes]]] = {
    "terminations": (("terminations",), termination_chart),
    "rating_history": (("rating_history",), rating_trend_chart),
    "time_by_phase": (("time_by_phase",), time_management_chart),
    "schedule": (("day_of_week", "time_of_day"), schedule_chart),
    "forks": (("forks",), tactic_chart),
    "skewers": (("skewers",), tactic_chart),
    "advantage": (("advantage",), advantage_chart),
    "mistakes_by_phase": (("mistakes_by_phase",), mistakes_chart),
}
"""Chart name → (the sections it is drawn from, the function)."""


def render_charts(sections: Mapping[str, Section], style: ChartStyle = PAPER) -> dict[str, bytes]:
    """PNG bytes of every chart whose sections are all present and `ok`."""
    charts = {}
    for name, (needed, draw) in CHARTS.items():
        parts = [sections.get(key) for key in needed]
        if all(part is not None and part.get("status") == "ok" for part in parts):
            charts[name] = draw(*parts, style=style)
    return charts

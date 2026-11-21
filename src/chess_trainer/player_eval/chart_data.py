"""What the report charts are, without drawing them. See SPEC.md §13.14.

The report's text (and with it the player evaluation page) needs to know which sections have a
chart and the rating peaks, but not the chart code, which is imported only where charts are
drawn (`svg_charts`, in the report view's worker thread and for the PDF), so the app starts
without it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

Section = Mapping[str, Any]

MUTED = "#888888"

CHART_SECTIONS: dict[str, tuple[str, ...]] = {
    "terminations": ("terminations",),
    "rating_history": ("rating_history",),
    "time_by_phase": ("time_by_phase",),
    "schedule": ("day_of_week", "time_of_day"),
    "forks": ("forks",),
    "skewers": ("skewers",),
    "advantage": ("advantage",),
    "mistakes_by_phase": ("mistakes_by_phase",),
}
"""Chart name → the sections it is drawn from (`svg_charts.CHARTS` adds the functions)."""


@dataclass(frozen=True, slots=True)
class ChartStyle:
    """The colours a chart is drawn on and with, apart from its data colours."""

    background: str
    text: str
    """Titles, labels, axes, ticks and whiskers (drawn black on `PAPER`)."""
    muted: str
    """"n/a" and empty-chart notes, and the `n=` counts."""


PAPER = ChartStyle(background="#ffffff", text="#000000", muted=MUTED)
"""The PDF's white page: charts in black on white."""


def peak_rating(section: Section) -> int:
    return int(max(rating for _ms, rating in section["points"]))


def all_time_peak(section: Section) -> int | None:
    """The player's all-time best for the time control (never below this sample's peak);
    `None` when the report does not record it (made without a cached profile, or older)."""
    best = section.get("all_time_best")
    if not isinstance(best, int) or isinstance(best, bool):
        return None
    return max(best, peak_rating(section))

"""The report charts drawn as SVG, without Matplotlib or Qt. See SPEC.md §13.14.

`charts` draws the 8 charts from a report's sections; `plot` lays out axes, ticks and legends
as Matplotlib did; `canvas` writes the SVG; `fonts` measures and outlines the bundled DejaVu
Sans with fontTools. Imported only where charts are drawn (the report view's worker thread,
the PDF), not at startup.
"""

from chess_trainer.player_eval.svg_charts.charts import (
    CHARTS,
    advantage_chart,
    iter_charts,
    mistakes_chart,
    peak_fits,
    rating_trend_chart,
    render_charts,
    schedule_chart,
    tactic_chart,
    termination_chart,
    time_management_chart,
)

__all__ = [
    "CHARTS",
    "advantage_chart",
    "iter_charts",
    "mistakes_chart",
    "peak_fits",
    "rating_trend_chart",
    "render_charts",
    "schedule_chart",
    "tactic_chart",
    "termination_chart",
    "time_management_chart",
]

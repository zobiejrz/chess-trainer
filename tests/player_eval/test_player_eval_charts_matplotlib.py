"""The PDF's report charts, drawn by matplotlib from the fixture report's sections (no Qt: the Agg
canvas only). The report view draws SVG charts instead (`test_player_eval_charts.py`)."""

import copy
import io
import json
import struct
from pathlib import Path
from typing import Any

import pytest
from matplotlib.colors import same_color
from matplotlib.figure import Figure
from PIL import Image

from chess_trainer.player_eval import charts, report_text
from chess_trainer.player_eval.report_schema import validate_report

FIXTURE = Path(__file__).parent / "fixtures" / "report_fixture.json"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@pytest.fixture(scope="module")
def report() -> dict[str, Any]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    validate_report(data)  # the fixture is a real report
    return data  # type: ignore[no-any-return]


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == PNG_MAGIC
    width, height = struct.unpack(">II", data[16:24])
    return width, height


@pytest.mark.parametrize(
    ("name", "function", "sections"),
    [
        ("terminations", charts.termination_chart, ("terminations",)),
        ("rating", charts.rating_trend_chart, ("rating_history",)),
        ("time", charts.time_management_chart, ("time_by_phase",)),
        ("schedule", charts.schedule_chart, ("day_of_week", "time_of_day")),
        ("forks", charts.tactic_chart, ("forks",)),
        ("skewers", charts.tactic_chart, ("skewers",)),
        ("advantage", charts.advantage_chart, ("advantage",)),
        ("mistakes", charts.mistakes_chart, ("mistakes_by_phase",)),
    ],
)
def test_every_chart_draws_from_its_sections(
    report: dict[str, Any], name: str, function: Any, sections: tuple[str, ...]
) -> None:
    width, height = png_size(function(*(report["sections"][s] for s in sections)))
    assert width > 400 and height > 200, name


def test_render_charts_skips_what_is_missing_or_insufficient(report: dict[str, Any]) -> None:
    sections = copy.deepcopy(report["sections"])
    assert set(charts.render_charts(sections)) == set(charts.CHARTS)
    sections["time_of_day"] = {"status": "insufficient", "n": 0, "min": 1}
    del sections["forks"]
    drawn = charts.render_charts(sections)
    assert "schedule" not in drawn and "forks" not in drawn
    assert "skewers" in drawn


def test_empty_data_still_draws(report: dict[str, Any]) -> None:
    empty_tactics = {
        "status": "ok",
        "n": 3,
        "rows": [{"piece": p, "found": 0, "missed": 0} for p in charts.PIECES],
    }
    png_size(charts.tactic_chart(empty_tactics))
    png_size(charts.termination_chart({"status": "ok", "n": 0, "rows": []}))
    zero_mistakes = copy.deepcopy(report["sections"]["mistakes_by_phase"])
    for phase in zero_mistakes["phases"].values():
        for who in ("user", "opponent"):
            phase[who] = {c: 0.0 for c in charts.MISTAKE_CLASSES}
            phase[f"{who}_total_ci"] = None
    png_size(charts.mistakes_chart(zero_mistakes))


def test_labels_follow_the_language(report: dict[str, Any]) -> None:
    from chess_trainer import i18n

    assert charts._threshold_label(1.5) == "1.5+" and charts._threshold_label(-2.0) == "-2"
    assert i18n.tr(charts.PIECE_KEYS["knight"]) == "Knight"
    assert charts.peak_rating(report["sections"]["rating_history"]) == max(
        r for _ms, r in report["sections"]["rating_history"]["points"]
    )


DARK_STYLE = charts.ChartStyle(background="#302e2b", text="#ebe9e6", muted="#9d9994")


def corner(png: bytes) -> str:
    red, green, blue = Image.open(io.BytesIO(png)).convert("RGB").getpixel((0, 0))  # type: ignore[misc]
    return f"#{red:02x}{green:02x}{blue:02x}"


def test_charts_are_drawn_on_the_style_background(report: dict[str, Any]) -> None:
    sections = report["sections"]
    assert all(corner(png) == "#ffffff" for png in charts.render_charts(sections).values())
    styled = charts.render_charts(sections, DARK_STYLE)
    assert set(styled) == set(charts.CHARTS)
    assert all(corner(png) == DARK_STYLE.background for png in styled.values())


def test_recolor_moves_neutral_inks_and_keeps_marks() -> None:
    fig = Figure()
    ax = fig.subplots()
    bars = ax.bar([0], [1], color="#2e7d32", hatch="//", edgecolor="white")
    title = ax.set_title("title")
    note = ax.text(0, 0.5, "n=3", color=charts.SUBTLE)
    on_mark = ax.text(0, 0.2, "0.23", gid=charts.ON_MARK)
    whisker = ax.errorbar([0], [1], yerr=[0.1], fmt="none", ecolor="black", capsize=3)
    charts._recolor(fig, DARK_STYLE)
    assert same_color(fig.get_facecolor(), DARK_STYLE.background)
    assert same_color(title.get_color(), DARK_STYLE.text)
    assert same_color(note.get_color(), DARK_STYLE.muted)
    assert same_color(on_mark.get_color(), "black")
    bar = bars.patches[0]
    assert same_color(bar.get_edgecolor(), DARK_STYLE.background)
    assert same_color(bar.get_hatchcolor(), "white")  # hatching stays visible on the mark
    assert same_color(bar.get_facecolor(), "#2e7d32")
    caps = whisker.lines[1]
    assert all(same_color(cap.get_markeredgecolor(), DARK_STYLE.text) for cap in caps)


def test_all_time_peak(report: dict[str, Any]) -> None:
    section = copy.deepcopy(report["sections"]["rating_history"])
    sample_peak = charts.peak_rating(section)
    assert charts.all_time_peak(section) is None  # not recorded: the sample's peak is used
    assert report_text.peak_text(section) == f"Peak in this sample: {sample_peak}."
    section["all_time_best"] = sample_peak - 50  # never below a rating of the sample
    assert charts.all_time_peak(section) == sample_peak
    section["all_time_best"] = sample_peak + 15
    assert charts.peak_fits(section, sample_peak + 15)
    assert report_text.peak_text(section) == f"All-time peak: {sample_peak + 15}."
    png_size(charts.rating_trend_chart(section))
    section["all_time_best"] = sample_peak + 400  # named in the legend, not drawn
    assert not charts.peak_fits(section, sample_peak + 400)
    png_size(charts.rating_trend_chart(section))
    section["all_time_best"] = "2000"  # not an int: ignored
    assert charts.all_time_peak(section) is None

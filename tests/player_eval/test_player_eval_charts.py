"""Report charts as SVG from the fixture report's sections (no Qt: the documents are parsed)."""

import copy
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from chess_trainer.player_eval import report_text, svg_charts
from chess_trainer.player_eval.chart_data import PAPER, ChartStyle
from chess_trainer.player_eval.report_schema import validate_report
from chess_trainer.player_eval.svg_charts import charts, fonts, plot

FIXTURE = Path(__file__).parent / "fixtures" / "report_fixture.json"
NS = {"svg": "http://www.w3.org/2000/svg"}
DPI = 110
"""The pixels per inch the PNG charts were drawn at: the sizes below are theirs."""


@pytest.fixture(scope="module")
def report() -> dict[str, Any]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    validate_report(data)  # the fixture is a real report
    return data  # type: ignore[no-any-return]


def parse(data: bytes) -> ET.Element:
    root = ET.fromstring(data)
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    return root


def svg_size(data: bytes) -> tuple[float, float]:
    """The chart's size in pixels at `DPI` (its width and height are in points)."""
    root = parse(data)
    width, height = (float(root.attrib[key].removesuffix("pt")) for key in ("width", "height"))
    view = [float(v) for v in root.attrib["viewBox"].split()]
    assert view[2:] == [width, height]
    return width * DPI / 72, height * DPI / 72


def texts(data: bytes) -> list[ET.Element]:
    """Every text of the chart (a group of glyphs labelled with the text)."""
    return parse(data).findall(".//svg:g[@aria-label]", NS)


def labels(data: bytes) -> list[str]:
    return [group.attrib["aria-label"] for group in texts(data)]


def text(data: bytes, label: str) -> ET.Element:
    found = [group for group in texts(data) if group.attrib["aria-label"] == label]
    assert found, label
    return found[0]


def paths(data: bytes) -> list[ET.Element]:
    return parse(data).findall("svg:path", NS)


def background(data: bytes) -> str:
    root = parse(data)
    rect = root.find("svg:rect[@class='background']", NS)
    assert rect is not None
    covered = [rect.attrib[key] for key in ("x", "y", "width", "height")]
    assert covered == root.attrib["viewBox"].split()  # the whole chart
    return rect.attrib["fill"]


def translate(group: ET.Element) -> tuple[float, float]:
    found = re.match(r"translate\(([-\d.]+) ([-\d.]+)\)", group.attrib["transform"])
    assert found is not None
    return float(found[1]), float(found[2])


@pytest.mark.parametrize(
    ("name", "function", "sections"),
    [
        ("terminations", svg_charts.termination_chart, ("terminations",)),
        ("rating", svg_charts.rating_trend_chart, ("rating_history",)),
        ("time", svg_charts.time_management_chart, ("time_by_phase",)),
        ("schedule", svg_charts.schedule_chart, ("day_of_week", "time_of_day")),
        ("forks", svg_charts.tactic_chart, ("forks",)),
        ("skewers", svg_charts.tactic_chart, ("skewers",)),
        ("advantage", svg_charts.advantage_chart, ("advantage",)),
        ("mistakes", svg_charts.mistakes_chart, ("mistakes_by_phase",)),
    ],
)
def test_every_chart_draws_from_its_sections(
    report: dict[str, Any], name: str, function: Any, sections: tuple[str, ...]
) -> None:
    width, height = svg_size(function(*(report["sections"][s] for s in sections)))
    assert width > 400 and height > 200, name


def test_render_charts_skips_what_is_missing_or_insufficient(report: dict[str, Any]) -> None:
    sections = copy.deepcopy(report["sections"])
    assert set(svg_charts.render_charts(sections)) == set(svg_charts.CHARTS)
    sections["time_of_day"] = {"status": "insufficient", "n": 0, "min": 1}
    del sections["forks"]
    drawn = svg_charts.render_charts(sections)
    assert "schedule" not in drawn and "forks" not in drawn
    assert "skewers" in drawn


def test_empty_data_still_draws(report: dict[str, Any]) -> None:
    empty_tactics = {
        "status": "ok",
        "n": 3,
        "rows": [{"piece": p, "found": 0, "missed": 0} for p in charts.PIECES],
    }
    tactics = svg_charts.tactic_chart(empty_tactics)
    svg_size(tactics)
    assert labels(tactics) == ["None found or missed"]
    terminations = svg_charts.termination_chart({"status": "ok", "n": 0, "rows": []})
    svg_size(terminations)
    assert labels(terminations) == ["No games", "As White", "No games", "As Black"]
    zero_mistakes = copy.deepcopy(report["sections"]["mistakes_by_phase"])
    for phase in zero_mistakes["phases"].values():
        for who in ("user", "opponent"):
            phase[who] = {c: 0.0 for c in charts.MISTAKE_CLASSES}
            phase[f"{who}_total_ci"] = None
    mistakes = svg_charts.mistakes_chart(zero_mistakes)
    svg_size(mistakes)
    assert labels(mistakes).count("0.00") == 8
    marks = [p for p in paths(mistakes) if p.attrib.get("fill") in charts.MISTAKE_COLORS.values()]
    assert len(marks) == len(charts.MISTAKE_CLASSES)  # the legend's, no bars


def test_labels_follow_the_language(report: dict[str, Any]) -> None:
    from chess_trainer import i18n

    assert charts._threshold_label(1.5) == "1.5+" and charts._threshold_label(-2.0) == "-2"
    assert i18n.tr(charts.PIECE_KEYS["knight"]) == "Knight"
    assert "Knight" in labels(svg_charts.tactic_chart(report["sections"]["forks"]))
    assert charts.peak_rating(report["sections"]["rating_history"]) == max(
        r for _ms, r in report["sections"]["rating_history"]["points"]
    )


DARK_STYLE = ChartStyle(background="#302e2b", text="#ebe9e6", muted="#9d9994")
LIGHT_STYLE = ChartStyle(background="#efeeec", text="#262421", muted="#76726d")


def test_charts_are_drawn_on_the_style_background(report: dict[str, Any]) -> None:
    sections = report["sections"]
    assert all(background(svg) == "#ffffff" for svg in svg_charts.render_charts(sections).values())
    styled = svg_charts.render_charts(sections, DARK_STYLE)
    assert set(styled) == set(svg_charts.CHARTS)
    assert all(background(svg) == DARK_STYLE.background for svg in styled.values())


def _after(elements: list[ET.Element], fill: str) -> list[ET.Element]:
    """The paths drawn right after each path filled with `fill` (its hatch, its outline)."""
    return [elements[i + 1] for i, p in enumerate(elements[:-1]) if p.attrib.get("fill") == fill]


def test_the_style_moves_neutral_inks_and_keeps_marks(report: dict[str, Any]) -> None:
    advantage = svg_charts.advantage_chart(report["sections"]["advantage"], DARK_STYLE)
    assert background(advantage) == DARK_STYLE.background
    assert text(advantage, "Advantage capitalization").attrib["fill"] == DARK_STYLE.text
    assert text(advantage, "n=30").attrib["fill"] == DARK_STYLE.muted
    mistakes = svg_charts.mistakes_chart(report["sections"]["mistakes_by_phase"], DARK_STYLE)
    on_mark = [g for g in texts(mistakes) if g.attrib.get("class") == charts.ON_MARK]
    assert on_mark and all(g.attrib["fill"] == "#000000" for g in on_mark)
    shapes = paths(advantage)
    assert any(p.attrib.get("fill") == "#2e7d32" for p in shapes)  # the marks keep their colour
    red = [p for p in shapes if p.attrib.get("fill") == "#c62828"]
    assert red
    hatches = _after(shapes, "#c62828")
    assert all(h.attrib["fill"] == "url(#hatch-slash)" for h in hatches)
    outlines = _after(shapes, "url(#hatch-slash)")
    assert outlines and all(p.attrib["stroke"] == DARK_STYLE.background for p in outlines)
    pattern = parse(advantage).find(".//svg:pattern[@id='hatch-slash']/svg:path", NS)
    assert pattern is not None and pattern.attrib["stroke"] == "#ffffff"  # visible on the mark
    whiskers = [p for p in shapes if "h8" in p.attrib["d"]]  # capped 4 pt each side
    assert len(whiskers) == 2
    assert all(p.attrib["stroke"] == DARK_STYLE.text for p in whiskers)


def test_losses_are_hatched_and_draws_dotted(report: dict[str, Any]) -> None:
    sections = report["sections"]
    schedule = svg_charts.schedule_chart(sections["day_of_week"], sections["time_of_day"])
    shapes = paths(schedule)
    assert {h.attrib["fill"] for h in _after(shapes, "#c62828")} == {"url(#hatch-slash)"}
    assert {h.attrib["fill"] for h in _after(shapes, "#9e9e9e")} == {"url(#hatch-dots)"}
    assert not [h for h in _after(shapes, "#2e7d32") if "url(#" in h.attrib.get("fill", "")]
    dots = parse(schedule).findall(".//svg:pattern[@id='hatch-dots']/svg:circle", NS)
    assert dots and {dot.attrib["fill"] for dot in dots} == {"#ffffff"}
    assert labels(schedule)[-3:] == ["Win", "Draw", "Loss"]  # the shared legend
    donuts = svg_charts.termination_chart(sections["terminations"])
    wedges = paths(donuts)
    assert {h.attrib["fill"] for h in _after(wedges, "#c62828")} == {"url(#hatch-slash)"}
    assert {h.attrib["fill"] for h in _after(wedges, "#9e9e9e")} == {"url(#hatch-dots)"}


def test_whiskers_are_capped(report: dict[str, Any]) -> None:
    sections = report["sections"]
    time = svg_charts.time_management_chart(sections["time_by_phase"])
    caps = sum(p.attrib["d"].count("h6") for p in paths(time))  # 3 pt each side
    assert caps == 2 * 2 * len(charts.PHASE_GROUPS)  # two ends, two players, each phase
    schedule = svg_charts.schedule_chart(sections["day_of_week"], sections["time_of_day"])
    caps = sum(p.attrib["d"].count("h8") for p in paths(schedule))
    assert caps == 2 * (7 + 4)


def test_the_mistakes_axis_is_logarithmic(report: dict[str, Any]) -> None:
    mistakes = svg_charts.mistakes_chart(report["sections"]["mistakes_by_phase"])
    heights = [translate(text(mistakes, f"10{e}"))[1] for e in ("\u22121", "0", "1")]
    assert heights[0] > heights[1] > heights[2]  # upwards
    assert heights[0] - heights[1] == pytest.approx(heights[1] - heights[2], abs=0.02)
    minor = [p for p in paths(mistakes) if p.attrib.get("stroke-width") == "0.6"]
    assert len(minor) == 1 and minor[0].attrib["d"].count("h-2") > 8  # 2…9 between decades


def test_the_rating_axis_has_dates_and_the_peak_is_dotted(report: dict[str, Any]) -> None:
    rating = svg_charts.rating_trend_chart(report["sections"]["rating_history"])
    days = [f"2024-06-{day:02d}" for day in range(7, 16)]
    assert [label for label in labels(rating) if label.startswith("2024-")] == days
    assert "rotate(-30)" in text(rating, days[0]).attrib["transform"]
    dashes = {p.attrib.get("stroke"): p.attrib.get("stroke-dasharray") for p in paths(rating)}
    assert dashes[charts.PEAK_COLOR] == "1.5 2.47"  # dotted, 1.5 pt
    assert dashes[charts.TREND_COLORS["up"]] == "7.4 3.2"  # dashed, 2 pt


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
    drawn = svg_charts.rating_trend_chart(section)
    svg_size(drawn)
    assert f"All-time peak ({sample_peak + 15})" in labels(drawn)
    assert any(p.attrib.get("stroke") == charts.PEAK_COLOR for p in paths(drawn))
    section["all_time_best"] = sample_peak + 400  # named in the legend, not drawn
    assert not charts.peak_fits(section, sample_peak + 400)
    named = svg_charts.rating_trend_chart(section)
    svg_size(named)
    assert f"All-time peak: {sample_peak + 400} (above the chart)" in labels(named)
    drawn_lines = [p for p in paths(named) if p.attrib.get("stroke") == charts.PEAK_COLOR]
    assert len(drawn_lines) == 1  # the legend's line only
    section["all_time_best"] = "2000"  # not an int: ignored
    assert charts.all_time_peak(section) is None


# --- styles and determinism ------------------------------------------------------------------


@pytest.mark.parametrize("style", [LIGHT_STYLE, DARK_STYLE], ids=["light", "dark"])
def test_light_and_dark_styles(report: dict[str, Any], style: ChartStyle) -> None:
    """Text in the style's text or muted colour, except labels on marks (black) and the
    counts inside the schedule's bars (white); axes and whiskers in its text colour; the
    outlines between marks in its background."""
    for name, svg in svg_charts.render_charts(report["sections"], style).items():
        assert background(svg) == style.background, name
        for group in texts(svg):
            expected = {style.text, style.muted}
            if group.attrib.get("class") == charts.ON_MARK:
                expected = {"#000000"}
            elif name == "schedule" and group.attrib["aria-label"].isdigit():
                expected = {style.text, "#ffffff"}  # tick labels, counts
            assert group.attrib["fill"] in expected, (name, group.attrib["aria-label"])
        strokes = {p.attrib.get("stroke") for p in paths(svg)} - {None}
        assert strokes <= {style.text, style.background, *_line_colours()}, name


def _line_colours() -> set[str]:
    return {charts.RATING_COLOR, charts.PEAK_COLOR, *charts.TREND_COLORS.values()}


def test_paper_keeps_its_two_greys(report: dict[str, Any]) -> None:
    advantage = svg_charts.advantage_chart(report["sections"]["advantage"])
    assert text(advantage, "n=30").attrib["fill"] == plot.SUBTLE
    assert text(advantage, "Advantage capitalization").attrib["fill"] == PAPER.text
    section = copy.deepcopy(report["sections"]["advantage"])
    section["capitalization"][0].update(games=0, converted=0, rate_ci=None)
    assert text(svg_charts.advantage_chart(section), "n/a").attrib["fill"] == PAPER.muted


def test_charts_are_deterministic(report: dict[str, Any]) -> None:
    """The same sections give the same bytes, also in another process (another hash seed)."""
    sections = report["sections"]
    first = svg_charts.render_charts(sections, DARK_STYLE)
    assert svg_charts.render_charts(copy.deepcopy(sections), DARK_STYLE) == first
    digest = hashlib.sha256(b"".join(first[name] for name in sorted(first))).hexdigest()
    style = f"{DARK_STYLE.background!r}, {DARK_STYLE.text!r}, {DARK_STYLE.muted!r}"
    code = (
        "import hashlib, json\n"
        "from chess_trainer.player_eval.chart_data import ChartStyle\n"
        "from chess_trainer.player_eval.svg_charts import render_charts\n"
        f"sections = json.loads(open({str(FIXTURE)!r}, encoding='utf-8').read())['sections']\n"
        f"charts = render_charts(sections, ChartStyle({style}))\n"
        "data = b''.join(charts[name] for name in sorted(charts))\n"
        "print(hashlib.sha256(data).hexdigest())\n"
    )
    env = {**os.environ, "PYTHONHASHSEED": "12345"}
    result = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True, env=env
    )
    assert result.stdout.strip() == digest


# --- text ------------------------------------------------------------------------------------


def test_text_is_measured_with_the_bundled_font() -> None:
    face = fonts.face()
    assert face.units == 2048
    plain = fonts.layout("AV", 10)
    assert plain.width < fonts.layout("A", 10).width + fonts.layout("V", 10).width  # kerned
    line = fonts.layout("n=30", 10)
    assert line.ascent == pytest.approx(1556 / 204.8) and line.descent == pytest.approx(426 / 204.8)
    assert fonts.layout("Knight", 10).width == pytest.approx(32.2, abs=0.1)  # Matplotlib's
    assert fonts.layout("Bold", 10, bold=True).width > fonts.layout("Bold", 10).width
    assert face.outline(face.glyph(" ")) == "" and face.outline(face.glyph("K"))
    assert face.glyph("\u6f22") == ".notdef"  # not in DejaVu Sans: the empty box


def test_drawn_text_is_where_it_was_measured(report: dict[str, Any]) -> None:
    """Right-aligned tick labels end at one x: each glyph is placed at its measured advance,
    so the drawn text is exactly as wide as measured."""
    forks = svg_charts.tactic_chart(report["sections"]["forks"])
    ends = set()
    for label in ("0", "10", "20", "30", "40"):
        group = text(forks, label)
        laid = fonts.layout(label, 10)
        uses = group.findall("svg:use", NS)
        assert len(uses) == len(laid.glyphs)
        for use, glyph in zip(uses, laid.glyphs, strict=True):
            offset = re.search(r"matrix\(\S+ 0 0 \S+ ([-\d.]+) ", use.attrib["transform"])
            assert offset is not None and float(offset[1]) == pytest.approx(glyph.x, abs=0.01)
        ends.add(round(translate(group)[0] + laid.width, 1))
    assert len(ends) == 1


# --- ticks (Matplotlib's, recorded from Matplotlib 3.11.2) -------------------------------------


@pytest.mark.parametrize(
    ("limits", "bins", "ticks", "texts"),
    [
        ((0, 45.15), 9, [0, 10, 20, 30, 40, 50], ["0", "10", "20", "30", "40", "50"]),
        ((0, 118), 9, [0, 20, 40, 60, 80, 100, 120], ["0", "20", "40", "60", "80", "100", "120"]),
        ((1471.8, 1564.2), 9, [1460, 1480, 1500, 1520, 1540, 1560, 1580], None),
        ((0, 0.37), 4, [0, 0.1, 0.2, 0.3, 0.4], ["0.0", "0.1", "0.2", "0.3", "0.4"]),
        (
            (-0.05, 0.05),
            9,
            [-0.06, -0.04, -0.02, 0, 0.02, 0.04, 0.06],
            ["\u22120.06", "\u22120.04", "\u22120.02", "0.00", "0.02", "0.04", "0.06"],
        ),
    ],
)
def test_linear_ticks(
    limits: tuple[float, float], bins: int, ticks: list[float], texts: list[str] | None
) -> None:
    found = plot.max_n_ticks(*limits, bins)
    assert found == pytest.approx(ticks)
    if texts is not None:
        assert plot.scalar_labels(found) == texts


def _days(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> float:
    moment = dt.datetime(year, month, day, hour, minute, tzinfo=dt.UTC)
    return (moment - dt.datetime(1970, 1, 1, tzinfo=dt.UTC)).total_seconds() / 86400


@pytest.mark.parametrize(
    ("start", "stop", "texts"),
    [
        ((2024, 6, 6, 9), (2024, 6, 15, 15), [f"2024-06-{d:02d}" for d in range(7, 16)]),
        ((2023, 11, 20), (2024, 6, 3), ["2023-12", *[f"2024-{m:02d}" for m in range(1, 7)]]),
        (
            (2024, 3, 1, 18, 5),
            (2024, 3, 2, 1, 40),
            ["03-01 19", "03-01 20", "03-01 21", "03-01 22", "03-01 23", "03-02 00", "03-02 01"],
        ),
        ((2019, 5, 1), (2026, 2, 1), [str(year) for year in range(2020, 2027)]),
        (
            (2024, 1, 6, 8),
            (2024, 2, 2, 19),
            [
                "2024-01-09",
                "2024-01-13",
                "2024-01-17",
                "2024-01-21",
                "2024-01-25",
                "2024-01-29",
                "2024-02-01",
            ],
        ),
    ],
)
def test_date_ticks(start: tuple[int, ...], stop: tuple[int, ...], texts: list[str]) -> None:
    _values, found = plot.date_ticks(_days(*start), _days(*stop))
    assert found == texts


def test_log_ticks() -> None:
    _majors, minors, runs = plot.log_ticks(0.046, 16.25, 12)  # the fixture's mistakes axis
    shown = {v: "".join(r.text for r in label) for v, label in runs.items() if 0.046 <= v <= 16.25}
    assert shown == {0.1: "10\u22121", 1.0: "100", 10.0: "101"}
    assert {v for v in minors if 0.046 <= v <= 16.25} >= {0.05, 0.2, 0.9, 2.0, 9.0}
    _majors, _minors, runs = plot.log_ticks(0.0109, 0.3004, 12)  # one decade in view
    shown = {
        round(v, 6): "".join(r.text for r in label)
        for v, label in runs.items()
        if 0.0109 <= v <= 0.3004
    }
    assert shown == {
        0.1: "10\u22121",
        0.02: "2\u00d710\u22122",
        0.03: "3\u00d710\u22122",
        0.04: "4\u00d710\u22122",
        0.06: "6\u00d710\u22122",
        0.2: "2\u00d710\u22121",
        0.3: "3\u00d710\u22121",
    }

"""Report charts from the fixture report's sections (no Qt: the Agg canvas only)."""

import copy
import json
import struct
from pathlib import Path
from typing import Any

import pytest

from chess_puzzle_trainer.player_eval import charts
from chess_puzzle_trainer.player_eval.report_schema import validate_report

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
    from chess_puzzle_trainer import i18n

    assert charts._threshold_label(1.5) == "1.5+" and charts._threshold_label(-2.0) == "-2"
    assert i18n.tr(charts.PIECE_KEYS["knight"]) == "Knight"
    assert charts.peak_rating(report["sections"]["rating_history"]) == max(
        r for _ms, r in report["sections"]["rating_history"]["points"]
    )

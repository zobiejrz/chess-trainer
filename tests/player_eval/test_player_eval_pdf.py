"""The report PDF, from the report JSON alone: the fixture report and a minimal one."""

import copy
import io
import json
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader
from pypdf.generic import DictionaryObject

from chess_trainer.i18n import tr
from chess_trainer.player_eval.pdf import build_pdf, collapse_rare_openings, write_pdf
from chess_trainer.player_eval.report_schema import validate_report
from chess_trainer.player_eval.report_text import pdf_file_name
from chess_trainer.player_eval.svg_charts import render_charts

FIXTURE = Path(__file__).parent / "fixtures" / "report_fixture.json"
BASIC = (
    "results_by_color",
    "openings",
    "terminations",
    "opponent_rating",
    "rating_history",
    "day_of_week",
    "time_of_day",
    "time_by_phase",
    "time_advantage",
)


def fixture_report() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def minimal_report() -> dict[str, Any]:
    """No games at all: every section insufficient, no engine, nothing to draw."""
    report = fixture_report()
    meta = report["meta"]
    meta.update(actual_games=0, date_range=None, engine=None, excluded={})
    report["games"] = []
    report["sections"] = {name: {"status": "insufficient", "n": 0, "min": 1} for name in BASIC}
    report["sections"]["rating_history"]["min"] = 2
    report["warnings"] = []
    return report


def text_of(pdf: bytes) -> tuple[int, str]:
    reader = PdfReader(io.BytesIO(pdf))
    # pypdf may space out justified words; normalise to single spaces
    text = " ".join(" ".join(page.extract_text().split()) for page in reader.pages)
    return len(reader.pages), text


def squash(text: str) -> str:
    return " ".join(text.split())


def drawing(pdf: bytes) -> tuple[int, int]:
    """The raster images and the tiling patterns (the charts' hatching) on the pages of `pdf`."""
    images = patterns = 0
    for page in PdfReader(io.BytesIO(pdf)).pages:
        resources = page["/Resources"].get_object()
        assert isinstance(resources, DictionaryObject)
        xobjects = resources.get("/XObject", DictionaryObject()).get_object()
        images += sum(xobjects[name]["/Subtype"] == "/Image" for name in xobjects)
        patterns += len(resources.get("/Pattern", DictionaryObject()).get_object())
    return images, patterns


@pytest.fixture(scope="module")
def full_pdf() -> tuple[int, str]:
    report = fixture_report()
    validate_report(report)
    return text_of(build_pdf(report))  # type: ignore[arg-type]


def test_fixture_report(full_pdf: tuple[int, str]) -> None:
    pages, text = full_pdf
    assert pages >= 6
    for expected in (
        "Blitz · last 40 games · 30 of 40 requested games",
        "This report has 30 of 40 requested games.",
        tr("player_eval.view.title_results"),
        tr("player_eval.view.title_opening_quality"),
        tr("player_eval.pdf.group", color="As White", group=tr("player_eval.pdf.best_played")),
        tr("player_eval.view.title_mistakes"),
        tr("player_eval.view.low_sample", count=17),
        # a Wilson interval from the report, not recomputed
        tr("player_eval.view.rate_ci", rate="33%", low="15%", high="58%"),
        tr("player_eval.pdf.page", page=pages),
    ):
        assert squash(expected) in text, expected
    assert squash(tr("player_eval.method.forks", multipv=3))[:80] in text
    assert squash(tr("player_eval.pdf.caption_schedule"))[:80] in text


def test_minimal_insufficient_report() -> None:
    report = minimal_report()
    validate_report(report)
    assert render_charts(report["sections"]) == {}
    pages, text = text_of(build_pdf(report))  # type: ignore[arg-type]
    assert pages == 1
    assert "This report has 0 of 40 requested games." in text
    assert squash(tr("player_eval.view.insufficient", count=0, minimum=1)) in text
    assert squash(tr("player_eval.view.insufficient", count=0, minimum=2)) in text
    assert squash(tr("player_eval.view.no_engine")) in text
    assert tr("player_eval.view.title_schedule") in text


def test_given_charts_are_used(tmp_path: Path) -> None:
    report = fixture_report()
    charts = render_charts(report["sections"])
    path = tmp_path / "out" / "report.pdf"
    write_pdf(path, report, charts)  # type: ignore[arg-type]
    assert path.read_bytes().startswith(b"%PDF")
    assert [p.name for p in path.parent.iterdir()] == ["report.pdf"]  # written atomically
    without_charts = build_pdf(report, {})  # type: ignore[arg-type]
    assert len(without_charts) < path.stat().st_size / 2
    # the charts are vector drawings (hatched with tiling patterns), not images
    images, patterns = drawing(path.read_bytes())
    assert images == 0 and patterns > 0
    assert drawing(without_charts) == (0, 0)


def test_rare_openings_are_folded() -> None:
    families: list[dict[str, Any]] = [
        {
            "family": "Big",
            "eco": "B00",
            "win": 5,
            "draw": 0,
            "loss": 1,
            "games": 6,
            "win_rate_ci": [0.4, 0.97],
            "children": [],
        },
        {
            "family": "Rare A",
            "eco": "A00",
            "win": 1,
            "draw": 0,
            "loss": 0,
            "games": 1,
            "win_rate_ci": [0.2, 1.0],
            "children": [],
        },
        {
            "family": "",
            "eco": None,
            "win": 0,
            "draw": 1,
            "loss": 1,
            "games": 2,
            "win_rate_ci": [0.0, 0.66],
            "children": [],
        },
    ]
    folded, collapsed = collapse_rare_openings(families)
    assert collapsed and [f["family"] for f in folded] == ["Big", "Other"]
    other = folded[1]
    assert (other["win"], other["draw"], other["loss"], other["games"]) == (1, 1, 1, 3)
    assert [c["label"] for c in other["children"]] == ["Unknown opening", "Rare A [A00]"]
    single, collapsed = collapse_rare_openings(families[:2])
    assert not collapsed and single == families[:2]


def test_file_name() -> None:
    meta = copy.deepcopy(fixture_report()["meta"])
    assert pdf_file_name(meta) == "2024-06-15 Me report.pdf"

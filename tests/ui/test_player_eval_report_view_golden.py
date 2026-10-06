"""Golden test: the report view of the fixture report, rendered offscreen, from JSON alone.

The view's structure — title, meta lines, banners, and per block its state, title, notes,
whether its chart was drawn, its tables' shapes and headers — is compared with
`golden/report_view_<name>.json`. Pixels are not compared (they depend on the platform's
fonts and the matplotlib version); every chart must have been drawn and the whole view
painted. Set `UPDATE_GOLDEN=1` to rewrite the golden files after an intended change.
"""

import copy
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtWidgets import QTableWidget, QTableWidgetItem, QTreeWidget
from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.player_eval.charts import CHARTS
from chess_puzzle_trainer.player_eval.report_schema import ALGORITHM_VERSION, validate_report
from chess_puzzle_trainer.ui.player_eval.report_view import ENGINE_SECTIONS, ReportView

FIXTURE = Path(__file__).parents[1] / "player_eval" / "fixtures" / "report_fixture.json"
GOLDEN = Path(__file__).parent / "golden"
REPORT_ID = uuid.UUID("0f0f0f0f-1111-2222-3333-444455556666")


def full_report() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def limited_report() -> dict[str, Any]:
    """Without engine analysis, a section short of games, an incomplete download, made by an
    earlier version of the statistics."""
    report = copy.deepcopy(full_report())
    for name in ENGINE_SECTIONS:
        del report["sections"][name]
    report["meta"]["engine"] = None
    report["sections"]["time_advantage"] = {"status": "insufficient", "n": 0, "min": 1}
    report["warnings"] = [w for w in report["warnings"] if w["section"] != "time_advantage"] + [
        {"code": "download_incomplete", "section": "games"}
    ]
    report["algorithm_version"] = ALGORITHM_VERSION - 1
    return report


def _table(widget: QTableWidget | QTreeWidget) -> dict[str, Any]:
    def text(item: QTableWidgetItem | None) -> str:
        return item.text() if item is not None else ""

    if isinstance(widget, QTableWidget):
        columns = range(widget.columnCount())
        return {
            "rows": widget.rowCount(),
            "headers": [text(widget.horizontalHeaderItem(c)) for c in columns],
            "first_row": [text(widget.item(0, c)) for c in columns] if widget.rowCount() else [],
        }
    header = widget.headerItem()
    top = widget.topLevelItem(0)
    columns = range(widget.columnCount())
    return {
        "rows": widget.topLevelItemCount(),
        "headers": [header.text(c) for c in columns],
        "first_row": [top.text(c) for c in columns] if top is not None else [],
    }


def snapshot(view: ReportView) -> dict[str, Any]:
    blocks = []
    for key, block in view.blocks.items():
        chart = None
        if block.chart is not None:
            pixmap = block.chart.pixmap()
            chart = "drawn" if not pixmap.isNull() and pixmap.width() > 300 else "missing"
        blocks.append(
            {
                "key": key,
                "state": block.state,
                "title": block.title.text(),
                "notes": [note.text() for note in block.notes],
                "chart": chart,
                "tables": [_table(table) for table in block.tables],
            }
        )
    return {
        "title": view.title.text(),
        "meta": view.meta.text().splitlines(),
        "banners": [banner.text() for banner in view.banners],
        "blocks": blocks,
    }


@pytest.mark.parametrize(("name", "build"), [("full", full_report), ("limited", limited_report)])
def test_report_view_matches_golden(qtbot: QtBot, tmp_path: Path, name: str, build: Any) -> None:
    report = build()
    validate_report(report)
    view = ReportView()
    qtbot.addWidget(view)
    view.resize(980, 900)
    view.show()
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.show_report(REPORT_ID, report)
    assert not view.charts_pending

    picture = view.grab()  # the whole view paints offscreen
    assert picture.width() > 500 and picture.height() > 500
    picture.save(str(tmp_path / f"report_view_{name}.png"))

    actual = snapshot(view)
    charts = [b for b in actual["blocks"] if b["chart"] is not None]
    assert charts and all(b["chart"] == "drawn" for b in charts)
    if name == "full":
        assert {b["key"] for b in charts} == set(CHARTS)

    golden = GOLDEN / f"report_view_{name}.json"
    if os.environ.get("UPDATE_GOLDEN"):
        golden.parent.mkdir(exist_ok=True)
        golden.write_text(json.dumps(actual, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    expected = json.loads(golden.read_text(encoding="utf-8"))
    assert actual == expected


def test_limited_report_states(qtbot: QtBot) -> None:
    """What the limited golden must show, stated directly."""
    view = ReportView()
    qtbot.addWidget(view)
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.show_report(REPORT_ID, limited_report())  # type: ignore[arg-type]
    blocks = view.blocks
    assert blocks["time_advantage"].state == "insufficient" and not blocks["time_advantage"].tables
    assert blocks["engine"].state == "missing"
    assert not any(name in blocks for name in ENGINE_SECTIONS)
    banners = [b.text() for b in view.banners]
    assert banners[0] == "This report has 30 of 40 requested games."
    assert any("could not be downloaded" in b for b in banners)
    assert any("earlier version" in b for b in banners)

"""Golden test: the report view of the fixture report, rendered offscreen, from JSON alone.

The view's structure — title, meta lines, banners, and per block its state, title, notes,
whether its chart was drawn, its tables' shapes and headers — is compared with
`golden/report_view_<name>.json`. Pixels are not compared (they depend on the platform's
fonts and the Qt version); every chart must have been drawn and the whole view
painted. Set `UPDATE_GOLDEN=1` to rewrite the golden files after an intended change.
"""

import copy
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QScrollArea, QTableWidget, QTableWidgetItem, QTreeWidget
from pytestqt.qtbot import QtBot

from chess_trainer.i18n import Language
from chess_trainer.player_eval.chart_data import PAPER
from chess_trainer.player_eval.report_schema import ALGORITHM_VERSION, validate_report
from chess_trainer.player_eval.svg_charts import CHARTS
from chess_trainer.ui.appearance import DARK, make_palette
from chess_trainer.ui.player_eval import report_view
from chess_trainer.ui.player_eval.report_view import (
    ENGINE_SECTIONS,
    ReportView,
    breakable_path,
    chart_key,
    chart_style,
)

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


def _corner(svg: bytes) -> str:
    image = report_view.render_svg(svg, 100)
    assert image is not None
    return image.pixelColor(0, 0).name()


def test_charts_are_centred_and_on_the_window_colour(qtbot: QtBot) -> None:
    view = ReportView()
    qtbot.addWidget(view)
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.show_report(REPORT_ID, full_report())  # type: ignore[arg-type]
    window = view.palette().color(QPalette.ColorRole.Window).name()
    assert view.charts_style == chart_style(view.palette())
    for block in view.blocks.values():
        if block.chart is not None:
            assert block.chart.alignment() & Qt.AlignmentFlag.AlignHCenter
    assert all(_corner(svg) == window for svg in view.charts.values())


def test_charts_follow_a_palette_change(qtbot: QtBot) -> None:
    view = ReportView()
    qtbot.addWidget(view)
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.show_report(REPORT_ID, full_report())  # type: ignore[arg-type]
    dark = make_palette(DARK)
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.setPalette(dark)
    assert view.charts_style == chart_style(dark)
    assert all(_corner(svg) == DARK.window for svg in view.charts.values())


def test_charts_are_shown_one_by_one_as_they_are_drawn(qtbot: QtBot) -> None:
    view = ReportView()
    qtbot.addWidget(view)
    shown: list[int] = []  # charts on screen each time one arrives
    view._chart_signals.drawn.connect(
        lambda *_args: shown.append(sum(b._svg is not None for b in view.blocks.values()))
    )
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.show_report(REPORT_ID, full_report())  # type: ignore[arg-type]
    assert len(shown) == len(CHARTS)
    assert shown == list(range(1, len(CHARTS) + 1))  # each was shown before the next


def test_a_report_opened_again_shows_its_charts_at_once(qtbot: QtBot) -> None:
    view = ReportView()
    qtbot.addWidget(view)
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.show_report(REPORT_ID, full_report())  # type: ignore[arg-type]
    first = dict(view.charts)
    with qtbot.waitSignal(view.charts_ready, timeout=1):  # emitted inside `show_report`
        view.show_report(REPORT_ID, full_report())  # type: ignore[arg-type]
    assert not view.charts_pending and view._task is None
    assert view.charts == first
    assert all(b.chart is None or b._svg is not None for b in view.blocks.values())


def test_charts_are_kept_per_content_colours_and_language(monkeypatch: Any) -> None:
    sections = full_report()["sections"]
    key = chart_key(sections, PAPER)
    assert chart_key(copy.deepcopy(sections), PAPER) == key  # the content, not the object
    changed = copy.deepcopy(sections)
    changed.pop(next(iter(changed)))
    assert chart_key(changed, PAPER) != key
    dark = chart_style(make_palette(DARK))
    assert chart_key(sections, dark) != key
    monkeypatch.setattr(
        report_view, "current_language", lambda: Language("de", "Deutsch", "German")
    )
    assert chart_key(sections, PAPER) != key


def test_a_shown_report_stops_fitting_its_layout(qtbot: QtBot, monkeypatch: Any) -> None:
    """Refitting must not post the `LayoutRequest` that refits it again: that loop kept a
    core busy (and the chart worker waiting for the GIL) while a report was open."""
    view = ReportView()
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setWidget(view)
    qtbot.addWidget(scroll)
    scroll.resize(640, 800)
    scroll.show()
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.show_report(REPORT_ID, full_report())  # type: ignore[arg-type]
    qtbot.wait(100)  # let the charts' own layout requests settle
    fits = 0
    fit = view._fit

    def counted(**kwargs: bool) -> None:
        nonlocal fits
        fits += 1
        fit(**kwargs)

    monkeypatch.setattr(view, "_fit", counted)
    qtbot.wait(300)
    assert fits <= 2


def test_the_minimum_height_follows_a_new_width(qtbot: QtBot) -> None:
    """The minimum height is the content's height at the view's width: it changes when the
    width does (charts scale, tables wrap) and comes back with it."""
    view = ReportView()
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setWidget(view)
    qtbot.addWidget(scroll)
    scroll.resize(1200, 800)
    scroll.show()
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.show_report(REPORT_ID, full_report())  # type: ignore[arg-type]
    qtbot.wait(50)
    layout = view.layout()
    assert layout is not None

    def fits() -> bool:
        return view.minimumHeight() == layout.totalHeightForWidth(view.width())

    qtbot.waitUntil(fits)
    wide = view.minimumHeight()
    scroll.resize(420, 800)
    qtbot.waitUntil(lambda: fits() and view.minimumHeight() != wide)
    scroll.resize(1200, 800)
    qtbot.waitUntil(lambda: fits() and view.minimumHeight() == wide)


def test_a_narrow_view_never_scrolls_sideways(qtbot: QtBot) -> None:
    """Charts scale down, table columns shrink and wrap, the PDF status wraps."""
    view = ReportView()
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setWidget(view)
    qtbot.addWidget(scroll)
    scroll.resize(360, 800)
    scroll.show()
    with qtbot.waitSignal(view.charts_ready, timeout=30_000):
        view.show_report(REPORT_ID, full_report())  # type: ignore[arg-type]
    long_path = "/home/someone/" + "/".join(["a-long-folder-name"] * 8) + "/report.pdf"
    view.save_status.setText(breakable_path(long_path))
    qtbot.wait(50)
    assert scroll.horizontalScrollBar().maximum() == 0
    assert view.width() <= scroll.viewport().width()
    for block in view.blocks.values():
        if block.chart is not None:
            assert 0 < block.chart.pixmap().width() <= block.chart.width()
        for table in block.tables:
            header = table.header() if isinstance(table, QTreeWidget) else table.horizontalHeader()
            columns = sum(header.sectionSize(c) for c in range(header.count()))
            assert columns <= table.viewport().width() + 1
    scroll.resize(1200, 800)  # wide again: charts back at full size
    qtbot.waitUntil(
        lambda: all(
            b.chart.pixmap().width() == b.chart.sizeHint().width()
            for b in view.blocks.values()
            if b.chart is not None
        )
    )

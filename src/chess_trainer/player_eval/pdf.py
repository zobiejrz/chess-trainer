"""A report as a PDF, from the report JSON and its charts alone. See SPEC.md §13.15.

Drawn with fpdf2 on A4: section titles kept with their content, grey-headed tables, opening
variations indented under their family with rare openings folded into "Other", the
best-played and to-study opening families per colour, charts at full width with captions,
page numbers. Everything follows `report_text.report_document`, so the PDF and the report
view say the same thing.

Text is set in the bundled DejaVu Sans (fpdf2's built-in fonts are Latin-1 only). The charts
are the report view's SVG charts (`svg_charts`) on white paper, embedded as vectors; they are
drawn by `svg_charts.render_charts` unless the caller has them already.
"""

from __future__ import annotations

import io
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from importlib import resources
from pathlib import Path
from typing import Any

from fpdf import FPDF
from fpdf.fonts import FontFace
from fpdf.util import Padding

from chess_trainer.i18n import tr, tr_key
from chess_trainer.player_eval.report_schema import ReportJson
from chess_trainer.player_eval.report_text import (
    Block,
    Note,
    Table,
    opening_label,
    opening_quality_headers,
    opening_quality_row,
    record_headers,
    record_row,
    report_document,
)
from chess_trainer.player_eval.storage import write_bytes_atomic
from chess_trainer.player_eval.svg_charts import render_charts

FONT = "DejaVu"
FONT_FILES = {
    "": "DejaVuSans.ttf",
    "B": "DejaVuSans-Bold.ttf",
    "I": "DejaVuSans-Oblique.ttf",
    "BI": "DejaVuSans-BoldOblique.ttf",
}
"""fpdf2 style → the bundled file in `resources/fonts` (licence in its `LICENSE.md`)."""
CONTENT_WIDTH = 190.0
"""mm: A4 minus 10 mm margins."""
TABLE_HEADINGS_STYLE = FontFace(emphasis="BOLD", fill_color=(230, 230, 230))
FAMILY_ROW_STYLE = FontFace(emphasis="BOLD")
RARE_OPENING_MAX_GAMES = 2
"""Opening families with this many games or fewer are folded into one "Other" row."""
TOP_FAMILIES = 3
"""Best-played and to-study opening families listed per colour."""
NOTE_COLORS = {
    "warning": (183, 121, 31),
    "method": (90, 90, 90),
    "caption": (60, 60, 60),
    "insufficient": (110, 110, 110),
    "muted": (110, 110, 110),
    "subtitle": (20, 20, 20),
}
CHART_CAPTIONS = {
    "advantage": tr_key("player_eval.pdf.caption_advantage"),
    "mistakes_by_phase": tr_key("player_eval.pdf.caption_mistakes"),
    "time_by_phase": tr_key("player_eval.pdf.caption_time"),
    "schedule": tr_key("player_eval.pdf.caption_schedule"),
}
"""The PDF's chart captions."""
TABLE_FOOTNOTES = {
    "results_by_color": tr_key("player_eval.pdf.footnote_win_rate"),
    "time_advantage": tr_key("player_eval.pdf.footnote_win_rate"),
    "opponent_rating": tr_key("player_eval.pdf.footnote_opponent"),
}


def _font_files() -> dict[str, Path]:
    folder = resources.files("chess_trainer.resources").joinpath("fonts")
    return {style: Path(str(folder.joinpath(name))) for style, name in FONT_FILES.items()}


class ReportPDF(FPDF):
    def __init__(self) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        for style, path in _font_files().items():
            self.add_font(FONT, style, str(path))
        self.set_auto_page_break(auto=True, margin=20)

    def footer(self) -> None:
        self.set_y(-15)
        self.set_font(FONT, "I", 8)
        self.set_text_color(120, 120, 120)
        self.cell(0, 10, tr("player_eval.pdf.page", page=self.page_no()), align="C")


# --- pieces --------------------------------------------------------------------------------


def _section_title(pdf: ReportPDF, title: str, min_trailing_height: float = 15) -> None:
    """A title with a rule; never stranded alone at the bottom of a page."""
    if pdf.will_page_break(10 + min_trailing_height):
        pdf.add_page()
    pdf.set_font(FONT, "B", 14)
    pdf.set_text_color(20, 20, 20)
    pdf.multi_cell(CONTENT_WIDTH, 8, title, new_x="LMARGIN", new_y="NEXT")
    pdf.set_draw_color(200, 200, 200)
    pdf.line(pdf.get_x(), pdf.get_y(), pdf.get_x() + CONTENT_WIDTH, pdf.get_y())
    pdf.ln(3)


def _note(pdf: ReportPDF, note: Note) -> None:
    if note.kind == "subtitle":
        if pdf.will_page_break(14):
            pdf.add_page()
        pdf.set_font(FONT, "B", 12)
        height = 7.0
    else:
        italic = note.kind in ("method", "insufficient", "caption", "muted")
        pdf.set_font(FONT, "I" if italic else "", 10 if note.kind == "warning" else 9)
        height = 4.8
    pdf.set_text_color(*NOTE_COLORS[note.kind])
    pdf.multi_cell(CONTENT_WIDTH, height, note.text, new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0, 0, 0)
    pdf.ln(2)


def _notes_height(pdf: ReportPDF, notes: Sequence[Note]) -> float:
    """How tall `notes` will be (fonts as `_note` sets them)."""
    total = 0.0
    for note in notes:
        italic = note.kind in ("method", "insufficient", "caption", "muted")
        pdf.set_font(FONT, "I" if italic else "", 10 if note.kind == "warning" else 9)
        measured = pdf.multi_cell(CONTENT_WIDTH, 4.8, note.text, dry_run=True, output="HEIGHT")
        total += (measured if isinstance(measured, float | int) else 10.0) + 2
    return total


def _widths(table: Table) -> list[float]:
    """Column widths in proportion to their longest text (bounded), over the page width."""
    weights = []
    for column, header in enumerate(table.headers):
        longest = max([len(header), *(len(row[column]) for row in table.rows)])
        # at least the longest word of the header, so "Games" never breaks mid-word
        word = max((len(w) for w in header.split()), default=0)
        weights.append(min(max(longest, word + 2, 7), 34))
    total = sum(weights)
    return [CONTENT_WIDTH * w / total for w in weights]


def _table(pdf: ReportPDF, table: Table, *, font_size: float = 9) -> None:
    pdf.set_font(FONT, "", font_size)
    aligns = ["LEFT", *("CENTER" for _ in table.headers[1:])]
    levels = table.levels or [0] * len(table.rows)
    folded = any(levels)
    with pdf.table(
        col_widths=_widths(table),
        text_align=aligns,
        headings_style=TABLE_HEADINGS_STYLE,
    ) as grid:
        header = grid.row()
        for text in table.headers:
            header.cell(text)
        for row, level in zip(table.rows, levels, strict=True):
            line = grid.row(style=FAMILY_ROW_STYLE if folded and level == 0 else None)
            for column, text in enumerate(row):
                if column == 0 and level:
                    # left padding (not spaces) keeps wrapped lines indented too
                    line.cell(text, padding=Padding(top=1, right=1, bottom=1, left=7))
                else:
                    line.cell(text)
    pdf.ln(3)


_VIEW_BOX = re.compile(rb'<svg\b[^>]*\sviewBox="([^"]*)"')


def _svg_size(svg: bytes) -> tuple[float, float]:
    """A chart's width and height: its root's `viewBox` (`svg_charts` draws in points)."""
    found = _VIEW_BOX.search(svg)
    if found is None:
        raise ValueError("chart without a viewBox")
    _x, _y, width, height = (float(value) for value in found.group(1).split())
    return width, height


def _chart(pdf: ReportPDF, svg: bytes, caption: str | None) -> None:
    width, height = _svg_size(svg)
    image_height = CONTENT_WIDTH * height / width
    caption_height = 0.0
    if caption:
        pdf.set_font(FONT, "", 9)
        measured = pdf.multi_cell(CONTENT_WIDTH, 5, caption, dry_run=True, output="HEIGHT")
        caption_height = (measured if isinstance(measured, float | int) else 20.0) + 4
    if pdf.will_page_break(image_height + caption_height):
        pdf.add_page()
    pdf.image(io.BytesIO(svg), x=pdf.get_x(), w=CONTENT_WIDTH)  # as vectors
    if caption:
        pdf.ln(2)
        pdf.set_font(FONT, "", 9)
        pdf.set_text_color(60, 60, 60)
        pdf.multi_cell(CONTENT_WIDTH, 5, caption, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)
    pdf.ln(4)


# --- the openings --------------------------------------------------------------------------


def collapse_rare_openings(
    families: Sequence[Mapping[str, Any]], max_games: int = RARE_OPENING_MAX_GAMES
) -> tuple[list[Mapping[str, Any]], bool]:
    """Fold families with `max_games` games or fewer into one "Other" family whose children
    are the folded families (no-op when fewer than two would be folded). Presentation only.
    Returns the families and whether an "Other" was made."""
    kept = [f for f in families if f["games"] > max_games]
    rare = [f for f in families if f["games"] <= max_games]
    if len(rare) < 2:
        return list(families), False
    tally: Counter[str] = Counter()
    for family in rare:
        tally.update({k: family[k] for k in ("win", "draw", "loss", "games")})
    children = sorted(
        (
            {
                "label": opening_label(f["family"]) + (f" [{f['eco']}]" if f["eco"] else ""),
                "eco": None,
                **{k: f[k] for k in ("win", "draw", "loss", "games")},
                "win_rate_ci": f["win_rate_ci"],
            }
            for f in rare
        ),
        key=lambda child: child["games"],
        reverse=True,
    )
    other = {
        "family": tr("player_eval.pdf.other_openings"),
        "eco": None,
        **tally,
        "win_rate_ci": None,
        "children": children,
    }
    return [*kept, other], True


def _openings_table(report: ReportJson) -> tuple[Table, bool]:
    families, collapsed = collapse_rare_openings(report["sections"]["openings"]["families"])
    rows, levels = [], []
    for family in families:
        eco = f" [{family['eco']}]" if family.get("eco") else ""
        rows.append(record_row(opening_label(family["family"]) + eco, family))
        levels.append(0)
        if len(family["children"]) > 0:
            for child in family["children"]:
                child_eco = f" [{child['eco']}]" if child.get("eco") else ""
                rows.append(record_row(opening_label(child["label"]) + child_eco, child))
                levels.append(1)
    return Table(record_headers(tr("player_eval.view.opening")), rows, levels), collapsed


def _opening_quality_tables(report: ReportJson) -> list[Table]:
    """Per colour: the best-played and the to-study families."""
    tables = []
    colors = report["sections"]["opening_quality"]["colors"]
    for color, color_key in (
        ("white", tr_key("player_eval.chart.as_white")),
        ("black", tr_key("player_eval.chart.as_black")),
    ):
        ranked = colors[color]
        best = ranked[:TOP_FAMILIES]
        worst = list(reversed(ranked[-TOP_FAMILIES:]))
        for rows, key in (
            (best, tr_key("player_eval.pdf.best_played")),
            (worst, tr_key("player_eval.pdf.to_study")),
        ):
            tables.append(
                Table(
                    opening_quality_headers(),
                    [opening_quality_row(row) for row in rows],
                    subtitle=tr("player_eval.pdf.group", color=tr(color_key), group=tr(key)),
                )
            )
    return tables


# --- the document --------------------------------------------------------------------------


def _block(pdf: ReportPDF, block: Block, report: ReportJson, charts: Mapping[str, bytes]) -> None:
    # keep the title with its notes and the start of its content (a whole chart)
    trailing = 30.0 if block.tables else 15.0
    if block.chart is not None and block.chart in charts:
        width, height = _svg_size(charts[block.chart])
        trailing = CONTENT_WIDTH * height / width + 5
        caption_key = CHART_CAPTIONS.get(block.chart)
        if caption_key is not None:
            trailing += _notes_height(pdf, [Note(tr(caption_key), "caption")]) + 4
    trailing = min(trailing + _notes_height(pdf, block.notes), 240.0)
    _section_title(pdf, block.title, min_trailing_height=trailing)
    for note in block.notes:
        _note(pdf, note)
    if block.state != "ok":
        pdf.ln(2)
        return

    tables = block.tables
    footnotes: list[str] = []
    if block.key == "openings":
        table, collapsed = _openings_table(report)
        tables = [table]
        footnotes.append(tr("player_eval.pdf.footnote_openings"))
        if collapsed:
            footnotes.append(tr("player_eval.pdf.footnote_other", games=RARE_OPENING_MAX_GAMES))
    elif block.key == "opening_quality":
        tables = _opening_quality_tables(report)
    for table in tables:
        if table.subtitle is not None:
            if pdf.will_page_break(40):  # the subtitle stays with its table's first rows
                pdf.add_page()
            _note(pdf, Note(table.subtitle, "subtitle"))
        if not table.rows:
            _note(pdf, Note(tr("player_eval.chart.no_games"), "muted"))
            continue
        _table(pdf, table, font_size=8.5 if len(table.headers) > 6 else 9)
    if block.key in TABLE_FOOTNOTES:
        footnotes.append(tr(TABLE_FOOTNOTES[block.key]))
    for text in footnotes:
        _note(pdf, Note(text, "muted"))
    for note in block.trailing:
        _note(pdf, note)
    if block.chart is not None and block.chart in charts:
        caption_key = CHART_CAPTIONS.get(block.chart)
        _chart(pdf, charts[block.chart], tr(caption_key) if caption_key else None)
    pdf.ln(2)


def build_pdf(report: ReportJson, charts: Mapping[str, bytes] | None = None) -> bytes:
    """The PDF of `report` in the current language; `charts` (SVG, on `chart_data.PAPER`) are
    drawn if not given."""
    if charts is None:
        charts = render_charts(report["sections"])
    document = report_document(report)
    pdf = ReportPDF()
    pdf.set_title(document.title)
    pdf.set_creator(tr("player_eval.pdf.creator"))
    pdf.add_page()

    pdf.set_font(FONT, "B", 18)
    pdf.set_text_color(20, 20, 20)
    pdf.multi_cell(CONTENT_WIDTH, 9, document.title, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)
    pdf.set_font(FONT, "", 10)
    pdf.set_text_color(90, 90, 90)
    for line in document.meta_lines:
        pdf.multi_cell(CONTENT_WIDTH, 5.5, line, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    for banner in document.banners:
        _note(pdf, Note(banner.text, "warning" if banner.kind == "warning" else "muted"))
    pdf.set_text_color(0, 0, 0)
    pdf.ln(3)

    for block in document.blocks:
        _block(pdf, block, report, charts)
    return bytes(pdf.output())


def write_pdf(path: Path, report: ReportJson, charts: Mapping[str, bytes] | None = None) -> None:
    """Write the PDF of `report` to `path` atomically."""
    write_bytes_atomic(path, build_pdf(report, charts))

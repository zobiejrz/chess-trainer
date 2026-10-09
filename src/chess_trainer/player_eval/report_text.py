"""A report as text, ready to lay out: the shared model of the report view and the PDF.
See SPEC.md §13.14, §13.15.

`report_document(report)` turns a report's JSON into a title, meta lines, banners and blocks
(title, state, notes, tables, the chart to draw, a caption) in the current language. Both
renderers (`ui/player_eval/report_view.py`, `player_eval/pdf.py`) lay out this model, so a
report reads the same on screen and on paper, and neither recomputes anything (DESIGN §6).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from chess_trainer.i18n import format_day_month_year, tr, tr_key
from chess_trainer.player_eval.chart_data import CHART_SECTIONS, all_time_peak, peak_rating
from chess_trainer.player_eval.models import LastGames, TimeClass, WindowKind
from chess_trainer.player_eval.report_schema import (
    MetaJson,
    ReportJson,
    algorithm_is_current,
    games_shortfall,
    selection_from_json,
)

# --- small formatting ----------------------------------------------------------------------

TIME_CLASS_KEYS = {
    TimeClass.BULLET: tr_key("player_eval.time_class.bullet"),
    TimeClass.BLITZ: tr_key("player_eval.time_class.blitz"),
    TimeClass.RAPID: tr_key("player_eval.time_class.rapid"),
    TimeClass.CLASSICAL: tr_key("player_eval.time_class.classical"),
    TimeClass.DAILY: tr_key("player_eval.time_class.daily"),
}
PERIOD_KEYS = {
    WindowKind.DAY: tr_key("player_eval.reports.period_day"),
    WindowKind.WEEK: tr_key("player_eval.reports.period_week"),
    WindowKind.MONTH: tr_key("player_eval.reports.period_month"),
    WindowKind.QUARTER: tr_key("player_eval.reports.period_quarter"),
    WindowKind.YEAR: tr_key("player_eval.reports.period_year"),
}


def missing() -> str:
    return tr("player_eval.summary.missing")


def format_number(value: int | None) -> str:
    return missing() if value is None else f"{value:,}"


def format_rating(value: int | None) -> str:
    """A rating, without thousands separators (1523, not 1,523)."""
    return missing() if value is None else str(value)


def local_time(ts_ms: int, utc_offset_s: int) -> datetime:
    return datetime.fromtimestamp(ts_ms / 1000, UTC) + timedelta(seconds=utc_offset_s)


def format_instant_day(ts_ms: int, utc_offset_s: int) -> str:
    return format_day_month_year(local_time(ts_ms, utc_offset_s).date())


def format_moment(ts_ms: int, utc_offset_s: int) -> str:
    """ "{date}, {hh:mm}"."""
    moment = local_time(ts_ms, utc_offset_s)
    time = tr("player_eval.summary.time", hour=moment.hour, minute=moment.minute)
    return tr("player_eval.moment", date=format_day_month_year(moment.date()), time=time)


def percent(value: float) -> str:
    return f"{value:.0%}"


def win_rate(row: Mapping[str, Any]) -> str:
    """The win rate with its Wilson interval, e.g. 48% (35-61%); a dash without games."""
    games = row["games"]
    if not games:
        return missing()
    ci = row.get("win_rate_ci")
    rate = percent(row["win"] / games)
    if ci is None:
        return rate
    return tr("player_eval.view.rate_ci", rate=rate, low=percent(ci[0]), high=percent(ci[1]))


def mean_ci(mean: float, ci: Sequence[float] | None, digits: int = 0) -> str:
    value = f"{mean:.{digits}f}"
    if ci is None:
        return value
    return tr(
        "player_eval.view.mean_ci",
        mean=value,
        low=f"{ci[0]:.{digits}f}",
        high=f"{ci[1]:.{digits}f}",
    )


def utc_offset_text(offset_s: int) -> str:
    sign = "+" if offset_s >= 0 else "-"
    hours, rest = divmod(abs(offset_s), 3600)
    return tr("player_eval.view.utc_offset", sign=sign, hours=hours, minutes=rest // 60)


# --- titles --------------------------------------------------------------------------------


def criteria_text(meta: MetaJson) -> str:
    selection = selection_from_json(meta["criteria"])
    if isinstance(selection, LastGames):
        return tr("player_eval.reports.last_games", count=selection.n)
    if selection.kind is WindowKind.CUSTOM:
        assert selection.start is not None and selection.end is not None
        return tr(
            "player_eval.reports.period_custom",
            start=format_day_month_year(selection.start),
            end=format_day_month_year(selection.end),
        )
    return tr(PERIOD_KEYS[selection.kind])


def games_text(meta: MetaJson) -> str:
    shortfall = games_shortfall(meta)
    if shortfall is not None:
        return tr("player_eval.reports.games_of", count=shortfall[0], requested=shortfall[1])
    return tr("player_eval.reports.games", count=meta["actual_games"])


def report_title(meta: MetaJson) -> str:
    return tr(
        "player_eval.reports.row",
        time_class=tr(TIME_CLASS_KEYS[TimeClass(meta["time_class"])]),
        criteria=criteria_text(meta),
        games=games_text(meta),
    )


# --- the document --------------------------------------------------------------------------

NoteKind = Literal["warning", "method", "caption", "insufficient", "muted", "subtitle"]


@dataclass(frozen=True, slots=True)
class Note:
    text: str
    kind: NoteKind


@dataclass(frozen=True, slots=True)
class Table:
    headers: list[str]
    rows: list[list[str]]
    levels: list[int] = field(default_factory=list)
    """Per row: 0, or 1 for a row folded under the one above (an opening's variations)."""
    subtitle: str | None = None


@dataclass(slots=True)
class Block:
    key: str
    title: str
    state: Literal["ok", "insufficient", "missing"] = "ok"
    notes: list[Note] = field(default_factory=list)
    """Shown under the title, before the tables and the chart."""
    tables: list[Table] = field(default_factory=list)
    trailing: list[Note] = field(default_factory=list)
    """Shown after the tables (counts of games left out)."""
    chart: str | None = None
    """A `chart_data.CHART_SECTIONS` name."""


@dataclass(frozen=True, slots=True)
class Banner:
    text: str
    kind: Literal["warning", "muted"]


@dataclass(frozen=True, slots=True)
class ReportDocument:
    title: str
    meta_lines: list[str]
    banners: list[Banner]
    blocks: list[Block]


ENGINE_SECTIONS = ("opening_quality", "forks", "skewers", "advantage", "mistakes_by_phase")
BLOCK_ORDER = (
    "results_by_color",
    "terminations",
    "openings",
    "opponent_rating",
    "rating_history",
    "time_by_phase",
    "time_advantage",
    "schedule",
    "opening_quality",
    "forks",
    "skewers",
    "advantage",
    "mistakes_by_phase",
)
SOURCES = {"schedule": ("day_of_week", "time_of_day")}
"""Blocks drawn from more than one section."""
SECTION_TITLES = {
    "results_by_color": tr_key("player_eval.view.title_results"),
    "terminations": tr_key("player_eval.view.title_terminations"),
    "openings": tr_key("player_eval.view.title_openings"),
    "opponent_rating": tr_key("player_eval.view.title_opponent_rating"),
    "rating_history": tr_key("player_eval.view.title_rating"),
    "time_by_phase": tr_key("player_eval.view.title_time"),
    "time_advantage": tr_key("player_eval.view.title_time_advantage"),
    "schedule": tr_key("player_eval.view.title_schedule"),
    "opening_quality": tr_key("player_eval.view.title_opening_quality"),
    "forks": tr_key("player_eval.view.title_forks"),
    "skewers": tr_key("player_eval.view.title_skewers"),
    "advantage": tr_key("player_eval.view.title_advantage"),
    "mistakes_by_phase": tr_key("player_eval.view.title_mistakes"),
}
METHOD_KEYS = {
    "time_by_phase": tr_key("player_eval.method.time_by_phase"),
    "time_advantage": tr_key("player_eval.method.time_advantage"),
    "schedule": tr_key("player_eval.method.schedule"),
    "opening_quality": tr_key("player_eval.method.opening_quality"),
    "forks": tr_key("player_eval.method.forks"),
    "skewers": tr_key("player_eval.method.skewers"),
    "advantage": tr_key("player_eval.method.advantage"),
    "mistakes_by_phase": tr_key("player_eval.method.mistakes"),
}
"""The report notebook's method notes (for the statistics that need explaining)."""
CLASS_ORDER = ("book", "best", "excellent", "good", "inaccuracy", "mistake", "blunder")
CLASS_KEYS = {
    "book": tr_key("player_eval.view.class_book"),
    "best": tr_key("player_eval.view.class_best"),
    "excellent": tr_key("player_eval.view.class_excellent"),
    "good": tr_key("player_eval.view.class_good"),
    "inaccuracy": tr_key("player_eval.chart.inaccuracy"),
    "mistake": tr_key("player_eval.chart.mistake"),
    "blunder": tr_key("player_eval.chart.blunder"),
}
OUTCOME_ROW_KEYS = {
    "win": tr_key("player_eval.view.in_wins"),
    "draw": tr_key("player_eval.view.in_draws"),
    "loss": tr_key("player_eval.view.in_losses"),
}
COLOR_ROW_KEYS = {
    "white": tr_key("player_eval.chart.as_white"),
    "black": tr_key("player_eval.chart.as_black"),
    "all": tr_key("player_eval.view.all_games"),
}
ADVANTAGE_ROW_KEYS = {
    "ahead": tr_key("player_eval.view.ahead"),
    "behind": tr_key("player_eval.view.behind"),
    "even": tr_key("player_eval.view.even"),
}
DIRECTION_KEYS = {
    "up": tr_key("player_eval.view.trend_up"),
    "down": tr_key("player_eval.view.trend_down"),
    "flat": tr_key("player_eval.view.trend_flat"),
}
WARNING_KEYS = {
    "download_incomplete": tr_key("player_eval.view.warning_download"),
    "engine_unavailable": tr_key("player_eval.view.warning_engine"),
}


def rating_caption(section: Mapping[str, Any], time_class: str) -> str:
    """The notebook's rating-trend caption."""
    trend = section["trend"]
    ci = trend.get("slope_per_week_ci")
    ci_text = (
        tr("player_eval.view.trend_ci", low=f"{ci[0]:+.1f}", high=f"{ci[1]:+.1f}") if ci else ""
    )
    return tr(
        "player_eval.view.trend_caption",
        time_class=tr(TIME_CLASS_KEYS[TimeClass(time_class)]),
        direction=tr(DIRECTION_KEYS[trend["direction"]]),
        count=len(section["points"]),
        slope=f"{trend['slope_per_week']:+.1f}",
        ci=ci_text,
        peak=peak_text(section),
    )


def peak_text(section: Mapping[str, Any]) -> str:
    """The all-time peak when the report records it, else the sample's."""
    all_time = all_time_peak(section)
    if all_time is None:
        return tr("player_eval.view.peak_sample", rating=peak_rating(section))
    return tr("player_eval.view.peak_all_time", rating=all_time)


def record_headers(first: str = "") -> list[str]:
    return [
        first,
        tr("player_eval.summary.wins"),
        tr("player_eval.summary.draws"),
        tr("player_eval.summary.losses"),
        tr("player_eval.summary.games"),
        tr("player_eval.view.win_rate"),
    ]


def record_row(label: str, row: Mapping[str, Any]) -> list[str]:
    return [
        label,
        str(row["win"]),
        str(row["draw"]),
        str(row["loss"]),
        str(row["games"]),
        win_rate(row),
    ]


def meta_lines(report: ReportJson) -> list[str]:
    meta = report["meta"]
    offset = meta["utc_offset_s"]
    lines = [
        tr(
            "player_eval.view.made",
            name=meta["player"]["name"],
            when=format_moment(meta["generated_at_ms"], offset),
        )
    ]
    dates = meta["date_range"]
    if dates is not None:
        lines.append(
            tr(
                "player_eval.reports.range",
                first=format_moment(dates["first_ms"], offset),
                last=format_moment(dates["last_ms"], offset),
            )
        )
    engine = meta["engine"]
    if engine is not None:
        key = (
            tr_key("player_eval.view.engine_sampled")
            if engine["sampled_ids"]
            else tr_key("player_eval.view.engine")
        )
        lines.append(
            tr(
                key,
                engine=engine["id"],
                depth=engine["depth"],
                multipv=engine["multipv"],
                count=len(engine["sampled_ids"]),
            )
        )
    excluded = sum(meta["excluded"].values())
    if excluded:
        lines.append(tr("player_eval.view.excluded", count=excluded))
    return lines


def banners(report: ReportJson) -> list[Banner]:
    found = []
    shortfall = games_shortfall(report["meta"])
    if shortfall is not None:
        found.append(
            Banner(
                tr("player_eval.view.shortfall", count=shortfall[0], requested=shortfall[1]),
                "warning",
            )
        )
    for warning in report["warnings"]:
        key = WARNING_KEYS.get(warning["code"])
        if key is not None:
            found.append(Banner(tr(key), "warning"))
    if not algorithm_is_current(report):
        found.append(Banner(tr("player_eval.view.old_algorithm"), "muted"))
    return found


def _block(key: str, report: ReportJson) -> Block | None:
    sections = report["sections"]
    sources = SOURCES.get(key, (key,))
    parts = [sections.get(name) for name in sources]
    if any(part is None for part in parts):
        return None  # not in this report (engine sections without an engine)
    block = Block(key, tr(SECTION_TITLES[key]))
    insufficient = [p for p in parts if p is not None and p["status"] == "insufficient"]
    if insufficient:
        first = insufficient[0]
        block.state = "insufficient"
        block.notes.append(
            Note(
                tr("player_eval.view.insufficient", count=first["n"], minimum=first["min"]),
                "insufficient",
            )
        )
        return block
    low = [
        w.get("n")
        for w in report["warnings"]
        if w["code"] == "low_sample" and w["section"] in sources
    ]
    if low:
        block.notes.append(Note(tr("player_eval.view.low_sample", count=low[0] or 0), "warning"))
    if key in METHOD_KEYS:
        params: dict[str, object] = {}
        if key == "schedule":
            params["offset"] = utc_offset_text(sections["day_of_week"].get("utc_offset_s", 0))
        if key == "forks":
            engine = report["meta"]["engine"]
            params["multipv"] = engine["multipv"] if engine else 3
        block.notes.append(Note(tr(METHOD_KEYS[key], **params), "method"))
    content = _CONTENT.get(key)
    if content is not None:
        content(block, report)
    if key in CHART_SECTIONS:
        block.chart = key
    return block


def _results_by_color(block: Block, report: ReportJson) -> None:
    rows = report["sections"]["results_by_color"]["rows"]
    block.tables.append(
        Table(record_headers(), [record_row(tr(COLOR_ROW_KEYS[r["key"]]), r) for r in rows])
    )


def opening_label(name: str) -> str:
    return name or tr("player_eval.view.unknown_opening")


def _openings(block: Block, report: ReportJson) -> None:
    headers = record_headers(tr("player_eval.view.opening"))
    headers.insert(1, tr("player_eval.view.eco"))
    rows, levels = [], []
    for family in report["sections"]["openings"]["families"]:
        for level, entry, name in [
            (0, family, family["family"]),
            *((1, child, child["label"]) for child in family["children"]),
        ]:
            row = record_row(opening_label(name), entry)
            row.insert(1, entry.get("eco") or "")
            rows.append(row)
            levels.append(level)
    block.tables.append(Table(headers, rows, levels))


def _opponent_rating(block: Block, report: ReportJson) -> None:
    rows = [
        [tr(OUTCOME_ROW_KEYS[r["outcome"]]), str(r["games"]), mean_ci(r["mean"], r["ci"])]
        for r in report["sections"]["opponent_rating"]["rows"]
    ]
    headers = ["", tr("player_eval.summary.games"), tr("player_eval.view.avg_opponent")]
    block.tables.append(Table(headers, rows))


def _rating_history(block: Block, report: ReportJson) -> None:
    section = report["sections"]["rating_history"]
    block.notes.append(Note(rating_caption(section, report["meta"]["time_class"]), "caption"))


def _time_by_phase(block: Block, report: ReportJson) -> None:
    skipped = report["sections"]["time_by_phase"]["skipped"]
    if skipped:
        block.notes.append(Note(tr("player_eval.view.skipped", count=skipped), "muted"))


def _time_advantage(block: Block, report: ReportJson) -> None:
    section = report["sections"]["time_advantage"]
    rows = [record_row(tr(ADVANTAGE_ROW_KEYS[r["key"]]), r) for r in section["rows"]]
    block.tables.append(Table(record_headers(), rows))
    if section["excluded"]:
        block.trailing.append(
            Note(tr("player_eval.view.excluded_games", count=section["excluded"]), "muted")
        )


def opening_quality_headers() -> list[str]:
    return [
        tr("player_eval.view.family"),
        tr("player_eval.view.accuracy"),
        tr("player_eval.summary.games"),
        tr("player_eval.view.moves"),
        tr("player_eval.view.breakdown"),
        tr("player_eval.view.main_issue"),
        tr("player_eval.view.record"),
    ]


def opening_quality_row(row: Mapping[str, Any]) -> list[str]:
    breakdown = ", ".join(
        tr("player_eval.view.class_count", count=row["classes"][c], label=tr(CLASS_KEYS[c]))
        for c in CLASS_ORDER
        if row["classes"].get(c)
    )
    issue = row["main_issue"]
    return [
        opening_label(row["family"]),
        mean_ci(row["avg_accuracy"], row["ci"]),
        str(row["games"]),
        str(row["moves"]),
        breakdown,
        tr(CLASS_KEYS[issue]) if issue else tr("player_eval.view.clean"),
        tr("player_eval.view.wdl", win=row["win"], draw=row["draw"], loss=row["loss"]),
    ]


def _opening_quality(block: Block, report: ReportJson) -> None:
    colors = report["sections"]["opening_quality"]["colors"]
    for color in ("white", "black"):
        rows = [opening_quality_row(row) for row in colors[color]]
        block.tables.append(
            Table(opening_quality_headers(), rows, subtitle=tr(COLOR_ROW_KEYS[color]))
        )


_CONTENT: dict[str, Callable[[Block, ReportJson], None]] = {
    "results_by_color": _results_by_color,
    "openings": _openings,
    "opponent_rating": _opponent_rating,
    "rating_history": _rating_history,
    "time_by_phase": _time_by_phase,
    "time_advantage": _time_advantage,
    "opening_quality": _opening_quality,
}


def report_document(report: ReportJson) -> ReportDocument:
    """Everything a renderer shows of `report`, in the current language."""
    blocks = [block for key in BLOCK_ORDER if (block := _block(key, report)) is not None]
    if all(key not in report["sections"] for key in ENGINE_SECTIONS):
        blocks.append(
            Block(
                "engine",
                tr("player_eval.view.title_engine"),
                "missing",
                [Note(tr("player_eval.view.no_engine"), "muted")],
            )
        )
    return ReportDocument(report_title(report["meta"]), meta_lines(report), banners(report), blocks)


def pdf_file_name(meta: MetaJson) -> str:
    """ "<date> <username> report.pdf", the date being the report's (ISO, so files sort)."""
    day = local_time(meta["generated_at_ms"], meta["utc_offset_s"]).date().isoformat()
    return tr("player_eval.pdf.file_name", date=day, name=meta["player"]["name"])

"""The report JSON document: typed structure, versions, validation, migration. SPEC.md §13.2.

A report holds numbers only (no translated text): the view and the PDF render it per language.
`schema_version` is the document layout; a reader refuses versions it cannot migrate.
`algorithm_version` is the statistics code (thresholds, engine depth, …); a different one is
shown to the user but the report still opens.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from datetime import date
from enum import StrEnum
from typing import Any, Literal, NotRequired, TypedDict, cast

from chess_puzzle_trainer.player_eval.models import (
    Account,
    LastGames,
    Platform,
    ReportCriteria,
    Selection,
    TimeClass,
    Window,
    WindowKind,
)

SCHEMA_VERSION = 1
ALGORITHM_VERSION = 1

_SECTION_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")


class ReportError(ValueError):
    """The document is not a valid report; the message names the offending field."""


class UnsupportedReportVersion(ReportError):
    """`schema_version` is one this reader cannot read or migrate."""

    def __init__(self, version: object) -> None:
        super().__init__(f"unsupported report schema_version {version!r}")
        self.version = version


class PlayerJson(TypedDict):
    platform: str
    id: str
    """The account's `platform_id`."""
    name: str


class LastGamesJson(TypedDict):
    kind: Literal["last_games"]
    n: int


class WindowJson(TypedDict):
    kind: Literal["window"]
    window: str
    start: str | None
    """ISO date, custom windows only (as `end`)."""
    end: str | None


CriteriaJson = LastGamesJson | WindowJson


class DateRangeJson(TypedDict):
    first_ms: int
    last_ms: int


class EngineJson(TypedDict):
    id: str
    depth: int
    multipv: int
    sampled_ids: list[str]
    """Game ids analysed when the games were sampled (§13.2); empty when all were."""


class MetaJson(TypedDict):
    player: PlayerJson
    time_class: str
    rated_only: bool
    criteria: CriteriaJson
    requested_games: int | None
    actual_games: int
    date_range: DateRangeJson | None
    """End times of the first and last game; `None` without games."""
    generated_at_ms: int
    utc_offset_s: int
    engine: EngineJson | None
    cache_age_ms: int | None
    excluded: dict[str, int]


class GameRowJson(TypedDict):
    id: str
    end_time: int
    color: Literal["white", "black"]
    outcome: Literal["win", "draw", "loss"]
    opp_rating: int | None
    opening_family: str | None


class InsufficientSectionJson(TypedDict):
    status: Literal["insufficient"]
    n: int
    min: int


SectionJson = dict[str, Any]
"""`{"status": "ok", ...stat data}` or an `InsufficientSectionJson`."""


class WarningJson(TypedDict):
    code: str
    section: str
    n: NotRequired[int]


class ReportJson(TypedDict):
    schema_version: int
    algorithm_version: int
    meta: MetaJson
    games: list[GameRowJson]
    sections: dict[str, SectionJson]
    warnings: list[WarningJson]


# --- criteria <-> JSON ---------------------------------------------------------------------


def selection_to_json(selection: Selection) -> CriteriaJson:
    if isinstance(selection, LastGames):
        return {"kind": "last_games", "n": selection.n}
    return {
        "kind": "window",
        "window": selection.kind.value,
        "start": selection.start.isoformat() if selection.start else None,
        "end": selection.end.isoformat() if selection.end else None,
    }


def selection_from_json(data: object) -> Selection:
    """Parse and bound-check (§13.2) a `criteria` object; `ReportError` if invalid."""
    obj = _object(data, "meta.criteria")
    try:
        if obj.get("kind") == "last_games":
            _keys(obj, {"kind", "n"}, "meta.criteria")
            return LastGames(_int(obj["n"], "meta.criteria.n"))
        if obj.get("kind") == "window":
            _keys(obj, {"kind", "window", "start", "end"}, "meta.criteria")
            return Window(
                WindowKind(obj["window"]),
                _opt_date(obj["start"], "meta.criteria.start"),
                _opt_date(obj["end"], "meta.criteria.end"),
            )
    except ValueError as exc:
        raise ReportError(f"meta.criteria: {exc}") from exc
    raise ReportError(f"meta.criteria.kind: unknown {obj.get('kind')!r}")


def criteria_from_meta(meta: MetaJson) -> ReportCriteria:
    """The criteria a (validated) report was built from."""
    player = meta["player"]
    return ReportCriteria(
        Account(Platform(player["platform"]), player["name"], player["id"]),
        TimeClass(meta["time_class"]),
        selection_from_json(meta["criteria"]),
        meta["rated_only"],
    )


# --- loading -------------------------------------------------------------------------------

MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}
"""`from_version -> upgrade to from_version + 1`; a gap means older files are unsupported."""


def load_report(data: object) -> ReportJson:
    """Validate a decoded document, migrating an older schema first.

    Raises `UnsupportedReportVersion` for a version it cannot read, `ReportError` otherwise.
    """
    obj = dict(_object(data, "report"))
    version = obj.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise UnsupportedReportVersion(version)
    while version < SCHEMA_VERSION:
        migrate = MIGRATIONS.get(version)
        if migrate is None:
            raise UnsupportedReportVersion(version)
        obj = migrate(obj)
        version += 1
        obj["schema_version"] = version
    if version != SCHEMA_VERSION:
        raise UnsupportedReportVersion(version)
    return validate_report(obj)


def validate_report(data: object) -> ReportJson:
    """Check a current-schema document completely; returns it typed. `ReportError` if not."""
    obj = _object(data, "report")
    _keys(
        obj,
        {"schema_version", "algorithm_version", "meta", "games", "sections", "warnings"},
        "report",
    )
    if obj["schema_version"] != SCHEMA_VERSION or isinstance(obj["schema_version"], bool):
        raise UnsupportedReportVersion(obj["schema_version"])
    _int(obj["algorithm_version"], "algorithm_version")
    _validate_meta(obj["meta"])
    games = _list(obj["games"], "games")
    for i, row in enumerate(games):
        _validate_game_row(row, f"games[{i}]")
    if obj["meta"]["actual_games"] != len(games):
        raise ReportError("meta.actual_games does not match the number of games")
    sections = _object(obj["sections"], "sections")
    for name, section in sections.items():
        if not _SECTION_NAME.fullmatch(name):
            raise ReportError(f"sections: invalid name {name!r}")
        _validate_section(section, f"sections.{name}")
    for i, warning in enumerate(_list(obj["warnings"], "warnings")):
        path = f"warnings[{i}]"
        w = _object(warning, path)
        _keys(w, {"code", "section"}, path, optional={"n"})
        _str(w["code"], f"{path}.code")
        _str(w["section"], f"{path}.section")
        if "n" in w:
            _int(w["n"], f"{path}.n")
    return cast(ReportJson, obj)


def algorithm_is_current(report: ReportJson) -> bool:
    return report["algorithm_version"] == ALGORITHM_VERSION


def games_shortfall(meta: MetaJson) -> tuple[int, int] | None:
    """`(N, M)` for an "N of M requested games" label: the report has fewer games than its
    criteria asked for (the download was denied or incomplete, or the account has fewer);
    `None` when it has them all or asked for none in particular (a window)."""
    requested, actual = meta["requested_games"], meta["actual_games"]
    if requested is None or actual >= requested:
        return None
    return actual, requested


def _validate_meta(data: object) -> None:
    meta = _object(data, "meta")
    _keys(
        meta,
        {
            "player",
            "time_class",
            "rated_only",
            "criteria",
            "requested_games",
            "actual_games",
            "date_range",
            "generated_at_ms",
            "utc_offset_s",
            "engine",
            "cache_age_ms",
            "excluded",
        },
        "meta",
    )
    player = _object(meta["player"], "meta.player")
    _keys(player, {"platform", "id", "name"}, "meta.player")
    _enum(player["platform"], Platform, "meta.player.platform")
    try:
        Account(Platform(player["platform"]), player["name"], player["id"])
    except ValueError as exc:
        raise ReportError(f"meta.player: {exc}") from exc
    _enum(meta["time_class"], TimeClass, "meta.time_class")
    _bool(meta["rated_only"], "meta.rated_only")
    selection_from_json(meta["criteria"])
    if meta["requested_games"] is not None:
        _int(meta["requested_games"], "meta.requested_games")
    _int(meta["actual_games"], "meta.actual_games")
    if meta["date_range"] is not None:
        dates = _object(meta["date_range"], "meta.date_range")
        _keys(dates, {"first_ms", "last_ms"}, "meta.date_range")
        if _int(dates["last_ms"], "meta.date_range.last_ms") < _int(
            dates["first_ms"], "meta.date_range.first_ms"
        ):
            raise ReportError("meta.date_range: last_ms before first_ms")
    _int(meta["generated_at_ms"], "meta.generated_at_ms")
    _int(meta["utc_offset_s"], "meta.utc_offset_s", minimum=-86_400)
    if meta["engine"] is not None:
        engine = _object(meta["engine"], "meta.engine")
        _keys(engine, {"id", "depth", "multipv", "sampled_ids"}, "meta.engine")
        _str(engine["id"], "meta.engine.id")
        _int(engine["depth"], "meta.engine.depth", minimum=1)
        _int(engine["multipv"], "meta.engine.multipv", minimum=1)
        for i, game_id in enumerate(_list(engine["sampled_ids"], "meta.engine.sampled_ids")):
            _str(game_id, f"meta.engine.sampled_ids[{i}]")
    if meta["cache_age_ms"] is not None:
        _int(meta["cache_age_ms"], "meta.cache_age_ms")
    for reason, count in _object(meta["excluded"], "meta.excluded").items():
        _int(count, f"meta.excluded.{reason}")


def _validate_game_row(data: object, path: str) -> None:
    row = _object(data, path)
    _keys(row, {"id", "end_time", "color", "outcome", "opp_rating", "opening_family"}, path)
    _str(row["id"], f"{path}.id")
    _int(row["end_time"], f"{path}.end_time")
    if row["color"] not in ("white", "black"):
        raise ReportError(f"{path}.color: {row['color']!r}")
    if row["outcome"] not in ("win", "draw", "loss"):
        raise ReportError(f"{path}.outcome: {row['outcome']!r}")
    if row["opp_rating"] is not None:
        _int(row["opp_rating"], f"{path}.opp_rating")
    if row["opening_family"] is not None:
        _str(row["opening_family"], f"{path}.opening_family", allow_empty=True)


def _validate_section(data: object, path: str) -> None:
    section = _object(data, path)
    status = section.get("status")
    if status == "insufficient":
        _keys(section, {"status", "n", "min"}, path)
        _int(section["n"], f"{path}.n")
        _int(section["min"], f"{path}.min")
    elif status != "ok":
        raise ReportError(f"{path}.status: {status!r}")


# --- primitive checks ----------------------------------------------------------------------


def _object(value: object, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or not all(isinstance(k, str) for k in value):
        raise ReportError(f"{path}: expected an object")
    return cast(Mapping[str, Any], value)


def _keys(
    obj: Mapping[str, Any],
    required: AbstractSet[str],
    path: str,
    optional: AbstractSet[str] = frozenset(),
) -> None:
    missing = required - obj.keys()
    unknown = obj.keys() - required - optional
    if missing:
        raise ReportError(f"{path}: missing {sorted(missing)}")
    if unknown:
        raise ReportError(f"{path}: unknown {sorted(unknown)}")


def _list(value: object, path: str) -> list[Any]:
    if not isinstance(value, list):
        raise ReportError(f"{path}: expected a list")
    return value


def _int(value: object, path: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ReportError(f"{path}: expected an integer >= {minimum}")
    return value


def _bool(value: object, path: str) -> bool:
    if not isinstance(value, bool):
        raise ReportError(f"{path}: expected true or false")
    return value


def _str(value: object, path: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or not (value or allow_empty):
        raise ReportError(f"{path}: expected a non-empty string")
    return value


def _enum(value: object, enum: type[StrEnum], path: str) -> None:
    if value not in {member.value for member in enum}:
        raise ReportError(f"{path}: unknown {value!r}")


def _opt_date(value: object, path: str) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(_str(value, path))
    except ValueError as exc:
        raise ReportError(f"{path}: {exc}") from exc

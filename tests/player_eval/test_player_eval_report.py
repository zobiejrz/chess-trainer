import copy
import json
import uuid
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from chess_puzzle_trainer.player_eval import report_schema, report_text
from chess_puzzle_trainer.player_eval.models import (
    Account,
    LastGames,
    Platform,
    ReportCriteria,
    TimeClass,
    Window,
    WindowKind,
)
from chess_puzzle_trainer.player_eval.report_schema import (
    ALGORITHM_VERSION,
    SCHEMA_VERSION,
    ReportError,
    ReportJson,
    UnsupportedReportVersion,
    algorithm_is_current,
    criteria_from_meta,
    load_report,
    selection_from_json,
    selection_to_json,
)
from chess_puzzle_trainer.player_eval.storage import (
    ReportProblemKind,
    delete_report,
    list_reports,
    load_saved_report,
    report_path,
    save_report,
)
from chess_puzzle_trainer.settings import AppPaths


def make_report(generated_at_ms: int = 1_700_000_000_000) -> ReportJson:
    return {
        "schema_version": SCHEMA_VERSION,
        "algorithm_version": ALGORITHM_VERSION,
        "meta": {
            "player": {"platform": "chess.com", "id": "123456", "name": "Somebody"},
            "time_class": "blitz",
            "rated_only": True,
            "criteria": {"kind": "last_games", "n": 10},
            "requested_games": 10,
            "actual_games": 2,
            "date_range": {"first_ms": 1_699_000_000_000, "last_ms": 1_699_500_000_000},
            "generated_at_ms": generated_at_ms,
            "utc_offset_s": -18_000,
            "engine": {"id": "Stockfish 17", "depth": 14, "multipv": 3, "sampled_ids": []},
            "cache_age_ms": 60_000,
            "excluded": {"variant": 3},
        },
        "games": [
            {
                "id": "g1",
                "end_time": 1_699_000_000_000,
                "color": "white",
                "outcome": "win",
                "opp_rating": 1510,
                "opening_family": "Sicilian Defence",
            },
            {
                "id": "g2",
                "end_time": 1_699_500_000_000,
                "color": "black",
                "outcome": "draw",
                "opp_rating": None,
                "opening_family": None,
            },
        ],
        "sections": {
            "results": {"status": "ok", "wins": 1, "draws": 1, "losses": 0, "ci": [0.1, 0.9]},
            "time_trouble": {"status": "insufficient", "n": 2, "min": 20},
        },
        "warnings": [{"code": "low_sample", "section": "results", "n": 2}],
    }


# --- schema --------------------------------------------------------------------------------


def test_report_round_trips_through_a_file(tmp_path: Path) -> None:
    paths = AppPaths.under(tmp_path)
    report = make_report()
    report_id = save_report(paths, report)
    path = report_path(paths, report_id)
    assert path.parent == tmp_path / "data" / "player_eval" / "reports"
    assert load_saved_report(paths, report_id) == report
    # deterministic bytes: saving the loaded report again writes the same file
    first = path.read_bytes()
    save_report(paths, load_saved_report(paths, report_id), report_id)
    assert path.read_bytes() == first
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # no temp files left


@pytest.mark.parametrize("version", [SCHEMA_VERSION + 1, 99, 0, -1, "1", 1.0, True, None])
def test_unsupported_schema_version_is_refused(version: object) -> None:
    data: dict[str, Any] = dict(make_report())
    data["schema_version"] = version
    with pytest.raises(UnsupportedReportVersion) as info:
        load_report(data)
    assert info.value.version == version


def test_missing_schema_version_is_unsupported() -> None:
    data: dict[str, Any] = dict(make_report())
    del data["schema_version"]
    with pytest.raises(UnsupportedReportVersion):
        load_report(data)


def test_older_version_is_migrated(monkeypatch: pytest.MonkeyPatch) -> None:
    old: dict[str, Any] = copy.deepcopy(dict(make_report()))
    old["schema_version"] = SCHEMA_VERSION - 1
    old["meta"]["utc_offset"] = old["meta"].pop("utc_offset_s")

    def upgrade(doc: dict[str, Any]) -> dict[str, Any]:
        doc["meta"]["utc_offset_s"] = doc["meta"].pop("utc_offset")
        return doc

    monkeypatch.setitem(report_schema.MIGRATIONS, SCHEMA_VERSION - 1, upgrade)
    assert load_report(old) == make_report()


def test_other_algorithm_version_still_loads() -> None:
    data: dict[str, Any] = dict(make_report())
    data["algorithm_version"] = ALGORITHM_VERSION + 1
    report = load_report(data)
    assert not algorithm_is_current(report)
    assert algorithm_is_current(make_report())


def _broken(path: list[str | int], value: object) -> dict[str, Any]:
    data: Any = copy.deepcopy(dict(make_report()))
    target = data
    for key in path[:-1]:
        target = target[key]
    if value is KeyError:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return dict(data)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (["meta"], KeyError),
        (["extra_top_level"], 1),
        (["meta", "player", "platform"], "fics"),
        (["meta", "time_class"], "hyperbullet"),
        (["meta", "rated_only"], 1),
        (["meta", "criteria", "n"], 9),  # below the §13.2 bound
        (["meta", "criteria"], {"kind": "window", "window": "decade", "start": None, "end": None}),
        (["meta", "actual_games"], 3),  # does not match len(games)
        (["meta", "date_range", "first_ms"], 1_800_000_000_000),
        (["meta", "engine", "depth"], 0),
        (["meta", "excluded", "variant"], -1),
        (["games", 0, "color"], "red"),
        (["games", 1, "outcome"], "1-0"),
        (["games", 0, "end_time"], "yesterday"),
        (["sections", "results", "status"], "fine"),
        (["sections", "time_trouble", "min"], None),
        (["sections", "Bad Name"], {"status": "ok"}),
        (["warnings", 0, "code"], None),
    ],
)
def test_invalid_reports_are_rejected(path: list[str | int], value: object) -> None:
    with pytest.raises(ReportError) as info:
        load_report(_broken(path, value))
    assert not isinstance(info.value, UnsupportedReportVersion)


@pytest.mark.parametrize(
    "selection",
    [
        LastGames(250),
        Window(WindowKind.QUARTER),
        Window(WindowKind.CUSTOM, date(2023, 1, 1), date(2023, 6, 30)),
    ],
)
def test_selection_round_trips(selection: LastGames | Window) -> None:
    assert selection_from_json(json.loads(json.dumps(selection_to_json(selection)))) == selection


def test_criteria_from_meta() -> None:
    assert criteria_from_meta(make_report()["meta"]) == ReportCriteria(
        Account(Platform.CHESS_COM, "Somebody", "123456"), TimeClass.BLITZ, LastGames(10), True
    )


def test_save_refuses_an_invalid_report(tmp_path: Path) -> None:
    paths = AppPaths.under(tmp_path)
    with pytest.raises(ReportError):
        save_report(paths, _broken(["games"], KeyError))  # type: ignore[arg-type]
    assert not paths.player_eval_reports_dir.exists()


# --- report list ---------------------------------------------------------------------------


def test_list_reports_sorts_and_reports_problems(tmp_path: Path) -> None:
    paths = AppPaths.under(tmp_path)
    assert list_reports(paths).reports == ()  # no folder yet
    older = save_report(paths, make_report(1_000))
    newer = save_report(paths, make_report(2_000))
    directory = paths.player_eval_reports_dir
    corrupt, future, bad_utf8 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    (directory / f"{corrupt}.json").write_text("{not json", encoding="utf-8")
    (directory / f"{future}.json").write_text(
        json.dumps({"schema_version": SCHEMA_VERSION + 1, "anything": "new"}), encoding="utf-8"
    )
    (directory / f"{bad_utf8}.json").write_bytes(b"\xff\xfe")
    (directory / "notes.json").write_text("{}", encoding="utf-8")  # not a report id: ignored
    (directory / ".x.json.123.tmp").write_text("", encoding="utf-8")

    listing = list_reports(paths)
    assert [e.report_id for e in listing.reports] == [newer, older]
    kinds = {p.report_id: p.kind for p in listing.problems}
    assert kinds == {
        corrupt: ReportProblemKind.INVALID,
        future: ReportProblemKind.UNSUPPORTED,
        bad_utf8: ReportProblemKind.INVALID,
    }

    assert delete_report(paths, future)  # problem rows can be deleted
    assert delete_report(paths, older)
    assert not delete_report(paths, older)
    listing = list_reports(paths)
    assert [e.report_id for e in listing.reports] == [newer]
    assert {p.report_id for p in listing.problems} == {corrupt, bad_utf8}


def test_ratings_have_no_thousands_separator() -> None:
    assert report_text.format_rating(1523) == "1523"
    assert report_text.format_rating(None) == report_text.missing()
    assert report_text.format_number(12345) == "12,345"  # counts keep theirs
    assert report_text.mean_ci(1516.4, [1486.0, 1546.2]) == "1516 (1486\u20131546)"

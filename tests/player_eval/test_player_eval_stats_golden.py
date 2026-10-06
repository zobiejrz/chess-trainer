"""Golden test: the ported stats equal the report notebook's on its cached chess.com games.

The notebook (`chess-report-generator`, next to this repository or at `$CHESS_REPORT_NB`) is run
in its own virtualenv (it needs numpy and scipy, which this app does not ship) on each
`.cache/games_*_40_rated.pkl`; the same games, converted by the chess.com adapter to `Game`,
go through `player_eval.stats`. Skipped where the notebook or its virtualenv is not present.
"""

import json
import math
import os
import pickle
import re
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from chess_puzzle_trainer.player_eval.adapters.chesscom import parse_game
from chess_puzzle_trainer.player_eval.models import (
    Account,
    Game,
    LastGames,
    Platform,
    ReportCriteria,
    TimeClass,
)
from chess_puzzle_trainer.player_eval.report_schema import validate_report
from chess_puzzle_trainer.player_eval.stats import build_basic_sections
from chess_puzzle_trainer.player_eval.stats import stats as st
from chess_puzzle_trainer.player_eval.stats.confidence import t_interval_mean, wilson_interval
from chess_puzzle_trainer.player_eval.stats.rating_trend import fit_rating_trend
from chess_puzzle_trainer.player_eval.stats.schedule import day_of_week, time_of_day_bucket
from chess_puzzle_trainer.player_eval.stats.time_management import (
    analyze_time_advantage_record,
    analyze_time_management_by_phase,
)

NB = Path(
    os.environ.get(
        "CHESS_REPORT_NB", Path(__file__).resolve().parents[3] / "chess-report-generator"
    )
)
NB_PYTHON = next(
    (p for p in (NB / ".venv/bin/python", NB / ".venv/Scripts/python.exe") if p.is_file()), None
)
PICKLES: list[Path | None] = (
    [*sorted((NB / ".cache").glob("games_*_40_rated.pkl"))] if NB_PYTHON else []
)
_NAME = re.compile(r"games_(.+)_(bullet|blitz|rapid|daily)_40_rated")

pytestmark = pytest.mark.skipif(
    not PICKLES, reason=f"report notebook, its .venv or cached games not found at {NB}"
)

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
LABELS = {
    "Checkmate": "checkmate",
    "Resignation": "resignation",
    "Timeout": "timeout",
    "Abandonment": "abandonment",
    "Draw": "draw",
}
UNKNOWN_OPENING = "Unknown Opening"
WILSON_CASES = [(0, 1), (1, 1), (3, 10), (27, 40), (40, 40)]
T_CASES: list[list[float]] = [[1, 2], [1, 2, 3, 10], [5, 5, 5], [1500, 1520, 1480, 1610, 1390]]

NOTEBOOK = r"""
import json, pickle, sys
sys.path.insert(0, sys.argv[1])
from chess_report import confidence, rating_trend, schedule, stats, time_management

path, user = sys.argv[2], sys.argv[3]
with open(path, "rb") as f:
    games = pickle.load(f)

def tallies(records):
    return {str(k): dict(v) for k, v in records.items()}

out = {}
out["per_game"] = [
    {
        "name": stats.get_opening_name(g),
        "family": stats.get_opening_family(g),
        "book": stats.get_book_depth_plies(g),
        "phase_end": stats.get_opening_phase_end_ply(g),
        "eco": stats.get_eco_code(g),
        "termination": stats.get_game_termination_reason(g),
        "color": stats.get_player_color(g, user),
        "outcome": stats.get_player_outcome(g, user),
        "day": schedule.get_day_of_week(g),
        "tod": schedule.TIME_OF_DAY_LABELS.index(schedule.get_time_of_day_bucket(g)),
    }
    for g in games
]
def color(g):
    return stats.get_player_color(g, user)

out["by_color"] = tallies(stats.summarize_record(games, user, color))
out["termination"] = {
    color: [[r, o, n] for (r, o), n in c.items()]
    for color, c in stats.summarize_termination_by_color(games, user).items()
}
out["openings"] = [
    [fam, dict(t), [[label, dict(ct), e] for label, ct, e in children], eco]
    for fam, t, children, eco in stats.group_opening_records_by_family(games, user)
]
out["opponent"] = {
    o: [v["count"], v["avg_rating"], v["avg_rating_ci"]]
    for o, v in stats.summarize_opponent_rating_by_outcome(games, user).items()
}
history = stats.get_rating_history(games, user)
out["history"] = history
out["trend"] = rating_trend.fit_rating_trend(history)
out["day"] = tallies(stats.summarize_record(games, user, schedule.get_day_of_week))
out["tod"] = tallies(stats.summarize_record(games, user, schedule.get_time_of_day_bucket))
by_phase, skipped = time_management.analyze_time_management_by_phase(games, user)
out["phase"], out["phase_skipped"] = by_phase, skipped
record, excluded = time_management.analyze_time_advantage_record(games, user)
out["advantage"], out["advantage_excluded"] = tallies(record), excluded
out["wilson"] = [confidence.wilson_interval(s, n) for s, n in json.loads(sys.argv[4])]
out["t_interval"] = [confidence.t_interval_mean(v) for v in json.loads(sys.argv[5])]
json.dump(out, sys.stdout)
"""


def assert_close(actual: Any, expected: Any, path: str = "") -> None:
    """Equal, with floats compared to 1e-9 (relative) and lists/tuples interchangeable."""
    if isinstance(expected, float) or isinstance(actual, float):
        assert isinstance(actual, int | float) and isinstance(expected, int | float), path
        if math.isinf(expected):
            assert actual == expected, path
        else:
            assert math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9), (
                f"{path}: {actual} != {expected}"
            )
    elif isinstance(expected, list | tuple):
        assert isinstance(actual, list | tuple) and len(actual) == len(expected), (
            f"{path}: {actual} != {expected}"
        )
        for i, (a, e) in enumerate(zip(actual, expected, strict=True)):
            assert_close(a, e, f"{path}[{i}]")
    elif isinstance(expected, dict):
        assert isinstance(actual, dict) and set(actual) == set(expected), (
            f"{path}: keys {sorted(map(str, actual))} != {sorted(map(str, expected))}"
        )
        for key in expected:
            assert_close(actual[key], expected[key], f"{path}.{key}")
    else:
        assert actual == expected, f"{path}: {actual!r} != {expected!r}"


def _tally(counter: Counter[Any]) -> dict[str, int]:
    return {str(k): v for k, v in counter.items()}


def _opening(name: str) -> str:
    return name or UNKNOWN_OPENING


@pytest.fixture(scope="module", params=PICKLES or [None], ids=lambda p: p.stem if p else "none")
def case(request: pytest.FixtureRequest) -> tuple[Account, list[Game], dict[str, Any]]:
    path: Path = request.param
    assert path is not None
    match = _NAME.fullmatch(path.stem)
    assert match, path.name
    username = match[1]
    assert NB_PYTHON is not None
    result = subprocess.run(
        [
            *(str(NB_PYTHON), "-c", NOTEBOOK, str(NB), str(path), username),
            *(json.dumps(WILSON_CASES), json.dumps(T_CASES)),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    expected = json.loads(result.stdout)

    with path.open("rb") as f:
        raw_games = pickle.load(f)  # the notebook's own dev cache: plain dicts and lists
    player = Account(Platform.CHESS_COM, username, "0")
    games = [parse_game(raw, player) for raw in raw_games]
    assert all(isinstance(g, Game) for g in games), [g for g in games if not isinstance(g, Game)]
    return player, games, expected  # type: ignore[return-value]


def test_per_game_fields(case: tuple[Account, list[Game], dict[str, Any]]) -> None:
    player, games, expected = case
    actual = [
        {
            "name": _opening(g.opening.name),
            "family": _opening(st.opening_family(g.opening.name)),
            "book": g.opening.book_ply,
            "phase_end": st.opening_phase_end_ply(g),
            "eco": g.opening.eco or None,
            "termination": st.termination_reason(g),
            "color": st.player_color(g, player),
            "outcome": st.player_outcome(g, player).value,
            "day": day_of_week(g),
            "tod": time_of_day_bucket(g),
        }
        for g in games
    ]
    for row in expected["per_game"]:
        row["termination"] = LABELS.get(row["termination"], "other")
        row["day"] = DAYS.index(row["day"])
    assert_close(actual, expected["per_game"], "per_game")


def test_records(case: tuple[Account, list[Game], dict[str, Any]]) -> None:
    player, games, expected = case
    by_color = st.summarize_record(games, player, lambda g: st.player_color(g, player))
    assert_close({k: _tally(v) for k, v in by_color.items()}, expected["by_color"], "by_color")

    termination = st.summarize_termination_by_color(games, player)
    actual_termination = {
        color: sorted([r, o.value, n] for (r, o), n in counter.items())
        for color, counter in termination.items()
    }
    expected_termination = {
        color: sorted([LABELS.get(r, "other"), o, n] for r, o, n in rows)
        for color, rows in expected["termination"].items()
    }
    assert_close(actual_termination, expected_termination, "termination")

    days = st.summarize_record(games, player, day_of_week)
    assert_close({DAYS[k]: _tally(v) for k, v in days.items()}, expected["day"], "day_of_week")
    tod = st.summarize_record(games, player, time_of_day_bucket)
    expected_tod = {k: v for k, v in expected["tod"].items()}
    assert sum(c.total() for c in tod.values()) == sum(
        sum(v.values()) for v in expected_tod.values()
    )
    labels = sorted(expected_tod, key=lambda label: label.split("(")[1])  # by start hour
    assert_close(
        [_tally(tod[i]) for i in sorted(tod)],
        [expected_tod[label] for label in labels],
        "time_of_day",
    )


def test_openings(case: tuple[Account, list[Game], dict[str, Any]]) -> None:
    player, games, expected = case
    actual = [
        [
            _opening(f.family),
            _tally(f.tally),
            [[_opening(c.label), _tally(c.tally), c.eco] for c in f.children],
            f.eco,
        ]
        for f in st.group_opening_records_by_family(games, player)
    ]
    assert_close(actual, expected["openings"], "openings")


def test_opponent_rating_and_trend(case: tuple[Account, list[Game], dict[str, Any]]) -> None:
    player, games, expected = case
    opponent = st.summarize_opponent_rating_by_outcome(games, player)
    assert_close(
        {o.value: [v.count, v.avg_rating, v.avg_rating_ci] for o, v in opponent.items()},
        expected["opponent"],
        "opponent",
    )
    history = st.rating_history(games, player)
    assert_close([[ms // 1000, r] for ms, r in history], expected["history"], "history")
    trend = fit_rating_trend([(ms / 1000, r) for ms, r in history])
    assert_close(
        {
            "slope_per_day": trend.slope_per_day,
            "slope_per_week": trend.slope_per_week,
            "slope_per_week_ci": trend.slope_per_week_ci,
            "direction": trend.direction.value,
            "fitted_ratings": trend.fitted_ratings,
            "fitted_ratings_lower": trend.fitted_ratings_lower,
            "fitted_ratings_upper": trend.fitted_ratings_upper,
        },
        expected["trend"],
        "trend",
    )


def test_time_management(case: tuple[Account, list[Game], dict[str, Any]]) -> None:
    player, games, expected = case
    by_phase, skipped = analyze_time_management_by_phase(games, player)
    actual = {
        phase: {
            who: {
                "avg_seconds_per_move": t.avg_seconds_per_move,
                "moves": t.moves,
                "avg_seconds_per_move_ci": t.avg_seconds_per_move_ci,
            }
            for who, t in sides.items()
        }
        for phase, sides in by_phase.items()
    }
    assert_close(actual, expected["phase"], "phase")
    assert skipped == expected["phase_skipped"]
    assert any(t.moves for sides in by_phase.values() for t in sides.values())  # clocks were read

    record, excluded = analyze_time_advantage_record(games, player)
    assert_close({k: _tally(v) for k, v in record.items()}, expected["advantage"], "advantage")
    assert excluded == expected["advantage_excluded"]


def test_confidence(case: tuple[Account, list[Game], dict[str, Any]]) -> None:
    _player, _games, expected = case
    assert_close(
        [wilson_interval(s, n) for s, n in WILSON_CASES],
        expected["wilson"],
        "wilson",
    )
    assert_close([t_interval_mean(v) for v in T_CASES], expected["t_interval"], "t_interval")


def test_sections_build_a_valid_report(case: tuple[Account, list[Game], dict[str, Any]]) -> None:
    player, games, expected = case
    sections = build_basic_sections(games, ReportCriteria(player, TimeClass.RAPID, LastGames(40)))
    assert all(s["status"] == "ok" and s["n"] >= 1 for s in sections.values())
    rows = {r["key"]: r for r in sections["results_by_color"]["rows"]}
    assert rows["all"]["games"] == len(games)
    for color, tally in expected["by_color"].items():
        assert (rows[color]["win"], rows[color]["draw"], rows[color]["loss"]) == (
            tally.get("win", 0),
            tally.get("draw", 0),
            tally.get("loss", 0),
        )
    json.dumps(sections, allow_nan=False)  # finite numbers only
    report = _report(player, games, sections)
    validate_report(report)


def _report(player: Account, games: list[Game], sections: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "algorithm_version": 1,
        "meta": {
            "player": {"platform": "chess.com", "id": player.platform_id, "name": player.username},
            "time_class": "rapid",
            "rated_only": True,
            "criteria": {"kind": "last_games", "n": 40},
            "requested_games": 40,
            "actual_games": len(games),
            "date_range": {"first_ms": games[0].end_time, "last_ms": games[-1].end_time},
            "generated_at_ms": games[-1].end_time,
            "utc_offset_s": 0,
            "engine": None,
            "cache_age_ms": None,
            "excluded": {},
        },
        "games": [
            {
                "id": g.id,
                "end_time": g.end_time,
                "color": st.player_color(g, player),
                "outcome": g.outcome_for(player).value,
                "opp_rating": g.opponent_of(player).rating,
                "opening_family": st.opening_family(g.opening.name) or None,
            }
            for g in games
        ],
        "sections": sections,
        "warnings": [],
    }

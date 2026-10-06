import json
import math
from collections import Counter

import chess
import pytest

from chess_puzzle_trainer.player_eval.models import (
    Account,
    Game,
    LastGames,
    Opening,
    Outcome,
    Platform,
    ReportCriteria,
    Side,
    Termination,
    TimeClass,
)
from chess_puzzle_trainer.player_eval.stats import build_basic_sections, low_sample_warnings
from chess_puzzle_trainer.player_eval.stats.confidence import (
    least_squares,
    linear_regression_with_ci,
    t_interval_mean,
    wilson_interval,
)
from chess_puzzle_trainer.player_eval.stats.rating_trend import Direction, fit_rating_trend
from chess_puzzle_trainer.player_eval.stats.stats import (
    group_opening_records_by_family,
    opening_family,
)
from chess_puzzle_trainer.player_eval.stats.tdist import regularized_incomplete_beta, t_ppf
from chess_puzzle_trainer.player_eval.stats.time_management import (
    analyze_time_advantage_record,
    analyze_time_management_by_phase,
    parse_time_control,
)

ME = Account(Platform.LICHESS, "Me", "me")
DAY_S = 86_400


@pytest.mark.parametrize(
    ("q", "df", "expected"),
    [  # standard t-table values (two-sided 95% / 99%, one-sided 90%)
        (0.975, 1, 12.706204736),
        (0.975, 2, 4.302652730),
        (0.975, 5, 2.570581836),
        (0.975, 10, 2.228138852),
        (0.975, 30, 2.042272456),
        (0.975, 1000, 1.962339081),
        (0.995, 4, 4.604094871),
        (0.9, 20, 1.325340707),
        (0.025, 10, -2.228138852),
        (0.5, 7, 0.0),
    ],
)
def test_t_ppf_matches_tables(q: float, df: int, expected: float) -> None:
    assert t_ppf(q, df) == pytest.approx(expected, rel=1e-9, abs=1e-12)


def test_incomplete_beta_known_values() -> None:
    assert regularized_incomplete_beta(1, 1, 0.3) == pytest.approx(0.3)
    assert regularized_incomplete_beta(2, 3, 0.4) == pytest.approx(0.5248)  # 1 - Σ binomial
    assert regularized_incomplete_beta(0.5, 0.5, 0.5) == pytest.approx(0.5)
    with pytest.raises(ValueError):
        t_ppf(1.0, 3)


def test_intervals() -> None:
    assert wilson_interval(0, 0) is None
    low, high = wilson_interval(5, 10) or (0, 0)
    assert low == pytest.approx(0.2365931, rel=1e-6) and high == pytest.approx(0.7634069, rel=1e-6)
    assert t_interval_mean([3.0]) is None
    assert t_interval_mean([5, 5, 5]) == (5, 5, 5)
    mean, low, high = t_interval_mean([1, 2, 3, 4]) or (0, 0, 0)
    assert mean == 2.5 and high - mean == pytest.approx(3.182446305 * math.sqrt(5 / 12))


def test_regression() -> None:
    assert linear_regression_with_ci([0, 1], [1, 2]) is None
    fit = linear_regression_with_ci([0, 1, 2, 3], [1, 3, 5, 7])
    assert fit is not None
    assert (fit.slope, fit.intercept) == pytest.approx((2, 1))
    assert fit.slope_ci == pytest.approx((2, 2)) and fit.fitted == pytest.approx([1, 3, 5, 7])
    flat = linear_regression_with_ci([1, 1, 1], [1, 2, 3])
    assert flat is not None and flat.slope_ci == (-math.inf, math.inf)
    assert least_squares([4, 4], [1, 3]) == (0.0, 2.0)


def test_rating_trend() -> None:
    with pytest.raises(ValueError):
        fit_rating_trend([(0, 1500)])
    two = fit_rating_trend([(0, 1500), (7 * DAY_S, 1514)])
    assert two.slope_per_week == pytest.approx(14) and two.direction is Direction.UP
    assert two.slope_per_week_ci is None and two.fitted_ratings_lower is None
    flat = fit_rating_trend([(0, 1500), (DAY_S, 1500), (2 * DAY_S, 1500.2)])  # 0.7/week
    assert flat.direction is Direction.FLAT
    down = fit_rating_trend([(i * DAY_S, 1500 - 2 * i) for i in range(10)])
    assert down.direction is Direction.DOWN and down.slope_per_week_ci is not None


@pytest.mark.parametrize(
    ("name", "family"),
    [
        ("Caro Kann Defense Fantasy Variation", "Caro Kann Defense"),
        ("Italian Game: Giuoco Piano", "Italian Game"),
        ("Queen's Gambit Declined: Charousek Variation", "Queen's Gambit Declined"),
        ("Hungarian Opening", "Hungarian Opening"),
        ("Mieses Kotrc", "Mieses Kotrc"),
        ("", ""),
    ],
)
def test_opening_family(name: str, family: str) -> None:
    assert opening_family(name) == family


def game(
    game_id: str,
    day: int,
    *,
    outcome: Outcome = Outcome.WIN,
    white: bool = True,
    opening: str = "Italian Game: Giuoco Piano",
    rating: int | None = 1500,
    opp: int | None = 1500,
    clocks: tuple[int | None, ...] | None = None,
    time_control: str = "180+2",
    plies: int = 4,
) -> Game:
    me, other = Side("Me", rating, ""), Side("Rival", opp, "")
    moves = (
        chess.Move.from_uci("g1f3"),
        chess.Move.from_uci("g8f6"),
        chess.Move.from_uci("f3g1"),
        chess.Move.from_uci("f6g8"),
    )[:plies]
    return Game(
        id=game_id,
        platform=Platform.LICHESS,
        white=me if white else other,
        black=other if white else me,
        outcome=outcome if white else outcome.flipped(),
        termination=Termination.RESIGNATION,
        time_class=TimeClass.BLITZ,
        time_control=time_control,
        rated=True,
        end_time=(1_714_521_600 + day * DAY_S) * 1000,
        opening=Opening(opening, "C50", 4),
        moves=moves,
        clocks=clocks if clocks is not None else (18_000, 17_900, 17_500, 17_000)[:plies],
    )


def test_clock_data_comes_from_game_clocks() -> None:
    games = [
        game("a", 0, clocks=(17_800, 17_900, 17_300, None)),  # white spends 2+2 s, then 5+2 s
        game("b", 1, clocks=(), time_control="180+2"),  # no clocks: skipped
        game("c", 2, time_control="1/86400"),  # daily: skipped
    ]
    by_phase, skipped = analyze_time_management_by_phase(games, ME)
    assert skipped == 2
    user, opponent = by_phase["opening"]["user"], by_phase["opening"]["opponent"]
    assert user.moves == 2 and user.avg_seconds_per_move == pytest.approx(5.5)
    assert opponent.moves == 1 and opponent.avg_seconds_per_move == pytest.approx(3.0)
    assert by_phase["overall"]["user"].moves == 2
    _record, excluded = analyze_time_advantage_record(games, ME)
    assert excluded == 3  # 4-ply games never reach the endgame
    assert parse_time_control("600") == (600, 0) and parse_time_control("-") is None


def test_lichess_names_fold_into_families() -> None:
    games = [
        game("a", 0, opening="Italian Game: Giuoco Piano"),
        game("b", 1, opening="Italian Game: Two Knights Defense", outcome=Outcome.LOSS),
        game("c", 2, opening="Italian Game"),
        game("d", 3, opening=""),
    ]
    italian, unknown = group_opening_records_by_family(games, ME)
    assert italian.family == "Italian Game" and italian.tally.total() == 3
    assert [c.label for c in italian.children] == [
        "Italian Game",
        "Giuoco Piano",
        "Two Knights Defense",
    ]
    assert unknown.family == "" and unknown.children == []


def test_sections_shapes_and_insufficient() -> None:
    criteria = ReportCriteria(ME, TimeClass.BLITZ, LastGames(10))
    games = [
        game("a", 0),
        game("b", 1, white=False, outcome=Outcome.DRAW, opp=None),
        game("c", 2, outcome=Outcome.LOSS, rating=None),
    ]
    sections = build_basic_sections(games, criteria, utc_offset_s=3600)
    json.dumps(sections, allow_nan=False)
    rows = {r["key"]: r for r in sections["results_by_color"]["rows"]}
    assert (rows["white"]["win"], rows["white"]["loss"], rows["black"]["draw"]) == (1, 1, 1)
    assert rows["all"]["games"] == 3 and len(rows["all"]["win_rate_ci"]) == 2
    assert sections["opponent_rating"]["n"] == 2
    assert sections["rating_history"] == {
        "status": "ok",
        "n": 2,
        "points": [[games[0].end_time, 1500], [games[1].end_time, 1500]],
        "trend": {
            "slope_per_day": 0.0,
            "slope_per_week": 0.0,
            "slope_per_week_ci": None,
            "direction": "flat",
            "fitted": [1500.0, 1500.0],
            "fitted_lower": None,
            "fitted_upper": None,
        },
    }
    assert [r["games"] for r in sections["day_of_week"]["rows"]] == [0, 0, 1, 1, 1, 0, 0]
    assert sections["day_of_week"]["utc_offset_s"] == 3600
    assert len(sections["time_of_day"]["rows"]) == 4
    assert sections["time_advantage"] == {"status": "insufficient", "n": 0, "min": 1}
    assert sections["terminations"]["rows"][0] == {
        "color": "white",
        "reason": "resignation",
        "outcome": "win",
        "games": 1,
    }
    assert {w["section"] for w in low_sample_warnings(sections)} == {
        name for name, s in sections.items() if s["status"] == "ok"
    }
    assert low_sample_warnings(sections, threshold=1) == []


def test_no_games() -> None:
    sections = build_basic_sections([], ReportCriteria(ME, TimeClass.BLITZ, LastGames(10)))
    assert all(s["status"] == "insufficient" for s in sections.values())
    assert Counter(s["n"] for s in sections.values()) == {0: len(sections)}

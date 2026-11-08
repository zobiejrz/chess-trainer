"""The endgame rating: Glicko-2 over the rated attempts in log order (SPEC §12.11; endgames
DESIGN §11), never stored."""

import math
from dataclasses import dataclass

import pytest

from chess_trainer.endgames.rating import (
    DAY_MS,
    GLICKO2_SCALE,
    MAX_RD,
    MIN_RD,
    POSITION_RD,
    PROVISIONAL_RD,
    SERVE_MAX,
    SERVE_MIN,
    START_RATING,
    START_RD,
    START_VOLATILITY,
    TAU,
    Game,
    Rating,
    current,
    expected_score,
    history,
    idle,
    rate,
    update,
)

T0 = 1_793_836_800_000


@dataclass(frozen=True)
class Played:
    """What the rating reads of an endgame attempt."""

    ts_ms: int
    position_rating: int
    success: bool
    rated: bool = True


def test_the_parameters_are_the_recommended_ones() -> None:
    # DESIGN §18 item 1 (open): kept as named constants
    assert (START_RATING, START_RD, START_VOLATILITY, TAU) == (1000, 350, 0.06, 0.5)
    assert (POSITION_RD, MIN_RD, MAX_RD, PROVISIONAL_RD) == (100, 45, 350, 110)
    assert (SERVE_MIN, SERVE_MAX) == (600, 2600)
    assert pytest.approx(400 / math.log(10), abs=1e-4) == GLICKO2_SCALE


def test_glickmans_example_is_reproduced() -> None:
    """Glickman, "Example of the Glicko-2 system" (2013): r 1500, RD 200, volatility 0.06,
    tau 0.5 against 1400/30 (win), 1550/100 (loss) and 1700/300 (loss) gives r' 1464.06,
    RD' 151.52 and volatility 0.05999."""
    after = rate(
        Rating(1500, 200, 0.06),
        [Game(1400, 30, 1), Game(1550, 100, 0), Game(1700, 300, 0)],
        tau=0.5,
    )
    assert after.rating == pytest.approx(1464.06, abs=0.01)
    assert after.rd == pytest.approx(151.52, abs=0.01)
    assert after.volatility == pytest.approx(0.05999, abs=0.00001)
    # on Glicko-2's own scale: μ' -0.2069, φ' 0.8722
    assert (after.rating - 1500) / GLICKO2_SCALE == pytest.approx(-0.2069, abs=0.0001)
    assert after.rd / GLICKO2_SCALE == pytest.approx(0.8722, abs=0.0001)


def test_a_period_without_games_only_widens_the_deviation() -> None:
    before = Rating(1500, 200, 0.06)
    after = rate(before, [])
    assert after.rating == before.rating and after.volatility == before.volatility
    phi = math.sqrt((200 / GLICKO2_SCALE) ** 2 + 0.06**2)
    assert after.rd == pytest.approx(phi * GLICKO2_SCALE)


def test_the_first_attempt_from_the_start_rating() -> None:
    won = update(Rating(), 1000, True, 0)
    lost = update(Rating(), 1000, False, 0)
    assert won.rating > START_RATING > lost.rating
    assert won.rating - START_RATING == pytest.approx(START_RATING - lost.rating, rel=1e-6)
    assert won.rd < START_RD and lost.rd < START_RD
    # a win against a much harder position gains more than one against an easy one
    assert update(Rating(), 1600, True, 0).rating > update(Rating(), 600, True, 0).rating


def test_idle_time_grows_the_deviation_by_sigma_squared_per_day() -> None:
    settled = Rating(1200, 60, 0.06)
    grown = idle(settled, 30)
    phi = math.sqrt((60 / GLICKO2_SCALE) ** 2 + 0.06**2 * 30)
    assert grown.rd == pytest.approx(phi * GLICKO2_SCALE)
    assert grown.rating == settled.rating and grown.volatility == settled.volatility
    assert idle(settled, 0) == settled
    assert idle(settled, -5) == settled  # a merged log need not be in time order
    assert idle(settled, 2.5).rd < idle(settled, 3).rd  # fractions of a day count


def test_the_deviation_is_capped_and_floored() -> None:
    assert idle(Rating(1200, 300, 0.06), 10_000).rd == MAX_RD
    assert update(Rating(1200, 340, 0.06), 1200, True, 365).rd < MAX_RD  # capped, then rated
    assert update(Rating(1200, 30, 0.06), 1200, True, 0).rd == MIN_RD
    # with these parameters steady practice settles above the floor (each attempt is a period
    # whose volatility widens the deviation before the game narrows it)
    rating = Rating()
    for n in range(400):
        rating = update(rating, rating.shown, n % 2 == 0, 0)
    assert MIN_RD < rating.rd < 70


def test_provisional_while_the_deviation_is_above_110() -> None:
    assert Rating(1000, 110.5).provisional
    assert not Rating(1000, 110).provisional
    assert Rating().provisional  # a new player
    points = history(Played(T0 + n * 60_000, 1000, n % 2 == 0) for n in range(30))
    assert not points[-1].rating.provisional  # settles with practice
    first_settled = next(n for n, p in enumerate(points) if not p.rating.provisional)
    assert 3 <= first_settled <= 20


def test_shown_and_serving_ratings() -> None:
    assert Rating(1234.5).shown == 1235  # half up, not to even
    assert Rating(1233.5).shown == 1234
    assert Rating(1234.49).shown == 1234
    assert Rating(1500).serving == 1500
    assert Rating(420).serving == SERVE_MIN
    assert Rating(3100).serving == SERVE_MAX


def test_history_follows_the_rated_attempts_in_log_order() -> None:
    attempts = [
        Played(T0, 1000, True),
        Played(T0 + 1000, 1500, False, rated=False),  # practice or retry: not read
        Played(T0 + 2 * DAY_MS, 1100, False),
        Played(T0 + 3 * DAY_MS, 1050, True),
    ]
    points = history(attempts)
    assert [p.ts_ms for p in points] == [T0, T0 + 2 * DAY_MS, T0 + 3 * DAY_MS]
    expected = Rating()
    expected = update(expected, 1000, True, 0)
    assert points[0].rating == expected and points[0].before == Rating()
    expected = update(expected, 1100, False, 2)  # idle since the previous rated attempt
    assert points[1].rating == expected
    assert points[1].before == idle(points[0].rating, 2)
    expected = update(expected, 1050, True, 1)
    assert points[2].rating == expected
    assert current(points) == expected


def test_unrated_attempts_do_not_reset_the_idle_time() -> None:
    rated = [Played(T0, 1000, True), Played(T0 + 10 * DAY_MS, 1000, True)]
    with_practice = [rated[0], Played(T0 + 5 * DAY_MS, 1000, True, rated=False), rated[1]]
    assert history(rated) == history(with_practice)


def test_attempts_out_of_time_order_grow_nothing() -> None:
    """A merged log need not be in `ts_ms` order: a negative gap counts as no idle time."""
    points = history([Played(T0 + DAY_MS, 1000, True), Played(T0, 1200, False)])
    assert points[1].before == points[0].rating  # no idle growth, no shrinking either
    assert points[1].rating == update(points[0].rating, 1200, False, 0)


def test_the_order_of_attempts_matters_and_is_the_log_order() -> None:
    a, b = Played(T0, 1400, True), Played(T0 + 1000, 800, False)
    assert history([a, b])[-1].rating != history([b, a])[-1].rating


def test_no_attempt_is_the_start_rating_and_now_adds_idle_time() -> None:
    assert current(()) == Rating()
    points = history([Played(T0, 1000, True)])
    assert current(points, T0 + 7 * DAY_MS) == idle(points[0].rating, 7)
    assert current(points, T0 - DAY_MS) == points[0].rating


def test_expected_score() -> None:
    assert expected_score(1500, 1500) == pytest.approx(0.5)
    assert expected_score(1650, 1500) == pytest.approx(1 - expected_score(1500, 1650))
    assert 0.5 < expected_score(1650, 1500) < 0.75

from datetime import UTC, date, datetime

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import Instant, ManualClock
from chess_trainer.player_eval.models import (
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
    Window,
    WindowKind,
    add_months,
    day_bounds_ms,
)

ME = Account(Platform.LICHESS, "MyName", "myname")


def make_game(**changes: object) -> Game:
    values: dict[str, object] = {
        "id": "abcd1234",
        "platform": Platform.LICHESS,
        "white": Side("myname", 1500, "win"),
        "black": Side("Other", 1600, "resigned"),
        "outcome": Outcome.WIN,
        "termination": Termination.RESIGNATION,
        "time_class": TimeClass.BLITZ,
        "time_control": "180+2",
        "rated": True,
        "end_time": 1_700_000_000_000,
        "opening": Opening("King's Pawn Game", "C20", 2),
        "moves": (chesscore.Move.from_uci("e2e4"), chesscore.Move.from_uci("e7e5")),
        "clocks": (18000, None),
    }
    values.update(changes)
    return Game(**values)  # type: ignore[arg-type]


def test_outcome_is_from_the_players_side() -> None:
    game = make_game()
    assert game.color_of(ME) == chesscore.WHITE  # usernames compare case-insensitively
    assert game.outcome_for(ME) is Outcome.WIN
    swapped = make_game(white=Side("Other", 1600, "resigned"), black=Side("MYNAME", 1500, "win"))
    assert swapped.outcome_for(ME) is Outcome.LOSS
    assert swapped.opponent_of(ME).name == "Other"
    assert make_game(outcome=Outcome.DRAW).outcome_for(ME) is Outcome.DRAW


def test_outcome_for_a_stranger_or_other_platform_raises() -> None:
    with pytest.raises(ValueError):
        make_game().outcome_for(Account(Platform.LICHESS, "nobody", "nobody"))
    with pytest.raises(ValueError):
        make_game().outcome_for(Account(Platform.CHESS_COM, "myname", "123"))


@pytest.mark.parametrize(
    "changes",
    [{"id": ""}, {"end_time": -1}, {"clocks": (1,)}, {"clocks": (1, -5)}],
)
def test_invalid_games_are_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        make_game(**changes)


def test_a_game_without_clocks_is_valid() -> None:
    assert make_game(clocks=()).clocks == ()


@pytest.mark.parametrize("username", ["", "has space", "a" * 65, "semi;colon"])
def test_invalid_accounts_are_rejected(username: str) -> None:
    with pytest.raises(ValueError):
        Account(Platform.CHESS_COM, username, "1")


@pytest.mark.parametrize("n", [10, 500, 1000])
def test_last_games_bounds_accept(n: int) -> None:
    assert LastGames(n).n == n


@pytest.mark.parametrize("n", [9, 1001, 0, -1, True])
def test_last_games_bounds_reject(n: int) -> None:
    with pytest.raises(ValueError):
        LastGames(n)


def test_custom_window_bounds() -> None:
    assert Window(WindowKind.CUSTOM, date(2024, 5, 1), date(2024, 5, 1))  # one day
    assert Window(WindowKind.CUSTOM, date(2020, 1, 1), date(2024, 12, 31))  # five years
    with pytest.raises(ValueError, match="5 years"):
        Window(WindowKind.CUSTOM, date(2020, 1, 1), date(2025, 1, 1))
    with pytest.raises(ValueError, match="before"):
        Window(WindowKind.CUSTOM, date(2024, 5, 2), date(2024, 5, 1))
    with pytest.raises(ValueError):
        Window(WindowKind.CUSTOM, date(2024, 5, 2))
    with pytest.raises(ValueError):
        Window(WindowKind.MONTH, date(2024, 5, 2), date(2024, 5, 3))


@pytest.mark.parametrize(
    ("kind", "first"),
    [
        (WindowKind.DAY, date(2024, 3, 31)),
        (WindowKind.WEEK, date(2024, 3, 25)),
        (WindowKind.MONTH, date(2024, 3, 1)),  # Feb 29 + 1 day
        (WindowKind.QUARTER, date(2024, 1, 1)),  # Dec 31 + 1 day
        (WindowKind.YEAR, date(2023, 4, 1)),
    ],
)
def test_rolling_windows_end_today(kind: WindowKind, first: date) -> None:
    assert Window(kind).days(date(2024, 3, 31)) == (first, date(2024, 3, 31))


def test_window_resolves_through_the_rollover_hour() -> None:
    # 02:00 local on 10 May counts as 9 May with the default rollover at 04:00
    clock = ManualClock(datetime(2024, 5, 10, 2, 0, tzinfo=UTC))
    assert Window(WindowKind.DAY).resolve(clock, 4) == (date(2024, 5, 9), date(2024, 5, 9))
    assert Window(WindowKind.DAY).resolve(clock, 0) == (date(2024, 5, 10), date(2024, 5, 10))


def test_day_bounds_ms() -> None:
    start, end = day_bounds_ms(date(2024, 5, 9), date(2024, 5, 10), 3600, 4)
    expected = datetime(2024, 5, 9, 3, 0, tzinfo=UTC)  # 04:00 at UTC+1
    assert start == Instant.from_datetime(expected).ts_ms
    assert end - start == 2 * 86_400_000
    assert Instant(start, 3600).local_day(4) == date(2024, 5, 9)
    assert Instant(start - 1, 3600).local_day(4) == date(2024, 5, 8)


def test_add_months_clamps() -> None:
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert add_months(date(2024, 1, 15), -13) == date(2022, 12, 15)


def test_report_criteria_validates() -> None:
    criteria = ReportCriteria(ME, TimeClass.RAPID, LastGames(50))
    assert criteria.rated_only
    with pytest.raises(ValueError):
        ReportCriteria(ME, "rapid", LastGames(50))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ReportCriteria(ME, TimeClass.RAPID, 50)  # type: ignore[arg-type]

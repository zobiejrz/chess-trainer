"""Opening names (SPEC.md §15.5) and what "Open in analysis board" hands over (§15.6)."""

import datetime

from chess_trainer import chesscore
from chess_trainer.analysis import from_eval_game, from_line, line_game
from chess_trainer.analysis.eco import opening_name
from chess_trainer.player_eval.models import (
    Game,
    Opening,
    Outcome,
    Platform,
    Side,
    Termination,
    TimeClass,
)


def moves(*uci: str) -> list[chesscore.Move]:
    return [chesscore.Move.from_uci(u) for u in uci]


def native_moves(*uci: str) -> list[chesscore.Move]:
    return [chesscore.Move.from_uci(u) for u in uci]


def test_the_deepest_named_position_names_the_line() -> None:
    start = chesscore.Board()
    assert opening_name(start, []) is None
    berlin = native_moves("e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "g8f6")
    assert opening_name(start, berlin) == "C65 Ruy Lopez: Berlin Defense"
    # leaving theory keeps the last name
    assert opening_name(start, [*berlin, *native_moves("a2a3", "a7a6")]) == opening_name(
        start, berlin
    )


def test_transpositions_meet() -> None:
    a = opening_name(chesscore.Board(), native_moves("g1f3", "d7d5", "d2d4"))
    b = opening_name(chesscore.Board(), native_moves("d2d4", "d7d5", "g1f3"))
    assert a == b and a is not None


def test_a_line_from_a_position() -> None:
    start = chesscore.Board("8/8/8/4k3/8/8/4P3/4K3 w - - 0 1")
    opened = from_line(
        start, native_moves("e2e4", "e5e4"), 1, chesscore.BLACK, "KPK", event="Set", round_number=3
    )
    game = opened.game
    assert game.headers["FEN"] == start.fen() and game.headers["SetUp"] == "1"
    assert game.headers["Event"] == "Set" and game.headers["Round"] == "3"
    assert [m.uci() for m in game.mainline_moves()] == ["e2e4", "e5e4"]
    assert opened.node == (0,) and opened.orientation == chesscore.BLACK and opened.name == "KPK"
    assert "FEN" not in line_game(chesscore.Board(), []).headers
    assert from_line(start, [], 5, chesscore.WHITE, "").node == ()


def test_a_downloaded_game_keeps_its_details_and_clocks() -> None:
    end = datetime.datetime(2026, 3, 4, 23, 30, tzinfo=datetime.UTC)
    game = Game(
        "abc",
        Platform.LICHESS,
        Side("Alice", 1500, "win"),
        Side("Bob", None, "resign"),
        Outcome.WIN,
        Termination.RESIGNATION,
        TimeClass.BLITZ,
        "180+2",
        True,
        int(end.timestamp() * 1000),
        Opening("Sicilian Defense", "B20", 2),
        tuple(native_moves("e2e4", "c7c5")),
        (17900, None),
    )
    opened = from_eval_game(game, 1, chesscore.BLACK, utc_offset_s=3600)
    headers = opened.game.headers
    assert headers["Event"] == "Rated blitz game" and headers["Site"] == "lichess"
    assert headers["Date"] == "2026.03.05"  # the end in local time
    assert (headers["White"], headers["Black"], headers["Result"]) == ("Alice", "Bob", "1-0")
    assert headers["WhiteElo"] == "1500" and "BlackElo" not in headers
    assert (headers["ECO"], headers["Opening"], headers["TimeControl"]) == (
        "B20",
        "Sicilian Defense",
        "180+2",
    )
    first, second = opened.game.mainline()
    assert first.clock() == 179.0 and second.clock() is None
    assert opened.node == (0,) and opened.name == "Alice vs Bob 2026-03-05"

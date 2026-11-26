"""The facade's PGN module beyond the golden tests (native DESIGN §12): reading from any text
stream (line by line, so a stream that cannot seek works and ends up right after each game),
the bulk path `read_mainlines` against `read_game` on every fixture text, the `Variant` hook
(§12.7), the FEN refusals that become recorded errors (§2's counters above 2^64 - 1, and clocks
only Python's `int()` reads), variations nested 100,000 deep, seeded garbage, header values
holding a carriage return and `tree_sans` (card 09b), and the tree, `Arrow` and exporter API the
golden tests do not reach."""

from __future__ import annotations

import io
import random
from pathlib import Path
from typing import Any

import pytest

from chess_trainer import chesscore
from chess_trainer.chesscore import pgn
from chesscore.golden import load

PGN: Any = load("pgn.json")
TEXTS = [case["text"] for case in PGN["read"]]


class LineStream:
    """A stream that can only be read line by line (no seek, no tell), like a pipe."""

    def __init__(self, text: str) -> None:
        self._lines = iter(text.replace("\n", "\n\0").split("\0"))

    def readline(self) -> str:
        return next(self._lines, "")


def games_of(text: str) -> list[pgn.Game]:
    stream = io.StringIO(text)
    games = []
    while (game := pgn.read_game(stream)) is not None:
        games.append(game)
    return games


def test_a_stream_that_cannot_seek_reads_the_same_games() -> None:
    for text in TEXTS:
        stream = LineStream(text)
        streamed = []
        while (game := pgn.read_game(stream)) is not None:
            streamed.append(summary(game))
        assert streamed == [summary(game) for game in games_of(text)]


def test_a_file_reads_game_by_game_and_offsets_follow(tmp_path: Path) -> None:
    text = next(case["text"] for case in PGN["read"] if case["name"] == "several games")
    path = tmp_path / "games.pgn"
    path.write_text(text, encoding="utf-8", newline="")
    with path.open(encoding="utf-8", newline="") as stream:
        first = pgn.read_game(stream)
        second = pgn.read_headers(stream)
        third = pgn.read_game(stream)
        assert pgn.read_game(stream) is None
    assert first is not None and first.headers["Event"] == "One"
    assert second is not None and second["Event"] == "Two"
    assert third is not None and third.headers["Event"] == "Three"


def test_read_headers_lists_only_the_headers_written() -> None:
    headers = pgn.read_headers(io.StringIO('[Zeta "z"]\n[Event "e"]\n\n1. e4 1-0\n'))
    assert headers is not None
    assert list(headers.items()) == [("Event", "e"), ("Zeta", "z")]
    assert pgn.read_headers(io.StringIO("\n\n% only skipped lines\n")) is None


@pytest.mark.parametrize("value", ["a\rb", "a\r", "\r", "\ra", "a\r\r"])
def test_a_header_value_holding_a_carriage_return_is_no_tag_pair(value: str) -> None:
    """As observed in python-chess 1.11.2 (found by card 09b): the line is dropped like any
    other line that is no tag pair. A carriage return around the value is whitespace."""
    text = f'[White "W"]\n[Foo "{value}"]\n[Black\r"B"] \r\n\n1. e4 *\n'
    game = pgn.read_game(io.StringIO(text))
    assert game is not None and game.errors == []
    assert "Foo" not in game.headers and game.headers["Black"] == "B"
    headers = pgn.read_headers(io.StringIO(text))
    assert headers is not None and list(headers) == ["White", "Black"]
    (bulk,) = pgn.read_mainlines(text)
    assert "Foo" not in bulk.headers and bulk.headers["White"] == "W"


def test_tree_sans_gives_every_moves_san_and_number() -> None:
    """One call for the whole tree, equal to `san()` and the parent's board at every node."""
    for text in TEXTS:
        for game in games_of(text):
            try:
                game.board()
            except ValueError:
                continue
            sans = pgn.tree_sans(game)
            nodes = []
            stack: list[pgn.GameNode] = [game]
            while stack:
                node = stack.pop()
                stack.extend(node.variations)
                if isinstance(node, pgn.ChildNode):
                    nodes.append(node)
            assert len(sans) == len(nodes)
            for node in nodes:
                board = node.parent.board()
                assert sans[node] == (node.san(), board.fullmove_number, board.turn)


def summary(game: pgn.Game | pgn.MainlineGame) -> tuple[Any, ...]:
    try:
        board: str | tuple[str, str] = game.board().fen()
    except ValueError as error:
        board = (type(error).__name__, str(error))
    if isinstance(game, pgn.Game):
        moves = tuple(game.mainline_moves())
        clocks = tuple(node.clock() for node in game.mainline())
    else:
        moves, clocks = game.moves, game.clocks
    errors = [(type(e).__name__, str(e)) for e in game.errors]
    return list(game.headers.items()), errors, board, moves, clocks


@pytest.mark.parametrize("chunk", [1 << 20, 64, 7])
def test_the_bulk_path_gives_what_read_game_gives(chunk: int) -> None:
    for text in TEXTS:
        expected = [summary(game) for game in games_of(text)]
        assert [summary(game) for game in pgn.read_mainlines(text)] == expected
        stream = io.StringIO(text)
        assert [summary(g) for g in pgn.read_mainlines(stream, chunk_chars=chunk)] == expected


def test_the_bulk_path_reads_a_clock_python_must_judge() -> None:
    text = "1. e4 {[%clk \u0661:00:00]} e5 {[%clk 0:00:09.5] \u00e9} *"
    (game,) = pgn.read_mainlines(text)
    assert game.clocks == (3600.0, 9.5)


class LenientHeaders(pgn.Headers):
    """The analysis board's rule (card 09b): every spelling that strips and casefolds to a
    standard name is standard chess."""

    def is_supported_variant(self) -> bool:
        variant = self.get("Variant", "")
        return variant.strip().casefold() in {"", "standard", "chess", "from position"}


class LenientGame(pgn.Game):
    def __init__(self) -> None:
        super().__init__()
        self.headers = LenientHeaders(self.headers)


@pytest.mark.parametrize("variant", [" Standard ", "", "\u017ftandard"])
def test_the_variant_hook_applies_while_reading(variant: str) -> None:
    text = f'[Variant "{variant}"]\n\n1. e4 *'
    plain = pgn.read_game(io.StringIO(text))
    assert plain is not None
    assert [str(e) for e in plain.errors] == [f"unsupported variant: {variant}"]
    with pytest.raises(ValueError, match="unsupported variant"):
        plain.board()
    lenient = pgn.read_game(io.StringIO(text), Game=LenientGame)
    assert isinstance(lenient, LenientGame)
    assert lenient.errors == []
    assert lenient.board() == chesscore.Board()
    assert lenient.headers["Variant"] == variant
    assert str(lenient).endswith(f'[Variant "{variant}"]\n\n1. e4 *')
    with pytest.raises(ValueError, match="unsupported variant"):
        str(plain)


def test_chess960_is_played_as_standard_chess_and_named() -> None:
    game = pgn.read_game(io.StringIO('[Variant "Fischer Random"]\n\n1. e4 *'))
    assert game is not None and game.errors == []
    assert game.headers.is_chess960() and game.headers.is_supported_variant()
    assert not pgn.Headers().is_chess960()


def test_a_fen_counter_above_2_64_is_a_recorded_error() -> None:
    fen = "4k3/8/8/8/8/8/8/4K3 w - - 0 99999999999999999999999"
    game = pgn.read_game(io.StringIO(f'[FEN "{fen}"]\n\n1. Kd2 *'))
    assert game is not None
    message = f"invalid fullmove number in fen: {fen!r}"
    assert [(type(e), str(e)) for e in game.errors] == [(ValueError, message)]
    assert game.variations == []
    with pytest.raises(ValueError, match="invalid fullmove number"):
        game.board()
    (bulk,) = pgn.read_mainlines(f'[FEN "{fen}"]\n\n1. Kd2 *')
    assert [str(e) for e in bulk.errors] == [message]


def test_a_fen_clock_only_python_reads_still_gives_the_root() -> None:
    """Full-width digits: Python's `int()` takes them (as `Board(fen)` does), so the reader asks
    Python for the root and reads the moves from it."""
    text = '[FEN "4k3/8/8/8/8/8/8/4K3 w - - \uff13 \uff11\uff10"]\n\n1. Kd2 Kd7 *'
    game = pgn.read_game(io.StringIO(text))
    assert game is not None and game.errors == []
    assert game.board().fen() == "4k3/8/8/8/8/8/8/4K3 w - - 3 10"
    assert [m.uci() for m in game.mainline_moves()] == ["e1d2", "e8d7"]
    (bulk,) = pgn.read_mainlines(text)
    assert bulk.errors == () and [m.uci() for m in bulk.moves] == ["e1d2", "e8d7"]
    assert bulk.board().fen() == "4k3/8/8/8/8/8/8/4K3 w - - 3 10"


def deep_nest(blocks: int) -> str:
    """The fixture's 300-deep nest extended: four variations deeper per block."""
    text = next(c["text"] for c in PGN["read"] if c["name"].startswith("variations nested"))
    flat = " ".join(text.split())
    start, end = flat.index("( 6. Ra3"), flat.index("( 8. Ra3")
    head = flat[:start]
    opened = head.count("(") + 4 * blocks
    return head + flat[start:end] * blocks + " )" * opened + " *"


def test_variations_nested_100000_deep() -> None:
    game = pgn.read_game(io.StringIO(deep_nest(25_000)))
    assert game is not None and game.errors == []
    node: pgn.GameNode = game
    depth = 0
    while node.variations:
        node = node.variations[-1]
        depth += 1
    assert depth > 100_000
    assert node.ply() == depth and not node.is_mainline()
    assert node.board().ply() == game.board().ply() + depth
    text = game.accept(pgn.StringExporter())
    assert text.startswith('[Event "?"]') and text.endswith(" *")
    assert len(str(game)) > 2_000_000
    shallow = pgn.read_game(io.StringIO(deep_nest(2_000)))
    assert shallow is not None
    exported = str(shallow)
    again = pgn.read_game(io.StringIO(exported))
    assert again is not None and str(again) == exported


GARBAGE = [
    "e4", "Nf3", "(", ")", "{", "}", "{c}", ";x\n", "\n", "\n\n", "%x\n", "$5", "!?", "1-0", "*",
    "--", "0-0", "Qxd2", '[A "b"]\n', '[FEN "bad"]\n', '[Variant "x"]\n', "﻿", "\u00e9", ")) ((",
]  # fmt: skip


def test_garbage_never_raises() -> None:
    rng = random.Random(9)
    for _ in range(400):
        text = "".join(rng.choice(GARBAGE) + rng.choice(["", " ", "\n"]) for _ in range(30))
        for game in games_of(text):
            try:
                game.board()
            except ValueError:  # a bad FEN or an unsupported variant, recorded
                assert game.errors
                continue
            str(game)
            game.accept(pgn.StringExporter())
        list(pgn.read_mainlines(text))


def test_unbalanced_variations_are_a_recorded_error() -> None:
    """python-chess raised `IndexError` from `read_game` here (native DESIGN §12.4)."""
    game = pgn.read_game(io.StringIO("1. e4 (1. d4 Qxd2) e5 ) ) ( 1... d5 ) *"))
    assert game is not None
    assert [type(e).__name__ for e in game.errors] == ["IllegalMoveError", "ValueError"]
    assert str(game.errors[-1]) == pgn.UNBALANCED_MESSAGE
    assert [m.uci() for m in game.mainline_moves()] == ["e2e4", "e7e5"]


def test_the_tree_api() -> None:
    game = pgn.Game()
    e4 = game.add_variation(chesscore.Move.from_uci("e2e4"))
    d4 = game.add_variation(chesscore.Move.from_uci("d2d4"), comment="queen's", nags=[1])
    c4 = game.add_main_variation(chesscore.Move.from_uci("c2c4"))
    assert [n.move.uci() for n in game.variations] == ["c2c4", "e2e4", "d2d4"]
    game.promote(d4)
    assert game.variations == [c4, d4, e4]
    game.demote(c4)
    game.promote_to_main(chesscore.Move.from_uci("e2e4"))
    assert game.variations == [e4, d4, c4]
    assert game.variation(1) is d4 and game.has_variation(c4)
    game.remove_variation(c4)
    assert not game.has_variation(chesscore.Move.from_uci("c2c4"))
    with pytest.raises(KeyError):
        game.remove_variation(c4)
    e5 = e4.add_variation(chesscore.Move.from_uci("e7e5"))
    assert e5.is_mainline() and not d4.is_mainline() and d4.is_main_variation() is False
    assert game.end() is e5 and e5.game() is game and e5.root() is game and e5.ply() == 2
    assert e5.board().move_stack == [e4.move, e5.move] and e5.san() == "e5"
    assert e5.uci() == "e7e5" and repr(e5) == "<ChildNode e7e5>"
    assert [n.move for n in game.mainline()] == [e4.move, e5.move]


def test_setup_and_headers() -> None:
    game = pgn.Game()
    game.headers["Variant"] = "Standard"
    game.setup("4k3/8/8/8/8/8/8/4K3 b - - 0 1")
    assert list(game.headers)[-2:] == ["FEN", "SetUp"] and "Variant" not in game.headers
    game.setup(chesscore.Board())
    assert "FEN" not in game.headers and "SetUp" not in game.headers
    headers = pgn.Headers(Zeta="z", Event="e")
    del headers["Site"]
    headers["Site"] = "s"
    assert list(headers) == ["Event", "Site", "Date", "Round", "White", "Black", "Result", "Zeta"]
    assert repr(pgn.Headers({"A": "1"})) == "Headers(A='1')"
    assert headers.copy() == headers and type(headers.copy()) is pgn.Headers


def test_arrows() -> None:
    arrow = pgn.Arrow.from_pgn("Ra1h8")
    assert (arrow.tail, arrow.head, arrow.color) == (chesscore.A1, chesscore.H8, "red")
    assert pgn.Arrow.from_pgn("Be4").pgn() == "Be4" and str(arrow) == "Ra1h8"
    assert repr(arrow) == "Arrow(A1, H8, color='red')"
    assert pgn.Arrow(0, 1, color="purple").pgn() == "Ga1b1"
    with pytest.raises(ValueError, match="invalid arrow"):
        pgn.Arrow.from_pgn("Xa1")


def test_exporter_options() -> None:
    game = pgn.read_game(io.StringIO("{root} 1. e4 $1 {c} (1. d4 {v}) e5 1-0"))
    assert game is not None
    plain = pgn.StringExporter(headers=False, comments=False, variations=False)
    assert game.accept(plain) == "1. e4 e5 1-0"
    assert game.accept(pgn.StringExporter(headers=False, columns=None)) == (
        "{ root } 1. e4 $1 { c } ( 1. d4 { v } ) 1... e5 1-0"
    )
    del game.headers["Result"]
    assert game.accept(pgn.StringExporter(headers=False, comments=False)) == (
        "1. e4 ( 1. d4 ) 1... e5 *"
    )


def test_a_lone_surrogate_is_one_character() -> None:
    # Each lone surrogate becomes one U+FFFD (native DESIGN §12.4), so the characters the
    # native reader consumed are the string's and the streaming path cuts the next game right
    # (three U+FFFD made it drop the next game's first two characters).
    text = '[Event "a\udcff"]\n\n1. e4 *\n\n[Event "b"]\n\n1. d4 *\n'
    for games in (
        list(pgn.read_mainlines(io.StringIO(text))),
        list(pgn.read_mainlines(io.StringIO(text), chunk_chars=8)),
        list(pgn.read_mainlines(text)),
    ):
        assert [game.headers["Event"] for game in games] == ["a\ufffd", "b"]
        assert [game.moves for game in games] == [
            (chesscore.Move.from_uci("e2e4"),),
            (chesscore.Move.from_uci("d2d4"),),
        ]
        assert [game.errors for game in games] == [(), ()]
    assert [g.headers["Event"] for g in games_of(text)] == ["a\ufffd", "b"]

"""PGN reading and writing: headers, several games, `read_headers` offsets, movetext, comments,
NAGs, variations, errors and what survives them, comment commands, and the exporter's text byte
for byte (native DESIGN §5.5 D15-D18, E19), against `golden/pgn.json`."""

from __future__ import annotations

import io
from collections.abc import Sequence
from types import ModuleType
from typing import Any

import pytest

from chesscore.golden import load, ucis

PGN: Any = load("pgn.json")


def node_rows(game: Any) -> list[list[Any]]:
    """The tree in preorder, main continuation first, as the fixture writes it."""
    rows: list[list[Any]] = []
    stack: list[tuple[int, Any]] = [(-1, game)]
    while stack:
        parent, node = stack.pop()
        index = len(rows)
        root = node.parent is None
        move, san = (None, None) if root else (node.move.uci(), node.san())
        arrows = [[a.tail, a.head, a.color] for a in node.arrows()]
        rows.append(
            [
                parent,
                move,
                san,
                node.comment,
                sorted(node.nags),
                node.clock(),
                arrows,
                node.is_mainline(),
            ]
        )
        stack.extend((index, child) for child in reversed(node.variations))
    return rows


def check_game(chess_pgn: ModuleType, game: Any, expected: dict[str, Any]) -> None:
    assert [[k, v] for k, v in game.headers.items()] == expected["headers"]
    assert [[type(e).__name__, str(e)] for e in game.errors] == expected["errors"]
    if "board_error" in expected:
        name, message = expected["board_error"]
        with pytest.raises(ValueError) as caught:
            game.board()
        assert (type(caught.value).__name__, str(caught.value)) == (name, message)
        return
    assert game.board().fen() == expected["board"]
    assert node_rows(game) == expected["nodes"]
    assert ucis(game.mainline_moves()) == expected["mainline"]
    assert [node.move.uci() for node in game.mainline()] == expected["mainline"]
    exporter = chess_pgn.StringExporter(headers=True, variations=True, comments=True)
    assert game.accept(exporter) == expected["exported"]
    assert str(game) == expected["str"]


@pytest.mark.parametrize("case", PGN["read"], ids=lambda c: c["name"])
def test_reading(chess_pgn: ModuleType, case: dict[str, Any]) -> None:
    stream = io.StringIO(case["text"])
    games = []
    while (game := chess_pgn.read_game(stream)) is not None:
        games.append(game)
    assert len(games) == len(case["games"])
    for game, expected in zip(games, case["games"], strict=True):
        check_game(chess_pgn, game, expected)


@pytest.mark.parametrize("case", PGN["read"], ids=lambda c: c["name"])
def test_read_headers_and_offsets(chess_pgn: ModuleType, case: dict[str, Any]) -> None:
    """`analysis/files.list_games` lists games by `stream.tell()` before each `read_headers`."""
    stream = io.StringIO(case["text"])
    found = []
    while True:
        offset = stream.tell()
        headers = chess_pgn.read_headers(stream)
        if headers is None:
            break
        found.append([offset, [[k, v] for k, v in headers.items()]])
    assert found == case["read_headers"]
    assert stream.tell() == case["end"]


def build(
    chess: ModuleType, chess_pgn: ModuleType, chess_svg: ModuleType, ops: Sequence[Any]
) -> tuple[Any, list[str]]:
    game = chess_pgn.Game()
    nodes = [game]
    comments = []
    for kind, *args in ops:
        comment = ""
        if kind == "header":
            game.headers[args[0]] = args[1]
        elif kind == "del_header":
            del game.headers[args[0]]
        elif kind == "setup":
            game.setup(chess.Board(args[0]))
        elif kind == "play":
            parent = nodes[args[0]]
            nodes.append(parent.add_variation(parent.board().parse_uci(args[1])))
        elif kind == "comment":
            nodes[args[0]].comment = args[1]
            comment = nodes[args[0]].comment
        elif kind == "nag":
            nodes[args[0]].nags.add(args[1])
        elif kind == "clock":
            nodes[args[0]].set_clock(args[1])
            comment = nodes[args[0]].comment
        elif kind == "arrows":
            arrows = [chess_svg.Arrow(t, h, color=c) for t, h, c in args[1]]
            nodes[args[0]].set_arrows(arrows)
            comment = nodes[args[0]].comment
        elif kind == "promote_to_main":
            nodes[args[0]].parent.promote_to_main(nodes[args[0]])
        elif kind == "remove":
            nodes[args[0]].parent.remove_variation(nodes[args[0]])
        else:
            raise AssertionError(f"unknown op {kind}")
        comments.append(comment)
    return game, comments


@pytest.mark.parametrize("case", PGN["build"], ids=lambda c: c["name"])
def test_writing_built_games(
    chess: ModuleType, chess_pgn: ModuleType, chess_svg: ModuleType, case: dict[str, Any]
) -> None:
    """Games built node by node, as the analysis board does: headers (Seven Tag Roster first),
    comments, NAGs, `set_clock` and `set_arrows` rewriting a comment, promote, remove."""
    game, comments = build(chess, chess_pgn, chess_svg, case["ops"])
    assert comments == case["comments"]
    check_game(chess_pgn, game, case)

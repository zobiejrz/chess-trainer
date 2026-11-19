"""Positions: FEN in and out, status, en passant, castling rights, transforms, legal moves in
python-chess's order, SAN of every legal move, game end and repetition (native DESIGN §5.5 A1-A6,
B8, B12, C14), against `golden/fen.json`, `edge.json`, `sweep.jsonl.zst` and
`pool_fens.txt.zst`."""

from __future__ import annotations

from types import ModuleType
from typing import Any

import pytest

from chesscore.golden import check_full, check_sweep, load, raises, records, text_lines

FEN: Any = load("fen.json")
EDGE: Any = load("edge.json")
SAMPLE = 7
"""The default run checks every sweep record's FEN and legal-move order, and everything else on
every 7th record; `-m slow` checks everything on the rest."""


@pytest.mark.parametrize("case", FEN["cases"], ids=lambda c: repr(c["in"])[:60])
def test_fen_parsing(chess: ModuleType, case: dict[str, Any]) -> None:
    """Every accepted form with what it sets, every rejected one with its exact message (the
    analysis board shows it, native DESIGN §5.4 row 13)."""
    if "error" in case:
        raises(case["error"], lambda: chess.Board(case["in"]))
        return
    board = chess.Board(case["in"])
    expected = case["board"]
    assert board.fen() == expected["fen"]
    assert board.fen(en_passant="fen") == expected["fen_ep"]
    assert board.turn == expected["turn"]
    assert board.castling_rights == expected["castling_rights"]
    assert board.ep_square == expected["ep_square"]
    assert (board.halfmove_clock, board.fullmove_number) == (
        expected["halfmove_clock"],
        expected["fullmove_number"],
    )
    assert board.promoted == expected["promoted"]
    assert board.occupied == expected["occupied"]
    assert int(board.status()) == expected["status"]


def test_empty_board(chess: ModuleType) -> None:
    board = chess.Board.empty()
    expected = FEN["empty"]
    assert board.fen() == expected["fen"]
    assert (board.turn, board.castling_rights, board.ep_square, board.occupied) == (
        expected["turn"],
        expected["castling_rights"],
        expected["ep_square"],
        expected["occupied"],
    )
    assert int(board.status()) == expected["status"]


@pytest.mark.parametrize("scenario", EDGE["scenarios"], ids=lambda s: s["name"])
def test_edge_scenarios(chess: ModuleType, scenario: dict[str, Any]) -> None:
    """Hand-written positions and move sequences: castling, en passant, checks, promotions,
    statuses, game end and repetition, SAN disambiguation."""
    board = chess.Board(scenario["start"])
    check_full(chess, board, scenario["records"][0])
    moves = [chess.Move.from_uci(u) for u in scenario["moves"]]
    for move, record in zip(moves, scenario["records"][1:], strict=True):
        board.push(move)
        check_full(chess, board, record)
    if moves:
        assert board.peek() == moves[-1]
        assert [board.pop() for _ in moves] == moves[::-1]
        assert board.fen(en_passant="fen") == scenario["records"][0]["fen_ep"]
        assert list(board.move_stack) == []


def test_sweep(chess: ModuleType) -> None:
    """Every sweep position (the bundled sets and openings along their lines, a sample of the
    endgame pool, the eco.tsv keys, the game fixtures): FEN round trip and legal-move order;
    captures, en passant, `is_legal`, game end, SAN and move flags on every 7th."""
    for number, record in enumerate(records("sweep.jsonl.zst")):
        check_sweep(chess, record, full=number % SAMPLE == 0)


@pytest.mark.slow
@pytest.mark.parametrize("start", range(1, SAMPLE))
def test_sweep_in_full(chess: ModuleType, start: int) -> None:
    """Everything about the sweep records the default run checks only partly."""
    for record in records("sweep.jsonl.zst")[start::SAMPLE]:
        check_sweep(chess, record)


def test_eco_keys_round_trip(chess: ModuleType) -> None:
    """Every eco.tsv key (an EPD: four fields) parses and writes back as itself (§5.4 row 8)."""
    keys = [r["in"] for r in records("sweep.jsonl.zst") if r["src"].startswith("eco/")]
    assert len(keys) == 3865
    assert [chess.Board(key).epd() for key in keys] == keys


@pytest.mark.slow
def test_every_pool_position_round_trips(chess: ModuleType) -> None:
    """All 99,599 positions of the bundled endgame pool, through FEN and back."""
    head, *fens = text_lines("pool_fens.txt.zst")
    assert head.startswith("# ")
    assert len(fens) == 99_599
    for fen in fens:
        board = chess.Board(fen)
        assert board.fen(en_passant="fen") == fen
        assert board.is_valid()

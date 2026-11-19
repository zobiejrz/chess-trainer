"""Perft: the number of leaf nodes of the legal-move tree (native DESIGN §5.5 B9).

The counts are the published ones of the Chess Programming Wiki's "Perft Results" page
(https://www.chessprogramming.org/Perft_Results): the initial position, "Kiwipete" (position 2)
and positions 3-6. Cheap depths run by default, deeper ones with `-m slow`.
"""

from __future__ import annotations

from types import ModuleType
from typing import Any

import pytest

INITIAL = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
KIWIPETE = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1"
POSITION_3 = "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1"
POSITION_4 = "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1"
POSITION_4_MIRRORED = "r2q1rk1/pP1p2pp/Q4n2/bbp1p3/Np6/1B3NBn/pPPP1PPP/R3K2R b KQ - 0 1"
POSITION_5 = "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8"
POSITION_6 = "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10"

PUBLISHED = {
    INITIAL: (20, 400, 8_902, 197_281, 4_865_609),
    KIWIPETE: (48, 2_039, 97_862, 4_085_603),
    POSITION_3: (14, 191, 2_812, 43_238, 674_624, 11_030_083),
    POSITION_4: (6, 264, 9_467, 422_333),
    POSITION_4_MIRRORED: (6, 264, 9_467, 422_333),
    POSITION_5: (44, 1_486, 62_379, 2_103_487),
    POSITION_6: (46, 2_079, 89_890, 3_894_594),
}
"""Leaf counts at depths 1, 2, … as published."""

CHEAP = {INITIAL: 4, KIWIPETE: 3, POSITION_3: 5, POSITION_4: 4, POSITION_4_MIRRORED: 4}
CHEAP |= {POSITION_5: 3, POSITION_6: 3}
"""The deepest depth the default run counts; deeper ones are slow."""


def perft(board: Any, depth: int) -> int:
    if depth == 1:
        return int(board.legal_moves.count())
    nodes = 0
    for move in list(board.legal_moves):
        board.push(move)
        nodes += perft(board, depth - 1)
        board.pop()
    return nodes


CASES = [
    pytest.param(
        fen,
        depth,
        count,
        id=f"{name}-{depth}",
        marks=[pytest.mark.slow] if depth > CHEAP[fen] else [],
    )
    for name, fen in (
        ("initial", INITIAL),
        ("kiwipete", KIWIPETE),
        ("position3", POSITION_3),
        ("position4", POSITION_4),
        ("position4-mirrored", POSITION_4_MIRRORED),
        ("position5", POSITION_5),
        ("position6", POSITION_6),
    )
    for depth, count in enumerate(PUBLISHED[fen], 1)
]


@pytest.mark.parametrize(("fen", "depth", "count"), CASES)
def test_perft(chess: ModuleType, fen: str, depth: int, count: int) -> None:
    board = chess.Board(fen)
    assert perft(board, depth) == count
    assert board.fen() == fen

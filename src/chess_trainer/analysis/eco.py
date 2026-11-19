"""Opening names for the analysis board, from the bundled `eco/eco.tsv`. SPEC.md §15.5.

Nothing here imports Qt.
"""

from __future__ import annotations

import functools
from collections.abc import Iterable
from importlib import resources

from chess_trainer import chesscore

ECO_LICENSE = "CC0-1.0"
ECO_AUTHOR = "lichess.org contributors"
ECO_SOURCE = "https://github.com/lichess-org/chess-openings"


@functools.cache
def _table() -> dict[str, tuple[str, str]]:
    text = (
        resources.files("chess_trainer.resources")
        .joinpath("eco", "eco.tsv")
        .read_text(encoding="utf-8")
    )
    table: dict[str, tuple[str, str]] = {}
    for line in text.splitlines():
        epd, eco, name = line.split("\t")
        table[epd] = (eco, name)
    return table


def opening_name(start: chesscore.Board, moves: Iterable[chesscore.Move]) -> str | None:
    """ "ECO Name" of the deepest position from `start` through `moves` that the table names
    (`start` included); `None` if it names none."""
    table = _table()
    board = start.copy(stack=False)
    found = table.get(board.epd())
    for move in moves:
        board.push(move)
        found = table.get(board.epd(), found)
    return None if found is None else f"{found[0]} {found[1]}"

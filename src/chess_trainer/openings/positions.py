"""Which openings reach a position: the board of the opening training page. See SPEC.md §14.4.

An opening *reaches* a position when one of its lines passes through it: where the line starts
(`line_start`), after any of its moves, or where it ends. Positions are compared by EPD, so
transpositions meet, as in repertoire practice (§14.8). `PositionIndex` keeps the positions of
each opening by its set id and digest, so a rescan walks only the files that changed.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator

from chess_trainer import chesscore
from chess_trainer.openings.library import Opening
from chess_trainer.openings.training import line_start
from chess_trainer.setfile import Puzzle

START_EPD = chesscore.Board().epd()
"""The initial position, where the page does not filter by position."""


def _line_boards(puzzle: Puzzle) -> Iterator[chesscore.Board]:
    """The line's start and the position after each of its moves (one board, moved on)."""
    board, moves = line_start(puzzle)
    yield board
    for move in moves:
        board.push(move)
        yield board


def line_positions(puzzle: Puzzle) -> frozenset[str]:
    """The EPDs of every position the line passes through, its start and end included."""
    return frozenset(board.epd() for board in _line_boards(puzzle))


def at_start(board: chesscore.Board) -> bool:
    """Whether `board` shows the initial position (the list is not filtered there)."""
    return board.epd() == START_EPD


class PositionIndex:
    """The positions every opening's lines pass through."""

    def __init__(self) -> None:
        self._positions: dict[uuid.UUID, tuple[bytes, frozenset[str]]] = {}

    def update(self, openings: Iterable[Opening]) -> None:
        """Index `openings` (and only them): an opening indexed before with the same digest
        keeps its positions, the others are walked."""
        positions: dict[uuid.UUID, tuple[bytes, frozenset[str]]] = {}
        for opening in openings:
            digest = opening.entry.digest
            known = self._positions.get(opening.set_id)
            if known is None or known[0] != digest:
                lines = opening.puzzle_set.puzzles
                known = digest, frozenset().union(*(line_positions(line) for line in lines))
            positions[opening.set_id] = known
        self._positions = positions

    def reaching(self, board: chesscore.Board) -> frozenset[uuid.UUID]:
        """The set ids of the indexed openings that reach `board`'s position."""
        epd = board.epd()
        return frozenset(i for i, (_, epds) in self._positions.items() if epd in epds)


def opening_board(opening: Opening) -> chesscore.Board:
    """The position a click on the opening shows: its representative position (§14.1) where a
    line passes through it (the first such line, by piece placement, which is all `opening.fen`
    gives), else the first line's position after its setup move. The board's move stack holds
    the line's moves from where it starts."""
    first = opening.puzzle_set.puzzles[0]
    targets = (opening.board.board_fen(), first.puzzle_board().board_fen())
    for target in targets:
        for puzzle in opening.puzzle_set.puzzles:
            for board in _line_boards(puzzle):
                if board.board_fen() == target:
                    return board.copy()
    return first.puzzle_board()  # not reached: the first line passes through it


def moves_text(board: chesscore.Board) -> str:
    """The moves on `board`'s stack in SAN with move numbers (`1. e4 c5 2. Nf3`); empty
    without any."""
    moves = board.move_stack
    root = board.copy()
    for _ in moves:
        root.pop()
    return root.variation_san(moves) if moves else ""

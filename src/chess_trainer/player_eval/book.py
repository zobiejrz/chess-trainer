"""The analysis board's book: how far a game follows one of the user's openings. SPEC.md §13.12
(Book).

An opening's lines (§14.1, a White line from the initial position, its first move included)
make one graph of positions (EPD, so transpositions meet) with the moves, of either side, the
lines play there. A game is in book from its start for as long as each of its moves is one the
graph plays in the position; the first move that is not ends it, whatever comes after. When
the player's move ends it, `missed_book_moves` gives what the graph plays there instead.

Nothing here imports Qt.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import chess

from chess_trainer._chess_bridge import moves_from_native
from chess_trainer.openings.training import line_start
from chess_trainer.setfile import PuzzleSet

BookGraph = Mapping[str, frozenset[chess.Move]]
"""The moves an opening's lines play, by position (EPD)."""


def book_graph(puzzle_set: PuzzleSet) -> BookGraph:
    """Every position of the set's lines with the moves (both sides') played there."""
    moves: dict[str, set[chess.Move]] = {}
    for puzzle in puzzle_set.puzzles:
        board, line = line_start(puzzle)
        played = moves_from_native(line)  # bridge: removed by card 07b
        for move, as_played in zip(line, played, strict=True):
            moves.setdefault(board.epd(), set()).add(as_played)
            board.push(move)
    return {position: frozenset(played) for position, played in moves.items()}


def book_length(moves: Sequence[chess.Move], graph: BookGraph) -> int:
    """How many plies from the initial position follow the graph (0: the first move does not)."""
    board = chess.Board()
    for ply, move in enumerate(moves):
        if move not in graph.get(board.epd(), frozenset()):
            return ply
        board.push(move)
    return len(moves)


def missed_book_moves(
    moves: Sequence[chess.Move], graph: BookGraph, player: chess.Color
) -> frozenset[chess.Move]:
    """The graph's moves in the position where `player`'s move left the book; none when the
    game follows the book to its end or the opponent leaves it."""
    plies = book_length(moves, graph)
    if plies == len(moves):
        return frozenset()
    board = chess.Board()
    for move in moves[:plies]:
        board.push(move)
    if board.turn != player:
        return frozenset()
    return graph.get(board.epd(), frozenset())

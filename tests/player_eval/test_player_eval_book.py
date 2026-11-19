"""The analysis board's book (SPEC §13.12): how far a game follows one of the user's openings."""

import uuid

from chess_trainer import chesscore
from chess_trainer.player_eval.book import book_graph, book_length, missed_book_moves
from chess_trainer.setfile import Puzzle, PuzzleSet, Section

M = chesscore.Move.from_uci


def line(*ucis: str) -> Puzzle:
    """A line from the initial position: for White the first move is played before the pre-setup
    position (§14.1), for Black it is the setup move."""
    board = chesscore.Board()
    moves = [chesscore.Move.from_uci(u) for u in ucis]
    if len(moves) % 2:  # White plays the last move: White's line
        board.push(moves.pop(0))
    return Puzzle(board, moves[0], tuple(moves[1:]))


def opening(side: str, *lines: Puzzle) -> PuzzleSet:
    return PuzzleSet(
        uuid.uuid4(),
        "Lines",
        ("Lines",),
        (Section("Lines", 0, len(lines)),),
        lines,
        {"opening.side": side},
    )


def game(*sans: str) -> list[chesscore.Move]:
    board = chesscore.Board()
    return [board.push_san(san) for san in sans]


RUY = opening(
    "white",
    line("e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "a7a6", "b5c6"),
    line("e2e4", "c7c5", "g1f3"),
)


def test_the_book_follows_both_sides_moves_until_the_first_other_move() -> None:
    graph = book_graph(RUY)
    assert book_length(game("e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Bxc6", "dxc6"), graph) == 7
    assert book_length(game("e4", "c5", "Nf3", "d6"), graph) == 3
    assert book_length(game("e4", "e5", "Nf3", "Nf6"), graph) == 3  # the opponent leaves it
    assert book_length(game("d4", "d5"), graph) == 0
    assert book_length(game("e4", "e5"), graph) == 2  # a game shorter than the line
    assert book_length([], graph) == 0


def test_a_white_line_includes_its_first_move() -> None:
    graph = book_graph(opening("white", line("d2d4", "d7d5", "c2c4")))
    assert M("d2d4") in graph[chesscore.Board().epd()]
    assert book_length(game("d4", "d5", "c4"), graph) == 3


def test_a_black_line_starts_with_the_opponents_move() -> None:
    graph = book_graph(opening("black", line("e2e4", "c7c5", "g1f3", "d7d6")))
    assert book_length(game("e4", "c5", "Nf3", "d6", "d4"), graph) == 4


def test_positions_meet_by_transposition() -> None:
    graph = book_graph(opening("white", line("g1f3", "d7d5", "d2d4", "g8f6", "c2c4")))
    # the game reaches the line's positions in another order and is out at once
    assert book_length(game("d4", "d5", "Nf3", "Nf6", "c4"), graph) == 0
    graph = book_graph(
        opening(
            "white",
            line("g1f3", "d7d5", "d2d4", "g8f6", "c2c4"),
            line("d2d4", "d7d5", "g1f3"),
        )
    )
    # 1. d4 d5 2. Nf3 reaches the first line's position: from there it follows the first line
    assert book_length(game("d4", "d5", "Nf3", "Nf6", "c4"), graph) == 5


def test_the_book_moves_the_player_missed() -> None:
    graph = book_graph(RUY)
    # White (the player) leaves the book with 3. Bc4: the book plays 3. Bb5 there
    assert missed_book_moves(game("e4", "e5", "Nf3", "Nc6", "Bc4"), graph, chesscore.WHITE) == {
        M("f1b5")
    }
    # the opponent leaves it: nothing missed
    assert missed_book_moves(game("e4", "e5", "Nf3", "Nf6"), graph, chesscore.WHITE) == frozenset()
    # the game follows it to its end: nothing missed
    assert missed_book_moves(game("e4", "e5"), graph, chesscore.WHITE) == frozenset()
    # the player's first move: what the book opens with
    assert missed_book_moves(game("d4"), graph, chesscore.WHITE) == {M("e2e4")}
    # the book's moves where it branches
    two = book_graph(opening("black", line("e2e4", "c7c5"), line("e2e4", "c7c6")))
    assert missed_book_moves(game("e4", "e5"), two, chesscore.BLACK) == {M("c7c5"), M("c7c6")}

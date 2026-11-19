"""Repertoire practice: the pooled lines, random opponent lines, accepted moves (SPEC §14.8)."""

import random
import uuid
from collections import Counter
from collections.abc import Sequence

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.openings import RepertoirePractice, RepertoireSolver
from chess_trainer.setfile import Puzzle, PuzzleSet, Section
from chess_trainer.solving import IllegalMoveError, SolvePhase, SolverStateError, Verdict

M = chesscore.Move.from_uci


def line(*ucis: str) -> Puzzle:
    """A line from the initial position: for White the first move is played before the pre-setup
    position (§14.1), for Black it is the setup move."""
    board = chesscore.Board()
    moves = [M(u) for u in ucis]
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


def practice(
    side: chesscore.Color, sets: Sequence[PuzzleSet], clock: ManualClock, seed: int = 1
) -> RepertoirePractice:
    return RepertoirePractice("Club", side, sets, clock, rng=random.Random(seed))


def play_out(solver: RepertoireSolver) -> list[str]:
    """Play the game to its end with the shown move; every move played, in UCI."""
    played = [] if solver.setup_move is None else [solver.setup_move.uci()]
    solver.mark_shown()
    while solver.phase is not SolvePhase.SOLVED:
        move = solver.expected_move
        assert move is not None
        played.append(move.uci())
        if solver.try_move(move) is Verdict.CORRECT:
            played.append(solver.play_opponent_reply().uci())
    return played


def test_as_white_the_user_moves_first_and_any_line_continues(clock: ManualClock) -> None:
    sets = [opening("white", line("e2e4", "e7e5", "g1f3"), line("e2e4", "c7c5", "g1f3"))]
    game = practice(chesscore.WHITE, sets, clock).next_solver()
    assert game.setup_move is None and game.user_side == chesscore.WHITE
    assert game.board().fen() == chesscore.STARTING_FEN
    game.mark_shown()
    assert game.accepted_moves == {M("e2e4")} and game.expected_move == M("e2e4")
    clock.advance(seconds=3)
    assert game.try_move(M("d2d4")) is Verdict.WRONG  # legal, but no line plays it
    assert game.wrong_attempts == 1 and game.phase is SolvePhase.USER_TO_MOVE
    with pytest.raises(IllegalMoveError):
        game.try_move(M("e2e5"))
    assert game.try_move(M("e2e4")) is Verdict.CORRECT
    reply = game.expected_move
    assert reply in (M("e7e5"), M("c7c5")) and game.accepted_moves == frozenset()
    assert game.play_opponent_reply() == reply
    assert game.try_move(M("g1f3")) is Verdict.SOLVED  # both lines end there
    assert game.elapsed_ms(clock.now()) == 3000
    clock.advance(seconds=5)
    assert game.elapsed_ms(clock.now()) == 3000  # frozen once the game ended
    with pytest.raises(SolverStateError):
        game.try_move(M("b8c6"))


def test_as_black_the_opponent_opens_with_a_random_line(clock: ManualClock) -> None:
    sets = [opening("black", line("e2e4", "c7c5")), opening("black", line("d2d4", "g8f6"))]
    firsts: Counter[str] = Counter()
    for seed in range(40):
        game = practice(chesscore.BLACK, sets, clock, seed).next_solver()
        assert game.setup_move is not None and game.phase is SolvePhase.AWAITING_SETUP
        moves = play_out(game)
        assert moves in (["e2e4", "c7c5"], ["d2d4", "g8f6"])
        firsts[moves[0]] += 1
    assert set(firsts) == {"e2e4", "d2d4"}  # lines of both openings come up


def test_the_opponent_picks_each_line_with_the_same_chance(clock: ManualClock) -> None:
    """Three lines answer 1.e4 with 1...e5 and one with 1...c5: e5 comes three times as often."""
    sets = [
        opening(
            "white",
            line("e2e4", "e7e5", "g1f3"),
            line("e2e4", "e7e5", "f2f4"),
            line("e2e4", "e7e5", "b1c3"),
        ),
        opening("white", line("e2e4", "c7c5", "g1f3")),
    ]
    session = practice(chesscore.WHITE, sets, clock)
    replies = Counter(play_out(session.next_solver())[1] for _ in range(2000))
    assert set(replies) == {"e7e5", "c7c5"}
    assert 0.70 < replies["e7e5"] / 2000 < 0.80


def test_a_game_ends_where_its_line_ends(clock: ManualClock) -> None:
    """After 1.e4 e5 2.Nf3 one line ends and one goes on: either can be chosen."""
    sets = [
        opening(
            "white",
            line("e2e4", "e7e5", "g1f3"),
            line("e2e4", "e7e5", "g1f3", "b8c6", "f1b5"),
        )
    ]
    session = practice(chesscore.WHITE, sets, clock)
    games = {tuple(play_out(session.next_solver())) for _ in range(60)}
    assert games == {
        ("e2e4", "e7e5", "g1f3"),
        ("e2e4", "e7e5", "g1f3", "b8c6", "f1b5"),
    }


def test_positions_meet_by_transposition(clock: ManualClock) -> None:
    """1.d4 Nf6 2.c4 and 1.c4 Nf6 2.d4 reach one position: both lines' moves are right there,
    whichever move order was played, and the most common move is the one shown."""
    sets = [
        opening(
            "black",
            line("d2d4", "g8f6", "c2c4", "e7e6"),
            line("c2c4", "g8f6", "d2d4", "g7g6"),
            line("c2c4", "g8f6", "d2d4", "g7g6"),
        )
    ]
    session = practice(chesscore.BLACK, sets, clock)
    for _ in range(20):
        game = session.next_solver()
        game.mark_shown()
        assert game.try_move(M("g8f6")) is Verdict.CORRECT
        game.play_opponent_reply()
        assert game.accepted_moves == {M("e7e6"), M("g7g6")}
        assert game.expected_move == M("g7g6")
        assert game.try_move(M("e7e6")) is Verdict.SOLVED


def test_hints_show_the_piece_then_the_move(clock: ManualClock) -> None:
    game = practice(chesscore.WHITE, [opening("white", line("e2e4", "e7e5", "g1f3"))], clock)
    solver = game.next_solver()
    with pytest.raises(SolverStateError):
        solver.hint()
    solver.mark_shown()
    first, second, third = solver.hint(), solver.hint(), solver.hint()
    assert (first.level, second.level, third.level) == (1, 2, 2)
    assert first.square == chesscore.E2 and second.move == M("e2e4")
    assert solver.hints_used == 2


def test_a_game_needs_lines_of_the_side(clock: ManualClock) -> None:
    with pytest.raises(ValueError):
        practice(chesscore.WHITE, [], clock)
    with pytest.raises(ValueError):
        practice(chesscore.WHITE, [opening("black", line("e2e4", "c7c5"))], clock)
    session = practice(chesscore.BLACK, [opening("black", line("e2e4", "c7c5"))] * 2, clock)
    assert (session.line_count, session.opening_count, session.name) == (2, 2, "Club")

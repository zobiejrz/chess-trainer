"""Which position comes next, and which featured ones are done (SPEC §12.11)."""

import random

import chess

from chess_puzzle_trainer.endgames import (
    EndgameFile,
    Goal,
    GoalKind,
    PositionSelector,
    Role,
)
from chess_puzzle_trainer.endgames.codec import EndgamePosition

GOAL = Goal(GoalKind.PROMOTE, piece=chess.QUEEN)


class Done:
    """The set of completed featured positions, as the statistics would answer for it."""

    def __init__(self) -> None:
        self.fingerprints: set[tuple[str, Role, str]] = set()

    def __call__(self, type_id: str, role: Role, fingerprint: str) -> bool:
        return (type_id, role, fingerprint) in self.fingerprints


def selector_for(done: Done | None = None, seed: int = 1) -> PositionSelector:
    return PositionSelector(done or Done(), random.Random(seed))


def position(index: int, role: Role = Role.ATTACK, *, featured: bool = False) -> EndgamePosition:
    """A distinct KPvK position per index (the pawn's square), White to move."""
    board = chess.Board(None)
    board.set_piece_at(chess.E1, chess.Piece(chess.KING, chess.WHITE))
    board.set_piece_at(chess.H8, chess.Piece(chess.KING, chess.BLACK))
    board.set_piece_at(chess.A2 + index, chess.Piece(chess.PAWN, chess.WHITE))
    return EndgamePosition(board, "theme", role, GOAL, 5, 8, featured, None)


def endgame(*positions: EndgamePosition) -> EndgameFile:
    return EndgameFile("demo", 1, tuple(positions))


def run(selector: PositionSelector, file: EndgameFile, role: Role, count: int) -> list[int]:
    return [selector.next(file, role).index for _ in range(count)]


def test_featured_positions_come_first_in_file_order_then_the_bag() -> None:
    file = endgame(
        position(0),
        position(1, featured=True),
        position(2),
        position(3, featured=True),
        position(4),
    )
    selector = selector_for(seed=1)
    order = run(selector, file, Role.ATTACK, 5)
    assert order[:2] == [1, 3]  # featured, in file order
    assert sorted(order[2:]) == [0, 2, 4]  # then the others, each once


def test_a_pending_featured_position_is_not_in_the_bag_and_comes_once_per_run() -> None:
    file = endgame(position(0), position(1, featured=True), position(2))
    selector = selector_for(seed=2)
    order = run(selector, file, Role.ATTACK, 9)
    assert order[0] == 1
    assert 1 not in order[1:]  # failed or skipped: it waits for the next run of the app


def test_a_completed_featured_position_becomes_an_ordinary_one() -> None:
    file = endgame(position(0), position(1, featured=True), position(2))
    done = Done()
    first = selector_for(done, 3).next(file, Role.ATTACK)
    assert first.index == 1 and first.featured
    done.fingerprints.add(("demo", Role.ATTACK, first.fingerprint))  # the statistics remember it
    again = selector_for(done, 3)
    order = run(again, file, Role.ATTACK, 3)
    assert sorted(order) == [0, 1, 2]  # no longer first, and in the bag with the others


def test_completion_is_per_role_and_type() -> None:
    file = endgame(position(0, featured=True), position(1, Role.DEFEND, featured=True))
    done = Done()
    done.fingerprints.add(("demo", Role.DEFEND, file.positions[0].board.fen()))  # another role
    done.fingerprints.add(("other", Role.ATTACK, file.positions[0].board.fen()))  # another type
    assert selector_for(done).next(file, Role.ATTACK).index == 0  # still pending


def test_the_fingerprint_is_the_stored_boards_fen_whatever_the_transform() -> None:
    file = endgame(position(0, featured=True))
    for seed in range(8):
        choice = selector_for(seed=seed).next(file, Role.ATTACK)
        assert choice.fingerprint == file.positions[0].board.fen()


def test_the_bag_shows_every_position_once_before_reshuffling() -> None:
    file = endgame(*(position(i) for i in range(6)))
    selector = selector_for(seed=4)
    first, second = run(selector, file, Role.ATTACK, 6), run(selector, file, Role.ATTACK, 6)
    assert sorted(first) == sorted(second) == list(range(6))
    assert first[-1] != second[0]  # no repeat across the reshuffle


def test_bags_are_kept_per_type_and_role() -> None:
    file = endgame(position(0), position(1), position(2, Role.DEFEND), position(3, Role.DEFEND))
    selector = selector_for(seed=5)
    attack = run(selector, file, Role.ATTACK, 2)
    defend = run(selector, file, Role.DEFEND, 2)
    assert sorted(attack) == [0, 1] and sorted(defend) == [2, 3]
    other = EndgameFile("other", 1, file.positions)
    assert sorted(run(selector, other, Role.ATTACK, 2)) == [0, 1]  # its own bag


def test_the_same_seed_gives_the_same_sequence() -> None:
    file = endgame(*(position(i) for i in range(6)))
    one = run(selector_for(seed=9), file, Role.ATTACK, 8)
    two = run(selector_for(seed=9), file, Role.ATTACK, 8)
    assert one == two


def test_positions_arrive_transformed_with_the_users_side_for_orientation() -> None:
    file = endgame(position(0), position(1, Role.DEFEND))
    selector = selector_for(seed=6)
    seen = set()
    for _ in range(60):
        choice = selector.next(file, Role.ATTACK)
        seen.add((choice.picked.flipped, choice.picked.swapped, choice.picked.user_color))
        assert choice.picked.role is Role.ATTACK
    assert {(f, s) for f, s, _ in seen} == {
        (False, False),
        (True, False),
        (False, True),
        (True, True),
    }
    assert {c for _, s, c in seen if s} == {chess.BLACK} and {c for _, s, c in seen if not s} == {
        chess.WHITE
    }


def test_a_role_without_positions_is_an_error() -> None:
    selector = selector_for(seed=1)
    try:
        selector.next(endgame(position(0)), Role.DEFEND)
    except LookupError as exc:
        assert "defend" in str(exc)
    else:
        raise AssertionError("expected LookupError")

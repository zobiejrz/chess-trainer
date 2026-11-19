import pytest

from chess_trainer import chesscore
from chess_trainer.solving import MoveHistory

M = chesscore.Move.from_uci


def history(*ucis: str) -> MoveHistory:
    moves = MoveHistory(chesscore.Board())
    for uci in ucis:
        moves.push(M(uci))
    return moves


def test_empty_history_cannot_move() -> None:
    moves = history()
    assert moves.live_ply == moves.shown_ply == 0
    assert moves.at_live
    assert not moves.can_go_back and not moves.can_go_forward
    assert moves.board() == chesscore.Board()


def test_pushing_at_the_live_position_follows_it() -> None:
    moves = history("e2e4", "d7d5")
    assert moves.shown_ply == moves.live_ply == 2
    assert moves.can_go_back and not moves.can_go_forward
    assert moves.board().move_stack == [M("e2e4"), M("d7d5")]


def test_going_back_and_forward() -> None:
    moves = history("e2e4", "d7d5", "e4d5")
    assert moves.go(1) == 1
    assert not moves.at_live
    assert moves.can_go_back and moves.can_go_forward
    assert moves.board().move_stack == [M("e2e4")]
    assert moves.go(0) == 0
    assert not moves.can_go_back and moves.can_go_forward
    assert moves.go_live() == 3 and moves.at_live


def test_go_is_clamped() -> None:
    moves = history("e2e4")
    assert moves.go(-3) == 0
    assert moves.go(9) == 1


def test_pushing_while_browsing_keeps_the_shown_position() -> None:
    moves = history("e2e4", "d7d5")
    moves.go(1)
    moves.push(M("e4d5"))
    assert moves.shown_ply == 1 and moves.live_ply == 3


def test_board_of_any_ply_and_root_without_stack() -> None:
    root = chesscore.Board()
    root.push(M("g1f3"))  # the root's own history is not part of the line
    moves = MoveHistory(root)
    moves.push(M("d7d5"))
    assert moves.board(0).move_stack == []
    assert moves.board(0).fen() == root.fen()
    assert moves.board(1).move_stack == [M("d7d5")]
    with pytest.raises(IndexError):
        moves.board(2)

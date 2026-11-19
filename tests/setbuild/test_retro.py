import pytest

from chess_trainer import chesscore
from chess_trainer.setbuild.retro import NoSetupMoveError, synthesize_setup
from chess_trainer.setfile import encode_position


@pytest.mark.parametrize(
    "fen",
    [
        "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1",  # white to solve
        "3r2k1/5ppp/8/8/8/8/5PPP/6K1 b - - 0 1",  # black to solve
        "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4",  # castling
        "4k3/8/8/8/8/8/8/4R1K1 b - - 0 1",  # solver in check: setup must give check
        "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3",  # en passant
        "rnbqkbnr/pppp1ppp/8/8/3Pp3/8/PPP1PPPP/RNBQKBNR b KQkq d3 0 3",  # en passant, black
    ],
)
def test_setup_leads_to_position(fen: str) -> None:
    position = chesscore.Board(fen)
    pre, move = synthesize_setup(position)
    assert pre.is_valid()
    assert pre.turn != position.turn
    assert pre.is_legal(move)
    assert not pre.is_capture(move) and move.promotion is None and not pre.is_castling(move)
    after = pre.copy()
    after.push(move)
    assert encode_position(after) == encode_position(position)
    assert synthesize_setup(position) == (pre, move)  # deterministic


def test_en_passant_forces_the_double_push() -> None:
    position = chesscore.Board("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3")
    _, move = synthesize_setup(position)
    assert move == chesscore.Move.from_uci("f7f5")


def test_check_requires_a_checking_move() -> None:
    position = chesscore.Board("4k3/8/8/8/8/8/8/4R1K1 b - - 0 1")
    pre, move = synthesize_setup(position)
    assert pre.gives_check(move)


def test_prefers_a_knight_move() -> None:
    position = chesscore.Board(
        "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"
    )
    pre, move = synthesize_setup(position)
    assert pre.piece_type_at(move.from_square) == chesscore.KNIGHT


def test_avoids_leaving_the_mover_in_check_when_possible() -> None:
    position = chesscore.Board("6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1")
    pre, _ = synthesize_setup(position)
    assert not pre.is_check()


@pytest.mark.parametrize(
    "fen",
    [
        "6Nk/6RP/8/8/8/8/8/3K4 w - - 0 1",  # black king boxed in by white pieces
        "r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1",  # every white move would lose castling
    ],
)
def test_impossible_positions(fen: str) -> None:
    with pytest.raises(NoSetupMoveError):
        synthesize_setup(chesscore.Board(fen))

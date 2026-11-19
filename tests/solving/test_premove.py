from chess_trainer import chesscore
from chess_trainer.solving import premove_targets


def targets(fen: str, square: chesscore.Square) -> set[str]:
    return {move.uci() for move in premove_targets(chesscore.Board(fen), square)}


def test_empty_square_has_no_premoves() -> None:
    assert premove_targets(chesscore.Board(), chesscore.E4) == []


def test_pawn_pushes_and_both_diagonals() -> None:
    # Black to move: White premoves. The diagonals are offered although nothing is there yet.
    fen = "4k3/8/8/8/8/8/4P3/4K3 b - - 0 1"
    assert targets(fen, chesscore.E2) == {"e2e3", "e2e4", "e2d3", "e2f3"}
    assert targets("4k3/8/8/8/8/4P3/8/4K3 b - - 0 1", chesscore.E3) == {"e3e4", "e3d4", "e3f4"}


def test_black_pawn_moves_down_the_board() -> None:
    fen = "4k3/p7/8/8/8/8/8/4K3 w - - 0 1"
    assert targets(fen, chesscore.A7) == {"a7a6", "a7a5", "a7b6"}


def test_pawn_on_seventh_rank_premoves_every_promotion() -> None:
    moves = targets("4k3/6P1/8/8/8/8/8/4K3 b - - 0 1", chesscore.G7)
    assert moves == {f"g7{to}{p}" for to in ("f8", "g8", "h8") for p in "qnrb"}


def test_sliders_ignore_blockers_and_own_pieces_are_targets() -> None:
    # The rook's rays run through the pawn on a4 and the knight on c1 (a recapture square).
    fen = "4k3/8/8/8/P7/8/8/R1N1K3 b - - 0 1"
    rook = targets(fen, chesscore.A1)
    assert {"a1a4", "a1a8", "a1c1", "a1h1"} <= rook
    assert len(rook) == 14
    bishop = targets("4k3/8/8/8/8/8/1P6/B3K3 b - - 0 1", chesscore.A1)
    assert bishop == {f"a1{chesscore.square_name(chesscore.square(i, i))}" for i in range(1, 8)}


def test_knight_and_king_jumps() -> None:
    fen = "4k3/8/8/8/8/8/8/N3K3 b - - 0 1"
    assert targets(fen, chesscore.A1) == {"a1b3", "a1c2"}
    assert targets(fen, chesscore.E1) == {"e1d1", "e1f1", "e1d2", "e1e2", "e1f2"}


def test_castling_premoves_follow_castling_rights() -> None:
    both = "r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1"
    assert {"e1g1", "e1c1"} <= targets(both, chesscore.E1)
    kingside = targets("r3k2r/8/8/8/8/8/8/R3K2R b K - 0 1", chesscore.E1)
    assert "e1g1" in kingside and "e1c1" not in kingside
    assert {"e8g8", "e8c8"} <= targets("r3k2r/8/8/8/8/8/8/R3K2R w kq - 0 1", chesscore.E8)


def test_targets_cover_whatever_becomes_legal() -> None:
    """Every move legal after any opponent reply was offered as a premove beforehand."""
    board = chesscore.Board("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3")
    board.turn = chesscore.BLACK  # White premoves while Black is to move
    offered = {
        move
        for square in chesscore.SquareSet(board.occupied_co[chesscore.WHITE])
        for move in premove_targets(board, square)
    }
    for reply in list(board.legal_moves):
        board.push(reply)
        assert set(board.legal_moves) <= offered
        board.pop()

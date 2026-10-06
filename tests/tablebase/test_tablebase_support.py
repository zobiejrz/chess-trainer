"""Which positions the service accepts (SPEC §12.3). Needs no real tables."""

import random
from pathlib import Path

import chess
import pytest

from chess_puzzle_trainer.tablebase import (
    Result,
    TablebaseService,
    Unsupported,
    UnsupportedReason,
)

KRVK = "8/8/8/8/8/2k5/8/K6R w - - 0 1"
KQVK = "8/8/8/8/8/2k5/8/K6Q w - - 0 1"
KPVK = "8/8/8/8/8/2k5/4P3/K7 w - - 0 1"


def make_dir(tmp_path: Path, *files: str) -> Path:
    for name in files:
        (tmp_path / name).write_bytes(b"")  # tables are opened lazily; support only needs names
    return tmp_path


@pytest.fixture
def krvk_only(tmp_path: Path) -> TablebaseService:
    return TablebaseService(make_dir(tmp_path, "KRvK.rtbw", "KRvK.rtbz"))


def test_supports_when_every_needed_table_exists(krvk_only: TablebaseService) -> None:
    assert krvk_only.tables == {"KRvK"}
    assert krvk_only.supports(chess.Board(KRVK))


def test_missing_table_is_unsupported_not_an_exception(krvk_only: TablebaseService) -> None:
    board = chess.Board(KQVK)
    assert not krvk_only.supports(board)
    problem = krvk_only.unsupported(board)
    assert problem == Unsupported(UnsupportedReason.MISSING_TABLES, "KQvK")
    for outcome in (
        krvk_only.result(board),
        krvk_only.probe_wdl(board),
        krvk_only.probe_dtz(board),
        krvk_only.classify_moves(board),
        krvk_only.result_preserving_moves(board),
        krvk_only.best_defense(board, random.Random(0)),
        krvk_only.trickiest_try(board, random.Random(0)),
    ):
        assert outcome == problem


def test_a_table_reachable_by_promotion_is_needed(krvk_only: TablebaseService) -> None:
    # KPvK itself is missing, and so would be KQvK, KRvK, KBvK, KNvK behind its promotions.
    problem = krvk_only.unsupported(chess.Board(KPVK))
    assert isinstance(problem, Unsupported)
    assert problem.reason is UnsupportedReason.MISSING_TABLES
    assert "KPvK" in problem.detail
    assert "KRvK" not in problem.detail


def test_a_table_needs_both_files(tmp_path: Path) -> None:
    service = TablebaseService(make_dir(tmp_path, "KRvK.rtbw"))
    assert service.tables == frozenset()
    assert not service.supports(chess.Board(KRVK))


def test_castling_rights_are_unsupported(krvk_only: TablebaseService) -> None:
    board = chess.Board("4k3/8/8/8/8/8/8/R3K3 w Q - 0 1")
    assert krvk_only.unsupported(board) == Unsupported(UnsupportedReason.CASTLING_RIGHTS)


def test_invalid_positions_are_unsupported(krvk_only: TablebaseService) -> None:
    no_black_king = chess.Board("8/8/8/8/8/8/8/K6R w - - 0 1")
    assert krvk_only.unsupported(no_black_king) == Unsupported(UnsupportedReason.INVALID_POSITION)


def test_too_many_pieces_are_unsupported(krvk_only: TablebaseService) -> None:
    assert not krvk_only.supports(chess.Board())


def test_insufficient_material_needs_no_table(tmp_path: Path) -> None:
    service = TablebaseService(tmp_path)
    for fen in ("8/8/8/8/8/2k5/8/K1B5 w - - 0 1", "8/8/8/8/8/2k5/8/K1N5 b - - 0 1"):
        board = chess.Board(fen)
        assert service.supports(board)
        assert service.result(board) is Result.DRAW
        assert service.probe_wdl(board) == 0
        assert service.probe_dtz(board) == 0
        moves = service.classify_moves(board)
        assert not isinstance(moves, Unsupported)
        assert {e.result for e in moves} == {Result.DRAW}

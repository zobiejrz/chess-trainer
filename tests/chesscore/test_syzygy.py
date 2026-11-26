"""The facade's Syzygy module beyond the golden tests (native DESIGN §8.8): `probe_root`, the
errors raised before Fathom is called, closing, and Fathom's one process-wide index following
the `Tablebase` that probes (another directory, files added later, several threads). Needs the
local 3-4-5 tables in `data/syzygy`; skipped without them."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.chesscore import syzygy
from chesscore.golden import SYZYGY, need_tables

KBN = "8/8/k7/8/8/2B5/N7/7K b - - 0 1"  # black to move, lost: DTZ -63
KQVK = "8/8/8/8/8/2k5/8/K6Q w - - 0 1"
KRVK = "8/8/8/8/8/2k5/8/K6R w - - 0 1"
MATE_IN_ONE = "k7/8/1K6/8/8/8/7Q/8 w - - 0 1"


@pytest.fixture
def tables() -> Iterator[syzygy.Tablebase]:
    need_tables()
    with syzygy.open_tablebase(SYZYGY) as tablebase:
        yield tablebase


def copy_tables(target: Path, *names: str) -> Path:
    target.mkdir(parents=True, exist_ok=True)
    for name in names:
        for suffix in (".rtbw", ".rtbz"):
            shutil.copy(SYZYGY / f"{name}{suffix}", target / f"{name}{suffix}")
    return target


def test_probe_root_gives_every_legal_move_in_order(tables: syzygy.Tablebase) -> None:
    board = chesscore.Board(KBN)
    probe = tables.probe_root(board)
    assert probe.dtz == tables.probe_dtz(board) == -63
    assert [m.move for m in probe.moves] == list(board.legal_moves)
    assert all(not m.zeroing and m.end is syzygy.MoveEnd.NONE for m in probe.moves)
    mate = tables.probe_root(chesscore.Board(MATE_IN_ONE))
    by_move = {m.move: m for m in mate.moves}
    assert by_move[chesscore.Move.from_uci("h2h8")].end is syzygy.MoveEnd.CHECKMATE
    assert by_move[chesscore.Move.from_uci("h2h8")].dtz == 1


def test_positions_fathom_must_not_see_raise_first(tables: syzygy.Tablebase) -> None:
    castling = chesscore.Board("4k3/8/8/8/8/8/8/R3K3 w Q - 0 1")
    with pytest.raises(KeyError) as caught:
        tables.probe_wdl(castling)
    assert type(caught.value) is KeyError
    assert caught.value.args == (
        "syzygy tables do not contain positions with castling rights: "
        "4k3/8/8/8/8/8/8/R3K3 w Q - 0 1",
    )
    with pytest.raises(KeyError) as caught:
        tables.probe_root(chesscore.Board(chesscore.STARTING_FEN.replace("KQkq", "-")))
    assert type(caught.value) is KeyError
    with pytest.raises(syzygy.MissingTableError):  # no black king
        tables.probe_dtz(chesscore.Board("8/8/8/8/8/8/8/K6R w - - 0 1"))
    with pytest.raises(syzygy.MissingTableError):  # six pieces, no table
        tables.probe_dtz(chesscore.Board("6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1"))


def test_a_closed_tablebase_probes_nothing(tables: syzygy.Tablebase) -> None:
    board = chesscore.Board(KQVK)
    assert tables.probe_wdl(board) == 2
    tables.close()
    with pytest.raises(syzygy.MissingTableError):
        tables.probe_wdl(board)
    tables.close()  # twice is harmless


def test_one_directory_per_tablebase(tables: syzygy.Tablebase, tmp_path: Path) -> None:
    assert tables.add_directory(SYZYGY) == 290  # the same one again is fine
    with pytest.raises(ValueError):
        tables.add_directory(tmp_path)


def test_the_index_follows_the_tablebase_that_probes(
    tables: syzygy.Tablebase, tmp_path: Path
) -> None:
    only_krvk = syzygy.open_tablebase(copy_tables(tmp_path / "krvk", "KRvK"))
    queen, rook = chesscore.Board(KQVK), chesscore.Board(KRVK)
    for _ in range(3):
        assert tables.probe_dtz(queen) > 0
        with pytest.raises(syzygy.MissingTableError):
            only_krvk.probe_dtz(queen)
        assert only_krvk.probe_dtz(rook) == tables.probe_dtz(rook)
    only_krvk.close()


def test_a_tablebase_opened_later_sees_new_files(tmp_path: Path) -> None:
    need_tables()
    folder = tmp_path / "download"
    folder.mkdir()
    first = syzygy.open_tablebase(folder)
    with pytest.raises(syzygy.MissingTableError):
        first.probe_wdl(chesscore.Board(KRVK))
    copy_tables(folder, "KRvK")  # a download finishing
    second = syzygy.open_tablebase(folder)
    assert second.probe_wdl(chesscore.Board(KRVK)) == 2
    first.close()
    second.close()


def test_threads_on_two_directories_match_one_thread(
    tables: syzygy.Tablebase, tmp_path: Path
) -> None:
    only_krvk = syzygy.open_tablebase(copy_tables(tmp_path / "krvk", "KRvK"))
    boards = [chesscore.Board(fen) for fen in (KBN, KQVK, KRVK, MATE_IN_ONE)]

    def probe(index: int) -> object:
        source = tables if index % 3 else only_krvk
        board = boards[index % len(boards)]
        try:
            return source.probe_root(board)
        except syzygy.MissingTableError:
            return "missing"

    expected = [probe(index) for index in range(48)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(probe, range(48))) == expected
    only_krvk.close()


def test_a_path_fathom_would_split_holds_no_tables(tmp_path: Path) -> None:
    need_tables()
    folder = copy_tables(tmp_path / f"a{os.pathsep}b", "KRvK")
    with syzygy.open_tablebase(folder) as split, pytest.raises(syzygy.MissingTableError):
        split.probe_wdl(chesscore.Board(KRVK))


def test_dependencies_refuse_more_than_seven_pieces() -> None:
    assert "KQRPvKQR" in set(syzygy.all_dependencies(["KQRPvKQR"]))
    with pytest.raises(ValueError, match="up to 7 pieces, not 8"):
        list(syzygy.all_dependencies(["KQRPvKQRP"]))
    # the whole board answers at once instead of computing millions of tables
    with pytest.raises(ValueError, match="not 32"):
        list(syzygy.all_dependencies(["KQRRBBNNPPPPPPPPvKQRRBBNNPPPPPPPP"]))

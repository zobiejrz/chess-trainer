"""Syzygy probing: WDL and DTZ (python-chess conventions: en passant, mate, stalemate, cursed
wins, blessed losses, the 50-move boundary), table keys, dependencies and names (native DESIGN
§5.5 F20), against `golden/syzygy.json`. Needs the local 3-4-5 tables in `data/syzygy`; skipped
without them. The service built on top is pinned in `test_golden_app.py`."""

from __future__ import annotations

import functools
from collections.abc import Iterator
from types import ModuleType
from typing import Any

import pytest

from chesscore.golden import SYZYGY, load, need_tables, raises

FIXTURE: Any = load("syzygy.json")


@pytest.fixture
def tables(chess_syzygy: ModuleType) -> Iterator[Any]:
    need_tables()
    tablebase = chess_syzygy.Tablebase()
    tablebase.add_directory(str(SYZYGY))
    yield tablebase
    tablebase.close()


@pytest.mark.parametrize("case", FIXTURE["probes"], ids=lambda c: c["fen"])
def test_probes(
    chess: ModuleType, chess_syzygy: ModuleType, tables: Any, case: dict[str, Any]
) -> None:
    board = chess.Board(case["fen"])
    assert board.is_valid() == case["valid"]
    if not case["valid"]:
        return
    key = chess_syzygy.calc_key(board)
    assert key == case["key"]
    assert sorted(chess_syzygy.all_dependencies([key])) == case["dependencies"]
    for name, probe in (("wdl", tables.probe_wdl), ("dtz", tables.probe_dtz)):
        expected = case[name]
        if isinstance(expected, dict):  # MissingTableError, a KeyError
            raises(expected["error"], functools.partial(probe, board), chess_syzygy)
        else:
            assert probe(board) == expected, name
    assert board.fen() == case["fen"]  # probing leaves the board as it was


@pytest.mark.parametrize("case", FIXTURE["tablenames"], ids=lambda c: repr(c["name"]))
def test_table_names(chess_syzygy: ModuleType, case: dict[str, Any]) -> None:
    assert chess_syzygy.is_tablename(case["name"]) == case["default"]
    assert chess_syzygy.is_tablename(case["name"], piece_count=None) == case["any_count"]


def test_missing_table_error_is_a_key_error(chess_syzygy: ModuleType) -> None:
    """`tablebase/service.py` catches it as `KeyError`."""
    assert issubclass(chess_syzygy.MissingTableError, KeyError)

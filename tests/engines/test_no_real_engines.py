"""Tests never start the real engines on this computer (native DESIGN invariant 8): the engines
the app looks up on `PATH` are hidden from every test not marked `real_engines` (`conftest.py`)."""

from __future__ import annotations

import shutil
import sys

import pytest

from chess_trainer.engines import EngineProblem, ProblemKind
from chess_trainer.engines.maia import MAIA_EXECUTABLE
from chess_trainer.engines.status import check_maia, check_stockfish, find_executable
from chess_trainer.engines.stockfish import STOCKFISH_EXECUTABLE
from chess_trainer.player_eval.engine_pass import EngineConfig


def test_engines_on_path_are_not_found() -> None:
    assert shutil.which("stockfish") is None
    assert shutil.which(MAIA_EXECUTABLE) is None
    assert EngineConfig().engine_path() is None
    for name in (STOCKFISH_EXECUTABLE, MAIA_EXECUTABLE):
        found = find_executable(None, name)
        assert isinstance(found, EngineProblem) and found.kind is ProblemKind.NOT_FOUND


def test_the_unconfigured_engine_checks_find_nothing() -> None:
    for found in (check_stockfish(None), check_maia(None, judge_threads=2)):
        assert isinstance(found, EngineProblem) and found.kind is ProblemKind.NOT_FOUND


def test_other_programs_are_still_found() -> None:
    assert shutil.which(sys.executable) is not None


@pytest.mark.real_engines
def test_a_real_engines_test_sees_the_real_lookup() -> None:
    assert shutil.which.__module__ == "shutil"

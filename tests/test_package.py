import subprocess
import sys

import pytest

import chess_puzzle_trainer

CORE_PACKAGES = [
    "chess_puzzle_trainer.about",
    "chess_puzzle_trainer.audio",
    "chess_puzzle_trainer.clock",
    "chess_puzzle_trainer.i18n",
    "chess_puzzle_trainer.setfile",
    "chess_puzzle_trainer.storage",
    "chess_puzzle_trainer.scheduling",
    "chess_puzzle_trainer.solving",
    "chess_puzzle_trainer.settings",
    "chess_puzzle_trainer.pieceset",
    "chess_puzzle_trainer.stats",
    "chess_puzzle_trainer.setbuild",
    "chess_puzzle_trainer.setbuild.cli",
    "chess_puzzle_trainer.setbuild.curate",
]


def test_version() -> None:
    assert chess_puzzle_trainer.__version__


@pytest.mark.parametrize("module", CORE_PACKAGES)
def test_core_does_not_import_qt(module: str) -> None:
    # Fresh interpreter so other tests' imports can't mask a violation.
    code = f"import sys, {module}; sys.exit('PySide6' in sys.modules)"
    result = subprocess.run([sys.executable, "-c", code], check=False)
    assert result.returncode == 0, f"{module} imports PySide6 (core must stay Qt-free)"

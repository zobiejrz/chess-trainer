"""Temporary-file names for atomic writes (CLAUDE.md, cross-platform rules)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from chess_trainer.fileio import temp_prefix
from chess_trainer.player_eval.storage import write_bytes_atomic
from chess_trainer.savefile.export import write_atomically


def test_a_short_name_is_kept_whole() -> None:
    assert temp_prefix(Path("a/b/settings.json")) == ".settings.json."


@pytest.mark.parametrize("name", ["x" * 255, "é" * 127 + ".pgn"])
def test_a_long_name_is_cut_to_fit(name: str) -> None:
    prefix = temp_prefix(Path(name))
    assert prefix.startswith(".") and prefix.endswith(".")
    assert len(f"{prefix}abcdefgh.tmp".encode()) <= 255


@pytest.mark.parametrize("write", [write_atomically, write_bytes_atomic])
def test_a_255_byte_name_can_be_written(
    tmp_path: Path, write: Callable[[Path, bytes], None]
) -> None:
    target = tmp_path / ("n" * 251 + ".pgn")
    write(target, b"data")
    assert target.read_bytes() == b"data"
    assert [p.name for p in tmp_path.iterdir()] == [target.name]  # no temporary file left

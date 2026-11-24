"""Finding and checking the engines for the Engines tab (SPEC.md §12.5, §8)."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

import pytest

from chess_trainer.engines import EngineProblem, ProblemKind
from chess_trainer.engines.status import (
    MaiaStatus,
    StockfishStatus,
    TableCount,
    check_maia,
    check_stockfish,
    check_tablebases,
    count_tables,
    find_executable,
    syzygy_folder,
    uses_avx2,
)
from chess_trainer.tablebase.manifest import TableFile

FAKE = Path(__file__).with_name("fake_uci.py")
PYTHON = (sys.executable,)


def stockfish(monkeypatch: pytest.MonkeyPatch, mode: str = "") -> StockfishStatus | EngineProblem:
    monkeypatch.setenv("FAKE_UCI", f"stockfish,{mode}")
    return check_stockfish(str(FAKE), prefix=PYTHON)


def test_a_working_stockfish_shows_its_name_and_avx2(monkeypatch: pytest.MonkeyPatch) -> None:
    assert stockfish(monkeypatch) == StockfishStatus(FAKE, "Fakefish 17", True)


@pytest.mark.parametrize(
    ("mode", "avx2"), [("no_avx2", False), ("neon", None), ("old_compiler", None)]
)
def test_the_avx2_hint_comes_from_the_compiler_output(
    monkeypatch: pytest.MonkeyPatch, mode: str, avx2: bool | None
) -> None:
    found = stockfish(monkeypatch, mode)
    assert isinstance(found, StockfishStatus) and found.avx2 is avx2


def test_uses_avx2() -> None:
    assert uses_avx2(["Compilation architecture   : x86-64-avx2"])
    assert uses_avx2(["Compilation settings include: 64bit VNNI BMI2 AVX512 POPCNT"])
    assert uses_avx2(["Compilation settings include: 64bit SSE41 POPCNT"]) is False
    assert uses_avx2([]) is None


def test_a_program_that_is_not_uci_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    found = stockfish(monkeypatch, "exit_at_start")
    assert isinstance(found, EngineProblem) and found.kind is ProblemKind.NOT_UCI
    assert "torch" in found.detail


def test_a_silent_stockfish_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_UCI", "stockfish,silent")
    found = check_stockfish(str(FAKE), prefix=PYTHON, timeout=0.5)
    # the fake reads all input, then exits at end of file without answering
    assert isinstance(found, EngineProblem)
    assert found.kind in (ProblemKind.TIMEOUT, ProblemKind.NOT_UCI)


def test_find_executable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing = find_executable(str(tmp_path / "nope"), "stockfish")
    assert isinstance(missing, EngineProblem) and missing.kind is ProblemKind.NOT_FOUND
    folder = find_executable(str(tmp_path), "stockfish")
    assert isinstance(folder, EngineProblem) and folder.kind is ProblemKind.NOT_EXECUTABLE
    program = tmp_path / "stockfish"
    program.write_text("", encoding="utf-8")
    if sys.platform != "win32":
        plain = find_executable(str(program), "stockfish")
        assert isinstance(plain, EngineProblem) and plain.kind is ProblemKind.NOT_EXECUTABLE
        program.chmod(0o755)
    assert find_executable(str(program), "stockfish") == program
    monkeypatch.setenv("PATH", str(tmp_path))
    assert find_executable(None, "stockfish") == program
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    unset = find_executable(None, "stockfish")
    assert isinstance(unset, EngineProblem) and unset.kind is ProblemKind.NOT_FOUND


def test_a_valid_maia(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    checkpoint = tmp_path / "maia3-5m.pt"
    checkpoint.write_bytes(b"weights")
    monkeypatch.setattr(
        "chess_trainer.engines.maia.MAIA_SHA256", hashlib.sha256(b"weights").hexdigest()
    )
    monkeypatch.setenv("FAKE_UCI", "maia")
    monkeypatch.setenv("FAKE_UCI_CHECKPOINT", str(checkpoint))
    found = check_maia(str(FAKE), judge_threads=2, prefix=PYTHON)
    assert found == MaiaStatus(FAKE, checkpoint) and found.verified


def test_maia_not_downloaded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_UCI", "maia,not_cached")
    found = check_maia(str(FAKE), judge_threads=2, prefix=PYTHON)
    assert isinstance(found, EngineProblem) and found.kind is ProblemKind.MODEL_NOT_CACHED


def test_maia_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    found = check_maia(None, judge_threads=2)
    assert isinstance(found, EngineProblem) and found.kind is ProblemKind.NOT_FOUND


def test_syzygy_folder_and_tables(tmp_path: Path) -> None:
    download = tmp_path / "tablebases"
    assert syzygy_folder(None, download) == download
    assert syzygy_folder(str(tmp_path / "mine"), download) == tmp_path / "mine"
    assert count_tables(download) == TableCount(0, 0)  # no folder yet
    download.mkdir()
    for name in ("KQvK.rtbw", "KQvK.rtbz", "KRPvKR.rtbw", "KRPvKR.rtbz.part", "notes.txt"):
        (download / name).write_bytes(b"")
    assert count_tables(download) == TableCount(2, 5)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_an_unreadable_folder_has_no_tables(tmp_path: Path) -> None:
    folder = tmp_path / "locked"
    folder.mkdir()
    folder.chmod(0)
    try:
        if os.access(folder, os.R_OK):
            pytest.skip("running as a user who reads anything")
        assert count_tables(folder) == TableCount(0, 0)
    finally:
        folder.chmod(0o755)


def test_check_tablebases_counts_files_of_the_manifests_size(tmp_path: Path) -> None:
    files = (
        TableFile("KQvK.rtbw", 3, "0" * 64),
        TableFile("KQvK.rtbz", 4, "0" * 64),
        TableFile("KRvK.rtbw", 5, "0" * 64),
    )
    (tmp_path / "KQvK.rtbw").write_bytes(b"abc")
    (tmp_path / "KQvK.rtbz").write_bytes(b"ab")  # an interrupted copy: the wrong size
    found = check_tablebases(None, tmp_path, files)
    assert (found.folder, found.present, found.total, found.complete) == (tmp_path, 1, 3, False)
    (tmp_path / "KQvK.rtbz").write_bytes(b"abcd")
    (tmp_path / "KRvK.rtbw").write_bytes(b"abcde")
    assert check_tablebases(None, tmp_path, files).complete
    chosen = tmp_path / "chosen"
    assert check_tablebases(str(chosen), tmp_path, files).folder == chosen  # engines.syzygy_path


def test_check_tablebases_uses_the_bundled_manifest(tmp_path: Path) -> None:
    found = check_tablebases(None, tmp_path)
    assert (found.present, found.total) == (0, 290) and not found.complete

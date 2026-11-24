"""Find the engines and check them for the settings' Engines tab and the endgame page. See
SPEC.md §12.5, §12.13 and §8 (*Engines*), docs/endgames/DESIGN.md §5.

The checks block (up to 10 s for Stockfish, 30 s for Maia-3): callers run them off the UI
thread. Every failure is an `EngineProblem`.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from chess_trainer.engines import process
from chess_trainer.engines.maia import MAIA_EXECUTABLE, MaiaProcessLauncher
from chess_trainer.engines.stockfish import START_TIMEOUT_S, STOCKFISH_EXECUTABLE
from chess_trainer.engines.types import EngineProblem, ProblemKind
from chess_trainer.tablebase.manifest import TableFile

TABLE_SUFFIX = ".rtbw"
"""A Syzygy table counts by its WDL file."""


def find_executable(
    configured: str | None, default_name: str, *, executable: bool = True
) -> Path | EngineProblem:
    """The configured file, or (`None`) `default_name` on `PATH`. With `executable` the file
    must be one this user may run (not checked on Windows, where any file may be)."""
    if not configured:
        found = shutil.which(default_name)
        if found is None:
            return EngineProblem(ProblemKind.NOT_FOUND, f"{default_name} is not on PATH")
        return Path(found)
    path = Path(configured).expanduser()
    if not path.exists():
        return EngineProblem(ProblemKind.NOT_FOUND, str(path))
    if path.is_dir():
        return EngineProblem(ProblemKind.NOT_EXECUTABLE, f"{path} is a folder")
    if executable and sys.platform != "win32" and not os.access(path, os.X_OK):
        return EngineProblem(ProblemKind.NOT_EXECUTABLE, f"{path} is not executable")
    return path


@dataclass(frozen=True, slots=True)
class StockfishStatus:
    """A Stockfish that answered `uci` and `isready`."""

    path: Path
    name: str
    """Its `id name` (empty if it gave none)."""
    avx2: bool | None
    """Whether its build uses AVX2; `None` when unknown or not an x86 build (§12.5)."""


def check_stockfish(
    configured: str | None, *, prefix: Sequence[str] = (), timeout: float = START_TIMEOUT_S
) -> StockfishStatus | EngineProblem:
    """Whether Stockfish (`engines.stockfish_path`) answers `uci` and `isready` within
    `timeout`; its name and, from its `compiler` output, whether it uses AVX2."""
    path = find_executable(configured, STOCKFISH_EXECUTABLE, executable=not prefix)
    if isinstance(path, EngineProblem):
        return path
    try:
        stdout, stderr = process.run(
            [*prefix, str(path)], "uci\nisready\ncompiler\nquit\n", timeout
        )
    except subprocess.TimeoutExpired:
        return EngineProblem(ProblemKind.TIMEOUT, f"no answer within {timeout:g} s")
    except OSError as exc:
        return process.failure(exc, "starting")
    lines = [line.strip() for line in stdout.splitlines()]
    if "uciok" not in lines or "readyok" not in lines:
        said = process.last_line(stderr.splitlines()) or process.last_line(lines)
        return EngineProblem(ProblemKind.NOT_UCI, said)
    name = next((line[len("id name ") :] for line in lines if line.startswith("id name ")), "")
    compiler = [line for line in lines[lines.index("readyok") + 1 :] if line.startswith("Compil")]
    return StockfishStatus(path, name.strip(), uses_avx2(compiler))


def uses_avx2(compiler: Sequence[str]) -> bool | None:
    """Whether Stockfish's `compiler` lines show an AVX2 build; `None` without such lines or
    for an ARM build (NEON), where AVX2 does not apply."""
    text = " ".join(compiler).upper()
    if not text or any(arm in text for arm in ("NEON", "ARMV", "APPLE-SILICON")):
        return None
    return "AVX2" in text or "AVX512" in text or "AVX-512" in text


@dataclass(frozen=True, slots=True)
class MaiaStatus:
    """A Maia-3 that started with the pinned flags and passed validation (§12.5)."""

    path: Path
    checkpoint: Path | None
    """The verified checkpoint; `None` when the process named none (accepted, logged)."""

    @property
    def verified(self) -> bool:
        return self.checkpoint is not None


def check_maia(
    configured: str | None,
    *,
    judge_threads: int,
    prefix: Sequence[str] = (),
    cpus: int | None = None,
) -> MaiaStatus | EngineProblem:
    """Start Maia-3 (`engines.maia_path`) as for an attempt, validate it and stop it."""
    path = find_executable(configured, MAIA_EXECUTABLE, executable=not prefix)
    if isinstance(path, EngineProblem):
        return path
    launcher = MaiaProcessLauncher(str(path), judge_threads=judge_threads, prefix=prefix, cpus=cpus)
    started = launcher.start(seed=0)
    if isinstance(started, EngineProblem):
        return started
    started.close()
    return MaiaStatus(path, started.check.checkpoint)


def syzygy_folder(configured: str | None, download_dir: Path) -> Path:
    """The Syzygy folder: `engines.syzygy_path`, or (`None`) the app's download folder."""
    return Path(configured).expanduser() if configured else download_dir


@dataclass(frozen=True, slots=True)
class TablebaseStatus:
    """How much of the tablebase manifest's set (the full 3-4-5 set, §12.13) a folder holds."""

    folder: Path
    present: int
    """Manifest files in the folder with the manifest's size."""
    total: int

    @property
    def complete(self) -> bool:
        return self.total > 0 and self.present == self.total


def check_tablebases(
    configured: str | None, download_dir: Path, files: Sequence[TableFile] | None = None
) -> TablebaseStatus:
    """The Syzygy folder of the settings (`syzygy_folder`) against the manifest's files
    (`files`, else the bundled manifest): a file counts when it exists with the manifest's size,
    as for the download (§12.13); its contents are checked when a probe first needs it
    (§12.3). Fast enough for the UI thread (one `stat` per file)."""
    from chess_trainer.tablebase.manifest import load_bundled_manifest

    wanted = load_bundled_manifest() if files is None else files
    folder = syzygy_folder(configured, download_dir)
    present = 0
    for table in wanted:
        with contextlib.suppress(OSError):
            present += (folder / table.name).stat().st_size == table.size
    return TablebaseStatus(folder, present, len(wanted))


@dataclass(frozen=True, slots=True)
class TableCount:
    tables: int
    """WDL tables in the folder."""
    largest: int
    """The most pieces of any of them (0 without tables)."""


def count_tables(folder: Path) -> TableCount:
    """The Syzygy tables in `folder` (not its subfolders); none if it cannot be read."""
    try:
        names = [p.stem for p in folder.iterdir() if p.suffix.lower() == TABLE_SUFFIX]
    except OSError:
        return TableCount(0, 0)
    pieces = [sum(c.isupper() for c in name) for name in names]
    return TableCount(len(names), max(pieces, default=0))

"""Table files the service will not let the prober read (SPEC §12.3, §12.13): before a probe,
every table it may touch is checked against the manifest (size and SHA-256, hashed on first
use); one that fails is `MISSING_TABLES` from every probing method, while `supports()` and
`tables` still go by file names. Fathom does not check what it reads, so a damaged table that
got through could crash this process. Copies tables from the dev cache; skipped without it."""

import random
import shutil
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.tablebase import (
    Result,
    TablebaseService,
    Unsupported,
    UnsupportedReason,
    load_bundled_manifest,
)

DEV_CACHE = Path(__file__).resolve().parents[2] / "data" / "syzygy"
KPVK_NEEDS = ("KPvK", "KQvK", "KRvK", "KBvK", "KNvK")
KPVK_WIN = "4k3/8/4K3/4P3/8/8/8/8 w - - 0 1"  # DTZ 3
KQVK = "8/8/8/8/8/2k5/8/K6Q w - - 0 1"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    if not DEV_CACHE.is_dir() or not any(DEV_CACHE.glob("*.rtbz")):
        pytest.skip(f"no dev tablebase cache at {DEV_CACHE}: run scripts/fetch_tablebases.py")
    for name in KPVK_NEEDS:
        for suffix in (".rtbw", ".rtbz"):
            shutil.copy(DEV_CACHE / f"{name}{suffix}", tmp_path / f"{name}{suffix}")
    return tmp_path


def missing(detail: str) -> Unsupported:
    return Unsupported(UnsupportedReason.MISSING_TABLES, detail)


def probes(service: TablebaseService, fen: str) -> list[object]:
    board = chesscore.Board(fen)
    return [
        service.probe_wdl(board),
        service.probe_dtz(board),
        service.result(board),
        service.classify_moves(board),
        service.result_preserving_moves(board),
    ]


def damage_body(path: Path) -> None:
    """Same size and header, the rest random: what only the SHA-256 shows."""
    data = bytearray(path.read_bytes())
    rng = random.Random(8)
    data[16:] = bytes(rng.randrange(256) for _ in range(len(data) - 16))
    path.write_bytes(bytes(data))


def test_intact_tables_are_probed(folder: Path) -> None:
    with TablebaseService(folder) as service:
        assert service.result(chesscore.Board(KPVK_WIN)) is Result.WIN
        assert service.probe_dtz(chesscore.Board(KPVK_WIN)) == 3


def test_a_damaged_table_is_missing_from_every_probe(folder: Path) -> None:
    damage_body(folder / "KPvK.rtbz")
    with TablebaseService(folder) as service:
        board = chesscore.Board(KPVK_WIN)
        assert service.supports(board)  # by name, as before
        assert "KPvK" in service.tables
        assert probes(service, KPVK_WIN) == [missing("KPvK")] * 5
        assert service.result(chesscore.Board(KQVK)) is Result.WIN  # it needs no KPvK


def test_a_truncated_table_is_missing(folder: Path) -> None:
    path = folder / "KQvK.rtbw"
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 2])
    with TablebaseService(folder) as service:
        assert probes(service, KQVK) == [missing("KQvK")] * 5
        assert probes(service, KPVK_WIN) == [missing("KQvK")] * 5  # behind the promotion


def test_a_table_not_in_the_manifest_is_missing(folder: Path) -> None:
    files = [f for f in load_bundled_manifest() if not f.name.startswith("KQvK.")]
    with TablebaseService(folder, files) as service:
        assert probes(service, KQVK) == [missing("KQvK")] * 5


def test_a_restored_table_is_checked_again(folder: Path) -> None:
    good = (folder / "KPvK.rtbz").read_bytes()
    damage_body(folder / "KPvK.rtbz")
    with TablebaseService(folder) as service:
        assert service.result(chesscore.Board(KPVK_WIN)) == missing("KPvK")
    (folder / "KPvK.rtbz").write_bytes(good)  # a new modification time: hashed again
    with TablebaseService(folder) as service:
        assert service.result(chesscore.Board(KPVK_WIN)) is Result.WIN

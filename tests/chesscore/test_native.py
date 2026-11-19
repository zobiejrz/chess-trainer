"""The compiled module and its facade (native DESIGN §8): the build is current, a panic
becomes an ordinary exception, and the Cargo version is not the app's."""

from __future__ import annotations

import struct
import tomllib
from pathlib import Path

import pytest

from chess_trainer import chesscore

RUST = Path(__file__).resolve().parents[2] / "rust"

REBUILD = (
    "the native module is stale: rebuild it with `.venv/bin/maturin develop --skip-install "
    '--release` (or `.venv/bin/pip install -e ".[dev]"`), see CLAUDE.md'
)


def _hashed(path: Path) -> bool:
    return path.name in ("Cargo.toml", "Cargo.lock") or path.suffix in (".rs", ".c", ".h")


def _source_files(directory: Path) -> list[Path]:
    files = []
    for path in directory.iterdir():
        if path.is_dir():
            if path.name != "target" and not path.name.startswith("."):
                files += _source_files(path)
        elif path.is_file() and _hashed(path):
            files.append(path)
    return files


def source_hash() -> str:
    """The build id `rust/py/build.rs` embeds, computed from the checkout (the same rule:
    64-bit FNV-1a over each source's relative path, a NUL, its length and its bytes)."""
    hash_ = 0xCBF29CE484222325

    def update(data: bytes) -> None:
        nonlocal hash_
        for byte in data:
            hash_ = ((hash_ ^ byte) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF

    files = sorted((path.relative_to(RUST).as_posix(), path) for path in _source_files(RUST))
    for relative, path in files:
        data = path.read_bytes()
        update(relative.encode())
        update(b"\0")
        update(struct.pack("<Q", len(data)))
        update(data)
    return f"{hash_:016x}"


def test_the_module_is_built_from_the_current_sources() -> None:
    assert chesscore.build_id() == source_hash(), REBUILD


def test_the_source_hash_covers_the_workspace() -> None:
    relative = {path.relative_to(RUST).as_posix() for path in _source_files(RUST)}
    assert {
        "Cargo.toml",
        "Cargo.lock",
        "core/Cargo.toml",
        "core/src/lib.rs",
        "py/Cargo.toml",
        "py/build.rs",
        "py/src/lib.rs",
    } <= relative
    assert not any(path.startswith("target/") for path in relative)


def test_a_panic_becomes_an_ordinary_exception() -> None:
    """PyO3's `PanicException` is a `BaseException`, which `except Exception` misses; the
    facade raises `NativePanicError`, an `Exception`, with the panic as its cause."""
    with pytest.raises(chesscore.NativePanicError, match=r"^boom$") as caught:
        chesscore._panic_for_tests("boom")
    assert isinstance(caught.value, Exception)
    cause = caught.value.__cause__
    assert type(cause).__name__ == "PanicException"
    assert isinstance(cause, BaseException) and not isinstance(cause, Exception)


def test_the_cargo_version_is_not_the_apps() -> None:
    """`__version__` is the only version (§8.3); Cargo's stays 0.0.0 and nothing reads it."""
    workspace = tomllib.loads((RUST / "Cargo.toml").read_text(encoding="utf-8"))
    assert workspace["workspace"]["package"]["version"] == "0.0.0"
    assert workspace["workspace"]["package"]["publish"] is False
    for member in workspace["workspace"]["members"]:
        package = tomllib.loads((RUST / member / "Cargo.toml").read_text(encoding="utf-8"))
        assert package["package"]["version"] == {"workspace": True}, member
        assert package["package"]["publish"] == {"workspace": True}, member

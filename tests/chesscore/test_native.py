"""The compiled module and its facade (native DESIGN §8): the build is current, a panic
becomes an ordinary exception, every native call goes through `_native`, an out-of-range int
argument raises the documented error, and the Cargo version is not the app's."""

from __future__ import annotations

import ast
import struct
import tomllib
from pathlib import Path

import pytest

from chess_trainer import chesscore

RUST = Path(__file__).resolve().parents[2] / "rust"
FACADE = Path(chesscore.__file__).parent
NATIVE_HOLDERS = {"_board", "_tables", "_table"}
"""The facade's attributes that hold a native object."""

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


def _calls_native_directly(call: ast.Call) -> bool:
    """`_chesscore.f(...)` or `self._board.f(...)` (any native holder), not through `_native`."""
    func = call.func
    if not isinstance(func, ast.Attribute):
        return False
    owner = func.value
    if isinstance(owner, ast.Attribute) and isinstance(owner.value, ast.Name):
        if owner.value.id == "_chesscore":  # _chesscore.Board.from_raw(...)
            return True
        return owner.value.id == "self" and owner.attr in NATIVE_HOLDERS
    return isinstance(owner, ast.Name) and owner.id == "_chesscore"


def test_every_native_call_goes_through_native() -> None:
    """A panic in a direct call reaches callers as PyO3's `PanicException`, a `BaseException`
    (CLAUDE.md, native DESIGN §8.2)."""
    direct = [
        f"{path.name}:{node.lineno}"
        for path in sorted(FACADE.glob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and _calls_native_directly(node)
    ]
    assert direct == []


def test_the_native_call_check() -> None:
    def direct(code: str) -> bool:
        call = ast.parse(code).body[0]
        assert isinstance(call, ast.Expr) and isinstance(call.value, ast.Call)
        return _calls_native_directly(call.value)

    assert direct("self._tables.close()")
    assert direct("_chesscore.syzygy_key(board)")
    assert direct("_chesscore.Board.from_raw(raw)")
    assert not direct("_native(self._tables.close)")
    assert not direct("self._directory.close()")


@pytest.mark.parametrize("square", [64, 300, -1, -(2**70), 2**70])
def test_a_square_out_of_range_is_an_index_error(square: int) -> None:
    board = chesscore.Board()
    for call in (
        board.piece_at,
        board.piece_type_at,
        board.color_at,
        board.attacks_mask,
        board.remove_piece_at,
        lambda s: board.set_piece_at(s, chesscore.Piece(chesscore.PAWN, chesscore.WHITE)),
    ):
        with pytest.raises(IndexError, match="square out of range"):
            call(square)
    with pytest.raises(IndexError, match="square out of range"):
        board.ep_square = square


@pytest.mark.parametrize("value", [-1, 2**64, 2**70, -(2**70)])
def test_a_clock_out_of_range_is_a_value_error(value: int) -> None:
    board = chesscore.Board()
    with pytest.raises(ValueError, match="halfmove clock out of range"):
        board.halfmove_clock = value
    with pytest.raises(ValueError, match="fullmove number out of range"):
        board.fullmove_number = value
    assert (board.halfmove_clock, board.fullmove_number) == (0, 1)


def test_the_largest_clock_is_kept() -> None:
    board = chesscore.Board()
    board.halfmove_clock = 2**64 - 1
    assert board.halfmove_clock == 2**64 - 1


def test_copy_and_repetition_take_any_count() -> None:
    board = chesscore.Board()
    for san in ("Nf3", "Nf6", "Ng1", "Ng8"):
        board.push_san(san)
    assert len(board.copy(stack=2**70).move_stack) == 4  # more than there are: all of them
    assert len(board.copy(stack=1).move_stack) == 1
    with pytest.raises(ValueError, match="negative stack length"):
        board.copy(stack=-1)
    # python-chess: a count of 1 or less is always true
    assert board.is_repetition(-(2**70)) and board.is_repetition(-1) and board.is_repetition(0)
    assert board.is_repetition(2) and not board.is_repetition(3)
    assert not board.is_repetition(2**70)


def test_a_piece_type_out_of_range_is_a_value_error() -> None:
    board = chesscore.Board()
    for piece_type in (0, 7, -1, 2**70):
        with pytest.raises(ValueError, match="piece type out of range"):
            board.pieces_mask(piece_type, chesscore.WHITE)


def test_a_non_int_stays_a_type_error() -> None:
    board = chesscore.Board()
    with pytest.raises(TypeError):
        board.piece_at("e4")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        board.halfmove_clock = 1.5  # type: ignore[assignment]


def test_the_cargo_version_is_not_the_apps() -> None:
    """`__version__` is the only version (§8.3); Cargo's stays 0.0.0 and nothing reads it."""
    workspace = tomllib.loads((RUST / "Cargo.toml").read_text(encoding="utf-8"))
    assert workspace["workspace"]["package"]["version"] == "0.0.0"
    assert workspace["workspace"]["package"]["publish"] is False
    for member in workspace["workspace"]["members"]:
        package = tomllib.loads((RUST / member / "Cargo.toml").read_text(encoding="utf-8"))
        assert package["package"]["version"] == {"workspace": True}, member
        assert package["package"]["publish"] == {"workspace": True}, member

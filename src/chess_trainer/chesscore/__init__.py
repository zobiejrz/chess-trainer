"""The chess core's Python facade (native DESIGN §8.2): the only importer of the compiled
module `chess_trainer._chesscore`, built from `rust/` (§8.1, §8.3).

Every native call goes through `_native`, the boundary of invariant 5: PyO3 raises a Rust panic
as `PanicException`, which derives from `BaseException` and would slip past every
`except Exception`, so `_native` raises `NativePanicError` instead. Callers that read untrusted
input turn that into their own problem class (`SetFileError`, `PgnError`, …) like any other
failure of the input.

Card 04 has only the smoke functions; card 05 adds the board, mirroring python-chess's names.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import NoReturn

from chess_trainer import _chesscore

__all__ = ["NativePanicError", "build_id"]


class NativePanicError(RuntimeError):
    """A panic inside the compiled module: a bug in the chess core, never a normal outcome.
    Its cause is PyO3's `PanicException`; its message is the panic's."""


def _native[**P, R](function: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> R:
    """Calls a native function; a panic becomes `NativePanicError` (invariant 5)."""
    try:
        return function(*args, **kwargs)
    except _chesscore.PanicException as panic:
        raise NativePanicError(str(panic)) from panic


def build_id() -> str:
    """The hash of the Rust sources the module was built from (§8.4): a test compares it with
    the checkout's, so tests never run a stale build."""
    return _native(_chesscore.build_id)


def _panic_for_tests(message: str) -> NoReturn:
    """Test-only: makes the module panic with `message`, which raises `NativePanicError`."""
    _native(_chesscore._panic_for_tests, message)

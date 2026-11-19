"""The compiled module built from `rust/py` (native DESIGN §8.2, §8.5). Only the facade
package `chess_trainer.chesscore` imports it; keep this stub in step with `rust/py/src/lib.rs`
(`python -m mypy.stubtest chess_trainer._chesscore` checks it)."""

from typing import NoReturn

__all__ = ["PanicException", "_panic_for_tests", "build_id"]  # PyO3 lists every export

class PanicException(BaseException):
    """PyO3's exception for a Rust panic (`pyo3_runtime.PanicException`), re-exported so the
    facade can catch it."""

def build_id() -> str:
    """The hash of the Rust sources the module was built from (`rust/py/build.rs`)."""

def _panic_for_tests(message: str) -> NoReturn:
    """Test-only: panics with `message`."""

"""The boundary of invariant 5 (native DESIGN §8.2, §11.10): every native call goes through
`_native`, which turns a Rust panic into `NativePanicError` and the module's `MoveError` into
python-chess's move error classes."""

from __future__ import annotations

from collections.abc import Callable

from chess_trainer import _chesscore


class NativePanicError(RuntimeError):
    """A panic inside the compiled module: a bug in the chess core, never a normal outcome.
    Its cause is PyO3's `PanicException`; its message is the panic's."""


class InvalidMoveError(ValueError):
    """Text that is not a move at all (`Move.from_uci`, `parse_san`, `parse_uci`)."""


class IllegalMoveError(ValueError):
    """A move that is not legal in the position."""


class AmbiguousMoveError(ValueError):
    """SAN that more than one legal move matches."""


_MOVE_ERRORS: tuple[type[ValueError], ...] = (
    InvalidMoveError,
    IllegalMoveError,
    AmbiguousMoveError,
)
"""By the kind `_chesscore.MoveError` carries."""


def _native[**P, R](function: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> R:
    """Calls a native function; a panic becomes `NativePanicError` (invariant 5), a refused
    move the error class its kind names, with the message the module built."""
    try:
        return function(*args, **kwargs)
    except _chesscore.MoveError as error:
        kind, message = error.args
        raise _MOVE_ERRORS[kind](message) from None
    except _chesscore.PanicException as panic:
        raise NativePanicError(str(panic)) from panic

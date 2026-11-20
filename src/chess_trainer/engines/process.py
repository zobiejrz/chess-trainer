"""Engine processes on the core's UCI client (`chesscore.engine`): start, close. See SPEC.md
§12.5.

Every failure becomes an `EngineProblem`. The process's stderr is kept (its last lines) so that
a problem can name what the engine said, and so that Maia-3's checkpoint line can be read.

Every engine process the app starts goes through `start`, `popen_uci` or `run`: in a PyInstaller
build they undo the library search path the build set for itself (SPEC §11).
"""

from __future__ import annotations

import collections
import contextlib
import logging
import ntpath
import os
import posixpath
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any, Protocol, cast

from chess_trainer.chesscore import engine as uci
from chess_trainer.engines.types import EngineProblem, ProblemKind

_log = logging.getLogger(__name__)

STDERR_LINES = 200
"""How many of the last stderr lines are kept."""
CLOSE_TIMEOUT_S = 2.0
"""How long `quit` may take before the process is terminated (DESIGN §10)."""


UCI_TIMEOUT_S = uci.ENGINE_TIMEOUT_S
"""How long `popen_uci` waits for `uciok` (10 s, the client's default)."""
BUNDLE_PATH_VARIABLES = ("PATH", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
"""Search paths PyInstaller's runtime hooks may prepend the bundle to: `PATH` on Windows,
`DYLD_LIBRARY_PATH` on macOS (outside a `.app`)."""


def popen_flags() -> dict[str, Any]:
    """Extra arguments for starting a process: no console window on Windows."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def child_environment(env: Mapping[str, str] | None = None) -> dict[str, str] | None:
    """The environment for an engine process: `env`, or this process's when `None`. In a
    PyInstaller build it is cleaned of the bundle's library paths (`clean_environment`), so
    that the user's engine (Maia-3's torch, above all) loads its own libraries, not ours.
    Not frozen, it is `env` unchanged (`None`: inherit)."""
    bundle = getattr(sys, "_MEIPASS", None)
    if not getattr(sys, "frozen", False) or not isinstance(bundle, str):
        return None if env is None else dict(env)
    return clean_environment(os.environ if env is None else env, bundle, sys.platform)


def clean_environment(env: Mapping[str, str], bundle: str, platform: str) -> dict[str, str]:
    """`env` as it was before PyInstaller's bootloader and runtime hooks changed it for the
    build in folder `bundle`, following PyInstaller's guidance for launching external programs:
    on Linux (and other Unix but macOS) `LD_LIBRARY_PATH` is restored from
    `LD_LIBRARY_PATH_ORIG`, or removed when there was none; then every entry inside `bundle`
    is removed from the `BUNDLE_PATH_VARIABLES`, and a variable left empty by that with it."""
    clean = dict(env)
    if platform not in ("win32", "darwin"):
        original = clean.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is None:
            clean.pop("LD_LIBRARY_PATH", None)
        else:
            clean["LD_LIBRARY_PATH"] = original
    paths = ntpath if platform == "win32" else posixpath
    separator = ";" if platform == "win32" else ":"
    root = paths.normcase(paths.normpath(bundle))

    def inside(entry: str) -> bool:
        entry = paths.normcase(paths.normpath(entry))
        return entry == root or entry.startswith(root.rstrip(paths.sep) + paths.sep)

    for name in BUNDLE_PATH_VARIABLES:
        value = clean.get(name)
        if value is None:
            continue
        entries = value.split(separator)
        kept = [entry for entry in entries if not (entry and inside(entry))]
        if len(kept) == len(entries):
            continue
        if any(kept):
            clean[name] = separator.join(kept)
        else:
            del clean[name]
    return clean


class _Kernel32(Protocol):
    def GetDllDirectoryW(self, length: int, buffer: Any) -> int: ...

    def SetDllDirectoryW(self, path: str | None) -> int: ...


def _frozen_kernel32() -> _Kernel32 | None:
    """kernel32 in a PyInstaller build on Windows, else `None`."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    import ctypes

    return cast(_Kernel32, ctypes.windll.kernel32)  # type: ignore[attr-defined,unused-ignore]


_dll_directory_lock = threading.Lock()


@contextlib.contextmanager
def spawning() -> Iterator[Callable[[], None]]:
    """Around creating an engine process. In a PyInstaller build on Windows the bootloader's
    DLL directory (`SetDllDirectoryW`), which child processes inherit, is reset for as long as
    it takes to create the process (one at a time) and then set back; the yielded callable sets
    it back as soon as the process exists (idempotent, from any thread). Elsewhere it does
    nothing."""
    kernel32 = _frozen_kernel32()
    if kernel32 is None:
        yield _nothing
        return
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    restored = threading.Lock()
    _dll_directory_lock.acquire()
    previous = buffer.value if kernel32.GetDllDirectoryW(len(buffer), buffer) else ""

    def restore() -> None:
        if restored.acquire(blocking=False):
            kernel32.SetDllDirectoryW(previous or None)
            _dll_directory_lock.release()

    try:
        kernel32.SetDllDirectoryW(None)
        yield restore
    finally:
        restore()


def _nothing() -> None:
    pass


def popen_uci(command: str | Sequence[str], timeout: float = UCI_TIMEOUT_S) -> uci.UciEngine:
    """`chesscore.engine.popen_uci` with an engine process's environment and flags (player
    evaluation's and the analysis board's Stockfish); raises what it raises (native DESIGN
    §13.5). Its stderr lines go to the log."""
    with spawning() as restore:
        return uci.popen_uci(
            command if isinstance(command, str) else list(command),
            timeout=timeout,
            env=child_environment(),
            on_spawned=restore,
            **popen_flags(),
        )


def run(command: Sequence[str], stdin: str, timeout: float) -> tuple[str, str]:
    """Run `command` with an engine process's environment and flags, `stdin` as its input, and
    return its stdout and stderr (text, UTF-8); kills it and raises
    `subprocess.TimeoutExpired` after `timeout` seconds, `OSError` if it cannot start."""
    with spawning():
        child = subprocess.Popen(
            list(command),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child_environment(),
            **popen_flags(),
        )
    with child:
        try:
            return child.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            raise


class EngineProcess:
    """A started UCI engine with its stderr. Callers use `engine` directly, each call with its
    own `timeout=`."""

    def __init__(self, engine: uci.UciEngine, stderr: collections.deque[str]) -> None:
        self.engine = engine
        self.stderr = stderr
        self.name = str(engine.id.get("name", ""))
        """The engine's `id name`."""
        self.options: Mapping[str, uci.Option] = dict(engine.options)

    def problem(self, exc: BaseException, doing: str) -> EngineProblem:
        """The problem `exc`, raised while `doing` something, stands for (logged)."""
        problem = failure(exc, doing, self.stderr)
        _log.warning("engine %s: %s (%s)", self.name or "?", problem.kind, problem.detail)
        return problem

    def close(self) -> None:
        """Ask the engine to quit; terminate, then kill it, if it does not within
        `CLOSE_TIMEOUT_S` (idempotent; quick for an engine that has exited)."""
        self.engine.quit(timeout=CLOSE_TIMEOUT_S)


def failure(exc: BaseException, doing: str, stderr: Sequence[str] = ()) -> EngineProblem:
    """Map an exception from starting or using an engine to its problem."""
    said = last_line(stderr)
    if isinstance(exc, TimeoutError):  # an OSError: first
        return EngineProblem(ProblemKind.TIMEOUT, f"no answer while {doing}")
    if isinstance(exc, FileNotFoundError):
        return EngineProblem(ProblemKind.NOT_FOUND, str(exc))
    if isinstance(exc, OSError):
        return EngineProblem(ProblemKind.NOT_EXECUTABLE, str(exc))
    if isinstance(exc, uci.EngineTerminatedError):
        return EngineProblem(ProblemKind.CRASHED, _joined(f"exited while {doing}", said))
    return EngineProblem(ProblemKind.CRASHED, _joined(f"{doing}: {exc}", said))


def last_line(lines: Sequence[str]) -> str:
    """The last non-blank stderr line (a traceback's last line names the error)."""
    return next((line.strip() for line in reversed(lines) if line.strip()), "")


def _joined(text: str, said: str) -> str:
    return f"{text}: {said}" if said else text


def start(
    command: Sequence[str], timeout: float, env: Mapping[str, str] | None = None
) -> EngineProcess | EngineProblem:
    """Start `command` and complete the UCI handshake within `timeout` seconds; its stderr
    lines are kept."""
    stderr: collections.deque[str] = collections.deque(maxlen=STDERR_LINES)
    try:
        with spawning() as restore:
            engine = uci.popen_uci(
                list(command),
                timeout=timeout,
                env=child_environment(env),
                on_stderr=stderr.append,
                on_spawned=restore,
                **popen_flags(),
            )
    except TimeoutError:  # an OSError: first
        return EngineProblem(ProblemKind.TIMEOUT, f"no answer to uci within {timeout:g} s")
    except FileNotFoundError as exc:
        return EngineProblem(ProblemKind.NOT_FOUND, str(exc))
    except OSError as exc:
        return EngineProblem(ProblemKind.NOT_EXECUTABLE, str(exc))
    except Exception as exc:  # exited, or answered something that is not UCI
        return EngineProblem(ProblemKind.NOT_UCI, _joined(str(exc), last_line(stderr)))
    return EngineProcess(engine, stderr)

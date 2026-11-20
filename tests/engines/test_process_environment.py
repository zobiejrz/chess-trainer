"""Engine processes in a PyInstaller build get the environment from before the bundle changed it
(SPEC.md §11, §12.5). `sys.frozen`, the environment and kernel32 are faked; no engine starts."""

from __future__ import annotations

import contextlib
import os
import sys
import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from chess_trainer.analysis.engine import popen_analysis_engine
from chess_trainer.chesscore.engine import UciEngine
from chess_trainer.engines import process
from chess_trainer.player_eval.engine_pass import popen_engine
from chess_trainer.player_eval.missed_tactics import popen_puzzle_engine

BUNDLE = "/opt/chess-trainer/_internal"


def frozen(monkeypatch: pytest.MonkeyPatch, platform: str = "linux") -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", BUNDLE, raising=False)
    monkeypatch.setattr(sys, "platform", platform)


def test_linux_restores_the_original_library_path() -> None:
    env = {"LD_LIBRARY_PATH": f"{BUNDLE}:/usr/local/lib", "LD_LIBRARY_PATH_ORIG": "/usr/local/lib"}
    assert process.clean_environment(env, BUNDLE, "linux") == {"LD_LIBRARY_PATH": "/usr/local/lib"}


def test_linux_removes_the_library_path_there_was_none_of() -> None:
    env = {"LD_LIBRARY_PATH": BUNDLE, "HOME": "/home/u"}
    assert process.clean_environment(env, BUNDLE, "linux") == {"HOME": "/home/u"}


def test_an_original_empty_library_path_is_kept() -> None:
    env = {"LD_LIBRARY_PATH": BUNDLE, "LD_LIBRARY_PATH_ORIG": ""}
    assert process.clean_environment(env, BUNDLE, "linux") == {"LD_LIBRARY_PATH": ""}


def test_only_entries_inside_the_bundle_leave_the_search_paths() -> None:
    env = {"PATH": f"{BUNDLE}/bin:/usr/bin:{BUNDLE}2:{BUNDLE}/:{BUNDLE}"}
    assert process.clean_environment(env, BUNDLE, "linux") == {"PATH": f"/usr/bin:{BUNDLE}2"}


def test_macos_removes_the_bundle_from_the_dyld_path_only() -> None:
    bundle = "/Applications/Chess Trainer.app/Contents/Frameworks"
    env = {
        "DYLD_LIBRARY_PATH": f"{bundle}:/opt/homebrew/lib",
        "LD_LIBRARY_PATH": "/x",  # not the bootloader's on macOS: left alone
        "PATH": "/usr/bin:/bin",
    }
    assert process.clean_environment(env, bundle, "darwin") == {
        "DYLD_LIBRARY_PATH": "/opt/homebrew/lib",
        "LD_LIBRARY_PATH": "/x",
        "PATH": "/usr/bin:/bin",
    }
    assert process.clean_environment({"DYLD_LIBRARY_PATH": bundle}, bundle, "darwin") == {}


def test_windows_removes_the_bundle_from_path_ignoring_case_and_slashes() -> None:
    bundle = r"C:\Program Files\Chess Trainer\_internal"
    env = {
        "PATH": (
            r"c:/program files/chess trainer/_internal;"
            r"C:\Program Files\Chess Trainer\_internal\pywin32_system32;"
            r"C:\Windows\system32;;C:\Program Files\Chess Trainer\_internal2"
        )
    }
    assert process.clean_environment(env, bundle, "win32") == {
        "PATH": r"C:\Windows\system32;;C:\Program Files\Chess Trainer\_internal2"
    }


def test_not_frozen_the_environment_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", BUNDLE)
    assert process.child_environment() is None  # inherited as it is
    env = {"LD_LIBRARY_PATH": BUNDLE, "OMP_NUM_THREADS": "2"}
    assert process.child_environment(env) == env


def test_frozen_cleans_this_process_environment_or_the_given_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen(monkeypatch)
    monkeypatch.setenv("LD_LIBRARY_PATH", f"{BUNDLE}:/mine")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/mine")
    env = process.child_environment()
    assert env is not None
    assert env["LD_LIBRARY_PATH"] == "/mine" and "LD_LIBRARY_PATH_ORIG" not in env
    assert env["PATH"] == os.environ["PATH"]
    given = process.child_environment({"LD_LIBRARY_PATH": BUNDLE, "OMP_NUM_THREADS": "2"})
    assert given == {"OMP_NUM_THREADS": "2"}


class Recorded(Exception):
    pass


def record_popen(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def popen(*args: Any, **kwargs: Any) -> Any:
        calls.append(kwargs)
        raise Recorded

    monkeypatch.setattr(UciEngine, "popen", staticmethod(popen))
    return calls


@pytest.mark.parametrize(
    "start",
    [
        lambda: process.start(["engine"], 1.0, {"LD_LIBRARY_PATH": BUNDLE, "X": "1"}),
        lambda: process.popen_uci("stockfish"),
        lambda: popen_engine("stockfish"),
        lambda: popen_analysis_engine("stockfish"),
        lambda: popen_puzzle_engine("stockfish"),
    ],
    ids=["start", "popen_uci", "player_eval", "analysis", "missed_tactics"],
)
def test_every_engine_start_gets_the_clean_environment(
    monkeypatch: pytest.MonkeyPatch, start: Callable[[], object]
) -> None:
    frozen(monkeypatch)
    monkeypatch.setenv("LD_LIBRARY_PATH", BUNDLE)
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    calls = record_popen(monkeypatch)
    with contextlib.suppress(Recorded):
        start()
    assert len(calls) == 1
    assert "LD_LIBRARY_PATH" not in calls[0]["env"]


def test_run_gives_the_clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    frozen(monkeypatch)
    monkeypatch.setenv("LD_LIBRARY_PATH", f"{BUNDLE}:/mine")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/mine")
    code = "import os, sys; print(os.environ.get('LD_LIBRARY_PATH'), sys.stdin.read().strip())"
    stdout, _ = process.run([sys.executable, "-c", code], "uci\n", 10.0)
    assert stdout.split() == ["/mine", "uci"]


class FakeKernel32:
    def __init__(self, directory: str) -> None:
        self.directory = directory
        self.set: list[str | None] = []

    def GetDllDirectoryW(self, length: int, buffer: Any) -> int:
        buffer.value = self.directory
        return len(self.directory)

    def SetDllDirectoryW(self, path: str | None) -> int:
        self.set.append(path)
        return 1


def test_frozen_windows_resets_the_dll_directory_while_creating_the_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kernel32 = FakeKernel32(r"C:\App\_internal")
    monkeypatch.setattr(process, "_frozen_kernel32", lambda: kernel32)
    with process.spawning() as restore:
        assert kernel32.set == [None]
        restore()
        restore()  # once
        assert kernel32.set == [None, r"C:\App\_internal"]
    assert kernel32.set == [None, r"C:\App\_internal"]
    kernel32.directory = ""  # none set: back to the default search order
    with pytest.raises(Recorded), process.spawning():
        raise Recorded
    assert kernel32.set[2:] == [None, None]


@pytest.mark.parametrize(
    "start",
    [lambda: process.start(["engine"], 1.0), lambda: process.popen_uci("stockfish")],
    ids=["start", "popen_uci"],
)
def test_the_dll_directory_is_set_back_once_the_process_exists(
    monkeypatch: pytest.MonkeyPatch, start: Callable[[], object]
) -> None:
    restored = threading.Event()

    @contextlib.contextmanager
    def spawning() -> Iterator[Callable[[], None]]:
        yield restored.set

    monkeypatch.setattr(process, "spawning", spawning)
    calls = record_popen(monkeypatch)
    with contextlib.suppress(Recorded):
        start()
    assert not restored.is_set()
    calls[0]["on_spawned"]()  # the client calls it once the process exists
    assert restored.is_set()


def test_spawning_does_nothing_when_not_frozen_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert process._frozen_kernel32() is None
    with process.spawning() as restore:
        restore()

"""Engine processes in a Nuitka build get the environment without the build's folder (SPEC.md
§11, §12.5). `__compiled__`, the environment and kernel32 are faked; no engine starts."""

from __future__ import annotations

import contextlib
import os
import sys
import threading
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from chess_trainer.analysis.engine import popen_analysis_engine
from chess_trainer.chesscore.engine import UciEngine
from chess_trainer.engines import process
from chess_trainer.player_eval.engine_pass import popen_engine
from chess_trainer.player_eval.missed_tactics import popen_puzzle_engine

BUNDLE = "/opt/chess-trainer"


def frozen(monkeypatch: pytest.MonkeyPatch, platform: str = "linux") -> None:
    compiled = SimpleNamespace(standalone=True, python_runtime_dir=BUNDLE)
    monkeypatch.setattr(process, "__compiled__", compiled, raising=False)
    monkeypatch.setattr(sys, "platform", platform)


def test_linux_removes_the_build_from_the_library_path() -> None:
    env = {"LD_LIBRARY_PATH": f"{BUNDLE}:/usr/local/lib"}
    assert process.clean_environment(env, BUNDLE, "linux") == {"LD_LIBRARY_PATH": "/usr/local/lib"}


def test_linux_removes_the_library_path_there_was_none_of() -> None:
    env = {"LD_LIBRARY_PATH": BUNDLE, "HOME": "/home/u"}
    assert process.clean_environment(env, BUNDLE, "linux") == {"HOME": "/home/u"}


def test_an_original_empty_library_path_is_kept() -> None:
    env = {"LD_LIBRARY_PATH": ""}
    assert process.clean_environment(env, BUNDLE, "linux") == {"LD_LIBRARY_PATH": ""}


def test_the_qml_import_path_nuitka_sets_is_removed() -> None:
    env = {"QML2_IMPORT_PATH": f"{BUNDLE}/PySide6/qml", "HOME": "/home/u"}
    assert process.clean_environment(env, BUNDLE, "linux") == {"HOME": "/home/u"}
    mine = {"QML2_IMPORT_PATH": f"/usr/lib/qml:{BUNDLE}/PySide6/qml"}
    assert process.clean_environment(mine, BUNDLE, "linux") == {"QML2_IMPORT_PATH": "/usr/lib/qml"}


def test_only_entries_inside_the_bundle_leave_the_search_paths() -> None:
    env = {"PATH": f"{BUNDLE}/bin:/usr/bin:{BUNDLE}2:{BUNDLE}/:{BUNDLE}"}
    assert process.clean_environment(env, BUNDLE, "linux") == {"PATH": f"/usr/bin:{BUNDLE}2"}


def test_macos_removes_the_bundle_from_the_dyld_path_only() -> None:
    bundle = "/Applications/Chess Trainer.app/Contents/MacOS"
    env = {
        "DYLD_LIBRARY_PATH": f"{bundle}:/opt/homebrew/lib",
        "LD_LIBRARY_PATH": "/x",  # nothing of the build's: left alone
        "PATH": "/usr/bin:/bin",
    }
    assert process.clean_environment(env, bundle, "darwin") == {
        "DYLD_LIBRARY_PATH": "/opt/homebrew/lib",
        "LD_LIBRARY_PATH": "/x",
        "PATH": "/usr/bin:/bin",
    }
    assert process.clean_environment({"DYLD_LIBRARY_PATH": bundle}, bundle, "darwin") == {}


def test_windows_removes_the_bundle_from_path_ignoring_case_and_slashes() -> None:
    bundle = r"C:\Program Files\Chess Trainer"
    env = {
        "PATH": (
            r"c:/program files/chess trainer;"
            r"C:\Program Files\Chess Trainer\PySide6;"
            r"C:\Windows\system32;;C:\Program Files\Chess Trainer2"
        )
    }
    assert process.clean_environment(env, bundle, "win32") == {
        "PATH": r"C:\Windows\system32;;C:\Program Files\Chess Trainer2"
    }


def test_the_build_folder_is_a_standalone_builds_own(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(process, "__compiled__", raising=False)
    assert process.build_folder() is None  # from source
    accelerated = SimpleNamespace(standalone=False, python_runtime_dir="/usr/lib/python3.14")
    monkeypatch.setattr(process, "__compiled__", accelerated, raising=False)
    assert process.build_folder() is None  # compiled, but running on the installed Python
    frozen(monkeypatch)
    assert process.build_folder() == BUNDLE


def test_not_frozen_the_environment_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(process, "__compiled__", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", BUNDLE)
    assert process.child_environment() is None  # inherited as it is
    env = {"LD_LIBRARY_PATH": BUNDLE, "OMP_NUM_THREADS": "2"}
    assert process.child_environment(env) == env


def test_frozen_cleans_this_process_environment_or_the_given_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen(monkeypatch)
    monkeypatch.setenv("LD_LIBRARY_PATH", f"{BUNDLE}:/mine")
    monkeypatch.setenv("QML2_IMPORT_PATH", f"{BUNDLE}/PySide6/qml")
    env = process.child_environment()
    assert env is not None
    assert env["LD_LIBRARY_PATH"] == "/mine" and "QML2_IMPORT_PATH" not in env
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
    calls = record_popen(monkeypatch)
    with contextlib.suppress(Recorded):
        start()
    assert len(calls) == 1
    assert "LD_LIBRARY_PATH" not in calls[0]["env"]


def test_run_gives_the_clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    frozen(monkeypatch)
    monkeypatch.setenv("LD_LIBRARY_PATH", f"{BUNDLE}:/mine")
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
    kernel32 = FakeKernel32(r"C:\App")
    monkeypatch.setattr(process, "_frozen_kernel32", lambda: kernel32)
    with process.spawning() as restore:
        assert kernel32.set == [None]
        restore()
        restore()  # once
        assert kernel32.set == [None, r"C:\App"]
    assert kernel32.set == [None, r"C:\App"]
    kernel32.directory = ""  # Nuitka's: the current directory out of the search order
    with pytest.raises(Recorded), process.spawning():
        raise Recorded
    assert kernel32.set[2:] == [None, ""]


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
    monkeypatch.delattr(process, "__compiled__", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert process._frozen_kernel32() is None
    with process.spawning() as restore:
        restore()

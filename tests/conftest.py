import concurrent.futures
import functools
import gc
import json
import os
import shutil
import time
import traceback
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from chess_trainer import chesscore, i18n
from chess_trainer.chesscore.engine import UciEngine
from chess_trainer.clock import ManualClock
from chess_trainer.engines.maia import MAIA_EXECUTABLE
from chess_trainer.engines.stockfish import STOCKFISH_EXECUTABLE
from chess_trainer.player_eval.engine_pass import ENGINE_NAME
from chess_trainer.scheduling import CycleManager
from chess_trainer.setfile import Puzzle, PuzzleSet, Section
from chess_trainer.solving import Trainer
from chess_trainer.storage import EventStore  # core packages never import Qt
from chess_trainer.tablebase import TablebaseService

# Run Qt headless in tests and CI; must be set before any Qt import.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

LOCAL = timezone(timedelta(hours=2))

GERMAN = {
    "language": {"name": "Deutsch", "english_name": "German"},
    "strings": {
        "common": {"settings": "Einstellungen", "close": "Schließen"},
        "home": {
            "title": "Puzzlesätze",
            "plan": "Zyklen planen…",
            "puzzle_count": {"one": "{count:,} Aufgabe", "other": "{count:,} Aufgaben"},
        },
        "cycle": {"start": "Zyklus {cycle} starten"},
        "settings": {"language": "Sprache", "theme": "Farbschema"},
        "solving": {"your_move": "Du bist am Zug"},
        "app": {"title_set": "{set} · {app}"},
        "date": {"month": {"oct": "Okt."}},
        "stats": {"tab_cycles": "Zyklen"},
        "endgames": {
            "session": {"your_move": "Du bist am Zug", "hint": "Tipp"},
            "page": {"play": "Spielen", "practice": "Üben"},
        },
    },
}
"""A partial German catalog for the tests: every key it lacks falls back to English."""


@pytest.fixture(autouse=True)
def english() -> Iterator[None]:
    """Every test starts and ends in English with the bundled language files."""
    bundled = i18n.translator()
    i18n.set_language(i18n.DEFAULT_LANGUAGE)
    yield
    if i18n.translator() is not bundled:
        i18n.install(bundled)
    i18n.set_language(i18n.DEFAULT_LANGUAGE)


@pytest.fixture(autouse=True)
def free_qt_garbage(request: pytest.FixtureRequest) -> Iterator[None]:
    """Free the widgets a Qt test leaves behind, on the main thread. pytest-qt closes them and
    calls `deleteLater`; one kept alive by a reference cycle would otherwise wait for the
    garbage collector, which may run in a later test's worker thread, and shiboken then
    deletes it a second time on the main thread (a segfault)."""
    yield
    if "qtbot" not in request.fixturenames:
        return
    from PySide6.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()


SOURCE = str(Path(__file__).resolve().parent.parent / "src")


@functools.cache
def _stray_window_probe() -> Any:
    """An event filter that records where app code shows a plain widget that has no parent."""
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtWidgets import QMainWindow, QWidget

    class StrayWindowProbe(QObject):
        def __init__(self) -> None:
            super().__init__()
            self.sites: list[str] = []

        def eventFilter(self, watched: QObject, event: QEvent) -> bool:
            if (
                event.type() == QEvent.Type.Show
                and isinstance(watched, QWidget)
                and watched.parentWidget() is None
                and watched.windowType() == Qt.WindowType.Window
                and not isinstance(watched, QMainWindow)
            ):
                ours = [f for f in traceback.extract_stack() if f.filename.startswith(SOURCE)]
                if ours:  # not a test showing its own widget
                    site = ours[-1]
                    name = type(watched).__name__
                    self.sites.append(f"{site.filename}:{site.lineno} shows a {name}: {site.line}")
            return False

    return StrayWindowProbe()


@pytest.fixture(autouse=True)
def no_stray_windows(request: pytest.FixtureRequest) -> Iterator[None]:
    """Fail a Qt test whose app code shows a widget before it has a parent. Such a widget is
    a window of its own until a layout adopts it; on Wayland that window asks the compositor
    for an activation token it never uses, and GNOME's "starting" cursor spins until the
    token times out. Hide the widget instead when it should start hidden: shown is the default,
    once its parent is."""
    if "qtbot" not in request.fixturenames:
        yield
        return
    app = request.getfixturevalue("qapp")
    probe = _stray_window_probe()
    probe.sites.clear()
    app.installEventFilter(probe)
    yield
    app.removeEventFilter(probe)
    if probe.sites:
        pytest.fail("shown before it has a parent:\n" + "\n".join(dict.fromkeys(probe.sites)))


ENGINE_QUIT_S = 5.0
"""How long the engines a test started may take to quit after it ends."""


@pytest.fixture(autouse=True)
def no_engine_left_running(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail a test that leaves an engine process or its reader threads running, and stop the
    engine. An engine left searching takes every CPU until the test run ends, starving the tests
    after it (as the analysis board's live search did when its page shut down while the engine
    was starting, and an idle one when the page started another search as its window hid).
    Every engine the app starts goes through `UciEngine.popen`. Only the engine's connection
    (process and reader threads) is kept here, so an engine nobody holds can still be collected
    (which kills it)."""
    started: list[concurrent.futures.Future[Any]] = []
    popen = UciEngine.popen

    def recorded_popen(*args: Any, **kwargs: Any) -> UciEngine:
        future: concurrent.futures.Future[Any] = concurrent.futures.Future()
        started.append(future)  # before it starts: the test may end while it does
        try:
            engine = popen(*args, **kwargs)
        except BaseException as exc:
            future.set_exception(exc)
            raise
        future.set_result(engine._connection)
        return engine

    monkeypatch.setattr(UciEngine, "popen", staticmethod(recorded_popen))
    yield
    if not started:
        return
    concurrent.futures.wait(started, ENGINE_QUIT_S)
    connections = [f.result() for f in started if f.done() and f.exception() is None]
    deadline = time.monotonic() + ENGINE_QUIT_S
    while any(map(_running, connections)) and time.monotonic() < deadline:
        time.sleep(0.02)
    left = [connection for connection in connections if _running(connection)]
    for connection in left:
        connection.kill()  # kills the process, joins its reader threads
    starting = sum(not f.done() for f in started)
    if left or starting:
        pids = ", ".join(str(connection.process.pid) for connection in left) or "none"
        pytest.fail(
            "engines started in this test were still running after it "
            f"(pid {pids}; {starting} still starting)"
        )


def _running(connection: Any) -> bool:
    """An engine's process, or one of its reader threads, is still alive."""
    readers = (connection.reader, connection.stderr_reader)
    alive = any(thread is not None and thread.is_alive() for thread in readers)
    return connection.process.poll() is None or alive


ENGINES_ON_PATH = frozenset({STOCKFISH_EXECUTABLE, MAIA_EXECUTABLE, ENGINE_NAME})
"""The names the app looks engines up by on `PATH` when no path is configured."""


@pytest.fixture(autouse=True)
def no_real_engine_on_path(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Tests never run real engines (native DESIGN invariant 8): an engine the app would look up
    on `PATH` (an unconfigured Stockfish or Maia-3: the analysis board, the settings dialog's
    Engines tab, the engine pass) is not found unless a test put it there itself (under pytest's
    temporary folder), as on a computer without engines. Only a test marked `real_engines`,
    deselected by default (`pytest -m real_engines`), finds the real ones."""
    if request.node.get_closest_marker("real_engines") is not None:
        return
    which = shutil.which
    ours = tmp_path_factory.getbasetemp().resolve()

    def without_real_engines(
        cmd: str, mode: int = os.F_OK | os.X_OK, path: str | None = None
    ) -> str | None:
        found = which(cmd, mode, path)
        if found is None or os.path.basename(cmd) not in ENGINES_ON_PATH:
            return found
        return found if Path(found).resolve().is_relative_to(ours) else None

    monkeypatch.setattr(shutil, "which", without_real_engines)


@pytest.fixture
def german(tmp_path: Path) -> Path:
    """Install language files for English (the bundled file) and a partial German."""
    folder = tmp_path / "i18n"
    folder.mkdir()
    english_file = i18n.bundled_root().joinpath("en.json")
    (folder / "en.json").write_text(english_file.read_text(encoding="utf-8"), encoding="utf-8")
    (folder / "de.json").write_text(json.dumps(GERMAN, ensure_ascii=False), encoding="utf-8")
    i18n.install(i18n.Translator(folder))
    return folder


@pytest.fixture
def clock() -> ManualClock:
    """Noon, 3 October 2026, at UTC+2."""
    return ManualClock(datetime(2026, 10, 3, 12, 0, tzinfo=LOCAL))


@pytest.fixture
def store(tmp_path: Path, clock: ManualClock) -> Iterator[EventStore]:
    with EventStore.open(tmp_path / "trainer.sqlite3", clock) as event_store:
        yield event_store


@pytest.fixture
def set_id(store: EventStore) -> uuid.UUID:
    """A registered set of 10 puzzles."""
    set_id = uuid.UUID("5e7c0de5-0000-4000-8000-000000000010")
    store.register_set(set_id, bytes(32), "Ten puzzles", 10)
    return set_id


def _puzzle(fen: str, setup: str, *solution: str, rating: int | None = None) -> Puzzle:
    return Puzzle(
        chesscore.Board(fen),
        chesscore.Move.from_uci(setup),
        tuple(chesscore.Move.from_uci(uci) for uci in solution),
        rating,
    )


@pytest.fixture
def puzzle_set() -> PuzzleSet:
    """Three puzzles: a line with captures (rated), a quiet line, and a knight under-promotion."""
    return PuzzleSet(
        set_id=uuid.UUID("5e7c0de5-0000-4000-8000-000000000003"),
        name="Three puzzles",
        tiers=("Easy", "Hard"),
        sections=(Section("Easy 1", 0, 2), Section("Hard 1", 1, 1)),
        puzzles=(
            # 1.e4 d5 2.exd5 Qxd5: the user plays Black.
            _puzzle(chesscore.STARTING_FEN, "e2e4", "d7d5", "e4d5", "d8d5", rating=1500),
            # 1.e4 e5 2.Nf3 Nc6 3.Bb5: the user plays White.
            _puzzle(
                "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
                "e7e5",
                "g1f3",
                "b8c6",
                "f1b5",
            ),
            _puzzle("k7/6P1/8/8/8/8/8/2K5 b - - 0 1", "a8b7", "g7g8n"),
        ),
    )


@pytest.fixture
def trainer(store: EventStore, puzzle_set: PuzzleSet) -> Trainer:
    """A trainer on `puzzle_set` (registered, no cycle started)."""
    store.register_set(puzzle_set.set_id, bytes(32), puzzle_set.name, len(puzzle_set.puzzles))
    return Trainer(store, CycleManager(store), puzzle_set)


DEV_TABLEBASES = Path(__file__).resolve().parent.parent / "data" / "syzygy"
"""Where `scripts/fetch_tablebases.py` puts the 3-4-5 piece set (SPEC §12.2)."""


@pytest.fixture(scope="session")
def tb() -> Iterator[TablebaseService]:
    """The dev tablebase cache; tests using it are skipped when it has not been fetched."""
    if not DEV_TABLEBASES.is_dir() or not any(DEV_TABLEBASES.glob("*.rtbz")):
        pytest.skip(f"no dev tablebase cache at {DEV_TABLEBASES}: run scripts/fetch_tablebases.py")
    with TablebaseService(DEV_TABLEBASES) as service:
        yield service

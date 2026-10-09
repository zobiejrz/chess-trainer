"""Worker threads that outlive the window (SPEC §8 Quitting).

Destroying a running `QThread` makes Qt abort the process, so these tests would not just fail
but kill the test run if a thread still running were destroyed with its parent.
"""

import threading
from collections.abc import Iterator

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QThread
from pytestqt.qtbot import QtBot

from chess_trainer.app import finish_workers
from chess_trainer.player_eval.http import FetchContext
from chess_trainer.ui.player_eval.fetch_worker import FetchTask
from chess_trainer.ui.threads import lingering, stop_thread, wait_for_lingering


class Blocked(QThread):
    """Runs until `release` is set, ignoring any cancellation (a blocking network read)."""

    def __init__(self, release: threading.Event, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.release = release

    def run(self) -> None:
        self.release.wait(10)


@pytest.fixture
def release() -> Iterator[threading.Event]:
    event = threading.Event()
    yield event
    event.set()
    assert wait_for_lingering(5000)


def destroy(owner: QObject) -> None:
    owner.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_a_thread_that_ends_in_time_is_not_kept(qtbot: QtBot) -> None:
    owner = QObject()
    thread = Blocked(threading.Event(), owner)
    thread.release.set()
    thread.start()
    assert stop_thread(thread, 5000)
    assert thread.parent() is owner and lingering() == 0


def test_a_blocked_thread_outlives_its_parent(qtbot: QtBot, release: threading.Event) -> None:
    owner = QObject()
    thread = Blocked(release, owner)
    thread.start()
    assert not stop_thread(thread, 10)
    assert thread.parent() is None and lingering() == 1
    del thread
    destroy(owner)  # the thread is no longer its child: nothing aborts
    assert not wait_for_lingering(10)  # still blocked
    release.set()
    assert wait_for_lingering(5000)
    assert lingering() == 0


def test_shutdown_leaves_a_blocked_job_to_finish(qtbot: QtBot, release: threading.Event) -> None:
    def job(ctx: FetchContext) -> None:
        release.wait(10)  # blocked where the cancel event is not looked at

    owner = QObject()
    task = FetchTask(job, owner)
    task.start()
    assert not task.shutdown(timeout_ms=10)
    assert task.cancel_event.is_set() and lingering() == 1
    destroy(owner)
    release.set()
    assert finish_workers(3) == 3
    assert lingering() == 0

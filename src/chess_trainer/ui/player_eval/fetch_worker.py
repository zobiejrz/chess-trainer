"""Runs a network job off the UI thread. See SPEC.md §13.7.

A job is a plain function of a `FetchContext` (cancel event, progress callback, request
budget). `FetchTask` runs it in a `QThread` with a `moveToThread` worker, as the endgame page
does, and reports the outcome through exactly one of `finished`, `cancelled`, `error` or
`user_agent_error` — the last kept apart because retrying cannot fix it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot

from chess_trainer.player_eval.adapters.base import AccountError
from chess_trainer.player_eval.http import (
    FetchCancelled,
    FetchContext,
    FetchProgress,
    NetworkError,
    UserAgentError,
)
from chess_trainer.ui.threads import stop_thread

_log = logging.getLogger(__name__)

Job = Callable[[FetchContext], object]


class FetchWorker(QObject):
    progress = Signal(object)
    """A `FetchProgress`."""
    finished = Signal(object)
    """The job's result."""
    cancelled = Signal()
    error = Signal(object)
    """The exception: a `NetworkError`, an `AccountError`, or another failure."""
    user_agent_error = Signal(str)
    """The User-Agent's username or email is missing or invalid; the message names the problem."""

    def __init__(self, job: Job, cancel: threading.Event, max_requests: int | None = None) -> None:
        super().__init__()
        self._job = job
        self._cancel = cancel
        self._max_requests = max_requests

    def _report(self, progress: FetchProgress) -> None:
        self.progress.emit(progress)

    @Slot()
    def run(self) -> None:
        ctx = FetchContext(self._cancel, self._report, self._max_requests)
        try:
            result = self._job(ctx)
        except FetchCancelled:
            self.cancelled.emit()
        except UserAgentError as exc:
            self.user_agent_error.emit(str(exc))
        except (NetworkError, AccountError) as exc:
            self.error.emit(exc)
        except Exception as exc:  # a bug must end the job, not leave the page waiting
            _log.exception("player evaluation job failed")
            self.error.emit(exc)
        else:
            if self._cancel.is_set():
                self.cancelled.emit()
            else:
                self.finished.emit(result)


class FetchTask(QObject):
    """One running job: its thread, worker and cancel event. Connect to `worker`'s signals
    before `start()`; `done` fires once the thread has ended and both are deleted."""

    done = Signal()

    def __init__(
        self, job: Job, parent: QObject | None = None, max_requests: int | None = None
    ) -> None:
        super().__init__(parent)
        self.cancel_event = threading.Event()
        self.qthread = QThread(self)
        self.worker = FetchWorker(job, self.cancel_event, max_requests)
        self.worker.moveToThread(self.qthread)
        self.qthread.started.connect(self.worker.run)
        for signal in (
            self.worker.finished,
            self.worker.cancelled,
            self.worker.error,
            self.worker.user_agent_error,
        ):
            # direct: quit() is thread-safe, and a queued call would wait for the UI thread
            signal.connect(self.qthread.quit, Qt.ConnectionType.DirectConnection)
        self.qthread.finished.connect(self._on_thread_finished)

    def start(self) -> None:
        self.qthread.start()

    def cancel(self) -> None:
        self.cancel_event.set()

    @property
    def running(self) -> bool:
        return bool(self.qthread.isRunning())

    def shutdown(self, timeout_ms: int = 5000) -> bool:
        """Cancel and wait for the thread (closing the window); `False` if it did not stop
        (it is then left to end on its own, `ui.threads`)."""
        self.cancel()
        return stop_thread(self.qthread, timeout_ms)

    @Slot()
    def _on_thread_finished(self) -> None:
        self.worker.deleteLater()
        self.done.emit()

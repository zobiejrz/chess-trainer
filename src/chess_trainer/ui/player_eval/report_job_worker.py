"""Runs a `ReportJob` off the UI thread and reports it with signals. See SPEC.md §13.11.

No widgets: the page connects to the signals. `consent_needed` carries a `ConsentRequest`; the
job's thread then waits until the page calls `answer_consent()` (or the task is cancelled).
The outcome is exactly one of `finished`, `cancelled`, `error` or `user_agent_error`.
"""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot

from chess_trainer.player_eval.adapters.base import AccountError
from chess_trainer.player_eval.engine_pass import EngineError
from chess_trainer.player_eval.http import FetchCancelled, NetworkError, UserAgentError
from chess_trainer.player_eval.jobs.report_job import (
    Consent,
    ConsentRequest,
    JobProgress,
    Phase,
    ReportJob,
)
from chess_trainer.ui.threads import stop_thread

_log = logging.getLogger(__name__)


class ReportJobWorker(QObject):
    phase = Signal(object)
    """A `Phase`."""
    progress = Signal(object)
    """A `JobProgress`."""
    consent_needed = Signal(object)
    """A `ConsentRequest`; answer with `answer_consent`."""
    finished = Signal(object)
    """The `ReportJobResult`."""
    cancelled = Signal()
    error = Signal(object)
    user_agent_error = Signal(str)

    def __init__(self, job: ReportJob) -> None:
        super().__init__()
        self.job = job
        job.on_phase = self._emit_phase
        job.on_progress = self._emit_progress
        job.consent = self._ask
        self._answered = threading.Event()
        self._answer = Consent.CANCEL

    def _emit_phase(self, phase: Phase) -> None:
        self.phase.emit(phase)

    def _emit_progress(self, progress: JobProgress) -> None:
        self.progress.emit(progress)

    def answer_consent(self, answer: Consent) -> None:
        """Thread-safe: the user's choice in the consent dialog."""
        self._answer = answer
        self._answered.set()

    def _ask(self, request: ConsentRequest) -> Consent:
        self._answered.clear()
        self.consent_needed.emit(request)
        while not self._answered.wait(0.1):
            if self.job.cancel.is_set():
                return Consent.CANCEL
        return self._answer

    @Slot()
    def run(self) -> None:
        try:
            result = self.job.run()
        except FetchCancelled:
            self.cancelled.emit()
        except UserAgentError as exc:
            self.user_agent_error.emit(str(exc))
        except (NetworkError, AccountError, EngineError, OSError) as exc:
            self.error.emit(exc)
        except Exception as exc:  # a bug must end the job, not leave the page waiting
            _log.exception("report job failed")
            self.error.emit(exc)
        else:
            self.finished.emit(result)


class ReportJobTask(QObject):
    """One running report job: its thread and worker. Connect to `worker`'s signals before
    `start()`; `done` fires once the thread has ended."""

    done = Signal()

    def __init__(self, job: ReportJob, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.qthread = QThread(self)
        self.worker = ReportJobWorker(job)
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
        """Cancel at the next check (a pending consent question counts as Cancel)."""
        self.worker.job.cancel.set()

    @property
    def running(self) -> bool:
        return bool(self.qthread.isRunning())

    def shutdown(self, timeout_ms: int = 5000) -> bool:
        self.cancel()
        return stop_thread(self.qthread, timeout_ms)

    @Slot()
    def _on_thread_finished(self) -> None:
        self.worker.deleteLater()
        self.done.emit()

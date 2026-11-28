"""The update check in the window: the first-launch question, the checks and their result.
See SPEC.md §18.

`UpdateMonitor` runs checks off the UI thread (one at a time) and keeps the result: an
automatic check when the window first shows and then hourly, each only while
`update_check` is on and a day has passed since the last answer (`check_due`), and the
Settings dialog's "Check now" at any time. A newer release is remembered in the settings
(`update_latest_tag`), so the next start announces it without a request: the sidebar's
settings button gets a dot and the General tab names the version, with a button that opens
its page. Nothing pops up. The worker's result reaches the monitor through a bound slot.
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget

from chess_trainer import APP_NAME, __version__
from chess_trainer.clock import Clock
from chess_trainer.i18n import tr, tr_key
from chess_trainer.settings import Settings, SettingsStore
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.threads import stop_thread
from chess_trainer.ui.widgets import Toggle
from chess_trainer.updates import (
    CheckFailure,
    FailureKind,
    Fetch,
    Release,
    check_due,
    check_latest,
    is_newer,
    release_from_tag,
)

_log = logging.getLogger(__name__)

RECHECK_INTERVAL_MS = 3_600_000
"""How often an open window asks whether an automatic check is due."""
THREAD_WAIT_MS = 1_000
"""How long closing waits for a check in flight before leaving it to end on its own."""


class UpdateState(enum.StrEnum):
    UNKNOWN = "unknown"
    """No answer this session and no newer release remembered."""
    CHECKING = "checking"
    UP_TO_DATE = "up_to_date"
    AVAILABLE = "available"
    """`UpdateMonitor.release` is newer than this version."""
    FAILED = "failed"
    """The last check this session got no answer (`UpdateMonitor.failure`)."""


class _CheckWorker(QObject):
    done = Signal(object)
    """`Release | CheckFailure`."""

    def __init__(self, repository_url: str, fetch: Fetch | None) -> None:
        super().__init__()
        self._repository_url = repository_url
        self._fetch = fetch

    @Slot()
    def run(self) -> None:
        self.done.emit(check_latest(self._repository_url, self._fetch))


class UpdateMonitor(QObject):
    """The update checks of one window and what they found (§18)."""

    changed = Signal()
    """`state`, `release` or `failure` changed."""

    def __init__(
        self,
        settings: SettingsStore,
        clock: Clock,
        repository_url: str,
        *,
        fetch: Fetch | None = None,
        open_url: Callable[[str], object] | None = None,
        parent: QObject | None = None,
    ) -> None:
        """`repository_url` is the releases repository (`chess_trainer.RELEASES_URL`); `fetch`
        and `open_url` replace the network and the browser (tests)."""
        super().__init__(parent)
        self._settings = settings
        self._clock = clock
        self.repository_url = repository_url
        self._fetch = fetch
        self._open_url = open_url or _open_in_browser
        self._thread: QThread | None = None
        self._worker: _CheckWorker | None = None
        self._closed = False
        self.failure: CheckFailure | None = None
        self.release: Release | None = None
        self.state = UpdateState.UNKNOWN
        remembered = settings.current.update_latest_tag
        known = None if remembered is None else release_from_tag(remembered)
        if known is not None and is_newer(known.version):
            self.release, self.state = known, UpdateState.AVAILABLE
        self._timer = QTimer(self)
        self._timer.setInterval(RECHECK_INTERVAL_MS)
        self._timer.timeout.connect(self.check_if_due)
        unsubscribe = settings.subscribe(self._on_settings)
        self.destroyed.connect(lambda: unsubscribe())

    @property
    def update_available(self) -> bool:
        return self.state is UpdateState.AVAILABLE

    @property
    def checking(self) -> bool:
        return self._thread is not None

    def start(self) -> None:
        """The window shows: check if due, and ask again every hour."""
        if self._closed:
            return
        self._timer.start()
        self.check_if_due()

    @Slot()
    def check_if_due(self) -> bool:
        """Start an automatic check if they are on and one is due; whether one started."""
        current = self._settings.current
        if not current.update_check:
            return False
        if not check_due(current.update_last_check_ms, self._clock.now().ts_ms):
            return False
        return self.check_now()

    def check_now(self) -> bool:
        """Check at once (Settings, "Check now"); whether a check started (not while one runs,
        nor after `shutdown`)."""
        if self._closed or self._thread is not None:
            return False
        worker = _CheckWorker(self.repository_url, self._fetch)
        thread = QThread()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_done)
        thread.finished.connect(worker.deleteLater)  # freed in its thread as the thread ends
        self._worker, self._thread = worker, thread
        self.state = UpdateState.CHECKING
        self.changed.emit()
        thread.start()
        return True

    def open_release_page(self) -> None:
        """Open the newer release's page (its downloads) in the browser."""
        if self.release is not None:
            self._open_url(self.release.page_url(self.repository_url))

    def shutdown(self) -> None:
        """The window closes: no further checks; one in flight is left to end on its own."""
        self._closed = True
        self._timer.stop()
        thread, self._thread, self._worker = self._thread, None, None
        if thread is not None:
            thread.quit()
            stop_thread(thread, THREAD_WAIT_MS)  # a blocked request outlives it (§8 Quitting)

    @Slot(object)
    def _on_done(self, result: object) -> None:
        thread, self._thread, self._worker = self._thread, None, None
        if thread is not None:  # its worker has returned: the thread ends at once
            thread.quit()
            thread.wait()
            thread.deleteLater()
        if self._closed:
            return
        now_ms = self._clock.now().ts_ms
        if isinstance(result, Release):
            self.failure = None
            newer = is_newer(result.version)
            self.release = result if newer else None
            self.state = UpdateState.AVAILABLE if newer else UpdateState.UP_TO_DATE
            self._settings.update(
                update_last_check_ms=now_ms, update_latest_tag=result.tag if newer else None
            )
        elif isinstance(result, CheckFailure):
            _log.info("update check: %s %s", result.kind.value, result.detail)
            if result.kind is FailureKind.NO_RELEASE:  # an answer: nothing is published
                self.failure, self.release, self.state = None, None, UpdateState.UP_TO_DATE
                self._settings.update(update_last_check_ms=now_ms, update_latest_tag=None)
            else:  # no answer: the next automatic check tries again; a known release stays
                self.failure = result
                self.state = UpdateState.AVAILABLE if self.release else UpdateState.FAILED
        self.changed.emit()

    def _on_settings(self, current: Settings) -> None:
        """Turning the automatic checks on starts one if due."""
        if current.update_check and not self._closed and self._timer.isActive():
            self.check_if_due()


def _open_in_browser(url: str) -> bool:
    return QDesktopServices.openUrl(QUrl(url))


AskUpdates = Callable[[QWidget | None], bool]
"""Ask whether to check for updates automatically; the answer."""


def qt_ask_updates(parent: QWidget | None) -> bool:
    """The first-launch question as a message box; closing it is a no."""
    box = QMessageBox(
        QMessageBox.Icon.Question,
        tr("updates.ask_title"),
        tr("updates.ask_text", app=APP_NAME),
        parent=parent,
    )
    yes = box.addButton(tr("updates.ask_yes"), QMessageBox.ButtonRole.AcceptRole)
    no = box.addButton(tr("updates.ask_no"), QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(yes)
    box.setEscapeButton(no)
    box.exec()
    return box.clickedButton() is yes


def ask_about_updates_on_first_launch(
    settings: SettingsStore,
    *,
    ask: AskUpdates = qt_ask_updates,
    parent: QWidget | None = None,
) -> bool:
    """Ask once whether to check for updates automatically and record the answer (§18);
    whether the question was asked."""
    if settings.current.update_prompt_shown:
        return False
    answer = ask(parent)
    settings.update(update_check=answer, update_prompt_shown=True)
    return True


FAILURE_KEYS = {
    FailureKind.CONNECTION: tr_key("updates.failed_connection"),
    FailureKind.RATE_LIMITED: tr_key("updates.failed_rate_limited"),
    FailureKind.BAD_RESPONSE: tr_key("updates.failed_bad_response"),
    FailureKind.NO_RELEASE: tr_key("updates.failed_bad_response"),  # never shown: an answer
}


class UpdatesSection(QWidget):
    """Settings > General > Updates (§18): the automatic-check toggle (a pending edit like
    every setting) and, acting at once, the check's state, Check now and Download."""

    def __init__(self, monitor: UpdateMonitor, *, edit: Callable[..., object]) -> None:
        super().__init__()
        self._monitor = monitor
        self._texts = Texts()
        self.auto_box = Toggle()
        self._texts.bind(self.auto_box.setText, "updates.auto")
        self._texts.bind(self.auto_box.setToolTip, "updates.auto_tip")
        self.auto_box.toggled.connect(self._on_toggled)
        self._edit = edit
        self._showing = False
        self.status_label = QLabel()
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        self.check_button = QPushButton()
        self._texts.bind(self.check_button.setText, "updates.check_now")
        self.check_button.clicked.connect(self._on_check)
        self.download_button = QPushButton()
        self.download_button.setObjectName("primaryButton")
        self._texts.bind(self.download_button.setText, "updates.download")
        self.download_button.clicked.connect(self._on_download)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.check_button)
        buttons.addWidget(self.download_button)
        buttons.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.auto_box)
        layout.addWidget(self.status_label)
        layout.addLayout(buttons)
        monitor.changed.connect(self.show_state)
        self.show_state()
        on_language_changed(self, self.retranslate)

    def show_values(self, values: Settings) -> None:
        """The draft's toggle, without editing it."""
        self._showing = True
        try:
            self.auto_box.setChecked(values.update_check)
        finally:
            self._showing = False

    @Slot()
    def show_state(self) -> None:
        monitor = self._monitor
        self.status_label.setText(self._status_text())
        self.check_button.setEnabled(not monitor.checking)
        self.download_button.setVisible(monitor.update_available)

    def retranslate(self) -> None:
        self._texts.apply()
        self.show_state()

    def _status_text(self) -> str:
        monitor = self._monitor
        state = monitor.state
        if state is UpdateState.CHECKING:
            return tr("updates.checking")
        if state is UpdateState.AVAILABLE and monitor.release is not None:
            return tr(
                "updates.available",
                app=APP_NAME,
                latest=monitor.release.version_text,
                version=__version__,
            )
        if state is UpdateState.UP_TO_DATE:
            return tr("updates.up_to_date", app=APP_NAME, version=__version__)
        if state is UpdateState.FAILED and monitor.failure is not None:
            return tr(FAILURE_KEYS[monitor.failure.kind])
        return tr("updates.current", app=APP_NAME, version=__version__)

    def _on_toggled(self, on: bool) -> None:
        if not self._showing:
            self._edit(update_check=on)

    def _on_check(self) -> None:
        self._monitor.check_now()

    def _on_download(self) -> None:
        self._monitor.open_release_page()

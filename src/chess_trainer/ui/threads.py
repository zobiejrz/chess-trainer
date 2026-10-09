"""Worker threads that are still running when the window closes. See SPEC.md §8 (Quitting).

Qt aborts the process when a running `QThread` is destroyed. A cancelled worker stops at its
next check, but one blocked in a network read cannot be interrupted, so it may outlive the
wait of its page's `shutdown`. `stop_thread` then detaches it from its parent, so destroying
the widgets cannot destroy it, and keeps it here until `wait_for_lingering` (called by `main`
after the event loop) sees it end.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QDeadlineTimer, QThread

_log = logging.getLogger(__name__)

_lingering: list[QThread] = []


def stop_thread(thread: QThread, timeout_ms: int) -> bool:
    """Wait up to `timeout_ms` for `thread`, already told to stop; whether it ended. A thread
    still running is kept alive here instead of being destroyed with its parent."""
    if thread.wait(timeout_ms):
        return True
    _log.warning("a worker thread is still running %d ms after it was cancelled", timeout_ms)
    thread.setParent(None)
    _lingering.append(thread)
    return False


def lingering() -> int:
    """How many detached threads are still kept."""
    return len(_lingering)


def wait_for_lingering(timeout_ms: int) -> bool:
    """Wait up to `timeout_ms` in all for the threads `stop_thread` kept; whether all ended."""
    deadline = QDeadlineTimer(timeout_ms)
    for thread in _lingering:
        thread.wait(deadline)
    _lingering[:] = [thread for thread in _lingering if thread.isRunning()]
    return not _lingering

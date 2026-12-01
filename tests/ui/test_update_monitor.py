"""The update check in the window (SPEC.md §18): the first-launch question, the monitor, the
sidebar's dot and Settings > General > Updates. Never the network: a fake `fetch`."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from chess_trainer import __version__
from chess_trainer.app import create_main_window
from chess_trainer.clock import ManualClock
from chess_trainer.settings import AppPaths, Settings, SettingsStore
from chess_trainer.ui.pieces import scan_renderable
from chess_trainer.ui.settings_dialog import SettingsDialog
from chess_trainer.ui.threads import wait_for_lingering
from chess_trainer.ui.updates import (
    UpdateMonitor,
    UpdateState,
    ask_about_updates_on_first_launch,
)
from chess_trainer.updates import CHECK_INTERVAL_MS, FailureKind, Fetch, FetchError

REPO = "https://github.com/someone/chess-trainer-releases"
NOW = datetime(2026, 11, 25, 12, tzinfo=UTC)
NEWER = "v99.0.0"


class FakeGitHub:
    """Answers the releases request with one release tagged `tag`, or raises `error`; counts
    requests."""

    def __init__(self, tag: str = NEWER) -> None:
        self.tag = tag
        self.error: FetchError | None = None
        self.requests = 0

    def __call__(self, url: str) -> bytes:
        self.requests += 1
        if self.error is not None:
            raise self.error
        return json.dumps([{"tag_name": self.tag, "draft": False, "prerelease": False}]).encode()


def monitor_for(
    qtbot: QtBot,
    fetch: Fetch,
    settings: SettingsStore | None = None,
    opened: list[str] | None = None,
) -> UpdateMonitor:
    store = settings or SettingsStore(None, Settings(update_check=True, update_prompt_shown=True))
    monitor = UpdateMonitor(
        store,
        ManualClock(NOW),
        REPO,
        fetch=fetch,
        open_url=(opened.append if opened is not None else lambda url: None),
    )
    return monitor


def finish(qtbot: QtBot, monitor: UpdateMonitor) -> None:
    qtbot.waitUntil(lambda: not monitor.checking, timeout=5_000)


def test_the_first_launch_question_is_asked_once(qtbot: QtBot) -> None:
    store = SettingsStore(None)
    asked: list[object] = []

    def say_yes(parent: object) -> bool:
        asked.append(parent)
        return True

    assert ask_about_updates_on_first_launch(store, ask=say_yes)
    assert (store.current.update_check, store.current.update_prompt_shown) == (True, True)
    assert not ask_about_updates_on_first_launch(store, ask=say_yes)
    assert len(asked) == 1

    declined = SettingsStore(None)
    assert ask_about_updates_on_first_launch(declined, ask=lambda parent: False)
    assert (declined.current.update_check, declined.current.update_prompt_shown) == (False, True)


def test_a_newer_release_is_found_and_remembered(qtbot: QtBot) -> None:
    github = FakeGitHub()
    opened: list[str] = []
    monitor = monitor_for(qtbot, github, opened=opened)
    store = monitor._settings
    with qtbot.waitSignal(monitor.changed):
        monitor.start()
    finish(qtbot, monitor)
    assert monitor.state is UpdateState.AVAILABLE and monitor.update_available
    assert monitor.release is not None and monitor.release.tag == NEWER
    assert store.current.update_latest_tag == NEWER
    assert store.current.update_last_check_ms == ManualClock(NOW).now().ts_ms
    monitor.open_release_page()
    assert opened == [f"{REPO}/releases/tag/{NEWER}"]

    # the next start knows it without a request
    again = UpdateMonitor(store, ManualClock(NOW), REPO, fetch=github)
    assert again.update_available and github.requests == 1
    monitor.shutdown()
    again.shutdown()


def test_an_installed_update_forgets_the_remembered_release(qtbot: QtBot) -> None:
    store = SettingsStore(None, Settings(update_latest_tag=f"v{__version__}"))
    monitor = UpdateMonitor(store, ManualClock(NOW), REPO, fetch=FakeGitHub())
    assert monitor.state is UpdateState.UNKNOWN and not monitor.update_available


def test_up_to_date_and_no_release_yet(qtbot: QtBot) -> None:
    github = FakeGitHub(tag=f"v{__version__}")
    store = SettingsStore(None, Settings(update_check=True, update_latest_tag=NEWER))
    monitor = monitor_for(qtbot, github, store)
    assert monitor.update_available  # remembered from an earlier check
    assert monitor.check_now()
    finish(qtbot, monitor)
    assert monitor.state is UpdateState.UP_TO_DATE and store.current.update_latest_tag is None

    github.error = FetchError(FailureKind.NO_RELEASE, "HTTP 404")
    assert monitor.check_now()
    finish(qtbot, monitor)
    assert monitor.state is UpdateState.UP_TO_DATE and monitor.failure is None


def test_a_failed_check_keeps_what_is_known_and_does_not_count(qtbot: QtBot) -> None:
    github = FakeGitHub()
    github.error = FetchError(FailureKind.CONNECTION, "offline")
    store = SettingsStore(None, Settings(update_check=True))
    monitor = monitor_for(qtbot, github, store)
    assert monitor.check_now()
    finish(qtbot, monitor)
    assert monitor.state is UpdateState.FAILED
    assert monitor.failure is not None and monitor.failure.kind is FailureKind.CONNECTION
    assert store.current.update_last_check_ms is None  # the next automatic check tries again

    store.update(update_latest_tag=NEWER)
    known = monitor_for(qtbot, github, store)
    assert known.check_now()
    finish(qtbot, known)
    assert known.state is UpdateState.AVAILABLE  # still announced


def test_automatic_checks_only_when_on_and_due(qtbot: QtBot) -> None:
    github = FakeGitHub()
    store = SettingsStore(None, Settings(update_check=False))
    clock = ManualClock(NOW)
    monitor = UpdateMonitor(store, clock, REPO, fetch=github)
    monitor.start()
    assert not monitor.checking and github.requests == 0  # off: nothing is asked

    store.update(update_check=True)  # turned on: a check starts at once
    finish(qtbot, monitor)
    assert github.requests == 1
    assert not monitor.check_if_due()  # checked a moment ago
    clock.set(datetime.fromtimestamp((clock.now().ts_ms + CHECK_INTERVAL_MS) / 1000, UTC))
    assert monitor.check_if_due()
    finish(qtbot, monitor)
    assert github.requests == 2
    assert monitor.check_now()  # Check now ignores the interval
    assert not monitor.check_now()  # but never runs two at once
    finish(qtbot, monitor)
    monitor.shutdown()


def test_closing_during_a_check_leaves_it_to_end(qtbot: QtBot) -> None:
    release = threading.Event()

    def slow(url: str) -> bytes:
        release.wait(5)
        raise FetchError(FailureKind.CONNECTION, "timeout")

    monitor = monitor_for(qtbot, slow)
    assert monitor.check_now()
    monitor.shutdown()
    assert not monitor.check_now() and not monitor.checking
    release.set()
    assert wait_for_lingering(5_000)


def test_the_settings_section(qtbot: QtBot, tmp_path: Path) -> None:
    github = FakeGitHub()
    opened: list[str] = []
    store = SettingsStore(None, Settings(update_prompt_shown=True))
    monitor = monitor_for(qtbot, github, store, opened)
    monitor.start()  # as the window does when it shows: off, so nothing is asked
    assert github.requests == 0
    pieces = tmp_path / "pieces"
    pieces.mkdir()
    dialog = SettingsDialog(store, lambda: scan_renderable(pieces), updates=monitor)
    qtbot.addWidget(dialog)
    section = dialog.updates_section
    assert section is not None
    assert not section.auto_box.isChecked()
    assert section.status_label.text() == f"Chess Trainer {__version__}"
    assert section.download_button.isHidden()

    section.auto_box.click()  # a pending edit, applied with the others
    assert store.current.update_check is False and dialog.apply_button.isEnabled()
    dialog.apply()
    assert store.current.update_check is True
    finish(qtbot, monitor)  # turning it on checked at once
    assert monitor.update_available
    assert "99.0.0 is available" in section.status_label.text()
    assert not section.download_button.isHidden()
    section.download_button.click()
    assert opened == [f"{REPO}/releases/tag/{NEWER}"]

    github.error = FetchError(FailureKind.RATE_LIMITED, "HTTP 403")
    section.check_button.click()
    assert not section.check_button.isEnabled()  # while checking
    finish(qtbot, monitor)
    assert section.check_button.isEnabled()
    assert not section.download_button.isHidden()  # the known release stays
    monitor.shutdown()


def test_no_section_without_a_repository(qtbot: QtBot, tmp_path: Path) -> None:
    pieces = tmp_path / "pieces"
    pieces.mkdir()
    dialog = SettingsDialog(SettingsStore(None), lambda: scan_renderable(pieces))
    qtbot.addWidget(dialog)
    assert dialog.updates_section is None


@pytest.mark.parametrize("releases_url", ["", REPO])
def test_the_window_marks_the_settings_button(
    qtbot: QtBot, tmp_path: Path, releases_url: str
) -> None:
    github = FakeGitHub()
    paths = AppPaths.under(tmp_path / "data")
    settings = SettingsStore(
        paths.settings_file, Settings(update_check=True, update_prompt_shown=True)
    )
    window = create_main_window(
        paths,
        clock=ManualClock(NOW),
        settings=settings,
        releases_url=releases_url,
        update_fetch=github,
    )
    qtbot.addWidget(window)
    button = window.sidebar.settings_button
    assert button.badge is None
    window.show()
    if not releases_url:  # no repository: no check at all
        qtbot.wait(50)
        assert github.requests == 0 and button.badge is None
        return
    qtbot.waitUntil(lambda: button.badge is not None, timeout=5_000)
    assert "new version" in button.toolTip()
    assert github.requests == 1
    window.close()

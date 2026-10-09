"""The Player Evaluation page: onboarding, the player menu, the profile summary."""

import json
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtWidgets import QWidgetAction
from pytestqt.qtbot import QtBot

from chess_trainer.clock import Instant, ManualClock
from chess_trainer.i18n import tr
from chess_trainer.player_eval.adapters.base import ProfileStats, TimeClassStats
from chess_trainer.player_eval.cache.analysis_store import AnalysisStore
from chess_trainer.player_eval.cache.game_store import GameStore
from chess_trainer.player_eval.http import (
    ErrorKind,
    FetchContext,
    NetworkError,
    UserAgentError,
    UserAgentSource,
)
from chess_trainer.player_eval.models import Account, Platform, TimeClass
from chess_trainer.player_eval.profiles import CachedProfile, ProfileCache
from chess_trainer.player_eval.services import PlayerEvalServices
from chess_trainer.player_eval.storage import settings_with_players
from chess_trainer.settings import AppPaths, SettingsStore
from chess_trainer.ui.player_eval.labels import format_updated
from chess_trainer.ui.player_eval.page import PlayerEvalPage, Section
from chess_trainer.ui.player_eval.players import PlayerRegistry

ME = Account(Platform.LICHESS, "Me", "me")
YOU = Account(Platform.CHESS_COM, "You", "42")
NOW = datetime(2024, 5, 3, 10, 30, tzinfo=UTC)
SECRET = "SecretAgent/9.9 (secret@example.invalid)"


def stats_for(account: Account, blitz_games: int = 120) -> ProfileStats:
    return ProfileStats(
        account,
        real_name="Test Person",
        country="NZ",
        joined_ms=1_600_000_000_000,
        last_online_ms=1_714_730_000_000,
        per_class={
            TimeClass.BLITZ: TimeClassStats(1500, 1600, blitz_games, 60, 10, 50),
            TimeClass.RAPID: TimeClassStats(rating=1400, games=5, wins=3, draws=None, losses=2),
        },
    )


class Fetcher:
    def __init__(self) -> None:
        self.calls: list[Account] = []
        self.error: Exception | None = None
        self.gate: threading.Event | None = None

    def __call__(self, account: Account, ctx: FetchContext) -> ProfileStats:
        self.calls.append(account)
        if self.gate is not None:
            self.gate.wait(5)
        if self.error is not None:
            raise self.error
        return stats_for(account)


class UserAgentCheck:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.broken: str | None = None

    def __call__(self) -> object:
        if self.broken is not None:
            raise UserAgentError(self.path, self.broken)
        return "ok"


@pytest.fixture
def store() -> SettingsStore:
    return SettingsStore(None)


def with_players(store: SettingsStore, *players: Account) -> None:
    store.update(extra=settings_with_players(store.current, list(players)).extra)


def make_page(
    qtbot: QtBot,
    store: SettingsStore,
    tmp_path: Path,
    fetcher: Fetcher | None = None,
    check: object = None,
    *,
    show: bool = True,
) -> tuple[PlayerEvalPage, Fetcher, ProfileCache]:
    fetcher = fetcher or Fetcher()
    cache = ProfileCache(tmp_path / "profiles")
    paths = AppPaths.under(tmp_path)
    services = PlayerEvalServices(
        paths=paths,
        settings=store,
        clock=ManualClock(NOW),
        validate=lambda platform, username, ctx: Account(platform, username, username.lower()),
        profiles=cache,
        fetch_profile=fetcher,
        adapter=lambda platform: None,  # type: ignore[arg-type,return-value]
        games=GameStore.for_paths(paths),
        open_analyses=lambda: AnalysisStore(None),
        check_user_agent=check or UserAgentCheck(tmp_path / "developer_constants.json"),  # type: ignore[arg-type]
    )
    page = PlayerEvalPage(PlayerRegistry(store), services)
    qtbot.addWidget(page)
    if show:
        page.show()
    return page, fetcher, cache


def wait_idle(qtbot: QtBot, page: PlayerEvalPage) -> None:
    qtbot.waitUntil(lambda: not page.fetching, timeout=5000)


def test_onboarding_without_players(qtbot: QtBot, store: SettingsStore, tmp_path: Path) -> None:
    page, fetcher, _cache = make_page(qtbot, store, tmp_path)
    assert page.onboarding and page.selected is None
    assert page.add_widget.isVisible() and not page.player_button.isVisible()
    # adding the first player leaves onboarding and loads the profile
    page.add_widget.username.setText("Me")
    page.add_widget.set_platform(Platform.LICHESS)
    page.add_widget.submit()
    qtbot.waitUntil(lambda: not page.onboarding, timeout=5000)
    wait_idle(qtbot, page)
    assert page.selected == Account(Platform.LICHESS, "Me", "me") and fetcher.calls


def test_cached_profile_is_shown_without_fetching(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME, YOU)
    cache = ProfileCache(tmp_path / "profiles")
    fetched_at = Instant(int(NOW.timestamp()) * 1000 - 3_600_000, 7200)
    cache.save(CachedProfile(stats_for(ME), fetched_at))
    page, fetcher, _cache = make_page(qtbot, store, tmp_path)
    summary = page.summary
    assert page.selected == ME and fetcher.calls == []
    assert summary.name_label.text() == "Me"
    assert "Test Person" in summary.details_label.text()
    assert summary.updated_label.text() == format_updated(fetched_at)
    assert (summary.cell("blitz", "rating"), summary.cell("blitz", "best")) == ("1500", "1600")
    assert summary.cell("blitz", "wins") == "60"
    assert summary.cell("rapid", "draws") == "—"  # not given by the platform
    assert summary.cell("bullet", "rating") == "—" and summary.cell("classical", "games") == "—"
    assert summary.cell("total", "games") == "125" and summary.cell("total", "draws") == "10"
    assert summary.cell("total", "rating") == "—"
    assert summary.refresh_button.isEnabled()


def test_missing_profile_is_fetched_off_the_ui_thread(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME)
    fetcher = Fetcher()
    fetcher.gate = threading.Event()
    page, _fetcher, cache = make_page(qtbot, store, tmp_path, fetcher)
    assert page.fetching and page.summary.busy_bar.isVisible()
    assert not page.summary.refresh_button.isEnabled()
    assert page.summary.updated_label.text() == tr("player_eval.summary.loading")
    fetcher.gate.set()
    wait_idle(qtbot, page)
    assert page.summary.cell("blitz", "games") == "120"
    assert page.summary.updated_label.text() == format_updated(Instant.from_datetime(NOW))
    assert not page.summary.busy_bar.isVisible()
    assert cache.load(ME) is not None


def test_refresh_errors(qtbot: QtBot, store: SettingsStore, tmp_path: Path) -> None:
    with_players(store, ME)
    fetcher = Fetcher()
    fetcher.error = NetworkError(ErrorKind.CONNECTION, "https://x.test/")
    page, _fetcher, cache = make_page(qtbot, store, tmp_path, fetcher)
    wait_idle(qtbot, page)
    reason = tr("player_eval.errors.connection")
    assert page.summary.message_label.text() == tr("player_eval.summary.load_failed", reason=reason)
    assert page.summary.cell("blitz", "rating") == "—"
    # with a saved profile the error says the saved one is shown
    cache.save(CachedProfile(stats_for(ME), Instant.from_datetime(NOW)))
    fetcher.error = NetworkError(ErrorKind.RATE_LIMITED, "https://x.test/", 429)
    page.summary.refresh_button.click()
    wait_idle(qtbot, page)
    reason = tr("player_eval.errors.rate_limited")
    assert page.summary.message_label.text() == tr(
        "player_eval.summary.refresh_failed", reason=reason
    )
    assert page.summary.refresh_button.isEnabled()
    fetcher.error = None
    page.summary.refresh_button.click()
    wait_idle(qtbot, page)
    assert not page.summary.message_label.isVisible()


def test_missing_user_agent_blocks_without_spinner_or_request(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME)
    path = tmp_path / "data" / "developer_constants.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"useragent": SECRET + "\n\u0007"}), encoding="utf-8")
    source = UserAgentSource(path)
    page, fetcher, _cache = make_page(qtbot, store, tmp_path, check=source.get)
    summary = page.summary
    assert summary.blocked and summary.blocked_panel.isVisible()
    assert summary.blocked_title.text() == tr("player_eval.ua.title")
    assert summary.blocked_title.text() == "Developer constants missing or invalid"
    assert str(path) in summary.blocked_text.text()
    assert "Secret" not in summary.blocked_text.text()  # never the value
    assert not summary.refresh_button.isEnabled()
    assert not summary.busy_bar.isVisible() and not page.fetching
    assert not summary.stats_card.isVisible() and not summary.message_label.isVisible()
    assert fetcher.calls == []
    summary.refresh_button.click()  # disabled: nothing happens
    assert fetcher.calls == []

    path.write_text(json.dumps({"useragent": "Fixed/1.0"}), encoding="utf-8")
    summary.check_again_button.click()
    assert not summary.blocked and summary.blocked_panel.isHidden()
    wait_idle(qtbot, page)
    assert fetcher.calls == [ME] and summary.cell("blitz", "games") == "120"


def test_user_agent_error_during_the_fetch_blocks_too(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME)
    check = UserAgentCheck(tmp_path / "developer_constants.json")
    fetcher = Fetcher()
    fetcher.gate = threading.Event()
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path, fetcher, check)
    assert page.fetching
    check.broken = "the file does not exist"  # removed while the request was on its way
    fetcher.error = UserAgentError(check.path, "the file does not exist")
    fetcher.gate.set()
    wait_idle(qtbot, page)
    assert page.summary.blocked and not page.summary.refresh_button.isEnabled()
    assert "the file does not exist" in page.summary.blocked_text.text()


def test_player_menu(qtbot: QtBot, store: SettingsStore, tmp_path: Path) -> None:
    with_players(store, ME, YOU)
    page, fetcher, _cache = make_page(qtbot, store, tmp_path)
    wait_idle(qtbot, page)
    button = page.player_button
    assert button.text() == "Me" and not button.icon().isNull()
    assert button.menu_players() == ["Me", "You"]
    button.player_chosen.emit(YOU)
    wait_idle(qtbot, page)
    assert page.selected == YOU and button.text() == "You" and fetcher.calls[-1] == YOU
    assert page.summary.name_label.text() == "You"
    with qtbot.waitSignal(page.manage_players_requested, timeout=1000):
        assert button.manage_action is not None
        button.manage_action.trigger()
    actions = button.menu().actions()
    assert actions[-1] is button.manage_action and not button.manage_action.isCheckable()
    gap = actions[-2]
    assert isinstance(gap, QWidgetAction) and not gap.isEnabled() and not gap.text()
    assert [a.isChecked() for a in actions[:2]] == [False, True]


def test_selection_follows_the_player_list(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME, YOU)
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path)
    wait_idle(qtbot, page)
    page.select_player(YOU)
    wait_idle(qtbot, page)
    with_players(store, YOU, ME)  # reordered: the selection stays
    assert page.selected == YOU
    with_players(store, ME)  # removed: back to the default
    assert page.selected == ME
    wait_idle(qtbot, page)
    with_players(store)
    assert page.onboarding


def test_navigation_sections(qtbot: QtBot, store: SettingsStore, tmp_path: Path) -> None:
    with_players(store, ME)
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path)
    wait_idle(qtbot, page)
    assert page.sections.currentIndex() == Section.SUMMARY
    page.section_buttons[Section.REPORTS].click()
    assert page.sections.currentIndex() == Section.REPORTS and page.reports.isVisible()
    assert page.reports.empty.isVisible()  # no reports yet
    page.section_buttons[Section.NEW_REPORT].click()
    assert page.new_report.isVisible()
    assert [b.text() for b in page.section_buttons] == ["Summary", "Reports", "New report"]


def test_not_fetched_while_hidden(qtbot: QtBot, store: SettingsStore, tmp_path: Path) -> None:
    with_players(store, ME)
    page, fetcher, _cache = make_page(qtbot, store, tmp_path, show=False)
    assert fetcher.calls == [] and not page.fetching
    page.show()
    wait_idle(qtbot, page)
    assert fetcher.calls == [ME]


def test_player_data_is_read_when_the_page_is_shown(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    """Built hidden (at startup), the page leaves the player's cached games alone until shown."""
    with_players(store, ME)
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path, show=False)
    assert page.selected == ME and page.new_report.criteria() is None
    page.show()
    criteria = page.new_report.criteria()
    assert criteria is not None and criteria.player == ME
    wait_idle(qtbot, page)


def test_streamer_mode_masks_names(qtbot: QtBot, store: SettingsStore, tmp_path: Path) -> None:
    with_players(store, ME, YOU)
    cache = ProfileCache(tmp_path / "profiles")
    cache.save(CachedProfile(stats_for(ME), Instant(int(NOW.timestamp()) * 1000, 0)))
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path)
    summary, button = page.summary, page.player_button
    store.update(streamer_mode=True)
    assert summary.name_label.text() == "Me********"
    details = summary.details_label.text()
    assert "Test Person" not in details and "**********" in details
    assert button.text() == "Me********"
    assert button.menu_players() == ["Me********", "Yo********"]
    store.update(streamer_mode=False)
    assert summary.name_label.text() == "Me" and "Test Person" in summary.details_label.text()
    assert button.menu_players() == ["Me", "You"]

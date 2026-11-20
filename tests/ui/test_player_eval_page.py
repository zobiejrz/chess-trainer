"""The Player Evaluation page: onboarding, the player menu, the profile summary, the list of
downloaded games and the analysis board."""

import sys
import threading
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QKeySequence, QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget, QWidgetAction
from pytestqt.qtbot import QtBot

from chess_trainer import chesscore
from chess_trainer.analysis import Opened
from chess_trainer.chesscore import engine as uci_engine
from chess_trainer.clock import Instant, ManualClock
from chess_trainer.i18n import set_language, tr
from chess_trainer.openings import Opening as RepertoireOpening
from chess_trainer.player_eval.adapters.base import ProfileStats, TimeClassStats
from chess_trainer.player_eval.cache.analysis_store import AnalysisStore
from chess_trainer.player_eval.cache.game_store import GameStore
from chess_trainer.player_eval.http import (
    ErrorKind,
    FetchContext,
    NetworkError,
    UserAgentError,
    UserAgentProblem,
    UserAgentSource,
)
from chess_trainer.player_eval.models import (
    Account,
    Game,
    Opening,
    Outcome,
    Platform,
    Side,
    Termination,
    TimeClass,
)
from chess_trainer.player_eval.players import mask_username
from chess_trainer.player_eval.profiles import CachedProfile, ProfileCache
from chess_trainer.player_eval.services import PlayerEvalServices
from chess_trainer.player_eval.storage import settings_with_players
from chess_trainer.setfile import Puzzle, PuzzleSet
from chess_trainer.setfile import Section as SetSection
from chess_trainer.settings import AppPaths, SettingsStore
from chess_trainer.storage import SetEntry
from chess_trainer.ui.player_eval.games_list import PAGE_SIZE
from chess_trainer.ui.player_eval.labels import format_moment, format_updated
from chess_trainer.ui.player_eval.page import PlayerEvalPage, Section
from chess_trainer.ui.player_eval.players import PlayerRegistry

ME = Account(Platform.LICHESS, "Me", "me")
YOU = Account(Platform.CHESS_COM, "You", "42")
NOW = datetime(2024, 5, 3, 10, 30, tzinfo=UTC)
SECRET = "Secret Agent"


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
    def __init__(self) -> None:
        self.broken: UserAgentProblem | None = None

    def __call__(self) -> object:
        if self.broken is not None:
            raise UserAgentError(self.broken)
        return "ok"


@pytest.fixture
def store() -> SettingsStore:
    return SettingsStore(None)


def with_players(store: SettingsStore, *players: Account) -> None:
    store.update(extra=settings_with_players(store.current, list(players)).extra)


class StubEngine:
    """Scores the position after ply n as +25·n centipawns for White; best move: the first
    legal one."""

    def __init__(self) -> None:
        self.id = {"name": "Stub 1"}

    def configure(self, options: Mapping[str, Any]) -> None:
        pass

    def analyse(self, board: chesscore.Board, limit: uci_engine.Limit, *, multipv: int) -> Any:
        white = 25 * len(board.move_stack)
        relative = (
            white if board.turn == chesscore.WHITE else -white
        )  # as engines: the mover's view
        score = uci_engine.PovScore(uci_engine.Cp(relative), board.turn)
        return [{"score": score, "pv": [next(iter(board.legal_moves))]}]

    def quit(self) -> None:
        pass


def make_page(
    qtbot: QtBot,
    store: SettingsStore,
    tmp_path: Path,
    fetcher: Fetcher | None = None,
    check: object = None,
    *,
    show: bool = True,
    engine: type[StubEngine] | None = None,
    openings: Sequence[RepertoireOpening] = (),
) -> tuple[PlayerEvalPage, Fetcher, ProfileCache]:
    """The analysis board evaluates with `engine` (default `StubEngine`), never Stockfish, and
    offers `openings` as its book."""
    fetcher = fetcher or Fetcher()
    if store.current.stockfish_path is None:
        store.update(stockfish_path=sys.executable)  # any file: the stub is what runs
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
        check_user_agent=check or UserAgentCheck(),  # type: ignore[arg-type]
        engine_factory=lambda path: (engine or StubEngine)(),
    )
    page = PlayerEvalPage(PlayerRegistry(store), services, openings=lambda: openings)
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


def test_downloaded_games_card_is_on_the_summary(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME)
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path)
    card = page.new_report.cache_card
    assert page.summary.isAncestorOf(card) and not page.new_report.isAncestorOf(card)
    assert card.isVisible()
    assert page.new_report.cache_updated.text() == tr("player_eval.cache.never")
    page.show_section(Section.NEW_REPORT)
    assert not card.isVisible()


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
    store.update(user_agent_username=SECRET, user_agent_email="me@example.invalid")
    source = UserAgentSource.for_store(store)
    page, fetcher, _cache = make_page(qtbot, store, tmp_path, check=source.get)
    summary = page.summary
    assert summary.blocked and summary.blocked_panel.isVisible()
    assert summary.blocked_title.text() == tr("player_eval.ua.title")
    assert summary.blocked_title.text() == "User Agent not set up"
    assert tr("player_eval.ua.bad_username") in summary.blocked_text.text()
    assert "Secret" not in summary.blocked_text.text()  # never the value
    assert not summary.refresh_button.isEnabled()
    assert not summary.busy_bar.isVisible() and not page.fetching
    assert not summary.stats_card.isVisible() and not summary.message_label.isVisible()
    assert fetcher.calls == []
    summary.refresh_button.click()  # disabled: nothing happens
    assert fetcher.calls == []

    with qtbot.waitSignal(page.user_agent_settings_requested, timeout=1000):
        summary.settings_button.click()
    store.update(user_agent_username="Fixed")  # saved in the settings: the page unblocks
    assert not summary.blocked and summary.blocked_panel.isHidden()
    wait_idle(qtbot, page)
    assert fetcher.calls == [ME] and summary.cell("blitz", "games") == "120"


def test_user_agent_error_during_the_fetch_blocks_too(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME)
    check = UserAgentCheck()
    fetcher = Fetcher()
    fetcher.gate = threading.Event()
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path, fetcher, check)
    assert page.fetching
    check.broken = UserAgentProblem.NO_EMAIL  # cleared while the request was on its way
    fetcher.error = UserAgentError(UserAgentProblem.NO_EMAIL)
    fetcher.gate.set()
    wait_idle(qtbot, page)
    assert page.summary.blocked and not page.summary.refresh_button.isEnabled()
    assert tr("player_eval.ua.no_email") in page.summary.blocked_text.text()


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


# --- the downloaded games and the analysis board -------------------------------------------

GAME_MOVES = ("e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Bxc6", "dxc6", "O-O")
HOUR_MS = 3_600_000


def game(index: int, *, white: bool = True, outcome: Outcome = Outcome.WIN) -> Game:
    """Game `index` of ME against Rival, one hour after the previous one."""
    board = chesscore.Board()
    moves = tuple(board.push_san(san) for san in GAME_MOVES)
    me, rival = Side("Me", 1500, "win"), Side("Rival", None, "resigned")
    return Game(
        id=f"g{index:02d}",
        platform=Platform.LICHESS,
        white=me if white else rival,
        black=rival if white else me,
        outcome=outcome,
        termination=Termination.RESIGNATION,
        time_class=TimeClass.RAPID if index % 2 else TimeClass.BLITZ,
        time_control="600+0",
        rated=True,
        end_time=int(NOW.timestamp()) * 1000 - (100 - index) * HOUR_MS,
        opening=Opening("Ruy Lopez: Exchange Variation", "C68", 8),
        moves=moves,
        clocks=(),
    )


def cache_games(tmp_path: Path, games: list[Game]) -> GameStore:
    games_store = GameStore.for_paths(AppPaths.under(tmp_path))
    first = min(g.end_time for g in games)
    games_store.record_fetch(ME, games, from_ms=first, to_ms=int(NOW.timestamp()) * 1000)
    return games_store


def test_games_are_listed_newest_first_a_page_at_a_time(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME)
    cache_games(tmp_path, [game(i, white=i % 3 != 1) for i in range(PAGE_SIZE + 5)])
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path)
    games = page.games_list
    assert page.summary.isAncestorOf(games) and games.isVisible()
    newest = PAGE_SIZE + 4
    assert [h.id for h in games.heads] == [f"g{i:02d}" for i in range(newest, 4, -1)]
    assert games.table.isSortingEnabled() is False
    offset = page.games_list._clock.now().utc_offset_s
    top = game(newest)
    assert [games.cell(0, c) for c in range(4)] == [
        "Blitz",
        "Me vs. Rival",
        "Won",
        format_moment(top.end_time, offset),
    ]
    black = next(r for r, h in enumerate(games.heads) if h.black.name == "Me")
    assert games.cell(black, 1) == "Rival vs. Me" and games.cell(black, 2) == "Lost"
    assert games.count_label.text() == tr("player_eval.games.count", count=PAGE_SIZE + 5)
    assert games.page_label.text() == tr("player_eval.games.page", page=1, pages=2)
    assert not games.newer_button.isEnabled() and games.older_button.isEnabled()
    games.older_button.click()
    assert [h.id for h in games.heads] == [f"g{i:02d}" for i in range(4, -1, -1)]
    assert games.newer_button.isEnabled() and not games.older_button.isEnabled()


def test_games_are_filtered_by_time_control(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME)
    cache_games(tmp_path, [game(i) for i in range(2 * PAGE_SIZE + 6)])  # odd: rapid, even: blitz
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path)
    games = page.games_list
    assert games.filters.isVisible() and games.time_class is None
    assert [b.text() for b in games.filter_buttons.values()] == ["All", "Rapid", "Blitz", "Bullet"]
    assert games.filter_buttons[None].isChecked()
    games.older_button.click()
    assert games.page == 1
    games.filter_buttons[TimeClass.RAPID].click()
    assert games.time_class is TimeClass.RAPID and games.page == 0
    assert [h.id for h in games.heads] == [f"g{i:02d}" for i in range(45, 5, -2)]
    assert {games.cell(r, 0) for r in range(len(games.heads))} == {"Rapid"}
    assert games.count_label.text() == tr("player_eval.games.count", count=PAGE_SIZE + 3)
    games.older_button.click()
    assert [h.id for h in games.heads] == ["g05", "g03", "g01"]
    games.filter_buttons[TimeClass.BULLET].click()
    assert games.heads == () and not games.table.isVisible() and games.filters.isVisible()
    assert games.empty_label.isVisible()
    assert games.empty_label.text() == tr("player_eval.games.empty_filtered")
    games.filter_buttons[None].click()
    assert len(games.heads) == PAGE_SIZE and games.heads[0].id == f"g{2 * PAGE_SIZE + 5:02d}"


def test_no_games_says_so(qtbot: QtBot, store: SettingsStore, tmp_path: Path) -> None:
    with_players(store, ME)
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path)
    games = page.games_list
    assert games.empty_label.isVisible() and not games.table.isVisible()
    assert games.empty_label.text() == tr("player_eval.games.empty")
    assert not games.pager.isVisible() and not games.filters.isVisible()


def test_a_clicked_game_opens_on_the_analysis_board(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path, german: Path
) -> None:
    with_players(store, ME)
    cache_games(tmp_path, [game(0), game(1, white=False, outcome=Outcome.WIN)])
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path)
    assert page.games_list.cell(0, 2) == "Lost"  # Me had Black: White won
    page.games_list.table.cellClicked.emit(0, 1)
    assert page.viewing_game
    view = page.game_view
    assert view.isVisible() and view.game is not None and view.game.id == "g01"
    assert view.board.orientation() == chesscore.BLACK  # the player at the bottom
    assert view.top_label.text() == "Rival" and view.bottom_label.text() == "Me (1500)"
    assert view.result_label.text() == "Lost · resignation"
    assert view.book_box.itemText(0) == "C68 Ruy Lopez: Exchange Variation"
    assert view.book_box.count() == 1 and not view.book_box.isEnabled()  # no openings
    assert [b.text() for b in view.move_list.buttons] == list(GAME_MOVES)
    assert view.shown_ply == 0 and view.board.board().fen() == chesscore.STARTING_FEN
    assert not view.previous_button.isEnabled() and view.forward_button.isEnabled()

    view.move_list.buttons[4].click()  # 3. Bb5
    expected = chesscore.Board()
    for san in GAME_MOVES[:5]:
        expected.push_san(san)
    assert view.shown_ply == 5 and view.board.board().fen() == expected.fen()
    assert view.move_list.buttons[4].property("current") is True
    view.forward_button.click()
    expected.push_san(GAME_MOVES[5])
    assert view.shown_ply == 6 and view.board.board().fen() == expected.fen()
    assert view.move_list.buttons[4].property("current") is False
    view.previous_button.click()
    view.previous_button.click()
    assert view.shown_ply == 4
    view.last_button.click()
    assert view.shown_ply == len(GAME_MOVES) and not view.forward_button.isEnabled()
    view.first_button.click()
    assert view.board.board().fen() == chesscore.STARTING_FEN

    set_language("de")  # a new language keeps the platform Back shortcut
    set_language("en")
    assert view.back_button.shortcut() == QKeySequence(QKeySequence.StandardKey.Back)
    view.back_button.click()
    assert not page.viewing_game and page.sections.currentIndex() == Section.SUMMARY


def test_a_game_gone_from_the_cache_is_reported(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME)
    games_store = cache_games(tmp_path, [game(0), game(1)])
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path)
    head = page.games_list.heads[0]
    games_store.clear(ME)
    page.open_game(head)
    assert not page.viewing_game
    assert page.games_list.missing_label.isVisible() and page.games_list.heads == ()


def test_clearing_the_cache_empties_the_list(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME)
    cache_games(tmp_path, [game(0), game(1)])
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path)
    page.new_report._confirm = lambda *_args: True
    page.new_report.clear_button.click()
    assert page.games_list.heads == () and page.games_list.empty_label.isVisible()


def test_streamer_mode_masks_the_names_in_the_list(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME)
    cache_games(tmp_path, [game(0)])
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path)
    store.update(streamer_mode=True)
    assert page.games_list.cell(0, 1) == f"{mask_username('Me')} vs. **********"
    store.update(streamer_mode=False)
    assert page.games_list.cell(0, 1) == "Me vs. Rival"


def test_streamer_mode_masks_the_names_on_the_board(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    _page, view = open_first_game(qtbot, store, tmp_path)
    store.update(streamer_mode=True)
    assert view.top_label.text() == "**********"
    assert view.bottom_label.text() == f"{mask_username('Me')} (1500)"
    table = view.review_table
    assert table.white_header.text() == mask_username("Me")
    assert table.black_header.text() == "**********"
    store.update(streamer_mode=False)
    assert view.top_label.text() == "Rival"


# --- the evaluation on the analysis board ------------------------------------------------------


def open_first_game(qtbot: QtBot, store: SettingsStore, tmp_path: Path, **kwargs: Any) -> Any:
    with_players(store, ME)
    cache_games(tmp_path, [game(0)])
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path, **kwargs)
    page.games_list.table.cellClicked.emit(0, 1)
    return page, page.game_view


def mouse(widget: QWidget, kind: QEvent.Type, pos: QPointF, button: Qt.MouseButton) -> None:
    event = QMouseEvent(
        kind, pos, widget.mapToGlobal(pos), button, button, Qt.KeyboardModifier.NoModifier
    )
    QApplication.sendEvent(widget, event)


def wait_evaluated(qtbot: QtBot, view: Any) -> None:
    qtbot.waitUntil(
        lambda: bool(view.evals) and all(e is not None for e in view.evals), timeout=5000
    )


def test_the_game_is_evaluated_for_the_bar_and_the_graph(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    _page, view = open_first_game(qtbot, store, tmp_path)
    wait_evaluated(qtbot, view)
    assert [e.white_cp for e in view.evals] == [25 * ply for ply in range(len(GAME_MOVES) + 1)]
    assert view.eval_bar.isVisible() and view.eval_bar.text == "+0.0"
    assert view.eval_graph.isVisible() and not view.eval_progress.isVisible()
    bar, board, _panel = view.group_rects()
    assert bar.right() < board.left() and bar.height() == board.height()  # left of the board

    view.go_to(4)
    assert view.eval_bar.text == "+1.0"
    graph = view.eval_graph
    assert graph.tooltip(3) == "2. Nf3: +0.8" and graph.tooltip(0) == "Start: +0.0"
    assert graph.tooltip(4) == "2… Nc6: +1.0"
    point = QPointF(graph.width() * 6 / len(GAME_MOVES), 20)
    mouse(graph, QEvent.Type.MouseMove, point, Qt.MouseButton.NoButton)
    assert graph.hover == 6
    mouse(graph, QEvent.Type.MouseButtonPress, point, Qt.MouseButton.LeftButton)
    assert view.shown_ply == 6 and view.eval_bar.text == "+1.5"


def test_progress_stands_in_for_the_graph_while_searching(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    gate = threading.Event()

    class Gated(StubEngine):
        def analyse(self, board: chesscore.Board, limit: uci_engine.Limit, *, multipv: int) -> Any:
            if len(board.move_stack) > 2:
                gate.wait(5)
            return super().analyse(board, limit, multipv=multipv)

    _page, view = open_first_game(qtbot, store, tmp_path, engine=Gated)
    try:
        qtbot.waitUntil(lambda: view.evals[0] is not None, timeout=5000)
        assert view.eval_progress.isVisible() and not view.eval_graph.isVisible()
        assert view.eval_bar.text == "+0.0"  # the shown position is known already
        assert view.eval_progress.bar.isVisible()
        view.go_forward()  # the board is usable meanwhile
        assert view.shown_ply == 1
    finally:
        gate.set()
    wait_evaluated(qtbot, view)
    assert view.eval_graph.isVisible() and not view.eval_progress.isVisible()


def test_a_deep_evaluation_shows_the_preview_graph_while_deepening(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    gate = threading.Event()

    class Gated(StubEngine):
        def analyse(self, board: chesscore.Board, limit: uci_engine.Limit, *, multipv: int) -> Any:
            if limit.depth == 20 and len(board.move_stack) > 2:
                gate.wait(5)  # the preview runs, the full depth waits
            return super().analyse(board, limit, multipv=multipv)

    store.update(engine_depth=20)
    _page, view = open_first_game(qtbot, store, tmp_path, engine=Gated)
    try:
        wait_evaluated(qtbot, view)  # the preview's evals
        assert view.eval_graph.isVisible() and view.eval_progress.isVisible()
        assert view.eval_progress.height() < view.eval_graph.height()  # compact, under it
        progress = view.eval_progress
        assert not progress.bar.isVisible()  # one line of text, no bar
        assert progress.height() < 2 * progress.label.fontMetrics().height()
        assert view.reviews  # the moves are classified already
        qtbot.waitUntil(
            lambda: view.eval_progress.label.text().startswith(
                tr("player_eval.eval.deepening")[:9]
            ),
            timeout=5000,
        )
    finally:
        gate.set()
    qtbot.waitUntil(lambda: not view.eval_progress.isVisible(), timeout=5000)
    assert view.eval_graph.isVisible()


def test_without_an_engine_the_board_says_so(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    store.update(stockfish_path=str(tmp_path / "no-stockfish"))
    _page, view = open_first_game(qtbot, store, tmp_path)
    qtbot.waitUntil(
        lambda: view.eval_progress.label.text() == tr("player_eval.eval.no_engine"), timeout=5000
    )
    assert not view.eval_progress.bar.isVisible() and view.eval_bar.text == ""
    view.go_forward()
    assert view.shown_ply == 1


def test_leaving_the_game_stops_and_new_settings_restart(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    page, view = open_first_game(qtbot, store, tmp_path)
    wait_evaluated(qtbot, view)
    first = view.evaluator
    store.update(engine_depth=store.current.engine_depth + 1)
    assert view.evaluator is not None and view.evaluator is not first
    wait_evaluated(qtbot, view)
    evaluator = view.evaluator
    view.back_button.click()
    assert view.evaluator is None and evaluator.cancelled
    page.games_list.table.cellClicked.emit(0, 1)  # again: from the position cache
    wait_evaluated(qtbot, view)
    page.shutdown()
    assert page.evaluations.pool.idle == 0


# --- the move review on the analysis board -----------------------------------------------------


def other_move(board: chesscore.Board) -> chesscore.Move:
    """The first legal move that is not the game's next one."""
    ply = len(board.move_stack)
    played = board.parse_san(GAME_MOVES[ply]) if ply < len(GAME_MOVES) else None
    return next(m for m in board.legal_moves if m != played)


def scripted(scores: Mapping[int, int]) -> type[StubEngine]:
    """An engine scoring the position after ply n as `scores[n]` (default 0) for White; its
    best move is never the one played."""

    class Scripted(StubEngine):
        def analyse(self, board: chesscore.Board, limit: uci_engine.Limit, *, multipv: int) -> Any:
            white = scores.get(len(board.move_stack), 0)
            relative = white if board.turn == chesscore.WHITE else -white
            score = uci_engine.PovScore(uci_engine.Cp(relative), board.turn)
            return [{"score": score, "pv": [other_move(board)]}]

    return Scripted


def first_legal(ply: int) -> tuple[chesscore.Square, chesscore.Square]:
    """The scripted engine's best move in the position after `ply` plies of the game."""
    board = chesscore.Board()
    for san in GAME_MOVES[:ply]:
        board.push_san(san)
    move = other_move(board)
    return move.from_square, move.to_square


def test_the_moves_are_reviewed_once_evaluated(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    from chess_trainer.player_eval.move_review import MoveKind
    from chess_trainer.ui.annotations import AnnotationColor
    from chess_trainer.ui.player_eval.eval_widgets import REVIEW_COLORS

    # 4. Bxc6 (the player, White) throws away a bishop; the rest keeps the score
    engine = scripted({7: -400, 8: -400, 9: -400})
    _page, view = open_first_game(qtbot, store, tmp_path, engine=engine)
    wait_evaluated(qtbot, view)
    kinds = [review.kind for review in view.reviews]
    assert kinds == [MoveKind.BEST] * 6 + [MoveKind.BLUNDER, MoveKind.BEST, MoveKind.BEST]

    table = view.review_table
    assert table.isVisible()
    assert table.white_header.text() == "Me" and table.black_header.text() == "Rival"
    white, black = table.counts[MoveKind.BLUNDER]
    assert (white.text(), black.text()) == ("1", "0")
    white, black = table.counts[MoveKind.BEST]
    assert (white.text(), black.text()) == ("4", "4")
    assert table.names[MoveKind.MISS].text() == "Miss"

    from chess_trainer.player_eval.move_review import Phase, blended_accuracy

    accuracy = view.accuracy_table
    assert accuracy.isVisible() and accuracy.white_header.text() == "Me"
    assert accuracy.title.text() == "Accuracy" and accuracy.names[Phase.OVERALL].text() == "Overall"
    mine = [r for r in view.reviews if r.color == chesscore.WHITE]
    theirs = [r for r in view.reviews if r.color == chesscore.BLACK]
    white, black = accuracy.values[Phase.OPENING]  # the whole game is the opening (< 10 plies)
    assert white.text() == f"{blended_accuracy(mine):.1f}"
    assert black.text() == f"{blended_accuracy(theirs):.1f}" == "100.0"
    assert accuracy.values[Phase.OVERALL][0].text() == white.text()
    white, black = accuracy.values[Phase.ENDGAME]
    assert (white.text(), black.text()) == ("\N{EM DASH}", "\N{EM DASH}")

    buttons = view.move_list.buttons
    assert buttons[6].text() == "Bxc6??" and buttons[6].property("review") == "blunder"
    assert buttons[0].text() == "e4\N{BLACK STAR}" and buttons[1].text() == "e5\N{BLACK STAR}"

    best = REVIEW_COLORS[MoveKind.BEST]
    assert view.eval_graph.markers == {  # both sides' blunders; only the player's best moves
        1: best,
        3: best,
        5: best,
        7: REVIEW_COLORS[MoveKind.BLUNDER],
        9: best,
    }

    view.go_to(7)
    red = (*first_legal(7), AnnotationColor.RED)
    green = (*first_legal(6), AnnotationColor.GREEN)
    assert view.board.fixed_arrows() == [red, green]
    mouse(view.board, QEvent.Type.MouseButtonPress, QPointF(5, 5), Qt.MouseButton.LeftButton)
    assert view.board.fixed_arrows() == [red, green]  # the user cannot clear them
    view.go_forward()
    assert view.board.fixed_arrows() == []
    view.go_to(0)
    view.go_to(7)  # a jump sets the position anew
    assert view.board.fixed_arrows() == [red, green]


def test_the_players_miss_shows_only_the_better_move(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    from chess_trainer.player_eval.move_review import MoveKind
    from chess_trainer.ui.annotations import AnnotationColor
    from chess_trainer.ui.player_eval.eval_widgets import REVIEW_COLORS

    # 3… a6 hands White (the player) a winning position; 4. Bxc6 gives it back
    _page, view = open_first_game(qtbot, store, tmp_path, engine=scripted({6: 400}))
    wait_evaluated(qtbot, view)
    assert view.reviews[5].kind is MoveKind.BLUNDER and view.reviews[6].kind is MoveKind.MISS
    assert view.move_list.buttons[6].text() == "Bxc6\N{MULTIPLICATION X}"
    markers = view.eval_graph.markers
    assert markers[6] == REVIEW_COLORS[MoveKind.BLUNDER]
    assert markers[7] == REVIEW_COLORS[MoveKind.MISS]
    view.go_to(7)
    assert view.board.fixed_arrows() == [(*first_legal(6), AnnotationColor.GREEN)]
    view.go_to(6)  # the opponent's blunder: the reply and the better move
    assert view.board.fixed_arrows() == [
        (*first_legal(6), AnnotationColor.RED),
        (*first_legal(5), AnnotationColor.GREEN),
    ]


def test_no_review_until_every_position_is_known(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    gate = threading.Event()

    class Gated(StubEngine):
        def analyse(self, board: chesscore.Board, limit: uci_engine.Limit, *, multipv: int) -> Any:
            if len(board.move_stack) > 2:
                gate.wait(5)
            return super().analyse(board, limit, multipv=multipv)

    _page, view = open_first_game(qtbot, store, tmp_path, engine=Gated)
    try:
        qtbot.waitUntil(lambda: view.evals[0] is not None, timeout=5000)
        assert view.reviews == () and not view.review_table.isVisible()
        assert view.move_list.buttons[0].text() == "e4" and view.eval_graph.markers == {}
    finally:
        gate.set()
    wait_evaluated(qtbot, view)
    assert view.reviews and view.review_table.isVisible() and view.accuracy_table.isVisible()


def test_one_scroll_area_holds_the_evaluation_and_the_moves(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    _page, view = open_first_game(qtbot, store, tmp_path)
    wait_evaluated(qtbot, view)
    content = view.panel_scroll.widget()
    for widget in (view.eval_graph, view.review_table, view.accuracy_table, view.move_list):
        assert content.isAncestorOf(widget)
    for widget in (view.back_button, view.top_label, view.book_box, view.forward_button):
        assert not content.isAncestorOf(widget)  # stay in view

    def top(widget: QWidget) -> int:
        return widget.mapTo(content, QPoint(0, 0)).y()

    assert top(view.eval_graph) < top(view.review_table) < top(view.accuracy_table)
    assert top(view.accuracy_table) < top(view.move_list)

    view.resize(view.minimumSizeHint())  # too short for everything: the area scrolls
    qtbot.waitUntil(lambda: view.panel_scroll.verticalScrollBar().maximum() > 0, timeout=2000)
    view.go_to_last()
    bar = view.panel_scroll.verticalScrollBar()
    assert bar.value() > 0  # the last move is kept in view
    view.go_to_first()
    assert bar.value() == 0


# --- the book on the analysis board ------------------------------------------------------------


def repertoire(name: str, side: str, *lines: str) -> RepertoireOpening:
    """An opening of `lines` (SAN from the initial position, §14.1)."""
    puzzles = []
    for sans in lines:
        board = chesscore.Board()
        moves = [board.push_san(san) for san in sans.split()]
        start = chesscore.Board()
        if side == "white":
            start.push(moves.pop(0))
        puzzles.append(Puzzle(start, moves[0], tuple(moves[1:])))
    pset = PuzzleSet(
        uuid.uuid4(),
        name,
        ("Lines",),
        (SetSection("Lines", 0, len(puzzles)),),
        tuple(puzzles),
        {"opening.side": side},
    )
    return RepertoireOpening.of(SetEntry(pset, bytes(32), None))


RUY = repertoire("Ruy Lopez", "white", "e4 e5 Nf3 Nc6 Bb5 a6 Bxc6")
ITALIAN = repertoire("Italian", "white", "e4 e5 Nf3 Nc6 Bc4")
CARO = repertoire("Caro-Kann", "black", "e4 c6 d4 d5")


def test_a_chosen_opening_counts_its_moves_as_book(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    from chess_trainer.player_eval.move_review import MoveKind, Phase
    from chess_trainer.ui.annotations import AnnotationColor
    from chess_trainer.ui.player_eval.eval_widgets import REVIEW_COLORS

    # 3… a6 hands White (the player) a winning position; 4. Bxc6, in the book, gives it back
    engine = scripted({6: 400})
    _page, view = open_first_game(
        qtbot, store, tmp_path, engine=engine, openings=(RUY, CARO, ITALIAN)
    )
    wait_evaluated(qtbot, view)
    box = view.book_box
    assert box.isEnabled()
    assert [box.itemText(i) for i in range(box.count())] == [
        "C68 Ruy Lopez: Exchange Variation",  # no book
        "Italian",  # the player's colour only, by name
        "Ruy Lopez",
    ]
    table = view.review_table
    assert not table.book_shown and view.book is None
    engine_markers = view.eval_graph.markers
    before = view.accuracy_table.values[Phase.OVERALL][0].text()

    box.setCurrentIndex(2)
    assert view.book is RUY and view.book_plies == 7
    assert table.book_shown
    white, black = table.counts[MoveKind.BOOK]
    assert (white.text(), black.text()) == ("4", "2")  # a6 stays the opponent's blunder
    assert table.counts[MoveKind.BLUNDER][1].text() == "1"
    assert table.counts[MoveKind.MISS][0].text() == "0"  # Bxc6 is book now
    accuracy = view.accuracy_table.values[Phase.OVERALL][0]
    assert accuracy.text() == "100.0" and accuracy.text() != before
    # the move text and the graph keep the engine's classes; the last book move, 4. Bxc6, is
    # the player's miss: its error marks win over the book's
    buttons = view.move_list.buttons
    assert buttons[6].text() == "Bxc6\N{MULTIPLICATION X}" and buttons[6].icon().isNull()
    assert buttons[5].property("review") == "blunder"
    assert buttons[0].text() == "e4\N{BLACK STAR}" and buttons[0].property("review") == "best"
    assert view.eval_graph.markers[7] == REVIEW_COLORS[MoveKind.MISS]
    assert view.eval_graph.markers[6] == REVIEW_COLORS[MoveKind.BLUNDER]
    assert REVIEW_COLORS[MoveKind.BOOK] not in view.eval_graph.markers.values()

    view.choose_book(ITALIAN)  # 3. Bb5 leaves it: the last book move is 2… Nc6, the best
    assert view.book_plies == 4 and table.counts[MoveKind.BOOK][0].text() == "2"
    assert view.eval_graph.markers[4] == REVIEW_COLORS[MoveKind.BOOK]
    assert buttons[3].text() == "Nc6" and buttons[3].property("review") == "book"
    assert not buttons[3].icon().isNull()
    assert buttons[2].text() == "Nf3\N{BLACK STAR}" and buttons[2].icon().isNull()

    view.go_to(5)  # 3. Bb5 left the book: its move there in brown
    assert view.board.fixed_arrows() == [
        (chesscore.F1, chesscore.C4, AnnotationColor.BROWN),
    ]
    view.go_to(4)
    assert view.board.fixed_arrows() == []

    view.choose_book(RUY)  # the player's 4. Bxc6 is the last book move: no brown arrow
    view.go_to(8)
    assert all(color != AnnotationColor.BROWN for *_, color in view.board.fixed_arrows())

    view.choose_book(None)
    assert not table.book_shown and view.book_plies == 0
    assert view.eval_graph.markers == engine_markers
    assert buttons[3].text() == "Nc6\N{BLACK STAR}" and buttons[3].icon().isNull()
    assert view.accuracy_table.values[Phase.OVERALL][0].text() == before


def test_each_game_starts_without_a_book(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    with_players(store, ME)
    cache_games(tmp_path, [game(0), game(1, white=False)])
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path, openings=(RUY, CARO))
    page.games_list.table.cellClicked.emit(1, 1)  # g00: Me as White
    view = page.game_view
    view.choose_book(RUY)
    assert view.book is RUY
    view.back_button.click()
    page.games_list.table.cellClicked.emit(0, 1)  # g01: Me as Black
    assert view.book is None and view.book_box.currentIndex() == 0
    assert [view.book_box.itemText(i) for i in range(1, view.book_box.count())] == ["Caro-Kann"]
    view.choose_book(CARO)  # 1. e4 is the line's, 1… e5 is not
    assert view.book_plies == 1
    view.go_to(2)  # the player's 1… e5 left it: 1… c6 in brown
    from chess_trainer.ui.annotations import AnnotationColor

    assert (chesscore.C7, chesscore.C6, AnnotationColor.BROWN) in view.board.fixed_arrows()


def test_the_game_opens_in_the_analysis_board(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path
) -> None:
    page, view = open_first_game(qtbot, store, tmp_path)
    view.go_to(3)
    with qtbot.waitSignal(page.analysis_requested, timeout=1000) as blocker:
        view.analysis_button.click()
    opened = blocker.args[0]
    assert isinstance(opened, Opened)
    board = opened.game.board()
    assert [board.san_and_push(m) for m in opened.game.mainline_moves()] == list(GAME_MOVES)
    assert opened.node == (0, 0, 0) and opened.game.headers["White"] == "Me"


def test_report_view_knows_when_a_report_job_runs(
    qtbot: QtBot, store: SettingsStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Generate Puzzles (§13.16) waits while a report job or cache update runs."""
    page, _fetcher, _cache = make_page(qtbot, store, tmp_path, show=False)
    view = page.reports.report_view
    assert not view.report_busy()
    monkeypatch.setattr(type(page.new_report), "busy", property(lambda _self: True))
    assert view.report_busy()

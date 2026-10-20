"""The Player Evaluation sidebar page. See SPEC.md §8, §13.12.

Without players it shows onboarding: the add-player widget only. Otherwise a player menu at
the top left (platform badge + username; the players with their badges, then "Manage
players…", which opens the settings section) and the page's own navigation: Summary,
Reports, New report. The summary shows the selected player's profile (DESIGN §10): who,
ratings, best ratings and win/draw/loss per time class, "—" where the platform does not say.
It comes from the profile cache with its update time; Refresh fetches it again in a worker
thread through the HTTP client (§13.7). Below the table, the *Downloaded games* card of the
New report view (which owns its logic), then the list of the downloaded games; clicking one
shows it on the analysis board (`GameView`) in place of the page until its back link. A
missing or invalid User-Agent username or email (Settings > General, §13.7) blocks the page
with its own message and Open settings, and disables Refresh until the settings are fixed.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable, Sequence

from PySide6.QtCore import QSize, Qt, Signal, Slot
from PySide6.QtGui import QAction, QShowEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from chess_trainer.i18n import tr, tr_key
from chess_trainer.openings import Opening
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.player_eval.adapters.base import AccountError, TimeClassStats
from chess_trainer.player_eval.cache.game_store import GameHead
from chess_trainer.player_eval.http import (
    FetchContext,
    NetworkError,
    UserAgentError,
)
from chess_trainer.player_eval.live_eval import LiveEvaluations
from chess_trainer.player_eval.models import Account, TimeClass
from chess_trainer.player_eval.profiles import CachedProfile
from chess_trainer.player_eval.services import PlayerEvalServices
from chess_trainer.settings import Settings
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import platform_icon
from chess_trainer.ui.pieces import scan_renderable
from chess_trainer.ui.player_eval.add_player import AddPlayerWidget, platform_name
from chess_trainer.ui.player_eval.consent import AskConsent
from chess_trainer.ui.player_eval.fetch_worker import FetchTask
from chess_trainer.ui.player_eval.game_view import GameView
from chess_trainer.ui.player_eval.games_list import GamesListView
from chess_trainer.ui.player_eval.labels import (
    BLOCKED_STYLE,
    TIME_CLASS_KEYS,
    WARNING,
    BlockedPanel,
    error_reason,
    format_instant_day,
    format_number,
    format_rating,
    format_updated,
)
from chess_trainer.ui.player_eval.new_report import Confirm, NewReportView
from chess_trainer.ui.player_eval.players import PlayerRegistry
from chess_trainer.ui.player_eval.reports import ReportsView
from chess_trainer.ui.sound import SoundService

_log = logging.getLogger(__name__)

_STYLE = (
    f"""
#title {{ font-size: 22px; font-weight: 600; }}
#playerButton {{ font-size: 16px; font-weight: 600; padding: 6px 14px 6px 10px; }}
#playerMenu {{ padding: 6px 0; }}
#playerMenu::item {{ padding: 8px 28px 8px 24px; }}
#playerMenu::item:selected {{ background: palette(highlight); color: palette(highlighted-text); }}
#playerMenu::item:checked {{ font-weight: 600; }}
#playerMenu::icon {{ position: absolute; left: 12px; }}
#segment {{ padding: 6px 16px; border-radius: 0; }}
#segment[position="first"] {{ border-top-left-radius: 6px; border-bottom-left-radius: 6px; }}
#segment[position="last"] {{ border-top-right-radius: 6px; border-bottom-right-radius: 6px; }}
#statsCard {{ border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }}
#statHeader {{ font-weight: 600; }}
#busyBar {{ max-height: 6px; max-width: 160px; }}
#card {{ border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }}
#cardTitle {{ font-weight: 600; }}
#stageName {{ font-weight: 600; }}
#stageBar {{ max-height: 8px; }}
#warning {{ color: {WARNING}; }}
#sectionTitle {{ font-size: 15px; font-weight: 600; }}
#subTitle {{ font-weight: 600; }}
#caption {{ font-style: italic; }}
#banner {{ color: {WARNING}; font-weight: 600; }}
#insufficient {{ color: palette(placeholder-text); font-style: italic; }}
"""
    + BLOCKED_STYLE
)

COLUMNS = (
    ("rating", tr_key("player_eval.summary.rating")),
    ("best", tr_key("player_eval.summary.best")),
    ("games", tr_key("player_eval.summary.games")),
    ("wins", tr_key("player_eval.summary.wins")),
    ("draws", tr_key("player_eval.summary.draws")),
    ("losses", tr_key("player_eval.summary.losses")),
)
BADGE_SIZE = 20
BADGE_GAP = 8
"""Blank pixels between the player button's platform badge and the username."""
MENU_GAP = 8
"""Pixels of blank space between the players and "Manage players…" in the menu."""
TOTALLED = ("games", "wins", "draws", "losses")
RATINGS = ("rating", "best")
"""Shown without thousands separators."""


class Section:
    """The page's own navigation."""

    SUMMARY = 0
    REPORTS = 1
    NEW_REPORT = 2


SECTION_KEYS = (
    tr_key("player_eval.page.summary"),
    tr_key("player_eval.page.reports"),
    tr_key("player_eval.page.new_report"),
)


def _label(name: str = "", *, wrap: bool = False) -> QLabel:
    label = QLabel()
    if name:
        label.setObjectName(name)
    label.setWordWrap(wrap)
    return label


# --- the player menu ---------------------------------------------------------------------


class PlayerMenuButton(QToolButton):
    """The selected player (badge + username); its menu lists every player, then, after a
    small gap, a "Manage players…" row."""

    player_chosen = Signal(object)
    """An `Account`."""
    manage_requested = Signal()

    def __init__(self, shown: Callable[[str], str] = str, parent: QWidget | None = None) -> None:
        """`shown` turns a username into the text shown (streamer mode, §13.3)."""
        super().__init__(parent)
        self._shown = shown
        self.setObjectName("playerButton")
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._menu = QMenu(self)
        self._menu.setObjectName("playerMenu")
        self.setMenu(self._menu)
        self.manage_action: QAction | None = None
        """Rebuilt with the menu: clearing the menu deletes it."""
        self._players: tuple[Account, ...] = ()
        self._selected: Account | None = None

    def set_players(self, players: tuple[Account, ...], selected: Account | None) -> None:
        self._players, self._selected = players, selected
        self.retranslate()

    def retranslate(self) -> None:
        self.setAccessibleName(tr("player_eval.page.choose_player"))
        selected = self._selected
        if selected is not None:
            self.setText(self._shown(selected.username))
            self.setIcon(platform_icon(selected.platform.value, BADGE_SIZE, BADGE_GAP))
            self.setIconSize(QSize(BADGE_SIZE + BADGE_GAP, BADGE_SIZE))
            self.setToolTip(
                tr(
                    "player_eval.players.row_tip",
                    name=self._shown(selected.username),
                    platform=platform_name(selected.platform),
                )
            )
        self._menu.clear()
        for player in self._players:
            action = self._menu.addAction(
                platform_icon(player.platform.value), self._shown(player.username)
            )
            action.setToolTip(platform_name(player.platform))
            action.setCheckable(True)
            action.setChecked(selected is not None and player.key == selected.key)
            action.triggered.connect(lambda _checked=False, p=player: self.player_chosen.emit(p))
        gap = QWidget()
        gap.setFixedHeight(MENU_GAP)
        gap_action = QWidgetAction(self._menu)
        gap_action.setDefaultWidget(gap)
        gap_action.setEnabled(False)
        self._menu.addAction(gap_action)
        self.manage_action = self._menu.addAction(tr("player_eval.page.manage"))
        self.manage_action.triggered.connect(self.manage_requested)

    def menu_players(self) -> list[str]:
        """The usernames the menu lists (tests)."""
        return [a.text() for a in self._menu.actions() if a.isCheckable()]


# --- the summary ---------------------------------------------------------------------------


class SummaryView(QWidget):
    """One player's profile, its update time, Refresh, the blocked state, and below them
    the cards the page hands it (`add_card`)."""

    refresh_requested = Signal()
    settings_requested = Signal()

    def __init__(
        self,
        shown: Callable[[str], str] = str,
        shown_real_name: Callable[[str], str] = str,
        parent: QWidget | None = None,
    ) -> None:
        """`shown` and `shown_real_name` turn a username and a real name into the text shown
        (streamer mode, §13.3)."""
        super().__init__(parent)
        self._shown = shown
        self._shown_real_name = shown_real_name
        self._texts = Texts()
        self._profile: CachedProfile | None = None
        self._message: tuple[str, dict[str, object]] | None = None
        self._blocked: UserAgentError | None = None
        self._busy = False

        self.name_label = _label("title")
        self.details_label = _label("muted", wrap=True)
        self.refresh_button = QPushButton()
        self._texts.bind(self.refresh_button.setText, "player_eval.summary.refresh")
        self.refresh_button.setAutoDefault(False)
        self.refresh_button.clicked.connect(self.refresh_requested)
        self.updated_label = _label("muted")
        self.busy_bar = QProgressBar()
        self.busy_bar.setObjectName("busyBar")
        self.busy_bar.setRange(0, 0)
        self.busy_bar.setTextVisible(False)
        self.message_label = _label("problems", wrap=True)
        status = QHBoxLayout()
        status.addWidget(self.refresh_button)
        status.addWidget(self.updated_label)
        status.addWidget(self.busy_bar)
        status.addStretch(1)

        self.blocked_panel = BlockedPanel()
        self.blocked_panel.settings_requested.connect(self.settings_requested)
        self.blocked_title = self.blocked_panel.title
        self.blocked_text = self.blocked_panel.text
        self.settings_button = self.blocked_panel.settings_button

        self.stats_card = QFrame()
        self.stats_card.setObjectName("statsCard")
        self.grid = QGridLayout(self.stats_card)
        self.grid.setContentsMargins(16, 12, 16, 12)
        self.grid.setHorizontalSpacing(24)
        self.grid.setVerticalSpacing(8)
        self.cells: dict[tuple[str, str], QLabel] = {}
        self._build_grid()

        layout = self._layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(self.name_label)
        layout.addWidget(self.details_label)
        layout.addLayout(status)
        layout.addWidget(self.message_label)
        layout.addWidget(self.blocked_panel)
        layout.addWidget(self.stats_card)
        layout.addStretch(1)
        self.show_state()

    def _build_grid(self) -> None:
        headers = [("time_class", tr_key("player_eval.summary.time_class")), *COLUMNS]
        for column, (_name, key) in enumerate(headers):
            header = _label("statHeader")
            self._texts.bind(header.setText, key)
            self.grid.addWidget(header, 0, column)
        rows = [(tc.value, TIME_CLASS_KEYS[tc]) for tc in TimeClass]
        rows.append(("total", tr_key("player_eval.summary.total")))
        for row, (name, key) in enumerate(rows, start=1):
            title = _label()
            self._texts.bind(title.setText, key)
            self.grid.addWidget(title, row, 0)
            for column, (field, _key) in enumerate(COLUMNS, start=1):
                cell = _label()
                cell.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.grid.addWidget(cell, row, column)
                self.cells[(name, field)] = cell

    def add_card(self, card: QWidget) -> None:
        """Show `card` below the table and the cards added before it."""
        self._layout.insertWidget(self._layout.count() - 1, card)  # before the stretch

    # state

    def set_profile(self, account: Account, profile: CachedProfile | None) -> None:
        self._account = account
        self._profile = profile
        self.show_state()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.show_state()

    def set_message(self, key: str | None, **params: object) -> None:
        self._message = None if key is None else (key, params)
        self.show_state()

    def set_blocked(self, error: UserAgentError | None) -> None:
        self._blocked = error
        self.show_state()

    @property
    def blocked(self) -> bool:
        return self._blocked is not None

    def retranslate(self) -> None:
        self._texts.apply()
        self.show_state()

    def cell(self, row: str, field: str) -> str:
        """A cell's text (tests): `row` a time class value or "total"."""
        return self.cells[(row, field)].text()

    def show_state(self) -> None:
        account = getattr(self, "_account", None)
        profile = self._profile
        stats = profile.stats if profile is not None else None
        self.name_label.setText(self._shown(account.username) if account is not None else "")
        details = []
        if account is not None:
            details.append(platform_name(account.platform))
        if stats is not None:
            assert profile is not None
            offset = profile.fetched_at.utc_offset_s  # the user's offset when it was fetched
            if stats.real_name:
                details.append(self._shown_real_name(stats.real_name))
            if stats.country:
                details.append(tr("player_eval.summary.country", country=stats.country))
            if stats.joined_ms is not None:
                joined = format_instant_day(stats.joined_ms, offset)
                details.append(tr("player_eval.summary.joined", date=joined))
            if stats.last_online_ms is not None:
                seen = format_instant_day(stats.last_online_ms, offset)
                details.append(tr("player_eval.summary.last_online", date=seen))
        self.details_label.setText(" · ".join(details))

        blocked = self._blocked
        self.blocked_panel.set_error(blocked)
        self.stats_card.setVisible(blocked is None)
        self.busy_bar.setVisible(self._busy and blocked is None)
        self.refresh_button.setEnabled(blocked is None and not self._busy and account is not None)
        if profile is not None:
            self.updated_label.setText(format_updated(profile.fetched_at))
        elif self._busy:
            self.updated_label.setText(tr("player_eval.summary.loading"))
        else:
            self.updated_label.setText(tr("player_eval.summary.never"))
        self.updated_label.setVisible(blocked is None)
        message = self._message
        self.message_label.setVisible(message is not None and blocked is None)
        if message is not None:
            self.message_label.setText(tr(message[0], **message[1]))

        for tc in TimeClass:
            values = stats.per_class.get(tc) if stats is not None else None
            for field, _key in COLUMNS:
                value = getattr(values, field) if values is not None else None
                text = format_rating(value) if field in RATINGS else format_number(value)
                self.cells[(tc.value, field)].setText(text)
        totals = _totals(stats.per_class.values() if stats is not None else ())
        for field, _key in COLUMNS:
            self.cells[("total", field)].setText(format_number(totals.get(field)))


def _totals(rows: Iterable[TimeClassStats]) -> dict[str, int]:
    """Sums of the known games and results over the time classes (no rating total)."""
    totals: dict[str, int] = {}
    for stats in rows:
        for field in TOTALLED:
            value = getattr(stats, field)
            if value is not None:
                totals[field] = totals.get(field, 0) + value
    return totals


# --- the page ------------------------------------------------------------------------------


class PlayerEvalPage(QWidget):
    manage_players_requested = Signal()
    """"Manage players…" was chosen: open the settings' player section."""
    user_agent_settings_requested = Signal()
    """Open settings on the blocked panel: open the settings' User Agent section."""
    analysis_requested = Signal(object)
    """The analysis board's "Open in analysis board" (an `Opened`, §15.6)."""

    ONBOARDING, MAIN, GAME = 0, 1, 2

    def __init__(
        self,
        players: PlayerRegistry,
        services: PlayerEvalServices,
        *,
        ask_consent: AskConsent | None = None,
        confirm: Confirm | None = None,
        sounds: SoundService | None = None,
        piece_sets: PieceSetScan | None = None,
        openings: Callable[[], Sequence[Opening]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """`ask_consent` and `confirm` replace the consent popup and the clear-cache
        confirmation (tests). `sounds` and `piece_sets` are the analysis board's (default:
        silent, the bundled sets); `openings` scans the user's openings for its book (none
        without it)."""
        super().__init__(parent)
        self._players = players
        self._services = services
        self._profiles = services.profiles
        self._fetch_profile = services.fetch_profile
        self._clock = services.clock
        self._check_user_agent = services.check_user_agent
        self._selected: Account | None = None
        self._task: FetchTask | None = None
        self._task_account: Account | None = None
        self._selection_stale = False
        """The selected player's data was not shown because the page was hidden: it is read
        when the page is shown (startup does not wait for the player's cached games)."""
        self._texts = Texts()

        # onboarding
        onboarding = QWidget()
        title = _label("title")
        self._texts.bind(title.setText, "player_eval.page.onboarding_title")
        text = _label("muted", wrap=True)
        self._texts.bind(text.setText, "player_eval.page.onboarding_text")
        self.add_widget = AddPlayerWidget(players, services.validate)
        onboarding_layout = QVBoxLayout(onboarding)
        onboarding_layout.setContentsMargins(24, 24, 24, 24)
        onboarding_layout.setSpacing(12)
        onboarding_layout.addWidget(title)
        onboarding_layout.addWidget(text)
        onboarding_layout.addWidget(self.add_widget)
        onboarding_layout.addStretch(1)

        # main: player menu, navigation, sections
        self.player_button = PlayerMenuButton(players.shown)
        self.player_button.player_chosen.connect(self.select_player)
        self.player_button.manage_requested.connect(self.manage_players_requested)
        self.section_group = QButtonGroup(self)
        self.section_buttons: list[QPushButton] = []
        nav = QHBoxLayout()
        nav.setSpacing(0)
        for index, key in enumerate(SECTION_KEYS):
            button = QPushButton()
            self._texts.bind(button.setText, key)
            button.setObjectName("segment")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAutoDefault(False)
            if index == 0:
                button.setProperty("position", "first")
            elif index == len(SECTION_KEYS) - 1:
                button.setProperty("position", "last")
            self.section_group.addButton(button, index)
            self.section_buttons.append(button)
            nav.addWidget(button)
            button.clicked.connect(lambda _checked=False, i=index: self.show_section(i))
        header = QHBoxLayout()
        header.addWidget(self.player_button)
        header.addStretch(1)
        header.addLayout(nav)

        self.summary = SummaryView(players.shown, players.shown_real_name)
        self.summary.refresh_requested.connect(self.refresh)
        self.summary.settings_requested.connect(self.user_agent_settings_requested)
        self.reports = ReportsView(services, confirm=confirm)
        self.new_report = NewReportView(services, ask_consent=ask_consent, confirm=confirm)
        self.reports.report_view.report_busy = lambda: self.new_report.busy
        self.new_report.report_created.connect(self._on_report_created)
        self.new_report.cache_changed.connect(self._on_cache_changed)
        self.new_report.settings_requested.connect(self.user_agent_settings_requested)
        self.summary.add_card(self.new_report.cache_card)
        self.games_list = GamesListView(
            services.games, services.clock, players.shown, players.shown_opponent
        )
        self.games_list.game_chosen.connect(self.open_game)
        self.summary.add_card(self.games_list)
        self.sections = QStackedWidget()
        for view in (self.summary, self.reports, self.new_report):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(view)
            self.sections.addWidget(scroll)

        main = QWidget()
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(24, 20, 24, 24)
        main_layout.setSpacing(16)
        main_layout.addLayout(header)
        main_layout.addWidget(self.sections, 1)

        self.evaluations = LiveEvaluations(services.open_analyses, services.engine_factory)
        """The analysis board's warm engines and position cache, kept for the page's life."""
        self.game_view = GameView(
            services.settings,
            sounds or SoundService(lambda: services.settings.current),
            piece_sets or scan_renderable(None),
            services.clock,
            players.shown,
            players.shown_opponent,
            self.evaluations,
            openings,
        )
        self.game_view.back_requested.connect(self.close_game)
        self.game_view.analysis_requested.connect(self.analysis_requested)

        self.stack = QStackedWidget()
        self.stack.addWidget(onboarding)
        self.stack.addWidget(main)
        self.stack.addWidget(self.game_view)
        self.stack.currentChanged.connect(self._on_stack_changed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.stack)
        self.setStyleSheet(_STYLE)

        players.changed.connect(lambda _players: self.refresh_players())
        players.display_changed.connect(self._on_display_changed)
        self.show_section(Section.SUMMARY)
        self.refresh_players(fetch=False)
        unsubscribe = services.settings.subscribe(self._on_settings)
        self.destroyed.connect(lambda: unsubscribe())
        on_language_changed(self, self.retranslate)

    # --- state -----------------------------------------------------------------------------

    @property
    def selected(self) -> Account | None:
        return self._selected

    @property
    def onboarding(self) -> bool:
        return self.stack.currentIndex() == self.ONBOARDING

    @property
    def fetching(self) -> bool:
        return self._task is not None

    def retranslate(self) -> None:
        self._texts.apply()
        self.summary.retranslate()
        self._show_players()

    def _on_display_changed(self) -> None:
        """Streamer mode was switched: show every name again."""
        self.summary.show_state()
        self._show_players()
        self.reports.show_names_again()
        self.games_list.refresh()

    def show_section(self, section: int) -> None:
        self.section_buttons[section].setChecked(True)
        self.sections.setCurrentIndex(section)
        if section == Section.SUMMARY:
            self._refresh_cards()

    def _refresh_cards(self) -> None:
        """Read the cache again for the summary's cards (its "how long ago" moves on)."""
        self.new_report.refresh()
        self.games_list.refresh()

    def refresh_players(self, *, fetch: bool = True) -> None:
        """Follow the player list: onboarding without players, else the selected player (the
        default when the selection was removed)."""
        players = self._players.players
        if not players:
            self._selected = None
            self.stack.setCurrentIndex(self.ONBOARDING)
            self.reports.set_player(None)
            self.new_report.set_player(None)
            self.games_list.set_player(None)
            return
        if self.stack.currentIndex() == self.ONBOARDING:
            self.stack.setCurrentIndex(self.MAIN)
        if self._selected is None or all(p.key != self._selected.key for p in players):
            self._selected = players[0]
            self.stack.setCurrentIndex(self.MAIN)  # a game of a removed player: not any more
            self._show_selected(fetch=fetch)
        self._show_players()

    def _show_players(self) -> None:
        self.player_button.set_players(self._players.players, self._selected)

    def select_player(self, account: object) -> None:
        if not isinstance(account, Account) or account == self._selected:
            return
        self._selected = account
        self._show_players()
        self._show_selected(fetch=True)

    def _show_selected(self, *, fetch: bool) -> None:
        account = self._selected
        if account is None:
            return
        if not self.isVisible():
            self._selection_stale = True
            return
        self._selection_stale = False
        self.reports.set_player(account)
        self.new_report.set_player(account)
        self.games_list.set_player(account)
        profile = self._profiles.load(account)
        self.summary.set_message(None)
        self.summary.set_profile(account, profile)
        self.summary.set_busy(self._task_account == account)
        if profile is None and fetch and self.isVisible():
            self.refresh()

    # --- fetching --------------------------------------------------------------------------

    def _user_agent_ok(self) -> bool:
        """Build the User-Agent (no network); block the page if the settings cannot."""
        try:
            self._check_user_agent()
        except UserAgentError as exc:
            self.summary.set_blocked(exc)
            return False
        self.summary.set_blocked(None)
        return True

    def refresh(self) -> None:
        """Fetch the selected player's profile again (in a worker thread)."""
        account = self._selected
        if account is None or self.fetching or not self._user_agent_ok():
            return
        profiles, fetcher, clock = self._profiles, self._fetch_profile, self._clock

        def job(ctx: FetchContext) -> object:
            return profiles.fetch(fetcher, account, clock, ctx)

        task = FetchTask(job, self)
        # bound methods, not lambdas: those would run in the worker's thread
        task.worker.finished.connect(self._on_fetched)
        task.worker.error.connect(self._on_failed)
        task.worker.user_agent_error.connect(self._on_user_agent_error)
        task.done.connect(self._on_task_done)
        self._task, self._task_account = task, account
        self.summary.set_message(None)
        self.summary.set_busy(True)
        task.start()

    def check_again(self) -> None:
        """The User-Agent settings may have been fixed: unblock and load if they are."""
        selected = self._selected
        if self._user_agent_ok() and selected is not None and self._profiles.load(selected) is None:
            self.refresh()

    def _on_settings(self, _settings: Settings) -> None:
        """Settings were saved: the User-Agent's username and email may now be usable."""
        if self.summary.blocked:
            self.check_again()

    @Slot(object)
    def _on_fetched(self, profile: object) -> None:
        account = self._task_account
        if account is not None and account == self._selected and isinstance(profile, CachedProfile):
            self.summary.set_profile(account, profile)

    @Slot(str)
    def _on_user_agent_error(self, _message: str) -> None:
        self._user_agent_ok()  # shows why the User-Agent is unusable

    @Slot(object)
    def _on_failed(self, error: object) -> None:
        if not isinstance(error, NetworkError | AccountError):
            _log.warning("profile refresh failed: %r", error)
        account = self._task_account
        if account is None or account != self._selected:
            return
        has_data = self._profiles.load(account) is not None
        refresh_failed = tr_key("player_eval.summary.refresh_failed")
        key = refresh_failed if has_data else tr_key("player_eval.summary.load_failed")
        self.summary.set_message(key, reason=error_reason(error))

    @Slot()
    def _on_task_done(self) -> None:
        task, self._task, self._task_account = self._task, None, None
        if task is not None:
            task.deleteLater()
        self.summary.set_busy(False)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._selection_stale:
            self._show_selected(fetch=False)  # a missing profile is fetched just below
        if self._selected is not None:
            if self.summary.blocked:
                self._user_agent_ok()
            if self._profiles.load(self._selected) is None and not self.summary.blocked:
                self.refresh()
            if self.sections.currentIndex() == Section.SUMMARY:
                self._refresh_cards()

    @Slot(object)
    def _on_report_created(self, report_id: object) -> None:
        """A new report was saved: show it in Reports."""
        if isinstance(report_id, uuid.UUID):
            self.reports.show_report(report_id)
            self.show_section(Section.REPORTS)

    # --- the analysis board ----------------------------------------------------------------

    @property
    def viewing_game(self) -> bool:
        return self.stack.currentIndex() == self.GAME

    def open_game(self, head: object) -> None:
        """Show the listed game `head` on the analysis board."""
        account = self._selected
        if account is None or not isinstance(head, GameHead):
            return
        game = self._services.games.game(account, head.end_time, head.id)
        if game is None:  # cleared or damaged since the list was read
            self.games_list.show_missing()
            return
        self.game_view.show_game(game, account)
        self.stack.setCurrentIndex(self.GAME)

    def close_game(self) -> None:
        """Back from the analysis board to the summary."""
        if self.viewing_game:
            self.stack.setCurrentIndex(self.MAIN)
            self.show_section(Section.SUMMARY)

    @Slot(int)
    def _on_stack_changed(self, index: int) -> None:
        if index != self.GAME:
            self.game_view.stop_evaluation()  # what it searched stays cached

    @Slot()
    def _on_cache_changed(self) -> None:
        self.games_list.refresh()

    def set_piece_sets(self, piece_sets: PieceSetScan) -> None:
        """Use a fresh scan of the installed piece sets (e.g. one was just added)."""
        self.game_view.set_piece_sets(piece_sets)

    def shutdown(self) -> None:
        """Stop a running fetch, report or cache update (closing the window)."""
        if self._task is not None:
            self._task.shutdown()
        self.new_report.shutdown()
        self.reports.shutdown()
        self.add_widget.shutdown()
        self.game_view.shutdown()
        self.evaluations.close()

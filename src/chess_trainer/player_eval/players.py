"""The player list beyond its storage: watching it, validating new players, removing a
player's data. See SPEC.md §13.3.

The window imports this module at startup (the names it shows); the network, the platform
adapters and the game cache are imported only when a player is validated or removed.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from chess_trainer.player_eval.models import Account, Platform
from chess_trainer.player_eval.report_schema import MetaJson, PlayerJson, ReportJson
from chess_trainer.player_eval.storage import (
    delete_report,
    list_reports,
    players_from_settings,
)
from chess_trainer.settings import AppPaths, Settings, SettingsStore

if TYPE_CHECKING:
    from chess_trainer.player_eval.http import FetchContext, HttpClient

_log = logging.getLogger(__name__)

type Validator = Callable[[Platform, str, FetchContext], Account]
"""`(platform, username, ctx) -> account`; raises `AccountError` or a network error."""


def make_validator(client: HttpClient) -> Validator:
    """Validation through the platform's profile endpoint (§13.8), sharing one HTTP client."""
    from chess_trainer.player_eval.adapters import adapter_for

    def validate(platform: Platform, username: str, ctx: FetchContext) -> Account:
        return adapter_for(platform, client).validate_account(username, ctx)

    return validate


MASK_LENGTH = 10
"""Streamer mode's shown username and real name: always this many characters (§13.3)."""
MASK_KEPT = 2
"""The username's first characters streamer mode keeps."""


def mask_username(username: str) -> str:
    """The first `MASK_KEPT` characters, then asterisks up to `MASK_LENGTH`."""
    kept = username[:MASK_KEPT]
    return kept + "*" * (MASK_LENGTH - len(kept))


def shown_username(settings: Settings, username: str) -> str:
    """`username` as the screen shows it: masked in streamer mode."""
    return mask_username(username) if settings.streamer_mode else username


def shown_opponent(settings: Settings, username: str) -> str:
    """An opponent's username as the screen shows it: all asterisks in streamer mode."""
    return "*" * MASK_LENGTH if settings.streamer_mode else username


def shown_real_name(settings: Settings, name: str) -> str:
    """A profile's real name as the screen shows it: all asterisks in streamer mode."""
    return "*" * MASK_LENGTH if settings.streamer_mode else name


def shown_report(settings: Settings, report: ReportJson) -> ReportJson:
    """`report` as the report view and its PDF show it: the player's name masked in streamer
    mode (a shallow copy; `report` is unchanged)."""
    if not settings.streamer_mode:
        return report
    meta = report["meta"]
    player: PlayerJson = {**meta["player"], "name": mask_username(meta["player"]["name"])}
    shown_meta: MetaJson = {**meta, "player": player}
    return {**report, "meta": shown_meta}


def watch_streamer_mode(
    store: SettingsStore, callback: Callable[[bool], None]
) -> Callable[[], None]:
    """Call `callback(on)` whenever the saved streamer mode changes; returns a function that
    stops watching."""
    last = store.current.streamer_mode

    def on_saved(settings: Settings) -> None:
        nonlocal last
        if settings.streamer_mode != last:
            last = settings.streamer_mode
            callback(last)

    return store.subscribe(on_saved)


def find_player(players: tuple[Account, ...], platform: Platform, username: str) -> Account | None:
    """The listed account with this username (case-insensitive) on `platform`, if any."""
    name = username.strip().casefold()
    return next(
        (p for p in players if p.platform is platform and p.username.casefold() == name), None
    )


def watch_players(
    store: SettingsStore, callback: Callable[[tuple[Account, ...]], None]
) -> Callable[[], None]:
    """Call `callback(players)` whenever the saved player list changes (not on other setting
    changes); returns a function that stops watching."""
    last = players_from_settings(store.current)

    def on_saved(settings: Settings) -> None:
        nonlocal last
        players = players_from_settings(settings)
        if players != last:
            last = players
            callback(players)

    return store.subscribe(on_saved)


@dataclass(frozen=True, slots=True)
class DeletedData:
    games: bool
    """Whether cached games existed and were deleted."""
    reports: int


def delete_player_data(paths: AppPaths, account: Account) -> DeletedData:
    """Delete the account's cached games, coverage and profile and its saved reports (§13.3, "also
    delete cached games and reports?"). Engine analyses are shared by game id and stay
    (a rebuildable cache). Problem files are left alone."""
    from chess_trainer.player_eval.cache.game_store import GameStore
    from chess_trainer.player_eval.profiles import ProfileCache

    store = GameStore.for_paths(paths)
    had_games = bool(store.months(account)) or not store.coverage(account).empty
    store.clear(account)
    ProfileCache.for_paths(paths).delete(account)
    deleted = 0
    for entry in list_reports(paths).reports:
        player = entry.report["meta"]["player"]
        ours = player["platform"] == account.platform.value and player["id"] == account.platform_id
        if ours and delete_report(paths, entry.report_id):
            deleted += 1
    _log.info("deleted the data of %s %s (%d reports)", account.platform, account.username, deleted)
    return DeletedData(had_games, deleted)

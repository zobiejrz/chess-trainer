import uuid
from pathlib import Path
from typing import Any

from chess_trainer.player_eval.cache.game_store import GameStore
from chess_trainer.player_eval.http import HttpClient, UserAgentSource
from chess_trainer.player_eval.models import Account, Platform
from chess_trainer.player_eval.players import (
    delete_player_data,
    find_player,
    make_validator,
    mask_username,
    shown_opponent,
    shown_real_name,
    shown_report,
    shown_username,
    watch_players,
    watch_streamer_mode,
)
from chess_trainer.player_eval.storage import (
    list_reports,
    save_report,
    settings_with_players,
)
from chess_trainer.settings import AppPaths, Settings, SettingsStore

ME = Account(Platform.LICHESS, "Me", "me")
YOU = Account(Platform.CHESS_COM, "You", "42")


def test_find_player() -> None:
    players = (ME, YOU)
    assert find_player(players, Platform.LICHESS, " ME ") == ME
    assert find_player(players, Platform.CHESS_COM, "me") is None


def test_watch_players_reports_only_player_changes() -> None:
    store = SettingsStore(None)
    seen: list[tuple[Account, ...]] = []
    stop = watch_players(store, seen.append)
    store.update(extra=settings_with_players(store.current, [ME]).extra)
    store.update(animation_ms=0)
    store.update(extra=settings_with_players(store.current, [ME, YOU]).extra)
    store.update(extra=settings_with_players(store.current, [ME, YOU]).extra)  # unchanged
    stop()
    store.update(extra=settings_with_players(store.current, []).extra)
    assert seen == [(ME,), (ME, YOU)]


def _report(account: Account) -> dict[str, object]:
    return {
        "schema_version": 1,
        "algorithm_version": 1,
        "meta": {
            "player": {
                "platform": account.platform.value,
                "id": account.platform_id,
                "name": account.username,
            },
            "time_class": "blitz",
            "rated_only": True,
            "criteria": {"kind": "last_games", "n": 10},
            "requested_games": 10,
            "actual_games": 0,
            "date_range": None,
            "generated_at_ms": 1,
            "utc_offset_s": 0,
            "engine": None,
            "cache_age_ms": None,
            "excluded": {},
        },
        "games": [],
        "sections": {},
        "warnings": [],
    }


def test_delete_player_data(tmp_path: Path) -> None:
    paths = AppPaths.under(tmp_path)
    store = GameStore.for_paths(paths)
    for account in (ME, YOU):
        store.record_fetch(account, [], from_ms=0, to_ms=1000)
    mine = save_report(paths, _report(ME))  # type: ignore[arg-type]
    theirs = save_report(paths, _report(YOU))  # type: ignore[arg-type]
    deleted = delete_player_data(paths, ME)
    assert deleted.games and deleted.reports == 1
    assert store.coverage(ME).empty and not store.coverage(YOU).empty
    assert [e.report_id for e in list_reports(paths).reports] == [theirs]
    assert mine != theirs and isinstance(mine, uuid.UUID)
    assert delete_player_data(paths, ME).reports == 0


def test_make_validator_needs_no_network_to_build() -> None:
    assert callable(make_validator(HttpClient(UserAgentSource(Settings))))


def test_mask_username_keeps_two_characters_in_ten() -> None:
    assert mask_username("MagnusCarlsen") == "Ma********"
    assert mask_username("Me") == "Me********"
    assert mask_username("x") == "x*********"
    assert all(len(mask_username(name)) == 10 for name in ("x", "Me", "abcdefghijkl"))


def test_shown_names_follow_streamer_mode() -> None:
    off, on = Settings(), Settings(streamer_mode=True)
    assert shown_username(off, "Hikaru") == "Hikaru"
    assert shown_username(on, "Hikaru") == "Hi********"
    assert shown_real_name(off, "Hikaru Nakamura") == "Hikaru Nakamura"
    assert shown_real_name(on, "Hikaru Nakamura") == "**********"
    assert shown_opponent(off, "Magnus") == "Magnus"
    assert shown_opponent(on, "Magnus") == "**********"


def test_shown_report_masks_a_copy() -> None:
    report: Any = {"meta": {"player": {"platform": "lichess", "name": "Hikaru", "id": "h"}}, "x": 1}
    assert shown_report(Settings(), report) is report
    shown: Any = shown_report(Settings(streamer_mode=True), report)
    assert shown["meta"]["player"] == {"platform": "lichess", "name": "Hi********", "id": "h"}
    assert shown["x"] == 1
    assert report["meta"]["player"]["name"] == "Hikaru"


def test_watch_streamer_mode_reports_only_its_changes() -> None:
    store = SettingsStore(None)
    seen: list[bool] = []
    stop = watch_streamer_mode(store, seen.append)
    store.update(sound_enabled=False)
    store.update(streamer_mode=True)
    store.update(streamer_mode=True)
    store.update(streamer_mode=False)
    stop()
    store.update(streamer_mode=True)
    assert seen == [True, False]

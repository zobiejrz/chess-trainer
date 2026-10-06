import uuid
from pathlib import Path

from chess_puzzle_trainer.player_eval.cache.game_store import GameStore
from chess_puzzle_trainer.player_eval.models import Account, Platform
from chess_puzzle_trainer.player_eval.players import (
    delete_player_data,
    find_player,
    make_validator,
    watch_players,
)
from chess_puzzle_trainer.player_eval.storage import (
    list_reports,
    save_report,
    settings_with_players,
)
from chess_puzzle_trainer.settings import AppPaths, SettingsStore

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


def test_make_validator_needs_no_network_to_build(tmp_path: Path) -> None:
    assert callable(make_validator(AppPaths.under(tmp_path)))

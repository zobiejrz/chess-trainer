import json
import logging
from pathlib import Path

import pytest

from chess_puzzle_trainer import APP_ID
from chess_puzzle_trainer.player_eval.models import Account, Platform
from chess_puzzle_trainer.player_eval.storage import players_from_settings, settings_with_players
from chess_puzzle_trainer.settings import (
    AppPaths,
    Settings,
    SettingsStore,
    load_settings,
    settings_from_json,
)

ALICE = Account(Platform.CHESS_COM, "Alice", "1001")
BOB = Account(Platform.LICHESS, "Bob", "bob")


def test_no_players_by_default() -> None:
    assert players_from_settings(Settings()) == ()


def test_players_round_trip_through_the_settings_file(tmp_path: Path) -> None:
    paths = AppPaths.under(tmp_path)
    store = SettingsStore(paths.settings_file)
    store.update(extra=settings_with_players(store.current, [BOB, ALICE]).extra)
    data = json.loads(paths.settings_file.read_text(encoding="utf-8"))
    assert data["player_eval"]["players"] == [
        {"platform": "lichess", "username": "Bob", "platform_id": "bob"},
        {"platform": "chess.com", "username": "Alice", "platform_id": "1001"},
    ]
    assert players_from_settings(load_settings(paths.settings_file)) == (BOB, ALICE)  # order kept


def test_other_player_eval_keys_are_kept() -> None:
    settings = settings_from_json({"player_eval": {"future": "kept"}, "window": {"x": 1}})
    updated = settings_with_players(settings, [ALICE])
    assert updated.extra["player_eval"] == {
        "future": "kept",
        "players": [{"platform": "chess.com", "username": "Alice", "platform_id": "1001"}],
    }
    assert updated.extra["window"] == {"x": 1}
    assert settings_with_players(updated, []).extra["player_eval"] == {
        "future": "kept",
        "players": [],
    }


def test_invalid_and_duplicate_entries_are_dropped(caplog: pytest.LogCaptureFixture) -> None:
    alice = {"platform": "chess.com", "username": "Alice", "platform_id": "1001"}
    settings = settings_from_json(
        {
            "player_eval": {
                "players": [
                    alice,
                    {"platform": "fics", "username": "x", "platform_id": "x"},
                    {"platform": "lichess", "username": "Bob"},
                    "bob",
                    {"platform": "chess.com", "username": "alice2", "platform_id": "1001"},
                    {"platform": "lichess", "username": "Bob", "platform_id": "bob"},
                ]
            }
        }
    )
    with caplog.at_level(logging.WARNING):
        assert players_from_settings(settings) == (ALICE, BOB)
    assert len(caplog.records) == 4


@pytest.mark.parametrize("section", [[], "players", {"players": {"a": 1}}])
def test_malformed_section_means_no_players(section: object) -> None:
    assert players_from_settings(settings_from_json({"player_eval": section})) == ()


def test_saving_duplicates_is_refused() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        settings_with_players(Settings(), [ALICE, Account(Platform.CHESS_COM, "a2", "1001")])


def test_paths(tmp_path: Path) -> None:
    paths = AppPaths.under(tmp_path)
    assert paths.player_eval_reports_dir == tmp_path / "data" / "player_eval" / "reports"
    assert paths.player_eval_cache_dir == tmp_path / "cache" / "player_eval"
    assert APP_ID in AppPaths.default().cache_dir.parts

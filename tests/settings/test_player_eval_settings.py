import json
import logging
from pathlib import Path

import pytest

from chess_trainer.settings import (
    DIALOG_FIELDS,
    RESET_FIELDS,
    DownloadPolicy,
    Settings,
    SettingsDraft,
    SettingsStore,
    load_settings,
    save_settings,
    settings_from_json,
    settings_to_json,
)


def test_defaults() -> None:
    settings = Settings()
    assert settings.player_eval_download is DownloadPolicy.ASK
    assert (settings.engine_path, settings.engine_count, settings.engine_threads) == (None, 0, 0)
    assert (settings.engine_depth, settings.engine_multipv) == (14, 3)


def test_nested_round_trip_keeps_players_and_unknown_keys(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    players = [{"platform": "lichess", "username": "Me", "platform_id": "me"}]
    path.write_text(
        json.dumps(
            {
                "player_eval": {
                    "players": players,
                    "download": "never",
                    "engine_path": "/opt/stockfish",
                    "engine_count": 3,
                    "engine_threads": 2,
                    "engine_depth": 20,
                    "future_key": [1, 2],
                },
                "piece_set": "cburnett",
            }
        ),
        encoding="utf-8",
    )
    settings = load_settings(path)
    assert settings.player_eval_download is DownloadPolicy.NEVER
    assert (
        settings.engine_path,
        settings.engine_count,
        settings.engine_threads,
        settings.engine_depth,
    ) == ("/opt/stockfish", 3, 2, 20)
    assert settings.extra["player_eval"] == {"players": players, "future_key": [1, 2]}
    save_settings(path, settings.replace(player_eval_download=DownloadPolicy.ALWAYS))
    saved = json.loads(path.read_text(encoding="utf-8"))["player_eval"]
    assert saved == {
        "players": players,
        "future_key": [1, 2],
        "download": "always",
        "engine_path": "/opt/stockfish",
        "engine_count": 3,
        "engine_threads": 2,
        "engine_depth": 20,
        "engine_multipv": 3,
    }
    assert "player_eval_download" not in json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("download", "sometimes"),
        ("download", 1),
        ("engine_path", ""),
        ("engine_path", 7),
        ("engine_count", -1),
        ("engine_count", 65),
        ("engine_threads", -1),
        ("engine_threads", 257),
        ("engine_depth", 0),
        ("engine_depth", 31),
        ("engine_depth", True),
        ("engine_multipv", 11),
    ],
)
def test_invalid_values_fall_back(
    key: str, value: object, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        settings = settings_from_json({"player_eval": {key: value}})
    assert settings == Settings()
    assert f"player_eval.{key}" in caplog.text


def test_a_non_object_player_eval_is_replaced_on_save() -> None:
    settings = settings_from_json({"player_eval": "nonsense"})
    assert settings_to_json(settings)["player_eval"] == {
        "download": "ask",
        "engine_path": None,
        "engine_count": 0,
        "engine_threads": 0,
        "engine_depth": 14,
        "engine_multipv": 3,
    }


def test_dialog_fields_go_through_the_draft() -> None:
    for name in (
        "player_eval_download",
        "engine_path",
        "engine_count",
        "engine_threads",
        "engine_depth",
    ):
        assert name in DIALOG_FIELDS and name in RESET_FIELDS
    store = SettingsStore(None)
    draft = SettingsDraft(store.current)
    draft.set(player_eval_download=DownloadPolicy.NEVER, engine_depth=18)
    assert draft.pending
    # the player list saved elsewhere meanwhile survives Apply
    store.update(
        extra={
            "player_eval": {
                "players": [{"platform": "lichess", "username": "A", "platform_id": "a"}]
            }
        }
    )
    draft.rebase(store.current)
    draft.apply(store)
    assert store.current.player_eval_download is DownloadPolicy.NEVER
    assert store.current.engine_depth == 18
    assert store.current.extra["player_eval"]["players"][0]["username"] == "A"  # type: ignore[index]

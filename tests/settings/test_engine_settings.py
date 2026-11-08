"""The `engines` and `endgames` settings and the move of `player_eval.engine_path` (SPEC.md §9.1,
docs/endgames/DESIGN.md §15)."""

import json
import logging
from pathlib import Path

import pytest

from chess_trainer.settings import (
    DEVICE_LOCAL_SETTINGS,
    DIALOG_FIELDS,
    RESET_FIELDS,
    SYNCED_SETTINGS,
    Settings,
    SettingsDraft,
    load_settings,
    save_settings,
    settings_from_json,
    settings_to_json,
    synced_settings,
    with_device_local,
)

ENGINES = {
    "stockfish_path": "/opt/sf",
    "maia_path": "/opt/maia/bin/maia3-uci",
    "syzygy_path": "/data/syzygy",
    "judge_threads": 4,
    "judge_hash_mb": 256,
    "judge_nodes": 300_000,
}


def test_defaults() -> None:
    settings = Settings()
    assert (settings.stockfish_path, settings.maia_path, settings.syzygy_path) == (None,) * 3
    assert (settings.judge_threads, settings.judge_hash_mb, settings.judge_nodes) == (
        2,
        64,
        150_000,
    )
    assert settings.endgame_threshold == 85
    assert settings_to_json(settings)["engines"] == {
        "stockfish_path": None,
        "maia_path": None,
        "syzygy_path": None,
        "judge_threads": 2,
        "judge_hash_mb": 64,
        "judge_nodes": 150_000,
    }
    assert settings_to_json(settings)["endgames"] == {"threshold": 85}


def test_round_trip_keeps_unknown_keys(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"engines": {**ENGINES, "later": 1}, "endgames": {"threshold": 70, "x": 2}}),
        encoding="utf-8",
    )
    settings = load_settings(path)
    assert settings.maia_path == ENGINES["maia_path"] and settings.judge_nodes == 300_000
    assert settings.endgame_threshold == 70
    save_settings(path, settings)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["engines"] == {"later": 1, **ENGINES}
    assert saved["endgames"] == {"x": 2, "threshold": 70}


def test_the_old_engine_path_is_read_and_moved(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"player_eval": {"engine_path": "/old/sf", "engine_depth": 18}}),
        encoding="utf-8",
    )
    settings = load_settings(path)
    assert settings.stockfish_path == "/old/sf" and settings.engine_depth == 18
    save_settings(path, settings)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["engines"]["stockfish_path"] == "/old/sf"
    assert "engine_path" not in saved["player_eval"]


def test_the_new_key_wins_over_the_old_one() -> None:
    data = {"player_eval": {"engine_path": "/old"}, "engines": {"stockfish_path": "/new"}}
    assert settings_from_json(data).stockfish_path == "/new"
    cleared = {"player_eval": {"engine_path": "/old"}, "engines": {"stockfish_path": None}}
    assert settings_from_json(cleared).stockfish_path is None  # present, not missing


@pytest.mark.parametrize(
    ("parent", "key", "value"),
    [
        ("engines", "stockfish_path", ""),
        ("engines", "maia_path", 7),
        ("engines", "syzygy_path", "x" * 4097),
        ("engines", "judge_threads", 0),
        ("engines", "judge_threads", 65),
        ("engines", "judge_hash_mb", 15),
        ("engines", "judge_hash_mb", 1025),
        ("engines", "judge_nodes", 9_999),
        ("engines", "judge_nodes", 5_000_001),
        ("engines", "judge_nodes", True),
        ("endgames", "threshold", 49),
        ("endgames", "threshold", 100),
        ("endgames", "threshold", 85.0),
        ("player_eval", "engine_path", ""),
    ],
)
def test_invalid_values_fall_back(
    parent: str, key: str, value: object, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        settings = settings_from_json({parent: {key: value}})
    assert settings == Settings()
    assert f"{parent}.{key}" in caplog.text


def test_a_non_object_engines_is_replaced_on_save() -> None:
    settings = settings_from_json({"engines": "nonsense", "endgames": [1]})
    data = settings_to_json(settings)
    assert data["engines"] == settings_to_json(Settings())["engines"]
    assert data["endgames"] == {"threshold": 85}


def test_engines_are_device_local_and_endgames_synced() -> None:
    assert "engines" in DEVICE_LOCAL_SETTINGS and "endgames" in SYNCED_SETTINGS
    document = settings_to_json(Settings(stockfish_path="/sf", endgame_threshold=75))
    synced = synced_settings(document)
    assert "engines" not in synced and synced["endgames"] == {"threshold": 75}
    local = {"engines": {"maia_path": "/here/maia"}, "player_eval": {"engine_path": "/x"}}
    restored = with_device_local(synced, local)
    assert restored["engines"] == {"maia_path": "/here/maia"}
    assert restored["player_eval"]["engine_path"] == "/x"  # type: ignore[index]


def test_the_dialog_edits_them_and_reset_keeps_the_paths() -> None:
    paths = {"stockfish_path", "maia_path", "syzygy_path"}
    budget = {"judge_threads", "judge_hash_mb", "judge_nodes", "endgame_threshold"}
    assert paths | budget <= set(DIALOG_FIELDS)
    assert budget <= set(RESET_FIELDS) and not paths & set(RESET_FIELDS)
    saved = Settings(stockfish_path="/sf", maia_path="/maia", syzygy_path="/tb", judge_nodes=50_000)
    draft = SettingsDraft(saved)
    draft.set(endgame_threshold=90)
    draft.reset()
    values = draft.values
    assert (values.stockfish_path, values.maia_path, values.syzygy_path) == ("/sf", "/maia", "/tb")
    assert values.judge_nodes == 150_000 and values.endgame_threshold == 85
    assert draft.changes() == {"judge_nodes": 150_000}

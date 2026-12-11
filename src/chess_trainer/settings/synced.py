"""Which settings move between devices: synced and device-local keys. See SPEC.md §9.1
(*Synced and device-local settings*) and §16.5.

The functions work on the settings file's JSON document as it is (unknown keys included), not on
`Settings`, so a save file carries keys this version does not model and never their defaults.
"""

from __future__ import annotations

from collections.abc import Mapping

from chess_trainer.settings.model import (
    AUTOPLAY,
    ENDGAMES,
    ENGINES,
    PLAYER_EVAL,
    TRANSFER,
    UPDATES,
)

DEVICE_LOCAL_SETTINGS = frozenset({"window", "language_picker_shown", TRANSFER, ENGINES, UPDATES})
"""Top-level keys that describe this computer: never written to a save file nor replaced from
one (§9.1)."""
DEVICE_LOCAL_PLAYER_EVAL_SETTINGS = frozenset({"engine_path", "engine_count", "engine_threads"})
"""Keys inside `player_eval` that are device-local (§9.1); `engine_path` is the former
`engines.stockfish_path`, still in files written before rated endgames."""
SYNCED_SETTINGS = frozenset(
    {
        "schema_version",
        "active_set_id",
        "piece_set",
        "board_theme",
        "custom_board_theme",
        "show_coordinates",
        "highlight_last_move",
        "show_legal_moves",
        "animation_ms",
        "setup_move_delay_ms",
        "opponent_reply_delay_ms",
        "wrong_move_display_ms",
        "premoves",
        AUTOPLAY,
        "auto_advance_delay_ms",
        "sound_enabled",
        "sound_volume",
        "rollover_hour",
        "app_theme",
        "language",
        "streamer_mode",
        PLAYER_EVAL,
        "analysis",
        ENDGAMES,
        "user_agent",
    }
)
"""The synced top-level keys this version writes (§9.1). Every key that is not device-local is
synced, unknown keys included; `player_eval` without its device-local keys."""


def synced_settings(document: object) -> dict[str, object]:
    """The synced part of a settings file's content (§9.1, §16.5): `{}` for one that is not an
    object; device-local keys dropped, unknown keys kept."""
    if not isinstance(document, Mapping):
        return {}
    synced = {k: v for k, v in document.items() if k not in DEVICE_LOCAL_SETTINGS}
    player_eval = synced.get(PLAYER_EVAL)
    if isinstance(player_eval, Mapping):
        synced[PLAYER_EVAL] = {
            k: v for k, v in player_eval.items() if k not in DEVICE_LOCAL_PLAYER_EVAL_SETTINGS
        }
    return synced


def with_device_local(synced: Mapping[str, object], local: object) -> dict[str, object]:
    """The settings file a restore writes (§9.1, §16.11 step 5): the `synced` settings of a save
    file with the device-local keys of `local`, this device's settings file's content."""
    document = synced_settings(synced)
    if not isinstance(local, Mapping):
        return document
    for key in sorted(DEVICE_LOCAL_SETTINGS):
        if key in local:
            document[key] = local[key]
    local_player_eval = local.get(PLAYER_EVAL)
    if isinstance(local_player_eval, Mapping):
        kept = {
            k: v for k, v in local_player_eval.items() if k in DEVICE_LOCAL_PLAYER_EVAL_SETTINGS
        }
        if kept:
            player_eval = document.get(PLAYER_EVAL)
            base = dict(player_eval) if isinstance(player_eval, Mapping) else {}
            document[PLAYER_EVAL] = {**base, **kept}
    return document

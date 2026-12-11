"""Settings file load/save and app data paths. See SPEC.md §4.1 and §9.1."""

from chess_trainer.settings.draft import DIALOG_FIELDS, RESET_FIELDS, SettingsDraft
from chess_trainer.settings.model import (
    MAX_DELAY_MS,
    MAX_USER_AGENT_FIELD_CHARS,
    SCHEMA_VERSION,
    SETTINGS_ENCODING,
    AppTheme,
    Autoplay,
    AutoplayKind,
    BoardColours,
    DownloadPolicy,
    Settings,
    SettingsStore,
    autoplay_field,
    load_settings,
    save_settings,
    settings_from_json,
    settings_to_json,
)
from chess_trainer.settings.paths import AppPaths
from chess_trainer.settings.presets import BOARD_PRESETS, BoardPreset, preset_for
from chess_trainer.settings.synced import (
    DEVICE_LOCAL_PLAYER_EVAL_SETTINGS,
    DEVICE_LOCAL_SETTINGS,
    SYNCED_SETTINGS,
    synced_settings,
    with_device_local,
)

__all__ = [
    "BOARD_PRESETS",
    "DEVICE_LOCAL_PLAYER_EVAL_SETTINGS",
    "DEVICE_LOCAL_SETTINGS",
    "DIALOG_FIELDS",
    "MAX_DELAY_MS",
    "MAX_USER_AGENT_FIELD_CHARS",
    "RESET_FIELDS",
    "SCHEMA_VERSION",
    "SETTINGS_ENCODING",
    "SYNCED_SETTINGS",
    "AppPaths",
    "AppTheme",
    "Autoplay",
    "AutoplayKind",
    "BoardColours",
    "BoardPreset",
    "DownloadPolicy",
    "Settings",
    "SettingsDraft",
    "SettingsStore",
    "autoplay_field",
    "load_settings",
    "preset_for",
    "save_settings",
    "settings_from_json",
    "settings_to_json",
    "synced_settings",
    "with_device_local",
]

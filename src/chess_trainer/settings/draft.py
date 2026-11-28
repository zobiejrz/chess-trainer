"""Pending settings-dialog edits: a draft over the saved settings. See SPEC.md §8, §9.1.

The settings dialog edits a `SettingsDraft`; nothing is saved until `apply`. The draft knows
which fields differ from the saved settings (`pending`), loads the defaults on `reset`, drops
its edits on `discard`, and follows changes saved elsewhere for every field it has not edited
(`rebase`). Board colours are either a preset or the user's custom pair; the custom pair is
remembered (`custom_board_theme`) while a preset is selected.
"""

from __future__ import annotations

from typing import Any

from chess_trainer.settings.model import BoardColours, Settings, SettingsStore
from chess_trainer.settings.presets import BoardPreset, preset_for

DIALOG_FIELDS = (
    "app_theme",
    "language",
    "board_theme",
    "custom_board_theme",
    "piece_set",
    "show_coordinates",
    "highlight_last_move",
    "show_legal_moves",
    "animation_ms",
    "setup_move_delay_ms",
    "opponent_reply_delay_ms",
    "premoves",
    "auto_advance",
    "auto_advance_delay_ms",
    "sound_enabled",
    "sound_volume",
    "streamer_mode",
    "player_eval_download",
    "stockfish_path",
    "maia_path",
    "syzygy_path",
    "engine_count",
    "engine_threads",
    "engine_depth",
    "judge_threads",
    "judge_hash_mb",
    "judge_nodes",
    "endgame_threshold",
    "user_agent_username",
    "user_agent_email",
    "transfer_folder",
    "transfer_export_on_quit",
    "update_check",
)
"""The settings the dialog edits (the player list acts at once, outside the draft, §13.3)."""
_KEPT_ON_RESET = (
    "language",
    "custom_board_theme",
    "user_agent_username",
    "user_agent_email",
    "transfer_folder",
    "transfer_export_on_quit",
    "stockfish_path",
    "maia_path",
    "syzygy_path",
    "update_check",
)
RESET_FIELDS = tuple(f for f in DIALOG_FIELDS if f not in _KEPT_ON_RESET)
"""What Reset restores: everything but the language, the remembered custom colours, the
User-Agent's username and email, the transfer folder settings, the engine paths and the
user's answer about update checks (§8, §18)."""


class SettingsDraft:
    """The dialog's values: the saved settings plus pending edits."""

    def __init__(self, saved: Settings) -> None:
        self._saved = saved
        self._values = saved
        self._custom = preset_for(saved.board_theme) is None

    @property
    def saved(self) -> Settings:
        return self._saved

    @property
    def values(self) -> Settings:
        """The settings as the dialog shows them (saved settings with the edits applied)."""
        return self._values

    @property
    def custom_selected(self) -> bool:
        """Whether the board uses the custom colours rather than a preset."""
        return self._custom

    @property
    def custom_colours(self) -> BoardColours:
        """The custom pair: the board's colours while custom is selected, else the remembered
        pair (or the current colours if none is remembered)."""
        values = self._values
        if self._custom:
            return values.board_theme
        return values.custom_board_theme or values.board_theme

    def changes(self) -> dict[str, Any]:
        """The edited fields and their new values."""
        return {
            name: getattr(self._values, name)
            for name in DIALOG_FIELDS
            if getattr(self._values, name) != getattr(self._saved, name)
        }

    @property
    def pending(self) -> bool:
        return bool(self.changes())

    def set(self, **changes: Any) -> None:
        """Edit fields of `DIALOG_FIELDS` (for colours use the methods below)."""
        unknown = set(changes) - set(DIALOG_FIELDS)
        if unknown:
            raise ValueError(f"not a dialog setting: {sorted(unknown)}")
        self._values = self._values.replace(**changes)

    def select_preset(self, preset: BoardPreset) -> None:
        self._remember_custom()
        self._values = self._values.replace(board_theme=preset.colours)
        self._custom = False

    def select_custom(self) -> None:
        if not self._custom:
            self._values = self._values.replace(board_theme=self.custom_colours)
            self._custom = True

    def set_custom_colour(
        self, *, light: str | None = None, dark: str | None = None, accent: str | None = None
    ) -> None:
        """Change some of the custom colours; selects custom. An accent that matched the dark
        squares follows a new dark colour."""
        current = self.custom_colours
        new_dark = dark or current.dark
        if accent is None:
            accent = new_dark if current.accent == current.dark else current.accent
        colours = BoardColours(light or current.light, new_dark, accent)
        self._values = self._values.replace(board_theme=colours, custom_board_theme=colours)
        self._custom = True

    def reset(self) -> None:
        """Load the default values as pending edits (§8); `_KEPT_ON_RESET` stay as they are."""
        self._remember_custom()
        defaults = Settings()
        self._values = self._values.replace(**{f: getattr(defaults, f) for f in RESET_FIELDS})
        self._custom = preset_for(self._values.board_theme) is None

    def discard(self) -> None:
        """Drop every edit."""
        self._values = self._saved
        self._custom = preset_for(self._saved.board_theme) is None

    def rebase(self, saved: Settings) -> None:
        """New saved settings (applied here or elsewhere): unedited fields follow them."""
        edited = self.changes()
        self._saved = saved
        self._values = saved.replace(**edited)
        if "board_theme" not in edited:
            self._custom = preset_for(saved.board_theme) is None

    def apply(self, store: SettingsStore) -> None:
        """Save the edits through `store`; afterwards nothing is pending."""
        changes = self.changes()
        if self._custom and "board_theme" in changes:
            changes["custom_board_theme"] = changes["board_theme"]
        if changes:
            store.update(**changes)
        self.rebase(store.current)

    def _remember_custom(self) -> None:
        if self._custom:
            self._values = self._values.replace(custom_board_theme=self._values.board_theme)

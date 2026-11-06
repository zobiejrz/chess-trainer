"""The settings dialog's pending-changes state machine (SPEC.md §8)."""

import pytest

from chess_trainer.settings import (
    BOARD_PRESETS,
    DIALOG_FIELDS,
    AppTheme,
    BoardColours,
    Settings,
    SettingsDraft,
    SettingsStore,
)

CUSTOM = BoardColours("#aabbcc", "#102030")


def test_starts_clean() -> None:
    draft = SettingsDraft(Settings())
    assert not draft.pending and draft.changes() == {}
    assert draft.values == draft.saved == Settings()
    assert not draft.custom_selected


def test_edits_are_pending_until_reverted() -> None:
    draft = SettingsDraft(Settings())
    draft.set(sound_enabled=False, animation_ms=0)
    assert draft.pending
    assert draft.changes() == {"sound_enabled": False, "animation_ms": 0}
    draft.set(sound_enabled=True, animation_ms=200)
    assert not draft.pending


def test_only_dialog_fields_can_be_edited() -> None:
    assert "active_set_id" not in DIALOG_FIELDS and "language_picker_shown" not in DIALOG_FIELDS
    with pytest.raises(ValueError, match="rollover_hour"):
        SettingsDraft(Settings()).set(rollover_hour=5)


def test_apply_saves_once_and_clears_pending() -> None:
    store = SettingsStore(None)
    saves: list[Settings] = []
    store.subscribe(saves.append)
    draft = SettingsDraft(store.current)
    draft.set(app_theme=AppTheme.DARK, show_coordinates=False)
    draft.apply(store)
    assert len(saves) == 1
    assert store.current == Settings(app_theme=AppTheme.DARK, show_coordinates=False)
    assert not draft.pending and draft.saved == store.current
    draft.apply(store)  # nothing pending: nothing saved
    assert len(saves) == 1


def test_discard_drops_edits() -> None:
    draft = SettingsDraft(Settings(sound_enabled=False))
    draft.set(sound_enabled=True)
    draft.select_custom()
    draft.discard()
    assert not draft.pending and draft.values == Settings(sound_enabled=False)
    assert not draft.custom_selected


def test_reset_loads_defaults_but_keeps_language_and_custom_colours() -> None:
    saved = Settings(
        app_theme=AppTheme.LIGHT,
        language="de",
        board_theme=CUSTOM,
        custom_board_theme=CUSTOM,
        sound_enabled=False,
        animation_ms=0,
    )
    draft = SettingsDraft(saved)
    assert draft.custom_selected
    draft.reset()
    assert draft.values == Settings(language="de", custom_board_theme=CUSTOM)
    assert not draft.custom_selected and draft.custom_colours == CUSTOM
    assert draft.saved == saved  # nothing saved by a reset


def test_rebase_keeps_edits_and_follows_the_rest() -> None:
    draft = SettingsDraft(Settings())
    draft.set(sound_enabled=False)
    draft.rebase(Settings(sound_enabled=True, animation_ms=0, app_theme=AppTheme.DARK))
    assert draft.values.animation_ms == 0 and draft.values.app_theme is AppTheme.DARK
    assert draft.changes() == {"sound_enabled": False}
    draft.rebase(Settings(sound_enabled=False))  # saved elsewhere to the same value
    assert not draft.pending


def test_custom_colours_are_remembered_across_presets() -> None:
    draft = SettingsDraft(Settings())
    assert draft.custom_colours == BOARD_PRESETS[0].colours  # nothing remembered yet
    draft.set_custom_colour(light=CUSTOM.light)
    draft.set_custom_colour(dark=CUSTOM.dark)
    assert draft.custom_selected and draft.values.board_theme == CUSTOM
    draft.select_preset(BOARD_PRESETS[1])
    assert not draft.custom_selected
    assert draft.values.board_theme == BOARD_PRESETS[1].colours
    assert draft.custom_colours == CUSTOM
    draft.select_custom()
    assert draft.values.board_theme == CUSTOM


def test_custom_colours_survive_applying_a_preset() -> None:
    store = SettingsStore(None)
    draft = SettingsDraft(store.current)
    draft.set_custom_colour(light=CUSTOM.light, dark=CUSTOM.dark)
    draft.select_preset(BOARD_PRESETS[2])
    draft.apply(store)
    assert store.current.board_theme == BOARD_PRESETS[2].colours
    assert store.current.custom_board_theme == CUSTOM
    reopened = SettingsDraft(store.current)
    assert not reopened.custom_selected and reopened.custom_colours == CUSTOM


def test_unmatched_saved_colours_open_as_custom() -> None:
    """An older settings file has custom colours but no remembered pair."""
    draft = SettingsDraft(Settings(board_theme=CUSTOM))
    assert draft.custom_selected and draft.custom_colours == CUSTOM and not draft.pending
    draft.select_preset(BOARD_PRESETS[0])
    draft.select_custom()
    assert draft.values.board_theme == CUSTOM


def test_selecting_custom_without_changing_colours_is_not_pending() -> None:
    draft = SettingsDraft(Settings())
    draft.select_custom()
    assert draft.custom_selected and not draft.pending


def test_custom_accent_follows_dark_until_set() -> None:
    draft = SettingsDraft(Settings())
    draft.set_custom_colour(dark="#102030")
    assert draft.values.board_theme.accent == "#102030"
    draft.set_custom_colour(accent="#ff8800")
    assert draft.values.board_theme == BoardColours("#f6f5f4", "#102030", "#ff8800")
    draft.set_custom_colour(dark="#203040")
    assert draft.values.board_theme.accent == "#ff8800"  # chosen accents are kept
    draft.select_preset(BOARD_PRESETS[1])
    assert draft.values.board_theme.accent == BOARD_PRESETS[1].colours.dark
    draft.select_custom()
    assert draft.values.board_theme.accent == "#ff8800"


def test_reset_keeps_the_transfer_folder_settings() -> None:
    """They are pending edits of the dialog that Reset leaves as they are (§8, §16.14)."""
    assert {"transfer_folder", "transfer_export_on_quit"} <= set(DIALOG_FIELDS)
    saved = Settings(transfer_folder="/sync/Chess Trainer", animation_ms=0)
    draft = SettingsDraft(saved)
    draft.set(transfer_export_on_quit=False)
    draft.reset()
    assert draft.values.transfer_folder == "/sync/Chess Trainer"
    assert not draft.values.transfer_export_on_quit
    assert draft.values.animation_ms == Settings().animation_ms
    store = SettingsStore(None, saved)
    draft.apply(store)
    assert not store.current.transfer_export_on_quit and not draft.pending

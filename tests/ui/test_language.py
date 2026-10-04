"""Language setting, live retranslation and the first-launch picker (SPEC.md §8.1)."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from chess_puzzle_trainer import APP_NAME
from chess_puzzle_trainer.app import create_main_window
from chess_puzzle_trainer.clock import ManualClock
from chess_puzzle_trainer.i18n import current_language, set_language
from chess_puzzle_trainer.pieceset import scan_piece_sets
from chess_puzzle_trainer.settings import AppPaths, Settings, SettingsStore
from chess_puzzle_trainer.solving import Trainer
from chess_puzzle_trainer.storage import EventStore
from chess_puzzle_trainer.ui.language_dialog import LanguageDialog, pick_language_on_first_launch
from chess_puzzle_trainer.ui.settings_dialog import CloseChoice, SettingsDialog
from chess_puzzle_trainer.ui.solving_view import SolvingView
from chess_puzzle_trainer.ui.sound import SilentBackend, SoundService
from chess_puzzle_trainer.ui.stats_view import StatsView

INSTANT = Settings(animation_ms=0, setup_move_delay_ms=0, opponent_reply_delay_ms=0)


def settings_dialog(qtbot: QtBot, settings: SettingsStore) -> SettingsDialog:
    dialog = SettingsDialog(
        settings, lambda: scan_piece_sets(None), ask_close=lambda: CloseChoice.DISCARD
    )
    qtbot.addWidget(dialog)
    return dialog


def test_settings_lists_languages_by_their_own_name(qtbot: QtBot, german: Path) -> None:
    settings = SettingsStore(None)
    dialog = settings_dialog(qtbot, settings)
    assert dialog.language_codes() == ["de", "en"]
    assert dialog.language_combo.itemText(0) == "Deutsch"
    assert dialog.language_combo.currentData() == "en"
    dialog.language_combo.activated.emit(0)
    assert settings.current.language == "en" and dialog.pending
    dialog.apply()
    assert settings.current.language == "de"


def test_settings_dialog_retranslates_live(qtbot: QtBot, german: Path) -> None:
    dialog = settings_dialog(qtbot, SettingsStore(None))
    assert dialog.windowTitle() == "Settings" and dialog.close_button.text() == "Close"
    set_language("de")
    assert dialog.windowTitle() == "Einstellungen"
    assert dialog.close_button.text() == "Schließen"
    assert dialog.light_button.text() == "Light squares"  # not translated: English
    set_language("en")
    assert dialog.close_button.text() == "Close"


def test_unavailable_language_shows_english_without_rewriting(qtbot: QtBot) -> None:
    settings = SettingsStore(None, Settings(language="xx"))
    dialog = settings_dialog(qtbot, settings)
    assert dialog.language_combo.currentData() == "en"
    assert settings.current.language == "xx"


def test_solving_view_status_follows_the_language(
    qtbot: QtBot, german: Path, trainer: Trainer
) -> None:
    trainer.start_cycle()
    settings = SettingsStore(None, INSTANT)
    view = SolvingView(
        trainer,
        settings,
        SoundService(lambda: settings.current, SilentBackend()),
        scan_piece_sets(None),
    )
    qtbot.addWidget(view)
    view.show()
    view.load_next()
    assert view.status_text() == "Your move"
    set_language("de")
    assert view.status_text() == "Du bist am Zug"
    assert "Okt." in view.cycle_label.text()  # the deadline's month
    view.hide()
    set_language("en")  # a hidden view catches up when it is shown again
    assert view.status_text() == "Du bist am Zug"
    view.show()
    assert view.status_text() == "Your move"


def test_stats_view_follows_the_language(qtbot: QtBot, german: Path, store: EventStore) -> None:
    view = StatsView(store, SettingsStore(None))
    qtbot.addWidget(view)
    assert view.tabs.tabText(0) == "Cycles"
    set_language("de")
    assert view.tabs.tabText(0) == "Zyklen"


def test_main_window_follows_the_language_setting(
    qtbot: QtBot, german: Path, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path / "data")
    window = create_main_window(paths, clock=clock, sound_backend=SilentBackend())
    qtbot.addWidget(window)
    window.show()
    [card] = window.home.cards()
    window.settings.update(language="de")
    assert current_language().code == "de"
    assert window.home.title_label.text() == "Puzzlesätze"
    [card] = window.home.cards()  # rebuilt in German
    assert card.primary_button.text() == "Zyklen planen…"
    assert card.meta_label.text().endswith("Aufgaben · Built-in set")
    window.open_set(card.entry)
    assert window.windowTitle() == f"{card.entry.name} · {APP_NAME}"
    window.settings.update(language="en")
    assert window.windowTitle() == f"{card.entry.name} — {APP_NAME}"
    window.close()


def test_saved_language_applies_at_startup(
    qtbot: QtBot, german: Path, tmp_path: Path, clock: ManualClock
) -> None:
    paths = AppPaths.under(tmp_path / "data")
    SettingsStore(paths.settings_file).update(language="de")
    window = create_main_window(paths, clock=clock, sound_backend=SilentBackend())
    qtbot.addWidget(window)
    assert window.home.title_label.text() == "Puzzlesätze"
    window.close()


# --- first-launch picker --------------------------------------------------------------------


def choose(code: str):  # type: ignore[no-untyped-def]
    def run(dialog: LanguageDialog) -> None:
        codes = [
            dialog.language_list.item(row).data(256) for row in range(dialog.language_list.count())
        ]
        dialog.language_list.setCurrentRow(codes.index(code))
        assert current_language().code == code  # previewed at once

    return run


def test_picker_is_shown_once_and_stores_the_choice(german: Path, qtbot: QtBot) -> None:
    settings = SettingsStore(None)
    assert pick_language_on_first_launch(settings, run=choose("de"), system_locale="C")
    assert settings.current.language == "de" and settings.current.language_picker_shown
    assert current_language().code == "de"

    def fail(dialog: LanguageDialog) -> None:
        pytest.fail("the picker is shown only once")

    assert not pick_language_on_first_launch(settings, run=fail)


def test_picker_preselects_the_system_language(german: Path, qtbot: QtBot) -> None:
    settings = SettingsStore(None)
    shown: list[str | None] = []
    assert pick_language_on_first_launch(
        settings, run=lambda dialog: shown.append(dialog.selected_code), system_locale="de_AT"
    )
    assert shown == ["de"] and settings.current.language == "de"


def test_picker_waits_while_there_is_one_language(qtbot: QtBot) -> None:
    settings = SettingsStore(None)

    def fail(dialog: LanguageDialog) -> None:
        pytest.fail("nothing to choose")

    assert not pick_language_on_first_launch(settings, run=fail)
    assert not settings.current.language_picker_shown

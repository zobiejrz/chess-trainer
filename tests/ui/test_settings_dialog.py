import json
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QWidget
from pytestqt.qtbot import QtBot

from chess_trainer import __version__
from chess_trainer.engines import EngineProblem, ProblemKind
from chess_trainer.i18n import set_language, tr
from chess_trainer.pieceset import PIECE_KEYS, PieceSetScan, scan_piece_sets
from chess_trainer.player_eval.http import build_user_agent, user_agent_pieces
from chess_trainer.settings import (
    BOARD_PRESETS,
    AppTheme,
    BoardColours,
    DownloadPolicy,
    Settings,
    SettingsStore,
    load_settings,
)
from chess_trainer.ui.dialogs import QtDialogs
from chess_trainer.ui.pieces import scan_renderable
from chess_trainer.ui.settings_dialog import (
    CloseChoice,
    MsSlider,
    SettingsDialog,
    SettingsTab,
    format_ms,
    qt_ask_close,
)

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 45 45"><circle r="9"/></svg>'
HEADER_ONLY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
    + (128).to_bytes(4)
    + (128).to_bytes(4)
    + b"\x08\x06\x00\x00\x00\x00\x00\x00\x00"
)
"""Passes the container checks (§9.2) but Qt cannot decode it."""

BUNDLED = list(scan_piece_sets(None).sets)


def make_piece_set(root: Path, piece_set_id: str, name: str, *, png: bool = False) -> Path:
    folder = root / piece_set_id
    folder.mkdir(parents=True)
    files = {key: f"{key}.png" for key in PIECE_KEYS} if png else {}
    manifest = {"format": 1, "name": name, "license": "CC0-1.0", "author": "Me", "files": files}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    for key in PIECE_KEYS:
        if png:
            (folder / f"{key}.png").write_bytes(HEADER_ONLY_PNG)
        else:
            (folder / f"{key}.svg").write_bytes(SVG)
    return folder


class Chooser:
    def __init__(self, answer: str | None) -> None:
        self.answer = answer
        self.asked: list[tuple[str, str]] = []

    def __call__(self, title: str, initial: str) -> str | None:
        self.asked.append((title, initial))
        return self.answer


class Asker:
    """Answers "Closing will discard your changes" and counts the questions."""

    def __init__(self, answer: CloseChoice = CloseChoice.DISCARD) -> None:
        self.answer = answer
        self.asked = 0

    def __call__(self) -> CloseChoice:
        self.asked += 1
        return self.answer


class Confirmer:
    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.asked: list[tuple[str, str, str]] = []

    def __call__(self, title: str, text: str, action: str) -> bool:
        self.asked.append((title, text, action))
        return self.answer


@pytest.fixture
def pieces_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "pieces"
    folder.mkdir()
    return folder


@pytest.fixture
def store(tmp_path: Path) -> SettingsStore:
    return SettingsStore(tmp_path / "config" / "settings.json")


@pytest.fixture
def chooser() -> Chooser:
    return Chooser("#AABBCC")


@pytest.fixture
def asker() -> Asker:
    return Asker()


@pytest.fixture
def opened() -> list[Path]:
    return []


@pytest.fixture
def dialog(
    qtbot: QtBot,
    store: SettingsStore,
    pieces_dir: Path,
    chooser: Chooser,
    asker: Asker,
    opened: list[Path],
) -> SettingsDialog:
    widget = SettingsDialog(
        store,
        lambda: scan_renderable(pieces_dir),
        pieces_dir=pieces_dir,
        choose_colour=chooser,
        open_folder=opened.append,
        ask_close=asker,
    )
    qtbot.addWidget(widget)
    widget.show()
    return widget


def make_dialog(qtbot: QtBot, store: SettingsStore, **options: object) -> SettingsDialog:
    options.setdefault("check_stockfish", lambda path: EngineProblem(ProblemKind.NOT_FOUND))
    options.setdefault("check_maia", lambda path, threads: EngineProblem(ProblemKind.NOT_FOUND))
    widget = SettingsDialog(
        store,
        lambda: scan_renderable(None),
        ask_close=Asker(),
        **options,  # type: ignore[arg-type]
    )
    qtbot.addWidget(widget)
    return widget


def test_format_ms() -> None:
    assert format_ms(0, "Off") == "Off"
    assert format_ms(250, "Off") == "250 ms"
    assert format_ms(1000, "Off") == "1 s"
    assert format_ms(1500, "Off") == "1.5 s"


def test_settings_are_grouped_in_tabs(qtbot: QtBot) -> None:
    dialog = make_dialog(qtbot, SettingsStore(None))
    tabs = dialog.tabs
    names = [tabs.tabText(i) for i in range(tabs.count())]
    assert names == ["General", "Board", "Moves", "Players", "Engines", "Data"]
    assert [tab.value for tab in SettingsTab] == list(range(tabs.count()))
    assert dialog.current_tab() is SettingsTab.GENERAL

    def tab_of(widget: QWidget) -> SettingsTab:
        pages = {tab: tabs.widget(tab.value) for tab in SettingsTab}
        return next(t for t, page in pages.items() if page and page.isAncestorOf(widget))

    assert tab_of(dialog.theme_buttons[AppTheme.DARK]) is SettingsTab.GENERAL
    assert tab_of(dialog.language_combo) is SettingsTab.GENERAL
    assert tab_of(dialog.streamer_box) is SettingsTab.GENERAL
    assert tab_of(dialog.sound_box) is SettingsTab.GENERAL
    assert tab_of(dialog.ua_username_edit) is SettingsTab.GENERAL
    assert tab_of(dialog.ua_email_edit) is SettingsTab.GENERAL
    assert tab_of(dialog.erase_button) is SettingsTab.DATA
    assert tab_of(dialog.preview) is SettingsTab.BOARD
    assert tab_of(dialog.piece_combo) is SettingsTab.BOARD
    assert tab_of(dialog.animation_slider) is SettingsTab.MOVES
    assert tab_of(dialog.auto_advance_box) is SettingsTab.MOVES
    assert tab_of(dialog.threshold_slider) is SettingsTab.MOVES
    assert tab_of(dialog.download_buttons[DownloadPolicy.ASK]) is SettingsTab.PLAYERS
    assert tab_of(dialog.engine_depth_spin) is SettingsTab.ENGINES
    assert tab_of(dialog.engines_tab.maia_path_edit) is SettingsTab.ENGINES
    for button in (dialog.reset_button, dialog.apply_button, dialog.close_button):
        assert not tabs.isAncestorOf(button)  # shared by every tab


def test_tab_names_follow_the_language(qtbot: QtBot) -> None:
    dialog = make_dialog(qtbot, SettingsStore(None))
    dialog.tabs.setTabText(0, "")
    dialog.retranslate()
    assert dialog.tabs.tabText(0) == "General"


def test_show_players_opens_the_players_tab(qtbot: QtBot) -> None:
    dialog = make_dialog(qtbot, SettingsStore(None))
    dialog.show()
    dialog.show_tab(SettingsTab.BOARD)
    dialog.show_players()
    assert dialog.current_tab() is SettingsTab.PLAYERS
    dialog.show_engines()
    assert dialog.current_tab() is SettingsTab.ENGINES


def test_the_threshold_slider_edits_through_apply(qtbot: QtBot) -> None:
    store = SettingsStore(None)
    dialog = make_dialog(qtbot, store)
    slider = dialog.threshold_slider
    assert slider.value == 85 and slider.value_label.text() == "85 %"
    assert (slider.slider.minimum() * 5, slider.slider.maximum() * 5) == (70, 95)
    slider.slider.setValue(18)  # 90 %
    assert dialog.pending and store.current.endgame_threshold == 85
    dialog.apply()
    assert store.current.endgame_threshold == 90
    store.update(endgame_threshold=55)  # hand-edited: shown as it is
    assert slider.value == 55 and slider.value_label.text() == "55 %"


def test_user_agent_section_comes_after_sound(qtbot: QtBot) -> None:
    dialog = make_dialog(qtbot, SettingsStore(None), erase_data=lambda: None)
    dialog.show()
    y = {
        name: widget.mapTo(dialog, widget.rect().topLeft()).y()
        for name, widget in (("sound", dialog.volume_slider), ("ua", dialog.ua_username_edit))
    }
    assert y["sound"] < y["ua"]


def test_user_agent_fields(qtbot: QtBot) -> None:
    store = SettingsStore(None)
    dialog = make_dialog(qtbot, store)
    username, email = dialog.ua_username_edit, dialog.ua_email_edit
    assert (username.text(), email.text()) == ("", "")  # no bundled values
    assert (username.placeholderText(), email.placeholderText()) == ("username", "email")
    before, between, after = user_agent_pieces()
    shown = [label.text() for label in dialog.findChildren(QLabel)]
    assert before.startswith(f"chess-trainer/{__version__} ") and before in shown
    assert between in shown and after in shown
    assert dialog.ua_problem.isHidden()

    QTest.keyClicks(username, "Me")
    QTest.keyClicks(email, "me@example.test")
    assert dialog.draft.pending and store.current.user_agent_username == ""  # until Apply
    dialog.apply()
    assert (store.current.user_agent_username, store.current.user_agent_email) == (
        "Me",
        "me@example.test",
    )
    assert build_user_agent(store.current.user_agent_username, store.current.user_agent_email)

    QTest.keyClicks(username, " x")  # a space cannot go into the User-Agent
    assert not dialog.ua_problem.isHidden()
    assert dialog.ua_problem.text() == tr("player_eval.ua.bad_username")
    store.update(user_agent_email="other@example.test")  # saved elsewhere: the field follows
    assert email.text() == "other@example.test" and username.text() == "Me x"


def test_show_user_agent_focuses_the_first_empty_field(qtbot: QtBot) -> None:
    store = SettingsStore(None, Settings(user_agent_username="Me"))
    dialog = make_dialog(qtbot, store)
    dialog.show()
    dialog.activateWindow()
    dialog.show_tab(SettingsTab.BOARD)
    dialog.show_user_agent()
    assert dialog.current_tab() is SettingsTab.GENERAL
    qtbot.waitUntil(lambda: dialog.ua_email_edit.hasFocus(), timeout=1000)


def test_controls_show_the_current_settings(qtbot: QtBot) -> None:
    settings = Settings(
        app_theme=AppTheme.DARK,
        board_theme=BOARD_PRESETS[2].colours,
        show_coordinates=False,
        animation_ms=350,
        opponent_reply_delay_ms=1200,
        auto_advance=False,
        sound_enabled=False,
    )
    dialog = make_dialog(qtbot, SettingsStore(None, settings))
    assert dialog.theme_buttons[AppTheme.DARK].isChecked()
    assert [s.isChecked() for s in dialog.swatches] == [i == 2 for i in range(len(BOARD_PRESETS))]
    assert not dialog.custom_swatch.isChecked() and dialog.custom_row.isHidden()
    assert dialog.preset_label.text() == BOARD_PRESETS[2].name
    assert not dialog.coordinates_box.isChecked()
    assert dialog.animation_slider.value_ms == 350
    assert dialog.animation_slider.value_label.text() == "350 ms"
    assert dialog.reply_slider.value_label.text() == "1.2 s"
    assert not dialog.auto_advance_box.isChecked()
    assert not dialog.advance_slider.isEnabled()
    assert not dialog.sound_box.isChecked()
    assert not dialog.open_pieces_button.isEnabled()  # no user folder given
    assert dialog.preview.theme().light == BOARD_PRESETS[2].colours.light
    assert not dialog.pending and not dialog.apply_button.isEnabled()


def test_default_board_is_the_ocean_preset(dialog: SettingsDialog) -> None:
    assert BOARD_PRESETS[0].name == "Ocean"
    assert Settings().board_theme == BoardColours("#f6f5f4", "#3584e4")
    assert dialog.swatches[0].isChecked()


def test_edits_are_pending_until_applied(dialog: SettingsDialog, store: SettingsStore) -> None:
    seen: list[Settings] = []
    store.subscribe(seen.append)
    assert not dialog.apply_button.isEnabled()
    dialog.theme_buttons[AppTheme.LIGHT].click()
    dialog.swatches[1].click()
    dialog.sound_box.click()
    dialog.coordinates_box.click()
    dialog.legal_moves_box.click()
    dialog.last_move_box.click()
    dialog.auto_advance_box.click()
    dialog.premoves_box.click()
    assert store.current == Settings() and seen == []  # nothing saved yet
    assert dialog.pending and dialog.apply_button.isEnabled()
    assert dialog.preview.theme().dark == BOARD_PRESETS[1].colours.dark  # previewed
    assert not dialog.advance_slider.isEnabled()

    dialog.apply_button.click()
    expected = Settings(
        app_theme=AppTheme.LIGHT,
        board_theme=BOARD_PRESETS[1].colours,
        sound_enabled=False,
        show_coordinates=False,
        show_legal_moves=False,
        highlight_last_move=False,
        auto_advance=False,
        premoves=False,
    )
    assert store.current == expected
    assert len(seen) == 1  # one save for the whole batch
    assert store.path is not None and load_settings(store.path) == expected
    assert not dialog.pending and not dialog.apply_button.isEnabled()


def test_undoing_an_edit_leaves_nothing_pending(dialog: SettingsDialog) -> None:
    dialog.sound_box.click()
    assert dialog.apply_button.isEnabled()
    dialog.sound_box.click()
    assert not dialog.pending and not dialog.apply_button.isEnabled()


def test_sliders_edit_in_steps(dialog: SettingsDialog, store: SettingsStore) -> None:
    dialog.animation_slider.slider.setValue(12)  # 25 ms steps
    dialog.setup_slider.slider.setValue(0)
    dialog.reply_slider.slider.setValue(15)  # 100 ms steps
    dialog.advance_slider.slider.setValue(20)
    assert dialog.preview.animation_ms() == 300
    assert dialog.setup_slider.value_label.text() == "Instant"
    assert store.current.animation_ms == 200  # not yet saved
    dialog.apply()
    current = store.current
    assert current.animation_ms == 300
    assert current.setup_move_delay_ms == 0
    assert current.opponent_reply_delay_ms == 1500
    assert current.auto_advance_delay_ms == 2000


def test_slider_shows_out_of_range_values_without_rewriting_them(qtbot: QtBot) -> None:
    slider = MsSlider(1000, 25, "settings.off")
    qtbot.addWidget(slider)
    committed: list[int] = []
    slider.committed.connect(committed.append)
    slider.set_value_ms(5000)
    assert slider.value_label.text() == "5 s"
    assert slider.value_ms == 5000 and committed == []
    slider.slider.triggerAction(slider.slider.SliderAction.SliderSingleStepSub)
    assert committed == [975]


def test_reset_loads_the_defaults_as_pending_edits(qtbot: QtBot, tmp_path: Path) -> None:
    saved = Settings(
        app_theme=AppTheme.DARK,
        language="de",
        board_theme=BOARD_PRESETS[3].colours,
        animation_ms=0,
        sound_enabled=False,
    )
    store = SettingsStore(tmp_path / "settings.json", saved)
    dialog = make_dialog(qtbot, store)
    dialog.reset_button.click()
    assert store.current == saved  # nothing saved until Apply
    assert dialog.pending and dialog.apply_button.isEnabled()
    assert dialog.theme_buttons[AppTheme.SYSTEM].isChecked()
    assert dialog.swatches[0].isChecked()
    assert dialog.animation_slider.value_ms == 200 and dialog.sound_box.isChecked()
    dialog.apply()
    assert store.current == Settings(language="de")  # the language is kept


def test_custom_colours(dialog: SettingsDialog, store: SettingsStore, chooser: Chooser) -> None:
    assert dialog.custom_row.isHidden()
    dialog.custom_swatch.click()
    assert dialog.custom_swatch.isChecked() and not dialog.custom_row.isHidden()
    assert not any(swatch.isChecked() for swatch in dialog.swatches)
    assert dialog.preset_label.text() == "Custom colours"
    assert not dialog.pending  # the custom pair starts as the current colours

    dialog.light_button.click()
    assert chooser.asked == [("Light square colour", "#f6f5f4")]
    assert dialog.custom_swatch.colours == BoardColours("#aabbcc", "#3584e4")
    chooser.answer = None  # cancelled
    dialog.dark_button.click()
    assert dialog.custom_swatch.colours == BoardColours("#aabbcc", "#3584e4")
    chooser.answer = "#102030"
    dialog.dark_button.click()
    assert dialog.preview.theme().dark == "#102030"
    assert store.current.board_theme == BoardColours()  # still pending

    dialog.apply()
    custom = BoardColours("#aabbcc", "#102030")
    assert store.current.board_theme == custom == store.current.custom_board_theme


def test_custom_accent_colour(
    dialog: SettingsDialog, store: SettingsStore, chooser: Chooser
) -> None:
    dialog.custom_swatch.click()
    assert dialog.accent_button.text() == "Accent color"
    assert dialog.accent_button.colour == "#3584e4"  # the dark squares
    chooser.answer = "#FF8800"
    dialog.accent_button.click()
    assert chooser.asked == [("Accent color", "#3584e4")]
    assert dialog.accent_button.colour == "#ff8800"
    assert dialog.preview.theme().dark == "#3584e4"  # the board is unchanged
    dialog.apply()
    assert store.current.board_theme == BoardColours("#f6f5f4", "#3584e4", "#ff8800")


def test_custom_colours_persist_across_presets(
    qtbot: QtBot, dialog: SettingsDialog, store: SettingsStore
) -> None:
    custom = BoardColours("#aabbcc", "#102030")
    dialog.custom_swatch.click()
    dialog.draft.set_custom_colour(light=custom.light, dark=custom.dark)
    dialog.swatches[2].click()
    assert dialog.custom_row.isHidden()
    assert dialog.custom_swatch.colours == custom  # still shown on the custom swatch
    dialog.custom_swatch.click()
    assert dialog.light_button.colour == custom.light and dialog.dark_button.colour == custom.dark
    dialog.swatches[2].click()
    dialog.apply()
    assert store.current.board_theme == BOARD_PRESETS[2].colours
    assert store.current.custom_board_theme == custom

    reopened = make_dialog(qtbot, store)
    assert reopened.swatches[2].isChecked()
    assert reopened.custom_swatch.colours == custom
    reopened.custom_swatch.click()
    assert reopened.preview.theme().light == custom.light


def test_custom_swatch_paints(qtbot: QtBot, dialog: SettingsDialog) -> None:
    assert not dialog.custom_swatch.grab().isNull()
    assert dialog.custom_swatch.accessibleName() == "Custom colours"


def test_lists_installed_piece_sets(qtbot: QtBot, store: SettingsStore, pieces_dir: Path) -> None:
    make_piece_set(pieces_dir, "mine", "My pieces")
    make_piece_set(pieces_dir, "broken", "Broken", png=True)
    (pieces_dir / "empty").mkdir()
    dialog = SettingsDialog(store, lambda: scan_renderable(pieces_dir), ask_close=Asker())
    qtbot.addWidget(dialog)
    assert dialog.piece_set_ids() == [*BUNDLED, "mine"]
    mine = dialog.piece_set_ids().index("mine")
    assert dialog.piece_combo.itemText(mine) == "My pieces (installed)"
    problems = dialog.piece_problems.text()
    assert "broken: wP: Qt cannot render 'wP.png'" in problems
    assert "empty: manifest.json is missing" in problems
    dialog.piece_combo.setCurrentIndex(mine)
    dialog.piece_combo.activated.emit(mine)
    assert dialog.preview.theme().piece_set.id == "mine"
    assert dialog.piece_info.text() == "by Me · CC0-1.0"
    assert store.current.piece_set == "cburnett"
    dialog.apply()
    assert store.current.piece_set == "mine"


def test_rescans_when_shown_and_on_request(
    dialog: SettingsDialog, store: SettingsStore, pieces_dir: Path, opened: list[Path]
) -> None:
    assert dialog.piece_set_ids() == BUNDLED
    make_piece_set(pieces_dir, "added", "Added later")
    dialog.reload_piece_sets()
    assert dialog.piece_set_ids() == [*BUNDLED, "added"]
    dialog.hide()
    (pieces_dir / "added" / "manifest.json").unlink()
    dialog.show()
    assert dialog.piece_set_ids() == BUNDLED
    dialog.open_pieces_button.click()
    assert opened == [pieces_dir]


def test_rescans_when_the_folder_changes(
    qtbot: QtBot, dialog: SettingsDialog, pieces_dir: Path
) -> None:
    make_piece_set(pieces_dir, "dropped", "Dropped in")
    qtbot.waitUntil(lambda: "dropped" in dialog.piece_set_ids(), timeout=3000)


def test_unavailable_piece_set_shows_the_default_without_rewriting(qtbot: QtBot) -> None:
    store = SettingsStore(None, Settings(piece_set="gone"))
    calls: list[PieceSetScan] = []

    def scan() -> PieceSetScan:
        calls.append(scan_renderable(None))
        return calls[-1]

    dialog = SettingsDialog(store, scan, ask_close=Asker())
    qtbot.addWidget(dialog)
    assert dialog.piece_combo.currentData() == "cburnett"
    assert store.current.piece_set == "gone" and not dialog.pending
    assert len(calls) == 1


def test_follows_changes_made_elsewhere_except_edited_ones(
    dialog: SettingsDialog, store: SettingsStore
) -> None:
    dialog.sound_box.click()  # edited: off
    store.update(app_theme=AppTheme.DARK, sound_enabled=True, animation_ms=0)
    assert dialog.theme_buttons[AppTheme.DARK].isChecked()
    assert dialog.animation_slider.value_label.text() == "Off"
    assert not dialog.sound_box.isChecked()  # the edit is kept
    assert dialog.draft.changes() == {"sound_enabled": False}


# --- closing ---------------------------------------------------------------------------------


def test_close_without_pending_edits_does_not_ask(
    dialog: SettingsDialog, store: SettingsStore, asker: Asker
) -> None:
    before = store.current
    dialog.close_button.click()
    assert not dialog.isVisible() and asker.asked == 0
    assert store.current == before
    assert dialog.windowModality() == Qt.WindowModality.NonModal


def test_close_with_pending_edits_can_be_cancelled(
    dialog: SettingsDialog, store: SettingsStore, asker: Asker
) -> None:
    asker.answer = CloseChoice.CANCEL
    dialog.sound_box.click()
    dialog.close_button.click()
    assert dialog.isVisible() and asker.asked == 1
    assert not dialog.close()  # the window's close button
    assert dialog.isVisible() and asker.asked == 2
    assert dialog.pending and store.current.sound_enabled


def test_close_with_pending_edits_can_discard_them(
    dialog: SettingsDialog, store: SettingsStore, asker: Asker
) -> None:
    asker.answer = CloseChoice.DISCARD
    dialog.sound_box.click()
    assert dialog.close()  # the window's close button
    assert not dialog.isVisible() and asker.asked == 1
    assert store.current.sound_enabled
    assert not dialog.pending and dialog.sound_box.isChecked()  # the form is reset too


def test_close_with_pending_edits_can_apply_them(
    dialog: SettingsDialog, store: SettingsStore, asker: Asker
) -> None:
    asker.answer = CloseChoice.APPLY
    dialog.sound_box.click()
    dialog.reject()  # Escape
    assert not dialog.isVisible() and asker.asked == 1
    assert not store.current.sound_enabled


def test_volume_slider_edits_the_volume_and_previews_it(qtbot: QtBot, store: SettingsStore) -> None:
    previews: list[int] = []
    dialog = make_dialog(qtbot, store, preview_sound=previews.append)
    slider = dialog.volume_slider
    assert slider.value == 100 and not slider.dimmed
    slider.slider.setValue(60)  # released / keyboard
    assert dialog.draft.changes() == {"sound_volume": 60} and previews == [60]
    assert slider.value_label.text() == "60 %"
    dialog.apply()
    assert store.current.sound_volume == 60


def test_volume_slider_is_dimmed_while_muted_and_moving_it_unmutes(
    qtbot: QtBot, store: SettingsStore
) -> None:
    store.update(sound_enabled=False, sound_volume=40)
    dialog = make_dialog(qtbot, store)
    slider = dialog.volume_slider
    assert slider.dimmed and slider.slider.isEnabled() and slider.value == 40
    slider.slider.setValue(70)
    assert dialog.draft.changes() == {"sound_volume": 70, "sound_enabled": True}
    assert not slider.dimmed and dialog.sound_box.isChecked()
    dialog.sound_box.click()  # muting again keeps the volume
    assert slider.dimmed and slider.value == 70


def test_grabbing_the_volume_slider_unmutes(qtbot: QtBot, store: SettingsStore) -> None:
    store.update(sound_enabled=False)
    dialog = make_dialog(qtbot, store)
    dialog.volume_slider.slider.sliderPressed.emit()
    assert dialog.draft.changes() == {"sound_enabled": True}
    assert not dialog.volume_slider.dimmed


def test_qt_close_question_defaults_to_cancel(qtbot: QtBot) -> None:
    parent = make_dialog(qtbot, SettingsStore(None))
    seen: list[str] = []

    def answer() -> None:
        box = QApplication.activeModalWidget()
        assert isinstance(box, QMessageBox)
        seen.append(box.text())
        default = box.defaultButton()
        seen.append(default.text())
        default.click()

    QTimer.singleShot(0, answer)
    assert qt_ask_close(parent)() is CloseChoice.CANCEL
    assert seen == ["Closing will discard your changes.", "Cancel"]


# --- erase data -----------------------------------------------------------------------------


def test_erase_button_needs_an_eraser(qtbot: QtBot) -> None:
    assert make_dialog(qtbot, SettingsStore(None)).erase_button.isHidden()


def test_erase_data_asks_first(qtbot: QtBot) -> None:
    erased: list[bool] = []
    confirm = Confirmer(False)
    dialog = make_dialog(
        qtbot, SettingsStore(None), erase_data=lambda: erased.append(True), confirm=confirm
    )
    assert not dialog.erase_button.isHidden()
    dialog.erase_button.click()
    assert erased == []
    [(title, text, action)] = confirm.asked
    assert title == action == "Erase data"
    assert text.startswith("Are you sure?") and "settings and puzzle sets are kept" in text
    confirm.answer = True
    dialog.erase_button.click()
    assert erased == [True]


def test_qt_confirm_defaults_to_cancel(qtbot: QtBot) -> None:
    parent = make_dialog(qtbot, SettingsStore(None))
    focused: list[str] = []

    def answer() -> None:
        box = QApplication.activeModalWidget()
        assert isinstance(box, QMessageBox)
        focused.append(box.defaultButton().text())
        box.defaultButton().click()

    QTimer.singleShot(0, answer)
    assert not QtDialogs(parent).confirm("Erase data", "Are you sure?", "Erase data")
    assert focused == ["Cancel"]


def test_a_scan_is_made_again_only_when_the_folder_or_language_changes(
    qtbot: QtBot, pieces_dir: Path, german: Path
) -> None:
    first = scan_renderable(pieces_dir)
    assert scan_renderable(pieces_dir) is first  # nothing changed: the same scan
    added = make_piece_set(pieces_dir, "mine", "My pieces")
    second = scan_renderable(pieces_dir)
    assert second is not first and "mine" in second.sets
    assert scan_renderable(pieces_dir) is second
    (added / "wK.svg").write_bytes(b"<not svg")  # an edited image
    third = scan_renderable(pieces_dir)
    assert "mine" not in third.sets and third.problems
    set_language("de")
    try:
        assert scan_renderable(pieces_dir) is not third  # the problems are translated
    finally:
        set_language("en")

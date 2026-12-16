"""The player list, the add-player widget and the dialog's player-evaluation section."""

import json
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QModelIndex
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit
from pytestqt.qtbot import QtBot

from chess_trainer.engines import EngineProblem, ProblemKind
from chess_trainer.i18n import tr
from chess_trainer.player_eval.adapters.base import AccountError, AccountProblem
from chess_trainer.player_eval.http import (
    ErrorKind,
    FetchContext,
    NetworkError,
    UserAgentError,
    UserAgentProblem,
)
from chess_trainer.player_eval.models import Account, Platform
from chess_trainer.player_eval.storage import settings_with_players
from chess_trainer.settings import DownloadPolicy, SettingsStore
from chess_trainer.ui.pieces import scan_renderable
from chess_trainer.ui.player_eval.add_player import AddPlayerWidget
from chess_trainer.ui.player_eval.player_list import PlayerListWidget, RemoveChoice
from chess_trainer.ui.player_eval.players import PlayerRegistry
from chess_trainer.ui.settings_dialog import CloseChoice, SettingsDialog

ME = Account(Platform.LICHESS, "Me", "me")
YOU = Account(Platform.CHESS_COM, "You", "42")
THEM = Account(Platform.LICHESS, "Them", "them")


class FakeValidator:
    """Answers by username; records calls. `gate` holds the answer until set."""

    def __init__(self) -> None:
        self.calls: list[tuple[Platform, str]] = []
        self.gate: threading.Event | None = None

    def __call__(self, platform: Platform, username: str, ctx: FetchContext) -> Account:
        self.calls.append((platform, username))
        if self.gate is not None:
            self.gate.wait(5)
        lower = username.lower()
        if lower == "ghost":
            raise AccountError(AccountProblem.NOT_FOUND, username)
        if lower == "gone":
            raise AccountError(AccountProblem.CLOSED, username)
        if lower == "cheater":
            raise AccountError(AccountProblem.TOS_VIOLATION, username)
        if lower == "offline":
            raise NetworkError(ErrorKind.CONNECTION, "https://x.test/")
        if lower == "busy":
            raise NetworkError(ErrorKind.RATE_LIMITED, "https://x.test/", 429)
        if lower == "agent":
            raise UserAgentError(UserAgentProblem.NO_EMAIL)
        if lower == "bug":
            raise RuntimeError("boom")
        if lower == "renamed":  # a new name of an account already listed
            return ME
        return Account(platform, username.capitalize(), lower)


@pytest.fixture
def store() -> SettingsStore:
    return SettingsStore(None)


@pytest.fixture
def registry(store: SettingsStore) -> PlayerRegistry:
    return PlayerRegistry(store)


def with_players(store: SettingsStore, *players: Account) -> None:
    store.update(extra=settings_with_players(store.current, list(players)).extra)


# --- registry ------------------------------------------------------------------------------


def test_registry_edits_and_signals(store: SettingsStore, registry: PlayerRegistry) -> None:
    seen: list[object] = []
    registry.changed.connect(seen.append)
    assert registry.add(ME) and registry.add(YOU) and not registry.add(ME)
    assert registry.players == (ME, YOU) and registry.default == ME
    assert registry.move(YOU, 0) and registry.default == YOU
    assert not registry.move(YOU, 0) and not registry.move(THEM, 1)
    registry.set_order((ME, YOU))
    with pytest.raises(ValueError):
        registry.set_order((ME,))
    assert registry.remove(ME) and not registry.remove(ME)
    store.update(animation_ms=0)  # not a player change
    with_players(store, THEM)  # saved elsewhere
    assert seen == [(ME,), (ME, YOU), (YOU, ME), (ME, YOU), (YOU,), (THEM,)]


# --- adding --------------------------------------------------------------------------------


def add(qtbot: QtBot, widget: AddPlayerWidget, username: str, platform: Platform) -> None:
    widget.username.setText(username)
    widget.set_platform(platform)
    widget.submit()
    qtbot.waitUntil(lambda: not widget.checking, timeout=5000)


def test_add_a_valid_player(qtbot: QtBot, registry: PlayerRegistry) -> None:
    validator = FakeValidator()
    widget = AddPlayerWidget(registry, validator)
    qtbot.addWidget(widget)
    assert not widget.add_button.isEnabled()  # nothing typed
    with qtbot.waitSignal(widget.player_added, timeout=5000) as added:
        widget.username.setText("  newbie ")
        widget.set_platform(Platform.LICHESS)
        widget.submit()
    assert added.args == [Account(Platform.LICHESS, "Newbie", "newbie")]
    qtbot.waitUntil(lambda: not widget.checking)
    assert validator.calls == [(Platform.LICHESS, "newbie")]
    assert registry.players == (Account(Platform.LICHESS, "Newbie", "newbie"),)
    assert widget.username.text() == ""
    assert widget.status.text() == tr(
        "player_eval.add.added", username="Newbie", platform="Lichess"
    )


def test_controls_are_disabled_while_checking(qtbot: QtBot, registry: PlayerRegistry) -> None:
    validator = FakeValidator()
    validator.gate = threading.Event()
    widget = AddPlayerWidget(registry, validator)
    qtbot.addWidget(widget)
    widget.username.setText("someone")
    widget.submit()
    assert widget.checking and not widget.add_button.isEnabled() and not widget.username.isEnabled()
    assert widget.status.text() == tr(
        "player_eval.add.checking", username="someone", platform="Chess.com"
    )
    widget.submit()  # ignored while checking
    validator.gate.set()
    qtbot.waitUntil(lambda: not widget.checking, timeout=5000)
    assert len(validator.calls) == 1 and widget.username.isEnabled()


@pytest.mark.parametrize(
    ("username", "key", "params"),
    [
        ("ghost", "player_eval.add.not_found", {"username": "ghost", "platform": "Lichess"}),
        ("gone", "player_eval.add.closed", {"username": "gone", "platform": "Lichess"}),
        ("cheater", "player_eval.add.tos", {"username": "cheater", "platform": "Lichess"}),
        ("offline", "player_eval.add.try_later", {"platform": "Lichess"}),
        ("busy", "player_eval.add.rate_limited", {"platform": "Lichess"}),
        (
            "agent",
            "player_eval.add.user_agent",
            {"detail": "the email is empty"},
        ),
        ("bug", "player_eval.add.failed", {"error": "boom"}),
        ("renamed", "player_eval.add.duplicate", {"username": "Me", "platform": "Lichess"}),
    ],
)
def test_refused_players(
    qtbot: QtBot,
    store: SettingsStore,
    registry: PlayerRegistry,
    username: str,
    key: str,
    params: dict[str, str],
) -> None:
    with_players(store, ME)
    widget = AddPlayerWidget(registry, FakeValidator())
    qtbot.addWidget(widget)
    add(qtbot, widget, username, Platform.LICHESS)
    assert widget.status.text() == tr(key, **params)
    assert widget.status.objectName() == "problems"
    assert registry.players == (ME,)
    assert widget.username.text() == username  # kept for a correction


def test_the_message_goes_once_the_form_changes_or_shows_again(
    qtbot: QtBot, registry: PlayerRegistry
) -> None:
    validator = FakeValidator()
    widget = AddPlayerWidget(registry, validator)
    qtbot.addWidget(widget)
    widget.show()
    add(qtbot, widget, "ghost", Platform.LICHESS)
    assert widget.status.isVisible()
    QTest.keyClicks(widget.username, "y")  # a correction
    assert widget.status.isHidden()
    add(qtbot, widget, "ghost", Platform.LICHESS)
    widget.platform_buttons[Platform.CHESS_COM].click()
    assert widget.status.isHidden()
    add(qtbot, widget, "newbie", Platform.LICHESS)  # emptying the field keeps the message
    assert widget.status.text() == tr(
        "player_eval.add.added", username="Newbie", platform="Lichess"
    )
    widget.hide()
    widget.show()  # the settings dialog opened again, say
    assert widget.status.isHidden()
    validator.gate = threading.Event()
    widget.username.setText("slow")
    widget.submit()
    widget.hide()
    widget.show()  # a running check keeps its message
    assert widget.status.text() == tr(
        "player_eval.add.checking", username="slow", platform="Lichess"
    )
    validator.gate.set()
    qtbot.waitUntil(lambda: not widget.checking, timeout=5000)


def test_listed_player_is_refused_without_a_request(
    qtbot: QtBot, store: SettingsStore, registry: PlayerRegistry
) -> None:
    with_players(store, ME)
    validator = FakeValidator()
    widget = AddPlayerWidget(registry, validator)
    qtbot.addWidget(widget)
    widget.username.setText("ME")
    widget.set_platform(Platform.LICHESS)
    widget.submit()
    assert validator.calls == [] and not widget.checking
    assert widget.status.text() == tr(
        "player_eval.add.duplicate", username="Me", platform="Lichess"
    )
    # the same name on the other platform is another account
    add(qtbot, widget, "me", Platform.CHESS_COM)
    assert validator.calls == [(Platform.CHESS_COM, "me")]


# --- the list ------------------------------------------------------------------------------


class AskRemove:
    def __init__(self, answer: RemoveChoice) -> None:
        self.answer = answer
        self.asked: list[Account] = []

    def __call__(self, account: Account) -> RemoveChoice:
        self.asked.append(account)
        return self.answer


def make_list(
    qtbot: QtBot,
    registry: PlayerRegistry,
    answer: RemoveChoice = RemoveChoice.KEEP_DATA,
) -> tuple[PlayerListWidget, AskRemove, list[Account]]:
    deleted: list[Account] = []
    asker = AskRemove(answer)
    widget = PlayerListWidget(
        registry, FakeValidator(), ask_remove=asker, delete_data=deleted.append
    )
    qtbot.addWidget(widget)
    return widget, asker, deleted


def rows(widget: PlayerListWidget) -> list[str]:
    return [widget.list.item(i).text() for i in range(widget.list.count())]


def test_list_shows_players_default_first(
    qtbot: QtBot, store: SettingsStore, registry: PlayerRegistry
) -> None:
    widget, _asker, _deleted = make_list(qtbot, registry)
    assert widget.empty.isVisibleTo(widget) and not widget.list.isVisibleTo(widget)
    with_players(store, ME, YOU)
    assert rows(widget) == [tr("player_eval.players.row_default", name="Me"), "You"]
    assert not widget.list.item(0).icon().isNull()
    assert widget.list.item(1).toolTip() == tr(
        "player_eval.players.row_tip", name="You", platform="Chess.com"
    )
    assert widget.list.isVisibleTo(widget) and not widget.empty.isVisibleTo(widget)
    assert not widget.remove_button.isEnabled()  # nothing selected


def test_move_buttons(qtbot: QtBot, store: SettingsStore, registry: PlayerRegistry) -> None:
    with_players(store, ME, YOU, THEM)
    widget, _asker, _deleted = make_list(qtbot, registry)
    widget.list.setCurrentRow(2)
    assert widget.up_button.isEnabled() and not widget.down_button.isEnabled()
    widget.up_button.click()
    assert registry.players == (ME, THEM, YOU) and widget.selected() == THEM
    widget.up_button.click()
    assert registry.default == THEM and not widget.up_button.isEnabled()
    widget.down_button.click()
    assert registry.players == (ME, THEM, YOU)


def test_drag_reorders(qtbot: QtBot, store: SettingsStore, registry: PlayerRegistry) -> None:
    with_players(store, ME, YOU, THEM)
    widget, _asker, _deleted = make_list(qtbot, registry)
    assert widget.list.model().moveRow(QModelIndex(), 0, QModelIndex(), 3)
    qtbot.waitUntil(lambda: registry.players == (YOU, THEM, ME), timeout=2000)
    assert rows(widget)[0] == tr("player_eval.players.row_default", name="You")


@pytest.mark.parametrize(
    ("answer", "kept", "deleted"),
    [
        (RemoveChoice.KEEP_DATA, (YOU,), []),
        (RemoveChoice.DELETE_DATA, (YOU,), [ME]),
        (RemoveChoice.CANCEL, (ME, YOU), []),
    ],
)
def test_remove_asks_about_the_data(
    qtbot: QtBot,
    store: SettingsStore,
    registry: PlayerRegistry,
    answer: RemoveChoice,
    kept: tuple[Account, ...],
    deleted: list[Account],
) -> None:
    with_players(store, ME, YOU)
    widget, asker, removed_data = make_list(qtbot, registry, answer)
    widget.list.setCurrentRow(0)
    widget.remove_button.click()
    assert asker.asked == [ME]
    assert registry.players == kept and removed_data == deleted


def test_adding_through_the_list_selects_the_new_player(
    qtbot: QtBot, store: SettingsStore, registry: PlayerRegistry
) -> None:
    with_players(store, ME)
    widget, _asker, _deleted = make_list(qtbot, registry)
    add(qtbot, widget.add_widget, "fresh", Platform.CHESS_COM)
    assert registry.players == (ME, Account(Platform.CHESS_COM, "Fresh", "fresh"))
    assert widget.selected() == registry.players[1]


# --- the settings dialog -------------------------------------------------------------------


def make_dialog(
    qtbot: QtBot,
    store: SettingsStore,
    registry: PlayerRegistry | None,
    tmp_path: Path,
    chosen: str | None = None,
) -> SettingsDialog:
    dialog = SettingsDialog(
        store,
        lambda: scan_renderable(None),
        ask_close=lambda: CloseChoice.DISCARD,
        players=registry,
        validate_player=FakeValidator() if registry is not None else None,
        delete_player_data=lambda account: None,
        ask_remove_player=AskRemove(RemoveChoice.KEEP_DATA),
        choose_engine=lambda title: chosen,
        check_stockfish=lambda path: EngineProblem(ProblemKind.NOT_FOUND),
        check_maia=lambda path, threads: EngineProblem(ProblemKind.NOT_FOUND),
    )
    qtbot.addWidget(dialog)
    return dialog


def test_dialog_download_policy_and_engine_settings_go_through_apply(
    qtbot: QtBot, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    engine = tmp_path / "stockfish"
    engine.write_text("", encoding="utf-8")
    dialog = make_dialog(qtbot, store, PlayerRegistry(store), tmp_path, chosen=str(engine))
    assert dialog.download_buttons[DownloadPolicy.ASK].isChecked()
    assert dialog.engine_depth_spin.value() == 14 and dialog.engine_threads_spin.value() == 0
    assert dialog.engine_count_spin.value() == 0
    assert dialog.engine_threads_spin.text() == tr("player_eval.settings.auto")
    assert dialog.engine_count_spin.text() == tr("player_eval.settings.auto")

    dialog.download_buttons[DownloadPolicy.NEVER].click()
    dialog.engine_depth_spin.setValue(18)
    dialog.engine_threads_spin.setValue(3)
    dialog.engine_count_spin.setValue(2)
    dialog.engines_tab.stockfish_browse_button.click()
    assert dialog.pending and dialog.engines_tab.stockfish_path_edit.text() == str(engine)
    assert store.current.player_eval_download is DownloadPolicy.ASK  # not yet saved
    dialog.apply()
    saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert saved["player_eval"]["download"] == "never"
    assert saved["player_eval"]["engine_depth"] == 18
    assert saved["player_eval"]["engine_threads"] == 3
    assert saved["player_eval"]["engine_count"] == 2
    assert saved["engines"]["stockfish_path"] == str(engine)

    path_edit = dialog.engines_tab.stockfish_path_edit
    path_edit.setText("")
    path_edit.editingFinished.emit()
    assert dialog.draft.values.stockfish_path is None
    dialog.reset()
    assert dialog.draft.values.player_eval_download is DownloadPolicy.ASK
    assert dialog.engine_depth_spin.value() == 14


def test_dialog_players_act_at_once(qtbot: QtBot, tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    registry = PlayerRegistry(store)
    dialog = make_dialog(qtbot, store, registry, tmp_path)
    dialog.download_buttons[DownloadPolicy.ALWAYS].click()  # a pending edit meanwhile
    assert dialog.player_list is not None
    add(qtbot, dialog.player_list.add_widget, "newbie", Platform.LICHESS)
    saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["player_eval"]
    assert [p["username"] for p in saved["players"]] == ["Newbie"]
    assert saved["download"] == "ask"  # the pending edit is still pending
    assert dialog.pending
    dialog.apply()
    assert registry.players == (Account(Platform.LICHESS, "Newbie", "newbie"),)
    assert store.current.player_eval_download is DownloadPolicy.ALWAYS


def test_dialog_without_players_has_no_list(qtbot: QtBot, tmp_path: Path) -> None:
    dialog = make_dialog(qtbot, SettingsStore(None), None, tmp_path)
    assert dialog.player_list is None
    assert dialog.download_buttons[DownloadPolicy.ASK].isChecked()


# --- streamer mode -------------------------------------------------------------------------


def test_streamer_mode_masks_the_list_and_the_add_widget(
    qtbot: QtBot, store: SettingsStore, registry: PlayerRegistry
) -> None:
    with_players(store, ME, YOU)
    widget, _asker, _deleted = make_list(qtbot, registry)
    add(qtbot, widget.add_widget, "newbie", Platform.LICHESS)
    store.update(streamer_mode=True)
    assert rows(widget)[:2] == [
        tr("player_eval.players.row_default", name="Me********"),
        "Yo********",
    ]
    assert widget.list.item(1).toolTip() == tr(
        "player_eval.players.row_tip", name="Yo********", platform="Chess.com"
    )
    add_widget = widget.add_widget
    assert add_widget.status.text() == tr(
        "player_eval.add.added", username="Ne********", platform="Lichess"
    )
    assert add_widget.username.echoMode() is QLineEdit.EchoMode.Password
    store.update(streamer_mode=False)
    assert rows(widget)[1] == "You"
    assert add_widget.username.echoMode() is QLineEdit.EchoMode.Normal


def test_dialog_streamer_mode_goes_through_apply(qtbot: QtBot, tmp_path: Path) -> None:
    store = SettingsStore(None)
    dialog = make_dialog(qtbot, store, PlayerRegistry(store), tmp_path)
    assert not dialog.streamer_box.isChecked()
    dialog.streamer_box.click()
    assert not store.current.streamer_mode and dialog.apply_button.isEnabled()
    dialog.apply()
    assert store.current.streamer_mode

"""Adding a player: username, platform, and a check against the platform. See SPEC.md §13.3.

One widget serves the settings dialog and the onboarding page. The username is checked with
the platform's profile endpoint in a worker thread (`FetchTask`); an account that is missing,
closed, banned or already listed is refused with a message, and an unreachable platform asks
to try later. A valid account is added to the `PlayerRegistry` and announced with
`player_added`. The message goes when the user edits the username or picks a platform, and when
the widget is shown again: it was about the last attempt.
"""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, Qt, Signal, Slot
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import tr, tr_key
from chess_trainer.player_eval.adapters.base import AccountError, AccountProblem
from chess_trainer.player_eval.http import ErrorKind, FetchContext, NetworkError
from chess_trainer.player_eval.models import Account, Platform
from chess_trainer.player_eval.players import Validator, find_player
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import platform_icon
from chess_trainer.ui.player_eval.fetch_worker import FetchTask
from chess_trainer.ui.player_eval.players import PlayerRegistry

PLATFORM_NAMES = {
    Platform.CHESS_COM: tr_key("player_eval.platform.chess_com"),
    Platform.LICHESS: tr_key("player_eval.platform.lichess"),
}
PROBLEM_KEYS = {
    AccountProblem.NOT_FOUND: tr_key("player_eval.add.not_found"),
    AccountProblem.CLOSED: tr_key("player_eval.add.closed"),
    AccountProblem.TOS_VIOLATION: tr_key("player_eval.add.tos"),
}


def platform_name(platform: Platform) -> str:
    return tr(PLATFORM_NAMES[platform])


class AddPlayerWidget(QWidget):
    player_added = Signal(object)
    """The `Account` just added."""

    def __init__(
        self, registry: PlayerRegistry, validate: Validator, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._registry = registry
        self._validate = validate
        self._task: FetchTask | None = None
        self._checking: tuple[str, Platform] = ("", Platform.CHESS_COM)
        """The username and platform being checked."""
        self._message: tuple[str, dict[str, object], bool] | None = None
        """The status message: key, parameters, whether it is a problem."""
        self._texts = Texts()

        self.username = QLineEdit()
        self._texts.bind(self.username.setPlaceholderText, "player_eval.add.username")
        self._texts.bind(self.username.setAccessibleName, "player_eval.add.username")
        self.username.setMaxLength(64)
        self.username.textChanged.connect(lambda _text: self._update_enabled())
        self.username.textEdited.connect(lambda _text: self._clear_message())
        self.username.returnPressed.connect(self.submit)
        self.platform_buttons: dict[Platform, QRadioButton] = {}
        self._platform_group = QButtonGroup(self)
        for platform in Platform:
            button = QRadioButton()
            button.setIcon(platform_icon(platform.value))
            self._texts.bind(button.setText, PLATFORM_NAMES[platform])
            self._platform_group.addButton(button)
            button.clicked.connect(lambda _checked: self._clear_message())
            self.platform_buttons[platform] = button
        self.platform_buttons[Platform.CHESS_COM].setChecked(True)
        self.add_button = QPushButton()
        self._texts.bind(self.add_button.setText, "player_eval.add.add")
        self.add_button.setAutoDefault(False)
        self.add_button.clicked.connect(self.submit)
        self.status = QLabel()
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.username.setMinimumWidth(200)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.username, 1)
        for button in self.platform_buttons.values():
            row.addWidget(button)
        button_row = QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.addWidget(self.add_button)
        button_row.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addLayout(row)
        layout.addLayout(button_row)
        layout.addWidget(self.status)
        self._update_enabled()
        self._show_names()
        registry.display_changed.connect(self._show_names)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        on_language_changed(self, self.retranslate)

    # --- state -----------------------------------------------------------------------------

    @property
    def platform(self) -> Platform:
        return next(p for p, b in self.platform_buttons.items() if b.isChecked())

    def set_platform(self, platform: Platform) -> None:
        self.platform_buttons[platform].setChecked(True)

    @property
    def checking(self) -> bool:
        return self._task is not None

    def retranslate(self) -> None:
        self._texts.apply()
        self._show_message()

    def _show_names(self) -> None:
        """Streamer mode (§13.3) hides the username being typed and masks it in messages."""
        self.username.setEchoMode(
            QLineEdit.EchoMode.Password
            if self._registry.streamer_mode
            else QLineEdit.EchoMode.Normal
        )
        self._show_message()

    def _update_enabled(self) -> None:
        busy = self.checking
        self.add_button.setEnabled(not busy and bool(self.username.text().strip()))
        self.username.setEnabled(not busy)
        for button in self.platform_buttons.values():
            button.setEnabled(not busy)

    def _say(self, key: str, *, problem: bool = False, **params: object) -> None:
        self._message = (key, params, problem)
        self._show_message()

    def _clear_message(self) -> None:
        """Drop the last attempt's message (a running check keeps its own)."""
        if self._message is not None and not self.checking:
            self._message = None
            self._show_message()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not event.spontaneous():  # shown again, not just restored from the taskbar
            self._clear_message()

    def _show_message(self) -> None:
        if self._message is None:
            self.status.clear()
            self.status.setVisible(False)
            return
        key, params, problem = self._message
        shown = {k: self._shown_param(k, v) for k, v in params.items()}
        self.status.setText(tr(key, **shown))
        self.status.setObjectName("problems" if problem else "muted")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setVisible(True)

    def _shown_param(self, name: str, value: object) -> object:
        if isinstance(value, Platform):
            return platform_name(value)
        if name == "username" and isinstance(value, str):
            return self._registry.shown(value)
        return value

    # --- adding ----------------------------------------------------------------------------

    def submit(self) -> None:
        """Check the entered username on the selected platform and add it if it is valid."""
        username = self.username.text().strip()
        platform = self.platform
        if not username or self.checking:
            return
        listed = find_player(self._registry.players, platform, username)
        if listed is not None:
            self._say(
                tr_key("player_eval.add.duplicate"),
                problem=True,
                username=listed.username,
                platform=platform,
            )
            return

        def job(ctx: FetchContext) -> object:
            return self._validate(platform, username, ctx)

        task = FetchTask(job, self)
        # bound methods, not lambdas: those would run in the worker's thread
        task.worker.finished.connect(self._on_valid)
        task.worker.error.connect(self._on_error)
        task.worker.user_agent_error.connect(self._on_user_agent_error)
        task.done.connect(self._on_done)
        self._task = task
        self._checking = (username, platform)
        self._say(tr_key("player_eval.add.checking"), username=username, platform=platform)
        self._update_enabled()
        task.start()

    @Slot(object)
    def _on_valid(self, account: object) -> None:
        assert isinstance(account, Account)
        if not self._registry.add(account):  # the same account under another name
            self._say(
                tr_key("player_eval.add.duplicate"),
                problem=True,
                username=account.username,
                platform=account.platform,
            )
            return
        self.username.clear()
        self._say(
            tr_key("player_eval.add.added"), username=account.username, platform=account.platform
        )
        self.player_added.emit(account)

    @Slot(str)
    def _on_user_agent_error(self, detail: str) -> None:
        self._say(tr_key("player_eval.add.user_agent"), problem=True, detail=detail)

    @Slot(object)
    def _on_error(self, error: object) -> None:
        username, platform = self._checking
        if isinstance(error, AccountError):
            self._say(
                PROBLEM_KEYS[error.problem], problem=True, username=username, platform=platform
            )
        elif isinstance(error, NetworkError) and error.kind is ErrorKind.RATE_LIMITED:
            self._say(tr_key("player_eval.add.rate_limited"), problem=True, platform=platform)
        elif isinstance(error, NetworkError):
            self._say(tr_key("player_eval.add.try_later"), problem=True, platform=platform)
        else:
            self._say(tr_key("player_eval.add.failed"), problem=True, error=error)

    @Slot()
    def _on_done(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.deleteLater()
        self._update_enabled()
        if self.isVisible():
            self.username.setFocus()

    def shutdown(self) -> None:
        """Stop a running check (closing the window or quitting)."""
        if self._task is not None:
            self._task.shutdown()

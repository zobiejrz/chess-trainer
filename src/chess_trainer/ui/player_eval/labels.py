"""Texts and small widgets shared by the player-evaluation views. See SPEC.md §13.12, §13.13.

Time-class and error names, number, date and age formatting, rows of segmented buttons, and
the panel shown while the User-Agent's username or email is missing or invalid (§13.7): the
same message on every page, naming the problem (never the value) with Open settings.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.clock import Instant
from chess_trainer.i18n import format_day_month_year, tr, tr_key
from chess_trainer.player_eval.adapters.base import AccountError
from chess_trainer.player_eval.engine_pass import EngineError
from chess_trainer.player_eval.http import (
    ErrorKind,
    NetworkError,
    UserAgentError,
    UserAgentProblem,
)
from chess_trainer.player_eval.report_text import (
    TIME_CLASS_KEYS,
    criteria_text,
    format_instant_day,
    format_moment,
    format_number,
    format_rating,
    games_text,
    local_time,
    missing,
    report_title,
)
from chess_trainer.ui.appearance import BAD
from chess_trainer.ui.i18n import Texts, on_language_changed

WARNING = "#b7791f"
"""Amber: a caution that does not stop anything (a small sample)."""

BLOCKED_STYLE = f"""
#problems {{ color: {BAD}; }}
#blockedPanel {{ border: 1px solid {BAD}; border-radius: 8px; background: palette(base); }}
#blockedTitle {{ font-size: 16px; font-weight: 600; color: {BAD}; }}
"""

ERROR_KEYS = {
    ErrorKind.CONNECTION: tr_key("player_eval.errors.connection"),
    ErrorKind.NOT_FOUND: tr_key("player_eval.errors.not_found"),
    ErrorKind.RATE_LIMITED: tr_key("player_eval.errors.rate_limited"),
    ErrorKind.SERVER: tr_key("player_eval.errors.server"),
    ErrorKind.HTTP: tr_key("player_eval.errors.unexpected"),
    ErrorKind.BAD_RESPONSE: tr_key("player_eval.errors.unexpected"),
    ErrorKind.BUDGET: tr_key("player_eval.errors.budget"),
}
MINUTE_MS = 60_000
HOUR_MS = 60 * MINUTE_MS
DAY_MS = 24 * HOUR_MS


def format_updated(at: Instant) -> str:
    moment = local_time(at.ts_ms, at.utc_offset_s)
    time = tr("player_eval.summary.time", hour=moment.hour, minute=moment.minute)
    return tr("player_eval.summary.updated", date=format_day_month_year(moment.date()), time=time)


def format_age(age_ms: int) -> str:
    """ "just now", "5 minutes ago", "3 hours ago", "2 days ago"."""
    if age_ms < MINUTE_MS:
        return tr("player_eval.age.now")
    if age_ms < HOUR_MS:
        return tr("player_eval.age.minutes", count=age_ms // MINUTE_MS)
    if age_ms < DAY_MS:
        return tr("player_eval.age.hours", count=age_ms // HOUR_MS)
    return tr("player_eval.age.days", count=age_ms // DAY_MS)


def error_reason(error: object) -> str:
    if isinstance(error, NetworkError):
        return tr(ERROR_KEYS[error.kind])
    if isinstance(error, AccountError):
        return tr("player_eval.errors.not_found")
    if isinstance(error, EngineError):
        return tr("player_eval.errors.engine")
    return tr("player_eval.errors.unexpected")


USER_AGENT_PROBLEM_KEYS = {
    UserAgentProblem.NO_USERNAME: tr_key("player_eval.ua.no_username"),
    UserAgentProblem.NO_EMAIL: tr_key("player_eval.ua.no_email"),
    UserAgentProblem.BAD_USERNAME: tr_key("player_eval.ua.bad_username"),
    UserAgentProblem.BAD_EMAIL: tr_key("player_eval.ua.bad_email"),
}


class BlockedPanel(QFrame):
    """ "User agent not set up", the problem and Open settings (§13.7)."""

    settings_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("blockedPanel")
        self._texts = Texts()
        self._error: UserAgentError | None = None
        self.title = QLabel()
        self.title.setObjectName("blockedTitle")
        self._texts.bind(self.title.setText, "player_eval.ua.title")
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.settings_button = QPushButton()
        self._texts.bind(self.settings_button.setText, "player_eval.ua.open_settings")
        self.settings_button.setAutoDefault(False)
        self.settings_button.clicked.connect(self.settings_requested)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.addWidget(self.title)
        layout.addWidget(self.text)
        layout.addWidget(self.settings_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.set_error(None)
        on_language_changed(self, self.retranslate)

    @property
    def error(self) -> UserAgentError | None:
        return self._error

    def set_error(self, error: UserAgentError | None) -> None:
        self._error = error
        self.retranslate()
        self.setVisible(error is not None)

    def retranslate(self) -> None:
        self._texts.apply()
        error = self._error
        self.text.setText(
            ""
            if error is None
            else tr("player_eval.ua.text", problem=tr(USER_AGENT_PROBLEM_KEYS[error.problem]))
        )


def segments(
    texts: Texts, choices: list[tuple[object, str]], parent: QWidget
) -> tuple[QButtonGroup, dict[object, QPushButton], QHBoxLayout]:
    """A row of exclusive toggle buttons, one per `(choice, key)`: `key` an i18n key bound in
    `texts`, or a number shown as is. Styled by the page's `#segment` rules."""
    group = QButtonGroup(parent)
    group.setExclusive(True)
    buttons: dict[object, QPushButton] = {}
    row = QHBoxLayout()
    row.setSpacing(0)
    for index, (choice, key) in enumerate(choices):
        button = QPushButton()
        if key.startswith("player_eval."):
            texts.bind(button.setText, key)
        else:
            button.setText(key)  # a number
        button.setObjectName("segment")
        button.setCheckable(True)
        button.setAutoDefault(False)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        if index == 0:
            button.setProperty("position", "first")
        elif index == len(choices) - 1:
            button.setProperty("position", "last")
        group.addButton(button)
        buttons[choice] = button
        row.addWidget(button)
    row.addStretch(1)
    return group, buttons, row


__all__ = [
    "BLOCKED_STYLE",
    "TIME_CLASS_KEYS",
    "USER_AGENT_PROBLEM_KEYS",
    "WARNING",
    "BlockedPanel",
    "criteria_text",
    "error_reason",
    "format_age",
    "format_instant_day",
    "format_moment",
    "format_number",
    "format_rating",
    "format_updated",
    "games_text",
    "missing",
    "report_title",
    "segments",
]

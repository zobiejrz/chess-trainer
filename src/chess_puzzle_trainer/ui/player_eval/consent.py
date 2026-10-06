"""The download consent popup (DESIGN §8, SPEC.md §13.13).

Allow downloads and builds; Deny builds from the cache; Cancel stops. "Don't ask again" makes
Allow the setting `always` and Deny `never`; with Cancel it is ignored.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chess_puzzle_trainer.i18n import tr
from chess_puzzle_trainer.player_eval.jobs.report_job import Consent, ConsentRequest, Estimate
from chess_puzzle_trainer.settings import DownloadPolicy, SettingsStore


@dataclass(frozen=True, slots=True)
class ConsentAnswer:
    consent: Consent
    remember: bool = False


AskConsent = Callable[[ConsentRequest], ConsentAnswer]


def estimate_text(estimate: Estimate) -> str:
    """ "~N requests, ~M games to analyze" (games to download when known)."""
    parts = [tr("player_eval.estimate.requests", count=estimate.requests)]
    if estimate.games_to_download is not None:
        parts.append(tr("player_eval.estimate.download", count=estimate.games_to_download))
    parts.append(tr("player_eval.estimate.analyse", count=estimate.games_to_analyse))
    minutes = max(1, round(estimate.seconds / 60))
    parts.append(tr("player_eval.estimate.minutes", count=minutes))
    return tr("player_eval.estimate.joiner").join(parts)


def remember_answer(settings: SettingsStore, answer: ConsentAnswer) -> None:
    """Store "Don't ask again": Allow → `always`, Deny → `never`; Cancel stores nothing."""
    if not answer.remember or answer.consent is Consent.CANCEL:
        return
    policy = DownloadPolicy.ALWAYS if answer.consent is Consent.ALLOW else DownloadPolicy.NEVER
    settings.update(player_eval_download=policy)


class ConsentDialog(QDialog):
    def __init__(self, request: ConsentRequest, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("player_eval.consent.title"))
        self.answer = ConsentAnswer(Consent.CANCEL)
        missing = request.requested_games
        text = QLabel(
            tr(
                "player_eval.consent.text",
                cached=request.cached_games,
                requested=missing if missing is not None else request.cached_games,
            )
            if missing is not None
            else tr("player_eval.consent.text_window", cached=request.cached_games)
        )
        text.setWordWrap(True)
        estimate = QLabel(estimate_text(request.estimate))
        estimate.setObjectName("muted")
        estimate.setWordWrap(True)
        self.remember_box = QCheckBox(tr("player_eval.consent.remember"))
        self.allow_button = QPushButton(tr("player_eval.consent.allow"))
        self.allow_button.setObjectName("primaryButton")
        self.allow_button.setDefault(True)
        self.deny_button = QPushButton(tr("player_eval.consent.deny"))
        self.deny_button.setAutoDefault(False)
        self.cancel_button = QPushButton(tr("common.cancel"))
        self.cancel_button.setAutoDefault(False)
        self.allow_button.clicked.connect(lambda: self._answer(Consent.ALLOW))
        self.deny_button.clicked.connect(lambda: self._answer(Consent.DENY))
        self.cancel_button.clicked.connect(lambda: self._answer(Consent.CANCEL))
        buttons = QHBoxLayout()
        buttons.addWidget(self.remember_box)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.deny_button)
        buttons.addWidget(self.allow_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(12)
        layout.addWidget(text)
        layout.addWidget(estimate)
        layout.addLayout(buttons)

    def _answer(self, consent: Consent) -> None:
        if consent is Consent.CANCEL:
            self.reject()
            return
        self.answer = ConsentAnswer(consent, self.remember_box.isChecked())
        self.accept()

    def reject(self) -> None:
        """Cancel, Escape and the window's close button: the checkbox is ignored."""
        self.answer = ConsentAnswer(Consent.CANCEL)
        super().reject()


def qt_ask_consent(parent: QWidget) -> AskConsent:
    def ask(request: ConsentRequest) -> ConsentAnswer:
        dialog = ConsentDialog(request, parent)
        dialog.exec()
        answer = dialog.answer
        dialog.deleteLater()
        return answer

    return ask

"""The first-launch language picker. See SPEC.md §8.1.

Shown once, before the main window, when more than one language is available. Choosing a
language in the list switches to it at once, so the dialog itself reads in the language being
considered; the choice is saved when the dialog closes, however it is closed.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QLocale, Qt
from PySide6.QtWidgets import QDialog, QLabel, QListWidget, QPushButton, QVBoxLayout, QWidget

from chess_puzzle_trainer import APP_NAME
from chess_puzzle_trainer.i18n import (
    Language,
    available_languages,
    match_language,
    set_language,
)
from chess_puzzle_trainer.settings import SettingsStore
from chess_puzzle_trainer.ui.i18n import Texts, on_language_changed


class LanguageDialog(QDialog):
    """A list of languages by their own names; selecting one previews it."""

    def __init__(
        self, languages: Sequence[Language], selected: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._texts = Texts()
        self._texts.bind(self.setWindowTitle, "language.title")
        self.prompt_label = QLabel()
        self.prompt_label.setWordWrap(True)
        self._texts.bind(self.prompt_label.setText, "language.prompt", app=APP_NAME)
        self.language_list = QListWidget()
        for language in languages:
            self.language_list.addItem(language.name)
            item = self.language_list.item(self.language_list.count() - 1)
            item.setData(Qt.ItemDataRole.UserRole, language.code)
            item.setToolTip(language.english_name)
        self.continue_button = QPushButton()
        self.continue_button.setObjectName("primaryButton")
        self.continue_button.setDefault(True)
        self._texts.bind(self.continue_button.setText, "language.continue")
        self.continue_button.clicked.connect(self.accept)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 16)
        layout.setSpacing(12)
        layout.addWidget(self.prompt_label)
        layout.addWidget(self.language_list, 1)
        layout.addWidget(self.continue_button, 0, Qt.AlignmentFlag.AlignRight)
        self.resize(380, 360)

        codes = [language.code for language in languages]
        self.language_list.setCurrentRow(codes.index(selected) if selected in codes else 0)
        self.language_list.currentRowChanged.connect(self._preview)
        self._preview()
        on_language_changed(self, self._texts.apply)

    @property
    def selected_code(self) -> str | None:
        item = self.language_list.currentItem()
        code = None if item is None else item.data(Qt.ItemDataRole.UserRole)
        return code if isinstance(code, str) else None

    def _preview(self) -> None:
        code = self.selected_code
        if code is not None:
            set_language(code)


def pick_language_on_first_launch(
    settings: SettingsStore,
    *,
    run: Callable[[LanguageDialog], object] = LanguageDialog.exec,
    system_locale: str | None = None,
) -> bool:
    """Show the language picker unless it has been shown before (§8.1); whether it was shown.

    With a single language there is nothing to choose, so the picker waits (unrecorded) until a
    second language is installed. `system_locale` (default: the system's, e.g. `de_DE`) picks
    the initial selection when it matches a language.
    """
    if settings.current.language_picker_shown:
        return False
    languages = available_languages()
    if len(languages) < 2:
        return False
    locale_name = QLocale.system().name() if system_locale is None else system_locale
    codes = [language.code for language in languages]
    initial = match_language(locale_name, codes) or settings.current.language
    dialog = LanguageDialog(languages, initial)
    try:
        run(dialog)
        chosen = dialog.selected_code or settings.current.language
    finally:
        dialog.deleteLater()
    settings.update(language=chosen, language_picker_shown=True)
    return True

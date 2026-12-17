"""The About dialog of a puzzle set, an opening or an opening folder. See SPEC.md §8 and §14.10.

Modal: "About <name>", its sections stacked in a scroll area, and Close. The contents come from
the Qt-free builders (`storage.set_info`, `openings.about`); this dialog only lays them out. It
changes nothing, except a puzzle set's mistakes: its Mistakes section counts the puzzles to
correct, and a danger zone at the bottom (unless the caller gives no way to clear them) clears
them after asking. A defined field the file lacks shows "—". Every value but the description
(prose, word-wrapped) is one line per item, elided to the width it has (re-elided on every
resize; a path in the middle, so its file name stays) with the whole value in the tooltip;
digests show their start. The copy and file-manager buttons stay at the right of their row, and
the dialog never scrolls sideways. Not the app's own About (`about_dialog.py`).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QGuiApplication, QResizeEvent
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import chesscore
from chess_trainer.i18n import format_day_month_year_time, tr, tr_key
from chess_trainer.openings.about import FolderInfo, OpeningInfo
from chess_trainer.storage.set_info import MistakesInfo, SetInfo
from chess_trainer.ui.appearance import BAD
from chess_trainer.ui.dialogs import QtDialogs
from chess_trainer.ui.formatting import format_size

type AboutContent = SetInfo | OpeningInfo | FolderInfo
"""What the dialog shows: a puzzle set, an opening or an opening folder."""
type InfoViewer = Callable[[AboutContent], object]
"""Shows an About (the modal dialog; tests pass a recorder)."""
type Confirm = Callable[[str, str, str], bool]
"""`(title, text, action)` → whether the user accepted; Cancel is the default."""

MISSING = "—"
"""A defined value the file lacks, or one that cannot be read."""
DIGEST_SHOWN = 12
"""The hex characters of a digest shown; the rest is in the tooltip and the copy."""
MIN_VALUE_CHARACTERS = 8
"""The least room a value has (in average characters), so an elided value still shows a part."""
CUSTOM_FIELD_FORMAT = "custom:{}"
"""The field (in `values`) of a custom metadata key."""
WIDTH = 560
HEIGHT = 600

_STYLE = f"""
#sectionTitle {{ font-size: 15px; font-weight: 600; }}
#dangerTitle {{ font-size: 15px; font-weight: 600; color: {BAD}; }}
#fieldName {{ color: palette(placeholder-text); }}
"""

DEFINED_NAMES = {
    "description": tr_key("set_info.description"),
    "source": tr_key("set_info.source"),
    "author": tr_key("set_info.author"),
    "license": tr_key("set_info.license"),
    "created": tr_key("set_info.created"),
}


def _moment(ts_ms: int | None) -> str:
    """`ts_ms` in this computer's local time, `3 Oct 2026, 14:05`; "—" if unknown."""
    if ts_ms is None:
        return MISSING
    return format_day_month_year_time(datetime.fromtimestamp(ts_ms / 1000))


class ElidedLabel(QLabel):
    """Plain text, each line elided to the label's width (again on every resize), the whole
    text in the tooltip. Its minimum width is a few characters whatever the text, so the layout
    decides how wide it is."""

    def __init__(
        self,
        text: str,
        mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight,
        tip: str | None = None,
    ) -> None:
        super().__init__()
        self._full = text
        self._mode = mode
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setToolTip(text if tip is None else tip)
        self._elide()

    def full_text(self) -> str:
        return self._full

    def set_full_text(self, text: str) -> None:
        self._full = text
        self.setToolTip(text)
        self._elide()

    def sizeHint(self) -> QSize:
        metrics = self.fontMetrics()
        lines = self._full.split("\n")
        width = max(metrics.horizontalAdvance(line) for line in lines)
        margins = self.contentsMargins()
        return QSize(
            width + margins.left() + margins.right(),
            metrics.lineSpacing() * len(lines) + margins.top() + margins.bottom(),
        )

    def minimumSizeHint(self) -> QSize:
        least = self.fontMetrics().averageCharWidth() * MIN_VALUE_CHARACTERS
        return QSize(min(least, self.sizeHint().width()), self.sizeHint().height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        metrics, width = self.fontMetrics(), max(0, self.contentsRect().width())
        lines = (metrics.elidedText(line, self._mode, width) for line in self._full.split("\n"))
        self.setText("\n".join(lines))


def open_in_file_manager(path: Path) -> object:
    """The settings dialog's, imported when used (the home screen loads this module)."""
    from chess_trainer.ui.settings_dialog import open_in_file_manager as open_folder

    return open_folder(path)


def qt_info_viewer(
    parent: QWidget, open_folder: Callable[[Path], object] = open_in_file_manager
) -> InfoViewer:
    """Shows the modal About dialog over `parent`."""

    def show(content: AboutContent) -> None:
        SetInfoDialog(content, parent, open_folder=open_folder).exec()

    return show


class SetInfoDialog(QDialog):
    """The About of a set, an opening or a folder. Each value label is in `values` and each
    copy button in `copy_buttons`, both by field (e.g. "set_id", "custom:event"). `confirm`
    asks before the mistakes are cleared (default: a Qt message box)."""

    def __init__(
        self,
        content: AboutContent,
        parent: QWidget | None = None,
        *,
        open_folder: Callable[[Path], object] = open_in_file_manager,
        confirm: Confirm | None = None,
    ) -> None:
        super().__init__(parent)
        self._open_folder = open_folder
        self._confirm = confirm or QtDialogs(self).confirm
        self._name = content.name
        self.values: dict[str, QLabel] = {}
        self.copy_buttons: dict[str, QPushButton] = {}
        self.section_titles: list[QLabel] = []
        self.show_button: QPushButton | None = None
        """"Show in file manager"; `None` for a built-in set."""
        self.clear_button: QPushButton | None = None
        """The danger zone's "Clear mistakes…"; `None` without one."""
        self._mistakes: MistakesInfo | None = None
        self.setWindowTitle(tr("set_info.title", name=content.name))
        self.setStyleSheet(_STYLE)
        self.resize(WIDTH, HEIGHT)

        column = QWidget()
        column_layout = QVBoxLayout(column)
        column_layout.setContentsMargins(20, 16, 20, 16)
        self._grid = QGridLayout()
        """Every section's rows, so the values line up: the name, then the value and its buttons."""
        self._grid.setHorizontalSpacing(14)
        self._grid.setVerticalSpacing(6)
        self._grid.setColumnStretch(1, 1)
        column_layout.addLayout(self._grid)
        if isinstance(content, FolderInfo):
            self._folder(content)
        elif isinstance(content, OpeningInfo):
            self._general(content.set, content)
            self._eco(content)
            self._technical(content.set, opening=True)
        else:
            self._general(content, None)
            if content.mistakes is not None:
                self._show_mistakes(content.mistakes)
            self._technical(content, opening=False)
            if content.mistakes is not None and content.mistakes.clear is not None:
                column_layout.addLayout(self._danger_zone())
        column_layout.addStretch(1)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setWidget(column)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # never narrower than the names and buttons (the values ask for no width): no sideways
        # scrolling, the buttons always in view
        scroll_bar = self.scroll_area.verticalScrollBar().sizeHint().width()
        self.scroll_area.setMinimumWidth(column.minimumSizeHint().width() + scroll_bar)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        self.close_button = buttons.button(QDialogButtonBox.StandardButton.Close)
        self.close_button.setText(tr("set_info.close"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 12)
        layout.addWidget(self.scroll_area, 1)
        button_row = QHBoxLayout()
        button_row.setContentsMargins(20, 0, 20, 0)
        button_row.addWidget(buttons)
        layout.addLayout(button_row)

    def value(self, field: str) -> str:
        """The whole text of `field` (an elided label may show less of it)."""
        label = self.values[field]
        return label.full_text() if isinstance(label, ElidedLabel) else label.text()

    # --- sections --------------------------------------------------------------------------

    def _general(self, info: SetInfo, opening: OpeningInfo | None) -> None:
        general = info.general
        self._section(tr("set_info.general"))
        self._row("name", tr("set_info.name"), general.name)
        if opening is not None:
            side = (
                tr_key("set_info.white")
                if opening.side == chesscore.WHITE
                else tr_key("set_info.black")
            )
            self._row("side", tr("set_info.side"), tr(side))
        for key, value in general.defined:
            self._row(key, tr(DEFINED_NAMES[key]), value)
        if opening is not None:
            self._row("fen", tr("set_info.fen"), opening.fen, copy=opening.fen)
        count_key = tr_key("set_info.line_count") if opening else tr_key("set_info.puzzle_count")
        sections = "\n".join(
            tr(
                "set_info.section",
                label=section.label,
                tier=section.tier,
                count=tr(count_key, count=section.count),
            )
            for section in general.sections
        )
        self._row("sections", tr("set_info.sections"), sections)
        for key, value in general.custom:
            self._row(CUSTOM_FIELD_FORMAT.format(key), key, value)

    def _show_mistakes(self, mistakes: MistakesInfo) -> None:
        """The Mistakes section: the set's puzzles to correct (§5.5), its only statistic."""
        self._mistakes = mistakes
        self._section(tr("set_info.mistakes"))
        count = tr("set_info.puzzle_count", count=mistakes.to_correct)
        self._row("to_correct", tr("set_info.to_correct"), count)

    def _danger_zone(self) -> QVBoxLayout:
        """ "Clear mistakes…" under a red title, at the bottom (§8)."""
        title = QLabel(tr("set_info.danger_zone"))
        title.setObjectName("dangerTitle")
        title.setContentsMargins(0, 20, 0, 2)
        note = QLabel(tr("set_info.clear_note"))
        note.setObjectName("fieldName")
        note.setWordWrap(True)
        button = self.clear_button = QPushButton(tr("set_info.clear_mistakes"))
        button.setObjectName("dangerButton")
        button.setAutoDefault(False)
        button.clicked.connect(self.clear_mistakes)
        self._show_clear()
        row = QHBoxLayout()
        row.addWidget(note, 1)
        row.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.addWidget(title)
        column.addLayout(row)
        return column

    def clear_mistakes(self) -> None:
        """Ask (Cancel by default), then clear the set's mistakes and show the count of none."""
        mistakes = self._mistakes
        if mistakes is None or mistakes.clear is None:
            return
        if not self._confirm(
            tr("set_info.clear_title"),
            tr("set_info.clear_text", set=self._name),
            tr("set_info.clear_confirm"),
        ):
            return
        if not mistakes.clear():
            return
        self._mistakes = MistakesInfo(0, mistakes.clear)
        label = self.values["to_correct"]
        assert isinstance(label, ElidedLabel)
        label.set_full_text(tr("set_info.puzzle_count", count=0))
        self._show_clear()

    def _show_clear(self) -> None:
        """Clear is offered while there is something to clear."""
        if self.clear_button is not None and self._mistakes is not None:
            self.clear_button.setEnabled(self._mistakes.to_correct > 0)

    def _eco(self, opening: OpeningInfo) -> None:
        eco = opening.eco
        self._section(tr("set_info.eco"))
        self._row("trunk", tr("set_info.trunk"), eco.trunk)
        reached = "\n".join(
            tr("set_info.reached_name", name=n.name, count=n.lines) for n in eco.reached
        )
        self._row("reached", tr("set_info.reached"), reached or None)

    def _technical(self, info: SetInfo, *, opening: bool) -> None:
        tech = info.technical
        self._section(tr("set_info.technical"))
        self._row("set_id", tr("set_info.set_id"), str(tech.set_id), copy=str(tech.set_id))
        self._row("version", tr("set_info.version"), tech.version)
        kind = tr_key("set_info.built_in") if tech.bundled else tr_key("set_info.user_file")
        self._row("kind", tr("set_info.kind"), tr(kind))
        if tech.path is None:
            self._row("file_name", tr("set_info.file_name"), None)
            self._row("path", tr("set_info.path"), tr("set_info.path_built_in"))
        else:
            path = str(tech.path)
            self._row("file_name", tr("set_info.file_name"), tech.path.name)
            folder = tech.path.parent
            self._row("path", tr("set_info.path"), path, copy=path, show=folder)
        size = None if tech.size is None else format_size(tech.size)
        self._row("size", tr("set_info.size"), size)
        self._row("modified", tr("set_info.modified"), _moment(tech.modified_ms))
        self._row("first_seen", tr("set_info.first_seen"), _moment(tech.first_seen_ms))
        self._digest("content_digest", tr("set_info.content_digest"), tech.content_digest)
        self._digest("lines_digest", tr("set_info.lines_digest"), tech.lines_digest)

    def _folder(self, folder: FolderInfo) -> None:
        self._section(tr("set_info.totals"))
        self._row(
            "openings",
            tr("set_info.openings"),
            tr(
                "set_info.openings_value",
                loaded=tr("set_info.loaded", count=folder.loaded),
                missing=tr("set_info.missing", count=folder.missing),
            ),
        )
        self._row("white_lines", tr("set_info.white_lines"), f"{folder.white_lines:,}")
        self._row("black_lines", tr("set_info.black_lines"), f"{folder.black_lines:,}")
        self._row("lines", tr("set_info.total_lines"), f"{folder.lines:,}")
        self._section(tr("set_info.technical"))
        folder_id = str(folder.folder_id)
        self._row("folder_id", tr("set_info.folder_id"), folder_id, copy=folder_id)
        icon = None if folder.icon is None else str(folder.icon)
        self._row("icon", tr("set_info.icon"), icon, path=True)
        file = str(folder.file)
        self._row(
            "openings_file",
            tr("set_info.openings_file"),
            file,
            copy=file,
            show=folder.directory,
        )

    # --- rows ------------------------------------------------------------------------------

    def _section(self, title: str) -> None:
        label = QLabel(title)
        label.setObjectName("sectionTitle")
        label.setContentsMargins(0, 14 if self.section_titles else 0, 0, 2)
        self._grid.addWidget(label, self._grid.rowCount(), 0, 1, 2)
        self.section_titles.append(label)

    def _row(
        self,
        field: str,
        name: str,
        value: str | None,
        *,
        copy: str | None = None,
        tip: str | None = None,
        show: Path | None = None,
        path: bool = False,
    ) -> QLabel:
        """A field's name and its value ("—" if `None`), elided (in the middle for a path,
        `path` or a row with `show`) except the description; at the right, with `copy` a
        button copying it and with `show` "Show in file manager" opening that folder."""
        grid = self._grid
        row = grid.rowCount()
        key = QLabel(name)
        key.setObjectName("fieldName")
        key.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        text = MISSING if value is None or not value.strip() else value
        shown: QLabel
        if field == "description":  # prose to read: wrapped, never elided
            shown = QLabel(text)
            shown.setWordWrap(True)
            shown.setTextFormat(Qt.TextFormat.PlainText)
            shown.setMinimumWidth(1)  # a long word is cut rather than widening the dialog
        else:
            middle = path or show is not None
            mode = Qt.TextElideMode.ElideMiddle if middle else Qt.TextElideMode.ElideRight
            shown = ElidedLabel(text, mode, tip)
        shown.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        shown.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        grid.addWidget(key, row, 0)
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        buttons.setAlignment(Qt.AlignmentFlag.AlignTop)
        if copy is not None:
            whole = copy
            button = self._button(tr("set_info.copy"), lambda: _copy(whole))
            button.setToolTip(tr("set_info.copy_tip"))
            buttons.addWidget(button)
            self.copy_buttons[field] = button
        if show is not None:
            folder = show
            self.show_button = self._button(
                tr("set_info.show_in_file_manager"), lambda: self._open_folder(folder)
            )
            buttons.addWidget(self.show_button)
        if buttons.count():  # the value takes what the row's own buttons leave
            buttons.insertWidget(0, shown, 1)
            grid.addLayout(buttons, row, 1)
        else:
            grid.addWidget(shown, row, 1)
        self.values[field] = shown
        return shown

    def _digest(self, field: str, name: str, digest: str) -> None:
        self._row(field, name, digest[:DIGEST_SHOWN] + "…", copy=digest, tip=digest)

    @staticmethod
    def _button(text: str, action: Callable[[], object]) -> QPushButton:
        button = QPushButton(text)
        button.setAutoDefault(False)
        button.clicked.connect(lambda _checked=False: action())
        return button


def _copy(text: str) -> None:
    clipboard = QGuiApplication.clipboard()
    if clipboard is not None:
        clipboard.setText(text)

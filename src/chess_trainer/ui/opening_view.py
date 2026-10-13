"""The opening training page and an opening folder's page. See SPEC.md §14.4 and §14.7.

One card per opening in the user's openings folder, under "Playing as White" then "Playing as
Black" (alphabetical; an empty side has no header): a thumbnail of the representative position
from the user's side, the name, and the learn and practice progress as one two-layer bar with
"learn% / practice%" under it. "Train" (or a click on the card) asks for the opening to be
trained; beside the title, "Import Opening" opens the openings folder in the file manager,
"Statistics" the opening statistics and "New folder" the dialog that makes an opening folder.
The folders are cards under "Folders" at the top; a folder's page shows the same side sections
with only the folder's openings, "Play as White" and "Play as Black" to practise its repertoire
from the first move (§14.8), and "Edit folder" to rename it, change its openings or delete it.
The folder is rescanned and the progress reread each time a page shows, while it is shown
when a file in the folder changes, and before an opening is trained, so a card never trains a
version of its file that is gone (§14.2, §14.4).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Protocol

import chess
from PySide6.QtCore import QFileSystemWatcher, QPointF, QRectF, QSizeF, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QMouseEvent, QPainter, QPalette, QPixmap, QShowEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer.i18n import tr, tr_key
from chess_trainer.openings import (
    FOLDERS_FILE,
    FolderError,
    FolderScan,
    FolderStore,
    Opening,
    OpeningFolder,
    OpeningProgress,
    OpeningScan,
    SideGroup,
    by_side,
    conflicts,
    sort_key,
)
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.settings import Settings, SettingsStore
from chess_trainer.storage import StorageError
from chess_trainer.ui.board_card import THUMBNAIL, BoardCard, card_page
from chess_trainer.ui.dialogs import Dialogs, QtDialogs
from chess_trainer.ui.dual_progress import DualProgressBar
from chess_trainer.ui.formatting import SIDE_NAMES, format_score
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.mini_board import MiniBoards
from chess_trainer.ui.opening_folder_dialog import (
    FolderAction,
    FolderChooser,
    FolderEditor,
    FolderRequest,
    qt_folder_chooser,
    qt_folder_editor,
)
from chess_trainer.ui.settings_dialog import open_in_file_manager
from chess_trainer.ui.theme import board_theme
from chess_trainer.ui.widgets import FlowLayout

_log = logging.getLogger(__name__)

_STYLE = """
#title { font-size: 22px; font-weight: 600; }
#sideName { font-size: 16px; font-weight: 600; }
#openingCard { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
#openingCard:hover { border-color: palette(dark); }
#cardName { font-weight: 600; }
#statsButton { padding: 8px 12px; }
#empty { font-size: 15px; color: palette(placeholder-text); }
"""

PLAY_TEXTS = {
    chess.WHITE: (
        tr_key("openings.repertoire.play_white"),
        tr_key("openings.repertoire.play_white_tip"),
        tr_key("openings.repertoire.no_white_tip"),
    ),
    chess.BLACK: (
        tr_key("openings.repertoire.play_black"),
        tr_key("openings.repertoire.play_black_tip"),
        tr_key("openings.repertoire.no_black_tip"),
    ),
}
"""Each side's "Play as" button text, its tooltip, and its tooltip without an opening."""

RESCAN_DELAY_MS = 250
"""A burst of file-system changes (a file written via a temporary file) rescans once."""
MOSAIC_GAP = 4
"""Between the positions of a folder card's 2x2 mosaic, in logical pixels."""


class OpeningSource(Protocol):
    """What the page needs of the openings (`OpeningLibrary` implements it)."""

    @property
    def directory(self) -> Path: ...

    def scan(self) -> OpeningScan: ...


Progress = Callable[[Opening], OpeningProgress]
"""An opening's learn and practice progress (§14.3)."""


def _left_click(widget: QWidget, event: QMouseEvent) -> bool:
    return event.button() == Qt.MouseButton.LeftButton and widget.rect().contains(
        event.position().toPoint()
    )


class OpeningCard(BoardCard):
    """One opening: thumbnail, name, learn and practice progress ("learn% / practice%") and
    "Train"."""

    train_requested = Signal(object)
    """The `Opening`."""

    def __init__(self, opening: Opening, parent: QWidget | None = None) -> None:
        super().__init__("openingCard", parent)
        self.opening = opening
        self._progress: OpeningProgress | None = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.name_label.setText(opening.name)
        self.name_label.setToolTip(opening.name)
        self.progress_bar = DualProgressBar()
        self.progress_label = QLabel()
        self.progress_label.setObjectName("muted")
        self.train_button = QPushButton()
        self.train_button.setObjectName("primaryButton")
        self.train_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.train_button.clicked.connect(self._train)
        self.body.addWidget(self.progress_bar)
        self.body.addWidget(self.progress_label)
        self.body.addWidget(self.train_button)
        self.retranslate()

    def set_progress(self, progress: OpeningProgress | None) -> None:
        self._progress = progress
        self.retranslate()

    def retranslate(self) -> None:
        progress = self._progress
        learn = 0.0 if progress is None else progress.learn
        practice = 0.0 if progress is None else progress.practice
        self.progress_bar.set_values(learn, practice)
        self.progress_label.setText(
            tr("openings.card_progress", learn=format_score(learn), practice=format_score(practice))
        )
        self.progress_label.setToolTip(self.progress_bar.toolTip())
        self.train_button.setText(tr("openings.train"))
        self.train_button.setToolTip(tr("openings.train_tip", name=self.opening.name))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if _left_click(self, event):
            self._train()
        super().mouseReleaseEvent(event)

    def _train(self) -> None:
        self.train_requested.emit(self.opening)


class FolderCard(BoardCard):
    """One opening folder: a mosaic of up to four of its openings' positions, the name, the
    number of its openings that are loaded and "Open"."""

    open_requested = Signal(object)
    """The `OpeningFolder`."""

    def __init__(
        self, folder: OpeningFolder, openings: Iterable[Opening], parent: QWidget | None = None
    ) -> None:
        super().__init__("openingCard", parent)
        self.folder = folder
        self.openings = sorted(openings, key=lambda o: (not o.side, sort_key(o)))
        """The folder's loaded openings, White's first, alphabetically."""
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.name_label.setText(folder.name)
        self.name_label.setToolTip(folder.name)
        self.count_label = QLabel()
        self.count_label.setObjectName("muted")
        self.open_button = QPushButton()
        self.open_button.setObjectName("primaryButton")
        self.open_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_button.clicked.connect(self._open)
        self.body.addWidget(self.count_label)
        self.body.addWidget(self.open_button)
        self.retranslate()

    def retranslate(self) -> None:
        self.count_label.setText(tr("openings.folder_count", count=len(self.openings)))
        self.open_button.setText(tr("openings.open_folder_card"))
        self.open_button.setToolTip(tr("openings.open_folder_card_tip", name=self.folder.name))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if _left_click(self, event):
            self._open()
        super().mouseReleaseEvent(event)

    def _open(self) -> None:
        self.open_requested.emit(self.folder)


class _CardSection(QWidget):
    """A header over cards, which wrap onto further lines."""

    def __init__(self, title: str, cards: Iterable[QWidget]) -> None:
        super().__init__()
        self.name_label = QLabel(title)
        self.name_label.setObjectName("sideName")
        self.cards_layout = FlowLayout(spacing=12)
        for card in cards:
            self.cards_layout.addWidget(card)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.name_label)
        layout.addLayout(self.cards_layout)


class SideSection(_CardSection):
    """A side's header over its openings' cards."""

    def __init__(self, group: SideGroup, cards: list[OpeningCard]) -> None:
        super().__init__(tr(SIDE_NAMES[group.side]), cards)
        self.side = group.side
        self.cards = cards

    def retranslate(self) -> None:
        self.name_label.setText(tr(SIDE_NAMES[self.side]))
        for card in self.cards:
            card.retranslate()


class FolderSection(_CardSection):
    """ "Folders" over the folders' cards (§14.7)."""

    def __init__(self, cards: list[FolderCard]) -> None:
        super().__init__(tr("openings.folders"), cards)
        self.cards = cards

    def retranslate(self) -> None:
        self.name_label.setText(tr("openings.folders"))
        for card in self.cards:
            card.retranslate()


def _clear(layout: QVBoxLayout) -> None:
    while (item := layout.takeAt(0)) is not None:
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()


class _OpeningPage(QWidget):
    """What both pages share: the scan of the openings folder (watched while shown), a side
    section per side with the openings' cards, their progress and thumbnails, and training.
    Subclasses lay the page out around `_sections_layout` and say which openings it shows."""

    train_requested = Signal(object)
    """Train that `Opening` (§14.5)."""

    def __init__(
        self,
        openings: OpeningSource,
        progress: Progress,
        settings: SettingsStore,
        piece_sets: PieceSetScan,
        parent: QWidget | None,
    ) -> None:
        super().__init__(parent)
        self._openings = openings
        self._progress = progress
        self._settings = settings
        self._piece_sets = piece_sets
        self._texts = Texts()
        self._scan = OpeningScan((), ())
        self._shown: tuple[Opening, ...] = ()
        self.cards: list[OpeningCard] = []
        self.sections: list[SideSection] = []
        self.mini_boards = MiniBoards(board_theme(settings.current, piece_sets))
        self._sections_layout = QVBoxLayout()
        self._sections_layout.setSpacing(24)
        self.setStyleSheet(_STYLE)

        # The folder and its files are watched so a rebuilt file shows up at once (§14.2).
        self._rescan = QTimer(self)
        self._rescan.setSingleShot(True)
        self._rescan.setInterval(RESCAN_DELAY_MS)
        self._rescan.timeout.connect(self._changed_on_disk)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(lambda _path: self._rescan.start())
        self._watcher.fileChanged.connect(lambda _path: self._rescan.start())
        unsubscribe = settings.subscribe(self.apply_settings)
        self.destroyed.connect(lambda: unsubscribe())
        on_language_changed(self, self.retranslate)

    # --- public ----------------------------------------------------------------------------

    @property
    def openings(self) -> tuple[Opening, ...]:
        """The openings the page shows."""
        return self._shown

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        """Rescan the folder, rebuild the cards and reread the progress."""
        self._show_scan(self._openings.scan())

    def update_progress(self) -> None:
        """Reread every card's progress from the event log."""
        for card in self.cards:
            progress: OpeningProgress | None
            try:
                progress = self._progress(card.opening)
            except (sqlite3.Error, StorageError):
                _log.exception("reading the progress of opening %s failed", card.opening.name)
                progress = None
            card.set_progress(progress)

    def retranslate(self) -> None:
        self._texts.apply()
        for section in self.sections:
            section.retranslate()

    def apply_settings(self, settings: Settings) -> None:
        if self.mini_boards.set_theme(board_theme(settings, self._piece_sets)):
            self._render_thumbnails()

    def set_piece_sets(self, piece_sets: PieceSetScan) -> None:
        self._piece_sets = piece_sets
        self.apply_settings(self._settings.current)

    # --- for subclasses --------------------------------------------------------------------

    def _select(self, scan: OpeningScan) -> tuple[Opening, ...]:
        """The openings of the scan the page shows."""
        return scan.openings

    def _show_scan(self, scan: OpeningScan) -> None:
        self._rescan.stop()
        self._scan = scan
        self._shown = self._select(scan)
        self._watch()
        self._build()
        self.update_progress()
        self.retranslate()

    def _build(self) -> None:
        _clear(self._sections_layout)
        self.cards, self.sections = [], []
        for group in by_side(self._shown):
            cards = []
            for opening in group.openings:
                card = OpeningCard(opening)
                card.train_requested.connect(self._train)
                cards.append(card)
            section = SideSection(group, cards)
            self.cards.extend(cards)
            self.sections.append(section)
            self._sections_layout.addWidget(section)
        self._render_thumbnails()

    def _render_thumbnails(self) -> None:
        """Each representative position from the side the user plays."""
        for card in self.cards:
            ratio = card.devicePixelRatioF() or 1.0
            board = card.opening.board
            card.board_label.setPixmap(
                self.mini_boards.pixmap(board, THUMBNAIL, ratio, card.opening.side)
            )

    # --- internals -------------------------------------------------------------------------

    def _watch(self) -> None:
        """Watch the folder and every file in it (a file rewritten in place changes no entry)."""
        folder = self._openings.directory
        wanted = {str(folder)} if folder.is_dir() else set()
        wanted |= {str(o.entry.path) for o in self._scan.openings if o.entry.path is not None}
        wanted |= {str(problem.path) for problem in self._scan.problems}
        watched = set(self._watcher.directories() + self._watcher.files())
        if stale := watched - wanted:
            self._watcher.removePaths(sorted(stale))
        if new := wanted - watched:
            self._watcher.addPaths(sorted(new))

    def _changed_on_disk(self) -> None:
        if self.isVisible():
            self.refresh()  # a hidden page rescans when it is shown again

    def _train(self, opening: Opening) -> None:
        """Train the opening as its file is now: rescan first and, if the card's set is no longer
        in the folder (its file was replaced by one with another set id), show the folder as it
        is instead of training a version that is gone (§14.4)."""
        scan = self._openings.scan()
        current = next((o for o in scan.openings if o.set_id == opening.set_id), None)
        if current is None:
            _log.info("opening %s changed on disk; page refreshed", opening.name)
            self._show_scan(scan)
            return
        self.train_requested.emit(current)


class OpeningView(_OpeningPage):
    """The opening training page (§14.4)."""

    stats_requested = Signal()
    """The user asked for the opening statistics (§14.6)."""
    folder_requested = Signal(object)
    """Show that `OpeningFolder`'s page (§14.7)."""

    def __init__(
        self,
        openings: OpeningSource,
        progress: Progress,
        settings: SettingsStore,
        piece_sets: PieceSetScan,
        parent: QWidget | None = None,
        *,
        open_folder: Callable[[Path], object] = open_in_file_manager,
        folders: FolderStore | None = None,
        choose_folder: FolderChooser | None = None,
        dialogs: Dialogs | None = None,
    ) -> None:
        """`folders` keeps the opening folders (default: `folders.json` in the openings folder);
        `choose_folder` shows the "New folder" dialog (default: the modal `FolderDialog`)."""
        super().__init__(openings, progress, settings, piece_sets, parent)
        self._open_folder = open_folder
        self._folders = folders or FolderStore(openings.directory / FOLDERS_FILE)
        self._choose_folder = choose_folder or qt_folder_chooser(self)
        self._dialogs: Dialogs = dialogs or QtDialogs(self)
        self._folder_scan = FolderScan(())
        self.folder_cards: list[FolderCard] = []
        self.folders_section: FolderSection | None = None

        self.title_label = QLabel()
        self.title_label.setObjectName("title")
        self._texts.bind(self.title_label.setText, "openings.title")
        self.stats_button = QPushButton()
        self.stats_button.setObjectName("statsButton")
        self.stats_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.bind(self.stats_button.setText, "openings.statistics")
        self._texts.bind(self.stats_button.setToolTip, "openings.statistics_tip")
        self.stats_button.clicked.connect(lambda: self.stats_requested.emit())
        self.import_button = QPushButton()
        self.import_button.setObjectName("statsButton")
        self.import_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.bind(self.import_button.setText, "openings.import")
        self._texts.bind(self.import_button.setToolTip, "openings.import_tip")
        self.import_button.clicked.connect(lambda: self._open_folder(self._openings.directory))
        self.new_folder_button = QPushButton()
        self.new_folder_button.setObjectName("statsButton")
        self.new_folder_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.bind(self.new_folder_button.setText, "openings.new_folder")
        self.new_folder_button.clicked.connect(self.new_folder)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(self.title_label, 1)
        title_row.addWidget(self.import_button, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(self.stats_button, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(self.new_folder_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.intro_label = QLabel()
        self.intro_label.setObjectName("muted")
        self.intro_label.setWordWrap(True)
        self._texts.bind(self.intro_label.setText, "openings.intro")
        self.empty_label = QLabel()
        self.empty_label.setObjectName("empty")
        self.empty_label.setWordWrap(True)
        self.empty_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.folder_button = QPushButton()
        self.folder_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.bind(self.folder_button.setText, "openings.open_folder")
        self.folder_button.clicked.connect(lambda: self._open_folder(self._openings.directory))
        self.problems_title = QLabel()
        self.problems_title.setObjectName("sideName")
        self._texts.bind(self.problems_title.setText, "openings.not_loaded")
        self.problems_label = QLabel()
        self.problems_label.setObjectName("muted")
        self.problems_label.setWordWrap(True)
        self.problems_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._folders_layout = QVBoxLayout()
        self._folders_layout.setContentsMargins(0, 0, 0, 0)

        self.scroll_area, column = card_page()
        column.addLayout(title_row)
        column.addWidget(self.intro_label)
        column.addSpacing(12)
        column.addWidget(self.empty_label)
        column.addWidget(self.folder_button, 0, Qt.AlignmentFlag.AlignLeft)
        column.addLayout(self._folders_layout)
        column.addLayout(self._sections_layout)
        column.addSpacing(12)
        column.addWidget(self.problems_title)
        column.addWidget(self.problems_label)
        column.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.scroll_area)
        self.retranslate()

    # --- public ----------------------------------------------------------------------------

    @property
    def folders(self) -> tuple[OpeningFolder, ...]:
        return self._folder_scan.folders

    def retranslate(self) -> None:
        super().retranslate()
        empty = not self._scan.openings
        self.empty_label.setVisible(empty)
        self.folder_button.setVisible(empty)
        self.empty_label.setText(tr("openings.empty", folder=str(self._openings.directory)))
        self.new_folder_button.setEnabled(not empty)
        self.new_folder_button.setToolTip(
            tr("openings.new_folder_empty_tip") if empty else tr("openings.new_folder_tip")
        )
        problems = [
            tr("openings.problem", name=p.path.name, error=p.message) for p in self._scan.problems
        ]
        if self._folder_scan.problem is not None:
            name, error = self._folders.path.name, self._folder_scan.problem
            problems.append(tr("openings.problem", name=name, error=error))
        self.problems_title.setVisible(bool(problems))
        self.problems_label.setVisible(bool(problems))
        self.problems_label.setText("\n".join(problems))
        if self.folders_section is not None:
            self.folders_section.retranslate()

    def new_folder(self) -> OpeningFolder | None:
        """Ask for a folder's name and openings and save it (§14.7); the folder, if one was
        made."""
        scan = self._openings.scan()
        self._show_scan(scan)
        if self._folder_scan.problem is not None:
            self._dialogs.error(
                tr("openings.folder_save_failed_title"),
                tr(
                    "openings.folder_save_failed",
                    error=f"{self._folders.path.name}: {self._folder_scan.problem}",
                ),
            )
            return None
        request = FolderRequest(scan.openings, self.folders, conflicts(scan.openings))
        chosen = self._choose_folder(request)
        if chosen is None:
            return None
        try:
            folder = self._folders.create(chosen.name, chosen.set_ids)
        except FolderError as exc:
            _log.warning("saving the opening folder %r failed: %s", chosen.name, exc)
            self._dialogs.error(
                tr("openings.folder_save_failed_title"),
                tr("openings.folder_save_failed", error=exc),
            )
            return None
        self.refresh()
        return folder

    # --- internals -------------------------------------------------------------------------

    def _show_scan(self, scan: OpeningScan) -> None:
        self._folder_scan = self._folders.load()
        if self._folder_scan.problem is not None:
            _log.warning("%s not loaded: %s", self._folders.path, self._folder_scan.problem)
        for problem in scan.problems:
            _log.warning("opening %s not loaded: %s", problem.path.name, problem.message)
        super()._show_scan(scan)

    def _build(self) -> None:
        super()._build()
        _clear(self._folders_layout)
        self.folders_section = None
        by_id = {o.set_id: o for o in self._scan.openings}
        self.folder_cards = []
        for folder in self.folders:
            card = FolderCard(folder, (by_id[i] for i in folder.set_ids if i in by_id))
            card.open_requested.connect(self.folder_requested.emit)
            self.folder_cards.append(card)
        if self.folder_cards:
            self.folders_section = FolderSection(self.folder_cards)
            self._folders_layout.addWidget(self.folders_section)
            self._folders_layout.addSpacing(24)
        self._render_folder_thumbnails()

    def _render_thumbnails(self) -> None:
        super()._render_thumbnails()
        self._render_folder_thumbnails()

    def _render_folder_thumbnails(self) -> None:
        """A folder of one opening shows its position; a larger one a 2x2 mosaic of its first
        four openings' positions (empty places drawn faintly), each from the user's side."""
        size = (THUMBNAIL - MOSAIC_GAP) / 2
        for card in self.folder_cards:
            ratio = card.devicePixelRatioF() or 1.0
            if len(card.openings) == 1:
                [opening] = card.openings
                card.board_label.setPixmap(
                    self.mini_boards.pixmap(opening.board, THUMBNAIL, ratio, opening.side)
                )
                continue
            mosaic = QPixmap(round(THUMBNAIL * ratio), round(THUMBNAIL * ratio))
            mosaic.setDevicePixelRatio(ratio)
            mosaic.fill(Qt.GlobalColor.transparent)
            empty = card.palette().color(QPalette.ColorRole.Mid)
            empty.setAlpha(60)
            painter = QPainter(mosaic)
            try:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                for i in range(4):
                    corner = QPointF((i % 2) * (size + MOSAIC_GAP), (i // 2) * (size + MOSAIC_GAP))
                    if i < len(card.openings):
                        opening = card.openings[i]
                        tile = self.mini_boards.pixmap(
                            opening.board, int(size), ratio, opening.side
                        )
                        painter.drawPixmap(corner, tile)
                    else:
                        painter.setPen(Qt.PenStyle.NoPen)
                        painter.setBrush(empty)
                        painter.drawRoundedRect(QRectF(corner, QSizeF(size, size)), 4, 4)
            finally:
                painter.end()
            card.board_label.setPixmap(mosaic)


class OpeningFolderView(_OpeningPage):
    """An opening folder's page (§14.7): its name, "Play as White", "Play as Black", "Edit
    folder" and its openings' cards by side."""

    back_requested = Signal()
    """Back to the opening page; also after the folder was deleted."""
    practice_requested = Signal(str, bool, object)
    """Practise the repertoire (§14.8): the folder's name, the side and its openings of that side
    (a non-empty tuple of `Opening`s)."""

    def __init__(
        self,
        openings: OpeningSource,
        progress: Progress,
        settings: SettingsStore,
        piece_sets: PieceSetScan,
        parent: QWidget | None = None,
        *,
        folders: FolderStore | None = None,
        edit_folder: FolderEditor | None = None,
        dialogs: Dialogs | None = None,
    ) -> None:
        """`folders` keeps the opening folders (default: `folders.json` in the openings folder);
        `edit_folder` shows the "Edit folder" dialog (default: the modal `FolderDialog`)."""
        super().__init__(openings, progress, settings, piece_sets, parent)
        self._folder: OpeningFolder | None = None
        self._folders = folders or FolderStore(openings.directory / FOLDERS_FILE)
        self._dialogs: Dialogs = dialogs or QtDialogs(self)
        self._edit_folder = edit_folder or qt_folder_editor(self, self._dialogs.confirm)
        self.back_button = QPushButton()
        self.back_button.setObjectName("backButton")
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.setShortcut(QKeySequence(QKeySequence.StandardKey.Back))
        self._texts.bind(self.back_button.setText, "openings.back")
        self._texts.bind(self.back_button.setToolTip, "openings.back_tip")
        self.back_button.clicked.connect(lambda: self.back_requested.emit())
        self.title_label = QLabel()
        self.title_label.setObjectName("title")
        self.title_label.setWordWrap(True)
        self.edit_button = QPushButton()
        self.edit_button.setObjectName("statsButton")
        self.edit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.bind(self.edit_button.setText, "openings.folder_page.edit")
        self._texts.bind(self.edit_button.setToolTip, "openings.folder_page.edit_tip")
        self.edit_button.clicked.connect(self.edit_folder)
        self.play_buttons: dict[chess.Color, QPushButton] = {}
        for side in (chess.WHITE, chess.BLACK):
            button = QPushButton()
            button.setObjectName("primaryButton")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, side=side: self.practise(side))
            self.play_buttons[side] = button
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(self.title_label, 1)
        for button in self.play_buttons.values():
            title_row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(self.edit_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.caption_label = QLabel()
        self.caption_label.setObjectName("muted")
        self.caption_label.setWordWrap(True)
        self.empty_label = QLabel()
        self.empty_label.setObjectName("empty")
        self.empty_label.setWordWrap(True)
        self._texts.bind(self.empty_label.setText, "openings.folder_page.empty")

        self.scroll_area, column = card_page()
        column.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        column.addLayout(title_row)
        column.addWidget(self.caption_label)
        column.addSpacing(12)
        column.addWidget(self.empty_label)
        column.addLayout(self._sections_layout)
        column.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.scroll_area)
        self.retranslate()

    @property
    def folder(self) -> OpeningFolder | None:
        return self._folder

    def show_folder(self, folder: OpeningFolder) -> None:
        self._folder = folder
        self.refresh()

    def practise(self, side: chess.Color) -> None:
        """Practise the folder's openings of `side` from the first move, as their files are now
        (§14.8); if none is loaded any more, the page shows the folder as it is instead."""
        if self._folder is None:
            return
        self._show_scan(self._openings.scan())
        openings = tuple(sorted((o for o in self._shown if o.side == side), key=sort_key))
        if openings:
            self.practice_requested.emit(self._folder.name, side, openings)

    def edit_folder(self) -> OpeningFolder | FolderAction | None:
        """Show the "Edit folder" dialog for the folder as it is saved now, then save the new
        name and openings or delete the folder (its openings and their progress stay) and go
        back (§14.7). The saved folder, `FolderAction.DELETE`, or `None` if nothing changed."""
        if self._folder is None:
            return None
        scan = self._openings.scan()
        saved = self._folders.load()
        if saved.problem is not None:
            self._dialogs.error(
                tr("openings.folder_edit_failed_title"),
                tr(
                    "openings.folder_save_failed",
                    error=f"{self._folders.path.name}: {saved.problem}",
                ),
            )
            return None
        current = next((f for f in saved.folders if f.name == self._folder.name), None)
        if current is None:  # the file was changed by hand
            name = self._folder.name
            self._dialogs.error(
                tr("openings.folder_edit_failed_title"), tr("openings.folder_gone", name=name)
            )
            self.back_requested.emit()
            return None
        self._folder = current
        self._show_scan(scan)
        request = FolderRequest(scan.openings, saved.folders, conflicts(scan.openings), current)
        result = self._edit_folder(request)
        if result is None:
            return None
        if result is FolderAction.DELETE:
            try:
                self._folders.delete(current.name)
            except FolderError as exc:
                _log.warning("deleting the opening folder %r failed: %s", current.name, exc)
                self._dialogs.error(
                    tr("openings.folder_delete_failed_title"),
                    tr("openings.folder_delete_failed", error=exc),
                )
                return None
            self._folder = None
            self.back_requested.emit()
            return result
        try:
            folder = self._folders.update(current.name, result.name, result.set_ids)
        except FolderError as exc:
            _log.warning("saving the opening folder %r failed: %s", current.name, exc)
            self._dialogs.error(
                tr("openings.folder_edit_failed_title"),
                tr("openings.folder_save_failed", error=exc),
            )
            return None
        self.show_folder(folder)
        return folder

    def retranslate(self) -> None:
        super().retranslate()
        folder = self._folder
        self.title_label.setText("" if folder is None else folder.name)
        missing = 0 if folder is None else len(folder.set_ids) - len(self._shown)
        self.caption_label.setText(
            tr("openings.folder_page.missing", count=missing) if missing else ""
        )
        self.caption_label.setVisible(bool(missing))
        self.empty_label.setVisible(not self._shown)
        sides = {o.side for o in self._shown}
        for side, button in self.play_buttons.items():
            text, tip, none_tip = PLAY_TEXTS[side]
            button.setText(tr(text))
            button.setEnabled(side in sides)
            button.setToolTip(tr(tip if side in sides else none_tip))

    def _select(self, scan: OpeningScan) -> tuple[Opening, ...]:
        ids = set() if self._folder is None else set(self._folder.set_ids)
        return tuple(o for o in scan.openings if o.set_id in ids)

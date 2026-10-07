"""The opening training page. See SPEC.md §14.4.

One card per opening in the user's openings folder, under "Playing as White" then "Playing as
Black" (alphabetical; an empty side has no header): a thumbnail of the representative position
from the user's side, the name, and the learn and practice progress as one two-layer bar.
"Train" (or a click on the card) asks for the opening to be trained; beside the title,
"Import Opening" opens the openings folder in the file manager and "Statistics" the opening
statistics. The folder is rescanned and the progress reread each time the page shows, while it is
shown when a file in the folder changes, and before an opening is trained, so a card never trains
a version of its file that is gone (§14.2, §14.4).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QFileSystemWatcher, Qt, QTimer, Signal
from PySide6.QtGui import QMouseEvent, QShowEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chess_puzzle_trainer.i18n import tr, tr_key
from chess_puzzle_trainer.openings import (
    Opening,
    OpeningProgress,
    OpeningScan,
    SideGroup,
    by_side,
)
from chess_puzzle_trainer.pieceset import PieceSetScan
from chess_puzzle_trainer.settings import Settings, SettingsStore
from chess_puzzle_trainer.storage import StorageError
from chess_puzzle_trainer.ui.board_card import THUMBNAIL, BoardCard, card_page
from chess_puzzle_trainer.ui.dual_progress import DualProgressBar
from chess_puzzle_trainer.ui.formatting import format_score
from chess_puzzle_trainer.ui.i18n import Texts, on_language_changed
from chess_puzzle_trainer.ui.mini_board import MiniBoards
from chess_puzzle_trainer.ui.settings_dialog import open_in_file_manager
from chess_puzzle_trainer.ui.theme import board_theme
from chess_puzzle_trainer.ui.widgets import FlowLayout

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

RESCAN_DELAY_MS = 250
"""A burst of file-system changes (a file written via a temporary file) rescans once."""

SIDE_NAMES = {True: tr_key("openings.white"), False: tr_key("openings.black")}


class OpeningSource(Protocol):
    """What the page needs of the openings (`OpeningLibrary` implements it)."""

    @property
    def directory(self) -> Path: ...

    def scan(self) -> OpeningScan: ...


Progress = Callable[[Opening], OpeningProgress]
"""An opening's learn and practice progress (§14.3)."""


class OpeningCard(BoardCard):
    """One opening: thumbnail, name, learn and practice progress and "Train"."""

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
        self.percent_label = QLabel()
        self.percent_label.setObjectName("muted")
        self.lines_label = QLabel()
        self.lines_label.setObjectName("muted")
        self.train_button = QPushButton()
        self.train_button.setObjectName("primaryButton")
        self.train_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.train_button.clicked.connect(self._train)
        figures = QHBoxLayout()
        figures.setSpacing(8)
        figures.addWidget(self.lines_label)
        figures.addStretch(1)
        figures.addWidget(self.percent_label)
        self.body.addWidget(self.progress_bar)
        self.body.addLayout(figures)
        self.body.addWidget(self.train_button)
        self.retranslate()

    @property
    def learned(self) -> int:
        return 0 if self._progress is None else self._progress.learned_count

    def set_progress(self, progress: OpeningProgress | None) -> None:
        self._progress = progress
        self.retranslate()

    def retranslate(self) -> None:
        progress = self._progress
        learn = 0.0 if progress is None else progress.learn
        practice = 0.0 if progress is None else progress.practice
        self.progress_bar.set_values(learn, practice)
        self.lines_label.setText(
            tr("openings.learned_count", learned=self.learned, count=self.opening.line_count)
        )
        self.percent_label.setText(tr("openings.practice_percent", score=format_score(practice)))
        self.train_button.setText(tr("openings.train"))
        self.train_button.setToolTip(tr("openings.train_tip", name=self.opening.name))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self._train()
        super().mouseReleaseEvent(event)

    def _train(self) -> None:
        self.train_requested.emit(self.opening)


class SideSection(QWidget):
    """A side's header over its cards, which wrap onto further lines."""

    def __init__(self, group: SideGroup, cards: list[OpeningCard]) -> None:
        super().__init__()
        self.side = group.side
        self.cards = cards
        self.name_label = QLabel(tr(SIDE_NAMES[group.side]))
        self.name_label.setObjectName("sideName")
        self.cards_layout = FlowLayout(spacing=12)
        for card in cards:
            self.cards_layout.addWidget(card)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.name_label)
        layout.addLayout(self.cards_layout)

    def retranslate(self) -> None:
        self.name_label.setText(tr(SIDE_NAMES[self.side]))
        for card in self.cards:
            card.retranslate()


class OpeningView(QWidget):
    """The opening training page (§14.4)."""

    train_requested = Signal(object)
    """Train that `Opening` (§14.5)."""
    stats_requested = Signal()
    """The user asked for the opening statistics (§14.6)."""

    def __init__(
        self,
        openings: OpeningSource,
        progress: Progress,
        settings: SettingsStore,
        piece_sets: PieceSetScan,
        parent: QWidget | None = None,
        *,
        open_folder: Callable[[Path], object] = open_in_file_manager,
    ) -> None:
        super().__init__(parent)
        self._openings = openings
        self._progress = progress
        self._settings = settings
        self._piece_sets = piece_sets
        self._open_folder = open_folder
        self._texts = Texts()
        self._scan = OpeningScan((), ())
        self.cards: list[OpeningCard] = []
        self.sections: list[SideSection] = []
        self.mini_boards = MiniBoards(board_theme(settings.current, piece_sets))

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
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(self.title_label, 1)
        title_row.addWidget(self.import_button, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(self.stats_button, 0, Qt.AlignmentFlag.AlignVCenter)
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
        self._sections_layout = QVBoxLayout()
        self._sections_layout.setSpacing(24)

        self.scroll_area, column = card_page()
        column.addLayout(title_row)
        column.addWidget(self.intro_label)
        column.addSpacing(12)
        column.addWidget(self.empty_label)
        column.addWidget(self.folder_button, 0, Qt.AlignmentFlag.AlignLeft)
        column.addLayout(self._sections_layout)
        column.addSpacing(12)
        column.addWidget(self.problems_title)
        column.addWidget(self.problems_label)
        column.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.scroll_area)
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
        self.retranslate()

    # --- public ----------------------------------------------------------------------------

    @property
    def openings(self) -> tuple[Opening, ...]:
        return self._scan.openings

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        """Rescan the folder, rebuild the cards and reread the progress."""
        self._show_scan(self._openings.scan())

    def _show_scan(self, scan: OpeningScan) -> None:
        self._rescan.stop()
        self._scan = scan
        self._watch()
        for problem in self._scan.problems:
            _log.warning("opening %s not loaded: %s", problem.path.name, problem.message)
        self._build()
        self.update_progress()
        self.retranslate()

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
        empty = not self._scan.openings
        self.empty_label.setVisible(empty)
        self.folder_button.setVisible(empty)
        self.empty_label.setText(tr("openings.empty", folder=str(self._openings.directory)))
        problems = self._scan.problems
        self.problems_title.setVisible(bool(problems))
        self.problems_label.setVisible(bool(problems))
        self.problems_label.setText(
            "\n".join(tr("openings.problem", name=p.path.name, error=p.message) for p in problems)
        )
        for section in self.sections:
            section.retranslate()

    def apply_settings(self, settings: Settings) -> None:
        if self.mini_boards.set_theme(board_theme(settings, self._piece_sets)):
            self._render_thumbnails()

    def set_piece_sets(self, piece_sets: PieceSetScan) -> None:
        self._piece_sets = piece_sets
        self.apply_settings(self._settings.current)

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

    def _build(self) -> None:
        while (item := self._sections_layout.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.cards, self.sections = [], []
        for group in by_side(self._scan.openings):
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

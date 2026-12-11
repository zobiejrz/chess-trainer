"""What the opening pages share, and an opening folder's page. See SPEC.md §14.4, §14.7 and
§14.9.

`OpeningPage` is the base of the opening training page (`opening_explorer`), the libraries
(`opening_library`) and a folder's page: the scan of the openings folder, the folders and pins,
the progress, thumbnails, training and the right-click menus (`OpeningCommands`). The folder is
rescanned and the progress reread each time a page shows, while it is shown when a file in the
folder changes, and before an opening is trained, so a page never trains a version of its file
that is gone (§14.2, §14.4). A folder's page shows its openings' cards under "Playing as White"
and "Playing as Black", "Play as White" and "Play as Black" to practise its repertoire from the
first move (§14.8), "Edit folder", "Rename…", "Choose icon…", "Remove icon" and "Pin" or "Unpin".
An opening card has a thumbnail of the representative position from the user's side, the name,
the learn and practice progress as one two-layer bar with "learn% / practice%" under it, "n
lines" and "Train" (a click on the card does the same), a pin toggle and a right-click menu.
The links to the libraries (`LibraryLinks`) are on the opening training page.
"""

from __future__ import annotations

import logging
import sqlite3
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

from PySide6.QtCore import (
    QFileSystemWatcher,
    QPointF,
    QRect,
    QRectF,
    QSize,
    QSizeF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPalette,
    QPen,
    QPixmap,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import chesscore
from chess_trainer.i18n import tr, tr_key
from chess_trainer.openings import (
    FolderError,
    FolderScan,
    FolderStore,
    Opening,
    OpeningFolder,
    OpeningProgress,
    OpeningScan,
    Pin,
    PinKind,
    SideGroup,
    by_side,
    conflicts,
    sort_key,
)
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.settings import Settings, SettingsStore
from chess_trainer.storage import StorageError
from chess_trainer.ui.back import BackButton, BackLabel
from chess_trainer.ui.board_card import THUMBNAIL, BoardCard, card_page
from chess_trainer.ui.dialogs import Dialogs, QtDialogs
from chess_trainer.ui.dual_progress import DualProgressBar
from chess_trainer.ui.folder_icon import icon_pixmap
from chess_trainer.ui.formatting import SIDE_NAMES, format_score
from chess_trainer.ui.i18n import Texts, on_language_changed
from chess_trainer.ui.icons import NavIcon, PinButton, nav_path
from chess_trainer.ui.mini_board import MiniBoards
from chess_trainer.ui.opening_commands import IconChooser, OpeningCommands, OpeningSource
from chess_trainer.ui.opening_folder_dialog import (
    FolderAction,
    FolderChooser,
    FolderEditor,
    FolderPicker,
    FolderRenamer,
    FolderRequest,
    qt_folder_chooser,
)
from chess_trainer.ui.set_info_dialog import InfoViewer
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
#libraryDivider { background: palette(mid); margin: 0 18px; }
"""

PLAY_TEXTS = {
    chesscore.WHITE: (
        tr_key("openings.repertoire.play_white"),
        tr_key("openings.repertoire.play_white_tip"),
        tr_key("openings.repertoire.no_white_tip"),
    ),
    chesscore.BLACK: (
        tr_key("openings.repertoire.play_black"),
        tr_key("openings.repertoire.play_black_tip"),
        tr_key("openings.repertoire.no_black_tip"),
    ),
}
"""Each side's "Play as" button text, its tooltip, and its tooltip without an opening."""

BACK_TO_OPENINGS = BackLabel(tr_key("openings.back"), tr_key("openings.back_tip"))
"""Back to the opening training page."""
RESCAN_DELAY_MS = 250
"""A burst of file-system changes (a file written via a temporary file) rescans once."""
MOSAIC_GAP = 4
"""Between the positions of a folder's 2x2 mosaic, in logical pixels (at `THUMBNAIL`)."""
CARD_SPACING = 12
"""Between the cards of a section, in logical pixels."""
PIN_MIME_FORMAT = "application/x-chess-trainer-pin"
"""A dragged pinned row of the opening page: `kind:id` of its pin."""
LINKS_MAX_WIDTH = 560
"""The links to the libraries are as wide as the page up to this, then centred."""

Progress = Callable[[Opening], OpeningProgress]
"""An opening's learn and practice progress (§14.3)."""


def _left_click(widget: QWidget, event: QMouseEvent) -> bool:
    return event.button() == Qt.MouseButton.LeftButton and widget.rect().contains(
        event.position().toPoint()
    )


def _show_progress(bar: DualProgressBar, label: QLabel, progress: OpeningProgress | None) -> None:
    """The two-layer bar and "learn% / practice%" under it, with the bar's tooltip (§14.3)."""
    learn = 0.0 if progress is None else progress.learn
    practice = 0.0 if progress is None else progress.practice
    bar.set_values(learn, practice)
    label.setText(
        tr("openings.card_progress", learn=format_score(learn), practice=format_score(practice))
    )
    label.setToolTip(bar.toolTip())


def pin_to_text(pin: Pin) -> str:
    return f"{pin.kind.value}:{pin.id}"


def pin_from_text(text: str) -> Pin | None:
    kind, _, value = text.partition(":")
    try:
        return Pin(PinKind(kind), uuid.UUID(value))
    except ValueError:
        return None


def folder_thumbnail(
    mini_boards: MiniBoards,
    icon_path: Path,
    openings: Sequence[Opening],
    size: int,
    ratio: float,
    empty: QColor,
) -> tuple[QPixmap, bool]:
    """A folder's picture of `size` logical pixels and whether it is the folder's icon. Without
    an icon (or if it cannot be read) a folder of one opening shows its position, a larger one
    a 2x2 mosaic of its first four openings' positions (empty places drawn faintly in `empty`),
    each from the user's side (§14.7)."""
    icon = icon_pixmap(icon_path, size, ratio)
    if icon is not None:
        return icon, True
    if len(openings) == 1:
        [opening] = openings
        return mini_boards.pixmap(opening.board, size, ratio, opening.side), False
    gap = MOSAIC_GAP * size / THUMBNAIL
    tile = (size - gap) / 2
    mosaic = QPixmap(round(size * ratio), round(size * ratio))
    mosaic.setDevicePixelRatio(ratio)
    mosaic.fill(Qt.GlobalColor.transparent)
    painter = QPainter(mosaic)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i in range(4):
            corner = QPointF((i % 2) * (tile + gap), (i // 2) * (tile + gap))
            if i < len(openings):
                opening = openings[i]
                board = mini_boards.pixmap(opening.board, int(tile), ratio, opening.side)
                painter.drawPixmap(corner, board)
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(empty)
                painter.drawRoundedRect(QRectF(corner, QSizeF(tile, tile)), 4, 4)
    finally:
        painter.end()
    return mosaic, False


def faint(widget: QWidget) -> QColor:
    """The colour of a mosaic's empty places."""
    colour = widget.palette().color(QPalette.ColorRole.Mid)
    colour.setAlpha(60)
    return colour


class OpeningCard(BoardCard):
    """One opening: thumbnail with a pin toggle, name, learn and practice progress ("learn% /
    practice%"), how many lines it has and "Train" (at the bottom, level with a taller card's
    button; a click on the card does the same), and a right-click menu."""

    train_requested = Signal(object)
    """The `Opening`."""
    menu_requested = Signal(object)
    """The card's menu, at that global `QPoint`."""
    pin_toggled = Signal(object, bool)
    """Pin or unpin (`Pin`, whether to pin)."""

    def __init__(self, opening: Opening, parent: QWidget | None = None) -> None:
        super().__init__("openingCard", parent)
        self.opening = opening
        self.pin = Pin.opening(opening.set_id)
        self._progress: OpeningProgress | None = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pin_button = PinButton(self.board_label)
        self.pin_button.move(THUMBNAIL - self.pin_button.width() - 4, 4)
        self.pin_button.clicked.connect(lambda checked: self.pin_toggled.emit(self.pin, checked))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(
            lambda pos: self.menu_requested.emit(self.mapToGlobal(pos))
        )
        self.name_label.setText(opening.name)
        self.name_label.setToolTip(opening.name)
        self.progress_bar = DualProgressBar()
        self.progress_label = QLabel()
        self.progress_label.setObjectName("muted")
        self.count_label = QLabel()
        self.count_label.setObjectName("muted")
        self.train_button = QPushButton()
        self.train_button.setObjectName("primaryButton")
        self.train_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.train_button.clicked.connect(self._activate)
        self.body.addWidget(self.progress_bar)
        self.body.addWidget(self.progress_label)
        self.body.addWidget(self.count_label)
        self.body.addStretch(1)
        self.body.addWidget(self.train_button)
        self.retranslate()

    @property
    def pinned(self) -> bool:
        return self.pin_button.isChecked()

    def set_pinned(self, pinned: bool) -> None:
        self.pin_button.setChecked(pinned)
        self._pin_texts()

    def set_progress(self, progress: OpeningProgress | None) -> None:
        self._progress = progress
        self.retranslate()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if _left_click(self, event):
            self._activate()
        super().mouseReleaseEvent(event)

    def _pin_texts(self) -> None:
        tip = tr("openings.unpin_tip") if self.pinned else tr("openings.pin_tip")
        self.pin_button.setToolTip(tip)
        self.pin_button.setAccessibleName(tip)

    def retranslate(self) -> None:
        _show_progress(self.progress_bar, self.progress_label, self._progress)
        self.count_label.setText(tr("openings.line_count", count=self.opening.line_count))
        self.train_button.setText(tr("openings.train"))
        self.train_button.setToolTip(tr("openings.train_tip", name=self.opening.name))
        self._pin_texts()

    def _activate(self) -> None:
        self.train_requested.emit(self.opening)


class LibraryLink(QAbstractButton):
    """A row of `LibraryLinks`: its text at the left, a chevron pointing right at the right."""

    HEIGHT = 52
    PADDING = 18
    CHEVRON = 16

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)  # repaint on entering and leaving
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self.HEIGHT)

    def sizeHint(self) -> QSize:
        width = self.fontMetrics().horizontalAdvance(self.text())
        return QSize(width + 3 * self.PADDING + self.CHEVRON, self.HEIGHT)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        if self.underMouse() or self.isDown():
            hover = QColor(palette.color(QPalette.ColorRole.Text))
            hover.setAlpha(28 if self.isDown() else 14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(hover)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(4, 4, -4, -4), 6, 6)
        font = QFont(self.font())
        font.setPixelSize(15)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(palette.color(QPalette.ColorRole.Text))
        chevron_left = self.width() - self.PADDING - self.CHEVRON
        text_rect = QRect(self.PADDING, 0, chevron_left - 2 * self.PADDING, self.height())
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            painter.fontMetrics().elidedText(
                self.text(), Qt.TextElideMode.ElideRight, text_rect.width()
            ),
        )
        pen = QPen(palette.color(QPalette.ColorRole.PlaceholderText), 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        top = (self.height() - self.CHEVRON) / 2
        painter.drawPath(
            nav_path(NavIcon.NEXT, QRectF(chevron_left, top, self.CHEVRON, self.CHEVRON))
        )
        painter.end()


class LibraryLinks(QWidget):
    """The links to the libraries (§14.4): rows stacked in one rounded panel, a shade darker
    than the page, with a line between them; at most `LINKS_MAX_WIDTH` wide."""

    RADIUS = 10

    def __init__(self, links: Sequence[LibraryLink], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.links = list(links)
        self.setMaximumWidth(LINKS_MAX_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        for i, link in enumerate(self.links):
            if i:
                divider = QFrame()
                divider.setObjectName("libraryDivider")
                divider.setFixedHeight(1)
                layout.addWidget(divider)
            layout.addWidget(link)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(panel_colour(self.palette()))
        painter.drawRoundedRect(QRectF(self.rect()), self.RADIUS, self.RADIUS)
        painter.end()


def panel_colour(palette: QPalette) -> QColor:
    """A shade darker than the page, in the light and the dark look alike."""
    return palette.color(QPalette.ColorRole.Window).darker(108)


class _CardSection(QWidget):
    """A header over cards, which wrap onto further lines."""

    def __init__(self, title: str, cards: Iterable[QWidget]) -> None:
        super().__init__()
        self.name_label = QLabel(title)
        self.name_label.setObjectName("sideName")
        self.cards_layout = FlowLayout(spacing=CARD_SPACING, uniform_height=True)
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


def _clear(layout: QVBoxLayout) -> None:
    while (item := layout.takeAt(0)) is not None:
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()


class OpeningPage(QWidget):
    """What the opening pages share: the scan of the openings folder (watched while shown), the
    folders and pins (pruned on each scan), the progress, thumbnails and training, the pin
    toggles and right-click menus (`commands`). Subclasses lay the page out, say which
    openings it shows (`_select`) and build its cards (`_build`)."""

    train_requested = Signal(object)
    """Train that `Opening` (§14.5)."""
    lines_requested = Signal(object)
    """Show that `Opening`'s line statistics (§14.6)."""
    folder_requested = Signal(object)
    """Show that `OpeningFolder`'s page (§14.7)."""

    def __init__(
        self,
        openings: OpeningSource,
        progress: Progress,
        settings: SettingsStore,
        piece_sets: PieceSetScan,
        parent: QWidget | None,
        *,
        folders: FolderStore | None = None,
        dialogs: Dialogs | None = None,
        edit_folder: FolderEditor | None = None,
        rename_folder: FolderRenamer | None = None,
        choose_icon: IconChooser | None = None,
        pick_folder: FolderPicker | None = None,
        open_folder: Callable[[Path], object] = open_in_file_manager,
        show_info: InfoViewer | None = None,
        choose_folder: FolderChooser | None = None,
    ) -> None:
        """`folders` keeps the opening folders and pins (default: `openings.json` in the
        openings folder); `choose_folder` shows the "New folder" dialog (default: the modal
        `FolderDialog`); the rest are `OpeningCommands`' dialogs and file manager."""
        super().__init__(parent)
        self._openings = openings
        self._progress = progress
        self._settings = settings
        self._piece_sets = piece_sets
        self._folders = folders or FolderStore(openings.directory)
        self._dialogs: Dialogs = dialogs or QtDialogs(self)
        self._open_folder = open_folder
        self._choose_folder = choose_folder or qt_folder_chooser(self)
        self.commands = OpeningCommands(
            openings,
            self._folders,
            self,
            dialogs=self._dialogs,
            edit_folder=edit_folder,
            rename_folder=rename_folder,
            choose_icon=choose_icon,
            pick_folder=pick_folder,
            open_folder=open_folder,
            show_info=show_info,
        )
        self.commands.train_requested.connect(self._train)
        self.commands.lines_requested.connect(self.lines_requested.emit)
        self.commands.folder_requested.connect(self.folder_requested.emit)
        self.commands.changed.connect(self._saved_changed)
        self._texts = Texts()
        self._scan = OpeningScan((), ())
        self._folder_scan = FolderScan(())
        self._shown: tuple[Opening, ...] = ()
        self.cards: list[OpeningCard] = []
        self.sections: list[SideSection] = []
        self.mini_boards = MiniBoards(board_theme(settings.current, piece_sets))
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

    @property
    def folders(self) -> tuple[OpeningFolder, ...]:
        return self._folder_scan.folders

    @property
    def pins(self) -> tuple[Pin, ...]:
        return self._folder_scan.pins

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        """Rescan the folder, rebuild the cards and reread the progress."""
        self._show_scan(self._openings.scan())

    def update_progress(self) -> None:
        """Reread every card's progress from the event log."""
        progress = self._read_progress(self._progress_openings())
        for card in self.cards:
            card.set_progress(progress.get(card.opening.set_id))
        self._show_more_progress(progress)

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

    def import_openings(self) -> None:
        """ "Import Opening": open the openings folder in the file manager (§14.2)."""
        self._open_folder(self._openings.directory)

    def menu_for(self, card: OpeningCard) -> QMenu:
        """The card's right-click menu (`OpeningCommands`)."""
        return self.commands.opening_menu(card.opening, self._folder_scan, self)

    # --- for subclasses --------------------------------------------------------------------

    def _select(self, scan: OpeningScan) -> tuple[Opening, ...]:
        """The openings of the scan the page shows."""
        return scan.openings

    def _progress_openings(self) -> Iterable[Opening]:
        """The openings whose progress `update_progress` reads."""
        return self._shown

    def _show_more_progress(self, progress: Mapping[uuid.UUID, OpeningProgress]) -> None:
        """Show progress on more than the cards (`progress` has no failed reads)."""

    def _build(self) -> None:
        """Make the page's cards from `_shown` and the folders."""

    def _saved_changed(self) -> None:
        """The folders or pins were saved (by `commands`): show them as they now are."""
        self.refresh()

    def _read_progress(self, openings: Iterable[Opening]) -> dict[uuid.UUID, OpeningProgress]:
        """Each opening's progress by set id; a failed read is logged and left out."""
        found: dict[uuid.UUID, OpeningProgress] = {}
        for opening in openings:
            if opening.set_id in found:
                continue
            try:
                found[opening.set_id] = self._progress(opening)
            except sqlite3.Error, StorageError:
                _log.exception("reading the progress of opening %s failed", opening.name)
        return found

    def _show_scan(self, scan: OpeningScan) -> None:
        self._rescan.stop()
        self._scan = scan
        self._folder_scan = self._folders.prune(scan)
        self._shown = self._select(scan)
        self._watch()
        self._build()
        self.update_progress()
        self.retranslate()

    def _opening_card(self, opening: Opening) -> OpeningCard:
        card = OpeningCard(opening)
        card.train_requested.connect(self._train)
        self._wire(card)
        return card

    def _wire(self, card: OpeningCard) -> None:
        """The card's pin toggle and right-click menu."""
        card.set_pinned(card.pin in self._folder_scan.pins)
        card.pin_toggled.connect(self.commands.set_pinned)
        card.menu_requested.connect(lambda pos, card=card: self.menu_for(card).exec(pos))

    def _build_sides(self, layout: QVBoxLayout) -> None:
        """A side section per side of `_shown`, into `layout`."""
        _clear(layout)
        self.cards, self.sections = [], []
        for group in by_side(self._shown):
            cards = [self._opening_card(opening) for opening in group.openings]
            section = SideSection(group, cards)
            self.cards.extend(cards)
            self.sections.append(section)
            layout.addWidget(section)

    def _render_thumbnails(self) -> None:
        """Each card's representative position from the side the user plays."""
        for card in self.cards:
            ratio = card.devicePixelRatioF() or 1.0
            card.board_label.setPixmap(
                self.mini_boards.pixmap(card.opening.board, THUMBNAIL, ratio, card.opening.side)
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


class OpeningFolderView(OpeningPage):
    """An opening folder's page (§14.7): its name, "Play as White", "Play as Black", "Edit
    folder", "Rename…", "Choose icon…", "Remove icon", "Pin" or "Unpin" and its openings'
    cards by side. The folder is read again by its id whenever the page refreshes; if it is
    gone, the page goes back."""

    back_requested = Signal()
    """Back to the page it was opened from; also after the folder was deleted or found gone."""
    practice_requested = Signal(object, bool, object)
    """Practise the repertoire (§14.8): the `OpeningFolder`, the side and its openings of that
    side (a non-empty tuple of `Opening`s)."""
    folder_shown = Signal(object)
    """The page shows that `OpeningFolder` (as saved now: a new name shows in back buttons)."""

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
        rename_folder: FolderRenamer | None = None,
        choose_icon: IconChooser | None = None,
        pick_folder: FolderPicker | None = None,
        dialogs: Dialogs | None = None,
        open_folder: Callable[[Path], object] = open_in_file_manager,
        show_info: InfoViewer | None = None,
    ) -> None:
        """`folders` keeps the opening folders (default: `openings.json` in the openings folder);
        `edit_folder` shows the "Edit folder" dialog (default: the modal `FolderDialog`),
        `rename_folder` the "Rename folder" dialog (default: `RenameDialog`) and `choose_icon`
        asks for an icon's picture (default: a file dialog)."""
        super().__init__(
            openings,
            progress,
            settings,
            piece_sets,
            parent,
            folders=folders,
            dialogs=dialogs,
            edit_folder=edit_folder,
            rename_folder=rename_folder,
            choose_icon=choose_icon,
            pick_folder=pick_folder,
            open_folder=open_folder,
            show_info=show_info,
        )
        self._folder: OpeningFolder | None = None
        self.commands.folder_deleted.connect(self._deleted)
        self.back_button = BackButton(BACK_TO_OPENINGS)
        self.back_button.clicked.connect(lambda: self.back_requested.emit())
        self.title_label = QLabel()
        self.title_label.setObjectName("title")
        self.title_label.setWordWrap(True)
        self.edit_button = self._tool_button(tr_key("openings.folder_page.edit"), self.edit_folder)
        self._texts.bind(self.edit_button.setToolTip, "openings.folder_page.edit_tip")
        self.rename_button = self._tool_button(
            tr_key("openings.folder_page.rename"), self.rename_folder
        )
        self._texts.bind(self.rename_button.setToolTip, "openings.folder_page.rename_tip")
        self.icon_button = self._tool_button(
            tr_key("openings.folder_page.choose_icon"), self.choose_icon
        )
        self._texts.bind(self.icon_button.setToolTip, "openings.folder_page.choose_icon_tip")
        self.remove_icon_button = self._tool_button(
            tr_key("openings.folder_page.remove_icon"), self.remove_icon
        )
        self._texts.bind(self.remove_icon_button.setToolTip, "openings.folder_page.remove_icon_tip")
        self.pin_button = QPushButton()
        self.pin_button.setObjectName("statsButton")
        self.pin_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pin_button.clicked.connect(lambda _checked=False: self.toggle_pin())
        self.play_buttons: dict[chesscore.Color, QPushButton] = {}
        for side in (chesscore.WHITE, chesscore.BLACK):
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
        title_row.addWidget(self.rename_button, 0, Qt.AlignmentFlag.AlignVCenter)
        icon_row = QHBoxLayout()
        icon_row.setContentsMargins(0, 0, 0, 0)
        icon_row.addWidget(self.icon_button)
        icon_row.addWidget(self.remove_icon_button)
        icon_row.addWidget(self.pin_button)
        icon_row.addStretch(1)
        self.caption_label = QLabel()
        self.caption_label.setObjectName("muted")
        self.caption_label.setWordWrap(True)
        self.empty_label = QLabel()
        self.empty_label.setObjectName("empty")
        self.empty_label.setWordWrap(True)
        self._texts.bind(self.empty_label.setText, "openings.folder_page.empty")
        self._sections_layout = QVBoxLayout()
        self._sections_layout.setSpacing(24)

        self.scroll_area, column = card_page()
        column.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        column.addLayout(title_row)
        column.addLayout(icon_row)
        column.addWidget(self.caption_label)
        column.addSpacing(12)
        column.addWidget(self.empty_label)
        column.addLayout(self._sections_layout)
        column.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.scroll_area)
        self.retranslate()

    def _tool_button(self, key: str, action: Callable[[], object]) -> QPushButton:
        button = QPushButton()
        button.setObjectName("statsButton")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.bind(button.setText, key)
        button.clicked.connect(lambda _checked=False: action())
        return button

    @property
    def folder(self) -> OpeningFolder | None:
        return self._folder

    def show_folder(self, folder: OpeningFolder) -> None:
        self._folder = folder
        self.refresh()

    def refresh(self) -> None:
        """Read the folder again by its id (its name or openings may have changed), then rescan;
        if the file no longer has the folder, go back. A file that cannot be read keeps the
        folder as it was (the opening page lists the problem)."""
        if self._folder is not None:
            saved = self._folders.load()
            current = saved.get(self._folder.id)
            if current is None and saved.problem is None:
                _log.info("opening folder %r is gone; going back", self._folder.name)
                self._folder = None
                QTimer.singleShot(0, self.back_requested.emit)  # not from inside a show event
            elif current is not None:
                self._folder = current
                self.folder_shown.emit(current)
        super().refresh()

    def practise(self, side: chesscore.Color) -> None:
        """Practise the folder's openings of `side` from the first move, as their files are now
        (§14.8); if none is loaded any more, the page shows the folder as it is instead."""
        if self._folder is None:
            return
        self._show_scan(self._openings.scan())
        openings = tuple(sorted((o for o in self._shown if o.side == side), key=sort_key))
        if openings:
            self.practice_requested.emit(self._folder, side, openings)

    def edit_folder(self) -> OpeningFolder | FolderAction | None:
        """Show the "Edit folder" dialog for the folder as it is saved now, then save the new
        name and openings or delete the folder (its openings and their progress stay) and go
        back (§14.7). The saved folder, `FolderAction.DELETE`, or `None` if nothing changed."""
        return None if self._folder is None else self.commands.edit(self._folder)

    def rename_folder(self) -> OpeningFolder | None:
        """Ask for a new name for the folder as it is saved now and save it; the folder keeps
        its id, openings, pin and icon. The renamed folder, or `None` if nothing changed."""
        return None if self._folder is None else self.commands.rename(self._folder)

    def choose_icon(self) -> bool:
        """Ask for a picture and make it the folder's icon; whether the icon was saved."""
        return self._folder is not None and self.commands.choose_icon(self._folder)

    def remove_icon(self) -> bool:
        """Delete the folder's icon (its card shows the mosaic again); whether it was."""
        return self._folder is not None and self.commands.remove_icon(self._folder)

    def toggle_pin(self) -> bool:
        """Pin the folder (last) or unpin it; whether it was saved."""
        if self._folder is None:
            return False
        pin = Pin.folder(self._folder.id)
        return self.commands.set_pinned(pin, pin not in self.pins)

    def has_icon(self) -> bool:
        return self._folder is not None and self._folders.icon_path(self._folder.id).is_file()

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
        self.remove_icon_button.setEnabled(self.has_icon())
        pinned = folder is not None and Pin.folder(folder.id) in self.pins
        self.pin_button.setText(
            tr("openings.folder_page.unpin") if pinned else tr("openings.folder_page.pin")
        )
        self.pin_button.setToolTip(tr("openings.unpin_tip") if pinned else tr("openings.pin_tip"))
        sides = {o.side for o in self._shown}
        for side, button in self.play_buttons.items():
            text, tip, none_tip = PLAY_TEXTS[side]
            button.setText(tr(text))
            button.setEnabled(side in sides)
            button.setToolTip(tr(tip if side in sides else none_tip))

    def _select(self, scan: OpeningScan) -> tuple[Opening, ...]:
        ids = set() if self._folder is None else set(self._folder.set_ids)
        return tuple(o for o in scan.openings if o.set_id in ids)

    def _build(self) -> None:
        self._build_sides(self._sections_layout)
        self._render_thumbnails()

    def _deleted(self, folder_id: uuid.UUID) -> None:
        if self._folder is not None and self._folder.id == folder_id:
            self._folder = None
            self.back_requested.emit()

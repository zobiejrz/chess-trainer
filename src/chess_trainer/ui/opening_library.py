"""The opening and folder libraries: every opening, or every folder, in one searchable list.
See SPEC.md §14.9; the list of the opening page's sidebar (§14.4) is made of the same parts.

The openings library and the folders library are one `LibraryPage` each: a search field
(Ctrl+F; case- and accent-insensitive, as you type), a sort order, for openings a White / Black
/ All filter, and the list. The list is a `QListView` over a `CatalogModel` whose
rows a `CatalogDelegate` paints, so only the rows in view are drawn and their thumbnails (a
mini board, a folder's icon or mosaic) are made as they come into view, then cached: the page
stays smooth with hundreds of rows. Sorted by name, a header row stands before each initial
letter. A row shows the thumbnail, the name, the side and lines (an opening) or the loaded
openings (a folder), the two-layer progress bar with "learn% / practice%" and a pin toggle; a
click trains the opening or opens the folder, a click on the pin pins or unpins it, a right
click opens the opening's or folder's menu (`OpeningCommands`). Which rows there are is decided
by `openings.catalog_rows`. Beside the title, the openings library has "Import Opening" (the
openings folder in the file manager) and "Statistics" (the opening statistics); the folders
library has "+", which makes a folder. What a library shares with the opening page's sidebar
(the items, their thumbnails, pins and menus) is `CatalogPage`; the sidebar's compact rows
(`CatalogDelegate(compact=True)`) also have a play button left of the pin and the group headers.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping
from enum import Enum
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFont,
    QHelpEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPalette,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import chesscore
from chess_trainer.i18n import tr, tr_key
from chess_trainer.openings import (
    CatalogItem,
    CatalogRow,
    CatalogSort,
    FolderStore,
    GroupHeader,
    LetterHeader,
    Opening,
    OpeningFolder,
    OpeningProgress,
    OpeningScan,
    Pin,
    PinKind,
    SidebarGroup,
    catalog_rows,
    combined_progress,
    sort_key,
)
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.settings import SettingsStore
from chess_trainer.ui.appearance import GREEN
from chess_trainer.ui.back import BackButton
from chess_trainer.ui.dialogs import Dialogs
from chess_trainer.ui.dual_progress import paint_dual_progress
from chess_trainer.ui.formatting import format_score, streak_text
from chess_trainer.ui.icons import PIN_COLOUR, AddButton, draw_pin, play_path
from chess_trainer.ui.opening_commands import IconChooser, OpeningSource
from chess_trainer.ui.opening_folder_dialog import (
    FolderChooser,
    FolderEditor,
    FolderPicker,
    FolderRenamer,
)
from chess_trainer.ui.opening_view import (
    BACK_TO_OPENINGS,
    OpeningPage,
    Progress,
    faint,
    folder_thumbnail,
)
from chess_trainer.ui.set_info_dialog import InfoViewer
from chess_trainer.ui.settings_dialog import open_in_file_manager

ROW_ROLE = Qt.ItemDataRole.UserRole + 1
"""The model's `CatalogRow` of a row."""
THUMBNAIL = 48
"""A row's thumbnail, in logical pixels."""
ROW_HEIGHT = 64
HEADER_HEIGHT = 30
PADDING = 8
PIN_SIZE = 28
PLAY_SIZE = 28
"""The play button's square in a compact row; the button is a circle inset in it."""
BAR_WIDTH = 140
COMPACT_BAR_WIDTH = 56
"""The progress bar of a compact row, under the name at the right."""
BAR_HEIGHT = 6

_STYLE = """
#title { font-size: 22px; font-weight: 600; }
#empty { font-size: 15px; color: palette(placeholder-text); }
#sideButton { padding: 5px 12px; }
#sideButton:checked { font-weight: 600; }
"""


class LibraryKind(Enum):
    OPENINGS = "openings"
    FOLDERS = "folders"


SORTS = {
    LibraryKind.OPENINGS: (
        (CatalogSort.NAME, tr_key("openings.library.sort.name")),
        (CatalogSort.PROGRESS, tr_key("openings.library.sort.progress")),
        (CatalogSort.LAST_TRAINED, tr_key("openings.library.sort.last_trained")),
        (CatalogSort.COUNT, tr_key("openings.library.sort.lines")),
    ),
    LibraryKind.FOLDERS: (
        (CatalogSort.NAME, tr_key("openings.library.sort.name")),
        (CatalogSort.PROGRESS, tr_key("openings.library.sort.progress")),
        (CatalogSort.COUNT, tr_key("openings.library.sort.openings")),
        (CatalogSort.LAST_TRAINED, tr_key("openings.library.sort.last_trained")),
    ),
}
"""Each library's sort orders, in the order the sort box lists them (the first is the
default)."""
TEXTS = {
    LibraryKind.OPENINGS: (
        tr_key("openings.library.openings_title"),
        tr_key("openings.library.search_openings"),
        tr_key("openings.library.no_openings"),
    ),
    LibraryKind.FOLDERS: (
        tr_key("openings.library.folders_title"),
        tr_key("openings.library.search_folders"),
        tr_key("openings.library.no_folders"),
    ),
}
"""Each library's title, search placeholder and text without any item."""
SIDE_FILTERS = (
    (None, tr_key("openings.library.side_all")),
    (chesscore.WHITE, tr_key("openings.library.side_white")),
    (chesscore.BLACK, tr_key("openings.library.side_black")),
)
SIDE_SHORT = {
    chesscore.WHITE: tr_key("openings.library.side_white"),
    chesscore.BLACK: tr_key("openings.library.side_black"),
}
GROUP_NAMES = {
    SidebarGroup.PINNED: tr_key("openings.explorer.pinned"),
    SidebarGroup.FOLDERS: tr_key("openings.explorer.folders"),
    SidebarGroup.OPENINGS: tr_key("openings.explorer.openings"),
}
"""The sidebar's group headers (§14.4)."""


def header_text(row: LetterHeader | GroupHeader) -> str:
    return row.letter if isinstance(row, LetterHeader) else tr(GROUP_NAMES[row.group])


class CatalogModel(QAbstractListModel):
    """The list's rows: `CatalogItem`s and the headers (not selectable): `LetterHeader`s in a
    library sorted by name, `GroupHeader`s in the opening page's sidebar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: tuple[CatalogRow, ...] = ()

    @property
    def rows(self) -> tuple[CatalogRow, ...]:
        return self._rows

    def set_rows(self, rows: tuple[CatalogRow, ...]) -> None:
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = 0) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self._rows):
            return None
        row = self._rows[index.row()]
        if role == ROW_ROLE:
            return row
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return row.name if isinstance(row, CatalogItem) else header_text(row)
        if role == Qt.ItemDataRole.ToolTipRole and isinstance(row, CatalogItem):
            return row.name
        return None

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        if not index.isValid() or not isinstance(self._rows[index.row()], CatalogItem):
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable


class RowSource(Protocol):
    """What the delegate asks the page while painting a row."""

    def thumbnail(self, item: CatalogItem, size: int, ratio: float) -> QPixmap: ...

    def is_pinned(self, pin: Pin) -> bool: ...

    def subtitle(self, item: CatalogItem) -> str: ...


def pin_rect(row: QRect) -> QRect:
    """The pin toggle's square at the right of a row."""
    return QRect(
        row.right() - PADDING - PIN_SIZE + 1,
        row.top() + (row.height() - PIN_SIZE) // 2,
        PIN_SIZE,
        PIN_SIZE,
    )


def play_rect(row: QRect) -> QRect:
    """The play button's square left of the pin toggle (a compact row's)."""
    pin = pin_rect(row)
    return QRect(pin.left() - PADDING // 2 - PLAY_SIZE, pin.top(), PLAY_SIZE, PLAY_SIZE)


def draw_play(painter: QPainter, rect: QRect) -> None:
    """The play button: a green circle with a white triangle (as the home screen's)."""
    circle = QRectF(rect).adjusted(2, 2, -2, -2)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(GREEN))
    painter.drawEllipse(circle)
    side = circle.width() * 0.4
    centre = circle.center()
    triangle = QRectF(centre.x() - side / 2 + 1, centre.y() - side / 2, side, side)
    painter.setBrush(QColor("#ffffff"))
    painter.drawPath(play_path(triangle))


def play_tip(item: CatalogItem) -> str:
    """What the play button does: train the opening or open the folder."""
    if item.pin.kind is PinKind.OPENING:
        return tr("openings.train_tip", name=item.name)
    return tr("openings.open_folder_card_tip", name=item.name)


class CatalogDelegate(QStyledItemDelegate):
    """Paints a row (thumbnail, name, subtitle, progress, pin) or a header. A compact row (the
    opening page's sidebar) has the name on a line of its own, the subtitle and a short progress
    bar under it, and a play button left of the pin; its tooltip says what the play button or
    the pin does, elsewhere the name, the progress and an opening's practice streak (once it
    has had one)."""

    def __init__(
        self, source: RowSource, parent: QWidget | None = None, *, compact: bool = False
    ) -> None:
        super().__init__(parent)
        self._source = source
        self.compact = compact

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        header = not isinstance(index.data(ROW_ROLE), CatalogItem)
        return QSize(200, HEADER_HEIGHT if header else ROW_HEIGHT)

    def helpEvent(
        self,
        event: QHelpEvent,
        view: QAbstractItemView,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        item = index.data(ROW_ROLE)
        if not self.compact or event.type() != QEvent.Type.ToolTip:
            return super().helpEvent(event, view, option, index)
        if not isinstance(item, CatalogItem):
            QToolTip.hideText()
            return True
        QToolTip.showText(event.globalPos(), self.tooltip(item, option.rect, event.pos()), view)
        return True

    def tooltip(self, item: CatalogItem, rect: QRect, pos: QPoint) -> str:
        """A compact row's tooltip at `pos`."""
        if play_rect(rect).contains(pos):
            return play_tip(item)
        if pin_rect(rect).contains(pos):
            pinned = self._source.is_pinned(item.pin)
            return tr("openings.unpin_tip") if pinned else tr("openings.pin_tip")
        lines = [
            item.name,
            tr(
                "openings.bar_tip",
                learn=format_score(item.learn),
                practice=format_score(item.practice),
            ),
        ]
        if item.streak is not None and item.streak.best > 0:
            lines.append(streak_text(item.streak))
        return "\n".join(lines)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        row = index.data(ROW_ROLE)
        rect: QRect = option.rect
        palette: QPalette = option.palette
        painter.save()
        try:
            if isinstance(row, LetterHeader | GroupHeader):
                self._paint_header(painter, rect, palette, row)
            elif isinstance(row, CatalogItem):
                widget = option.widget
                style = widget.style() if widget is not None else None
                if style is not None:
                    style.drawPrimitive(
                        QStyle.PrimitiveElement.PE_PanelItemViewItem, option, painter, widget
                    )
                selected = bool(option.state & QStyle.StateFlag.State_Selected)
                ratio = widget.devicePixelRatioF() if widget is not None else 1.0
                self._paint_item(painter, rect, palette, row, selected, ratio)
        finally:
            painter.restore()

    def _paint_header(
        self, painter: QPainter, rect: QRect, palette: QPalette, header: LetterHeader | GroupHeader
    ) -> None:
        font = QFont(painter.font())
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(palette.color(QPalette.ColorRole.PlaceholderText))
        text_rect = rect.adjusted(PADDING + 4, 0, -PADDING, 0)
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft,
            header_text(header),
        )
        line = palette.color(QPalette.ColorRole.Mid)
        painter.setPen(line)
        painter.drawLine(
            rect.left() + PADDING, rect.bottom(), rect.right() - PADDING, rect.bottom()
        )

    def _paint_item(
        self,
        painter: QPainter,
        rect: QRect,
        palette: QPalette,
        item: CatalogItem,
        selected: bool,
        ratio: float,
    ) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        top = rect.top() + (rect.height() - THUMBNAIL) // 2
        thumb = QRect(rect.left() + PADDING, top, THUMBNAIL, THUMBNAIL)
        painter.drawPixmap(thumb, self._source.thumbnail(item, THUMBNAIL, ratio))
        pin = pin_rect(rect)
        pinned = self._source.is_pinned(item.pin)
        muted = palette.color(QPalette.ColorRole.PlaceholderText)
        pin_colour = QColor(PIN_COLOUR) if pinned else muted
        draw_pin(painter, QRectF(pin.adjusted(5, 5, -5, -5)), pin_colour, pinned)
        if self.compact:
            self._paint_compact(painter, rect, palette, item, selected, thumb)
            return
        bar_right = pin.left() - 2 * PADDING
        bar_left = max(thumb.right() + 3 * PADDING, bar_right - BAR_WIDTH)
        middle = rect.top() + rect.height() // 2
        bar = QRectF(bar_left, middle - BAR_HEIGHT - 3, bar_right - bar_left, BAR_HEIGHT)
        paint_dual_progress(
            painter, bar, item.learn, item.practice, palette.color(QPalette.ColorRole.Mid)
        )
        text = palette.color(
            QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
        )
        small = QFont(painter.font())
        small.setPointSizeF(max(7.0, small.pointSizeF() - 1))
        painter.setFont(small)
        painter.setPen(text if selected else muted)
        percent = tr(
            "openings.card_progress",
            learn=format_score(item.learn),
            practice=format_score(item.practice),
        )
        painter.drawText(
            QRect(bar_left, middle + 2, bar_right - bar_left, rect.bottom() - middle - 2),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            percent,
        )
        text_left = thumb.right() + PADDING + 4
        text_width = max(0, bar_left - 2 * PADDING - text_left)
        bold = QFont(painter.font())
        bold.setPointSizeF(small.pointSizeF() + 1)
        bold.setBold(True)
        painter.setFont(bold)
        painter.setPen(text)
        name = painter.fontMetrics().elidedText(item.name, Qt.TextElideMode.ElideRight, text_width)
        painter.drawText(
            QRect(text_left, rect.top(), text_width, middle - rect.top()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
            name,
        )
        painter.setFont(small)
        painter.setPen(text if selected else muted)
        subtitle = painter.fontMetrics().elidedText(
            self._source.subtitle(item), Qt.TextElideMode.ElideRight, text_width
        )
        painter.drawText(
            QRect(text_left, middle + 2, text_width, rect.bottom() - middle - 2),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            subtitle,
        )

    def _paint_compact(
        self,
        painter: QPainter,
        rect: QRect,
        palette: QPalette,
        item: CatalogItem,
        selected: bool,
        thumb: QRect,
    ) -> None:
        play = play_rect(rect)
        draw_play(painter, play)
        text_left = thumb.right() + PADDING + 4
        text_right = play.left() - PADDING
        text_width = max(0, text_right - text_left)
        middle = rect.top() + rect.height() // 2
        muted = palette.color(QPalette.ColorRole.PlaceholderText)
        text = palette.color(
            QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
        )
        small = QFont(painter.font())
        small.setPointSizeF(max(7.0, small.pointSizeF() - 1))
        bold = QFont(small)
        bold.setPointSizeF(small.pointSizeF() + 1)
        bold.setBold(True)
        painter.setFont(bold)
        painter.setPen(text)
        name = painter.fontMetrics().elidedText(item.name, Qt.TextElideMode.ElideRight, text_width)
        painter.drawText(
            QRect(text_left, rect.top(), text_width, middle - rect.top()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
            name,
        )
        bar_left = max(text_left, text_right - COMPACT_BAR_WIDTH)
        painter.setFont(small)
        line = QRect(text_left, middle + 2, text_width, painter.fontMetrics().height())
        bar = QRectF(
            bar_left, line.center().y() - BAR_HEIGHT / 2 + 1, text_right - bar_left, BAR_HEIGHT
        )
        paint_dual_progress(
            painter, bar, item.learn, item.practice, palette.color(QPalette.ColorRole.Mid)
        )
        painter.setPen(text if selected else muted)
        subtitle_width = max(0, bar_left - PADDING - text_left)
        subtitle = painter.fontMetrics().elidedText(
            self._source.subtitle(item), Qt.TextElideMode.ElideRight, subtitle_width
        )
        painter.drawText(
            QRect(text_left, line.top(), subtitle_width, line.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            subtitle,
        )


class CatalogList(QListView):
    """The list: a click on a row's pin toggles it, elsewhere activates the row (as Enter
    does); a right click asks for the row's menu. Subclasses change what a click does
    (`_clicked`)."""

    row_activated = Signal(int)
    pin_clicked = Signal(int)
    menu_requested = Signal(int, object)
    """The row and the global `QPoint`."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

    def _item_row(self, pos: QPoint) -> int | None:
        index = self.indexAt(pos)
        if not index.isValid() or not isinstance(index.data(ROW_ROLE), CatalogItem):
            return None
        return index.row()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position().toPoint()
        row = self._item_row(pos)
        if row is not None:
            self._clicked(row, pos)

    def _clicked(self, row: int, pos: QPoint) -> None:
        """A left click at `pos` on the item row `row`."""
        if pin_rect(self.visualRect(self.model().index(row, 0))).contains(pos):
            self.pin_clicked.emit(row)
        else:
            self.row_activated.emit(row)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        index = self.currentIndex()
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and index.isValid():
            self.row_activated.emit(index.row())
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        row = self._item_row(event.pos())
        if row is not None:
            self.setCurrentIndex(self.model().index(row, 0))
            self.menu_requested.emit(row, event.globalPos())


class CatalogPage(OpeningPage):
    """What a library and the opening page's sidebar share (§14.4, §14.9): the openings and
    folders as `CatalogItem`s with their progress, shown in a `CatalogList` whose rows the page
    helps paint (`RowSource`: thumbnails, pins, subtitles), with the pin toggles and the
    right-click menus. A subclass sets up the list (`_init_list`) and says which items there are
    (`_make_items`) and which rows show (`_fill`)."""

    def _init_list(self, catalog_list: CatalogList, *, compact: bool = False) -> None:
        self._progress_by_id: dict[uuid.UUID, OpeningProgress] = {}
        self._items: list[CatalogItem] = []
        self._by_id: dict[uuid.UUID, Opening] = {}
        self._thumbnails: dict[tuple[uuid.UUID, int, float], QPixmap] = {}
        """Folder thumbnails made so far (opening boards are cached by `mini_boards`)."""
        self.model = CatalogModel(self)
        self.list = catalog_list
        self.list.setModel(self.model)
        self.delegate = CatalogDelegate(self, self.list, compact=compact)
        self.list.setItemDelegate(self.delegate)
        self.list.row_activated.connect(self.activate_row)
        self.list.pin_clicked.connect(self.toggle_pin_row)
        self.list.menu_requested.connect(
            lambda row, pos: (menu := self.menu_for_row(row)) and menu.exec(pos)
        )

    # --- public ----------------------------------------------------------------------------

    @property
    def items(self) -> list[CatalogItem]:
        """Every opening or folder the list can show, as rows show them (not filtered)."""
        return self._items

    @property
    def rows(self) -> tuple[CatalogRow, ...]:
        """The rows shown."""
        return self.model.rows

    def row_names(self) -> list[str]:
        """The rows as text: a name, or a header as `[A]` or `[Pinned]`."""
        return [r.name if isinstance(r, CatalogItem) else f"[{header_text(r)}]" for r in self.rows]

    def row_of(self, name: str) -> int:
        """The row showing the item named `name`."""
        return next(
            i for i, r in enumerate(self.rows) if isinstance(r, CatalogItem) and r.name == name
        )

    def activate_row(self, row: int) -> None:
        """Train the row's opening, or open its folder."""
        item = self._item(row)
        if item is not None:
            self.activate(item.pin)

    def activate(self, pin: Pin) -> None:
        """Train the opening, or open the folder, of `pin`."""
        if (opening := self._by_id.get(pin.id)) is not None:
            self._train(opening)
        elif (folder := self._folder_scan.get(pin.id)) is not None:
            self.folder_requested.emit(folder)

    def toggle_pin_row(self, row: int) -> bool:
        """Pin the row's opening or folder, or unpin it; whether it was saved."""
        item = self._item(row)
        return item is not None and self.commands.set_pinned(item.pin, not self.is_pinned(item.pin))

    def menu_for_row(self, row: int) -> QMenu | None:
        """The row's right-click menu (`OpeningCommands`)."""
        item = self._item(row)
        if item is None:
            return None
        if (opening := self._by_id.get(item.pin.id)) is not None:
            return self.commands.opening_menu(opening, self._folder_scan, self)
        if (folder := self._folder_scan.get(item.pin.id)) is not None:
            return self.commands.folder_menu(folder, self._folder_scan, self)
        return None

    # --- RowSource -------------------------------------------------------------------------

    def thumbnail(self, item: CatalogItem, size: int, ratio: float) -> QPixmap:
        if (opening := self._by_id.get(item.pin.id)) is not None:
            return self.mini_boards.pixmap(opening.board, size, ratio, opening.side)
        key = (item.pin.id, size, ratio)
        cached = self._thumbnails.get(key)
        if cached is None:
            folder = self._folder_scan.get(item.pin.id)
            ids = () if folder is None else folder.set_ids
            loaded = [self._scan_by_id[i] for i in ids if i in self._scan_by_id]
            loaded.sort(key=lambda o: (not o.side, sort_key(o)))
            cached, _icon = folder_thumbnail(
                self.mini_boards,
                self._folders.icon_path(item.pin.id),
                loaded,
                size,
                ratio,
                faint(self),
            )
            self._thumbnails[key] = cached
        return cached

    def is_pinned(self, pin: Pin) -> bool:
        return pin in self._folder_scan.pins

    def subtitle(self, item: CatalogItem) -> str:
        if item.side is not None:
            return tr(
                "openings.library.opening_subtitle",
                side=tr(SIDE_SHORT[item.side]),
                count=item.count,
            )
        return tr("openings.folder_count", count=item.count)

    # --- the page --------------------------------------------------------------------------

    @property
    def _scan_by_id(self) -> dict[uuid.UUID, Opening]:
        return {o.set_id: o for o in self._scan.openings}

    def _progress_openings(self) -> Iterable[Opening]:
        return self._scan.openings  # the folders' openings too

    def _build(self) -> None:
        self._by_id = {o.set_id: o for o in self._shown}
        self._thumbnails.clear()

    def _show_more_progress(self, progress: Mapping[uuid.UUID, OpeningProgress]) -> None:
        self._progress_by_id = dict(progress)
        self._make_items()
        self._fill()

    def _saved_changed(self) -> None:
        """A pin or folder was saved: read the folders again (no rescan, no progress read)."""
        self._folder_scan = self._folders.prune(self._scan)
        self._thumbnails.clear()
        self._make_items()
        self._fill()

    def _render_thumbnails(self) -> None:
        self._thumbnails.clear()
        self.list.viewport().update()

    def _make_items(self) -> None:
        """Make `_items` from the openings, folders and progress."""

    def _fill(self) -> None:
        """Show the rows."""

    def _opening_items(self) -> list[CatalogItem]:
        """An item per opening shown (`_shown`)."""
        progress = self._progress_by_id
        return [_opening_item(o, progress.get(o.set_id)) for o in self._shown]

    def _folder_items(self) -> list[CatalogItem]:
        """An item per folder, with its loaded openings' combined progress."""
        by_id = self._scan_by_id
        return [
            _folder_item(
                folder, [by_id[i] for i in folder.set_ids if i in by_id], self._progress_by_id
            )
            for folder in self.folders
        ]

    def _item(self, row: int) -> CatalogItem | None:
        rows = self.model.rows
        found = rows[row] if 0 <= row < len(rows) else None
        return found if isinstance(found, CatalogItem) else None


class LibraryPage(CatalogPage):
    """The library of every opening or of every folder (§14.9). Beside the title, the openings
    library has "Import Opening" and "Statistics", the folders library a "+" that makes a
    folder."""

    back_requested = Signal()
    stats_requested = Signal()
    """The user asked for the opening statistics (§14.6)."""

    def __init__(
        self,
        kind: LibraryKind,
        openings: OpeningSource,
        progress: Progress,
        settings: SettingsStore,
        piece_sets: PieceSetScan,
        parent: QWidget | None = None,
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
            choose_folder=choose_folder,
        )
        self.kind = kind
        self._side: chesscore.Color | None = None
        self.setStyleSheet(self.styleSheet() + _STYLE)
        title_key, search_key, _ = TEXTS[kind]
        self.back_button = BackButton(BACK_TO_OPENINGS)
        self.back_button.clicked.connect(lambda: self.back_requested.emit())
        self.title_label = QLabel()
        self.title_label.setObjectName("title")
        self._texts.bind(self.title_label.setText, title_key)
        self.import_button = QPushButton()
        self.import_button.setObjectName("statsButton")
        self.import_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.bind(self.import_button.setText, "openings.import")
        self._texts.bind(self.import_button.setToolTip, "openings.import_tip")
        self.import_button.clicked.connect(self.import_openings)
        self.stats_button = QPushButton()
        self.stats_button.setObjectName("statsButton")
        self.stats_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.bind(self.stats_button.setText, "openings.statistics")
        self._texts.bind(self.stats_button.setToolTip, "openings.statistics_tip")
        self.stats_button.clicked.connect(lambda: self.stats_requested.emit())
        self.add_button = AddButton()
        self.add_button.setObjectName("statsButton")
        self._texts.bind(self.add_button.setAccessibleName, "openings.new_folder")
        self.add_button.clicked.connect(self.new_folder)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(self.title_label, 1)
        for button in (self.import_button, self.stats_button, self.add_button):
            title_row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        hidden = (
            (self.add_button,)
            if kind is LibraryKind.OPENINGS
            else (self.import_button, self.stats_button)
        )
        for button in hidden:
            button.hide()
        self.search_edit = QLineEdit()
        self.search_edit.setClearButtonEnabled(True)
        self._texts.bind(self.search_edit.setPlaceholderText, search_key)
        self.search_edit.textChanged.connect(lambda _text: self._fill())
        self.search_edit.returnPressed.connect(self._activate_first)
        find = QShortcut(QKeySequence(QKeySequence.StandardKey.Find), self)
        find.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        find.activated.connect(self.focus_search)
        self.sort_combo = QComboBox()
        for sort, _key in SORTS[kind]:
            self.sort_combo.addItem("", sort.value)
        self.sort_combo.currentIndexChanged.connect(lambda _index: self._fill())
        self.side_buttons: dict[chesscore.Color | None, QPushButton] = {}
        self._side_group = QButtonGroup(self)
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.addWidget(self.search_edit, 1)
        if kind is LibraryKind.OPENINGS:
            for side, _key in SIDE_FILTERS:
                button = QPushButton()
                button.setObjectName("sideButton")
                button.setCheckable(True)
                button.setChecked(side is None)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(lambda _checked=False, side=side: self.set_side(side))
                self._side_group.addButton(button)
                self.side_buttons[side] = button
                toolbar.addWidget(button)
        self.sort_label = QLabel()
        self.sort_label.setObjectName("muted")
        self._texts.bind(self.sort_label.setText, "openings.library.sort_label")
        self.sort_label.setBuddy(self.sort_combo)
        toolbar.addSpacing(8)
        toolbar.addWidget(self.sort_label)
        toolbar.addWidget(self.sort_combo)
        self._init_list(CatalogList())
        self.empty_label = QLabel()
        self.empty_label.setObjectName("empty")
        self.empty_label.setWordWrap(True)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 16)
        layout.setSpacing(8)
        layout.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addLayout(title_row)
        layout.addLayout(toolbar)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.empty_label, 1)
        self.retranslate()

    # --- public ----------------------------------------------------------------------------

    @property
    def sort(self) -> CatalogSort:
        value = self.sort_combo.currentData()
        return CatalogSort(value) if isinstance(value, str) else CatalogSort.NAME

    def set_sort(self, sort: CatalogSort) -> None:
        self.sort_combo.setCurrentIndex(self.sort_combo.findData(sort.value))

    @property
    def side(self) -> chesscore.Color | None:
        return self._side

    def set_side(self, side: chesscore.Color | None) -> None:
        """Show only the openings played as `side` (`None`: all)."""
        self._side = side
        if (button := self.side_buttons.get(side)) is not None:
            button.setChecked(True)
        self._fill()

    def focus_search(self) -> None:
        self.search_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_edit.selectAll()

    def retranslate(self) -> None:
        super().retranslate()
        for i, (_sort, key) in enumerate(SORTS[self.kind]):
            self.sort_combo.setItemText(i, tr(key))
        for side, key in SIDE_FILTERS:
            if (button := self.side_buttons.get(side)) is not None:
                button.setText(tr(key))
        no_openings = not self._scan.openings
        self.add_button.setEnabled(not no_openings)
        self.add_button.setToolTip(
            tr("openings.new_folder_empty_tip") if no_openings else tr("openings.new_folder_tip")
        )
        self._show_empty()
        self.list.viewport().update()

    def _select(self, scan: OpeningScan) -> tuple[Opening, ...]:
        return scan.openings if self.kind is LibraryKind.OPENINGS else ()

    def _make_items(self) -> None:
        if self.kind is LibraryKind.OPENINGS:
            self._items = self._opening_items()
        else:
            self._items = self._folder_items()

    def _fill(self) -> None:
        """Show the rows for the search text, side and sort, keeping the scroll position."""
        scroll = self.list.verticalScrollBar().value()
        rows = catalog_rows(
            self._items, query=self.search_edit.text(), sort=self.sort, side=self._side
        )
        if rows != self.model.rows:
            self.model.set_rows(rows)
            self.list.verticalScrollBar().setValue(scroll)
        else:
            self.list.viewport().update()
        self._show_empty()

    def _show_empty(self) -> None:
        empty = not self.model.rows
        self.list.setVisible(not empty)
        self.empty_label.setVisible(empty)
        if not self._items:
            self.empty_label.setText(tr(TEXTS[self.kind][2]))
        elif not self.search_edit.text().strip():
            self.empty_label.setText(tr("openings.library.no_side_match"))
        else:
            self.empty_label.setText(
                tr("openings.library.no_match", query=self.search_edit.text().strip())
            )

    def _activate_first(self) -> None:
        """Enter in the search field: the first row, if it is the only match."""
        items = [r for r in self.rows if isinstance(r, CatalogItem)]
        if len(items) == 1:
            self.activate_row(self.rows.index(items[0]))


def _opening_item(opening: Opening, progress: OpeningProgress | None) -> CatalogItem:
    last = None if progress is None else progress.last_trained
    return CatalogItem(
        Pin.opening(opening.set_id),
        opening.name,
        opening.line_count,
        0.0 if progress is None else progress.learn,
        0.0 if progress is None else progress.practice,
        None if last is None else last.ts_ms,
        opening.side,
        None if progress is None else progress.streak,
    )


def _folder_item(
    folder: OpeningFolder, loaded: list[Opening], progress: Mapping[uuid.UUID, OpeningProgress]
) -> CatalogItem:
    """A folder with its loaded openings' combined progress (0% without any, §14.7)."""
    parts = [progress[o.set_id] for o in loaded if o.set_id in progress]
    combined = combined_progress(parts) if parts else None
    last = combined.last_trained if combined is not None else None
    return CatalogItem(
        Pin.folder(folder.id),
        folder.name,
        len(loaded),
        0.0 if combined is None else combined.learn,
        0.0 if combined is None else combined.practice,
        None if last is None else last.ts_ms,
    )

"""The opening training page: a board and a sidebar of the openings and folders that reach its
position. See SPEC.md §14.4.

The board on the left takes moves for both sides; the sidebar on the right lists the pinned
items (in the pins' order, reordered by dragging a row), then the other folders, then the other
openings, keeping only the openings played as the chosen side ("White" / "Black", which also
turns the board) that reach the board's position (`openings.PositionIndex`; nothing is filtered
at the initial position) and the folders holding one. A click on an opening highlights it and
shows its position on the board; a click on a folder only highlights it; a double click (or
Enter, or the row's play button) trains the opening or opens the folder. "Take back" and "Reset"
step the board back; the moves played are listed under them. The title row's "+" menu, the
links to the libraries and the files that did not load are as on the other opening pages
(`opening_view`, `opening_library`). The board, the side and the highlight stay while the app
runs.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QMimeData, QModelIndex, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QDrag,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QKeyEvent,
    QMouseEvent,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import chesscore
from chess_trainer.i18n import tr, tr_key
from chess_trainer.openings import (
    CatalogItem,
    FolderStore,
    GroupHeader,
    Opening,
    OpeningScan,
    Pin,
    PositionIndex,
    SidebarGroup,
    at_start,
    moves_text,
    opening_board,
    pin_drop_index,
    sidebar_rows,
)
from chess_trainer.pieceset import PieceSetScan
from chess_trainer.settings import Settings, SettingsStore
from chess_trainer.ui.board import ChessBoardWidget
from chess_trainer.ui.dialogs import Dialogs
from chess_trainer.ui.icons import AddButton
from chess_trainer.ui.opening_commands import IconChooser, OpeningSource
from chess_trainer.ui.opening_folder_dialog import (
    FolderChooser,
    FolderEditor,
    FolderPicker,
    FolderRenamer,
)
from chess_trainer.ui.opening_library import (
    HEADER_HEIGHT,
    PADDING,
    ROW_HEIGHT,
    CatalogList,
    CatalogModel,
    CatalogPage,
    pin_rect,
    play_rect,
)
from chess_trainer.ui.opening_view import (
    PIN_MIME_FORMAT,
    LibraryLink,
    LibraryLinks,
    Progress,
    pin_from_text,
    pin_to_text,
)
from chess_trainer.ui.set_info_dialog import InfoViewer
from chess_trainer.ui.settings_dialog import open_in_file_manager
from chess_trainer.ui.theme import board_theme

_log = logging.getLogger(__name__)

MARGIN = 24
"""Space around the board and the sidebar."""
GAP = 16
"""Between the board and the sidebar."""
SIDEBAR_MIN = 380
SIDEBAR_MAX = 460
"""The sidebar is a third of the page wide, within these."""
DROP_MARKER_HEIGHT = 4

_STYLE = """
#panel { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
#sideButton { padding: 5px 12px; }
#sideButton:checked { font-weight: 600; }
#moves { color: palette(placeholder-text); }
#dropMarker { background: palette(highlight); border-radius: 2px; }
"""

SIDE_TEXTS = {
    chesscore.WHITE: (
        tr_key("openings.library.side_white"),
        tr_key("openings.explorer.white_tip"),
    ),
    chesscore.BLACK: (
        tr_key("openings.library.side_black"),
        tr_key("openings.explorer.black_tip"),
    ),
}
"""Each side button's text and tooltip."""


class SidebarList(CatalogList):
    """The sidebar's list. A click on a row asks to select it (`row_clicked`), on its play
    button to activate it, on its pin to toggle it; a double click activates the item the first
    click selected (`double_clicked`; that click may have changed the rows under the cursor).
    A pinned row can be dragged among the pinned rows (a marker shows where it drops)."""

    row_clicked = Signal(int)
    play_clicked = Signal(int)
    double_clicked = Signal()
    current_moved = Signal(int)
    """The keyboard moved the current row there."""
    pin_dropped = Signal(object, object)
    """A pinned row's `Pin` was dropped before the pinned row of that `Pin` (`None`: after the
    last pinned row)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._press: tuple[QPoint, int | None] | None = None
        self._moved = False
        self._clicked_row = False
        """The last click selected a row (a double click then activates it)."""
        self._after_double = False
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.marker = QFrame(self.viewport())
        self.marker.setObjectName("dropMarker")
        self.marker.hide()

    @property
    def catalog(self) -> CatalogModel:
        model = self.model()
        assert isinstance(model, CatalogModel)
        return model

    def pinned_items(self) -> list[tuple[int, CatalogItem]]:
        """The pinned group's rows and their items."""
        found: list[tuple[int, CatalogItem]] = []
        pinned = False
        for i, row in enumerate(self.catalog.rows):
            if isinstance(row, GroupHeader):
                pinned = row.group is SidebarGroup.PINNED
            elif pinned and isinstance(row, CatalogItem):
                found.append((i, row))
        return found

    def drop_spot(self, pin: Pin, pos: QPoint) -> tuple[Pin | None, int] | None:
        """Where the pinned row of `pin` dropped at `pos` goes: before the pinned row of the
        `Pin` returned (`None`: after the last one), and the marker's y; `None` unless `pin`'s
        row is one of the pinned rows."""
        pinned = self.pinned_items()
        if pin not in (item.pin for _, item in pinned):
            return None
        for row, item in pinned:
            rect = self.visualRect(self.catalog.index(row, 0))
            if pos.y() < rect.center().y():
                return item.pin, rect.top()
        last = self.visualRect(self.catalog.index(pinned[-1][0], 0))
        return None, last.bottom() + 1

    def drop(self, pin: Pin, pos: QPoint) -> bool:
        """Drop the pinned row of `pin` at `pos`; whether it was dropped among the pinned
        rows."""
        self.marker.hide()
        spot = self.drop_spot(pin, pos)
        if spot is None:
            return False
        self.pin_dropped.emit(pin, spot[0])
        return True

    # --- mouse and keys --------------------------------------------------------------------

    def _on_control(self, row: int, pos: QPoint) -> bool:
        rect = self.visualRect(self.catalog.index(row, 0))
        return play_rect(rect).contains(pos) or pin_rect(rect).contains(pos)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        # The page decides what is selected (on release); the list only takes the focus.
        pos = event.position().toPoint()
        self._press = pos, self._item_row(pos)
        self._moved = self._clicked_row = self._after_double = False
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._press is None or not event.buttons() & Qt.MouseButton.LeftButton:
            super().mouseMoveEvent(event)
            return
        pos, row = self._press
        if (event.position().toPoint() - pos).manhattanLength() < QApplication.startDragDistance():
            return
        self._press = None
        self._moved = True
        if row is not None and row in (r for r, _ in self.pinned_items()):
            self._drag(row, pos)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        skip = self._moved or self._after_double
        self._press = None
        self._moved = self._after_double = False
        if not skip:
            super().mouseReleaseEvent(event)

    def _clicked(self, row: int, pos: QPoint) -> None:
        rect = self.visualRect(self.catalog.index(row, 0))
        if play_rect(rect).contains(pos):
            self.play_clicked.emit(row)
        elif pin_rect(rect).contains(pos):
            self.pin_clicked.emit(row)
        else:
            self._clicked_row = True
            self.row_clicked.emit(row)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        event.accept()
        self._after_double = True
        pos = event.position().toPoint()
        row = self._item_row(pos)
        if self._clicked_row and (row is None or not self._on_control(row, pos)):
            self.double_clicked.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        before = self.currentIndex()
        super().keyPressEvent(event)
        current = self.currentIndex()
        if current.isValid() and current != before:
            self.current_moved.emit(current.row())

    # --- dragging a pinned row -------------------------------------------------------------

    def _drag(self, row: int, press: QPoint) -> None:
        item = self.catalog.rows[row]
        if not isinstance(item, CatalogItem):
            return
        rect = self.visualRect(self.catalog.index(row, 0))
        mime = QMimeData()
        mime.setData(PIN_MIME_FORMAT, pin_to_text(item.pin).encode("ascii"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(self.viewport().grab(rect))
        drag.setHotSpot(press - rect.topLeft())
        drag.exec(Qt.DropAction.MoveAction)
        self.marker.hide()

    def _dragged_pin(self, event: QDragEnterEvent | QDragMoveEvent | QDropEvent) -> Pin | None:
        mime = event.mimeData()
        if not mime.hasFormat(PIN_MIME_FORMAT):
            return None
        pin = pin_from_text(bytes(mime.data(PIN_MIME_FORMAT).data()).decode("ascii", "replace"))
        return next((item.pin for _, item in self.pinned_items() if item.pin == pin), None)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._dragged_pin(event) is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        pin = self._dragged_pin(event)
        if pin is None:
            event.ignore()
            return
        event.acceptProposedAction()
        spot = self.drop_spot(pin, event.position().toPoint())
        if spot is not None:
            width = self.viewport().width() - 2 * PADDING
            y = spot[1] - DROP_MARKER_HEIGHT // 2
            self.marker.setGeometry(PADDING, y, width, DROP_MARKER_HEIGHT)
            self.marker.show()
            self.marker.raise_()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self.marker.hide()

    def dropEvent(self, event: QDropEvent) -> None:
        pin = self._dragged_pin(event)
        if pin is None:
            event.ignore()
            return
        event.acceptProposedAction()
        # after the drag's own event handling: the rows are rebuilt when the pin moves
        position = event.position().toPoint()
        QTimer.singleShot(0, lambda: self.drop(pin, position))


class OpeningView(CatalogPage):
    """The opening training page (§14.4): the board and the sidebar of openings and folders."""

    openings_library_requested = Signal()
    """Show the library of every opening (§14.9)."""
    folders_library_requested = Signal()
    """Show the library of every folder (§14.9)."""

    def __init__(
        self,
        openings: OpeningSource,
        progress: Progress,
        settings: SettingsStore,
        piece_sets: PieceSetScan,
        parent: QWidget | None = None,
        *,
        open_folder: Callable[[Path], object] = open_in_file_manager,
        show_info: InfoViewer | None = None,
        folders: FolderStore | None = None,
        choose_folder: FolderChooser | None = None,
        dialogs: Dialogs | None = None,
        edit_folder: FolderEditor | None = None,
        rename_folder: FolderRenamer | None = None,
        choose_icon: IconChooser | None = None,
        pick_folder: FolderPicker | None = None,
    ) -> None:
        """`folders` keeps the opening folders (default: `openings.json` in the openings folder);
        `choose_folder` shows the "New folder" dialog (default: the modal `FolderDialog`)."""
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
        self._index = PositionIndex()
        self._side = chesscore.WHITE
        self._selected: Pin | None = None
        self._folder_openings: dict[uuid.UUID, frozenset[uuid.UUID]] = {}
        self.setStyleSheet(self.styleSheet() + _STYLE)

        self.board = ChessBoardWidget(board_theme(settings.current, piece_sets), self)
        self.board.move_made.connect(lambda _move: self._board_changed())
        self.panel = QFrame(self)
        self.panel.setObjectName("panel")

        self.title_label = QLabel()
        self.title_label.setObjectName("title")
        self._texts.bind(self.title_label.setText, "openings.title")
        self.add_button = AddButton()
        self.add_button.setObjectName("statsButton")
        self._texts.bind(self.add_button.setToolTip, "openings.add_tip")
        self._texts.bind(self.add_button.setAccessibleName, "openings.add_tip")
        self.add_button.clicked.connect(self._show_add_menu)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(self.title_label, 1)
        title_row.addWidget(self.add_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.side_buttons: dict[chesscore.Color, QPushButton] = {}
        self._side_group = QButtonGroup(self)
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(4)
        for side in (chesscore.WHITE, chesscore.BLACK):
            button = QPushButton()
            button.setObjectName("sideButton")
            button.setCheckable(True)
            button.setChecked(side == self._side)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, side=side: self.set_side(side))
            self._side_group.addButton(button)
            self.side_buttons[side] = button
            controls.addWidget(button)
        controls.addStretch(1)
        self.take_back_button = self._control(tr_key("openings.explorer.take_back"), self.take_back)
        self._texts.bind(self.take_back_button.setToolTip, "openings.explorer.take_back_tip")
        self.reset_button = self._control(tr_key("openings.explorer.reset"), self.reset_board)
        self._texts.bind(self.reset_button.setToolTip, "openings.explorer.reset_tip")
        controls.addWidget(self.take_back_button)
        controls.addWidget(self.reset_button)
        self.moves_label = QLabel()
        self.moves_label.setObjectName("moves")
        self.moves_label.setWordWrap(True)
        self.moves_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.sidebar_list = SidebarList()
        self.sidebar_list.setMinimumHeight(HEADER_HEIGHT + 2 * ROW_HEIGHT)
        self._init_list(self.sidebar_list, compact=True)
        self.sidebar_list.row_clicked.connect(self.select_row)
        self.sidebar_list.play_clicked.connect(self.activate_row)
        self.sidebar_list.double_clicked.connect(self.activate_selected)
        self.sidebar_list.current_moved.connect(self._highlight_row)
        self.sidebar_list.pin_dropped.connect(self.move_pinned)
        self.empty_label = QLabel()
        self.empty_label.setObjectName("empty")
        self.empty_label.setWordWrap(True)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.empty_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.folder_button = QPushButton()
        self.folder_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.bind(self.folder_button.setText, "openings.open_folder")
        self.folder_button.clicked.connect(lambda: self._open_folder(self._openings.directory))

        self.all_openings_button = LibraryLink()
        self.all_openings_button.clicked.connect(lambda: self.openings_library_requested.emit())
        self.all_folders_button = LibraryLink()
        self.all_folders_button.clicked.connect(lambda: self.folders_library_requested.emit())
        self.library_links = LibraryLinks([self.all_openings_button, self.all_folders_button])
        self.problems_title = QLabel()
        self.problems_title.setObjectName("sideName")
        self._texts.bind(self.problems_title.setText, "openings.not_loaded")
        self.problems_label = QLabel()
        self.problems_label.setObjectName("muted")
        self.problems_label.setWordWrap(True)
        self.problems_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        column = QVBoxLayout(self.panel)
        column.setContentsMargins(12, 12, 12, 12)
        column.setSpacing(8)
        column.addLayout(title_row)
        column.addLayout(controls)
        column.addWidget(self.moves_label)
        column.addWidget(self.list, 1)
        column.addWidget(self.empty_label, 1)
        column.addWidget(self.folder_button, 0, Qt.AlignmentFlag.AlignLeft)
        column.addWidget(self.library_links)
        column.addWidget(self.problems_title)
        column.addWidget(self.problems_label)
        self.apply_settings(settings.current)
        self.retranslate()

    def _control(self, key: str, action: Callable[[], object]) -> QPushButton:
        button = QPushButton()
        button.setObjectName("statsButton")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._texts.bind(button.setText, key)
        button.clicked.connect(lambda _checked=False: action())
        return button

    # --- public ----------------------------------------------------------------------------

    @property
    def all_openings(self) -> tuple[Opening, ...]:
        """Every loaded opening."""
        return self._scan.openings

    @property
    def side(self) -> chesscore.Color:
        """The side whose openings are listed, at the bottom of the board."""
        return self._side

    @property
    def selected(self) -> Pin | None:
        """The highlighted opening or folder."""
        return self._selected

    def set_side(self, side: chesscore.Color) -> None:
        """List the openings played as `side` and turn the board to it."""
        self._side = side
        self.side_buttons[side].setChecked(True)
        self.board.set_orientation(side)
        self._fill()

    def take_back(self) -> None:
        """Take back the board's last move."""
        if self.board.board().move_stack:
            self.board.undo_move()
            self._board_changed()

    def reset_board(self) -> None:
        """Back to the initial position."""
        self.board.set_board(chesscore.Board(), orientation=self._side)
        self._board_changed()

    def select_row(self, row: int) -> None:
        """Highlight the row's item; an opening's position is shown on the board too (§14.4)."""
        item = self._item(row)
        if item is None:
            return
        self._selected = item.pin
        opening = self._by_id.get(item.pin.id)
        if opening is None:
            self._apply_selection()
            return
        self.board.set_board(opening_board(opening), orientation=self._side)
        self._board_changed()

    def activate_selected(self) -> None:
        """Train the highlighted opening or open the highlighted folder."""
        if self._selected is not None:
            self.activate(self._selected)

    def move_pinned(self, pin: Pin, before: Pin | None) -> bool:
        """Move `pin` before the pinned row of `before` (`None`: after the last pinned row
        shown); whether it moved."""
        pins = [item.pin for _, item in self.sidebar_list.pinned_items()]
        if pin not in pins or pin not in self.pins:
            return False
        index = pin_drop_index(self.pins, pin, before, pins[-1])
        if index == self.pins.index(pin):
            return False
        return self.commands.move_pin(pin, index)

    def add_menu(self) -> QMenu:
        """The "+" button's menu: "New folder" (disabled without any opening) and "Import
        Opening"."""
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        empty = not self._scan.openings
        new_folder = menu.addAction(tr("openings.new_folder"))
        new_folder.setEnabled(not empty)
        new_folder.setToolTip(
            tr("openings.new_folder_empty_tip") if empty else tr("openings.new_folder_tip")
        )
        new_folder.triggered.connect(self.new_folder)
        import_action = menu.addAction(tr("openings.import"))
        import_action.setToolTip(tr("openings.import_tip"))
        import_action.triggered.connect(self.import_openings)
        return menu

    def apply_settings(self, settings: Settings) -> None:
        super().apply_settings(settings)
        self.board.set_theme(board_theme(settings, self._piece_sets))
        self.board.set_animation_ms(settings.animation_ms)
        self.board.set_show_coordinates(settings.show_coordinates)
        self.board.set_show_legal_moves(settings.show_legal_moves)
        self.board.set_highlight_last_move(settings.highlight_last_move)

    def retranslate(self) -> None:
        super().retranslate()
        for side, (text, tip) in SIDE_TEXTS.items():
            self.side_buttons[side].setText(tr(text))
            self.side_buttons[side].setToolTip(tr(tip))
        self.all_openings_button.setText(
            tr("openings.all_openings", count=len(self._scan.openings))
        )
        self.all_openings_button.setToolTip(tr("openings.all_openings_tip"))
        self.all_folders_button.setText(tr("openings.all_folders", count=len(self.folders)))
        self.all_folders_button.setToolTip(tr("openings.all_folders_tip"))
        problems = [
            tr("openings.problem", name=p.path.name, error=p.message) for p in self._scan.problems
        ]
        if self._folder_scan.problem is not None:
            name, error = self._folders.path.name, self._folder_scan.problem
            problems.append(tr("openings.problem", name=name, error=error))
        self.problems_title.setVisible(bool(problems))
        self.problems_label.setVisible(bool(problems))
        self.problems_label.setText("\n".join(problems))
        self._show_board_state()
        self._show_empty()
        self.list.viewport().update()

    # --- geometry --------------------------------------------------------------------------

    def sidebar_width(self) -> int:
        return max(SIDEBAR_MIN, min(SIDEBAR_MAX, self.width() // 3))

    def group_rects(self) -> tuple[QRect, QRect]:
        """Where the board and the sidebar go: side by side and centred together, the board
        square and level with the sidebar's top, the sidebar as tall as the page."""
        sidebar = self.sidebar_width()
        height = self.height() - 2 * MARGIN
        side = max(
            self.board.minimumWidth(), min(self.width() - 2 * MARGIN - GAP - sidebar, height)
        )
        left = max(MARGIN, (self.width() - side - GAP - sidebar) // 2)
        board = QRect(left, MARGIN, side, side)
        panel = QRect(left + side + GAP, MARGIN, sidebar, max(side, height))
        return board, panel

    def resizeEvent(self, event: QResizeEvent) -> None:
        board, panel = self.group_rects()
        self.board.setGeometry(board)
        self.panel.setGeometry(panel)
        super().resizeEvent(event)

    def sizeHint(self) -> QSize:
        return QSize(1100, 700)

    def minimumSizeHint(self) -> QSize:
        side = self.board.minimumWidth()
        panel = self.panel.minimumSizeHint().height()
        return QSize(2 * MARGIN + side + GAP + SIDEBAR_MIN, 2 * MARGIN + max(side, panel))

    # --- internals -------------------------------------------------------------------------

    def _show_add_menu(self) -> None:
        """The "+" button's menu, right-aligned under the button."""
        menu = self.add_menu()
        button = self.add_button
        pos = QPoint(button.width() - menu.sizeHint().width(), button.height())
        menu.exec(button.mapToGlobal(pos))
        menu.deleteLater()

    def _show_scan(self, scan: OpeningScan) -> None:
        for problem in scan.problems:
            _log.warning("opening %s not loaded: %s", problem.path.name, problem.message)
        super()._show_scan(scan)
        if self._folder_scan.problem is not None:
            _log.warning("%s not loaded: %s", self._folders.path, self._folder_scan.problem)

    def _build(self) -> None:
        super()._build()
        self._index.update(self._shown)

    def _make_items(self) -> None:
        self._items = [*self._folder_items(), *self._opening_items()]
        loaded = self._by_id
        self._folder_openings = {
            f.id: frozenset(i for i in f.set_ids if i in loaded) for f in self.folders
        }

    def _saved_changed(self) -> None:
        super()._saved_changed()
        self.retranslate()  # the folders' count

    def _board_changed(self) -> None:
        self._fill()
        self._show_board_state()

    def _fill(self) -> None:
        """Show the rows for the board's position and the side, keeping the highlight while its
        item is shown."""
        board = self.board.board()
        reaching = None if at_start(board) else self._index.reaching(board)
        rows = sidebar_rows(
            self._items,
            self.pins,
            side=self._side,
            reaching=reaching,
            folder_openings=self._folder_openings,
        )
        if rows != self.model.rows:
            scroll = self.list.verticalScrollBar().value()
            self.model.set_rows(rows)
            self.list.verticalScrollBar().setValue(scroll)
        else:
            self.list.viewport().update()
        self._apply_selection()
        self._show_empty()

    def _apply_selection(self) -> None:
        """Highlight the selected item's row (scrolled into view); forget an item not shown."""
        row = next(
            (
                i
                for i, r in enumerate(self.model.rows)
                if isinstance(r, CatalogItem) and r.pin == self._selected
            ),
            None,
        )
        if row is None:
            self._selected = None
            self.list.setCurrentIndex(QModelIndex())
            return
        index = self.model.index(row, 0)
        self.list.setCurrentIndex(index)
        self.list.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)

    def _highlight_row(self, row: int) -> None:
        """The keyboard moved to `row`: highlight it (the board stays)."""
        item = self._item(row)
        self._selected = None if item is None else item.pin

    def _show_board_state(self) -> None:
        board = self.board.board()
        moves = moves_text(board)
        self.moves_label.setText(moves or tr("openings.explorer.start"))
        self.take_back_button.setEnabled(bool(board.move_stack))

    def _show_empty(self) -> None:
        no_openings = not self._scan.openings
        empty = no_openings or not self.model.rows
        self.list.setVisible(not empty)
        self.empty_label.setVisible(empty)
        self.folder_button.setVisible(no_openings)
        if no_openings:
            self.empty_label.setText(tr("openings.empty", folder=str(self._openings.directory)))
        elif not any(o.side == self._side for o in self._scan.openings):
            self.empty_label.setText(tr("openings.library.no_side_match"))
        else:
            self.empty_label.setText(tr("openings.explorer.no_match"))

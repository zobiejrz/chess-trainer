"""The opening page (its board and sidebar), the libraries, the opening statistics pages and
opening folders (SPEC §14.4, §14.6, §14.7, §14.9)."""

import os
import uuid
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QMimeData, QPoint, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QImage,
    QMouseEvent,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QPushButton, QWidget
from pytestqt.qtbot import QtBot

from chess_trainer import chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.openings import (
    OPENINGS_FILE,
    SIDE_KEY,
    CatalogItem,
    CatalogSort,
    FolderStore,
    Opening,
    OpeningFolder,
    OpeningLibrary,
    OpeningMode,
    OpeningProgress,
    OpeningTrainer,
    Pin,
    PinKind,
    conflicts,
    opening_board,
    read_progress,
)
from chess_trainer.openings.about import FolderInfo, OpeningInfo
from chess_trainer.scheduling import CycleManager
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, dumps
from chess_trainer.settings import SettingsStore
from chess_trainer.storage import EventStore
from chess_trainer.ui.dialogs import Dialogs
from chess_trainer.ui.folder_icon import ICON_SIZE
from chess_trainer.ui.opening_commands import find_action
from chess_trainer.ui.opening_explorer import OpeningView
from chess_trainer.ui.opening_folder_dialog import (
    AddToFolderDialog,
    FolderAction,
    FolderChoice,
    FolderChooser,
    FolderDialog,
    FolderPicker,
    FolderRenamer,
    FolderRequest,
    FolderTarget,
    RenameDialog,
    qt_folder_chooser,
    qt_folder_editor,
    qt_folder_renamer,
)
from chess_trainer.ui.opening_library import LibraryKind, LibraryPage, pin_rect, play_rect
from chess_trainer.ui.opening_stats_view import (
    STREAK_COLUMN,
    OpeningLineStatsView,
    OpeningStatsView,
)
from chess_trainer.ui.opening_view import PIN_MIME_FORMAT, OpeningFolderView
from chess_trainer.ui.pieces import scan_renderable
from chess_trainer.ui.set_info_dialog import InfoViewer

AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
WHITE = (
    Puzzle(
        chesscore.Board(AFTER_E4),
        chesscore.Move.from_uci("e7e5"),
        (chesscore.Move.from_uci("g1f3"),),
    ),
)
BLACK = (
    Puzzle(chesscore.Board(), chesscore.Move.from_uci("e2e4"), (chesscore.Move.from_uci("c7c5"),)),
    Puzzle(chesscore.Board(), chesscore.Move.from_uci("d2d4"), (chesscore.Move.from_uci("g8f6"),)),
)


def write_opening(
    folder: Path,
    name: str,
    side: str,
    *,
    set_id: uuid.UUID | None = None,
    title: str | None = None,
    lines: tuple[Puzzle, ...] | None = None,
) -> uuid.UUID:
    """Write `<name>.wpset`; `title` is the set's name (default: `name`)."""
    lines = lines or (WHITE if side == "white" else BLACK)
    set_id = set_id or uuid.uuid4()
    pset = PuzzleSet(
        set_id,
        title or name,
        ("Lines",),
        (Section("Lines", 0, len(lines)),),
        lines,
        {SIDE_KEY: side},
    )
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.wpset"
    existed = path.exists()
    path.write_bytes(dumps(pset))
    if existed:  # a rewrite within the mtime granularity must not look unchanged to the cache
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
    return set_id


def white_line(*ucis: str) -> Puzzle:
    """A White line: the first move is played before the pre-setup position (§14.1)."""
    moves = [chesscore.Move.from_uci(u) for u in ucis]
    board = chesscore.Board()
    board.push(moves[0])
    return Puzzle(board, moves[1], tuple(moves[2:]))


ITALIAN = (white_line("e2e4", "e7e5", "g1f3", "b8c6", "f1c4"),)
SPANISH = (white_line("e2e4", "e7e5", "g1f3", "b8c6", "f1b5"),)  # conflicts with the Italian
LONDON = (white_line("d2d4", "d7d5", "c1f4"),)  # conflicts with both (1.d4)


def repertoire_folder(folder: Path) -> dict[str, uuid.UUID]:
    return {
        "Italian": write_opening(folder, "Italian", "white", lines=ITALIAN),
        "Spanish": write_opening(folder, "Spanish", "white", lines=SPANISH),
        "London": write_opening(folder, "London", "white", lines=LONDON),
        "Caro": write_opening(folder, "Caro", "black"),
    }


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path / "openings"


@pytest.fixture
def settings(tmp_path: Path) -> SettingsStore:
    return SettingsStore(tmp_path / "settings.json")


def progress_of(store: EventStore, opening: Opening) -> OpeningProgress:
    return read_progress(store, opening.set_id, opening.line_count)


def play(
    store: EventStore,
    clock: ManualClock,
    opening: Opening,
    mode: OpeningMode,
    index: int,
    mistakes: int = 0,
) -> None:
    """Train line `index` of `opening` in `mode` to the end, after `mistakes` wrong moves."""
    trainer = OpeningTrainer(store, CycleManager(store), opening.puzzle_set, mode=mode)
    solver = trainer.solver_for(index)
    solver.mark_shown()
    clock.advance(seconds=4)
    for _ in range(mistakes):
        solver.try_move(chesscore.Move.from_uci("a7a6"))
    expected = solver.expected_move
    assert expected is not None
    solver.try_move(expected)


def make_view(
    qtbot: QtBot,
    library: OpeningLibrary,
    settings: SettingsStore,
    store: EventStore,
    opened: list[Path] | None = None,
    *,
    choose_folder: FolderChooser | None = None,
    dialogs: Dialogs | None = None,
    pick_folder: FolderPicker | None = None,
    rename_folder: FolderRenamer | None = None,
    show_info: InfoViewer | None = None,
) -> OpeningView:
    view = OpeningView(
        library,
        lambda o: progress_of(store, o),
        settings,
        scan_renderable(None),
        open_folder=lambda path: (opened if opened is not None else []).append(path),
        choose_folder=choose_folder,
        dialogs=dialogs,
        pick_folder=pick_folder,
        rename_folder=rename_folder,
        show_info=show_info,
    )
    qtbot.addWidget(view)
    view.resize(900, 700)
    view.show()
    return view


def pin_openings(folder: Path, store: EventStore, *names: str) -> None:
    """Pin the openings of these file names, in this order."""
    openings = OpeningLibrary(folder, store, bundled=None).scan().openings
    by_stem = {o.entry.path.stem: o.set_id for o in openings if o.entry.path is not None}
    folders = FolderStore(folder)
    for name in names:
        folders.pin(Pin.opening(by_stem[name]))


def test_empty_folder_says_so_and_opens_it(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    opened: list[Path] = []
    view = make_view(
        qtbot, OpeningLibrary(folder, store, bundled=None), settings, store, opened=opened
    )
    assert folder.is_dir()
    assert view.empty_label.isVisible() and str(folder) in view.empty_label.text()
    assert view.rows == () and not view.list.isVisible() and not view.problems_label.isVisible()
    assert view.all_openings_button.text() == "All openings (0)"
    view.folder_button.click()
    assert opened == [folder]


# --- the opening page: the board and the sidebar (§14.4) ----------------------------------


def row_rect(view: OpeningView, name: str) -> QRect:
    return view.list.visualRect(view.model.index(view.row_of(name), 0))


def send_mouse(view: OpeningView, kind: QMouseEvent.Type, pos: QPoint) -> None:
    viewport = view.list.viewport()
    QApplication.sendEvent(
        viewport,
        QMouseEvent(
            kind,
            QPointF(pos),
            QPointF(viewport.mapToGlobal(pos)),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )


def click(view: OpeningView, name: str, *, play: bool = False, pin: bool = False) -> None:
    """Click the row of `name`: on its name, its play button or its pin."""
    rect = row_rect(view, name)
    pos = play_rect(rect).center() if play else pin_rect(rect).center() if pin else rect.center()
    QTest.mouseClick(
        view.list.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pos
    )


def double_click(view: OpeningView, pos: QPoint) -> None:
    """Press, release, double click and release at `pos`, as a double click arrives."""
    for kind in (
        QMouseEvent.Type.MouseButtonPress,
        QMouseEvent.Type.MouseButtonRelease,
        QMouseEvent.Type.MouseButtonDblClick,
        QMouseEvent.Type.MouseButtonRelease,
    ):
        send_mouse(view, kind, pos)


def play_moves(view: OpeningView, *ucis: str) -> None:
    """Moves made on the board."""
    for uci in ucis:
        move = chesscore.Move.from_uci(uci)
        view.board.play_move(move, animate=False)
        view.board.move_made.emit(move)


NF3_LINE = (white_line("g1f3", "b8c6", "e2e4", "e7e5", "f1b5"),)  # the Italian's 2...Nc6, again


def explorer_folder(folder: Path) -> dict[str, uuid.UUID]:
    """The Italian, the London, the Caro, the Nf3 (to transpose) and the folders "e4" (the
    Italian, the Caro) and "d4" (the London)."""
    ids = repertoire_folder(folder)
    ids["Nf3"] = write_opening(folder, "Nf3", "white", lines=NF3_LINE)
    folders = FolderStore(folder)
    ids["e4"] = folders.create("e4", [ids["Italian"], ids["Caro"]]).id
    ids["d4"] = folders.create("d4", [ids["London"]]).id
    return ids


def test_the_sidebar_lists_the_pins_then_the_folders_then_the_openings(
    qtbot: QtBot, folder: Path, store: EventStore, clock: ManualClock, settings: SettingsStore
) -> None:
    """§14.4: the pins in their order, then the other folders and openings by name, each of the
    chosen side (White at first); the libraries' links and the files that did not load."""
    ids = explorer_folder(folder)
    (folder / "broken.wpset").write_bytes(b"nope")
    caro = next(
        o for o in OpeningLibrary(folder, store, bundled=None).scan().openings if o.name == "Caro"
    )
    play(store, clock, caro, OpeningMode.LEARN, 0)
    play(store, clock, caro, OpeningMode.LEARN, 0)  # learned: two clean attempts
    play(store, clock, caro, OpeningMode.PRACTICE, 1)  # one clean practice attempt
    view = make_view(qtbot, OpeningLibrary(folder, store, bundled=None), settings, store)
    assert view.side == chesscore.WHITE and view.board.orientation() == chesscore.WHITE
    assert view.row_names() == [
        "[Folders]",
        "d4",
        "e4",
        "[Openings]",
        "Italian",
        "London",
        "Nf3",
        "Spanish",
    ]
    assert view.all_openings_button.text() == "All openings (5)"
    assert view.all_folders_button.text() == "All folders (2)"
    assert view.problems_label.isVisible() and "broken.wpset" in view.problems_label.text()
    assert view.moves_label.text() == "Starting position"
    assert not view.take_back_button.isEnabled()

    folders = FolderStore(folder)
    folders.pin(Pin.opening(ids["London"]))
    folders.pin(Pin.folder(ids["e4"]))
    folders.pin(Pin.opening(ids["Caro"]))  # Black's: listed for Black only
    view.refresh()
    assert view.row_names() == [
        "[Pinned]",
        "London",
        "e4",
        "[Folders]",
        "d4",
        "[Openings]",
        "Italian",
        "Nf3",
        "Spanish",
    ]
    view.side_buttons[chesscore.BLACK].click()
    assert view.side == chesscore.BLACK and view.board.orientation() == chesscore.BLACK
    assert view.row_names() == ["[Pinned]", "e4", "Caro"]
    item = view.rows[view.row_of("Caro")]
    assert isinstance(item, CatalogItem) and (item.learn, item.practice) == (0.5, 0.5)
    assert view.subtitle(item) == "Black · 2 lines"
    rect = row_rect(view, "Caro")
    assert view.delegate.tooltip(item, rect, play_rect(rect).center()) == "Train the lines of Caro"
    assert view.delegate.tooltip(item, rect, pin_rect(rect).center()) == (
        "Unpin from Opening training"
    )
    assert view.delegate.tooltip(item, rect, rect.center()) == (
        "Caro\nLearned: 50% · Practice: 50%\nStreak 1 · best 1"  # the practice streak (§14.4)
    )
    folder_item = view.rows[view.row_of("e4")]
    assert isinstance(folder_item, CatalogItem) and folder_item.streak is None  # openings only
    folder_rect = row_rect(view, "e4")
    assert "Streak" not in view.delegate.tooltip(folder_item, folder_rect, folder_rect.center())

    asked: list[str] = []
    view.openings_library_requested.connect(lambda: asked.append("openings"))
    view.folders_library_requested.connect(lambda: asked.append("folders"))
    view.all_openings_button.click()
    view.all_folders_button.click()
    assert asked == ["openings", "folders"]


def test_moves_on_the_board_keep_the_openings_reaching_the_position(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """§14.4: by position, so another move order counts; "Take back" and "Reset"."""
    explorer_folder(folder)
    view = make_view(qtbot, OpeningLibrary(folder, store, bundled=None), settings, store)
    play_moves(view, "e2e4")
    assert view.row_names() == ["[Folders]", "e4", "[Openings]", "Italian", "Spanish"]
    assert view.moves_label.text() == "1. e4" and view.take_back_button.isEnabled()
    play_moves(view, "e7e5", "g1f3", "b8c6")
    assert view.row_names() == ["[Folders]", "e4", "[Openings]", "Italian", "Nf3", "Spanish"]
    play_moves(view, "f1c4")
    assert view.row_names() == ["[Folders]", "e4", "[Openings]", "Italian"]
    play_moves(view, "a7a6")  # beyond every line
    assert view.rows == () and view.empty_label.isVisible() and not view.list.isVisible()
    assert view.empty_label.text() == "No opening reaches this position."
    view.take_back_button.click()
    assert view.row_names() == ["[Folders]", "e4", "[Openings]", "Italian"]
    assert view.moves_label.text() == "1. e4 e5 2. Nf3 Nc6 3. Bc4"
    view.reset_button.click()
    assert view.board.board().epd() == chesscore.Board().epd()
    assert view.moves_label.text() == "Starting position" and not view.take_back_button.isEnabled()
    assert len(view.row_names()) == 8  # every White opening and folder again

    view.set_side(chesscore.BLACK)
    play_moves(view, "d2d4")
    assert view.empty_label.text() == "No opening reaches this position."
    (folder / "Caro.wpset").unlink()
    view.refresh()
    assert view.empty_label.text() == "None of your openings is played as this side."


def test_a_click_on_an_opening_shows_its_position_and_a_double_click_trains_it(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """§14.4: a click highlights the opening and shows its position, without training; a double
    click trains the opening the first click chose, although the rows moved under it."""
    explorer_folder(folder)
    view = make_view(qtbot, OpeningLibrary(folder, store, bundled=None), settings, store)
    seen: list[Opening] = []
    view.train_requested.connect(seen.append)
    pos = row_rect(view, "Italian").center()
    send_mouse(view, QMouseEvent.Type.MouseButtonPress, pos)
    send_mouse(view, QMouseEvent.Type.MouseButtonRelease, pos)
    assert seen == []
    italian = next(o for o in view.all_openings if o.name == "Italian")
    assert view.selected == Pin.opening(italian.set_id)
    # its line after the setup move (no opening.fen): "d4" and others are gone, rows moved up
    assert view.moves_label.text() == "1. e4 e5"
    assert view.board.board().epd() == opening_board(italian).epd()
    assert view.row_names() == ["[Folders]", "e4", "[Openings]", "Italian", "Spanish"]
    assert view.list.currentIndex().row() == view.row_of("Italian")
    assert view.list.selectionModel().isSelected(view.list.currentIndex())
    assert view.list.indexAt(pos).row() != view.row_of("Italian")
    send_mouse(view, QMouseEvent.Type.MouseButtonDblClick, pos)
    send_mouse(view, QMouseEvent.Type.MouseButtonRelease, pos)
    assert [o.name for o in seen] == ["Italian"]

    double_click(view, row_rect(view, "Italian").center())  # where it now is: the same
    assert [o.name for o in seen] == ["Italian"] * 2
    view.list.setFocus()
    QTest.keyClick(view.list, Qt.Key.Key_Return)  # Enter trains the highlighted one too
    assert [o.name for o in seen] == ["Italian"] * 3


def test_a_click_on_a_folder_only_highlights_it_and_a_double_click_opens_it(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    explorer_folder(folder)
    view = make_view(qtbot, OpeningLibrary(folder, store, bundled=None), settings, store)
    play_moves(view, "e2e4")
    shown: list[OpeningFolder] = []
    view.folder_requested.connect(shown.append)
    click(view, "e4")
    assert shown == [] and view.moves_label.text() == "1. e4"
    assert view.selected is not None and view.selected.kind is PinKind.FOLDER
    double_click(view, row_rect(view, "e4").center())
    assert [f.name for f in shown] == ["e4"]
    play_moves(view, "e7e5")  # still listed: still highlighted
    assert view.selected is not None
    view.reset_button.click()
    play_moves(view, "d2d4")  # not listed any more: forgotten
    assert view.selected is None and view.list.selectedIndexes() == []


def test_the_play_button_trains_or_opens_without_highlighting(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = explorer_folder(folder)
    view = make_view(qtbot, OpeningLibrary(folder, store, bundled=None), settings, store)
    trained: list[Opening] = []
    shown: list[OpeningFolder] = []
    view.train_requested.connect(trained.append)
    view.folder_requested.connect(shown.append)
    click(view, "London", play=True)
    click(view, "d4", play=True)
    assert [o.name for o in trained] == ["London"] and [f.name for f in shown] == ["d4"]
    assert view.selected is None and view.moves_label.text() == "Starting position"
    click(view, "Spanish", pin=True)  # the pin pins, and highlights nothing either
    assert FolderStore(folder).load().pins == (Pin.opening(ids["Spanish"]),)
    assert view.row_names()[:2] == ["[Pinned]", "Spanish"] and view.selected is None


def test_the_file_as_it_is_now_is_trained(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    set_id = write_opening(folder, "Grand Prix", "white", title="Grand Prix attack")
    view = make_view(qtbot, OpeningLibrary(folder, store, bundled=None), settings, store)
    view._rescan.blockSignals(True)
    write_opening(folder, "Grand Prix", "white", set_id=set_id, title="Grand Prix Attack")
    seen: list[Opening] = []
    view.train_requested.connect(seen.append)
    click(view, "Grand Prix attack", play=True)
    assert [(o.set_id, o.name) for o in seen] == [(set_id, "Grand Prix Attack")]


def test_dragging_a_pinned_row_moves_its_pin(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """§14.9: dropped among the pinned rows shown (a marker shows where), next to the row it
    was dropped by, even with some pins not shown."""
    ids = explorer_folder(folder)
    pin_openings(folder, store, "Italian", "London", "Spanish")
    view = make_view(qtbot, OpeningLibrary(folder, store, bundled=None), settings, store)
    assert view.row_names()[:4] == ["[Pinned]", "Italian", "London", "Spanish"]
    spanish = Pin.opening(ids["Spanish"])
    italian = row_rect(view, "Italian")
    assert view.sidebar_list.drop(spanish, italian.topLeft() + QPoint(20, 4))  # before it
    qtbot.waitUntil(lambda: view.row_names()[1:4] == ["Spanish", "Italian", "London"])
    assert not view.move_pinned(spanish, Pin.opening(ids["Italian"]))  # where it is: nothing

    viewport = view.list.viewport()
    mime = QMimeData()
    mime.setData(PIN_MIME_FORMAT, f"opening:{ids['Spanish']}".encode("ascii"))
    below = row_rect(view, "London").bottomLeft() + QPoint(20, -4)
    actions = Qt.DropAction.MoveAction
    buttons, keys = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    enter = QDragEnterEvent(below, actions, mime, buttons, keys)
    QApplication.sendEvent(viewport, enter)
    assert enter.isAccepted()
    QApplication.sendEvent(viewport, QDragMoveEvent(below, actions, mime, buttons, keys))
    marker = view.sidebar_list.marker
    assert marker.isVisible()
    assert abs(marker.geometry().center().y() - row_rect(view, "London").bottom()) <= 3
    QApplication.sendEvent(viewport, QDragLeaveEvent())
    assert not marker.isVisible()

    play_moves(view, "e2e4")  # the London is not shown: the Spanish goes after the Italian
    assert view.row_names()[:3] == ["[Pinned]", "Spanish", "Italian"]
    assert view.sidebar_list.drop(spanish, row_rect(view, "Italian").bottomLeft())
    qtbot.waitUntil(
        lambda: (
            FolderStore(folder).load().pins
            == tuple(Pin.opening(ids[n]) for n in ("Italian", "Spanish", "London"))
        )
    )
    assert not view.sidebar_list.drop(Pin.opening(ids["Nf3"]), italian.center())  # not pinned


def test_the_board_side_and_highlight_stay_when_the_page_is_shown_again(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    explorer_folder(folder)
    view = make_view(qtbot, OpeningLibrary(folder, store, bundled=None), settings, store)
    view.set_side(chesscore.BLACK)
    click(view, "Caro")
    selected, moves = view.selected, view.moves_label.text()
    view.hide()
    view.show()
    assert (view.side, view.selected, view.moves_label.text()) == (
        chesscore.BLACK,
        selected,
        moves,
    )
    (folder / "Caro.wpset").unlink()
    view.refresh()
    assert view.selected is None and view.moves_label.text() == moves


def test_the_board_sits_left_of_the_sidebar(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """§14.4: a square board, level with the top of the sidebar, which is as tall as the page;
    the title row has only "+", whose menu has "New folder" and "Import Opening"."""
    write_opening(folder, "Ruy", "white")
    opened: list[Path] = []
    view = make_view(
        qtbot, OpeningLibrary(folder, store, bundled=None), settings, store, opened=opened
    )
    view.resize(1200, 800)
    board, panel = view.board.geometry(), view.panel.geometry()
    assert board.width() == board.height() and board.top() == panel.top()
    assert board.right() < panel.left() and panel.right() <= view.width()
    assert panel.height() == view.height() - 2 * (panel.top())
    minimum = view.minimumSizeHint()
    view.resize(minimum)
    board, panel = view.board.geometry(), view.panel.geometry()
    assert board.right() < panel.left() and panel.right() <= view.width()

    assert view.add_button.isVisible() and view.add_button.toolTip() == "Add a folder or an opening"
    assert view.add_button.text() == "" and view.add_button.width() == view.add_button.height()
    buttons = view.panel.findChildren(QPushButton)
    assert [b for b in buttons if b.isVisible() and b.y() == view.add_button.y()] == [
        view.add_button
    ]
    menu = view.add_menu()
    assert [a.text() for a in menu.actions()] == ["New folder", "Import Opening"]
    menu.actions()[1].trigger()
    assert opened == [folder]


def make_library(
    qtbot: QtBot,
    kind: LibraryKind,
    folder: Path,
    store: EventStore,
    settings: SettingsStore,
    *,
    dialogs: Dialogs | None = None,
    opened: list[Path] | None = None,
    choose_folder: FolderChooser | None = None,
) -> LibraryPage:
    page = LibraryPage(
        kind,
        OpeningLibrary(folder, store, bundled=None),
        lambda o: progress_of(store, o),
        settings,
        scan_renderable(None),
        dialogs=dialogs,
        open_folder=lambda path: (opened if opened is not None else []).append(path),
        choose_folder=choose_folder,
    )
    qtbot.addWidget(page)
    page.resize(900, 700)
    page.show()
    return page


def test_the_libraries_list_everything_with_letter_headers(
    qtbot: QtBot, folder: Path, store: EventStore, clock: ManualClock, settings: SettingsStore
) -> None:
    for name, side in [("sicilian", "black"), ("Ruy", "white"), ("Caro", "black")]:
        write_opening(folder, name, side)
    write_opening(folder, "Grunfeld", "black", title="Grünfeld")
    page = make_library(qtbot, LibraryKind.OPENINGS, folder, store, settings)
    assert page.title_label.text() == "Opening training \u203a Openings"
    assert page.back_button.text() == "← Opening training"
    assert page.row_names() == ["[C]", "Caro", "[G]", "Grünfeld", "[R]", "Ruy", "[S]", "sicilian"]
    caro = page.items[[i.name for i in page.items].index("Caro")]
    assert page.subtitle(caro) == "Black · 2 lines"
    assert page.model.flags(page.model.index(0, 0)) == Qt.ItemFlag.NoItemFlags  # a header

    page.search_edit.setText("grun")  # filters as you type, ignoring the accent
    assert page.row_names() == ["[G]", "Grünfeld"]
    page.search_edit.setText("")
    page.set_side(chesscore.WHITE)
    assert page.row_names() == ["[R]", "Ruy"] and page.side_buttons[chesscore.WHITE].isChecked()
    page.search_edit.setText("caro")
    assert page.rows == () and page.empty_label.isVisible()
    assert page.empty_label.text() == "Nothing matches “caro”."
    page.search_edit.setText("")
    page.side_buttons[None].click()

    ruy = next(
        o for o in OpeningLibrary(folder, store, bundled=None).scan().openings if o.name == "Ruy"
    )
    play(store, clock, ruy, OpeningMode.LEARN, 0)
    page.refresh()
    assert [s for s in (page.sort_combo.itemText(i) for i in range(4))] == [
        "Name",
        "Progress",
        "Last trained",
        "Line count",
    ]
    page.set_sort(CatalogSort.LAST_TRAINED)
    assert page.row_names()[0] == "Ruy"  # no headers; the only one trained first
    page.set_sort(CatalogSort.COUNT)
    assert page.row_names()[-1] == "Ruy"  # 1 line; the others have 2


def test_library_rows_train_pin_and_open_a_menu(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    write_opening(folder, "Ruy", "white")
    write_opening(folder, "Caro", "black")
    page = make_library(qtbot, LibraryKind.OPENINGS, folder, store, settings)
    seen: list[Opening] = []
    page.train_requested.connect(seen.append)
    row = page.row_of("Ruy")
    rect = page.list.visualRect(page.model.index(row, 0))
    QTest.mouseClick(
        page.list.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        rect.center(),
    )
    assert [o.name for o in seen] == ["Ruy"]

    scroll_before = page.list.verticalScrollBar().value()
    QTest.mouseClick(
        page.list.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        pin_rect(rect).center(),
    )
    assert len(seen) == 1  # the pin is not a click on the row
    [pin] = FolderStore(folder).load().pins
    assert pin.id == seen[0].set_id and page.is_pinned(pin)
    assert page.list.verticalScrollBar().value() == scroll_before
    assert page.toggle_pin_row(page.row_of("Ruy"))  # and off again
    assert FolderStore(folder).load().pins == ()

    menu = page.menu_for_row(page.row_of("Caro"))
    assert menu is not None
    assert [a.text() for a in menu.actions() if a.text()] == [
        "Train",
        "Statistics",
        "Add to folder…",
        "In no folder",
        "Show in file manager",
        "Pin",
        "About",
    ]
    assert page.menu_for_row(0) is None  # a letter header has no menu
    page.activateWindow()
    qtbot.waitUntil(page.isActiveWindow)
    page.search_edit.setText("ca")
    page.list.setFocus()
    QTest.keyClick(page.list, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)  # Ctrl+F
    assert page.search_edit.hasFocus() and page.search_edit.selectedText() == "ca"


def test_the_folder_library_lists_folders_with_their_progress(
    qtbot: QtBot, folder: Path, store: EventStore, clock: ManualClock, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    folders.create("Weekend", [ids["Caro"], ids["London"]])
    folders.create("Blitz", [ids["Italian"]])
    caro = next(
        o for o in OpeningLibrary(folder, store, bundled=None).scan().openings if o.name == "Caro"
    )
    for _ in range(2):
        play(store, clock, caro, OpeningMode.LEARN, 0)
    page = make_library(qtbot, LibraryKind.FOLDERS, folder, store, settings)
    assert page.title_label.text() == "Opening training \u203a Folders"
    assert page.side_buttons == {}
    assert page.row_names() == ["[B]", "Blitz", "[W]", "Weekend"]
    weekend = page.items[1]
    assert (weekend.count, page.subtitle(weekend)) == (2, "2 openings")
    assert weekend.learn == pytest.approx(1 / 3)  # 1 of 3 lines learned
    assert weekend.last_trained_ms is not None and page.items[0].last_trained_ms is None
    page.set_sort(CatalogSort.LAST_TRAINED)
    assert page.row_names() == ["Weekend", "Blitz"]
    shown: list[OpeningFolder] = []
    page.folder_requested.connect(shown.append)
    page.activate_row(page.row_of("Blitz"))
    assert [f.name for f in shown] == ["Blitz"]
    assert not page.thumbnail(weekend, 48, 1.0).isNull()


def test_rescans_when_shown(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    page = make_library(qtbot, LibraryKind.OPENINGS, folder, store, settings)
    assert page.items == [] and page.empty_label.text().startswith("No openings yet")
    write_opening(folder, "Ruy", "white")
    page.hide()
    page.show()
    assert [i.name for i in page.items] == ["Ruy"]


def test_train_does_not_train_a_file_that_was_replaced(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """§14.4: a row whose file was rebuilt with another set id refreshes the page instead of
    training (and recording progress for) the version that is gone."""
    old_id = write_opening(folder, "Grand Prix", "white")
    page = make_library(qtbot, LibraryKind.OPENINGS, folder, store, settings)
    page._rescan.blockSignals(True)  # only the train-time rescan may notice the change
    new_id = write_opening(folder, "Grand Prix", "white")
    seen: list[Opening] = []
    page.train_requested.connect(seen.append)
    page.activate_row(page.row_of("Grand Prix"))
    assert seen == []
    assert [i.pin.id for i in page.items] == [new_id] != [old_id]
    page.activate_row(page.row_of("Grand Prix"))
    assert [o.set_id for o in seen] == [new_id]


def test_a_visible_page_follows_the_folder(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """§14.2: the folder is watched; a file added, rebuilt or removed shows up at once."""
    write_opening(folder, "Ruy", "white")
    page = make_library(qtbot, LibraryKind.OPENINGS, folder, store, settings)
    write_opening(folder, "Sicilian", "black")
    qtbot.waitUntil(lambda: [i.name for i in page.items] == ["Ruy", "Sicilian"])
    new_id = write_opening(folder, "Ruy", "white")  # rebuilt in place with a new id
    qtbot.waitUntil(lambda: new_id in [i.pin.id for i in page.items])
    (folder / "Sicilian.wpset").unlink()
    qtbot.waitUntil(lambda: [i.name for i in page.items] == ["Ruy"])


# --- the statistics pages --------------------------------------------------------------------


def test_statistics_table_lists_every_opening_with_its_bar(
    qtbot: QtBot, folder: Path, store: EventStore, clock: ManualClock
) -> None:
    library = OpeningLibrary(folder, store, bundled=None)
    view = OpeningStatsView(lambda: library.scan().openings, lambda o: progress_of(store, o))
    qtbot.addWidget(view)
    view.show()
    assert view.empty_label.isVisible() and not view.table.isVisible()

    write_opening(folder, "Caro", "black")
    write_opening(folder, "Ruy", "white")
    caro = next(o for o in library.scan().openings if o.name == "Caro")
    for _ in range(2):
        play(store, clock, caro, OpeningMode.LEARN, 0)
    play(store, clock, caro, OpeningMode.PRACTICE, 0)
    play(store, clock, caro, OpeningMode.PRACTICE, 0, mistakes=1)
    view.refresh()
    assert view.texts() == [
        ["Ruy", "Playing as White", "1", "Learned 0 / 1", "0%", "0 · best 0", ""],
        ["Caro", "Playing as Black", "2", "Learned 1 / 2", "25%", "0 · best 1", ""],
    ]
    header = view.table.horizontalHeaderItem(STREAK_COLUMN)
    assert header is not None and header.text() == "Streak"
    assert header.toolTip().startswith("Lines of this opening played in a row in practice")
    assert (view.bar(1).learn, view.bar(1).practice) == (0.5, 0.25)
    seen: list[Opening] = []
    view.opening_requested.connect(seen.append)
    view.table.cellClicked.emit(1, 0)
    assert [o.name for o in seen] == ["Caro"]
    view.table.sortItems(2, Qt.SortOrder.DescendingOrder)  # by lines
    assert [o.name for o in view.openings] == ["Caro", "Ruy"]
    assert (view.bar(0).learn, view.bar(0).practice) == (0.5, 0.25)  # bars follow their rows


def test_line_statistics_tabulate_the_practice_window(
    qtbot: QtBot, folder: Path, store: EventStore, clock: ManualClock, settings: SettingsStore
) -> None:
    library = OpeningLibrary(folder, store, bundled=None)
    write_opening(folder, "Caro", "black")
    [caro] = library.scan().openings
    for _ in range(2):
        play(store, clock, caro, OpeningMode.LEARN, 0)
    play(store, clock, caro, OpeningMode.PRACTICE, 0, mistakes=2)
    play(store, clock, caro, OpeningMode.PRACTICE, 0)
    view = OpeningLineStatsView(lambda o: progress_of(store, o), settings)
    qtbot.addWidget(view)
    view.show_opening(caro)
    view.show()
    assert view.title_label.text() == "Caro — lines"
    assert view.texts() == [
        ["1", "1. e4 c5", "2", "✓", "2 / 30", "1", "50%", "2", "0:04", "0:04", "✗✓", "3 Oct 2026"],
        ["2", "1. d4 Nf6", "0", "", "0 / 30", "0", "—", "0", "—", "—", "", "—"],
    ]


def test_the_openings_library_has_import_and_statistics(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """§14.9: "Import Opening" left of "Statistics" beside the openings library's title."""
    write_opening(folder, "Ruy", "white")
    opened: list[Path] = []
    page = make_library(qtbot, LibraryKind.OPENINGS, folder, store, settings, opened=opened)
    assert page.import_button.text() == "Import Opening" and page.import_button.isVisible()
    assert page.stats_button.text() == "Statistics" and page.stats_button.isVisible()
    assert page.import_button.x() < page.stats_button.x() and not page.add_button.isVisible()
    page.import_button.click()
    assert opened == [folder]
    with qtbot.waitSignal(page.stats_requested):
        page.stats_button.click()


# --- opening folders (§14.7) -----------------------------------------------------------------


class Chooser:
    """Stands in for the "New folder" dialog: records each request and answers `answer`."""

    def __init__(self, answer: FolderChoice | None) -> None:
        self.answer = answer
        self.requests: list[FolderRequest] = []

    def __call__(self, request: FolderRequest) -> FolderChoice | None:
        self.requests.append(request)
        return self.answer


class Errors:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def choose_set_file(self) -> Path | None:
        return None

    def confirm(self, title: str, text: str, action: str) -> bool:
        return False

    def error(self, title: str, text: str) -> None:
        self.errors.append(text)

    def info(self, title: str, text: str) -> None:
        self.errors.append(text)


MAIN_ID = uuid.UUID("0f0f0f0f-0000-4000-8000-000000000001")


def make_dialog(qtbot: QtBot, folder: Path, store: EventStore) -> FolderDialog:
    openings = OpeningLibrary(folder, store, bundled=None).scan().openings
    request = FolderRequest(openings, (OpeningFolder(MAIN_ID, "Main", ()),), conflicts(openings))
    dialog = FolderDialog(request)
    qtbot.addWidget(dialog)
    return dialog


def row_of(dialog: FolderDialog, name: str) -> int:
    return [o.name for o in dialog.openings].index(name)


def test_dialog_grays_out_conflicting_openings(
    qtbot: QtBot, folder: Path, store: EventStore
) -> None:
    ids = repertoire_folder(folder)
    dialog = make_dialog(qtbot, folder, store)
    assert [o.name for o in dialog.openings] == ["Italian", "London", "Spanish", "Caro"]
    assert not any(dialog.is_blocked(r) for r in range(4))
    dialog.set_checked(row_of(dialog, "Italian"), True)
    assert [dialog.is_blocked(r) for r in range(4)] == [False, True, True, False]
    spanish = dialog.table.item(row_of(dialog, "Spanish"), 1)
    assert spanish is not None and "Italian" in spanish.toolTip()
    dialog.set_checked(row_of(dialog, "Spanish"), True)  # a grayed-out row cannot be checked
    dialog.table.cellClicked.emit(row_of(dialog, "Caro"), 1)  # a click on the row checks it
    assert dialog.selected() == (ids["Italian"], ids["Caro"])
    dialog.set_checked(row_of(dialog, "Italian"), False)  # unchecking frees the others again
    assert not any(dialog.is_blocked(r) for r in range(4))
    assert dialog.selected() == (ids["Caro"],)


def test_dialog_needs_a_new_name_and_an_opening(
    qtbot: QtBot, folder: Path, store: EventStore
) -> None:
    ids = repertoire_folder(folder)
    dialog = make_dialog(qtbot, folder, store)
    assert not dialog.accept_button.isEnabled()
    assert dialog.status_label.text() == "Name the folder."
    dialog.name_edit.setText(" main ")
    assert dialog.status_label.text() == "A folder named “main” already exists."
    dialog.name_edit.setText("Weekend")
    assert dialog.status_label.text() == "Check at least one opening."
    assert not dialog.accept_button.isEnabled()
    dialog.set_checked(row_of(dialog, "London"), True)
    assert dialog.status_label.text() == "1 opening checked"
    assert dialog.accept_button.isEnabled()
    assert dialog.folder() == FolderChoice("Weekend", (ids["London"],))


@pytest.mark.parametrize("accept", [True, False])
def test_qt_folder_chooser(qtbot: QtBot, folder: Path, store: EventStore, accept: bool) -> None:
    ids = repertoire_folder(folder)
    parent = make_dialog(qtbot, folder, store)

    def answer() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, FolderDialog)
        dialog.name_edit.setText("Mine")
        dialog.set_checked(row_of(dialog, "Caro"), True)
        (dialog.accept_button if accept else dialog.cancel_button).click()

    QTimer.singleShot(0, answer)
    openings = OpeningLibrary(folder, store, bundled=None).scan().openings
    result = qt_folder_chooser(parent)(FolderRequest(openings, (), {}))
    assert result == (FolderChoice("Mine", (ids["Caro"],)) if accept else None)


def test_new_folder_from_the_add_menu_is_listed_and_counted(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    chooser = Chooser(FolderChoice(" Tournament ", (ids["Italian"], ids["Caro"])))
    view = make_view(
        qtbot, OpeningLibrary(folder, store, bundled=None), settings, store, choose_folder=chooser
    )
    assert "[Folders]" not in view.row_names()
    assert view.all_folders_button.text() == "All folders (0)"

    new_folder = view.add_menu().actions()[0]
    assert new_folder.text() == "New folder" and new_folder.isEnabled()
    new_folder.trigger()
    [request] = chooser.requests
    assert {o.name for o in request.openings} == {"Italian", "Spanish", "London", "Caro"}
    assert request.conflicts[ids["Italian"]] == {ids["Spanish"], ids["London"]}
    [saved] = FolderStore(folder).load().folders
    assert (saved.name, saved.set_ids) == ("Tournament", (ids["Italian"], ids["Caro"]))
    assert view.all_folders_button.text() == "All folders (1)"
    assert view.row_names()[:2] == ["[Folders]", "Tournament"]  # listed, not pinned
    FolderStore(folder).pin(Pin.folder(saved.id))
    view.refresh()
    assert view.row_names()[:3] == ["[Pinned]", "Tournament", "[Openings]"]
    item = view.rows[1]
    assert isinstance(item, CatalogItem) and view.subtitle(item) == "2 openings"
    assert not view.thumbnail(item, 48, 1.0).isNull()
    seen: list[OpeningFolder] = []
    view.folder_requested.connect(seen.append)
    click(view, "Tournament", play=True)
    assert [f.name for f in seen] == ["Tournament"]


def test_new_folder_is_disabled_without_openings(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    view = make_view(qtbot, OpeningLibrary(folder, store, bundled=None), settings, store)
    new_folder = view.add_menu().actions()[0]
    assert not new_folder.isEnabled()
    assert new_folder.toolTip() == "Put opening files in the openings folder first"
    page = make_library(qtbot, LibraryKind.FOLDERS, folder, store, settings)
    assert not page.add_button.isEnabled()


def test_the_folders_library_add_button_makes_a_folder(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """§14.9: the folders library's only title button, "+", makes a folder, listed at once."""
    ids = repertoire_folder(folder)
    chooser = Chooser(FolderChoice("Weekend", (ids["Caro"],)))
    page = make_library(qtbot, LibraryKind.FOLDERS, folder, store, settings, choose_folder=chooser)
    assert page.add_button.isVisible() and page.add_button.isEnabled()
    assert not page.import_button.isVisible() and not page.stats_button.isVisible()
    assert page.add_button.toolTip() == "Make a folder of openings that fit together"
    page.add_button.click()
    assert len(chooser.requests) == 1 and page.row_names() == ["[W]", "Weekend"]


def test_a_cancelled_dialog_saves_nothing(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    repertoire_folder(folder)
    view = make_view(
        qtbot,
        OpeningLibrary(folder, store, bundled=None),
        settings,
        store,
        choose_folder=Chooser(None),
    )
    assert view.new_folder() is None
    assert not (folder / OPENINGS_FILE).exists() and "[Folders]" not in view.row_names()


def test_a_damaged_folders_file_is_listed_and_kept(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    (folder / OPENINGS_FILE).write_text("{oops", encoding="utf-8")
    chooser, errors = Chooser(FolderChoice("Mine", (ids["Caro"],))), Errors()
    view = make_view(
        qtbot,
        OpeningLibrary(folder, store, bundled=None),
        settings,
        store,
        choose_folder=chooser,
        dialogs=errors,
    )
    assert view.problems_label.isVisible() and "openings.json" in view.problems_label.text()
    assert view.new_folder() is None
    assert chooser.requests == [] and len(errors.errors) == 1
    assert (folder / OPENINGS_FILE).read_text(encoding="utf-8") == "{oops"


def test_folder_page_shows_only_the_folders_openings(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    gone = uuid.uuid4()
    view = OpeningFolderView(
        OpeningLibrary(folder, store, bundled=None),
        lambda o: progress_of(store, o),
        settings,
        scan_renderable(None),
    )
    qtbot.addWidget(view)
    view.show()
    folders = FolderStore(folder)
    view.show_folder(folders.create("Tournament", (ids["Caro"], ids["Italian"], gone)))
    assert view.title_label.text() == "Tournament"
    assert [s.name_label.text() for s in view.sections] == ["Playing as White", "Playing as Black"]
    assert [[c.opening.name for c in s.cards] for s in view.sections] == [["Italian"], ["Caro"]]
    assert view.caption_label.text() == "1 opening of this folder is not loaded."
    assert not view.empty_label.isVisible()
    seen: list[Opening] = []
    view.train_requested.connect(seen.append)
    view.cards[0].train_button.click()
    assert [o.name for o in seen] == ["Italian"]
    back: list[bool] = []
    view.back_requested.connect(lambda: back.append(True))
    view.back_button.click()
    assert back == [True]

    view.show_folder(folders.create("Gone", (gone,)))
    assert view.sections == [] and view.empty_label.isVisible()


def test_play_as_a_side_asks_for_the_folders_openings_of_that_side(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """§14.8: "Play as White" and "Play as Black" sit left of "Edit folder"; each asks for the
    folder's loaded openings of its side, and is disabled while there is none."""
    ids = repertoire_folder(folder)
    view = OpeningFolderView(
        OpeningLibrary(folder, store, bundled=None),
        lambda o: progress_of(store, o),
        settings,
        scan_renderable(None),
    )
    qtbot.addWidget(view)
    view.resize(900, 700)
    view.show()
    folders = FolderStore(folder)
    view.show_folder(folders.create("Tournament", (ids["London"], ids["Caro"], ids["Italian"])))
    white, black = view.play_buttons[chesscore.WHITE], view.play_buttons[chesscore.BLACK]
    assert (white.text(), black.text()) == ("Play as White", "Play as Black")
    assert white.isEnabled() and black.isEnabled()
    assert white.x() < black.x() < view.edit_button.x()
    asked: list[tuple[OpeningFolder, bool, tuple[Opening, ...]]] = []
    view.practice_requested.connect(lambda *args: asked.append(args))
    white.click()
    black.click()
    assert [(f.name, side, [o.name for o in found]) for f, side, found in asked] == [
        ("Tournament", chesscore.WHITE, ["Italian", "London"]),
        ("Tournament", chesscore.BLACK, ["Caro"]),
    ]

    view.show_folder(folders.create("Club", (ids["Caro"],)))
    assert not white.isEnabled() and black.isEnabled()
    assert white.toolTip() == "None of this folder's openings is played as White"
    (folder / "Caro.wpset").unlink()  # gone before the click: the page is shown as it is
    asked.clear()
    black.click()
    assert asked == [] and not black.isEnabled() and view.empty_label.isVisible()


# --- editing a folder (§14.7) ----------------------------------------------------------------


class Editor:
    """Stands in for the "Edit folder" dialog: records each request and answers `answer`."""

    def __init__(self, answer: FolderChoice | FolderAction | None) -> None:
        self.answer = answer
        self.requests: list[FolderRequest] = []

    def __call__(self, request: FolderRequest) -> FolderChoice | FolderAction | None:
        self.requests.append(request)
        return self.answer


def make_edit_dialog(
    qtbot: QtBot,
    folder: Path,
    store: EventStore,
    editing: OpeningFolder,
    confirm: list[bool] | None = None,
) -> FolderDialog:
    """`confirm` answers the delete question, one answer per question."""
    openings = OpeningLibrary(folder, store, bundled=None).scan().openings
    others = (OpeningFolder(MAIN_ID, "Main", ()), editing)
    request = FolderRequest(openings, others, conflicts(openings), editing)
    answers = confirm if confirm is not None else []
    dialog = FolderDialog(request, confirm=lambda title, text, action: answers.pop(0))
    qtbot.addWidget(dialog)
    return dialog


def test_edit_dialog_starts_from_the_folder_and_keeps_openings_not_loaded(
    qtbot: QtBot, folder: Path, store: EventStore
) -> None:
    ids = repertoire_folder(folder)
    gone = uuid.uuid4()
    editing = OpeningFolder(uuid.uuid4(), "Tournament", (ids["Caro"], gone, ids["Italian"]))
    dialog = make_edit_dialog(qtbot, folder, store, editing)
    dialog.show()
    assert dialog.windowTitle() == "Edit folder" and dialog.accept_button.text() == "Save"
    assert dialog.name_edit.text() == "Tournament"
    assert dialog.selected() == (ids["Italian"], ids["Caro"])
    assert dialog.is_blocked(row_of(dialog, "Spanish")) and dialog.is_blocked(
        row_of(dialog, "London")
    )
    assert dialog.unloaded_label.isVisible()
    assert dialog.unloaded_label.text() == (
        "1 opening of this folder is not loaded; it stays in the folder."
    )
    assert dialog.delete_button.isVisible() and dialog.delete_button.text() == "Delete folder"
    assert dialog.delete_button.y() > dialog.accept_button.y()  # at the bottom
    assert dialog.folder() == FolderChoice(editing.name, editing.set_ids)
    assert dialog.accept_button.isEnabled()

    dialog.name_edit.setText("main")
    assert not dialog.accept_button.isEnabled()  # another folder's name
    dialog.name_edit.setText("TOURNAMENT")  # its own name in another case
    assert dialog.accept_button.isEnabled()
    dialog.set_checked(row_of(dialog, "Italian"), False)
    dialog.set_checked(row_of(dialog, "London"), True)
    # kept openings in their order, then the newly checked ones
    assert dialog.folder() == FolderChoice("TOURNAMENT", (ids["Caro"], gone, ids["London"]))
    dialog.set_checked(row_of(dialog, "London"), False)
    dialog.set_checked(row_of(dialog, "Caro"), False)
    assert dialog.folder() == FolderChoice("TOURNAMENT", (gone,))  # still holds an opening
    assert dialog.accept_button.isEnabled()


def test_edit_dialog_needs_an_opening(qtbot: QtBot, folder: Path, store: EventStore) -> None:
    ids = repertoire_folder(folder)
    dialog = make_edit_dialog(
        qtbot, folder, store, OpeningFolder(uuid.uuid4(), "Solo", (ids["Caro"],))
    )
    assert not dialog.unloaded_label.isVisibleTo(dialog)
    dialog.set_checked(row_of(dialog, "Caro"), False)
    assert dialog.status_label.text() == "Check at least one opening."
    assert not dialog.accept_button.isEnabled()


def test_new_folder_dialog_has_no_delete_button(
    qtbot: QtBot, folder: Path, store: EventStore
) -> None:
    repertoire_folder(folder)
    dialog = make_dialog(qtbot, folder, store)
    assert dialog.windowTitle() == "New folder" and dialog.accept_button.text() == "Create"
    assert not dialog.delete_button.isVisibleTo(dialog)


def test_delete_folder_asks_first(qtbot: QtBot, folder: Path, store: EventStore) -> None:
    ids = repertoire_folder(folder)
    answers = [False, True]
    editing = OpeningFolder(uuid.uuid4(), "Solo", (ids["Caro"],))
    dialog = make_edit_dialog(qtbot, folder, store, editing, answers)
    dialog.delete_button.click()
    assert not dialog.deleted and dialog.result() != FolderDialog.DialogCode.Accepted
    dialog.delete_button.click()
    assert dialog.deleted and dialog.result() == FolderDialog.DialogCode.Accepted
    assert answers == []


@pytest.mark.parametrize("delete", [True, False])
def test_qt_folder_editor(qtbot: QtBot, folder: Path, store: EventStore, delete: bool) -> None:
    ids = repertoire_folder(folder)
    parent = make_dialog(qtbot, folder, store)
    asked: list[str] = []

    def answer() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, FolderDialog)
        if delete:
            dialog.delete_button.click()
        else:
            dialog.name_edit.setText("Renamed")
            dialog.accept_button.click()

    def confirm(title: str, text: str, action: str) -> bool:
        asked.append(text)
        return True

    QTimer.singleShot(0, answer)
    openings = OpeningLibrary(folder, store, bundled=None).scan().openings
    editing = OpeningFolder(uuid.uuid4(), "Solo", (ids["Caro"],))
    request = FolderRequest(openings, (editing,), {}, editing)
    result = qt_folder_editor(parent, confirm)(request)
    if delete:
        assert result is FolderAction.DELETE
        assert asked == [
            "Delete the folder “Solo”?\n\n"
            "Only the folder is removed: its openings and their progress are kept."
        ]
    else:
        assert result == FolderChoice("Renamed", (ids["Caro"],)) and asked == []


def make_folder_view(
    qtbot: QtBot,
    folder: Path,
    store: EventStore,
    settings: SettingsStore,
    editor: Editor,
    dialogs: Dialogs | None = None,
) -> OpeningFolderView:
    view = OpeningFolderView(
        OpeningLibrary(folder, store, bundled=None),
        lambda o: progress_of(store, o),
        settings,
        scan_renderable(None),
        edit_folder=editor,
        dialogs=dialogs,
    )
    qtbot.addWidget(view)
    view.resize(900, 700)
    view.show()
    return view


def test_edit_folder_saves_the_new_name_and_openings(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    blitz = folders.create("Blitz", [ids["London"]])
    shown = folders.create("Tournament", [ids["Italian"]])
    editor = Editor(FolderChoice(" Weekend ", (ids["Caro"], ids["London"])))
    view = make_folder_view(qtbot, folder, store, settings, editor)
    view.show_folder(shown)
    assert view.edit_button.text() == "Edit folder"
    assert view.edit_button.x() > view.title_label.x() + view.title_label.width() // 2  # right

    view.edit_button.click()
    [request] = editor.requests
    assert request.folder == shown and [f.name for f in request.folders] == ["Blitz", "Tournament"]
    assert request.conflicts[ids["Italian"]] == {ids["Spanish"], ids["London"]}
    saved = OpeningFolder(shown.id, "Weekend", (ids["Caro"], ids["London"]))  # the same id
    assert folders.load().folders == (blitz, saved)
    assert view.folder == saved and view.title_label.text() == "Weekend"
    assert [[c.opening.name for c in s.cards] for s in view.sections] == [["London"], ["Caro"]]


def test_delete_folder_goes_back_and_keeps_the_openings_and_progress(
    qtbot: QtBot,
    folder: Path,
    store: EventStore,
    clock: ManualClock,
    settings: SettingsStore,
) -> None:
    ids = repertoire_folder(folder)
    caro = next(
        o for o in OpeningLibrary(folder, store, bundled=None).scan().openings if o.name == "Caro"
    )
    play(store, clock, caro, OpeningMode.LEARN, 0)
    before = progress_of(store, caro)
    assert before.lines[0].learn_attempts == 1
    folders = FolderStore(folder)
    other = folders.create("Other", [ids["Caro"]])
    shown = folders.create("Tournament", [ids["Caro"], ids["Italian"]])
    view = make_folder_view(qtbot, folder, store, settings, Editor(FolderAction.DELETE))
    view.show_folder(shown)
    back: list[bool] = []
    view.back_requested.connect(lambda: back.append(True))

    assert view.edit_folder() is FolderAction.DELETE
    assert back == [True] and view.folder is None
    assert folders.load().folders == (other,)
    assert {p.stem for p in folder.glob("*.wpset")} == set(ids)
    assert progress_of(store, caro) == before


def test_a_cancelled_edit_changes_nothing(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    shown = folders.create("Tournament", [ids["Caro"]])
    content = folders.path.read_text(encoding="utf-8")
    view = make_folder_view(qtbot, folder, store, settings, Editor(None))
    view.show_folder(shown)
    assert view.edit_folder() is None
    assert folders.path.read_text(encoding="utf-8") == content and view.folder == shown


def test_edit_folder_reports_a_damaged_file_or_a_folder_that_is_gone(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    shown = folders.create("Tournament", [ids["Caro"]])
    editor, errors = Editor(FolderAction.DELETE), Errors()
    view = make_folder_view(qtbot, folder, store, settings, editor, errors)
    view.show_folder(shown)
    back: list[bool] = []
    view.back_requested.connect(lambda: back.append(True))

    folders.path.write_text("{oops", encoding="utf-8")
    assert view.edit_folder() is None
    assert editor.requests == [] and back == [] and len(errors.errors) == 1
    assert folders.path.read_text(encoding="utf-8") == "{oops"

    folders.path.unlink()
    folders.create("Renamed by hand", [ids["Caro"]])
    assert view.edit_folder() is None
    assert editor.requests == [] and back == [True]
    assert errors.errors[1] == "The folder “Tournament” no longer exists."


# --- folder progress, renaming, icons and ids (§14.7) ----------------------------------------


def test_a_folder_row_shows_its_openings_progress_weighted_by_lines(
    qtbot: QtBot, folder: Path, store: EventStore, clock: ManualClock, settings: SettingsStore
) -> None:
    """Caro has 2 lines, both learned; the London 1 line, practised clean: 2 of 3 lines learned
    (67%, not the openings' mean of 50%) and a practice score of 1 over 3 lines (33%)."""
    ids = repertoire_folder(folder)
    openings = {o.name: o for o in OpeningLibrary(folder, store, bundled=None).scan().openings}
    for index in (0, 1):
        for _ in range(2):
            play(store, clock, openings["Caro"], OpeningMode.LEARN, index)
    play(store, clock, openings["London"], OpeningMode.PRACTICE, 0)
    folders = FolderStore(folder)
    weekend_folder = folders.create("Weekend", [ids["Caro"], ids["London"], uuid.uuid4()])
    folders.pin(Pin.folder(folders.create("Unplayed", [ids["Italian"]]).id))
    folders.pin(Pin.folder(weekend_folder.id))
    view = make_view(qtbot, OpeningLibrary(folder, store, bundled=None), settings, store)
    assert view.row_names()[:3] == ["[Pinned]", "Unplayed", "Weekend"]
    unplayed, weekend = view.rows[1], view.rows[2]
    assert isinstance(weekend, CatalogItem) and isinstance(unplayed, CatalogItem)
    assert weekend.learn == pytest.approx(2 / 3) and weekend.practice == pytest.approx(1 / 3)
    rect = view.list.visualRect(view.model.index(2, 0))
    assert view.delegate.tooltip(weekend, rect, rect.center()).endswith(
        "Learned: 67% · Practice: 33%"
    )
    assert (unplayed.learn, unplayed.practice) == (0, 0)


def write_picture(path: Path, width: int, height: int) -> Path:
    """Three vertical bands: red, green (the centre) and blue."""
    image = QImage(width, height, QImage.Format.Format_RGB32)
    third = width // 3
    for x in range(width):
        colour = "red" if x < third else "green" if x < width - third else "blue"
        for y in range(height):
            image.setPixelColor(x, y, QColor(colour))
    assert image.save(str(path))
    return path


def make_folder_page(
    qtbot: QtBot,
    folder: Path,
    store: EventStore,
    settings: SettingsStore,
    *,
    rename: list[str | None] | None = None,
    icons: list[Path | None] | None = None,
    dialogs: Dialogs | None = None,
) -> OpeningFolderView:
    """`rename` answers the "Rename folder" dialog, `icons` the icon file dialog, in turn."""
    renames, pictures = rename or [], icons or []
    view = OpeningFolderView(
        OpeningLibrary(folder, store, bundled=None),
        lambda o: progress_of(store, o),
        settings,
        scan_renderable(None),
        rename_folder=lambda current, folders: renames.pop(0),
        choose_icon=lambda: pictures.pop(0),
        dialogs=dialogs,
    )
    qtbot.addWidget(view)
    view.resize(900, 700)
    view.show()
    return view


def test_rename_keeps_the_id_pin_and_icon(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    folders.create("Blitz", [ids["London"]])
    shown = folders.create("Tournament", [ids["Caro"]])
    folders.pin(Pin.folder(shown.id))
    folders.save_icon(shown.id, b"icon")
    errors = Errors()
    view = make_folder_page(
        qtbot, folder, store, settings, rename=[" Weekend ", None, "blitz"], dialogs=errors
    )
    view.show_folder(shown)
    assert view.rename_button.text() == "Rename…"
    assert view.rename_button.x() > view.edit_button.x()  # beside "Edit folder"

    view.rename_button.click()
    assert view.title_label.text() == "Weekend" and view.folder is not None
    assert view.folder.id == shown.id and view.folder.set_ids == shown.set_ids
    saved = folders.load()
    assert sorted(f.name for f in saved.folders) == ["Blitz", "Weekend"]
    assert saved.pins == (Pin.folder(shown.id),)
    assert folders.icon_path(shown.id).read_bytes() == b"icon"

    assert view.rename_folder() is None  # cancelled
    assert view.rename_folder() is None and len(errors.errors) == 1  # taken: refused
    assert "taken" in errors.errors[0] and view.title_label.text() == "Weekend"


def test_rename_dialog_checks_the_name(qtbot: QtBot) -> None:
    current = OpeningFolder(uuid.uuid4(), "Tournament", ())
    dialog = RenameDialog(current, (OpeningFolder(MAIN_ID, "Main", ()), current))
    qtbot.addWidget(dialog)
    assert dialog.windowTitle() == "Rename folder" and dialog.accept_button.text() == "Rename"
    assert dialog.name_edit.text() == "Tournament" and dialog.accept_button.isEnabled()
    dialog.name_edit.setText(" MAIN ")
    assert not dialog.accept_button.isEnabled()
    assert dialog.status_label.text() == "A folder named “MAIN” already exists."
    dialog.name_edit.setText("")
    assert not dialog.accept_button.isEnabled()
    assert dialog.status_label.text() == "Name the folder."
    dialog.name_edit.setText("TOURNAMENT ")  # its own name in another case
    assert dialog.accept_button.isEnabled() and dialog.status_label.text() == ""
    assert dialog.name() == "TOURNAMENT"


@pytest.mark.parametrize("accept", [True, False])
def test_qt_folder_renamer(qtbot: QtBot, accept: bool) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    current = OpeningFolder(uuid.uuid4(), "Old", ())

    def answer() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, RenameDialog)
        dialog.name_edit.setText("New")
        (dialog.accept_button if accept else dialog.cancel_button).click()

    QTimer.singleShot(0, answer)
    assert qt_folder_renamer(parent)(current, (current,)) == ("New" if accept else None)


def test_choose_icon_saves_a_centred_square_and_remove_icon_deletes_it(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore, tmp_path: Path
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    shown = folders.create("Tournament", [ids["Caro"]])
    picture = write_picture(tmp_path / "wide.png", 600, 200)
    view = make_folder_page(qtbot, folder, store, settings, icons=[None, picture])
    view.show_folder(shown)
    assert view.icon_button.text() == "Choose icon…" and view.remove_icon_button.text() == (
        "Remove icon"
    )
    assert not view.remove_icon_button.isEnabled()

    assert not view.choose_icon()  # cancelled
    assert not folders.icon_path(shown.id).exists()
    view.icon_button.click()
    icon = QImage(str(folders.icon_path(shown.id)))
    assert (icon.width(), icon.height()) == (ICON_SIZE, ICON_SIZE)
    for x in (2, ICON_SIZE // 2, ICON_SIZE - 3):  # only the green centre is left
        assert icon.pixelColor(x, ICON_SIZE // 2).green() > 100
        assert icon.pixelColor(x, ICON_SIZE // 2).red() < 50
    assert view.remove_icon_button.isEnabled()

    view.remove_icon_button.click()
    assert not folders.icon_path(shown.id).exists() and not view.remove_icon_button.isEnabled()


def test_a_picture_that_cannot_be_read_changes_nothing(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore, tmp_path: Path
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    shown = folders.create("Tournament", [ids["Caro"]])
    folders.save_icon(shown.id, b"old icon")
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not a picture")
    errors = Errors()
    view = make_folder_page(
        qtbot, folder, store, settings, icons=[bad, tmp_path / "missing.png"], dialogs=errors
    )
    view.show_folder(shown)
    assert not view.choose_icon()
    assert not view.choose_icon()
    assert errors.errors == [
        "“bad.png” is not a picture that can be read. The icon was not changed.",
        "“missing.png” is not a picture that can be read. The icon was not changed.",
    ]
    assert folders.icon_path(shown.id).read_bytes() == b"old icon"


def test_a_folder_row_shows_its_icon_or_else_the_mosaic(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore, tmp_path: Path
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    shown = folders.create("Tournament", [ids["Caro"], ids["Italian"]])
    view = make_view(qtbot, OpeningLibrary(folder, store, bundled=None), settings, store)

    def thumbnail() -> QImage:
        item = view.rows[view.row_of("Tournament")]
        assert isinstance(item, CatalogItem)
        return view.thumbnail(item, 96, 1.0).toImage()

    mosaic = thumbnail()
    picture = write_picture(tmp_path / "wide.png", 300, 100)
    folders.icon_path(shown.id).parent.mkdir()
    folders.icon_path(shown.id).write_bytes(picture.read_bytes())
    view.refresh()
    centre = thumbnail()
    assert centre != mosaic
    assert centre.pixelColor(centre.width() // 2, centre.height() // 2).green() > 100

    folders.icon_path(shown.id).write_bytes(b"damaged")
    view.refresh()
    assert thumbnail() == mosaic


def test_deleting_a_folder_removes_its_icon(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    shown = folders.create("Tournament", [ids["Caro"]])
    folders.save_icon(shown.id, b"icon")
    folders.pin(Pin.folder(shown.id))
    view = make_folder_view(qtbot, folder, store, settings, Editor(FolderAction.DELETE))
    view.show_folder(shown)
    assert view.edit_folder() is FolderAction.DELETE
    assert not folders.icon_path(shown.id).exists() and folders.load().pins == ()


def test_the_folder_page_follows_its_folder_by_id(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """Renamed or changed elsewhere, the page shows the folder as it is; gone, it goes back."""
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    shown = folders.create("Tournament", [ids["Caro"]])
    view = make_folder_page(qtbot, folder, store, settings)
    view.show_folder(shown)
    folders.update(shown.id, "Weekend", [ids["Caro"], ids["Italian"]])
    view.refresh()
    assert view.title_label.text() == "Weekend"
    assert [[c.opening.name for c in s.cards] for s in view.sections] == [["Italian"], ["Caro"]]

    folders.delete(shown.id)
    with qtbot.waitSignal(view.back_requested):
        view.refresh()
    assert view.folder is None


# --- menus, add to folder and the folder's pin (§14.9) ----------------------------------------


class Confirming(Errors):
    """Dialogs that answer every question with yes."""

    def confirm(self, title: str, text: str, action: str) -> bool:
        self.errors.append(f"asked: {text}")
        return True


def test_an_opening_menu_trains_shows_statistics_and_its_folders(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    folders.create("Weekend", [ids["Caro"]])
    folders.create("Blitz", [ids["Caro"], ids["London"]])
    pin_openings(folder, store, "Caro")
    opened: list[Path] = []
    view = make_view(
        qtbot, OpeningLibrary(folder, store, bundled=None), settings, store, opened=opened
    )
    view.set_side(chesscore.BLACK)
    trained: list[Opening] = []
    lines: list[Opening] = []
    shown: list[OpeningFolder] = []
    view.train_requested.connect(trained.append)
    view.lines_requested.connect(lines.append)
    view.folder_requested.connect(shown.append)
    menu = view.menu_for_row(view.row_of("Caro"))
    assert menu is not None
    for text in ("Train", "Statistics", "Weekend", "Show in file manager"):
        action = find_action(menu, text)
        assert action is not None, text
        action.trigger()
    assert [o.name for o in trained] == [o.name for o in lines] == ["Caro"]
    assert [f.name for f in shown] == ["Weekend"]
    assert opened == [folder]
    sub = find_action(menu, "In 2 folders")
    assert sub is not None and sub.menu() is not None
    unpin = find_action(menu, "Unpin")
    assert unpin is not None
    unpin.trigger()
    assert folders.load().pins == () and "[Pinned]" not in view.row_names()


def test_a_bundled_opening_has_no_file_to_show(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    library = OpeningLibrary(folder, store)
    bundled = library.scan().openings[0]
    view = make_view(qtbot, library, settings, store)
    view.set_side(bundled.side)
    menu = view.menu_for_row(view.row_of(bundled.name))
    assert menu is not None
    assert find_action(menu, "Train") is not None
    assert find_action(menu, "Show in file manager") is None


def freed(qtbot: QtBot, menu: QMenu) -> None:
    qtbot.waitUntil(lambda: not shiboken6.isValid(menu))


def test_a_row_menu_frees_itself_once_closed(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """Each right-click builds a menu; once it closes it is freed, so menus do not pile up."""
    library = OpeningLibrary(folder, store)
    bundled = library.scan().openings[0]
    view = make_view(qtbot, library, settings, store)
    view.set_side(bundled.side)
    trained: list[Opening] = []
    view.train_requested.connect(trained.append)
    for _ in range(3):
        menu = view.menu_for_row(view.row_of(bundled.name))
        assert menu is not None
        menu.popup(QPoint(0, 0))
        train = find_action(menu, "Train")
        assert train is not None
        menu.hide()
        train.trigger()  # the chosen action still runs after the menu hides
        freed(qtbot, menu)
    assert len(trained) == 3


def test_add_to_folder_grays_out_folders_that_hold_it_or_conflict(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    folders.create("Has it", [ids["Italian"]])
    folders.create("Spanish", [ids["Spanish"]])  # conflicts with the Italian
    open_folder = folders.create("Open", [ids["Caro"]])
    pin_openings(folder, store, "Italian")
    asked: list[tuple[str, tuple[FolderTarget, ...]]] = []

    def pick(opening: Opening, targets: tuple[FolderTarget, ...]) -> uuid.UUID | None:
        asked.append((opening.name, targets))
        return open_folder.id

    view = make_view(
        qtbot, OpeningLibrary(folder, store, bundled=None), settings, store, pick_folder=pick
    )
    menu = view.menu_for_row(view.row_of("Italian"))
    assert menu is not None
    action = find_action(menu, "Add to folder…")
    assert action is not None
    action.trigger()
    [(name, targets)] = asked
    assert name == "Italian"
    assert [(t.folder.name, t.blocked) for t in targets] == [
        ("Has it", "Italian is in this folder already"),
        ("Open", None),
        ("Spanish", "Plays a different move than Spanish in the same position"),
    ]
    assert folders.load().get(open_folder.id) == OpeningFolder(
        open_folder.id, "Open", (ids["Caro"], ids["Italian"])
    )


def test_the_add_to_folder_dialog(qtbot: QtBot, folder: Path, store: EventStore) -> None:
    repertoire_folder(folder)
    [opening, *_] = OpeningLibrary(folder, store, bundled=None).scan().openings
    good = OpeningFolder(uuid.uuid4(), "Grünfeld lines", ())
    blocked = OpeningFolder(uuid.uuid4(), "Blitz", ())
    dialog = AddToFolderDialog(opening, (FolderTarget(blocked, "no"), FolderTarget(good)))
    qtbot.addWidget(dialog)
    assert not dialog.accept_button.isEnabled()
    dialog.list.setCurrentRow(0)
    assert dialog.chosen() is None and not dialog.accept_button.isEnabled()
    assert dialog.list.item(0).toolTip() == "no"
    dialog.search_edit.setText("grun")
    assert dialog.list.item(0).isHidden() and not dialog.list.item(1).isHidden()
    dialog.list.setCurrentRow(1)
    assert dialog.chosen() == good.id and dialog.accept_button.isEnabled()


def test_a_folder_menu_renames_pins_and_deletes_after_asking(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    shown = folders.create("Weekend", [ids["Caro"]])
    folders.pin(Pin.folder(shown.id))
    dialogs = Confirming()
    view = make_view(
        qtbot,
        OpeningLibrary(folder, store, bundled=None),
        settings,
        store,
        dialogs=dialogs,
        rename_folder=lambda current, others: "Club",
    )
    view.set_side(chesscore.BLACK)  # the folder holds the Caro, played as Black
    menu = view.menu_for_row(view.row_of("Weekend"))
    assert menu is not None
    assert [a.text() for a in menu.actions() if a.text()] == [
        "Open",
        "Rename…",
        "Choose icon…",
        "Remove icon",
        "Edit folder",
        "Unpin",
        "Delete folder…",
        "About",
    ]
    remove = find_action(menu, "Remove icon")
    assert remove is not None and not remove.isEnabled()  # no icon
    opened: list[OpeningFolder] = []
    view.folder_requested.connect(opened.append)
    for text in ("Open", "Rename…"):
        action = find_action(menu, text)
        assert action is not None
        action.trigger()
    assert [f.name for f in opened] == ["Weekend"]
    assert view.row_names()[:2] == ["[Pinned]", "Club"]
    menu = view.menu_for_row(view.row_of("Club"))
    assert menu is not None
    delete = find_action(menu, "Delete folder…")
    assert delete is not None
    delete.trigger()
    assert dialogs.errors[0].startswith("asked: Delete the folder “Club”?")
    assert folders.load().folders == () and view.row_names() == ["[Openings]", "Caro"]
    assert view.all_folders_button.text() == "All folders (0)"
    assert (
        len(OpeningLibrary(folder, store, bundled=None).scan().openings) == 4
    )  # the openings stay


def test_about_is_the_last_item_of_the_opening_and_folder_menus(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """§14.10: "About", after a separator, shows the opening's or the folder's About."""
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    weekend = folders.create("Weekend", [ids["Caro"], ids["London"], uuid.uuid4()])
    folders.pin(Pin.folder(weekend.id))
    pin_openings(folder, store, "Caro")
    shown: list[object] = []
    library = OpeningLibrary(folder, store, bundled=None)
    view = make_view(qtbot, library, settings, store, show_info=shown.append)
    view.set_side(chesscore.BLACK)
    for name in ("Caro", "Weekend"):
        menu = view.menu_for_row(view.row_of(name))
        assert menu is not None
        actions = menu.actions()
        assert actions[-2].isSeparator() and actions[-1].text() == "About"
        actions[-1].trigger()
    opening, totals = shown
    assert isinstance(opening, OpeningInfo) and isinstance(totals, FolderInfo)
    assert opening.name == "Caro" and opening.side == chesscore.BLACK
    assert opening.set.technical.path == folder / "Caro.wpset"
    assert opening.set.technical.first_seen_ms == store.first_seen_ms(ids["Caro"])
    assert (totals.name, totals.loaded, totals.missing) == ("Weekend", 2, 1)
    assert totals.file == folder / "openings.json"


def test_the_folder_page_pins_its_folder_and_its_openings(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    folders = FolderStore(folder)
    shown = folders.create("Weekend", [ids["Caro"]])
    view = make_folder_page(qtbot, folder, store, settings)
    view.show_folder(shown)
    assert view.pin_button.text() == "Pin"
    view.pin_button.click()
    assert view.pin_button.text() == "Unpin" and folders.load().pins == (Pin.folder(shown.id),)
    [card] = view.cards
    assert not card.pin_button.isChecked()
    card.pin_button.click()
    assert folders.load().pins == (Pin.folder(shown.id), Pin.opening(ids["Caro"]))
    assert view.cards[0].pin_button.isChecked()
    assert view.toggle_pin()  # unpin the folder
    assert folders.load().pins == (Pin.opening(ids["Caro"]),)

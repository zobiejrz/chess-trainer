"""The opening page, the opening statistics pages and opening folders (SPEC §14.4, §14.6, §14.7)."""

import os
import uuid
from pathlib import Path

import chess
import pytest
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from chess_trainer.clock import ManualClock
from chess_trainer.openings import (
    FOLDERS_FILE,
    SIDE_KEY,
    FolderStore,
    Opening,
    OpeningFolder,
    OpeningLibrary,
    OpeningMode,
    OpeningProgress,
    OpeningTrainer,
    conflicts,
    read_progress,
)
from chess_trainer.scheduling import CycleManager
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, dumps
from chess_trainer.settings import SettingsStore
from chess_trainer.storage import EventStore
from chess_trainer.ui.dialogs import Dialogs
from chess_trainer.ui.opening_folder_dialog import (
    FolderChooser,
    FolderRequest,
    NewFolderDialog,
    qt_folder_chooser,
)
from chess_trainer.ui.opening_stats_view import OpeningLineStatsView, OpeningStatsView
from chess_trainer.ui.opening_view import OpeningFolderView, OpeningView
from chess_trainer.ui.pieces import scan_renderable

AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
WHITE = (
    Puzzle(chess.Board(AFTER_E4), chess.Move.from_uci("e7e5"), (chess.Move.from_uci("g1f3"),)),
)
BLACK = (
    Puzzle(chess.Board(), chess.Move.from_uci("e2e4"), (chess.Move.from_uci("c7c5"),)),
    Puzzle(chess.Board(), chess.Move.from_uci("d2d4"), (chess.Move.from_uci("g8f6"),)),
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
        solver.try_move(chess.Move.from_uci("a7a6"))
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
) -> OpeningView:
    view = OpeningView(
        library,
        lambda o: progress_of(store, o),
        settings,
        scan_renderable(None),
        open_folder=lambda path: (opened if opened is not None else []).append(path),
        choose_folder=choose_folder,
        dialogs=dialogs,
    )
    qtbot.addWidget(view)
    view.resize(900, 700)
    view.show()
    return view


def test_empty_folder_says_so_and_opens_it(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    opened: list[Path] = []
    view = make_view(qtbot, OpeningLibrary(folder, store), settings, store, opened=opened)
    assert folder.is_dir()
    assert view.empty_label.isVisible() and str(folder) in view.empty_label.text()
    assert view.sections == [] and not view.problems_label.isVisible()
    view.folder_button.click()
    assert opened == [folder]


def test_cards_under_side_headers_sorted_alphabetically(
    qtbot: QtBot, folder: Path, store: EventStore, clock: ManualClock, settings: SettingsStore
) -> None:
    for name, side in [("sicilian", "black"), ("Ruy", "white"), ("Caro", "black")]:
        write_opening(folder, name, side)
    (folder / "broken.wpset").write_bytes(b"nope")
    view = make_view(qtbot, OpeningLibrary(folder, store), settings, store)
    caro_opening = next(o for o in view.openings if o.name == "Caro")
    play(store, clock, caro_opening, OpeningMode.LEARN, 0)
    play(store, clock, caro_opening, OpeningMode.LEARN, 0)  # learned: two clean attempts
    play(store, clock, caro_opening, OpeningMode.PRACTICE, 1)  # one clean practice attempt
    view.refresh()
    assert not view.empty_label.isVisible()
    assert [s.name_label.text() for s in view.sections] == ["Playing as White", "Playing as Black"]
    assert [[c.name_label.text() for c in s.cards] for s in view.sections] == [
        ["Ruy"],
        ["Caro", "sicilian"],
    ]
    caro = view.sections[1].cards[0]
    assert caro.progress_label.text() == "50% / 50%"
    assert caro.progress_label.toolTip() == "Learned: 50% · Practice: 50%"
    assert (caro.progress_bar.learn, caro.progress_bar.practice) == (0.5, 0.5)
    ruy = view.sections[0].cards[0]
    assert (ruy.progress_bar.learn, ruy.progress_bar.practice) == (0, 0)
    assert caro.board_label.pixmap() is not None and not caro.board_label.pixmap().isNull()
    assert view.problems_label.isVisible() and "broken.wpset" in view.problems_label.text()


def test_a_side_without_openings_has_no_header(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    write_opening(folder, "Caro", "black")
    view = make_view(qtbot, OpeningLibrary(folder, store), settings, store)
    assert [s.name_label.text() for s in view.sections] == ["Playing as Black"]


def test_rescans_when_shown(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    view = make_view(qtbot, OpeningLibrary(folder, store), settings, store)
    assert view.cards == []
    write_opening(folder, "Ruy", "white")
    view.hide()
    view.show()
    assert [c.opening.name for c in view.cards] == ["Ruy"]


def test_train_button_and_card_click_ask_for_the_opening(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    write_opening(folder, "Ruy", "white")
    view = make_view(qtbot, OpeningLibrary(folder, store), settings, store)
    [card] = view.cards
    seen: list[Opening] = []
    view.train_requested.connect(seen.append)
    card.train_button.click()
    centre = QPointF(card.rect().center())
    for kind in (QMouseEvent.Type.MouseButtonPress, QMouseEvent.Type.MouseButtonRelease):
        QApplication.sendEvent(
            card,
            QMouseEvent(
                kind,
                centre,
                card.mapToGlobal(centre),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
    assert [o.name for o in seen] == ["Ruy", "Ruy"]


def test_train_does_not_train_a_file_that_was_replaced(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """§14.4: a card whose file was rebuilt with another set id refreshes the page instead of
    training (and recording progress for) the version that is gone."""
    old_id = write_opening(folder, "Grand Prix", "white")
    view = make_view(qtbot, OpeningLibrary(folder, store), settings, store)
    [card] = view.cards
    view._rescan.blockSignals(True)  # only the train-time rescan may notice the change
    new_id = write_opening(folder, "Grand Prix", "white")
    seen: list[Opening] = []
    view.train_requested.connect(seen.append)
    card.train_button.click()
    assert seen == []
    assert [c.opening.set_id for c in view.cards] == [new_id] != [old_id]
    view.cards[0].train_button.click()
    assert [o.set_id for o in seen] == [new_id]


def test_train_uses_the_file_as_it_is_now(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    set_id = write_opening(folder, "Grand Prix", "white", title="Grand Prix attack")
    view = make_view(qtbot, OpeningLibrary(folder, store), settings, store)
    [card] = view.cards
    view._rescan.blockSignals(True)
    write_opening(folder, "Grand Prix", "white", set_id=set_id, title="Grand Prix Attack")
    seen: list[Opening] = []
    view.train_requested.connect(seen.append)
    card.train_button.click()
    assert [(o.set_id, o.name) for o in seen] == [(set_id, "Grand Prix Attack")]


def test_a_visible_page_follows_the_folder(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    """§14.2: the folder is watched; a file added, rebuilt or removed shows up at once."""
    write_opening(folder, "Ruy", "white")
    view = make_view(qtbot, OpeningLibrary(folder, store), settings, store)
    write_opening(folder, "Sicilian", "black")
    qtbot.waitUntil(lambda: [c.opening.name for c in view.cards] == ["Ruy", "Sicilian"])
    new_id = write_opening(folder, "Ruy", "white")  # rebuilt in place with a new id
    qtbot.waitUntil(lambda: new_id in [c.opening.set_id for c in view.cards])
    (folder / "Sicilian.wpset").unlink()
    qtbot.waitUntil(lambda: [c.opening.name for c in view.cards] == ["Ruy"])


# --- the statistics pages --------------------------------------------------------------------


def test_statistics_table_lists_every_opening_with_its_bar(
    qtbot: QtBot, folder: Path, store: EventStore, clock: ManualClock
) -> None:
    library = OpeningLibrary(folder, store)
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
        ["Ruy", "Playing as White", "1", "Learned 0 / 1", "0%", ""],
        ["Caro", "Playing as Black", "2", "Learned 1 / 2", "25%", ""],
    ]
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
    library = OpeningLibrary(folder, store)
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


def test_import_opening_opens_the_folder_left_of_statistics(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    write_opening(folder, "Ruy", "white")  # also offered when there are openings
    opened: list[Path] = []
    view = make_view(qtbot, OpeningLibrary(folder, store), settings, store, opened=opened)
    assert view.import_button.text() == "Import Opening" and view.import_button.isVisible()
    assert view.import_button.x() < view.stats_button.x()
    view.import_button.click()
    assert opened == [folder]


# --- opening folders (§14.7) -----------------------------------------------------------------


def white_line(*ucis: str) -> Puzzle:
    """A White line: the first move is played before the pre-setup position (§14.1)."""
    moves = [chess.Move.from_uci(u) for u in ucis]
    board = chess.Board()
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


class Chooser:
    """Stands in for the "New folder" dialog: records each request and answers `answer`."""

    def __init__(self, answer: OpeningFolder | None) -> None:
        self.answer = answer
        self.requests: list[FolderRequest] = []

    def __call__(self, request: FolderRequest) -> OpeningFolder | None:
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


def make_dialog(qtbot: QtBot, folder: Path, store: EventStore) -> NewFolderDialog:
    openings = OpeningLibrary(folder, store).scan().openings
    request = FolderRequest(openings, (OpeningFolder("Main", ()),), conflicts(openings))
    dialog = NewFolderDialog(request)
    qtbot.addWidget(dialog)
    return dialog


def row_of(dialog: NewFolderDialog, name: str) -> int:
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
    assert not dialog.create_button.isEnabled()
    assert dialog.status_label.text() == "Name the folder."
    dialog.name_edit.setText(" main ")
    assert dialog.status_label.text() == "A folder named “main” already exists."
    dialog.name_edit.setText("Weekend")
    assert dialog.status_label.text() == "Check at least one opening."
    assert not dialog.create_button.isEnabled()
    dialog.set_checked(row_of(dialog, "London"), True)
    assert dialog.status_label.text() == "1 opening checked"
    assert dialog.create_button.isEnabled()
    assert dialog.folder() == OpeningFolder("Weekend", (ids["London"],))


@pytest.mark.parametrize("accept", [True, False])
def test_qt_folder_chooser(qtbot: QtBot, folder: Path, store: EventStore, accept: bool) -> None:
    ids = repertoire_folder(folder)
    parent = make_dialog(qtbot, folder, store)

    def answer() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, NewFolderDialog)
        dialog.name_edit.setText("Mine")
        dialog.set_checked(row_of(dialog, "Caro"), True)
        (dialog.create_button if accept else dialog.cancel_button).click()

    QTimer.singleShot(0, answer)
    openings = OpeningLibrary(folder, store).scan().openings
    result = qt_folder_chooser(parent)(FolderRequest(openings, (), {}))
    assert result == (OpeningFolder("Mine", (ids["Caro"],)) if accept else None)


def test_new_folder_is_right_of_statistics_and_shows_under_folders(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    chooser = Chooser(OpeningFolder(" Tournament ", (ids["Italian"], ids["Caro"])))
    view = make_view(qtbot, OpeningLibrary(folder, store), settings, store, choose_folder=chooser)
    assert view.new_folder_button.text() == "New folder"
    assert view.new_folder_button.x() > view.stats_button.x()
    assert view.folders_section is None and view.folder_cards == []

    view.new_folder_button.click()
    [request] = chooser.requests
    assert {o.name for o in request.openings} == {"Italian", "Spanish", "London", "Caro"}
    assert request.conflicts[ids["Italian"]] == {ids["Spanish"], ids["London"]}
    assert FolderStore(folder / FOLDERS_FILE).load().folders == (
        OpeningFolder("Tournament", (ids["Italian"], ids["Caro"])),
    )
    section = view.folders_section
    assert section is not None and section.name_label.text() == "Folders"
    qtbot.waitUntil(lambda: 0 < section.height() < view.sections[0].y())  # above the sides
    [card] = view.folder_cards
    assert card.name_label.text() == "Tournament" and card.count_label.text() == "2 openings"
    assert card.board_label.pixmap() is not None and not card.board_label.pixmap().isNull()
    seen: list[OpeningFolder] = []
    view.folder_requested.connect(seen.append)
    card.open_button.click()
    assert [f.name for f in seen] == ["Tournament"]


def test_new_folder_is_disabled_without_openings(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    view = make_view(qtbot, OpeningLibrary(folder, store), settings, store)
    assert not view.new_folder_button.isEnabled()


def test_a_cancelled_dialog_saves_nothing(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    repertoire_folder(folder)
    view = make_view(
        qtbot, OpeningLibrary(folder, store), settings, store, choose_folder=Chooser(None)
    )
    assert view.new_folder() is None
    assert not (folder / FOLDERS_FILE).exists() and view.folder_cards == []


def test_a_damaged_folders_file_is_listed_and_kept(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    (folder / FOLDERS_FILE).write_text("{oops", encoding="utf-8")
    chooser, errors = Chooser(OpeningFolder("Mine", (ids["Caro"],))), Errors()
    view = make_view(
        qtbot, OpeningLibrary(folder, store), settings, store, choose_folder=chooser, dialogs=errors
    )
    assert view.problems_label.isVisible() and "folders.json" in view.problems_label.text()
    assert view.new_folder() is None
    assert chooser.requests == [] and len(errors.errors) == 1
    assert (folder / FOLDERS_FILE).read_text(encoding="utf-8") == "{oops"


def test_folder_page_shows_only_the_folders_openings(
    qtbot: QtBot, folder: Path, store: EventStore, settings: SettingsStore
) -> None:
    ids = repertoire_folder(folder)
    gone = uuid.uuid4()
    view = OpeningFolderView(
        OpeningLibrary(folder, store),
        lambda o: progress_of(store, o),
        settings,
        scan_renderable(None),
    )
    qtbot.addWidget(view)
    view.show()
    view.show_folder(OpeningFolder("Tournament", (ids["Caro"], ids["Italian"], gone)))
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

    view.show_folder(OpeningFolder("Gone", (gone,)))
    assert view.sections == [] and view.empty_label.isVisible()

"""The opening page and the opening statistics pages (SPEC §14.4, §14.6)."""

import os
import uuid
from pathlib import Path

import chess
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from chess_puzzle_trainer.clock import ManualClock
from chess_puzzle_trainer.openings import (
    SIDE_KEY,
    Opening,
    OpeningLibrary,
    OpeningMode,
    OpeningProgress,
    OpeningTrainer,
    read_progress,
)
from chess_puzzle_trainer.scheduling import CycleManager
from chess_puzzle_trainer.setfile import Puzzle, PuzzleSet, Section, dumps
from chess_puzzle_trainer.settings import SettingsStore
from chess_puzzle_trainer.storage import EventStore
from chess_puzzle_trainer.ui.opening_stats_view import OpeningLineStatsView, OpeningStatsView
from chess_puzzle_trainer.ui.opening_view import OpeningView
from chess_puzzle_trainer.ui.pieces import scan_renderable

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
) -> uuid.UUID:
    """Write `<name>.wpset`; `title` is the set's name (default: `name`)."""
    lines = WHITE if side == "white" else BLACK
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
) -> OpeningView:
    view = OpeningView(
        library,
        lambda o: progress_of(store, o),
        settings,
        scan_renderable(None),
        open_folder=lambda path: (opened if opened is not None else []).append(path),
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
    assert caro.lines_label.text() == "Learned 1 / 2"
    assert caro.percent_label.text() == "Practice 50%"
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

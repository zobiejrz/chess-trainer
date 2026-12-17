import shutil
import uuid
from collections.abc import Iterator, Mapping
from datetime import date, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from chess_trainer import chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.mistakes import counts
from chess_trainer.scheduling import (
    CustomStrategy,
    CycleManager,
    FixedDaysStrategy,
    FixedPerDayStrategy,
    HalvingStrategy,
    Plan,
    RunStatus,
)
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, dumps, normalize_board
from chess_trainer.settings import SettingsStore
from chess_trainer.solving import Trainer, Verdict
from chess_trainer.stats import Streak
from chess_trainer.storage import (
    EventStore,
    EventType,
    MistakeKind,
    MistakeMode,
    SetEntry,
    SetLibrary,
    StorageError,
    queries,
)
from chess_trainer.storage.set_info import SetInfo
from chess_trainer.ui.home_view import RESCAN_DELAY_MS, HomeView, SetCard, SetRow
from chess_trainer.ui.plan_dialog import PlanRequest

DEFAULT_ID = uuid.UUID("de4a0175-0000-4000-8000-000000000000")
USER_ID = uuid.UUID("05e70001-0000-4000-8000-000000000001")

PUZZLE = Puzzle(
    normalize_board(chesscore.Board()),
    chesscore.Move.from_uci("e2e4"),
    (chesscore.Move.from_uci("e7e5"),),
)


def wpset(set_id: uuid.UUID, name: str, count: int = 2) -> bytes:
    return dumps(PuzzleSet(set_id, name, ("All",), (Section("All", 0, count),), (PUZZLE,) * count))


class FakeDialogs:
    def __init__(self) -> None:
        self.file: Path | None = None
        self.answers: list[bool] = []
        self.questions: list[str] = []
        self.errors: list[str] = []
        self.infos: list[str] = []

    def choose_set_file(self) -> Path | None:
        return self.file

    def confirm(self, title: str, text: str, action: str) -> bool:
        self.questions.append(text)
        return self.answers.pop(0)

    def error(self, title: str, text: str) -> None:
        self.errors.append(text)

    def info(self, title: str, text: str) -> None:
        self.infos.append(text)


class Planner:
    """Stands in for the plan dialog: records each request and confirms `plan`."""

    def __init__(self) -> None:
        self.plan: Plan | None = None
        self.requests: list[PlanRequest] = []

    def __call__(self, request: PlanRequest) -> Plan | None:
        self.requests.append(request)
        return self.plan


def today(clock: ManualClock) -> date:
    return clock.now().local_day(4)


class Trash:
    """Stands in for `QFile.moveToTrash`; `works=False` is a platform without a trash."""

    def __init__(self, bin_dir: Path, *, works: bool = True) -> None:
        self.bin_dir = bin_dir
        self.works = works
        self.calls: list[Path] = []

    def __call__(self, path: Path) -> bool:
        self.calls.append(path)
        if not self.works:
            return False
        self.bin_dir.mkdir(exist_ok=True)
        shutil.move(path, self.bin_dir / path.name)
        return True


@pytest.fixture
def sets_dir(tmp_path: Path) -> Path:
    return tmp_path / "sets"


@pytest.fixture
def library(sets_dir: Path, store: EventStore) -> SetLibrary:
    return SetLibrary(sets_dir, store, bundled=lambda: (wpset(DEFAULT_ID, "Default", 3),))


@pytest.fixture
def cycles(store: EventStore) -> CycleManager:
    return CycleManager(store)


@pytest.fixture
def dialogs() -> FakeDialogs:
    return FakeDialogs()


@pytest.fixture
def trash(tmp_path: Path) -> Trash:
    return Trash(tmp_path / "trash")


@pytest.fixture
def planner() -> Planner:
    return Planner()


@pytest.fixture
def settings() -> SettingsStore:
    return SettingsStore(None)


@pytest.fixture
def home(
    qtbot: QtBot,
    library: SetLibrary,
    store: EventStore,
    cycles: CycleManager,
    settings: SettingsStore,
    dialogs: FakeDialogs,
    trash: Trash,
    planner: Planner,
) -> Iterator[HomeView]:
    view = HomeView(
        library,
        lambda puzzle_set: Trainer(store, cycles, puzzle_set),
        settings,
        dialogs=dialogs,
        trash=trash,
        plan=planner,
    )
    qtbot.addWidget(view)
    view.resize(800, 600)
    view.refresh()
    view.show()
    yield view
    view.close()  # before the store closes: a rescan still due must not read it


def card(home: HomeView, set_id: uuid.UUID) -> SetCard:
    found = home.card(set_id)
    assert found is not None
    return found


def row(home: HomeView, set_id: uuid.UUID) -> SetRow:
    found = home.row(set_id)
    assert found is not None
    return found


def add_user_set(home: HomeView, tmp_path: Path, dialogs: FakeDialogs, name: str = "Mine") -> Path:
    source = tmp_path / "downloads" / "mine.wpset"
    source.parent.mkdir(exist_ok=True)
    source.write_bytes(wpset(USER_ID, name))
    dialogs.file = source
    home.import_set()
    return source


def solve_next(store: EventStore, cycles: CycleManager, set_id: uuid.UUID) -> None:
    known = store.require_set(set_id)
    puzzle_set = PuzzleSet(
        set_id,
        known.name,
        ("All",),
        (Section("All", 0, known.puzzle_count),),
        (PUZZLE,) * known.puzzle_count,
    )
    solver = Trainer(store, cycles, puzzle_set).next_solver()
    assert solver is not None
    solver.mark_shown()
    assert solver.try_move(PUZZLE.solution[0]) is Verdict.SOLVED


# --- overview ------------------------------------------------------------------------------


def test_lists_the_default_set_without_a_run(home: HomeView) -> None:
    assert home.cycles_title.text() == "Training cycles"
    assert home.cards() == [] and not home.cycles_section.isHidden()  # always shown (§8)
    assert not home.cycles_empty.isHidden()  # no run: the hint instead of cards
    assert home.cycles_empty.text() == (
        "Start a training cycle from the “⋯” menu of a puzzle set below."
    )
    assert not home.rated.isHidden() and home.rated.title.text() == "Rated puzzles"
    assert home.sets_title.text() == "Puzzle sets"
    [only] = home.rows()
    assert only.entry.bundled
    assert only.name_label.text() == "Default"
    assert only.name_label.toolTip() == "3 puzzles · Built-in set"
    assert only.play_button.accessibleName() == "Play Default"
    assert only.train_action.isVisible()
    assert not only.remove_action.isEnabled()
    assert home.problem_rows() == [] and home.problems_caption.isHidden()


def test_play_asks_for_free_play(qtbot: QtBot, home: HomeView, store: EventStore) -> None:
    with qtbot.waitSignal(home.play_requested) as requested:
        row(home, DEFAULT_ID).play_button.click()
    assert requested.args[0].set_id == DEFAULT_ID
    assert store.events(DEFAULT_ID) == []  # playing starts no run
    assert home.cards() == []


def test_every_set_has_a_row_and_only_trained_sets_a_card(
    home: HomeView, tmp_path: Path, dialogs: FakeDialogs, cycles: CycleManager
) -> None:
    add_user_set(home, tmp_path, dialogs)
    cycles.start_cycle(USER_ID)
    home.refresh()
    assert [r.entry.set_id for r in home.rows()] == [DEFAULT_ID, USER_ID]
    assert [r.property("first") for r in home.rows()] == [True, False]
    assert [c.entry.set_id for c in home.cards()] == [USER_ID]
    assert not home.cycles_section.isHidden() and home.cycles_empty.isHidden()
    assert row(home, DEFAULT_ID).train_action.isVisible()
    assert not row(home, USER_ID).train_action.isVisible()  # already training


def test_starting_plans_the_run_and_stays_home(
    qtbot: QtBot, home: HomeView, cycles: CycleManager, planner: Planner, clock: ManualClock
) -> None:
    opened: list[SetEntry] = []
    home.open_requested.connect(opened.append)
    planner.plan = Plan(FixedDaysStrategy(14, 3), today(clock))
    row(home, DEFAULT_ID).train_action.trigger()
    [request] = planner.requests
    assert (request.set_name, request.puzzle_count, request.today) == ("Default", 3, today(clock))
    assert request.strategy == HalvingStrategy() and not request.editing
    assert opened == []  # never straight into puzzles (§8)
    state = cycles.state(DEFAULT_ID)
    assert state is not None and state.program_cycle == 1
    assert state.strategy == FixedDaysStrategy(14, 3)
    ready = card(home, DEFAULT_ID)
    assert ready.primary_button.hasFocus()
    assert ready.name_label.text() == "Default"
    assert ready.meta_label.text() == "3 puzzles · Built-in set"
    assert ready.property("active") is True
    assert not row(home, DEFAULT_ID).train_action.isVisible()
    assert ready.cycle_label.text() == "Cycle 1 of 3 · 0 / 3 solved"
    assert ready.day_label.text() == "Day 1 of 14"
    assert ready.primary_button.text() == "Start"
    assert ready.edit_plan_action.isVisible() and ready.delete_action.isVisible()
    with qtbot.waitSignal(home.open_requested) as signal:
        ready.primary_button.click()
    assert signal.args[0].set_id == DEFAULT_ID
    assert len(planner.requests) == 1  # Start opens the set; no second plan


def test_cancelled_plan_starts_nothing(
    home: HomeView, cycles: CycleManager, planner: Planner
) -> None:
    planner.plan = None
    row(home, DEFAULT_ID).train_action.trigger()
    assert len(planner.requests) == 1
    assert cycles.state(DEFAULT_ID) is None
    assert home.cards() == [] and row(home, DEFAULT_ID).train_action.isVisible()


def test_planned_start_in_the_future(
    qtbot: QtBot, home: HomeView, cycles: CycleManager, planner: Planner, clock: ManualClock
) -> None:
    planner.plan = Plan(HalvingStrategy(), today(clock) + timedelta(days=3))
    row(home, DEFAULT_ID).train_action.trigger()
    waiting = card(home, DEFAULT_ID)
    assert waiting.day_label.text() == "Starts on 6 Oct"
    assert waiting.today_label.isHidden()
    assert waiting.primary_button.text() == "Start early"
    assert "6 Oct" in waiting.primary_button.toolTip()
    assert cycles.daily_quota(DEFAULT_ID).quota == 0  # nothing due before the start
    with qtbot.waitSignal(home.open_requested):
        waiting.primary_button.click()
    clock.advance(days=3)
    home.refresh()
    assert card(home, DEFAULT_ID).day_label.text() == "Day 1 of 28"
    assert card(home, DEFAULT_ID).today_label.text() == "0 / 1 today · 1 to go"


def test_statistics_button(qtbot: QtBot, home: HomeView, cycles: CycleManager) -> None:
    assert home.card(DEFAULT_ID) is None  # no card, so no statistics, before cycle 1
    cycles.start_cycle(DEFAULT_ID)
    home.refresh()
    button = card(home, DEFAULT_ID).stats_button
    assert button.isEnabled()
    with qtbot.waitSignal(home.stats_requested) as requested:
        button.click()
    assert requested.args[0].set_id == DEFAULT_ID


def test_cycle_in_progress_shows_day_and_quota(
    qtbot: QtBot, home: HomeView, store: EventStore, cycles: CycleManager
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    solve_next(store, cycles, DEFAULT_ID)
    home.refresh()
    current = card(home, DEFAULT_ID)
    assert current.cycle_label.text() == "Cycle 1 of 6 · 1 / 3 solved"
    assert current.day_label.text() == "Day 1 of 28"
    assert current.today_label.text() == "1 / 1 today · goal reached"
    assert (current.today_bar.value(), current.today_bar.maximum()) == (1, 1)
    assert current.primary_button.text() == "Continue"
    assert [action.text() for action in current.menu.actions()] == [
        "Edit plan…",
        "Delete training cycle…",
        "",  # a separator
        "About",
    ]
    with qtbot.waitSignal(home.open_requested):
        current.primary_button.click()
    state = cycles.state(DEFAULT_ID)
    assert state is not None and state.cycle == 1  # continuing starts nothing


def test_the_card_shows_the_sets_streak(
    home: HomeView, store: EventStore, cycles: CycleManager
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    home.refresh()
    assert card(home, DEFAULT_ID).streak_label.isHidden()  # no streak yet
    solve_next(store, cycles, DEFAULT_ID)
    solve_next(store, cycles, DEFAULT_ID)
    home.refresh()
    current = card(home, DEFAULT_ID)
    assert not current.streak_label.isHidden()
    assert current.streak_label.text() == "Streak 2 · best 2"
    assert current.streak_label.toolTip().startswith("Puzzles of this set solved in a row")
    shown = store.record_puzzle_shown(DEFAULT_ID, 2)
    store.record_move(shown.id, 0, "a7a6", False)
    home.refresh()
    current = card(home, DEFAULT_ID)
    assert not current.streak_label.isHidden()  # broken, but the best is kept
    assert current.streak_label.text() == "Streak 0 · best 2"


def test_the_rated_card_shows_the_puzzle_streak(
    qtbot: QtBot, library: SetLibrary, store: EventStore, settings: SettingsStore
) -> None:
    streak = Streak()
    view = HomeView(
        library,
        lambda puzzle_set: Trainer(store, CycleManager(store), puzzle_set),
        settings,
        puzzle_streak=lambda: streak,
    )
    qtbot.addWidget(view)
    view.refresh()
    assert view.rated.streak_label.isHidden()
    streak = Streak(current=5, best=5, previous_best=3)
    view.refresh()
    assert not view.rated.streak_label.isHidden()
    assert view.rated.streak_label.text() == "Streak 5 · new best!"


def test_days_elapsed_and_overdue(home: HomeView, clock: ManualClock, cycles: CycleManager) -> None:
    cycles.start_cycle(DEFAULT_ID)
    clock.advance(days=2)
    home.refresh()
    current = card(home, DEFAULT_ID)
    assert current.day_label.text() == "Day 3 of 28"
    assert current.today_label.text() == "0 / 1 today · 1 to go"
    clock.advance(days=26)
    home.refresh()
    assert card(home, DEFAULT_ID).day_label.text() == "Day 29 of 28 · 1 day past the deadline"
    assert card(home, DEFAULT_ID).today_label.text() == "0 / 3 today · 3 to go"


def test_complete_cycle_offers_the_next(
    qtbot: QtBot, home: HomeView, store: EventStore, cycles: CycleManager, dialogs: FakeDialogs
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    for _ in range(3):
        solve_next(store, cycles, DEFAULT_ID)
    home.refresh()
    done = card(home, DEFAULT_ID)
    assert done.day_label.text() == "Cycle 1 complete"
    assert done.today_label.isHidden()
    assert done.primary_button.text() == "Start cycle 2"
    dialogs.answers = [True]
    with qtbot.waitSignal(home.open_requested):
        done.primary_button.click()
    assert dialogs.questions == [
        "Start cycle 2 of “Default” now?\n\nYou will have 14 days, starting today, to solve"
        " every puzzle again. A started cycle cannot be undone."
    ]
    state = cycles.state(DEFAULT_ID)
    assert state is not None and (state.cycle, state.program_cycle) == (2, 2)


def test_starting_the_next_cycle_needs_confirmation(
    qtbot: QtBot, home: HomeView, store: EventStore, cycles: CycleManager, dialogs: FakeDialogs
) -> None:
    """A stray click on "Start cycle n", or Enter on it (it has the focus when the screen
    opens), only asks; Cancel starts nothing and opens nothing (§8)."""
    cycles.start_cycle(DEFAULT_ID)
    for _ in range(3):
        solve_next(store, cycles, DEFAULT_ID)
    home.refresh()
    opened: list[SetEntry] = []
    home.open_requested.connect(opened.append)
    done = card(home, DEFAULT_ID)
    assert done.primary_button.hasFocus()
    dialogs.answers = [False, False]
    done.primary_button.click()
    QTest.keyClick(done.primary_button, Qt.Key.Key_Return)
    assert len(dialogs.questions) == 2 and dialogs.answers == []
    assert opened == []
    assert len(store.events(DEFAULT_ID, types=(EventType.CYCLE_STARTED,))) == 1
    state = cycles.state(DEFAULT_ID)
    assert state is not None and state.program_cycle == 1 and state.complete
    assert card(home, DEFAULT_ID).primary_button.text() == "Start cycle 2"


def test_delete_training_cycle_needs_confirmation(
    home: HomeView, store: EventStore, cycles: CycleManager, dialogs: FakeDialogs
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    solve_next(store, cycles, DEFAULT_ID)
    home.refresh()
    dialogs.answers = [False]
    card(home, DEFAULT_ID).delete_action.trigger()
    assert "“Default”" in dialogs.questions[-1] and "History" in dialogs.questions[-1]
    assert cycles.state(DEFAULT_ID) is not None and home.card(DEFAULT_ID) is not None
    dialogs.answers = [True]
    card(home, DEFAULT_ID).delete_action.trigger()
    assert cycles.state(DEFAULT_ID) is None
    assert home.cards() == [] and not home.cycles_section.isHidden()
    assert not home.cycles_empty.isHidden()  # the hint is back
    assert row(home, DEFAULT_ID).train_action.isVisible()  # the set stays; plan a new one
    [run] = cycles.runs(DEFAULT_ID)
    assert run.status is RunStatus.DELETED
    assert queries.cycle_summaries(store, DEFAULT_ID)[0].solved == 1  # its history is kept


def test_a_new_run_after_deleting_one(
    home: HomeView, cycles: CycleManager, dialogs: FakeDialogs, planner: Planner, clock: ManualClock
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    home.refresh()
    dialogs.answers = [True]
    card(home, DEFAULT_ID).delete_action.trigger()
    planner.plan = Plan(FixedPerDayStrategy(2, 4), today(clock))
    row(home, DEFAULT_ID).train_action.trigger()
    restarted = card(home, DEFAULT_ID)
    assert restarted.cycle_label.text() == "Cycle 1 of 4 · 0 / 3 solved"
    assert restarted.primary_button.text() == "Start"
    assert [run.status for run in cycles.runs(DEFAULT_ID)] == [
        RunStatus.DELETED,
        RunStatus.ACTIVE,
    ]


def test_a_completed_plan_leaves_the_training_cycles(
    home: HomeView, store: EventStore, cycles: CycleManager, planner: Planner, clock: ManualClock
) -> None:
    planner.plan = Plan(CustomStrategy((2,)), today(clock))
    row(home, DEFAULT_ID).train_action.trigger()
    for _ in range(3):
        solve_next(store, cycles, DEFAULT_ID)
    home.refresh()
    assert home.cards() == [] and row(home, DEFAULT_ID).train_action.isVisible()
    assert not home.cycles_empty.isHidden()
    [run] = cycles.runs(DEFAULT_ID)
    assert run.status is RunStatus.COMPLETED


def test_history_button(qtbot: QtBot, home: HomeView) -> None:
    assert home.history_button.text() == "History"
    assert home.cycles_section.isAncestorOf(home.history_button)  # beside its title (§8)
    with qtbot.waitSignal(home.history_requested):
        home.history_button.click()


def test_edit_plan_of_the_active_run(
    home: HomeView, store: EventStore, cycles: CycleManager, planner: Planner, clock: ManualClock
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    for _ in range(3):
        solve_next(store, cycles, DEFAULT_ID)
    cycles.start_cycle(DEFAULT_ID)  # cycle 2 of the halving plan (14 days)
    home.refresh()
    planner.plan = Plan(CustomStrategy((28, 3, 2)), today(clock))
    card(home, DEFAULT_ID).edit_plan_action.trigger()
    [request] = planner.requests
    assert request.editing and request.first_editable == 2
    assert request.strategy == HalvingStrategy()
    state = cycles.state(DEFAULT_ID)
    assert state is not None and state.strategy == CustomStrategy((28, 3, 2))
    assert state.length_days == 3
    edited = card(home, DEFAULT_ID)
    assert edited.day_label.text() == "Day 1 of 3"
    assert edited.cycle_label.text() == "Cycle 2 of 3 · 0 / 3 solved"
    assert edited.today_label.text() == "0 / 1 today · 1 to go"


@pytest.mark.parametrize("answer", [True, False])
def test_edit_plan_ending_with_the_complete_cycle_asks_then_completes_the_run(
    home: HomeView,
    store: EventStore,
    cycles: CycleManager,
    planner: Planner,
    dialogs: FakeDialogs,
    clock: ManualClock,
    answer: bool,
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    for _ in range(3):
        solve_next(store, cycles, DEFAULT_ID)  # cycle 1 complete, cycle 2 not started
    home.refresh()
    dialogs.answers = [answer]
    planner.plan = Plan(FixedDaysStrategy(7, 1), today(clock))
    assert home.edit_plan(card(home, DEFAULT_ID).entry) is answer
    [question] = dialogs.questions
    assert "Cycle 1 of “Default” is complete" in question
    assert dialogs.errors == []
    if answer:
        assert home.cards() == [] and row(home, DEFAULT_ID).train_action.isVisible()
        [run] = cycles.runs(DEFAULT_ID)
        assert run.status is RunStatus.COMPLETED
    else:
        assert store.events(DEFAULT_ID, types=(EventType.SCHEDULE_CHANGED,)) == []
        assert cycles.state(DEFAULT_ID) is not None


def test_edit_plan_without_changes_records_nothing(
    home: HomeView, store: EventStore, cycles: CycleManager, planner: Planner, clock: ManualClock
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    home.refresh()
    planner.plan = Plan(HalvingStrategy(), today(clock))
    card(home, DEFAULT_ID).edit_plan_action.trigger()
    assert store.events(DEFAULT_ID, types=(EventType.SCHEDULE_CHANGED,)) == []


def test_active_set_is_highlighted(
    home: HomeView,
    tmp_path: Path,
    dialogs: FakeDialogs,
    settings: SettingsStore,
    cycles: CycleManager,
) -> None:
    add_user_set(home, tmp_path, dialogs)
    cycles.start_cycle(DEFAULT_ID)
    cycles.start_cycle(USER_ID)
    settings.update(active_set_id=USER_ID)
    home.refresh()
    assert card(home, USER_ID).property("active") is True
    assert card(home, DEFAULT_ID).property("active") is False
    assert card(home, USER_ID).primary_button.hasFocus()


# --- import --------------------------------------------------------------------------------


def test_import_copies_the_file_and_adds_a_row(
    home: HomeView, tmp_path: Path, sets_dir: Path, dialogs: FakeDialogs
) -> None:
    source = add_user_set(home, tmp_path, dialogs)
    assert dialogs.errors == []
    assert (sets_dir / "mine.wpset").read_bytes() == source.read_bytes()
    assert [r.entry.set_id for r in home.rows()] == [DEFAULT_ID, USER_ID]
    assert home.cards() == []
    added = row(home, USER_ID)
    assert added.name_label.toolTip() == "2 puzzles · mine.wpset"
    assert added.remove_action.isEnabled()
    assert added.play_button.hasFocus()


def test_import_cancelled(home: HomeView, sets_dir: Path, dialogs: FakeDialogs) -> None:
    dialogs.file = None
    home.import_set()
    assert dialogs.errors == [] and list(sets_dir.iterdir()) == []


def test_import_rejects_invalid_files(
    home: HomeView, tmp_path: Path, sets_dir: Path, dialogs: FakeDialogs
) -> None:
    bad = tmp_path / "bad.wpset"
    bad.write_bytes(b"not a set")
    dialogs.file = bad
    home.import_set()
    assert len(dialogs.errors) == 1 and dialogs.errors[0].startswith("bad.wpset was not imported")
    assert list(sets_dir.iterdir()) == []
    assert len(home.rows()) == 1


def test_import_rejects_a_set_already_in_the_library(
    home: HomeView, tmp_path: Path, sets_dir: Path, dialogs: FakeDialogs
) -> None:
    add_user_set(home, tmp_path, dialogs)
    home.import_set()
    assert len(dialogs.errors) == 1 and "already in the library" in dialogs.errors[0]
    assert [p.name for p in sets_dir.iterdir()] == ["mine.wpset"]


# --- remove --------------------------------------------------------------------------------


def test_remove_trashes_the_file_and_keeps_history(
    home: HomeView,
    tmp_path: Path,
    sets_dir: Path,
    dialogs: FakeDialogs,
    trash: Trash,
    cycles: CycleManager,
) -> None:
    add_user_set(home, tmp_path, dialogs)
    cycles.start_cycle(USER_ID)
    home.refresh()
    dialogs.answers = [False]
    row(home, USER_ID).remove_action.trigger()
    assert trash.calls == [] and home.card(USER_ID) is not None
    dialogs.answers = [True]
    row(home, USER_ID).remove_action.trigger()
    assert "“Mine”" in dialogs.questions[-1] and "training cycle ends" in dialogs.questions[-1]
    assert trash.calls == [sets_dir / "mine.wpset"]
    assert home.card(USER_ID) is None and home.row(USER_ID) is None
    assert list(sets_dir.iterdir()) == []
    [run] = cycles.runs(USER_ID)  # the run ended with the set, and stays in the History
    assert run.status is RunStatus.SET_REMOVED
    add_user_set(home, tmp_path, dialogs)  # re-added: no active run, a new one can be planned
    assert home.card(USER_ID) is None and row(home, USER_ID).train_action.isVisible()


def test_removing_a_set_without_a_run_records_nothing(
    home: HomeView, tmp_path: Path, dialogs: FakeDialogs, store: EventStore
) -> None:
    add_user_set(home, tmp_path, dialogs)
    dialogs.answers = [True]
    row(home, USER_ID).remove_action.trigger()
    assert "training cycle" not in dialogs.questions[-1]
    assert home.row(USER_ID) is None and store.events(USER_ID) == []


def test_remove_without_a_trash_asks_to_delete(
    home: HomeView, tmp_path: Path, sets_dir: Path, dialogs: FakeDialogs, trash: Trash
) -> None:
    add_user_set(home, tmp_path, dialogs)
    trash.works = False
    dialogs.answers = [True, False]
    row(home, USER_ID).remove_action.trigger()
    assert "could not be moved to the trash" in dialogs.questions[-1]
    assert (sets_dir / "mine.wpset").exists() and home.row(USER_ID) is not None
    dialogs.answers = [True, True]
    row(home, USER_ID).remove_action.trigger()
    assert not (sets_dir / "mine.wpset").exists() and home.row(USER_ID) is None


def test_problem_files_are_listed_and_removable(
    home: HomeView, sets_dir: Path, dialogs: FakeDialogs, trash: Trash
) -> None:
    (sets_dir / "broken.wpset").write_bytes(b"junk")
    (sets_dir / "copy.wpset").write_bytes(wpset(DEFAULT_ID, "Default", 3))
    home.refresh()
    rows = home.problem_rows()
    assert [row.name_label.text() for row in rows] == ["broken.wpset", "copy.wpset"]
    assert "bundled set" in rows[1].message_label.text()
    assert home.problems_caption.isVisible()
    dialogs.answers = [True]
    rows[0].remove_button.click()
    assert trash.calls == [sets_dir / "broken.wpset"]
    assert [row.name_label.text() for row in home.problem_rows()] == ["copy.wpset"]


def test_files_dropped_into_the_folder_appear(qtbot: QtBot, home: HomeView, sets_dir: Path) -> None:
    (sets_dir / "dropped.wpset").write_bytes(wpset(USER_ID, "Dropped"))
    qtbot.waitUntil(lambda: home.row(USER_ID) is not None, timeout=5000)
    (sets_dir / "dropped.wpset").unlink()
    qtbot.waitUntil(lambda: home.row(USER_ID) is None, timeout=5000)


def test_a_hidden_screen_reads_a_changed_folder_when_shown(
    qtbot: QtBot, home: HomeView, tmp_path: Path, sets_dir: Path
) -> None:
    home.hide()
    (sets_dir / "dropped.wpset").write_bytes(wpset(uuid.uuid4(), "Dropped", 2))
    qtbot.wait(RESCAN_DELAY_MS * 3)
    assert not any(r.entry.name == "Dropped" for r in home.rows())  # nothing read while hidden
    home.show()
    assert any(r.entry.name == "Dropped" for r in home.rows())


def test_about_in_the_card_and_row_menus(
    qtbot: QtBot,
    library: SetLibrary,
    store: EventStore,
    cycles: CycleManager,
    settings: SettingsStore,
    planner: Planner,
) -> None:
    """§8: both menus end with "About" (after a separator), showing the set's About."""
    shown: list[object] = []
    view = HomeView(
        library,
        lambda puzzle_set: Trainer(store, cycles, puzzle_set),
        settings,
        plan=planner,
        show_info=shown.append,
    )
    qtbot.addWidget(view)
    view.refresh()  # registers the set
    cycles.start_cycle(DEFAULT_ID)
    view.refresh()
    menu = row(view, DEFAULT_ID).menu
    assert [action.text() for action in menu.actions()][-2:] == ["", "About"]
    assert menu.actions()[-2].isSeparator()
    row(view, DEFAULT_ID).about_action.trigger()
    card(view, DEFAULT_ID).about_action.trigger()
    assert len(shown) == 2 and shown[0] == shown[1]
    info = shown[0]
    assert isinstance(info, SetInfo)
    assert info.name == "Default" and info.technical.bundled
    assert info.technical.size == len(wpset(DEFAULT_ID, "Default", 3))
    assert info.technical.first_seen_ms == store.first_seen_ms(DEFAULT_ID)
    view.close()


# --- Correct mistakes (§7.5, §8) ----------------------------------------------------------------


def mistakes_home(
    qtbot: QtBot,
    library: SetLibrary,
    store: EventStore,
    settings: SettingsStore,
    dialogs: FakeDialogs,
    reads: list[int] | None = None,
    shown: list[object] | None = None,
) -> HomeView:
    """A home screen counting the store's mistakes; each read of the counts appends to `reads`."""

    def mistake_counts(sizes: Mapping[uuid.UUID, int]) -> Mapping[uuid.UUID, int]:
        if reads is not None:
            reads.append(len(sizes))
        return counts(store.mistakes(), sizes)

    view = HomeView(
        library,
        lambda puzzle_set: Trainer(store, CycleManager(store), puzzle_set),
        settings,
        dialogs=dialogs,
        show_info=(shown if shown is not None else []).append,
        mistake_counts=mistake_counts,
        rated_mistakes=lambda: 4,
        clear_mistakes=store.clear_mistakes,
    )
    qtbot.addWidget(view)
    view.refresh()
    return view


def test_correct_mistakes_leads_the_row_menu_with_its_count(
    qtbot: QtBot,
    library: SetLibrary,
    store: EventStore,
    settings: SettingsStore,
    dialogs: FakeDialogs,
    tmp_path: Path,
) -> None:
    reads: list[int] = []
    view = mistakes_home(qtbot, library, store, settings, dialogs, reads)
    add_user_set(view, tmp_path, dialogs)
    reads.clear()
    for index in (0, 2, 9):  # 9 is outside the set: not counted
        store.record_mistake(MistakeKind.MISSED, DEFAULT_ID, index, MistakeMode.TRAINING)
    view.refresh()
    assert reads == [2]  # one read for every set
    menu = row(view, DEFAULT_ID).menu
    texts = [action.text() for action in menu.actions()]
    assert texts[:3] == ["Correct mistakes (2)", "", "Plan training cycle…"]
    assert menu.actions()[1].isSeparator()
    assert row(view, USER_ID).correct_action.text() == "Correct mistakes"  # none: no count
    entry = row(view, DEFAULT_ID).entry
    with qtbot.waitSignal(view.correct_requested) as requested:
        row(view, DEFAULT_ID).correct_action.trigger()
    assert requested.args == [entry]
    view.close()


def test_the_rated_row_asks_to_correct_through_the_home_screen(
    qtbot: QtBot,
    library: SetLibrary,
    store: EventStore,
    settings: SettingsStore,
    dialogs: FakeDialogs,
) -> None:
    view = mistakes_home(qtbot, library, store, settings, dialogs)
    assert view.rated.correct_hint.text() == "4 to correct"
    with qtbot.waitSignal(view.rated_correct_requested):
        view.rated.correct_button.click()
    view.close()


def test_the_about_shows_and_clears_the_sets_mistakes(
    qtbot: QtBot,
    library: SetLibrary,
    store: EventStore,
    settings: SettingsStore,
    dialogs: FakeDialogs,
) -> None:
    shown: list[object] = []
    view = mistakes_home(qtbot, library, store, settings, dialogs, shown=shown)
    other = uuid.UUID("07e70000-0000-4000-8000-000000000000")
    store.record_mistake(MistakeKind.MISSED, DEFAULT_ID, 1, MistakeMode.FREE_PLAY)
    store.record_mistake(MistakeKind.MISSED, other, 1, MistakeMode.FREE_PLAY)
    view.refresh()
    row(view, DEFAULT_ID).about_action.trigger()
    info = shown[-1]
    assert isinstance(info, SetInfo) and info.mistakes is not None
    assert info.mistakes.to_correct == 1 and info.mistakes.clear is not None
    assert info.mistakes.clear()
    assert row(view, DEFAULT_ID).correct_action.text() == "Correct mistakes"
    assert counts(store.mistakes(), {DEFAULT_ID: 3, other: 3}) == {DEFAULT_ID: 0, other: 1}
    assert dialogs.errors == []
    view.close()


def test_a_clear_that_fails_is_reported(
    qtbot: QtBot,
    library: SetLibrary,
    store: EventStore,
    settings: SettingsStore,
    dialogs: FakeDialogs,
) -> None:
    def broken(_set_id: uuid.UUID) -> None:
        raise StorageError("disk full")

    view = HomeView(
        library,
        lambda puzzle_set: Trainer(store, CycleManager(store), puzzle_set),
        settings,
        dialogs=dialogs,
        clear_mistakes=broken,
    )
    qtbot.addWidget(view)
    view.refresh()
    assert not view.clear_mistakes(row(view, DEFAULT_ID).entry)
    assert dialogs.errors == ["Your mistakes could not be cleared:\n\ndisk full"]
    view.close()


def test_without_a_mistakes_source_the_counts_are_zero(home: HomeView) -> None:
    assert row(home, DEFAULT_ID).correct_action.text() == "Correct mistakes"
    assert home.rated.correct_hint.text() == ""

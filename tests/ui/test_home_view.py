import shutil
import uuid
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import chess
import pytest
from pytestqt.qtbot import QtBot

from chess_trainer.clock import ManualClock
from chess_trainer.scheduling import (
    CustomStrategy,
    CycleManager,
    FixedDaysStrategy,
    FixedPerDayStrategy,
    HalvingStrategy,
    Plan,
)
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, dumps, normalize_board
from chess_trainer.settings import SettingsStore
from chess_trainer.solving import Trainer, Verdict
from chess_trainer.storage import EventStore, EventType, SetEntry, SetLibrary
from chess_trainer.ui.home_view import RESCAN_DELAY_MS, HomeView, SetCard
from chess_trainer.ui.plan_dialog import PlanRequest

DEFAULT_ID = uuid.UUID("de4a0175-0000-4000-8000-000000000000")
USER_ID = uuid.UUID("05e70001-0000-4000-8000-000000000001")

PUZZLE = Puzzle(
    normalize_board(chess.Board()), chess.Move.from_uci("e2e4"), (chess.Move.from_uci("e7e5"),)
)


def wpset(set_id: uuid.UUID, name: str, count: int = 2) -> bytes:
    return dumps(PuzzleSet(set_id, name, ("All",), (Section("All", 0, count),), (PUZZLE,) * count))


class FakeDialogs:
    def __init__(self) -> None:
        self.file: Path | None = None
        self.answers: list[bool] = []
        self.questions: list[str] = []
        self.errors: list[str] = []

    def choose_set_file(self) -> Path | None:
        return self.file

    def confirm(self, title: str, text: str, action: str) -> bool:
        self.questions.append(text)
        return self.answers.pop(0)

    def error(self, title: str, text: str) -> None:
        self.errors.append(text)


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
    return SetLibrary(sets_dir, store, bundled=lambda: wpset(DEFAULT_ID, "Default", 3))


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
    [only] = home.cards()
    assert only.entry.bundled
    assert only.name_label.text() == "Default"
    assert only.meta_label.text() == "3 puzzles · Built-in set"
    assert only.cycle_label.text() == "Not started yet"
    assert only.day_label.text() == "Plan your cycles to begin"
    assert only.today_label.isHidden() and only.today_bar.isHidden()
    assert only.primary_button.text() == "Plan cycles…"
    assert not only.remove_action.isEnabled()
    assert not only.new_cycle_action.isVisible() and not only.restart_action.isVisible()
    assert not only.edit_plan_action.isVisible()
    assert only.property("active") is True
    assert home.problem_rows() == [] and home.problems_caption.isHidden()


def test_starting_plans_the_run_and_stays_home(
    qtbot: QtBot, home: HomeView, cycles: CycleManager, planner: Planner, clock: ManualClock
) -> None:
    opened: list[SetEntry] = []
    home.open_requested.connect(opened.append)
    planner.plan = Plan(FixedDaysStrategy(14, 3), today(clock))
    card(home, DEFAULT_ID).primary_button.click()
    [request] = planner.requests
    assert (request.set_name, request.puzzle_count, request.today) == ("Default", 3, today(clock))
    assert request.strategy == HalvingStrategy() and not request.editing
    assert opened == []  # never straight into puzzles (§8)
    state = cycles.state(DEFAULT_ID)
    assert state is not None and state.program_cycle == 1
    assert state.strategy == FixedDaysStrategy(14, 3)
    ready = card(home, DEFAULT_ID)
    assert ready.cycle_label.text() == "Cycle 1 of 3 · 0 / 3 solved"
    assert ready.day_label.text() == "Day 1 of 14"
    assert ready.primary_button.text() == "Start"
    assert ready.edit_plan_action.isVisible() and ready.restart_action.isVisible()
    with qtbot.waitSignal(home.open_requested) as signal:
        ready.primary_button.click()
    assert signal.args[0].set_id == DEFAULT_ID
    assert len(planner.requests) == 1  # Start opens the set; no second plan


def test_cancelled_plan_starts_nothing(
    home: HomeView, cycles: CycleManager, planner: Planner
) -> None:
    planner.plan = None
    card(home, DEFAULT_ID).primary_button.click()
    assert cycles.state(DEFAULT_ID) is None
    assert card(home, DEFAULT_ID).primary_button.text() == "Plan cycles…"


def test_planned_start_in_the_future(
    qtbot: QtBot, home: HomeView, cycles: CycleManager, planner: Planner, clock: ManualClock
) -> None:
    planner.plan = Plan(HalvingStrategy(), today(clock) + timedelta(days=3))
    card(home, DEFAULT_ID).primary_button.click()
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
    button = card(home, DEFAULT_ID).stats_button
    assert not button.isEnabled()  # nothing to show before cycle 1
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
    assert current.new_cycle_action.isVisible() and current.restart_action.isVisible()
    with qtbot.waitSignal(home.open_requested):
        current.primary_button.click()
    state = cycles.state(DEFAULT_ID)
    assert state is not None and state.cycle == 1  # continuing starts nothing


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
    qtbot: QtBot, home: HomeView, store: EventStore, cycles: CycleManager
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    for _ in range(3):
        solve_next(store, cycles, DEFAULT_ID)
    home.refresh()
    done = card(home, DEFAULT_ID)
    assert done.day_label.text() == "Cycle 1 complete"
    assert done.today_label.isHidden()
    assert done.primary_button.text() == "Start cycle 2"
    assert not done.new_cycle_action.isVisible()
    with qtbot.waitSignal(home.open_requested):
        done.primary_button.click()
    state = cycles.state(DEFAULT_ID)
    assert state is not None and (state.cycle, state.program_cycle) == (2, 2)


def test_abandon_needs_confirmation(
    qtbot: QtBot, home: HomeView, cycles: CycleManager, dialogs: FakeDialogs
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    home.refresh()
    dialogs.answers = [False]
    card(home, DEFAULT_ID).new_cycle_action.trigger()
    assert "3 unsolved puzzles" in dialogs.questions[-1]
    assert "start cycle 2" in dialogs.questions[-1]
    state = cycles.state(DEFAULT_ID)
    assert state is not None and state.cycle == 1
    dialogs.answers = [True]
    with qtbot.waitSignal(home.open_requested):
        card(home, DEFAULT_ID).new_cycle_action.trigger()
    state = cycles.state(DEFAULT_ID)
    assert state is not None and (state.cycle, state.program_cycle) == (2, 2)


def test_restart_archives_the_run_and_plans_a_new_one(
    home: HomeView,
    store: EventStore,
    cycles: CycleManager,
    dialogs: FakeDialogs,
    planner: Planner,
    clock: ManualClock,
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    solve_next(store, cycles, DEFAULT_ID)
    cycles.start_cycle(DEFAULT_ID, abandon=True)
    home.refresh()
    opened: list[SetEntry] = []
    home.open_requested.connect(opened.append)
    dialogs.answers = [True]
    planner.plan = Plan(FixedPerDayStrategy(2, 4), today(clock))
    card(home, DEFAULT_ID).restart_action.trigger()
    assert "archived" in dialogs.questions[-1] and "previous run" in dialogs.questions[-1]
    assert opened == []
    first, second = cycles.runs(DEFAULT_ID)
    assert first.archived and first.cycles == (1, 2)
    assert not second.archived and second.cycles == (3,)
    state = cycles.state(DEFAULT_ID)
    assert state is not None and (state.cycle, state.program_cycle) == (3, 1)
    assert state.solved == 0  # the new run starts from scratch
    restarted = card(home, DEFAULT_ID)
    assert restarted.cycle_label.text() == "Cycle 1 of 4 · 0 / 3 solved"
    assert restarted.primary_button.text() == "Start"


def test_restart_needs_confirmation(
    home: HomeView, cycles: CycleManager, dialogs: FakeDialogs, planner: Planner
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    home.refresh()
    dialogs.answers = [False]
    card(home, DEFAULT_ID).restart_action.trigger()
    assert planner.requests == [] and len(cycles.runs(DEFAULT_ID)) == 1
    assert not cycles.runs(DEFAULT_ID)[0].archived


def test_restart_with_the_plan_cancelled_leaves_no_active_run(
    home: HomeView, cycles: CycleManager, dialogs: FakeDialogs, planner: Planner
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    home.refresh()
    dialogs.answers = [True]
    planner.plan = None
    card(home, DEFAULT_ID).restart_action.trigger()
    assert cycles.state(DEFAULT_ID) is None
    idle = card(home, DEFAULT_ID)
    assert idle.cycle_label.text() == "No active run"
    assert idle.primary_button.text() == "Plan cycles…"
    assert idle.stats_button.isEnabled()  # the archived run is still in the statistics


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


def test_edit_plan_without_changes_records_nothing(
    home: HomeView, store: EventStore, cycles: CycleManager, planner: Planner, clock: ManualClock
) -> None:
    cycles.start_cycle(DEFAULT_ID)
    home.refresh()
    planner.plan = Plan(HalvingStrategy(), today(clock))
    card(home, DEFAULT_ID).edit_plan_action.trigger()
    assert store.events(DEFAULT_ID, types=(EventType.SCHEDULE_CHANGED,)) == []


def test_active_set_is_highlighted(
    home: HomeView, tmp_path: Path, dialogs: FakeDialogs, settings: SettingsStore
) -> None:
    add_user_set(home, tmp_path, dialogs)
    settings.update(active_set_id=USER_ID)
    home.refresh()
    assert card(home, USER_ID).property("active") is True
    assert card(home, DEFAULT_ID).property("active") is False
    assert card(home, USER_ID).primary_button.hasFocus()


# --- import --------------------------------------------------------------------------------


def test_import_copies_the_file_and_adds_a_card(
    home: HomeView, tmp_path: Path, sets_dir: Path, dialogs: FakeDialogs
) -> None:
    source = add_user_set(home, tmp_path, dialogs)
    assert dialogs.errors == []
    assert (sets_dir / "mine.wpset").read_bytes() == source.read_bytes()
    assert [c.entry.set_id for c in home.cards()] == [DEFAULT_ID, USER_ID]
    added = card(home, USER_ID)
    assert added.meta_label.text() == "2 puzzles · mine.wpset"
    assert added.remove_action.isEnabled()
    assert added.primary_button.hasFocus()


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
    assert len(home.cards()) == 1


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
    dialogs.answers = [False]
    card(home, USER_ID).remove_action.trigger()
    assert trash.calls == [] and home.card(USER_ID) is not None
    dialogs.answers = [True]
    card(home, USER_ID).remove_action.trigger()
    assert "“Mine”" in dialogs.questions[-1]
    assert trash.calls == [sets_dir / "mine.wpset"]
    assert home.card(USER_ID) is None and list(sets_dir.iterdir()) == []
    add_user_set(home, tmp_path, dialogs)  # re-adding restores progress
    assert card(home, USER_ID).cycle_label.text().startswith("Cycle 1")


def test_remove_without_a_trash_asks_to_delete(
    home: HomeView, tmp_path: Path, sets_dir: Path, dialogs: FakeDialogs, trash: Trash
) -> None:
    add_user_set(home, tmp_path, dialogs)
    trash.works = False
    dialogs.answers = [True, False]
    card(home, USER_ID).remove_action.trigger()
    assert "could not be moved to the trash" in dialogs.questions[-1]
    assert (sets_dir / "mine.wpset").exists() and home.card(USER_ID) is not None
    dialogs.answers = [True, True]
    card(home, USER_ID).remove_action.trigger()
    assert not (sets_dir / "mine.wpset").exists() and home.card(USER_ID) is None


def test_problem_files_are_listed_and_removable(
    home: HomeView, sets_dir: Path, dialogs: FakeDialogs, trash: Trash
) -> None:
    (sets_dir / "broken.wpset").write_bytes(b"junk")
    (sets_dir / "copy.wpset").write_bytes(wpset(DEFAULT_ID, "Default", 3))
    home.refresh()
    rows = home.problem_rows()
    assert [row.name_label.text() for row in rows] == ["broken.wpset", "copy.wpset"]
    assert "bundled default set" in rows[1].message_label.text()
    assert home.problems_caption.isVisible()
    dialogs.answers = [True]
    rows[0].remove_button.click()
    assert trash.calls == [sets_dir / "broken.wpset"]
    assert [row.name_label.text() for row in home.problem_rows()] == ["copy.wpset"]


def test_files_dropped_into_the_folder_appear(qtbot: QtBot, home: HomeView, sets_dir: Path) -> None:
    (sets_dir / "dropped.wpset").write_bytes(wpset(USER_ID, "Dropped"))
    qtbot.waitUntil(lambda: home.card(USER_ID) is not None, timeout=5000)
    (sets_dir / "dropped.wpset").unlink()
    qtbot.waitUntil(lambda: home.card(USER_ID) is None, timeout=5000)


def test_a_hidden_screen_reads_a_changed_folder_when_shown(
    qtbot: QtBot, home: HomeView, tmp_path: Path, sets_dir: Path
) -> None:
    home.hide()
    (sets_dir / "dropped.wpset").write_bytes(wpset(uuid.uuid4(), "Dropped", 2))
    qtbot.wait(RESCAN_DELAY_MS * 3)
    assert not any(c.entry.name == "Dropped" for c in home.cards())  # nothing read while hidden
    home.show()
    assert any(c.entry.name == "Dropped" for c in home.cards())

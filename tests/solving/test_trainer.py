import dataclasses
import uuid

import pytest

from chess_trainer import chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.scheduling import (
    CustomStrategy,
    CycleInProgressError,
    CycleManager,
    Plan,
    RunStatus,
)
from chess_trainer.setfile import PuzzleSet
from chess_trainer.solving import PuzzleSolver, SolvePhase, Trainer, Verdict
from chess_trainer.stats import Streak
from chess_trainer.storage import (
    Event,
    EventRejectedError,
    EventStore,
    EventType,
    MistakeKind,
    MistakeMode,
    NoCycleError,
)


def solve(solver: PuzzleSolver) -> None:
    """Play the solver's puzzle through its solution line."""
    solver.mark_shown()
    for ply, move in enumerate(solver.puzzle.solution):
        if ply % 2:
            assert solver.play_opponent_reply() == move
        else:
            assert solver.try_move(move) is not Verdict.WRONG


def test_nothing_to_solve_before_a_cycle(trainer: Trainer) -> None:
    status = trainer.status()
    assert status.cycle is None and status.quota is None
    assert status.needs_plan and not status.can_start_cycle and not status.has_history
    assert trainer.next_solver() is None


def test_puzzles_come_in_set_order(trainer: Trainer) -> None:
    trainer.start_cycle()
    solver = trainer.next_solver()
    assert solver is not None and solver.puzzle_index == 0
    assert trainer.next_solver() is not None  # unsolved: offered again
    solve(solver)
    following = trainer.next_solver()
    assert following is not None and following.puzzle_index == 1
    assert following.user_side == chesscore.WHITE


def test_unfinished_presentation_is_offered_again(trainer: Trainer) -> None:
    trainer.start_cycle()
    solver = trainer.next_solver()
    assert solver is not None
    solver.mark_shown()
    solver.try_move(chesscore.Move.from_uci("a7a6"))
    again = trainer.next_solver()
    assert again is not None and again.puzzle_index == 0
    assert again.board().fen() == chesscore.STARTING_FEN  # afresh from the pre-setup position


def test_one_missed_row_per_presentation_with_a_mistake(
    trainer: Trainer, store: EventStore
) -> None:
    trainer.start_cycle()
    solver = trainer.next_solver()
    assert solver is not None
    solver.mark_shown()
    solver.try_move(chesscore.Move.from_uci("a7a6"))
    solver.hint()
    solver.try_move(chesscore.Move.from_uci("h7h6"))
    assert [(m.kind, m.puzzle_index, m.mode) for m in store.mistakes()] == [
        (MistakeKind.MISSED, 0, MistakeMode.TRAINING)
    ]
    again = trainer.next_solver()  # presented afresh: a new attempt at the puzzle
    assert again is not None
    again.mark_shown()
    again.hint()
    again.hint()
    assert again.try_move(chesscore.Move.from_uci("d7d5")) is Verdict.CORRECT
    assert len(store.mistakes()) == 2
    third = trainer.next_solver()
    assert third is not None and third.puzzle_index == 0
    solve(third)  # no mistake, no row
    assert [m.puzzle_index for m in store.mistakes()] == [0, 0]
    moves = store.events(trainer.set_id, types=(EventType.MOVE_ATTEMPTED,))
    assert sum(not e.correct for e in moves) == 5  # every mistake is still an event


def test_status_tracks_daily_progress(trainer: Trainer) -> None:
    trainer.start_cycle()
    status = trainer.status()
    assert status.quota is not None and status.quota.quota == 1  # 3 puzzles over 28 days
    assert not status.can_start_cycle
    for _ in range(2):  # solving beyond the quota is allowed
        solver = trainer.next_solver()
        assert solver is not None
        solve(solver)
    quota = trainer.status().quota
    assert quota is not None
    assert (quota.solved_today, quota.quota, quota.met) == (2, 1, True)


def test_complete_cycle_offers_the_next(trainer: Trainer) -> None:
    trainer.start_cycle()
    with pytest.raises(CycleInProgressError):
        trainer.start_cycle()
    while (solver := trainer.next_solver()) is not None:
        solve(solver)
    status = trainer.status()
    assert status.cycle is not None and status.cycle.complete
    assert status.can_start_cycle
    assert trainer.start_cycle().cycle == 2
    restarted = trainer.next_solver()
    assert restarted is not None and restarted.puzzle_index == 0


def test_the_run_ends_with_its_last_planned_cycle(trainer: Trainer) -> None:
    trainer.start_run(Plan(CustomStrategy((2, 1)), trainer.status_day()))
    for _ in range(3):
        solve_next(trainer)
    status = trainer.status()
    assert status.can_start_cycle and not status.finished
    trainer.start_cycle()
    for _ in range(3):
        solve_next(trainer)
    status = trainer.status()
    assert status.cycle is None and status.quota is None
    assert status.finished and status.has_history and not status.can_start_cycle
    assert trainer.next_solver() is None and trainer.check_daily_goal() is None
    assert [run.status for run in trainer.runs()] == [RunStatus.COMPLETED]


def test_cycle_day_counts_local_days(trainer: Trainer, clock: ManualClock) -> None:
    assert trainer.status().cycle_day is None
    trainer.start_cycle()
    assert trainer.status().cycle_day == 1
    clock.advance(hours=15)  # 03:00 the next morning still counts as day 1 (rollover 4)
    assert trainer.status().cycle_day == 1
    clock.advance(hours=2)
    assert trainer.status().cycle_day == 2
    clock.advance(days=30)  # past the 28-day deadline
    assert trainer.status().cycle_day == 32


def test_locate(trainer: Trainer) -> None:
    location = trainer.locate(2)
    assert (location.index, location.count, location.index_in_section) == (2, 3, 0)
    assert (location.section.label, location.tier) == ("Hard 1", "Hard")
    assert trainer.locate(1).section.label == "Easy 1"


def test_streak_follows_the_solves(trainer: Trainer) -> None:
    assert trainer.streak() == Streak()
    trainer.start_cycle()
    solve_next(trainer)
    assert trainer.streak() == Streak(1, 1, 0)
    solve_next(trainer, wrong_first=True)
    assert trainer.streak() == Streak(0, 1, 1)
    solve_next(trainer)
    assert trainer.streak() == Streak(1, 1, 1)


# --- daily goal (§8): once per local day per set --------------------------------------------


def solve_next(trainer: Trainer, *, wrong_first: bool = False) -> None:
    solver = trainer.next_solver()
    assert solver is not None
    if wrong_first:
        solver.mark_shown()
        assert solver.try_move(chesscore.Move.from_uci("a2a3")) is Verdict.WRONG
    solve_rest(solver)


def solve_rest(solver: PuzzleSolver) -> None:
    if solver.phase is SolvePhase.AWAITING_SETUP:
        solver.mark_shown()
    for ply, move in enumerate(solver.puzzle.solution):
        if ply % 2:
            solver.play_opponent_reply()
        else:
            solver.try_move(move)


def goal_events(store: EventStore, trainer: Trainer) -> list[Event]:
    return store.events(trainer.set_id, types=(EventType.GOAL_REACHED,))


def test_no_goal_without_a_cycle(trainer: Trainer) -> None:
    assert trainer.check_daily_goal() is None
    assert not trainer.goal_reached_today()


def test_goal_is_reported_once_when_the_quota_is_met(
    trainer: Trainer, store: EventStore, clock: ManualClock
) -> None:
    trainer.start_cycle()  # quota 1 a day
    assert trainer.check_daily_goal() is None  # not met yet
    solver = trainer.next_solver()
    assert solver is not None
    solver.mark_shown()
    clock.advance(seconds=42)
    solve_rest(solver)
    goal = trainer.check_daily_goal()
    assert goal is not None
    assert (goal.quota, goal.solved, goal.first_try, goal.accuracy) == (1, 1, 1, 1.0)
    assert goal.solve_time_ms == 42_000
    assert goal.status.cycle is not None and goal.status.cycle.solved == 1
    assert goal.day == clock.now().local_day(4)
    [event] = goal_events(store, trainer)
    assert event.data == {"quota": 1, "solved_today": 1} and event.cycle == 1

    assert trainer.goal_reached_today()
    assert trainer.check_daily_goal() is None  # asked again right away
    solve_next(trainer)  # an extra puzzle the same day
    assert trainer.check_daily_goal() is None
    assert len(goal_events(store, trainer)) == 1


def test_goal_is_reported_again_the_next_local_day(
    trainer: Trainer, store: EventStore, clock: ManualClock
) -> None:
    trainer.start_cycle()
    solve_next(trainer)
    assert trainer.check_daily_goal() is not None
    clock.advance(hours=14)  # 02:00 the next morning: still the same day (rollover 04:00)
    assert trainer.goal_reached_today()
    clock.advance(hours=2)  # 04:00: a new local day with a new quota
    assert not trainer.goal_reached_today()
    assert trainer.check_daily_goal() is None  # today's quota is not met yet
    solve_next(trainer, wrong_first=True)
    goal = trainer.check_daily_goal()
    assert goal is not None and (goal.solved, goal.first_try, goal.accuracy) == (1, 0, 0.0)
    assert len(goal_events(store, trainer)) == 2


def test_goal_is_per_set(trainer: Trainer, store: EventStore, puzzle_set: PuzzleSet) -> None:
    other_set = dataclasses.replace(puzzle_set, set_id=uuid.UUID(int=99), name="Other")
    store.register_set(other_set.set_id, bytes(32), other_set.name, len(other_set.puzzles))
    other = Trainer(store, CycleManager(store), other_set)
    for each in (trainer, other):
        each.start_cycle()
        solve_next(each)
    assert trainer.check_daily_goal() is not None
    assert other.check_daily_goal() is not None  # not affected by the first set's goal
    assert trainer.check_daily_goal() is None and other.check_daily_goal() is None


def test_goal_is_once_per_day_across_cycles_and_restarts(
    trainer: Trainer, store: EventStore, puzzle_set: PuzzleSet
) -> None:
    trainer.start_cycle()
    solve_next(trainer)
    assert trainer.check_daily_goal() is not None
    CycleManager(store).start_cycle(trainer.set_id, abandon=True)  # a new cycle the same day
    solve_next(trainer)
    assert trainer.check_daily_goal() is None
    restarted = Trainer(store, CycleManager(store), puzzle_set)  # the app was restarted
    assert restarted.goal_reached_today() and restarted.check_daily_goal() is None


def test_goal_day_follows_the_rollover_hour(
    store: EventStore, puzzle_set: PuzzleSet, clock: ManualClock
) -> None:
    store.register_set(puzzle_set.set_id, bytes(32), puzzle_set.name, len(puzzle_set.puzzles))
    cycles = CycleManager(store, rollover_hour=4)
    trainer = Trainer(store, cycles, puzzle_set)
    trainer.start_cycle()
    solve_next(trainer)
    assert trainer.check_daily_goal() is not None
    clock.advance(hours=13)  # 01:00 next day
    assert trainer.goal_reached_today()
    cycles.rollover_hour = 0  # midnight rollover: 01:00 is already a new day
    assert not trainer.goal_reached_today()


def test_record_goal_reached_validates(store: EventStore, trainer: Trainer) -> None:
    with pytest.raises(NoCycleError):
        store.record_goal_reached(trainer.set_id, 1, 1)
    trainer.start_cycle()
    for quota, solved in ((-1, 0), (1, True), (1.5, 1)):
        with pytest.raises(EventRejectedError):
            store.record_goal_reached(trainer.set_id, quota, solved)  # type: ignore[arg-type]

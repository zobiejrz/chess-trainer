"""Attempt accuracy, the learned score and the aggregates (SPEC §12.12): pure maths."""

import dataclasses

import pytest

from chess_puzzle_trainer.endgames import (
    LEARNED_ALPHA,
    Attempt,
    EndgameAggregate,
    Role,
    apply_attempt,
    attempt_accuracy,
    learned_score,
)


def attempt(
    *,
    completed: bool = True,
    correct: int = 5,
    attempted: int = 5,
    h1: int = 0,
    h2: int = 0,
    ms: int = 20_000,
    featured: str | None = None,
) -> Attempt:
    return Attempt(completed, correct, attempted, h1, h2, ms, featured)


FRESH = EndgameAggregate("e_kpvk", Role.ATTACK)


# --- attempt accuracy ----------------------------------------------------------------------------


def test_a_perfect_attempt_without_hints_is_exactly_one() -> None:
    assert attempt_accuracy(7, 7, 0, 0) == 1.0
    assert attempt(correct=3, attempted=3).accuracy == 1.0


@pytest.mark.parametrize(
    ("correct", "attempted", "h1", "h2", "expected"),
    [
        (4, 5, 0, 0, 4 / 5),  # a retry: the wrong move counts as attempted
        (5, 5, 1, 0, 5 / 5.5),  # a level-1 hint costs half a move
        (5, 5, 0, 1, 5 / 6),  # a level-2 hint costs a whole move
        (5, 5, 2, 0, 5 / 6),  # two level-1 hints cost as much as one level-2
        (5, 5, 3, 2, 5 / 8.5),
        (4, 6, 1, 1, 4 / 7.5),  # mistakes and hints together
        (0, 3, 0, 0, 0.0),  # all moves wrong
    ],
)
def test_attempt_accuracy_is_correct_over_attempted_plus_the_hint_penalties(
    correct: int, attempted: int, h1: int, h2: int, expected: float
) -> None:
    assert attempt_accuracy(correct, attempted, h1, h2) == pytest.approx(expected)


def test_hint_penalties_are_half_a_move_and_a_whole_move() -> None:
    base = attempt_accuracy(8, 8, 0, 0)
    one = attempt_accuracy(8, 8, 1, 0)
    two = attempt_accuracy(8, 8, 0, 1)
    assert base == 1.0 and 1 / one == pytest.approx(1 / base + 0.5 / 8)
    assert 1 / two == pytest.approx(1 / base + 1 / 8)
    assert two < one < base  # a level-2 hint costs more than a level-1 hint


def test_hints_make_a_perfect_attempt_imperfect() -> None:
    assert attempt_accuracy(5, 5, 1, 0) < 1.0
    assert attempt_accuracy(5, 5, 0, 1) < 1.0


def test_an_attempt_with_nothing_to_divide_by_has_accuracy_zero() -> None:
    assert attempt_accuracy(0, 0, 0, 0) == 0.0  # resigned at once
    assert attempt_accuracy(0, 0, 1, 0) == 0.0  # a hint, no move


def test_time_plays_no_part() -> None:
    assert attempt(ms=1).accuracy == attempt(ms=10**9).accuracy


@pytest.mark.parametrize("counts", [(-1, 3, 0, 0), (4, 3, 0, 0), (1, 1, -1, 0), (1, 1, 0, -1)])
def test_inconsistent_counts_are_refused(counts: tuple[int, int, int, int]) -> None:
    with pytest.raises(ValueError):
        attempt_accuracy(*counts)


# --- the learned score ---------------------------------------------------------------------------


def test_the_first_attempt_initialises_the_score() -> None:
    assert learned_score(None, 0.6) == 0.6
    assert learned_score(None, 0.0) == 0.0
    assert learned_score(None, 1.0) == 1.0


def test_later_attempts_are_an_exponentially_weighted_average() -> None:
    assert LEARNED_ALPHA == 0.3
    assert learned_score(0.6, 1.0) == pytest.approx(0.6 + 0.3 * 0.4)
    assert learned_score(0.8, 0.2) == pytest.approx(0.8 * 0.7 + 0.2 * 0.3)
    score = learned_score(None, 0.5)
    for accuracy in (0.9, 0.7, 1.0):
        previous, score = score, learned_score(score, accuracy)
        assert score == pytest.approx(previous * (1 - LEARNED_ALPHA) + accuracy * LEARNED_ALPHA)


def test_all_perfect_attempts_without_hints_give_exactly_100_percent() -> None:
    score: float | None = None
    for _ in range(200):
        score = learned_score(score, attempt_accuracy(6, 6, 0, 0))
        assert score == 1.0  # exactly, not "within rounding"


def test_a_score_that_is_not_perfect_never_reaches_one_by_rounding_up() -> None:
    score = learned_score(None, 0.5)
    for _ in range(20):
        score = learned_score(score, 1.0)
        assert score < 1.0


def test_the_alpha_is_a_parameter() -> None:
    assert learned_score(0.5, 1.0, alpha=1.0) == 1.0  # only the latest counts
    assert learned_score(0.5, 1.0, alpha=0.0) == 0.5  # only the history counts


# --- the aggregate -------------------------------------------------------------------------------


def test_the_first_attempt_sets_the_counts_and_the_score() -> None:
    result = apply_attempt(FRESH, attempt(correct=4, attempted=5, ms=30_000), 1_000, 7_200)
    assert (result.attempts, result.completed, result.failed) == (1, 1, 0)
    assert (result.total_ms, result.best_ms) == (30_000, 30_000)
    assert (result.correct_moves, result.attempted_moves) == (4, 5)
    assert result.learned == pytest.approx(0.8)  # initialised from the first attempt
    assert (result.last_practiced_ms, result.last_utc_offset_s) == (1_000, 7_200)


def test_a_failed_attempt_counts_with_its_accuracy_but_not_for_the_best_time() -> None:
    first = apply_attempt(FRESH, attempt(ms=40_000), 1, 0)
    failed = apply_attempt(first, attempt(completed=False, correct=2, attempted=4, ms=5_000), 2, 0)
    assert (failed.attempts, failed.completed, failed.failed) == (2, 1, 1)
    assert failed.best_ms == 40_000  # the quick failure is not a best time
    assert failed.total_ms == 45_000  # but its time is in the total
    assert failed.learned == pytest.approx(learned_score(1.0, 0.5))  # its accuracy counts


def test_a_failure_first_gives_no_best_time() -> None:
    result = apply_attempt(FRESH, attempt(completed=False, correct=0, attempted=0, ms=3_000), 1, 0)
    assert result.best_ms is None and result.failed == 1 and result.learned == 0.0


def test_the_best_time_only_improves() -> None:
    result = apply_attempt(FRESH, attempt(ms=30_000), 1, 0)
    result = apply_attempt(result, attempt(ms=45_000), 2, 0)
    assert result.best_ms == 30_000
    result = apply_attempt(result, attempt(ms=12_000), 3, 0)
    assert result.best_ms == 12_000 and result.total_ms == 87_000
    assert result.average_ms == 29_000


def test_hints_are_summed_by_level_and_lower_the_attempt_accuracy() -> None:
    result = apply_attempt(FRESH, attempt(h1=2, h2=1), 1, 0)
    result = apply_attempt(result, attempt(h1=1), 2, 0)
    assert (result.hints_level1, result.hints_level2, result.hints_used) == (3, 1, 4)
    assert result.learned == pytest.approx(
        learned_score(attempt_accuracy(5, 5, 2, 1), attempt_accuracy(5, 5, 1, 0))
    )


def test_a_featured_position_is_remembered_once_and_only_when_completed() -> None:
    result = apply_attempt(FRESH, attempt(featured="fen-a"), 1, 0)
    result = apply_attempt(result, attempt(featured="fen-a"), 2, 0)  # again: not twice
    result = apply_attempt(result, attempt(featured="fen-b"), 3, 0)
    result = apply_attempt(result, attempt(completed=False, featured="fen-c"), 4, 0)
    assert result.featured_done == ("fen-a", "fen-b")


def test_the_aggregate_accuracy_uses_the_totals_by_the_same_formula() -> None:
    result = apply_attempt(FRESH, attempt(correct=3, attempted=4, h1=1), 1, 0)
    result = apply_attempt(result, attempt(correct=5, attempted=5, h2=1), 2, 0)
    assert result.accuracy == pytest.approx(attempt_accuracy(8, 9, 1, 1))
    assert FRESH.accuracy == 0.0 and FRESH.average_ms is None


def test_apply_attempt_does_not_change_its_input() -> None:
    before = dataclasses.replace(FRESH)
    apply_attempt(FRESH, attempt(), 1, 0)
    assert before == FRESH


def test_perfect_attempts_keep_the_aggregate_at_exactly_one_but_a_hint_does_not() -> None:
    perfect = FRESH
    for i in range(10):
        perfect = apply_attempt(perfect, attempt(), i, 0)
    assert perfect.learned == 1.0
    hinted = apply_attempt(perfect, attempt(h1=1), 11, 0)
    assert hinted.learned < 1.0

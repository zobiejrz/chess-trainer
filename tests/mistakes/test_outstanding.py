"""The puzzles to correct, derived from the mistakes log (SPEC §5.4 *Mistakes*, §5.5)."""

import uuid

from chess_trainer.clock import ManualClock
from chess_trainer.mistakes import counts, to_correct
from chess_trainer.storage import EventStore, MistakeKind, MistakeMode

A = uuid.UUID("a0000000-0000-4000-8000-000000000001")
B = uuid.UUID("b0000000-0000-4000-8000-000000000002")
MISSED, CORRECTED = MistakeKind.MISSED, MistakeKind.CORRECTED


def miss(store: EventStore, set_id: uuid.UUID, index: int, mode: MistakeMode) -> None:
    store.record_mistake(MISSED, set_id, index, mode)


def correct(store: EventStore, set_id: uuid.UUID, index: int) -> None:
    store.record_mistake(CORRECTED, set_id, index, MistakeMode.CORRECT)


def test_nothing_to_correct_without_rows(store: EventStore) -> None:
    assert to_correct(store.mistakes(), A, 10) == []
    assert counts(store.mistakes(), {A: 10, B: 3}) == {A: 0, B: 0}


def test_a_perfect_correction_clears_a_puzzle_and_a_failed_one_keeps_it(
    store: EventStore,
) -> None:
    miss(store, A, 3, MistakeMode.TRAINING)
    miss(store, A, 5, MistakeMode.TRAINING)
    correct(store, A, 3)
    miss(store, A, 5, MistakeMode.CORRECT)  # failed again in Correct mistakes
    assert to_correct(store.mistakes(), A, 10) == [5]


def test_a_new_miss_anywhere_puts_it_back(store: EventStore) -> None:
    modes = (MistakeMode.TRAINING, MistakeMode.FREE_PLAY, MistakeMode.RATED, MistakeMode.PRACTICE)
    for mode in modes:
        correct(store, A, 1)
        assert to_correct(store.mistakes(), A, 10) == []
        miss(store, A, 1, mode)
        assert to_correct(store.mistakes(), A, 10) == [1], mode


def test_oldest_latest_miss_first(store: EventStore, clock: ManualClock) -> None:
    for index in (4, 2, 7):
        miss(store, A, index, MistakeMode.TRAINING)
        clock.advance(seconds=1)
    assert to_correct(store.mistakes(), A, 10) == [4, 2, 7]
    miss(store, A, 4, MistakeMode.FREE_PLAY)  # its latest miss is now the newest
    assert to_correct(store.mistakes(), A, 10) == [2, 7, 4]


def test_a_clear_of_one_set_leaves_the_others(store: EventStore) -> None:
    miss(store, A, 1, MistakeMode.TRAINING)
    miss(store, B, 2, MistakeMode.TRAINING)
    store.clear_mistakes(A)
    assert to_correct(store.mistakes(), A, 10) == []
    assert to_correct(store.mistakes(), B, 10) == [2]
    miss(store, A, 6, MistakeMode.FREE_PLAY)  # only later rows count
    assert counts(store.mistakes(), {A: 10, B: 10}) == {A: 1, B: 1}


def test_a_clear_of_every_set(store: EventStore) -> None:
    miss(store, A, 1, MistakeMode.TRAINING)
    miss(store, B, 2, MistakeMode.RATED)
    store.clear_mistakes(None)
    assert counts(store.mistakes(), {A: 10, B: 10}) == {A: 0, B: 0}
    miss(store, B, 3, MistakeMode.PRACTICE)
    store.clear_mistakes(A)  # a later clear of one set does not bring the others back
    assert counts(store.mistakes(), {A: 10, B: 10}) == {A: 0, B: 1}
    assert to_correct(store.mistakes(), B, 10) == [3]


def test_indexes_outside_the_set_are_dropped(store: EventStore) -> None:
    miss(store, A, 2, MistakeMode.TRAINING)
    miss(store, A, 9, MistakeMode.TRAINING)
    assert to_correct(store.mistakes(), A, 5) == [2]
    assert counts(store.mistakes(), {A: 5}) == {A: 1}


def test_counts_name_only_the_sets_asked_for(store: EventStore) -> None:
    miss(store, A, 0, MistakeMode.TRAINING)
    miss(store, A, 1, MistakeMode.TRAINING)
    miss(store, B, 0, MistakeMode.TRAINING)
    assert counts(store.mistakes(), {A: 3}) == {A: 2}

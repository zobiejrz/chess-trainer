"""Choosing the next rated-endgame position (SPEC §12.12; endgames DESIGN §12): modes, the window,
no repeats, the second serving, seeded choice."""

from __future__ import annotations

import dataclasses
import random
import uuid
from collections.abc import Iterable
from datetime import date
from pathlib import Path

import pytest

from chess_trainer.clock import local_day
from chess_trainer.endgames.picker import (
    REPEAT_ATTEMPTS,
    REPEAT_DAYS,
    WINDOW,
    History,
    draw_seed,
    pick,
    practice_rating,
    target_rating,
)
from chess_trainer.endgames.pool import ORIENTATIONS, Pool, encode_pool, read_pool
from chess_trainer.storage.endgame_attempts import EndgameAttempt, Mode, Outcome, Reason, Target

SMALL_POOL = Path(__file__).resolve().parents[1] / "data" / "endgame_pool" / "small.wpend"
DAY_MS = 86_400_000
T0 = 1_793_836_800_000  # 2026-11-05 00:00 UTC
TODAY = local_day(T0, 0)


@pytest.fixture(scope="module")
def pool() -> Pool:
    return read_pool(SMALL_POOL)


def sparse(ratings: Iterable[int]) -> Pool:
    """A pool of the small pool's first positions at `ratings`."""
    source = read_pool(SMALL_POOL)
    positions = [dataclasses.replace(source.position(i), rating=r) for i, r in enumerate(ratings)]
    return Pool(encode_pool({}, positions, band_floor=600, band_width=100, band_count=20))


def rows(
    pids: Iterable[bytes],
    *,
    start_ms: int = T0,
    mode: Mode = Mode.NORMAL,
    orientation: int = 0,
    step_ms: int = 0,
    seq: int = 1,
) -> list[EndgameAttempt]:
    return [
        row(pid, seq + n, start_ms + n * step_ms, mode, orientation) for n, pid in enumerate(pids)
    ]


def row(pid: bytes, seq: int, ts_ms: int, mode: Mode, orientation: int) -> EndgameAttempt:
    return EndgameAttempt(
        origin=uuid.UUID(int=1),
        origin_seq=seq,
        ord=seq,
        ts_ms=ts_ms,
        utc_offset_s=0,
        position_id=pid,
        target=Target.WIN,
        orientation=orientation,
        seed=1,
        mode=mode,
        rated=mode.rated,
        outcome=Outcome.SUCCESS,
        reason=Reason.CHANCE,
        position_rating=1500,
        user_rating=1500,
        user_moves=3,
        duration_ms=1000,
        threshold=85,
    )


def window(pool: Pool, target: int) -> list[int]:
    return [i for i in range(len(pool)) if abs(pool.rating(i) - target) <= WINDOW]


def test_the_modes_aim_above_the_rating() -> None:
    assert target_rating(Mode.NORMAL, 1200) == 1200
    assert target_rating(Mode.HARD, 1200) == 1350
    assert target_rating(Mode.HARDER, 1200) == 1500
    with pytest.raises(ValueError, match="rated"):
        target_rating(Mode.PRACTICE, 1200)


def test_practice_ratings_are_on_the_25_grid_within_600_2600() -> None:
    assert practice_rating(1610) == 1600
    assert practice_rating(1613) == 1625
    assert practice_rating(100) == 600
    assert practice_rating(9999) == 2600


def test_seeds_have_32_bits() -> None:
    rng = random.Random(1)
    assert all(0 <= draw_seed(rng) < 2**32 for _ in range(100))


def test_a_fresh_pick_is_within_50_of_the_target_and_seeded(pool: Pool) -> None:
    history = History.of([])
    first = pick(pool, history, 1500, random.Random(3), today=TODAY)
    assert first is not None and abs(pool.rating(first.index) - 1500) <= WINDOW
    assert first.orientation in ORIENTATIONS and 0 <= first.seed < 2**32 and first.target == 1500
    assert pick(pool, history, 1500, random.Random(3), today=TODAY) == first
    chosen = {pick(pool, history, 1500, random.Random(s), today=TODAY) for s in range(40)}
    assert len({c.index for c in chosen if c is not None}) > 3  # uniform, not the first


def test_a_given_seed_is_used(pool: Pool) -> None:
    found = pick(pool, History.of([]), 1500, random.Random(3), today=TODAY, seed=99)
    assert found is not None and found.seed == 99


def test_the_target_is_clamped_to_the_pools_ratings(pool: Pool) -> None:
    low = pick(pool, History.of([]), 0, random.Random(1), today=TODAY)
    assert low is not None and low.target == pool.rating(0)
    high = pick(pool, History.of([]), 5000, random.Random(1), today=TODAY)
    assert high is not None and high.target == pool.rating(len(pool) - 1)


def test_an_empty_window_widens_by_50() -> None:
    sparse_pool = sparse([600, 610, 1000, 2000])
    found = pick(sparse_pool, History.of([]), 1120, random.Random(1), today=TODAY)
    assert found is not None and (found.index, found.target) == (2, 1120)  # ±150 holds 1000
    nothing = Pool(encode_pool({}, [], band_floor=600, band_width=100, band_count=20))
    assert pick(nothing, History.of([]), 1000, random.Random(1), today=TODAY) is None


def test_positions_served_before_are_skipped_while_fresh_ones_remain(pool: Pool) -> None:
    near = window(pool, 1500)
    keep = near[-1]
    served = rows(pool.position_id(i) for i in near if i != keep)
    for seed in range(10):
        found = pick(pool, History.of(served), 1500, random.Random(seed), today=TODAY)
        assert found is not None and found.index == keep


def test_a_second_serving_waits_30_days_and_200_attempts(pool: Pool) -> None:
    near = window(pool, 1500)
    old = T0 - REPEAT_DAYS * DAY_MS
    first = rows((pool.position_id(i) for i in near), start_ms=old, orientation=1)
    filler = rows([bytes(16)] * REPEAT_ATTEMPTS, seq=1000)  # other positions since
    found = pick(pool, History.of(first + filler), 1500, random.Random(5), today=TODAY)
    assert found is not None and found.index in near
    assert found.orientation in {0, 2, 3}  # not the first serving's
    too_recent = rows((pool.position_id(i) for i in near), start_ms=old + DAY_MS, orientation=1)
    found = pick(pool, History.of(too_recent + filler), 1500, random.Random(5), today=TODAY)
    assert found is not None and found.index == near[0]  # the least recently served instead
    too_few = History.of(first + filler[len(near) :])  # near[0]: 199 attempts after it
    found = pick(pool, too_few, 1500, random.Random(5), today=TODAY)
    assert found is not None and found.index == near[0]


def test_failing_both_the_least_recently_served_is_reused(pool: Pool) -> None:
    near = window(pool, 1500)
    order = list(reversed(near))  # near[-1] first: the least recently served
    served = rows((pool.position_id(i) for i in order), step_ms=1000)
    found = pick(pool, History.of(served), 1500, random.Random(1), today=TODAY)
    assert found is not None and found.index == near[-1] and found.orientation in {1, 2, 3}


def test_a_position_served_twice_is_not_served_again_while_others_may_be(pool: Pool) -> None:
    near = window(pool, 1500)
    old = T0 - 400 * DAY_MS
    twice = rows([pool.position_id(near[0])] * 2, start_ms=old, orientation=0)
    once = rows((pool.position_id(i) for i in near[1:]), start_ms=old + 1, seq=10)
    filler = rows([bytes(16)] * REPEAT_ATTEMPTS, seq=1000)
    history = History.of(twice + once + filler)
    for seed in range(10):
        found = pick(pool, history, 1500, random.Random(seed), today=TODAY)
        assert found is not None and found.index != near[0]


def test_a_retry_adds_no_serving_but_counts_as_seen() -> None:
    pid = bytes(range(16))
    history = History.of(
        rows([pid]) + rows([pid], mode=Mode.RETRY, orientation=2, start_ms=T0 + DAY_MS, seq=5)
    )
    entry = history.served[pid]
    assert entry.servings == 1 and entry.orientations == {0, 2}
    assert entry.last_day == local_day(T0 + DAY_MS, 0) and entry.last_index == 1
    only_retries = History.of(rows([pid], mode=Mode.RETRY))
    assert only_retries.served[pid].servings == 1
    assert history.attempts == 2


def test_the_local_day_uses_the_rollover_hour() -> None:
    pid = bytes(16)
    late = rows([pid], start_ms=T0 + 2 * 3_600_000)  # 02:00, before the 04:00 rollover
    assert History.of(late).served[pid].last_day == date(2026, 11, 4)
    assert History.of(late, rollover_hour=0).served[pid].last_day == date(2026, 11, 5)

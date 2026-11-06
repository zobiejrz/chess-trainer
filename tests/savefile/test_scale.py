"""Save files at a year's scale (DESIGN §14 item 4): 300,000 events across 20 sets, about a year of
daily training. Slow (about two minutes): `pytest -m slow tests/savefile/test_scale.py`.

The bounds are generous (about three times what a 2026 desktop takes: export 8 s, restore 6 s,
merge 14 s, restore over the whole log 16 s, a merge plan 6 s, a dry run 0.3 s): they catch an
operation that stops growing in proportion to the log (replacing it once took minutes, the
deletes being quadratic), not a slower computer.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from chess_trainer.clock import Instant, ManualClock
from chess_trainer.savefile import (
    export_to,
    merge_from,
    preview_merge,
    preview_restore,
    read,
    restore_from,
    undo,
)
from chess_trainer.savefile.restore import _history
from chess_trainer.savefile.transfer import export_own, plan_offers
from chess_trainer.settings import AppPaths
from chess_trainer.storage import Event, EventStore, EventType, History, KnownSet, LogEntry

pytestmark = pytest.mark.slow

EVENTS = 300_000
SETS = [uuid.UUID(int=0x5E7C0DE5_0000_4000_8000_000000000000 + n) for n in range(20)]
PUZZLES = 1000
START_MS = 1_760_000_000_000
LOCAL = timezone(timedelta(hours=1))


def a_year(origin: uuid.UUID) -> History:
    """Every set trained in turn, five puzzles at a time, a quarter of them after a mistake;
    a new cycle once all its puzzles are solved."""
    entries: list[LogEntry] = []
    cycle = dict.fromkeys(SETS, 0)
    solved = dict.fromkeys(SETS, PUZZLES)

    def add(type_: EventType, set_id: uuid.UUID, shown: int | None = None, **kw: object) -> int:
        seq = len(entries) + 1
        at = START_MS + seq * 7000
        entries.append(
            LogEntry(
                Event(
                    id=0,
                    type=type_,
                    at=Instant(at, 3600),
                    set_id=set_id,
                    cycle=cycle[set_id],
                    origin=origin,
                    origin_seq=seq,
                    ord=at,
                    **kw,  # type: ignore[arg-type]
                ),
                shown,
            )
        )
        return seq

    while len(entries) < EVENTS:
        for set_id in SETS:
            if solved[set_id] == PUZZLES:
                cycle[set_id] += 1
                solved[set_id] = 0
                data = {"program_cycle": 1, "strategy": {"kind": "halving"}}
                add(EventType.CYCLE_STARTED, set_id, data=data)
            for index in range(solved[set_id], min(solved[set_id] + 5, PUZZLES)):
                shown = add(EventType.PUZZLE_SHOWN, set_id, puzzle_index=index)
                move = {"puzzle_index": index, "ply": 0}
                if index % 4 == 0:
                    add(
                        EventType.MOVE_ATTEMPTED,
                        set_id,
                        shown,
                        move_uci="h2h3",
                        correct=False,
                        **move,
                    )
                add(EventType.MOVE_ATTEMPTED, set_id, shown, move_uci="e2e4", correct=True, **move)
                add(EventType.PUZZLE_SOLVED, set_id, shown, puzzle_index=index)
                solved[set_id] += 1
    known = tuple(
        KnownSet(s, bytes([n + 1]) * 32, f"Set {n}", PUZZLES, START_MS, bytes([n + 1]) * 32)
        for n, s in enumerate(SETS)
    )
    return History(tuple(entries), known)


def timed[R](bound_s: float, action: Callable[[], R]) -> R:
    started = time.perf_counter()
    result = action()
    took = time.perf_counter() - started
    assert took < bound_s, f"{took:.1f} s, bound {bound_s} s"
    return result


def test_a_years_history_exports_restores_and_merges_in_proportion(tmp_path: Path) -> None:
    clock = ManualClock(datetime(2026, 11, 6, 12, 0, tzinfo=LOCAL))
    desk_paths, laptop_paths = AppPaths.under(tmp_path / "desk"), AppPaths.under(tmp_path / "lap")
    for paths in (desk_paths, laptop_paths):
        paths.create()
    folder = tmp_path / "transfer"
    folder.mkdir()
    desk = EventStore.open(desk_paths.database, clock)
    laptop = EventStore.open(laptop_paths.database, clock)
    desk.device_name, laptop.device_name = "Desk", "Laptop"
    year = a_year(desk.device_id)
    desk.replace_history(year)
    end = year.events[-1].event.at.ts_ms
    clock.set(datetime.fromtimestamp(end / 1000 + 3600, LOCAL))

    exported = timed(30, lambda: export_to(tmp_path / "desk.wpsave", desk, desk_paths))
    saved = exported.path
    assert saved is not None and exported.manifest is not None
    assert exported.manifest.counts.events == len(year.events) >= EVENTS
    assert timed(20, lambda: preview_restore(saved, laptop, laptop_paths)).ok
    assert timed(30, lambda: restore_from(saved, laptop, laptop_paths)).restored

    for n in range(300):  # the laptop trains away
        shown = laptop.record_puzzle_shown(SETS[n % 20], (500 + n) % PUZZLES)
        laptop.record_move(shown.id, 0, "e2e4", True, solves=True)
        clock.advance(seconds=10)
    own = export_own(folder, laptop, laptop_paths).path
    assert own is not None

    plan = timed(20, lambda: plan_offers(folder, desk, desk_paths))  # the startup round
    (offer,) = plan.offers
    assert sum(s.adds.events for s in offer.sets) == 900
    history = _history(read(own), set())
    timed(2, lambda: desk.merge_history(history, dry_run=True))  # holds the write lock
    assert timed(45, lambda: merge_from(own, desk, desk_paths)).merged
    assert timed(20, lambda: preview_merge(own, desk, desk_paths)).nothing_new
    timed(2, lambda: plan_offers(folder, desk, desk_paths))  # nothing new: manifests only
    assert len(desk.snapshot().history.events) == len(year.events) + 900

    clock.advance(minutes=1)
    assert timed(60, lambda: undo(desk, desk_paths)).restored  # the whole log replaced
    assert len(desk.snapshot().history.events) == len(year.events)
    desk.close()
    laptop.close()

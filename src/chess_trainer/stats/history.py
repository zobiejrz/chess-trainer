"""The training history: the ended runs of every puzzle set. See SPEC.md §8.

A run leaves the home screen's training cycles when it ends (completed, deleted, or its set
removed) and is listed here, newest first, until the user deletes it. An active run whose set
file is no longer in the sets folder has no card, so it is listed too. Openings have runs of
their own (§14.5) that never end; they are never listed. Everything is derived from the log.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum

from chess_trainer.clock import Instant
from chess_trainer.scheduling import CycleManager, RunStatus
from chess_trainer.storage import EventStore, queries
from chess_trainer.storage.queries import Accuracy


class HistoryStatus(StrEnum):
    COMPLETED = "completed"
    DELETED = "deleted"
    SET_REMOVED = "set_removed"
    SET_MISSING = "set_missing"
    """Still active, but its set file is not in the sets folder."""


_STATUS = {
    RunStatus.COMPLETED: HistoryStatus.COMPLETED,
    RunStatus.DELETED: HistoryStatus.DELETED,
    RunStatus.SET_REMOVED: HistoryStatus.SET_REMOVED,
}


@dataclass(frozen=True, slots=True)
class HistoryRow:
    """One run in the history."""

    set_id: uuid.UUID
    name: str
    """The set's name as last loaded."""
    run: int
    """The run's number within its set (§5.4), to open or delete it; never shown."""
    status: HistoryStatus
    started: Instant
    ended: Instant | None
    """`None` for a run still active (`SET_MISSING`)."""
    completed_cycles: int
    planned_cycles: int
    last_accuracy: Accuracy | None
    """First-try accuracy of the run's last cycle; `None` if nothing was solved in it."""
    loaded: bool
    """The set is loaded, so its puzzles can be replayed."""


def build_history(
    store: EventStore,
    cycles: CycleManager,
    *,
    loaded: Collection[uuid.UUID],
    openings: Collection[uuid.UUID] = (),
) -> list[HistoryRow]:
    """Every ended run of every puzzle set, and every active run of a set that is neither
    `loaded` nor an opening, newest first. `openings` are the opening sets known to the app;
    an opening whose file is gone is recognised by its tagged presentations (§14.3)."""
    rows = []
    for set_id in store.sets_with_runs():
        known = store.known_set(set_id)
        if known is None:
            continue
        missing = set_id not in loaded and set_id not in openings
        summaries: dict[int, queries.CycleSummary] | None = None
        for run in cycles.runs(set_id):
            if run.status is RunStatus.ACTIVE:
                if not missing or store.has_tagged_presentations(set_id):
                    continue
                status = HistoryStatus.SET_MISSING
            else:
                status = _STATUS[run.status]
            if summaries is None:
                summaries = {
                    summary.cycle: summary
                    for summary in queries.cycle_summaries(
                        store, set_id, rollover_hour=cycles.rollover_hour
                    )
                }
            last = summaries.get(run.cycles[-1])
            rows.append(
                HistoryRow(
                    set_id=set_id,
                    name=known.name,
                    run=run.number,
                    status=status,
                    started=run.started,
                    ended=run.ended,
                    completed_cycles=run.completed_cycles,
                    planned_cycles=run.planned_cycles,
                    last_accuracy=last.accuracy if last is not None and last.solved else None,
                    loaded=set_id in loaded,
                )
            )
    rows.sort(key=lambda row: (row.started.ts_ms, str(row.set_id)), reverse=True)
    return rows

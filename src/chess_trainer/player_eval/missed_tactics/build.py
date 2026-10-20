"""Missed tactics, steps 4 and 5: the puzzle set and saving it as a user set. SPEC.md §13.16.

The set is one tier of the puzzles in chronological order, in sections of `SECTION_SIZE`,
with a new id each time it is saved, named after its file (`SetLibrary.create`).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from chess_trainer.i18n import format_day_month, tr, tr_key
from chess_trainer.player_eval.missed_tactics.generate import GeneratedPuzzles, Unavailable
from chess_trainer.player_eval.missed_tactics.lines import ExtractedPuzzle
from chess_trainer.player_eval.models import TimeClass
from chess_trainer.player_eval.report_schema import ReportJson
from chess_trainer.player_eval.report_text import TIME_CLASS_KEYS, local_time
from chess_trainer.setfile import PuzzleSet, Section
from chess_trainer.storage.library import SetEntry, SetLibrary, SetNameProblem, set_file_name

SECTION_SIZE = 20
SOURCE_PREFIX = "chess-trainer player evaluation report "
"""The `source` metadata (§3.3) of a set made from a report, followed by the report's id."""

SET_NAME_PROBLEM_KEYS = {
    SetNameProblem.INVALID_CHARACTER: tr_key("player_eval.puzzles.name_problem.character"),
    SetNameProblem.RESERVED: tr_key("player_eval.puzzles.name_problem.reserved"),
    SetNameProblem.TRAILING_DOT: tr_key("player_eval.puzzles.name_problem.trailing_dot"),
    SetNameProblem.TOO_LONG: tr_key("player_eval.puzzles.name_problem.too_long"),
}
"""Each name problem's message for the name field (`max` for `TOO_LONG`)."""
UNAVAILABLE_KEYS = {
    Unavailable.NO_ENGINE_ANALYSIS: tr_key("player_eval.puzzles.unavailable.no_engine_analysis"),
    Unavailable.NO_ENGINE: tr_key("player_eval.puzzles.unavailable.no_engine"),
    Unavailable.NO_ANALYSED_GAMES: tr_key("player_eval.puzzles.unavailable.no_analysed_games"),
}
"""Why a report gives no puzzles, for the user."""


def default_set_name(report: ReportJson) -> str:
    """`"19 Oct Blitz Puzzles"`: the report's creation day (in its UTC offset) and time
    control, in the current language."""
    meta = report["meta"]
    day = local_time(meta["generated_at_ms"], meta["utc_offset_s"]).date()
    return tr(
        "player_eval.puzzles.default_name",
        date=format_day_month(day),
        time_class=tr(TIME_CLASS_KEYS[TimeClass(meta["time_class"])]),
    )


def build_puzzle_set(
    puzzles: Sequence[ExtractedPuzzle],
    name: str,
    *,
    set_id: uuid.UUID,
    report_id: uuid.UUID | None = None,
) -> PuzzleSet:
    """The set of `puzzles` (kept in order) named `name`: one tier, sections of
    `SECTION_SIZE`; the report's id as `source` when given. `ValueError` without puzzles."""
    if not puzzles:
        raise ValueError("a puzzle set needs at least one puzzle")
    tier = tr("player_eval.puzzles.tier")
    sections = tuple(
        Section(
            tr("player_eval.puzzles.section", tier=tier, n=n),
            0,
            min(SECTION_SIZE, len(puzzles) - start),
        )
        for n, start in enumerate(range(0, len(puzzles), SECTION_SIZE), start=1)
    )
    metadata = {"source": f"{SOURCE_PREFIX}{report_id}"} if report_id is not None else {}
    return PuzzleSet(
        set_id=set_id,
        name=name,
        tiers=(tier,),
        sections=sections,
        puzzles=tuple(item.puzzle for item in puzzles),
        metadata=metadata,
    )


def save_puzzle_set(
    library: SetLibrary,
    generated: GeneratedPuzzles,
    name: str,
    *,
    default_name: str,
    report_id: uuid.UUID | None = None,
) -> SetEntry:
    """Save `generated` as a new user set named `name` (empty: `default_name`), numbered
    `name (2)`, … if the file name is taken; the set's name is the file's stem. Raises
    `SetNameError` for a name `set_file_name` refuses (nothing written), `ValueError` without
    puzzles, and what `SetLibrary.create` raises."""
    if not generated.puzzles:
        raise ValueError("no puzzles to save")
    file_name = set_file_name(name, default_name)
    set_id = uuid.uuid4()
    return library.create(
        file_name,
        lambda stem: build_puzzle_set(generated.puzzles, stem, set_id=set_id, report_id=report_id),
    )

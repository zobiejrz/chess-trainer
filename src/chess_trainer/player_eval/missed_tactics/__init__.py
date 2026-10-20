"""Puzzles from a report: the user's missed tactics as a new puzzle set. SPEC.md §13.16.

`generate_from_report` (in a worker thread) finds them; `save_puzzle_set` writes them as a
user set, as often as needed (e.g. under another name) without searching again. Nothing here
imports Qt.
"""

from chess_trainer.player_eval.missed_tactics.build import (
    SET_NAME_PROBLEM_KEYS,
    UNAVAILABLE_KEYS,
    build_puzzle_set,
    default_set_name,
    save_puzzle_set,
)
from chess_trainer.player_eval.missed_tactics.candidates import (
    AnalysedGame,
    Candidate,
    find_candidates,
    load_analysed_games,
)
from chess_trainer.player_eval.missed_tactics.generate import (
    GeneratedPuzzles,
    PuzzleEngineFactory,
    PuzzleProgress,
    PuzzlesUnavailable,
    Unavailable,
    generate_from_report,
    generate_puzzles,
    popen_puzzle_engine,
    unavailable_reason,
)
from chess_trainer.player_eval.missed_tactics.lines import (
    ExtractedPuzzle,
    PuzzleEngine,
    PuzzleKind,
)

__all__ = [
    "SET_NAME_PROBLEM_KEYS",
    "UNAVAILABLE_KEYS",
    "AnalysedGame",
    "Candidate",
    "ExtractedPuzzle",
    "GeneratedPuzzles",
    "PuzzleEngine",
    "PuzzleEngineFactory",
    "PuzzleKind",
    "PuzzleProgress",
    "PuzzlesUnavailable",
    "Unavailable",
    "build_puzzle_set",
    "default_set_name",
    "find_candidates",
    "generate_from_report",
    "generate_puzzles",
    "load_analysed_games",
    "popen_puzzle_engine",
    "save_puzzle_set",
    "unavailable_reason",
]

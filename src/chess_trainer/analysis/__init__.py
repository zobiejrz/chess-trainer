"""The analysis board's core: game tree, PGN files, engine analysis, opening names. SPEC.md §15.

Nothing here imports Qt; the page is `ui/analysis/`. The engine analysis is imported from
`chess_trainer.analysis.engine` itself, not re-exported here: the views that open a line on the
board import this package at startup, and the engine stack (the UCI client, the engine pass)
is only needed once the analysis board shows.
"""

from chess_trainer.analysis.files import (
    AutosaveState,
    GameHeader,
    LoadedGame,
    PgnError,
    existing_file,
    fen_game,
    file_name,
    file_stem,
    list_games,
    load_game,
    looks_like_pgn,
    read_autosave,
    read_pgn_file,
    save_pgn,
    write_autosave,
)
from chess_trainer.analysis.sources import (
    Opened,
    from_endgame,
    from_eval_game,
    from_line,
    line_game,
)
from chess_trainer.analysis.tree import (
    INFO_HEADERS,
    MOVE_NAGS,
    NAG_GLYPHS,
    POSITION_NAGS,
    AnalysisTree,
    NodePath,
    comment_text,
    header_value,
    nag_suffix,
    player,
)

__all__ = [
    "INFO_HEADERS",
    "MOVE_NAGS",
    "NAG_GLYPHS",
    "POSITION_NAGS",
    "AnalysisTree",
    "AutosaveState",
    "GameHeader",
    "LoadedGame",
    "NodePath",
    "Opened",
    "PgnError",
    "comment_text",
    "existing_file",
    "fen_game",
    "file_name",
    "file_stem",
    "from_endgame",
    "from_eval_game",
    "from_line",
    "header_value",
    "line_game",
    "list_games",
    "load_game",
    "looks_like_pgn",
    "nag_suffix",
    "player",
    "read_autosave",
    "read_pgn_file",
    "save_pgn",
    "write_autosave",
]

"""The engine processes of rated endgames: Maia-3 and Stockfish (Qt-free). See SPEC.md §12.5,
docs/endgames/DESIGN.md §5.

Import the submodules (`maia`, `stockfish`, `status`) for the processes; this package exports
only the interfaces and value types, so importing it starts nothing.
"""

from chess_trainer.engines.types import (
    Candidate,
    EngineProblem,
    Evaluation,
    Judge,
    MaiaEngine,
    MaiaLauncher,
    MaiaReply,
    ProblemKind,
)

__all__ = [
    "Candidate",
    "EngineProblem",
    "Evaluation",
    "Judge",
    "MaiaEngine",
    "MaiaLauncher",
    "MaiaReply",
    "ProblemKind",
]

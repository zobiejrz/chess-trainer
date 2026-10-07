"""Win probability, move accuracy and move classes from engine evaluations. SPEC.md §13.10.

Ported from the report notebook's `chess_report/engine.py`. The formulas are lichess's
published ones (centipawns → win%, win% lost → accuracy), the closest public stand-in for
chess.com's undisclosed move review; the class thresholds are a good-faith approximation of
chess.com's categories. Class names are lower-case keys (the UI names them).
"""

from __future__ import annotations

import math

MATE_SCORE_CP = 100_000
"""A mate is scored as ±this many centipawns (minus the moves to mate)."""

WIN_PERCENT_SIGMOID_CONSTANT = -0.00368208
"""lichess's centipawns → win% sigmoid constant."""

BOOK = "book"
BEST = "best"
EXCELLENT = "excellent"
GOOD = "good"
INACCURACY = "inaccuracy"
MISTAKE = "mistake"
BLUNDER = "blunder"

CLASSIFICATION_THRESHOLDS = (
    (0.5, BEST),
    (2.0, EXCELLENT),
    (5.0, GOOD),
    (10.0, INACCURACY),
    (20.0, MISTAKE),
)
"""`(max win% lost, class)`, best first; anything worse is a blunder."""

CLASSIFICATION_SEVERITY_ORDER = (BOOK, BEST, EXCELLENT, GOOD, INACCURACY, MISTAKE, BLUNDER)
GOOD_CLASSIFICATIONS = frozenset({BEST, EXCELLENT, GOOD})
MISTAKE_CLASSIFICATIONS = (INACCURACY, MISTAKE, BLUNDER)
"""Weakest to worst."""
BOOK_ACCURACY = 100.0


def centipawns_to_win_percent(centipawns: float) -> float:
    """The mover's estimated win percentage (0-100) for an eval from the mover's side."""
    return 50 + 50 * (2 / (1 + math.exp(WIN_PERCENT_SIGMOID_CONSTANT * centipawns)) - 1)


def move_accuracy(win_percent_loss: float) -> float:
    """lichess's per-move accuracy (0-100) from the win% the move lost."""
    win_percent_loss = max(win_percent_loss, 0.0)
    accuracy = 103.1668 * math.exp(-0.04354 * win_percent_loss) - 3.1669
    return max(0.0, min(100.0, accuracy))


def classify_move(win_percent_loss: float) -> str:
    for threshold, label in CLASSIFICATION_THRESHOLDS:
        if win_percent_loss <= threshold:
            return label
    return BLUNDER

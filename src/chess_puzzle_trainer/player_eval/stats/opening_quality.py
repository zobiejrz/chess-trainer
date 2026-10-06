"""Opening quality per opening family: how the player's opening moves held up against the
engine. See SPEC.md §13.10.

Ported from the report notebook's `chess_report/opening_quality.py`. Book moves (up to the
game's book depth) count as "book" with accuracy 100: matching known theory is not something
the engine judges. Later opening moves keep their class from the engine pass. Colour and
family are tracked together, since a family can be reached with either colour.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from chess_puzzle_trainer.player_eval.models import Account, Game, Outcome
from chess_puzzle_trainer.player_eval.stats.confidence import t_interval_mean
from chess_puzzle_trainer.player_eval.stats.move_quality import (
    BLUNDER,
    BOOK,
    BOOK_ACCURACY,
    CLASSIFICATION_SEVERITY_ORDER,
    INACCURACY,
    MISTAKE,
)
from chess_puzzle_trainer.player_eval.stats.stats import (
    Color,
    opening_family,
    opening_phase_end_ply,
    player_color,
    player_outcome,
)
from chess_puzzle_trainer.player_eval.stats.tactics import Analyses, analysed_games, ply_results


@dataclass(frozen=True, slots=True)
class MoveQuality:
    classification: str
    accuracy: float


@dataclass(slots=True)
class FamilyQuality:
    moves: list[MoveQuality] = field(default_factory=list)
    """The player's moves in the opening window."""
    opponent_moves: list[MoveQuality] = field(default_factory=list)
    """The opponent's, same window (used by the mistakes statistic)."""
    outcomes: Counter[Outcome] = field(default_factory=Counter)
    game_count: int = 0


def opening_moves(game: Game, analyses: Analyses) -> list[tuple[Color, MoveQuality]]:
    """`(mover's colour, judgment)` for every ply of the opening window, book overridden."""
    book_depth = game.opening.book_ply
    end_ply = opening_phase_end_ply(game)
    result: list[tuple[Color, MoveQuality]] = []
    for ply in ply_results(game, analyses[game.key])[:end_ply]:
        if ply.ply <= book_depth:
            judged = MoveQuality(BOOK, BOOK_ACCURACY)
        else:
            judged = MoveQuality(ply.classification, ply.accuracy)
        result.append((ply.color, judged))
    return result


def analyze_opening_quality_by_family(
    games: Sequence[Game], analyses: Analyses, player: Account
) -> dict[tuple[Color, str], FamilyQuality]:
    """The player's (and the opponent's) opening moves per `(colour, family)`, over the
    analysed games."""
    families: defaultdict[tuple[Color, str], FamilyQuality] = defaultdict(FamilyQuality)
    for game in analysed_games(games, analyses):
        color = player_color(game, player)
        entry = families[(color, opening_family(game.opening.name))]
        entry.outcomes[player_outcome(game, player)] += 1
        entry.game_count += 1
        for mover, judged in opening_moves(game, analyses):
            (entry.moves if mover == color else entry.opponent_moves).append(judged)
    return dict(families)


def split_by_color(
    family_stats: dict[tuple[Color, str], FamilyQuality],
) -> dict[Color, dict[str, FamilyQuality]]:
    by_color: dict[Color, dict[str, FamilyQuality]] = {"white": {}, "black": {}}
    for (color, family), stats in family_stats.items():
        by_color[color][family] = stats
    return by_color


DEFAULT_SHRINKAGE_GAMES = 4


@dataclass(frozen=True, slots=True)
class RankedFamily:
    family: str
    avg_accuracy: float
    avg_accuracy_ci: tuple[float, float] | None
    """t interval on the mean move accuracy (approximate: moves of a game are correlated);
    `None` with fewer than 2 moves."""
    stats: FamilyQuality


def rank_opening_families(
    family_stats: dict[str, FamilyQuality], shrinkage_games: int = DEFAULT_SHRINKAGE_GAMES
) -> list[RankedFamily]:
    """Families by a shrinkage-adjusted accuracy, best first: a family's own average is
    reported, but it is sorted by that average pulled toward the overall one by
    `shrinkage_games` games' worth, so one unusual game does not outrank an opening played
    often. Families without moves are left out."""
    all_accuracies = [move.accuracy for stats in family_stats.values() for move in stats.moves]
    overall_avg = sum(all_accuracies) / len(all_accuracies) if all_accuracies else 0.0

    ranked = []
    for family, stats in family_stats.items():
        accuracies = [move.accuracy for move in stats.moves]
        if not accuracies:
            continue

        avg_accuracy = sum(accuracies) / len(accuracies)
        ci = t_interval_mean(accuracies)
        weight = stats.game_count / (stats.game_count + shrinkage_games)
        weighted_score = weight * avg_accuracy + (1 - weight) * overall_avg
        entry = RankedFamily(family, avg_accuracy, (ci[1], ci[2]) if ci else None, stats)
        ranked.append((weighted_score, entry))

    ranked.sort(key=lambda item: item[0], reverse=True)
    return [entry for _, entry in ranked]


def classification_breakdown(moves: Sequence[MoveQuality]) -> list[tuple[str, int]]:
    """`(class, count)` for the classes present, best to worst."""
    counts = Counter(move.classification for move in moves)
    return [(label, counts[label]) for label in CLASSIFICATION_SEVERITY_ORDER if counts[label]]


def main_issue(moves: Sequence[MoveQuality]) -> str | None:
    """The most severe problem class present (blunder, mistake, inaccuracy), or `None`:
    the notebook's rule-based verdict, as a key the UI words."""
    counts = Counter(move.classification for move in moves)
    for label in (BLUNDER, MISTAKE, INACCURACY):
        if counts[label]:
            return label
    return None

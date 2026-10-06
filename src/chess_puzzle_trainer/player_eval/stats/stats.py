"""Per-player records from normalized games: by colour, opening family, termination, opponent
rating, and the rating history. See SPEC.md §13.9.

Ported from the report notebook's `chess_report/stats.py`. Everything reads only `Game`; the
platform specifics the notebook parsed here (result codes, the opening URL, the PGN's ECO tag)
are mapped by the adapters (§13.8). Keys are data, not display text: colours `"white"` /
`"black"`, `Outcome` values, termination categories (`TERMINATION_CATEGORIES`); an empty
opening name means "unknown" (the UI names it).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from typing import Literal

import chess

from chess_puzzle_trainer.player_eval.models import Account, Game, Outcome, Termination
from chess_puzzle_trainer.player_eval.stats.confidence import t_interval_mean

Color = Literal["white", "black"]


def player_color(game: Game, player: Account) -> Color:
    """The colour `player` had (`ValueError` if they did not play the game)."""
    return "white" if game.color_of(player) == chess.WHITE else "black"


def player_outcome(game: Game, player: Account) -> Outcome:
    return game.outcome_for(player)


# --- openings ------------------------------------------------------------------------------

FAMILY_CATEGORY_WORDS = frozenset({"Defense", "Opening", "Game", "Gambit", "Attack", "System"})


def opening_family(name: str) -> str:
    """A named opening's broader family, e.g. "Caro Kann Defense Fantasy Variation" →
    "Caro Kann Defense": cut at the first category word (chess.com's naming puts the
    family/variation boundary there), or at the colon of lichess names ("Italian Game:
    Giuoco Piano" → "Italian Game"). Groups sparse sub-variations into larger samples."""
    if ":" in name:
        return name.split(":", 1)[0].strip()
    words = name.split()
    for index, word in enumerate(words):
        if word in FAMILY_CATEGORY_WORDS:
            return " ".join(words[: index + 1])
    return " ".join(words)


MIN_OPENING_PLIES = 10
POST_BOOK_BUFFER_PLIES = 6
MAX_OPENING_PLIES = 30
MIDDLEGAME_WINDOW_PLIES = 40
"""Plies after the opening phase covered by the "middlegame" window (from the notebook's
`advantage.py`); the endgame starts after it."""


def opening_phase_end_ply(game: Game) -> int:
    """The last ply of "opening play": the book depth plus a buffer (to see how the player
    left theory), at least `MIN_OPENING_PLIES`, at most `MAX_OPENING_PLIES`."""
    end_ply = max(game.opening.book_ply + POST_BOOK_BUFFER_PLIES, MIN_OPENING_PLIES)
    return min(end_ply, MAX_OPENING_PLIES)


def capitalization_window_end_ply(game: Game) -> int:
    """The last ply of the middlegame window: the opening phase plus
    `MIDDLEGAME_WINDOW_PLIES`. Later plies count as the endgame."""
    return opening_phase_end_ply(game) + MIDDLEGAME_WINDOW_PLIES


# --- terminations --------------------------------------------------------------------------

TERMINATION_CATEGORIES: dict[Termination, str] = {
    Termination.CHECKMATE: "checkmate",
    Termination.RESIGNATION: "resignation",
    Termination.TIMEOUT: "timeout",
    Termination.ABANDONED: "abandonment",
    Termination.TIMEOUT_VS_INSUFFICIENT: "draw",
    Termination.STALEMATE: "draw",
    Termination.INSUFFICIENT_MATERIAL: "draw",
    Termination.REPETITION: "draw",
    Termination.FIFTY_MOVES: "draw",
    Termination.AGREEMENT: "draw",
    Termination.OTHER: "other",
}
"""How a game ended, coarsely: checkmate, resignation, timeout, abandonment, draw, other."""


def termination_reason(game: Game) -> str:
    return TERMINATION_CATEGORIES[game.termination]


def summarize_termination_by_color(
    games: Sequence[Game], player: Account
) -> dict[Color, Counter[tuple[str, Outcome]]]:
    """For each colour the player had: `(termination category, outcome) -> count`."""
    breakdown: dict[Color, Counter[tuple[str, Outcome]]] = {"white": Counter(), "black": Counter()}
    for game in games:
        color = player_color(game, player)
        breakdown[color][(termination_reason(game), player_outcome(game, player))] += 1
    return breakdown


# --- records -------------------------------------------------------------------------------


def summarize_record[K: Hashable](
    games: Sequence[Game], player: Account, key: Callable[[Game], K]
) -> dict[K, Counter[Outcome]]:
    """Group `games` by `key(game)` and tally wins, draws and losses per key."""
    records: dict[K, Counter[Outcome]] = {}
    for game in games:
        records.setdefault(key(game), Counter())[player_outcome(game, player)] += 1
    return records


def _eco_label(codes: set[str]) -> str | None:
    """One ECO code, a "MIN-MAX" range, or `None`."""
    if not codes:
        return None
    ordered = sorted(codes)
    return ordered[0] if len(ordered) == 1 else f"{ordered[0]}-{ordered[-1]}"


@dataclass(frozen=True, slots=True)
class OpeningRecord:
    label: str
    """The name without the family prefix; the family itself for the catch-all entry."""
    tally: Counter[Outcome]
    eco: str | None


@dataclass(frozen=True, slots=True)
class FamilyRecord:
    family: str
    tally: Counter[Outcome]
    children: list[OpeningRecord]
    """Only when the family has more than one distinct name: the catch-all first, then by
    games played, most first."""
    eco: str | None


def group_opening_records_by_family(games: Sequence[Game], player: Account) -> list[FamilyRecord]:
    """Games grouped by opening family and, within it, by exact opening name, with
    win/draw/loss at both levels; families by games played, most first."""
    family_tallies: defaultdict[str, Counter[Outcome]] = defaultdict(Counter)
    family_children: defaultdict[str, defaultdict[str, Counter[Outcome]]] = defaultdict(
        lambda: defaultdict(Counter)
    )
    family_eco_codes: defaultdict[str, set[str]] = defaultdict(set)
    child_eco_codes: defaultdict[str, defaultdict[str, set[str]]] = defaultdict(
        lambda: defaultdict(set)
    )

    for game in games:
        name = game.opening.name
        family = opening_family(name)
        outcome = player_outcome(game, player)
        eco_code = game.opening.eco

        family_tallies[family][outcome] += 1
        family_children[family][name][outcome] += 1
        if eco_code:
            family_eco_codes[family].add(eco_code)
            child_eco_codes[family][name].add(eco_code)

    grouped = []
    for family, tally in family_tallies.items():
        children = family_children[family]

        child_list: list[OpeningRecord] = []
        if len(children) > 1:
            catch_all: list[OpeningRecord] = []
            rest: list[OpeningRecord] = []
            for name, child_tally in children.items():
                label = name[len(family) :].strip(" :") or family
                entry = OpeningRecord(label, child_tally, _eco_label(child_eco_codes[family][name]))
                (catch_all if label == family else rest).append(entry)
            rest.sort(key=lambda entry: entry.tally.total(), reverse=True)
            child_list = catch_all + rest

        grouped.append(
            FamilyRecord(family, tally, child_list, _eco_label(family_eco_codes[family]))
        )

    grouped.sort(key=lambda item: item.tally.total(), reverse=True)
    return grouped


# --- ratings -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OpponentRating:
    count: int
    avg_rating: float
    avg_rating_ci: tuple[float, float] | None
    """t interval on the mean; `None` with fewer than 2 games."""


def summarize_opponent_rating_by_outcome(
    games: Sequence[Game], player: Account
) -> dict[Outcome, OpponentRating]:
    """For each outcome, the average rating of the opponents faced. Games without an
    opponent rating are left out."""
    ratings_by_outcome: defaultdict[Outcome, list[int]] = defaultdict(list)
    for game in games:
        rating = game.opponent_of(player).rating
        if rating is not None:
            ratings_by_outcome[player_outcome(game, player)].append(rating)

    result = {}
    for outcome, ratings in ratings_by_outcome.items():
        ci = t_interval_mean(ratings)
        result[outcome] = OpponentRating(
            count=len(ratings),
            avg_rating=sum(ratings) / len(ratings),
            avg_rating_ci=(ci[1], ci[2]) if ci else None,
        )
    return result


def rating_history(games: Sequence[Game], player: Account) -> list[tuple[int, int]]:
    """`(end time ms, the player's rating)` per game in the order of `games`. chess.com's
    rating is the post-game rating; games without one are left out."""
    history = []
    for game in games:
        side = game.white if game.color_of(player) == chess.WHITE else game.black
        if side.rating is not None:
            history.append((game.end_time, side.rating))
    return history

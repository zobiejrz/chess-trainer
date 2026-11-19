"""Select an endgame set by material family from the Lichess puzzle database. See SPEC.md §10.5.

Used to build the bundled Hard Endgames Set. Lichess's `endgame` tag is loose (many tagged
puzzles still have queens and rooks on both sides) and its endgame-type tags are
inconsistent, so each candidate is classified by the non-pawn material of the position the
user sees, after the setup move, into a `Family`. Every family has a quota, filled the way
`curate` fills a tier: seeded order, rating bins, the same checks.
"""

from __future__ import annotations

import collections
import enum
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from chess_trainer import chesscore
from chess_trainer.setbuild.curate import (
    CurationError,
    LichessRow,
    Pick,
    Rejection,
    alternative_mate,
    selection_key,
)
from chess_trainer.setbuild.lichess import puzzle_from_lichess
from chess_trainer.setbuild.source import ConversionError
from chess_trainer.setfile import encode_position


class Family(enum.StrEnum):
    """An endgame type by the non-pawn material on the board, stronger side first."""

    PAWN = "pawn"
    """K v K: pawns only."""
    ROOK = "rook"
    """R v R, RR v RR."""
    BISHOP = "bishop"
    """B v B."""
    KNIGHT = "knight"
    """N v N."""
    QUEEN = "queen"
    """Q v Q."""
    ROOK_MINOR = "rook + same minor"
    """RB v RB, RN v RN."""
    ROOK_V_MINOR = "rook v minor"
    """R v B, R v N."""
    EXTRA_PIECE = "extra piece / exchange"
    """Unequal rook-and-minor material, e.g. RB v R, RR v RB, BN v R."""
    KNIGHT_V_BISHOP = "knight v bishop"
    """N v B."""
    QUEEN_V_OTHER = "queen v other pieces"
    """A queen on one side only, e.g. Q v R, RR v Q, Q v RB."""
    ROOK_MINOR_B_V_N = "rook + minor, B v N"
    """RN v RB."""


_PIECE_TYPES = (chesscore.QUEEN, chesscore.ROOK, chesscore.BISHOP, chesscore.KNIGHT)
_ORDER = "QRBN"
_VALUE = {"Q": 9, "R": 5, "B": 3, "N": 3}

_NAMED: dict[tuple[str, str], Family] = {
    ("", ""): Family.PAWN,
    ("R", "R"): Family.ROOK,
    ("RR", "RR"): Family.ROOK,
    ("B", "B"): Family.BISHOP,
    ("N", "N"): Family.KNIGHT,
    ("Q", "Q"): Family.QUEEN,
    ("RB", "RB"): Family.ROOK_MINOR,
    ("RN", "RN"): Family.ROOK_MINOR,
    ("N", "B"): Family.KNIGHT_V_BISHOP,
    ("R", "B"): Family.ROOK_V_MINOR,
    ("R", "N"): Family.ROOK_V_MINOR,
    ("RN", "RB"): Family.ROOK_MINOR_B_V_N,
}


def material(board: chesscore.Board) -> tuple[str, str]:
    """Both sides' non-pawn pieces as letters in ``QRBN`` order, e.g. ``("RB", "R")``.

    The stronger side comes first: by value (Q 9, R 5, B and N 3), then piece count, then
    the letters (so N v B, not B v N)."""
    sides = [
        "".join(
            chesscore.piece_symbol(piece_type).upper() * len(board.pieces(piece_type, color))
            for piece_type in _PIECE_TYPES
        )
        for color in chesscore.COLORS
    ]
    strong, weak = sorted(
        sides,
        key=lambda s: (sum(_VALUE[c] for c in s), len(s), [_ORDER.index(c) for c in s]),
        reverse=True,
    )
    return strong, weak


def family(strong: str, weak: str) -> Family | None:
    """The family of a material balance from `material`; `None` for heavy positions (more
    than two pieces a side, or queens with other pieces on both sides), a piece against bare
    pawns (conversion technique) and minor pieces only, two against two or one."""
    pieces = strong + weak
    if len(strong) > 2 or len(weak) > 2 or ("Q" in strong and "Q" in weak and len(pieces) > 2):
        return None
    if (strong, weak) in _NAMED:
        return _NAMED[strong, weak]
    if not weak:
        return None
    if "Q" in pieces:
        return Family.QUEEN_V_OTHER
    if "R" in pieces:
        return Family.EXTRA_PIECE
    return None


@dataclass(frozen=True, slots=True)
class EndgameRecipe:
    """Everything that decides which puzzles are picked."""

    quotas: Mapping[Family, int]
    """Puzzles per family, filled in this order (earlier families win a shared game)."""
    seed: str
    min_rating: int
    """Inclusive."""
    max_rating: int
    """Exclusive."""
    rating_bins: int
    """The rating band is split into this many equal bins; each family first takes equal
    quotas from every bin, then tops up from any bin."""
    max_solution_plies: int
    min_popularity: int
    min_plays: int
    max_rating_deviation: int

    def rating_bin(self, rating: int) -> int:
        return (rating - self.min_rating) * self.rating_bins // (self.max_rating - self.min_rating)


def candidate_family(row: LichessRow, recipe: EndgameRecipe) -> Family | None:
    """The family `row` is a candidate for, or `None`. Column checks first, then the board."""
    if (
        "endgame" not in row.themes
        or not recipe.min_rating <= row.rating < recipe.max_rating
        or row.solution_plies > recipe.max_solution_plies
        or row.popularity < recipe.min_popularity
        or row.plays < recipe.min_plays
        or row.rating_deviation > recipe.max_rating_deviation
    ):
        return None
    try:
        board = chesscore.Board(row.fen)
        board.push_uci(row.moves.split()[0])
    except ValueError:
        return None
    return family(*material(board))


@dataclass(frozen=True, slots=True)
class FamilyResult:
    family: Family
    picks: tuple[Pick, ...]
    """In the order they were taken."""
    pool_size: int
    """Candidates of this family."""
    rejected: tuple[tuple[LichessRow, Rejection, str], ...]
    """Candidates that fit the bins but failed a check: row, reason, detail."""


def select_endgames(rows: Iterable[LichessRow], recipe: EndgameRecipe) -> list[FamilyResult]:
    """Fill every family's quota. The result depends only on the rows' content and `recipe`.

    Raises `CurationError` if a family cannot be filled. Puzzles never repeat a source game
    or a position across the whole set.
    """
    pools: dict[Family, list[LichessRow]] = {fam: [] for fam in recipe.quotas}
    for row in rows:
        fam = candidate_family(row, recipe)
        if fam is not None and fam in pools:
            pools[fam].append(row)
    used_games: set[str] = set()
    used_positions: set[bytes] = set()
    results = [
        _fill_family(fam, quota, pools[fam], recipe, used_games, used_positions)
        for fam, quota in recipe.quotas.items()
    ]
    if short := [r for r in results if len(r.picks) < recipe.quotas[r.family]]:
        raise CurationError(
            "; ".join(
                f"{r.family}: only {len(r.picks)} of {recipe.quotas[r.family]} puzzles from "
                f"{r.pool_size:,} candidates"
                for r in short
            )
            + "; loosen the recipe"
        )
    return results


def _fill_family(
    fam: Family,
    quota: int,
    pool: list[LichessRow],
    recipe: EndgameRecipe,
    used_games: set[str],
    used_positions: set[bytes],
) -> FamilyResult:
    pool.sort(key=lambda row: selection_key(recipe.seed, row.puzzle_id))
    picks: list[Pick] = []
    rejected: list[tuple[LichessRow, Rejection, str]] = []
    visited: set[str] = set()
    for bin_limit in (math.ceil(quota / recipe.rating_bins), quota):
        bin_count = collections.Counter(recipe.rating_bin(pick.row.rating) for pick in picks)
        for row in pool:
            if len(picks) == quota:
                break
            rating_bin = recipe.rating_bin(row.rating)
            if row.puzzle_id in visited or bin_count[rating_bin] >= bin_limit:
                continue
            visited.add(row.puzzle_id)
            if row.game_id and row.game_id in used_games:
                rejected.append((row, Rejection.SAME_GAME, row.game_id))
                continue
            try:
                puzzle = puzzle_from_lichess(
                    row.fen, row.moves, row.ref, rating=row.rating, themes=row.themes
                )
            except ConversionError as exc:
                rejected.append((row, Rejection.INVALID, exc.message))
                continue
            if found := alternative_mate(puzzle):
                ply, move = found
                rejected.append((row, Rejection.ALTERNATIVE_MATE, f"ply {ply}: {move.uci()}"))
                continue
            position = encode_position(puzzle.puzzle_board())
            if position in used_positions:
                rejected.append((row, Rejection.DUPLICATE_POSITION, ""))
                continue
            picks.append(Pick(row, puzzle))
            used_positions.add(position)
            if row.game_id:
                used_games.add(row.game_id)
            bin_count[rating_bin] += 1
    return FamilyResult(fam, tuple(picks), len(pool), tuple(rejected))

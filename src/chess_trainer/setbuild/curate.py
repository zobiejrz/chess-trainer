"""Select a tiered set from the Lichess puzzle database, deterministically. See SPEC.md §10.4.

Used to build the bundled default set. The whole database (millions of rows) is streamed
once; only cheap column checks run on every row, and only picked puzzles are replayed.
"""

from __future__ import annotations

import collections
import csv
import enum
import hashlib
import math
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TextIO
from urllib.parse import urlsplit

from chess_trainer import chesscore
from chess_trainer.setbuild.assemble import assemble_set
from chess_trainer.setbuild.lichess import puzzle_from_lichess, split_header
from chess_trainer.setbuild.source import ConversionError, SourcePuzzle
from chess_trainer.setfile import Puzzle, PuzzleSet, encode_position

_REQUIRED_COLUMNS = (
    "PuzzleId",
    "FEN",
    "Moves",
    "Rating",
    "RatingDeviation",
    "Popularity",
    "NbPlays",
    "Themes",
)


@dataclass(frozen=True, slots=True)
class LichessRow:
    """The columns of one Lichess puzzle DB row that curation looks at."""

    puzzle_id: str
    fen: str
    moves: str
    """UCI: the setup move, then the solution."""
    rating: int
    rating_deviation: int
    popularity: int
    """-100 … 100."""
    plays: int
    themes: frozenset[str]
    game_id: str
    """Lichess game the puzzle comes from; empty if unknown."""
    ref: str

    @property
    def solution_plies(self) -> int:
        return self.moves.count(" ")


def _game_id(url: str) -> str:
    """``https://lichess.org/787zsVup/black#48`` → ``787zsVup``."""
    return urlsplit(url).path.strip("/").partition("/")[0] if url else ""


def read_lichess_rows(stream: TextIO, source: str) -> Iterator[LichessRow | ConversionError]:
    """Yield every data row of a Lichess puzzle CSV, in file order, without replaying it."""
    reader = csv.reader(stream)
    column, rows = split_header(reader)
    if not column:
        return
    if missing := [name for name in _REQUIRED_COLUMNS if name not in column]:
        raise ValueError(f"{source}: missing columns {', '.join(missing)}")
    id_col, fen_col, moves_col, rating_col, rd_col, pop_col, plays_col, themes_col = (
        column[name] for name in _REQUIRED_COLUMNS
    )
    url_col = column.get("GameUrl")
    width = max(column[name] for name in _REQUIRED_COLUMNS) + 1
    for row in rows:
        if not row:
            continue
        ref = f"{source}:{reader.line_num}"
        if len(row) < width:
            yield ConversionError(ref, f"expected at least {width} columns, got {len(row)}")
            continue
        ref += f" ({row[id_col]})"
        try:
            rating, rd, popularity, plays = (
                int(row[col]) for col in (rating_col, rd_col, pop_col, plays_col)
            )
        except ValueError as exc:
            yield ConversionError(ref, f"bad number: {exc}")
            continue
        url = row[url_col] if url_col is not None and url_col < len(row) else ""
        yield LichessRow(
            puzzle_id=row[id_col],
            fen=row[fen_col],
            moves=row[moves_col],
            rating=rating,
            rating_deviation=rd,
            popularity=popularity,
            plays=plays,
            themes=frozenset(row[themes_col].split()),
            game_id=_game_id(url),
            ref=ref,
        )


@dataclass(frozen=True, slots=True)
class TierSpec:
    label: str
    size: int
    min_rating: int
    """Inclusive."""
    max_rating: int
    """Exclusive."""
    max_solution_plies: int


@dataclass(frozen=True, slots=True)
class Recipe:
    """Everything that decides which puzzles are picked, and in which order."""

    tiers: tuple[TierSpec, ...]
    """In set order. Rating bands should not overlap."""
    seed: str
    min_popularity: int
    min_plays: int
    max_rating_deviation: int
    motifs: frozenset[str]
    """A puzzle must carry at least one of these themes."""
    theme_caps: Mapping[str, float]
    """Maximum share of a tier for a theme (rounded down, but at least one puzzle)."""
    rating_bins: int
    """Each tier's rating band is split into this many equal bins with equal quotas."""


def tier_for(row: LichessRow, recipe: Recipe) -> int | None:
    """Index of the tier `row` is a candidate for, or `None`. Checks columns only."""
    if (
        row.popularity < recipe.min_popularity
        or row.plays < recipe.min_plays
        or row.rating_deviation > recipe.max_rating_deviation
        or recipe.motifs.isdisjoint(row.themes)
    ):
        return None
    for index, tier in enumerate(recipe.tiers):
        if tier.min_rating <= row.rating < tier.max_rating:
            plies = row.solution_plies
            return index if plies <= tier.max_solution_plies else None
    return None


def selection_key(seed: str, puzzle_id: str) -> bytes:
    """Seeded pseudo-random rank of a puzzle; depends on nothing else (not input order)."""
    return hashlib.sha256(f"{seed}\0{puzzle_id}".encode()).digest()


def alternative_mate(puzzle: Puzzle) -> tuple[int, chesscore.Move] | None:
    """A user ply where a move other than the solution mates, and that move.

    Strict solving (SPEC §7) rejects such moves although they are as good or better, so these
    puzzles are unfair. The Lichess site itself accepts any mate, so the DB contains them.
    """
    board = puzzle.puzzle_board()
    for ply, expected in enumerate(puzzle.solution):
        if ply % 2 == 0:
            for move in board.legal_moves:
                if move == expected:
                    continue
                board.push(move)
                mate = board.is_checkmate()
                board.pop()
                if mate:
                    return ply, move
        board.push(expected)
    return None


class Rejection(enum.StrEnum):
    INVALID = "does not replay"
    ALTERNATIVE_MATE = "alternative mate"
    SAME_GAME = "same game as an earlier pick"
    DUPLICATE_POSITION = "duplicate position"


@dataclass(frozen=True, slots=True)
class Pick:
    row: LichessRow
    puzzle: Puzzle


@dataclass(frozen=True, slots=True)
class TierResult:
    spec: TierSpec
    picks: tuple[Pick, ...]
    """In set order: ascending rating, then puzzle id."""
    pool_size: int
    """Candidates that passed `tier_for`."""
    rejected: tuple[tuple[LichessRow, Rejection, str], ...]
    """Candidates that would have fit the caps but failed a check: row, reason, detail."""


class CurationError(ValueError):
    """A tier could not be filled."""


def curate(rows: Iterable[LichessRow], recipe: Recipe) -> list[TierResult]:
    """Pick each tier's puzzles. The result depends only on the rows' content and `recipe`.

    Candidates are visited in `selection_key` order and taken greedily while every capped
    theme and the puzzle's rating bin are under quota. Each taken puzzle is replayed and
    checked; puzzles never repeat a source game or a position across the whole set.
    """
    pools: list[list[LichessRow]] = [[] for _ in recipe.tiers]
    for row in rows:
        index = tier_for(row, recipe)
        if index is not None:
            pools[index].append(row)
    used_games: set[str] = set()
    used_positions: set[bytes] = set()
    return [
        _fill_tier(spec, pool, recipe, used_games, used_positions)
        for spec, pool in zip(recipe.tiers, pools, strict=True)
    ]


def _fill_tier(
    spec: TierSpec,
    pool: list[LichessRow],
    recipe: Recipe,
    used_games: set[str],
    used_positions: set[bytes],
) -> TierResult:
    pool.sort(key=lambda row: selection_key(recipe.seed, row.puzzle_id))
    theme_limit = {
        theme: max(1, math.floor(share * spec.size)) for theme, share in recipe.theme_caps.items()
    }
    bin_limit = math.ceil(spec.size / recipe.rating_bins)
    band = spec.max_rating - spec.min_rating
    theme_count: collections.Counter[str] = collections.Counter()
    bin_count: collections.Counter[int] = collections.Counter()
    picks: list[Pick] = []
    rejected: list[tuple[LichessRow, Rejection, str]] = []

    for row in pool:
        if len(picks) == spec.size:
            break
        rating_bin = (row.rating - spec.min_rating) * recipe.rating_bins // band
        capped = [theme for theme in row.themes if theme in theme_limit]
        if bin_count[rating_bin] >= bin_limit or any(
            theme_count[theme] >= theme_limit[theme] for theme in capped
        ):
            continue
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
        theme_count.update(capped)

    if len(picks) < spec.size:
        raise CurationError(
            f"tier {spec.label!r}: only {len(picks)} of {spec.size} puzzles from "
            f"{len(pool):,} candidates; loosen the recipe"
        )
    picks.sort(key=lambda pick: (pick.row.rating, pick.row.puzzle_id))
    return TierResult(spec, tuple(picks), len(pool), tuple(rejected))


def assemble_curated(
    results: Sequence[TierResult],
    *,
    set_id: uuid.UUID,
    name: str,
    section_size: int,
    metadata: Mapping[str, str],
) -> PuzzleSet:
    """The set: tiers in recipe order, each split into sections of `section_size`."""
    items: list[SourcePuzzle] = []
    tier_of_ref: dict[str, int] = {}
    for index, result in enumerate(results):
        for pick in result.picks:
            items.append(SourcePuzzle(pick.puzzle, pick.row.ref, ""))
            tier_of_ref[pick.row.ref] = index
    return assemble_set(
        items,
        set_id=set_id,
        name=name,
        tiers=[result.spec.label for result in results],
        tier_of=lambda item: tier_of_ref[item.ref],
        section_size=section_size,
        metadata=metadata,
    )

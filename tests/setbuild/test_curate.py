import io
import itertools
import random
import uuid
from collections.abc import Mapping
from dataclasses import replace

import pytest

from chess_trainer import chesscore
from chess_trainer.setbuild.curate import (
    CurationError,
    LichessRow,
    Recipe,
    Rejection,
    TierSpec,
    alternative_mate,
    assemble_curated,
    curate,
    read_lichess_rows,
    selection_key,
    tier_for,
)
from chess_trainer.setbuild.lichess import puzzle_from_lichess
from chess_trainer.setbuild.source import ConversionError
from chess_trainer.setfile import Puzzle, Section, decode_payload, encode_payload

HEADER = (
    "PuzzleId,FEN,Moves,Rating,RatingDeviation,Popularity,NbPlays,Themes,GameUrl,"
    "OpeningTags,DailyDate"
)
CSV_ROW = (
    "abc12,7k/2p3pp/8/8/8/8/4K3/R7 b - - 0 1,c7c6 a1a8,1510,76,95,4321,"
    "mate mateIn1 backRankMate,https://lichess.org/787zsVup/black#48,,"
)

# Back-rank mate: Black plays ...c6, White mates with Ra8. The white king's square varies
# to give distinct positions; a second rook on b1 adds an alternative mate (Rb8).
SEED = "test"
KING_SQUARES = [chesscore.square(f, r) for r in range(4) for f in range(1, 7)]


def _fen(king: chesscore.Square, second_rook: bool = False) -> str:
    board = chesscore.Board("7k/2p3pp/8/8/8/8/8/R7 b - - 0 1")
    board.set_piece_at(king, chesscore.Piece(chesscore.KING, chesscore.WHITE))
    if second_rook:
        board.set_piece_at(chesscore.B1, chesscore.Piece(chesscore.ROOK, chesscore.WHITE))
    return board.fen()


def _row(
    puzzle_id: str,
    *,
    rating: int = 1500,
    themes: str = "fork",
    king: chesscore.Square = chesscore.E2,
    moves: str = "c7c6 a1a8",
    game_id: str = "",
    second_rook: bool = False,
    plays: int = 5000,
    popularity: int = 95,
    rating_deviation: int = 75,
) -> LichessRow:
    return LichessRow(
        puzzle_id=puzzle_id,
        fen=_fen(king, second_rook),
        moves=moves,
        rating=rating,
        rating_deviation=rating_deviation,
        popularity=popularity,
        plays=plays,
        themes=frozenset(themes.split()),
        game_id=game_id or f"game-{puzzle_id}",
        ref=f"t:{puzzle_id}",
    )


def _rows(n: int, themes: str = "fork") -> list[LichessRow]:
    """`n` distinct candidates rated 1400, 1410, …"""
    return [
        _row(f"p{i:02}", king=KING_SQUARES[i], rating=1400 + 10 * i, themes=themes)
        for i in range(n)
    ]


def _recipe(
    *tiers: TierSpec,
    seed: str = SEED,
    theme_caps: Mapping[str, float] | None = None,
    rating_bins: int = 1,
) -> Recipe:
    return Recipe(
        tiers=tiers or (TierSpec("Easy", 5, 1400, 1800, max_solution_plies=5),),
        seed=seed,
        min_popularity=90,
        min_plays=1000,
        max_rating_deviation=80,
        motifs=frozenset({"fork", "pin", "backRankMate"}),
        theme_caps=theme_caps or {},
        rating_bins=rating_bins,
    )


def _ids(rows: list[LichessRow]) -> list[str]:
    return [row.puzzle_id for row in rows]


# --- reading ---------------------------------------------------------------------------


@pytest.mark.parametrize("header", [True, False])
def test_read_rows(header: bool) -> None:
    text = (HEADER + "\n" if header else "") + CSV_ROW + "\n"
    [row] = read_lichess_rows(io.StringIO(text), "db.csv")
    assert isinstance(row, LichessRow)
    assert row.puzzle_id == "abc12"
    assert row.moves == "c7c6 a1a8"
    assert (row.rating, row.rating_deviation, row.popularity, row.plays) == (1510, 76, 95, 4321)
    assert row.themes == {"mate", "mateIn1", "backRankMate"}
    assert row.game_id == "787zsVup"
    assert row.solution_plies == 1
    assert row.ref == f"db.csv:{2 if header else 1} (abc12)"


def test_read_rows_reports_bad_rows_and_continues() -> None:
    text = "\n".join([HEADER, CSV_ROW.replace(",1510,", ",high,"), "short,row", "", CSV_ROW])
    results = list(read_lichess_rows(io.StringIO(text), "db.csv"))
    assert [type(r) for r in results] == [ConversionError, ConversionError, LichessRow]
    assert "bad number" in str(results[0])
    assert "columns" in str(results[1])


def test_read_rows_requires_columns() -> None:
    with pytest.raises(ValueError, match="Popularity"):
        list(read_lichess_rows(io.StringIO("PuzzleId,FEN,Moves\nx,y,z\n"), "db.csv"))


def test_read_rows_empty() -> None:
    assert list(read_lichess_rows(io.StringIO(""), "db.csv")) == []


# --- eligibility and checks ------------------------------------------------------------


def test_tier_for() -> None:
    recipe = _recipe(
        TierSpec("Easy", 1, 1200, 1600, max_solution_plies=1),
        TierSpec("Hard", 1, 1600, 2000, max_solution_plies=3),
    )
    assert tier_for(_row("a", rating=1200), recipe) == 0
    assert tier_for(_row("a", rating=1599), recipe) == 0
    assert tier_for(_row("a", rating=1600), recipe) == 1
    assert tier_for(_row("a", rating=1199), recipe) is None
    assert tier_for(_row("a", rating=2000), recipe) is None
    assert tier_for(_row("a", popularity=89), recipe) is None
    assert tier_for(_row("a", plays=999), recipe) is None
    assert tier_for(_row("a", rating_deviation=81), recipe) is None
    assert tier_for(_row("a", themes="mate crushing"), recipe) is None
    three_plies = "c7c6 a1a8 h8h7 a8a7"
    assert tier_for(_row("a", rating=1500, moves=three_plies), recipe) is None
    assert tier_for(_row("a", rating=1700, moves=three_plies), recipe) == 1


def test_selection_key() -> None:
    assert selection_key("s", "a") == selection_key("s", "a")
    assert selection_key("s", "a") != selection_key("s", "b")
    assert selection_key("s", "a") != selection_key("t", "a")


def _puzzle(row: LichessRow) -> Puzzle:
    return puzzle_from_lichess(row.fen, row.moves, row.ref)


def test_alternative_mate() -> None:
    assert alternative_mate(_puzzle(_row("a"))) is None
    found = alternative_mate(_puzzle(_row("a", second_rook=True)))
    assert found == (0, chesscore.Move.from_uci("b1b8"))


def test_alternative_mate_when_solution_is_not_mate() -> None:
    # The solution's king move is not mate, but Ra8 would be.
    found = alternative_mate(_puzzle(_row("a", king=chesscore.E2, moves="c7c6 e2e3")))
    assert found == (0, chesscore.Move.from_uci("a1a8"))


# --- selection -------------------------------------------------------------------------


def test_curate_is_deterministic_and_ignores_input_order() -> None:
    rows = _rows(20)
    recipe = _recipe()
    [first] = curate(rows, recipe)
    shuffled = rows[:]
    random.Random(1).shuffle(shuffled)
    [second] = curate(shuffled, recipe)
    picked = _ids([pick.row for pick in first.picks])
    assert picked == _ids([pick.row for pick in second.picks])
    assert len(picked) == 5
    assert first.pool_size == 20
    ratings = [pick.row.rating for pick in first.picks]
    assert ratings == sorted(ratings)


def test_curate_picks_lowest_selection_keys() -> None:
    rows = _rows(20)
    [result] = curate(rows, _recipe())
    expected = sorted(rows, key=lambda row: selection_key(SEED, row.puzzle_id))[:5]
    assert set(_ids([pick.row for pick in result.picks])) == set(_ids(expected))


def test_seed_changes_selection() -> None:
    rows = _rows(20)
    [a] = curate(rows, _recipe())
    [b] = curate(rows, _recipe(seed="other"))
    assert _ids([p.row for p in a.picks]) != _ids([p.row for p in b.picks])


def test_theme_caps() -> None:
    rows = _rows(20, themes="fork")
    rows[10:] = [replace(row, themes=frozenset({"pin"})) for row in rows[10:]]
    [result] = curate(rows, _recipe(theme_caps={"fork": 0.4}))  # floor(0.4 * 5) = 2
    themes = [theme for pick in result.picks for theme in pick.row.themes]
    assert themes.count("fork") == 2
    assert themes.count("pin") == 3


def test_theme_cap_allows_at_least_one() -> None:
    rows = _rows(20, themes="pin")
    rows[:10] = [replace(row, themes=frozenset({"fork"})) for row in rows[:10]]
    [result] = curate(rows, _recipe(theme_caps={"fork": 0.01}))  # floor(0.05) = 0, but at least 1
    themes = [theme for pick in result.picks for theme in pick.row.themes]
    assert themes.count("fork") == 1
    assert themes.count("pin") == 4


def test_rating_bins_spread_picks() -> None:
    # 16 rows in the lowest quarter of the band, one in each other quarter.
    rows = [_row(f"lo{i}", rating=1400 + i, king=KING_SQUARES[i]) for i in range(16)]
    rows += [_row(f"hi{i}", rating=1500 + 100 * i, king=KING_SQUARES[16 + i]) for i in range(3)]
    tier = TierSpec("Easy", 4, 1400, 1800, max_solution_plies=5)
    [result] = curate(rows, _recipe(tier, rating_bins=4))
    bins = sorted((pick.row.rating - 1400) // 100 for pick in result.picks)
    assert bins == [0, 1, 2, 3]


def _early_id(prefix: str, rows: list[LichessRow]) -> str:
    """An id ``<prefix><k>`` that the test seed visits before every row in `rows`."""
    first = min(selection_key(SEED, row.puzzle_id) for row in rows)
    return next(
        f"{prefix}{k}" for k in itertools.count() if selection_key(SEED, f"{prefix}{k}") < first
    )


def test_rejections_are_recorded_and_replaced() -> None:
    easy = _row("easy", rating=1400, king=KING_SQUARES[0])
    good = [_row(f"good{i}", rating=1900, king=KING_SQUARES[10 + i]) for i in range(3)]
    expected = {
        "dup": Rejection.DUPLICATE_POSITION,
        "game": Rejection.SAME_GAME,
        "alt": Rejection.ALTERNATIVE_MATE,
        "illegal": Rejection.INVALID,
    }
    bad = [
        _row(_early_id("dup", good), rating=1900, king=KING_SQUARES[0]),
        _row(_early_id("game", good), rating=1900, king=KING_SQUARES[20], game_id=easy.game_id),
        _row(_early_id("alt", good), rating=1900, king=KING_SQUARES[21], second_rook=True),
        _row(_early_id("illegal", good), rating=1900, king=KING_SQUARES[22], moves="c7c6 h7h5"),
    ]
    recipe = _recipe(
        TierSpec("Easy", 1, 1400, 1800, max_solution_plies=5),
        TierSpec("Hard", 3, 1800, 2200, max_solution_plies=5),
    )
    # Duplicates and repeated games are detected across tiers: Easy is filled first.
    _, hard = curate([*bad, *good, easy], recipe)
    assert {pick.row.puzzle_id for pick in hard.picks} == {row.puzzle_id for row in good}
    reasons = {row.puzzle_id.rstrip("0123456789"): reason for row, reason, _ in hard.rejected}
    assert reasons == expected
    details = {row.puzzle_id.rstrip("0123456789"): detail for row, _, detail in hard.rejected}
    assert details["alt"] == "ply 0: b1b8"
    assert details["game"] == easy.game_id


def test_curation_error_when_pool_too_small() -> None:
    with pytest.raises(CurationError, match="'Easy': only 3 of 5"):
        curate(_rows(3), _recipe())


def test_assemble_curated() -> None:
    easy = TierSpec("Easy", 3, 1400, 1500, max_solution_plies=5)
    hard = TierSpec("Hard", 2, 1500, 1700, max_solution_plies=5)
    results = curate(_rows(20), _recipe(easy, hard))
    set_id = uuid.UUID(int=7)
    pset = assemble_curated(
        results, set_id=set_id, name="Test", section_size=2, metadata={"license": "CC0-1.0"}
    )
    assert pset.tiers == ("Easy", "Hard")
    assert pset.sections == (
        Section("Easy 1", 0, 2),
        Section("Easy 2", 0, 1),
        Section("Hard 1", 1, 2),
    )
    assert list(pset.puzzles) == [pick.puzzle for r in results for pick in r.picks]
    decoded = decode_payload(encode_payload(pset))
    assert decoded.set_id == set_id
    assert decoded.metadata == {"license": "CC0-1.0"}

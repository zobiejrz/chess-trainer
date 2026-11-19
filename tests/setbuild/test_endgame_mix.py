import random
from dataclasses import replace

import pytest

from chess_trainer import chesscore
from chess_trainer.setbuild.curate import CurationError, LichessRow, Rejection
from chess_trainer.setbuild.endgame_mix import (
    EndgameRecipe,
    Family,
    candidate_family,
    family,
    material,
    select_endgames,
)

RECIPE = EndgameRecipe(
    quotas={Family.ROOK: 4},
    seed="test",
    min_rating=2400,
    max_rating=2800,
    rating_bins=4,
    max_solution_plies=9,
    min_popularity=90,
    min_plays=1000,
    max_rating_deviation=80,
)

# Rook endgame: Black plays ...Kg8, White plays Rb1. The white king's square varies to give
# distinct positions; `extra` adds pieces (square name → symbol).
KING_SQUARES = [chesscore.square(f, r) for r in range(2, 6) for f in range(2, 6)]


def _fen(king: chesscore.Square, extra: dict[str, str] | None = None) -> str:
    board = chesscore.Board("7k/8/8/8/8/8/r7/R7 b - - 0 1")
    board.set_piece_at(king, chesscore.Piece(chesscore.KING, chesscore.WHITE))
    for name, symbol in (extra or {}).items():
        board.set_piece_at(chesscore.parse_square(name), chesscore.Piece.from_symbol(symbol))
    return board.fen()


def _row(
    puzzle_id: str,
    *,
    rating: int = 2450,
    king: chesscore.Square = chesscore.E4,
    extra: dict[str, str] | None = None,
    moves: str = "h8g8 a1b1",
    themes: str = "endgame rookEndgame crushing",
    game_id: str = "",
) -> LichessRow:
    return LichessRow(
        puzzle_id=puzzle_id,
        fen=_fen(king, extra),
        moves=moves,
        rating=rating,
        rating_deviation=75,
        popularity=95,
        plays=5000,
        themes=frozenset(themes.split()),
        game_id=game_id or f"game-{puzzle_id}",
        ref=f"t:{puzzle_id}",
    )


def _rows(ratings: list[int]) -> list[LichessRow]:
    return [
        _row(f"p{i:02}", rating=rating, king=KING_SQUARES[i]) for i, rating in enumerate(ratings)
    ]


@pytest.mark.parametrize(
    ("fen", "expected"),
    [
        ("4k3/8/8/8/8/8/8/4K3 w - - 0 1", ("", "")),
        ("r3k3/8/8/8/8/8/8/R1B1K3 w - - 0 1", ("RB", "R")),
        ("r3k3/8/8/8/8/8/8/2B1K3 w - - 0 1", ("R", "B")),
        ("4kb2/8/8/8/8/8/8/1N2K3 w - - 0 1", ("N", "B")),  # knight first, either colour
        ("4kn2/8/8/8/8/8/8/1B2K3 w - - 0 1", ("N", "B")),
        ("4k3/8/8/8/8/8/8/R2QK2R w - - 0 1", ("QRR", "")),
        ("q3k3/8/8/8/8/8/8/R3K2R w - - 0 1", ("RR", "Q")),
    ],
)
def test_material(fen: str, expected: tuple[str, str]) -> None:
    assert material(chesscore.Board(fen)) == expected


@pytest.mark.parametrize(
    ("strong", "weak", "expected"),
    [
        ("", "", Family.PAWN),
        ("R", "R", Family.ROOK),
        ("RR", "RR", Family.ROOK),
        ("B", "B", Family.BISHOP),
        ("N", "N", Family.KNIGHT),
        ("Q", "Q", Family.QUEEN),
        ("RB", "RB", Family.ROOK_MINOR),
        ("RN", "RN", Family.ROOK_MINOR),
        ("R", "B", Family.ROOK_V_MINOR),
        ("R", "N", Family.ROOK_V_MINOR),
        ("N", "B", Family.KNIGHT_V_BISHOP),
        ("RN", "RB", Family.ROOK_MINOR_B_V_N),
        ("RB", "R", Family.EXTRA_PIECE),
        ("RR", "RB", Family.EXTRA_PIECE),
        ("BN", "R", Family.EXTRA_PIECE),
        ("Q", "R", Family.QUEEN_V_OTHER),
        ("RR", "Q", Family.QUEEN_V_OTHER),
        ("Q", "RB", Family.QUEEN_V_OTHER),
        # Not a family: a piece against bare pawns, minors only, heavy material.
        ("R", "", None),
        ("Q", "", None),
        ("BN", "BB", None),
        ("QR", "QR", None),
        ("QB", "Q", None),
        ("QRR", "QRR", None),
        ("RRB", "RR", None),
    ],
)
def test_family(strong: str, weak: str, expected: Family | None) -> None:
    assert family(strong, weak) == expected


def test_candidate_family_checks_columns() -> None:
    row = _row("a")
    assert candidate_family(row, RECIPE) is Family.ROOK
    assert candidate_family(replace(row, themes=frozenset({"rookEndgame"})), RECIPE) is None
    assert candidate_family(replace(row, rating=2399), RECIPE) is None
    assert candidate_family(replace(row, rating=2800), RECIPE) is None
    assert candidate_family(replace(row, plays=999), RECIPE) is None
    assert candidate_family(replace(row, popularity=89), RECIPE) is None
    assert candidate_family(replace(row, rating_deviation=81), RECIPE) is None
    long_line = replace(RECIPE, max_solution_plies=0)
    assert candidate_family(row, long_line) is None
    assert candidate_family(replace(row, moves="h8a1 a1b1"), RECIPE) is None  # illegal


def test_candidate_family_is_the_position_after_the_setup_move() -> None:
    # White has R+B against R; the setup move ...Rxa3 takes the bishop, leaving R v R.
    row = _row("a", extra={"a3": "B"}, moves="a2a3 a1b1")
    assert candidate_family(row, RECIPE) is Family.ROOK
    assert candidate_family(replace(row, moves="h8g8 a1b1"), RECIPE) is Family.EXTRA_PIECE


def test_select_spreads_over_rating_bins_then_tops_up() -> None:
    rows = _rows([2400, 2410, 2420, 2430, 2440, 2450, 2460, 2750])
    (result,) = select_endgames(rows, RECIPE)
    ratings = sorted(pick.row.rating for pick in result.picks)
    assert len(ratings) == 4 and ratings[-1] == 2750  # the only top-bin puzzle is taken
    assert result.pool_size == 8 and result.rejected == ()


def test_select_is_independent_of_input_order() -> None:
    rows = _rows([2400 + 10 * i for i in range(12)])
    shuffled = rows[:]
    random.Random(1).shuffle(shuffled)
    first = [pick.row.puzzle_id for pick in select_endgames(rows, RECIPE)[0].picks]
    second = [pick.row.puzzle_id for pick in select_endgames(shuffled, RECIPE)[0].picks]
    assert first == second


def test_select_rejects_repeated_games_and_positions() -> None:
    rows = _rows([2400, 2500, 2600, 2700])
    rows += [
        replace(rows[0], puzzle_id="same-game", ref="t:same-game", fen=_fen(chesscore.F6)),
        replace(rows[1], puzzle_id="same-position", ref="t:same-position", game_id="other"),
    ]
    (result,) = select_endgames(rows, replace(RECIPE, rating_bins=1))
    picked = {pick.row.puzzle_id for pick in result.picks}
    assert len(picked) == 4  # one of each pair, whichever comes first in seeded order
    assert len(picked & {"p00", "same-game"}) == 1
    assert len(picked & {"p01", "same-position"}) == 1
    for row, reason, _ in result.rejected:  # the other one, if it was reached
        expected = Rejection.SAME_GAME if row.rating == 2400 else Rejection.DUPLICATE_POSITION
        assert row.puzzle_id not in picked and reason is expected


def test_select_ignores_other_families_and_raises_when_short() -> None:
    rows = _rows([2400, 2500, 2600])
    rows.append(_row("bishop", extra={"a3": "B"}, king=chesscore.F6))  # extra piece, not rook
    with pytest.raises(CurationError, match="rook: only 3 of 4 puzzles from 3 candidates"):
        select_endgames(rows, RECIPE)

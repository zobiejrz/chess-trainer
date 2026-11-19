"""The analysis board's move review (SPEC §13.12): classes from the positions' evals."""

from collections.abc import Sequence
from statistics import pstdev

import pytest

from chess_trainer import chesscore
from chess_trainer.player_eval.cache.analysis_store import MATE_SCORE_CP
from chess_trainer.player_eval.move_review import (
    MoveKind,
    MoveReview,
    Phase,
    apply_book,
    blended_accuracy,
    count_reviews,
    exchange_gain,
    game_accuracies,
    outcome_band,
    phase_of,
    review_game,
    sacrificed,
    volatility_weights,
)
from chess_trainer.player_eval.positions import PositionEval
from chess_trainer.player_eval.stats.move_quality import centipawns_to_win_percent, move_accuracy


def line(*sans: str) -> list[chesscore.Move]:
    board = chesscore.Board()
    return [board.push_san(san) for san in sans]


def evals(*white_cps: int, best: Sequence[str | None] = ()) -> list[PositionEval]:
    """One eval per position; `best[i]` is the engine's best move in position `i`."""
    return [
        PositionEval(cp, best[index] if index < len(best) else None)
        for index, cp in enumerate(white_cps)
    ]


def kinds(moves: list[chesscore.Move], values: list[PositionEval]) -> list[MoveKind]:
    return [review.kind for review in review_game(moves, values)]


def test_classes_by_the_win_percent_lost() -> None:
    moves = line("e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Bxc6")
    # Black's losses: 0, ~2.8 (good), ~8.2 (inaccuracy); White's: 0, ~1.8 (excellent), ~27
    values = evals(0, 0, 0, 0, 30, 10, 100, -200)
    assert kinds(moves, values) == [
        MoveKind.BEST,
        MoveKind.BEST,
        MoveKind.BEST,
        MoveKind.GOOD,
        MoveKind.EXCELLENT,
        MoveKind.INACCURACY,
        MoveKind.BLUNDER,
    ]


def test_the_engines_own_move_is_at_least_best() -> None:
    moves = line("e4", "e5")
    assert kinds(moves, evals(0, -60, -60)) == [MoveKind.INACCURACY, MoveKind.BEST]
    assert kinds(moves, evals(0, -60, -60, best=["e2e4"]))[0] is MoveKind.BEST


def test_the_review_knows_the_better_move_and_the_reply() -> None:
    moves = line("e4", "e5")
    reviews = review_game(moves, evals(0, -300, -300, best=["d2d4", "e7e5", None]))
    assert reviews[0].ply == 1 and reviews[0].color == chesscore.WHITE
    assert reviews[0].best_uci == "d2d4" and reviews[0].reply_uci == "e7e5"
    assert reviews[0].kind is MoveKind.BLUNDER
    assert reviews[1].color == chesscore.BLACK and reviews[1].reply_uci is None


def test_a_sound_sacrifice_is_brilliant() -> None:
    # Legal's mate: 5. Nxe5! gives the queen (Bxd1) for a mating attack
    moves = line("e4", "e5", "Nf3", "d6", "Bc4", "Bg4", "Nc3", "g6", "Nxe5")
    flat = [0] * 9
    assert kinds(moves, evals(*flat, 300))[-1] is MoveKind.BRILLIANT
    # not when White was already far ahead, nor when it leaves White losing
    assert kinds(moves, evals(*[800] * 10))[-1] is MoveKind.BEST
    with_best = evals(*flat, -400, best=[None] * 8 + ["f3e5"])
    assert kinds(moves, with_best)[-1] is MoveKind.BEST


def test_what_counts_as_a_sacrifice() -> None:
    board = chesscore.Board()
    for san in ("e4", "e5", "Nf3", "d6", "Bc4", "Bg4", "Nc3", "g6"):
        board.push_san(san)
    assert sacrificed(board, board.parse_san("Nxe5"))  # the queen hangs
    assert not sacrificed(board, board.parse_san("h3"))
    board = chesscore.Board()
    for san in ("e4", "d5"):
        board.push_san(san)
    assert not sacrificed(board, board.parse_san("exd5"))  # a pawn for a pawn
    board = chesscore.Board()
    for san in ("e4", "e5"):
        board.push_san(san)
    assert sacrificed(board, board.parse_san("Ba6"))  # the bishop hangs to the b-pawn
    assert not sacrificed(board, board.parse_san("Bc4"))


def test_exchange_gain_plays_the_exchange_out() -> None:
    board = chesscore.Board()
    for san in ("e4", "d5", "exd5"):
        board.push_san(san)
    assert exchange_gain(board, chesscore.D5) == 1  # Qxd5, nothing takes back
    board = chesscore.Board()
    for san in ("e4", "e5", "Nf3", "Nc6", "Bc4", "d6", "Nxe5"):
        board.push_san(san)
    assert exchange_gain(board, chesscore.E5) == 3  # Nxe5 or dxe5 wins the knight
    assert exchange_gain(board, chesscore.E4) == 0  # an empty-handed e4 pawn: nobody attacks it


def test_seizing_the_opponents_mistake_is_great_unless_obvious() -> None:
    moves = line("e4", "e5", "Nf3")
    assert kinds(moves, evals(0, 0, 400, 400))[-1] is MoveKind.GREAT
    # a chance that does not change the outcome (White was winning already) is just best
    assert kinds(moves, evals(0, 300, 700, 700))[-1] is MoveKind.BEST
    # simply taking the piece that was given away is best, not great
    moves = line("e4", "e5", "Nf3", "Nc6", "Nxe5", "Nxe5")
    assert kinds(moves, evals(0, 0, 0, 0, 0, -300, -300))[-1] is MoveKind.BEST


def test_throwing_the_chance_away_is_a_miss() -> None:
    moves = line("e4", "e5", "Nf3", "Nc6", "Nxe5", "a6")
    flat = (0, 0, 0, 0, 0)
    assert kinds(moves, evals(*flat, -300, 0))[-1] is MoveKind.MISS
    assert kinds(moves, evals(*flat, -300, -200))[-1] is MoveKind.MISS  # an inaccuracy
    # an error that keeps the outcome the opponent gave stays what it is
    assert kinds(moves, evals(*flat, -600, -350))[-1] is MoveKind.MISTAKE
    # missing a mate the opponent allowed
    mate = -(MATE_SCORE_CP - 3)
    assert kinds(moves, evals(*flat, mate, -500))[-1] is MoveKind.MISS


def test_outcome_bands() -> None:
    assert outcome_band(0, chesscore.WHITE) == 0
    assert outcome_band(400, chesscore.WHITE) == 1 and outcome_band(400, chesscore.BLACK) == -1
    assert outcome_band(MATE_SCORE_CP - 2, chesscore.WHITE) == 2
    assert outcome_band(MATE_SCORE_CP - 2, chesscore.BLACK) == -2
    assert outcome_band(-MATE_SCORE_CP, chesscore.WHITE) == -2  # mated


def test_counts_per_side() -> None:
    moves = line("e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Bxc6")
    counts = count_reviews(review_game(moves, evals(0, 0, 0, 0, 30, 10, 100, -200)))
    assert counts.white[MoveKind.BEST] == 2 and counts.white[MoveKind.BLUNDER] == 1
    assert counts.of(chesscore.BLACK)[MoveKind.GOOD] == 1
    assert sum(counts.white.values()) == 4 and sum(counts.black.values()) == 3
    assert list(counts.white) == list(MoveKind)


def test_each_move_has_its_accuracy() -> None:
    moves = line("e4", "e5", "Nf3", "Nc6")
    reviews = review_game(moves, evals(0, 0, 100, -200, -200))
    # Black's 1… e5 lost the win% between 0 and +100 (from Black's side); 2. Nf3 went to -200
    black_loss = centipawns_to_win_percent(0) - centipawns_to_win_percent(-100)
    white_loss = centipawns_to_win_percent(100) - centipawns_to_win_percent(-200)
    assert reviews[0].accuracy == pytest.approx(move_accuracy(0))
    assert reviews[1].accuracy == pytest.approx(move_accuracy(black_loss))
    assert reviews[2].accuracy == pytest.approx(move_accuracy(white_loss))
    assert reviews[3].accuracy == pytest.approx(move_accuracy(0))  # a gain is no loss


def test_phases_by_the_reports_bounds() -> None:
    assert phase_of(1, 10, 50) is Phase.OPENING and phase_of(10, 10, 50) is Phase.OPENING
    assert phase_of(11, 10, 50) is Phase.MIDDLEGAME and phase_of(50, 10, 50) is Phase.MIDDLEGAME
    assert phase_of(51, 10, 50) is Phase.ENDGAME


def test_weights_follow_the_volatility_around_each_move() -> None:
    cps = (0, 0, 0, 0, 30, 10, 100, -200)
    percents = [centipawns_to_win_percent(cp) for cp in cps]
    weights = volatility_weights(evals(*cps))
    # 7 plies: windows of 2 positions, the one before and the one after each move
    expected = [min(max(pstdev(percents[i : i + 2]), 0.5), 12) for i in range(7)]
    assert weights == pytest.approx(expected)
    assert weights[0] == 0.5 and weights[6] == 12  # clamped: calm, then a swing


def test_the_first_moves_share_the_first_window() -> None:
    cps = [(-1) ** ply * 10 * ply for ply in range(41)]  # 40 plies: windows of 4 positions
    percents = [centipawns_to_win_percent(cp) for cp in cps]
    weights = volatility_weights(evals(*cps))
    assert len(weights) == 40
    first = min(max(pstdev(percents[:4]), 0.5), 12)
    assert weights[:3] == pytest.approx([first] * 3)
    assert weights[3] == pytest.approx(min(max(pstdev(percents[1:5]), 0.5), 12))
    assert weights[39] == pytest.approx(min(max(pstdev(percents[37:41]), 0.5), 12))


def review(accuracy: float, weight: float = 1.0) -> MoveReview:
    return MoveReview(1, chesscore.WHITE, MoveKind.GOOD, None, None, accuracy, weight)


def test_the_blend_of_the_weighted_and_the_harmonic_mean() -> None:
    moves = [review(90, 1), review(30, 3)]
    weighted = (90 * 1 + 30 * 3) / 4
    harmonic = 2 / (1 / 90 + 1 / 30)
    assert blended_accuracy(moves) == pytest.approx((weighted + harmonic) / 2)
    assert blended_accuracy([review(100), review(100)]) == pytest.approx(100)
    # a zero counts as 1 in the harmonic mean
    assert blended_accuracy([review(100), review(0)]) == pytest.approx((50 + 2 / 1.01) / 2)
    assert blended_accuracy([]) is None


def test_accuracies_per_phase_and_over_the_game() -> None:
    moves = line("e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Bxc6")
    reviews = review_game(moves, evals(0, 0, 0, 0, 30, 10, 100, -200))
    weights = volatility_weights(evals(0, 0, 0, 0, 30, 10, 100, -200))
    assert [r.weight for r in reviews] == weights
    by_ply = {r.ply: r for r in reviews}

    def blend(*plies: int) -> float | None:
        return blended_accuracy([by_ply[p] for p in plies])

    # opening to ply 2, middlegame to ply 5, endgame after
    result = game_accuracies(reviews, 2, 5)
    assert result.white[Phase.OPENING] == pytest.approx(blend(1))
    assert result.white[Phase.MIDDLEGAME] == pytest.approx(blend(3, 5))
    assert result.white[Phase.ENDGAME] == pytest.approx(blend(7))
    assert result.white[Phase.OVERALL] == pytest.approx(blend(1, 3, 5, 7))
    assert result.of(chesscore.BLACK)[Phase.ENDGAME] == pytest.approx(blend(6))
    assert result.black[Phase.OVERALL] == pytest.approx(blend(2, 4, 6))
    # the blunder weighs more than a plain mean would give it
    plain = sum(by_ply[p].accuracy for p in (1, 3, 5, 7)) / 4
    overall = result.white[Phase.OVERALL]
    assert overall is not None and overall < plain
    short = game_accuracies(reviews[:1], 2, 5)  # Black never moved, White only in the opening
    assert short.white[Phase.MIDDLEGAME] is None and short.white[Phase.ENDGAME] is None
    assert all(value is None for value in short.black.values())
    assert list(short.white) == list(Phase)


def test_the_book_counts_the_players_moves_and_the_opponents_good_ones() -> None:
    moves = line("e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Bxc6")
    # Black's 3… a6 is an inaccuracy and White's 4. Bxc6 a blunder, both in a 7-ply book
    reviews = review_game(moves, evals(0, 0, 0, 0, 30, 10, 100, -200))
    booked = apply_book(reviews, 7, chesscore.WHITE)
    assert [r.book for r in booked] == [True, True, True, True, True, False, True]
    assert [r.kind for r in booked] == [r.kind for r in reviews]  # the engine's, untouched
    assert booked[6].kind is MoveKind.BLUNDER and booked[6].counted_kind is MoveKind.BOOK
    assert booked[6].counted_accuracy == 100 and booked[6].accuracy == reviews[6].accuracy
    assert booked[5].counted_kind is MoveKind.INACCURACY  # the opponent's error stays one
    assert booked[5].counted_accuracy == reviews[5].accuracy
    counts = count_reviews(booked)
    assert counts.white[MoveKind.BOOK] == 4 and counts.white[MoveKind.BLUNDER] == 0
    assert counts.black[MoveKind.BOOK] == 2 and counts.black[MoveKind.INACCURACY] == 1
    assert count_reviews(reviews).white[MoveKind.BOOK] == 0  # never without a book
    # as Black: Black's inaccuracy is book, White's blunder is not
    as_black = apply_book(reviews, 7, chesscore.BLACK)
    assert as_black[5].book and not as_black[6].book
    # only the first plies
    assert [r.book for r in apply_book(reviews, 2, chesscore.WHITE)] == [True, True] + [False] * 5
    accuracies = game_accuracies(booked, 10, 50)
    assert accuracies.white[Phase.OVERALL] == 100
    assert accuracies.black[Phase.OVERALL] == pytest.approx(blended_accuracy(booked[1::2]))


def test_evals_must_cover_every_position() -> None:
    with pytest.raises(ValueError):
        review_game(line("e4"), evals(0))

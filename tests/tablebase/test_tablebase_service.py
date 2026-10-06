"""Tablebase facts, 50-move handling and opponent policies (SPEC §12), on the dev cache.

Skipped, with the reason, when `scripts/fetch_tablebases.py` has not been run.
"""

import random
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chess
import pytest

from chess_puzzle_trainer.tablebase import MoveEval, Result, TablebaseService, Unsupported

DEV_CACHE = Path(__file__).resolve().parents[2] / "data" / "syzygy"
"""Where `scripts/fetch_tablebases.py` puts the 3-4-5 piece set (SPEC §12.2)."""


@pytest.fixture(scope="session")
def tb() -> Iterator[TablebaseService]:
    if not DEV_CACHE.is_dir() or not any(DEV_CACHE.glob("*.rtbz")):
        pytest.skip(f"no dev tablebase cache at {DEV_CACHE}: run scripts/fetch_tablebases.py")
    with TablebaseService(DEV_CACHE) as service:
        yield service


@pytest.fixture
def load(tb: TablebaseService) -> Callable[[str], chess.Board]:
    """Builds the board for a FEN; skips the test if the dev cache lacks a table it needs."""

    def make(fen: str) -> chess.Board:
        board = chess.Board(fen)
        problem = tb.unsupported(board)
        if isinstance(problem, Unsupported):
            pytest.skip(f"dev cache incomplete for {fen}: {problem.detail}")
        return board

    return make


M = chess.Move.from_uci

Loader = Callable[[str], chess.Board]

KBN_LONGEST = "8/8/k7/8/8/2B5/N7/7K b - - 0 1"  # black to move, DTZ -63


def evals(tb: TablebaseService, board: chess.Board) -> list[MoveEval]:
    moves = tb.classify_moves(board)
    assert not isinstance(moves, Unsupported)
    return moves


def preserving(tb: TablebaseService, board: chess.Board) -> list[chess.Move]:
    moves = tb.result_preserving_moves(board)
    assert not isinstance(moves, Unsupported)
    return moves


def result_of(tb: TablebaseService, board: chess.Board) -> Result:
    outcome = tb.result(board)
    assert isinstance(outcome, Result)
    return outcome


# --- classical facts ------------------------------------------------------------------------


def test_kpvk_king_on_a_key_square_wins_whoever_moves(tb: TablebaseService, load: Loader) -> None:
    white_moves = load("4k3/8/4K3/4P3/8/8/8/8 w - - 0 1")
    black_moves = load("4k3/8/4K3/4P3/8/8/8/8 b - - 0 1")
    assert result_of(tb, white_moves) is Result.WIN
    assert result_of(tb, black_moves) is Result.LOSS


def test_kpvk_opposition_decides(tb: TablebaseService, load: Loader) -> None:
    # Kings on e3 and e5: the side to move has lost the opposition.
    assert result_of(tb, load("8/8/8/4k3/8/4K3/4P3/8 w - - 0 1")) is Result.DRAW
    assert result_of(tb, load("8/8/8/4k3/8/4K3/4P3/8 b - - 0 1")) is Result.LOSS


def test_kpvk_pawn_in_front_of_its_king_draws(tb: TablebaseService, load: Loader) -> None:
    assert result_of(tb, load("8/4k3/8/4P3/4K3/8/8/8 w - - 0 1")) is Result.DRAW


def test_krvk_stalemate_trap(tb: TablebaseService, load: Loader) -> None:
    board = load("4R3/8/8/8/8/8/8/k1K5 w - - 0 1")
    by_move = {e.move: e for e in evals(tb, board)}
    assert by_move[M("e8e2")].result is Result.DRAW  # stalemates the lone king
    assert by_move[M("e8a8")].result is Result.WIN  # mates instead
    assert by_move[M("e8a8")].dtz == 1
    assert result_of(tb, board) is Result.WIN
    assert M("e8e2") not in preserving(tb, board)


def test_kqvkr_is_a_win(tb: TablebaseService, load: Loader) -> None:
    board = load("2k5/8/8/8/8/8/r7/Q1K5 w - - 0 1")
    assert result_of(tb, board) is Result.WIN
    far = load("8/8/3k4/8/8/8/1r6/Q1K5 w - - 0 1")
    assert result_of(tb, far) is Result.WIN
    dtz = tb.probe_dtz(far)
    assert isinstance(dtz, int)
    assert 0 < dtz <= 100


def test_kbnvk_has_a_long_dtz(tb: TablebaseService, load: Loader) -> None:
    board = load(KBN_LONGEST)
    assert tb.probe_dtz(board) == -63
    assert tb.probe_wdl(board) == -2
    assert result_of(tb, board) is Result.LOSS


# --- terminal positions ---------------------------------------------------------------------


def test_checkmate_stalemate_and_dead_positions(tb: TablebaseService, load: Loader) -> None:
    mated = load("k7/1Q6/1K6/8/8/8/8/8 b - - 0 1")
    assert result_of(tb, mated) is Result.LOSS
    assert tb.probe_wdl(mated) == -2
    assert tb.classify_moves(mated) == []
    stalemate = load("k7/2Q5/1K6/8/8/8/8/8 b - - 0 1")
    assert result_of(tb, stalemate) is Result.DRAW
    assert tb.classify_moves(stalemate) == []
    dead = load("8/8/8/8/8/2k5/8/K1B5 w - - 0 1")
    assert result_of(tb, dead) is Result.DRAW
    assert tb.result_preserving_moves(mated) == []
    assert tb.best_defense(mated, random.Random(0)) is None
    assert tb.trickiest_try(mated, random.Random(0)) is None


def test_mate_in_one_is_a_win_with_dtz_one(tb: TablebaseService, load: Loader) -> None:
    board = load("k7/8/1K6/8/8/8/7Q/8 w - - 0 1")
    mate = next(e for e in evals(tb, board) if e.move == M("h2h8"))
    assert (mate.result, mate.dtz) == (Result.WIN, 1)


def test_a_dead_position_after_a_capture_is_a_draw(tb: TablebaseService, load: Loader) -> None:
    board = load("8/8/8/8/8/2k5/1b6/K1B5 w - - 0 1")
    capture = next(e for e in evals(tb, board) if e.move == M("c1b2"))
    assert capture.result is Result.DRAW


# --- 50-move rule ---------------------------------------------------------------------------


def test_the_halfmove_clock_turns_wins_and_losses_into_draws(
    tb: TablebaseService, load: Loader
) -> None:
    # Raw DTZ -63: lost while clock + 63 <= 100, i.e. up to clock 37.
    for clock, expected in ((0, Result.LOSS), (37, Result.LOSS), (38, Result.DRAW)):
        board = load(KBN_LONGEST)
        board.halfmove_clock = clock
        assert result_of(tb, board) is expected, clock
        assert tb.probe_dtz(board) == -63  # the raw probes ignore the clock


def test_a_win_is_a_draw_once_the_clock_leaves_too_little_time(
    tb: TablebaseService, load: Loader
) -> None:
    board = load("8/8/k7/8/8/2B5/N7/7K w - - 0 1")
    dtz = tb.probe_dtz(board)
    assert isinstance(dtz, int)
    assert 0 < dtz <= 100
    board.halfmove_clock = 100 - dtz
    assert result_of(tb, board) is Result.WIN
    board.halfmove_clock = 101 - dtz
    assert result_of(tb, board) is Result.DRAW


def test_classified_moves_use_the_clock_after_the_move(tb: TablebaseService, load: Loader) -> None:
    board = load("8/8/k7/8/8/2B5/N7/7K w - - 0 1")
    fresh = evals(tb, board)
    winning = [e for e in fresh if e.result is Result.WIN]
    assert winning
    best = min(winning, key=lambda e: e.dtz)
    # After the best move the opponent is lost in `best.dtz - 1` more plies at clock 1.
    board.halfmove_clock = 100 - best.dtz
    assert next(e for e in evals(tb, board) if e.move == best.move).result is Result.WIN
    board.halfmove_clock = 100 - best.dtz + 1
    assert next(e for e in evals(tb, board) if e.move == best.move).result is Result.DRAW


def test_with_a_spent_clock_every_move_preserves_the_draw(
    tb: TablebaseService, load: Loader
) -> None:
    board = load("8/8/k7/8/8/2B5/N7/7K w - - 0 1")
    assert result_of(tb, board) is Result.WIN
    board.halfmove_clock = 99
    assert result_of(tb, board) is Result.DRAW
    assert tb.result_preserving_moves(board) == list(board.legal_moves)


def test_a_zeroing_move_resets_the_clock(tb: TablebaseService, load: Loader) -> None:
    # Winning KQvKR by capturing the rook: the clock restarts, so it is still a win at 99.
    board = load("2k5/8/8/8/8/8/r7/Q1K5 w - - 99 80")
    capture = next(e for e in evals(tb, board) if e.move == M("a1a2"))
    assert capture.result is Result.WIN


# --- en passant -----------------------------------------------------------------------------


def test_en_passant_is_taken_into_account(tb: TablebaseService, load: Loader) -> None:
    # Black's d7-d5 allows exd6 e.p., which wins; without the e.p. right it would draw.
    board = load("8/3p3k/8/4P3/8/8/8/5K2 b - - 0 1")
    push = next(e for e in evals(tb, board) if e.move == M("d7d5"))
    assert push.result is Result.LOSS
    after = board.copy()
    after.push(M("d7d5"))
    assert after.has_legal_en_passant()
    assert result_of(tb, after) is Result.WIN
    after.ep_square = None
    assert result_of(tb, after) is Result.DRAW
    assert M("d7d5") not in preserving(tb, board)


# --- opponent policies ----------------------------------------------------------------------


def test_result_preserving_moves_keep_the_result(tb: TablebaseService, load: Loader) -> None:
    board = load(KBN_LONGEST.replace(" b ", " w "))
    keep = tb.result_preserving_moves(board)
    assert isinstance(keep, list)
    assert keep
    for move in keep:
        child = board.copy()
        child.push(move)
        assert result_of(tb, child) is Result.LOSS
    assert len(keep) < board.legal_moves.count()  # some moves throw the win away


def test_best_defense_picks_the_longest_resistance(tb: TablebaseService, load: Loader) -> None:
    board = load(KBN_LONGEST)
    moves = evals(tb, board)
    assert {e.result for e in moves} == {Result.LOSS}
    longest = min(e.dtz for e in moves)
    assert longest == -63
    assert len({e.dtz for e in moves}) > 1
    for seed in range(10):
        pick = tb.best_defense(board, random.Random(seed))
        assert isinstance(pick, MoveEval)
        assert pick.dtz == longest


def test_best_defense_prefers_a_better_result_over_a_longer_loss(
    tb: TablebaseService, load: Loader
) -> None:
    board = load("8/8/8/8/8/k7/1R6/3K4 b - - 0 1")  # the rook hangs: Kxb2 draws, the rest lose
    moves = evals(tb, board)
    assert {e.result for e in moves} == {Result.DRAW, Result.LOSS}
    for seed in range(5):
        pick = tb.best_defense(board, random.Random(seed))
        assert isinstance(pick, MoveEval)
        assert (pick.move, pick.result) == (M("a3b2"), Result.DRAW)


def test_best_defense_is_seedable_and_random_among_ties(tb: TablebaseService, load: Loader) -> None:
    board = load("8/4k3/8/4P3/4K3/8/8/8 w - - 0 1")  # drawn: many equal moves
    same = {tb.best_defense(board, random.Random(5)) for _ in range(5)}
    assert len(same) == 1
    varied = {tb.best_defense(board, random.Random(seed)) for seed in range(40)}
    assert len(varied) > 1


def worsening_replies(tb: TablebaseService, board: chess.Board, move: chess.Move) -> int:
    """Independent count from raw WDL (clock 0 throughout): replies worse than the best one."""

    def value(position: chess.Board) -> int:
        wdl = tb.probe_wdl(position)
        assert isinstance(wdl, int)
        return (wdl > 0) - (wdl < 0) if abs(wdl) == 2 else 0

    child = board.copy()
    child.push(move)
    scores = []
    for reply in child.legal_moves:
        grandchild = child.copy()
        grandchild.push(reply)
        if grandchild.is_checkmate():
            scores.append(1)
        elif grandchild.is_stalemate():
            scores.append(0)
        else:
            scores.append(-value(grandchild))
    return sum(1 for s in scores if s < max(scores))


@pytest.mark.parametrize(
    ("fen", "best_moves", "worsening"),
    [
        # Black's king can walk into lost positions after the king moves to d5/f5.
        ("8/4k3/8/4P3/4K3/8/8/8 w - - 0 1", {"e4d5", "e4f5"}, 4),
        ("8/8/8/4k3/8/4K3/4P3/8 w - - 0 1", {"e3d3", "e3f3"}, 5),
    ],
)
def test_trickiest_try_counts_worsening_replies(
    tb: TablebaseService, fen: str, best_moves: set[str], worsening: int, load: Loader
) -> None:
    board = load(fen)
    keep = tb.result_preserving_moves(board)
    assert isinstance(keep, list)
    counts = {m.uci(): worsening_replies(tb, board, m) for m in keep}
    assert {uci for uci, n in counts.items() if n == worsening} == best_moves
    assert max(counts.values()) == worsening
    picks = set()
    for seed in range(30):
        pick = tb.trickiest_try(board, random.Random(seed))
        assert isinstance(pick, MoveEval)
        picks.add(pick.move.uci())
    assert picks == best_moves  # both tied moves occur, nothing else


def test_trickiest_try_only_considers_result_preserving_moves(
    tb: TablebaseService, load: Loader
) -> None:
    board = load("8/4k3/8/4P3/4K3/8/8/8 w - - 0 1")
    keep = tb.result_preserving_moves(board)
    assert isinstance(keep, list)
    for seed in range(10):
        pick = tb.trickiest_try(board, random.Random(seed))
        assert isinstance(pick, MoveEval)
        assert pick.move in keep


def test_trickiest_try_breaks_ties_by_dtz(tb: TablebaseService, load: Loader) -> None:
    # Mate in one is available among several winning moves with no tricks to play: the
    # smallest signed DTZ is the quickest win.
    board = load("k7/8/1K6/8/8/8/7Q/8 w - - 0 1")
    pick = tb.trickiest_try(board, random.Random(0))
    assert isinstance(pick, MoveEval)
    assert pick.result is Result.WIN
    assert pick.dtz == min(e.dtz for e in evals(tb, board) if e.result is Result.WIN)


# --- threads --------------------------------------------------------------------------------


def test_concurrent_use_matches_sequential_use(tb: TablebaseService, load: Loader) -> None:
    fens = [
        "4k3/8/4K3/4P3/8/8/8/8 w - - 0 1",
        KBN_LONGEST,
        "8/4k3/8/4P3/4K3/8/8/8 w - - 0 1",
        "2k5/8/8/8/8/8/r7/Q1K5 w - - 0 1",
        "8/3p3k/8/4P3/8/8/8/5K2 b - - 0 1",
    ]
    boards = [load(fen) for fen in fens]
    expected = [tb.classify_moves(b) for b in boards]

    def work(index: int) -> object:
        board = boards[index % len(boards)]
        tb.trickiest_try(board, random.Random(index))
        return tb.classify_moves(board)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(work, range(40)))
    for index, outcome in enumerate(results):
        assert outcome == expected[index % len(boards)]
    # The caller's boards were not touched.
    assert [b.fen() for b in boards] == [chess.Board(fen).fen() for fen in fens]

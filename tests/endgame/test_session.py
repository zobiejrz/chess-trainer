"""The rules of one endgame position (src/chess_trainer/endgames/session.py)."""

import random
from pathlib import Path
from typing import cast

import chess
import chess.syzygy
import pytest

from chess_trainer.clock import ManualClock
from chess_trainer.endgames import (
    EndgameSession,
    Goal,
    GoalKind,
    Outcome,
    Phase,
    Role,
    SessionError,
    Verdict,
    choose_reply,
    transform,
)
from chess_trainer.endgames.codec import EndgamePosition
from chess_trainer.endgames.pick import PickedPosition
from chess_trainer.tablebase import (
    MoveEval,
    Result,
    TablebaseService,
    Unsupported,
    UnsupportedReason,
)

QUEEN = chess.QUEEN
PROMOTE = Goal(GoalKind.PROMOTE, piece=QUEEN)
MATE = Goal(GoalKind.MATE)

KPK_WIN = "7k/8/8/P7/1K6/8/8/8 w - - 0 1"  # White wins; a6 or any king move keeps it
KPK_DRAW = "8/2K5/8/Pk6/8/8/8/8 b - - 0 1"  # Black to move: Ka6 / Kxa5 hold, the rest lose
KQK_MATE = "k7/8/1K6/8/8/8/8/6Q1 w - - 0 1"  # Qg8# wins at once; Qg3 / Qh2 / Kc7 only draw
PROMOTES = "8/P6k/8/8/8/8/8/K7 w - - 0 1"


def picked(
    fen: str,
    role: Role,
    goal: Goal,
    *,
    budget: int | None = None,
    optimal: int = 3,
    hint_key: str | None = None,
    flip: bool = False,
    swap: bool = False,
) -> PickedPosition:
    stored = EndgamePosition(
        chess.Board(fen), "theme", role, goal, optimal, budget, False, hint_key
    )
    return transform(stored, flip=flip, swap=swap)


def phase_of(s: EndgameSession) -> Phase:
    """The phase, read afresh (so a type checker does not remember an earlier assert)."""
    return s.phase


def as_service(spy: "Spy") -> TablebaseService:
    return cast(TablebaseService, spy)


def session(
    tb: TablebaseService, clock: ManualClock, position: PickedPosition, seed: int = 1
) -> EndgameSession:
    return EndgameSession(tb, position, clock, random.Random(seed))


def play_hints(s: EndgameSession) -> None:
    """One user move that the tablebases like, then the opponent's reply."""
    hint = s.hint()
    assert hint is not None
    hint = s.hint()  # level 2 names the move
    assert hint is not None
    assert hint.move is not None
    assert s.try_move(hint.move).accepted
    if phase_of(s) is Phase.OPPONENT_TO_MOVE:
        reply = s.compute_reply()
        assert reply is not None
        s.apply_reply(reply)


# --- classification and takeback ---------------------------------------------------------------


def test_a_result_preserving_move_is_correct_and_played(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9))
    assert phase_of(s) is Phase.USER_TO_MOVE and s.user_color == chess.WHITE
    report = s.try_move(chess.Move.from_uci("b4c5"))
    assert report.accepted and report.verdict is Verdict.CORRECT and report.result is Result.WIN
    assert s.board.piece_at(chess.C5) == chess.Piece(chess.KING, chess.WHITE)
    assert (s.user_moves, s.attempts, s.mistakes) == (1, 1, 0)
    assert phase_of(s) is Phase.OPPONENT_TO_MOVE


@pytest.mark.parametrize(
    ("fen", "role", "goal", "move", "verdict", "result"),
    [
        (KQK_MATE, Role.ATTACK, MATE, "g1g3", Verdict.DRAWS, Result.DRAW),
        (KQK_MATE, Role.ATTACK, MATE, "b6c7", Verdict.DRAWS, Result.DRAW),
        (KPK_DRAW, Role.DEFEND, Goal(GoalKind.HOLD, moves=3), "b5c5", Verdict.LOSES, Result.LOSS),
    ],
)
def test_a_wrong_move_is_named_for_what_it_throws_away_and_is_not_played(
    tb: TablebaseService,
    clock: ManualClock,
    fen: str,
    role: Role,
    goal: Goal,
    move: str,
    verdict: Verdict,
    result: Result,
) -> None:
    s = session(tb, clock, picked(fen, role, goal, budget=5 if role is Role.ATTACK else None))
    before = s.board.fen()
    report = s.try_move(chess.Move.from_uci(move))
    assert not report.accepted
    assert (report.verdict, report.result) == (verdict, result)
    assert s.board.fen() == before  # taken back: the position is as it was
    assert phase_of(s) is Phase.USER_TO_MOVE and s.user_moves == 0
    assert (s.attempts, s.mistakes) == (1, 1)


def test_after_a_takeback_a_retry_is_required_and_counted(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KQK_MATE, Role.ATTACK, MATE, budget=3))
    assert not s.try_move(chess.Move.from_uci("g1g3")).accepted
    assert phase_of(s) is Phase.USER_TO_MOVE and s.outcome is None
    assert s.try_move(chess.Move.from_uci("g1g8")).accepted  # Qg8# mates
    assert s.outcome is Outcome.SUCCESS
    summary = s.summary()
    assert (summary.attempts, summary.mistakes, summary.user_moves) == (2, 1, 1)
    assert summary.accuracy == 0.5


def test_an_illegal_move_or_a_move_out_of_turn_is_a_programming_error(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9))
    with pytest.raises(ValueError):
        s.try_move(chess.Move.from_uci("a5a8"))
    s.try_move(chess.Move.from_uci("b4c5"))
    with pytest.raises(RuntimeError):
        s.try_move(chess.Move.from_uci("c5c6"))


# --- the opponent --------------------------------------------------------------------------------


class Spy:
    """Wraps the real service and records which opponent policy is used."""

    def __init__(self, real: TablebaseService) -> None:
        self.real = real
        self.calls: list[str] = []

    def best_defense(self, board: chess.Board, rng: random.Random):  # type: ignore[no-untyped-def]
        self.calls.append("best_defense")
        return self.real.best_defense(board, rng)

    def trickiest_try(self, board: chess.Board, rng: random.Random):  # type: ignore[no-untyped-def]
        self.calls.append("trickiest_try")
        return self.real.trickiest_try(board, rng)

    def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
        return getattr(self.real, name)


def test_the_opponent_resists_longest_when_the_user_wins_and_tries_tricks_when_defending(
    tb: TablebaseService,
) -> None:
    spy = Spy(tb)
    win = choose_reply(
        as_service(spy), chess.Board("7k/8/8/P7/2K5/8/8/8 b - - 0 1"), Role.ATTACK, random.Random(1)
    )
    draw = choose_reply(
        as_service(spy), chess.Board("8/2K5/8/Pk6/8/8/8/8 w - - 0 1"), Role.DEFEND, random.Random(1)
    )
    assert spy.calls == ["best_defense", "trickiest_try"]
    assert win is not None and draw is not None


def test_the_session_picks_the_policy_from_the_role(
    tb: TablebaseService, clock: ManualClock
) -> None:
    for role, goal, fen, policy in (
        (Role.ATTACK, PROMOTE, KPK_WIN, "best_defense"),
        (Role.DEFEND, Goal(GoalKind.HOLD, moves=5), KPK_DRAW, "trickiest_try"),
    ):
        spy = Spy(tb)
        position = picked(fen, role, goal, budget=9 if role is Role.ATTACK else None)
        s = EndgameSession(as_service(spy), position, clock)
        hint = s.hint()
        assert hint is not None and hint.square is not None
        hint = s.hint()
        assert hint is not None and hint.move is not None
        s.try_move(hint.move)
        s.compute_reply()
        assert spy.calls == [policy]


def test_the_reply_is_deterministic_for_a_seed_and_legal(
    tb: TablebaseService, clock: ManualClock
) -> None:
    replies = []
    for _ in range(2):
        s = session(tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9), seed=7)
        s.try_move(chess.Move.from_uci("b4c5"))
        request = s.reply_request()
        assert request.role is Role.ATTACK
        replies.append(s.compute_reply())
    assert replies[0] == replies[1] and replies[0] is not None
    s = session(tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9))
    s.try_move(chess.Move.from_uci("b4c5"))
    s.apply_reply(s.compute_reply() or chess.Move.null())
    assert phase_of(s) is Phase.USER_TO_MOVE and len(s.history) == 2


def test_when_the_opponent_is_to_move_first_it_replies_before_the_user(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_WIN.replace(" w ", " b "), Role.ATTACK, PROMOTE, budget=9))
    assert phase_of(s) is Phase.OPPONENT_TO_MOVE
    with pytest.raises(RuntimeError):
        s.try_move(chess.Move.from_uci("b4c5"))
    reply = s.compute_reply()
    assert reply is not None
    s.apply_reply(reply)
    assert phase_of(s) is Phase.USER_TO_MOVE
    with pytest.raises(RuntimeError):
        s.apply_reply(chess.Move.from_uci("h8g8"))  # it is the user's turn again


def test_the_refutation_is_the_opponents_best_reply_to_the_mistake(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_DRAW, Role.DEFEND, Goal(GoalKind.HOLD, moves=3)))
    mistake = chess.Move.from_uci("b5c5")
    assert not s.try_move(mistake).accepted
    reply = s.refutation(mistake)
    assert reply is not None
    after = s.board.copy()
    after.push(mistake)
    assert after.is_legal(reply)
    after.push(reply)
    # the refuting move keeps White's win: after it Black (to move) is lost
    assert tb.result(after) is Result.LOSS


# --- ending --------------------------------------------------------------------------------------


def test_exceeding_the_budget_fails_with_the_figures_to_explain_it(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=1, optimal=7))
    assert s.try_move(chess.Move.from_uci("b4c5")).accepted  # right, but the goal is not met
    assert s.over and s.outcome is Outcome.OUT_OF_MOVES
    summary = s.summary()
    assert (summary.optimal_length, summary.budget, summary.user_moves) == (7, 1, 1)


def test_meeting_the_goal_on_the_last_budgeted_move_succeeds(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KQK_MATE, Role.ATTACK, MATE, budget=1, optimal=1))
    s.try_move(chess.Move.from_uci("g1g8"))
    assert s.outcome is Outcome.SUCCESS


def test_a_promotion_meets_a_promote_goal(tb: TablebaseService, clock: ManualClock) -> None:
    s = session(tb, clock, picked(PROMOTES, Role.ATTACK, PROMOTE, budget=3, optimal=1))
    assert s.try_move(chess.Move.from_uci("a7a8q")).accepted
    assert s.outcome is Outcome.SUCCESS


def test_hold_n_succeeds_after_n_correct_moves_and_not_before(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_DRAW, Role.DEFEND, Goal(GoalKind.HOLD, moves=2), optimal=2))
    assert s.budget is None  # a hold goal has no budget
    assert s.try_move(chess.Move.from_uci("b5a6")).accepted
    assert not s.over and phase_of(s) is Phase.OPPONENT_TO_MOVE
    reply = s.compute_reply()
    assert reply is not None
    s.apply_reply(reply)
    assert phase_of(s) is Phase.USER_TO_MOVE
    play_hints(s)  # the second correct move
    assert s.outcome is Outcome.SUCCESS and s.user_moves == 2


def test_a_defender_who_captures_the_last_pawn_has_held_the_draw(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_DRAW, Role.DEFEND, Goal(GoalKind.HOLD, moves=5)))
    assert s.try_move(chess.Move.from_uci("b5a5")).accepted  # KvK: nothing left to win
    assert s.outcome is Outcome.SUCCESS


def test_a_fivefold_repetition_does_not_end_a_won_position(
    tb: TablebaseService, clock: ManualClock
) -> None:
    """Only mate, stalemate and dead positions end a position by the rules (§12.11): an
    attacker who shuffles into a fivefold repetition has not won anything."""
    s = session(tb, clock, picked("4k3/8/8/8/8/8/8/3QK3 w - - 0 1", Role.ATTACK, MATE))
    for _ in range(4):
        for user, reply in (("d1d2", "e8e7"), ("d2d1", "e7e8")):
            assert s.try_move(chess.Move.from_uci(user)).accepted
            s.apply_reply(chess.Move.from_uci(reply))
    assert s.board.is_fivefold_repetition()
    assert not s.over and phase_of(s) is Phase.USER_TO_MOVE
    while not s.over:  # the win is still there: finish it
        play_hints(s)
    assert s.outcome is Outcome.SUCCESS and s.board.is_checkmate()


def test_resigning_fails_and_the_summary_reports_time_and_accuracy(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9))
    clock.advance(seconds=42)
    s.resign()
    assert s.outcome is Outcome.RESIGNED and s.over
    summary = s.summary()
    assert summary.elapsed_ms == 42_000 and summary.accuracy is None
    clock.advance(seconds=10)
    assert s.summary().elapsed_ms == 42_000  # the clock stops when it is over
    s.resign()  # idempotent
    assert s.outcome is Outcome.RESIGNED


def test_the_summary_of_a_running_position_is_not_available(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9))
    with pytest.raises(RuntimeError):
        s.summary()


# --- hints ---------------------------------------------------------------------------------------


def test_hints_escalate_from_a_piece_to_a_move_and_are_counted_once_per_level(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9))
    first = s.hint()
    assert first is not None and first.level == 1
    assert first.square is not None and first.move is None and first.text_key is None
    assert s.hints_used == 1
    second = s.hint()
    assert second is not None and second.level == 2 and second.move is not None
    assert second.move.from_square == first.square  # level 2 is a move of the piece level 1 showed
    assert s.hints_used == 2
    again = s.hint()
    assert again is not None and again.level == 2 and s.hints_used == 2  # asking again is free
    assert s.try_move(second.move).accepted  # the hinted move is result-preserving
    s.apply_reply(s.compute_reply() or chess.Move.null())
    assert s.hint() is not None and s.hints_used == 3  # a new move starts again at level 1


def test_hints_are_counted_per_level_for_the_statistics(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9))
    s.hint()
    second = s.hint()
    s.hint()  # asking again is free
    assert (s.hints_level1, s.hints_level2, s.hints_used) == (1, 1, 2)
    assert second is not None and second.move is not None
    s.try_move(second.move)
    s.apply_reply(s.compute_reply() or chess.Move.null())
    s.hint()  # the next move starts again at level 1
    assert (s.hints_level1, s.hints_level2) == (2, 1)
    s.resign()
    summary = s.summary()
    assert (summary.hints_level1, summary.hints_level2, summary.hints_used) == (2, 1, 3)


def test_a_finished_position_reports_its_attempt_for_the_statistics(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KQK_MATE, Role.ATTACK, MATE, budget=3, optimal=1))
    s.hint()  # one level-1 hint
    assert not s.try_move(chess.Move.from_uci("g1g3")).accepted  # one mistake
    clock.advance(seconds=12)
    assert s.try_move(chess.Move.from_uci("g1g8")).accepted
    attempt = s.summary().attempt("some-fen")
    assert attempt.completed and attempt.elapsed_ms == 12_000
    assert (attempt.correct_moves, attempt.attempted_moves) == (1, 2)
    assert (attempt.hints_level1, attempt.hints_level2) == (1, 0)
    assert attempt.featured == "some-fen"
    assert attempt.accuracy == 1 / (2 + 1)  # the hint counts as a mistake


def test_a_failed_position_reports_a_failed_attempt(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=1, optimal=7))
    s.try_move(chess.Move.from_uci("b4c5"))  # right, but the budget was one move
    assert not s.summary().attempt().completed
    resigned = session(tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9))
    resigned.resign()
    attempt = resigned.summary().attempt()
    assert not attempt.completed and attempt.accuracy == 0.0  # nothing was played


def test_a_hint_prefers_a_move_that_completes_the_goal_over_a_quicker_dtz(
    tb: TablebaseService, clock: ManualClock
) -> None:
    """DTZ counts plies to the next capture, not to mate: a sacrifice can look as quick."""

    class MateLooksSlow(Spy):
        def classify_moves(self, board: chess.Board):  # type: ignore[no-untyped-def]
            evaluations = self.real.classify_moves(board)
            assert not isinstance(evaluations, Unsupported)
            return [
                MoveEval(e.move, e.result, 9 if e.move == chess.Move.from_uci("g1g8") else 1)
                for e in evaluations
            ]

    s = EndgameSession(
        as_service(MateLooksSlow(tb)), picked(KQK_MATE, Role.ATTACK, MATE, budget=3), clock
    )
    s.hint()
    hint = s.hint()
    assert hint is not None and hint.move == chess.Move.from_uci("g1g8")  # mate, not "quickest"


def test_no_hint_is_given_while_the_opponent_moves_or_after_the_end(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9))
    s.try_move(chess.Move.from_uci("b4c5"))
    assert s.hint() is None and s.hints_used == 0
    s.resign()
    assert s.hint() is None


def test_a_featured_positions_own_text_comes_with_the_level_one_hint(
    tb: TablebaseService, clock: ManualClock
) -> None:
    s = session(
        tb, clock, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9, hint_key="endgames.x.tip")
    )
    first = s.hint()
    assert first is not None and first.text_key == "endgames.x.tip"
    assert first.square is not None and first.move is None  # the piece is still shown
    second = s.hint()
    assert second is not None and second.move is not None  # level 2 is still a move
    assert second.move.from_square == first.square
    assert s.hints_used == 2


# --- transformed positions ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("flip", "swap"), [(False, False), (True, False), (False, True), (True, True)]
)
@pytest.mark.parametrize(
    ("fen", "role", "goal"),
    [
        (KPK_WIN, Role.ATTACK, PROMOTE),
        (KQK_MATE, Role.ATTACK, MATE),
        (KPK_DRAW, Role.DEFEND, Goal(GoalKind.HOLD, moves=3)),
    ],
)
def test_transformed_positions_are_judged_like_the_stored_one(
    tb: TablebaseService,
    clock: ManualClock,
    fen: str,
    role: Role,
    goal: Goal,
    flip: bool,
    swap: bool,
) -> None:
    stored = session(tb, clock, picked(fen, role, goal, budget=9 if role is Role.ATTACK else None))
    moved = session(
        tb,
        clock,
        picked(fen, role, goal, budget=9 if role is Role.ATTACK else None, flip=flip, swap=swap),
    )
    assert moved.user_color == (stored.user_color if not swap else not stored.user_color)

    def verdicts(s: EndgameSession) -> list[Verdict]:
        # judge every legal move without keeping any of them
        out = []
        for move in list(s.board.legal_moves):
            probe = EndgameSession(tb, s.picked, clock, random.Random(0))
            out.append(probe.try_move(move).verdict)
        return sorted(out, key=lambda v: v.value)

    assert verdicts(moved) == verdicts(stored)
    hint = moved.hint()
    assert hint is not None
    hint = moved.hint()
    assert hint is not None and hint.move is not None
    assert moved.try_move(hint.move).accepted


@pytest.mark.parametrize(
    ("flip", "swap"), [(False, False), (True, False), (False, True), (True, True)]
)
def test_a_convert_goal_follows_the_colour_swap(
    tb: TablebaseService, clock: ManualClock, flip: bool, swap: bool
) -> None:
    """Winning the rook reaches KQvK; after a colour swap the same ending is KvKQ."""
    fork = "8/8/8/8/6k1/8/8/KQ2r3 w - - 0 1"
    goal = Goal(GoalKind.CONVERT, material="KQvK")
    s = session(
        tb, clock, picked(fork, Role.ATTACK, goal, budget=5, optimal=1, flip=flip, swap=swap)
    )
    assert s.goal.material == ("KvKQ" if swap else "KQvK")
    capture = next(
        m
        for m in s.board.legal_moves
        if s.board.is_capture(m) and s.board.piece_type_at(m.from_square) == chess.QUEEN
    )
    assert s.try_move(capture).accepted
    assert s.outcome is Outcome.SUCCESS


# --- robustness ----------------------------------------------------------------------------------


def test_missing_tables_are_a_session_error_not_a_crash(tmp_path: Path, clock: ManualClock) -> None:
    empty = TablebaseService(tmp_path)
    with pytest.raises(SessionError, match="missing tables"):
        EndgameSession(empty, picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9), clock)


def test_a_service_that_gives_up_midway_is_a_session_error(
    tb: TablebaseService, clock: ManualClock
) -> None:
    class Failing(Spy):
        def classify_moves(self, board: chess.Board) -> Unsupported:
            return Unsupported(UnsupportedReason.MISSING_TABLES, "KQvK")

    s = EndgameSession(
        as_service(Failing(tb)), picked(KPK_WIN, Role.ATTACK, PROMOTE, budget=9), clock
    )
    with pytest.raises(SessionError, match="KQvK"):
        s.try_move(chess.Move.from_uci("b4c5"))

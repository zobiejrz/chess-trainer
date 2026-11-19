"""The rated-endgame attempt state machine (SPEC §12.10; endgames DESIGN §9): completion,
decision, failures, stall rule, unrated play after a failure, leaving, retry."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.endgames.attempt import (
    HOLD_MOVES,
    STALL_FAIL,
    STALL_WARN,
    Attempt,
    AttemptError,
    Decision,
    Phase,
    Serving,
    pool_target,
    stored_target,
)
from chess_trainer.endgames.judge import MATE_SCORE, Check, game_end
from chess_trainer.endgames.opponent import OpponentReply, Source
from chess_trainer.endgames.pool import Target, read_pool
from chess_trainer.endgames.turn import TurnResult
from chess_trainer.storage.endgame_attempts import (
    AttemptResult,
    EndgameAttempt,
    Mode,
    Outcome,
    Reason,
)
from chess_trainer.storage.endgame_attempts import Target as StoredTarget
from chess_trainer.tablebase.service import Result

SMALL_POOL = Path(__file__).resolve().parents[1] / "data" / "endgame_pool" / "small.wpend"
ROOK_ENDING = "7k/8/8/8/8/8/8/R3K3 w - - 0 1"
"""KR v K, White (the user) to move: plenty of quiet moves."""
PID = bytes(range(16))
GOOD = Check(500)
BEST = chesscore.Move.from_uci("a1a7")
START = Check(500, best=BEST)


class Ticks:
    """A monotonic millisecond clock that moves 1,000 ms per reading."""

    def __init__(self) -> None:
        self.now = 0

    def __call__(self) -> int:
        self.now += 1000
        return self.now


def serving(
    fen: str = ROOK_ENDING,
    *,
    target: Target = Target.WIN,
    user: chesscore.Color = chesscore.WHITE,
    mode: Mode = Mode.NORMAL,
    threshold: int = 85,
) -> Serving:
    return Serving(PID, chesscore.Board(fen), target, user, 1, 1234, mode, 1500, 1480, threshold)


def started(s: Serving | None = None, check: Check = START) -> Attempt:
    attempt = Attempt(s or serving(), Ticks())
    request = attempt.start()
    attempt.apply(TurnResult(request.ply, None, None, check))
    return attempt


def phase(attempt: Attempt) -> Phase:
    """The phase, read anew (mypy keeps a property narrowed by an earlier assert)."""
    return attempt.phase


def quiet_moves(board: chesscore.Board) -> list[chesscore.Move]:
    """Legal moves that neither capture, nor move a pawn, nor end the game, nor repeat."""
    seen = _positions(board)
    found = []
    for move in board.legal_moves:
        if board.is_capture(move) or board.piece_type_at(move.from_square) == chesscore.PAWN:
            continue
        board.push(move)
        quiet = board.legal_moves.count() and game_end(board, chesscore.WHITE) is None
        if quiet and board.epd() not in seen:
            found.append(move)
        board.pop()
    return sorted(found, key=lambda m: m.uci())


def _positions(board: chesscore.Board) -> set[str]:
    work = board.copy()
    found = {work.epd()}
    while work.move_stack:
        work.pop()
        found.add(work.epd())
    return found


def turn(
    attempt: Attempt,
    after: Check = GOOD,
    chance: int | None = 500,
    *,
    move: chesscore.Move | None = None,
    reply: chesscore.Move | None = None,
    position: Check = START,
) -> None:
    """One user move and the opponent's reply, with synthetic checks."""
    board = attempt.board
    move = move or quiet_moves(board)[0]
    request = attempt.play(move)
    assert request is not None and request.board.peek() == move
    board.push(move)
    reply = reply or quiet_moves(board)[0]
    found = OpponentReply(reply, position, chance, 0, Source.SAMPLED)
    attempt.apply(TurnResult(request.ply, after, found, position))


# --- starting ----------------------------------------------------------------------------------


def test_an_attempt_starts_with_the_start_positions_check() -> None:
    attempt = Attempt(serving(), Ticks())
    assert attempt.phase is Phase.STARTING
    request = attempt.start()
    assert request.start and request.ply == 0 and request.user == chesscore.WHITE
    assert attempt.phase is Phase.STARTING  # until the start's check arrives
    with pytest.raises(AttemptError):
        attempt.play(chesscore.Move.from_uci("a1a2"))
    attempt.apply(TurnResult(0, None, None, GOOD))
    assert phase(attempt) is Phase.USER_TO_MOVE
    assert attempt.check == GOOD and attempt.chance is None
    with pytest.raises(AttemptError):
        attempt.start()


def test_when_the_opponent_moves_first_its_reply_comes_with_the_start_but_no_reading() -> None:
    attempt = Attempt(serving(user=chesscore.BLACK), Ticks())
    request = attempt.start()
    reply = chesscore.Move.from_uci("a1a2")
    attempt.apply(
        TurnResult(request.ply, None, OpponentReply(reply, GOOD, 990, 0, Source.SAMPLED), GOOD)
    )
    assert attempt.board.peek() == reply
    assert attempt.chance is None and attempt.completed is None
    assert attempt.phase is Phase.USER_TO_MOVE


def test_turns_are_refused_out_of_order() -> None:
    attempt = started()
    with pytest.raises(AttemptError):
        attempt.play(chesscore.Move.from_uci("h8g8"))  # not the user's piece: illegal
    request = attempt.play(chesscore.Move.from_uci("a1a2"))
    assert request is not None
    with pytest.raises(AttemptError):
        attempt.apply(TurnResult(request.ply + 1, GOOD, None, GOOD))
    with pytest.raises(AttemptError):
        attempt.play(chesscore.Move.from_uci("e1e2"))


# --- completion and the decision ---------------------------------------------------------------


def test_the_chance_reaching_the_threshold_completes_and_next_decides_the_success() -> None:
    attempt = started()
    turn(attempt, chance=849)
    assert attempt.completed is None and not attempt.can_next
    assert not attempt.next()
    turn(attempt, chance=850)
    assert attempt.completed is Reason.CHANCE and attempt.can_next
    assert attempt.decision is None and attempt.record() is None
    turn(attempt, chance=400)  # play on: the chance dips, Next stays
    assert attempt.can_next
    assert attempt.next()
    assert attempt.decision == Decision(Outcome.SUCCESS, Reason.CHANCE, 3, 1000)


def test_the_threshold_is_the_servings() -> None:
    attempt = started(serving(threshold=70))
    turn(attempt, chance=700)
    assert attempt.completed is Reason.CHANCE


def test_a_mate_or_tablebase_win_after_a_user_move_completes_an_attack() -> None:
    attempt = started()
    turn(attempt, after=Check(MATE_SCORE - 5, mate=5), chance=None)
    assert attempt.completed is Reason.MATE
    other = started()
    turn(other, after=Check(MATE_SCORE, tb=Result.WIN), chance=None)
    assert other.completed is Reason.MATE


def test_a_defence_completes_after_ten_moves_held() -> None:
    attempt = started(serving(target=Target.DRAW), Check(0, best=BEST))
    for n in range(1, HOLD_MOVES):
        turn(attempt, after=Check(-250), chance=100)
        assert attempt.held == n and attempt.completed is None
    turn(attempt, after=Check(-250), chance=100)
    assert attempt.held == HOLD_MOVES and attempt.completed is Reason.HELD


def test_a_mistake_fails_also_after_completion() -> None:
    attempt = started()
    turn(attempt, chance=900)
    assert attempt.completed is Reason.CHANCE
    turn(attempt, after=Check(-50))
    assert attempt.decision is not None
    assert attempt.decision.outcome is Outcome.FAILURE and attempt.decision.reason is Reason.MISTAKE
    assert attempt.last_move_mistake and attempt.failed


def test_a_move_after_completion_must_be_judged_before_next() -> None:
    attempt = started()
    turn(attempt, chance=900)
    request = attempt.play(quiet_moves(attempt.board)[0])
    assert request is not None and not attempt.can_next
    attempt.leave()  # leaving after completion records the success, judged or not
    assert attempt.decision is not None and attempt.decision.success


def test_a_hint_fails_the_attempt_and_shows_the_best_move() -> None:
    attempt = started()
    assert attempt.hint() == BEST
    assert attempt.decision is not None and attempt.decision.reason is Reason.HINT
    assert attempt.decision.user_moves == 0
    assert attempt.hint() == BEST  # after the decision hints are free
    assert attempt.decision.reason is Reason.HINT


def test_no_hint_without_a_best_move() -> None:
    attempt = started(check=Check(500))
    assert attempt.hint() is None and attempt.decision is None


def test_a_hint_after_completion_fails() -> None:
    attempt = started()
    turn(attempt, chance=900)
    attempt.hint()
    assert attempt.failed


# --- game ends ---------------------------------------------------------------------------------


def test_a_mating_move_ends_and_decides_the_attempt_at_once() -> None:
    attempt = started(serving("6k1/8/6K1/8/8/8/8/R7 w - - 0 1"))
    assert attempt.play(chesscore.Move.from_uci("a1a8")) is None
    assert attempt.phase is Phase.GAME_OVER
    assert attempt.decision is not None
    assert (
        attempt.decision.outcome is Outcome.SUCCESS and attempt.decision.reason is Reason.GAME_END
    )


def test_a_success_keeps_the_way_completion_was_reached() -> None:
    attempt = started(serving("6k1/8/6K1/8/8/8/R7/8 w - - 0 1"))
    turn(
        attempt,
        after=Check(MATE_SCORE - 3, mate=3),
        move=chesscore.Move.from_uci("a2a3"),
        reply=chesscore.Move.from_uci("g8h8"),
        chance=None,
    )
    assert attempt.completed is Reason.MATE
    attempt.play(chesscore.Move.from_uci("a3a8"))
    assert attempt.decision is not None and attempt.decision.reason is Reason.MATE


def test_a_stalemate_fails_a_win_target_as_drawn_but_holds_a_draw_target() -> None:
    fen = "7k/8/6K1/8/8/8/8/5Q2 w - - 0 1"
    stalemate = chesscore.Move.from_uci("f1f7")
    attack = started(serving(fen))
    attack.play(stalemate)
    assert attack.decision is not None and attack.decision.reason is Reason.DRAWN
    assert attack.failed
    defence = started(serving(fen, target=Target.DRAW))
    defence.play(stalemate)
    assert defence.decision is not None and defence.decision.success
    assert defence.decision.reason is Reason.GAME_END


def test_a_repetition_by_the_opponent_ends_the_game() -> None:
    attempt = started(serving(target=Target.DRAW), Check(0))
    rook = [chesscore.Move.from_uci(u) for u in ("a1a2", "a2a1")]
    king = [chesscore.Move.from_uci(u) for u in ("h8g8", "g8h8")]
    for n in range(4):
        turn(attempt, after=Check(0), move=rook[n % 2], reply=king[n % 2], chance=200)
    end = attempt.game_end
    assert end is not None and end.result is Result.DRAW
    assert attempt.decision is not None and attempt.decision.success


def test_being_mated_fails_as_a_mistake() -> None:
    attempt = started(serving("r6k/8/8/8/8/8/5PPP/6K1 w - - 0 1", target=Target.DRAW), Check(0))
    # The judge saw nothing wrong (its check missed the mate): the game's end decides.
    turn(
        attempt,
        after=Check(0),
        move=chesscore.Move.from_uci("g1h1"),
        reply=chesscore.Move.from_uci("a8a1"),
        chance=None,
    )
    end = attempt.game_end
    assert end is not None and end.result is Result.LOSS
    assert attempt.decision is not None and attempt.decision.reason is Reason.MISTAKE
    assert attempt.phase is Phase.GAME_OVER


# --- the stall rule ----------------------------------------------------------------------------


def test_a_win_target_warns_after_8_moves_without_progress_and_fails_after_16() -> None:
    attempt = started()
    turn(attempt, chance=500)  # the first reading is progress
    for n in range(1, STALL_FAIL):
        turn(attempt, chance=510)  # within the 2-point tolerance
        assert attempt.moves_without_progress == n
        assert attempt.stall_warning is (n >= STALL_WARN)
        assert attempt.decision is None
    turn(attempt, chance=510)
    assert attempt.decision is not None and attempt.decision.reason is Reason.STALL
    assert not attempt.stall_warning


def test_a_new_best_chance_a_capture_or_a_pawn_move_is_progress() -> None:
    attempt = started(serving("7k/8/8/8/8/8/P7/R3K3 w - - 0 1"))
    turn(attempt, chance=500)
    turn(attempt, chance=520)
    assert attempt.moves_without_progress == 1  # +20 is not more than 2 points
    turn(attempt, chance=541)  # more than 2 points above the best (520)
    assert attempt.moves_without_progress == 0
    turn(attempt, chance=300)
    assert attempt.moves_without_progress == 1
    turn(attempt, chance=None, move=chesscore.Move.from_uci("a2a3"))
    assert attempt.moves_without_progress == 0
    turn(attempt, chance=None)  # no reading: the last stands, no progress
    assert attempt.moves_without_progress == 1


def test_defences_have_no_stall_rule() -> None:
    attempt = started(serving(target=Target.DRAW), Check(0))
    for _ in range(HOLD_MOVES - 1):
        turn(attempt, after=Check(0), chance=300)
    assert attempt.moves_without_progress == 0 and not attempt.stall_warning


# --- after a failure ---------------------------------------------------------------------------


def test_after_a_failure_play_goes_on_unrated_with_take_backs() -> None:
    attempt = started()
    turn(attempt, chance=600)
    before_mistake = attempt.board
    turn(attempt, after=Check(-200), chance=200, position=Check(-200))
    assert attempt.failed and attempt.can_take_back
    decision = attempt.decision
    assert decision is not None and decision.user_moves == 2
    turn(attempt, after=Check(-900), chance=50, position=Check(-900))  # unrated: nothing changes
    assert attempt.decision == decision and attempt.user_moves == 2
    assert attempt.take_back()
    assert attempt.take_back()
    assert attempt.board.fen() == before_mistake.fen()
    assert attempt.chance == 600 and attempt.check == START
    assert attempt.take_back() and attempt.board.move_stack == []
    assert not attempt.take_back() and not attempt.can_take_back
    assert attempt.decision == decision


def test_no_take_back_before_a_failure() -> None:
    attempt = started()
    turn(attempt)
    assert not attempt.can_take_back and not attempt.take_back()


def test_a_take_back_reopens_a_game_that_ended_after_the_failure() -> None:
    attempt = started(serving("7k/8/6K1/8/8/8/8/5Q2 w - - 0 1"))
    attempt.play(chesscore.Move.from_uci("f1f7"))  # stalemate: drawn
    assert attempt.phase is Phase.GAME_OVER and attempt.failed
    assert attempt.take_back()
    assert phase(attempt) is Phase.USER_TO_MOVE and attempt.game_end is None


# --- leaving and recording ---------------------------------------------------------------------


def test_leaving_before_completion_records_nothing() -> None:
    attempt = started()
    turn(attempt)
    attempt.leave()
    assert attempt.decision is None and attempt.record() is None


def test_leaving_after_completion_records_the_success() -> None:
    attempt = started()
    turn(attempt, chance=900)
    attempt.leave()
    assert attempt.decision is not None and attempt.decision.reason is Reason.CHANCE


def test_the_record_is_handed_out_once() -> None:
    attempt = started()
    turn(attempt, chance=900)
    attempt.next()
    assert attempt.record() == AttemptResult(
        position_id=PID,
        target=StoredTarget.WIN,
        orientation=1,
        seed=1234,
        mode=Mode.NORMAL,
        outcome=Outcome.SUCCESS,
        reason=Reason.CHANCE,
        position_rating=1500,
        user_rating=1480,
        user_moves=1,
        duration_ms=1000,
        threshold=85,
    )
    assert attempt.record() is None


def test_an_abandoned_attempt_records_nothing() -> None:
    attempt = started()
    turn(attempt, after=Check(-500))
    attempt.abandon()
    assert attempt.record() is None


def test_a_retry_replays_the_serving_unrated() -> None:
    first = serving()
    again = first.retry()
    assert again.mode is Mode.RETRY and not again.rated and first.rated
    assert (again.position_id, again.orientation, again.seed) == (PID, 1, 1234)
    assert again.user_rating == first.user_rating and first.retry(threshold=90).threshold == 90
    attempt = started(again)
    attempt.hint()
    record = attempt.record()
    assert record is not None and record.mode is Mode.RETRY and not record.rated


def test_a_serving_from_the_pool_is_oriented() -> None:
    pool = read_pool(SMALL_POOL)
    position = pool.position(0)
    served = Serving.from_pool(
        pool, 0, orientation=2, seed=9, mode=Mode.HARD, user_rating=1400, threshold=80
    )
    assert served.board == position.oriented(2)
    assert served.user_color == (not position.task.user_color)
    assert served.target is position.task.target and served.position_rating == position.rating
    assert served.position_id == pool.position_id(0)
    assert served.board.turn == served.user_color


def test_a_recorded_attempt_is_retried_while_the_pool_holds_its_position() -> None:
    pool = read_pool(SMALL_POOL)
    row = EndgameAttempt(
        uuid.UUID(int=1), 1, 1, 0, 0, pool.position_id(3), StoredTarget.WIN, 3, 77,
        Mode.NORMAL, True, Outcome.FAILURE, Reason.MISTAKE, pool.rating(3), 1234, 5, 60_000, 85,
    )  # fmt: skip
    served = Serving.retry_of(pool, row, threshold=90)
    assert served is not None
    assert (served.mode, served.orientation, served.seed) == (Mode.RETRY, 3, 77)
    assert (served.user_rating, served.threshold) == (1234, 90)
    gone = EndgameAttempt(
        uuid.UUID(int=1), 2, 2, 0, 0, bytes(16), StoredTarget.WIN, 0, 1,
        Mode.NORMAL, True, Outcome.FAILURE, Reason.MISTAKE, 1000, 1000, 1, 1, 85,
    )  # fmt: skip
    assert Serving.retry_of(pool, gone) is None


def test_targets_convert_between_the_pool_and_the_table() -> None:
    for target in Target:
        assert pool_target(stored_target(target)) is target


def test_a_turn_may_arrive_in_two_halves() -> None:
    attempt = started()
    move = quiet_moves(attempt.board)[0]
    request = attempt.play(move)
    assert request is not None
    with pytest.raises(AttemptError):
        attempt.replied(None, GOOD)  # the move's check comes first
    attempt.judged(Check(MATE_SCORE - 3, mate=3))
    assert attempt.completed is Reason.MATE and not attempt.can_next  # the reply is pending
    with pytest.raises(AttemptError):
        attempt.judged(GOOD)
    board = request.board
    reply = quiet_moves(board)[0]
    attempt.replied(OpponentReply(reply, GOOD, None, 0, Source.SAMPLED), GOOD)
    assert attempt.can_next and attempt.phase is Phase.USER_TO_MOVE


def test_a_mistake_is_known_before_the_reply() -> None:
    attempt = started()
    request = attempt.play(quiet_moves(attempt.board)[0])
    assert request is not None
    attempt.judged(Check(-400))
    assert attempt.failed and attempt.phase is Phase.THINKING

"""Playing a Pure Endgames position (src/chess_trainer/pure_endgames/play.py, SPEC §12.19).

The rules run on `FakeTables` (every move judged by a small table here), so they need no
Syzygy files; the last tests play the bundled positions on the real tables of the dev cache
(skipped without it)."""

from __future__ import annotations

import random
from collections.abc import Mapping

import pytest

from chess_trainer import chesscore
from chess_trainer.pure_endgames import Card, Position, Task, load_positions
from chess_trainer.pure_endgames.play import (
    HOLD_MOVES,
    Attempt,
    AttemptError,
    Ending,
    Failure,
    Mistake,
    Phase,
    TablesError,
    TurnResult,
    best_move,
    choose_reply,
    options,
    prepare,
    trainee_options,
    turn,
)
from chess_trainer.tablebase.service import (
    MoveEval,
    Result,
    TablebaseService,
    Unsupported,
    UnsupportedReason,
)

M = chesscore.Move.from_uci
KRK = "7k/8/6K1/8/8/8/8/R7 w - - 0 1"
"""Ra8# mates at once."""
KQK_STALEMATE = "7k/4Q3/6K1/8/8/8/8/8 w - - 0 1"
"""Qf7 stalemates, Qe8# mates."""
KR_OPEN = "8/8/8/3k4/8/8/8/K1R5 w - - 0 1"
KR_OPEN_LATE = "8/8/8/3k4/8/8/8/K1R5 w - - 98 50"
"""KR_OPEN two plies before the 50-move rule."""
LUCENA = "1K6/1P1k4/8/8/8/8/r7/2R5 w - - 0 1"
"""White promotes on b8 once the king steps aside."""


class FakeTables:
    """Judges every move for the mover: `white` / `black` by default (with DTZ 10 for a win,
    -10 for a loss), a move's UCI in `moves` as given; a mate is a win in 1 and a stalemate a
    draw, as the real service says."""

    def __init__(
        self,
        white: Result = Result.WIN,
        black: Result = Result.LOSS,
        moves: Mapping[str, tuple[Result, int]] | None = None,
    ) -> None:
        self.default = {chesscore.WHITE: white, chesscore.BLACK: black}
        self.moves = dict(moves or {})
        self.unsupported: Unsupported | None = None

    def classify_moves(self, board: chesscore.Board) -> list[MoveEval] | Unsupported:
        if self.unsupported is not None:
            return self.unsupported
        out = []
        for move in board.legal_moves:
            child = board.copy(stack=False)
            child.push(move)
            if child.is_checkmate():
                out.append(MoveEval(move, Result.WIN, 1))
            elif child.is_stalemate():
                out.append(MoveEval(move, Result.DRAW, 0))
            elif move.uci() in self.moves:
                result, dtz = self.moves[move.uci()]
                out.append(MoveEval(move, result, dtz))
            else:
                result = self.default[board.turn]
                dtz = {Result.WIN: 10, Result.DRAW: 0, Result.LOSS: -10}[result]
                out.append(MoveEval(move, result, dtz))
        return out


def card(
    fen: str,
    task: Task = Task.WIN,
    trainee: chesscore.Color = chesscore.WHITE,
    material: str = "KRvK",
) -> Card:
    return Card("test", material, task, (Position(fen, trainee, "test", 0),))


def ready(tables: FakeTables, c: Card) -> Attempt:
    attempt = Attempt(c, c.positions[0])
    attempt.ready(prepare(tables, attempt.board))
    return attempt


def phase(attempt: Attempt) -> Phase:
    """The attempt's phase, read afresh (an assert on `attempt.phase` narrows it for mypy)."""
    return attempt.phase


def play(tables: FakeTables, attempt: Attempt, uci: str) -> Mistake | None:
    """The trainee's move as the view plays it: a mistake is taken back, a sound move answered."""
    move = M(uci)
    mistake = attempt.judge(move)
    if mistake is not None:
        attempt.take_back(mistake)
        return mistake
    request = attempt.play(move)
    if request is not None:
        attempt.apply(turn(tables, request, random.Random(0)))
    return None


def test_checkmate_succeeds() -> None:
    attempt = ready(FakeTables(), card(KRK))
    assert play(FakeTables(), attempt, "a1a8") is None
    assert phase(attempt) is Phase.SUCCESS and attempt.ending is Ending.CHECKMATE
    assert attempt.trainee_moves == 1


def test_a_move_that_gives_up_the_win_is_taken_back() -> None:
    tables = FakeTables(moves={"c1c5": (Result.DRAW, 0)})
    attempt = ready(tables, card(KR_OPEN))
    assert play(tables, attempt, "c1c5") is Mistake.LOST_WIN
    assert phase(attempt) is Phase.YOUR_MOVE
    assert attempt.board.fen() == KR_OPEN  # nothing played
    assert attempt.mistake is Mistake.LOST_WIN and attempt.mistakes == 1
    assert play(tables, attempt, "c1c2") is None  # a sound move clears it
    assert attempt.mistake is None and attempt.trainee_moves == 1


def test_a_success_without_a_mistake_or_a_hint_is_perfect() -> None:
    attempt = ready(FakeTables(), card(KRK))
    assert not attempt.perfect  # not a success yet
    play(FakeTables(), attempt, "a1a8")
    assert attempt.perfect
    hinted = ready(FakeTables(), card(KRK))
    assert hinted.hint() == M("a1a8") and hinted.hints == 1
    play(FakeTables(), hinted, "a1a8")
    assert phase(hinted) is Phase.SUCCESS and not hinted.perfect
    mistaken = ready(FakeTables(), card(KQK_STALEMATE))
    assert play(FakeTables(), mistaken, "e7f7") is Mistake.STALEMATE
    play(FakeTables(), mistaken, "e7e8")
    assert phase(mistaken) is Phase.SUCCESS and not mistaken.perfect


def test_a_stalemate_is_named() -> None:
    attempt = ready(FakeTables(), card(KQK_STALEMATE))
    assert attempt.judge(M("e7f7")) is Mistake.STALEMATE
    assert attempt.judge(M("e7e8")) is None


def test_a_third_repetition_is_a_mistake_on_a_win_card() -> None:
    attempt = Attempt(card(KR_OPEN), card(KR_OPEN).positions[0])
    for uci in ("c1c2", "d5d4", "c2c1", "d4d5") * 2:
        attempt.board.push(M(uci))
    attempt.ready(prepare(FakeTables(), attempt.board))
    assert attempt.judge(M("c1c2")) is Mistake.REPETITION


def test_a_move_that_lets_the_opponent_repeat_is_a_mistake() -> None:
    # c1c2 d5d4 c2c1 d4d5 c1c2 d5d4: now c2c1 would let d4d5 bring the start back a third time
    attempt = Attempt(card(KR_OPEN), card(KR_OPEN).positions[0])
    for uci in ("c1c2", "d5d4", "c2c1", "d4d5", "c1c2", "d5d4"):
        attempt.board.push(M(uci))
    attempt.ready(prepare(FakeTables(), attempt.board))
    assert attempt.judge(M("c2c1")) is Mistake.REPETITION
    assert attempt.judge(M("c2c3")) is None


def test_a_win_lost_to_the_fifty_move_rule_is_named() -> None:
    tables = FakeTables(moves={"c1c2": (Result.DRAW, 61), "c1c3": (Result.DRAW, 0)})
    attempt = ready(tables, card(KR_OPEN))
    assert attempt.judge(M("c1c2")) is Mistake.FIFTY_MOVES  # still winning, too slowly
    assert attempt.judge(M("c1c3")) is Mistake.LOST_WIN


def test_no_winning_move_left_is_a_failed_draw_by_repetition() -> None:
    """Slow moves bring the position back twice; the only winning move would let the opponent
    repeat it a third time, so the game is a draw and the attempt fails (it never waits for a
    move that cannot come)."""
    attempt = Attempt(card(KR_OPEN), card(KR_OPEN).positions[0])
    for uci in ("c1c2", "d5d4", "c2c1", "d4d5"):
        attempt.board.push(M(uci))
    attempt.ready(prepare(FakeTables(), attempt.board))
    request = attempt.play(M("c1c2"))  # its position comes a second time
    assert request is not None
    request.push(M("d5d4"))  # and so does the reply's
    only_c2c1 = FakeTables(white=Result.DRAW, moves={"c2c1": (Result.WIN, 10)})
    attempt.apply(TurnResult(M("d5d4"), prepare(only_c2c1, request)))
    assert phase(attempt) is Phase.FAILED
    assert attempt.failure is Failure.REPETITION and attempt.ending is None
    assert attempt.options == () and attempt.hint() is None
    with pytest.raises(AttemptError):
        attempt.judge(M("c2c1"))


def test_no_move_keeping_the_win_fails_with_its_reason() -> None:
    fifty = FakeTables(white=Result.DRAW, moves={"c1c2": (Result.DRAW, 30)})
    attempt = ready(fifty, card(KR_OPEN))
    assert phase(attempt) is Phase.FAILED and attempt.failure is Failure.FIFTY_MOVES
    attempt = ready(FakeTables(white=Result.DRAW), card(KR_OPEN))
    assert phase(attempt) is Phase.FAILED and attempt.failure is Failure.NO_WIN


def test_a_draw_card_never_fails() -> None:
    draw = card("8/8/8/8/8/3k4/4P3/4K3 b - - 0 1", Task.DRAW, chesscore.BLACK, "KPvK")
    attempt = ready(FakeTables(white=Result.DRAW, black=Result.LOSS), draw)
    assert phase(attempt) is Phase.YOUR_MOVE and attempt.failure is None


def test_a_win_on_the_fifty_move_boundary_is_checked_by_looking_ahead() -> None:
    """Rc2 is a win in 10 by the (fake) tables, but two plies before the 50-move rule the
    opponent's reply reaches it: too slow. A mate stays a win."""
    board = chesscore.Board(KR_OPEN_LATE)
    judged = {e.move.uci(): e for e in trainee_options(FakeTables(), board)}
    assert judged["c1c2"] == MoveEval(M("c1c2"), Result.DRAW, 10)  # the DTZ is kept
    attempt = ready(FakeTables(), card(KR_OPEN_LATE))
    assert phase(attempt) is Phase.FAILED and attempt.failure is Failure.FIFTY_MOVES
    mate = chesscore.Board("7k/8/6K1/8/8/8/8/R7 w - - 98 50")
    assert {e.move.uci(): e.result for e in trainee_options(FakeTables(), mate)}["a1a8"] is (
        Result.WIN
    )


def test_the_hint_is_never_a_mistake() -> None:
    # c1c2 d5d4 c2c1 d4d5 c1c2 d5d4: c2c1 is the fastest win by these tables, but it would let
    # the opponent repeat the start a third time
    attempt = Attempt(card(KR_OPEN), card(KR_OPEN).positions[0])
    for uci in ("c1c2", "d5d4", "c2c1", "d4d5", "c1c2", "d5d4"):
        attempt.board.push(M(uci))
    attempt.ready(prepare(FakeTables(moves={"c2c1": (Result.WIN, 2)}), attempt.board))
    assert best_move(attempt.options) == M("c2c1")
    hint = attempt.hint()
    assert hint is not None and hint != M("c2c1") and attempt.judge(hint) is None


def test_the_attacker_never_prefers_a_draw_lost_on_the_board() -> None:
    """On a draw card the attacker picks among drawing moves; a draw that only the 50-move rule
    saves (a negative DTZ: lost on the board) comes after any other, traps or not."""
    board = chesscore.Board("8/8/8/8/8/3k4/4P3/4K3 b - - 0 1")
    blessed = {m.uci(): (Result.DRAW, -40) for m in board.legal_moves if m.uci() != "d3e4"}
    tables = FakeTables(white=Result.DRAW, black=Result.DRAW, moves=blessed)
    for seed in range(5):
        assert choose_reply(tables, board, random.Random(seed)) == M("d3e4")


def test_slower_winning_moves_are_fine() -> None:
    tables = FakeTables(moves={"c1c2": (Result.WIN, 40), "c1c8": (Result.WIN, 8)})
    attempt = ready(tables, card(KR_OPEN))
    assert attempt.judge(M("c1c2")) is None
    assert attempt.hint() == M("c1c8")  # the hint is the fastest


def test_the_opponent_resists_longest() -> None:
    board = chesscore.Board("8/8/8/3k4/8/8/2R5/K7 b - - 0 1")
    tables = FakeTables(moves={"d5e5": (Result.LOSS, -30), "d5d6": (Result.LOSS, -4)})
    assert choose_reply(tables, board, random.Random(0)) == M("d5e5")


def test_the_attacker_sets_traps_when_drawing() -> None:
    # Black draws with every move; after Kd4 White (the trainee) has a losing reply (by this
    # fake), after the others none, so Kd4 is the move that tests the trainee.
    board = chesscore.Board("8/8/8/8/8/3k4/4P3/4K3 b - - 0 1")

    class Traps(FakeTables):
        def classify_moves(self, board: chesscore.Board) -> list[MoveEval] | Unsupported:
            found = super().classify_moves(board)
            assert isinstance(found, list)
            if board.turn == chesscore.WHITE and board.king(chesscore.BLACK) == 27:  # d4
                return [
                    MoveEval(e.move, Result.LOSS, -9) if i == 0 else e for i, e in enumerate(found)
                ]
            return found

    tables = Traps(white=Result.DRAW, black=Result.DRAW)
    assert choose_reply(tables, board, random.Random(0)) == M("d3d4")


def test_lucena_succeeds_at_a_promotion_that_keeps_the_win() -> None:
    c = card(LUCENA, material="KRPvKR")
    assert c.wins_by_promotion
    attempt = Attempt(c, c.positions[0])
    attempt.board = chesscore.Board("8/1P1k4/1K6/8/8/8/r7/2R5 w - - 0 1")
    attempt.ready(prepare(FakeTables(), attempt.board))
    assert play(FakeTables(), attempt, "b7b8q") is None
    assert attempt.ending is Ending.PROMOTED


def test_the_draw_card() -> None:
    draw = card("8/8/8/8/8/3k4/4P3/4K3 b - - 0 1", Task.DRAW, chesscore.BLACK, "KPvK")
    tables = FakeTables(white=Result.DRAW, black=Result.DRAW, moves={"d3c3": (Result.LOSS, -9)})
    attempt = ready(tables, draw)
    assert play(tables, attempt, "d3c3") is Mistake.LOSING
    for _ in range(HOLD_MOVES):
        if phase(attempt) is not Phase.YOUR_MOVE:
            break
        sound = [e.move for e in attempt.options if e.result is not Result.LOSS]
        assert play(tables, attempt, min(sound, key=lambda m: m.uci()).uci()) is None
    assert phase(attempt) is Phase.SUCCESS
    assert attempt.ending in (Ending.HELD, Ending.DRAWN)


def test_calls_out_of_phase_and_bad_tables_are_refused() -> None:
    c = card(KRK)
    attempt = Attempt(c, c.positions[0])
    with pytest.raises(AttemptError):
        attempt.judge(M("a1a8"))
    attempt.ready(prepare(FakeTables(), attempt.board))
    with pytest.raises(AttemptError):
        attempt.judge(M("a1h8"))  # illegal
    tables = FakeTables(moves={"a1a2": (Result.DRAW, 0)})
    attempt = ready(tables, c)
    with pytest.raises(AttemptError):
        attempt.play(M("a1a2"))  # a mistake is never played
    broken = FakeTables()
    broken.unsupported = Unsupported(UnsupportedReason.MISSING_TABLES, "KRvK")
    with pytest.raises(TablesError, match="KRvK"):
        options(broken, attempt.board)


# --- the real tables (dev cache) ----------------------------------------------------------------


def test_every_bundled_position_has_a_sound_move(tb: TablebaseService) -> None:
    for c in load_positions().cards:
        for position in c.positions:
            attempt = Attempt(c, position)
            attempt.ready(prepare(tb, attempt.board))
            assert any(attempt.judge(e.move) is None for e in attempt.options), position.fen


def test_best_moves_win_against_perfect_defence(tb: TablebaseService) -> None:
    c = load_positions().card("kqk")
    attempt = Attempt(c, c.positions[0])
    attempt.ready(prepare(tb, attempt.board))
    rng = random.Random(1)
    while phase(attempt) is Phase.YOUR_MOVE:
        hint = attempt.hint()
        assert hint is not None
        request = attempt.play(hint)
        if request is not None:
            attempt.apply(turn(tb, request, rng))
        assert attempt.trainee_moves <= 20  # K+Q v K mates in at most 10
    assert attempt.ending is Ending.CHECKMATE


def test_shuffling_is_stopped_before_the_opponent_can_repeat(tb: TablebaseService) -> None:
    """The queen shuffling b1-b2 keeps the win each time, but the perfect defence would soon
    repeat the position a third time: that move is a mistake, never an error."""
    c = card("8/8/8/3k4/8/8/8/KQ6 w - - 0 1", material="KQvK")
    attempt = ready(tb, c)  # type: ignore[arg-type]
    rng = random.Random(0)
    for _ in range(12):
        b1 = attempt.board.piece_at(chesscore.parse_square("b1")) is not None
        move = M("b1b2") if b1 else M("b2b1")
        mistake = attempt.judge(move)
        if mistake is not None:
            assert mistake is Mistake.REPETITION
            return
        request = attempt.play(move)
        assert request is not None
        attempt.apply(turn(tb, request, rng))
    pytest.fail("the shuffle was never stopped")


def test_a_rounded_dtz_on_the_boundary_is_too_slow(tb: TablebaseService) -> None:
    """KBBvK stores its DTZ rounded: Bd6 reads as a win with DTZ 4 at clock 96, but the mate
    comes a ply too late. Looking ahead names it too slow instead of accepting it."""
    c = card("8/8/8/1B2B3/8/k7/2K5/8 w - - 96 49", material="KBBvK")
    attempt = Attempt(c, c.positions[0])
    attempt.ready(prepare(tb, attempt.board))
    if phase(attempt) is Phase.YOUR_MOVE:
        assert attempt.judge(M("e5d6")) is Mistake.FIFTY_MOVES
    else:
        assert attempt.failure is Failure.FIFTY_MOVES
    late = card("8/6B1/6B1/8/5K2/7k/8/8 w - - 88 45", material="KBBvK")
    attempt = ready(tb, late)  # type: ignore[arg-type]
    assert phase(attempt) is Phase.FAILED and attempt.failure is Failure.FIFTY_MOVES


def test_an_exact_win_on_the_boundary_stands(tb: TablebaseService) -> None:
    """Qb7+ wins exactly on the 50-move boundary (Kxb7 is forced, and the capture starts the
    clock again): the look-ahead keeps it, so the trainee is not stuck."""
    c = card("8/K7/8/8/1qr5/8/6k1/8 b - - 98 50", Task.WIN, chesscore.BLACK, "KQRvK")
    attempt = ready(tb, c)  # type: ignore[arg-type]
    assert phase(attempt) is Phase.YOUR_MOVE
    assert attempt.judge(M("b4b7")) is None


def test_play_on_the_real_tables_never_gets_stuck(tb: TablebaseService) -> None:
    """Random sound moves on every win card: each attempt ends in success or a failed draw,
    and the hint is always a move the judge accepts."""
    rng = random.Random(3)
    for c in load_positions().cards:
        if c.task is not Task.WIN:
            continue
        attempt = Attempt(c, rng.choice(c.positions))
        attempt.ready(prepare(tb, attempt.board))
        for _ in range(150):
            if phase(attempt) is not Phase.YOUR_MOVE:
                break
            hint = attempt.hint()
            assert hint is not None and attempt.judge(hint) is None
            sound = [e.move for e in attempt.options if attempt.judge(e.move) is None]
            request = attempt.play(rng.choice(sound))
            if request is not None:
                attempt.apply(turn(tb, request, rng))
        assert phase(attempt) in (Phase.SUCCESS, Phase.FAILED), (c.id, attempt.board.fen())

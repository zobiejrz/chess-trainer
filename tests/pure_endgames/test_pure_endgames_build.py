"""The pure functions of `scripts/build_pure_endgames.py` (SPEC §12.17): cards, patterns,
Syzygy checks (with a fake tablebase), selection and the written file."""

from __future__ import annotations

import dataclasses
import json
import random
from collections.abc import Callable
from pathlib import Path

import pytest

import build_pure_endgames as build
from chess_trainer import chesscore
from chess_trainer.chesscore.syzygy import MoveEnd, RootMove, RootProbe
from pure_endgames.cards import (
    CARDS,
    Candidate,
    best_defence,
    bucket,
    classify,
    is_lucena,
    is_philidor,
    is_vancura,
    material,
)
from pure_endgames.select import QUOTA, enough_for_topup, ordered, select

LUCENA = "3K4/3P1k2/8/8/8/8/r7/4R3 w - - 0 1"
PHILIDOR = "4k3/R7/1r6/2K1P3/8/8/8/8 b - - 0 1"
VANCURA = "R7/6k1/P4r2/8/8/8/1K6/8 b - - 0 1"


@pytest.mark.parametrize(
    ("fen", "expected"),
    [
        ("8/8/8/4k3/8/8/8/R3K3 w - - 0 1", ("KRvK", chesscore.WHITE)),
        ("8/8/8/8/8/8/k6r/4K3 w - - 0 1", ("KRvK", chesscore.BLACK)),
        ("8/8/8/8/8/4k3/3p4/QK6 w - - 0 1", ("KQvKP", chesscore.WHITE)),
        (LUCENA, ("KRPvKR", chesscore.WHITE)),
        ("8/8/8/4k3/8/8/8/N3K3 w - - 0 1", None),
        ("8/8/8/4k3/8/8/8/RR2K2r w - - 0 1", None),
    ],
)
def test_material_names_the_card_material_and_the_stronger_side(
    fen: str, expected: tuple[str, bool] | None
) -> None:
    assert material(chesscore.Board(fen)) == expected


def test_the_lucena_pattern() -> None:
    board = chesscore.Board(LUCENA)
    assert is_lucena(board, chesscore.WHITE)
    assert is_lucena(board.mirror(), chesscore.BLACK)
    for fen in (
        "3K4/3P1k2/8/8/8/8/r7/4R3 b - - 0 1",  # the defender to move
        "K7/P4k2/8/8/8/8/r7/4R3 w - - 0 1",  # a rook pawn
        "4K3/3P1k2/8/8/8/8/r7/4R3 w - - 0 1",  # king not on the promotion square
        "3K4/3P4/4k3/8/8/8/r7/4R3 w - - 0 1",  # defending king one file away
        "3K4/3P1k2/8/8/8/8/r7/7R w - - 0 1",  # rook not between: not cut off
        "3K4/8/3P1k2/8/8/8/r7/4R3 w - - 0 1",  # pawn on its 6th rank
    ):
        assert not is_lucena(chesscore.Board(fen), chesscore.WHITE), fen


def test_the_philidor_pattern() -> None:
    board = chesscore.Board(PHILIDOR)
    assert is_philidor(board, chesscore.WHITE)
    assert is_philidor(board.mirror(), chesscore.BLACK)
    for fen in (
        "4k3/R7/1r6/2K1P3/8/8/8/8 w - - 0 1",  # the attacker to move
        "4k3/R7/1r2P3/2K5/8/8/8/8 b - - 0 1",  # pawn on its 6th rank
        "4k3/R7/1r6/2K5/8/4P3/8/8 b - - 0 1",  # pawn on its 3rd rank: not the classic setup
        "3k4/R7/1r6/2K1P3/8/8/8/8 b - - 0 1",  # king on another file
        "8/R7/1r6/2K1P3/8/4k3/8/8 b - - 0 1",  # king behind the pawn
    ):
        assert not is_philidor(chesscore.Board(fen), chesscore.WHITE), fen


def test_the_vancura_pattern() -> None:
    board = chesscore.Board(VANCURA)
    assert is_vancura(board, chesscore.WHITE)
    assert is_vancura(board.mirror(), chesscore.BLACK)
    for fen in (
        "R7/6k1/P4r2/8/8/8/1K6/8 w - - 0 1",  # the attacker to move
        "R7/6k1/1P3r2/8/8/8/1K6/8 b - - 0 1",  # not a rook pawn
        "8/6k1/P4r2/8/8/8/1K6/R7 b - - 0 1",  # the rook behind the pawn
        "R7/6k1/P7/8/5r2/8/1K6/8 b - - 0 1",  # the defending rook off the pawn's rank
        "R7/6k1/5r2/8/P7/8/1K6/8 b - - 0 1",  # the pawn on its 4th rank
    ):
        assert not is_vancura(chesscore.Board(fen), chesscore.WHITE), fen


class FakeTablebase:
    """`wdl(board)` for the side to move; every legal move's root DTZ from `dtz(board, move)`."""

    def __init__(
        self,
        wdl: Callable[[chesscore.Board], int],
        dtz: Callable[[chesscore.Board, chesscore.Move], int] = lambda b, m: -9,
        root_dtz: int = 9,
        mates: frozenset[str] = frozenset(),
    ) -> None:
        self.wdl, self.dtz, self.root_dtz, self.mates = wdl, dtz, root_dtz, mates

    def probe_wdl(self, board: chesscore.Board) -> int:
        return self.wdl(board)

    def probe_root(self, board: chesscore.Board) -> RootProbe:
        moves = tuple(
            RootMove(
                move,
                self.dtz(board, move),
                board.is_zeroing(move),
                MoveEnd.CHECKMATE if move.uci() in self.mates else MoveEnd.NONE,
            )
            for move in board.legal_moves
        )
        return RootProbe(self.root_dtz, moves)


def _win_for(color: bool) -> Callable[[chesscore.Board], int]:
    return lambda board: 2 if board.turn == color else -2


def test_classify_takes_a_win_with_the_trainee_to_move() -> None:
    board = chesscore.Board("8/8/8/4k3/8/8/8/R3K3 w - - 7 60")
    (candidate,) = classify(board, FakeTablebase(_win_for(chesscore.WHITE)), "src", 5)
    assert candidate.card == "krk" and candidate.reply is None and candidate.ply == 5
    assert candidate.fen == "8/8/8/4k3/8/8/8/R3K3 w - - 0 1"  # clocks reset
    assert candidate.dtz == 9 and not candidate.mate_in_one and candidate.bucket == 1


def test_classify_answers_the_defender_with_the_longest_loss() -> None:
    board = chesscore.Board("8/8/8/4k3/8/8/8/R3K3 b - - 0 1")
    longest = {"e5d5": -21, "e5f5": -21, "e5e6": -19}
    tb = FakeTablebase(_win_for(chesscore.WHITE), lambda b, m: longest.get(m.uci(), -3))
    (candidate,) = classify(board, tb, "src", 5)
    assert candidate.reply == "e5d5"  # -21 twice: the smaller UCI
    assert candidate.fen == "8/8/8/3k4/8/8/8/R3K3 w - - 0 1" and candidate.ply == 5


def test_classify_drops_a_defence_that_changes_the_material() -> None:
    board = chesscore.Board("8/8/8/8/8/8/3k4/3R3K b - - 0 1")
    tb = FakeTablebase(_win_for(chesscore.WHITE), lambda b, m: 0 if m.uci() == "d2d1" else -3)
    assert best_defence(board, tb) == chesscore.Move.from_uci("d2d1")  # Kxd1 draws
    assert classify(board, tb, "src", 1) == []


def test_classify_checks_the_task_and_marks_mates_in_one() -> None:
    kpk = chesscore.Board("8/8/8/4k3/8/8/4P3/4K3 b - - 0 1")
    (draw,) = classify(kpk, FakeTablebase(lambda b: 0), "src", 1)
    assert draw.card == "kpk_draw" and draw.dtz == 0 and draw.bucket == 1  # pawn on its 2nd rank
    kqk = chesscore.Board("k7/8/1K6/8/8/8/8/7Q w - - 0 1")
    (win,) = classify(kqk, FakeTablebase(lambda b: 2, mates=frozenset({"h1h8"})), "src", 1)
    assert win.card == "kqk" and win.mate_in_one
    assert classify(kqk, FakeTablebase(lambda b: 1), "src", 1) == []  # a cursed win
    assert classify(kqk, FakeTablebase(lambda b: 2), "src", 1, frozenset({"krk"})) == []


def test_buckets_are_dtz_bands_or_the_pawns_rank() -> None:
    krk, kqkp = CARDS[1], CARDS[4]
    board = chesscore.Board("8/8/8/4k3/8/8/8/R3K3 w - - 0 1")
    assert [bucket(krk, board, dtz) for dtz in (1, 4, 5, 10, 11, 21, 35, 90)] == [
        0,
        0,
        1,
        1,
        2,
        3,
        4,
        4,
    ]
    assert bucket(kqkp, chesscore.Board("8/8/8/8/8/4k3/3p4/QK6 w - - 0 1"), 3) == 6


def _candidate(i: int, bucket: int = 0, source: str | None = None, mate: bool = False) -> Candidate:
    return Candidate(
        card="krk",
        fen=f"fen{i}",
        epd=f"epd{i}",
        source=source if source is not None else f"src{i}",
        ply=1,
        reply=None,
        dtz=bucket,
        mate_in_one=mate,
        bucket=bucket,
    )


def test_selection_is_deterministic_and_ignores_input_order() -> None:
    candidates = [_candidate(i, bucket=i % 5) for i in range(200)]
    first = select(candidates)
    shuffled = candidates[:]
    random.Random(7).shuffle(shuffled)
    assert select(shuffled) == first and len(first) == QUOTA
    assert [c.bucket for c in first[:5]] == [0, 1, 2, 3, 4]  # round-robin over the buckets
    per_bucket = [sum(c.bucket == b for c in first) for b in range(5)]
    assert per_bucket == [QUOTA // 5 + (b < QUOTA % 5) for b in range(5)]


def test_selection_prefers_new_sources_then_mates_last() -> None:
    same_source = [_candidate(i, source="one") for i in range(5)]
    mates = [_candidate(100 + i, mate=True) for i in range(5)]
    picks = select(same_source + mates, quota=3)
    assert len(picks) == 3 and all(not c.mate_in_one for c in picks)
    picks = select([*same_source, _candidate(50)], quota=2)
    assert {c.source for c in picks} == {"one", "src50"}
    picks = select(same_source + mates, quota=8)
    assert [c.mate_in_one for c in picks] == [False] * 5 + [True] * 3
    picks = select(same_source, exclude={"epd0", "epd1"}, quota=10)
    assert {c.epd for c in picks} == {"epd2", "epd3", "epd4"}


def test_games_top_up_only_short_cards() -> None:
    puzzles = {"krk": {f"epd{i}": _candidate(i) for i in range(QUOTA - 2)}}
    games = {"krk": {f"epd{i}": _candidate(i, source=f"game{i}") for i in range(1000, 1010)}}
    chosen = build.choose(puzzles, games)
    sources = [c.source for c in chosen["krk"]]
    assert len(sources) == QUOTA and sum(s.startswith("game") for s in sources) == 2
    assert chosen["kqk"] == [] and chosen["krk"] == ordered(chosen["krk"])
    assert not enough_for_topup(games, {"krk": 4}) and enough_for_topup(games, {"krk": 3})


FIXTURE_FENS = {
    "kqk": "8/8/8/4k3/8/8/8/3QK3 w - - 0 1",
    "krk": "8/8/8/4k3/8/8/8/R3K3 w - - 0 1",
    "kpk_win": "8/8/8/4k3/8/8/4P3/4K3 w - - 0 1",
    "kpk_draw": "8/8/8/4k3/8/8/4P3/4K3 b - - 0 1",
    "kqkp": "8/8/8/8/8/4k3/3p4/QK6 w - - 0 1",
    "krkp": "8/8/8/8/8/4k3/3p4/RK6 w - - 0 1",
    "kbbk": "8/8/8/4k3/8/8/8/2B1KB2 w - - 0 1",
    "kbnk": "8/8/8/4k3/8/8/8/1NB1K3 w - - 0 1",
    "krrk": "8/8/8/4k3/8/8/8/R3K2R w - - 0 1",
    "kqrk": "8/8/8/4k3/8/8/8/R2QK3 w - - 0 1",
    "kqkr": "8/8/8/4k3/8/8/r7/3QK3 w - - 0 1",
    "lucena": LUCENA,
    "philidor": PHILIDOR,
    "vancura": VANCURA,
}


def _fixture() -> dict[str, list[Candidate]]:
    return {
        card: [dataclasses.replace(_candidate(0), card=card, fen=fen, reply="e5e4")]
        for card, fen in FIXTURE_FENS.items()
    }


def test_the_written_file_is_canonical_and_checks(tmp_path: Path) -> None:
    doc = build.document(_fixture(), {"license": "CC0-1.0"})
    text = build.canonical_json(doc)
    assert build.canonical_json(json.loads(text)) == text and text.endswith("}\n")
    position = json.loads(text)["cards"][0]["positions"][0]
    assert position == {"fen": FIXTURE_FENS["kqk"], "source": "src0", "ply": 1, "reply": "e5e4"}
    path = tmp_path / "positions.json"
    path.write_text(text, encoding="utf-8")
    assert build.check(path) == []
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert build.check(path) == ["the file is not canonical JSON"]
    not_lucena = _fixture() | {
        "lucena": [
            dataclasses.replace(
                _candidate(0), card="lucena", fen="3K4/3P1k2/8/8/8/8/r7/7R w - - 0 1"
            )
        ]
    }
    path.write_text(build.canonical_json(build.document(not_lucena, {})), encoding="utf-8")
    assert [p.split(":")[0] for p in build.check(path)] == ["lucena"]
    path.write_text("{", encoding="utf-8")
    assert "does not read" in build.check(path)[0]


def test_check_passes_on_the_bundled_file() -> None:
    assert build.check(build.DEFAULT_OUTPUT) == []

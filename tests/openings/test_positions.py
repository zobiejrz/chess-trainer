"""Which openings reach a position, the position a click on an opening shows, the moves played
(SPEC §14.4)."""

import uuid
from pathlib import Path

import pytest

from chess_trainer import chesscore
from chess_trainer.openings import (
    FEN_KEY,
    SIDE_KEY,
    Opening,
    PositionIndex,
    at_start,
    line_positions,
    moves_text,
    opening_board,
    positions,
)
from chess_trainer.setfile import Puzzle, PuzzleSet, Section
from chess_trainer.storage import SetEntry


def board_after(*ucis: str, fen: str = chesscore.STARTING_FEN) -> chesscore.Board:
    board = chesscore.Board(fen)
    for uci in ucis:
        board.push(chesscore.Move.from_uci(uci))
    return board


def white_line(*ucis: str) -> Puzzle:
    """A White line: its first move is played before the pre-setup position (§14.1)."""
    moves = [chesscore.Move.from_uci(u) for u in ucis]
    return Puzzle(board_after(ucis[0]), moves[1], tuple(moves[2:]))


def black_line(*ucis: str, fen: str = chesscore.STARTING_FEN) -> Puzzle:
    moves = [chesscore.Move.from_uci(u) for u in ucis]
    return Puzzle(chesscore.Board(fen), moves[0], tuple(moves[1:]))


def opening(
    side: str,
    *lines: Puzzle,
    fen: str | None = None,
    set_id: uuid.UUID | None = None,
    digest: bytes = bytes(32),
) -> Opening:
    metadata = {SIDE_KEY: side} | ({} if fen is None else {FEN_KEY: fen})
    pset = PuzzleSet(
        set_id or uuid.uuid4(),
        "Opening",
        ("Lines",),
        (Section("Lines", 0, len(lines)),),
        lines,
        metadata,
    )
    return Opening.of(SetEntry(pset, digest, Path("opening.wpset")))


ITALIAN = white_line("e2e4", "e7e5", "g1f3", "b8c6", "f1c4")
# 1.Nf3 Nc6 2.e4 e5 reaches the Italian's position after 2...Nc6 by another move order
TRANSPOSED = white_line("g1f3", "b8c6", "e2e4", "e7e5", "f1b5")
SICILIAN = black_line("e2e4", "c7c5", "g1f3", "d7d6")
AFTER_NF3_D6 = "rnbqkbnr/pp2pppp/3p4/2p5/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 0 3"
NAJDORF = black_line("d2d4", "c5d4", "f3d4", "g8f6", fen=AFTER_NF3_D6)  # starts mid-game


def test_a_line_passes_through_its_start_every_move_and_its_end() -> None:
    positions = line_positions(ITALIAN)
    assert board_after().epd() in positions  # the inferred first move starts at the beginning
    assert board_after("e2e4").epd() in positions
    assert board_after("e2e4", "e7e5", "g1f3", "b8c6", "f1c4").epd() in positions  # the end
    assert len(positions) == 6
    assert board_after().epd() not in line_positions(NAJDORF)
    assert chesscore.Board(AFTER_NF3_D6).epd() in line_positions(NAJDORF)


def test_the_index_finds_the_openings_reaching_a_position_by_any_move_order() -> None:
    italian, transposed = opening("white", ITALIAN), opening("white", TRANSPOSED)
    sicilian, najdorf = opening("black", SICILIAN), opening("black", NAJDORF)
    index = PositionIndex()
    index.update([italian, transposed, sicilian, najdorf])
    after_nc6 = board_after("e2e4", "e7e5", "g1f3", "b8c6")
    assert index.reaching(after_nc6) == {italian.set_id, transposed.set_id}
    assert index.reaching(board_after("e2e4")) == {italian.set_id, sicilian.set_id}
    assert index.reaching(board_after("e2e4", "c7c5", "g1f3", "d7d6")) == {
        sicilian.set_id,
        najdorf.set_id,
    }
    assert index.reaching(board_after("a2a3")) == frozenset()
    index.update([najdorf])  # only the openings of the last update
    assert index.reaching(board_after("e2e4")) == frozenset()


def test_the_index_walks_an_opening_again_only_when_its_file_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_id = uuid.uuid4()
    index = PositionIndex()
    index.update([opening("white", ITALIAN, set_id=set_id)])
    walked: list[Puzzle] = []
    original = positions.line_positions

    def counting(puzzle: Puzzle) -> frozenset[str]:
        walked.append(puzzle)
        return original(puzzle)

    monkeypatch.setattr(positions, "line_positions", counting)
    index.update([opening("white", ITALIAN, set_id=set_id)])  # same digest: kept
    assert walked == []
    rebuilt = opening("white", TRANSPOSED, set_id=set_id, digest=b"\x01" * 32)
    index.update([rebuilt])
    assert walked == [TRANSPOSED]
    assert index.reaching(board_after("g1f3")) == {set_id}
    assert index.reaching(board_after("e2e4", "e7e5", "g1f3", "b8c6", "f1c4")) == frozenset()


def test_a_click_shows_the_representative_position_with_the_moves_to_it() -> None:
    # opening.fen is the position after 2.Nf3 Nc6 (only its pieces count): on the first line
    after_nc6 = board_after("e2e4", "e7e5", "g1f3", "b8c6")
    italian = opening("white", ITALIAN, fen=after_nc6.board_fen() + " b - - 0 1")
    board = opening_board(italian)
    assert board.board_fen() == after_nc6.board_fen()
    assert moves_text(board) == "1. e4 e5 2. Nf3 Nc6"
    assert board.turn == chesscore.WHITE


def test_without_a_line_through_it_the_click_shows_the_first_line_after_its_setup_move() -> None:
    elsewhere = board_after("d2d4", "d7d5")
    sicilian = opening("black", SICILIAN, fen=elsewhere.fen())
    board = opening_board(sicilian)  # no opening.fen on a line: after the setup move 1.e4
    assert board.epd() == board_after("e2e4").epd() and moves_text(board) == "1. e4"
    najdorf = opening("black", NAJDORF)  # no opening.fen: the first line after its setup move
    board = opening_board(najdorf)
    assert board.epd() == board_after("d2d4", fen=AFTER_NF3_D6).epd()
    assert moves_text(board) == "3. d4"
    board.pop()
    assert board.epd() == chesscore.Board(AFTER_NF3_D6).epd() and not board.move_stack


def test_moves_text_and_the_initial_position() -> None:
    assert moves_text(chesscore.Board()) == ""
    assert moves_text(board_after("e2e4", "c7c5", "g1f3")) == "1. e4 c5 2. Nf3"
    assert at_start(chesscore.Board()) and at_start(board_after("g1f3", "g8f6", "f3g1", "f6g8"))
    assert not at_start(board_after("e2e4"))

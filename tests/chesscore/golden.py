"""Reading the golden fixtures of `golden/` and comparing positions with them (native DESIGN
§5.6). The fixtures were written once from python-chess 1.11.2 by card 02's generator, which card
11 deleted with python-chess; each file's `meta` names its sources. They are frozen: change an
entry only by hand, for an intended behaviour change, with the reason (DESIGN §5.6).
"""

from __future__ import annotations

import builtins
import functools
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import zstandard

GOLDEN = Path(__file__).resolve().parent / "golden"
REPO = Path(__file__).resolve().parents[2]
SYZYGY = REPO / "data" / "syzygy"
"""The dev tablebase cache (`scripts/fetch_tablebases.py`, SPEC §12.2)."""

B32 = "0123456789abcdefghijklmnopqrstuv"
FLAG_CAPTURE, FLAG_EN_PASSANT, FLAG_CASTLING, FLAG_KINGSIDE, FLAG_CHECK = 1, 2, 4, 8, 16
STATE_CHECK, STATE_CHECKMATE, STATE_STALEMATE, STATE_INSUFFICIENT = 1, 2, 4, 8
STATE_GAME_OVER, STATE_PSEUDO_EP, STATE_LEGAL_EP = 16, 32, 64


@functools.cache
def load(name: str) -> Any:
    """A JSON fixture."""
    return json.loads((GOLDEN / name).read_text(encoding="utf-8"))


@functools.cache
def text_lines(name: str) -> tuple[str, ...]:
    """The lines of a zstd-compressed text fixture."""
    data = zstandard.ZstdDecompressor().decompress((GOLDEN / name).read_bytes())
    return tuple(data.decode("utf-8").splitlines())


@functools.cache
def records(name: str) -> tuple[Any, ...]:
    """The records of a JSON-lines fixture (line 1, its header, left out)."""
    return tuple(json.loads(line) for line in text_lines(name)[1:])


def need_tables() -> None:
    if not SYZYGY.is_dir() or not any(SYZYGY.glob("*.rtbz")):
        pytest.skip(f"no Syzygy tables in {SYZYGY}: run scripts/fetch_tablebases.py")


def raises(
    expected: Sequence[str | None], call: Callable[[], object], *modules: ModuleType
) -> None:
    """`call()` raises the exception named `expected[0]` (a class of one of `modules`, else a
    builtin), with the message `expected[1]` exactly (unless that is null: not user-visible)."""
    name, message = expected
    assert name is not None
    found = next((getattr(m, name) for m in modules if hasattr(m, name)), None)
    cls = found if found is not None else getattr(builtins, name)
    with pytest.raises(cls) as caught:
        call()
    assert type(caught.value).__name__ == name
    if message is not None:
        assert str(caught.value) == message


def flags(board: Any, move: Any) -> int:
    return int(
        FLAG_CAPTURE * board.is_capture(move)
        | FLAG_EN_PASSANT * board.is_en_passant(move)
        | FLAG_CASTLING * board.is_castling(move)
        | FLAG_KINGSIDE * board.is_kingside_castling(move)
        | FLAG_CHECK * board.gives_check(move)
    )


def ucis(moves: Any) -> list[str]:
    return [move.uci() for move in moves]


def check_moves(
    chess: ModuleType,
    board: Any,
    legal: Sequence[str],
    captures: Sequence[str],
    ep: Sequence[str],
    not_legal: Sequence[str],
) -> None:
    """Legal moves in python-chess's order, captures (whole and by target square), en passant
    captures, and the pseudo-legal moves `is_legal` refuses."""
    assert ucis(board.legal_moves) == list(legal)
    assert ucis(board.generate_legal_moves()) == list(legal)
    assert board.legal_moves.count() == len(legal)
    assert ucis(board.generate_legal_captures()) == list(captures)
    for target in sorted({chess.Move.from_uci(u).to_square for u in captures}):
        masked = board.generate_legal_captures(to_mask=chess.BB_SQUARES[target])
        assert ucis(masked) == [u for u in captures if chess.Move.from_uci(u).to_square == target]
    assert ucis(board.generate_legal_ep()) == list(ep)
    for uci in legal:
        move = chess.Move.from_uci(uci)
        assert move in board.legal_moves and board.is_legal(move)
    for uci in not_legal:
        move = chess.Move.from_uci(uci)
        assert move not in board.legal_moves and not board.is_legal(move)


def check_full(chess: ModuleType, board: Any, record: dict[str, Any]) -> None:
    """Compare `board` with an edge-case record (`edge.json`)."""
    assert board.fen() == record["fen"]
    assert board.fen(en_passant="fen") == record["fen_ep"]
    assert board.epd() == record["epd"]
    assert board.board_fen() == record["board_fen"]
    assert int(board.status()) == record["status"]
    assert board.is_valid() == record["valid"]
    assert board.turn == record["turn"]
    assert board.castling_rights == record["castling_rights"]
    assert board.clean_castling_rights() == record["clean_castling"]
    assert board.ep_square == record["ep_square"]
    assert board.halfmove_clock == record["halfmove_clock"]
    assert board.fullmove_number == record["fullmove_number"]
    assert board.ply() == record["ply"]
    assert board.has_pseudo_legal_en_passant() == record["pseudo_ep"]
    assert board.has_legal_en_passant() == record["legal_ep"]
    assert board.mirror().fen(en_passant="fen") == record["mirror"]
    assert board.transform(chess.flip_horizontal).fen(en_passant="fen") == record["flip"]
    if not record["valid"]:
        assert "legal" not in record
        return
    legal = record["legal"]
    check_moves(chess, board, legal, record["captures"], record["ep_moves"], record["not_legal"])
    moves = [chess.Move.from_uci(u) for u in legal]
    assert [board.san(m) for m in moves] == record["san"]
    assert [flags(board, m) for m in moves] == record["flags"]
    assert board.is_check() == record["check"]
    assert board.is_checkmate() == record["checkmate"]
    assert board.is_stalemate() == record["stalemate"]
    assert board.is_insufficient_material() == record["insufficient"]
    assert board.is_game_over() == record["game_over"]
    assert [board.is_repetition(n) for n in range(1, 6)] == record["repetition"]


def split(text: str | None) -> list[str]:
    return text.split() if text else []


def check_sweep(chess: ModuleType, record: dict[str, Any], *, full: bool = True) -> None:
    """Compare `Board(record["in"])` with a sweep record (`sweep.jsonl.zst`): FEN, EPD and the
    legal moves in order always; with `full` also captures, en passant, `is_legal`, game end,
    SAN and move flags (the costly part)."""
    board = chess.Board(record["in"])
    fen = record.get("fen", record["in"])
    assert board.fen() == fen
    assert board.fen(en_passant="fen") == record.get("fen_ep", record["in"])
    assert board.epd() == " ".join(fen.split()[:4])
    legal = split(record["legal"])
    assert ucis(board.legal_moves) == legal
    if not full:
        return
    assert board.board_fen() == fen.split()[0]
    assert board.status() == chess.STATUS_VALID
    check_moves(
        chess,
        board,
        legal,
        split(record.get("captures")),
        split(record.get("ep")),
        split(record.get("not_legal")),
    )
    state = (
        STATE_CHECK * board.is_check()
        | STATE_CHECKMATE * board.is_checkmate()
        | STATE_STALEMATE * board.is_stalemate()
        | STATE_INSUFFICIENT * board.is_insufficient_material()
        | STATE_GAME_OVER * board.is_game_over()
        | STATE_PSEUDO_EP * board.has_pseudo_legal_en_passant()
        | STATE_LEGAL_EP * board.has_legal_en_passant()
    )
    assert state == record["state"]
    moves = [chess.Move.from_uci(u) for u in legal]
    assert " ".join(board.san(m) for m in moves) == record["san"]
    assert "".join(B32[flags(board, m)] for m in moves) == record["flags"]

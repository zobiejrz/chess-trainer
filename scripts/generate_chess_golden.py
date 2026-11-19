"""Write the golden chess fixtures in `tests/chesscore/golden/`. See native DESIGN §5.5-§5.6.

Temporary: card 11 deletes this script (the fixtures stay). It runs python-chess on CC0 and
project-authored inputs and writes what it observes, so that the native chess core of cards
05-10 can be proven against today's behaviour. The app-level fixture (`app.json`, and the
service part of `syzygy.json`) comes from the app's own code: it pins what users see, whatever
chess core sits under it.

Output is deterministic: JSON with sorted keys, UTF-8, LF; the large position sweep is JSON
lines compressed with zstd (compared decompressed by `--check`, so a zstd upgrade does not
matter). `syzygy.json` needs the local 3-4-5 tables in `data/syzygy`
(`scripts/fetch_tablebases.py`); without them it is skipped with a note.

    .venv/bin/python scripts/generate_chess_golden.py [--check]
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import logging
import sys
import tempfile
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from functools import partial
from importlib import resources
from pathlib import Path
from typing import Any, Protocol

import chess
import chess.pgn
import chess.svg
import chess.syzygy
import zstandard

from chess_trainer.analysis import AnalysisTree, files
from chess_trainer.analysis.sources import line_game
from chess_trainer.endgames import pool as endgame_pool
from chess_trainer.setbuild.cli import main as wpset_main
from chess_trainer.setfile import (
    Puzzle,
    PuzzleSet,
    Section,
    SetFileError,
    decode_move,
    decode_payload,
    decode_position,
    encode_move,
    encode_payload,
    encode_position,
    loads,
    normalize_board,
    sorted_legal_moves,
)
from chess_trainer.setfile.codec import encode_record
from chess_trainer.storage import events
from chess_trainer.tablebase import TablebaseService, Unsupported

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "tests" / "chesscore" / "golden"
LICHESS_SAMPLE = GOLDEN / "inputs" / "lichess_2026-10_sample.pgn"
SYZYGY = ROOT / "data" / "syzygy"
GAMES_PGN = ROOT / "tests" / "data" / "endgame_pool" / "games.pgn"
EVAL_FIXTURES = ROOT / "tests" / "player_eval" / "fixtures"
OPENING_PGNS = ROOT / "scripts" / "openings"

POOL_STEP = 25
"""Every 25th position of the bundled endgame pool gets a full sweep record (all of them are
round-tripped through FEN in `pool_fens.txt.zst`)."""

Json = Any


def meta(sources: str) -> dict[str, str]:
    return {
        "generator": "scripts/generate_chess_golden.py (native DESIGN §5.6)",
        "python_chess": chess.__version__,
        "sources": sources,
    }


def compact(data: Json) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def depth(data: Json) -> int:
    if isinstance(data, dict):
        return 99 if data else 0
    if isinstance(data, list):
        return 1 + max(map(depth, data), default=0)
    return 0


def pretty(data: Json, indent: int = 0) -> str:
    """JSON with sorted keys, one member or item per line, except that a list nested at most
    three deep (a row: scalars, lists of them, lists of those) stays on one line."""
    if depth(data) <= 3:
        return compact(data)
    pad, end = " " * (indent + 1), " " * indent
    if isinstance(data, dict):
        items = [f"{pad}{compact(k)}: {pretty(v, indent + 1)}" for k, v in sorted(data.items())]
        return "{\n" + ",\n".join(items) + "\n" + end + "}"
    items = [pad + pretty(v, indent + 1) for v in data]
    return "[\n" + ",\n".join(items) + "\n" + end + "]"


def json_bytes(data: Json) -> bytes:
    return (pretty(data) + "\n").encode()


def zst(text: str) -> bytes:
    compressor = zstandard.ZstdCompressor(level=19, write_checksum=True, write_content_size=True)
    return compressor.compress(text.encode())


def error(exc: BaseException, *, message: bool = True) -> list[str | None]:
    """An exception as `[class name, message]`; `message=False` where the text never reaches a
    user (it is Python's own, e.g. `list.index`), so only the class is pinned."""
    return [type(exc).__name__, str(exc) if message else None]


class HasUci(Protocol):
    """A move of python-chess or of the app's own type (native from card 06b)."""

    def uci(self) -> str: ...


def uci_list(moves: Iterable[HasUci]) -> list[str]:
    return [move.uci() for move in moves]


# -- position records --------------------------------------------------------------------------

B32 = "0123456789abcdefghijklmnopqrstuv"
"""One character per move flag value in the sweep (flags < 32)."""

FLAG_CAPTURE, FLAG_EN_PASSANT, FLAG_CASTLING, FLAG_KINGSIDE, FLAG_CHECK = 1, 2, 4, 8, 16
STATE_CHECK, STATE_CHECKMATE, STATE_STALEMATE, STATE_INSUFFICIENT = 1, 2, 4, 8
STATE_GAME_OVER, STATE_PSEUDO_EP, STATE_LEGAL_EP = 16, 32, 64


def move_flags(board: chess.Board, move: chess.Move) -> int:
    return (
        FLAG_CAPTURE * board.is_capture(move)
        | FLAG_EN_PASSANT * board.is_en_passant(move)
        | FLAG_CASTLING * board.is_castling(move)
        | FLAG_KINGSIDE * board.is_kingside_castling(move)
        | FLAG_CHECK * board.gives_check(move)
    )


def not_legal(board: chess.Board) -> list[str]:
    """Pseudo-legal moves that are not legal (sorted): `is_legal` must say no to them."""
    legal = set(board.legal_moves)
    return sorted(m.uci() for m in board.generate_pseudo_legal_moves() if m not in legal)


def full_record(board: chess.Board) -> dict[str, Json]:
    """Everything a position shows (edge cases: readable, one key per query)."""
    record: dict[str, Json] = {
        "fen": board.fen(),
        "fen_ep": board.fen(en_passant="fen"),
        "epd": board.epd(),
        "board_fen": board.board_fen(),
        "status": int(board.status()),
        "valid": board.is_valid(),
        "turn": board.turn,
        "castling_rights": board.castling_rights,
        "clean_castling": board.clean_castling_rights(),
        "ep_square": board.ep_square,
        "halfmove_clock": board.halfmove_clock,
        "fullmove_number": board.fullmove_number,
        "ply": board.ply(),
        "pseudo_ep": board.has_pseudo_legal_en_passant(),
        "legal_ep": board.has_legal_en_passant(),
        "mirror": board.mirror().fen(en_passant="fen"),
        "flip": board.transform(chess.flip_horizontal).fen(en_passant="fen"),
    }
    if board.is_valid():
        legal = list(board.legal_moves)
        record |= {
            "legal": uci_list(legal),
            "san": [board.san(m) for m in legal],
            "flags": [move_flags(board, m) for m in legal],
            "not_legal": not_legal(board),
            "captures": uci_list(board.generate_legal_captures()),
            "ep_moves": uci_list(board.generate_legal_ep()),
            "check": board.is_check(),
            "checkmate": board.is_checkmate(),
            "stalemate": board.is_stalemate(),
            "insufficient": board.is_insufficient_material(),
            "game_over": board.is_game_over(),
            "repetition": [board.is_repetition(n) for n in range(1, 6)],
        }
    return record


def sweep_record(text: str, src: str) -> dict[str, Json]:
    """A compact record of the position `Board(text)` (no move stack). Keys `fen` / `fen_ep`
    are written only when they differ from the input `in`."""
    board = chess.Board(text)
    assert board.is_valid(), (src, text)
    record: dict[str, Json] = {"in": text, "src": src}
    if (fen := board.fen()) != text:
        record["fen"] = fen
    if (fen_ep := board.fen(en_passant="fen")) != text:
        record["fen_ep"] = fen_ep
    legal = list(board.legal_moves)
    record["legal"] = " ".join(uci_list(legal))
    record["san"] = " ".join(board.san(m) for m in legal)
    record["flags"] = "".join(B32[move_flags(board, m)] for m in legal)
    if captures := uci_list(board.generate_legal_captures()):
        record["captures"] = " ".join(captures)
    if ep := uci_list(board.generate_legal_ep()):
        record["ep"] = " ".join(ep)
    if illegal := not_legal(board):
        record["not_legal"] = " ".join(illegal)
    record["state"] = (
        STATE_CHECK * board.is_check()
        | STATE_CHECKMATE * board.is_checkmate()
        | STATE_STALEMATE * board.is_stalemate()
        | STATE_INSUFFICIENT * board.is_insufficient_material()
        | STATE_GAME_OVER * board.is_game_over()
        | STATE_PSEUDO_EP * board.has_pseudo_legal_en_passant()
        | STATE_LEGAL_EP * board.has_legal_en_passant()
    )
    return record


# -- inputs ------------------------------------------------------------------------------------


def resource_files(folder: str, suffix: str) -> list[tuple[str, bytes]]:
    root = resources.files("chess_trainer.resources").joinpath(folder)
    items = sorted((i for i in root.iterdir() if i.name.endswith(suffix)), key=lambda i: i.name)
    return [(f"{folder}/{item.name}", item.read_bytes()) for item in items]


def bundled_sets() -> list[tuple[str, PuzzleSet]]:
    """The bundled puzzle sets and openings, by resource path."""
    return [
        (name, loads(data))
        for folder in ("sets", "openings")
        for name, data in resource_files(folder, ".wpset")
    ]


def bundled_pool() -> endgame_pool.Pool:
    ((_, data),) = resource_files("endgames", ".wpend")
    return endgame_pool.loads(data)


def eco_keys() -> list[str]:
    text = resources.files("chess_trainer.resources").joinpath("eco", "eco.tsv").read_text("utf-8")
    return [line.split("\t", 1)[0] for line in text.splitlines() if line]


def read_games(text: str) -> list[chess.pgn.Game]:
    stream = io.StringIO(text)
    games = []
    while (game := chess.pgn.read_game(stream)) is not None:
        games.append(game)
    return games


def chesscom_pgns() -> list[str]:
    data = json.loads((EVAL_FIXTURES / "chesscom_games_2024_05.json").read_text("utf-8"))
    return [game["pgn"] for game in data["games"] if "pgn" in game]


def lichess_move_lists() -> list[list[str]]:
    lines = (EVAL_FIXTURES / "lichess_games.ndjson").read_text("utf-8").splitlines()
    return [json.loads(line)["moves"].split() for line in lines if line.strip()]


def text_of(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def as_board(board: Any) -> chess.Board:
    """A python-chess copy of a board the app returns (python-chess until card 06b, native
    after): library-level fixtures always come from python-chess itself."""
    return chess.Board(board.fen(en_passant="fen"))


def as_move(move: Any) -> chess.Move:
    return chess.Move.from_uci(move.uci())


def sweep_inputs() -> Iterator[tuple[str, str]]:
    """`(Board input, source)` of every sweep position, in a fixed order (duplicates included;
    the caller keeps the first)."""
    for name, pset in bundled_sets():
        for index, puzzle in enumerate(pset.puzzles):
            board = as_board(puzzle.position)
            yield board.fen(en_passant="fen"), f"{name}#{index}/0"
            for ply, app_move in enumerate((puzzle.setup_move, *puzzle.solution), 1):
                board.push(as_move(app_move))
                yield board.fen(en_passant="fen"), f"{name}#{index}/{ply}"
    pool = bundled_pool()
    for index in range(0, len(pool), POOL_STEP):
        yield pool.position(index).board.fen(en_passant="fen"), f"endgames/pool.wpend#{index}"
    for number, key in enumerate(eco_keys()):
        yield key, f"eco/eco.tsv#{number}"
    games = [
        ("tests/data/endgame_pool/games.pgn", read_games(text_of(GAMES_PGN))),
        ("chesscom_games_2024_05.json", [g for t in chesscom_pgns() for g in read_games(t)]),
        ("inputs/lichess_2026-10_sample.pgn", read_games(text_of(LICHESS_SAMPLE))),
    ]
    for name, found in games:
        for number, game in enumerate(found):
            board = game.board()
            for ply, move in enumerate(game.mainline_moves(), 1):
                board.push(move)
                yield board.fen(en_passant="fen"), f"{name}#{number}/{ply}"
    for number, sans in enumerate(lichess_move_lists()):
        board = chess.Board()
        for ply, san in enumerate(sans, 1):
            try:
                board.push_san(san)
            except ValueError:  # the fixture holds broken games on purpose
                break
            yield board.fen(en_passant="fen"), f"lichess_games.ndjson#{number}/{ply}"


def build_sweep() -> bytes:
    seen: set[str] = set()
    records = []
    for text, src in sweep_inputs():
        if text not in seen:
            seen.add(text)
            records.append(sweep_record(text, src))
    head = meta(
        "every position of the bundled sets and openings (start and each ply of the line), "
        f"every {POOL_STEP}th endgame-pool position, every eco.tsv key, the games of "
        "tests/data/endgame_pool/games.pgn, the player_eval fixtures and inputs/"
        "lichess_2026-10_sample.pgn; the first occurrence of each input kept"
    ) | {
        "format": "line 1 is this header, then one record per position: in = Board() input; "
        "fen / fen_ep = fen() / fen(en_passant='fen') when they differ from in; legal, san = "
        "legal_moves order and each move's SAN, space-separated; flags = one base-32 digit per "
        "legal move (1 capture, 2 en passant, 4 castling, 8 kingside castling, 16 gives check); "
        "captures = generate_legal_captures(), ep = generate_legal_ep(), not_legal = sorted "
        "pseudo-legal moves that are not legal; state bits: 1 check, 2 checkmate, 4 stalemate, "
        "8 insufficient material, 16 game over, 32 pseudo-legal ep, 64 legal ep",
        "records": len(records),
    }
    return zst("".join(compact(item) + "\n" for item in [head, *records]))


def build_pool_fens() -> bytes:
    pool = bundled_pool()
    head = meta("resources/endgames/pool.wpend (every position, in pool order)") | {
        "format": "line 1 is '# ' and this header, then one fen(en_passant='fen') per line"
    }
    lines = [pool.position(i).board.fen(en_passant="fen") for i in range(len(pool))]
    return zst("".join(line + "\n" for line in ["# " + compact(head), *lines]))


# -- edge cases: scenarios ---------------------------------------------------------------------

START = chess.STARTING_FEN

SCENARIOS: list[tuple[str, str, str]] = [
    # (name, start FEN, moves in UCI; "0000" is a null move)
    (
        "opening with castling both sides",
        START,
        "e2e4 e7e5 g1f3 b8c6 f1c4 g8f6 e1g1 f8c5 d2d3 e8g8",
    ),
    ("castling both ways", "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", "e1g1 e8c8"),
    ("castling through an attacked square", "r3k2r/8/8/8/8/8/5r2/R3K2R w KQkq - 0 1", ""),
    ("castling out of check", "r3k2r/8/8/8/8/8/4r3/R3K2R w KQkq - 0 1", ""),
    ("castling into check", "r3k2r/8/8/8/8/8/7b/R3K2R w KQkq - 0 1", ""),
    ("queenside castling with b1 attacked", "r3k2r/8/8/8/8/8/b7/R3K2R w KQkq - 0 1", "e1c1"),
    ("queenside castling blocked on b1", "r3k2r/8/8/8/8/8/8/RN2K2R w KQkq - 0 1", ""),
    (
        "rights lost when the rooks capture",
        "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
        "a1a8 e8d7 h1h8",
    ),
    ("right lost when a rook is captured", "r3k2r/8/8/8/8/8/1b6/R3K2R b KQkq - 0 1", "b2a1 e1g1"),
    (
        "king moves lose both rights",
        "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
        "e1e2 e8d8 e2e1 d8e8 e1e2 e8d8 e2e1 d8e8",
    ),
    ("rook moves lose one right", "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", "h1h2 a8a7 h2h1 a7a8"),
    ("unclean castling rights", "1r2k1r1/8/8/8/8/8/8/R3K2R w KQkq - 0 1", ""),
    ("en passant", "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2", "e5d6"),
    ("en passant after a double push", START, "e2e4 a7a6 e4e5 d7d5 e5d6"),
    ("double push without a capturer", START, "e2e4 e7e5"),
    ("en passant pinned along the rank", "4k3/8/8/KPp4r/8/8/8/8 w - c6 0 2", ""),
    ("en passant along the pinning diagonal", "1b2k3/8/8/3pP3/8/8/7K/8 w - d6 0 2", "e5d6"),
    ("en passant discovers check", "k7/8/8/3pP3/8/8/8/4K2B w - d6 0 2", "e5d6"),
    ("en passant takes the checking pawn", "4k3/8/8/3pP3/4K3/8/8/8 w - d6 0 2", "e5d6"),
    ("black en passant", "4k3/8/8/8/3Pp3/8/8/4K3 b - d3 0 1", "e4d3"),
    ("two pawns can take en passant", "4k3/8/8/2PpP3/8/8/8/4K3 w - d6 0 2", "c5d6"),
    ("en passant square on the wrong rank", "4k3/8/8/3pP3/8/8/8/4K3 w - d5 0 2", ""),
    ("double check from a discovered rook", "4r1k1/8/8/8/1b6/8/8/4K3 w - - 0 1", "e1f2"),
    ("two pawns give check (python-chess calls it valid)", "4k3/8/8/8/8/3p1p2/4K3/8 w - - 0 1", ""),
    ("capture promotion to a knight", "1n2k3/P7/8/8/8/8/8/4K3 w - - 0 1", "a7b8n"),
    ("promotion with check", "4k3/P7/8/8/8/8/8/4K3 w - - 0 1", "a7a8q"),
    ("black underpromotion", "4k3/8/8/8/8/8/p7/4K3 b - - 0 1", "a2a1r"),
    ("null moves", START, "e2e4 0000 d2d4 0000"),
    ("fool's mate", START, "f2f3 e7e5 g2g4 d8h4"),
    ("stalemate", "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1", ""),
    ("stalemate by a move", "7k/8/6K1/8/8/8/8/5Q2 w - - 0 1", "f1f7"),
    ("mate in the corner", "6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1", "a1a8"),
    ("75-move rule", "4k3/8/8/8/8/8/8/R3K3 w - - 148 100", "a1a2 e8d8"),
    ("fivefold repetition", START, " ".join(["g1f3 g8f6 f3g1 f6g8"] * 4)),
    (
        "a legal en passant square makes a new position",
        "4k3/8/8/8/4p3/8/3P4/4K3 w - - 0 1",
        "d2d4 e8d8 e1d1 d8e8 d1e1 e8d8 e1d1 d8e8 d1e1",
    ),
    (
        "an en passant square nobody can take does not",
        "4k3/8/8/8/8/8/3P4/4K3 w - - 0 1",
        "d2d4 e8d8 e1d1 d8e8 d1e1 e8d8 e1d1 d8e8 d1e1",
    ),
    (
        "lost castling rights make a new position",
        "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
        "e1f1 e8f8 f1e1 f8e8 e1f1 e8f8 f1e1 f8e8",
    ),
    ("SAN: disambiguation by file", "4k3/8/8/8/8/2N3N1/8/4K3 w - - 0 1", "c3e4"),
    ("SAN: disambiguation by rank", "4k3/8/8/2N5/8/2N5/8/4K3 w - - 0 1", "c5e4"),
    ("SAN: disambiguation by file and rank", "4k3/8/8/1Q1Q4/8/1Q6/8/4K3 w - - 0 1", "b5c4"),
    ("SAN: rooks on one file", "4k3/R7/8/8/8/8/R7/4K3 w - - 0 1", "a2a5"),
    ("SAN: a pinned knight needs no disambiguation", "4k3/8/8/8/7b/2N5/5N2/4K3 w - - 0 1", "c3e4"),
    ("SAN: black rooks", "r6r/8/8/4k3/8/8/8/4K3 b - - 0 1", "a8d8"),
    ("SAN: castling with check", "3k4/8/8/8/8/8/8/R3K3 w Q - 0 1", "e1c1"),
    ("SAN: queenside castling mates", "8/8/8/8/8/8/6pp/R3K2k w Q - 0 1", "e1c1"),
    ("insufficient: king vs king", "8/8/8/4k3/8/8/8/4K3 w - - 0 1", ""),
    ("insufficient: king and bishop vs king", "8/8/8/4k3/8/8/8/2B1K3 w - - 0 1", ""),
    ("insufficient: king and knight vs king", "8/8/8/4k3/8/8/8/1N2K3 w - - 0 1", ""),
    ("king and two knights vs king", "8/8/8/4k3/8/8/8/1N2K1N1 w - - 0 1", ""),
    ("insufficient: same-coloured bishops", "2b5/8/8/4k3/8/8/8/4KB2 w - - 0 1", ""),
    ("opposite-coloured bishops", "5b2/8/8/4k3/8/8/8/4KB2 w - - 0 1", ""),
    ("insufficient: three bishops on light squares", "8/8/8/4k3/8/1b6/8/2B1KB2 w - - 0 1", ""),
    ("king and knight vs king and knight", "6n1/8/8/4k3/8/8/8/1N2K3 w - - 0 1", ""),
    ("king and knight vs king and bishop", "5b2/8/8/4k3/8/8/8/1N2K3 w - - 0 1", ""),
    ("king and pawn vs king", "8/8/8/4k3/8/8/4P3/4K3 w - - 0 1", ""),
    ("king and rook vs king", "8/8/8/4k3/8/8/8/R3K3 w - - 0 1", ""),
    ("king, bishop and knight vs king", "8/8/8/4k3/8/8/8/1NB1K3 w - - 0 1", ""),
    ("status: no white king", "4k3/8/8/8/8/8/8/8 w - - 0 1", ""),
    ("status: no black king", "8/8/8/8/8/8/8/4K3 w - - 0 1", ""),
    ("status: too many kings", "4k3/8/8/8/8/8/8/3KK3 w - - 0 1", ""),
    ("status: nine white pawns", "4k3/8/8/8/P7/8/PPPPPPPP/4K3 w - - 0 1", ""),
    ("status: nine black pawns", "4k3/pppppppp/8/p7/8/8/8/4K3 w - - 0 1", ""),
    ("status: pawn on the back rank", "P3k3/8/8/8/8/8/8/4K3 w - - 0 1", ""),
    ("status: black pawn on the first rank", "4k3/8/8/8/8/8/8/p3K3 w - - 0 1", ""),
    ("status: seventeen white pieces", "4k3/4p3/8/8/8/QQQQQQQQ/PPPPPPPP/4K3 w - - 0 1", ""),
    ("status: seventeen black pieces", "4k3/pppppppp/qqqqqqqq/8/8/8/4P3/4K3 b - - 0 1", ""),
    ("status: castling right without its rook", "4k3/8/8/8/8/8/8/4K3 w K - 0 1", ""),
    ("status: castling right after the king moved", "r3k2r/8/8/8/8/8/8/R4K1R w KQkq - 0 1", ""),
    ("status: en passant square without a pawn", START.replace("w KQkq -", "b KQkq e3"), ""),
    ("status: side not to move in check", "4k3/8/8/8/8/8/8/4R1K1 w - - 0 1", ""),
    ("status: empty board", "8/8/8/8/8/8/8/8 w - - 0 1", ""),
    ("status: three checkers", "4k3/8/8/8/8/3n1n2/8/4K2r w - - 0 1", ""),
    ("status: two rooks check along one rank", "4k3/8/8/8/8/8/8/r3K2r w - - 0 1", ""),
    ("status: a check the double push cannot explain", "4k3/8/8/3pP3/8/8/8/r3K3 w - d6 0 2", ""),
    ("status: many flags", "QQQQQQQQ/QQQQQQQQ/8/8/8/8/8/k6K w KQ e3 0 1", ""),
    # card 05b's differential fuzz (native DESIGN §11.4, observed): a push cleans the castling
    # rights, en passant onto an empty sixth-rank square with no pushed pawn in front, an aligned
    # double check through another king
    ("a push cleans unclean castling rights", "r3k3/8/8/8/8/8/8/1R2K2R w BHq - 0 1", "h1h2 a8a7"),
    ("a null move cleans castling rights", "4k3/8/8/8/8/8/8/4K3 b K - 0 1", "0000"),
    ("en passant with no pawn in front", "7k/8/8/3P1P2/8/8/8/K7 w - e6 0 1", "d5e6"),
    ("en passant takes an own pawn in front", "7k/4n3/8/3PPP2/8/8/8/K7 w - e6 0 1", "d5e6"),
    ("en passant with no pawn in front exposes the king", "7k/8/8/K2Pn2r/8/8/8/8 w - e6 0 1", ""),
    ("status: a double check aligned through another king", "R7/8/k1Q5/8/7K/8/6k1/8 b - - 0 1", ""),
    ("status: the same double check without it", "R7/8/k1Q5/8/7K/8/8/8 b - - 0 1", ""),
    ("promoted marker in the FEN", "4k3/8/8/8/8/8/8/Q~3K3 w - - 0 1", ""),
]


def build_edge() -> bytes:
    scenarios = []
    for name, start, moves in SCENARIOS:
        board = chess.Board(start)
        records = [full_record(board)]
        for uci in moves.split():
            move = chess.Move.from_uci(uci)
            assert not move or move in board.legal_moves, (name, uci)
            board.push(move)
            records.append(full_record(board))
        scenarios.append({"name": name, "start": start, "moves": moves.split(), "records": records})
    return json_bytes(
        {
            "meta": meta("project-authored positions and move sequences (in the generator)"),
            "format": "records[0] is Board(start), records[i] the board after push(moves[i-1]) "
            "(Move.from_uci); flags as in sweep.jsonl.zst; repetition = is_repetition(1..5); "
            "the move keys only for valid positions",
            "scenarios": scenarios,
        }
    )


# -- FEN parsing -------------------------------------------------------------------------------

S = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR"
E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR"
FEN_INPUTS: list[str | None] = [
    f"{S} w KQkq - 0 1",
    f"{S} w KQkq -",
    f"{S} w KQkq - 5",
    f"{S} w",
    S,
    f"  {S}   w  KQkq  -  0  1 ",
    f"{S}\tw\tKQkq\t-\t0\t1",
    f"{S} w KQkq - 0 1\n",
    f"{S} b KQkq - 12 40",
    f"{S} w KQkq - 0 1 extra",
    f"{S} w KQkq - 0 1 it's",
    f"{S} w KQkq - 0 1;",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP w KQkq - 0 1",
    f"{S}/8 w KQkq - 0 1",
    "rnbqkbnr/ppppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "rnbqkbnr/ppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "rnbqkbnr/pppppppp/44/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "rnbqkbnr/pppppppp/9/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "rnbqkbnr/pppppppp/0/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "rnbqkbnx/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBN~R w KQkq - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKB~R w KQkq - 0 1",
    "4k3/8/8/8/8/8/8/Q~3K3 w - - 0 1",
    f"{S} x KQkq - 0 1",
    f"{S} W KQkq - 0 1",
    f"{S} w KQkqX - 0 1",
    f"{S} w qkQK - 0 1",
    f"{S} w KKQ - 0 1",
    f"{S} w Kk - 0 1",
    f"{S} w kq - 0 1",
    f"{S} w HAha - 0 1",
    f"{S} w e4 - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w AH - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w Bb - 0 1",
    "1r2k1r1/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "4k3/8/8/8/8/8/8/4K3 w KQkq - 0 1",
    f"{E4} b KQkq e3 0 1",
    f"{E4} b KQkq e4 0 1",
    f"{E4} b KQkq z9 0 1",
    f"{E4} b KQkq E3 0 1",
    f"{E4} b KQkq -- 0 1",
    f"{E4} b KQkq e3e4 0 1",
    "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2",
    "4k3/8/8/3p4/8/8/8/4K3 w - d6 0 2",
    f"{S} w KQkq - -1 1",
    f"{S} w KQkq - x 1",
    f"{S} w KQkq - 0 0",
    f"{S} w KQkq - 0 -3",
    f"{S} w KQkq - 0 x",
    f"{S} w KQkq - +3 +4",
    f"{S} w KQkq - 1_0 1",
    f"{S} w KQkq - \uff10 1",
    f"{S} w KQkq - \u00b9 1",
    f"{S} w - - 99999999999 1",
    f"{S} w KQkq - 0.5 1",
    "",
    "   ",
    "8/8/8/8/8/8/8/8 w - - 0 1",
    "8/8/8/8/8/8/8/8",
    # card 05b's differential fuzz (native DESIGN §11.4, observed): castling letters by where
    # the king stands, castling written with the king on the a-file, en passant onto an empty
    # sixth-rank square
    "4k3/8/8/8/8/8/8/R3K3 w K - 0 1",
    "4k3/8/8/8/8/8/8/4K2R w Q - 0 1",
    "4k3/8/8/8/8/8/8/4K3 w Q - 0 1",
    "4k3/8/8/8/8/8/8/R3Kr2 w K - 0 1",
    "4k3/8/8/8/8/8/4K3/7R w Q - 0 1",
    "4k3/8/8/8/8/8/K7/1R6 w KQ - 0 1",
    "4k3/8/8/8/8/8/8/1K1R2K1 w KQ - 0 1",
    "4k3/8/8/8/8/8/8/2R5 w KQ - 0 1",
    "8/8/8/8/8/8/8/R3K3 w KQkq - 0 1",
    "1r6/8/8/8/8/8/8/k7 b kq - 0 1",
    "4k3/8/8/8/8/8/K7/R3K2R w KQ - 0 1",
    "4k3/K7/8/8/8/8/8/R1R1K3 w Q - 0 1",
    "4k3/K7/8/8/8/8/8/R3K3 w Q - 0 1",
    "7k/8/8/3P1P2/8/8/8/K7 w - e6 0 1",
    "7k/8/8/K2Pn2r/8/8/8/8 w - e6 0 1",
    None,
]


def board_state(board: chess.Board) -> dict[str, Json]:
    return {
        "fen": board.fen(),
        "fen_ep": board.fen(en_passant="fen"),
        "turn": board.turn,
        "castling_rights": board.castling_rights,
        "ep_square": board.ep_square,
        "halfmove_clock": board.halfmove_clock,
        "fullmove_number": board.fullmove_number,
        "promoted": board.promoted,
        "occupied": board.occupied,
        "status": int(board.status()),
    }


def build_fen() -> bytes:
    cases: list[dict[str, Json]] = []
    for text in FEN_INPUTS:
        try:
            cases.append({"in": text, "board": board_state(chess.Board(text))})
        except ValueError as exc:
            cases.append({"in": text, "error": error(exc)})
    return json_bytes(
        {
            "meta": meta("project-authored FEN strings (in the generator)"),
            "format": "Board(in) (in = null: Board(None)) gives board or raises error",
            "cases": cases,
            "empty": board_state(chess.Board.empty()),
        }
    )


# -- names, constants, tables ------------------------------------------------------------------

STATUS_VALUES = [0, 1, 2, 32, 256, 512, 1024, 2051, 65536, 98304, 1088, 1 | 4 | 8 | 256 | 4096]
MASKS = [
    0,
    1,
    1 << 63,
    0xFF,
    0xFF00000000000000,
    0x8100000000000081,
    0x55AA55AA55AA55AA,
    (1 << 64) - 1,
]


def build_names() -> bytes:
    data = {
        "meta": meta("python-chess's constants and functions over every input they take"),
        "colors": {"WHITE": chess.WHITE, "BLACK": chess.BLACK, "COLORS": list(chess.COLORS)},
        "piece_types": {
            "PIECE_TYPES": list(chess.PIECE_TYPES),
            "names": {
                n: getattr(chess, n) for n in ("PAWN", "KNIGHT", "BISHOP", "ROOK", "QUEEN", "KING")
            },
            "piece_name": [chess.piece_name(t) for t in chess.PIECE_TYPES],
            "piece_symbol": [chess.piece_symbol(t) for t in chess.PIECE_TYPES],
        },
        "FILE_NAMES": list(chess.FILE_NAMES),
        "RANK_NAMES": list(chess.RANK_NAMES),
        "STARTING_FEN": chess.STARTING_FEN,
        "squares": {
            "SQUARES": list(chess.SQUARES),
            "constants": {
                chess.square_name(s).upper(): getattr(chess, chess.square_name(s).upper())
                for s in chess.SQUARES
            },
            "square_name": [chess.square_name(s) for s in chess.SQUARES],
            "square_file": [chess.square_file(s) for s in chess.SQUARES],
            "square_rank": [chess.square_rank(s) for s in chess.SQUARES],
            "square": [[chess.square(f, r) for r in range(8)] for f in range(8)],
            "distance": [
                "".join(str(chess.square_distance(a, b)) for b in chess.SQUARES)
                for a in chess.SQUARES
            ],
        },
        "parse_square": [
            parse_square(name)
            for name in ("a1", "h8", "e4", "A1", "a0", "a9", "i1", "", "e44", " e4")
        ],
        "pieces": [
            piece_case(symbol)
            for symbol in ("P", "N", "B", "R", "Q", "K", "p", "n", "b", "r", "q", "k", "x", "")
        ],
        "status": {
            "members": [[m.name, m.value] for m in chess.Status],
            "STATUS_VALID": int(chess.STATUS_VALID),
            "repr": [
                {
                    "value": v,
                    "repr": repr(chess.Status(v)),
                    "flags": [str(f.name) for f in chess.Status(v)],
                }
                for v in STATUS_VALUES
            ],
        },
        "bitboards": {
            "BB_EMPTY": chess.BB_EMPTY,
            "BB_RANK_1": chess.BB_RANK_1,
            "BB_RANK_8": chess.BB_RANK_8,
            "BB_A1": chess.BB_A1,
            "BB_H1": chess.BB_H1,
            "BB_SQUARES": list(chess.BB_SQUARES),
            "BB_KNIGHT_ATTACKS": list(chess.BB_KNIGHT_ATTACKS),
            "BB_KING_ATTACKS": list(chess.BB_KING_ATTACKS),
            "BB_PAWN_ATTACKS": [list(chess.BB_PAWN_ATTACKS[c]) for c in (chess.BLACK, chess.WHITE)],
            "empty_board_rays": {
                "diag": [chess.BB_DIAG_ATTACKS[s][0] for s in chess.SQUARES],
                "rank": [chess.BB_RANK_ATTACKS[s][0] for s in chess.SQUARES],
                "file": [chess.BB_FILE_ATTACKS[s][0] for s in chess.SQUARES],
            },
        },
        "masks": [
            {
                "mask": mask,
                "popcount": chess.popcount(mask),
                "scan_forward": list(chess.scan_forward(mask)),
                "square_set": list(chess.SquareSet(mask)),
                "len": len(chess.SquareSet(mask)),
                "flip_horizontal": chess.flip_horizontal(mask),
            }
            for mask in MASKS
        ],
    }
    data["format"] = "BB_PAWN_ATTACKS is indexed [BLACK, WHITE] = [0, 1] like python-chess"
    return json_bytes(data)


def parse_square(name: str) -> dict[str, Json]:
    try:
        return {"in": name, "square": chess.parse_square(name)}
    except ValueError as exc:
        return {"in": name, "error": error(exc, message=False)}


def piece_case(symbol: str) -> dict[str, Json]:
    try:
        piece = chess.Piece.from_symbol(symbol)
    except (ValueError, IndexError) as exc:
        return {"in": symbol, "error": error(exc, message=False)}
    return {
        "in": symbol,
        "piece_type": piece.piece_type,
        "color": piece.color,
        "symbol": piece.symbol(),
    }


# -- moves: UCI, SAN, legality, copies ---------------------------------------------------------

UCI_STRINGS = [
    "e2e4",
    "e7e8q",
    "e7e8r",
    "e7e8b",
    "e7e8n",
    "e7e8k",
    "e7e8p",
    "e7e8Q",
    "e7e8=q",
    "h7h8r",
    "P@e4",
    "p@e4",
    "K@e4",
    "Q@a1",
    "P@E4",
    "@e4",
    "0000",
    "a1a1",
    "e2e2",
    "E2E4",
    "e2e4 ",
    " e2e4",
    "e2e4\n",
    "",
    "e2",
    "e2e4q5",
    "e2e9",
    "i2i4",
    "e1g1",
    "e1h1",
]
MOVE_ARGS: list[tuple[int, int, int | None, int | None]] = [
    (chess.E1, chess.G1, None, None),
    (chess.E8, chess.C8, None, None),
    (chess.E7, chess.E8, chess.QUEEN, None),
    (chess.A2, chess.A1, chess.KNIGHT, None),
    (chess.E4, chess.E4, None, chess.PAWN),
    (chess.A1, chess.A1, None, None),
    (chess.H8, chess.H8, None, None),
]

PARSE_UCI: list[tuple[str, list[str]]] = [
    (
        START,
        ["e2e4", "g1f3", "e2e5", "e7e5", "zz", "e2e4q", "E2E4", "0000", "P@e4", "a1a1", "e1g1"],
    ),
    ("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", ["e1g1", "e1h1", "e1c1", "e1a1", "e1b1", "e1d1"]),
    ("r3k2r/8/8/8/8/8/8/R3K2R b kq - 0 1", ["e8g8", "e8h8", "e8a8", "e1g1"]),
    ("4k3/8/8/8/8/8/8/R3K2R w - - 0 1", ["e1g1", "e1h1"]),
    ("1n2k3/P7/8/8/8/8/8/4K3 w - - 0 1", ["a7a8", "a7a8q", "a7b8n", "a7a8k", "a7a8p", "a7b8"]),
    ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2", ["e5d6", "e5e6", "e5f6"]),
]

SAN_INPUTS: list[tuple[str, list[str]]] = [
    (
        START,
        [
            "e4",
            "e2e4",
            "e2-e4",
            "Pe4",
            "pe4",
            "e4+",
            "e4#",
            "e4!",
            "e4?!",
            "Nf3",
            "Ngf3",
            "Ng1f3",
            "N1f3",
            "Ng1-f3",
            "Ng1xf3",
            "nf3",
            "NF3",
            "Nf3+",
            "Nd2",
            "e5",
            "e3e4",
            "e2e5",
            "e2xe4",
            "xe4",
            "exd5",
            "Ke2",
            "Kxe2",
            "N@f3",
            "--",
            "Z0",
            "0000",
            "@@@@",
            "O-O",
            "0-0",
            "",
            "  ",
            "e",
            "Nf3 ",
            " Nf3",
        ],
    ),
    (
        "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
        [
            "O-O",
            "0-0",
            "O-O-O",
            "0-0-0",
            "o-o",
            "OO",
            "O-O+",
            "O-O-O#",
            "Kg1",
            "Ke1g1",
            "e1g1",
            "e1h1",
            "Kxh1",
            "Rh2",
            "Rhh2",
            "R1h2",
        ],
    ),
    (
        "1n2k3/P7/8/8/8/8/8/4K3 w - - 0 1",
        [
            "a8=Q",
            "a8Q",
            "a8q",
            "a8=q",
            "axb8=N",
            "axb8N",
            "ab8=N",
            "ab8N",
            "xb8=N",
            "a8",
            "a8=K",
            "a8=P",
            "a7a8q",
            "a7a8",
            "axb8=Q+",
            "a8=Q+",
            "a8=Q#",
            "Pa8=Q",
            "a8/Q",
            "a8(Q)",
        ],
    ),
    (
        "4k3/8/8/8/8/2N3N1/8/4K3 w - - 0 1",
        ["Ne4", "Nce4", "Nge4", "Nc3e4", "N3e4", "Nde4", "Nxe4", "Ne2"],
    ),
    ("4k3/8/8/2N5/8/2N5/8/4K3 w - - 0 1", ["Nd5", "Ne4", "N5e4", "N3e4", "Nce4", "Nc5e4"]),
    (
        "4k3/8/8/1Q1Q4/8/1Q6/8/4K3 w - - 0 1",
        ["Qc4", "Qbc4", "Q5c4", "Qb5c4", "Qd5c4", "Qb3c4", "Qb4", "Qd4", "Q3b4", "Qbd3"],
    ),
    ("4k3/8/8/8/7b/2N5/5N2/4K3 w - - 0 1", ["Ne4", "Nce4", "Nfe4", "Nd1", "Nf2e4"]),
    (
        "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2",
        ["exd6", "ed6", "exd6e.p.", "exd6 e.p.", "e5d6", "dxe6", "xd6"],
    ),
    # card 05b's differential fuzz (native DESIGN §11.5, observed): the move a "no matching
    # legal move" message names
    (
        "2k4r/ppp1r1pp/3p3n/4p3/2B5/8/PP3PPP/1Q3RK1 w - - 0 1",
        ["b2g8", "h2h1", "b2g8=N", "b2xg8", "a1a8", "b1h1"],
    ),
    ("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", ["e8a8", "e8h8"]),
    ("r3k2r/8/8/8/8/8/8/R3K2R w - - 0 1", ["e1a8", "e8a8q"]),
    ("8/8/8/8/8/8/8/K3k3 w - - 0 1", ["e1h1", "e1a1"]),
    ("r3q2r/8/8/8/8/8/8/R3Q2R w - - 0 1", ["e1a1"]),
    ("4k3/8/8/8/3Pp3/8/8/4K3 b - d3 0 1", ["exd3", "ed3", "Kd7", "Kxd7"]),
]

VARIATIONS: list[tuple[str, str]] = [
    (START, "e2e4 e7e5 g1f3 b8c6 f1b5"),
    (START, ""),
    (START, "e2e4"),
    ("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1", "e7e5 g1f3 b8c6"),
    ("r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 5 37", "e8c8 e1g1 d8d1 f1d1"),
    ("1n2k3/P7/8/8/8/8/8/4K3 w - - 0 1", "a7b8q e8d7 b8b7"),
    (START, "f2f3 e7e5 g2g4 d8h4"),
    (START, "e2e4 0000 d2d4"),
]

IS_LEGAL: list[tuple[str, list[str]]] = [
    (START, ["e2e4", "e2e5", "0000", "P@e4", "e3e4", "e7e5", "g1f3", "e1g1", "e2e4q", "e2e4n"]),
    ("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", ["e1g1", "e1h1", "e1c1", "e1a1", "e1f1"]),
    ("1n2k3/P7/8/8/8/8/8/4K3 w - - 0 1", ["a7a8", "a7a8q", "a7a8k", "a7a8p", "a7b8n"]),
    # card 05b (native DESIGN §11.4, observed): en passant with no pushed pawn in front
    ("7k/8/8/3P1P2/8/8/8/K7 w - e6 0 1", ["d5e6", "f5e6", "d5d6"]),
    ("7k/8/8/K2Pn2r/8/8/8/8 w - e6 0 1", ["d5e6", "d5d6"]),
    ("4k3/8/8/KPp4r/8/8/8/8 w - c6 0 2", ["b5c6", "b5b6", "a5b6"]),
]

EQ_CASES: list[tuple[str, str, str, str]] = [
    # (FEN a, moves pushed on a, FEN b, moves pushed on b)
    (START, "", START, ""),
    (START, "g1f3 g8f6 f3g1 f6g8", START, ""),
    (START, "", START.replace(" 0 1", " 0 2"), ""),
    (START, "", START.replace(" 0 1", " 1 1"), ""),
    (START, "", START.replace(" w ", " b "), ""),
    ("4k3/8/8/3p4/8/8/8/4K3 w - d6 0 2", "", "4k3/8/8/3p4/8/8/8/4K3 w - - 0 2", ""),
    ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2", "", "4k3/8/8/3pP3/8/8/8/4K3 w - - 0 2", ""),
    ("1r2k1r1/8/8/8/8/8/8/R3K2R w KQkq - 0 1", "", "1r2k1r1/8/8/8/8/8/8/R3K2R w KQ - 0 1", ""),
    ("4k3/8/8/8/8/8/8/Q~3K3 w - - 0 1", "", "4k3/8/8/8/8/8/8/Q3K3 w - - 0 1", ""),
]


def pushed(fen: str, moves: str) -> chess.Board:
    board = chess.Board(fen)
    for uci in moves.split():
        board.push_uci(uci)
    return board


def move_fields(move: chess.Move) -> list[int | None]:
    return [move.from_square, move.to_square, move.promotion, move.drop]


def build_moves() -> bytes:
    from_uci: list[dict[str, Json]] = []
    for text in UCI_STRINGS:
        try:
            move = chess.Move.from_uci(text)
        except ValueError as exc:
            from_uci.append({"in": text, "error": error(exc)})
        else:
            from_uci.append(
                {
                    "in": text,
                    "move": move_fields(move),
                    "uci": move.uci(),
                    "str": str(move),
                    "bool": bool(move),
                }
            )
    constructed = [
        {"args": list(args), "uci": chess.Move(*args).uci(), "bool": bool(chess.Move(*args))}
        for args in MOVE_ARGS
    ]
    parse_uci: list[dict[str, Json]] = []
    for fen, texts in PARSE_UCI:
        for text in texts:
            board = chess.Board(fen)
            try:
                move = board.push_uci(text)
            except ValueError as exc:
                parse_uci.append({"fen": fen, "uci": text, "error": error(exc)})
            else:
                parse_uci.append(
                    {"fen": fen, "uci": text, "move": move.uci(), "after": board.fen()}
                )
    parse_san: list[dict[str, Json]] = []
    for fen, texts in SAN_INPUTS:
        for text in texts:
            board = chess.Board(fen)
            try:
                move = board.push_san(text)
            except ValueError as exc:
                parse_san.append({"fen": fen, "san": text, "error": error(exc)})
            else:
                parse_san.append(
                    {"fen": fen, "san": text, "move": move.uci(), "after": board.fen()}
                )
    variations = []
    for fen, moves in VARIATIONS:
        board = chess.Board(fen)
        line = [chess.Move.from_uci(u) for u in moves.split()]
        entry: dict[str, Json] = {"fen": fen, "moves": moves.split()}
        try:
            entry["variation_san"] = board.variation_san(line)
        except ValueError as exc:
            entry["variation_san_error"] = error(exc)
        entry["san_and_push"] = [board.san_and_push(move) for move in line]
        entry["after"] = board.fen()
        variations.append(entry)
    is_legal = [
        {"fen": fen, "uci": text, "legal": chess.Board(fen).is_legal(chess.Move.from_uci(text))}
        for fen, texts in IS_LEGAL
        for text in texts
    ]
    equality = []
    for fen_a, moves_a, fen_b, moves_b in EQ_CASES:
        a, b = pushed(fen_a, moves_a), pushed(fen_b, moves_b)
        equality.append(
            {"a": [fen_a, moves_a.split()], "b": [fen_b, moves_b.split()], "equal": a == b}
        )
    copies = []
    for fen, moves in [(START, "g1f3 g8f6 f3g1 f6g8 e2e4"), (START, "g1f3 g8f6 f3g1 f6g8")]:
        board = pushed(fen, moves)
        kept, dropped = board.copy(), board.copy(stack=False)
        copies.append(
            {
                "fen": fen,
                "moves": moves.split(),
                "copy": {
                    "stack": uci_list(kept.move_stack),
                    "equal": kept == board,
                    "repetition2": kept.is_repetition(2),
                    "ply": kept.ply(),
                },
                "copy_no_stack": {
                    "stack": uci_list(dropped.move_stack),
                    "equal": dropped == board,
                    "repetition2": dropped.is_repetition(2),
                    "ply": dropped.ply(),
                },
                "peek": board.peek().uci(),
                "popped": [board.pop().uci() for _ in moves.split()],
                "after_pops": board.fen(),
            }
        )
    return json_bytes(
        {
            "meta": meta("project-authored moves and positions (in the generator)"),
            "from_uci": from_uci,
            "constructed": constructed,
            "parse_uci": parse_uci,
            "parse_san": parse_san,
            "variations": variations,
            "is_legal": is_legal,
            "equality": equality,
            "copies": copies,
            "format": "parse_uci / parse_san: push_uci / push_san on Board(fen) give move and the "
            "board's fen after, or raise error (parse_uci / parse_san raise the same); "
            "constructed: Move(*args)",
        }
    )


# -- queries -----------------------------------------------------------------------------------

SYMBOLS = [(t, c) for c in (chess.WHITE, chess.BLACK) for t in chess.PIECE_TYPES]


def query_record(text: str) -> dict[str, Json]:
    board = chess.Board(text)
    return {
        "in": text,
        "fields": [
            board.pawns,
            board.knights,
            board.bishops,
            board.rooks,
            board.queens,
            board.kings,
            board.occupied_co[chess.WHITE],
            board.occupied_co[chess.BLACK],
            board.promoted,
            int(board.turn),
            board.castling_rights,
            -1 if board.ep_square is None else board.ep_square,
            board.halfmove_clock,
            board.fullmove_number,
        ],
        "occupied": board.occupied,
        "piece_map": [[sq, piece.symbol()] for sq, piece in board.piece_map().items()],
        "pieces": {chess.Piece(t, c).symbol(): list(board.pieces(t, c)) for t, c in SYMBOLS},
        "kings": [board.king(chess.WHITE), board.king(chess.BLACK)],
        "attacks": [board.attacks_mask(sq) for sq in chess.SQUARES],
        "castling": [
            board.has_kingside_castling_rights(chess.WHITE),
            board.has_queenside_castling_rights(chess.WHITE),
            board.has_kingside_castling_rights(chess.BLACK),
            board.has_queenside_castling_rights(chess.BLACK),
        ],
        "mirror": board.mirror().fen(en_passant="fen"),
        "flip": board.transform(chess.flip_horizontal).fen(en_passant="fen"),
        "mirror_flip": board.mirror().transform(chess.flip_horizontal).fen(en_passant="fen"),
    }


def build_queries() -> bytes:
    inputs = [start for _, start, _ in SCENARIOS if chess.Board(start).is_valid()]
    for _, pset in bundled_sets():
        inputs += [puzzle.position.fen(en_passant="fen") for puzzle in pset.puzzles[:5]]
    pool = bundled_pool()
    inputs += [pool.position(i).board.fen(en_passant="fen") for i in range(0, len(pool), 1000)]
    records = [query_record(text) for text in dict.fromkeys(inputs)]
    return json_bytes(
        {
            "meta": meta(
                "the valid edge-case start positions, the first 5 puzzles of every bundled set "
                "and opening, every 1000th endgame-pool position"
            ),
            # The decoded-set cache is gone (after card 06b); the text stays, so do the bytes.
            "format": "fields = the decoded-set cache's 14 ints (storage/set_cache.board_to_json); "
            "piece_map in iteration order; pieces = list(pieces(type, colour)) per symbol; "
            "attacks = attacks_mask(square) for a1..h8; castling = has_kingside / "
            "has_queenside_castling_rights for WHITE then BLACK",
            "positions": records,
        }
    )


# -- PGN ---------------------------------------------------------------------------------------

PGN_TEXTS: list[tuple[str, str]] = [
    ("empty text", ""),
    ("garbage", "hello world"),
    ("moves only", "1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 *"),
    ("no result token", "1. e4 e5 2. Nf3"),
    ("move numbers missing or glued", "e4 e5 2.Nf3 Nc6 3.Bb5 3...a6 *"),
    (
        "results",
        '[Result "1-0"]\n\n1. e4 1-0\n\n[Result "0-1"]\n\n1. f3 e5 2. g4 Qh4# 0-1\n\n'
        '[Result "1/2-1/2"]\n\n1. d4 1/2-1/2\n\n1. c4 *\n',
    ),
    (
        "header escapes and unknown tags in order",
        '[Event "A \\"quoted\\" event \\\\ with backslash"]\n[Zeta "last"]\n[Site "x"]\n'
        '[Alpha "first"]\n'
        '[White "W"]\n[Black "B"]\n[Result "*"]\n[Date "2024.01.02"]\n[Round "3"]\n\n1. e4 *\n',
    ),
    ("header only", '[Event "Only headers"]\n[White "A"]\n'),
    ("headers then blank", '[Event "Blank"]\n\n'),
    (
        "several games",
        '[Event "One"]\n[White "A"]\n[Black "B"]\n[Result "1-0"]\n\n1. e4 e5 1-0\n\n'
        '[Event "Two"]\n[White "C"]\n[Black "D"]\n\n1. d4 d5 2. c4 *\n\n[Event "Three"]\n\n*\n',
    ),
    ("byte order mark", '﻿[Event "BOM"]\n\n1. e4 *\n'),
    (
        "non-ASCII text",
        '[Event "Café Réti \u2013 Ørsted"]\n[White "Łukasz"]\n\n'
        "1. Nf3 {Réti's move \u2013 \u00bd} d5 *\n",
    ),
    (
        "comments, NAGs and suffixes",
        "{Root comment} 1. e4 {first} {second} $1 $14 e5! 2. Nf3?! Nc6!? 3. Bb5?? $201 a6!! "
        "4. Ba4 $10 {after nag} Nf6 *",
    ),
    (
        "semicolon comments and escape lines",
        "1. e4 ; rest of line\ne5 2. Nf3\n% escape line 3. d4\nNc6 { brace ; inside } 3. Bb5 *",
    ),
    (
        "variations",
        "1. e4 (1. d4 d5 (1... Nf6 2. c4) 2. c4) (1. c4) e5 "
        "(1... c5 {Sicilian} 2. Nf3 (2. Nc3) d6) "
        "2. Nf3 Nc6 (2... d6 3. d4) 3. Bb5 *",
    ),
    ("variation comments", "1. e4 ( {before} 1. d4 {after} ) {between} ( 1. c4 ) e5 *"),
    (
        "black to move first",
        '[FEN "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"]\n'
        '[SetUp "1"]\n\n1... e5 2. Nf3 (2. f4 exf4) Nc6 *',
    ),
    (
        "set up position",
        '[SetUp "1"]\n[FEN "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"]\n\n1. e4 Kd7 2. e5 *',
    ),
    ("null moves", "1. e4 -- 2. d4 Z0 3. c4 *"),
    ("castling with zeros", '[FEN "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"]\n\n1. 0-0 0-0-0 *'),
    ("an illegal move drops the rest of its line", "1. e4 e5 2. Qxe7 Nc6 3. Bb5 *"),
    ("an illegal move inside a variation", "1. e4 (1. d4 Qxd2 2. c4) e5 2. Nf3 *"),
    ("an ambiguous move", '[FEN "4k3/8/8/8/8/2N3N1/8/4K3 w - - 0 1"]\n\n1. Ne4 Kd7 *'),
    ("an unknown token", "1. e4 e5 2. Xy9 Nc6 *"),
    ("an unparsable FEN header", '[FEN "nonsense"]\n[SetUp "1"]\n\n1. e4 *'),
    ("an impossible FEN header", '[FEN "4k3/8/8/8/8/8/8/R7 w - - 0 1"]\n[SetUp "1"]\n\n1. Ra8+ *'),
    (
        "standard variant headers",
        '[Variant "Standard"]\n\n1. e4 *\n\n[Variant "From Position"]\n'
        '[FEN "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"]\n\n1. e4 *',
    ),
    (
        "comment commands",
        "1. e4 {[%clk 0:03:00]} e5 {[%clk 1:02:03.4] text [%eval 0.25]} 2. Nf3 "
        "{[%cal Ga1h8,Rb2b4,Bc3c5,Yd4d6] [%csl Ge4,Rd5]} Nc6 {[%clk 0:00:09.95]} "
        "3. Bb5 {[%clk 12:00:00] [%emt 0:00:05] [%cal Ge2e4]} *",
    ),
    (
        "clock forms",
        "1. e4 {[%clk 0:00:00]} e5 {[%clk 9:59:59.9]} 2. Nf3 {[%clk 0:5:7]} "
        "Nc6 {[%clk -0:01:00]} 3. Bb5 {[%clk x]} *",
    ),
    (
        "long main line wraps at 80 columns",
        "1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 4. Ba4 Nf6 5. O-O Be7 6. Re1 b5 7. Bb3 d6 8. c3 O-O 9. h3 "
        "Nb8 10. d4 Nbd7 11. c4 c6 12. cxb5 axb5 13. Nc3 Bb7 14. Bg5 b4 15. Nb1 h6 16. Bh4 c5 "
        "17. dxe5 Nxe4 18. Bxe7 Qxe7 19. exd6 Qf6 20. Nbd2 Nxd6 21. Nc4 Nxc4 22. Bxc4 Nb6 *",
    ),
    (
        "a long comment wraps between words",
        "1. e4 {"
        + " ".join(f"word{i}" for i in range(40))
        + "} e5 {averyveryverylongtokenthatdoesnotbreak"
        "averyveryverylongtokenthatdoesnotbreakaveryveryverylongtoken} *",
    ),
]


def deep_variations(depth: int) -> str:
    """A PGN whose variations nest `depth` levels: at every ply the first legal move (by UCI)
    and a variation with the second, which holds the rest of the line."""
    game = chess.pgn.Game()
    node: chess.pgn.GameNode = game
    board = game.board()
    for _ in range(depth):
        first, second = sorted(board.legal_moves, key=lambda m: m.uci())[:2]
        node.add_variation(first)
        node = node.add_variation(second)
        board.push(second)
    return game.accept(chess.pgn.StringExporter(headers=False, variations=True, comments=False))


def pgn_inputs() -> list[tuple[str, str]]:
    inputs = list(PGN_TEXTS)
    inputs.append(("variations nested 300 deep", deep_variations(300) + "\n"))
    for path in sorted(OPENING_PGNS.glob("*.pgn")):
        inputs.append((f"scripts/openings/{path.name}", text_of(path)))
    inputs.append(("tests/data/endgame_pool/games.pgn", text_of(GAMES_PGN)))
    for number, pgn in enumerate(chesscom_pgns()):
        inputs.append((f"chesscom_games_2024_05.json game {number}", pgn))
    inputs.append(("inputs/lichess_2026-10_sample.pgn", text_of(LICHESS_SAMPLE)))
    return inputs


def node_rows(game: chess.pgn.Game) -> list[list[Json]]:
    """The tree in preorder (main continuation first): [parent index, uci, san, comment, sorted
    NAGs, clock, arrows as [tail, head, colour], is_mainline]; the root has parent -1."""
    rows: list[list[Json]] = []
    stack: list[tuple[int, chess.pgn.GameNode]] = [(-1, game)]
    while stack:
        parent, node = stack.pop()
        index = len(rows)
        move: str | None = None
        san: str | None = None
        if isinstance(node, chess.pgn.ChildNode):
            move, san = node.move.uci(), node.san()
        arrows = [[a.tail, a.head, a.color] for a in node.arrows()]
        rows.append(
            [
                parent,
                move,
                san,
                node.comment,
                sorted(node.nags),
                node.clock(),
                arrows,
                node.is_mainline(),
            ]
        )
        stack.extend((index, child) for child in reversed(node.variations))
    return rows


def game_record(game: chess.pgn.Game) -> dict[str, Json]:
    record: dict[str, Json] = {
        "headers": [[k, v] for k, v in game.headers.items()],
        "errors": [error(e) for e in game.errors],
    }
    try:
        record["board"] = game.board().fen()
    except ValueError as exc:
        record["board_error"] = error(exc)
        return record
    record["nodes"] = node_rows(game)
    record["mainline"] = uci_list(game.mainline_moves())
    record["exported"] = game.accept(
        chess.pgn.StringExporter(headers=True, variations=True, comments=True)
    )
    record["str"] = str(game)
    return record


def read_case(name: str, text: str) -> dict[str, Json]:
    stream = io.StringIO(text)
    games = []
    while (game := chess.pgn.read_game(stream)) is not None:
        games.append(game_record(game))
    scan = io.StringIO(text)
    headers = []
    while True:
        offset = scan.tell()
        found = chess.pgn.read_headers(scan)
        if found is None:
            break
        headers.append([offset, [[k, v] for k, v in found.items()]])
    return {"name": name, "text": text, "games": games, "read_headers": headers, "end": scan.tell()}


BUILD_OPS: list[tuple[str, list[list[Json]]]] = [
    ("empty game", []),
    (
        "headers, moves, variations, comments and NAGs",
        [
            ["header", "White", 'Ann "A" Smith'],
            ["header", "Black", "Bob\\Jones"],
            ["header", "Event", "Club, round 2"],
            ["header", "Annotator", "Me"],
            ["header", "Result", "1-0"],
            ["comment", 0, "A root comment"],
            ["play", 0, "e2e4"],
            ["play", 1, "e7e5"],
            ["play", 1, "c7c5"],
            ["play", 3, "g1f3"],
            ["comment", 2, "main"],
            ["nag", 2, 1],
            ["nag", 2, 14],
            ["nag", 3, 5],
            ["comment", 3, "Sicilian {braces} here"],
            ["play", 2, "g1f3"],
            ["play", 5, "b8c6"],
            ["clock", 5, 179.5],
            [
                "arrows",
                5,
                [[12, 28, "green"], [28, 28, "red"], [6, 21, "blue"], [62, 45, "yellow"]],
            ],
        ],
    ),
    (
        "promote and remove",
        [
            ["play", 0, "e2e4"],
            ["play", 0, "d2d4"],
            ["play", 0, "c2c4"],
            ["play", 1, "e7e5"],
            ["promote_to_main", 3],
            ["remove", 2],
            ["del_header", "Event"],
            ["header", "Round", ""],
        ],
    ),
    (
        "set up from a position with black to move",
        [
            ["setup", "r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 4 30"],
            ["play", 0, "e8c8"],
            ["play", 1, "e1g1"],
            ["play", 0, "h8h1"],
            ["comment", 3, "take the rook"],
            ["clock", 1, 3723.4],
            ["clock", 2, 0.05],
        ],
    ),
    (
        "clocks and arrows rewrite comments",
        [
            ["play", 0, "e2e4"],
            ["comment", 1, "[%clk 0:00:10] note [%eval 0.3] [%cal Ra1a2]"],
            ["clock", 1, 65.25],
            ["arrows", 1, [[0, 63, "green"]]],
            ["play", 1, "e7e5"],
            ["comment", 2, "plain"],
            ["arrows", 2, []],
            ["clock", 2, 0],
            ["play", 2, "g1f3"],
            ["arrows", 3, [[5, 5, "yellow"], [1, 18, "red"]]],
        ],
    ),
]


def apply_ops(ops: Sequence[Sequence[Json]]) -> tuple[chess.pgn.Game, list[str]]:
    """Run build ops on a new Game; returns it and the comment of the touched node after each
    op (empty string for ops that touch no node)."""
    game = chess.pgn.Game()
    nodes: list[chess.pgn.GameNode] = [game]
    comments: list[str] = []
    for op in ops:
        kind, *args = op
        comment = ""
        if kind == "header":
            game.headers[args[0]] = args[1]
        elif kind == "del_header":
            del game.headers[args[0]]
        elif kind == "setup":
            game.setup(chess.Board(args[0]))
        elif kind == "play":
            parent = nodes[args[0]]
            nodes.append(parent.add_variation(parent.board().parse_uci(args[1])))
        elif kind == "comment":
            nodes[args[0]].comment = args[1]
            comment = nodes[args[0]].comment
        elif kind == "nag":
            nodes[args[0]].nags.add(args[1])
        elif kind == "clock":
            nodes[args[0]].set_clock(args[1])
            comment = nodes[args[0]].comment
        elif kind == "arrows":
            nodes[args[0]].set_arrows([chess.svg.Arrow(t, h, color=c) for t, h, c in args[1]])
            comment = nodes[args[0]].comment
        elif kind == "promote_to_main":
            node = nodes[args[0]]
            assert node.parent is not None
            node.parent.promote_to_main(node)
        elif kind == "remove":
            node = nodes[args[0]]
            assert node.parent is not None
            node.parent.remove_variation(node)
        else:
            raise ValueError(f"unknown op {kind}")
        comments.append(comment)
    return game, comments


def build_pgn() -> bytes:
    builds = []
    for name, ops in BUILD_OPS:
        game, comments = apply_ops(ops)
        builds.append({"name": name, "ops": ops, "comments": comments} | game_record(game))
    return json_bytes(
        {
            "meta": meta(
                "project-authored PGN (in the generator), scripts/openings/*.pgn (CC0, the "
                "project's), tests/data/endgame_pool/games.pgn and inputs/lichess_2026-10_sample"
                ".pgn (Lichess game database, CC0), the chess.com fixture's PGN "
                "(tests/player_eval/fixtures, the project's)"
            ),
            "format": "read: chess.pgn.read_game until None (games), read_headers with "
            "stream.tell() before each (read_headers, end = tell() after the last); nodes in "
            "preorder, main continuation first: [parent, uci, san, comment, sorted nags, clock(), "
            "arrows() as [tail, head, color], is_mainline()]; exported = accept(StringExporter("
            "headers=True, variations=True, comments=True)), str = str(game). build: ops run on "
            "Game() (node indices in creation order, 0 = the game), comments = the touched node's "
            "comment after each op",
            "read": [read_case(name, text) for name, text in pgn_inputs()],
            "build": builds,
        }
    )


# -- Syzygy ------------------------------------------------------------------------------------

SYZYGY_FENS: list[str] = [
    "8/8/k7/8/8/2B5/N7/7K b - - 0 1",  # KBN v K, longest DTZ
    "4k3/8/4K3/4P3/8/8/8/8 w - - 0 1",
    "4k3/8/4K3/4P3/8/8/8/8 b - - 0 1",
    "8/8/8/4k3/8/4K3/4P3/8 w - - 0 1",
    "8/8/8/4k3/8/4K3/4P3/8 b - - 0 1",
    "4k3/8/8/8/1pP5/8/8/4K3 b - c3 0 1",  # en passant available
    "4k3/8/8/8/1pP5/8/8/4K3 b - - 0 1",  # the same without it
    "8/8/8/8/1pP5/8/2K5/k7 b - c3 0 1",
    "8/8/8/8/1pP5/8/8/K3k3 b - c3 0 1",  # en passant wins (WDL 2)
    "8/8/8/8/1pP5/8/8/K3k3 b - - 0 1",  # the same without it loses (WDL -2)
    "8/8/8/8/1pP5/8/8/K4k2 b - c3 0 1",  # en passant draws
    "6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1",  # 6 pieces: no table
    "R5k1/5ppp/8/8/8/8/8/6K1 b - - 0 1",  # checkmated (6 pieces)
    "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1",  # stalemate
    "6k1/6Q1/6K1/8/8/8/8/8 b - - 0 1",  # checkmated
    "8/8/8/4k3/8/8/8/4K3 w - - 0 1",  # bare kings
    "8/8/8/4k3/8/8/8/2B1K3 w - - 0 1",
    "8/8/8/4k3/8/8/8/R3K3 w - - 0 1",
    "8/8/8/4k3/8/8/8/R3K3 w - - 90 1",
    "8/8/8/4k3/8/8/8/R3K3 b - - 0 1",
    "8/8/8/8/8/2k5/2p5/2K5 w - - 0 1",
    "8/8/8/8/8/1k6/2p5/2K5 b - - 0 1",
    "8/8/8/8/3k4/8/3p4/3K4 w - - 0 1",
    "8/8/8/8/8/8/3k4/R3K3 w Q - 0 1",  # castling rights
    # Found once by a seeded random search over these materials (native DESIGN §5.6):
    "8/2k4K/8/8/4B3/2n5/8/2B5 w - - 0 1",  # cursed win, DTZ 113
    "8/8/8/K7/3n4/B7/8/1B2k3 b - - 0 1",  # blessed loss, DTZ -106
    "8/5B2/8/5K2/8/7n/4k3/2B5 b - - 0 1",  # loss, DTZ -94
    "8/1k6/3p4/7N/8/8/6K1/3N4 w - - 0 1",  # cursed win, DTZ 104
    "8/3p4/8/8/1k3N2/5K2/8/1N6 b - - 0 1",  # blessed loss, DTZ -101
    "8/3k4/1N4p1/6N1/7K/8/8/8 b - - 0 1",  # loss, DTZ -93
    "4Bk2/8/5K2/8/8/8/8/2n3N1 w - - 0 1",  # win, DTZ 97
    "4B3/6Nk/8/4K3/8/8/n7/8 w - - 0 1",  # cursed win, DTZ 108
    "8/1r6/1B6/8/k7/3K4/8/3R4 w - - 0 1",  # win, DTZ 95
    "8/4RK1k/7B/8/8/8/1r6/8 w - - 0 1",  # cursed win, DTZ 102
    "4k3/8/8/8/8/8/8/8 w - - 0 1",  # invalid
]


POOL_SCAN = 20_000
"""How many endgame-pool positions (from the first) the Syzygy selection looks at."""


def pool_selection(tables: chess.syzygy.Tablebase) -> list[str]:
    """Endgame-pool positions with at most 5 pieces among the first `POOL_SCAN`: the first 4 of
    each WDL value and the first 6 with |DTZ| of 60 or more, in pool order."""
    pool = bundled_pool()
    by_wdl: dict[int, int] = {}
    long = 0
    picked: list[str] = []
    for index in range(min(len(pool), POOL_SCAN)):
        board = as_board(pool.position(index).board)
        if chess.popcount(board.occupied) > 5 or board.castling_rights:
            continue
        if not any(True for _ in board.generate_legal_moves()):
            continue
        wdl, dtz = tables.probe_wdl(board), tables.probe_dtz(board)
        take = by_wdl.get(wdl, 0) < 4
        if take:
            by_wdl[wdl] = by_wdl.get(wdl, 0) + 1
        if abs(dtz) >= 60 and long < 6:
            long += 1
            take = True
        if take:
            picked.append(board.fen())
    return picked


def cursed_children(tables: chess.syzygy.Tablebase, fens: Sequence[str]) -> list[str]:
    """For each blessed loss (WDL -1) among `fens`, its first child (by UCI) that is a cursed
    win (WDL 1) for the opponent."""
    found: list[str] = []
    for fen in fens:
        board = chess.Board(fen)
        if not probable(board) or tables.probe_wdl(board) != -1:
            continue
        for move in sorted(board.legal_moves, key=lambda m: m.uci()):
            board.push(move)
            if tables.probe_wdl(board) == 1:
                found.append(board.fen())
                break
            board.pop()
    return found


def probable(board: chess.Board) -> bool:
    return board.is_valid() and not board.castling_rights and chess.popcount(board.occupied) <= 5


def probe(fn: Callable[[], int]) -> Json:
    try:
        return fn()
    except KeyError as exc:  # MissingTableError
        return {"error": error(exc, message=False)}


def with_clocks(fen: str, dtz: int) -> list[str]:
    """`fen` at the last halfmove clock where a DTZ of `dtz` still fits in 50 moves, and the
    first where it does not."""
    parts = fen.split()
    return [" ".join([*parts[:4], str(c), parts[5]]) for c in (100 - abs(dtz), 101 - abs(dtz))]


def tablebase_board(fen: str) -> Any:
    """A board of the type the endgame code hands the tablebase service (python-chess until
    card 07b, then native; native DESIGN §9.3 B2, B11)."""
    data = (ROOT / "tests" / "data" / "endgame_pool" / "small.wpend").read_bytes()
    return type(endgame_pool.loads(data).position(0).board)(fen)


def service_record(service: TablebaseService, board: Any) -> dict[str, Json]:
    def value(found: object) -> Json:
        if isinstance(found, Unsupported):
            return {"unsupported": [found.reason.value, found.detail]}
        return found.name if hasattr(found, "name") else found

    classified = service.classify_moves(board)
    preserving = service.result_preserving_moves(board)
    return {
        "fen": board.fen(),
        "supports": service.supports(board),
        "probe_wdl": value(service.probe_wdl(board)),
        "probe_dtz": value(service.probe_dtz(board)),
        "result": value(service.result(board)),
        "classify": value(classified)
        if isinstance(classified, Unsupported)
        else [[e.move.uci(), e.result.name, e.dtz] for e in classified],
        "preserving": value(preserving)
        if isinstance(preserving, Unsupported)
        else uci_list(preserving),
    }


def build_syzygy() -> bytes | None:
    if not SYZYGY.is_dir() or not any(SYZYGY.glob("*.rtbz")):
        return None
    tables = chess.syzygy.Tablebase()
    tables.add_directory(str(SYZYGY))
    try:
        fens = list(SYZYGY_FENS) + pool_selection(tables)
        fens += cursed_children(tables, fens)
        for fen in list(fens):
            board = chess.Board(fen)
            if probable(board) and any(True for _ in board.generate_legal_moves()):
                dtz = tables.probe_dtz(board)
                if 30 <= abs(dtz) <= 100:
                    fens += [f for f in with_clocks(fen, dtz) if f not in fens]
        probes = []
        for fen in fens:
            board = chess.Board(fen)
            entry: dict[str, Json] = {"fen": fen, "valid": board.is_valid()}
            if board.is_valid():
                key = chess.syzygy.calc_key(board)
                entry |= {
                    "key": key,
                    "dependencies": sorted(chess.syzygy.all_dependencies([key])),
                    "wdl": probe(partial(tables.probe_wdl, board)),
                    "dtz": probe(partial(tables.probe_dtz, board)),
                }
            probes.append(entry)
    finally:
        tables.close()
    names = [
        "KQvK",
        "KRPvKR",
        "KvK",
        "KQQQQvK",
        "KQRBNvK",
        "KQRBNPvK",
        "KPvKQRBNP",
        "kqvk",
        "KQvKK",
        "KQ",
        "vK",
        "KQvKXK",
        "KNNvK",
        "KBvKN",
        "KRvK.rtbw",
        "",
        "KAvK",
        "QKvK",
    ]
    tablenames = [
        {
            "name": n,
            "default": chess.syzygy.is_tablename(n),
            "any_count": chess.syzygy.is_tablename(n, piece_count=None),
        }
        for n in names
    ]
    with TablebaseService(SYZYGY) as service:
        service_records = [service_record(service, tablebase_board(fen)) for fen in fens]
    return json_bytes(
        {
            "meta": meta(
                "project-authored positions (in the generator); endgame-pool positions with at "
                "most 5 pieces among the first 20,000 (the first 4 per WDL value, the first 6 "
                "with |DTZ| >= 60); a cursed-win child of each blessed loss; every position with "
                "30 <= |DTZ| <= 100 also at the halfmove clocks 100 - |DTZ| and 101 - |DTZ|; the "
                "local Syzygy 3-4-5 tables in data/syzygy"
            ),
            "format": "probes: chess.syzygy (calc_key, all_dependencies([key]) sorted, probe_wdl, "
            "probe_dtz; error = MissingTableError, a KeyError); service: TablebaseService "
            "(app-level): results by name, classify = [uci, result, dtz] in legal_moves order",
            "probes": probes,
            "tablenames": tablenames,
            "service": service_records,
        }
    )


# -- app-level pins ----------------------------------------------------------------------------

INITIAL_POSITION_HEX = "ffff00000000ffff245336421111111199999999acdbbeca1e"
"""The initial position's §3.5 bytes (SPEC §3.9)."""


def app_board(fen: str) -> Any:
    """A board of the type `setfile` works with (python-chess until card 06b, then native)."""
    return type(decode_position(bytes.fromhex(INITIAL_POSITION_HEX)))(fen)


APP_PGN_TEXTS: list[tuple[str, str]] = [
    ("moves only", "1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 *"),
    (
        "comments, NAGs, variations",
        '[Event "Club"]\n[White "Ann"]\n[Black "Bob"]\n[Result "1/2-1/2"]\n'
        '[Opening "Ruy Lopez"]\n\n'
        "{Root} 1. e4 {[%clk 0:03:00] first} $1 e5 (1... c5 {Sicilian} 2. Nf3 (2. Nc3 Nc6) d6) "
        "2. Nf3 {[%cal Ge2e4] [%csl Rd5] arrows} Nc6 $14 3. Bb5 a6 4. Ba4 Nf6 5. O-O Be7 6. Re1 b5 "
        "7. Bb3 d6 8. c3 O-O 9. h3 Nb8 10. d4 Nbd7 1/2-1/2",
    ),
    (
        "set up position",
        '[FEN "r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 4 30"]\n[SetUp "1"]\n\n30... O-O-O 31. O-O *',
    ),
    ("dropped illegal moves", "1. e4 e5 2. Qxe7 Nc6 *"),
    (
        "non-ASCII and escapes",
        '[Event "Café \\"Réti\\""]\n[Site "Zürich"]\n\n1. Nf3 {\u00bd\u2013\u00bd ok} d5 *',
    ),
    ("null moves", "1. e4 -- 2. d4 *"),
]

APP_TREE_OPS: list[tuple[str, list[list[Json]]]] = [
    (
        "edits",
        [
            ["play_line", [], ["e2e4", "e7e5", "g1f3"]],
            ["play_line", [0], ["c7c5", "g1f3", "d7d6"]],
            ["comment", [0, 0], "The main line"],
            ["comment", [], "A game comment"],
            ["nag", [0], 1],
            ["nag", [0], 16],
            ["nag", [0, 1], 4],
            ["nag", [0], 3],
            ["shapes", [0, 0], [[12, 28, "green"], [28, 28, "red"], [6, 21, "blue"]]],
            ["headers", {"White": "Ann", "Black": "Bob", "WhiteElo": "1500", "Event": ""}],
            ["play", [0, 1, 0], "b8c6"],
            ["promote", [0, 1, 0, 1]],
            ["make_main_line", [0, 1, 0, 1]],
            ["play_line", [0, 0, 0, 0], ["d2d4", "c5d4", "f3d4"]],
            ["delete", [0, 0, 0, 0, 0, 0]],
            ["undo"],
            ["undo"],
            ["redo"],
            ["comment", [0, 0, 0, 0], "{braces} and [%clk 0:00:01] text"],
            ["shapes", [0, 0, 0, 0], [[3, 3, "yellow"]]],
        ],
    ),
]


def tree_op(tree: AnalysisTree, op: Sequence[Json]) -> None:
    kind, *args = op
    if kind == "play":
        path = tuple(args[0])
        tree.play(path, tree.board(path).parse_uci(args[1]))
    elif kind == "play_line":
        path = tuple(args[0])
        board = tree.board(path)
        moves = []
        for uci in args[1]:
            moves.append(board.parse_uci(uci))
            board.push(moves[-1])
        tree.play_line(path, moves)
    elif kind == "comment":
        tree.set_comment(tuple(args[0]), args[1])
    elif kind == "nag":
        tree.toggle_nag(tuple(args[0]), args[1])
    elif kind == "shapes":
        tree.set_shapes(tuple(args[0]), [(t, h, c) for t, h, c in args[1]])
    elif kind == "headers":
        tree.set_headers(args[0])
    elif kind == "promote":
        tree.promote(tuple(args[0]))
    elif kind == "make_main_line":
        tree.make_main_line(tuple(args[0]))
    elif kind == "delete":
        tree.delete(tuple(args[0]))
    elif kind == "undo":
        tree.undo(())
    elif kind == "redo":
        tree.redo(())
    else:
        raise ValueError(f"unknown op {kind}")


def copy_line(tree: AnalysisTree, path: tuple[int, ...]) -> str:
    """What "Copy PGN from here" puts on the clipboard (`ui/analysis/page.py` `copy_line`)."""
    end = tree.line_end(path)
    return str(line_game(tree.game.board(), tree.moves(end), tree.game.headers)) + "\n"


def tree_pins(tree: AnalysisTree) -> dict[str, Json]:
    last = list(tree.nodes())[-1]
    paths = sorted({(), (0,) if tree.has((0,)) else (), AnalysisTree.path_of(last)})
    return {"pgn": tree.pgn(), "copy_line": [[list(p), copy_line(tree, p)] for p in paths]}


def app_analysis() -> list[dict[str, Json]]:
    cases: list[dict[str, Json]] = []
    texts = list(APP_PGN_TEXTS)
    texts.append(
        (
            "scripts/openings/alien_gambit.pgn game 1",
            read_games(text_of(OPENING_PGNS / "alien_gambit.pgn"))[0].accept(
                chess.pgn.StringExporter()
            ),
        )
    )
    texts.append(("tests/data/endgame_pool/games.pgn", text_of(GAMES_PGN)))
    texts.append(("chesscom game 0", chesscom_pgns()[0]))
    texts.append(("lichess sample", text_of(LICHESS_SAMPLE)))
    for name, text in texts:
        loaded = files.load_game(text)
        tree = AnalysisTree(loaded.game)
        cases.append({"name": name, "text": text, "dropped": loaded.dropped} | tree_pins(tree))
    for name, ops in APP_TREE_OPS:
        tree = AnalysisTree()
        steps = []
        for op in ops:
            tree_op(tree, op)
            steps.append(tree.pgn())
        cases.append({"name": name, "ops": ops, "steps": steps} | tree_pins(tree))
    return cases


APP_LOAD_TEXTS: list[tuple[str, int]] = [
    ("", 0),
    ("   \n\n", 0),
    ('[Variant "Atomic"]\n\n1. e4 *', 0),
    ('[Variant "Chess960"]\n\n1. e4 *', 0),
    ('[Variant "Crazyhouse"]\n[FEN "8/8/8/8/8/8/8/8 w - - 0 1"]\n\n*', 0),
    ('[Variant " Standard "]\n\n1. e4 *', 0),
    ('[Variant ""]\n\n1. e4 *', 0),
    ('[Variant "\u017ftandard"]\n\n1. e4 *', 0),
    ('[Variant "from position"]\n[FEN "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"]\n\n1. e4 *', 0),
    ('[Variant "CHESS"]\n\n1. e4 *', 0),
    ("1. e4 e5 2. Qxe7 Nc6 *", 0),
    ("hello world", 0),
    ('[Event "One"]\n\n1. e4 *\n\n[Event "Two"]\n\n1. d4 *\n', 0),
    ('[Event "One"]\n\n1. e4 *\n\n[Event "Two"]\n\n1. d4 *\n', 23),
    ('[Event "One"]\n\n1. e4 *\n\n[Event "Two"]\n\n1. d4 *\n', 46),
    *((f'[FEN "{fen}"]\n[SetUp "1"]\n\n*', 0) for fen in FEN_INPUTS if fen and fen.strip()),
    *(
        (f'[FEN "{start}"]\n[SetUp "1"]\n\n*', 0)
        for name, start, _ in SCENARIOS
        if name.startswith("status")
    ),
]

FEN_GAME_TEXTS = [
    "8/8/8/4k3/8/8/4P3/4K3 w - - 0 1",
    "  8/8/8/4k3/8/8/4P3/4K3 w - - 0 1  \n",
    "8/8/8/4k3/8/8/4P3/4K3 w - - 0 1\n8/8/8/4k3/8/8/4P3/4K3 w - - 0 1",
    "8/8/8/4k3/8/8/4P3/4K3",
    "8/8/8/4k3/8/8/4P3/4K3 w - - 1_0 1",
    "not a fen",
    "4k3/8/8/8/8/8/8/R7 w - - 0 1",
    "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2",
    "4k3/8/8/3p4/8/8/8/4K3 w - d6 0 2",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "1r2k1r1/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
]

LOOKS_LIKE_PGN = [
    "",
    "hello world",
    '[Event "x"]',
    "1. e4 e5",
    "e4",
    "1. Qxe7 *",
    '  [White "x"',
    "Nf3 d5 c4",
]

DECODE_BYTES: list[bytes] = [
    '[Event "Réti"]\n[White "Ørsted"]\n\n1. Nf3 *\n'.encode(),
    b"\xef\xbb\xbf" + '[Event "BOM"]\n\n1. e4 {café} *\n'.encode(),
    '[Event "Réti"]\n[White "Ørsted"]\n\n1. Nf3 {café} *\n'.encode("latin-1"),
    b'[Event "bad \xff byte"]\n\n1. d4 *\n',
]


def app_load() -> dict[str, Json]:
    loads_: list[dict[str, Json]] = []
    for text, offset in APP_LOAD_TEXTS:
        try:
            loaded = files.load_game(text, offset)
        except files.PgnError as exc:
            loads_.append({"text": text, "offset": offset, "error": str(exc)})
        else:
            pgn = AnalysisTree(loaded.game).pgn()
            loads_.append({"text": text, "offset": offset, "dropped": loaded.dropped, "pgn": pgn})
    fen_games = []
    for text in FEN_GAME_TEXTS:
        game = files.fen_game(text)
        fen_games.append({"text": text, "pgn": None if game is None else AnalysisTree(game).pgn()})
    decoded = []
    for data in DECODE_BYTES:
        text = files.decode(data)
        listed = [
            [g.offset, g.white, g.black, g.event, g.date, g.result] for g in files.list_games(text)
        ]
        decoded.append(
            {
                "hex": data.hex(),
                "text": text,
                "games": listed,
                "pgn": AnalysisTree(files.load_game(text).game).pgn(),
            }
        )
    return {
        "load_game": loads_,
        "fen_game": fen_games,
        "looks_like_pgn": [[t, files.looks_like_pgn(t)] for t in LOOKS_LIKE_PGN],
        "decode": decoded,
    }


def raw_position(fen: str, state: int, *, codes: dict[int, int] | None = None) -> bytes:
    """§3.5 bytes for the placement of `fen` with `state`, unchecked (`codes` overrides the
    piece code of some squares)."""
    board = chess.Board(fen)
    squares = sorted(board.piece_map())
    nibbles = [
        (codes or {}).get(
            sq, board.piece_map()[sq].piece_type | (0 if board.piece_map()[sq].color else 8)
        )
        for sq in squares
    ]
    if len(nibbles) % 2:
        nibbles.append(0)
    packed = bytes(lo | hi << 4 for lo, hi in zip(nibbles[::2], nibbles[1::2], strict=True))
    return board.occupied.to_bytes(8, "little") + packed + bytes([state])


RAW_POSITIONS: list[tuple[str, int, dict[int, int] | None]] = [
    ("8/8/8/8/8/8/8/8 w - - 0 1", 0, None),
    ("4k3/8/8/8/8/8/8/R7 w - - 0 1", 0, None),
    ("4k3/8/8/8/8/8/8/R7 b - - 0 1", 1, None),
    ("P3k3/8/8/8/8/8/8/4K3 w - - 0 1", 0, None),
    ("4k3/8/8/8/8/8/8/4R1K1 w - - 0 1", 0, None),
    ("4k3/8/8/8/8/3n1n2/8/4K2r w - - 0 1", 0, None),
    ("4k3/8/8/8/8/8/8/r3K2r w - - 0 1", 0, None),
    ("4k3/8/8/8/8/8/8/3KK3 w - - 0 1", 0, None),
    ("4k3/8/8/8/8/8/8/4K3 w - - 0 1", 0b10, None),
    ("r3k2r/8/8/8/8/8/8/R4K1R w - - 0 1", 0b11110, None),
    ("4k3/8/8/8/8/8/8/4K3 w - - 0 1", 1 << 5, None),
    ("4k3/8/8/3pP3/8/8/8/r3K3 w - - 0 1", 1 << 5, None),
    ("4k3/8/8/3pP3/8/8/8/4K3 w - - 0 1", 2 << 5, None),
    ("4k3/8/8/3pP3/8/8/8/4K3 w - - 0 1", 1 << 5, None),
    ("4k3/8/8/8/4Q3/8/8/4K3 w - - 0 1", 0, {28: 7}),
    ("4k3/8/8/8/4Q3/8/8/4K3 w - - 0 1", 0, {28: 15}),
    ("4k3/8/8/8/8/8/8/4K3 w - - 0 1", 0, {4: 0}),
    ("4k3/8/8/8/8/8/8/K7 w - - 0 1", 0, None),
]

ENCODE_FENS = [
    "8/8/8/8/8/8/8/8 w - - 0 1",
    "4k3/8/8/8/8/8/8/R7 w - - 0 1",
    "P3k3/8/8/8/8/8/8/4K3 w - - 0 1",
    "4k3/8/8/8/8/8/8/4R1K1 w - - 0 1",
    "1r2k1r1/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "4k3/8/8/3pP3/8/8/8/r3K3 w - d6 0 2",
    "QQQQQQQQ/QQQQQQQQ/8/8/8/8/8/k6K w KQ e3 0 1",
    "4k3/8/8/8/8/3n1n2/8/4K2r w - - 0 1",
    START,
    "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2",
    "4k3/8/8/3p4/8/8/8/4K3 w - d6 0 2",
    "4k3/8/8/KPp4r/8/8/8/8 w - c6 0 2",
]


def attempt_message(fn: Callable[[], object]) -> Json:
    """`{"ok": result}` (bytes as hex) or `{"error": the SetFileError text}`."""
    try:
        result = fn()
    except SetFileError as exc:
        return {"error": str(exc)}
    return {"ok": result.hex() if isinstance(result, bytes) else result}


def reencoded(data: bytes) -> bytes:
    return encode_position(decode_position(data))


def encoded(fen: str) -> bytes:
    return encode_position(app_board(fen))


def move_index(board: Any, uci: str) -> int:
    return encode_move(board, type(decode_move(board, 0)).from_uci(uci))


def indexed_move(board: Any, index: int) -> str:
    return decode_move(board, index).uci()


def payload_name(payload: bytes) -> str:
    return decode_payload(payload).name


GOLDEN_SET_ID = uuid.UUID("12345678-1234-5678-1234-567812345678")


def app_setfile() -> dict[str, Json]:
    decode_cases = []
    for fen, state, codes in RAW_POSITIONS:
        data = raw_position(fen, state, codes=codes)
        decode_cases.append({"hex": data.hex()} | attempt_message(partial(reencoded, data)))
    encode_cases = [{"fen": fen} | attempt_message(partial(encoded, fen)) for fen in ENCODE_FENS]
    move_cases = []
    for fen, ucis, indices in [
        (START, ["e2e4", "e2e5", "e1g1", "e7e5"], [0, 19, 20, 255]),
        ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2", ["e5d6", "e5f6"], [0, 99]),
        ("1n2k3/P7/8/8/8/8/8/4K3 w - - 0 1", ["a7a8", "a7b8q", "a7a8k"], [0, 13]),
    ]:
        board = app_board(fen)
        for uci in ucis:
            found = attempt_message(partial(move_index, board, uci))
            move_cases.append({"fen": fen, "uci": uci} | found)
        for index in indices:
            found = attempt_message(partial(indexed_move, board, index))
            move_cases.append({"fen": fen, "index": index} | found)
    start = app_board(START)
    setup = start.parse_uci("e2e4")
    after = start.copy()
    after.push(setup)
    puzzle = Puzzle(start, setup, (after.parse_uci("e7e5"),))
    good = encode_payload(
        PuzzleSet(GOLDEN_SET_ID, "Golden", ("Tier",), (Section("All", 0, 1),), (puzzle,))
    )
    record = encode_record(puzzle)
    payloads = []
    for offset, value in [(25, 250), (27, 99), (26, 2), (24, 0b10)]:
        tampered = bytearray(record)
        tampered[offset] = value
        payload = good.replace(record, bytes(tampered))
        payloads.append({"hex": payload.hex()} | attempt_message(partial(payload_name, payload)))
    return {
        "decode_position": decode_cases,
        "encode_position": encode_cases,
        "moves": move_cases,
        "decode_payload": payloads,
    }


WPSET_CSV = (
    "PuzzleId,FEN,Moves,Rating,RatingDeviation,Popularity,NbPlays,Themes,GameUrl,OpeningTags\n"
    "ok1,r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3,f1b5 a7a6,"
    "1500,75,90,100,opening,,\n"
    "bad1,not a fen,e2e4 e7e5,1500,75,90,100,,,\n"
    f"bad2,{START} x,e2e4 e7e5,1500,75,90,100,,,\n"
    f"bad3,{START},e2e4 e7e4,1500,75,90,100,,,\n"
    f"bad4,{START},e2e4 zz,1500,75,90,100,,,\n"
    f"bad5,{START},e2e4 E7E5,1500,75,90,100,,,\n"
    "bad6,4k3/8/8/8/8/8/8/R7 w - - 0 1,a1a2 e8d8,1500,75,90,100,,,\n"
    "castle,4k3/8/8/8/8/8/8/4K2R b K - 0 1,e8d8 e1h1,1500,75,90,100,,,\n"
    f"bad7,{START},e2e4 e7e5 g1f3 b8c6,1500,75,90,100,,,\n"
)
WPSET_PGN = (
    '[Event "illegal"]\n[FEN "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"]\n\n1. e4 Kd7 2. Qxe7 *\n\n'
    '[Event "ambiguous"]\n[FEN "4k3/8/8/8/8/2N3N1/8/4K3 b - - 0 1"]\n\n1... Kd7 2. Ne4 Kc7 *\n\n'
    '[Event "bad fen"]\n[FEN "nonsense"]\n\n1. e4 *\n\n'
    '[Event "kingless"]\n[FEN "4k3/8/8/8/8/8/8/R7 b - - 0 1"]\n\n1... Kd7 2. Ra7+ *\n\n'
    '[Event "no fen"]\n\n1. e4 e5 *\n\n'
    '[Event "good"]\n[FEN "4k3/8/8/8/8/8/4P3/4K3 b - - 0 1"]\n\n1... Kd7 2. e4 *\n'
)


def app_wpset() -> list[dict[str, Json]]:
    cases = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for command, name, text in [
            ("from-lichess", "puzzles.csv", WPSET_CSV),
            ("from-pgn", "studies.pgn", WPSET_PGN),
        ]:
            source = folder / name
            source.write_text(text, encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                status = wpset_main(
                    [command, str(source), "-o", str(folder / "out.wpset"), "--new-id"]
                )
            cases.append(
                {
                    "command": command,
                    "file": name,
                    "text": text,
                    "status": status,
                    "stderr": err.getvalue(),
                }
            )
    return cases


UCI_EVENTS = [
    "e2e4",
    "e7e8q",
    "e7e8Q",
    "e7e8k",
    "e7e8p",
    "P@e4",
    "p@e4",
    "0000",
    "a1a1",
    "",
    "E2E4",
    "e2e4 ",
    "e7e8=q",
    "e1h1",
]


def app_uci() -> list[dict[str, Json]]:
    cases: list[dict[str, Json]] = []
    for text in UCI_EVENTS:
        try:
            cases.append({"in": text, "out": events._uci(text)})
        except events.EventRejectedError as exc:
            cases.append({"in": text, "error": str(exc)})
    return cases


def app_indices() -> list[dict[str, Json]]:
    cases = []
    seen: set[bytes] = set()
    starts = [app_board(start) for _, start, _ in SCENARIOS]
    starts += [
        app_board(fen)
        for fen in ("4k3/8/8/3p4/8/8/8/4K3 w - d6 0 2", "8/2P5/8/8/8/8/2p5/K1k5 w - - 0 1")
    ]
    for board in starts:
        if not board.is_valid():
            continue
        data = encode_position(normalize_board(board))
        if data in seen:
            continue
        seen.add(data)
        decoded = decode_position(data)
        moves = sorted_legal_moves(decoded)
        cases.append(
            {
                "position": data.hex(),
                "fen": decoded.fen(),
                "moves": uci_list(moves),
                "fields": list(decoded.to_raw()),
                "move_ints": [m.packed for m in moves],
            }
        )
    return cases


def build_app() -> bytes:
    return json_bytes(
        {
            "meta": meta(
                "the app's own code on project-authored inputs (in the generator), "
                "scripts/openings/alien_gambit.pgn, tests/data/endgame_pool/games.pgn, the "
                "chess.com fixture and inputs/lichess_2026-10_sample.pgn"
            ),
            "format": "analysis: AnalysisTree(files.load_game(text).game) or the ops on "
            "AnalysisTree() (steps = pgn() after each op), pgn = AnalysisTree.pgn(), copy_line = "
            "[path, 'Copy PGN from here' text]; load: files.load_game / fen_game / "
            "looks_like_pgn / decode + list_games; setfile: decode_position (then re-encoded), "
            "encode_position, encode_move / decode_move, decode_payload: ok or the SetFileError "
            "text; wpset: stderr of `wpset <command> <file> -o out.wpset --new-id`; uci: "
            "storage.events._uci; indices: setfile move indices, the decoded-set cache's 14 ints "
            "and move ints of decode_position(position)",
            "initial_position": INITIAL_POSITION_HEX,
            "analysis": app_analysis(),
            "load": app_load(),
            "setfile": app_setfile(),
            "wpset": app_wpset(),
            "uci": app_uci(),
            "indices": app_indices(),
        }
    )


# -- main --------------------------------------------------------------------------------------

BUILDERS: dict[str, Callable[[], bytes | None]] = {
    "names.json": build_names,
    "fen.json": build_fen,
    "edge.json": build_edge,
    "moves.json": build_moves,
    "queries.json": build_queries,
    "pgn.json": build_pgn,
    "app.json": build_app,
    "syzygy.json": build_syzygy,
    "sweep.jsonl.zst": build_sweep,
    "pool_fens.txt.zst": build_pool_fens,
}


def comparable(name: str, data: bytes) -> bytes:
    """What `--check` compares: the decompressed text of a `.zst` fixture."""
    return zstandard.ZstdDecompressor().decompress(data) if name.endswith(".zst") else data


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="compare with the fixtures, write nothing"
    )
    args = parser.parse_args(argv)
    logging.getLogger("chess.pgn").setLevel(logging.CRITICAL)  # every PGN error is recorded instead
    stale = []
    for name, build in BUILDERS.items():
        data = build()
        path = GOLDEN / name
        if data is None:
            print(f"skipped {name}: no Syzygy tables in {SYZYGY} (scripts/fetch_tablebases.py)")
            continue
        if args.check:
            if not path.is_file() or comparable(name, path.read_bytes()) != comparable(name, data):
                stale.append(name)
                print(f"{name}: differs from what python-chess {chess.__version__} gives")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        print(f"wrote {path.relative_to(ROOT)} ({len(data):,} bytes)")
    if stale:
        return 1
    if args.check:
        print("golden fixtures are up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())

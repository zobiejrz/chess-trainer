"""The two passes that collect candidates (SPEC §12.17): the solution lines of the Lichess puzzle
database, then, for cards still short, the games of the pinned Lichess month.

Both replay lines with `chesscore` and hand every position with at most `MAX_PIECES` pieces to
`cards.classify`. Candidates are kept per card and EPD, the first in input order winning, so
one input always gives the same candidates.
"""

from __future__ import annotations

import io
import itertools
import multiprocessing
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from chess_trainer import chesscore
from chess_trainer.chesscore.syzygy import Tablebase
from chess_trainer.setbuild.curate import LichessRow
from endgame_pool.inputs import MonthInput, decompressed_lines, open_compressed
from endgame_pool.pgn import Game, game_id, parse_movetext, split_games
from pure_endgames.cards import MAX_PIECES, Candidate, Probe, classify

PUZZLE_URL = "https://lichess.org/training/"
GAME_URL = "https://lichess.org/"
GAMES_PER_TASK = 2000

Found = dict[str, dict[str, Candidate]]
"""Candidates per card id, then per EPD."""


def _pieces(board_fen: str) -> int:
    return sum(char.isalpha() for char in board_fen)


def add(found: Found, candidates: Iterable[Candidate]) -> None:
    """Keep each card's first candidate per EPD."""
    for candidate in candidates:
        found.setdefault(candidate.card, {}).setdefault(candidate.epd, candidate)


def puzzle_candidates(row: LichessRow, tb: Probe) -> list[Candidate]:
    """The candidates of one puzzle's line: every position after the setup move and after each
    solution move (ply 1 is the position after the setup move)."""
    # A capture on every move could take at most one piece each: skip rows that cannot get small.
    plies = row.moves.split()
    if _pieces(row.fen.partition(" ")[0]) - len(plies) > MAX_PIECES:
        return []
    try:
        board = chesscore.Board(row.fen)
    except ValueError:
        return []
    out: list[Candidate] = []
    for ply, uci in enumerate(plies, start=1):
        try:
            board.push(board.parse_uci(uci))
        except ValueError:
            return out
        if chesscore.popcount(board.occupied) <= MAX_PIECES:
            out += classify(board, tb, PUZZLE_URL + row.puzzle_id, ply)
    return out


def scan_puzzles(rows: Iterable[LichessRow], tb: Probe, log: bool = True) -> Found:
    found: Found = {}
    start = time.perf_counter()
    for count, row in enumerate(rows, start=1):
        add(found, puzzle_candidates(row, tb))
        if log and count % 500_000 == 0:
            sizes = {card: len(by_epd) for card, by_epd in found.items()}
            print(f"  {count:,} puzzles in {time.perf_counter() - start:.0f} s: {sizes}")
    return found


MIN_CAPTURES = 32 - MAX_PIECES
"""Captures a game needs before it can reach a card's material."""


def game_candidates(game: Game, tb: Probe, cards: frozenset[str]) -> list[Candidate]:
    """The candidates of one game for `cards`: every position after a move, `ply` its number."""
    headers, movetext = game
    if movetext.count("x") < MIN_CAPTURES:
        return []
    try:
        url = GAME_URL + game_id(headers)
    except ValueError:
        return []
    sans, _ = parse_movetext(movetext)
    board = chesscore.Board()
    out: list[Candidate] = []
    for ply, san in enumerate(sans, start=1):
        try:
            board.push(board.parse_san(san))
        except ValueError:
            return out
        if chesscore.popcount(board.occupied) <= MAX_PIECES and not board.castling_rights:
            out += classify(board, tb, url, ply, cards)
    return out


_worker_tb: Tablebase | None = None
_worker_cards: frozenset[str] = frozenset()


def _init_worker(syzygy: str, cards: frozenset[str]) -> None:
    global _worker_tb, _worker_cards
    _worker_tb = Tablebase()
    _worker_tb.add_directory(syzygy)
    _worker_cards = cards


def _mine_chunk(games: list[Game]) -> tuple[int, list[Candidate]]:
    assert _worker_tb is not None
    out: list[Candidate] = []
    for game in games:
        out += game_candidates(game, _worker_tb, _worker_cards)
    return len(games), out


def _chunks(games: Iterator[Game]) -> Iterator[list[Game]]:
    while chunk := list(itertools.islice(games, GAMES_PER_TASK)):
        yield chunk


def scan_games(
    month: MonthInput,
    local_dir: Path,
    syzygy: Path,
    cards: frozenset[str],
    found: Found,
    done: Callable[[Found], bool],
    jobs: int,
    log: bool = True,
) -> int:
    """Add the month's candidates for `cards` to `found`, chunk by chunk in input order, until
    `done(found)` or the input ends; then read the rest of the pinned bytes and verify their
    SHA-256 (`InputError` on a mismatch). Returns the number of games read."""
    games_read = 0
    start = time.perf_counter()
    with open_compressed(month, local_dir) as compressed:
        games = split_games(decompressed_lines(io.BufferedReader(compressed)))
        with multiprocessing.Pool(jobs, _init_worker, (str(syzygy), cards)) as pool:
            for count, candidates in pool.imap(_mine_chunk, _chunks(games)):
                games_read += count
                add(found, candidates)
                if log and games_read % 500_000 < GAMES_PER_TASK:
                    rate = games_read / (time.perf_counter() - start)
                    sizes = {card: len(found.get(card, {})) for card in sorted(cards)}
                    print(f"  {games_read:,} games ({rate:,.0f}/s): {sizes}")
                if done(found):
                    pool.terminate()
                    break
        compressed.drain()
        compressed.verify()
    return games_read

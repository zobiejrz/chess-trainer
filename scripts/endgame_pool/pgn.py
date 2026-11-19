"""Games of a Lichess PGN stream → endgame entry points (SPEC §12.7 steps 2-3, DESIGN §2).

Pure functions, run in the miner's worker processes and in tests.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from chess_trainer import chesscore
from chess_trainer.setfile.position import normalize_board
from endgame_pool.common import (
    ELO_LIMITS,
    MAX_ENTRIES_PER_GAME,
    MAX_MAJORS_MINORS,
    MIN_BASE_PLUS_40_INC_S,
    MIN_CLOCK_S,
    pick_key,
    sampling_key,
)

_HEADER = re.compile(r'^\[(\w+) "(.*)"\]\s*$')
_TOKEN = re.compile(r"\{[^}]*\}|\$\d+|\d+\.(?:\.\.)?|[^\s{]+")
_CLOCK = re.compile(r"\[%clk (\d+):(\d\d):(\d\d)(?:\.\d+)?\]")
_SITE = re.compile(r"https://lichess\.org/(?:game/)?([0-9A-Za-z]{8})")
_MOVE_NUMBER = re.compile(r"\d+\.(?:\.\.)?")
RESULTS = frozenset({"1-0", "0-1", "1/2-1/2", "*"})
_DECIDED = frozenset({"1-0", "0-1", "1/2-1/2"})
_TERMINATIONS = frozenset({"Normal", "Time forfeit"})

Game = tuple[dict[str, str], str]
"""Headers and the movetext of one game."""


@dataclass(frozen=True, slots=True)
class Entry:
    """An entry point: the position before ply `ply` of game `game_id`, as a FEN with the clocks
    reset (halfmove 0, as the pool serves it: SPEC §3.5)."""

    game_id: str
    ply: int
    fen: str

    @property
    def key(self) -> bytes:
        return sampling_key(self.game_id, self.ply)

    @property
    def pick(self) -> bytes:
        return pick_key(self.game_id, self.ply)


def split_games(lines: Iterable[str]) -> Iterator[Game]:
    """Split PGN text into games. A game is yielded once its movetext ends with a result token,
    so the cut last game of a truncated (prefix) stream is never yielded."""
    headers: dict[str, str] = {}
    movetext: list[str] = []
    for raw in lines:
        line = raw.rstrip("\r\n")
        if line.startswith("["):
            if movetext:  # a new game without a blank line: the last one was incomplete
                movetext = []
                headers = {}
            if match := _HEADER.match(line):
                headers[match[1]] = match[2]
            continue
        if not line.strip():
            continue
        movetext.append(line)
        if line.split()[-1] in RESULTS and headers:
            yield headers, " ".join(movetext)
            headers, movetext = {}, []


def header_ok(headers: dict[str, str], stats: Counter[str]) -> bool:
    """The game filters of SPEC §12.7 step 2; each drop is counted under its reason."""
    stats["games"] += 1
    reason = _header_drop(headers)
    if reason:
        stats[f"drop_{reason}"] += 1
        return False
    stats["games_kept"] += 1
    return True


def _header_drop(headers: dict[str, str]) -> str | None:
    if not headers.get("Event", "").startswith("Rated"):
        return "unrated"
    control = headers.get("TimeControl", "-")
    if control == "-":
        return "correspondence"
    base, _, increment = control.partition("+")
    if not base.isdigit() or not (increment or "0").isdigit():
        return "time_control"
    if int(base) + 40 * int(increment or 0) < MIN_BASE_PLUS_40_INC_S:
        return "bullet"
    try:
        elos = int(headers["WhiteElo"]), int(headers["BlackElo"])
    except KeyError, ValueError:
        return "elo"
    if not all(ELO_LIMITS[0] <= elo <= ELO_LIMITS[1] for elo in elos):
        return "elo"
    if headers.get("Result") not in _DECIDED:
        return "result"
    if headers.get("Termination") not in _TERMINATIONS:
        return "termination"
    if not _SITE.fullmatch(headers.get("Site", "")):
        return "site"
    return None


def game_id(headers: dict[str, str]) -> str:
    match = _SITE.fullmatch(headers.get("Site", ""))
    if match is None:
        raise ValueError(f"no Lichess game URL in Site: {headers.get('Site')!r}")
    return match[1]


def parse_movetext(movetext: str) -> tuple[list[str], list[int | None]]:
    """SAN moves and, per move, the mover's clock after it in seconds (`[%clk]`), if given."""
    sans: list[str] = []
    clocks: list[int | None] = []
    for token in _TOKEN.findall(movetext):
        if token.startswith("{"):
            if sans and (match := _CLOCK.search(token)):
                clocks[-1] = int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3])
        elif token in RESULTS:
            break
        elif token.startswith("$") or _MOVE_NUMBER.fullmatch(token):
            continue
        else:
            sans.append(token.rstrip("?!"))
            clocks.append(None)
    return sans, clocks


def majors_and_minors(board: chesscore.Board) -> int:
    """Queens, rooks, bishops and knights of both sides (the Lichess Divider's endgame)."""
    _, knights, bishops, rooks, queens = board.to_raw()[:5]  # one native call, not three
    return chesscore.popcount(knights | bishops | rooks | queens)


def entry_points(headers: dict[str, str], movetext: str, stats: Counter[str]) -> list[Entry]:
    """The game's entry points (SPEC §12.7 step 3): at most one per capture inside the endgame,
    the first quiet position after it (side to move not in check, the next game move not a
    capture), kept when the mover had ≥ 30 s and no castling rights remain; of those, the
    two with the smallest pick key (not the sampling key: that would put games with many entry
    points early in the sampling order)."""
    sans, clocks = parse_movetext(movetext)
    board = chesscore.Board()
    moves: list[chesscore.Move] = []
    try:
        for san in sans:
            move = board.parse_san(san)
            moves.append(move)
            board.push(move)
    except ValueError:
        stats["drop_bad_san"] += 1
        return []
    gid = game_id(headers)
    board = chesscore.Board()
    in_endgame = False
    pending = False
    found: list[Entry] = []
    for ply, move in enumerate(moves):
        capture = board.is_capture(move)
        board.push(move)
        if not in_endgame:
            if majors_and_minors(board) > MAX_MAJORS_MINORS:
                continue
            in_endgame = True
            stats["games_reaching_endgame"] += 1
        pending = pending or capture
        after = ply + 1
        if not pending or after >= len(moves) or board.is_check():
            continue
        if board.is_capture(moves[after]):
            continue
        pending = False
        stats["entries_quiet"] += 1
        clock = clocks[ply - 1] if ply >= 1 else None  # after the mover's previous move
        if clock is None or clock < MIN_CLOCK_S:
            stats["drop_clock"] += 1
            continue
        if board.castling_rights:
            stats["drop_castling"] += 1
            continue
        found.append(Entry(gid, after, normalize_board(board).fen()))
    found.sort(key=lambda entry: entry.pick)
    if len(found) > MAX_ENTRIES_PER_GAME:
        stats["drop_per_game_cap"] += len(found) - MAX_ENTRIES_PER_GAME
    kept = found[:MAX_ENTRIES_PER_GAME]
    stats["entries"] += len(kept)
    if kept:
        stats["games_with_entries"] += 1
    return kept


def mine_games(games: Iterable[Game]) -> tuple[list[Entry], Counter[str]]:
    """Filter `games` and collect their entry points (one worker's chunk)."""
    stats: Counter[str] = Counter()
    entries: list[Entry] = []
    for headers, movetext in games:
        if header_ok(headers, stats):
            entries.extend(entry_points(headers, movetext, stats))
    return entries, stats

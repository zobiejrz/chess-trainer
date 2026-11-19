"""What "Open in analysis board" hands the analysis page. SPEC.md §15.6.

Nothing here imports Qt. `from_line`, `from_endgame` and `from_eval_game` take the solving view's,
the endgame session's and a downloaded game's native lines and build the `chess.pgn` game from
them (bridge B9, native DESIGN §9.3, until the game tree moves over).
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import chess
import chess.pgn

from chess_trainer import chesscore
from chess_trainer._chess_bridge import board_from_native, moves_from_native
from chess_trainer.analysis.tree import AnalysisGame, NodePath
from chess_trainer.player_eval.models import Game, Outcome


@dataclass(frozen=True, slots=True)
class Opened:
    """A new, unbound analysis: its game, the node to show, the board's orientation and the
    name suggested on its first save."""

    game: chess.pgn.Game
    node: NodePath
    orientation: chess.Color
    name: str


def line_game(
    start: chess.Board, moves: Sequence[chess.Move], headers: Mapping[str, str] = {}
) -> chess.pgn.Game:
    """A game of `moves` from `start` (with `FEN` and `SetUp` unless it is the initial
    position)."""
    game = AnalysisGame()
    board = start.copy(stack=False)
    if board != chess.Board():
        game.setup(board)
    for key, value in headers.items():
        game.headers[key] = value
    node: chess.pgn.GameNode = game
    for move in moves:
        node = node.add_variation(move)
    return game


def from_line(
    start: chesscore.Board,
    moves: Sequence[chesscore.Move],
    shown_ply: int,
    orientation: chess.Color,
    name: str,
    *,
    event: str = "",
    round_number: int | None = None,
) -> Opened:
    """A puzzle's or an endgame position's moves so far, showing the position after
    `shown_ply` of them; `event` and `round_number` (a puzzle's set and number) as headers."""
    shown = max(0, min(shown_ply, len(moves)))
    headers = {"Event": event} if event else {}
    if round_number is not None:
        headers["Round"] = str(round_number)
    game = line_game(
        board_from_native(start),  # bridge: removed by card 09
        moves_from_native(moves),  # bridge: removed by card 09
        headers,
    )
    return Opened(game, (0,) * shown, orientation, name)


ENDGAME_EVENT = "Rated endgame"
LICHESS_GAME = "https://lichess.org/{game_id}"


def from_endgame(
    start: chesscore.Board,
    moves: Sequence[chesscore.Move],
    orientation: chess.Color,
    game_id: str,
    name: str,
) -> Opened:
    """A rated-endgame attempt's position as presented and the moves played, the last shown;
    `Site` the Lichess game it was mined from."""
    headers = {"Event": ENDGAME_EVENT, "Site": LICHESS_GAME.format(game_id=game_id)}
    game = line_game(
        board_from_native(start),  # bridge: removed by card 09
        moves_from_native(moves),  # bridge: removed by card 09
        headers,
    )
    return Opened(game, (0,) * len(moves), orientation, name)


RESULTS = {Outcome.WIN: "1-0", Outcome.LOSS: "0-1", Outcome.DRAW: "1/2-1/2"}


def from_eval_game(
    game: Game, shown_ply: int, orientation: chess.Color, utc_offset_s: int
) -> Opened:
    """A downloaded game (§13.12) with its players, result, time control and clocks."""
    ended = datetime.datetime.fromtimestamp(
        game.end_time / 1000, datetime.timezone(datetime.timedelta(seconds=utc_offset_s))
    )
    headers = {
        "Event": f"{'Rated' if game.rated else 'Casual'} {game.time_class.value} game",
        "Site": game.platform.value,
        "Date": ended.strftime("%Y.%m.%d"),
        "White": game.white.name,
        "Black": game.black.name,
        "Result": RESULTS[game.outcome],
        "TimeControl": game.time_control,
    }
    if game.white.rating is not None:
        headers["WhiteElo"] = str(game.white.rating)
    if game.black.rating is not None:
        headers["BlackElo"] = str(game.black.rating)
    if game.opening.eco:
        headers["ECO"] = game.opening.eco
    if game.opening.name:
        headers["Opening"] = game.opening.name
    pgn = line_game(
        chess.Board(),
        moves_from_native(game.moves),  # bridge: removed by card 09
        headers,
    )
    for node, clock in zip(pgn.mainline(), game.clocks, strict=False):
        if clock is not None:
            node.set_clock(clock / 100)
    name = f"{game.white.name} vs {game.black.name} {ended.strftime('%Y-%m-%d')}"
    shown = max(0, min(shown_ply, len(game.moves)))
    return Opened(pgn, (0,) * shown, orientation, name)

"""chess.com and lichess adapters behind one interface. See SPEC.md §13.8."""

from chess_puzzle_trainer.player_eval.adapters.base import PlatformAdapter
from chess_puzzle_trainer.player_eval.adapters.chesscom import ChessComAdapter
from chess_puzzle_trainer.player_eval.adapters.lichess import LichessAdapter
from chess_puzzle_trainer.player_eval.http import HttpClient
from chess_puzzle_trainer.player_eval.models import Platform


def adapter_for(platform: Platform, client: HttpClient) -> PlatformAdapter:
    if platform is Platform.CHESS_COM:
        return ChessComAdapter(client)
    return LichessAdapter(client)


__all__ = ["ChessComAdapter", "LichessAdapter", "PlatformAdapter", "adapter_for"]

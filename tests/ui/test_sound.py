import chess

from chess_puzzle_trainer.settings import SettingsStore
from chess_puzzle_trainer.ui.sound import Sound, SoundService, move_sound


class Recorder:
    def __init__(self) -> None:
        self.played: list[Sound] = []

    def play(self, sound: Sound) -> None:
        self.played.append(sound)


def test_plays_only_while_enabled() -> None:
    settings = SettingsStore(None)
    backend = Recorder()
    sounds = SoundService(lambda: settings.current, backend)
    sounds.play(Sound.MOVE)
    settings.update(sound_enabled=False)  # read at play time, no re-wiring needed
    assert not sounds.enabled
    sounds.play(Sound.WRONG)
    settings.update(sound_enabled=True)
    sounds.play(Sound.SOLVED)
    assert backend.played == [Sound.MOVE, Sound.SOLVED]


def test_default_backend_is_silent() -> None:
    SoundService(lambda: SettingsStore(None).current).play(Sound.CAPTURE)


def test_move_sound() -> None:
    board = chess.Board("rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2")
    assert move_sound(board, chess.Move.from_uci("e4d5")) is Sound.CAPTURE
    assert move_sound(board, chess.Move.from_uci("e4e5")) is Sound.MOVE

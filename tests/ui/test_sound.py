from chess_trainer import chesscore
from chess_trainer.settings import SettingsStore
from chess_trainer.ui.sound import Sound, SoundService, move_sound


class Recorder:
    def __init__(self) -> None:
        self.played: list[Sound] = []
        self.gains: list[float] = []

    def play(self, sound: Sound, gain: float = 1.0) -> None:
        self.played.append(sound)
        self.gains.append(gain)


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


def test_plays_at_the_volume() -> None:
    settings = SettingsStore(None)
    backend = Recorder()
    sounds = SoundService(lambda: settings.current, backend)
    sounds.play(Sound.MOVE)
    settings.update(sound_volume=50)
    sounds.play(Sound.MOVE)
    settings.update(sound_volume=0)  # nothing to hear: not played
    sounds.play(Sound.MOVE)
    assert backend.gains == [1.0, 0.25]


def test_preview_ignores_sound_enabled() -> None:
    settings = SettingsStore(None)
    settings.update(sound_enabled=False, sound_volume=100)
    backend = Recorder()
    sounds = SoundService(lambda: settings.current, backend)
    sounds.preview(50)
    sounds.preview(0)
    assert backend.played == [Sound.MOVE] and backend.gains == [0.25]


def test_default_backend_is_silent() -> None:
    SoundService(lambda: SettingsStore(None).current).play(Sound.CAPTURE)


def test_move_sound() -> None:
    board = chesscore.Board("rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2")
    assert move_sound(board, chesscore.Move.from_uci("e4d5")) is Sound.CAPTURE
    assert move_sound(board, chesscore.Move.from_uci("e4e5")) is Sound.MOVE

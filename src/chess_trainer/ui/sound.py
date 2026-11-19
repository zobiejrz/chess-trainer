"""Settings-aware sound effects. See SPEC.md §8 (sound) and §9.1 (`sound_enabled`,
`sound_volume`).

Every sound the UI makes goes through `SoundService`, which checks `sound_enabled` at play time
and hands the effect to a `SoundBackend` with the gain for `sound_volume`. The app plays the
bundled CC0 sounds through `audio.AudioPlayer` (miniaudio; PySide6-Essentials has no audio
module); the default backend is silent, which is what tests and demos use.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from chess_trainer import chesscore
from chess_trainer.audio import Sound, volume_gain
from chess_trainer.settings import Settings

__all__ = ["SilentBackend", "Sound", "SoundBackend", "SoundService", "move_sound"]


def move_sound(board: chesscore.Board, move: chesscore.Move) -> Sound:
    """The sound for playing `move` on `board` (before it is pushed)."""
    return Sound.CAPTURE if board.is_capture(move) else Sound.MOVE


class SoundBackend(Protocol):
    def play(self, sound: Sound, gain: float = 1.0) -> None: ...


class SilentBackend:
    """Plays nothing."""

    def play(self, sound: Sound, gain: float = 1.0) -> None:
        pass


class SoundService:
    def __init__(
        self, settings: Callable[[], Settings], backend: SoundBackend | None = None
    ) -> None:
        """`settings` returns the current settings; it is read on every `play`."""
        self._settings = settings
        self.backend: SoundBackend = backend or SilentBackend()

    @property
    def enabled(self) -> bool:
        return self._settings().sound_enabled

    def play(self, sound: Sound) -> None:
        settings = self._settings()
        if settings.sound_enabled:
            self._play(sound, settings.sound_volume)

    def preview(self, volume: int) -> None:
        """Play the move sound at `volume` percent, whatever the settings say (§8: the
        settings dialog's volume slider)."""
        self._play(Sound.MOVE, volume)

    def _play(self, sound: Sound, volume: int) -> None:
        gain = volume_gain(volume)
        if gain > 0.0:
            self.backend.play(sound, gain)

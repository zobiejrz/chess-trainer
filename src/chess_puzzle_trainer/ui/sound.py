"""Settings-aware sound effects. See SPEC.md §8 (sound) and §9.1 (`sound_enabled`).

Every sound the UI makes goes through `SoundService`, which checks `sound_enabled` at play time
and hands the effect to a `SoundBackend`. The app plays the bundled CC0 sounds through
`audio.AudioPlayer` (miniaudio; PySide6-Essentials has no audio module); the default backend
is silent, which is what tests and demos use.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

import chess

from chess_puzzle_trainer.audio import Sound
from chess_puzzle_trainer.settings import Settings

__all__ = ["SilentBackend", "Sound", "SoundBackend", "SoundService", "move_sound"]


def move_sound(board: chess.Board, move: chess.Move) -> Sound:
    """The sound for playing `move` on `board` (before it is pushed)."""
    return Sound.CAPTURE if board.is_capture(move) else Sound.MOVE


class SoundBackend(Protocol):
    def play(self, sound: Sound) -> None: ...


class SilentBackend:
    """Plays nothing."""

    def play(self, sound: Sound) -> None:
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
        if self.enabled:
            self.backend.play(sound)

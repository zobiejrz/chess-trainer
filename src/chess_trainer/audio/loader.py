"""Loading the sound player off the UI thread. See SPEC.md §8 (sound).

Importing miniaudio and decoding the bundled files takes a noticeable moment; the window does
not wait for it. `BackgroundPlayer` loads the player in a thread started before the window is
built and forwards to it once it is there; a sound asked for earlier is skipped.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Protocol

from chess_trainer.audio.sounds import Sound

CLOSE_WAIT_S = 5.0


class Player(Protocol):
    def play(self, sound: Sound, gain: float = 1.0) -> None: ...
    def close(self) -> None: ...


class BackgroundPlayer:
    """A sound backend whose player `load` returns in a daemon thread (`None`: silent)."""

    def __init__(self, load: Callable[[], Player | None]) -> None:
        self._player: Player | None = None
        self._thread = threading.Thread(
            target=self._load, args=(load,), name="sound-loader", daemon=True
        )
        self._thread.start()

    def _load(self, load: Callable[[], Player | None]) -> None:
        self._player = load()

    @property
    def player(self) -> Player | None:
        """The loaded player; `None` before it is loaded, or without sound."""
        return self._player

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the loading to end; whether it has."""
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def play(self, sound: Sound, gain: float = 1.0) -> None:
        player = self._player
        if player is not None:
            player.play(sound, gain)

    def close(self) -> None:
        """Release the device (quitting)."""
        self.wait(CLOSE_WAIT_S)
        player = self._player
        if player is not None:
            player.close()

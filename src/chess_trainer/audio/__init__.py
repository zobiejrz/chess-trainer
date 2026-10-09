"""Sound effects: the bundled files, mixing and playback (Qt-free). See SPEC.md §8, §9.3.

The player and its miniaudio import load on first use of one of its names, so the sound table
(`Sound`, `volume_gain`, the credits) costs nothing at startup.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from chess_trainer.audio.loader import BackgroundPlayer
from chess_trainer.audio.mixer import Mixer
from chess_trainer.audio.sounds import (
    BUNDLED_SOUNDS,
    MAX_VOLUME,
    BundledSound,
    Sound,
    bundled_sound_data,
    volume_gain,
)

if TYPE_CHECKING:
    from chess_trainer.audio.player import (
        AudioPlayer,
        AudioUnavailableError,
        Device,
        DeviceFactory,
        Stream,
        bundled_gains,
        bundled_samples,
        decode,
        open_miniaudio_device,
        scale,
    )

_PLAYER_NAMES = frozenset(
    {
        "AudioPlayer",
        "AudioUnavailableError",
        "Device",
        "DeviceFactory",
        "Stream",
        "bundled_gains",
        "bundled_samples",
        "decode",
        "open_miniaudio_device",
        "scale",
    }
)


def __getattr__(name: str) -> Any:
    if name in _PLAYER_NAMES:
        return getattr(importlib.import_module("chess_trainer.audio.player"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "BUNDLED_SOUNDS",
    "MAX_VOLUME",
    "AudioPlayer",
    "AudioUnavailableError",
    "BackgroundPlayer",
    "BundledSound",
    "Device",
    "DeviceFactory",
    "Mixer",
    "Sound",
    "Stream",
    "bundled_gains",
    "bundled_samples",
    "bundled_sound_data",
    "decode",
    "open_miniaudio_device",
    "scale",
    "volume_gain",
]

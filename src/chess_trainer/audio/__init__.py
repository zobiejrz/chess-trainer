"""Sound effects: the bundled files, mixing and playback (Qt-free). See SPEC.md §8, §9.3."""

from chess_trainer.audio.mixer import Mixer
from chess_trainer.audio.player import (
    AudioPlayer,
    AudioUnavailableError,
    Device,
    DeviceFactory,
    Stream,
    bundled_samples,
    decode,
    open_miniaudio_device,
)
from chess_trainer.audio.sounds import (
    BUNDLED_SOUNDS,
    MAX_VOLUME,
    BundledSound,
    Sound,
    bundled_sound_data,
    volume_gain,
)

__all__ = [
    "BUNDLED_SOUNDS",
    "MAX_VOLUME",
    "AudioPlayer",
    "AudioUnavailableError",
    "BundledSound",
    "Device",
    "DeviceFactory",
    "Mixer",
    "Sound",
    "Stream",
    "bundled_samples",
    "bundled_sound_data",
    "decode",
    "open_miniaudio_device",
    "volume_gain",
]

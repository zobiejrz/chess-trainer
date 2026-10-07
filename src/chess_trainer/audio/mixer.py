"""Mixes overlapping sound effects into one stream of 16-bit samples. See SPEC.md §8 (sound).

`add` is called from the UI thread and `mix` from the audio device's thread, so both take a
lock. A single playing sound is passed through as a slice; only overlapping sounds are summed
(and clipped) sample by sample.
"""

from __future__ import annotations

import threading
from array import array
from dataclasses import dataclass

SAMPLE_MIN = -32768
SAMPLE_MAX = 32767
MAX_VOICES = 8
"""Sounds that may overlap; the oldest is dropped beyond this."""


@dataclass(slots=True)
class _Voice:
    samples: array[int]
    position: int = 0


class Mixer:
    """Interleaved signed 16-bit samples with `channels` channels."""

    def __init__(self, channels: int = 2) -> None:
        if channels < 1:
            raise ValueError("channels must be positive")
        self.channels = channels
        self._voices: list[_Voice] = []
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        """Whether any sound is still playing."""
        with self._lock:
            return bool(self._voices)

    def add(self, samples: array[int]) -> None:
        """Start playing `samples` (whole frames, `channels` values each) from the next `mix`."""
        if len(samples) % self.channels:
            raise ValueError("samples must hold whole frames")
        if not samples:
            return
        with self._lock:
            self._voices.append(_Voice(samples))
            del self._voices[:-MAX_VOICES]

    def clear(self) -> None:
        with self._lock:
            self._voices.clear()

    def mix(self, frames: int) -> array[int]:
        """The next `frames` frames, or fewer (down to none) when the sounds end sooner.

        The device plays silence for whatever is not returned.
        """
        count = max(0, frames) * self.channels
        with self._lock:
            chunks = []
            for voice in self._voices:
                chunks.append(voice.samples[voice.position : voice.position + count])
                voice.position += count
            self._voices = [v for v in self._voices if v.position < len(v.samples)]
        if not chunks:
            return array("h")
        if len(chunks) == 1:
            return chunks[0]
        total = [0] * max(len(chunk) for chunk in chunks)
        for chunk in chunks:
            for index, sample in enumerate(chunk):
                total[index] += sample
        return array("h", (min(SAMPLE_MAX, max(SAMPLE_MIN, s)) for s in total))

"""Mixes overlapping sound effects into one stream of 16-bit samples. See SPEC.md §8 (sound).

`add` is called from the UI thread and `mix` from the audio device's thread, so both take a
lock. A single playing sound at full gain is passed through as a slice; a quieter one is scaled
(the player hands over samples already at their gain, so it does not happen there), and
overlapping sounds are summed with C-level `map` and clipped only when a sum overflows: the
audio thread holds the interpreter as briefly as it can.
"""

from __future__ import annotations

import operator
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
    gain: float = 1.0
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

    def add(self, samples: array[int], gain: float = 1.0) -> None:
        """Start playing `samples` (whole frames, `channels` values each) from the next `mix`,
        scaled by `gain` (0 to 1)."""
        if len(samples) % self.channels:
            raise ValueError("samples must hold whole frames")
        if not 0.0 <= gain <= 1.0:
            raise ValueError("gain must be between 0 and 1")
        if not samples or gain == 0.0:
            return
        with self._lock:
            self._voices.append(_Voice(samples, gain))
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
            chunks: list[tuple[array[int], float]] = []
            for voice in self._voices:
                chunk = voice.samples[voice.position : voice.position + count]
                chunks.append((chunk, voice.gain))
                voice.position += count
            self._voices = [v for v in self._voices if v.position < len(v.samples)]
        if not chunks:
            return array("h")
        if len(chunks) == 1:
            chunk, gain = chunks[0]
            if gain == 1.0:
                return chunk
            return array("h", (round(s * gain) for s in chunk))  # |gain| <= 1: no clipping
        parts = [c if gain == 1.0 else [round(s * gain) for s in c] for c, gain in chunks]
        parts.sort(key=len, reverse=True)
        total = list(parts[0])
        for part in parts[1:]:
            total[: len(part)] = map(operator.add, total[: len(part)], part, strict=True)
        if max(total) > SAMPLE_MAX or min(total) < SAMPLE_MIN:
            total = [min(SAMPLE_MAX, max(SAMPLE_MIN, s)) for s in total]
        return array("h", total)

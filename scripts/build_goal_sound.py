"""Write the daily-goal chime, `resources/sounds/goal.wav`. See SPEC.md §8 (sound), §9.3.

The chime is original to this project (CC0-1.0, `resources/sounds/LICENSE.md`): four bell-like
notes rising through a C major chord, synthesised here from sine waves. Output is deterministic
(same code, same bytes), using only the standard library; rerun after changing the notes.

    .venv/bin/python scripts/build_goal_sound.py
"""

from __future__ import annotations

import io
import math
import wave
from pathlib import Path

SOUND_PATH = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "chess_puzzle_trainer"
    / "resources"
    / "sounds"
    / "goal.wav"
)
SAMPLE_RATE = 22_050
DURATION_S = 0.95
NOTES = ((0.00, 1046.50), (0.09, 1318.51), (0.18, 1567.98), (0.27, 2093.00))
"""`(start in seconds, frequency in Hz)`: C6, E6, G6, C7."""
DECAY_PER_S = 6.0
ATTACK_S = 0.004
PEAK = 0.6


def _note(t: float, frequency: float) -> float:
    """A bell-like tone `t` seconds after it starts: fundamental plus a soft overtone."""
    envelope = min(1.0, t / ATTACK_S) * math.exp(-DECAY_PER_S * t)
    tone = math.sin(2 * math.pi * frequency * t) + 0.25 * math.sin(4 * math.pi * frequency * t)
    return envelope * tone


def chime_samples() -> list[int]:
    """The chime as signed 16-bit mono samples."""
    count = round(SAMPLE_RATE * DURATION_S)
    raw = []
    for i in range(count):
        t = i / SAMPLE_RATE
        raw.append(sum(_note(t - start, f) for start, f in NOTES if t >= start))
    scale = PEAK / max(abs(value) for value in raw)
    fade = round(SAMPLE_RATE * 0.05)  # end exactly at silence
    return [
        round(value * scale * min(1.0, (count - i) / fade) * 32767) for i, value in enumerate(raw)
    ]


def chime_wav() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(b"".join(s.to_bytes(2, "little", signed=True) for s in chime_samples()))
    return buffer.getvalue()


def main() -> None:
    SOUND_PATH.write_bytes(chime_wav())
    print(f"wrote {SOUND_PATH} ({SOUND_PATH.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()

"""The app's sound effects and the bundled files that play them. See SPEC.md §8 (sound), §9.3.

The files are CC0 sounds by Kenney, listed with their sources in `resources/sounds/LICENSE.md`,
plus the daily-goal chime, which `scripts/build_goal_sound.py` synthesises (CC0, our own). They
are kept byte-for-byte; `gain` balances their loudness at load time instead.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from importlib import resources

SOUNDS_AUTHOR = "Kenney (www.kenney.nl)"
SOUNDS_LICENSE = "CC0-1.0"
SOUNDS_SOURCES = (
    "https://kenney.nl/assets/impact-sounds",
    "https://kenney.nl/assets/interface-sounds",
)
"""Credits for the bundled sounds, as in `resources/sounds/LICENSE.md` (shown in About)."""
GOAL_SOUND_AUTHOR = "chess-trainer contributors"
GOAL_SOUND_LICENSE = "CC0-1.0"
"""Credit for the synthesised daily-goal chime (`scripts/build_goal_sound.py`)."""


class Sound(StrEnum):
    MOVE = "move"
    """A quiet move by either side."""
    CAPTURE = "capture"
    WRONG = "wrong"
    """A move that is not the solution."""
    SOLVED = "solved"
    """The puzzle's last move was played."""
    GOAL = "goal"
    """Today's quota was reached (with the daily-goal popup)."""


@dataclass(frozen=True, slots=True)
class BundledSound:
    file_name: str
    gain: float
    """Linear volume factor, so that the effects sound about equally loud."""


BUNDLED_SOUNDS: dict[Sound, BundledSound] = {
    Sound.MOVE: BundledSound("move.ogg", 0.8),
    Sound.CAPTURE: BundledSound("capture.ogg", 0.75),
    Sound.WRONG: BundledSound("wrong.ogg", 0.7),
    Sound.SOLVED: BundledSound("solved.ogg", 0.35),
    Sound.GOAL: BundledSound("goal.wav", 0.6),
}


MAX_VOLUME = 100
"""`sound_volume` (§9.1) is a percentage."""


def volume_gain(volume: int) -> float:
    """The linear gain for `sound_volume` percent: squared, so the slider sounds even (§8)."""
    fraction = min(max(volume, 0), MAX_VOLUME) / MAX_VOLUME
    return fraction * fraction


def bundled_sound_data(sound: Sound) -> bytes:
    """The encoded (Ogg Vorbis) file for `sound`."""
    folder = resources.files("chess_trainer.resources").joinpath("sounds")
    return folder.joinpath(BUNDLED_SOUNDS[sound].file_name).read_bytes()

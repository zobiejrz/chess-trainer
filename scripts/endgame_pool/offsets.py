"""Rating offsets per target and r50 band: `offsets.json` (SPEC §12.7 step 5, DESIGN §3).

Stored rating = r50 + offset(target, the 100-Elo band of the raw r50). The file:

    {"format": 1, "band_width": 100,
     "win":  {"default": 50,  "bands": {"1200": 38, ...}},
     "draw": {"default": 100, "bands": {...}}}

A band without its own value uses the target's default (the spike's starting values +50 win,
+100 draw, spike §9.3). `scripts/fit_endgame_offsets.py` writes the per-band values. The pool's
`offsets` metadata is this file as compact canonical JSON.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from chess_trainer.endgames.pool import Target
from endgame_pool.common import atomic_write, canonical_json

FORMAT = 1
BAND_WIDTH = 100
STARTING = {Target.WIN: 50, Target.DRAW: 100}
_NAMES = {Target.WIN: "win", Target.DRAW: "draw"}


class OffsetsError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Offsets:
    defaults: Mapping[Target, int]
    bands: Mapping[tuple[Target, int], int]
    """(target, band lower bound) → offset."""

    @classmethod
    def starting(cls) -> Offsets:
        return cls(dict(STARTING), {})

    @staticmethod
    def band(r50: int) -> int:
        """The lower bound of `r50`'s band."""
        return r50 // BAND_WIDTH * BAND_WIDTH

    def offset(self, target: Target, r50: int) -> int:
        return self.bands.get((target, self.band(r50)), self.defaults[target])

    def stored(self, target: Target, r50: int) -> int:
        return r50 + self.offset(target, r50)

    def with_band(self, target: Target, lower: int, value: int) -> Offsets:
        bands = dict(self.bands)
        bands[(target, lower)] = value
        return Offsets(self.defaults, bands)

    def without_band(self, target: Target, lower: int) -> Offsets:
        """The offsets with `target`'s band at `lower` back on the target's default."""
        return Offsets(self.defaults, {k: v for k, v in self.bands.items() if k != (target, lower)})

    def to_json(self) -> dict[str, object]:
        out: dict[str, object] = {"format": FORMAT, "band_width": BAND_WIDTH}
        for target, name in _NAMES.items():
            bands = {
                str(lower): value for (t, lower), value in sorted(self.bands.items()) if t is target
            }
            out[name] = {"default": self.defaults[target], "bands": bands}
        return out

    def metadata(self) -> str:
        return canonical_json(self.to_json())


def parse_offsets(data: object) -> Offsets:
    try:
        assert isinstance(data, dict)
        if data["format"] != FORMAT or data["band_width"] != BAND_WIDTH:
            raise OffsetsError(f"unsupported format or band width: {data}")
        defaults: dict[Target, int] = {}
        bands: dict[tuple[Target, int], int] = {}
        for target, name in _NAMES.items():
            part = data[name]
            defaults[target] = _int(part["default"])
            for key, value in part["bands"].items():
                lower = int(key)
                if lower % BAND_WIDTH or str(lower) != key:
                    raise OffsetsError(f"bad band {key!r}")
                bands[(target, lower)] = _int(value)
        if set(data) != {"format", "band_width", *_NAMES.values()}:
            raise OffsetsError(f"unknown keys: {sorted(data)}")
    except (AssertionError, KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, OffsetsError):
            raise
        raise OffsetsError(f"malformed offsets: {exc!r}") from None
    return Offsets(defaults, bands)


def _int(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise OffsetsError(f"not an integer: {value!r}")
    return value


def load_offsets(path: Path) -> Offsets:
    try:
        return parse_offsets(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise OffsetsError(f"{path}: {exc}") from None


def save_offsets(path: Path, offsets: Offsets) -> None:
    text = json.dumps(offsets.to_json(), indent=2, sort_keys=True) + "\n"
    atomic_write(path, text.encode("utf-8"))

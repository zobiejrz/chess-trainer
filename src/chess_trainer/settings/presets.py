"""Named board colour presets. See SPEC.md §8 (settings dialog) and §9.1 (`board_theme`).

The settings file stores only the colours; a preset is a convenient name for a square pair,
with the dark square colour as its accent. Colours that match no preset are "custom". Preset
names are messages (§8.1).
"""

from __future__ import annotations

from dataclasses import dataclass

from chess_trainer.i18n import tr, tr_key
from chess_trainer.settings.model import BoardColours


@dataclass(frozen=True, slots=True)
class BoardPreset:
    key: str
    """Message key of the preset's name."""
    colours: BoardColours

    @property
    def name(self) -> str:
        """The preset's name in the current language."""
        return tr(self.key)


BOARD_PRESETS: tuple[BoardPreset, ...] = (
    BoardPreset(tr_key("settings.preset_ocean"), BoardColours()),
    BoardPreset(tr_key("settings.preset_brown"), BoardColours("#f0d9b5", "#b58863")),
    BoardPreset(tr_key("settings.preset_green"), BoardColours("#eaedd0", "#73955a")),
    BoardPreset(tr_key("settings.preset_blue"), BoardColours("#dfe6eb", "#7f9cb3")),
    BoardPreset(tr_key("settings.preset_slate"), BoardColours("#d9dcde", "#8a9399")),
    BoardPreset(tr_key("settings.preset_purple"), BoardColours("#e9e2f0", "#9a80b5")),
    BoardPreset(tr_key("settings.preset_coral"), BoardColours("#f3e3d6", "#c8806a")),
)
"""Ocean (the default) first."""


def preset_for(colours: BoardColours) -> BoardPreset | None:
    """The preset with exactly these colours (case-insensitive), if any."""
    wanted = (colours.light.lower(), colours.dark.lower(), colours.accent.lower())
    for preset in BOARD_PRESETS:
        if (preset.colours.light, preset.colours.dark, preset.colours.accent) == wanted:
            return preset
    return None

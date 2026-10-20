"""What the About dialog lists: bundled assets and libraries with their licences. See SPEC.md §8,
§9.3.

Asset credits are read from the assets' own metadata (the `.wpset` metadata of the bundled sets
and the bundled openings, each piece set's manifest) where it exists; sounds and the icon have
no metadata container, so their credits are constants next to the files' `LICENSE.md`. Library
licences are fixed SPDX expressions (package metadata is inconsistent, and a frozen build may
not ship it); versions are read from the installed distributions when available. Credit texts
are in the current language (§8.1); names, licences and sources are not translated.
"""

from __future__ import annotations

import functools
import platform
from collections.abc import Iterable
from dataclasses import dataclass
from importlib import metadata

from chess_trainer.analysis.eco import ECO_AUTHOR, ECO_LICENSE, ECO_SOURCE
from chess_trainer.audio.sounds import (
    GOAL_SOUND_AUTHOR,
    GOAL_SOUND_LICENSE,
    SOUNDS_AUTHOR,
    SOUNDS_LICENSE,
    SOUNDS_SOURCES,
)
from chess_trainer.i18n import tr
from chess_trainer.pieceset import PieceSet
from chess_trainer.setfile import PuzzleSet

UNKNOWN_LICENSE = "unknown"

ICON_LICENSE = "CC0-1.0"
ICON_AUTHOR = "chess-trainer contributors"


@dataclass(frozen=True, slots=True)
class Credit:
    """One asset or library and its licence."""

    name: str
    detail: str
    """What it is or which version, e.g. "Piece images" or "1.11.2"."""
    license: str
    """SPDX licence expression, or `UNKNOWN_LICENSE`."""
    author: str | None = None
    sources: tuple[str, ...] = ()
    """URLs (or citations) of the upstream sources."""


@dataclass(frozen=True, slots=True)
class _Library:
    name: str
    distribution: str | None
    """Distribution name for the version lookup; `None` for Python itself."""
    license: str
    source: str


LIBRARIES: tuple[_Library, ...] = (
    _Library("Python", None, "PSF-2.0", "https://www.python.org"),
    _Library(
        "Qt for Python (PySide6)",
        "PySide6-Essentials",
        "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only",
        "https://pyside.org",
    ),
    _Library(
        "python-chess", "chess", "GPL-3.0-or-later", "https://github.com/niklasf/python-chess"
    ),
    _Library("pyminiaudio", "miniaudio", "MIT", "https://github.com/irmen/pyminiaudio"),
    _Library("cffi", "cffi", "MIT-0", "https://github.com/python-cffi/cffi"),
    _Library("platformdirs", "platformdirs", "MIT", "https://github.com/tox-dev/platformdirs"),
    _Library(
        "python-zstandard",
        "zstandard",
        "BSD-3-Clause",
        "https://github.com/indygreg/python-zstandard",
    ),
    _Library(
        "Matplotlib", "matplotlib", "Matplotlib License (PSF-based)", "https://matplotlib.org"
    ),
    _Library(
        "NumPy", "numpy", "BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0", "https://numpy.org"
    ),
    _Library("Pillow", "pillow", "MIT-CMU", "https://python-pillow.org"),
    _Library("contourpy", "contourpy", "BSD-3-Clause", "https://github.com/contourpy/contourpy"),
    _Library("Cycler", "cycler", "BSD-3-Clause", "https://matplotlib.org/cycler/"),
    _Library("fontTools", "fonttools", "MIT", "https://github.com/fonttools/fonttools"),
    _Library("kiwisolver", "kiwisolver", "BSD-3-Clause", "https://github.com/nucleic/kiwi"),
    _Library(
        "packaging", "packaging", "Apache-2.0 OR BSD-2-Clause", "https://github.com/pypa/packaging"
    ),
    _Library("pyparsing", "pyparsing", "MIT", "https://github.com/pyparsing/pyparsing"),
    _Library(
        "python-dateutil",
        "python-dateutil",
        "Apache-2.0 AND BSD-3-Clause",
        "https://github.com/dateutil/dateutil",
    ),
    _Library("six", "six", "MIT", "https://github.com/benjaminp/six"),
    _Library("fpdf2", "fpdf2", "LGPL-3.0-only", "https://github.com/py-pdf/fpdf2"),
    _Library("defusedxml", "defusedxml", "PSF-2.0", "https://github.com/tiran/defusedxml"),
)


@functools.cache
def _installed(distribution: str) -> str | None:
    """The installed version, `None` if not installed; read once per run (it cannot change,
    and reading the metadata of every library is most of opening the About dialog)."""
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return None


def _version(distribution: str | None) -> str:
    if distribution is None:
        return platform.python_version()
    return _installed(distribution) or tr("about.version_unknown")


def _sources(source: str | None) -> tuple[str, ...]:
    return (source,) if source else ()


def _set_credit(name: str, detail: str, puzzle_set: PuzzleSet) -> Credit:
    meta = puzzle_set.metadata
    return Credit(
        name,
        detail,
        meta.get("license", UNKNOWN_LICENSE),
        meta.get("author"),
        _sources(meta.get("source")),
    )


def asset_credits(
    puzzle_sets: Iterable[PuzzleSet],
    piece_sets: Iterable[PieceSet],
    openings: Iterable[PuzzleSet] = (),
) -> list[Credit]:
    """The bundled puzzle sets, the bundled openings, the given piece sets, the sounds, the
    icon and the opening names (§9.3)."""
    credits = [
        _set_credit(
            tr("about.credit_puzzles", name=puzzle_set.name),
            tr("about.credit_puzzle_count", count=len(puzzle_set.puzzles)),
            puzzle_set,
        )
        for puzzle_set in puzzle_sets
    ]
    credits += [
        _set_credit(
            tr("about.credit_opening", name=opening.name),
            tr("about.credit_line_count", count=len(opening.puzzles)),
            opening,
        )
        for opening in openings
    ]
    credits += [
        Credit(
            tr("about.credit_pieces", name=piece_set.name),
            tr("about.bundled_piece_set")
            if piece_set.bundled
            else tr("about.piece_set_folder", id=piece_set.id),
            piece_set.license,
            piece_set.author,
            _sources(piece_set.source),
        )
        for piece_set in piece_sets
    ]
    credits.append(
        Credit(
            tr("about.sounds"),
            tr("about.sounds_detail"),
            SOUNDS_LICENSE,
            SOUNDS_AUTHOR,
            SOUNDS_SOURCES,
        )
    )
    credits.append(
        Credit(
            tr("about.goal_sound"),
            tr("about.goal_sound_detail"),
            GOAL_SOUND_LICENSE,
            GOAL_SOUND_AUTHOR,
        )
    )
    credits.append(Credit(tr("about.icon"), tr("about.icon_detail"), ICON_LICENSE, ICON_AUTHOR))
    credits.append(
        Credit(tr("about.eco"), tr("about.eco_detail"), ECO_LICENSE, ECO_AUTHOR, (ECO_SOURCE,))
    )
    return credits


def library_credits() -> list[Credit]:
    """The libraries the app runs on, with their installed versions."""
    return [
        Credit(lib.name, _version(lib.distribution), lib.license, sources=(lib.source,))
        for lib in LIBRARIES
    ]

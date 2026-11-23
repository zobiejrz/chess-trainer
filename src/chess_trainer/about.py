"""What the About dialog lists: bundled assets and libraries with their licences, and the
engines and data the app uses but does not ship. See SPEC.md §8, §9.3.

Asset credits are read from the assets' own metadata (the `.wpset` metadata of the bundled sets
and the bundled openings, the endgame pool's metadata, each piece set's manifest) where it
exists; sounds and the icon have no metadata container, so their credits are constants next to
the files' `LICENSE.md`. Library licences are fixed SPDX expressions (package metadata is
inconsistent, and a frozen build may not ship it); versions are read from the installed
distributions when available. The Rust code compiled into the native module has no distribution
metadata, so its versions are constants, checked against `rust/Cargo.lock` by a test; so is the
C code vendored into it (Fathom), whose version is the upstream commit. Credit texts are in the
current language (§8.1); names, licences and sources are not translated.
"""

from __future__ import annotations

import functools
import platform
import re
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
from chess_trainer.endgames.pool import Pool
from chess_trainer.i18n import tr, tr_key
from chess_trainer.pieceset import PieceSet
from chess_trainer.pure_endgames import PureEndgames
from chess_trainer.setfile import PuzzleSet

UNKNOWN_LICENSE = "unknown"

ICON_LICENSE = "CC0-1.0"
ICON_AUTHOR = "chess-trainer contributors"

FONT_NAME = "DejaVu Sans"
FONT_LICENSE = "Bitstream-Vera AND LicenseRef-Arev-Fonts"
FONT_AUTHOR = "DejaVu fonts project (Bitstream Vera by Bitstream, Inc.; Arev by Tavmjong Bah)"
FONT_SOURCE = "https://dejavu-fonts.github.io/"
"""Credit for the bundled DejaVu Sans of the report charts and PDFs, as in
`resources/fonts/LICENSE.md`."""

_URL = re.compile(r"https?://[^\s,;()]+")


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
    """Distribution name for the version lookup, as its metadata spells it (a Nuitka build
    finds metadata by the name ignoring case only, not `-` against `_`); `None` for Python."""
    license: str
    source: str


LIBRARIES: tuple[_Library, ...] = (
    _Library("Python", None, "PSF-2.0", "https://www.python.org"),
    _Library(
        "Qt for Python (PySide6)",
        "PySide6_Essentials",
        "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only",
        "https://pyside.org",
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
    _Library("Pillow", "pillow", "MIT-CMU", "https://python-pillow.org"),
    _Library("fontTools", "fonttools", "MIT", "https://github.com/fonttools/fonttools"),
    _Library("fpdf2", "fpdf2", "LGPL-3.0-only", "https://github.com/py-pdf/fpdf2"),
)
"""Every library a build bundles (§11), the one list of them: `packaging/build.py` includes
their distribution metadata, and a test checks it against the runtime packages pinned
in `packaging/requirements-build.txt` and the table in `THIRD_PARTY_NOTICES.md`."""


@dataclass(frozen=True, slots=True)
class _Crate:
    name: str
    crate: str | None
    """The crate's name in `rust/Cargo.lock`; `None` for Rust's standard library."""
    version: str
    """The version built: locked in `rust/Cargo.lock`, or the toolchain's for the standard
    library (a test checks both)."""
    license: str
    source: str


CRATES: tuple[_Crate, ...] = (
    _Crate(
        "Rust standard library",
        None,
        "1.100.0",
        "MIT OR Apache-2.0",
        "https://github.com/rust-lang/rust",
    ),
    _Crate("PyO3", "pyo3", "0.30.1", "MIT OR Apache-2.0", "https://github.com/pyo3/pyo3"),
    _Crate("pyo3-ffi", "pyo3-ffi", "0.30.1", "MIT OR Apache-2.0", "https://github.com/pyo3/pyo3"),
    _Crate("libc", "libc", "0.2.191", "MIT OR Apache-2.0", "https://github.com/rust-lang/libc"),
    _Crate(
        "once_cell",
        "once_cell",
        "1.21.4",
        "MIT OR Apache-2.0",
        "https://github.com/matklad/once_cell",
    ),
)
"""The Rust code compiled into the native module `chess_trainer._chesscore` (native DESIGN
§8.3): the standard library and every crate in the module's normal dependency graph on the
shipped targets. Proc-macro and build-only crates run while compiling and are not linked, so
they are not listed (cargo-deny vets their licences too). Kept apart from `LIBRARIES`, whose
entries are Python distributions with metadata the build copies; a test checks it against
`rust/Cargo.lock`, the toolchain pin and the crate table in `THIRD_PARTY_NOTICES.md`."""


@dataclass(frozen=True, slots=True)
class _Vendored:
    name: str
    version: str
    """The upstream commit copied, abbreviated (its `VENDORED.md` names it in full)."""
    license: str
    author: str
    source: str


VENDORED: tuple[_Vendored, ...] = (
    _Vendored(
        "Fathom (Syzygy tablebase probing)",
        "c9c6fef",
        "MIT",
        "Ronald de Man, basil00, Jon Dart",
        "https://github.com/jdart1/Fathom",
    ),
)
"""The C code compiled into the native module, vendored at a pinned commit under
`rust/core/vendor/` with its licence (native DESIGN §8.8). A test checks it against each
folder's `VENDORED.md` and the C code table in `THIRD_PARTY_NOTICES.md`."""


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


@dataclass(frozen=True, slots=True)
class _Engine:
    name: str
    detail: str
    """Message key of what the app uses it for."""
    license: str
    author: str
    source: str


ENGINES: tuple[_Engine, ...] = (
    _Engine(
        "Stockfish",
        tr_key("about.stockfish_detail"),
        "GPL-3.0-or-later",
        "The Stockfish developers",
        "https://stockfishchess.org",
    ),
    _Engine(
        "Maia-3",
        tr_key("about.maia_detail"),
        "AGPL-3.0-only",
        "UofT CSSLab",
        "https://github.com/CSSLab/maia3",
    ),
)
"""The engines rated endgames run (§12.5): installed and chosen by the user, never bundled."""

SYZYGY_LICENSE = UNKNOWN_LICENSE
"""No licence is stated for the table data (§12.13); the app never redistributes it."""
SYZYGY_AUTHOR = "Ronald de Man"
SYZYGY_SOURCE = "https://tablebase.lichess.ovh"


def _set_credit(name: str, detail: str, puzzle_set: PuzzleSet) -> Credit:
    meta = puzzle_set.metadata
    return Credit(
        name,
        detail,
        meta.get("license", UNKNOWN_LICENSE),
        meta.get("author"),
        _sources(meta.get("source")),
    )


def _pool_credit(pool: Pool) -> Credit:
    """The endgame pool, from its metadata (§12.6): its `source` is a citation with the URL in
    it, shown as the URL (a link) when it has one."""
    meta = pool.metadata
    source = meta.get("source")
    urls = tuple(_URL.findall(source)) if source else ()
    return Credit(
        tr("about.endgame_pool"),
        tr("about.endgame_pool_detail", count=len(pool)),
        meta.get("license", UNKNOWN_LICENSE),
        sources=urls or _sources(source),
    )


def _pure_endgames_credit(positions: PureEndgames) -> Credit:
    """The Pure Endgames positions, from the file's `source` (§12.17): its licence and the
    `url` of each input (the puzzle database, the game months)."""
    source = positions.source
    games = source.get("games")
    inputs = [source.get("puzzles"), *(games if isinstance(games, list) else ())]
    urls: list[str] = []
    for item in inputs:
        url = item.get("url") if isinstance(item, dict) else None
        if isinstance(url, str) and url not in urls:
            urls.append(url)
    license_ = source.get("license")
    return Credit(
        tr("about.pure_endgames"),
        tr("about.pure_endgames_detail", count=sum(len(c.positions) for c in positions.cards)),
        license_ if isinstance(license_, str) else UNKNOWN_LICENSE,
        "lichess.org",
        tuple(urls),
    )


def asset_credits(
    puzzle_sets: Iterable[PuzzleSet],
    piece_sets: Iterable[PieceSet],
    openings: Iterable[PuzzleSet] = (),
    pool: Pool | None = None,
    puzzle_pool: PuzzleSet | None = None,
    pure_endgames: PureEndgames | None = None,
) -> list[Credit]:
    """The bundled puzzle sets, the bundled openings, the rated-puzzle pool, the endgame
    pool and the Pure Endgames positions (each when it reads), the
    given piece sets, the sounds, the icon, the opening names and the charts' font (§9.3)."""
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
    if puzzle_pool is not None:
        credits.append(
            _set_credit(
                tr("about.puzzle_pool"),
                tr("about.credit_puzzle_count", count=len(puzzle_pool.puzzles)),
                puzzle_pool,
            )
        )
    if pool is not None:
        credits.append(_pool_credit(pool))
    if pure_endgames is not None:
        credits.append(_pure_endgames_credit(pure_endgames))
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
    credits.append(
        Credit(
            tr("about.font", name=FONT_NAME),
            tr("about.font_detail"),
            FONT_LICENSE,
            FONT_AUTHOR,
            (FONT_SOURCE,),
        )
    )
    return credits


def library_credits() -> list[Credit]:
    """The libraries the app runs on, with their installed versions, then the Rust and C code
    compiled into its native module, with the versions it was built from."""
    credits = [
        Credit(lib.name, _version(lib.distribution), lib.license, sources=(lib.source,))
        for lib in LIBRARIES
    ]
    credits += [
        Credit(crate.name, crate.version, crate.license, sources=(crate.source,))
        for crate in CRATES
    ]
    credits += [
        Credit(code.name, code.version, code.license, code.author, (code.source,))
        for code in VENDORED
    ]
    return credits


def external_credits() -> list[Credit]:
    """What the app uses but does not ship (§8): the engines the user installs (§12.5) and the
    Syzygy tablebases it downloads on request (§12.13)."""
    credits = [
        Credit(engine.name, tr(engine.detail), engine.license, engine.author, (engine.source,))
        for engine in ENGINES
    ]
    credits.append(
        Credit(
            tr("about.syzygy"),
            tr("about.syzygy_detail"),
            SYZYGY_LICENSE,
            SYZYGY_AUTHOR,
            (SYZYGY_SOURCE,),
        )
    )
    return credits

import hashlib
import platform
import re
import tomllib
import uuid
from importlib import metadata
from pathlib import Path
from typing import Any

import platformdirs

from chess_trainer import COPYRIGHT, LICENSE, chesscore
from chess_trainer.about import (
    CRATES,
    ENGINES,
    LIBRARIES,
    UNKNOWN_LICENSE,
    VENDORED,
    asset_credits,
    external_credits,
    library_credits,
)
from chess_trainer.endgames import pool as endgame_pool
from chess_trainer.openings import read_bundled_openings
from chess_trainer.pieceset import bundled_piece_set
from chess_trainer.setfile import Puzzle, PuzzleSet, Section, loads, normalize_board
from chess_trainer.storage.library import read_bundled_sets


def test_asset_credits_come_from_the_assets_metadata() -> None:
    default, endgames = (loads(data) for data in read_bundled_sets())
    credits = asset_credits([default, endgames], [bundled_piece_set()])
    puzzles, hard, pieces, sounds, chime, icon, eco, font = credits
    assert puzzles.name == f"Puzzles: {default.name}"
    assert puzzles.detail == f"{len(default.puzzles):,} puzzles"
    assert hard.name == "Puzzles: Hard Endgames Set" and hard.detail == "1,000 puzzles"
    for credit in (puzzles, hard):
        assert credit.license == "CC0-1.0"
        assert credit.sources == ("https://database.lichess.org/#puzzles",)
    assert pieces.name == "Pieces: Cburnett" and pieces.detail == "Bundled piece set"
    assert pieces.license.startswith("BSD-3-Clause")
    assert sounds.license == "CC0-1.0" and sounds.author is not None and len(sounds.sources) == 2
    assert chime.name == "Daily-goal chime" and chime.license == "CC0-1.0"
    assert icon.license == "CC0-1.0"
    assert eco.name == "Opening names" and eco.license == "CC0-1.0" and len(eco.sources) == 1
    assert font.name == "Font: DejaVu Sans" and font.license.startswith("Bitstream-Vera")
    assert font.author is not None and font.sources == ("https://dejavu-fonts.github.io/",)


FONTS = Path(__file__).resolve().parent.parent / "src" / "chess_trainer" / "resources" / "fonts"


def test_the_bundled_font_is_recorded_and_noticed() -> None:
    """The font files are the ones `LICENSE.md` lists (by SHA-256), it quotes the licence, and
    the notices name them."""
    licence = (FONTS / "LICENSE.md").read_text(encoding="utf-8")
    files = sorted(path.name for path in FONTS.glob("*.ttf"))
    assert files == [
        "DejaVuSans-Bold.ttf",
        "DejaVuSans-BoldOblique.ttf",
        "DejaVuSans-Oblique.ttf",
        "DejaVuSans.ttf",
    ]
    for name in files:
        digest = hashlib.sha256((FONTS / name).read_bytes()).hexdigest()
        assert f"| `{name}` | `{digest}` |" in licence
    assert "Bitstream Vera Fonts Copyright" in licence and "Arev Fonts Copyright" in licence
    notices = (Path(__file__).resolve().parent.parent / "THIRD_PARTY_NOTICES.md").read_text(
        encoding="utf-8"
    )
    assert all(f"resources/fonts/{name}" in notices for name in files)


def test_bundled_openings_are_credited_from_their_metadata() -> None:
    default = loads(read_bundled_sets()[0])
    openings = [loads(data) for data in read_bundled_openings()]
    puzzles, *credited, pieces = asset_credits([default], [bundled_piece_set()], openings)[:5]
    assert [credit.name for credit in credited] == [
        "Opening: Alien Gambit",
        "Opening: Counter Damiano Defense",
        "Opening: Halloween Gambit",
    ]
    for credit, opening in zip(credited, openings, strict=True):
        assert credit.detail == f"{len(opening.puzzles)} lines"
        assert credit.license == "CC0-1.0" and credit.author is None and credit.sources == ()
    assert puzzles.name.startswith("Puzzles: ") and pieces.name.startswith("Pieces: ")


SMALL_POOL = Path(__file__).resolve().parent / "data" / "endgame_pool" / "small.wpend"


def test_the_rated_puzzle_pool_is_credited_from_its_metadata() -> None:
    from chess_trainer.rated_puzzles import load_pool

    pool = load_pool().puzzle_set
    default = loads(read_bundled_sets()[0])
    credit = asset_credits([default], [], puzzle_pool=pool)[1]
    assert credit.name == "Rated puzzle pool"
    assert credit.detail == f"{len(pool.puzzles):,} puzzles"
    assert credit.license == "CC0-1.0" and credit.author == "lichess.org puzzle database"
    assert credit.sources == ("https://database.lichess.org/#puzzles",)


def test_the_pure_endgames_positions_are_credited_from_their_source() -> None:
    from chess_trainer.pure_endgames import load_positions

    positions = load_positions()
    default = loads(read_bundled_sets()[0])
    credit = asset_credits([default], [], pure_endgames=positions)[1]
    assert credit.name == "Pure endgame positions"
    count = sum(len(card.positions) for card in positions.cards)
    assert credit.detail == f"{count:,} positions from Lichess puzzles and games"
    assert credit.license == "CC0-1.0" and credit.author == "lichess.org"
    assert credit.sources == (
        "https://database.lichess.org/#puzzles",
        "https://database.lichess.org/",
    )


def test_the_endgame_pool_is_credited_from_its_metadata() -> None:
    pool = endgame_pool.read_pool(SMALL_POOL)
    default = loads(read_bundled_sets()[0])
    puzzles, credit, pieces = asset_credits([default], [bundled_piece_set()], pool=pool)[:3]
    assert credit.name == "Rated endgame positions"
    assert credit.detail == f"{len(pool):,} positions from Lichess games"
    assert credit.license == pool.metadata["license"] == "CC0-1.0"
    # the metadata's source is a citation; its URL is what the dialog links
    assert "https://database.lichess.org/" in pool.metadata["source"]
    assert credit.sources == ("https://database.lichess.org/",)
    assert puzzles.name.startswith("Puzzles: ") and pieces.name.startswith("Pieces: ")


def _pool(metadata: dict[str, str]) -> endgame_pool.Pool:
    data = endgame_pool.dumps(metadata, [], band_floor=600, band_width=100, band_count=1)
    return endgame_pool.loads(data)


def test_a_pool_without_licence_or_url_metadata() -> None:
    [bare] = asset_credits([], [], pool=_pool({}))[:1]
    assert bare.license == UNKNOWN_LICENSE and bare.sources == ()
    assert bare.detail == "0 positions from Lichess games"
    [cited] = asset_credits([], [], pool=_pool({"source": "a citation"}))[:1]
    assert cited.sources == ("a citation",)


def test_external_credits_name_the_engines_and_the_tablebases() -> None:
    stockfish, maia, syzygy = external_credits()
    assert [stockfish.name, maia.name] == [engine.name for engine in ENGINES]
    assert stockfish.name == "Stockfish" and stockfish.license == "GPL-3.0-or-later"
    assert maia.name == "Maia-3" and maia.license == "AGPL-3.0-only"
    assert maia.sources == ("https://github.com/CSSLab/maia3",)
    assert syzygy.name == "Syzygy tablebases" and syzygy.license == UNKNOWN_LICENSE
    assert syzygy.sources == ("https://tablebase.lichess.ovh",)
    assert all(credit.detail and credit.author for credit in (stockfish, maia, syzygy))


def test_set_without_licence_metadata() -> None:
    puzzle = Puzzle(
        normalize_board(chesscore.Board()),
        chesscore.Move.from_uci("e2e4"),
        (chesscore.Move.from_uci("e7e5"),),
    )
    pset = PuzzleSet(uuid.uuid4(), "Bare", ("All",), (Section("All", 0, 1),), (puzzle,))
    [puzzles, _sounds, _chime, _icon, _eco, _font] = asset_credits([pset], [])
    assert puzzles.license == UNKNOWN_LICENSE
    assert puzzles.author is None and puzzles.sources == ()


def test_library_credits_have_versions_and_licences() -> None:
    credits = library_credits()
    assert [c.name for c in credits] == [lib.name for lib in LIBRARIES] + [
        crate.name for crate in CRATES
    ] + [code.name for code in VENDORED]
    python, *rest = credits
    assert python.detail == platform.python_version()
    platformdirs_credit = next(c for c in credits if c.name == "platformdirs")
    assert platformdirs_credit.detail == platformdirs.__version__
    assert platformdirs_credit.license == "MIT"
    assert all(c.license and c.sources for c in rest)
    # the native module's crates show the versions it was built from
    crate_credits = credits[len(LIBRARIES) : len(LIBRARIES) + len(CRATES)]
    assert [c.detail for c in crate_credits] == [crate.version for crate in CRATES]
    pyo3 = next(c for c in crate_credits if c.name == "PyO3")
    assert pyo3.license == "MIT OR Apache-2.0"


ROOT = Path(__file__).resolve().parent.parent
BUILD_PINS = ROOT / "packaging" / "requirements-build.txt"
NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"
CARGO_LOCK = ROOT / "rust" / "Cargo.lock"
TOOLCHAIN = ROOT / "rust-toolchain.toml"

LEFT_OUT = {
    # the build tools (packaging/build.py), not part of the app
    "nuitka",
    "patchelf",
    # bundled as part of Qt for Python, credited in its row
    "shiboken6",
    # cffi needs it only to compile modules; miniaudio's is compiled, and builds leave it out
    "pycparser",
}
"""Packages pinned for the build (SPEC §11) that the About dialog does not list, with why."""


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _pinned() -> set[str]:
    lines = BUILD_PINS.read_text(encoding="utf-8").splitlines()
    return {_normalized(line.split("==")[0]) for line in lines if line[:1].isalnum()}


def test_libraries_are_the_pinned_runtime_packages() -> None:
    """A regenerated pin file that adds or drops a package fails here until `LIBRARIES` (and
    with it the build's metadata and the notices) or `LEFT_OUT` says what happens to it."""
    pinned = _pinned()
    listed = {_normalized(lib.distribution) for lib in LIBRARIES if lib.distribution is not None}
    assert sorted(listed - pinned) == [], "listed in LIBRARIES but no longer pinned"
    assert sorted(pinned - listed - LEFT_OUT) == [], "pinned but neither listed nor LEFT_OUT"
    assert sorted(LEFT_OUT - pinned) == [], "LEFT_OUT but no longer pinned"
    assert not listed & LEFT_OUT


def test_library_distributions_are_spelled_as_their_metadata() -> None:
    """A Nuitka build finds the metadata it includes by the distribution's name ignoring case
    only (`PySide6-Essentials` is not `PySide6_Essentials`), so each entry of `LIBRARIES` names
    its distribution as the installed metadata does, or the About dialog shows no version."""
    for library in LIBRARIES:
        if library.distribution is not None:
            spelled = metadata.distribution(library.distribution).metadata["Name"]
            assert library.distribution.lower() == spelled.lower(), library.name


def test_notices_list_the_same_libraries() -> None:
    """The library table of THIRD_PARTY_NOTICES.md has one row per entry of `LIBRARIES`,
    found by its source URL, with the same licence."""
    text = NOTICES.read_text(encoding="utf-8")
    table = text[text.index("| Library | Licence | Source |") :].split("\n\n")[0]
    rows = {row.split("|")[3].strip(): row for row in table.splitlines()[2:]}
    assert sorted(rows) == sorted(lib.source for lib in LIBRARIES)
    for lib in LIBRARIES:
        assert lib.license in rows[lib.source], lib.name


LICENCE_TEXTS = ROOT / "packaging" / "licenses"


def test_the_licence_texts_are_the_noticed_ones() -> None:
    """The GPL-3.0 and LGPL-3.0 texts every build ships (`packaging/licenses/`, SPEC §11) are
    the files whose SHA-256 the notices record."""
    text = NOTICES.read_text(encoding="utf-8")
    section = text[text.index("## Licence texts in packaged builds") :].split("\n## ")[0]
    listed = dict(re.findall(r"^\| `([^`]+)` \| `([0-9a-f]{64})` \|$", section, re.MULTILINE))
    assert sorted(listed) == ["GPL-3.0.txt", "LGPL-3.0.txt"]
    assert sorted(path.name for path in LICENCE_TEXTS.iterdir()) == sorted(listed)
    for name, digest in listed.items():
        assert hashlib.sha256((LICENCE_TEXTS / name).read_bytes()).hexdigest() == digest, name


def test_the_notices_credit_nuitkas_runtime_at_the_pinned_version() -> None:
    """Nuitka's runtime library is compiled into every executable: the notices name it with
    its exception, at the Nuitka version the build pins."""
    text = NOTICES.read_text(encoding="utf-8")
    [row] = [line for line in text.splitlines() if line.startswith("| Nuitka runtime library |")]
    _, version, licence, _ = (cell.strip() for cell in row.strip("|").split("|"))
    pins = BUILD_PINS.read_text(encoding="utf-8").splitlines()
    assert f"nuitka=={version}" in pins
    assert licence == "AGPL-3.0-or-later WITH Nuitka-Runtime-Library-Exception-1.0"
    assert "licenses/nuitka/LICENSE-RUNTIME.txt" in text


def test_the_apps_own_licence_is_declared_everywhere() -> None:
    """The app is GPL-3.0-or-later (SPEC §9.3): `LICENSE` is the GPL-3.0 text the builds ship,
    and pyproject.toml, rust/Cargo.toml and the notices name the same licence and copyright."""
    assert (ROOT / "LICENSE").read_bytes() == (LICENCE_TEXTS / "GPL-3.0.txt").read_bytes()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license"] == LICENSE and project["license-files"] == ["LICENSE"]
    cargo = tomllib.loads((ROOT / "rust" / "Cargo.toml").read_text(encoding="utf-8"))
    assert cargo["workspace"]["package"]["license"] == LICENSE
    for crate in ("core", "py"):
        manifest = (ROOT / "rust" / crate / "Cargo.toml").read_text(encoding="utf-8")
        assert tomllib.loads(manifest)["package"]["license"] == {"workspace": True}, crate
    intro = NOTICES.read_text(encoding="utf-8").split("\n## ")[0]
    assert COPYRIGHT in intro and f"`{LICENSE}`" in intro


def test_the_qt_source_archives_are_the_pinned_version() -> None:
    """The notices link the source of the Qt and PySide6 the builds bundle (LGPL-3.0, SPEC §11):
    every archive is of the version the build pins."""
    pins = BUILD_PINS.read_text(encoding="utf-8").splitlines()
    [version] = [line.split("==")[1] for line in pins if line.startswith("pyside6-essentials==")]
    assert f"shiboken6=={version}" in pins
    text = NOTICES.read_text(encoding="utf-8")
    section = text[text.index("## Source code") :].split("\n## ")[0]
    rows = [line for line in section.splitlines() if line.startswith("| ") and "https://" in line]
    assert len(rows) == 5
    for row in rows:
        _, listed, url = (cell.strip() for cell in row.strip("|").split("|"))
        assert listed == version and url.endswith(f"-everywhere-src-{version}.tar.xz"), row
        assert f"/{version}/" in url or f"PySide6-{version}-src/" in url, row


NATIVE_MODULE_CRATE = "chesscore-py"
"""The crate that builds `chess_trainer._chesscore` (`rust/py`)."""

NOT_LINKED = {
    # PyO3's macros and what they are built from: proc-macro crates, run by the compiler
    "heck",
    "proc-macro2",
    "pyo3-macros",
    "pyo3-macros-backend",
    "quote",
    "syn",
    "unicode-ident",
    # dependencies of PyO3's build scripts, run while compiling
    "pyo3-build-config",
    "target-lexicon",
    # PyO3 uses it only on targets without 64-bit atomics, none of which is shipped
    "portable-atomic",
    # chesscore's build script compiles the vendored Fathom with cc (native DESIGN §8.8)
    "cc",
    "find-msvc-tools",
    "shlex",
    # chesscore's dev-dependencies (its fixture tests and bench only; Cargo.lock does not
    # separate them): ruzstd and serde_json with what they pull in
    "itoa",
    "memchr",
    "ruzstd",
    "serde",
    "serde_core",
    "serde_derive",
    "serde_json",
    "twox-hash",
    "zmij",
}
"""Crates in the native module's locked dependency graph that are not linked into it, with
why (`cargo tree -p chesscore-py -e normal,no-proc-macro --target all` lists the linked ones;
native DESIGN §8.3)."""


def _module_crates() -> set[tuple[str, str]]:
    """`(name, version)` of every locked crate the native module's crate depends on, directly
    or not, whatever the kind of dependency or target; our own crates left out."""
    packages: list[dict[str, Any]] = tomllib.loads(CARGO_LOCK.read_text(encoding="utf-8"))[
        "package"
    ]
    by_name: dict[str, list[dict[str, Any]]] = {}
    for package in packages:
        by_name.setdefault(package["name"], []).append(package)

    def resolve(dependency: str) -> dict[str, Any]:
        # "name", or "name version" (and a source) when several versions are locked
        name, *rest = dependency.split()
        [package] = [p for p in by_name[name] if not rest or p["version"] == rest[0]]
        return package

    [root] = by_name[NATIVE_MODULE_CRATE]
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    pending = [root]
    while pending:
        for dependency in pending.pop().get("dependencies", []):
            found = resolve(dependency)
            key = (found["name"], found["version"])
            if key not in seen:
                seen[key] = found
                pending.append(found)
    return {key for key, package in seen.items() if "source" in package}  # registry crates


def test_crates_are_the_ones_linked_into_the_native_module() -> None:
    """A dependency change in `rust/` that adds or drops a crate fails here until `CRATES`
    (and with it the About dialog and the notices) or `NOT_LINKED` says what happens to it;
    a version bump fails until `CRATES` shows the locked version."""
    locked = _module_crates()
    listed = {(crate.crate, crate.version) for crate in CRATES if crate.crate is not None}
    locked_names = {name for name, _ in locked}
    listed_names = {name for name, _ in listed}
    assert sorted(listed - locked) == [], "listed in CRATES but not locked at that version"
    assert sorted(locked_names - listed_names - NOT_LINKED) == [], "neither listed nor NOT_LINKED"
    assert sorted(NOT_LINKED - locked_names) == [], "NOT_LINKED but no longer locked"
    assert not listed_names & NOT_LINKED
    assert len(listed_names) == len(listed)  # one version of each


def test_the_standard_library_is_the_pinned_toolchains() -> None:
    [std] = [crate for crate in CRATES if crate.crate is None]
    pin = tomllib.loads(TOOLCHAIN.read_text(encoding="utf-8"))["toolchain"]["channel"]
    assert std.version == pin


def test_notices_list_the_same_crates() -> None:
    """The crate table of THIRD_PARTY_NOTICES.md has one row per entry of `CRATES`, by name,
    with the same licence and source."""
    text = NOTICES.read_text(encoding="utf-8")
    table = text[text.index("| Crate | Licence | Source |") :].split("\n\n")[0]
    rows = {row.split("|")[1].strip(): row for row in table.splitlines()[2:]}
    assert list(rows) == [crate.name for crate in CRATES]
    for crate in CRATES:
        assert f"| {crate.license} | {crate.source} |" in rows[crate.name], crate.name


VENDOR_FOLDERS = {"Fathom (Syzygy tablebase probing)": ROOT / "rust" / "core" / "vendor" / "fathom"}
"""Where each entry of `VENDORED` is copied."""


def test_vendored_code_is_recorded_and_noticed() -> None:
    """Each vendored folder holds its licence and a `VENDORED.md` naming the upstream source,
    the commit the About row shows and every file copied with its SHA-256 (so an edit or a file
    added without a record fails here); every copied source file carries the licence; the C
    code table of THIRD_PARTY_NOTICES.md lists the entry and the notices quote the licence's
    copyright lines."""
    notices = NOTICES.read_text(encoding="utf-8")
    table = notices[notices.index("| Code | Licence | Source |") :].split("\n\n")[0]
    rows = {row.split("|")[1].strip(): row for row in table.splitlines()[2:]}
    assert list(rows) == [code.name for code in VENDORED]
    assert sorted(VENDOR_FOLDERS) == sorted(code.name for code in VENDORED)
    for code in VENDORED:
        assert f"| {code.license} | {code.source} |" in rows[code.name], code.name
        folder = VENDOR_FOLDERS[code.name]
        record = (folder / "VENDORED.md").read_text(encoding="utf-8")
        assert code.source in record
        assert re.search(rf"Commit: `{code.version}[0-9a-f]{{33}}`", record), code.name
        listed = dict(re.findall(r"\| `([^`]+)` \| `([0-9a-f]{64})` \|", record))
        copied = {
            path.relative_to(folder).as_posix(): path
            for path in folder.rglob("*")
            if path.is_file() and path.name != "VENDORED.md"
        }
        assert sorted(listed) == sorted(copied), code.name
        for name, path in copied.items():
            assert hashlib.sha256(path.read_bytes()).hexdigest() == listed[name], name
        licence = (folder / "LICENSE").read_text(encoding="utf-8")
        assert licence.startswith("The MIT License") and code.license == "MIT"
        for line in licence.splitlines():
            if line.startswith("Copyright"):
                assert line in notices, line
        for name, path in copied.items():
            if name.endswith((".c", ".h")):
                text = path.read_text(encoding="utf-8")
                assert "Permission is hereby granted, free of charge" in text, name

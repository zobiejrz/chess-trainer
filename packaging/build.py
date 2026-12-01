"""Stand-alone builds with Nuitka (SPEC §11): the app as one folder, the `wpset` CLI as one file.

    .venv/bin/python packaging/build.py            # both
    .venv/bin/python packaging/build.py app        # or: wpset

Run it with the Python of a virtual environment that has the `build` extra installed (README
"Building"): Nuitka compiles what that environment imports. It cannot cross-compile, so each OS
builds its own. Nuitka's work folders go to `build/nuitka/`; the output to `dist/`:

    Linux    dist/chess-trainer/    the app folder: chess-trainer, plus install.sh,
                                    uninstall.sh and chess-trainer.png (packaging/linux)
    Windows  dist\\chess-trainer\\    the app folder: chess-trainer.exe
    macOS    dist/Chess Trainer.app
    all      dist/wpset/            wpset (wpset.exe on Windows), one file

Each output carries the app's own `LICENSE` (GPL-3.0-or-later), `THIRD_PARTY_NOTICES.md` and
`licenses/` at its root (`Contents/MacOS` in the app bundle): the GPL-3.0 and LGPL-3.0 texts,
the Nuitka Runtime Library Exception, Fathom's licence and the bundled libraries' own licence
files; the bundled assets' `LICENSE.md` files are in the app's `chess_trainer/resources/`.
Qt and PySide6 stay shared libraries, and fpdf2 (LGPL-3.0) ships as its plain `.py` files in
the app folder's `fpdf/`, which a user can replace (SPEC §11). Build from a fresh virtual
environment: the script warns about packages the pins do not name, and never bundles a module
that is not the standard library's or a dependency's. It also warns when the build is not a
release build: one whose source is published, from a clean checkout of the version's tag
(GPL-3.0 §6, SPEC §11).
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Collection, Iterator, Mapping, Sequence
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING
from xml.etree import ElementTree

if TYPE_CHECKING:
    from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
PACKAGE = SRC / "chess_trainer"
WORK = ROOT / "build" / "nuitka"
DIST = ROOT / "dist"
ICON = PACKAGE / "resources" / "icons" / "app.png"
NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"
APP_LICENCE = ROOT / "LICENSE"
"""The app's own licence text (GPL-3.0), shipped as `LICENSE` next to the executable."""
PINS = ROOT / "packaging" / "requirements-build.txt"
LICENCES = {
    "GPL-3.0.txt": ROOT / "packaging" / "licenses" / "GPL-3.0.txt",
    "LGPL-3.0.txt": ROOT / "packaging" / "licenses" / "LGPL-3.0.txt",
    "fathom/LICENSE": ROOT / "rust" / "core" / "vendor" / "fathom" / "LICENSE",
}
"""Licence files shipped under `licenses/` besides the libraries' own: the texts the LGPL-3.0 of
Qt, PySide6 and fpdf2 asks to accompany the app (§4(b); checksums in THIRD_PARTY_NOTICES.md),
and the licence of the C code compiled into the native module."""
BUNDLE_ID = "org.chesstrainer.ChessTrainer"  # use your own reverse-DNS id
MACOS_CATEGORY = "public.app-category.board-games"

sys.path.insert(0, str(SRC))
from chess_trainer import (  # noqa: E402  (the source tree's)
    APP_ID,
    APP_NAME,
    COPYRIGHT,
    SOURCE_URL,
    WINDOWS_ICON_SCALE,
    __version__,
)
from chess_trainer.about import LIBRARIES  # noqa: E402
from chess_trainer.updates import parse_version  # noqa: E402


def _numeric_version(version: str) -> str:
    """`version` without its pre-release stage (`0.19.0-beta` → `0.19.0`): Windows' version
    information and the bundle's Info.plist take only numbers (SPEC §11)."""
    parsed = parse_version(version)
    if parsed is None:
        raise SystemExit(f"build.py: __version__ {version!r} is not a version (SPEC §18.1)")
    return ".".join(str(part) for part in parsed.numbers)


LEFT_OUT = (
    "tkinter",
    # zstandard's cffi backend duplicates its C backend (11 MB)
    "zstandard.backend_cffi",
    "zstandard._cffi",
    # Qt's QML modules are unused
    "PySide6.QtQml",
    "PySide6.QtQuick",
)
"""Modules neither build compiles or bundles."""

SOURCE_PACKAGES = {"fpdf": "fpdf2"}
"""Packages the app ships as plain `.py` files instead of compiling them, with their
distributions (whose metadata is copied next to them): fpdf2 is LGPL-3.0, so a user must be
able to replace it with a modified version (SPEC §11)."""

QT_PLUGINS_ADDED = ("platforminputcontexts",) if sys.platform.startswith("linux") else ()
"""Qt plugin families added to Nuitka's default ("sensible") set: input methods (IBus, compose
key), a Linux-only family."""
QT_PLUGINS_LEFT_OUT = ("printsupport", "tls")
"""Families taken out of it, unused: QtPrintSupport's (the app never prints) and QtNetwork's TLS
backends (the network code is urllib, SPEC §13.7)."""
QT_PLUGIN_FILES_LEFT_OUT = ("imageformats/*qpdf*", "platforminputcontexts/*qtvirtualkeyboard*")
"""Plugins of those families that cannot load: their libraries (Qt PDF, Qt Virtual Keyboard)
are not part of PySide6-Essentials."""
QT_LIBRARIES_LEFT_OUT = ("*Qt6Qml*", "*Qt6Quick*")
"""Qt QML and Qt Quick (17 MB), which only the virtual keyboard plugin needs: Nuitka collects a
plugin's libraries before leaving the plugin out."""

BYTECODE_PACKAGES = ("fontTools", "PIL")
"""Third-party packages kept as bytecode inside the executable rather than compiled to C, as
the standard library is: compiled, fontTools and Pillow made the executable 30 MB larger and the
build twice as long, and the report PDF no faster (native DESIGN §10.7)."""

WPSET_LEFT_OUT = ("PySide6", "shiboken6", "miniaudio")
"""The CLI is Qt-free and silent."""


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("targets", nargs="*", choices=["app", "wpset"], default=[])
    parser.add_argument("--jobs", type=int, help="parallel C compiler jobs (Nuitka's default)")
    args = parser.parse_args(argv)
    if unpinned := unpinned_packages():
        print(
            "build.py: warning: this environment has packages the pins do not name: "
            f"{', '.join(unpinned)}; build from a fresh virtual environment (README "
            '"Building"). None of them is bundled.',
            file=sys.stderr,
            flush=True,
        )
    for problem in release_problems():
        print(f"build.py: warning: not a release build: {problem}", file=sys.stderr, flush=True)
    for target in args.targets or ["app", "wpset"]:
        started = time.monotonic()
        output = build_app(args.jobs) if target == "app" else build_wpset(args.jobs)
        print(f"build.py: {output} in {time.monotonic() - started:.0f} s", flush=True)
    return 0


def release_problems() -> list[str]:
    """Why a build made now could not be released as is (SPEC §11): GPL-3.0 §6 asks that its
    exact source be published, which is the repository at `SOURCE_URL` at the version's tag
    (`v<version>` or `<version>`, as §18 reads them). Empty when it can be."""
    problems = []
    if not SOURCE_URL:
        problems.append("chess_trainer.SOURCE_URL is empty, so no published source is named")
    try:
        changes = _git("status", "--porcelain")
        tags = _git("tag", "--points-at", "HEAD").split()
    except OSError, subprocess.CalledProcessError:
        return [*problems, "this is not a git checkout, so its source is no tagged commit"]
    if changes.strip():
        problems.append("the working tree has changes or untracked files that no commit holds")
    if not {f"v{__version__}", __version__} & set(tags):
        problems.append(f"HEAD is not tagged v{__version__}, the version being built")
    return problems


def _git(*arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout


def build_app(jobs: int | None) -> Path:
    """The app folder (the `.app` bundle on macOS) in `dist/`."""
    work = _fresh(WORK / "app")
    with tempfile.TemporaryDirectory() as icons:
        _nuitka(app_options(Path(icons)), work, PACKAGE, jobs)
    # Nuitka names the folder `chess-trainer.dist` (the bundle `Chess Trainer.app`)
    built = work / (f"{APP_NAME}.app" if sys.platform == "darwin" else f"{APP_ID}.dist")
    output = DIST / (built.name if sys.platform == "darwin" else APP_ID)
    _clear(output)
    DIST.mkdir(exist_ok=True)
    shutil.move(built, output)
    complete_app(output, work / "report.xml")
    return output


def app_options(icons: Path) -> list[str]:
    """Nuitka's options for the app; `icons` is a folder for the converted icon."""
    options = [
        "--mode=app-dist",  # standalone, an app bundle on macOS
        f"--output-filename={APP_ID}",
        f"--output-folder-name={APP_NAME if sys.platform == 'darwin' else APP_ID}",
        "--enable-plugins=pyside6",
        *(f"--include-qt-plugins={family}" for family in QT_PLUGINS_ADDED),
        *(f"--noinclude-qt-plugins={family}" for family in QT_PLUGINS_LEFT_OUT),
        *(f"--noinclude-dlls=PySide6/qt-plugins/{name}" for name in QT_PLUGIN_FILES_LEFT_OUT),
        *(f"--noinclude-dlls={name}" for name in QT_LIBRARIES_LEFT_OUT),
        # The app's texts come from its own language files (resources/i18n, SPEC §8.1).
        "--noinclude-qt-translations",
        # Every data file of the package, read with importlib.resources (SPEC §4.1): bundled
        # sets, openings, the endgame pool, the tablebase manifest, piece sets, sounds, fonts,
        # language files and the icon. Stockfish, Maia-3 and the Syzygy tables are never
        # bundled (SPEC §12.5).
        "--include-package-data=chess_trainer",
        "--noinclude-data-files=chess_trainer/*.pyi",
        "--noinclude-data-files=chess_trainer/py.typed",
        "--include-module=chess_trainer._chesscore",
        "--include-module=_cffi_backend",  # miniaudio's compiled cffi module needs it
        *(f"--nofollow-import-to={name}" for name in (*LEFT_OUT, *SOURCE_PACKAGES)),
        *(f"--noinclude-custom-mode={name}:bytecode" for name in BYTECODE_PACKAGES),
        # What the uncompiled packages import is compiled in, so that they find it.
        *(f"--include-module={name}" for name in source_imports(SOURCE_PACKAGES)),
        # The About dialog shows every library's version from its metadata (SPEC §8).
        *(
            f"--include-distribution-metadata={library.distribution}"
            for library in LIBRARIES
            if library.distribution not in (None, *SOURCE_PACKAGES.values())
        ),
        *_icon_options(icons),
    ]
    if sys.platform == "win32":
        options += [
            "--windows-console-mode=disable",
            f"--product-name={APP_NAME}",
            f"--file-description={APP_NAME}",
            f"--product-version={_numeric_version(__version__)}",
            f"--file-version={_numeric_version(__version__)}",
            f"--copyright={COPYRIGHT}",
        ]
    if sys.platform == "darwin":
        options += [
            f"--macos-app-name={APP_NAME}",
            f"--macos-signed-app-name={BUNDLE_ID}",
            f"--macos-app-version={_numeric_version(__version__)}",
            f"--macos-app-category-type={MACOS_CATEGORY}",
        ]
    return options


def complete_app(output: Path, report: Path) -> None:
    """Add what Nuitka does not to the app folder (or bundle) `output`, built with the
    compilation report `report`: fpdf2's sources and metadata, the licences, on Linux the
    install scripts and the icon; set the manifest (Windows) or finish the bundle (macOS)."""
    folder = output / "Contents" / "MacOS" if sys.platform == "darwin" else output
    for package, distribution in SOURCE_PACKAGES.items():
        _copy_sources(package, distribution, folder)
    _copy_licences(folder, report)
    if sys.platform.startswith("linux"):
        # Next to the executable, so a user who unpacks the release can run ./install.sh.
        for script in ("install.sh", "uninstall.sh"):
            shutil.copy(ROOT / "packaging" / "linux" / script, folder / script)
            (folder / script).chmod(0o755)
        shutil.copy(ICON, folder / f"{APP_ID}.png")
    if sys.platform == "win32":
        _set_utf8_code_page(folder / f"{APP_ID}.exe")
    if sys.platform == "darwin":
        _finish_bundle(output)


def build_wpset(jobs: int | None) -> Path:
    """`dist/wpset/` with the one-file CLI and the licence notices."""
    work = _fresh(WORK / "wpset")
    options = [
        "--mode=onefile",
        "--output-filename=wpset",
        "--include-module=chess_trainer._chesscore",
        *(f"--nofollow-import-to={name}" for name in (*LEFT_OUT, *WPSET_LEFT_OUT)),
    ]
    _nuitka(options, work, PACKAGE / "setbuild", jobs)
    name = "wpset.exe" if sys.platform == "win32" else "wpset"
    output = DIST / "wpset"
    _clear(output)  # an older build's one file is there, or this layout's folder
    output.mkdir(parents=True)
    shutil.move(work / name, output / name)
    _copy_licences(output, work / "report.xml")
    return output


def source_imports(packages: Collection[str]) -> list[str]:
    """Every module the sources of `packages` import (at any depth, `TYPE_CHECKING` blocks
    included) that is installed and not left out, outside the packages themselves, and that
    belongs to the standard library or to one of the app's dependencies: an optional import of
    something else (fpdf2 tries NumPy, for one) is left out, with a note when it is installed."""
    found: set[str] = set()
    for package in packages:
        for path in _package_files(package, "*.py"):
            for node in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(node, ast.Import):
                    found.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    found.add(node.module)
                    # `from fontTools import ttLib` imports a module, `from re import sub` not
                    found.update(f"{node.module}.{alias.name}" for alias in node.names)
    inside = (*packages, *LEFT_OUT)
    wanted = {
        name
        for name in found
        if not any(name == other or name.startswith(f"{other}.") for other in inside)
    }
    dependencies = runtime_dependencies()
    owners = metadata.packages_distributions()
    allowed = {name for name in wanted if _from_dependency(name, dependencies, owners)}
    for top in sorted({name.split(".")[0] for name in wanted - allowed}):
        if importlib.util.find_spec(top) is not None:
            print(
                f"build.py: note: {', '.join(packages)} can import {top}, installed here but "
                "no dependency of the app: left out",
                flush=True,
            )
    modules = {_module_file(name) for name in allowed}
    return sorted(name for name in modules if name is not None)


def runtime_dependencies() -> set[str]:
    """The distributions the app needs at run time (normalised names): its own requirements,
    extras left out, and theirs, as installed."""
    found: set[str] = set()
    todo = ["chess-trainer"]
    while todo:
        try:
            requirements = metadata.requires(todo.pop()) or []
        except metadata.PackageNotFoundError:  # another platform's
            continue
        for requirement in requirements:
            name = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement)
            if name is None or "extra ==" in requirement:
                continue
            if (dependency := _normalized(name[0])) not in found:
                found.add(dependency)
                todo.append(dependency)
    return found


def foreign_packages() -> list[str]:
    """Installed top-level packages that only distributions the app does not depend on provide
    (in a fresh build environment Nuitka and pip): never followed, never bundled."""
    dependencies = runtime_dependencies() | {"chess-trainer"}
    return sorted(
        top
        for top, owners in metadata.packages_distributions().items()
        if top.isidentifier()
        and not top.startswith("__")
        and top not in sys.stdlib_module_names
        and not any(_normalized(owner) in dependencies for owner in owners)
    )


def strangers(report: Path) -> list[str]:
    """Top-level modules in a build (Nuitka's compilation `report`) that an installed
    distribution provides which is neither the app nor one of its dependencies."""
    dependencies = runtime_dependencies() | {"chess-trainer"}
    owners = metadata.packages_distributions()
    modules = {node.get("name", "") for node in ElementTree.parse(report).getroot().iter("module")}
    return sorted(
        top
        for top in {name.split(".")[0] for name in modules}
        if (provided := owners.get(top))
        and not any(_normalized(owner) in dependencies for owner in provided)
    )


def unpinned_packages() -> list[str]:
    """Installed distributions the pins (`packaging/requirements-build.txt`) do not name,
    but the app itself and pip: what a fresh build environment does not have."""
    lines = PINS.read_text(encoding="utf-8").splitlines()
    pinned = {_normalized(line.split("==")[0]) for line in lines if line[:1].isalnum()}
    installed = {_normalized(str(dist.metadata["Name"])) for dist in metadata.distributions()}
    return sorted(installed - pinned - {"chess-trainer", "pip"})


def _from_dependency(module: str, dependencies: set[str], owners: Mapping[str, list[str]]) -> bool:
    top = module.split(".")[0]
    if top in sys.stdlib_module_names:
        return True
    return any(_normalized(owner) in dependencies for owner in owners.get(top, []))


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _module_file(name: str) -> str | None:
    """The module `name` loads from a file, by that module's own name (`collections.abc` is
    `_collections_abc`); `None` for one built into the interpreter or not installed."""
    try:
        spec = importlib.util.find_spec(name)
    except ImportError, ValueError:  # a parent that is a module, or not installed
        return None
    if spec is None or spec.origin == "built-in":
        return None
    return spec.name


def _package_files(package: str, pattern: str) -> Iterator[Path]:
    spec = importlib.util.find_spec(package)
    if spec is None or not spec.submodule_search_locations:
        raise SystemExit(f"build.py: package {package} is not installed")
    for location in spec.submodule_search_locations:
        yield from Path(location).rglob(pattern)


def _copy_sources(package: str, distribution: str, folder: Path) -> None:
    """`package`'s files as installed, without bytecode caches, and its distribution's
    metadata folder (`*.dist-info`, which importlib.metadata finds there) into `folder`."""
    spec = importlib.util.find_spec(package)
    assert spec is not None and spec.submodule_search_locations
    [location] = spec.submodule_search_locations
    shutil.copytree(location, folder / package, ignore=shutil.ignore_patterns("__pycache__"))
    files = metadata.distribution(distribution).files or []
    [record] = (file for file in files if file.match("*.dist-info/METADATA"))
    info = Path(str(record.locate())).parent
    shutil.copytree(info, folder / info.name)


def nuitka_runtime_licence() -> Path:
    """The installed Nuitka's `LICENSE-RUNTIME.txt`: the Nuitka Runtime Library Exception, under
    which its runtime, compiled into every executable, may be conveyed on any terms."""
    for file in metadata.distribution("nuitka").files or []:
        if file.name == "LICENSE-RUNTIME.txt":
            return Path(str(file.locate()))
    raise SystemExit("build.py: the installed Nuitka has no LICENSE-RUNTIME.txt")


def _copy_licences(folder: Path, report: Path) -> None:
    """The app's `LICENSE`, `THIRD_PARTY_NOTICES.md`, the `LICENCES`, Nuitka's runtime exception
    and the licence files (`*.dist-info/licenses/`) of every distribution with a module in the
    build (Nuitka's `report`) into `folder`: Nuitka keeps the metadata it includes inside the
    executable, licence files left out."""
    shutil.copy(APP_LICENCE, folder / APP_LICENCE.name)
    shutil.copy(NOTICES, folder / NOTICES.name)
    files = {**LICENCES, "nuitka/LICENSE-RUNTIME.txt": nuitka_runtime_licence()}
    modules = {node.get("name", "") for node in ElementTree.parse(report).getroot().iter("module")}
    owners = metadata.packages_distributions()
    included = {owner for name in modules for owner in owners.get(name.split(".")[0], [])}
    for distribution in sorted(included - {"chess-trainer"}):
        installed = metadata.distribution(distribution)
        for file in installed.files or []:
            folders = file.parts[:2]
            if len(folders) == 2 and folders[0].endswith(".dist-info") and folders[1] == "licenses":
                name = Path(installed.metadata["Name"], *file.parts[2:]).as_posix()
                files[name] = Path(str(file.locate()))
    for name, source in files.items():
        target = folder / "licenses" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, target)


def _with_margin(image: Image.Image, scale: float) -> Image.Image:
    """`image` shrunk to `scale` of its size and centred on a transparent canvas of the same
    size: the Windows icon's margin (`WINDOWS_ICON_SCALE`)."""
    from PIL import Image

    side = max(1, round(image.width * scale)), max(1, round(image.height * scale))
    canvas = Image.new("RGBA", image.size, (0, 0, 0, 0))
    shrunk = image.convert("RGBA").resize(side, Image.Resampling.LANCZOS)
    canvas.paste(shrunk, ((image.width - side[0]) // 2, (image.height - side[1]) // 2))
    return canvas


def _icon_options(folder: Path) -> list[str]:
    """The executable icon: an `.ico` (Windows) or `.icns` (macOS) made from the PNG with
    Pillow; on Linux the app sets its window icon at run time."""
    if sys.platform not in ("win32", "darwin"):
        return []
    from PIL import Image

    with Image.open(ICON) as image:
        if sys.platform == "win32":
            icon = folder / "app.ico"
            padded = _with_margin(image, WINDOWS_ICON_SCALE)
            padded.save(icon, sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
            return [f"--windows-icon-from-ico={icon}"]
        icon = folder / "app.icns"
        image.save(icon)
        return [f"--macos-app-icon={icon}"]


WINDOWS_MANIFEST = """\
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <assemblyIdentity type="win32" name="Mini" version="1.0.0.0"/>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application>
      <supportedOS Id="{e2011457-1546-43c5-a5fe-008deee3d3f0}"/>
      <supportedOS Id="{35138b9a-5d96-4fbd-8e2d-a2440225f93a}"/>
      <supportedOS Id="{4a2f28e3-53b9-4441-ba9c-d69d4a4a6e38}"/>
      <supportedOS Id="{1f676c76-80e1-4239-95bb-83d0f6d0da78}"/>
      <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/>
    </application>
  </compatibility>
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
    <windowsSettings>
      <longPathAware
          xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
      <activeCodePage
          xmlns="http://schemas.microsoft.com/SMI/2019/WindowsSettings">UTF-8</activeCodePage>
    </windowsSettings>
  </application>
  <dependency>
    <dependentAssembly>
      <assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" version="6.0.0.0"
          processorArchitecture="*" publicKeyToken="6595b64144ccf1df" language="*"/>
    </dependentAssembly>
  </dependency>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
      </requestedPrivileges>
    </security>
  </trustInfo>
</assembly>
"""
"""The app's manifest on Windows: Nuitka's own (compatibility, long paths, common controls, no
elevation) plus a UTF-8 active code page (Windows 10 1903 and later), so that the ANSI file API
Fathom opens the Syzygy tables with takes any folder name (native DESIGN §8.8)."""


def _set_utf8_code_page(executable: Path) -> None:
    """Replace the executable's manifest resource with `WINDOWS_MANIFEST`."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    kernel32.BeginUpdateResourceW.argtypes = (wintypes.LPCWSTR, wintypes.BOOL)
    kernel32.BeginUpdateResourceW.restype = wintypes.HANDLE
    kernel32.UpdateResourceW.argtypes = (
        wintypes.HANDLE,
        wintypes.LPVOID,  # RT_MANIFEST, an integer resource
        wintypes.LPVOID,  # its id 1, likewise
        wintypes.WORD,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    kernel32.UpdateResourceW.restype = wintypes.BOOL
    kernel32.EndUpdateResourceW.argtypes = (wintypes.HANDLE, wintypes.BOOL)
    kernel32.EndUpdateResourceW.restype = wintypes.BOOL
    data = WINDOWS_MANIFEST.encode("utf-8")
    handle = kernel32.BeginUpdateResourceW(str(executable), False)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined,unused-ignore]
    rt_manifest, manifest_id, neutral = 24, 1, 0
    if not kernel32.UpdateResourceW(handle, rt_manifest, manifest_id, neutral, data, len(data)):
        error = ctypes.get_last_error()  # type: ignore[attr-defined,unused-ignore]
        kernel32.EndUpdateResourceW(handle, True)
        raise ctypes.WinError(error)  # type: ignore[attr-defined,unused-ignore]
    if not kernel32.EndUpdateResourceW(handle, False):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined,unused-ignore]


def _finish_bundle(bundle: Path) -> None:
    """Nuitka writes the bundle's Info.plist (name, id, version, category, high resolution);
    the app also follows dark mode (SPEC §8) and names its copyright (§9.3). Changing the
    bundle breaks Nuitka's ad-hoc signature, so it is signed again the same way."""
    info = bundle / "Contents" / "Info.plist"
    with info.open("rb") as file:
        plist = plistlib.load(file)
    plist["NSRequiresAquaSystemAppearance"] = False
    plist["NSHumanReadableCopyright"] = COPYRIGHT
    with info.open("wb") as file:
        plistlib.dump(plist, file)
    subprocess.run(
        ["/usr/bin/codesign", "--sign", "-", "--force", "--deep", "-i", BUNDLE_ID, str(bundle)],
        check=True,
    )


def _clear(path: Path) -> None:
    """Remove what is at `path` (a file, a link or a folder), nothing else."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def _fresh(folder: Path) -> Path:
    _clear(folder)
    folder.mkdir(parents=True)
    return folder


def _nuitka(options: list[str], work: Path, package: Path, jobs: int | None) -> None:
    """Compile `package`'s `__main__` as the program (`python -m package`)."""
    command = [
        sys.executable,
        "-m",
        "nuitka",
        "--deployment",
        "--assume-yes-for-downloads",
        f"--output-dir={work}",
        f"--report={work / 'report.xml'}",
        *([f"--jobs={jobs}"] if jobs else []),
        "--python-flag=-m",
        *(f"--nofollow-import-to={name}" for name in foreign_packages()),
        *options,
        str(package),
    ]
    env = dict(os.environ)
    # patchelf (Linux) comes with the build extra, next to this interpreter
    env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), env.get("PATH", "")])
    subprocess.run(command, cwd=ROOT, env=env, check=True)
    if found := strangers(work / "report.xml"):
        raise SystemExit(
            f"build.py: the build holds {', '.join(found)}, which no dependency of the app "
            'provides; build from a fresh virtual environment (README "Building")'
        )


if __name__ == "__main__":
    sys.exit(main())

# PyInstaller spec for the desktop app, for macOS, Windows and Linux (see README "Building").
#
#     .venv/bin/pyinstaller --noconfirm --clean packaging/chess-trainer.spec
#
# Output (one folder, not one file: faster start, and Qt's LGPL libraries stay replaceable):
#   macOS    dist/Chess Trainer.app
#   Windows  dist\chess-trainer\chess-trainer.exe
#   Linux    dist/chess-trainer/chess-trainer, plus install.sh, uninstall.sh and
#            the icon, which add the app to the user's launcher (packaging/linux)
#
# PyInstaller cannot cross-compile: build on each target OS. The icon is the PNG in package
# resources; PyInstaller converts it to .ico / .icns with Pillow (the "build" extra).

import re
import shutil
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"
PACKAGE = SRC / "chess_trainer"
APP_NAME = "Chess Trainer"
EXE_NAME = "chess-trainer"
BUNDLE_ID = "org.chesstrainer.ChessTrainer"  # use your own reverse-DNS id
ICON = PACKAGE / "resources" / "icons" / "app.png"
VERSION = re.search(
    r'__version__ = "([^"]+)"', (PACKAGE / "__init__.py").read_text(encoding="utf-8")
).group(1)

sys.path.insert(0, str(SRC))
from chess_trainer.about import LIBRARIES  # noqa: E402  (the package's own list, from src)

# Bundled sets, openings, the endgame pool (resources/endgames/pool.wpend, SPEC §12.6), the
# tablebase manifest (SPEC §12.13), piece sets, sounds, language files and the icon: every data
# file of the package, read at run time with importlib.resources (SPEC §4.1). Stockfish, Maia-3
# and the Syzygy tables are never bundled (SPEC §12.5).
datas = collect_data_files("chess_trainer", excludes=["**/__pycache__"])
# Distribution metadata of every library the About dialog lists, so it can show their versions.
# The build installs the versions pinned in packaging/requirements-build.txt, which a test checks
# against about.LIBRARIES (SPEC §11), so every one of them is installed: a missing one fails here.
for library in LIBRARIES:
    if library.distribution is not None:
        datas += copy_metadata(library.distribution)

a = Analysis(
    [str(PACKAGE / "__main__.py")],
    pathex=[str(SRC)],
    datas=datas,
    hiddenimports=[
        "_cffi_backend",  # miniaudio's compiled cffi module needs it at run time
        # the native chess core, built from rust/ by the install (SPEC §11); bundled even while
        # no app module imports it yet (native DESIGN §4.1, card 04)
        "chess_trainer._chesscore",
    ],
    # zstandard's cffi backend duplicates its C backend (12 MB); Qt's QML modules are unused.
    excludes=["tkinter", "zstandard._cffi", "PySide6.QtQml", "PySide6.QtQuick"],
    noarchive=False,
)
# The app's texts come from its own language files (resources/i18n, collected above, SPEC §8.1);
# drop Qt's own translations (~7 MB).
TRANSLATIONS = "PySide6/Qt/translations/"
a.datas = [d for d in a.datas if not d[0].replace("\\", "/").startswith(TRANSLATIONS)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=EXE_NAME,
    console=False,  # a windowed app: no terminal on Windows, a .app on macOS
    icon=str(ICON) if sys.platform in ("win32", "darwin") else None,  # Linux: set at run time
    upx=False,
    target_arch=None,  # the Python's own architecture; universal2 needs universal2 wheels
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(exe, a.binaries, a.datas, name=EXE_NAME, upx=False)

if sys.platform.startswith("linux"):
    # Next to the executable, so a user who unpacks the release can run ./install.sh.
    out = Path(DISTPATH) / EXE_NAME
    for script in ("install.sh", "uninstall.sh"):
        shutil.copy(ROOT / "packaging" / "linux" / script, out / script)
        (out / script).chmod(0o755)
    shutil.copy(ICON, out / f"{EXE_NAME}.png")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name=f"{APP_NAME}.app",
        icon=str(ICON),
        bundle_identifier=BUNDLE_ID,
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": APP_NAME,
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,  # follow dark mode (SPEC §8)
            "LSApplicationCategoryType": "public.app-category.board-games",
        },
    )

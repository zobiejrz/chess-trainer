# PyInstaller spec for the `wpset` set-builder command line tool (SPEC §10), so people without
# Python can convert Lichess CSV and PGN files too (see README "Building").
#
#     .venv/bin/pyinstaller --noconfirm --clean packaging/wpset.spec
#
# Output: a single console executable, dist/wpset (dist\wpset.exe on Windows). The tool is
# Qt-free, so Qt is excluded to keep it small.

from pathlib import Path

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"

a = Analysis(
    [str(SRC / "chess_trainer" / "setbuild" / "__main__.py")],
    pathex=[str(SRC)],
    # the native chess core, built from rust/ by the install (SPEC §11); the set codec will
    # use it (native DESIGN §4.1, card 06a)
    hiddenimports=["chess_trainer._chesscore"],
    excludes=["tkinter", "PySide6", "shiboken6", "miniaudio"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="wpset",
    console=True,
    upx=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

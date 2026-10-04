"""The Linux install/uninstall scripts shipped with the app folder (SPEC §11)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from chess_puzzle_trainer import APP_ID

SCRIPTS = Path(__file__).resolve().parent.parent / "packaging" / "linux"

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the install scripts are for Linux"
)


def _release_folder(tmp_path: Path) -> Path:
    """A stand-in for the PyInstaller output folder as the spec lays it out."""
    folder = tmp_path / "release" / APP_ID
    (folder / "_internal").mkdir(parents=True)
    exe = folder / APP_ID
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    (folder / f"{APP_ID}.png").write_bytes(b"png")
    for script in ("install.sh", "uninstall.sh"):
        shutil.copy(SCRIPTS / script, folder / script)
    return folder


def _run(script: Path, home: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
    env["HOME"] = str(home)
    return subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True, check=False)


def test_install_copies_the_app_and_adds_a_launcher_entry(tmp_path: Path) -> None:
    home = tmp_path / "my home"  # a space, to check the quoting
    data = home / ".local" / "share" / APP_ID
    data.mkdir(parents=True)
    (data / "trainer.sqlite3").write_bytes(b"history")
    release = _release_folder(tmp_path)

    result = _run(release / "install.sh", home)

    assert result.returncode == 0, result.stderr
    install_dir = home / ".local" / "opt" / APP_ID
    assert os.access(install_dir / APP_ID, os.X_OK)
    assert (install_dir / "uninstall.sh").is_file()
    desktop = home / ".local" / "share" / "applications" / f"{APP_ID}.desktop"
    text = desktop.read_text(encoding="utf-8")
    assert f'Exec="{install_dir / APP_ID}"' in text
    assert f"Icon={install_dir / f'{APP_ID}.png'}" in text
    assert f"StartupWMClass={APP_ID}" in text
    if validator := shutil.which("desktop-file-validate"):
        check = subprocess.run([validator, str(desktop)], capture_output=True, text=True)
        assert check.returncode == 0, check.stdout + check.stderr

    # Reinstalling from the installed copy keeps it; uninstalling keeps the user's data.
    assert _run(install_dir / "install.sh", home).returncode == 0
    assert (install_dir / APP_ID).is_file()
    result = _run(install_dir / "uninstall.sh", home)
    assert result.returncode == 0, result.stderr
    assert not install_dir.exists()
    assert not desktop.exists()
    assert (data / "trainer.sqlite3").read_bytes() == b"history"


def test_install_refuses_to_run_outside_the_release_folder(tmp_path: Path) -> None:
    script = tmp_path / "install.sh"
    shutil.copy(SCRIPTS / "install.sh", script)

    result = _run(script, tmp_path / "home")

    assert result.returncode == 1
    assert "extracted folder" in result.stderr
    assert not (tmp_path / "home" / ".local").exists()

"""Build hook: compiles the native module `chess_trainer._chesscore` (native DESIGN §8.3).

hatchling stays the build backend, so `__version__` stays the app's only version. The hook runs
maturin, which builds a throw-away wheel from `rust/` as `[tool.maturin]` in pyproject.toml
configures it, and takes the compiled module out of that wheel:

- a wheel gets it force-included and a platform tag (`cp314-cp314-<platform>`);
- an editable install gets it copied into `src/chess_trainer/`, where the editable path finds it.

cargo comes from rustup. A shell started from a desktop launcher often lacks `~/.cargo/bin` on
its PATH, so the hook looks there (and in `$CARGO_HOME/bin`) too.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

PACKAGE = "chess_trainer"
MODULE = "_chesscore"
NO_CARGO = (
    "chess-trainer: cargo not found; install Rust with rustup (https://rustup.rs), "
    "see CLAUDE.md (setup)"
)


def cargo_directory() -> Path | None:
    """The directory holding `cargo`: from PATH, else rustup's default locations."""
    found = shutil.which("cargo")
    if found is not None:
        return Path(found).parent
    name = "cargo.exe" if os.name == "nt" else "cargo"
    cargo_home = os.environ.get("CARGO_HOME")
    candidates = [Path(cargo_home) / "bin"] if cargo_home else []
    candidates.append(Path.home() / ".cargo" / "bin")
    return next((path for path in candidates if (path / name).is_file()), None)


def maturin_command() -> str:
    """maturin from the build environment: on PATH there (pip and build put it first), else
    next to this interpreter's scripts (a build without isolation)."""
    found = shutil.which("maturin")
    if found is not None:
        return found
    name = "maturin.exe" if os.name == "nt" else "maturin"
    return str(Path(sysconfig.get_path("scripts")) / name)


def build_module(root: Path, out: Path) -> Path:
    """Compile the module with maturin for this interpreter; returns the extracted file,
    `_chesscore<EXT_SUFFIX>` (e.g. `.cpython-314-x86_64-linux-gnu.so`, `.cp314-win_amd64.pyd`)."""
    cargo = cargo_directory()
    if cargo is None:
        raise SystemExit(NO_CARGO)
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(cargo), env.get("PATH", "")])
    wheels = out / "wheels"
    command = [
        maturin_command(),
        "build",
        "--release",
        "--locked",  # build exactly rust/Cargo.lock, which the About rows are checked against
        "--interpreter",
        sys.executable,
        "--compatibility",
        "off",  # the wheel is thrown away: no manylinux audit
        "--out",
        str(wheels),
    ]
    subprocess.run(command, cwd=root, env=env, check=True)
    [wheel] = wheels.glob("*.whl")
    member = f"{PACKAGE}/{MODULE}{sysconfig.get_config_var('EXT_SUFFIX')}"
    with zipfile.ZipFile(wheel) as archive:
        if member not in archive.namelist():
            raise SystemExit(f"chess-trainer: maturin's wheel has no {member}")
        target = out / Path(member).name
        target.write_bytes(archive.read(member))
    return target


class NativeModuleHook(BuildHookInterface):  # type: ignore[type-arg]
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        root = Path(self.root)
        self._work = Path(tempfile.mkdtemp(prefix="chess-trainer-native-"))
        built = build_module(root, self._work)
        if version == "editable":
            # a new file replacing the old one: a running app keeps its loaded copy intact
            target = root / "src" / PACKAGE / built.name
            partial = target.with_name(f"{target.name}.partial")
            shutil.copyfile(built, partial)
            os.replace(partial, target)
            return
        build_data["force_include"][str(built)] = f"{PACKAGE}/{built.name}"
        build_data["pure_python"] = False
        build_data["infer_tag"] = True

    def finalize(self, version: str, build_data: dict[str, Any], artifact_path: str) -> None:
        shutil.rmtree(self._work, ignore_errors=True)

"""`packaging/build.py`'s own steps, without running Nuitka (SPEC §11): replacing an earlier
output, the licences every build ships, and that nothing but the standard library and the app's
dependencies gets in."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "packaging" / "build.py"


@pytest.fixture(scope="module")
def build() -> ModuleType:
    spec = importlib.util.spec_from_file_location("chess_trainer_build_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _report(path: Path, *modules: str) -> Path:
    """A compilation report naming `modules`, as Nuitka's `--report` writes them."""
    lines = "".join(f'  <module name="{name}" kind="CompiledPythonModule" />\n' for name in modules)
    path.write_text(f"<nuitka-compilation-report>\n{lines}</nuitka-compilation-report>\n")
    return path


def test_an_earlier_output_of_either_kind_is_replaced(build: ModuleType, tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "chess-puzzle-trainer").mkdir(parents=True)  # another output: kept
    (dist / "chess-puzzle-trainer" / "chess-puzzle-trainer").write_bytes(b"old app")
    output = dist / "wpset"
    output.write_bytes(b"a one-file wpset of the PyInstaller builds")
    build._clear(output)
    assert not output.exists()
    (output / "licenses").mkdir(parents=True)  # this layout's folder, from an earlier build
    (output / "wpset").write_bytes(b"an earlier build")
    build._clear(output)
    assert not output.exists()
    build._clear(output)  # nothing there
    output.symlink_to(dist / "chess-puzzle-trainer")  # a link: removed, not followed
    build._clear(output)
    assert not output.exists()
    assert sorted(path.name for path in dist.iterdir()) == ["chess-puzzle-trainer"]
    assert (dist / "chess-puzzle-trainer" / "chess-puzzle-trainer").read_bytes() == b"old app"


def test_every_build_ships_the_licences(
    build: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = tmp_path / "LICENSE-RUNTIME.txt"
    runtime.write_text("Nuitka Runtime Library Exception\n")
    monkeypatch.setattr(build, "nuitka_runtime_licence", lambda: runtime)  # no Nuitka in tests
    report = _report(tmp_path / "report.xml", "chess_trainer.app", "zstandard.backend_c", "json")
    folder = tmp_path / "out"
    folder.mkdir()
    build._copy_licences(folder, report)
    shipped = {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()}
    assert shipped == {
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "licenses/GPL-3.0.txt",
        "licenses/LGPL-3.0.txt",
        "licenses/nuitka/LICENSE-RUNTIME.txt",
        "licenses/fathom/LICENSE",
        "licenses/zstandard/LICENSE",  # the report names a zstandard module, so its licence
    }
    for name in ("GPL-3.0.txt", "LGPL-3.0.txt"):
        assert (folder / "licenses" / name).read_bytes() == (
            ROOT / "packaging" / "licenses" / name
        ).read_bytes()
    assert (folder / "licenses" / "nuitka" / "LICENSE-RUNTIME.txt").read_bytes() == (
        runtime.read_bytes()
    )
    assert (folder / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


def test_a_release_build_has_published_source_at_a_clean_tag(
    build: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GPL-3.0 §6 (SPEC §11): the build warns unless its exact source is published."""
    outputs = {"status": "", "tag": f"v0.9.0\nv{build.__version__}\n"}
    monkeypatch.setattr(build, "_git", lambda command, *_: outputs[command])
    monkeypatch.setattr(build, "SOURCE_URL", "https://example.org/source")
    assert build.release_problems() == []
    outputs["tag"] = build.__version__  # the other tag form of SPEC §18
    assert build.release_problems() == []
    monkeypatch.setattr(build, "SOURCE_URL", "")
    outputs.update(status="?? notes.txt\n", tag="v0.9.0\n")
    problems = build.release_problems()
    assert len(problems) == 3
    assert "SOURCE_URL" in problems[0] and "untracked" in problems[1]
    assert f"v{build.__version__}" in problems[2]


def test_a_build_outside_git_is_not_a_release_build(
    build: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_git(*_: str) -> str:
        raise FileNotFoundError("git")

    monkeypatch.setattr(build, "_git", no_git)
    monkeypatch.setattr(build, "SOURCE_URL", "https://example.org/source")
    assert build.release_problems() == [
        "this is not a git checkout, so its source is no tagged commit"
    ]


def test_fpdf2s_imports_are_the_standard_library_and_dependencies(build: ModuleType) -> None:
    """What the uncompiled fpdf2 can import is built in only where it is the standard
    library's or a dependency's: an optional import such as NumPy, installed in a stale
    environment, never is. `fpdf/sign.py` imports `unittest.mock` whenever fpdf2 is imported,
    so that one is needed."""
    dependencies = build.runtime_dependencies()
    assert {"pyside6-essentials", "fpdf2", "fonttools", "pillow", "zstandard"} <= dependencies
    assert {"numpy", "pytest", "nuitka", "pyinstaller"}.isdisjoint(dependencies)
    modules = build.source_imports(build.SOURCE_PACKAGES)
    tops = {name.split(".")[0] for name in modules}
    assert {"unittest", "fontTools", "PIL"} <= tops
    assert tops - set(sys.stdlib_module_names) == {"fontTools", "PIL"}


def test_a_package_no_dependency_provides_is_never_bundled(
    build: ModuleType, tmp_path: Path
) -> None:
    foreign = build.foreign_packages()
    assert "pytest" in foreign  # installed for the tests, no dependency of the app
    assert {"fontTools", "PIL", "PySide6", "fpdf", "chess_trainer", "json"}.isdisjoint(foreign)
    report = _report(
        tmp_path / "report.xml",
        "chess_trainer.app",
        "fontTools.ttLib",
        "PySide6.QtCore",
        "json",
        "__parents_main__",
        "pytest",
        "_pytest.main",
    )
    assert build.strangers(report) == ["_pytest", "pytest"]


def test_packages_the_pins_do_not_name_are_found(build: ModuleType) -> None:
    unpinned = build.unpinned_packages()
    assert "pytest" in unpinned
    assert {"fpdf2", "pyside6-essentials", "chess-trainer", "pip"}.isdisjoint(unpinned)


def test_the_windows_icon_is_shrunk_onto_a_transparent_margin(build: ModuleType) -> None:
    from PIL import Image

    full = Image.new("RGBA", (100, 100), (30, 90, 200, 255))
    padded = build._with_margin(full, 0.8)
    assert padded.size == (100, 100)
    assert padded.getbbox() == (10, 10, 90, 90)
    assert padded.getpixel((50, 50)) == (30, 90, 200, 255)
    assert padded.getpixel((5, 50))[3] == 0


def test_platform_version_fields_take_only_numbers(build: ModuleType) -> None:
    """Windows' version information and the Info.plist get `__version__` without its
    pre-release stage (§11, §18.1)."""
    assert build._numeric_version("0.19.0") == "0.19.0"
    assert build._numeric_version("0.19.0-beta.2") == "0.19.0"
    with pytest.raises(SystemExit):
        build._numeric_version("nightly")

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

import chess_trainer

CORE_PACKAGES = [
    "chess_trainer.about",
    "chess_trainer.analysis",
    "chess_trainer.audio",
    "chess_trainer.chesscore",
    "chess_trainer.chesscore.engine",
    "chess_trainer.clock",
    "chess_trainer.fileio",
    "chess_trainer.updates",
    "chess_trainer.endgames",
    "chess_trainer.rated_puzzles",
    "chess_trainer.mistakes",
    "chess_trainer.pure_endgames",
    "chess_trainer.engines",
    "chess_trainer.engines.maia",
    "chess_trainer.engines.status",
    "chess_trainer.engines.stockfish",
    "chess_trainer.openings",
    "chess_trainer.i18n",
    "chess_trainer.savefile",
    "chess_trainer.setfile",
    "chess_trainer.storage",
    "chess_trainer.scheduling",
    "chess_trainer.solving",
    "chess_trainer.settings",
    "chess_trainer.pieceset",
    "chess_trainer.player_eval",
    "chess_trainer.player_eval.models",
    "chess_trainer.player_eval.report_schema",
    "chess_trainer.player_eval.storage",
    "chess_trainer.player_eval.cache.game_store",
    "chess_trainer.player_eval.cache.analysis_store",
    "chess_trainer.player_eval.http",
    "chess_trainer.player_eval.adapters",
    "chess_trainer.player_eval.stats",
    "chess_trainer.player_eval.engine_pass",
    "chess_trainer.player_eval.missed_tactics",
    "chess_trainer.player_eval.jobs.report_job",
    "chess_trainer.player_eval.svg_charts",
    "chess_trainer.stats",
    "chess_trainer.tablebase",
    "chess_trainer.setbuild",
    "chess_trainer.setbuild.cli",
    "chess_trainer.setbuild.curate",
]


def test_version() -> None:
    assert chess_trainer.__version__


@pytest.mark.parametrize("module", CORE_PACKAGES)
def test_core_does_not_import_qt(module: str) -> None:
    # Fresh interpreter so other tests' imports can't mask a violation.
    code = f"import sys, {module}; sys.exit('PySide6' in sys.modules)"
    result = subprocess.run([sys.executable, "-c", code], check=False)
    assert result.returncode == 0, f"{module} imports PySide6 (core must stay Qt-free)"


NETWORK_MODULES = {"urllib.request", "http.client", "socket", "ssl", "requests", "httpx"}


NETWORK_MODULE_OWNERS = {"tablebase/store.py", "player_eval/http.py", "updates.py"}
"""The app modules that may touch the network: the user-started tablebase download (§12.10),
the player-evaluation HTTP client (§13.7), which every adapter goes through, and the update
check the user agreed to (§18)."""


def test_only_the_network_owners_import_network_code() -> None:
    """Besides scripts/fetch_tablebases.py, only `NETWORK_MODULE_OWNERS` may touch the network."""
    root = Path(chess_trainer.__file__).parent
    offenders = []
    owners_seen = set()
    for path in root.rglob("*.py"):
        relative = path.relative_to(root).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
            else:
                continue
            if names & NETWORK_MODULES:
                if relative in NETWORK_MODULE_OWNERS:
                    owners_seen.add(relative)
                else:
                    offenders.append(f"{relative}: {sorted(names & NETWORK_MODULES)}")
    assert not offenders
    assert owners_seen == NETWORK_MODULE_OWNERS  # the exception is still needed


def test_player_eval_reaches_the_network_only_through_its_client() -> None:
    """No player-evaluation module but `player_eval/http.py` imports anything HTTP-capable,
    not even `urllib.parse` (DESIGN §15, SPEC §13.7)."""
    root = Path(chess_trainer.__file__).parent
    offenders = []
    for path in [
        *(root / "player_eval").rglob("*.py"),
        *(root / "ui" / "player_eval").rglob("*.py"),
    ]:
        if path.relative_to(root).as_posix() == "player_eval/http.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            else:
                continue
            offenders += [
                f"{path.relative_to(root).as_posix()}: {name}"
                for name in names
                if name.split(".")[0] in {"urllib", "http", "requests", "httpx", "socket", "ssl"}
            ]
    assert not offenders


def test_the_ui_reaches_the_network_only_through_the_store() -> None:
    root = Path(chess_trainer.__file__).parent
    users = [
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if "tablebase.store" in p.read_text(encoding="utf-8") and "tablebase/" not in p.as_posix()
    ]
    assert sorted(users) == ["ui/settings_engines.py"]  # only the Engines tab downloads


def test_only_the_update_monitor_runs_update_checks() -> None:
    """The check runs only through `ui/updates.py`, which asks first and is off until the user
    agrees (§18)."""
    root = Path(chess_trainer.__file__).parent
    callers = [
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if re.search(r"\b(check_latest|http_get)\(", p.read_text(encoding="utf-8"))
    ]
    assert sorted(callers) == ["ui/updates.py", "updates.py"]


NATIVE_MODULE = "chess_trainer._chesscore"


def _imports_native_module(node: ast.AST, package: tuple[str, ...]) -> bool:
    """Whether `node` imports `chess_trainer._chesscore`, absolutely or relatively, from a
    module in `package` (its package path, e.g. `("chess_trainer", "ui")`)."""
    if isinstance(node, ast.Import):
        names = [alias.name for alias in node.names]
    elif isinstance(node, ast.ImportFrom):
        base = list(package[: len(package) - node.level + 1]) if node.level else []
        module = ".".join([*base, *([node.module] if node.module else [])])
        names = [module, *(f"{module}.{alias.name}" for alias in node.names)]
    else:
        return False
    return any(name == NATIVE_MODULE or name.startswith(f"{NATIVE_MODULE}.") for name in names)


def test_only_the_facade_imports_the_native_module() -> None:
    """App code, tests and scripts reach the compiled module only through the facade package
    `chess_trainer.chesscore` (native DESIGN §8.2), which turns panics into exceptions."""
    src = Path(chess_trainer.__file__).parent.parent
    root = src.parent
    offenders = []
    for path in sorted(
        [*src.rglob("*.py"), *(root / "tests").rglob("*.py"), *(root / "scripts").rglob("*.py")]
    ):
        relative = path.relative_to(src if path.is_relative_to(src) else root)
        if relative.parts[:2] == ("chess_trainer", "chesscore"):
            continue
        package = relative.parts[:-1]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(_imports_native_module(node, package) for node in ast.walk(tree)):
            offenders.append(relative.as_posix())
    assert not offenders
    # and the check sees the facade's own import
    facade = src / "chess_trainer" / "chesscore" / "__init__.py"
    tree = ast.parse(facade.read_text(encoding="utf-8"))
    assert any(_imports_native_module(n, ("chess_trainer", "chesscore")) for n in ast.walk(tree))


def test_the_native_module_import_check() -> None:
    def imports(code: str, package: tuple[str, ...] = ("chess_trainer", "ui")) -> bool:
        return any(_imports_native_module(n, package) for n in ast.walk(ast.parse(code)))

    assert imports("import chess_trainer._chesscore")
    assert imports("import chess_trainer._chesscore as native")
    assert imports("from chess_trainer import _chesscore")
    assert imports("from chess_trainer._chesscore import build_id")
    assert imports("from .. import _chesscore")
    assert imports("from .._chesscore import build_id")
    assert imports("from . import _chesscore", ("chess_trainer",))
    assert not imports("from chess_trainer import chesscore")
    assert not imports("from chess_trainer.chesscore import build_id")
    assert not imports("from . import _chesscore")  # chess_trainer.ui._chesscore
    assert not imports("import chess_trainer._chesscore_notes")


PYTHON_CHESS = "chess"
"""python-chess's module (GPL-3.0-or-later), which the app's own core replaced (native DESIGN
§2; card 11 removed it)."""

PYTHON_CHESS_EXEMPT = {
    # The user's decision of 2026-11-20 (native DESIGN §2, §13.8): a dev-only worker of the
    # endgame-pool build that runs only inside the user's own Maia-3 Python environment (AGPL,
    # where python-chess is Maia-3's own dependency), never imported by the app or the tests and
    # never shipped. Maia-3's API cannot replace its `import chess` without changing the last bit
    # of about half the move probabilities.
    "scripts/endgame_pool/maia_worker.py",
}
"""The only files that may import python-chess, relative to the repository."""


REMOVED_LIBRARIES = {
    "matplotlib": "Matplotlib, which drew the report charts until the app's own SVG charts",
    "numpy": "NumPy, Matplotlib's dependency, never used by the app's own code",
}
"""Libraries that left with Matplotlib (native DESIGN §6.1; card 15 removed them): no file of
src, tests or scripts imports them, with no exemption."""


def _is_module(name: str, module: str) -> bool:
    """Whether the module name `name` is `module` or one of its submodules (exact names:
    `chess_trainer` is not `chess`, nor `numpyro` `numpy`)."""
    return name == module or name.startswith(f"{module}.")


def _is_python_chess(name: str) -> bool:
    """Whether the module name `name` is python-chess or one of its submodules (exact names:
    `chess_trainer` and `chesscore` are not)."""
    return _is_module(name, PYTHON_CHESS)


def _literal(node: ast.expr | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _imports_python_chess(node: ast.AST) -> bool:
    """Whether `node` imports python-chess: `import chess…`, `from chess… import …` (absolute: a
    relative import names a module of the importing package), or `import_module` / `__import__`
    called with a literal `chess…` name (or a relative name in the package `chess…`)."""
    return _imports_module(node, PYTHON_CHESS)


def _imports_module(node: ast.AST, module: str) -> bool:
    """Whether `node` imports `module` or a submodule, by the rules of `_imports_python_chess`."""
    if isinstance(node, ast.Import):
        return any(_is_module(alias.name, module) for alias in node.names)
    if isinstance(node, ast.ImportFrom):
        return node.level == 0 and node.module is not None and _is_module(node.module, module)
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    if called not in ("import_module", "__import__"):
        return False
    keywords = {keyword.arg: keyword.value for keyword in node.keywords}
    name = _literal(node.args[0] if node.args else keywords.get("name"))
    if name is None:
        return False
    if name.startswith("."):
        package = _literal(node.args[1] if len(node.args) > 1 else keywords.get("package"))
        return package is not None and _is_module(package, module)
    return _is_module(name, module)


def _python_chess_importers() -> set[str]:
    """The files of src, tests and scripts (and the build files) that import python-chess."""
    return _importers(PYTHON_CHESS)


def _importers(module: str) -> set[str]:
    """The files of src, tests and scripts (and the build files) that import `module`."""
    root = Path(chess_trainer.__file__).parent.parent.parent
    paths = [
        *(root / "src").rglob("*.py"),
        *(root / "tests").rglob("*.py"),
        *(root / "scripts").rglob("*.py"),
        *root.glob("*.py"),
        *(root / "packaging").glob("*.py"),
    ]
    return {
        path.relative_to(root).as_posix()
        for path in paths
        if any(
            _imports_module(node, module)
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        )
    }


def test_nothing_imports_python_chess() -> None:
    """No file imports python-chess but the exempt ones (native DESIGN §2), and each exemption
    is still needed: one that outlives its reason fails here."""
    importers = _python_chess_importers()
    assert sorted(importers - PYTHON_CHESS_EXEMPT) == [], "imports python-chess"
    assert sorted(PYTHON_CHESS_EXEMPT - importers) == [], "exempt but no longer imports it"


def test_the_python_chess_import_check() -> None:
    def imports(code: str) -> bool:
        return any(map(_imports_python_chess, ast.walk(ast.parse(code))))

    assert imports("import chess")
    assert imports("import chess as c")
    assert imports("import os, chess.pgn")
    assert imports("import chess.engine as engine")
    assert imports("from chess import Board")
    assert imports("from chess.syzygy import open_tablebase")
    assert imports("def f() -> None:\n    import chess")  # anywhere in the file
    assert imports("try:\n    import chess\nexcept ImportError:\n    pass")
    assert imports("import importlib\nimportlib.import_module('chess')")
    assert imports("from importlib import import_module\nimport_module('chess.pgn')")
    assert imports("import_module(name='chess')")
    assert imports("import_module('.engine', 'chess')")
    assert imports("import_module('.engine', package='chess')")
    assert imports("__import__('chess')")
    assert imports("builtins.__import__('chess.svg')")
    assert not imports("import chess_trainer")
    assert not imports("import chesscore")
    assert not imports("from chess_trainer import chesscore")
    assert not imports("from chess_trainer.chesscore import engine")
    assert not imports("import chessboard, chess_utils")
    assert not imports("from . import chess")  # a module of the importing package
    assert not imports("from .chess import Board")
    assert not imports("importlib.import_module('chess_trainer.chesscore')")
    assert not imports("importlib.import_module('.chess', 'chess_trainer')")
    assert not imports("importlib.import_module(name)")  # not a literal
    assert not imports("text = 'import chess'")


@pytest.mark.parametrize("module", sorted(REMOVED_LIBRARIES))
def test_nothing_imports_the_libraries_that_left_with_matplotlib(module: str) -> None:
    assert sorted(_importers(module)) == [], f"imports {REMOVED_LIBRARIES[module]}"


def test_the_removed_library_import_check() -> None:
    def imports(code: str, module: str) -> bool:
        return any(_imports_module(node, module) for node in ast.walk(ast.parse(code)))

    assert imports("import matplotlib", "matplotlib")
    assert imports("import matplotlib.pyplot as plt", "matplotlib")
    assert imports("from matplotlib.figure import Figure", "matplotlib")
    assert imports("def f() -> None:\n    import matplotlib", "matplotlib")
    assert imports("importlib.import_module('matplotlib.backends.backend_agg')", "matplotlib")
    assert imports("import numpy as np", "numpy")
    assert imports("from numpy import ndarray", "numpy")
    assert imports("__import__('numpy.linalg')", "numpy")
    assert not imports("import matplotlib_inline", "matplotlib")
    assert not imports("import numpyro", "numpy")
    assert not imports("from . import numpy", "numpy")
    assert not imports("text = 'import numpy'", "numpy")
    assert not imports("import numpy", "matplotlib")


BUILD_TIME_MODULES = (
    "scripts",
    "endgames.generator",
    "endgames.predicates",
    "endgames.template",
)
"""The endgame position pipeline (§12.9): generator, predicates and templates are build-time."""


def test_the_app_never_imports_the_endgame_pipeline() -> None:
    root = Path(chess_trainer.__file__).parent
    offenders = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            offenders += [
                f"{path.relative_to(root).as_posix()}: {name}"
                for name in names
                if name.split(".")[0] == "scripts" or name.endswith(BUILD_TIME_MODULES[1:])
            ]
    assert not offenders
    assert not list(root.rglob("templates.json"))  # the catalog's encoding is not shipped
    # and at run time: the whole app, endgame page included, loads none of it
    code = (
        "import sys, chess_trainer.app, chess_trainer.ui.endgame_view; "
        "sys.exit(any(m == 'scripts' or m.startswith('scripts.') for m in sys.modules))"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


STARTUP_FREE = ("fpdf", "fontTools", "miniaudio")
"""Loaded only where they are used (chart text, PDFs, the sound player's thread), not at
startup."""
STARTUP_FREE_MODULES = ("chess_trainer.player_eval.svg_charts",)
"""The app's own modules loaded only where they are used: the SVG charts (and with them the
fonts) in the report view's drawing thread."""


def test_startup_imports_no_charting_pdf_or_audio_library() -> None:
    code = (
        "import sys, chess_trainer.app; "
        f"print(sorted({{m.split('.')[0] for m in sys.modules}} & set({STARTUP_FREE!r})), "
        f"sorted(m for m in sys.modules if m.startswith({STARTUP_FREE_MODULES!r})))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    )
    assert result.stdout.strip() == "[] []"

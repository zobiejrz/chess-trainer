import ast
import subprocess
import sys
from pathlib import Path

import pytest

import chess_trainer

CORE_PACKAGES = [
    "chess_trainer.about",
    "chess_trainer.analysis",
    "chess_trainer.audio",
    "chess_trainer.clock",
    "chess_trainer.endgames",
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
    "chess_trainer.player_eval.charts",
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


NETWORK_MODULE_OWNERS = {"tablebase/store.py", "player_eval/http.py"}
"""The app modules that may touch the network: the user-started tablebase download (§12.10)
and the player-evaluation HTTP client (§13.7), which every adapter goes through."""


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


STARTUP_FREE = ("matplotlib", "fpdf", "fontTools", "miniaudio", "numpy")
"""Loaded only where they are used (charts, PDFs, the sound player's thread), not at startup."""


def test_startup_imports_no_charting_pdf_or_audio_library() -> None:
    code = (
        "import sys, chess_trainer.app; "
        f"print(sorted({{m.split('.')[0] for m in sys.modules}} & set({STARTUP_FREE!r})))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    )
    assert result.stdout.strip() == "[]"

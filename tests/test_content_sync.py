"""The endgame files, their templates and the bundled tables stay in step (SPEC §12.9, §12.10).

`select_tablebases --check` is quick (it hashes the bundled files). `generate_endgames --check`
regenerates every endgame file from the dev tablebases, which takes minutes, so it is marked
`slow`: run it with `pytest -m slow`.
"""

import os
from pathlib import Path

import pytest

import generate_endgames
import select_tablebases

DEV_CACHE = Path(__file__).resolve().parent.parent / "data" / "syzygy"


def test_the_bundled_tables_are_what_the_endgame_files_need(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert select_tablebases.main(["--check"]) == 0, capsys.readouterr().err


@pytest.mark.slow
def test_the_endgame_files_are_what_the_templates_generate(
    capsys: pytest.CaptureFixture[str],
) -> None:
    if not DEV_CACHE.is_dir() or not any(DEV_CACHE.glob("*.rtbz")):
        pytest.skip(f"no dev tablebase cache at {DEV_CACHE}: run scripts/fetch_tablebases.py")
    jobs = str(max(1, (os.cpu_count() or 2) - 1))
    assert generate_endgames.main(["--check", "--jobs", jobs]) == 0, capsys.readouterr().err
    # ... and the tables follow from exactly those files.
    assert select_tablebases.main(["--check"]) == 0, capsys.readouterr().err

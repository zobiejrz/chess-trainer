"""Generated content stays in step with its sources.

The tablebase download manifest (SPEC §12.13): `build_tablebase_manifest --check` compares
`resources/tablebases/manifest.json` with `scripts/tablebases.sha256` and the dev cache's sizes.

The rated-endgames pools (SPEC §12.7): `build_endgame_pool --check` reselects a pool from its
committed candidates and offsets (no engines, no game files) and compares the payload.
"""

import pytest

import build_endgame_pool
import build_tablebase_manifest
from endgame_pool.common import PROFILES


def test_the_tablebase_manifest_is_what_the_dev_manifest_lists(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert build_tablebase_manifest.main(["--check"]) == 0, capsys.readouterr().err


def test_the_small_endgame_pool_is_what_its_candidates_select(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert build_endgame_pool.main(["--profile", "small", "--check"]) == 0, capsys.readouterr().err


def test_the_endgame_pool_is_what_its_candidates_select(
    capsys: pytest.CaptureFixture[str],
) -> None:
    main = PROFILES["main"]
    if not main.candidates_file.exists() and not main.pool_file.exists():
        pytest.skip("the full pool is not built yet (DESIGN §19, WP 3b)")
    assert build_endgame_pool.main(["--check"]) == 0, capsys.readouterr().err

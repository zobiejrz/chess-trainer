"""The app's engine call paths send exactly the lines recorded in `tests/engines/transcripts/`
(native DESIGN §5.5 H22, §13.6), against the logging fake engine. Recorded on python-chess's
`chess.engine` (card 10a); card 10b moves the app to its own UCI client and must pass these
unchanged. Rewrite the fixtures only for an intended change
(`scripts/generate_engine_transcripts.py`).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from uci_transcripts import FIXTURES, SCENARIOS, fixture, launcher, record

from chess_trainer.player_eval.engine_pass import EngineConfig


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_the_engine_transcript_is_unchanged(name: str, tmp_path: Path) -> None:
    expected = fixture(name).read_text(encoding="utf-8")
    assert record(name, tmp_path) == expected


def test_every_fixture_has_its_scenario() -> None:
    assert {path.stem for path in FIXTURES.glob("*.txt")} == set(SCENARIOS)


def test_the_launcher_is_what_a_path_only_launch_takes(tmp_path: Path) -> None:
    path = launcher(tmp_path)
    assert EngineConfig(str(path)).engine_path() == str(path)

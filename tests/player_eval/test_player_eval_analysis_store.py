import logging
import sqlite3
from pathlib import Path

import pytest

from chess_puzzle_trainer.player_eval.cache.analysis_store import (
    MATE_SCORE_CP,
    AnalysisStore,
    EngineSetting,
    GameAnalysis,
    PlyAnalysis,
    decode_analysis,
    encode_analysis,
)
from chess_puzzle_trainer.player_eval.models import Platform
from chess_puzzle_trainer.settings import AppPaths

SF = EngineSetting("Stockfish 17", 14, 3)
ANALYSIS = GameAnalysis(
    evals=(20, 35, -MATE_SCORE_CP),
    plies=(
        PlyAnalysis("best", 0.0, ("e2e4", "d2d4", "g1f3")),
        PlyAnalysis("blunder", 0.4375, ("e7e8q", "e7e5")),
    ),
)


def test_put_get_round_trip_on_disk(tmp_path: Path) -> None:
    paths = AppPaths.under(tmp_path)
    store = AnalysisStore.for_paths(paths)
    assert store.get(Platform.LICHESS, "abc", SF) is None
    store.put(Platform.LICHESS, "abc", SF, ANALYSIS)
    store.close()
    reopened = AnalysisStore.for_paths(paths)
    assert (paths.player_eval_cache_dir / "analysis.sqlite3").is_file()
    assert reopened.get(Platform.LICHESS, "abc", SF) == ANALYSIS
    mode = reopened._conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode == "wal"
    reopened.close()


def test_key_includes_platform_engine_depth_and_multipv() -> None:
    store = AnalysisStore(None)
    store.put(Platform.LICHESS, "abc", SF, ANALYSIS)
    for platform, setting in [
        (Platform.CHESS_COM, SF),
        (Platform.LICHESS, EngineSetting("Stockfish 16", 14, 3)),
        (Platform.LICHESS, EngineSetting("Stockfish 17", 18, 3)),
        (Platform.LICHESS, EngineSetting("Stockfish 17", 14, 1)),
    ]:
        assert store.get(platform, "abc", setting) is None
    other = GameAnalysis((0,), ())
    store.put(Platform.LICHESS, "abc", SF, other)  # replaces
    assert store.get(Platform.LICHESS, "abc", SF) == other
    store.put(Platform.LICHESS, "def", SF, ANALYSIS)
    assert store.get_many(Platform.LICHESS, ["def", "zzz", "abc", "def"], SF) == {
        "abc": other,
        "def": ANALYSIS,
    }
    assert store.count() == 2
    store.clear()
    assert store.count() == 0


@pytest.mark.parametrize(
    "build",
    [
        lambda: PlyAnalysis("best", 0.0, ("e2e4", "O-O")),  # SAN, not UCI
        lambda: PlyAnalysis("best", 0.0, ("e2e9",)),
        lambda: PlyAnalysis("best", 1.5, ()),
        lambda: PlyAnalysis("Best!", 0.0, ()),
        lambda: GameAnalysis((MATE_SCORE_CP + 1,), ()),
        lambda: GameAnalysis((0.5,), ()),  # type: ignore[arg-type]
        lambda: EngineSetting("sf", 0, 1),
        lambda: EngineSetting("", 1, 1),
    ],
)
def test_invalid_values_are_refused(build: object) -> None:
    with pytest.raises(ValueError):
        build()  # type: ignore[operator]


def test_encoding_is_deterministic_json() -> None:
    assert encode_analysis(ANALYSIS) == encode_analysis(ANALYSIS)
    assert decode_analysis(encode_analysis(ANALYSIS)) == ANALYSIS
    with pytest.raises(ValueError):
        decode_analysis(b"not zstd")


def test_damaged_row_is_ignored(caplog: pytest.LogCaptureFixture) -> None:
    store = AnalysisStore(None)
    store.put(Platform.LICHESS, "abc", SF, ANALYSIS)
    store._conn.execute("UPDATE analysis SET data = x'00'")
    with caplog.at_level(logging.WARNING):
        assert store.get(Platform.LICHESS, "abc", SF) is None
    assert "damaged" in caplog.text


def test_damaged_database_file_is_replaced(tmp_path: Path) -> None:
    path = tmp_path / "analysis.sqlite3"
    path.write_bytes(b"this is not a database" * 100)
    store = AnalysisStore(path)
    store.put(Platform.LICHESS, "abc", SF, ANALYSIS)
    assert store.get(Platform.LICHESS, "abc", SF) == ANALYSIS
    store.close()


def test_other_schema_version_is_rebuilt(tmp_path: Path) -> None:
    path = tmp_path / "analysis.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE analysis (whatever TEXT)")
    conn.execute("PRAGMA user_version = 99")
    conn.commit()
    conn.close()
    store = AnalysisStore(path)
    store.put(Platform.LICHESS, "abc", SF, ANALYSIS)
    assert store.count() == 1
    store.close()

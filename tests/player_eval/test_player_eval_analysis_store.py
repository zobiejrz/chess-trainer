import logging
import sqlite3
from pathlib import Path

import pytest

from chess_trainer.player_eval.cache.analysis_store import (
    MATE_SCORE_CP,
    AnalysisStore,
    EngineSetting,
    GameAnalysis,
    PlyAnalysis,
    decode_analysis,
    encode_analysis,
)
from chess_trainer.player_eval.models import Platform
from chess_trainer.settings import AppPaths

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


# --- positions ----------------------------------------------------------------------------------

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -"
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq -"


def test_positions_round_trip_keyed_by_engine_and_depth() -> None:
    store = AnalysisStore(None)
    store.put_positions("Stockfish 19", 20, {START: (25, "e2e4"), AFTER_E4: (-MATE_SCORE_CP, None)})
    assert store.get_positions("Stockfish 19", 20, [START, AFTER_E4, "unknown", START]) == {
        START: (25, "e2e4"),
        AFTER_E4: (-MATE_SCORE_CP, None),
    }
    assert store.get_positions("Stockfish 19", 22, [START]) == {}
    assert store.get_positions("Stockfish 18", 20, [START]) == {}
    store.put_positions("Stockfish 19", 20, {START: (30, "d2d4")})  # replaces
    assert store.get_positions("Stockfish 19", 20, [START]) == {START: (30, "d2d4")}
    store.put(Platform.LICHESS, "abc", SF, ANALYSIS)
    store.clear()
    assert store.get_positions("Stockfish 19", 20, [START]) == {} and store.count() == 0


def test_many_positions_are_looked_up_in_chunks() -> None:
    store = AnalysisStore(None)
    keys = {f"position {n}": (n, None) for n in range(1_200)}
    store.put_positions("sf", 14, keys)
    assert store.get_positions("sf", 14, list(keys)) == keys


@pytest.mark.parametrize(
    "position",
    [("", (0, None)), (START, (MATE_SCORE_CP + 1, None)), (START, (0, "O-O"))],
)
def test_invalid_positions_are_refused(position: tuple[str, tuple[int, str | None]]) -> None:
    key, value = position
    with pytest.raises(ValueError):
        AnalysisStore(None).put_positions("sf", 14, {key: value})
    with pytest.raises(ValueError):
        AnalysisStore(None).put_positions("sf", 0, {START: (0, None)})


def test_damaged_position_row_is_ignored(caplog: pytest.LogCaptureFixture) -> None:
    store = AnalysisStore(None)
    store.put_positions("sf", 14, {START: (25, "e2e4"), AFTER_E4: (10, "e7e5")})
    store._conn.execute("UPDATE positions SET best = 'nonsense' WHERE position = ?", (START,))
    with caplog.at_level(logging.WARNING):
        assert store.get_positions("sf", 14, [START, AFTER_E4]) == {AFTER_E4: (10, "e7e5")}
    assert "damaged" in caplog.text


def test_a_version_1_cache_keeps_its_analyses(tmp_path: Path) -> None:
    path = tmp_path / "analysis.sqlite3"
    store = AnalysisStore(path)
    store.put(Platform.LICHESS, "abc", SF, ANALYSIS)
    store._conn.execute("DROP TABLE positions")
    store._conn.execute("PRAGMA user_version = 1")
    store._conn.commit()
    store.close()
    reopened = AnalysisStore(path)
    assert reopened.get(Platform.LICHESS, "abc", SF) == ANALYSIS
    reopened.put_positions("sf", 14, {START: (25, None)})
    assert reopened.get_positions("sf", 14, [START]) == {START: (25, None)}
    assert reopened._conn.execute("PRAGMA user_version").fetchone()[0] == 2
    reopened.close()

"""Missed tactics: from a report to its puzzles, engines in parallel. SPEC.md §13.16.

Blocks, for a worker thread. Candidates come from the caches (`candidates`); each is then
searched by one of a pool of one-thread engines (`lines`), as many as the engine settings
allow (§13.10), one candidate at a time each. Progress is reported from the calling thread;
cancellation is checked between searches; every engine is closed on every exit.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import chess.engine

from chess_trainer.engines import process
from chess_trainer.player_eval.cache.analysis_store import AnalysisStore
from chess_trainer.player_eval.cache.game_store import GameStore
from chess_trainer.player_eval.engine_pass import EngineConfig, EngineError
from chess_trainer.player_eval.http import FetchCancelled
from chess_trainer.player_eval.missed_tactics.candidates import (
    AnalysedGame,
    Candidate,
    candidate_order,
    find_candidates,
    load_analysed_games,
)
from chess_trainer.player_eval.missed_tactics.lines import (
    HASH_MB,
    ExtractedPuzzle,
    PuzzleEngine,
    Searcher,
    extract_puzzle,
)
from chess_trainer.player_eval.report_schema import ReportJson

_log = logging.getLogger(__name__)

MAX_PUZZLES_PER_GAME = 3
"""The most puzzles one game gives (its earliest)."""

PuzzleEngineFactory = Callable[[str], PuzzleEngine]


def popen_puzzle_engine(path: str) -> PuzzleEngine:
    engine: PuzzleEngine = process.popen_uci(path)
    return engine


class Unavailable(StrEnum):
    """Why puzzles cannot be made from a report."""

    NO_ENGINE_ANALYSIS = "no_engine_analysis"
    """The report was made without engine analysis."""
    NO_ENGINE = "no_engine"
    """Stockfish is not found (settings, else `PATH`)."""
    NO_ANALYSED_GAMES = "no_analysed_games"
    """None of the report's games is still cached with its analysis."""


class PuzzlesUnavailable(Exception):
    def __init__(self, reason: Unavailable) -> None:
        super().__init__(reason.value)
        self.reason = reason


def unavailable_reason(report: ReportJson, config: EngineConfig) -> Unavailable | None:
    """Why the report cannot give puzzles, as far as is known without reading the caches:
    no engine analysis, or no engine."""
    if report["meta"]["engine"] is None:
        return Unavailable.NO_ENGINE_ANALYSIS
    if config.engine_path() is None:
        return Unavailable.NO_ENGINE
    return None


@dataclass(frozen=True, slots=True)
class PuzzleProgress:
    checked: int
    """Candidates searched so far."""
    total: int
    """Candidates in all."""
    found: int
    """Puzzles so far (after the per-game cap)."""


@dataclass(frozen=True, slots=True)
class GeneratedPuzzles:
    """What a report gave; saving it (`build.save_puzzle_set`) runs no engine."""

    puzzles: tuple[ExtractedPuzzle, ...]
    """Chronological: the game's end time (then id), then the ply."""
    games: int
    """The analysed games the puzzles were looked for in."""
    candidates: int


def generate_from_report(
    report: ReportJson,
    games: GameStore,
    analyses: AnalysisStore,
    config: EngineConfig,
    *,
    cancel: threading.Event | None = None,
    progress: Callable[[PuzzleProgress], None] | None = None,
    engine_factory: PuzzleEngineFactory = popen_puzzle_engine,
) -> GeneratedPuzzles:
    """Check the preconditions, load the report's analysed games and `generate_puzzles`.
    Raises `PuzzlesUnavailable`, `EngineError` or `FetchCancelled`."""
    reason = unavailable_reason(report, config)
    if reason is not None:
        raise PuzzlesUnavailable(reason)
    analysed = load_analysed_games(report, games, analyses)
    if not analysed:
        raise PuzzlesUnavailable(Unavailable.NO_ANALYSED_GAMES)
    engine = report["meta"]["engine"]
    assert engine is not None
    return generate_puzzles(
        analysed,
        config,
        depth=engine["depth"],
        cancel=cancel,
        progress=progress,
        engine_factory=engine_factory,
    )


def generate_puzzles(
    analysed: Sequence[AnalysedGame],
    config: EngineConfig,
    *,
    depth: int,
    cancel: threading.Event | None = None,
    progress: Callable[[PuzzleProgress], None] | None = None,
    engine_factory: PuzzleEngineFactory = popen_puzzle_engine,
) -> GeneratedPuzzles:
    """The puzzles of `analysed` (oldest first), searched to `depth` on up to
    `config.workers` engines (`config.path`). Raises `EngineError` or `FetchCancelled`."""
    cancel = cancel or threading.Event()
    candidates = sorted(find_candidates(analysed), key=candidate_order)
    total = len(candidates)
    results: dict[int, ExtractedPuzzle] = {}
    per_game: Counter[tuple[str, str]] = Counter()
    checked = 0

    def report() -> None:
        if progress is not None:
            found = sum(min(n, MAX_PUZZLES_PER_GAME) for n in per_game.values())
            progress(PuzzleProgress(checked, total, found))

    report()
    if cancel.is_set():
        raise FetchCancelled
    if candidates:
        path = config.engine_path()
        if path is None:
            raise EngineError(f"no engine found ({config.path or 'stockfish'})")
        work: queue.Queue[tuple[int, Candidate]] = queue.Queue()
        for item in enumerate(candidates):
            work.put(item)
        events: queue.Queue[tuple[str, Any]] = queue.Queue()
        stop = threading.Event()
        engines: list[PuzzleEngine] = []
        threads: list[threading.Thread] = []
        failure: BaseException | None = None

        def worker(engine: PuzzleEngine) -> None:
            searcher = Searcher(engine, depth, stop)
            try:
                while not stop.is_set():
                    try:
                        index, candidate = work.get_nowait()
                    except queue.Empty:
                        return
                    events.put(("done", (index, extract_puzzle(searcher, candidate))))
            except FetchCancelled:
                pass
            except Exception as exc:
                events.put(("error", exc))
            finally:
                events.put(("exit", None))

        try:
            for _ in range(min(config.workers, total)):
                engines.append(start_puzzle_engine(engine_factory, path))
            threads = [threading.Thread(target=worker, args=(e,), daemon=True) for e in engines]
            for thread in threads:
                thread.start()
            running = len(threads)
            while running:
                if cancel.is_set():
                    stop.set()
                try:
                    kind, value = events.get(timeout=0.1)
                except queue.Empty:
                    continue
                if kind == "done":
                    index, found = value
                    checked += 1
                    if found is not None:
                        results[index] = found
                        per_game[_game_key(found)] += 1
                    report()
                elif kind == "error":
                    failure = failure or value
                    stop.set()
                else:
                    running -= 1
        finally:
            stop.set()
            for thread in threads:
                thread.join()
            for engine in engines:
                close_puzzle_engine(engine)
        if failure is not None:
            raise EngineError(f"the engine failed: {failure}") from failure
        if cancel.is_set():
            raise FetchCancelled
    return GeneratedPuzzles(_capped(results[i] for i in sorted(results)), len(analysed), total)


def _capped(found: Iterable[ExtractedPuzzle]) -> tuple[ExtractedPuzzle, ...]:
    """The first `MAX_PUZZLES_PER_GAME` puzzles of each game (`found` is chronological)."""
    seen: Counter[tuple[str, str]] = Counter()
    out = []
    for item in found:
        key = _game_key(item)
        seen[key] += 1
        if seen[key] <= MAX_PUZZLES_PER_GAME:
            out.append(item)
    return tuple(out)


def _game_key(item: ExtractedPuzzle) -> tuple[str, str]:
    return item.candidate.game.platform.value, item.candidate.game.id


def start_puzzle_engine(factory: PuzzleEngineFactory, path: str) -> PuzzleEngine:
    """A started engine on one thread with a `HASH_MB` hash; `EngineError` if it fails."""
    failures = (OSError, chess.engine.EngineError, chess.engine.EngineTerminatedError)
    try:
        engine = factory(path)
    except failures as exc:
        raise EngineError(f"cannot start {path}: {exc}") from exc
    try:
        engine.configure({"Threads": 1, "Hash": HASH_MB})
    except failures as exc:
        close_puzzle_engine(engine)
        raise EngineError(f"cannot start {path}: {exc}") from exc
    return engine


def close_puzzle_engine(engine: PuzzleEngine) -> None:
    try:
        engine.quit()
    except Exception:  # already dead: nothing left to stop
        _log.debug("engine quit failed", exc_info=True)

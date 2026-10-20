"""Everything the player-evaluation pages need, built once per app. See SPEC.md §13.

One `HttpClient` (one User-Agent source, §13.7) serves validation, profiles and game
downloads. A report job opens its own analysis store (it runs in a worker thread). The puzzle
set library and engine factory are those of a report's **Generate Puzzles** (§13.16).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from chess_trainer.clock import Clock
from chess_trainer.player_eval.adapters import adapter_for
from chess_trainer.player_eval.adapters.base import PlatformAdapter
from chess_trainer.player_eval.cache.analysis_store import AnalysisStore
from chess_trainer.player_eval.cache.game_store import GameStore
from chess_trainer.player_eval.engine_pass import EngineFactory, popen_engine
from chess_trainer.player_eval.http import HttpClient, UserAgentSource
from chess_trainer.player_eval.missed_tactics import PuzzleEngineFactory, popen_puzzle_engine
from chess_trainer.player_eval.models import Platform
from chess_trainer.player_eval.players import Validator, make_validator
from chess_trainer.player_eval.profiles import (
    ProfileCache,
    ProfileFetcher,
    make_profile_fetcher,
)
from chess_trainer.settings import AppPaths, SettingsStore
from chess_trainer.storage.library import SetLibrary


@dataclass
class PlayerEvalServices:
    paths: AppPaths
    settings: SettingsStore
    clock: Clock
    validate: Validator
    profiles: ProfileCache
    fetch_profile: ProfileFetcher
    adapter: Callable[[Platform], PlatformAdapter]
    games: GameStore
    open_analyses: Callable[[], AnalysisStore]
    check_user_agent: Callable[[], object]
    """Builds the User-Agent from the settings (no network); raises `UserAgentError`."""
    engine_factory: EngineFactory = popen_engine
    set_library: SetLibrary | None = None
    """The app's puzzle sets, which a report's puzzles are saved into (none: no Generate)."""
    puzzle_engine_factory: PuzzleEngineFactory = popen_puzzle_engine

    @classmethod
    def for_paths(
        cls,
        paths: AppPaths,
        settings: SettingsStore,
        clock: Clock,
        set_library: SetLibrary | None = None,
    ) -> PlayerEvalServices:
        user_agent = UserAgentSource.for_store(settings)
        client = HttpClient(user_agent)
        return cls(
            paths=paths,
            settings=settings,
            clock=clock,
            validate=make_validator(client),
            profiles=ProfileCache.for_paths(paths),
            fetch_profile=make_profile_fetcher(client),
            adapter=lambda platform: adapter_for(platform, client),
            games=GameStore.for_paths(paths),
            open_analyses=lambda: AnalysisStore.for_paths(paths),
            check_user_agent=user_agent.get,
            set_library=set_library,
        )

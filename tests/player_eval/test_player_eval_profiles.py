import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from chess_puzzle_trainer.clock import Instant, ManualClock
from chess_puzzle_trainer.player_eval.adapters.base import ProfileStats, TimeClassStats
from chess_puzzle_trainer.player_eval.http import FetchContext
from chess_puzzle_trainer.player_eval.models import Account, Platform, TimeClass
from chess_puzzle_trainer.player_eval.players import delete_player_data
from chess_puzzle_trainer.player_eval.profiles import (
    CachedProfile,
    ProfileCache,
    profile_from_json,
    profile_to_json,
)
from chess_puzzle_trainer.settings import AppPaths

ME = Account(Platform.LICHESS, "Me", "me")
STATS = ProfileStats(
    ME,
    real_name="Test Person",
    country="NZ",
    joined_ms=1_600_000_000_000,
    per_class={
        TimeClass.BLITZ: TimeClassStats(1500, 1600, 120, 60, 10, 50),
        TimeClass.BULLET: TimeClassStats(rating=1300, games=0),
    },
)
PROFILE = CachedProfile(STATS, Instant(1_714_730_000_000, 3600))


def test_round_trip(tmp_path: Path) -> None:
    cache = ProfileCache.for_paths(AppPaths.under(tmp_path))
    assert cache.load(ME) is None
    cache.save(PROFILE)
    assert cache.path(ME) == tmp_path / "cache" / "player_eval" / "profiles" / "lichess" / "me.json"
    assert cache.load(ME) == PROFILE
    assert profile_from_json(json.loads(json.dumps(profile_to_json(PROFILE)))) == PROFILE
    cache.delete(ME)
    assert cache.load(ME) is None


@pytest.mark.parametrize(
    "content",
    ["{", "[]", '{"version": 2}', '{"version": 1}', None],
)
def test_damaged_files_are_missing_profiles(tmp_path: Path, content: str | None) -> None:
    cache = ProfileCache(tmp_path)
    path = cache.path(ME)
    path.parent.mkdir(parents=True)
    if content is None:  # another account's profile under this name
        other = CachedProfile(ProfileStats(Account(Platform.LICHESS, "X", "x")), PROFILE.fetched_at)
        path.write_text(json.dumps(profile_to_json(other)), encoding="utf-8")
    else:
        path.write_text(content, encoding="utf-8")
    assert cache.load(ME) is None


def test_bad_field_types_are_refused() -> None:
    data = profile_to_json(PROFILE)
    data["per_class"]["blitz"]["rating"] = "1500"
    with pytest.raises(ValueError):
        profile_from_json(data)


def test_fetch_saves_with_the_clock_time(tmp_path: Path) -> None:
    cache = ProfileCache(tmp_path)
    clock = ManualClock(datetime(2024, 5, 3, 10, tzinfo=UTC))
    profile = cache.fetch(lambda account, ctx: STATS, ME, clock, FetchContext())
    assert profile == CachedProfile(STATS, clock.now()) == cache.load(ME)


def test_deleting_a_players_data_deletes_the_profile(tmp_path: Path) -> None:
    paths = AppPaths.under(tmp_path)
    ProfileCache.for_paths(paths).save(PROFILE)
    delete_player_data(paths, ME)
    assert ProfileCache.for_paths(paths).load(ME) is None

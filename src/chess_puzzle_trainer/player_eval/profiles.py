"""Cached player profiles for the summary page: who, ratings, record per time class. SPEC.md
§13.12.

One JSON file per account under `player_eval_cache_dir/profiles/<platform>/<platform_id>.json`
with the time it was fetched. A disposable cache: an unreadable file is a missing profile.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chess_puzzle_trainer.clock import Clock, Instant
from chess_puzzle_trainer.player_eval.adapters import adapter_for
from chess_puzzle_trainer.player_eval.adapters.base import ProfileStats, TimeClassStats
from chess_puzzle_trainer.player_eval.http import FetchContext, HttpClient
from chess_puzzle_trainer.player_eval.models import Account, Platform, TimeClass
from chess_puzzle_trainer.player_eval.storage import write_text_atomic
from chess_puzzle_trainer.settings import AppPaths

_log = logging.getLogger(__name__)

PROFILE_VERSION = 1
_STAT_FIELDS = ("rating", "best", "games", "wins", "draws", "losses")
_TEXT_FIELDS = ("real_name", "avatar_url", "country")
_TIME_FIELDS = ("joined_ms", "last_online_ms")

ProfileFetcher = Callable[[Account, FetchContext], ProfileStats]


@dataclass(frozen=True, slots=True)
class CachedProfile:
    stats: ProfileStats
    fetched_at: Instant


def make_profile_fetcher(client: HttpClient) -> ProfileFetcher:
    """`get_profile_stats` of the account's platform, through the HTTP client (§13.7)."""

    def fetch(account: Account, ctx: FetchContext) -> ProfileStats:
        return adapter_for(account.platform, client).get_profile_stats(account, ctx)

    return fetch


def profile_to_json(profile: CachedProfile) -> dict[str, Any]:
    stats = profile.stats
    return {
        "version": PROFILE_VERSION,
        "fetched_at_ms": profile.fetched_at.ts_ms,
        "utc_offset_s": profile.fetched_at.utc_offset_s,
        "account": {
            "platform": stats.account.platform.value,
            "username": stats.account.username,
            "platform_id": stats.account.platform_id,
        },
        **{name: getattr(stats, name) for name in (*_TEXT_FIELDS, *_TIME_FIELDS)},
        "per_class": {
            tc.value: {name: getattr(s, name) for name in _STAT_FIELDS}
            for tc, s in sorted(stats.per_class.items())
        },
    }


def _opt(value: object, kind: type) -> Any:
    if value is None or (isinstance(value, kind) and not isinstance(value, bool)):
        return value
    raise ValueError(f"unexpected {value!r}")


def profile_from_json(data: object) -> CachedProfile:
    """`ValueError` (or `KeyError`/`TypeError`) if `data` is not a valid profile document."""
    if not isinstance(data, Mapping) or data.get("version") != PROFILE_VERSION:
        raise ValueError("not a version 1 profile")
    account_data = data["account"]
    account = Account(
        Platform(account_data["platform"]), account_data["username"], account_data["platform_id"]
    )
    per_class = {}
    for name, values in data["per_class"].items():
        per_class[TimeClass(name)] = TimeClassStats(
            **{field: _opt(values[field], int) for field in _STAT_FIELDS}
        )
    stats = ProfileStats(
        account,
        **{name: _opt(data[name], str) for name in _TEXT_FIELDS},
        **{name: _opt(data[name], int) for name in _TIME_FIELDS},
        per_class=per_class,
    )
    fetched_at = Instant(int(data["fetched_at_ms"]), int(data["utc_offset_s"]))
    return CachedProfile(stats, fetched_at)


class ProfileCache:
    def __init__(self, root: Path) -> None:
        self.root = root

    @classmethod
    def for_paths(cls, paths: AppPaths) -> ProfileCache:
        return cls(paths.player_eval_cache_dir / "profiles")

    def path(self, account: Account) -> Path:
        return self.root / account.platform.value / f"{account.platform_id}.json"

    def load(self, account: Account) -> CachedProfile | None:
        path = self.path(account)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as exc:
            _log.warning("cannot read %s (%s)", path, exc)
            return None
        try:
            profile = profile_from_json(json.loads(text))
        except (ValueError, KeyError, TypeError) as exc:
            _log.warning("invalid cached profile %s (%s); ignoring it", path, exc)
            return None
        if profile.stats.account.key != account.key:
            _log.warning("cached profile %s belongs to another account; ignoring it", path)
            return None
        return profile

    def save(self, profile: CachedProfile) -> None:
        text = json.dumps(profile_to_json(profile), indent=1, sort_keys=True)
        write_text_atomic(self.path(profile.stats.account), text + "\n")

    def delete(self, account: Account) -> None:
        self.path(account).unlink(missing_ok=True)

    def fetch(
        self, fetcher: ProfileFetcher, account: Account, clock: Clock, ctx: FetchContext
    ) -> CachedProfile:
        """Fetch the profile through `fetcher`, cache it and return it."""
        stats = fetcher(account, ctx)
        profile = CachedProfile(stats, clock.now())
        self.save(profile)
        return profile

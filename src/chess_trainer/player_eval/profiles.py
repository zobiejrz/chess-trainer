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

from chess_trainer.clock import Clock, Instant
from chess_trainer.player_eval.adapters import adapter_for
from chess_trainer.player_eval.adapters.base import MAX_TIME_MS, ProfileStats, TimeClassStats
from chess_trainer.player_eval.http import FetchContext, HttpClient
from chess_trainer.player_eval.models import Account, Platform, TimeClass
from chess_trainer.player_eval.storage import write_text_atomic
from chess_trainer.settings import AppPaths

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


_MAX_OFFSET_S = 86_400


def _mapping(value: object) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    raise ValueError(f"expected an object, not {value!r}")


def _str(value: object) -> str:
    if isinstance(value, str):
        return value
    raise ValueError(f"expected a string, not {value!r}")


def _int(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise ValueError(f"expected an integer, not {value!r}")


def _opt_str(value: object) -> str | None:
    return None if value is None else _str(value)


def _opt_int(value: object) -> int | None:
    return None if value is None else _int(value)


def _opt_time_ms(value: object) -> int | None:
    time_ms = _opt_int(value)
    if time_ms is not None and not 0 <= time_ms <= MAX_TIME_MS:
        raise ValueError(f"time out of range: {time_ms}")
    return time_ms


def profile_from_json(data: object) -> CachedProfile:
    """`ValueError` (or `KeyError`) if `data` is not a valid profile document: every member is
    checked, since the file is a cache that may have been damaged."""
    if not isinstance(data, Mapping) or data.get("version") != PROFILE_VERSION:
        raise ValueError("not a version 1 profile")
    account_data = _mapping(data["account"])
    account = Account(
        Platform(_str(account_data["platform"])),
        _str(account_data["username"]),
        _str(account_data["platform_id"]),
    )
    per_class = {}
    for name, values in _mapping(data["per_class"]).items():
        fields = _mapping(values)
        per_class[TimeClass(name)] = TimeClassStats(
            **{field: _opt_int(fields[field]) for field in _STAT_FIELDS}
        )
    stats = ProfileStats(
        account,
        real_name=_opt_str(data["real_name"]),
        avatar_url=_opt_str(data["avatar_url"]),
        joined_ms=_opt_time_ms(data["joined_ms"]),
        last_online_ms=_opt_time_ms(data["last_online_ms"]),
        country=_opt_str(data["country"]),
        per_class=per_class,
    )
    fetched_at_ms = _opt_time_ms(_int(data["fetched_at_ms"]))
    offset_s = _int(data["utc_offset_s"])
    if fetched_at_ms is None or not -_MAX_OFFSET_S < offset_s < _MAX_OFFSET_S:
        raise ValueError(f"bad fetch time: {fetched_at_ms}, offset {offset_s}")
    return CachedProfile(stats, Instant(fetched_at_ms, offset_s))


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
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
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

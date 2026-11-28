"""Checking for a newer release of the app. See SPEC.md §18.

The app's releases are published on a GitHub repository (`chess_trainer.RELEASES_URL`). A check
asks the GitHub API for that repository's latest release (drafts and pre-releases are never
"latest") and compares its tag (`v0.18.0` or `0.18.0`) with `__version__`. The request carries
only the User-Agent `chess-trainer/<version>`; nothing about the user. The answer is untrusted:
every failure, a malformed answer included, is a `CheckFailure`, never an exception.

This module and the two download modules are the only app code that touches the network (a
test enforces it); `urllib` is imported only when a check runs, not when the app starts.
"""

from __future__ import annotations

import enum
import json
import re
from collections.abc import Callable
from dataclasses import dataclass

from chess_trainer import APP_ID, __version__

CHECK_INTERVAL_MS = 24 * 3_600_000
"""Automatic checks run at most this often (§18)."""
TIMEOUT_S = 15.0
"""Seconds a check waits for GitHub before it fails."""
MAX_RESPONSE_BYTES = 1 << 20
"""A larger answer is malformed (a release's JSON is a few KiB, its notes included)."""
MAX_TAG_CHARS = 100

_REPOSITORY = re.compile(
    r"https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9._-]{1,100})"
)
_VERSION = re.compile(r"v?(\d{1,9}(?:\.\d{1,9}){0,3})")
_VERSION_PARTS = 4


class FailureKind(enum.StrEnum):
    """Why a check found no release."""

    CONNECTION = "connection"
    """No answer: offline, DNS, timeout, TLS, a server error."""
    RATE_LIMITED = "rate_limited"
    """GitHub asked to slow down (403 or 429): the next check tries again."""
    NO_RELEASE = "no_release"
    """The repository has no published release yet (or does not exist: 404)."""
    BAD_RESPONSE = "bad_response"
    """An answer that is not a release, or whose tag is not a version."""


@dataclass(frozen=True, slots=True)
class CheckFailure:
    kind: FailureKind
    detail: str = ""


class FetchError(Exception):
    """A request failed (`fetch` raises it; `check_latest` turns it into a `CheckFailure`)."""

    def __init__(self, kind: FailureKind, detail: str = "") -> None:
        super().__init__(f"{kind.value}: {detail}" if detail else kind.value)
        self.kind = kind
        self.detail = detail


Fetch = Callable[[str], bytes]
"""GET a URL and return the body, raising `FetchError` (tests pass a fake)."""


@dataclass(frozen=True, slots=True)
class Release:
    """A published release: its tag as written and the version it names."""

    tag: str
    version: tuple[int, ...]

    def page_url(self, repository_url: str) -> str:
        """The release's page on GitHub, where its downloads are."""
        return f"{normalized_repository(repository_url)}/releases/tag/{self.tag}"

    @property
    def version_text(self) -> str:
        return ".".join(str(part) for part in self.version)


def parse_version(text: str) -> tuple[int, ...] | None:
    """`0.18.0` or `v0.18.0` (one to four numbers) as a tuple of ints; `None` for anything else
    (a pre-release suffix such as `-rc1` included)."""
    match = _VERSION.fullmatch(text)
    if match is None:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def _padded(version: tuple[int, ...]) -> tuple[int, ...]:
    return version + (0,) * (_VERSION_PARTS - len(version))


def is_newer(version: tuple[int, ...], than: str = __version__) -> bool:
    """Whether `version` is later than the version `than` (default: this app's); `0.18` and
    `0.18.0` are the same version. A `than` that is not a version counts as older."""
    current = parse_version(than)
    return current is None or _padded(version) > _padded(current)


def release_from_tag(tag: str) -> Release | None:
    """The release a stored tag names, if it is a version."""
    if len(tag) > MAX_TAG_CHARS:
        return None
    version = parse_version(tag)
    return None if version is None else Release(tag, version)


def normalized_repository(url: str) -> str:
    """`url` without a trailing `/` or `.git`."""
    url = url.strip().rstrip("/")
    return url.removesuffix(".git")


def latest_release_api(repository_url: str) -> str:
    """The GitHub API URL of the repository's latest release; `ValueError` for a URL that is not
    `https://github.com/<owner>/<repository>`."""
    match = _REPOSITORY.fullmatch(normalized_repository(repository_url))
    if match is None:
        raise ValueError(f"not a GitHub repository URL: {repository_url!r}")
    owner, name = match.groups()
    return f"https://api.github.com/repos/{owner}/{name}/releases/latest"


def check_due(last_check_ms: int | None, now_ms: int) -> bool:
    """Whether an automatic check is due: never checked, `CHECK_INTERVAL_MS` passed, or the
    clock went back past the last check."""
    return last_check_ms is None or not 0 <= now_ms - last_check_ms < CHECK_INTERVAL_MS


def check_latest(repository_url: str, fetch: Fetch | None = None) -> Release | CheckFailure:
    """The repository's latest release, or why there is none. Never raises."""
    try:
        api = latest_release_api(repository_url)
    except ValueError as exc:
        return CheckFailure(FailureKind.BAD_RESPONSE, str(exc))
    try:
        body = (fetch or http_get)(api)
    except FetchError as exc:
        return CheckFailure(exc.kind, exc.detail)
    return _release_from_answer(body)


def _release_from_answer(body: bytes) -> Release | CheckFailure:
    if len(body) > MAX_RESPONSE_BYTES:
        return CheckFailure(FailureKind.BAD_RESPONSE, "the answer is too large")
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError) as exc:  # not UTF-8 / JSON, or nested too deeply
        return CheckFailure(FailureKind.BAD_RESPONSE, f"not JSON: {exc}")
    if not isinstance(answer, dict):
        return CheckFailure(FailureKind.BAD_RESPONSE, "not a release")
    tag = answer.get("tag_name")
    if not isinstance(tag, str):
        return CheckFailure(FailureKind.BAD_RESPONSE, "the release has no tag")
    if answer.get("draft") is True or answer.get("prerelease") is True:
        return CheckFailure(FailureKind.NO_RELEASE, f"{tag} is not a published release")
    release = release_from_tag(tag)
    if release is None:
        return CheckFailure(FailureKind.BAD_RESPONSE, f"the tag is not a version: {tag[:40]!r}")
    return release


def http_get(url: str) -> bytes:
    """GET `url` over HTTPS with the app's User-Agent; at most `MAX_RESPONSE_BYTES` + 1 bytes
    are read. Raises `FetchError`."""
    import http.client  # the network only when checking (not when the app starts)
    import urllib.error
    import urllib.request

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"{APP_ID}/{__version__}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            data: bytes = response.read(MAX_RESPONSE_BYTES + 1)
            return data
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise FetchError(FailureKind.NO_RELEASE, "HTTP 404") from None
        if exc.code in (403, 429):
            raise FetchError(FailureKind.RATE_LIMITED, f"HTTP {exc.code}") from None
        raise FetchError(FailureKind.CONNECTION, f"HTTP {exc.code}") from None
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
        raise FetchError(FailureKind.CONNECTION, str(exc)) from None

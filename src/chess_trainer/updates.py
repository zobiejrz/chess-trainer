"""Checking for a newer release of the app. See SPEC.md §18.

The app's releases are published on a GitHub repository (`chess_trainer.RELEASES_URL`). A check
asks the GitHub API for that repository's most recent releases, takes the highest version among
the published ones (pre-releases too while `INCLUDE_PRERELEASES` is on) and compares it with
`__version__`. A tag is a version (`v0.18.0`, `0.18.0`), optionally with a pre-release stage
(`v0.19.0-beta`, `v0.19.0-rc.2`), which comes before the version itself. The request carries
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
RELEASES_PER_CHECK = 10
"""A check reads this many of the repository's most recent releases (GitHub lists them newest
first)."""
INCLUDE_PRERELEASES = True
"""Whether pre-releases (flagged so on GitHub, or tagged with a stage such as `-beta`) count as
releases: on while the app is tested with beta builds (§18)."""

_REPOSITORY = re.compile(
    r"https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9._-]{1,100})"
)
_VERSION = re.compile(
    r"v?(?P<numbers>\d{1,9}(?:\.\d{1,9}){0,3})(?:-(?P<stage>alpha|beta|rc)(?:\.?(?P<n>\d{1,9}))?)?"
)
_VERSION_PARTS = 4
_STAGES = ("alpha", "beta", "rc")
"""Pre-release stages in order; every one comes before the version without a stage."""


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
class Version:
    """A version: one to four numbers and, for a pre-release, its stage (`alpha`, `beta`, `rc`)
    and that stage's optional number (`beta.2`)."""

    numbers: tuple[int, ...]
    stage: str | None = None
    stage_number: int | None = None

    @property
    def prerelease(self) -> bool:
        return self.stage is not None

    @property
    def key(self) -> tuple[tuple[int, ...], int, int]:
        """Orders versions: `0.18` and `0.18.0` are the same; `0.19.0-alpha` < `0.19.0-beta` =
        `0.19.0-beta.0` < `0.19.0-beta.2` < `0.19.0-rc` < `0.19.0`."""
        padded = self.numbers + (0,) * (_VERSION_PARTS - len(self.numbers))
        stage = len(_STAGES) if self.stage is None else _STAGES.index(self.stage)
        return padded, stage, self.stage_number or 0

    def __str__(self) -> str:
        text = ".".join(str(part) for part in self.numbers)
        if self.stage is not None:
            text += f"-{self.stage}"
            if self.stage_number is not None:
                text += f".{self.stage_number}"
        return text


@dataclass(frozen=True, slots=True)
class Release:
    """A published release: its tag as written and the version it names."""

    tag: str
    version: Version

    def page_url(self, repository_url: str) -> str:
        """The release's page on GitHub, where its downloads are."""
        return f"{normalized_repository(repository_url)}/releases/tag/{self.tag}"

    @property
    def version_text(self) -> str:
        return str(self.version)


def parse_version(text: str) -> Version | None:
    """`0.18.0` or `v0.18.0` (one to four numbers), optionally with a pre-release stage
    (`-alpha`, `-beta`, `-rc`, each optionally numbered: `-beta.2`, `-rc1`); `None` for anything
    else."""
    match = _VERSION.fullmatch(text)
    if match is None:
        return None
    n = match.group("n")
    return Version(
        tuple(int(part) for part in match.group("numbers").split(".")),
        match.group("stage"),
        None if n is None else int(n),
    )


def is_newer(version: Version, than: str = __version__) -> bool:
    """Whether `version` is later than the version `than` (default: this app's). A `than` that
    is not a version counts as older."""
    current = parse_version(than)
    return current is None or version.key > current.key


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


def releases_api(repository_url: str) -> str:
    """The GitHub API URL of the repository's most recent releases; `ValueError` for a URL that
    is not `https://github.com/<owner>/<repository>`."""
    match = _REPOSITORY.fullmatch(normalized_repository(repository_url))
    if match is None:
        raise ValueError(f"not a GitHub repository URL: {repository_url!r}")
    owner, name = match.groups()
    return f"https://api.github.com/repos/{owner}/{name}/releases?per_page={RELEASES_PER_CHECK}"


def check_due(last_check_ms: int | None, now_ms: int) -> bool:
    """Whether an automatic check is due: never checked, `CHECK_INTERVAL_MS` passed, or the
    clock went back past the last check."""
    return last_check_ms is None or not 0 <= now_ms - last_check_ms < CHECK_INTERVAL_MS


def check_latest(
    repository_url: str,
    fetch: Fetch | None = None,
    *,
    include_prereleases: bool = INCLUDE_PRERELEASES,
) -> Release | CheckFailure:
    """The repository's latest release (the highest version among its most recent published
    releases), or why there is none. Never raises."""
    try:
        api = releases_api(repository_url)
    except ValueError as exc:
        return CheckFailure(FailureKind.BAD_RESPONSE, str(exc))
    try:
        body = (fetch or http_get)(api)
    except FetchError as exc:
        return CheckFailure(exc.kind, exc.detail)
    return _latest_from_answer(body, include_prereleases)


def _latest_from_answer(body: bytes, include_prereleases: bool) -> Release | CheckFailure:
    if len(body) > MAX_RESPONSE_BYTES:
        return CheckFailure(FailureKind.BAD_RESPONSE, "the answer is too large")
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError) as exc:  # not UTF-8 / JSON, or nested too deeply
        return CheckFailure(FailureKind.BAD_RESPONSE, f"not JSON: {exc}")
    if not isinstance(answer, list):
        return CheckFailure(FailureKind.BAD_RESPONSE, "not a list of releases")
    latest: Release | None = None
    skipped = 0  # entries that are not a release with a version tag
    for entry in answer:
        tag = entry.get("tag_name") if isinstance(entry, dict) else None
        release = release_from_tag(tag) if isinstance(tag, str) else None
        if release is None:
            skipped += 1
            continue
        if entry.get("draft") is True:
            continue
        prerelease = entry.get("prerelease") is True or release.version.prerelease
        if prerelease and not include_prereleases:
            continue
        if latest is None or release.version.key > latest.version.key:
            latest = release
    if latest is not None:
        return latest
    if skipped:
        return CheckFailure(FailureKind.BAD_RESPONSE, "no release is tagged with a version")
    return CheckFailure(FailureKind.NO_RELEASE, "no published release")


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

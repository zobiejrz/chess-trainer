"""The only module of player evaluation that touches the network. See SPEC.md §13.7.

Every request goes through `HttpClient`: one request at a time app-wide, the User-Agent built
from the username and email in the settings (checked before anything is sent),
429/`Retry-After` handling, backoff on server and connection errors, a request budget,
cancellation and progress.
The User-Agent value is never logged, stored or put in an error message. Responses are asked
for gzip-compressed (game archives shrink several times); the size limits apply to the
decompressed bytes.
"""

from __future__ import annotations

import email.utils
import gzip
import http.client
import json
import logging
import threading
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass, field
from datetime import UTC
from enum import StrEnum
from typing import IO, Any

from chess_trainer import APP_ID, __version__
from chess_trainer.clock import Clock, SystemClock
from chess_trainer.settings import Settings, SettingsStore

_log = logging.getLogger(__name__)

MAX_RETRIES = 3
MAX_RETRY_AFTER_S = 300.0
"""A longer `Retry-After` fails the request instead of blocking the fetch for that long."""
TIMEOUT_S = 30.0
MAX_JSON_BYTES = 32 * 1024 * 1024
MAX_LINE_BYTES = 4 * 1024 * 1024

_REQUEST_LOCK = threading.Lock()
"""Serializes every player-evaluation request in the app (SPEC §13.7)."""


# --- the User-Agent ------------------------------------------------------------------------

USER_AGENT_PATTERN = "{app}/{version} (user: {username}; contact: {email})"
"""The User-Agent of every request (§13.7); `username` and `email` come from the settings."""
_FORBIDDEN_IN_FIELD = frozenset(" ;()")
"""Characters that would break the User-Agent's comment syntax."""


class UserAgentProblem(StrEnum):
    """Why the User-Agent cannot be built from the settings (§13.7)."""

    NO_USERNAME = "no_username"
    NO_EMAIL = "no_email"
    BAD_USERNAME = "bad_username"
    BAD_EMAIL = "bad_email"


_PROBLEM_TEXT = {
    UserAgentProblem.NO_USERNAME: "the username is empty",
    UserAgentProblem.NO_EMAIL: "the email is empty",
    UserAgentProblem.BAD_USERNAME: "the username has characters other than printable ASCII "
    "or contains a space, ';', '(' or ')'",
    UserAgentProblem.BAD_EMAIL: "the email has characters other than printable ASCII "
    "or contains a space, ';', '(' or ')'",
}


class UserAgentError(Exception):
    """The User-Agent's username or email (Settings > General) is missing or invalid. Not a
    `NetworkError`: retrying cannot help, the user has to fill them in. The message names the
    problem, never the value."""

    def __init__(self, problem: UserAgentProblem) -> None:
        super().__init__(_PROBLEM_TEXT[problem])
        self.problem = problem


def user_agent_pieces() -> tuple[str, str, str]:
    """The fixed text of `USER_AGENT_PATTERN` around the username and the email: before the
    username, between them, after the email (the settings dialog shows them around its
    fields)."""
    app = USER_AGENT_PATTERN.replace("{app}", APP_ID).replace("{version}", __version__)
    before, rest = app.split("{username}")
    between, after = rest.split("{email}")
    return before, between, after


def _valid_field(value: str) -> bool:
    return all(0x20 <= ord(c) <= 0x7E and c not in _FORBIDDEN_IN_FIELD for c in value)


def build_user_agent(username: str, email: str) -> str:
    """The User-Agent for `username` and `email` (surrounding whitespace stripped);
    `UserAgentError` if either is empty or invalid."""
    username, email = username.strip(), email.strip()
    if not username:
        raise UserAgentError(UserAgentProblem.NO_USERNAME)
    if not _valid_field(username):
        raise UserAgentError(UserAgentProblem.BAD_USERNAME)
    if not email:
        raise UserAgentError(UserAgentProblem.NO_EMAIL)
    if not _valid_field(email):
        raise UserAgentError(UserAgentProblem.BAD_EMAIL)
    before, between, after = user_agent_pieces()
    return f"{before}{username}{between}{email}{after}"


class UserAgentSource:
    """Builds the User-Agent from the current settings on every request, so a change in the
    settings dialog takes effect at once."""

    def __init__(self, settings: Callable[[], Settings]) -> None:
        self._settings = settings

    @classmethod
    def for_store(cls, store: SettingsStore) -> UserAgentSource:
        return cls(lambda: store.current)

    def get(self) -> str:
        settings = self._settings()
        return build_user_agent(settings.user_agent_username, settings.user_agent_email)


# --- URLs (the adapters build them here, so only this module imports urllib) -------------


def build_url(base: str, *segments: str, **query: str) -> str:
    """`base/seg1/seg2?k=v`, each segment percent-encoded (a `/` in one is encoded too)."""
    url = "/".join([base, *(urllib.parse.quote(s, safe="") for s in segments)])
    return f"{url}?{urllib.parse.urlencode(query)}" if query else url


def url_path_segments(url: str) -> list[str]:
    """The non-empty path segments of `url`."""
    return [s for s in urllib.parse.urlparse(url).path.split("/") if s]


# --- errors, progress, cancellation --------------------------------------------------------


class ErrorKind(StrEnum):
    CONNECTION = "connection"
    """No answer: offline, DNS, timeout, connection dropped."""
    NOT_FOUND = "not_found"
    """404 or 410."""
    RATE_LIMITED = "rate_limited"
    SERVER = "server"
    """5xx after the retries."""
    HTTP = "http"
    """Another unexpected status."""
    BAD_RESPONSE = "bad_response"
    """The answer could not be parsed (or was too large)."""
    BUDGET = "budget"
    """The fetch used up its request budget (SPEC §13.7)."""


class NetworkError(Exception):
    """A request failed; `kind` tells the UI what to say ("try later", "not found", …)."""

    def __init__(self, kind: ErrorKind, url: str, status: int | None = None) -> None:
        detail = f" (HTTP {status})" if status is not None else ""
        super().__init__(f"{kind.value}{detail}: {url}")
        self.kind = kind
        self.url = url
        self.status = status


class FetchCancelled(Exception):
    """The fetch's cancel event was set."""


@dataclass(frozen=True, slots=True)
class FetchProgress:
    requests: int
    games: int
    excluded: int


@dataclass(slots=True)
class FetchContext:
    """One fetch's cancel event, progress callback, request budget and counters."""

    cancel: threading.Event = field(default_factory=threading.Event)
    progress: Callable[[FetchProgress], None] | None = None
    max_requests: int | None = None
    requests: int = 0
    games: int = 0
    excluded: int = 0

    def check_cancel(self) -> None:
        if self.cancel.is_set():
            raise FetchCancelled

    def report(self) -> None:
        if self.progress is not None:
            self.progress(FetchProgress(self.requests, self.games, self.excluded))


# --- transport -----------------------------------------------------------------------------


@dataclass(slots=True)
class RawResponse:
    status: int
    headers: Mapping[str, str]
    """Lower-case names."""
    body: IO[bytes]

    def close(self) -> None:
        self.body.close()


Transport = Callable[[str, Mapping[str, str], float], RawResponse]
"""`(url, headers, timeout_s) -> response`; raises `OSError` when there is no answer."""


def urllib_transport(url: str, headers: Mapping[str, str], timeout_s: float) -> RawResponse:
    request = urllib.request.Request(url, headers=dict(headers))
    try:
        response = urllib.request.urlopen(request, timeout=timeout_s)
    except urllib.error.HTTPError as exc:  # 304, 4xx, 5xx: an answer, not a failure
        return RawResponse(exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc)
    except http.client.HTTPException as exc:
        raise ConnectionError(str(exc)) from exc
    return RawResponse(
        response.status, {k.lower(): v for k, v in response.headers.items()}, response
    )


GZIP = "gzip"
_IDENTITY = frozenset({"", "identity"})


def _encoding(response: RawResponse, url: str) -> str:
    """The response's content coding: `GZIP` or identity; any other is a bad response."""
    encoding = response.headers.get("content-encoding", "").strip().lower()
    if encoding != GZIP and encoding not in _IDENTITY:
        raise NetworkError(ErrorKind.BAD_RESPONSE, url, response.status)
    return encoding


def _gunzip(data: bytes, limit: int, url: str, status: int) -> bytes:
    """`data` decompressed, at most `limit + 1` bytes (so too large shows); a damaged stream
    is a bad response."""
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)  # gzip header and trailer
    try:
        out = decompressor.decompress(data, limit + 1)
    except zlib.error:
        raise NetworkError(ErrorKind.BAD_RESPONSE, url, status) from None
    if len(out) <= limit and not decompressor.eof:
        raise NetworkError(ErrorKind.BAD_RESPONSE, url, status)  # cut short
    return out


def _wait(cancel: threading.Event, seconds: float) -> None:
    if cancel.wait(seconds):
        raise FetchCancelled


@dataclass(frozen=True, slots=True)
class JsonResult:
    data: Any
    """`None` when `not_modified`."""
    not_modified: bool = False
    etag: str | None = None
    last_modified: str | None = None


# --- the client ----------------------------------------------------------------------------


class HttpClient:
    def __init__(
        self,
        user_agent: UserAgentSource,
        *,
        transport: Transport = urllib_transport,
        wait: Callable[[threading.Event, float], None] = _wait,
        clock: Clock | None = None,
        lock: threading.Lock = _REQUEST_LOCK,
        timeout_s: float = TIMEOUT_S,
    ) -> None:
        self._user_agent = user_agent
        self._transport = transport
        self._wait = wait
        self._clock = clock or SystemClock()
        self._lock = lock
        self._timeout_s = timeout_s

    @classmethod
    def for_store(cls, store: SettingsStore) -> HttpClient:
        return cls(UserAgentSource.for_store(store))

    def get_json(
        self,
        url: str,
        ctx: FetchContext,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        default_retry_after_s: float = 60.0,
    ) -> JsonResult:
        """GET a JSON document; with `etag`/`last_modified` a conditional GET that may return
        `not_modified`."""
        headers = {"Accept": "application/json", "Accept-Encoding": GZIP}
        if etag is not None:
            headers["If-None-Match"] = etag
        if last_modified is not None:
            headers["If-Modified-Since"] = last_modified
        with self._locked(ctx):
            response = self._open(url, headers, ctx, default_retry_after_s)
            ctx.report()
            try:
                if response.status == 304:
                    return JsonResult(None, True, etag, last_modified)
                encoding = _encoding(response, url)
                raw = response.body.read(MAX_JSON_BYTES + 1)
            except (OSError, http.client.HTTPException):
                raise NetworkError(ErrorKind.CONNECTION, url) from None
            finally:
                response.close()
        if encoding == GZIP and len(raw) <= MAX_JSON_BYTES:
            raw = _gunzip(raw, MAX_JSON_BYTES, url, response.status)
        if len(raw) > MAX_JSON_BYTES:
            raise NetworkError(ErrorKind.BAD_RESPONSE, url, response.status)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise NetworkError(ErrorKind.BAD_RESPONSE, url, response.status) from None
        return JsonResult(
            data, False, response.headers.get("etag"), response.headers.get("last-modified")
        )

    def stream_ndjson(
        self, url: str, ctx: FetchContext, *, default_retry_after_s: float = 60.0
    ) -> Generator[Any]:
        """GET an ND-JSON stream, yielding one decoded object per line. The request lock is
        held until the stream ends or the iterator is closed. A dropped stream is not retried
        (part of it was consumed): it raises `NetworkError`."""
        with self._locked(ctx):
            response = self._open(
                url,
                {"Accept": "application/x-ndjson", "Accept-Encoding": GZIP},
                ctx,
                default_retry_after_s,
            )
            ctx.report()
            try:
                body: IO[bytes] | gzip.GzipFile = response.body
                if _encoding(response, url) == GZIP:
                    body = gzip.GzipFile(fileobj=response.body, mode="rb")
                while True:
                    ctx.check_cancel()
                    try:
                        line = body.readline(MAX_LINE_BYTES + 1)
                    except (EOFError, zlib.error, gzip.BadGzipFile):
                        raise NetworkError(ErrorKind.BAD_RESPONSE, url, response.status) from None
                    except (OSError, http.client.HTTPException):
                        raise NetworkError(ErrorKind.CONNECTION, url) from None
                    if not line:
                        return
                    if len(line) > MAX_LINE_BYTES:
                        raise NetworkError(ErrorKind.BAD_RESPONSE, url, response.status)
                    if not line.strip():
                        continue
                    try:
                        item = json.loads(line.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        raise NetworkError(ErrorKind.BAD_RESPONSE, url, response.status) from None
                    yield item
            finally:
                response.close()

    # internals

    def _locked(self, ctx: FetchContext) -> _Held:
        return _Held(self._lock, ctx)

    def _open(
        self, url: str, headers: Mapping[str, str], ctx: FetchContext, default_retry_after_s: float
    ) -> RawResponse:
        """Send until a 200 or 304 arrives; every other outcome is retried or raised."""
        headers = {**headers, "User-Agent": self._user_agent.get()}  # before anything is sent
        attempt = 0
        while True:
            ctx.check_cancel()
            if ctx.max_requests is not None and ctx.requests >= ctx.max_requests:
                raise NetworkError(ErrorKind.BUDGET, url)
            ctx.requests += 1
            try:
                response = self._transport(url, headers, self._timeout_s)
            except OSError:
                failure, delay = NetworkError(ErrorKind.CONNECTION, url), 2.0**attempt
            else:
                status = response.status
                if status in (200, 304):
                    return response
                response.close()
                if status in (404, 410):
                    ctx.report()
                    raise NetworkError(ErrorKind.NOT_FOUND, url, status)
                if status == 429:
                    delay = self._retry_after(response.headers, default_retry_after_s)
                    failure = NetworkError(ErrorKind.RATE_LIMITED, url, status)
                    _log.warning("rate limited by %s; waiting %.0f s", url, delay)
                    if delay > MAX_RETRY_AFTER_S:
                        raise failure
                elif status >= 500:
                    failure, delay = NetworkError(ErrorKind.SERVER, url, status), 2.0**attempt
                else:
                    ctx.report()
                    raise NetworkError(ErrorKind.HTTP, url, status)
            ctx.report()
            if attempt >= MAX_RETRIES:
                raise failure
            attempt += 1
            self._wait(ctx.cancel, delay)

    def _retry_after(self, headers: Mapping[str, str], default_s: float) -> float:
        value = headers.get("retry-after", "").strip()
        if not value:
            return default_s
        if value.isdigit():
            return float(value)
        try:
            moment = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return default_s
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        now_s = self._clock.now().ts_ms / 1000
        return max(0.0, moment.timestamp() - now_s)


class _Held:
    """Context manager: take the app-wide request lock, checking for cancellation meanwhile."""

    def __init__(self, lock: threading.Lock, ctx: FetchContext) -> None:
        self._lock = lock
        self._ctx = ctx

    def __enter__(self) -> None:
        while not self._lock.acquire(timeout=0.1):
            self._ctx.check_cancel()

    def __exit__(self, *exc: object) -> None:
        self._lock.release()

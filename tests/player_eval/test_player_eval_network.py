"""HTTP client, User-Agent and platform adapters, against recorded-shape fixtures (no network)."""

import gzip
import io
import json
import threading
import time
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest

from chess_trainer import __version__, chesscore
from chess_trainer.clock import ManualClock
from chess_trainer.player_eval import http
from chess_trainer.player_eval.adapters import ChessComAdapter, LichessAdapter, adapter_for
from chess_trainer.player_eval.adapters.base import (
    AccountError,
    AccountProblem,
    MonthFetched,
    collect,
)
from chess_trainer.player_eval.adapters.chesscom import book_depth, opening_name
from chess_trainer.player_eval.cache.game_store import GameStore, Month, MonthValidators
from chess_trainer.player_eval.http import (
    ErrorKind,
    FetchCancelled,
    FetchContext,
    FetchProgress,
    HttpClient,
    NetworkError,
    RawResponse,
    UserAgentError,
    UserAgentProblem,
    UserAgentSource,
    build_user_agent,
    user_agent_pieces,
)
from chess_trainer.player_eval.models import (
    Account,
    ExclusionReason,
    Outcome,
    Platform,
    Termination,
    TimeClass,
)
from chess_trainer.settings import AppPaths, Settings, SettingsStore

FIXTURES = Path(__file__).parent / "fixtures"
USERNAME = "tester"
EMAIL = "tests@example.invalid"
FAKE_UA = f"chess-trainer/{__version__} (user: {USERNAME}; contact: {EMAIL})"
MAY3_MS = int(datetime(2024, 5, 3, 10, 5, tzinfo=UTC).timestamp()) * 1000


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@dataclass
class Reply:
    status: int = 200
    body: bytes = b"{}"
    headers: Mapping[str, str] = field(default_factory=dict)


@dataclass
class FakeTransport:
    """Answers by URL prefix (longest first); a list of replies is consumed in order.
    Records every request; `failures` raise `OSError` before a reply."""

    routes: dict[str, Reply | list[Reply]] = field(default_factory=dict)
    calls: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    failures: int = 0

    def __call__(self, url: str, headers: Mapping[str, str], timeout_s: float) -> RawResponse:
        self.calls.append((url, dict(headers)))
        if self.failures:
            self.failures -= 1
            raise TimeoutError("timed out")
        for prefix in sorted(self.routes, key=len, reverse=True):
            if url.startswith(prefix):
                route = self.routes[prefix]
                reply = route.pop(0) if isinstance(route, list) else route
                headers_ = {k.lower(): v for k, v in reply.headers.items()}
                return RawResponse(reply.status, headers_, io.BytesIO(reply.body))
        return RawResponse(404, {}, io.BytesIO(b'{"error": "not found"}'))

    @property
    def urls(self) -> list[str]:
        return [url for url, _ in self.calls]


@pytest.fixture
def paths(tmp_path: Path) -> AppPaths:
    paths = AppPaths.under(tmp_path)
    paths.data_dir.mkdir(parents=True)
    return paths


@pytest.fixture
def settings() -> SettingsStore:
    return SettingsStore(None, Settings(user_agent_username=USERNAME, user_agent_email=EMAIL))


@pytest.fixture
def waits() -> list[float]:
    return []


def make_client(
    settings: SettingsStore,
    transport: FakeTransport,
    waits: list[float],
    clock: ManualClock | None = None,
) -> HttpClient:
    return HttpClient(
        UserAgentSource.for_store(settings),
        transport=transport,
        wait=lambda cancel, seconds: waits.append(seconds),
        clock=clock,
        lock=threading.Lock(),
    )


@pytest.fixture
def transport() -> FakeTransport:
    return FakeTransport()


@pytest.fixture
def client(settings: SettingsStore, transport: FakeTransport, waits: list[float]) -> HttpClient:
    return make_client(settings, transport, waits)


# --- User-Agent ----------------------------------------------------------------------------


def test_user_agent_pieces_surround_the_fields() -> None:
    before, between, after = user_agent_pieces()
    assert before == f"chess-trainer/{__version__} (user: "
    assert (between, after) == ("; contact: ", ")")


@pytest.mark.parametrize(
    ("username", "email", "problem"),
    [
        ("", EMAIL, UserAgentProblem.NO_USERNAME),
        ("  \t ", EMAIL, UserAgentProblem.NO_USERNAME),
        (USERNAME, "", UserAgentProblem.NO_EMAIL),
        ("", "", UserAgentProblem.NO_USERNAME),
        ("caf\u00e9", EMAIL, UserAgentProblem.BAD_USERNAME),
        ("two words", EMAIL, UserAgentProblem.BAD_USERNAME),
        ("me;x", EMAIL, UserAgentProblem.BAD_USERNAME),
        ("me)", EMAIL, UserAgentProblem.BAD_USERNAME),
        (USERNAME, "a@b.test\r\nX-Evil: 1", UserAgentProblem.BAD_EMAIL),
        (USERNAME, "a(b)@c.test", UserAgentProblem.BAD_EMAIL),
        (USERNAME, "a\u0000@c.test", UserAgentProblem.BAD_EMAIL),
    ],
)
def test_bad_user_agent_raises_before_any_request(
    settings: SettingsStore,
    transport: FakeTransport,
    waits: list[float],
    username: str,
    email: str,
    problem: UserAgentProblem,
) -> None:
    settings.update(user_agent_username=username, user_agent_email=email)
    client = make_client(settings, transport, waits)
    with pytest.raises(UserAgentError) as info:
        client.get_json("https://lichess.org/api/user/me", FetchContext())
    assert info.value.problem is problem
    assert not isinstance(info.value, NetworkError)
    assert transport.calls == []  # nothing was sent
    with pytest.raises(UserAgentError):
        list(client.stream_ndjson("https://lichess.org/api/games/user/me", FetchContext()))
    assert transport.calls == []


def test_error_message_never_contains_the_value() -> None:
    with pytest.raises(UserAgentError) as info:
        build_user_agent("Secret user", "secret@example.invalid")
    assert "Secret" not in str(info.value)
    with pytest.raises(UserAgentError) as info:
        build_user_agent("me", "sécret@example.invalid")
    assert "cret" not in str(info.value)


def test_user_agent_is_built_from_the_settings_stripped(
    client: HttpClient, transport: FakeTransport, settings: SettingsStore
) -> None:
    settings.update(user_agent_username=f"  {USERNAME}", user_agent_email=f"{EMAIL}\t")
    transport.routes["https://x.test/"] = Reply(body=b'{"ok": true}')
    assert client.get_json("https://x.test/a", FetchContext()).data == {"ok": True}
    assert transport.calls[0][1]["User-Agent"] == FAKE_UA
    assert transport.calls[0][1]["Accept"] == "application/json"


def test_user_agent_follows_the_settings_without_a_restart(
    client: HttpClient, transport: FakeTransport, settings: SettingsStore
) -> None:
    transport.routes["https://x.test/"] = Reply()
    client.get_json("https://x.test/", FetchContext())
    settings.update(user_agent_username="other")
    client.get_json("https://x.test/", FetchContext())
    before, between, after = user_agent_pieces()
    assert [h["User-Agent"] for _, h in transport.calls] == [
        FAKE_UA,
        f"{before}other{between}{EMAIL}{after}",
    ]
    # broken later: refused, no request; fixed again: works
    settings.update(user_agent_email="")
    with pytest.raises(UserAgentError):
        client.get_json("https://x.test/", FetchContext())
    assert len(transport.calls) == 2
    settings.update(user_agent_username=USERNAME, user_agent_email=EMAIL)
    client.get_json("https://x.test/", FetchContext())
    assert transport.calls[-1][1]["User-Agent"] == FAKE_UA


# --- retries, budget, cancellation, serialization ------------------------------------------


def test_429_honours_retry_after(
    client: HttpClient, transport: FakeTransport, waits: list[float]
) -> None:
    transport.routes["https://x.test/"] = [
        Reply(429, headers={"Retry-After": "7"}),
        Reply(429),
        Reply(200, b"[1]"),
    ]
    assert client.get_json("https://x.test/", FetchContext(), default_retry_after_s=60).data == [1]
    assert waits == [7.0, 60.0]


def test_retry_after_as_http_date(
    settings: SettingsStore, transport: FakeTransport, waits: list[float]
) -> None:
    clock = ManualClock(datetime(2024, 5, 3, 10, 0, 0, tzinfo=UTC))
    client = make_client(settings, transport, waits, clock)
    transport.routes["https://x.test/"] = [
        Reply(429, headers={"Retry-After": "Fri, 03 May 2024 10:00:30 GMT"}),
        Reply(),
    ]
    client.get_json("https://x.test/", FetchContext())
    assert waits == [30.0]


def test_too_long_retry_after_fails_at_once(client: HttpClient, transport: FakeTransport) -> None:
    transport.routes["https://x.test/"] = Reply(429, headers={"Retry-After": "3600"})
    with pytest.raises(NetworkError) as info:
        client.get_json("https://x.test/", FetchContext())
    assert info.value.kind is ErrorKind.RATE_LIMITED
    assert len(transport.calls) == 1


def test_server_errors_back_off_then_fail(
    client: HttpClient, transport: FakeTransport, waits: list[float]
) -> None:
    transport.routes["https://x.test/"] = Reply(503)
    with pytest.raises(NetworkError) as info:
        client.get_json("https://x.test/", FetchContext())
    assert info.value.kind is ErrorKind.SERVER and info.value.status == 503
    assert waits == [1.0, 2.0, 4.0]
    assert len(transport.calls) == 4  # one try + 3 retries


def test_connection_failures_are_retried(
    client: HttpClient, transport: FakeTransport, waits: list[float]
) -> None:
    transport.failures = 2
    transport.routes["https://x.test/"] = Reply(body=b'"ok"')
    assert client.get_json("https://x.test/", FetchContext()).data == "ok"
    assert waits == [1.0, 2.0]


@pytest.mark.parametrize(
    ("status", "kind"),
    [(404, ErrorKind.NOT_FOUND), (410, ErrorKind.NOT_FOUND), (403, ErrorKind.HTTP)],
)
def test_client_errors_are_not_retried(
    client: HttpClient, transport: FakeTransport, status: int, kind: ErrorKind
) -> None:
    transport.routes["https://x.test/"] = Reply(status)
    with pytest.raises(NetworkError) as info:
        client.get_json("https://x.test/", FetchContext())
    assert info.value.kind is kind and len(transport.calls) == 1


def test_bad_json_is_a_bad_response(client: HttpClient, transport: FakeTransport) -> None:
    transport.routes["https://x.test/"] = Reply(body=b"<html>")
    with pytest.raises(NetworkError) as info:
        client.get_json("https://x.test/", FetchContext())
    assert info.value.kind is ErrorKind.BAD_RESPONSE


def test_request_budget(client: HttpClient, transport: FakeTransport) -> None:
    transport.routes["https://x.test/"] = Reply()
    ctx = FetchContext(max_requests=2)
    client.get_json("https://x.test/1", ctx)
    client.get_json("https://x.test/2", ctx)
    with pytest.raises(NetworkError) as info:
        client.get_json("https://x.test/3", ctx)
    assert info.value.kind is ErrorKind.BUDGET
    assert len(transport.calls) == 2


def test_cancel_before_sending(client: HttpClient, transport: FakeTransport) -> None:
    ctx = FetchContext()
    ctx.cancel.set()
    with pytest.raises(FetchCancelled):
        client.get_json("https://x.test/", ctx)
    assert transport.calls == []


def test_default_wait_is_cancellable() -> None:
    cancel = threading.Event()
    cancel.set()
    started = time.monotonic()
    with pytest.raises(FetchCancelled):
        http._wait(cancel, 60)
    assert time.monotonic() - started < 1


def test_progress_reports_requests(client: HttpClient, transport: FakeTransport) -> None:
    seen: list[FetchProgress] = []
    transport.routes["https://x.test/"] = [Reply(500), Reply()]
    client.get_json("https://x.test/", FetchContext(progress=seen.append))
    assert [p.requests for p in seen] == [1, 2]


def test_conditional_get(client: HttpClient, transport: FakeTransport) -> None:
    transport.routes["https://x.test/"] = [
        Reply(200, b"{}", {"ETag": '"v1"', "Last-Modified": "Fri, 03 May 2024 10:00:00 GMT"}),
        Reply(304, b""),
    ]
    first = client.get_json("https://x.test/", FetchContext())
    assert (first.etag, first.last_modified) == ('"v1"', "Fri, 03 May 2024 10:00:00 GMT")
    second = client.get_json(
        "https://x.test/", FetchContext(), etag=first.etag, last_modified=first.last_modified
    )
    assert second.not_modified and second.data is None
    assert transport.calls[1][1]["If-None-Match"] == '"v1"'
    assert transport.calls[1][1]["If-Modified-Since"] == "Fri, 03 May 2024 10:00:00 GMT"


def test_requests_are_serialized_app_wide(settings: SettingsStore) -> None:
    active, peak = 0, 0
    guard = threading.Lock()

    def slow(url: str, headers: Mapping[str, str], timeout_s: float) -> RawResponse:
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.02)
        with guard:
            active -= 1
        return RawResponse(200, {}, io.BytesIO(b"{}"))

    clients = [HttpClient(UserAgentSource.for_store(settings), transport=slow) for _ in range(3)]
    threads = [
        threading.Thread(target=c.get_json, args=("https://x.test/", FetchContext()))
        for c in clients
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak == 1


def test_ndjson_stream(client: HttpClient, transport: FakeTransport) -> None:
    transport.routes["https://x.test/"] = Reply(body=b'{"a": 1}\n\n{"a": 2}\n')
    assert list(client.stream_ndjson("https://x.test/", FetchContext())) == [{"a": 1}, {"a": 2}]
    assert transport.calls[0][1]["Accept"] == "application/x-ndjson"
    transport.routes["https://x.test/"] = Reply(body=b'{"a": 1}\nnot json\n')
    with pytest.raises(NetworkError) as info:
        list(client.stream_ndjson("https://x.test/", FetchContext()))
    assert info.value.kind is ErrorKind.BAD_RESPONSE


def test_closing_a_stream_releases_the_lock(
    settings: SettingsStore, transport: FakeTransport
) -> None:
    lock = threading.Lock()
    client = HttpClient(UserAgentSource.for_store(settings), transport=transport, lock=lock)
    transport.routes["https://x.test/"] = Reply(body=b"1\n2\n3\n")
    stream = client.stream_ndjson("https://x.test/", FetchContext())
    assert next(stream) == 1
    assert lock.locked()
    stream.close()
    assert not lock.locked()


# --- chess.com -----------------------------------------------------------------------------

CC = "https://api.chess.com/pub/player/metoo"
CC_ME = Account(Platform.CHESS_COM, "MeToo", "41")


def chesscom_routes(transport: FakeTransport) -> None:
    transport.routes.update(
        {
            CC: Reply(body=fixture("chesscom_profile.json")),
            f"{CC}/stats": Reply(body=fixture("chesscom_stats.json")),
            f"{CC}/games/archives": Reply(body=fixture("chesscom_archives.json")),
            f"{CC}/games/2024/05": Reply(
                body=fixture("chesscom_games_2024_05.json"),
                headers={"ETag": '"may"', "Last-Modified": "Sat, 01 Jun 2024 00:00:00 GMT"},
            ),
        }
    )


def test_chesscom_validate_account(client: HttpClient, transport: FakeTransport) -> None:
    chesscom_routes(transport)
    adapter = ChessComAdapter(client)
    assert adapter.validate_account(" metoo ", FetchContext()) == CC_ME  # capitalization from url
    with pytest.raises(AccountError) as info:
        adapter.validate_account("nobody", FetchContext())
    assert info.value.problem is AccountProblem.NOT_FOUND
    calls = len(transport.calls)
    with pytest.raises(AccountError):
        adapter.validate_account("bad name/../x", FetchContext())
    assert len(transport.calls) == calls  # rejected without a request


@pytest.mark.parametrize(
    ("status", "problem"),
    [
        ("closed", AccountProblem.CLOSED),
        ("closed:fair_play_violations", AccountProblem.TOS_VIOLATION),
    ],
)
def test_chesscom_closed_accounts(
    client: HttpClient, transport: FakeTransport, status: str, problem: AccountProblem
) -> None:
    profile = json.loads(fixture("chesscom_profile.json")) | {"status": status}
    transport.routes[CC] = Reply(body=json.dumps(profile).encode())
    with pytest.raises(AccountError) as info:
        ChessComAdapter(client).validate_account("metoo", FetchContext())
    assert info.value.problem is problem


def test_chesscom_profile_and_probe(client: HttpClient, transport: FakeTransport) -> None:
    chesscom_routes(transport)
    adapter = ChessComAdapter(client)
    profile = adapter.get_profile_stats(CC_ME, FetchContext())
    assert profile.country == "NZ" and profile.real_name == "Test Person"
    assert profile.joined_ms == 1_600_000_000_000
    rapid = profile.per_class[TimeClass.RAPID]
    assert (rapid.rating, rapid.best, rapid.games, rapid.wins, rapid.draws, rapid.losses) == (
        1400,
        1500,
        17,
        10,
        2,
        5,
    )
    assert profile.per_class[TimeClass.BLITZ].best is None
    assert TimeClass.BULLET not in profile.per_class
    assert adapter.probe_game_count(CC_ME, FetchContext()) == 17 + 2 + 53  # no chess960


@pytest.mark.parametrize("seconds", [-1, 253_402_300_800, 10**30])
def test_chesscom_profile_times_outside_dates_are_unknown(
    client: HttpClient, transport: FakeTransport, seconds: int
) -> None:
    chesscom_routes(transport)
    profile = json.loads(fixture("chesscom_profile.json")) | {
        "joined": seconds,
        "last_online": seconds,
    }
    transport.routes[CC] = Reply(body=json.dumps(profile).encode())
    stats = ChessComAdapter(client).get_profile_stats(CC_ME, FetchContext())
    assert stats.joined_ms is None and stats.last_online_ms is None


def test_chesscom_fetch_games(client: HttpClient, transport: FakeTransport) -> None:
    chesscom_routes(transport)
    ctx = FetchContext()
    fetched = collect(
        ChessComAdapter(client).fetch_games(
            CC_ME, MAY3_MS - 86_400_000, MAY3_MS + 30 * 86_400_000, ctx
        )
    )
    assert transport.urls == [f"{CC}/games/archives", f"{CC}/games/2024/05"]  # only May
    assert [g.id for g in fetched.games] == ["daily/222", "live/111"]  # newest first
    assert fetched.excluded == Counter(
        {
            ExclusionReason.VARIANT: 1,
            ExclusionReason.START_POSITION: 1,
            ExclusionReason.UNKNOWN_RESULT: 1,
            ExclusionReason.BAD_MOVES: 1,
            ExclusionReason.MALFORMED: 1,
        }
    )
    assert fetched.months == (
        MonthFetched(
            Month(2024, 5), MonthValidators('"may"', "Sat, 01 Jun 2024 00:00:00 GMT"), False
        ),
    )
    assert (ctx.games, ctx.excluded) == (2, 5)

    blitz, daily = fetched.games[1], fetched.games[0]
    assert blitz.end_time == MAY3_MS and blitz.time_control == "180+2" and blitz.rated
    assert blitz.outcome_for(CC_ME) is Outcome.WIN and blitz.termination is Termination.RESIGNATION
    assert blitz.opening.eco == "C55" and blitz.opening.book_ply == 9
    assert blitz.opening.name == "Italian Game Two Knights Defense Modern Bishops Opening"
    assert blitz.clocks[:5] == (18190, 18150, 18280, 18010, 18120)
    assert blitz.clocks[6] == 17903  # 0:02:59.03, centiseconds kept
    assert len(blitz.moves) == 10 and blitz.moves[8] == chesscore.Move.from_uci("e1g1")
    assert daily.time_class is TimeClass.DAILY and daily.clocks == () and not daily.rated
    assert daily.outcome_for(CC_ME) is Outcome.DRAW and daily.termination is Termination.REPETITION
    assert daily.white.rating == 1200 and daily.black.result_code == "repetition"


def test_chesscom_unchanged_month(client: HttpClient, transport: FakeTransport) -> None:
    chesscom_routes(transport)
    transport.routes[f"{CC}/games/2024/05"] = Reply(304, b"")
    known = {Month(2024, 5): MonthValidators('"may"', None)}
    items = list(
        ChessComAdapter(client).fetch_games(
            CC_ME, MAY3_MS, MAY3_MS, FetchContext(), validators=known
        )
    )
    assert items == [MonthFetched(Month(2024, 5), known[Month(2024, 5)], not_modified=True)]
    assert transport.calls[-1][1]["If-None-Match"] == '"may"'


def test_chesscom_range_filter(client: HttpClient, transport: FakeTransport) -> None:
    chesscom_routes(transport)
    fetched = collect(ChessComAdapter(client).fetch_games(CC_ME, MAY3_MS, MAY3_MS, FetchContext()))
    assert [g.id for g in fetched.games] == ["live/111"]


def test_chesscom_excluded_games_outside_the_range_are_not_counted(
    client: HttpClient, transport: FakeTransport
) -> None:
    chesscom_routes(transport)
    adapter = ChessComAdapter(client)
    narrow = collect(adapter.fetch_games(CC_ME, MAY3_MS, MAY3_MS, FetchContext()))
    assert narrow.excluded == Counter()  # the month's Chess960 game ended a minute later
    chess960_ms = 1_714_730_760_000
    wider = collect(adapter.fetch_games(CC_ME, MAY3_MS, chess960_ms, FetchContext()))
    assert wider.excluded == Counter({ExclusionReason.VARIANT: 1})


@pytest.mark.parametrize(
    ("url", "name", "plies"),
    [
        (
            "https://www.chess.com/openings/Scandinavian-Defense-Mieses-Kotrc-Variation-3.Nc3-Qd8-4.Nf3",
            "Scandinavian Defense Mieses Kotrc Variation",
            7,
        ),
        (
            "https://www.chess.com/openings/Kings-Pawn-Opening-Variation-5.Nc3-Be7-6.Bc4-O-O-7.O-O",
            "King's Pawn Opening Variation",
            13,
        ),
        (
            "https://www.chess.com/openings/French-Defense-Advance-Variation-with-4.Nf3",
            "French Defense Advance Variation",
            7,
        ),
        ("https://www.chess.com/openings/Sicilian-Defense-2...d6", "Sicilian Defense", 4),
        ("https://www.chess.com/openings/Queens-Gambit", "Queen's Gambit", 0),
        (None, "", 0),
    ],
)
def test_chesscom_opening_parsing(url: str | None, name: str, plies: int) -> None:
    assert opening_name(url) == name
    assert book_depth(url) == plies


# --- lichess -------------------------------------------------------------------------------

LI = "https://lichess.org"
LI_ME = Account(Platform.LICHESS, "Me", "me")


def lichess_routes(transport: FakeTransport) -> None:
    transport.routes.update(
        {
            f"{LI}/api/user/me": Reply(body=fixture("lichess_user.json")),
            f"{LI}/api/user/me/perf/blitz": Reply(body=fixture("lichess_perf_blitz.json")),
            f"{LI}/api/games/user/me": Reply(body=fixture("lichess_games.ndjson")),
        }
    )


def test_lichess_validate_account(client: HttpClient, transport: FakeTransport) -> None:
    lichess_routes(transport)
    adapter = LichessAdapter(client)
    assert adapter.validate_account("ME", FetchContext()) == LI_ME
    with pytest.raises(AccountError) as info:
        adapter.validate_account("ghost", FetchContext())
    assert info.value.problem is AccountProblem.NOT_FOUND


@pytest.mark.parametrize(
    ("flag", "problem"),
    [("disabled", AccountProblem.CLOSED), ("tosViolation", AccountProblem.TOS_VIOLATION)],
)
def test_lichess_closed_accounts(
    client: HttpClient, transport: FakeTransport, flag: str, problem: AccountProblem
) -> None:
    user = json.loads(fixture("lichess_user.json")) | {flag: True}
    transport.routes[f"{LI}/api/user/me"] = Reply(body=json.dumps(user).encode())
    with pytest.raises(AccountError) as info:
        LichessAdapter(client).validate_account("me", FetchContext())
    assert info.value.problem is problem


def test_lichess_429_waits_a_minute(
    client: HttpClient, transport: FakeTransport, waits: list[float]
) -> None:
    transport.routes[f"{LI}/api/user/me"] = [Reply(429), Reply(body=fixture("lichess_user.json"))]
    LichessAdapter(client).validate_account("me", FetchContext())
    assert waits == [60.0]


def test_lichess_profile_and_probe(client: HttpClient, transport: FakeTransport) -> None:
    lichess_routes(transport)
    adapter = LichessAdapter(client)
    profile = adapter.get_profile_stats(LI_ME, FetchContext())
    assert profile.country == "NZ" and profile.avatar_url is None
    assert profile.last_online_ms == 1_714_730_000_000
    blitz = profile.per_class[TimeClass.BLITZ]
    assert (blitz.rating, blitz.best, blitz.games, blitz.wins, blitz.draws, blitz.losses) == (
        1500,
        1600,
        120,
        60,
        10,
        50,
    )
    assert profile.per_class[TimeClass.BULLET].wins is None  # 0 games: no perf request
    assert [u for u in transport.urls if "/perf/" in u] == [f"{LI}/api/user/me/perf/blitz"]
    assert adapter.probe_game_count(LI_ME, FetchContext()) == 123  # standard perfs only


@pytest.mark.parametrize("time_ms", [-1, 253_402_300_800_000, 10**30])
def test_lichess_profile_times_outside_dates_are_unknown(
    client: HttpClient, transport: FakeTransport, time_ms: int
) -> None:
    lichess_routes(transport)
    user = json.loads(fixture("lichess_user.json")) | {"createdAt": time_ms, "seenAt": time_ms}
    transport.routes[f"{LI}/api/user/me"] = Reply(body=json.dumps(user).encode())
    stats = LichessAdapter(client).get_profile_stats(LI_ME, FetchContext())
    assert stats.joined_ms is None and stats.last_online_ms is None


def test_lichess_fetch_games(client: HttpClient, transport: FakeTransport) -> None:
    lichess_routes(transport)
    since, until = MAY3_MS - 20 * 86_400_000, MAY3_MS + 1_000
    ctx = FetchContext()
    fetched = collect(LichessAdapter(client).fetch_games(LI_ME, since, until, ctx))

    url, headers = transport.calls[0]
    assert headers["Accept"] == "application/x-ndjson"
    assert url.startswith(f"{LI}/api/games/user/me?")
    query = dict(p.split("=") for p in url.split("?", 1)[1].split("&"))
    assert query["since"] == str(since - 2 * 86_400_000)  # creation-time lookback
    assert query["until"] == str(until)
    assert (query["clocks"], query["opening"], query["moves"], query["finished"]) == ("true",) * 4

    assert [g.id for g in fetched.games] == ["game0001", "game0002", "game0008"]  # 0009 too old
    assert fetched.excluded == Counter(
        {
            ExclusionReason.VARIANT: 1,
            ExclusionReason.START_POSITION: 1,
            ExclusionReason.NOT_PLAYED: 1,
            ExclusionReason.COMPUTER_OPPONENT: 1,
            ExclusionReason.BAD_MOVES: 1,
        }
    )
    assert fetched.months == ()
    assert (ctx.games, ctx.excluded) == (3, 5)

    win, corr, flag = fetched.games
    assert win.end_time == MAY3_MS  # lastMoveAt floored to whole seconds
    assert win.outcome_for(LI_ME) is Outcome.WIN and win.termination is Termination.RESIGNATION
    assert win.time_control == "180+2" and win.time_class is TimeClass.BLITZ
    assert win.opening.book_ply == 6 and win.opening.eco == "C50"
    assert win.clocks == (18003, 18003, 17955, 17890, 17712, 17650, 17501, 17499)
    assert corr.time_class is TimeClass.DAILY and corr.time_control == "1/259200"
    assert corr.termination is Termination.REPETITION and corr.outcome_for(LI_ME) is Outcome.DRAW
    assert corr.opening.name == "" and corr.clocks == ()
    assert flag.termination is Termination.TIMEOUT_VS_INSUFFICIENT
    assert flag.time_class is TimeClass.BULLET


def test_lichess_excluded_games_outside_the_range_are_not_counted(
    client: HttpClient, transport: FakeTransport
) -> None:
    lichess_routes(transport)
    adapter = LichessAdapter(client)
    # the export reaches 2 days further back (creation time): its older excluded games ended
    # before the range
    since = 1_714_727_100_000  # game0002
    fetched = collect(adapter.fetch_games(LI_ME, since, MAY3_MS + 1_000, FetchContext()))
    assert [g.id for g in fetched.games] == ["game0001", "game0002"]
    assert fetched.excluded == Counter()
    since = 1_714_720_700_000  # game0005, aborted
    fetched = collect(adapter.fetch_games(LI_ME, since, MAY3_MS + 1_000, FetchContext()))
    assert fetched.excluded == Counter(
        {
            ExclusionReason.VARIANT: 1,
            ExclusionReason.START_POSITION: 1,
            ExclusionReason.NOT_PLAYED: 1,
        }
    )


def test_fetched_games_round_trip_through_the_store(
    client: HttpClient, transport: FakeTransport, paths: AppPaths
) -> None:
    lichess_routes(transport)
    since, until = MAY3_MS - 20 * 86_400_000, MAY3_MS + 1_000
    fetched = collect(LichessAdapter(client).fetch_games(LI_ME, since, until, FetchContext()))
    store = GameStore.for_paths(paths)
    assert store.record_fetch(LI_ME, fetched.games, from_ms=since, to_ms=until) == 3
    assert set(store.games(LI_ME)) == set(fetched.games)
    assert store.staleness_ms(LI_ME, until + 5) == 5


def test_closing_a_lichess_fetch_stops_the_download(
    client: HttpClient, transport: FakeTransport
) -> None:
    lichess_routes(transport)
    items = LichessAdapter(client).fetch_games(LI_ME, 0, MAY3_MS + 1000, FetchContext())
    first = next(items)
    items.close()
    assert getattr(first, "id", None) == "game0001"
    assert len(transport.calls) == 1


def test_adapter_for() -> None:
    client = HttpClient(UserAgentSource(Settings))
    assert isinstance(adapter_for(Platform.CHESS_COM, client), ChessComAdapter)
    assert isinstance(adapter_for(Platform.LICHESS, client), LichessAdapter)


# --- compressed responses ---------------------------------------------------------------------


GZIPPED = {"Content-Encoding": "gzip"}


def test_responses_are_asked_for_gzip_and_decompressed(
    client: HttpClient, transport: FakeTransport
) -> None:
    document = {"games": ["x" * 50] * 100}
    transport.routes["https://x.test/json"] = Reply(
        body=gzip.compress(json.dumps(document).encode()), headers=GZIPPED
    )
    lines = b"".join(json.dumps({"n": n}).encode() + b"\n" for n in range(3))
    transport.routes["https://x.test/nd"] = Reply(body=gzip.compress(lines), headers=GZIPPED)
    assert client.get_json("https://x.test/json", FetchContext()).data == document
    assert list(client.stream_ndjson("https://x.test/nd", FetchContext())) == [
        {"n": 0},
        {"n": 1},
        {"n": 2},
    ]
    assert all(headers["Accept-Encoding"] == "gzip" for _url, headers in transport.calls)
    transport.routes["https://x.test/plain"] = Reply(body=b'{"a": 1}')  # a server may not
    assert client.get_json("https://x.test/plain", FetchContext()).data == {"a": 1}


def test_the_size_limit_applies_to_the_decompressed_bytes(
    client: HttpClient, transport: FakeTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(http, "MAX_JSON_BYTES", 1000)
    bomb = gzip.compress(b'"' + b" " * 100_000 + b'"')  # small on the wire
    assert len(bomb) < 1000
    transport.routes["https://x.test/"] = Reply(body=bomb, headers=GZIPPED)
    with pytest.raises(NetworkError) as info:
        client.get_json("https://x.test/", FetchContext())
    assert info.value.kind is ErrorKind.BAD_RESPONSE


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (gzip.compress(b'{"a": 1}\n')[:-6], GZIPPED),  # cut short
        (b"not gzip at all", GZIPPED),
        (b'{"a": 1}\n', {"Content-Encoding": "br"}),  # never asked for
    ],
)
def test_a_damaged_or_unknown_coding_is_a_bad_response(
    client: HttpClient,
    transport: FakeTransport,
    body: bytes,
    headers: Mapping[str, str],
    stream: bool,
) -> None:
    transport.routes["https://x.test/"] = Reply(body=body, headers=headers)
    with pytest.raises(NetworkError) as info:
        if stream:
            list(client.stream_ndjson("https://x.test/", FetchContext()))
        else:
            client.get_json("https://x.test/", FetchContext())
    assert info.value.kind is ErrorKind.BAD_RESPONSE

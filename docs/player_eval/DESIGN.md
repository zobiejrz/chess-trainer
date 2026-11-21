# Player Evaluation — design

A sidebar page that builds statistical reports for the user's **own** chess.com / lichess
accounts. Standard chess only. This file records architecture; the behaviour it fixes moves into a new
**SPEC §13** (game file, locations, settings keys, report schema) as each part lands
(CLAUDE.md: spec and code never drift). Cite as "DESIGN §n".

**Layout.** Core, Qt-free (added to `tests/test_package.py` `CORE_PACKAGES`):
`chess_trainer/player_eval/{models,storage,adapters,http,cache,stats,engine_pass,jobs,
charts,pdf}.py` (modules become sub-packages when they grow). Qt code lives in
`ui/player_eval/` (not `player_eval/ui`), per the "only `ui/` imports PySide6" rule.

## 1. Normalized game model

`models.py`, frozen dataclasses + enums. `Game(id, platform, white, black, outcome,
termination, time_class, time_control, rated, end_time, opening, moves, clocks)`;
`Side(name, rating, result_code)`; `Opening(name, eco, book_ply)`; `Outcome` = WIN/DRAW/LOSS
*from the evaluated player's side* (computed by `game.outcome_for(player)`), `Termination`
and `TimeClass` (bullet/blitz/rapid/classical/daily) enums. `id` is the platform game id
(string); identity is `(platform, id)`. `end_time` is UTC epoch ms (CLAUDE.md "Time").
`moves: tuple[chesscore.Move, ...]`; `clocks: tuple[int | None, ...]` remaining centiseconds per
ply. Every stat reads only this model. Adapters map raw result codes through a table; an unknown
code, unknown variant, non-standard start position or unparsable move list yields
`Excluded(reason)` instead of a `Game` — counted per reason, never raised.

## 2. Game store

SPEC §3 has no *game* format: it is a puzzle encoding (§3.4 caps `ply_count` at 255 and
starts from a setup move). The game file therefore **reuses** §3.1 (one checksummed zstd
frame, level 19), §3.2 primitives and §3.6 move indices, in a new container `.wpgames`
(magic `WPGM`, own version byte, specified in SPEC §13). Games always start from the standard
initial position (others are excluded at ingest, DESIGN §1), so no §3.5 position is stored.
Record: see SPEC §13.4 (names and raw result codes as `str`, clocks as remaining
**centiseconds + 1** so lichess clocks round-trip losslessly). Other PGN annotations are
dropped. Encoding is deterministic (records sorted by `(end_time, id)`); round-trip and
malformed-input tests as for `.wpset`. Every time class is kept, filtering happens at report
time. One file per `(platform, player_id, UTC month)` under `cache_dir/games/` (§13).

## 3. Coverage model

`cache.py` keeps `cache_dir/games/<platform>/<player_id>/coverage.json`: `{covered_from,
covered_to, high_water_ms, account_start_reached, month_etags{}, cached_counts{time_class}}`.
The covered range is always contiguous. **chess.com**: archives list → one request per month;
months strictly before the current UTC month are immutable once fully stored; the current
month is refetched with `If-None-Match` / `If-Modified-Since` when the server gave them.
**lichess**: `GET /api/games/user/{id}` (NDJSON, `clocks=true&opening=true&moves=true`) with
`since=high_water+1` forward, `until=covered_from-1` backward. A request is *satisfied* iff
coverage reaches back to the criteria's start (or N matching games, or account start).
*Staleness* = age of `high_water` plus a cheap probe (DESIGN §10 stats: platform game count
vs cached count). Caches change only by an explicit user action or DESIGN §8 consent.

## 4. Politeness and budgets

All requests go through `http.py` (DESIGN §15), **serialized** on one lock app-wide. 429 →
honour `Retry-After` (lichess: else wait 60 s), exponential backoff on 5xx/timeouts, max 3
retries, all cancellable. Per fetch: `max_requests` (default 60) and `max_engine_games`
(default 100; above it a **deterministic** uniform sample seeded from the report id, sampled
ids recorded in the report). Before starting, `jobs.estimate()` returns requests needed,
games to download, games/plies to analyse and a rough time; the UI shows it.

## 5. Analysis cache

`cache_dir/analysis.sqlite3` (WAL), rebuildable, separate from reports. Key `(platform,
game_id, engine_id, depth, multipv)`; `engine_id` = UCI `id name` (Stockfish version changes
invalidate). Value: zstd JSON `{evals[], plies: [{class, win_loss, top_uci[]}]}` with evals as
cp ints (mate as ±100000, `MATE_SCORE_CP`). Lookup before analysing; overlapping
reports reuse rows. A second table, `positions`, keeps every searched position (EPD, engine,
depth → eval, best move) for the pass and the analysis board alike, so positions shared by
games are searched once (SPEC §13.6). A `clear` action empties both.

## 6. Report JSON

`data_dir/player_eval/reports/<uuid>.json`, written atomically. Top level: `schema_version`
(int, reader rejects unknown majors), `algorithm_version` (thresholds, depth, report code
version; mismatch shown, not refused), `meta {player{platform,id,name}, time_class,
rated_only, criteria, requested_games, actual_games, date_range, generated_at_ms, utc_offset,
engine{id,depth,multipv,sampled_ids}, cache_age_ms, excluded{reason:n}}`, `games[]` summary
rows `{id, end_time, color, outcome, opp_rating, opening_family}`, and `sections{}`: one per
stat with exactly what charts/PDF need (counts, Wilson/t CIs, series), each either
`{"status":"ok",...}` or `{"status":"insufficient","n":k,"min":m}`, plus `low_sample`
warnings. No translated text and no user agent are stored: the view and PDF are pure
functions `render(report, language)`. One report = one time class; rated-only by default.

## 7. Criteria

`Criteria = LastGames(n) | Window(kind, start, end)`, `kind` ∈ day/week/month/quarter/year/
custom, either/or. Bounds enforced in core: `n ∈ [10, 1000]`; custom window ≥ 1 day and
≤ 5 years; windows resolve to local days via the app's rollover hour and injected `Clock`.

## 8. Download consent

Dialog when a report needs games not in cache: **Allow** → fetch then build; **Deny** →
build from cache, report meta shows "N of M requested games"; **Cancel** → abort, checkbox
ignored. "Don't ask again" stores the chosen answer: Allow → `always`, Deny → `never`.
Setting `player_eval.download`: `"ask" | "always" | "never"`. DESIGN §4 limits always apply.

## 9. Players

`settings.json` key `player_eval.players: [{platform, username, platform_id}]` (SPEC §9.1
rules: invalid entries dropped with a warning, unknown keys kept). First = default.
`platform_id`: chess.com `player_id`, lichess `id`. Adding validates via the profile
endpoint: 404 → not found, closed/disabled/ToS → refused, 429/network → "try later", dupes
refused. One `AddPlayerWidget` (username + platform radios) serves onboarding (shown only
when the list is empty) and the settings dialog. The players section acts immediately (like
"Erase data"), outside the draft/apply flow. Removal asks "also delete cached games and
reports?" (default keep).

## 10. Summary page

Profile + stats per player, cached in `cache_dir/profiles/` with fetched-at time and a
refresh button. Common fields: name, avatar, joined, last online, country, per time class
rating/best/W-D-L/game count; "—" where absent. chess.com: `/pub/player/{u}` and `/stats`.
lichess: `/api/user/{u}` (has `perfs` ratings and overall `count`, **no per-perf W/D/L**);
per-perf W/D/L from `/api/user/{u}/perf/{perf}` (`stat.count`, verified against the
lichess OpenAPI spec; SPEC §13.8).

## 11. Concurrency

Core jobs (`jobs.py`) are plain functions taking `cancel: threading.Event` and a progress
callback (pattern of `tablebase/store.py`). The UI runs them on a `QThread` with a
`moveToThread` worker and `progress/succeeded/cancelled/failed` signals connected to
`thread.quit` directly (pattern of `ui/endgame_view.py`). `engine_pass` owns N single-thread
`chesscore.engine.UciEngine` processes, checks `cancel` between games and between plies, and on
cancel/close kills the processes. Stockfish is **not**
bundled: `player_eval.engine_path` setting, default = `shutil.which("stockfish")`; engine
features are disabled with a message when none is found.

## 12. Charts and PDF

`svg_charts/`: the charts drawn as SVG from report-JSON section dicts by our own code (no
Qt), their text measured and outlined from the bundled DejaVu Sans with fontTools; the report
view renders them with QtSvg in its drawing thread, and the PDF embeds them as vectors through
fpdf2 (native DESIGN §15). `pdf.py`: an fpdf2 document driven by the JSON. All labels via
`tr()`; dates via `i18n.format_day_month*`. New runtime deps: `fpdf2` (with Pillow) and
`fonttools`; matplotlib, which drew the charts at first, left with numpy (native card 15).
scipy is **not** added: `stats/tdist.py` implements the Student-t
quantile (inverse regularized incomplete beta, tested against tabulated values); OLS in pure
Python. Each dep gets `about.LIBRARIES` and `THIRD_PARTY_NOTICES.md` rows and a pin in
`packaging/requirements-build.txt` (SPEC §11).
PDF needs a bundled Unicode TTF (fpdf2 core fonts are Latin-1 only): the four DejaVu Sans
files of `resources/fonts`, recorded per CLAUDE.md "Assets and licensing".

## 13. Storage locations

`AppPaths` gains `cache_dir` (`platformdirs` `user_cache_path`; `under()` → `base/"cache"`)
and properties `player_eval_reports_dir = data_dir/player_eval/reports` (with an "Open
folder" button) and `player_eval_cache_dir = cache_dir/player_eval`; SPEC §4.1 table updated.
Players live in settings.json (DESIGN §9). Everything under the cache dir is disposable.

## 14. Report list

Row: player, time class, criteria, game count (with "N of M" when partial), date range,
generated date, "N new games since report" (cached games newer than the report's last game
matching its filters — no network), and a warning badge if `schema_version` is unsupported
(row opens nothing, can be deleted). Corrupt files are listed as problems, never raised.

## 15. User-Agent and the HTTP client

`player_eval/http.py` is the only module that touches the network for this feature;
`UserAgentSource.get() -> str` is the single source. It builds
`chess-trainer/{version} (user: {username}; contact: {email})` from `chess_trainer.__version__`
and the settings `user_agent.username` / `user_agent.email` (Settings > General) on every
request, so an edit applies at once. Each field, after `strip()`, must be non-empty printable
ASCII without space, `;`, `(` or `)` (so no CR/LF). Anything else → `UserAgentError` (not a
subclass of the network error type) carrying a `UserAgentProblem`; its message names the
problem, never the value. The value is sent as `User-Agent` and never logged or stored in
reports; tests use an in-memory `SettingsStore`. (It replaced the developer-only
`developer_constants.json`.) `HttpClient` (stdlib `urllib.request`, as `tablebase/store.py`;
no `requests` dep) provides `get_json`, `get_ndjson_stream`, conditional GET, the
lock/backoff of DESIGN §4, and an injectable transport for tests.
Scope: the existing tablebase download (`tablebase/store.py`, own UA `APP_ID/version`) is
left unchanged; a test enforces that no `player_eval` module except `http.py` imports
`urllib`/`http.client`/`requests`.

## 16. Integration checklist

Sidebar: add `Page.PLAYER_EVAL`, a `SidebarIcon` line-art SVG, `PAGE_LABELS` entry, and a
branch in `MainWindow.show_page` / `_show_view`. Settings: new keys parsed in
`settings/model.py` `_PARSERS`; download mode, limits, engine path through
`settings/draft.py` `DIALOG_FIELDS`; a new `_build_player_eval` section. Every string in
`resources/i18n/en.json` under `player_eval.*`. Clock injected everywhere. All four checks
(pytest, ruff check, ruff format --check, mypy strict) per change.

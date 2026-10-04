# Chess Puzzle Trainer — Specification

Status: **draft v1**. This document is the source of truth for file formats,
storage, scheduling and solving behaviour. Code that disagrees with it is a bug
in one or the other: fix the code, or update this spec in the same change.

Key words MUST, SHOULD and MAY are used in the RFC 2119 sense.

---

## 1. Overview

A cross-platform (macOS, Windows, Linux) desktop trainer for the **Woodpecker
method**: solve the same fixed, ordered set of tactics puzzles repeatedly in
*cycles*, each cycle in less time than the last.

- Python 3.12, PySide6 (Qt Widgets), python-chess.
- UI modelled on chess.com / lichess: board on the left, info panel on the
  right, smooth piece animation.
- Every asset shipped (puzzles, pieces, sounds, fonts) MUST be under an open
  licence that permits redistribution, with its licence recorded (§9.3).

### 1.1 Goals

- Compact, versioned, deterministic puzzle-set file format (§3).
- Event-sourced history: everything the user does is appended to a log; every
  metric is derived from that log (§5).
- Pluggable cycle schedules with an automatically computed daily quota (§6).
- Strict solving: only the encoded line is accepted (§7).

### 1.2 Non-goals (v1)

- Engine analysis, hints, "show solution", skipping puzzles.
- Accepting alternative solutions (including alternative mates).
- Chess960 / variants.
- Online accounts, sync, or network access of any kind.
- Editing puzzle sets inside the app (sets are built by a separate tool).

---

## 2. Terminology

| Term | Meaning |
|---|---|
| **Set** | An ordered list of puzzles in one `.wpset` file, identified by a UUID. |
| **Puzzle index** | 0-based position of a puzzle in its set. Displayed 1-based. |
| **Pre-setup position** | The position *before* the opponent's setup move. |
| **Setup move** | The opponent's move that creates the puzzle. Played by the app. |
| **Solution line** | Plies after the setup move: user, opponent, user, … ending with a user move. |
| **User side** | The side to move *after* the setup move. The board is oriented for this side. |
| **Tier** | Coarse grouping label (e.g. "Easy", "Intermediate", "Advanced"). |
| **Section** | A contiguous run of puzzles belonging to one tier, with its own label. |
| **Cycle** | One pass through every puzzle of a set, in order. |
| **Local day** | A calendar date in local time, shifted by the rollover hour (§6.1). |

---

## 3. Puzzle-set file format (`.wpset`)

Design priorities, in order: correctness, determinism, size. A set of ~1,100
puzzles is expected to be on the order of 20–30 KB.

### 3.1 Container

- The file is a **single zstd frame** containing the *payload* (§3.3).
- Writers MUST set the frame's content-size field and enable the content
  checksum. Writers SHOULD use compression level 19.
- Readers MUST reject files with more than one frame, a missing/failed
  checksum, or a decompressed size above **64 MiB**. Readers MAY reject,
  without reading it, a file too large to hold such a payload; the app and
  `wpset` reject files above 64 MiB + 256 KiB + 4 KiB (zstd's compress bound
  for 64 MiB plus framing slack).
- The compressed bytes are *not* canonical (they depend on the zstd version);
  the **decompressed payload is**. The set's *content digest* is the SHA-256
  of the decompressed payload.
- File extension: `.wpset`. Python dependency: `zstandard`.

### 3.2 Primitive types

| Type | Encoding |
|---|---|
| `u8` | 1 byte, unsigned. |
| `u64le` | 8 bytes, unsigned, little-endian. |
| `varint` | Unsigned LEB128, at most 5 bytes, value ≤ 2³²−1. MUST be minimally encoded (no redundant `0x80` continuation bytes); readers MUST reject non-minimal encodings. |
| `str` | `varint` byte length, then that many bytes of UTF-8. MUST be NFC-normalised, MUST NOT contain U+0000. Max 4096 bytes. |
| `uuid` | 16 bytes, RFC 9562 byte order (as `uuid.UUID.bytes`). |

### 3.3 Payload layout

```
payload  := header records
header   := magic version_major version_minor set_id name metadata tiers sections
records  := record × puzzle_count        (puzzle_count = Σ section.count)
```

| Field | Type | Notes |
|---|---|---|
| `magic` | 4 bytes | ASCII `WPST`. |
| `version_major` | `u8` | `1`. Readers MUST reject any other value. |
| `version_minor` | `u8` | `0` for this spec. Readers MUST accept any minor value (see §3.8). |
| `set_id` | `uuid` | Globally unique identity of the set (§3.7). |
| `name` | `str` | Human-readable set name. Non-empty. |
| `metadata` | `varint` n, then n × (`str` key, `str` value) | Keys unique, sorted ascending by UTF-8 bytes. |
| `tiers` | `varint` T (1 ≤ T ≤ 255), then T × `str` | Tier labels, in display order. |
| `sections` | `varint` S (≥ 1), then S × `section` | In puzzle order. |
| `section` | `str` label, `varint` tier_index, `varint` count | `tier_index` < T; `count` ≥ 1. |

Sections partition the puzzle list into contiguous runs: section 0 covers
puzzles `[0, c0)`, section 1 covers `[c0, c0+c1)`, and so on. Puzzle order is
meaningful and MUST be preserved by every tool and by the app. Total puzzle
count MUST be in `[1, 1_000_000]`.

Defined metadata keys (all optional; unknown keys MUST be ignored):

| Key | Value |
|---|---|
| `author` | Free text. |
| `description` | Free text. |
| `license` | SPDX licence expression for the puzzle data, e.g. `CC0-1.0`. |
| `source` | URL or citation of the upstream data. |
| `created` | ISO 8601 date, e.g. `2026-10-03`. |

After the last record the payload MUST end; trailing bytes are an error.

### 3.4 Record

```
record := varint length, then `length` bytes of:
            position     pre-setup position (§3.5)
            setup_move   u8    move index in `position` (§3.6)
            ply_count    u8    N, odd, 1 ≤ N ≤ 255
            solution     N × u8
            extension    remaining bytes (§3.8)
```

`solution[i]` is a move index into the position reached after the setup move
and `solution[0..i)`. Even `i` are user moves, odd `i` are opponent replies; N
is odd so the line always ends with a user move.

Readers MUST verify that every move index is in range, i.e. that the whole line
replays legally. A record that fails any check makes the whole file invalid.

### 3.5 Position encoding

```
position := occupancy u64le
            pieces    ceil(popcount(occupancy) / 2) bytes
            state     u8
```

Size: 9 + ceil(pieces / 2) bytes; 25 bytes for the initial position, ~19 for a
typical middlegame puzzle.

**Squares** use python-chess numbering: `a1 = 0, b1 = 1, …, h1 = 7, a2 = 8, …,
h8 = 63`. Bit *i* of `occupancy` is set iff square *i* is occupied.

**Pieces**: one 4-bit code per occupied square, in ascending square order,
packed two per byte, **first code in the low nibble**. If the piece count is
odd, the final high nibble MUST be `0`.

| Code | Piece | Code | Piece |
|---|---|---|---|
| `1` | white pawn | `9` | black pawn |
| `2` | white knight | `10` | black knight |
| `3` | white bishop | `11` | black bishop |
| `4` | white rook | `12` | black rook |
| `5` | white queen | `13` | black queen |
| `6` | white king | `14` | black king |

i.e. `code = piece_type | (8 if black else 0)` with python-chess piece types.
Codes `0`, `7`, `8`, `15` are invalid in v1.

**State byte**:

| Bits | Meaning |
|---|---|
| 0 | Side to move: `0` white, `1` black. |
| 1 | White may castle kingside (rook h1). |
| 2 | White may castle queenside (rook a1). |
| 3 | Black may castle kingside (rook h8). |
| 4 | Black may castle queenside (rook a8). |
| 5–7 | En passant: `0` none, `k` (1–5) = the *k*-th en passant candidate. `6`, `7` invalid. |

Castling bits MUST be *clean*: a right may only be set if the king and that
rook stand on their initial squares (python-chess `clean_castling_rights()`).

**En passant candidates.** Storing a file (8 values) plus "none" would need 4
bits; instead, the state byte indexes into a list derived from the position.
Let S be the side to move and O the other side. A file *f* is a candidate iff
all of:

1. an O pawn stands on *f* on O's double-push rank (rank 5 if S is white,
   rank 4 if S is black);
2. the square it skipped (rank 6 / rank 3) and its origin square
   (rank 7 / rank 2) on file *f* are both empty;
3. an S pawn stands on file *f*−1 or *f*+1 on that same rank.

Candidates are listed in ascending file order. At most 5 candidates can exist
(each S pawn is adjacent to at most two O pawns on the same rank), so 3 bits
suffice. The encoder stores the en passant square only when python-chess
`has_pseudo_legal_en_passant()` is true; otherwise it stores `0` (an
uncapturable en passant square cannot affect move generation). The decoder
sets `ep_square` to the skipped square of the chosen candidate.

**Not stored**: halfmove clock and fullmove number. Decoders set them to `0`
and `1`. The 50-move and repetition rules are irrelevant to puzzles.

**Validity**: the decoded board MUST satisfy python-chess `Board.is_valid()`
(standard chess, not Chess960). Readers MUST reject invalid positions and
encoders MUST refuse to write them. Together with clean castling rights and the
en passant rule above, this makes the encoding **canonical**: equal positions
(up to clocks) produce identical bytes.

### 3.6 Move encoding

A move is a `u8` index into the position's legal moves, **sorted ascending by
the key `(from_square, to_square, promotion_piece_type or 0)`** using
python-chess numbering. Castling is the king's two-square move (`e1g1`,
`e1c1`, …) as python-chess generates it for standard chess. The maximum number
of legal moves in any chess position is 218, so a byte always suffices.

### 3.7 Identity and immutability

- `set_id` is a random (v4) UUID chosen when a set is first built. Rebuilding
  the same set from the same source SHOULD keep its id.
- A published set's payload is **immutable**: puzzle `(set_id, index)` is a
  permanent key in the event log (§5). Any change to puzzles or their order
  MUST get a new `set_id`.
- The app records each set's content digest the first time it loads it. If a
  later load finds the same `set_id` with a different digest, the app MUST
  refuse to load that file and tell the user.

### 3.8 Versioning and extension

- Incompatible changes bump `version_major`.
- Compatible additions bump `version_minor` and may only add: new metadata
  keys, and trailing `extension` bytes in records. v1.x readers MUST ignore
  both. v1.0 writers MUST emit empty extensions.

### 3.9 Test vectors

Initial position (white to move, all castling rights, no en passant), 25 bytes:

```
ff ff 00 00 00 00 ff ff                         occupancy
24 53 36 42 11 11 11 11 99 99 99 99 ac db be ca pieces
1e                                              state
```

Sorted legal moves of the initial position: index 0 = `b1a3`, 1 = `b1c3`,
2 = `g1f3`, 3 = `g1h3`, 4 = `a2a3`, …, 13 = `e2e4`, …, 19 = `h2h4`.

After `1.e4 d5 2.e5 f5` (FEN `rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3`):
the en passant candidates are files d and f (both black pawns just *could*
have double-pushed next to the e5 pawn); the actual ep square f6 is candidate
2, giving state byte `0x5e` (`0b010_1111_0`). Full encoding:

```
ff ef 00 00 38 00 d7 ff 24 53 36 42 11 11 11 91 91 99 99 99 ac db be ca 5e
```

There are 31 legal moves; `e5f6` (en passant) is index 30.

These vectors MUST be covered by unit tests.

---

## 4. Application data

### 4.1 Locations

All paths come from `platformdirs` with `appname="chess-puzzle-trainer"`,
`appauthor=False`, `roaming=False`. Never hard-code platform paths.

| Purpose | Location |
|---|---|
| Settings | `user_config_dir/settings.json` |
| Event database | `user_data_dir/trainer.sqlite3` |
| User puzzle sets | `user_data_dir/sets/*.wpset` |
| User piece sets | `user_data_dir/pieces/<id>/` |
| Logs | `user_log_dir/trainer.log` (rotated at 1 MiB, 3 old files kept) |

Directories are created on startup if missing. The log receives INFO and above
from every module, plus any exception that escapes a UI event handler.

Bundled, read-only resources live inside the package and are read through
`importlib.resources` (never via `__file__` paths, so zipped/frozen builds
work):

```
chess_puzzle_trainer/resources/
  sets/default.wpset
  pieces/<id>/manifest.json, *.svg, LICENSE.md
  sounds/move.ogg, capture.ogg, wrong.ogg, solved.ogg, goal.wav, LICENSE.md
  icons/app.png, LICENSE.md
  i18n/<code>.json            (language files, §8.1)
```

`icons/app.png` is the app icon (window icon, About dialog, and the packaged
executables, §11): a square PNG, 1024 px recommended. The current one is a
CC0 placeholder written by `scripts/build_app_icon.py`; replacing the PNG is
all it takes to change the icon.

### 4.2 Puzzle sets

- **Default set**: bundled, read-only, always available, **cannot be
  removed**. Built from the Lichess puzzle database (CC0-1.0) by a
  deterministic, checked-in build script, grouped into tiers by difficulty
  (Easy / Intermediate / Advanced) with sections inside each tier (§10.4).
- **User sets**: any `*.wpset` file in `sets/` (extension matched
  case-insensitively; names starting with `.` are ignored). The app scans the
  folder on startup and watches it while running, so files can also be dropped
  in or deleted by hand. Every set that loads is recorded in `known_sets`
  (§3.7).
  - *Add* (UI): validate the file fully (§3), then copy it into `sets/`.
    Invalid files are rejected with a specific error and nothing is copied;
    so are sets whose `set_id` is already loaded, or was first seen with a
    different digest (§3.7). The copy keeps the source file name (leading dots
    stripped, `.wpset` appended if missing), numbered `name (2).wpset`, … if
    that name is taken (compared case-insensitively).
  - *Remove* (UI): move the file to the OS trash (Qt `QFile.moveToTrash`;
    fall back to delete after confirmation if unsupported). Remove is disabled
    for the default set.
- **History survives removal**: events are keyed by `set_id`, never by file
  path. Re-adding a removed set restores its progress.
- **Id collisions**: if two loadable sets share a `set_id`, the bundled set
  wins; among user files, the lexicographically first file name (by code
  point) wins. Losers are listed as errors in the set manager, not silently
  dropped. A file refused for a changed digest (§3.7) is not loadable, so it
  never wins a collision.
- Invalid files in `sets/` are listed with their error and otherwise ignored.
  A file that cannot be read or decoded for *any* reason (I/O error, the size
  limit of §3.1, or an exception the decoder did not anticipate) is invalid;
  a damaged file never stops the scan, an import, or the app. If the sets
  folder itself cannot be listed, only the default set is shown and a warning
  is logged.

---

## 5. Event log (SQLite)

### 5.1 Principles

- The `events` table is **append-only**. Rows are never updated or deleted;
  triggers enforce this. The one exception is the user's explicit **Erase
  data** (§8): every event is deleted at once, in one transaction that lifts
  and restores the delete trigger, and the file is vacuumed; `known_sets` is
  kept. Single events are never removed.
- **All metrics are derived from events** (§5.5). Any other table is either
  metadata (`known_sets`) or a disposable cache that can be rebuilt from
  events at any time.
- Every attempt is recorded, including every retry of a wrong move.
- Events that belong together (e.g. the final correct move and
  `puzzle_solved`) are written in one transaction.

### 5.2 Database

- Path: `user_data_dir/trainer.sqlite3`. `PRAGMA journal_mode=WAL`,
  `foreign_keys=ON`. Schema version in `PRAGMA user_version`; migrations are
  forward-only, numbered, and run at startup, each in its own transaction
  together with its `user_version` bump. A database whose version is newer
  than the app knows is refused.
- Timestamps: `ts_ms` is Unix epoch milliseconds (UTC, wall clock);
  `utc_offset_s` is the local UTC offset in seconds at the moment of the
  event, so local days can be derived later regardless of travel or DST.
  Durations are differences of `ts_ms`, clamped at 0.

### 5.3 Schema (version 3)

Version 1 had the same tables with only the first five event types; migration
2 added `goal_reached`, migration 3 `run_archived`. Each rebuilds `events` to
widen its `CHECK` (SQLite cannot alter one): it creates the new table
referencing itself under a temporary name, copies every row with its id, drops
the old table (and so its triggers), renames the new one, and recreates the
index and triggers. Existing histories need no other change: their runs are
derived (§5.4).

```sql
CREATE TABLE known_sets (
    set_id        BLOB PRIMARY KEY CHECK (length(set_id) = 16),
    digest        BLOB NOT NULL    CHECK (length(digest) = 32),  -- SHA-256 of payload
    name          TEXT NOT NULL,
    puzzle_count  INTEGER NOT NULL,
    first_seen_ms INTEGER NOT NULL
);

CREATE TABLE events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,  -- total order of events
    type          TEXT    NOT NULL CHECK (type IN (
                      'cycle_started', 'schedule_changed',
                      'puzzle_shown', 'move_attempted', 'puzzle_solved',
                      'goal_reached', 'run_archived')),
    ts_ms         INTEGER NOT NULL,
    utc_offset_s  INTEGER NOT NULL,
    set_id        BLOB    NOT NULL CHECK (length(set_id) = 16),
    cycle         INTEGER NOT NULL CHECK (cycle >= 1),
    puzzle_index  INTEGER,                         -- puzzle events
    shown_id      INTEGER REFERENCES events(id),   -- move_attempted, puzzle_solved
    ply           INTEGER,                         -- move_attempted
    move_uci      TEXT,                            -- move_attempted
    correct       INTEGER CHECK (correct IN (0, 1)), -- move_attempted
    data          TEXT                             -- JSON, cycle/schedule events
);
CREATE INDEX events_by_set ON events (set_id, cycle, type);

CREATE TRIGGER events_no_update BEFORE UPDATE ON events
    BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events
    BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
```

### 5.4 Event types

| Type | Required columns | Meaning |
|---|---|---|
| `cycle_started` | `data` = `{"program_cycle": int, "strategy": {...}}`, optionally `"start_day": "YYYY-MM-DD"` | Cycle `cycle` of the set begins on the local day of `ts_ms`, or on the planned `start_day` (first cycle of a run only, §6.2). |
| `schedule_changed` | `data` = `{"strategy": {...}}` | Strategy for the current cycle replaced from this local day on. |
| `puzzle_shown` | `puzzle_index` | Puzzle became interactive (setup move finished animating). Starts a *presentation*; its `id` is the presentation id. |
| `move_attempted` | `puzzle_index`, `shown_id`, `ply`, `move_uci`, `correct` | User played a **legal** move at solution ply `ply` (even, 0-based). Illegal moves are not events. |
| `puzzle_solved` | `puzzle_index`, `shown_id` | Final correct move played. Written in the same transaction as that `move_attempted`. |
| `run_archived` | `data` = `{}` | The set's current run ends (the user restarted it, §8). Its events stay; it is shown as a previous run. Until the next `cycle_started` there is no current cycle. |
| `goal_reached` | `data` = `{"quota": int, "solved_today": int}` | Today's quota (§6.4) of the current cycle was met and the daily-goal popup shown (§8). At most one per set per local day. |

Rules:

- `cycle` numbers per set start at 1 and strictly increase; a puzzle event
  always carries the cycle that was current when it happened.
- `program_cycle` is the 1-based position in the schedule (§6.2) and
  determines the cycle's length. Normally it is the previous value + 1;
  a new run (§6.2) starts with `program_cycle = 1`.
- A cycle normally starts only after the previous one is complete. Starting a
  new cycle early is allowed (explicit "abandon cycle" action); the old cycle
  is then *abandoned* (derived, not stored).
- `puzzle_shown` is emitted again whenever a puzzle is re-presented (e.g. after
  restarting the app mid-puzzle); presentations without a `puzzle_solved` are
  unfinished.
- `strategy` objects are the serialised schedule config (§6.3).
- The store enforces on append, atomically: the set is in `known_sets`; cycle
  numbers and timestamps are assigned by the store; puzzle events need a
  current cycle and an index in `[0, puzzle_count)`; `move_attempted` must
  reference a `puzzle_shown` of the set's *current* cycle that has no
  `puzzle_solved` yet, at an even ply, with a non-null UCI move; only a
  correct move may be followed by `puzzle_solved`.
- **Runs**: a run is the sequence of cycles from a `cycle_started` with
  `program_cycle = 1` up to the next such event or a `run_archived`; runs are
  numbered 1, 2, … in log order and derived, not stored. A run is *archived*
  once a `run_archived` follows it or a later run starts (histories written
  before `run_archived` existed start a new run at each program restart). The
  set's *active run* is the latest one unless it is archived. Within a run
  `program_cycle` is the cycle's number as shown (§6.2).
- After `run_archived`, the store rejects every event that needs a current
  cycle (puzzle events, `schedule_changed`, `goal_reached`, another
  `run_archived`), moves in presentations of the archived run, and any
  `cycle_started` except `program_cycle = 1`. `start_day` is allowed only with
  `program_cycle = 1`.
- `goal_reached` needs a current cycle; once-per-day is decided by the app
  (`Trainer.check_daily_goal`), which knows the rollover hour: it is recorded
  only if no `goal_reached` of the set falls on today's local day (§6.1), in
  any cycle. It is a record of what was shown, not a metric: progress figures
  never read it.

### 5.5 Derived metrics (non-exhaustive)

All per set and cycle unless stated. "First" and "last" follow event order
(`id`), not `ts_ms`.

- **Solved in cycle**: puzzles with ≥ 1 `puzzle_solved` in the cycle.
- **Cycle complete**: every index `0..puzzle_count-1` solved in the cycle.
- **Next puzzle**: lowest index not yet solved in the current cycle.
- **First-try correct**: solved, and no `move_attempted` with `correct = 0` for
  that puzzle in any presentation of the cycle. **Accuracy** = first-try
  correct / solved.
- **Wrong attempts**: count of `correct = 0` events per puzzle / cycle / day.
- **Solve time** of a puzzle: Σ over its presentations in the cycle of
  (last event `ts_ms` − `puzzle_shown.ts_ms`) for that presentation.
- **Cycle duration**: first `cycle_started` → last `puzzle_solved` of the
  cycle, in local days (both days inclusive) and in summed solve time.
- **Daily progress** per local day: puzzles *first* solved in their cycle that
  day (and how many of those first try), wrong attempts that day, and the
  solve time of presentations started that day.
- **Solved today**, streaks, per-tier/section breakdowns, cycle-over-cycle
  comparisons.

---

## 6. Cycles and scheduling

### 6.1 Local days

A *local day* is the date of `(ts_ms + utc_offset_s) − rollover_hour` in
local time, where `rollover_hour` is a setting (default **4**, so a session
at 01:00 counts toward the previous day). Changing the setting re-derives
history; that is acceptable because nothing is stored per day.

### 6.2 Cycle model

Per set, the current state is a projection of events:

- `cycle` — current cycle number (latest `cycle_started` of the active run,
  §5.4); none without an active run.
- `program_cycle` — position in the run's plan; the number shown as "Cycle
  *n*" (cycles are numbered within their run, not across runs).
- `start_day` — the run's planned start day for its first cycle (if recorded),
  else the local day of the cycle's `cycle_started`.
- `strategy` — from `cycle_started`, overridden by later `schedule_changed`.
- `length_days = strategy.cycle_length_days(program_cycle, puzzle_count)`;
  `deadline_day = start_day + length_days − 1`.

A set has no cycle until the user plans a run (§8): the plan is a strategy
(§6.3) and a start day from today up to 365 days ahead, recorded as cycle 1 of
the run (`cycle_started` with `program_cycle = 1` and `start_day`). Puzzles
may be solved before the start day ("start early"); they count toward cycle 1.
When a cycle is complete the app offers to start the next one of the run; it
never starts one automatically (the user may want rest days). A new cycle uses
the current strategy (including plan edits). Editing the plan of the active
run records `schedule_changed` with the new strategy, which applies to the
current and the remaining cycles. Restarting archives the run (`run_archived`)
and plans a new one.

### 6.3 Strategies (pluggable)

A strategy is a small immutable object, registered by `kind`, with a
JSON-serialisable config:

```python
class ScheduleStrategy(Protocol):
    kind: ClassVar[str]
    def cycle_length_days(self, program_cycle: int, puzzle_count: int) -> int: ...
    def daily_quota(self, ctx: QuotaContext) -> int: ...      # default below
    @property
    def planned_cycles(self) -> int | None: ...               # for "program complete" UI
    def to_config(self) -> dict[str, object]: ...             # includes "kind"
    @classmethod
    def from_config(cls, config: Mapping[str, object]) -> Self: ...
```

Built-in strategies:

| `kind` | Config | Cycle length | Quota |
|---|---|---|---|
| `halving` (**default**) | `{}` | 28, 14, 7, 4, 2, 1 days | default |
| `fixed_days` | `{"days": d}` | `d` every cycle | default |
| `fixed_per_day` | `{"per_day": k}` | `ceil(puzzle_count / k)` (nominal) | `min(k, remaining)` |
| `custom` | `{"days": [d1, d2, …]}` | `d_n` for cycle *n* | default |

`fixed_days` and `fixed_per_day` take an optional `"cycles": n`, the planned
number of cycles (`planned_cycles`; open-ended without it).

For list-based strategies, cycles past the end of the list reuse the last
entry; `planned_cycles` is the list length (6 for `halving`), after which the
UI shows "program complete" but still lets the user continue. All day counts
MUST be in `[1, 3650]`, `per_day` in `[1, 1_000_000]` and `cycles` in
`[1, 100]`; `custom` lists MUST have 1 to 100 entries. Configs with unknown
keys or an unknown `kind` are rejected.

A plan's *rows* (`scheduling.plan_rows`) are its planned cycles (6 for an
open-ended strategy), each with its length in days and its puzzles per day:
`ceil(puzzle_count / days)`, or `min(per_day, puzzle_count)` for
`fixed_per_day`.

### 6.4 Daily quota

Recomputed once per local day; it does **not** change as the user solves
during the day.

```
remaining      = puzzles unsolved in the cycle at the start of today
remaining_days = max(1, deadline_day − today + 1)
quota          = ceil(remaining / remaining_days)        # default
```

- Falling behind raises later quotas; getting ahead lowers them.
- Past the deadline, `remaining_days = 1`: the quota is everything left.
- Before the run's planned start day the quota is 0 (nothing is due yet);
  puzzles solved early still lower the quotas that follow.
- Today's progress = puzzles first solved today in this cycle, against
  `quota`. Solving beyond the quota is always allowed.
- A `schedule_changed` takes effect from the day it is recorded; the quota for
  that day is recomputed immediately.

---

## 7. Solving rules

1. Load the pre-setup position. Orient the board for the user side.
2. After `setup_move_delay_ms`, animate the setup move. Moves (other than
   premoves, rule 3a) are disabled until it finishes; then emit `puzzle_shown`.
3. The user moves by drag-and-drop or click-click. Promotion always opens a
   piece picker (no auto-queen, because under-promotions must be exact).

   3a. **Premoves** (while `premoves` is on, §9.1): whenever the user cannot
   move yet — before and during the setup move, and from a correct move
   until the opponent's reply has been played (delay and animations
   included) — the user may move one of their own pieces by the same input
   to queue a *premove*. Candidate targets are the piece's movement pattern
   on an empty board (pawn pushes and both diagonals, castling while the
   king keeps its rights, own pieces' squares included); nothing is
   recorded. There is at most one premove; a new one replaces it;
   right-click or Escape cancels it; a new puzzle, solving the puzzle,
   navigating away from the live position (§7.2) or turning the setting off
   drops it. The moment the turn passes to the user
   (`puzzle_shown`, or the opponent's reply played) the premove is executed:
   if it is not legal there it is silently discarded; otherwise it is judged
   and recorded exactly like a move made then (rules 4–6; a wrong premove is
   a wrong attempt), its time being that of the execution.
4. **Illegal** moves snap back and are not recorded.
5. A **legal** move is compared with the expected solution move by exact
   equality (from, to, promotion). Only the encoded line is accepted —
   including on the last move, where an alternative mate is still wrong.
   - **Wrong**: record `move_attempted(correct=0)`, show the move with a
     "wrong" marker for `wrong_move_display_ms`, then animate it back. The user
     retries from the same position. There is no limit on retries.
   - **Correct**: record `move_attempted(correct=1)`. If moves remain, animate
     the opponent's reply after `opponent_reply_delay_ms` and continue.
6. After the final correct move, record `puzzle_solved` (same transaction),
   show success, then advance to the next puzzle (automatically if
   `auto_advance`, else on "Next").
7. Puzzles are presented strictly in set order (§5.5 "Next puzzle"). There is
   no skip, hint or reveal in v1 (outside review, §7.1).
8. Closing the app mid-puzzle loses nothing already recorded; on return the
   puzzle is presented afresh from the pre-setup position.

### 7.1 Review

Any puzzle can be replayed from the statistics view (§8) without affecting
the training data. A review is a read-only session: it holds the puzzle set
and a clock but **no event store**, so it records nothing — no events, hence
no change to statistics, quota, cycles or the daily goal (§6.4, §8), and no
`goal_reached`.

1. The puzzle is presented and solved by rules 1–5 (premoves included, a
   wrong move shown and taken back); moves are judged but not recorded.
2. Solving it neither loads another puzzle nor checks the daily goal. The
   panel offers **Reset** (replay from the pre-setup position, available
   throughout) and **Back to statistics**.
3. **Show solution** (while unsolved) plays the rest of the line, both
   sides, at the normal pace: each move animated with `animation_ms`,
   `opponent_reply_delay_ms` between moves. Input is blocked meanwhile and a
   queued premove is dropped.

### 7.2 Move navigation

In training and in review the user can step through the moves shown so far
in the current presentation: the setup move, correct user moves, opponent
replies and revealed solution moves (never wrong moves). Navigation is
display only; nothing is recorded and the solver is not affected.

1. Positions are numbered by ply: 0 is the pre-setup position, the *live*
   ply is the position the puzzle is at (the end of the line once solved).
2. Four controls: **first** (ply 0), **previous** (one ply back), **next**
   (one ply forward) and **live** (the live ply). First and previous are
   disabled at ply 0; next and live are disabled at the live ply (all four
   before the setup move has started). A single step is animated (a step
   back as a take-back); first and live jump at once. Each step plays the
   *move* or *capture* sound of the move stepped over (for a jump, of the
   move next to the target position).
3. Away from the live ply the board takes no moves and no premoves; a queued
   premove is dropped. Returning to the live ply restores input as it was.
4. A move due on the live position (the setup move, an opponent reply, a
   revealed move) first returns the board to the live ply at once, then is
   played as usual. A running animation is completed before navigating.
5. Navigating within a solved puzzle cancels its auto-advance; "Next"
   still advances. A new or re-presented puzzle starts navigation afresh.

---

## 8. User interface

- **Navigation**: one main window with three screens, the *home screen*,
  the *solving view* and the *statistics view*. The app starts on the home
  screen; opening a set switches to the solving view, and a card's
  "Statistics" button to that set's statistics view. Both have a
  "← Puzzle sets" button (or the platform Back shortcut) that returns home. Leaving a puzzle unfinished is
  allowed; it is presented afresh next time (§7 rule 8). Opening a set makes
  it the `active_set_id` (§9.1). The *settings dialog* opens from a gear
  button on the home screen and in the solving panel, and from Ctrl+,
  (Cmd+, on macOS) on any screen. The *About dialog* opens from the home
  screen's "About" button. A puzzle's play button in the statistics opens it
  in the solving view in *review* (§7.1); its back button (and the platform
  Back shortcut) returns to the statistics with the tab, scroll position,
  sort and filter as they were left.
- **Home screen** (also the set manager, §4.2): one card per loadable set,
  the default set first, then user sets in file-name order. Each card shows
  the set name, puzzle count and source (built-in or file name); the current
  cycle ("Cycle *n* of *planned*", numbered within the run, §6.2) and puzzles
  solved in it; the cycle day ("Day *d* of *length*", day 1 being the cycle's
  start day, with how far past the deadline it is), "Starts on *date*" before
  a planned start, or that the cycle or program is complete; and today's
  progress against the quota (§6.4) with a progress bar. Without an active run
  the card says "Not started yet" (or "No active run" after a restart) and
  "Plan your cycles to begin". The primary button reads:
  - "Plan cycles…" without an active run: it opens the *plan dialog*;
    confirming records the run and returns to the home screen with the set
    ready. **Starting or restarting a set never opens it straight away.**
  - "Start" (nothing solved yet in the cycle), "Start early" (before the
    planned start day; its tooltip says when the run starts) or "Continue":
    opens the set.
  - "Start cycle *n*" when the cycle is complete: starts the run's next cycle
    and opens the set.

  A "Statistics" button opens the statistics view (disabled until a cycle was
  ever started, archived runs included). A card menu offers "Edit plan…"
  (active run: the plan dialog for its current and remaining cycles),
  "Abandon and start cycle *n*" (cycle in progress; confirmed), "Restart…"
  (active run) and "Remove set" (disabled for the default set; confirmed;
  history is kept). **Restart** asks first ("Restart *set*?", explaining that
  the current run is archived and stays in the statistics as a previous run),
  then archives the run (`run_archived`) and opens the plan dialog for a new
  one; cancelling the plan leaves the set without an active run. The active set's
  card is highlighted and has keyboard focus. "Import set…" opens a file
  picker and adds the file (§4.2); a refused file is reported with its
  error. Files in `sets/` that do not load are listed under "Not loaded" with
  their error and a Remove button. The screen rescans when shown and when the
  sets folder changes.
- **Plan dialog** ("Plan your cycles"; "Edit plan" for the active run): the
  set name and size; a schedule picker — book schedule: halving (the
  default), same number of days each cycle (days per cycle, number of
  cycles), same number of puzzles each day (puzzles per day, number of
  cycles), custom (add / remove the last cycle); a table with one row per
  planned cycle — its number, its length in days (editable) and the resulting
  puzzles per day (§6.3 rows), prefilled from the chosen schedule; a start
  date (default today, from today up to 365 days ahead); and a summary — the
  number of cycles, the total days and the date range, assuming each cycle
  starts the day after the one before ends. **Editing a row's days switches
  the schedule to custom** with the lengths shown; an invalid length is
  undone. When editing the active run, the cycles before the current one are
  shown greyed and read-only, rows are never removed below the current cycle,
  and the start date is fixed. "Save plan" / "Save changes" confirms;
  "Cancel" changes nothing. An unchanged plan records nothing.
- **Statistics view**: the set's name and two tabs. Every figure is derived
  from events (§5.5) with local days per §6.1; the view rereads the log
  each time it is opened. It shows one *run* (§5.4), initially the latest;
  with several runs a picker lists them ("Run *n* · started *date*", archived
  ones marked). Cycles are numbered within the run, both tabs cover only the
  chosen run's cycles, and cycles are compared only with the previous cycle
  of the same run.
  - *Cycles*: one cycle is *selected* (initially the latest; chosen by
    clicking its table row or a column of a per-cycle chart). Tiles show the
    selected cycle's completion (solved / puzzle count, and its status: in
    progress, complete or abandoned), accuracy, *average time* (mean solve
    time of the puzzles solved in the cycle) and time spent (summed solve
    time) with its duration in days; accuracy and average time also show the
    change against the previous cycle (accuracy in percentage points). A
    table lists every cycle with its start day, status, solved count,
    accuracy and average time (each with that change), time spent, duration
    and wrong attempts. Column charts show average time and accuracy per
    cycle (the selected cycle emphasised) and puzzles solved per local day
    in the selected cycle. Below, the selected cycle is compared with the
    previous one on the puzzles solved in both (§5.5 cycle-over-cycle):
    how many got faster and slower, their summed solve time in each, and
    how many became or stopped being first-try correct.
  - *Puzzles*: one row per puzzle with any event, with: *attempts* (cycles
    in which it was presented), *missed* (of those, cycles with a wrong
    attempt), wrong attempts over all cycles, average and last solve time
    over the cycles in which it was solved, and the *time trend*: a
    sparkline of its solve time per solved cycle and the relative change of
    the latest solve against the one before. Every column sorts; the default
    order is **weakest first**: missed / attempts descending, then wrong
    attempts, then average solve time (slowest first), then puzzle index
    ascending. Filters: tier (when the set has several), and all puzzles /
    missed at least once / missed in its latest attempt / latest solve
    slower than the one before. Each row ends with a play button that
    replays the puzzle in review (§7.1).
- **Solving view**: the board on the left (square, resizes with the window,
  keeps aspect ratio, slightly rounded corners) and a side panel on the
  right, centred together in the window with the panel as tall as the board.
  Narrow windows MAY stack the panel below the board.
- **Panel**: a card; back to the home screen and the settings gear; set name; cycle ("Cycle *n* of
  *planned*") with its due date (or planned start); today's quota and progress; puzzle number (overall and "section
  label #n"); status line ("Your move", "Wrong — try again", "Solved");
  elapsed-time display; a centred row of four arrow buttons painted in code
  (first, previous, next, live; §7.2; keys Home, ←, →, End) directly above
  the controls; controls (Next, start the next cycle of the run once
  complete). The solving view never starts a run: without one it says to plan
  the cycles on the home screen. In review (§7.1) the panel instead shows a
  "Review · #*n* · *set*" label and a note that nothing is recorded, hides
  the cycle, today's progress and Next, and offers Show solution, Reset and
  (once solved) Back to statistics; its back button reads "← Statistics".
- **Daily goal**: when a solve brings today's progress up to the quota (a
  quota of at least 1, §6.4) and the set has no `goal_reached` event on
  today's local day yet, the event is recorded and, once the final move's
  animation has finished, the *goal* sound plays and a modal popup interrupts
  the puzzle flow: "Congratulations!", today's goal and the set name; today's
  figures for the current cycle — puzzles solved, first-try accuracy and total
  time (as in §5.5's daily activity); and cycle progress (cycle number,
  solved / puzzle count with a progress bar, "Day *d* of *length*" or that the
  cycle is complete). **Keep going** (the default; also closing the popup)
  returns to solving — auto-advance resumes — with a note that extra puzzles
  count toward the cycle and lower the coming days' quotas; **Done for today**
  returns to the home screen. So the popup appears at most once per local day
  per set, also across cycles and restarts. Leaving the view before the
  animation ends cancels it (the event stays recorded). Recording failures are
  logged and skip the popup; solving goes on.
- **Board**: custom-painted widget; piece images rendered from SVG via
  `QSvgRenderer` into pixmaps cached per square size; coordinates (ranks down
  the left edge, files along the bottom); last-move highlight; red glow on a
  king in check; selected-square and legal-move dots (rings on captures, en passant
  included);
  wrong (red) / correct (green) square flashes; drag shows the piece under the
  cursor. Colours and piece set come from a board theme (§9.1, §9.2).
- **Board input**: only pieces of the side to move are movable, and only while
  the board accepts input (premoves aside, §7 rule 3a). Pressing a movable piece selects it; dropping it on
  a legal target, or clicking a legal target while it is selected, plays the
  move. Clicking the selected piece again, clicking elsewhere, right-click or
  Escape deselects; an illegal drop snaps the piece back (§7 rule 4).
  Promotion opens a picker on the promotion square, Queen, Knight, Rook, Bishop
  in a column towards the board centre; clicking outside it or Escape cancels
  the move.
- **Annotations** (lichess / chess.com style; display only, never recorded):
  dragging with the right button from one square to another draws an arrow
  (L-shaped for a knight jump, turning after the long leg), shown while
  dragging; pressing and releasing the right button on one square toggles a
  highlight of it; releasing off the board draws nothing. Drawing an arrow or
  highlight that exists in the same colour removes it; in another colour it is
  recoloured. The modifier held when the right button is pressed picks the
  colour: none green, Shift red, Alt blue, Ctrl yellow — on macOS Shift,
  Option and Command (the Control key also gives yellow); with several held,
  the first in that order wins. Arrows are drawn translucent above the pieces,
  highlights translucent below them. A left-click anywhere on the board, a
  user move (an executed premove included, a wrong one too) and a new or
  re-presented puzzle clear them all; the setup move, opponent replies,
  take-backs and move navigation (§7.2) do not. A right-click while a premove is pending only cancels the
  premove (§7 rule 3a) and starts no annotation.
- **Premove input** (§7 rule 3a): the user's pieces are selected, dragged and
  dropped as for a move, with the premove candidates as targets (dots, rings
  on squares held by the opponent); clicking another of the user's own pieces
  selects it, dropping on it premoves there. A promotion premove opens the
  picker. The queued premove marks its from and to squares in a distinct
  premove colour and shows the piece (the chosen piece for a promotion) on
  its target square. Entering a premove never completes a running animation;
  executing one completes it instantly, then the premove lands unanimated.
  A selection still open when the turn passes becomes a move selection.
- **Board/controller split**: the board applies each legal user move and
  reports it; the solving controller decides. A wrong move is shown with the
  destination square marked red for `wrong_move_display_ms` and then animated
  back (§7 rule 5).
- **Animation**: moves animate with `QVariantAnimation` (ease-out,
  `animation_ms`, default 200 ms; 0 disables animation); captures fade;
  take-backs animate in reverse. Programmatic moves queue and play in order.
  No dropped input during animation: new input waits, completes the
  running animation instantly, or (opponent to move) enters a premove.
- **Sound**: five effects, played only while `sound_enabled` (§9.1) is true:
  *move* for a quiet move by either side (setup move, user moves, opponent
  replies, move navigation §7.2), *capture* for a capturing move, *wrong* for a move that is not the
  solution (instead of the move sound), *solved* together with the move
  sound of the puzzle's last move, and *goal* with the daily-goal popup. The
  bundled files are CC0 (§9.3, `resources/sounds/LICENSE.md`): four Kenney
  sounds kept byte-for-byte as published, and the goal chime (`goal.wav`),
  synthesised deterministically by `scripts/build_goal_sound.py`; their
  loudness is balanced by a fixed gain per effect at load time. Overlapping
  effects are mixed, not cut off. Playback uses miniaudio (PySide6-Essentials
  has no audio module) on the default output device, opened on the first sound
  and stopped after 3 s of silence. Without a usable device the app stays
  silent and logs one warning; sound never blocks or fails a puzzle.
- **Appearance**: every platform uses the same Qt style (Fusion) with the
  app's own light and dark palettes and one green accent, so the app looks
  alike everywhere. `app_theme` (§9.1) picks the palette; `system` follows the
  operating system's colour scheme, including when it changes while the app
  runs. Controls that would otherwise need image files (gear icon, move
  navigation arrows, toggle switches, combo-box arrows) are painted in code.
- **Settings dialog**: a non-modal window with a preview board.
  - *Pending changes*: edits are pending — shown in the controls and the
    preview board, but neither saved nor applied — until **Apply** saves
    them all at once (§9.1) and the app applies them. Buttons at the bottom:
    **Reset**, **Apply**, **Close**. Apply is disabled (greyed out) while
    nothing is pending; an edit undone by hand leaves nothing pending.
    Reset loads the default values of every setting in the dialog, except
    the language and the remembered custom colours, as pending edits. Closing
    with pending edits (Close, the window's close button, Escape, or closing
    the main window) asks "Closing will discard your changes." with Apply,
    Discard and Cancel (the default): Apply saves and closes, Discard drops
    the edits and closes, Cancel keeps the dialog (and the main window) open.
    Settings saved elsewhere while the dialog is open show up in every
    control the user has not edited.
  - *Appearance*: theme — System, Light or Dark; language — every available
    language by its own name (§8.1).
  - *Board*: colour presets shown as swatches — Brown (the default,
    `#f0d9b5` / `#b58863`), Green, Blue, Slate, Purple, Coral — then a
    *Custom* swatch: the custom pair split diagonally (light top-left, dark
    bottom-right) with an eyedropper icon (an SVG drawn in code) centred on
    it. Clicking it selects Custom; the light/dark square colour pickers are
    shown only while Custom is selected. The board uses `board_theme`; the
    custom pair is remembered in `custom_board_theme`, so switching to a
    preset and back (also across restarts) restores it. On opening, Custom is
    selected when `board_theme` matches no preset. The
    piece-set list shows every installed set (§9.2) by name, with its author
    and licence; it is rescanned whenever the dialog is shown and when the
    user piece-set folder changes, folders that are not loaded are listed with
    their error, and "Open folder" opens `user_data_dir/pieces/`. An
    unavailable configured set shows the default it falls back to without
    rewriting the setting. Toggles: coordinates, last-move highlight, legal
    moves.
  - *Moves*: sliders for `animation_ms` (0–1000 ms, 25 ms steps),
    `setup_move_delay_ms` and `opponent_reply_delay_ms` (0–3000 ms, 100 ms
    steps), `premoves` ("Allow premoves"), and `auto_advance` with
    `auto_advance_delay_ms` (0–5000 ms, 100 ms steps). A slider edits when released or moved by keyboard, not
    while dragging. A value outside a slider's range (hand-edited file) is
    shown as it is and kept until the slider is moved.
  - *Sound*: `sound_enabled`.
  - *Danger zone*: **Erase data** asks "Are you sure?", explaining that all
    progress history and cycles will be permanently deleted while settings
    and puzzle sets are kept; Cancel is the default. Confirming erases the
    whole event log at once (§5.1) and every view rereads it; it is an
    action, not a pending edit.
  - Not in the dialog: `active_set_id` (set by opening a set),
    `rollover_hour`, `wrong_move_display_ms`, `language_picker_shown` and
    `window`.
- **About dialog**: the app icon, name, version and a one-line description;
  links to the user puzzle-set and piece-set folders (§4.1); and every bundled
  asset and library with its author, licence (SPDX) and source (§9.3). Asset
  credits are read from the assets' own metadata where they have it (the
  default set's `.wpset` metadata, piece-set manifests, including installed
  user piece sets); the sounds and icon, which have none, use constants that
  match their `LICENSE.md`. Library versions are read from the installed
  distributions.
- **Startup failure**: if the app cannot start (a damaged bundled default set,
  a database written by a newer version (§5.2) or not a database at all, an
  unwritable data folder), it shows one error message saying what is wrong
  and what to do, logs the details, and exits; it never shows a bare
  traceback. If the bundled sounds cannot be loaded the app starts silent
  (§8 Sound).
- Core logic (format, storage, scheduling, solving) MUST NOT import Qt; the UI
  is a thin layer over it.

### 8.1 Language

- **Every user-facing text** (labels, buttons, menus, tooltips, window titles,
  dialogs, status lines, chart captions, the startup error message, the About
  credits' descriptions, month and weekday names) is looked up by key with
  `tr(key, **params)` from the Qt-free `i18n` package; none is written in UI
  code. Not translated: the app name, set names, section and tier names,
  piece-set names, licences, URLs, and the technical detail of errors
  (exception messages, which also go to the log). Qt's own dialogs (colour
  and file pickers) use the platform's or Qt's texts.
- **Language files**: `resources/i18n/<code>.json`, UTF-8, one per language;
  `<code>` is a lower-case language code with optional subtags
  (`[a-z]{2,3}(-[A-Za-z0-9]{2,8})*`, e.g. `en`, `pt-BR`). The available
  languages are the files that load; a file that does not is logged and
  skipped. `en.json` is required and complete; other files may omit keys.

  ```json
  {
    "language": {"name": "Deutsch", "english_name": "German"},
    "strings": {
      "settings": {"language": "Sprache"},
      "home": {"puzzle_count": {"one": "{count:,} Aufgabe", "other": "{count:,} Aufgaben"}}
    }
  }
  ```

  `language.name` is the language's own name, shown in the language lists;
  `english_name` is optional. `strings` nests groups of messages; the key of a
  message is its path joined by `.` (`settings.language`). A message is a
  string, or plural forms: an object with `other` (required) and optionally
  `one` and `zero` (so those names are reserved inside a group).
- **Lookup**: the message in the current language, else in English, else the
  key itself; a missing key or a message that cannot be filled is logged once
  and never raises. `{name}` placeholders are filled from the parameters with
  Python format syntax (`{count:,}`, `{value:g}`, `{id!r}`); a translation may
  use fewer placeholders than English, never others. The `count` parameter
  picks the plural form: `zero` for 0 (if present), `one` for 1 (if present),
  otherwise `other`.
- **Dates** are formatted from messages too (`date.day_month` = `{day} {month}`
  with `date.month.*` abbreviations, likewise `date.day_month_year` and
  `date.weekday_day_month`); numbers use the format spec in the message.
- **Switching**: the `language` setting (§9.1) picks the language; an
  unavailable one shows English without rewriting the setting. Applying a
  new one (settings dialog) switches at once: one application-wide signal tells every
  open widget to retranslate; views whose texts come from the event log
  re-read it now if showing, else when next shown. The About dialog is
  reopened in the new language if it is open.
- **First launch**: before the main window is shown, if
  `language_picker_shown` is `false` and more than one language is available,
  a picker lists the languages by their own names, the system locale's
  language (exact match, else the bare language) preselected. Selecting one
  previews it at once; closing the picker in any way saves the selection as
  `language` and sets `language_picker_shown` to `true`. With a single
  language the picker is skipped and the flag left unset, so it appears once
  a second language is installed.

---

## 9. Settings and piece sets

### 9.1 Settings file

`user_config_dir/settings.json`, UTF-8, written atomically (temp file in the
same directory + `os.replace`). Unknown keys are preserved; invalid or missing
values fall back to defaults with a logged warning. A missing file means all
defaults.

```json
{
  "schema_version": 1,
  "active_set_id": "c7f4…-…",
  "piece_set": "cburnett",
  "board_theme": {"light": "#f0d9b5", "dark": "#b58863"},
  "custom_board_theme": {"light": "#eaedd0", "dark": "#5b7aa8"},
  "show_coordinates": true,
  "highlight_last_move": true,
  "show_legal_moves": true,
  "animation_ms": 200,
  "setup_move_delay_ms": 500,
  "opponent_reply_delay_ms": 300,
  "wrong_move_display_ms": 600,
  "premoves": true,
  "auto_advance": true,
  "auto_advance_delay_ms": 800,
  "sound_enabled": true,
  "rollover_hour": 4,
  "app_theme": "system",
  "language": "en",
  "language_picker_shown": true,
  "window": {"geometry": "<base64 QByteArray>", "state": "<base64>"}
}
```

`active_set_id` is the canonical lowercase UUID string, or `null` for the
default set; it is the set most recently opened from the home screen (§8). Per-set schedule strategy is **not** a setting; it lives in the
event log (§5.4).

Valid values: booleans are JSON `true`/`false` only; every `*_ms` value is an
integer in `[0, 60000]` (`0` means "at once" for delays and "no animation" for
`animation_ms`); `rollover_hour` is an integer in `[0, 23]`; `app_theme` is one of
`"system"` (follow the operating system's colour scheme), `"light"` or `"dark"`;
`language` is a language code (§8.1; default `"en"`); `language_picker_shown` (default
`false`) records that the first-launch language picker has been shown;
`piece_set` is a piece-set id (§9.2); `board_theme` has exactly the keys `light` and `dark`,
each `#rrggbb`; `custom_board_theme` is `null` (default: no custom pair yet) or like
`board_theme`, the user's custom colours kept while a preset is in use (§8). `window` belongs to the UI and is kept as-is. An unknown or
unavailable `active_set_id`, `piece_set` or `language` falls back to the default at
load time without rewriting the setting.

### 9.2 Piece-set folders

One folder per piece set. The folder name is the piece-set **id**
(`[a-z0-9_-]+`).

```
<id>/
  manifest.json
  wP.svg wN.svg wB.svg wR.svg wQ.svg wK.svg
  bP.svg bN.svg bB.svg bR.svg bQ.svg bK.svg
```

```json
{
  "format": 1,
  "name": "Cburnett",
  "author": "Colin M.L. Burnett",
  "license": "BSD-3-Clause OR GPL-2.0-or-later",
  "source": "https://…",
  "files": {"wP": "wP.svg"}
}
```

- `format` (required, `1`), `name` (required), `license` (required, SPDX
  expression), `author` and `source` (recommended). Unknown keys are ignored.
- `files` (optional) maps any of the 12 piece keys (`[wb][PNBRQK]`) to a file
  name in the folder; keys not listed default to `<key>.svg`. File names must
  be plain names inside the folder (no path separators, no leading `.`).
- A manifest or image that cannot be read (I/O error) makes the folder invalid,
  like any other problem; a user piece-set folder that cannot be listed is
  reported as one problem.
- Supported image types, chosen by extension (case-insensitive): SVG
  (preferred; root element `<svg>`; must render with Qt's SVG Tiny 1.2
  renderer) and PNG (square, ≥ 128 px). Each image is at most 1 MiB. All 12
  pieces are required.
- Bundled piece sets live in package resources, each with a `LICENSE.md`
  giving attribution and licence text (§9.3); user piece sets in
  `user_data_dir/pieces/`. Folders whose names start with `.` are ignored. On
  id collision the bundled set wins. Invalid folders, and sets with an image
  Qt cannot render, are reported in the settings dialog (§8) and skipped.
- If the configured piece set is unavailable, fall back to the bundled default.

### 9.3 Asset licensing

- Every bundled asset MUST have a known open licence permitting
  redistribution, recorded in its manifest/metadata *and* in
  `THIRD_PARTY_NOTICES.md` (author, source URL, licence, files).
- The default puzzle set is derived from the Lichess puzzle database
  (CC0-1.0); its `.wpset` metadata records `license` and `source`.
- Assets without a verified licence MUST NOT be committed.
- The About dialog (§8) shows these licences, and those of the libraries the
  app runs on, to the user.

---

## 10. Set builder (`wpset` CLI)

A Qt-free command-line tool (`chess_puzzle_trainer.setbuild`, installed as
`wpset`) builds `.wpset` files. It is how every set, including the bundled
default set, is produced. Inputs may be plain or `.zst`-compressed UTF-8.

```
wpset from-lichess INPUT… -o OUT [options] [--rating-tiers SPEC]
wpset from-pgn     INPUT… -o OUT [options] [--setup-move auto|first-move|synthesize]
wpset info FILE… [--list]
```

Common options: `--name`, `--set-id` (reuse an id on rebuild, §3.7; default
a new v4 UUID), `--tier`, `--section-size N`, `--limit N`, `--strict`, the
§3.3 metadata keys (`--author`, `--description`, `--license`, `--source`,
`--created`) and `--meta KEY=VALUE`. No metadata is filled in implicitly, so
the same input and `--set-id` always give the same payload. All text is
NFC-normalised. Entries that cannot be converted are reported on stderr and
skipped (`--strict`: the build fails instead).

### 10.1 Lichess puzzle CSV

Rows of the Lichess puzzle database (`PuzzleId,FEN,Moves,Rating,…`; the header
row is optional). `FEN` is the pre-setup position and `Moves` is UCI: the first
move is the setup move, the rest the solution. This matches §3.4 directly.
`--rating-tiers "Easy:1500,Intermediate:2000,Advanced"` assigns tiers by
`Rating` (exclusive upper bounds; the last tier is unbounded).

### 10.2 PGN

Each game's mainline is used; variations, comments and NAGs are ignored. A
game is skipped if it has no `FEN` header, is not standard chess, or fails to
parse. `--setup-move` decides how the mainline maps to §3.4:

- `first-move`: the first mainline move is the setup move.
- `synthesize`: the `FEN` is the position to solve and the whole mainline is
  the solution. The builder invents a setup move: a *quiet* opponent move
  (no capture, promotion or castling) whose result equals the `FEN` position
  under §3.5 (including castling rights and en passant). Candidates are chosen
  deterministically, preferring in order: a pre-setup position where the mover
  is not in check; knight, bishop, rook, queen, pawn, king; the shorter move;
  lower square numbers. If no such move exists the game is skipped.
- `auto` (default): if an `Orientation` header (Lichess study exports) names
  the solver, use `synthesize` when that side is to move in the `FEN`, else
  `first-move`. Without it, an even-length mainline means `first-move`, odd
  means `synthesize`.

A solution that does not end with the solver's move is an error.

### 10.3 Tiers and sections

Puzzles keep input order, stably grouped by tier. Within a tier, sections are
chunks of `--section-size` labelled "<tier> <n>"; otherwise one section per run
of puzzles from the same group (the `StudyName` header, else the input file
name), labelled by group when there are several groups and by tier otherwise.

### 10.4 Default set

The bundled `resources/sets/default.wpset` is built by
`scripts/build_default_set.py` (selection logic in `setbuild.curate`) from
the Lichess puzzle database CSV, downloaded to `data/` (not committed). The
recipe — tiers, thresholds, theme caps, seed, `set_id` — is a constant in that
script:

- **Tiers**, in order, by Lichess `Rating` (lower bound inclusive, upper
  exclusive): Easy 222 puzzles, 1200–1600, ≤ 5 solution plies; Intermediate
  762, 1600–2000, ≤ 7 plies; Advanced 144, 2000–2400, ≤ 9 plies.
- **Candidates**: `RatingDeviation` ≤ 80, `Popularity` ≥ 93, `NbPlays` ≥ 3000,
  and at least one *motif* theme (a named tactic or mating pattern).
- **Selection**: candidates are visited in order of
  SHA-256(`seed` NUL `PuzzleId`), which depends on nothing else (not file
  order), and taken greedily while within quota: each tier's band is split
  into 8 equal rating bins with equal quotas, and capped themes may fill at
  most a fixed share of the tier (each motif 10 %, `mate` 35 %, `oneMove`
  15 %, `opening`/`middlegame`/`endgame` 15/60/45 %).
- **Checks** on every taken candidate: it replays legally and encodes (§3.4);
  no move other than the solution's gives mate at any user ply (strict solving
  would reject it, §7); no other puzzle in the set comes from the same game or
  shows the same position. Failures are skipped and reported.
- **Order and sections**: within a tier, ascending rating, then `PuzzleId`;
  sections of 50 labelled "<tier> <n>". Metadata records `license`, `source`,
  and `source_sha256` (SHA-256 of the input file).
- The script verifies the encoded set against the CSV rows and refuses to
  replace a bundled file holding the same `set_id` with a different payload
  (§3.7): a new Lichess dump or recipe change needs a new `set_id`.

---

## 11. Packaging

Stand-alone builds are made with PyInstaller from the checked-in specs in
`packaging/` (build instructions in the README). PyInstaller cannot
cross-compile, so each OS builds its own.

- `chess-puzzle-trainer.spec`: the windowed app as one folder (not one file:
  it starts faster and keeps Qt's LGPL libraries replaceable), plus a `.app`
  bundle on macOS. It collects every file under `resources/` (read with
  `importlib.resources`, §4.1) and the runtime libraries' distribution
  metadata (for the About dialog's versions). The executable icon comes from
  `resources/icons/app.png`, converted to `.ico` / `.icns` by PyInstaller
  with Pillow. Unused weight is left out: zstandard's cffi backend, Qt's QML
  modules and Qt's translations (the app's own texts are in its language
  files, §8.1, which are collected with `resources/`).
  On Linux the spec also copies `packaging/linux/install.sh`,
  `uninstall.sh` and the icon (as `chess-puzzle-trainer.png`) into the output
  folder. `install.sh` installs for the current user without root: it copies
  the folder to `~/.local/opt/chess-puzzle-trainer/`, replacing an earlier
  install, and writes `chess-puzzle-trainer.desktop` to
  `$XDG_DATA_HOME/applications` (default `~/.local/share/applications`).
  The app sets its desktop file name to `chess-puzzle-trainer` so the
  desktop matches its windows to that entry. `uninstall.sh` removes the
  install folder and the entry, and never the data or settings directories
  (§4.1).
- `wpset.spec`: the `wpset` CLI (§10) as a single console executable, without
  Qt.
- Build-only dependencies are the `build` extra (`pyinstaller`, `pillow`).

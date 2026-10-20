# Chess Trainer — Specification

Status: **draft v1**. This document is the source of truth for file formats,
storage, scheduling and solving behaviour. Code that disagrees with it is a bug
in one or the other: fix the code, or update this spec in the same change.

Key words MUST, SHOULD and MAY are used in the RFC 2119 sense.

---

## 1. Overview

A cross-platform (macOS, Windows, Linux) desktop trainer for the **Woodpecker
method**: solve the same fixed, ordered set of tactics puzzles repeatedly in
*cycles*, each cycle in less time than the last. A set can also be played
freely, in random order and without recording anything (§7.3).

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

- Engine analysis in training (it belongs to the Evaluation page, §13, and the analysis
  board, §15), "show solution" (outside review, §7.1, and free play, §7.3),
  skipping puzzles.
- Accepting alternative solutions (including alternative mates).
- Chess960 / variants.
- Online accounts, sync, or network access of any kind, except the one-time,
  user-started download of the endgame tablebases (§12.10).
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
| **Opening** | A set whose metadata marks it as an opening repertoire for one side (§14.1). |
| **Line** | One puzzle of an opening: a sequence of repertoire moves to play from memory (§14.1). |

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
| `version_minor` | `u8` | `1` if a puzzle has a rating or themes, else `0` (§3.8). Readers MUST accept any minor value. |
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
| `opening.side`, `opening.fen` | Mark the set as an opening (§14.1). |
| `themes` | From 1.1: the theme names of the set's puzzles, the bits of each record's theme mask (§3.4). |

**`themes`** (1.1): names separated by single spaces (U+0020), each non-empty and
without a space, unique and sorted ascending by UTF-8 bytes; exactly the themes that
at least one puzzle has (a set without themes has no `themes` key). Writers derive it
from the puzzles; it is not free metadata, so a writer MUST refuse a caller-supplied
`themes` key. A 1.x reader (x ≥ 1) MUST reject a malformed list or a name that no
puzzle has, and does not report the key as metadata. In a 1.0 file it is an ordinary
unknown key.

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
is odd so the line always ends with a user move. Everything before the extension
is the record's **line**.

**Extension (1.1): rating and themes.** A 1.0 reader ignores it (§3.8).

```
extension := empty                       no rating and no themes
           | rating themes [later]
rating    := varint   the puzzle's rating + 1; 0 = no rating
themes    := ceil(T / 8) bytes           theme mask, little-endian; T = names in `themes`
later     := fields of later minor versions; a 1.1 reader ignores them
```

Bit *i* of the mask (byte *i* div 8, bit *i* mod 8, least significant first) is set
iff the puzzle has the *i*-th name of `themes`; bits ≥ T MUST be 0, and without a
`themes` key the mask is 0 bytes. A rating is in `[0, 2³² − 2]`. Writers MUST emit
an empty extension for a puzzle with neither rating nor themes, and readers MUST
reject an extension that is only a 0 rating and a zero mask, so the encoding stays
canonical. A puzzle's themes are a set; in memory they are the names in `themes`
order.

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
  the same set from the same source SHOULD keep its id (`wpset` keeps the id of
  the file it overwrites, §10).
- A set's **lines are immutable**: puzzle `(set_id, index)` is a permanent key
  in the event log (§5). The *lines digest* is the SHA-256 of the records'
  lines, in order, each as a record with an empty extension (its line's byte
  length as a `varint`, then the line, §3.4). For a 1.0 set this is exactly
  the `records` part of the payload, so digests recorded before 1.1 still hold.
  A later version of a set MAY keep its `set_id` if its lines are exactly
  the earlier version's (only the header — name, metadata, tiers, sections —
  or the ratings and themes changed), or, for an opening only (§14.2), if they
  begin with exactly the earlier version's lines (lines appended at the end).
  Any other change to puzzles or their order MUST get a new `set_id`.
- The app records each set's content digest, lines digest, name and puzzle
  count when it first loads it (`known_sets`, §5.3). A later load with the
  same `set_id` and the same content digest is the same set. A different
  content digest is accepted as a new version of the set — the row then takes
  its digests, name and puzzle count, keeping `first_seen_ms` — if its records
  keep the recorded lines as above (checked by the lines digest of its first
  `puzzle_count` records); otherwise the app MUST refuse to load that file and
  tell the user. A row without a lines digest (recorded before schema 5) gets
  it on the next load with the same content digest; until then any change is
  refused. A version with fewer lines than recorded (e.g. an older copy) is
  refused.

### 3.8 Versioning and extension

- Incompatible changes bump `version_major`.
- Compatible additions bump `version_minor` and may only add: new metadata
  keys, and trailing `extension` bytes in records. Readers MUST ignore the keys
  and extension fields of minor versions newer than theirs. v1.0 writers MUST
  emit empty extensions.
- **1.1** adds the rating and theme mask to the extension (§3.4) and the
  `themes` key (§3.3). Writers emit the lowest minor version that holds the
  set: `0` when no puzzle has a rating or themes (the payload is then
  byte-for-byte a 1.0 one), else `1`. A 1.1 reader reads extensions only in
  files of minor ≥ 1.
- Exception: keys under the `opening.` prefix (§14.1) are conventions of the
  app, not of the format. Every v1.0 reader already ignores them and the
  payload layout is unchanged, so they need no minor bump.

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

Extension (1.1), with `themes` = `fork mate pin`: rating 1500 with themes `fork`
and `mate` is `dd 0b 03` (varint 1501, mask `0b011`); no rating with theme `pin`
is `00 04`; rating 1500 in a set without themes is `dd 0b`.

These vectors MUST be covered by unit tests.

---

## 4. Application data

### 4.1 Locations

All paths come from `platformdirs` with `appname="chess-trainer"`,
`appauthor=False`, `roaming=False`. Never hard-code platform paths.

The app was called `chess-puzzle-trainer` before. On startup, each of its
config, data, log and cache folders that exists is moved to the matching
`chess-trainer` folder if that one does not exist yet (a folder nested in
another moves with its parent); an existing `chess-trainer` folder is never
touched. Each move, or the error that stopped it, is logged.

| Purpose | Location |
|---|---|
| Settings | `user_config_dir/settings.json` |
| Event database | `user_data_dir/trainer.sqlite3` |
| User puzzle sets | `user_data_dir/sets/*.wpset` |
| Openings (§14.2) | `user_data_dir/openings/*.wpset` |
| Opening folders and pins (§14.7) | `user_data_dir/openings/openings.json` (replaces `folders.json`, converted once) |
| Opening folder icons (§14.7) | `user_data_dir/openings/icons/<folder id>.png` |
| Endgame tablebases (downloaded, §12.10) | `user_data_dir/tablebases/*.rtbw`, `*.rtbz` |
| User piece sets | `user_data_dir/pieces/<id>/` |
| Logs | `user_log_dir/trainer.log` (rotated at 1 MiB, 3 old files kept) |
| Player-evaluation reports (§13.1) | `user_data_dir/player_eval/reports/<uuid>.json` |
| Player-evaluation cache (§13.1, disposable) | `user_cache_dir/player_eval/` |
| Analyses and their autosave (§15.1) | `user_data_dir/analysis/*.pgn`, `.autosave.pgn`, `.autosave.json` |
| Decoded puzzle sets (§4.2, disposable) | `user_cache_dir/sets/<digest>.json` |

Directories are created on startup if missing. The log receives INFO and above
from every module, plus any exception that escapes a UI event handler or a worker thread.

Bundled, read-only resources live inside the package and are read through
`importlib.resources` (never via `__file__` paths, so zipped/frozen builds
work):

```
chess_trainer/resources/
  sets/default.wpset, hard_endgames.wpset
  openings/*.wpset            (bundled openings, §14.2)
  pieces/<id>/manifest.json, *.svg, LICENSE.md
  sounds/move.ogg, capture.ogg, wrong.ogg, solved.ogg, goal.wav, LICENSE.md
  icons/app.png, LICENSE.md
  i18n/<code>.json            (language files, §8.1)
  eco/eco.tsv                 (opening names, §15.5)
```

`icons/app.png` is the app icon (window icon, About dialog, and the packaged
executables, §11): a square PNG, 1024 px recommended. The current one (CC0) is
rendered from `scripts/app_icon.svg` by `scripts/build_app_icon.py`, which applies
the SVG's clip path itself (QtSvg ignores it); replacing the PNG is all it takes
to change the icon.

### 4.2 Puzzle sets

- **Bundled sets**: read-only, always available, **cannot be removed**; each is
  built from the Lichess puzzle database (CC0-1.0) by a deterministic, checked-in
  build script. They are listed in this order:
  - the **default set** (`default.wpset`), grouped into tiers by difficulty
    (Easy / Intermediate / Advanced) with sections inside each tier (§10.4);
    it is the set used when no other is active (§9.1);
  - the **Hard Endgames Set** (`hard_endgames.wpset`), 1,000 endgame puzzles
    rated 2400–2799, pure and imbalanced endgames by material (§10.5).
- **User sets**: any `*.wpset` file in `sets/` (extension matched
  case-insensitively; names starting with `.` are ignored). The app scans the
  folder on startup and watches it while running, so files can also be dropped
  in or deleted by hand. Every set that loads is recorded in `known_sets`
  (§3.7).
  - *Add* (UI): validate the file fully (§3), then copy it into `sets/`.
    Invalid files are rejected with a specific error and nothing is copied;
    so are sets whose `set_id` is already loaded, or was seen with different
    lines (§3.7). The copy keeps the source file name (leading dots
    stripped, `.wpset` appended if missing), numbered `name (2).wpset`, … if
    that name is taken (compared case-insensitively).
  - *Create* (a set the app makes, e.g. from a report, §13.16): the name the user typed
    becomes the file name `<stem>.wpset` (`set_file_name`): surrounding white space and
    leading dots are dropped, a `.wpset` suffix (any case) is taken off and written in lower
    case, and an empty stem means the caller's default name. A stem with `< > : " / \ | ? *`
    or a control character, a Windows device name before its first dot (`CON`, `PRN`,
    `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`, any case), a trailing dot, or more than 100
    characters is refused with that reason and nothing is written. A taken name is numbered
    as for *Add*, and the set is then named after the final stem, `name (2)` included. The
    file is written atomically (hidden temp file in `sets/` + `os.replace`) and registered
    in `known_sets`; a set whose `set_id` is already loaded is refused.
  - *Remove* (UI): move the file to the OS trash (Qt `QFile.moveToTrash`;
    fall back to delete after confirmation if unsupported). Remove is disabled
    for the default set.
- **History survives removal**: events are keyed by `set_id`, never by file
  path. Re-adding a removed set restores its progress.
- **Id collisions**: if two loadable sets share a `set_id`, the bundled set
  wins; among user files, the lexicographically first file name (by code
  point) wins. Losers are listed as errors in the set manager, not silently
  dropped. A file refused for changed lines (§3.7) is not loadable, so it
  never wins a collision.
- Invalid files in `sets/` are listed with their error and otherwise ignored.
  A file that cannot be read or decoded for *any* reason (I/O error, the size
  limit of §3.1, or an exception the decoder did not anticipate) is invalid;
  a damaged file never stops the scan, an import, or the app. If the sets
  folder itself cannot be listed, only the bundled sets are shown and a warning
  is logged.
- **Decoded-set cache**: decoding replays every move through legal-move
  generation, which is slow, so a payload that decoded and validated once (the
  bundled sets, user sets, openings) is kept as
  `user_cache_dir/sets/<SHA-256 of the payload, hex>.json`: JSON with `format`
  (3), `digest`, the header fields, and per puzzle the position as 14 integers
  (the pawn, knight, bishop, rook, queen and king bitboards, White's and
  Black's squares, promoted pieces, side to move 0/1 for White/Black, castling
  rights as a bitboard, en passant square or -1, halfmove clock, fullmove
  number), the setup and solution moves each as `from | to << 6 | promotion <<
  12` (square numbers a1 = 0, promotion 0 for none), the rating (`null` if
  none) and the theme names. A
  file whose payload has this digest is read from its entry instead of being
  decoded. The cache is disposable: an entry that cannot be read or parsed, or
  whose board is inconsistent (pieces overlapping, or not exactly the coloured
  squares), is logged and the file decoded (and the entry written) again; a
  failed write is logged. Reading an entry marks it used (its modification
  time, at most once a day); on startup entries unused for 90 days (older
  versions of a set) and left-over temporary files are deleted.

---

## 5. Event log (SQLite)

### 5.1 Principles

- The `events` table is **append-only**. Rows are never updated or deleted;
  triggers enforce this. There are two exceptions, both explicit user actions,
  each one transaction that lifts and restores the delete trigger, after which
  the file is vacuumed so no deleted row lingers:
  - **Erase data** (§8): every event is deleted at once, and `endgame_stats`
    is emptied too; `known_sets` is kept.
  - **Deleting a run from the History** (§8): every event of one ended run of
    one set (all events of the set whose `cycle` is one of the run's) is
    deleted. If the deleted run was the set's latest and the run before it
    was ended only by the deleted one starting (§5.4), a `run_archived`
    (`{"reason": "deleted"}`) is appended for it in the same transaction, so
    it does not become active again.

  Single events are never removed.
- **All metrics are derived from events** (§5.5). Any other table is either
  metadata (`known_sets`) or a disposable cache that can be rebuilt from
  events at any time, with one exception: `endgame_stats` (§12.12), the
  aggregates of the endgame trainer, which has no events. It holds sums per
  endgame type and role, never individual attempts, and cannot be rebuilt.
- Every attempt is recorded, including every retry of a wrong move.
- Events that belong together (e.g. the final correct move and
  `puzzle_solved`) are written in one transaction.

### 5.2 Database

- Path: `user_data_dir/trainer.sqlite3`. `PRAGMA journal_mode=WAL`,
  `synchronous=NORMAL`, `foreign_keys=ON`. With WAL, `NORMAL` syncs to disk at
  checkpoints rather than on every commit (every move is a commit, on the UI
  thread): the database is never corrupted, but a power loss or operating-system
  crash may drop the last few events (an app crash loses nothing). Schema version in `PRAGMA user_version`; migrations are
  forward-only, numbered, and run at startup, each in its own transaction
  together with its `user_version` bump. A database whose version is newer
  than the app knows is refused.
- Timestamps: `ts_ms` is Unix epoch milliseconds (UTC, wall clock);
  `utc_offset_s` is the local UTC offset in seconds at the moment of the
  event, so local days can be derived later regardless of travel or DST.
  Durations are differences of `ts_ms`, clamped at 0.

### 5.3 Schema (version 5)

Version 1 had the same tables with only the first five event types; migration
2 added `goal_reached`, migration 3 `run_archived`, migration 4 the
`endgame_stats` table (§12.12), which touches nothing else, and migration 5
the `known_sets.lines_digest` column (§3.7), `NULL` in existing rows.
Migrations 2 and 3 each rebuild `events` to widen its `CHECK` (SQLite cannot alter one): it creates the new table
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
    first_seen_ms INTEGER NOT NULL,
    lines_digest  BLOB CHECK (lines_digest IS NULL OR length(lines_digest) = 32)
                                   -- migration 5: SHA-256 of the records (§3.7)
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

CREATE TABLE endgame_stats (                       -- migration 4, §12.12
    type_id           TEXT    NOT NULL,            -- endgame type id (the index's)
    role              TEXT    NOT NULL CHECK (role IN ('attack', 'defend')),
    attempts          INTEGER NOT NULL CHECK (attempts >= 1),
    completed         INTEGER NOT NULL CHECK (completed >= 0),
    failed            INTEGER NOT NULL CHECK (failed >= 0),
    total_ms          INTEGER NOT NULL CHECK (total_ms >= 0),
    best_ms           INTEGER CHECK (best_ms >= 0), -- fastest completed attempt
    correct_moves     INTEGER NOT NULL CHECK (correct_moves >= 0),
    attempted_moves   INTEGER NOT NULL CHECK (attempted_moves >= correct_moves),
    hints_level1      INTEGER NOT NULL CHECK (hints_level1 >= 0),
    hints_level2      INTEGER NOT NULL CHECK (hints_level2 >= 0),
    featured_done     TEXT    NOT NULL,            -- JSON array: FENs of completed featured positions
    last_practiced_ms INTEGER NOT NULL,
    last_utc_offset_s INTEGER NOT NULL,
    learned_score     REAL    NOT NULL CHECK (learned_score BETWEEN 0 AND 1),
    PRIMARY KEY (type_id, role),
    CHECK (completed + failed = attempts)
) WITHOUT ROWID;
```

### 5.4 Event types

| Type | Required columns | Meaning |
|---|---|---|
| `cycle_started` | `data` = `{"program_cycle": int, "strategy": {...}}`, optionally `"start_day": "YYYY-MM-DD"` | Cycle `cycle` of the set begins on the local day of `ts_ms`, or on the planned `start_day` (first cycle of a run only, §6.2). |
| `schedule_changed` | `data` = `{"strategy": {...}}` | Strategy for the current cycle replaced from this local day on. |
| `puzzle_shown` | `puzzle_index`; for an opening optionally `data` = `{"mode": "learn" \| "practice"}` (§14.3) | Puzzle became interactive (setup move finished animating). Starts a *presentation*; its `id` is the presentation id. |
| `move_attempted` | `puzzle_index`, `shown_id`, `ply`, `move_uci`, `correct`; for a hint `data` = `{"hint": 1 \| 2}` | User played a **legal** move at solution ply `ply` (even, 0-based). Illegal moves are not events. A hint (§7 rule 9) is recorded as a wrong attempt (`correct = 0`) whose `move_uci` is the hinted solution move, tagged with its level in `data`, so it counts as a mistake in every metric. |
| `puzzle_solved` | `puzzle_index`, `shown_id` | Final correct move played. Written in the same transaction as that `move_attempted`. |
| `run_archived` | `data` = `{"reason": "deleted" \| "set_removed"}` | The set's current run ends: the user deleted the training cycle, or removed the set (§8). Its events stay; it is listed in the History. Until the next `cycle_started` there is no current cycle. Written before reasons existed (when the user restarted a set), `data` is `{}`, read as `deleted`. |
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
  before `run_archived` existed start a new run at each program restart). A
  run is *completed* once a cycle of it whose `program_cycle` is at least the
  plan's number of cycles (§6.3; the strategy of the run's last cycle) is
  complete — derived, nothing is written. The set's *active run* is the latest
  one unless it is archived or completed. Within a run `program_cycle` is the
  cycle's number as shown (§6.2).
- A run's *status*: `set_removed` if archived with that reason; else
  `completed` if completed; else `deleted` if archived (any other way); else
  active. It *ended* at its `run_archived`, or, without one, at the last
  first solve of its completing cycle (of its last cycle if it has none).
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
  that puzzle in any presentation of the cycle (a hint is one, §7 rule 9).
  **Accuracy** = first-try correct / solved.
- **Accuracy by rating band**: accuracy over the puzzles of one band solved in
  the cycle. A puzzle's band follows its rating (§3.4): Class E and below
  (under 1200), Class D (1200–1399), C (1400–1599), B (1600–1799), A
  (1800–1999), Expert (2000–2199), Master (2200 and up), and Unrated for a
  puzzle without one. A set's bands are those with at least one of its
  puzzles, in that order; a set with no rated puzzle has none.
- **Wrong attempts**: count of `correct = 0` events per puzzle / cycle / day,
  hints included.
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
current and the remaining cycles. **Every run ends**: when its last planned
cycle is complete the run is *completed* (§5.4) and no further cycle starts; the
user may instead delete it, or remove its set, which archives it
(`run_archived`). An ended run stays in the History (§8); a new run can then be
planned. There is no abandoning a cycle and no restarting a run: to start over,
the user deletes the run and plans a new one.

### 6.3 Strategies (pluggable)

A strategy is a small immutable object, registered by `kind`, with a
JSON-serialisable config:

```python
class ScheduleStrategy(Protocol):
    kind: ClassVar[str]
    def cycle_length_days(self, program_cycle: int, puzzle_count: int) -> int: ...
    def daily_quota(self, ctx: QuotaContext) -> int: ...      # default below
    @property
    def planned_cycles(self) -> int: ...                      # the run ends after these
    def to_config(self) -> dict[str, object]: ...             # includes "kind"
    @classmethod
    def from_config(cls, config: Mapping[str, object]) -> Self: ...
```

Built-in strategies:

| `kind` | Config | Cycle length | Quota |
|---|---|---|---|
| `halving` (**default**) | `{}` | 28, 14, 7, 4, 2, 1 days | default |
| `fixed_days` | `{"days": d, "cycles": n}` | `d` every cycle | default |
| `fixed_per_day` | `{"per_day": k, "cycles": n}` | `ceil(puzzle_count / k)` (nominal) | `min(k, remaining)` |
| `custom` | `{"days": [d1, d2, …]}` | `d_n` for cycle *n* | default |

Every strategy plans a fixed number of cycles (`planned_cycles`): `"cycles"`
for `fixed_days` and `fixed_per_day` (always written), the list length for the
others (6 for `halving`). A `fixed_days` or `fixed_per_day` config without
`"cycles"` (recorded before it was required) plans 6. The run ends when the
last planned cycle is complete (§6.2). All day counts
MUST be in `[1, 3650]`, `per_day` in `[1, 1_000_000]` and `cycles` in
`[1, 100]`; `custom` lists MUST have 1 to 100 entries. Configs with unknown
keys or an unknown `kind` are rejected.

A plan's *rows* (`scheduling.plan_rows`) are its planned cycles, each with its length in days and its puzzles per day:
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
7. Puzzles are presented strictly in set order (§5.5 "Next puzzle"; openings: §14.5). There is
   no skip or reveal in v1 (outside review, §7.1, free play, §7.3, and the opening
   modes, §14.5).
8. Closing the app mid-puzzle loses nothing already recorded; on return the
   puzzle is presented afresh from the pre-setup position.
9. **Hint**: while the user is to move at the live position (§7.2) and the
   board takes moves, "Hint" in the panel reveals the solution move in two
   levels: the first click highlights the piece to move (yellow), the second
   highlights it and draws the move as an arrow (blue). Each hint replaces the
   board's annotations; the user's next move clears it as usual (§8). Each
   level revealed for a move is recorded once, as a wrong attempt of the move
   due (§5.4: `move_attempted(correct=0)` with `data = {"hint": level}`), so a
   hint is a mistake: the puzzle is not first-try correct, and in an opening
   the attempt has a mistake (§14.3). Asking again after level 2 shows it again
   and records nothing; the next move starts again at level 1. The status line
   is unchanged (an opening in practice mode does not name the move). In
   review (§7.1) and free play (§7.3) hints work the same and record nothing. Endgames have their
   own hints with the same two levels (§12.11).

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
   throughout), **Back to statistics** and *Open in analysis board* (§15.6).
3. **Show solution** (while unsolved) plays the rest of the line, both
   sides, at the normal pace: each move animated with `animation_ms`,
   `opponent_reply_delay_ms` between moves. Input is blocked meanwhile and a
   queued premove is dropped.

### 7.2 Move navigation

In training, in review and in free play the user can step through the moves shown so far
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

### 7.3 Free play

Any set can be played without training it: its puzzles in random order,
recording nothing. A free-play session, like a review (§7.1), holds the set and
a clock but **no event store**: no events, no change to statistics, quota,
cycles or the daily goal, no `goal_reached`, and it neither needs nor starts a
run. It does not change `active_set_id` (§9.1).

1. Puzzles come in *rounds*. A round is a fresh random order of the whole set,
   so no puzzle comes twice before every other one has come once; after the
   last one the next round starts. A new round never starts with the puzzle
   that ended the previous one (unless the set has only one). Each session
   starts a new first round; nothing about the order is kept.
2. Each puzzle is presented and solved by §7 rules 1–6 (premoves and hints
   included); moves are judged but not recorded.
3. A solve advances to the next puzzle as in training (`auto_advance`, else
   "Next"). **Show solution** (while unsolved) plays the rest of the line as in
   review (§7.1 rule 3); the puzzle then stays until "Next".
4. Leaving free play (back, the sidebar) simply ends it.

---

## 8. User interface

- **Navigation**: one main window: a *sidebar* down the left edge and the
  current screen beside it. The screens are the *home screen*, the *solving
  view*, the *statistics view*, the *History* (ended training cycles), the *opening training* page, its libraries and the *opening
  statistics* page (§14.4, §14.6, §14.9), the *endgame training* page, the *endgame
  statistics* page, the *player evaluation* page (§13.12) and the *analysis board* (§15). The app
  starts on the home screen; opening a set (training it, or playing it freely,
  §7.3) switches to the solving view, a card's "Statistics" button to that
  set's statistics view, and the History button to the History. Each has a
  "← Puzzle sets" button (or the platform Back shortcut) that returns home
  (the statistics of a run opened from the History return there instead). Leaving a puzzle unfinished is
  allowed; it is presented afresh next time (§7 rule 8). Opening a set to
  train it makes it the `active_set_id` (§9.1); free play does not. The *settings dialog* opens from the
  sidebar's gear and from Ctrl+, (Cmd+, on macOS) on any screen; the *About
  dialog* from the sidebar's question mark. A puzzle's play button in the statistics opens it
  in the solving view in *review* (§7.1); its back button (and the platform
  Back shortcut) returns to the statistics with the tab, scroll position,
  sort and filter as they were left.
- **Startup**: only the home screen and the solving view are built when the window opens
  (the analysis board's PGN and engine code, player evaluation's network code and the
  tablebase code are not even imported); every other page is built the first time it is
  shown, and from then on kept for the run of the app, as if built at startup. Erasing the
  history (§5.1) refreshes the pages built so far; the others read the log when built.
- **Quitting**: closing the window cancels every worker thread (downloads, checks, report
  jobs, profile fetches) and waits a few seconds for each to stop. A worker still blocked
  then (a network read cannot be interrupted) is detached from the window and left to end
  on its own; the window closes, and the process exits once the worker has ended, or after
  60 s at most without further cleanup. A running thread is never destroyed (Qt would abort).
- **Sidebar**: at the top, one item per page, each an icon and a label:
  "Puzzle sets" (the home screen; also marked while the History shows, or the
  statistics or the solving view shows a puzzle set), "Opening training" (§14.4; an open book;
  also marked while the solving view shows an opening or the opening
  statistics show), "Endgame training" (the endgame page, §12.13, or,
  until the tablebases are downloaded, only the prompt to download them, §12.10;
  also marked while an endgame session or the endgame statistics show) and,
  below a thin horizontal divider that sets it apart from the three training pages,
  "Evaluation" (§13.12; a bar chart with a rising line) and "Analysis" (§15.3; a magnifying
  glass). The current page's item is marked with a
  filled background, an accent bar on its left edge and a bold label.
  Activating an item shows that page from its start (the home screen, not
  the statistics), also when it is already marked (except Analysis, which keeps its
  analysis and shown position, §15.3); leaving the solving view
  this way leaves the puzzle unfinished and ends a review. At the bottom,
  two icon buttons with tooltips: the settings gear ("Settings") and a
  question mark ("About"). The sidebar is always shown; while the solving
  view and the endgame session view show (training, review, or an endgame session) it collapses
  to its icons, animated, with the page labels moved to tooltips and the
  bottom buttons stacked. Keyboard: Tab reaches the items after the current
  screen's controls, ↑ / ↓ move between them (wrapping), Space, Return or
  Enter activate one; a focus ring is shown only for keyboard focus. Every
  item has its label as its accessible name.
- **Home screen** (also the set manager, §4.2): two sections, each listing
  sets in the same order (the bundled sets first, in §4.2 order, then user sets in
  file-name order).

  **Training cycles** (top), with a **History** button beside its title (the
  History page, below): one card per loadable set with an active run (§5.4).
  A run that has ended (completed, deleted, or its set removed) has no card;
  it is in the History. Without any card, a hint says how to begin: "Plan
  training cycle…" in a set's menu under Puzzle sets. Each card shows the set
  name, puzzle count and source (built-in or file name); the current cycle
  ("Cycle *n* of *planned*", numbered within the run, §6.2) and puzzles solved
  in it; the cycle day ("Day *d* of *length*", day 1 being the cycle's start
  day, with how far past the deadline it is), "Starts on *date*" before a
  planned start, or that the cycle is complete; and today's progress against
  the quota (§6.4) with a progress bar. The primary button reads:
  - "Start" (nothing solved yet in the cycle), "Start early" (before the
    planned start day; its tooltip says when the run starts) or "Continue":
    opens the set.
  - "Start cycle *n*" when the cycle is complete (and the plan has more):
    starts the run's next cycle and opens the set.

  A "Statistics" button opens the statistics view on the active run. The card
  menu offers "Edit plan…" (the plan dialog for the run's current and
  remaining cycles) and "Delete training cycle…": it asks first ("Delete the
  training cycle of *set*?", explaining that the set stays and the run moves
  to the History), then archives the run (`run_archived`, reason `deleted`).
  The card goes; a new run can be planned from the set's row. The active
  set's card is highlighted and has keyboard focus.

  **Puzzle sets** (below, with "Import set…" beside its title): a table with
  one row per loadable set, trained or not: the set name (its puzzle count
  and source as the tooltip), a round green play button that starts free play
  (§7.3; tooltip "Play the puzzles in random order. Nothing is recorded.",
  accessible name "Play *set*") and a menu offering "Plan training cycle…"
  (only without an active run, as a set has one run at a time: it opens the
  *plan dialog*; confirming records the run and returns to the home screen
  with the set's new card ready — **planning never opens the set straight
  away**) and "Remove set" (disabled for the bundled sets; confirmed). Removing
  a set with an active run also ends the run (`run_archived`, reason
  `set_removed`, once the file is gone; the confirmation says so); the run is
  in the History, and re-adding the file brings the set back without an
  active run. A file deleted outside the app ends nothing: its runs stay as
  they are. When the active set has no card, its row's play button has the
  keyboard focus. "Import set…" opens a file picker and adds the file (§4.2);
  a refused file is reported with its error. Files in `sets/` that do not
  load are listed under "Not loaded" with their error and a Remove button.
  The screen rescans when shown and when the sets folder changes.
- **History**: "← Puzzle sets" (or the platform Back shortcut) returns home;
  the sidebar marks Puzzle sets. A table, newest first (by start), with one
  row per ended run of every puzzle set (§5.4: completed, deleted, set
  removed) and per active run of a set whose file is no longer in `sets/`
  (it cannot have a card); runs of openings (§14.5) are never listed. An
  opening is recognised as one loaded by the opening library, or by a
  presentation with a mode (§14.3). Columns: the set's name (as last loaded),
  started (date and time the run was planned: its first `cycle_started`),
  ended (date, §5.4; "—" while active), cycles (complete / planned), status
  ("Completed", "Deleted", "Set removed", "Set file missing") and the
  accuracy of the run's last cycle ("—" with nothing solved in it), then a
  "Delete…" button. A row whose set is not loaded says in its tooltip that
  its puzzles cannot be replayed. Clicking a row opens the statistics view on
  that run; its back button reads "← History". "Delete…" asks first ("Delete
  this training cycle of *set* for good?", saying it cannot be undone), then
  deletes the run's events (§5.1); an active run cannot be deleted. Without
  any row the page says no training cycle has ended yet. The rows are read
  again each time the page is shown.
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
  each time it is opened. It shows one *run* (§5.4): the active run when
  opened from a card ("← Puzzle sets" returns home), the chosen run when
  opened from the History ("← History" returns there). Cycles are numbered
  within the run, both tabs cover only its cycles, and cycles are compared
  only with the previous cycle of the same run. For a set that is not loaded
  (its file is gone) the figures come from the log alone: a note says its
  puzzles cannot be replayed, the puzzle table has no play buttons, and the
  tier filter and the accuracy-by-band chart are left out.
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
    in the selected cycle. A column chart shows the selected cycle's accuracy
    by rating band (§5.5), one column per band of the set, each labelled with
    its percentage ("—" with nothing solved in the band) and crossed by a line
    at the previous cycle's accuracy in that band (none for the run's first
    cycle or a band with nothing solved then); the tooltip names the band's
    range and both cycles' first-try and solved counts. It is left out for a
    set with no rated puzzle. Below, the selected cycle is compared with the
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
- **Endgame statistics**: the endgame statistics (§12.12) on a page of their
  own, opened by the "Statistics" button beside the endgame training page's
  title (§12.13); "← Endgame training" (or the platform Back shortcut)
  returns to that page. The figures are read again each time the page is
  shown and after "Erase data". A "Sort by" selector (any of the figures,
  default the learned score) with a button that reverses the order sits above a vertically
  scrolling list with one heading per rating band (Unrated, then Class E to
  A, then Expert; bands with nothing played are left out, and a type no
  longer in the catalog goes last under "Other") and under each heading one
  *card* per endgame type and task (Win / Hold the draw). A card shows the
  type's name and the task, and below them the figures, each with a small
  caption: attempts, completed, failed, accuracy, learned score, average and
  best time, hints, featured positions completed and the day last
  practiced. The figures flow left to right and wrap onto further lines when
  the width runs out, so the list never scrolls sideways. Choosing a sort
  orders the cards within each band (the bands keep their order); the
  natural direction is weakest or quickest first, except attempts,
  completed, failed, hints, featured and last practiced, which start with
  the biggest. Percentages are whole numbers, but 100% only ever means
  exactly 1.0. Before anything was played it says so.
- **Solving view**: the board on the left (square, resizes with the window,
  keeps aspect ratio, slightly rounded corners) and a side panel on the
  right, centred together in the window with the panel as tall as the board.
  Narrow windows MAY stack the panel below the board.
- **Panel**: a card; back to the home screen; set name; cycle ("Cycle *n* of
  *planned*") with its due date (or planned start); today's quota and progress; puzzle number (overall and "section
  label #n") and, below it, the puzzle's rating ("rated *r*") if it has one (§3.4); status line ("Your move", "Wrong — try again", "Solved");
  elapsed-time display; a centred row of four arrow buttons painted in code
  (first, previous, next, live; §7.2; keys Home, ←, →, End) directly above
  the controls; controls (Hint, §7 rule 9; Next, start the next cycle of the
  run once complete). The solving view never starts a run: without one it says to plan
  the cycles on the home screen. Solving the last puzzle of the run's last
  planned cycle ends the run (§6.2): the status line says "Training cycle
  complete!", the cycle line that it is in the History, and there is no Next
  (and no daily-goal popup). In review (§7.1) the panel instead shows a
  "Review · #*n* · *set*" label and a note that nothing is recorded, hides
  the cycle, today's progress and Next, and offers Show solution, Reset and
  (once solved) Back to statistics; its back button reads "← Statistics". In
  free play (§7.3) the panel shows a "Free play" label, the same note, and how
  far the round is ("*n* of *N* puzzles this round") instead of the cycle and
  today's progress; it offers Hint, Show solution (while unsolved), Next and
  *Open in analysis board* (§15.6); its back button reads "← Puzzle sets".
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
  premove (§7 rule 3a) and starts no annotation. A view may also put *fixed arrows* on the
  board (the analysis board's move review, §13.12): drawn as arrows in the annotation
  colours or a brown only they use (the book's move, §13.12), below the user's, and untouched by the user's clicks and drawing; they go with a
  new position.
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
  loudness is balanced by a fixed gain per effect. `sound_volume`
  (§9.1, percent) scales every effect at play time by (volume / 100)², so
  the slider sounds even; 0 plays nothing. Both gains are applied together the first
  time an effect plays at a volume, and the result is kept. The sounds load in a
  background thread while the window is built; one asked for before they are ready is
  skipped. Overlapping
  effects are mixed, not cut off. Playback uses miniaudio (PySide6-Essentials
  has no audio module) on the default output device, opened on the first sound
  and stopped after 3 s of silence. Without a usable device the app stays
  silent and logs one warning; sound never blocks or fails a puzzle.
- **Appearance**: every platform uses the same Qt style (Fusion) with the
  app's own light and dark palettes and one accent colour, so the app looks
  alike everywhere. `app_theme` (§9.1) picks the palette; `system` follows the
  operating system's colour scheme, including when it changes while the app
  runs. The accent is `board_theme.accent` (§9.1) and follows it live: the
  sidebar's current tab, primary buttons (Continue, Train, Play), the active
  set's border, table row selections, play triangles, toggle switches, segmented
  choices, combo-box selections, slider fills, swatch selection and focus rings.
  Text on it is white, or dark on a light accent. Progress bars, chart marks, the
  endgame score ring and the "correct" status stay a fixed green. Controls that would otherwise need image files (move navigation
  arrows, toggle switches, combo-box arrows) are painted in code; the
  sidebar's icons (puzzle piece, open book, king, bar chart, gear, question mark) are line-art SVGs
  written in code and drawn in the palette's button-text colour, so they
  follow the light and dark looks.
- **Settings dialog**: a non-modal window with tabs along the top, left to
  right: **General** (*Appearance*, *Sound*, *User Agent*, *Danger zone*), **Board** (with a
  preview board), **Moves** and **Evaluation**. A tab that is too tall scrolls
  down. The dialog keeps its tab while the app runs.
  - *Pending changes*: edits are pending — shown in the controls and the
    preview board, but neither saved nor applied — until **Apply** saves
    them all at once (§9.1) and the app applies them. Buttons at the bottom,
    below the tabs and shared by all of them: **Reset**, **Apply**, **Close**. Apply is disabled (greyed out) while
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
    language by its own name (§8.1); *Streamer mode* — "Hide usernames"
    (`streamer_mode`, §13.3).
  - *Board*: colour presets shown as swatches — Ocean (the default,
    `#f6f5f4` / `#3584e4`), Brown (`#f0d9b5` / `#b58863`), Green, Blue, Slate,
    Purple, Coral — then a
    *Custom* swatch: the custom pair split diagonally (light top-left, dark
    bottom-right) with an eyedropper icon (an SVG drawn in code) centred on
    it. Clicking it selects Custom; the light square, dark square and accent
    colour pickers are shown only while Custom is selected. A preset's accent is
    its dark square colour; a custom accent equal to the dark squares follows
    them when the dark colour changes. The board uses `board_theme`; the
    custom colours are remembered in `custom_board_theme`, so switching to a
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
  - *Sound*: `sound_enabled` ("Play sounds") and a *Volume* slider for
    `sound_volume` (0–100 %, steps of 5), which edits like the move sliders.
    While sound is off the slider looks disabled but stays usable: grabbing
    or moving it turns `sound_enabled` back on, and setting a volume plays
    the *move* sound at that volume as a sample (even before Apply).
  - *User Agent* (§13.7): one line, `chess-trainer/{version} (user: [username]; contact:
    [email])`, the version from `chess_trainer.__version__` and two text fields with the
    hint texts "username" and "email" (no bundled values; at most 100 characters each),
    which edit `user_agent.username` and `user_agent.email` as pending edits. Below it, when
    a field has a character the User-Agent cannot carry, the problem in red, and a note that
    the line is sent with every request to Chess.com and Lichess and that player evaluation
    downloads nothing until both are filled in. Reset keeps both fields.
  - *Evaluation* (§13):
    - *Players*: the user's accounts (§13.3), each with a platform badge (a
      coloured square with a pawn, drawn in code; not the sites' logos), the
      first marked "(default)". Reorder by dragging or with Move up / Move
      down; **Remove…** asks "Remove {name} ({platform})?" with Remove (the
      default: cached games and reports are kept), Remove and delete data
      (the player's cached games, coverage and reports), and Cancel. Below,
      the add row: a username field, Chess.com / Lichess radios and **Add
      player**. Adding checks the account with the platform in the
      background (controls disabled meanwhile) and says why it was refused:
      no such account, closed, closed for breaking the rules, already listed
      (checked before asking the platform, and again by the platform's id),
      the platform unreachable or asking to slow down (try later), network
      access not set up (the `UserAgentError` text and where to fill in the User Agent),
      or another failure. The
      add widget is the one the player page's onboarding uses too (§13.12). Player edits act at once,
      outside Apply; a shared player list announces every change (also
      changes saved elsewhere) so pages that show players follow.
    - *Downloads*: Ask, Always or Never (`player_eval.download`).
    - *Stockfish*: the engine's path (empty: `stockfish` on `PATH`) with
      Browse…, and below it the engine that would be used or why there is
      none; *Engines* and *Threads* (each 0 = Automatic) and *Search depth*.
  - *Danger zone*: **Erase data** asks "Are you sure?", explaining that all
    progress history, cycles and endgame statistics will be permanently
    deleted while settings and puzzle sets are kept; Cancel is the default.
    Confirming erases the whole event log and the endgame statistics at once
    (§5.1) and every view rereads them; it is an action, not a pending edit.
  - Not in the dialog: `active_set_id` (set by opening a set),
    `rollover_hour`, `wrong_move_display_ms`, `language_picker_shown`,
    `player_eval.engine_multipv` and `window`.
- **About dialog**: the app icon, name, version and a one-line description;
  links to the user puzzle-set and piece-set folders (§4.1); and every bundled
  asset and library with its author, licence (SPDX) and source (§9.3). Asset
  credits are read from the assets' own metadata where they have it (the
  `.wpset` metadata of each bundled set and each bundled opening, §14.2,
  piece-set manifests, including installed user piece sets); the sounds and icon, which have none, use constants that
  match their `LICENSE.md`. Library versions are read from the installed
  distributions.
- **Startup failure**: if the app cannot start (a damaged bundled set,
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
defaults. A file that cannot be written (read-only folder, full disk) is a logged
warning too: the change still applies until the app quits.

```json
{
  "schema_version": 1,
  "active_set_id": "c7f4…-…",
  "piece_set": "cburnett",
  "board_theme": {"light": "#f6f5f4", "dark": "#3584e4", "accent": "#3584e4"},
  "custom_board_theme": {"light": "#eaedd0", "dark": "#5b7aa8", "accent": "#5b7aa8"},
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
  "sound_volume": 100,
  "rollover_hour": 4,
  "app_theme": "system",
  "language": "en",
  "language_picker_shown": true,
  "streamer_mode": false,
  "player_eval": {
    "players": [{"platform": "lichess", "username": "Me", "platform_id": "me"}],
    "download": "ask",
    "engine_path": null,
    "engine_count": 0,
    "engine_threads": 0,
    "engine_depth": 14,
    "engine_multipv": 3
  },
  "analysis": {"lines": 3, "engine": true, "best_arrow": true},
  "user_agent": {"username": "", "email": ""},
  "window": {"geometry": "<base64 QByteArray>", "state": "<base64>"}
}
```

`active_set_id` is the canonical lowercase UUID string, or `null` for the
default set (any other set, bundled or not, is stored by its id); it is the set most
recently opened from the home screen (§8). Per-set schedule strategy is **not** a setting; it lives in the
event log (§5.4).

Valid values: booleans are JSON `true`/`false` only; every `*_ms` value is an
integer in `[0, 60000]` (`0` means "at once" for delays and "no animation" for
`animation_ms`); `rollover_hour` is an integer in `[0, 23]`; `sound_volume` (default `100`) is an
integer percentage in `[0, 100]`, kept while `sound_enabled` is false; `app_theme` is one of
`"system"` (follow the operating system's colour scheme), `"light"` or `"dark"`;
`language` is a language code (§8.1; default `"en"`); `language_picker_shown` (default
`false`) records that the first-launch language picker has been shown; `streamer_mode`
(default `false`) masks names on screen (§13.3);
`piece_set` is a piece-set id (§9.2); `board_theme` has the keys `light`, `dark` and `accent`
(the app's accent colour, §8), each `#rrggbb`; a missing `accent` (older files) means the
`dark` colour, and it is always written; `custom_board_theme` is `null` (default: no custom pair yet) or like
`board_theme`, the user's custom colours kept while a preset is in use (§8).
`player_eval` is an object: `players` (§13.3), `download` one of `"ask"` (default),
`"always"`, `"never"` (§13.11), and the engine settings of §13.10 (`engine_path` a non-empty
string of at most 4096 characters or `null`; `engine_count` 0–64; `engine_threads` 0–256;
`engine_depth` 1–30;
`engine_multipv` 1–10). An invalid value inside it falls back to its default like any other
setting; its unknown keys are kept; a `player_eval` that is not an object is replaced on the
next save. `analysis` is an object (§15.4): `lines` 1–5 (default 3), the engine lines shown;
`engine` (default `true`), the engine toggle; `best_arrow` (default `true`), the best-move
arrow; invalid values and a non-object `analysis` are handled as in `player_eval`.
`user_agent` is an object (§13.7): `username` and `email`, each a string of at most 100
characters (default `""`: the app bundles no values), handled like `player_eval`. The
settings dialog's engine settings apply to both boards; `lines` is set in the analysis board's
engine box, `best_arrow` in its menu. `window` belongs to the UI and is kept as-is. An unknown or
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
- The bundled puzzle sets are derived from the Lichess puzzle database
  (CC0-1.0); their `.wpset` metadata records `license` and `source`. The bundled
  openings (§14.2) are original to this project (CC0-1.0); their metadata
  records `license`.
- Assets without a verified licence MUST NOT be committed.
- The About dialog (§8) shows these licences, and those of the libraries the
  app runs on, to the user.

---

## 10. Set builder (`wpset` CLI)

A Qt-free command-line tool (`chess_trainer.setbuild`, installed as
`wpset`) builds `.wpset` files. It is how every set is produced; the bundled
sets come from its library, driven by their build scripts (§10.4, §10.5). Inputs may be plain or `.zst`-compressed UTF-8.

```
wpset from-lichess INPUT… -o OUT [options] [--rating-tiers SPEC]
wpset from-pgn     INPUT… -o OUT [options] [--setup-move auto|first-move|synthesize]
wpset info FILE… [--list]
```

Common options: `--name`, `--set-id ID` / `--new-id` (below), `--tier`, `--section-size N`, `--limit N`, `--strict`, the
§3.3 metadata keys (`--author`, `--description`, `--license`, `--source`,
`--created`) and `--meta KEY=VALUE`. No metadata is filled in implicitly, so
the same input and `--set-id` always give the same payload. All text is
NFC-normalised. Entries that cannot be converted are reported on stderr and
skipped (`--strict`: the build fails instead).

**Set id.** `--set-id ID` uses that id; `--new-id` a new v4 UUID. Without
either, if `OUT` exists and is a readable set, the build keeps its id when the
new lines keep the old ones as §3.7 allows (the same records, or for an
opening — metadata `opening.side` — the same records followed by new ones),
and says so; otherwise the build fails with an error naming the first
differing or removed line and suggesting `--new-id`, and `OUT` is left
untouched. If `OUT` does not exist, or cannot be read as a set (a note on
stderr), the set gets a new v4 UUID. `--set-id` and `--new-id` are mutually
exclusive.

### 10.1 Lichess puzzle CSV

Rows of the Lichess puzzle database (`PuzzleId,FEN,Moves,Rating,…`; the header
row is optional). `FEN` is the pre-setup position and `Moves` is UCI: the first
move is the setup move, the rest the solution. This matches §3.4 directly.
`Rating` and `Themes` (space-separated), where present, become the puzzle's
rating and themes (§3.4), so a Lichess set is written as version 1.1.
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
  and `source_sha256` (SHA-256 of the input file). Every puzzle carries its
  `Rating` and all its `Themes` (§3.4).
- The script verifies the encoded set against the CSV rows (position, moves,
  rating, themes) and refuses to replace a bundled file holding the same
  `set_id` with different lines (§3.7): a new Lichess dump or recipe change
  that picks other puzzles needs a new `set_id`.
- History: first published 2026-10-03 as version 1.0 without ratings or
  themes; republished as 1.1 with them, from the same CSV (same
  `source_sha256`) and the same lines (lines digest `d3dd6dea…`), so progress
  carries over. Later renamed from "Lichess Woodpecker Set" to "WP Puzzle Set"
  (header only, same `set_id` and lines).

### 10.5 Hard Endgames Set

The bundled `resources/sets/hard_endgames.wpset` is built by
`scripts/build_hard_endgames_set.py` (selection logic in `setbuild.endgame_mix`) from the
same CSV as the default set. The recipe — family quotas, thresholds, seed, `set_id` — is a
constant in that script:

- **Candidates**: theme `endgame`, `Rating` 2400–2799, ≤ 9 solution plies,
  `RatingDeviation` ≤ 80, `Popularity` ≥ 90, `NbPlays` ≥ 1000. No motif theme is required
  (endgame technique often has none).
- **Families**: Lichess's `endgame` tag also covers positions with queens and rooks on both
  sides, and its endgame-type tags are inconsistent, so each candidate is classified by the
  non-pawn material of the position the user sees (after the setup move). Each side's
  pieces are written in `QRBN` order, the stronger side (by value Q 9, R 5, B/N 3, then
  piece count, then letters) first:

  | Family | Material | Puzzles |
  |---|---|---|
  | rook | R v R, RR v RR | 150 |
  | pawn | K v K | 120 |
  | bishop | B v B | 70 |
  | knight | N v N | 70 |
  | queen | Q v Q | 70 |
  | rook + same minor | RB v RB, RN v RN | 70 |
  | rook v minor | R v B, R v N | 120 |
  | extra piece / exchange | any other balance with a rook and no queen, e.g. RB v R, RR v RB, BN v R | 100 |
  | knight v bishop | N v B | 80 |
  | queen v other pieces | a queen on one side only, e.g. Q v R, RR v Q, Q v RB | 80 |
  | rook + minor, B v N | RN v RB | 70 |

  Not in any family: more than two pieces a side, queens with any other piece on both
  sides, a piece against bare pawns, and minor pieces only (other than the named ones).
- **Selection**: per family, in the table's order (pure endgames first), candidates are
  visited in `selection_key` order (seed NUL `PuzzleId`, as §10.4). The rating band is
  split into 4 equal bins; a first pass takes at most ⌈quota / 4⌉ from each bin, a second
  tops the family up from any bin. The §10.4 checks apply across the whole set (replays,
  no alternative mate, no repeated game or position). A family that cannot be filled is
  an error.
- **Order and sections**: one tier, "Endgames"; ascending rating, then `PuzzleId`,
  families interleaved; sections of 50 labelled "Endgames <n>". Metadata and verification
  as §10.4, including the refusal to change a published `set_id`'s lines.
- History: first published 2026-10-20 (lines digest `a45acc5e…`).

---

## 11. Packaging

Stand-alone builds are made with PyInstaller from the checked-in specs in
`packaging/` (build instructions in the README). PyInstaller cannot
cross-compile, so each OS builds its own.

- `chess-trainer.spec`: the windowed app as one folder (not one file:
  it starts faster and keeps Qt's LGPL libraries replaceable), plus a `.app`
  bundle on macOS. It collects every file under `resources/` (read with
  `importlib.resources`, §4.1) and the runtime libraries' distribution
  metadata (for the About dialog's versions). The executable icon comes from
  `resources/icons/app.png`, converted to `.ico` / `.icns` by PyInstaller
  with Pillow. Unused weight is left out: zstandard's cffi backend, Qt's QML
  modules and Qt's translations (the app's own texts are in its language
  files, §8.1, which are collected with `resources/`).
  On Linux the spec also copies `packaging/linux/install.sh`,
  `uninstall.sh` and the icon (as `chess-trainer.png`) into the output
  folder. `install.sh` installs for the current user without root: it copies
  the folder to `~/.local/opt/chess-trainer/`, replacing an earlier
  install (and removing one made under the old name, `chess-puzzle-trainer`,
  with its desktop entry), and writes `chess-trainer.desktop` to
  `$XDG_DATA_HOME/applications` (default `~/.local/share/applications`).
  The app sets its desktop file name to `chess-trainer` so the
  desktop matches its windows to that entry. `uninstall.sh` removes the
  install folder and the entry, and never the data or settings directories
  (§4.1).
- `wpset.spec`: the `wpset` CLI (§10) as a single console executable, without
  Qt.
- Build-only dependencies are the `build` extra (`pyinstaller`, `pillow`).

---

## 12. Endgame training

Endgame training drills theoretical endgames (KPvK opposition, KRvK, Lucena,
…) against a perfect opponent backed by Syzygy tablebases. This section fixes
the design: the tablebase service (§12.3-§12.8), the dev fetch script
(§12.2), the position pipeline (§12.9), the table pruning and download (§12.10), the session
(§12.11), its statistics (§12.12) and the page that picks an endgame type and role (§12.13).

### 12.1 Decisions

1. **One download, then offline.** The tablebases are Syzygy WDL+DTZ tables of
   at most 5 pieces, exactly those reachable from the bundled endgame positions
   through captures and promotions (§12.10, about 950 MB). They are *not*
   bundled: the app bundles only their manifest, and the user downloads the
   files once, from the page that needs them, into `user_data_dir/tablebases/`
   (§4.1). That download is the app's only network access, it happens only when
   the user asks for it, and it is verified against the manifest. There is no
   chess engine.
2. **Content is pregenerated.** Scripts in `scripts/` write one compressed
   position file per endgame *type* into `resources/endgames/` (20-100
   positions each), plus an index (§12.9). A type is one rating band plus one
   material (e.g. Class A `KPvKP`) and holds several *themes*; each stored
   position carries the id of the theme that produced it, its role and its
   goal, and the app does not tell the user which theme a position belongs
   to. The app never generates positions.
3. **Difficulty is the rating band, nothing else.** Each band has its own
   groups and themes (e.g. KPvK simple opposition in Class E; distant and
   diagonal opposition in Class D). There is no per-position or adaptive
   difficulty.
4. **Variety at load time.** The app randomly applies a horizontal file flip
   and/or a colour swap to each stored position; with a colour swap the board
   orientation follows the user's side. Stored positions are canonical: the
   stronger / task side is White, and positions are deduplicated under these
   symmetries.
5. **Judging.** A user move is correct iff it preserves the game-theoretic
   result of the user's side under the 50-move rule (§12.5). Every such move
   is accepted.
6. **Progress.** Winning goals have a move budget, stored per position and
   derived from the tablebase-optimal length against best defence. Exceeding
   it fails the attempt, with an explanation.
7. **Opponent.** When the user is winning, the opponent plays the *longest
   resistance* (best result, then maximal DTZ, random tie-break). When the
   user is defending, the opponent plays its *trickiest try* (§12.7). Both
   take a seedable `random.Random`.
8. **Out of scope for v1:** anything needing 6 or more pieces. Statistics
   store aggregates only, never individual runs.

### 12.2 Dev-only table fetching

`scripts/fetch_tablebases.py` downloads the full 3-4-5 piece WDL+DTZ set (290
files, about 1 GB), or the named tables / files, into `data/syzygy/`
(gitignored), the *dev cache*. It resumes interrupted downloads (`*.part`) and
verifies every file against the committed manifest `scripts/tablebases.sha256`
(`sha256sum` format). The first full fetch creates the manifest; later full
fetches add entries only for files it does not list, and a mismatch deletes
the file and fails. It is dev-only; the app's own download (§12.10) is separate
code in `tablebase/store.py`.

Source: `https://tablebase.lichess.ovh/tables/standard/`, directories
`3-4-5-wdl/` (`*.rtbw`) and `3-4-5-dtz/` (`*.rtbz`). (There is no combined
`3-4-5/` directory.) The server's `3-4-5-dtz-nr/` set is not used.

### 12.3 Tablebase service

`chess_trainer.tablebase.TablebaseService(directory)` (Qt-free) reads
the tables in `directory`: the app passes the user's downloaded folder
(§12.10), scripts and tests pass the dev cache. A table counts as available when both
its `.rtbw` and `.rtbz` file exist. Files are opened lazily.

- `supports(board)` is true iff the board is valid, has no castling rights and
  every table it may need is available. "Needed" is the position's own table
  plus every table reachable by captures and promotions
  (`chess.syzygy.all_dependencies`). Positions with insufficient material need
  no table.
- `result(board)`: `Result.WIN` / `DRAW` / `LOSS` for the side to move, §12.5.
- `probe_wdl(board)`, `probe_dtz(board)`: the raw Syzygy values (clock-blind,
  python-chess conventions); checkmate is WDL -2 / DTZ 0, stalemate and
  insufficient material are 0 / 0.
- `classify_moves(board)`: `MoveEval(move, result, dtz)` for every legal move,
  in `board.legal_moves` order. `result` is for the mover, judged on the
  position the move leads to with its updated halfmove clock. `dtz` is signed,
  mover's point of view: the DTZ the position would have if that move were
  best. A zeroing move counts 1 ply (101 when it leads to a cursed win or blessed
  loss, so that it stays above 100), other moves 1 + the DTZ of the child; the
  sign follows the tablebase, so a cursed win keeps a positive `dtz` above 100
  while `result` is `DRAW`. Smaller is always preferable (faster win, longer
  resistance).
- `result_preserving_moves(board)`: the moves achieving the best result among
  the legal moves. It equals `result(board)` except where DTZ rounding puts a
  win exactly on the 50-move boundary (python-chess documents DTZ as possibly
  off by one ply).
- `best_defense(board, rng)`, `trickiest_try(board, rng)`: §12.7; they return
  a `MoveEval`, or `None` when there is no legal move.
- Checkmate (loss for the mated side, a mating move is a win with `dtz` 1),
  stalemate, insufficient material and en passant (probed by python-chess,
  including its effect on DTZ) are handled exactly.
- A position the service cannot judge yields a typed `Unsupported(reason,
  detail)` (`INVALID_POSITION`, `CASTLING_RIGHTS`, `MISSING_TABLES`) from every
  method; `MissingTableError` never reaches callers.

Thread safety: python-chess probes are thread-safe on distinct board objects
but `probe_dtz` pushes and pops moves on its argument, so the service probes a
private copy of every board it is given. It has no other mutable state, so one
instance may be shared between threads.

### 12.4 Table files

Standard Syzygy files, named as in python-chess (`KRPvKR.rtbw`, `.rtbz`). Pawnless
and pawnful tables are both used. The bundled subset is chosen by §12.10. Its licence is
not verified (the Syzygy generator is GPL-2.0 and the probing code unrestricted, but
no licence for the table data was found). The app does not redistribute the files: the user
downloads them from the Lichess tablebase server, which `THIRD_PARTY_NOTICES.md` credits.

### 12.5 Judging and the 50-move rule

Syzygy values assume the halfmove clock is 0. The service turns a raw DTZ `d`
at halfmove clock `c` into a result for the side to move:

- `0 < d <= 100` and `c + d <= 100`: **WIN**;
- `-100 <= d < 0` and `c - d <= 100`: **LOSS**;
- anything else (`d = 0`, cursed wins and blessed losses with `|d| > 100`, and
  wins or losses that the clock pushes past 100 plies): **DRAW**.

Checkmate is a loss for the mated side whatever the clock, stalemate and
dead positions are draws.

A user move is *correct* iff its `result` (for the user) equals the user's
result before the move, i.e. it is in `result_preserving_moves`. Because the
clock is part of the judgement, the same move can be correct at clock 0 and
wrong at clock 90.

### 12.6 Move budgets

A winning goal's budget is the number of the user's moves in the
tablebase-optimal line against best defence (§12.7), computed when the
position file is generated and stored with the position. A user who has made
more moves than the budget without finishing fails the attempt; the UI
explains that the win was still available but too slow. Drawing goals have no
budget.

### 12.7 Opponent policy

- **`best_defense`**: among the opponent's moves with the best result, those
  with the smallest signed `dtz` (for a losing side: the longest resistance,
  i.e. maximal |DTZ|; for a draw all moves tie), then `rng.choice`.
- **`trickiest_try`**: among the opponent's result-preserving moves, the one
  after which the user has the most replies that *worsen* their result (a reply
  is worse than the best reply the user has), ties by smallest signed `dtz`
  (none when drawing), then `rng.choice`.

Candidates are considered in `board.legal_moves` order, so a seeded
`random.Random` reproduces the choice.

### 12.8 Performance

Measured on an AMD Ryzen 5 5600, Python 3.12, python-chess 1.11.2, full 3-4-5
set on a warm disk cache, one thread, 150 random legal positions per material
(`classify_moves`) or 60 drawn positions with the stronger side to move
(`trickiest_try`, the case it is used for: the user defends a draw). Times in
ms, median / 90th percentile (95th for `classify_moves`) / maximum:

| Call | Material | Median | p90 / p95 | Max |
|---|---|---|---|---|
| `classify_moves` | KPvK | 0.8 | 7 | 11 |
| | KRBvKR | 1.9 | 5 | 9 |
| | KRPvKR | 2.0 | 42 | 74 |
| | KQPvKQ | 2.8 | 17 | 44 |
| | KQvKR | 8.9 | 87 | 120 |
| | KBNvK | 9.2 | 38 | 58 |
| `trickiest_try` (drawn) | KPvK | 4 | 8 | 11 |
| | KNPvKB | 12 | 19 | 35 |
| | KBPvKB | 14 | 19 | 45 |
| | KRPvKR | 24 | 39 | 104 |
| | KQPvKQ | 45 | 196 | 326 |
| | KRBvKR | 48 | 118 | 182 |

`best_defense` is one `classify_moves` call. `trickiest_try` costs one call per
candidate move, so with a decisive position where every move is a candidate
(not a use case: the opponent then plays `best_defense`) it is far slower:
KBNvK 0.4 s median, 1.0 s maximum; KQvKR 0.12 s median.

Typical `trickiest_try` calls stay well under the 150 ms budget, so no cache was
added: a cache of `classify_moves` results cannot help, because every turn
probes positions the previous turn did not. The service therefore has no
mutable state of its own. If a future endgame theme pushes `trickiest_try` over
budget, run it off the UI thread (the service is thread-safe) before
considering a cache. The cost is dominated by python-chess's `probe_dtz`
falling back to a search over the moves when a DTZ table stores only one side
to move.

### 12.9 Position pipeline and files

**Build time only** (`scripts/endgames/`, `scripts/generate_endgames.py`); the only
shipped code is the reader, `chess_trainer.endgames` (Qt-free).
`docs/endgame_catalog.md` is the human-readable catalog; `templates.json` is its
encoding.

*Templates* (`scripts/endgames/templates.json`; adding an endgame type or theme needs
no code). A template is an endgame type: `id`, `band` (`unrated`, `E`, `D`, `C`, `B`,
`A`, `expert`), `material` (Syzygy notation, at most 5 pieces; the first side is the
stronger side and White in stored positions), `representative_fen` and `themes`. A
theme has an `id` (unique in the catalog), `constraints`, `roles`, optional
`min_optimal_moves` (default 1) and `max_optimal_moves`, and optional `featured`
(`fen`, optional `hint_key`, optional `role`). A role is `attack` (user plays White,
`target_result` win) or `defend` (user plays Black, `target_result` draw), with
`task_side`, a `goal` and, for winning goals, `budget_factor` (>= 1) and
`budget_slack`. Goals: `mate`; `promote` (optional `piece`, default Q); `convert` (the
`material` to reach, written task side first, so a defender who catches a pawn
converts to `KvK`); `hold` (`moves` of the user's moves). `tr()` keys are by convention
`endgames.<id>.name` and `endgames.<id>.description`.

*Constraints* are objects `{"name": ..., params}` from a fixed vocabulary
(`scripts/endgames/predicates.py`), composable with `any_of` and `none_of`. Ranks are
counted from the owner's side except in `rank_diff`; `a`, `b` name pieces
(`wK`, `bP`, `wB1`/`wB2` for twins). Placement predicates (they also narrow the squares
sampled): `side_to_move` (default: the user moves first), `pawn_on_rank`,
`piece_on_rank`, `pawn_file`, `piece_on_file`, `on_edge`, `near_corner`, `rook_on_rank`;
relations: `king_distance`, `file_distance`, `rank_distance`, `rank_diff`, `closer`,
`promotion_distance`, `kings_facing` (axis and the empty squares between), `kings_in_opposition`,
`king_in_square_of_pawn`, `defending_king_cut_off`, `bishop_colors`, `square_colors`,
`bishop_color_vs_promotion`, `pawns_same_file`, `pawns_blocked`, `piece_in_front_of_pawn`.
*Signatures* use the tablebases on a legal position with the target result:
`result_flips_with_side_to_move` (mutual zugzwang), `preserving_moves` and `result_moves`
(how many of the user's moves keep the best result, or have a given result),
`opposition_is_a_mistake` (every move taking direct, distant or diagonal opposition loses
the result).

*Generator*: per theme and role, sample placements satisfying the constraints; require
legality (kings apart, side not to move not in check, no pawns on ranks 1/8, the side to
move has a move); require the target result for the user (§12.5) and the signatures; find
the optimal line to get `optimal_length`, the user's moves up to the one completing the
goal. A winning user plays the result-preserving move with the smallest signed DTZ (a
goal-completing one first) against `best_defense` (ties to the first move); a defender's
`convert` goal is searched breadth-first (at most 150 nodes) against `best_defense`. A
position is rejected if the line is shorter than `min_optimal_moves` or longer than
`max_optimal_moves`, if its first move completes the goal by a capture or promotion, or if no
line completes the goal (a `convert` goal the fastest win skips, or out of reach of the
search). `budget = ceil(optimal_length * factor) + slack` for winning goals, none otherwise;
a `hold` position has `optimal_length` = its N and must offer a losing move when the user is
to move. Positions are canonicalised (the smaller encoding of the position and its
horizontal flip) and deduplicated across the whole type. Featured positions are verified the
same way and a failure fails the type.

*Selection*: at most 100 positions per type, split evenly between the roles, then between
the themes of a role (a short share goes to the others), at least 10 per role and 20 in all,
and every theme present, else the script exits non-zero naming the type and the acceptance of
each theme and role (accepted of judged: the share of constraint-satisfying placements the
tablebases accepted). Beyond the quota, positions are chosen greedily for diversity over pawn
file, king placements and `optimal_length`. Order: featured first, then role, theme (catalog
order), `optimal_length`, encoding. Seeds derive from the constant `SEED` in
`generate_endgames.py` (`seed/type/theme/role`); `--only <id>` limits the run, `--jobs N` uses N
processes (the output does not depend on it), `--check` compares decompressed payloads and
the index text with the committed files without writing. A markdown report (positions per
role, acceptance, optimal-length range, time) goes to stdout.

*Position file* `<id>.wpend`: the §3.1 container (one checksummed zstd frame, level 19)
around this payload, read with the §3.2 primitives:

```
payload  := "WPEG" version_major u8 (1) version_minor u8 (0) type_id str
            generator_version varint variant_count varint (1..64) variant × variant_count
            count varint (1..1000) record × count
variant  := theme str  role u8 (0 attack, 1 defend)  goal u8
            (0 mate | 1 promote, piece u8 | 2 convert, material str | 3 hold, moves varint 1..100)
record   := varint length, then: position (§3.5)  variant varint  flags u8
            (bit 0 featured, bit 1 hint; others 0)  optimal_length varint (>= 1)
            budget varint (0 none, else >= optimal_length)  hint_key str (with the hint flag)
            extension (ignored)
```

A variant is one (theme, role) pair in use; a `convert` material is in canonical colours
(White first). No moves are stored; positions have no castling rights and must be valid.
Readers reject files above 1 MiB, any failed check, trailing bytes.

*Index* `index.json`: `{"schema_version": 1, "endgames": [...]}`, one object per
type ordered by band then catalog order: `id`, `band`, `name_key`, `description_key`,
`representative_fen`, `file`.

*Run time* (`endgames.pick`): choose a position (of a role, if asked), then flip the
files with probability 1/2 and swap the colours (python-chess `mirror`; a `convert`
material is written Black side first) with probability 1/2. Both preserve the user's
result; the user's side, and so the board orientation, is White for attack and Black for
defend, inverted by a swap.

### 12.10 Tablebase selection and download

**Selection** (`scripts/select_tablebases.py`, dev time) writes
`resources/tablebases/manifest.json`, the only thing bundled:

1. **Materials**: the files in `resources/endgames/` are read and the material of every
   stored position collected (`chess.syzygy.calc_key`, normalised with
   `normalize_tablename`: stronger side first, pieces in the order K Q R B N P, so a colour
   swap is the same table).
2. **Closure**: structurally, every material reachable from those by a capture (any non-king
   piece of either side), a promotion (a pawn becomes Q, R, B or N) or a capture-promotion,
   recursively. `KvK` has no table. This equals python-chess's `all_dependencies` (a test
   compares them for every table), which is also what `TablebaseService.supports` demands
   (§12.3). At the time of writing: 125 tables, 250 files, 949 MB; pruning removes only 20 of
   the 145 3-4-5 tables, because the 5-piece pawn endings (the three `KPPvKP` types above all)
   reach almost every 5-piece table by promotion.
3. **Manifest**: `{"schema_version": 1, "tables": [{"file", "size", "sha256"}, ...]}`, sorted by
   file name, with sizes and hashes of the dev cache's files (checked against
   `scripts/tablebases.sha256`). Any table file left in `resources/tablebases/` is removed.
4. **Verification**, with the service on a staging directory (`data/syzygy-pruned/`, hard links)
   holding only the selected files: every stored position is supported and `classify_moves`
   works on it and on every child; 50 seeded playouts per position (each ply best play or a
   random legal move, to the end of the game, at most 300 plies) raise no missing-table error.
   A gap exits non-zero; the fix is to the closure, never a table added by hand. The full run
   (4105 positions, 205,250 playouts) found no gap and probed all 125 tables.
5. `--check` needs no dev cache: it recomputes the selection from the endgame files and compares
   the manifest's names and hashes (and sizes, given a dev cache) with it and with the dev hashes.

**Download** (`tablebase/manifest.py`, `tablebase/store.py`; Qt-free). `TablebaseStore(directory)`
knows the manifest; a file counts as present when it exists with the manifest's size, and the
tables are *accessible* when every file is present. `download()` fetches the missing files one
at a time from `https://tablebase.lichess.ovh/tables/standard/` (`3-4-5-wdl/` for `.rtbw`,
`3-4-5-dtz/` for `.rtbz`), into `name.part`, resuming a `.part` file with a `Range` request
(restarting if the server ignores it), hashing as it goes. A file is renamed to its final name
only when its size and SHA-256 match the manifest; otherwise the partial file is deleted. It
reports `Progress` (bytes in place, total, current file) and stops at the next chunk when its
cancel event is set, keeping the `.part` file. Free disk space is checked first (the missing
bytes plus 64 MiB): `NotEnoughSpace`. Any network or HTTP failure is a `DownloadError` naming
the file; calling `download()` again resumes. Only `tablebase/store.py` imports network
modules (a test enforces it, and that only `ui/endgame_view.py` reaches it).

**The endgame page** (`ui/endgame_view.py`) shows, until the tables are accessible, nothing
but a prompt: a heading, a sentence saying that this is a one-time download of N MB from
`tablebase.lichess.ovh` into the folder (the missing size if some files are present, with a
note of how many files already are) and a "Download" button. The download runs in a worker
thread: the prompt gives way to a progress bar, "N MB of M MB", "File i of n: name" and a
"Cancel" button (back to the prompt, keeping what was fetched). A failure shows "The download
stopped", the reason (or the free-space shortfall) and "Try again". When the tables are
accessible, also when the page is shown again, it shows the page itself, after the checks of
§12.13. Closing the window cancels a running download without waiting out a timeout. `tablebases_dir` is a sibling of `sets_dir` (`AppPaths`).

`tests/test_content_sync.py` runs `select_tablebases --check` always and `generate_endgames
--check` as the `slow` test (`pytest -m slow`), so the content and the manifest cannot drift apart.

### 12.11 The endgame session

The session view (`ui/endgame_session_view.py`) plays the positions of one endgame type as one
role (`attack`: the user wins, as White; `defend`: the user draws, as Black), one after another.
There is no difficulty or position choice of any kind; `MainWindow.open_endgame_session(type_id,
role)` opens it, and its back button returns to the endgame page. The game logic is Qt-free
(`endgames/selection.py`, `session.py`, `scoring.py`); the view only forwards input and shows
verdicts. The board is the puzzle view's `ChessBoardWidget`: orientation is the user's side
(inverted by a colour swap), and the appearance settings, premoves, and the user's arrows and
highlights apply as there. The sidebar collapses as in the solving view.

**Position selection** (`PositionSelector`): featured positions of the role that the user has not
completed come first, in file order, each once per run of the app (a featured position that is
failed or skipped comes first again next run). The rest come from a shuffle bag per (type, role),
held in memory: every position once in random order, then a reshuffle (the position shown last is
not the first of the next bag). A pending featured position is kept out of the bag; once
completed it is an ordinary position. The reader's random flip and colour swap (§12.9) are
applied to each. Whether a featured position is completed is asked of the statistics (§12.12),
which remember the FEN of its stored board per type and role when a success completes it.

**Moves** (`EndgameSession`). The user's move is classified with `classify_moves` on the position
before it (§12.3, §12.5): it is *correct* iff its result equals the best result of the legal moves.
A correct move is kept and counted; then the opponent replies per §12.7 (`best_defense` when the
user attacks, `trickiest_try` when defending), computed on a worker thread (`choose_reply`, a pure
function of a board copy, the role and a seed), shown after at least 300 ms (more if the settings'
opponent reply delay is larger). Meanwhile the board takes no input (premoves are queued) and the
UI stays responsive. A *wrong* move is shown in red, the status says "That move draws" or "That
move loses" (what the move is worth), the move is taken back and the user must retry; the position,
move count and clock are unaffected, but the attempt counts against accuracy. "Show why" draws the
opponent's best reply to the mistake (`best_defense` on the post-mistake position) as a red arrow
for a few seconds, or until the user acts. A position that starts with the opponent to move lets
it reply first.

**Hints** ("Hint" in the panel), two levels per move as in §7 rule 9, counted once per level
revealed, each as a mistake (§12.12; asking again repeats level 2; a new move starts again at
level 1): (1) a piece that has a result-preserving move is highlighted (for a featured position
with a `hint_key` whose text exists, that text is shown as well); (2) that piece stays highlighted
and one such move of it is drawn as an arrow: one that completes the goal at once if
there is one, else the smallest DTZ (the rule the optimal lengths were computed with, §12.9; DTZ counts
plies to the next capture or pawn move, so by itself it can prefer a sacrifice to mate). Hints are not
given while the opponent moves or after the end.

**Ending.** The goal is met by: checkmate (`mate`); any promotion by a correct move (`promote`);
reaching the material (`convert`, compared with the goal's material, which a colour swap writes
Black side first); the Nth correct move (`hold N`). A game that ends by the rules after a correct
move or a reply (mate, or stalemate or a dead position, which for a defender is the draw they were
after) also succeeds. Only these three endings stop a position: repetitions and the 50/75-move
rules do not (the tablebases ignore them, and the 50-move rule is already part of judging,
§12.5), so an attacker cannot end a won position as a success by repeating it. A winning goal with a budget (§12.6) fails when the budget's last move is
made without the goal being met ("Out of moves: optimal was 18, budget was 27. The win was still
there, but too slow."); resigning fails. The summary shows the outcome, accuracy (the attempt
accuracy, §12.12: hints count as mistakes), hints used, the time (from the start of the position to its end) and the moves made
against the optimal length (against N for a hold goal), with "Next position" (the selector again),
"Retry this position" (the same position, flip and colours as shown, fresh counters) and "Back".
The panel also has *Open in analysis board* (§15.6) throughout.

**Robustness.** A position the service reports as unsupported (a tablebase gap, which
`select_tablebases` should make impossible), a failing worker, or unreadable endgame data ends the
session in an error page with the reason and "Back", logs it, and never raises into the UI.
Closing the window or leaving the session cancels a pending reply, which is discarded.

`scripts/endgame_demo.py` plays a session on the dev tablebases without the download.

### 12.12 Endgame statistics

Only aggregates per (endgame type, role) are kept, never individual attempts (§12.1, item 8): the
`endgame_stats` table (§5.3) holds one row per pair that has been played, with the sums below.
The arithmetic is `endgames/scoring.py` (Qt-free, pure); `EventStore.record_endgame_attempt` reads
the row, applies it and writes it back in one transaction, at the clock's time.

- **What an attempt is**: a position that ended in the session (§12.11): a success, running out of
  moves, or resigning. A position left unfinished (back, another page, closing the window) is not
  recorded at all. The view records it when the summary appears; a storage error is logged and the
  summary still shown.
- **Aggregates**: attempts, completed, failed (`completed + failed = attempts`), total time and
  *best* time (the fastest completed attempt; none until one completes), total correct moves,
  total attempted moves (wrong moves and retries included), hints used (level 1 and level 2
  apart), the FENs of the featured positions completed (§12.11 asks the store, which is how a
  completed featured position stops coming first), when it was last practiced (with its UTC offset,
  for the local day) and the learned score.
- **Attempt accuracy** = `correct moves / (attempted moves + level-1 hints + level-2 hints)`: each
  hint level revealed counts as a mistake, like one more wrong move; in 0..1; 0 if the denominator is 0 (a resignation before any move or hint). Time plays no
  part. The endgame statistics page's accuracy applies the same formula to the totals.
- **Learned score** = an exponentially weighted average of the attempt accuracies: the first
  attempt's accuracy initialises it, afterwards `score + alpha * (accuracy - score)` with `alpha =
  0.3` (`LEARNED_ALPHA`). That form leaves the score exactly unchanged by an attempt as good as it,
  so attempts that are all perfect and hint-free give exactly 1.0 (shown as 100%); a hint or a
  retry can only lower it. Failed attempts count with their accuracy.
- **No adaptation**: nothing in the trainer reads these figures to choose what is offered; positions
  come only from §12.11's selection.
- **Erase data** (§5.1, §8) deletes the table's rows with the events, in the same transaction; the
  completed featured positions are among them, so they are pending again.

### 12.13 The endgame page

The page (`ui/endgame_view.py`) lists every endgame type of `resources/endgames/index.json`. Its
data is Qt-free (`endgames/overview.py`): `load_catalog()` reads the index and every position
file (checksummed, §12.9) and gives each type its *trainable roles*, the roles its file holds
positions for. It checks each file's checksum and structure (header, variants, every record's
framing and variant) but skips the positions' squares, which are decoded and checked when the
file is played.

**Layout.** One row per rating band that has types, in band order (Unrated, Class E to A,
Expert), the types in index order. A row's header shows the band name, its rating range
(Unrated: below 1000; Class E 1000–1199 … Expert 2000–2199) and the band's *average learned
score*: the mean, over the band's practiced types, of each type's score, a type's score being
the mean of the learned scores (§12.12) of its practiced roles. Unpracticed types are left out;
a band with none says "Not practiced yet". Under the header, the band's cards run left to right
and wrap onto further lines when the page is too narrow for them, so a band grows downwards and
nothing scrolls sideways; the page scrolls vertically. A card shows:

- a static thumbnail of the type's representative FEN in the user's board colours and piece set
  (no coordinates, interaction or animation), from the side the user plays in the selected role:
  White for attack, Black for defend. Thumbnails are cached pixmaps (per position, size, device
  pixel ratio and side), all painted again when the board colours or the piece set change, or
  the piece sets are rescanned;
- the type's name, with its description as the tooltip;
- the learned score of the selected role as a progress ring with the percentage inside (whole
  numbers, 100% only for exactly 1.0, as in the statistics); empty, with a dash, before the role
  has been practiced;
- when both roles are trainable, an Attack / Defend toggle (Attack selected first); the ring and
  the thumbnail follow it, and the choice is kept per type for the run of the app. A type with
  one role names it instead;
- "Play", which opens the session for the type and the selected role (§12.11).

A "Statistics" button beside the page's title opens the endgame statistics page (§8, §12.12).

The scores are read again whenever the page is shown and after "Erase data".

**Checks on first open.** The tables are downloaded, not bundled (§12.1): what is bundled is the
manifest and the endgame files. The first time the page is shown in a run of the app it checks:

1. *at once*, the bundled data: the manifest (read when the app starts; if it cannot be read, the
   rest of the app still works) and `load_catalog()` (every file present and passing its checks,
   each type with a position and a valid representative FEN). A failure shows "Endgame training
   is unavailable" with the reason and asks the user to reinstall the app; nothing else of the
   page is offered, and the failure is logged;
2. *at once*, the tables' sizes against the manifest (§12.10): a missing file, or one of the wrong
   size, brings back the download prompt;
3. *in a worker thread*, the tables' SHA-256 against the manifest
   (`TablebaseStore.damaged_files`), with its progress ("Checking the tablebases… 40%") above the
   cards. The cards show meanwhile, but "Play" stays disabled until the check passes, so that a
   session never fails half-way on a corrupt table. Damaged files show "Some tablebase files are
   damaged", naming them, with "Download again", which deletes them and downloads them again
   (§12.10). A bug in the check is logged and does not lock the page.

The hash check runs once per run of the app; when the page is shown again only the size check
is repeated. A completed download counts as checked if a hash check completed earlier in the run
(downloaded files are verified as they arrive); otherwise the check runs. A cancelled check
(closing the window) runs again the next time the page is shown.

## 13. Player evaluation

Statistical reports on the user's **own** chess.com / lichess accounts, standard chess only.
The architecture is in `docs/player_eval/DESIGN.md`; this section fixes the behaviour as each
part lands. Core code lives in `chess_trainer/player_eval/` (Qt-free).

### 13.1 Locations

| Purpose | Location |
|---|---|
| Reports | `user_data_dir/player_eval/reports/<uuid>.json` (`AppPaths.player_eval_reports_dir`) |
| Downloaded games, analysis, profiles | `user_cache_dir/player_eval/` (`AppPaths.player_eval_cache_dir`) |
| Games of one account (§13.4) | `…/player_eval/games/<platform>/<platform_id>/YYYY-MM.wpgames` |
| Coverage of one account (§13.5) | `…/player_eval/games/<platform>/<platform_id>/coverage.json` |
| Engine analysis (§13.6) | `…/player_eval/analysis.sqlite3` |

`user_cache_dir` comes from `platformdirs` like the other directories (§4.1); with an injected
base directory it is `base/cache`. Everything below it is disposable: deleting it loses no
report or setting. The reports folder is created when the first report is saved.

### 13.2 Report file

A report is one UTF-8 JSON file named by its report id (canonical lowercase UUID), written
atomically (temp file in the same directory + `os.replace`) with sorted keys, so saving the same
report again writes the same bytes. Files whose name is not `<uuid>.json` are ignored. A report
holds numbers only: no translated text and no user agent; the view and the PDF render it per
language.

```json
{
  "schema_version": 1,
  "algorithm_version": 2,
  "meta": {
    "player": {"platform": "chess.com", "id": "123456", "name": "Somebody"},
    "time_class": "blitz",
    "rated_only": true,
    "criteria": {"kind": "last_games", "n": 100},
    "requested_games": 100,
    "actual_games": 2,
    "date_range": {"first_ms": 1699000000000, "last_ms": 1699500000000},
    "generated_at_ms": 1700000000000,
    "utc_offset_s": -18000,
    "engine": {"id": "Stockfish 17", "depth": 14, "multipv": 3, "sampled_ids": []},
    "cache_age_ms": 60000,
    "excluded": {"variant": 3}
  },
  "games": [
    {"id": "g1", "end_time": 1699000000000, "color": "white", "outcome": "win",
     "opp_rating": 1510, "opening_family": "Sicilian Defence"}
  ],
  "sections": {
    "results": {"status": "ok", "wins": 1, "draws": 0, "losses": 0},
    "time_trouble": {"status": "insufficient", "n": 2, "min": 20}
  },
  "warnings": [{"code": "low_sample", "section": "results", "n": 2}]
}
```

Rules (a file breaking any of them is *invalid*):

- every key shown is required (except `warnings[].n`) and no other key is allowed, except
  inside an `ok` section;
- `schema_version` is the document layout. A reader migrates an older version step by step
  when it has a migration for every step; a newer version, a version it cannot migrate, or a
  non-integer is *unsupported*;
- `algorithm_version` is the statistics code (thresholds, engine depth, …). A report with
  another version still opens; the difference is shown. Version 2: a weak move's candidate
  moves come from a search no deeper than 16 (§13.10);
- `player.platform` is `"chess.com"` or `"lichess"`; `player.id` is the account's platform
  id and `player.name` its username (§13.3 rules); `time_class` is one of `bullet`, `blitz`,
  `rapid`, `classical`, `daily`. One report covers one time class;
- `criteria` is `{"kind": "last_games", "n": N}` with `10 ≤ N ≤ 1000`, or
  `{"kind": "window", "window": W, "start": S, "end": E}` with `W` one of `day`, `week`,
  `month`, `quarter`, `year`, `custom`. `S`/`E` are ISO dates for `custom` only (else `null`):
  `S ≤ E` and `E` before `S` + 5 years (calendar). The other windows are rolling and end on
  today's local day (§6.1 rollover hour): `day` = today, `week` = the last 7 days, `month`,
  `quarter`, `year` = from the day after the same date 1, 3, 12 months ago (clamped to the
  month's end). Windows cover whole local days in the report's UTC offset;
- integers are JSON integers ≥ 0 (`utc_offset_s` ≥ −86400; `engine.depth`, `engine.multipv`
  ≥ 1); `requested_games`, `date_range`, `engine`, `cache_age_ms`, `opp_rating` and
  `opening_family` may be `null`; `date_range.last_ms ≥ first_ms`;
  `actual_games` equals the number of `games`; `excluded` maps a reason to a count;
- `games[].color` is `white`/`black`, `outcome` is `win`/`draw`/`loss` from the player's side;
- `sections` maps a name (`[a-z][a-z0-9_]{0,63}`) to `{"status": "ok", …}` (contents per
  statistic) or exactly `{"status": "insufficient", "n": k, "min": m}`.

The report list loads every file; an invalid or unsupported file is listed as a problem (it
opens nothing and can be deleted), never raised.

### 13.3 Players

`settings.json` (§9.1) holds the user's accounts under the `player_eval` object:

```json
"player_eval": {"players": [{"platform": "lichess", "username": "Bob", "platform_id": "bob"}]}
```

The first entry is the default player. `platform` is `"chess.com"` or `"lichess"`;
`username` and `platform_id` (chess.com `player_id`, lichess `id`) are 1–64 characters of
`A–Z a–z 0–9 _ -`. Identity is `(platform, platform_id)`. At load, an invalid entry or a
duplicate of an earlier one is dropped with a logged warning; a `player_eval` value that is
not an object, or a `players` value that is not a list, means no players. Other keys of
`player_eval` are kept. Writing a list with duplicates is refused.

**Streamer mode** (`streamer_mode`, §9.1) changes only what the screen shows: every
configured player's username — the player menu, the summary, the player list, the add
widget's messages and dialogs, the report view's header, the games list, a game's board — is
its first two characters followed by asterisks, ten characters in all (`Magnus` →
`Ma********`); every opponent's username — the games list and a game's board, its players and
tables (§13.12); on the analysis board (§15), the other side of a game of a configured
player — is ten asterisks; the summary's real name is ten asterisks; the add widget's username
field hides what is typed. Stored data, report files and the report PDF (its contents and
suggested file name) keep the real names. Switching it updates every open page at once.

### 13.4 Game file (`.wpgames`)

One file per account and UTC month (the month the game *ended*), holding every cached game of
that account in that month, all time classes. It reuses the `.wpset` container (§3.1: one
checksummed zstd frame, level 19, 64 MiB payload cap), the primitives (§3.2) and the move
encoding (§3.6); every game starts from the standard initial position, so no position is
stored (§3.4's 255-ply cap does not apply).

```
payload := magic version_major version_minor platform player_id year month count records
records := (varint length, then `length` bytes of record) × count
record  := id end_time_s white black outcome termination time_class rated
           time_control eco opening book_ply ply_count moves has_clocks clocks extension
side    := name rating result_code
```

| Field | Type | Notes |
|---|---|---|
| `magic` | 4 bytes | ASCII `WPGM`. |
| `version_major` / `version_minor` | `u8` / `u8` | `1` / `0`. As §3.8: another major is rejected; any minor is read, its record `extension` bytes ignored. v1.0 writers emit no extension. |
| `platform` | `u8` | `0` chess.com, `1` lichess. |
| `player_id` | `str` | The account's `platform_id` (§13.3). |
| `year`, `month` | `varint`, `u8` | The UTC month; every record's end time lies in it. |
| `count` | `varint` | ≤ 1,000,000. |
| `id` | `str` | Platform game id, non-empty, unique in the file. |
| `end_time_s` | `varint` | UTC epoch **seconds** (the in-memory `end_time` is ms and must be whole seconds). |
| `name`, `result_code` | `str`, `str` | Username and the platform's raw result code for that side. |
| `rating` | `varint` | Rating + 1; `0` = unknown. |
| `outcome` | `u8` | From White's side: `0` win, `1` draw, `2` loss. |
| `termination` | `u8` | `0` checkmate, `1` resignation, `2` timeout, `3` timeout vs insufficient material, `4` abandoned, `5` stalemate, `6` insufficient material, `7` repetition, `8` fifty moves, `9` agreement, `10` other. |
| `time_class` | `u8` | `0` bullet, `1` blitz, `2` rapid, `3` classical, `4` daily. |
| `rated`, `has_clocks` | `u8` | `0` or `1`. |
| `time_control`, `eco`, `opening` | `str` | As the platform gives them (may be empty). |
| `book_ply` | `varint` | |
| `ply_count`, `moves` | `varint` ≤ 10,000, then `ply_count × u8` | Move indices (§3.6) from the initial position. |
| `clocks` | `ply_count × varint` if `has_clocks` | Remaining time after each ply in **centiseconds + 1**; `0` = missing. |

Records are sorted by `(end_time_s, id)` ascending, which makes the payload canonical (same
games → same bytes). Code tables are append-only. A reader rejects a file that breaks any rule,
whose header does not match its folder and name, or with trailing bytes after the last record.

### 13.5 Coverage

`coverage.json` beside an account's game files (UTF-8, written atomically):

```json
{"version": 1, "covered_from": 1714521600000, "covered_to": 1718452800000,
 "high_water_ms": 1718406000000, "account_start_reached": false,
 "month_etags": {"2024-06": {"etag": "\"abc\"", "last_modified": null}},
 "cached_counts": {"blitz": 41, "rapid": 3}, "probe_count": 44}
```

- `[covered_from, covered_to]` (UTC ms, inclusive) is the one contiguous range for which
  *every* game of the account, all time classes, is cached. A fetch stores all games that
  ended in its range and extends the coverage; it must touch or overlap the current range.
  `covered_to` is when the newest fetch ended; `account_start_reached` extends the range
  back to the account's first game; `high_water_ms` is the newest cached game's end time.
- `month_etags` keeps chess.com's `ETag` / `Last-Modified` per archive month;
  `cached_counts` the number of cached games per time class.
  `probe_count` (optional, `null` when unknown) is the platform's game count
  (`probe_game_count`, §13.8) when the cache last became current.
- **Satisfied**: a report's criteria can be built from the cache alone when the coverage is
  not empty and, for `last_games` N, at least N cached games match (time class, rated-only)
  or `account_start_reached`; for a window `[start, end)` (local days in the current UTC
  offset, §13.2), `covered_to ≥ start` and the coverage reaches back to `start`. Games after
  `covered_to` are a matter of staleness, not satisfaction.
- **Staleness** is `now − covered_to` (none when nothing is cached). The cache is *fresh* when
  the platform's game count still equals `probe_count` (and, for a report that includes casual
  games, which the platforms' counts leave out, `covered_to` is under an hour old).
- Game files are written before `coverage.json`, so an interrupted write never claims games
  it lacks. An unreadable game file is deleted, the coverage reset to empty and
  `cached_counts` recounted from the remaining files; an invalid `coverage.json` means empty
  coverage.

### 13.6 Analysis cache

`analysis.sqlite3` (WAL, `user_version` 2; version 1, which lacks the `positions` table, is
kept and the table added; another version is dropped and rebuilt, a damaged file replaced),
table `analysis` keyed `(platform, game_id, engine_id, depth, multipv)` where `engine_id` is
the engine's UCI `id name`. `data` is a zstd frame (§3.1) of compact JSON with
sorted keys:

```json
{"evals": [20, 35, -100000],
 "plies": [{"class": "best", "top_uci": ["e2e4", "d2d4"], "win_loss": 0.0}]}
```

`evals` are integer centipawns, mate as ±100000; `class` is `[a-z][a-z_]{0,31}`; `win_loss`
is in `[0, 1]`; `top_uci` are UCI strings (`[a-h][1-8][a-h][1-8][qrbn]?`). A row that does
not decode is treated as missing. "Clear" deletes every row of both tables. The analysis
board (§13.12) reads rows at the settings' depth and writes the games it evaluated at
multipv 1; a report reads only its own multipv.

Table `positions` keyed `(engine_id, depth, position)` holds every position searched to the
full depth at multipv 1, by the engine pass (§13.10) or the analysis board: `position` is
the position's EPD (FEN without the move counters, a legal en-passant square only), so a
position reached in many games is one row; `white_cp` its White-relative score (as `evals`);
`best` the engine's best move as UCI, or null. A row whose score is out of range or whose move
is not UCI is treated as missing. The pass and the board search a position only if neither
memory nor this table has it for the same engine and depth (a cached score ignores the
moves that led to the position, as for the board's memory cache).

### 13.7 Network access and the User-Agent

`player_eval/http.py` is the only player-evaluation module that performs HTTP (enforced by
`tests/test_package.py`); the adapters (§13.8) reach the network only through its
`HttpClient` (stdlib `urllib`, injectable transport for tests).

**User-Agent.** Every request carries
`chess-trainer/{version} (user: {username}; contact: {email})`: `version` is
`chess_trainer.__version__`, `username` and `email` are the settings `user_agent.username` and
`user_agent.email` (§9.1, edited in Settings > General > *User Agent*, §8) with surrounding
whitespace stripped. It is built from the current settings for every request, so a change
applies at once. Each field must be non-empty and only printable ASCII (0x20–0x7E) other than
space, `;`, `(` and `)`, so the header has no CR, LF or control characters and the comment
stays well-formed. Otherwise building it raises `UserAgentError` **before any request is
sent**, with its problem: `no_username`, `no_email`, `bad_username` or `bad_email` (checked in
that order). Its message names the problem, never the value. `UserAgentError` is not a
network error (retrying cannot fix it) and the UI reports it separately. The value is never
logged or stored in a report. (Earlier versions read it from
`user_data_dir/developer_constants.json`; that file is no longer read.)

**Requests.**
- One request at a time app-wide (a single lock; an ND-JSON stream holds it until it ends or
  is closed). Both platforms ask for this.
- 429: wait `Retry-After` (seconds or HTTP date); without one, 60 s (lichess: "waiting one
  minute before retrying will be sufficient"). A `Retry-After` above 300 s fails the request
  at once. 5xx and no answer (offline, DNS, timeout; 30 s per request): back off 1, 2, 4 s.
  At most 3 retries, then the request fails. 404/410 and other statuses are not retried.
- Every wait and every step of a stream checks the fetch's cancel event.
- A fetch may set a request budget (DESIGN §4, default 60 requests); a request beyond it
  fails with kind `budget` without being sent. Every request, retries included, counts.
- Conditional GET: `If-None-Match` / `If-Modified-Since` from stored validators; a 304 is
  "not modified".
- Every request sends `Accept-Encoding: gzip`. A gzip response is decompressed (a stream as
  it is read); the size limits (32 MiB per JSON document, 4 MiB per ND-JSON line) apply to
  the decompressed bytes. A damaged gzip stream or any other `Content-Encoding` fails the
  request as `bad_response`.
- Failures are `NetworkError(kind)`, kind one of `connection`, `not_found`, `rate_limited`,
  `server`, `http`, `bad_response` (unparsable or above 32 MiB, or 4 MiB per ND-JSON line),
  `budget`; cancellation is `FetchCancelled`.
- Progress reports the number of requests sent and of games parsed and excluded.

In the UI, a job (a function of the fetch context) runs in a `QThread` worker
(`ui/player_eval/fetch_worker.py`) that ends with exactly one of `finished(result)`,
`cancelled()`, `error(exception)` or `user_agent_error(message)`.

### 13.8 Platform adapters

Each adapter provides `validate_account(username)`, `get_profile_stats(account)`,
`probe_game_count(account)` and `fetch_games(account, since_ms, until_ms)`, which yields every
finished game of the account that **ended** in `[since_ms, until_ms]`, newest first, each as a
`Game` or an `Excluded(reason)`; closing it early stops the download. Usernames that cannot
exist (outside `A–Z a–z 0–9 _ -`, 1–64 characters) are refused without a request.

**Exclusions** (counted per reason, never raised): `variant` (not standard chess),
`start_position` (not the standard initial position), `not_played` (aborted, never started,
in progress), `computer_opponent` (lichess AI), `bad_moves` (illegal or unparsable move list),
`unknown_result`, `malformed` (a required field missing or of the wrong type, or the account
not a player of the game).

**Account checks.** Not found (404) → `not_found`; chess.com `status` `closed` → `closed`,
`closed:fair_play_violations` → `tos_violation`; lichess `disabled` → `closed`,
`tosViolation` → `tos_violation`.

**chess.com** (`https://api.chess.com/pub`, Published-Data API).
- Account: `/player/{username}`; `platform_id` is `player_id`, the username is taken with its
  capitalization from the profile `url`.
- Profile: `/player/{u}` and `/player/{u}/stats` (`chess_bullet`, `chess_blitz`,
  `chess_rapid`, `chess_daily` → `last.rating`, `best.rating`, `record` win/draw/loss); the
  probe is the sum of those records.
- Games: `/player/{u}/games/archives`, then each monthly archive `/games/YYYY/MM` that
  overlaps the range, newest month first, as a conditional GET with the stored validators.
  After a month's games comes a "month fetched" item with the new `ETag` / `Last-Modified`, or
  "not modified" (the cached month is still complete).
- Mapping: `rules` other than `chess`, or an `initial_setup` / PGN `FEN` that is not the
  start position, are excluded. Id = `live/<n>` or `daily/<n>` from the game URL. Outcome from
  the two result codes: `win` against a loss code (`checkmated`, `resigned`, `timeout`,
  `abandoned`, `lose`) is decisive, two draw codes (`agreed`, `repetition`, `stalemate`,
  `insufficient`, `50move`, `timevsinsufficient`) a draw, anything else `unknown_result`;
  variant codes (`kingofthehill`, `threecheck`, `bughousepartnerlose`) are `variant`.
  Termination from the non-`win` code (`lose` → other). Time class `bullet`, `blitz`,
  `rapid`, `daily`. Moves and `[%clk]` clocks (to centiseconds) from the PGN; ECO from its
  `ECO` tag. Opening name and book depth from the `eco` URL slug: the name is the part before
  the first digit (dangling connectors such as "with" dropped, known possessives such as
  "Kings" → "King's" restored), the book depth the last ply named by its move list ("5.Nc3"
  = ply 9, "5...Be7" = ply 10, each further token +1); no URL → empty name, depth 0.

**lichess** (`https://lichess.org`, API spec at github.com/lichess-org/api).
- Account: `/api/user/{username}`; `platform_id` is `id`, the username `username`.
- Profile: `/api/user/{id}` (`perfs` rating and games, `createdAt`, `seenAt`,
  `profile.flag`, `profile.realName`; no avatars) plus `/api/user/{id}/perf/{perf}` for each
  of `bullet`, `blitz`, `rapid`, `classical`, `correspondence` with games
  (`stat.count` win/draw/loss/all, `stat.highest.int`). The probe is the sum of the games of
  the standard perfs (`count.all` would include variants).
- Games: `/api/games/user/{id}` as ND-JSON with `moves`, `clocks`, `opening`, `finished=true`,
  `ongoing=false`, `sort=dateDesc`. `since` / `until` filter by **creation** time, so the
  request asks from `since_ms − 2 days` (and at least the documented minimum
  1356998400070) and games are then filtered by end time (`lastMoveAt`, floored to whole
  seconds). A game created more than 2 days before the range start (a long correspondence
  game) can be missed by a forward fetch.
- Mapping: `variant` `fromPosition` or an `initialFen` other than the start position →
  `start_position`, other variants → `variant`; status `created`, `started`, `aborted`,
  `noStart` → `not_played`, `variantEnd` → `variant`, `unknownFinish` → `unknown_result`; an
  `aiLevel` side → `computer_opponent`. Outcome from `winner` (none = draw). Termination:
  `mate` checkmate, `resign` resignation, `stalemate` stalemate, `outoftime` timeout (a draw:
  timeout vs insufficient material), `timeout` abandoned (the opponent left), `cheat` other,
  `insufficientMaterialClaim` insufficient material, `draw` from the final position
  (insufficient material, threefold repetition, fifty moves, else agreement); a decisive
  status without a winner is `unknown_result`. Speed `ultraBullet`/`bullet` → bullet,
  `blitz`, `rapid`, `classical`, `correspondence` → daily. Time control `initial+increment`
  (seconds) or `1/<daysPerTurn × 86400>`. Clocks are the `clocks` centiseconds when there is
  one per ply. ECO, name and book depth from `opening` (`ply`).

### 13.9 Basic statistics and their sections

`player_eval/stats/` holds the statistics that need no engine, ported from the report notebook
(`chess_report/stats.py`, `confidence.py`, `rating_trend.py`, `schedule.py`,
`time_management.py`) without numpy or scipy; they read only `Game` (clocks from
`Game.clocks`). A golden test runs the notebook's own functions on its cached games and checks
equal results (floats to 1e-9).

- **Intervals** (95% everywhere): Wilson for win rates; t interval for means (Student-t
  quantile by bisection on the incomplete beta function, `stats/tdist.py`); OLS trend with a
  t interval on the slope and a mean-response band.
- **Phases**: the opening ends at `min(max(book_ply + 6, 10), 30)`; the endgame starts after
  that ply + 40. Seconds per move use real-time controls (`base[+inc]`) only: the time
  between a colour's consecutive readings plus the increment (from the base for its first
  move), skipping a ply after a missing reading. "Time advantage" compares the two players'
  last readings at or before the endgame start; games without them are excluded and counted.
- **Opening family**: the part of the name before a colon (lichess), else up to the first of
  Defense, Opening, Game, Gambit, Attack, System (chess.com). An empty name is "unknown".
- **Termination categories**: checkmate, resignation, timeout, abandonment, draw (every draw
  termination, timeout vs insufficient material included), other.
- **Rating trend**: needs 2 rated games; "up" / "down" beyond ±1 point per week, else flat.
- **Schedule**: weekday (0 = Monday) and 6-hour bucket (0 = 00–06) of the end time in the
  report's UTC offset.

`build_basic_sections(games, criteria, utc_offset_s=…)` returns these sections; each `ok`
section has `n` (the games it used), and becomes `insufficient` under its minimum (1 game;
2 rated games for `rating_history`; 1 game with clocks and a real-time control for the time
sections). A *record* is `{win, draw, loss, games, win_rate_ci}`.

| Section | Content besides `status`, `n` |
|---|---|
| `results_by_color` | `rows`: records keyed `white`, `black`, `all` |
| `openings` | `families`: `{family, eco, …record, children: [{label, eco, …record}]}`, most played first; `eco` one code or `"MIN-MAX"` |
| `terminations` | `rows`: `{color, reason, outcome, games}` |
| `opponent_rating` | `rows`: `{outcome, games, mean, ci}` (games with a rated opponent) |
| `rating_history` | `points`: `[end_ms, rating]`; `trend`: `{slope_per_day, slope_per_week, slope_per_week_ci, direction, fitted, fitted_lower, fitted_upper}`; optional `all_time_best` (added by the report job, §13.11) |
| `day_of_week`, `time_of_day` | `utc_offset_s`; `rows`: records keyed 0–6 / 0–3 (all buckets) |
| `time_by_phase` | `skipped`; `phases.{opening, middlegame, endgame, overall}.{user, opponent}`: `{mean_s, moves, ci}` |
| `time_advantage` | `excluded`; `rows`: records keyed `ahead`, `behind`, `even` |

Intervals are `[lower, upper]` or `null` (also when infinite). `low_sample_warnings` adds
`{"code": "low_sample", "section", "n"}` for each `ok` section with `n` < 20.

### 13.10 Engine pass and engine statistics

**Settings** (in the `player_eval` object of settings.json, §9.1 rules: an invalid value falls
back to its default with a warning): `engine_path` (string or `null` = `stockfish` on `PATH`;
Stockfish is not bundled), `engine_count` (0–64; the engines that run side by side; 0 = one
per thread of the budget, at most 64), `engine_threads` (0–256; the CPU threads the engines
share; 0 = the CPU threads this process may run on: its CPU affinity where the system has one,
else the CPU count), `engine_depth` (1–30, default 14) and `engine_multipv` (1–10, default 3).
At most `engine_threads` engines run (the engine count is capped by the threads). The defaults
suit any computer: Stockfish's threads shorten a search to a fixed depth far less than the
same threads spent on separate positions do (on 12 threads, a game's positions took 3.5× less
time on 12 one-thread engines than on one 12-thread engine), so each thread runs its own
engine.

**Threads**: wherever engines run (the pass, the analysis board of §13.12), the whole thread
budget is split between the engines at work as evenly as possible (each gets at least one; 12
threads over 5 engines: 3, 3, 2, 2, 2) and set as each engine's `Threads` option. Fewer engines
than the engine count (fewer games or positions left than engines) take the whole budget between
them.

**The pass** (`engine_pass.py`, ported from the notebook's `engine.py`). Up to the engine count
of engines each take one game at a time, sharing the threads as above; when the games run out,
an engine that stops leaves its threads to those still at work, which take them before their
next search (a change of `Threads` clears Stockfish's hash table, so it is only made when an
engine's share changes). Each game's positions are searched to `engine_depth` at multipv 1,
once each: a position already in the position cache (§13.6) for the same engine and depth, or
searched by another engine of the same pass, is not searched again, and the positions a game
searched are stored with its analysis. A move worse than `good` whose ply lies after the
opening phase (§13.9) also needs the engine's other candidates there (the tactics' "missed",
below): the position before it is searched again at `engine_multipv` lines, to
min(`engine_depth`, 16) (multipv N costs several times multipv 1: 4.8× at 3 lines), and its
top moves are the full-depth best move followed by that search's other moves, `engine_multipv`
in all. Every other ply keeps the full-depth best move alone. Per position the White-relative
eval is stored (centipawns, mate = ±(100000 − moves)); per ply the class of the move played,
its win% lost / 100, and the engine's top moves in the position before it as UCI strings
(§13.6, keyed by engine name, depth, multipv). Win% = 50 + 50·(2/(1 + e^(−0.00368208·cp)) − 1) for the
mover; accuracy = clamp(103.1668·e^(−0.04354·loss) − 3.1669, 0, 100) (lichess's formulas);
classes by win% lost: ≤ 0.5 `best`, ≤ 2 `excellent`, ≤ 5 `good`, ≤ 10 `inaccuracy`, ≤ 20
`mistake`, else `blunder`. A game already cached for the same engine, depth and multipv (with
one entry per ply) is not searched again; new analyses are stored as each game finishes.
Progress is reported per ply (sized by the games' total plies, cached ones counted as done);
cancellation is checked between plies and games, and every engine is closed on every exit. No
engine, one that cannot start, or one that fails raises `EngineError`.

The notebook ran two passes (opening at multipv 1, the rest at multipv N at the full depth);
with a real engine the single pass can differ from it where the search's result depends on its
multipv, depth (a weak move's candidates) or hash history, or on the moves that led to a
cached position. A golden test runs both on the notebook's cached games with the same
deterministic stub engine (its result a function of the position alone) and requires equal
results: equal top moves wherever the statistics read them (a move worse than `good`), the
best move elsewhere.

**Statistics** (only games with an analysis count; `n` = analysed games; minimum 1):
- *Opening quality* per (colour, family): the player's and the opponent's moves of the
  opening window (plies ≤ the opening-phase end), plies ≤ the book depth as `book` with
  accuracy 100. Families are ranked by mean accuracy shrunk toward the overall mean by 4
  games' weight; the mean's t interval is reported.
- *Forks* (the moved piece then attacks ≥ 2 enemy pieces) and *skewers* (a bishop, rook or
  queen attacks an enemy piece with a no-more-valuable non-king enemy piece directly behind;
  values P1 N3 B3 R5 Q9 K1000), over the player's moves after the opening phase: *found* if the
  move makes the pattern and is `best`/`excellent`/`good`; *missed* if it does not, is worse
  than `good`, and one of the engine's top moves makes it (credited to the first such).
- *Advantage*: the player's peak lead / deficit in pawns over the evals after plies 1 …
  capitalization-window end; per threshold (+1.5, +2, +3, +4 / −1.5, −2, −3, −4; cumulative)
  the games reaching it, those won (lead) or not lost (deficit), and a Wilson interval.
- *Mistakes by phase*: inaccuracies, mistakes, blunders per analysed game for the player and
  the opponents in the opening window, the middlegame (to the capitalization-window end) and
  the endgame, and overall (their sum); intervals: Wilson on the per-move rate × moves per game.

| Section | Content besides `status`, `n` |
|---|---|
| `opening_quality` | `colors.{white, black}`: ranked `{family, avg_accuracy, ci, games, moves, classes: {book, best, …, blunder}, main_issue (blunder/mistake/inaccuracy/null), win, draw, loss}` |
| `forks`, `skewers` | `rows`: `{piece, found, missed}` for pawn … king |
| `advantage` | `capitalization`, `resourcefulness`: `{threshold, games, converted, rate_ci}` |
| `mistakes_by_phase` | `phases.{opening, middlegame, endgame, overall}`: `{user, opponent: {inaccuracy, mistake, blunder}, user_ci, opponent_ci: {…}, user_total_ci, opponent_total_ci}` |

### 13.11 The report job

`player_eval/jobs/report_job.py` builds one report for a `ReportCriteria`; it blocks, for a
worker thread. `ui/player_eval/report_job_worker.py` runs it in a `QThread` and turns its
callbacks into signals: `phase`, `progress`, `consent_needed` (answered with
`answer_consent`), and exactly one of `finished`, `cancelled`, `error`, `user_agent_error`.

1. **Checking.** One request: the platform's game count. A fresh cache (§13.5) is extended to
   now without downloading. Otherwise the missing parts are planned: *forward*
   `[covered_to + 1, now]`; *backward* `[window start, covered_from − 1]` for a window that the
   coverage does not reach, or for `last_games` N with fewer than N matching cached games
   (and the account's start not reached) `[0, covered_from − 1]`, stopping once enough
   matching games were found. An empty cache plans one backward step from now.
2. **Consent** (DESIGN §8), only when something is planned. `player_eval.download`: `always`
   allows, `never` denies, `ask` (default) asks with an estimate (DESIGN §4): requests
   (chess.com: archives + one per month, or N ÷ cached games per month for `last_games`;
   lichess: one per step; at most the budget), games to download (the count difference
   forward, the missing N backward, else unknown), games and plies to analyse, and seconds
   (1 s per request, 20 games/s, 0.05 s per ply per engine). Cancel ends the job.
3. **Downloading** (Allow), within the request budget (default 60). Complete parts go to the
   cache as they finish: chess.com month by month (backward), a lichess stream once it ends
   or once enough games were found (covering from the oldest game seen), a forward step when
   it ends. A backward step from 0 that runs out marks the account's start. After all steps,
   the probe's count is stored. A failed download (network, budget) adds the warning
   `{"code": "download_incomplete", "section": "games"}` and the report is built from the
   cache; a `UserAgentError` ends the job.
4. **Analysing** (when an engine is configured): the selected games, at most
   `max_engine_games` (default 100), above that a uniform sample seeded by the report id
   (`meta.engine.sampled_ids`). An engine error adds `{"code": "engine_unavailable",
   "section": "engine"}` and the report has no engine sections.
5. **Building** the sections (§13.9, §13.10) from the selected games (`last_games` N: the N
   most recent matching cached games; a window: those that ended in it), with `low_sample`
   warnings, and **saving** the report (§13.2) under a new id. `meta.excluded` counts this
   job's exclusions. When the report has fewer games than requested, the view shows "N of M
   requested games" (`games_shortfall`). An `ok` `rating_history` gets `all_time_best`: the
   platform's best rating for the time control from the cached profile (§13.12; no request,
   so also offline), left out when there is no cached profile or it does not say.

Cancellation is checked before and after each phase announcement, and inside the download and
the analysis; it raises `FetchCancelled`, and what was stored in the caches stays valid.

- **Offline**: a job with `offline` sends no request at all — no probe, no plan, no consent,
  no download — and builds from the cache (used while the User-Agent settings are unusable).
- **Preview** (no request): the cache's coverage, the matching cached games, the planned
  steps and the estimate, assuming a cache updated within the last 10 minutes is current;
  with downloads off (offline, or `never`) nothing is planned and only cached games count.
  The expected game count is N for `last_games` when something is planned, else the
  cached count (a window with a plan: unknown).
- **Update cache**: the check and the download for the criteria, without consent (the user
  asked) and without a report; returns the new games stored.
- Progress during the download carries the requests sent so far.

### 13.12 The player evaluation page

The sidebar's "Evaluation" page (§8 Navigation).

- **Onboarding**: with no players (§13.3), a title, one sentence and the add-player widget
  of the settings dialog (§8), nothing else. Adding the first player shows the summary.
- **Header**: at the top left, the selected player (platform badge + username) opening a
  menu of every player with its badge (the selected one checked and bold), then, after a
  small blank gap, a plain **Manage players…** row that opens the settings dialog's Evaluation tab at the player list (focused; the username
  field without players). The selection starts at the default player, stays for the run
  of the app while the player is listed and falls back to the default when it is removed.
  At the top right, the page's navigation: **Summary**, **Reports**, **New report**
  (§13.13).
- **Summary** (DESIGN §10): the username; platform, real name, country, joined and last
  online dates (where the platform gives them); **Refresh** with "Updated {date}, {time}"
  (or "Not loaded yet"); and a table: per time class (bullet, blitz, rapid, classical,
  daily) the rating, best rating, games, wins, draws and losses, then a total of games,
  wins, draws and losses over the known values. "—" stands for anything the platform does
  not give. Counts use thousands separators; ratings never do (1523, also in reports).
  Below the table, a *Downloaded games* card: the games cached (all, and of the time control
  chosen in New report, §13.13), the newest game's date and time, when the cache was last
  updated and how long ago ("Never updated" without a cache). **Update cache** runs the
  job's Update cache (§13.11) for New report's criteria in a worker thread, with its count
  of games and requests and a Cancel button, and reports the new games in the card.
  **Clear cache** asks first, then deletes the player's cached games and coverage (reports
  are kept). While the User-Agent settings are unusable Update cache is disabled.
- **Games** (below *Downloaded games*): every cached game of the player (§13.4), newest
  first, 20 to a page with **‹ Newer** / **Older ›** and "Page n of m" (the pager only with
  more than one page) and the number of games. A time-control filter above the table —
  **All** (the default) / **Rapid** / **Blitz** / **Bullet** — limits the list, the pages and
  the count to that time class (classical and daily games appear under All only); choosing
  one goes back to the first page, and the choice is kept while the page is open (also
  across players) but not saved. The filter is hidden while the player has no cached games.
  Columns: time control (bullet … daily), "White vs. Black" (the player's name masked and
  the opponent's hidden in streamer mode), the player's result (Won in green, Lost in red, Draw) and the end date and
  time. No sorting. The rows are read from the records' heads, without replaying moves; the
  list is read again when the Summary is shown and after a cache update, a clear or a report
  job. "No games downloaded yet" without games; "No cached games of this time control" when
  only the filter leaves none. A game that is no longer cached when clicked says so and the
  list is read again.
- **Analysis board**: clicking a game replaces the page with a board and a panel laid out
  like the puzzle-solving view (§8). The board shows the game from its first position,
  oriented with the player at the bottom and the opponent at the top, and takes no moves.
  The panel: **← Summary** (back to the Summary) and, at the right of that row, *Open in
  analysis board* (§15.6), the opponent then the player (name and
  rating), the time control and date, "{result} · {how it ended}", the book box (below),
  then one scrolling area — the evaluation graph, the move review's class and accuracy
  tables (below), then the moves in SAN, numbered, the current move highlighted and kept in
  view (the start of the game scrolls the area to its top) — and at the bottom the four
  move-navigation buttons of §7.2 (keys Home, Left, Right, End); everything above and below
  the scrolling area stays in view. Clicking a move shows the position after it. A single
  step is animated and plays its move or capture sound; a jump is instant.
- **Evaluation on the board** (`player_eval/live_eval.py`): opening a game evaluates every
  position (the start and after each ply) with the engine of §13.10 at the settings' depth,
  multipv 1, in the background; the board stays usable throughout.
  - *Evaluation bar*, left of the board and as tall as it: White's winning chances (§13.10's
    curve) as White's share, White's part on White's side of the board; the score at the
    leading side's end (`+1.3`, `-0.4`; `#3` White mates in 3, `#-2`, `#` mate on the
    board). It shows the shown position's score as soon as it is known and slides to a new
    one; until then it stays where it was, without a score.
  - *Graph*, above the moves: White's winning chances against the ply, the area under the
    curve light and above it dark, a midline at 50% and a line at the shown ply. Hovering
    draws a line at the ply under the pointer and shows a tooltip at once ("12. Nf3: +0.8",
    "12… Nc6: …", "Start: …"); clicking shows that ply's position.
  - *Progress*: until every position is known, the graph's place shows a bar of the positions
    searched and "Evaluating: about N seconds left" (the time so far per position times the
    positions left; "Evaluating the positions…" before the first). Without an engine it says
    so (install Stockfish or choose it in the settings); if the engine stops, that the
    positions could not all be evaluated (under the graph if the preview's evals stand).
  - *Preview*: at a depth of 18 or more, every position still to search is first searched to
    depth 12 (about a second for a game), so the graph, the bar and the move review stand
    almost at once; the full-depth searches then replace the preview's scores one by one (the
    shown position first), and the review follows. Meanwhile one small line of text under the
    graph (no bar; cut short, whole in its tooltip, if the panel is too narrow) says
    "Deepening the evaluation: about N seconds left" (the time left counts the full-depth searches only; "Deepening the evaluation…"
    before the first). Preview scores are kept in memory at depth 12, never stored.
  - *Speed*: up to the settings' engine count of engines search side by side, sharing the
    settings' threads (§13.10: a game with fewer positions to search than engines splits the
    whole budget between the engines it uses), kept running between games for the page's life
    (stopped when the window closes); a warm engine lent again is set to its new share.
    The shown position is searched first whenever it is still pending; each engine then goes
    on with the position after its last one, an idle one starts in the middle of the
    largest stretch no engine is working through. Searched positions are kept in memory
    (50,000, least recently used out) keyed by engine, depth and position without the move
    counters, and stored in the analysis cache's `positions` table (§13.6), which is read
    for the positions memory lacks, so positions shared by games (openings), or searched by
    the engine pass, are searched once. A game whose
    analysis is in the analysis cache (§13.6) at the settings' depth — a report's at the
    settings' multipv first, else the board's at multipv 1 — is not searched; a game the
    board evaluated completely is stored there at multipv 1 (its moves classified as the
    engine pass does). Checkmate, stalemate and insufficient material are scored without
    the engine. Each position is sent with the moves that led to it (repetitions count).
  - Leaving the game or opening another cancels the evaluation after the searches under way
    (what was searched to the full depth stays in memory and is stored); a change of the
    engine settings starts it again.
- **Move review** (`player_eval/move_review.py`): once every position is known, each move
  gets one class from the positions' scores and the engine's best move in each (so a game
  read from the analysis cache is reviewed alike, and nothing more is searched). With *win%*
  the mover's winning chances (§13.10's curve) and *outcome* the mover's standing — mated,
  losing (win% < 30), equal, winning (> 70), mating (a mate score):
  - *Best*, *Excellent*, *Good*, *Inaccuracy*, *Mistake*, *Blunder*: by the win% the move
    lost, with §13.10's thresholds; the engine's best move is always at least *Best*.
  - A *chance*: the opponent's previous move gave the mover more than 10 win% and raised
    the mover's outcome.
  - *Brilliant*: a *Best* move that sacrifices material — after it the opponent wins at
    least 2 pawns more than the move took by exchanging (legal captures, least valuable
    attacker first; P1 N3 B3 R5 Q9) on one of the mover's knights, bishops, rooks or queen
    — from a position below 90 win%, ending at least equal.
  - *Great*: any other *Best* move that takes a chance (its outcome is better than before
    the opponent's error), unless obvious: the only legal move, checkmate, or a capture
    that wins material by exchange.
  - *Miss*: a move worse than *Good* that wastes a chance (its outcome is worse than the
    one the chance gave); it replaces the inaccuracy, mistake or blunder.

  Shown (each class in its colour: brilliant teal, great blue, best green, excellent and
  good lighter greens, inaccuracy yellow, mistake orange, miss light red, blunder red):
  - *Table*, under the graph: a row per class (Brilliant, Great, Best, Excellent, Good,
    Inaccuracy, Mistake, Miss, Blunder, each with its coloured dot), a column per side
    (White's name, then Black's; the player's masked and the opponent's hidden in streamer
    mode) with the counts.
  - *Accuracy*, under the class table, its columns lined up with it: "Accuracy" and the same
    two columns, rows Opening, Middlegame, Endgame and Overall (bold): each side's accuracy
    over its moves in that phase (§13.9's phases: the opening to
    `min(max(book_ply + 6, 10), 30)`, the middlegame to that ply + 40, the endgame after),
    Overall over all its moves; one decimal ("87.3"), "—" where the side made no move in the
    phase. As lichess's game accuracy: each move's accuracy is §13.10's formula on the win% it
    lost, its weight the population standard deviation of White's win% over a window of
    `clamp(plies / 10, 2, 8)` positions ending just after it (the first moves, whose window
    would start before the game, share the first window), clamped to 0.5..12; the accuracy is
    the mean of the moves' weighted mean and their harmonic mean (an accuracy below 1 counting
    as 1). Weights come from the whole game, also for a phase's rows.
  - *Graph*: a dot on the curve at the position after each brilliant, great, mistake and
    blunder of either side, and after each of the player's best moves and misses.
  - *Moves*: brilliant (`!!`), great (`!`), best (`★`), mistake (`?`), miss (`✕`) and
    blunder (`??`) moves of either side in their colour, bold, with the symbol after the
    SAN (the current move keeps its highlight).
  - *Arrows*: when the shown position follows an inaccuracy, mistake, miss or blunder, fixed
    arrows (§8) show the engine's best answer to it in red and its best move instead in
    green — after the player's own miss only the green one. Showing another position
    replaces them.
- **Book** (`player_eval/book.py`): a drop-down box in the panel, where the opening was. Its
  first item is the game's opening (ECO and name; "Unknown opening" without them) and means
  no book: the review is the engine's alone. Then come the user's openings (§14, every loaded
  opening, rescanned when a game is opened) played by the player's colour in this game,
  sorted by name (case-insensitively); without any the box is disabled and its tooltip says
  "None of your openings is played as White" (or Black). Each game opens with the first
  item. Choosing an opening updates the review at once (nothing is searched again):
  - *In book*: the opening's lines (a White line from the initial position, its first move
    included, §14.1) give per position (EPD, so transpositions meet) the moves of either
    side they play. The game is in book from its first ply for as long as each move is one
    the lines play in its position; the first that is not ends it for the rest of the game.
  - *Book moves*: of the plies in book, every move of the player, and every move of the
    opponent that is not an inaccuracy, mistake, miss or blunder. A book move counts as
    *Book* in the class table and with accuracy 100 in the accuracy table (its weight
    unchanged); the opponent's errors in book keep their class and accuracy.
  - *Shown*: the class table gets a *Book* row (khaki-brown dot) between Good and
    Inaccuracy, only while an opening is chosen. The last ply in book (none when the first
    ply is not) is marked: on the graph with a khaki-brown dot at the position after it, in
    the move text in khaki-brown, bold, with an open-book icon before the SAN and no symbol
    — in place of its own class's mark there, unless that mark is an error's (a mistake,
    miss or blunder dot or text), which stays. Every other move's text, the graph's other
    dots and the arrows keep the engine's classes.
  - *Missed book move*: when the move that leaves the book is the player's (the last book
    move, if any, being the opponent's), the position after it shows the lines' move(s) in
    the position before it as brown fixed arrows (§8), with the error arrows if that move
    was an error too (a green one that is a book move is left out). None when the opponent
    leaves the book or the game follows it to its end. Shown whether or not the evaluation
    is complete.
  - Book moves are never stored: the analysis cache (§13.6) keeps the engine's classes.
- **The profile cache**: `player_eval_cache_dir/profiles/<platform>/<platform_id>.json`
  (`{"version": 1, "fetched_at_ms", "utc_offset_s", "account", "real_name",
  "avatar_url", "country", "joined_ms", "last_online_ms", "per_class": {time class:
  {"rating", "best", "games", "wins", "draws", "losses"}}}`, unknowns `null`). The page shows
  the cached profile at once; it fetches (`get_profile_stats`, §13.8, through the HTTP
  client, §13.7) in a worker thread when there is none and the page is shown, or on
  Refresh. Meanwhile a small busy bar shows and Refresh is disabled; a profile arriving for
  a player no longer selected is cached but not shown. A failure leaves the cached profile
  and says "Could not refresh: {reason} Showing the saved profile." (or "Could not load the
  profile: {reason}" without one); the reason names the kind of failure (no connection, not
  found, slow down, the site's problem, an unexpected answer). Removing a player with its
  data deletes its cached profile too. A damaged cache file counts as no profile.
- **User Agent**: before fetching, the page builds the User-Agent from the settings (§13.7,
  no request). If the username or email is missing or invalid — also when the worker reports
  it — the page shows, instead of a busy bar, an error or the table, a red panel "User Agent
  not set up" saying downloads are off until both are filled in under Settings > General >
  User Agent, with the problem (never the value) and **Open settings**, which opens the
  settings at that section with the first empty field focused; Refresh is disabled. Saving
  the settings, and showing the page again, check again and lift the block once they are
  usable.

### 13.13 New report and Reports

**New report** (the player page's third section):

- *Time control*: one of bullet, blitz, rapid, classical, daily (classical is hidden for a
  chess.com player, which has none); *Rated games only* (on by default).
- *Games*: **The last games** — 40 (default), 60, 100 or Custom (10–1,000; the field enforces
  the bounds) — or **A period** — Day, Week, Month (default), Quarter, Year (rolling, §13.2)
  or Custom: from / to dates (ISO format, not after today). A custom period that ends before
  it starts or spans five years or more says so and Generate is disabled.
- *Estimate* beside **Generate report**: "~N requests, ~D games to download, ~M games to
  analyze, about T minutes" (the parts the preview knows), or "No downloads; ~M games to
  analyze" when nothing would be downloaded.
- *Insufficient sample*: when the expected games (§13.11 preview) are fewer than 20, an
  amber warning says so (it does not block).
- *Generating* runs the report job in a worker thread (§13.11). The form gives way to two
  stages, each with a detail line and a bar: **1. Downloading games** (checking, waiting for
  the answer, "n of ~m games downloaded (r requests)", then "Done: …", "Not needed", "Skipped:
  using the cached games" or "Skipped: the User Agent is not set up (Settings > General).") and
  **2. Generating the report** (analysing moves n of m, building, saving), and **Cancel**.
- *Consent* (DESIGN §8): when the job asks, a popup says how many of the requested games
  are cached and shows the estimate, with **Download** (default), **Use cached games** and
  Cancel, and *Don't ask again*: with Download it sets `player_eval.download` to `always`,
  with Use cached games to `never`; with Cancel (also Escape) it is ignored.
- *Finished*: the page switches to Reports with the new report selected. Cancelled or
  failed reports say so in the form, which comes back.
- *User Agent* (§13.7): the view builds the User-Agent when shown, when the player changes,
  when the settings are saved (while it is blocked and idle) and before every action. While
  the username or email is missing or invalid the same red panel as the summary shows (the
  problem, never the value, Open settings),
  the summary's Update cache is disabled, and Generate becomes **Generate from cached games**: an offline
  job (§13.11), enabled only when the cache has matching games. The consent popup is never
  shown then.

### 13.14 Reports and the report view

**The list** (DESIGN §14, the page's Reports section): the selected player's reports in a
table sortable by every column — time control, the games chosen ("last 40 games", "last
month", "1 May 2024 to 31 May 2024"), the games ("n of m requested games" when short), the
period of the games, when it was created (the default order: newest first) and "Since then":
the cached games of the report's player, time control and rated filter that ended after its
last game (no network; "—" for none). Files the app cannot read are listed for every player
as "⚠ Damaged file" or "⚠ Made by a newer version" with the file name; they open nothing.
**Open** (also double-click / Enter), **Delete…** (asks; deleting the open report returns to
the list) and **Open folder** (`player_eval/reports`). A newly generated report is listed and
opened.

**The report view** (with **Save as PDF…**, §13.15, and **Generate Puzzles**, §13.16) renders a report from its JSON alone (DESIGN §6: no recomputation, the
current language): **← Reports**; the title (time control · criteria · games); the player and
when it was made, the games' period, the engine (name, depth, lines, the sample size when
sampled) and how many downloaded games could not be used; banners: "This report has n of m
requested games." when short, `download_incomplete` and `engine_unavailable` warnings, and a
note when it was made by another statistics version. Then one block per statistic, in this
order: results by colour (table with the Wilson interval on the win rate), how games ended
(chart), results by opening (families with their names folded under them), opponent rating
by result (table with the t interval), rating trend (chart and the notebook's caption: the
direction, the slope per week with its interval and the peak: the all-time peak when the
report records `all_time_best` — the larger of it and the sample's peak — else the peak of
the sample; the chart draws the peak as a dotted line, but an all-time peak more than a
quarter of the data's range above the ratings and band is only named in the legend, "above
the chart", so the ratings are not flattened), time per move
by phase (chart, games without clock data), results by time advantage (table, games
excluded), results by day of week and time of day (chart in the report's UTC offset), opening
quality (a table per colour: accuracy with its interval, games, moves, moves by class, main
issue, record), forks and skewers (charts), advantage capitalization and resourcefulness
(chart), inaccuracies/mistakes/blunders by phase (chart). Each block has its title, "Small
sample (n games): read this with care." when the report warns about it, the report
notebook's method note where it has one, and its content; a section without enough games
says "Not enough data: n games here, at least m needed." instead. A report without engine
sections shows one "Engine analysis" block saying it has none.

**Charts** (`player_eval/charts.py`, ported from the notebook's `charts.py`): the same chart
types, colours (wins green, losses red with hatching, draws grey dotted), whiskers and log
scale, drawn from the sections with matplotlib's Agg canvas (no `pyplot`, no Qt) as PNG,
in a worker thread while the view shows "Drawing the chart…", each chart shown as soon as it
is drawn (leaving the report stops the drawing before the next chart). The charts of the last
8 reports are kept in memory per content, colours and language, so a report opened again
shows them at once. Charts are scaled to at most 860 px wide
(narrower to fit a narrow view, the height following) and centred. The view never scrolls
sideways: tables shrink their columns and wrap their text and headers, and the PDF save
status wraps on its own line. In the view a chart is drawn on the app's window colour, with its text colours
for titles, labels, axes and whiskers (labels on coloured marks stay black), and drawn again
when the palette changes (light/dark); the PDF's charts are drawn on white as in the notebook.
Every label goes through `tr()`. Matplotlib (with NumPy, Pillow and its other dependencies)
is a runtime dependency (`about.LIBRARIES`, `THIRD_PARTY_NOTICES.md`, the PyInstaller spec).

A golden test renders the fixture report (`tests/player_eval/fixtures/report_fixture.json`,
made by the real pipeline on generated games) and a variant without engine analysis offscreen
and compares the view's structure — titles, notes, banners, table shapes and headers, charts
drawn — with `tests/ui/golden/`; pixels are not compared.

### 13.15 Report PDF

**Save as PDF…** at the top of the report view asks where to save, suggesting
`<date> <username> report.pdf` in the user's documents folder (the report's creation date,
ISO; ".pdf" is added when missing), then writes the PDF in a worker thread (atomically), and
says "Saved to …" or why it failed.

The PDF (`player_eval/pdf.py`, fpdf2, ported from the notebook's `pdf_report.py`) is made
from the report JSON and its charts only (drawn again on white, not the view's): the same
document as the view (`player_eval/report_text.py`: title, meta lines, banners, blocks with
their notes, insufficient states and method notes), on A4 portrait in DejaVu Sans (from
Matplotlib; fpdf2's built-in fonts are Latin-1 only), with the notebook's layout: a section
title is never left at the bottom of a page without its notes and content (a chart with its
caption), grey-headed tables, an opening's variations indented under its family, opening
families with at most 2 games folded into one "Other" row, per colour the 3 best-played and
the 3 to-study opening families, the notebook's table footnotes (Wilson and t intervals) and
chart captions (advantage, mistakes, time, schedule), and "Page n" at the foot. The notebook's
profile, rating-table and key-insight pages are not reproduced: they read the chess.com
profile, which a report does not hold. fpdf2 (with defusedxml) is a runtime dependency;
`pypdf` reads the PDFs back in the tests.

### 13.16 Puzzle set from a report

`player_eval/missed_tactics/` (Qt-free) turns the games of a saved report into a new user
puzzle set (§4.2) of the user's missed tactics. It blocks, for a worker thread; finding the
puzzles (`generate_from_report`) and saving them (`save_puzzle_set`) are separate, so a save
refused for its name can be retried under another without searching again. Every threshold
below is a named constant of the module given, to be tuned on real reports.

**Preconditions** (`unavailable_reason`, `Unavailable`): the report has engine analysis
(`meta.engine` not `null`), else `no_engine_analysis`; an engine is found (§13.10 `engine_path`),
else `no_engine`; and at least one *analysed game*, else `no_analysed_games`. The analysed
games are the report's games (only `meta.engine.sampled_ids` when sampled) still in the game
cache (§13.4: the player's games of the time class ended at the row's `end_time`, same id)
with an analysis under the report's engine id, depth and multipv that has one entry per ply
(§13.6). The user's colour is the row's `color`. Their number is the "games" the dialog names.

**Candidates** (`candidates.py`, caches only): each user move after an opponent move (not
White's first move) whose cached class is `inaccuracy`, `mistake` or `blunder` and that is not
the engine pass's best move, compared by the user's outcome band (`move_review.outcome_band`:
mated, losing, equal, winning, mating) after the best move (the position's eval) and after the
move played:
- `mistake` / `blunder` (a *miss*, §13.12, is one of these or an inaccuracy that lost the
  outcome): kept if the best move's band is better;
- `inaccuracy`: kept if the band is better or the best move mates;
- not kept when the user's win% after the move played is above `FAR_AHEAD_WIN` (90) — they won
  anyway — unless the best move mated in at most `FAR_AHEAD_MATE` (5);
- a shot missed again on the user's next move (that move also kept by the rules above, with
  the same best move) counts only the first time;
- a position (EPD after the setup move) already kept, in this game or an earlier one, is not
  kept again.

Candidates are taken oldest first: the game's end time (then id), then the ply. Their number
is the progress total.

**Lines** (`lines.py`): each candidate is searched from the position after the opponent's
move (the user to move), at the report's engine depth; every search also stops after
`MAX_NODES` (20 000 000) nodes, which bounds the rare search that would take minutes at a deep
depth. The user's moves come from a multipv-2 search and must be *unique*: the second-best
move's win% (§13.10's formula, for the mover) is at least `UNIQUE_WIN_GAP` (25) points lower,
or, when the best move mates in n, the second does not mate or mates in at least n +
`MATE_SLOWER_BY` (1). The first move is checked at `SHALLOW_DEPTH` (8, when the report's depth
is deeper) before the full depth, so only the candidates that pass the cheap check get the
expensive one; the cheap check asks for a gap of only `SHALLOW_UNIQUE_GAP` (15) points (a shot
can look less forcing at a low depth), the full-depth check for the full gap. The opponent's
replies are the engine's best (multipv 1). After each user move the line stops and is kept
when:
- *mate*: the move checkmates (when the first search found a mate in at most
  `MAX_USER_MOVES`, only checkmate ends the line);
- *material*: the user has won at least `MATERIAL_GAIN` (2) pawns (P1 N3 B3 R5 Q9) since before
  the setup move, net of the most the opponent can take back at once by exchanging on one of
  the user's pieces (least valuable attacker first, §13.12's exchange rule);
- *defence* (the first search found the best move equal — win% 30–70 — and the second
  losing, below 30): the move draws (stalemate, insufficient material, threefold repetition
  in the line), or the opponent's forced reply does (the line then ends on the user's move
  before it), or the user's next move is no longer unique while the position still holds
  (win% ≥ 30): the line ends on the last forced move;
- *advantage* (not defending): the forced moves end — the user's next move is no longer
  unique, or `MAX_USER_MOVES` user moves are played — with the user's win% (the best move's)
  still above `ADVANTAGE_WIN` (70, `move_review`'s winning band): the line ends on the last
  forced move. A mating line whose next move has an equally fast second mate ends this way.

The candidate is dropped when its first move is the only legal move or not unique, a later
user move is not unique (outside the defence and advantage cases), the position is over
otherwise (a stalemate the attacker gives, the user mated), nothing resolves within
`MAX_USER_MOVES` (6) user moves (outside the advantage case), or the whole line is one move
taking back on the square where the setup move captured (unless it mates, or the move played
took back on that square too — with the wrong piece); taking a loose piece stays. A line always ends on a user move
(odd ply count, §3.4). At most `MAX_PUZZLES_PER_GAME` (3) puzzles come from one game (its
earliest).

**Engines** (`generate.py`): as many engines as the settings allow (§13.10: the engine count,
at most the thread budget), never more than the candidates, each on one thread (`Threads` 1)
with a `HASH_MB` (16) hash, each taking one candidate at a time; every candidate starts a new
game (`ucinewgame`) and every search is to a fixed depth and node limit, so the same caches
and engine give the same puzzles. Progress (`PuzzleProgress`) is the candidates checked, their total and the
puzzles found so far (after the per-game cap), reported from the calling thread. Cancellation
is checked before every search and raises `FetchCancelled`; an engine that cannot start or
fails raises `EngineError`; every engine is closed on every exit.

**The set** (`build.py`): each puzzle's position is the board before the opponent's move
(normalised, §3.5), its setup move that real game move, its solution the line; no rating, no
themes. The puzzles keep the candidates' chronological order, in one tier ("Missed tactics",
translated when the set is made) with sections of `SECTION_SIZE` (20) puzzles labelled
"Missed tactics 1", "Missed tactics 2", …; a new random `set_id` each time it is saved; the
`source` metadata `chess-trainer player evaluation report <report id>` when the caller gives
the report's id. The set's name is its file's stem (§4.2 *Create*), including any " (2)".

**Naming**: the default name (`default_set_name`) is `"{date} {time_class} Puzzles"`
(`player_eval.puzzles.default_name`): the report's creation day in its UTC offset
(`format_day_month`, e.g. "19 Oct") and its translated time class ("19 Oct Blitz Puzzles").
The name the user types goes through §4.2's name rules; a refused name keeps the found puzzles
(`SET_NAME_PROBLEM_KEYS` names each problem's message, `UNAVAILABLE_KEYS` each precondition's).

**The dialog** (`ui/player_eval/puzzles_dialog.py`): **Generate Puzzles** beside **Save as
PDF…** in the report view (§13.14), always enabled, opens a modal dialog at once.
- *Unavailable*: when the report has no engine analysis, no engine is found, a report job or
  cache update is running (§13.13), or the search finds no analysed games, the dialog says why
  and "Please try again later." with **Okay** only, and runs no engine. A search that fails
  (`EngineError`) says so the same way.
- *Searching*: `generate_from_report` runs in a worker thread (`FetchTask`, opening its own
  analysis store) behind a progress bar of the candidates checked of their total ("Checked n
  of m positions") and **Cancel**. Cancel, Escape and closing the dialog cancel the search,
  which closes its engines; so do leaving the report view and quitting the app.
- *None found*: "No missed tactics found in these games." with **Cancel** only.
- *Found*: "File name:" over an empty field whose placeholder is the default name, then "A
  puzzles identified in B games", **Cancel** and **Create** (the default button: Enter;
  Escape is Cancel). The field cannot take `< > : " / \ | ? *`, control characters or a
  leading dot, nor more than 100 characters. Create saves (`save_puzzle_set`) under the typed
  name (empty or white space: the placeholder); a name the library refuses (a Windows device
  name, a trailing dot) is shown under the field and Create can be pressed again without
  searching again. Saved, the dialog closes and the report view's status line (the PDF's,
  §13.15) says "Created “name” (A puzzles)" with the final name, numbering included. The set is
  in `sets/`, which the set library watches (§4.2): it is listed without a restart.

---

## 14. Opening training

Opening training drills the user's own opening repertoire with the puzzle machinery: an
*opening* is an ordinary `.wpset` file (§3) whose puzzles are the repertoire's *lines*, trained
in the solving view with the puzzle events (§5, §7) in a learn and a practice mode (§14.3, §14.5). A few
openings are bundled with the app (§14.2); the user builds others (e.g. with `wpset`, §14.1) and
drops them into the openings folder; *opening folders* (§14.7) group openings that fit together, and a folder's repertoire
can be practised as a whole from the first move (§14.8). The opening training page shows the
openings and folders the user *pinned*; libraries list all of them (§14.9). The Qt-free code is
the `openings` package; the UI is `ui/opening_view.py`, `ui/opening_library.py`,
`ui/opening_commands.py`, `ui/opening_trail.py`, `ui/opening_stats_view.py`,
`ui/opening_folder_dialog.py` and `ui/folder_icon.py`.

### 14.1 Opening files

An opening is a `.wpset` file (§3: same container, compression, records, identity and digest
rules) whose metadata (§3.3) holds:

| Key | Required | Value |
|---|---|---|
| `opening.side` | yes | `white` or `black`: the side the user plays. |
| `opening.fen` | no | A FEN for the card's board image (only its piece placement is used). Default: the position after the first line's setup move. |

- **Name**: the set's `name` header field (§3.3).
- **Lines**: each record (§3.4) is one line. The setup move is the opponent's move, the solution
  the user's repertoire moves with the opponent's replies in between, so the user side (§2) of
  every record MUST equal `opening.side`. A line for White therefore starts after White's first
  move (its pre-setup position already has that move played); a line for Black may start from the
  initial position. Tiers and sections group lines as they group puzzles.
- **Progress** is *not* stored in the file (the payload is immutable, §3.7): a new opening starts
  at 0, and its progress is derived from the event log (§14.3).
- A file is *not an opening* (a problem, §14.2) if `opening.side` is missing or not one of the two
  values, if `opening.fen` is present but not a valid FEN, or if a record's user side differs from
  `opening.side`.

With the set builder: `wpset from-pgn LINES.pgn -o OUT.wpset --setup-move first-move --name NAME
--meta opening.side=white [--meta opening.fen=FEN]`, each PGN game's `FEN` header being the
line's pre-setup position (§10.2).

### 14.2 Loading

Openings are the *bundled openings* plus the files in `user_data_dir/openings/` (§4.1), created
when missing, loaded by the set library of §4.2 with the bundled openings as its bundled sets:
the same scan (extension matched case-insensitively, dot
files ignored, decoded files cached by size and mtime), the same registration in `known_sets`
with its digest check (§3.7), the same id-collision rule (lexicographically first file name
wins) and the same robustness (an unreadable, invalid or non-opening file is a listed problem,
never an exception; an unlistable folder is logged and gives no openings). Unlike a puzzle set, a
new version of an opening may append lines under its `set_id` (§3.7), so a repertoire grows
without losing its progress. Ids are shared with puzzle sets in `known_sets`, so the events of an
opening are keyed by its `set_id` like any set. The folder is rescanned each time the opening
page is shown and, while it is shown, whenever the folder or a file in it changes (watched, as
§4.2; a burst of changes rescans once). There is no import or remove in the app: the page shows
the folder and the files are managed by hand.

**Bundled openings** are `resources/openings/*.wpset` (§4.1), read through `importlib.resources`
in file-name order and listed before the folder's openings. Like the default puzzle set (§4.2)
they are read-only, always available and cannot be removed: they are not in the openings folder,
so they have no file to show ("Show in file manager" is left out of their menu, §14.9), and a
file in the folder with the id of a bundled opening is a listed problem (the bundled opening
wins the collision). Their events, pins and folder membership work as for any opening. A bundled
opening that does not load or is not an opening is a broken install (an error, not a problem).
They are built by `scripts/build_default_openings.py` from the checked-in PGN files in
`scripts/openings/` (one game per line with the `FEN` header of §14.1, setup move first; runs of
games with the same `StudyName` header are the sections, labelled by it, §10.2), with
a fixed `set_id`, name, tier `Lines`, and metadata `license` (`CC0-1.0`), `opening.side` and
`opening.fen` from the script's recipe; the build is deterministic, `--check` verifies the
bundled files are up to date, and the script refuses to replace a bundled file whose lines
would change other than by appending (§3.7). The bundled openings:

| File | Name | Side | `set_id` | Lines |
|---|---|---|---|---|
| `alien_gambit.wpset` | Alien Gambit | white | `08d225b7-fe06-4a13-b906-3eea690d148c` | 83 |
| `counter_damiano_defense.wpset` | Counter Damiano Defense | white | `9d540e09-ae3c-4202-b349-f07e77f67b30` | 27 |
| `halloween_gambit.wpset` | Halloween Gambit | white | `61d0fa8e-959a-4cef-afad-e3a76177abdb` | 32 |

Each was first a file in the user's openings folder; it was bundled with the same `set_id`,
lines and sections (only the metadata changed: `license` added, `source` and `description`
dropped), so its progress, pins and folders carry over. The Alien Gambit's sections are
Caro-Kann and French, the Halloween Gambit's 5...Ng6 and 5...Nc6; the Counter Damiano Defense
has one.

### 14.3 Attempts and progress

Openings are trained in two *modes* (§14.5), learn and practice. A presentation of a line
(`puzzle_shown`, §5.4) records its mode in `data` (`{"mode": "learn"}` or `{"mode":
"practice"}`; a presentation without one, written before modes existed, counts as learn). An
*attempt* is a presentation that was completed (has its `puzzle_solved`); its *mistakes* are its
`move_attempted` events with `correct = 0` (wrong moves and hints, §7 rule 9), its *time* the
presentation's solve time (§5.5). An unfinished presentation is not an attempt. Everything below
is derived from the event log over all cycles and runs; nothing is stored
(`openings/training.py`).

- **Learned line**: at least `2` learn attempts, and no mistake in the latest one. A line that is
  learned can become unlearned again by a learn attempt with a mistake.
- **Learn progress** of an opening = learned lines / lines.
- **Practice window** of a line: its latest `30` practice attempts, oldest first. When a 31st
  attempt is recorded the oldest drops out of the window (it stays in the log).
- **Practice score** of a line = attempts without a mistake in its window / attempts in its
  window; 0 with an empty window. **Practice progress** of an opening = the mean practice score
  of its lines (unpractised lines count 0).

Both are in 0..1; percentages are whole numbers and 100% only means exactly 1.0, as in §12.12.

**The progress bar** (opening cards, the training panel, the statistics table) is one bar with
two layers: the learn progress in yellow from the left, and on top of it the practice progress
in green from the left, so the green part never hides how far learning went unless practice is
further along.

### 14.4 The opening page

The page shows only what the user pinned (§14.7, §14.9): the pinned folders and openings as
cards, mixed, in the order of the pins. The cards flow left to right and wrap, as on the endgame
page (§12.13), and the page scrolls vertically; they are reordered by dragging (§14.9). A pinned
opening whose file does not load has no card (it keeps its pin, §14.7). With nothing pinned
(and an opening or a folder to pin) the page says "Pin openings and folders to keep them here"
and how. An opening card shows:

- a static thumbnail of the opening's representative position (`opening.fen`, §14.1) in the
  user's board colours and piece set, from the user's side, cached and repainted as on the endgame
  page, with the pin toggle (§14.9) in its top right corner;
- the opening's name;
- the two-layer progress bar (§14.3), with "*l*% / *p*%" under it: the learned lines' share and
  the practice score, explained by its tooltip ("Learned: *l*% · Practice: *p*%");
- "Train", which opens the opening (clicking anywhere on the card does the same). Training
  rescans the folder first and trains the opening as its file is now; if the card's `set_id` is
  no longer loaded (its file was replaced by one with another id), the page is refreshed from
  that scan instead and nothing is trained, so no progress is recorded under a version that is
  gone. A library row (§14.9) trains the same way.

A folder card is described in §14.7. Below the cards, "All openings (*n*)" and "All folders
(*n*)" (every loaded opening, every folder) open the libraries (§14.9): two rows stacked in one
panel with rounded corners, a shade darker than the page, with a horizontal line between them;
each row's text is at its left and a chevron pointing right at its right. The panel is as wide
as the page up to `560` pixels, and centred when the page is wider. To the right of
the page's title is a single square "+" button (tooltip "Add a folder or an opening"); a click
opens a menu under it, right-aligned with it, of "New folder", which makes an opening folder
(§14.7; disabled without any opening, its tooltip then saying to add opening files first), and
"Import Opening", which opens the openings folder in the file manager (created if missing; the
files are added there by hand, §14.2). The opening statistics (§14.6) are opened from the
openings library (§14.9). Each time the page scans the openings folder it also prunes the pins
(§14.7). Without any opening the page says so and names the openings folder, with "Open
folder". Files that do not load are listed under "Not loaded" with their error. Progress is read
again whenever the page is shown and after "Erase data".

### 14.5 Training an opening

Opening a card trains the opening in the solving view (§7, §8): the same board, strict judging
(§7 rule 5), premoves, move navigation and sounds, but no cycles, quota or daily goal on screen.

- **Events** still need a current cycle (§5.4), so an opening has one hidden run: if it has no
  active run when it is opened (or when it is next trained after "Erase data"), one is started
  with the default strategy from today. It is never shown, completed, advanced or celebrated;
  `goal_reached` is never recorded for an opening.
- **Mode**: a Learn / Practice toggle at the top of the panel. An opening opens in learn mode
  while it has an unlearned line, else in practice mode. Switching the mode leaves the line on the
  board unfinished and presents the next line of the new mode.
- **Showing the move**: when the move to play is shown, the status line reads "Your move:
  *move*" (the expected move in SAN, e.g. "Your move: Nf3") instead of "Your move"; after a
  mistake it keeps the wrong-move colour. Nothing is drawn on the board (only a hint draws,
  §7 rule 9; in both modes it counts as a mistake).
- **Learn mode** shows the move to play whenever it is the user's turn. Lines come from
  a *rolling window*: the first at most `5` unlearned lines in set order. The next line is the one
  in the window presented least recently (never-presented lines first, then set order). When a
  line becomes learned it leaves the window and the next unlearned line in set order enters it.
  With every line learned, learn mode says so and offers practice.
- **Practice mode** shows the move to play only after a mistake: the wrong move is taken back as
  usual and the status line shows the move until the user plays it; otherwise it reads "Your
  move". Lines come in a *weighted random order* that favours weak and long-unpractised lines:
  each next line is drawn at random from every line but the one presented just before it (the
  line on the board when the mode was switched, or one chosen in the line selector, counts too),
  each with a chance proportional to its *practice weight*

  > weight = (`0.2` + (1 − *score*)) × (1 + min(*days*, `28`) / `7`)

  where *score* is the line's practice score (§14.3) and *days* the local days (§6.1, rollover
  hour) from the day of its latest practice attempt to today (below 0, after the clock went back,
  counts as 0). An unpractised line (empty practice window) has score 0 and *days* `28`, the
  highest weight (`6.0`); a perfect line practised today has the lowest (`0.2`), so every line
  keeps a chance. Weights are read from the event log before each draw (a mistake raises a
  line's chance at once); only the line presented last is held in memory. An opening of one line
  presents it every time.
- **Line selector**: a list of every line (number and moves in SAN, learned lines marked) in the
  panel; choosing one presents it in the current mode, out of the window or the weighted order.
  The next line after it follows the mode's rule again.
  - **Groups**: the lines are grouped by the moves they share. Grouping starts with every line in
    one group; while a group has more than `8` lines and splitting it keeps at most `12` groups, the
    largest such group (the first in set order on a tie) is split where its lines first differ
    (start position or move), one new group per continuation. A group's *moves* are those all its
    lines share (from the same start position), but never a line's last move; a group of one line
    split off from others keeps the moves up to and including the one where it left them. Groups
    are listed in the order of their first line, their lines in set order.
  - **Rows**: each group has a header row (bold, muted, not selectable) above its lines: its moves,
    or "… *branch*" with its moves from the first one differing from the previous group's
    (`… 7...Bf5 8. Ne5+`) when it shares a move with that group. A group sharing no move gets a
    rule instead, and none when it comes first. A line's row shows its number and its moves after
    its group's (`#37 · 8...Kg8 9. Bc4+ e6 10. g4`).
  - **List size**: the list drops below the selector (above it when there is no room) at most as
    tall as `16` one-line rows and `64` average characters wide (never narrower than the selector,
    never wider than the screen), and scrolls only vertically. A row too long for the width wraps,
    only before a move number (`10.`, `8...Kg8`), never inside a move; its continuation lines are
    indented by `3` average characters.
- The panel shows the opening's name, the mode toggle, the progress bar with "Learned *n* /
  *lines* · Practice *p*%", the line selector, and the line as "Opening #*n* of *lines*" (in place
  of the puzzle number and section), and "Hint" (§7 rule 9). "Next" and auto-advance present the next line of the mode.
- The back button names the page the opening was trained from ("← Opening training", "←
  Openings", "← *folder name*", §14.9) and returns to it (as does the platform Back shortcut).
  Opening an opening does not change `active_set_id`. The sidebar marks
  "Opening training" and collapses as for a puzzle set.

### 14.6 Opening statistics

A page of its own (its back button, or the platform Back shortcut, returns to the page it was
opened from, §14.9) with a table: one row per loaded opening, sorted by side (White first) then name, with the
name, the side, the number of lines, "Learned *n* / *lines*", the practice progress and, at the
right, the two-layer progress bar (§14.3). Clicking a row opens that opening's **line
statistics**, a page with a table of one row per line ("← Opening statistics" returns; opened
from a card's or row's "Statistics", §14.9, its back button returns to that page instead):

| Column | Definition |
|---|---|
| # | the line's number (1-based) |
| Line | its moves in SAN |
| Learn attempts | learn attempts (all) |
| Learned | ✓ when learned (§14.3) |
| Practice | attempts in the practice window, "*n* / 30" |
| Clean | of those, attempts without a mistake |
| Score | the practice score (§14.3) |
| Mistakes | mistakes in the window's attempts |
| Avg time, Best time | mean and fastest time of the window's attempts |
| Last 30 | the window's attempts, oldest first: ✓ without a mistake, ✗ with one |
| Last practiced | the local day of the window's latest attempt |

Every column sorts. Figures are derived from the event log and read again whenever a page is
shown and after "Erase data".

### 14.7 Opening folders

An *opening folder* is a named selection of openings, e.g. the repertoire for one tournament
(`openings/folders.py`). Folders only refer to openings; they do not copy or change them, and
progress stays per opening (§14.3). Folders and openings can also be *pinned* (§14.9); the pins
are kept here, in the order they are shown.

- **File**: the folders and pins are kept in `openings.json` in the openings folder (§4.1),
  UTF-8 JSON written atomically (a dot temp file, ignored by the scan of §14.2, then
  `os.replace`):

  ```json
  {"format": 1,
   "pins": [{"folder": "<folder id>"}, {"opening": "<set id>"}, …],
   "folders": [{"id": "<folder id>", "name": NAME, "openings": [SET_ID, …]}, …]}
  ```

  Folder ids and set ids are lower-case UUID strings (read case-insensitively). A folder's id is
  made (random, version 4) when it is created and never changes; everything that refers to a
  folder (the folder's page, the dialogs, pins, icons) does so by id, never by name. The folders
  are written sorted by name (case-folded), each folder's set ids in the order they were chosen.
  The order of `pins` is the display order. A missing file has no folders and no pins. The file
  may be edited by hand, so a file that cannot be read or is not this format has no folders and
  is listed under "Not loaded" as `openings.json: error`; it is never overwritten: "New folder",
  "Edit folder", "Rename…", "Choose icon…" and every pin change then show or raise the error
  instead. Not this format: another `format`; `folders` or `pins` missing or not a list; a
  folder without a valid `id`, two folders with the same id; a name that is empty or has
  surrounding white space, two names equal case-insensitively (checked with a set of case-folded
  names, so loading stays linear); a bad or repeated set id within a folder; a pin that is not
  an object with exactly one key, `folder` or `opening`, whose value is a valid UUID string; the
  same pin twice.
- **Pins** (`FolderStore.pin`, `unpin`, `move_pin`, and `load().pins`): pinning adds at an index
  (default last, clamped) and leaves an item that is pinned already where it is; unpinning an
  item that is not pinned does nothing; moving puts a pin at an index (clamped) of the list
  without it. Only an existing folder can be pinned.
- **Pruning**: a pin to a folder id that is not in `folders` is ignored when the file is read and
  removed when the file is next written. Each scan of the opening page also *prunes*
  (`FolderStore.prune`): pins to missing folders and pins to openings that are not loaded are
  removed, and the file is saved if one went (a failure to save is only logged). Opening pins are
  all kept when the scan cannot tell which openings exist: the openings folder could not be
  listed (§14.2), or a file failed to load without a known set id (it may be a pinned opening
  whose file is damaged). A pinned opening whose file failed to load with a known set id (a
  changed or duplicate file, §4.2) keeps its pin too.
- **Converting `folders.json`**: the file of earlier versions (`{"format": 1, "folders":
  [{"name", "openings"}]}`, validated as above minus ids) is converted when `openings.json` is
  missing and `folders.json` exists: if it is valid, each folder gets a new id, nothing is
  pinned, `openings.json` is written atomically and *then* `folders.json` is deleted; if it is
  invalid (or not UTF-8), there are no folders and `folders.json` is deleted (one that cannot
  be read at all is kept and tried again). If `openings.json`
  cannot be written, `folders.json` is kept, the conversion is a problem ("Not loaded") and it is
  tried again on the next read. If both files exist (the app stopped between the write and the
  delete), `openings.json` wins and `folders.json` is deleted. Each step is logged.
- **Names**: white space around a name is removed; a name must be non-empty, at most 100
  characters, and unlike every other folder's name compared case-insensitively (a renamed
  folder's own old name does not count, so its case can change).
- **Conflicts**: two openings *conflict* when they are played by the same side and a position
  with that side to move occurs in both (compared as EPD, so transpositions count) where they
  play different moves (the sets of moves played there differ). A White line's first move counts:
  it is played from the initial position (§14.1). A folder never holds two openings that conflict.
- **New folder** opens a modal dialog: "Name" with a text field at the top, a table of every loaded
  opening (sorted by side, White first, then name) with a check box at the left of each row, then
  the name, side and number of lines; a click anywhere on a row toggles it. Checking an opening
  disables and grays out every opening that conflicts with it (its tooltip names the checked
  openings it conflicts with); unchecking enables them again unless another checked opening
  conflicts with them. A status line says what is missing ("Name the folder.", the name is taken
  or too long, "Check at least one opening.") or how many openings are checked; "Create" is
  enabled only for a valid name with at least one opening, and saves the folder.
- **Folder cards** (on the opening page when pinned, §14.4) have the size of an opening card,
  with the pin toggle (§14.9) in the thumbnail's top right corner: the folder's icon if it has one; otherwise (or if the icon cannot be read) the representative position
  (§14.1) of a folder's only loaded opening, or a 2x2 mosaic of those of its first four loaded
  openings (sorted as in the dialog; empty places drawn faintly), each from the user's side; then
  the name, the two-layer progress bar (§14.3) with "*l*% / *p*%" under it and the same tooltip
  as an opening card's (§14.4), "*n* openings" (the loaded ones) and "Open"; clicking the card
  does the same. The folder's progress combines its loaded openings weighted by their lines:
  learn = learned lines / lines, practice = the mean practice score of all their lines (0% with
  no loaded opening).
- **Icons**: a folder has an icon if `icons/<folder id>.png` exists in the openings folder (the
  scan of §14.2 does not look into sub-folders); icons are not listed in `openings.json`.
  "Choose icon…" on the folder's page asks for a picture file (PNG, JPEG, GIF, BMP or WebP), which
  is untrusted: it is decoded (EXIF orientation applied), cropped to its centred square, scaled
  to 256 x 256 pixels and written as PNG atomically (dot temp file, then `os.replace`) over any
  previous icon. A file that cannot be read or decoded shows an error and changes nothing.
  "Remove icon" (enabled only while there is an icon) deletes the file; the card shows the mosaic
  again. Renaming keeps the icon; deleting the folder deletes it.
- **The folder's page** has a back button (or the platform Back shortcut) back to the page it
  was opened from ("← Opening training", "← Folders", §14.9), the folder's name as its title,
  and its loaded openings' cards (§14.4) under "Playing as White" and "Playing as Black" (each
  side alphabetical by name, case-folded, ties by set id; a side without openings has no header). Openings of
  the folder that are not loaded are left out and counted under the title ("*n* openings of this
  folder are not loaded."); with none loaded the page says so. It is rescanned and watched like
  the opening page, and training from it works the same; the solving view's back button returns
  to the folder's page ("← *folder name*"). Each refresh reads the folder again by its id, so a change
  made elsewhere (a rename, other openings) shows; if the file no longer has a folder of that id,
  the page goes back (a file that cannot be read keeps the folder as it was).
  The sidebar marks "Opening training". "Play as White" and "Play as Black", to the right of the
  title, start repertoire practice (§14.8); "Edit folder" and "Rename…" are to their right, and
  "Choose icon…", "Remove icon" and "Pin" (or "Unpin", §14.9) on a row under the title. Its
  opening cards have the pin toggle and the menu of §14.9 too. "Edit folder" and "Rename…" open
  their dialog for the folder as it is saved now (if the file no longer has a folder of that id,
  an error says so and the page goes back). The same actions are in a folder's right-click menu
  (§14.9).
- **Rename…** opens a small modal dialog, "Rename folder": "Name" with the folder's name filled in
  and selected, a status line with the name's problem (as in "New folder"), and "Rename",
  enabled only for a valid name. It saves the new name; the folder keeps its id, openings, pin
  and icon. Only folders can be renamed (an opening's name is its file's, §14.1).
- **Edit folder** is the "New folder" dialog titled "Edit folder", with the folder's name filled
  in and its loaded openings checked (conflicts gray out rows as above). Openings of the folder
  that are not loaded are not listed but kept, and a line under the intro counts them ("*n*
  openings of this folder are not loaded; they stay in the folder."). "Save" (instead of
  "Create") is enabled for a valid name and a folder that still holds an opening (checked or not
  loaded); it saves the folder (same id) under its new name, its kept openings in their order
  followed by the newly checked ones (sorted as in the dialog). At the bottom, a red "Delete
  folder" asks first ("Delete folder" or Cancel, Cancel by default) and then removes the folder,
  its pin and its icon and goes back. Renaming or deleting a folder never
  touches its openings, their files or their progress (§14.3).

### 14.8 Repertoire practice

"Play as White" and "Play as Black" on a folder's page (§14.7) play the folder's repertoire for
that side as one game from the first move (`openings/repertoire_practice.py`). Each button is
enabled only while the folder has a loaded opening of its side (its tooltip then says there is
none). A click rescans the folder first, as training does (§14.4), and practises the openings of
that side as their files are now; if none is loaded any more, the page is refreshed instead.

- **Pool**: every line of those openings, from where it starts (§14.1: a White line from the
  initial position, its first move included). Positions are compared as EPD, so lines that
  transpose meet.
- **A game** starts at the start of a random line (in practice the initial position). On the
  opponent's turn, a random line through the position is chosen, each line with the same
  chance, and its move is played; if the chosen line ends there, the game ends ("End of the
  line"). As White the user moves first; as Black the opponent's first move is played like a
  setup move (§7 rule 2).
- **The user's move** is right if any line of the pool plays it in the position (strict
  otherwise, §7 rule 5); a wrong move is taken back and the status line shows the move to play,
  as in practice mode (§14.5): the one most lines play there (the first in pool order on a
  tie). "Hint" works as in §7 rule 9.
- **Nothing is recorded**: no event is written (no presentation, move or solve, and no hidden
  run), so practice never changes a line's learn or practice progress (§14.3) or any statistics.
- The solving view shows the folder's name, "Repertoire as White · *n* lines" (or Black) and
  "Practice only: nothing is recorded" in place of the mode toggle, progress bar, line selector
  and line number; "Next line" and auto-advance start a new game. The back button reads "←
  *folder name*" and returns to the folder's page (as does the platform Back shortcut); the
  sidebar marks "Opening training". "Erase data" leaves a game in progress as it is.

### 14.9 Libraries, pins and navigation

The opening page shows only pinned items (§14.4); every opening and every folder is in a
*library*. Search, sorting and the drop index are pure functions (`openings/catalog.py`).

- **Libraries**: "Opening training › Openings" lists every loaded opening, "Opening training ›
  Folders" every folder (`ui/opening_library.py`); the links of §14.4 open them. Each has a
  back button, the title, a search field, for openings a White / Black / All filter (All by
  default), "Sort by" with a sort box, and the list. To the right of the title, the openings
  library has "Import Opening" (as in the opening page's "+" menu, §14.4) and "Statistics",
  which opens the opening statistics (§14.6); the folders library has a single square "+"
  button (tooltip "Make a folder of openings that fit together") that makes an opening folder
  as "New folder" does (§14.7; disabled without any opening). Each library is a list view over a model,
  its rows painted by a delegate, so only the rows in view are drawn; a row's thumbnail is made
  when the row first comes into view and then cached (a folder's until the next scan or a
  change to the folders, the boards as in §14.4), so a library stays smooth with hundreds of
  items. A library is scanned, watched and its progress read like the opening page (§14.2,
  §14.4); pinning or a change to a folder reads only `openings.json` again and keeps the
  scroll position.
- **Rows**: the thumbnail (an opening's representative position from the user's side; a
  folder's icon or mosaic, §14.7), the name (bold, elided), under it the side and lines of an
  opening ("White · 12 lines") or the loaded openings of a folder ("3 openings"), at the right
  the two-layer progress bar (§14.3, a folder's combined) with "*l*% / *p*%" under it, and the
  pin toggle. A click on the row (or Enter) trains the opening as a card does (§14.4) or opens
  the folder's page; a click on the pin pins or unpins it; a right click opens the item's menu.
  Without any opening (or folder) the library says so; when nothing matches, it says "Nothing
  matches “*text*”." (or, with an empty search, that no opening is played as that side).
- **Search**: filters as you type. A name matches when the search text, without its
  surrounding white space, is part of it, both compared without accents (Unicode NFKD with the
  combining marks removed) and case-folded: "grunfeld" finds "Grünfeld", "strasse" "Straße".
  An empty search matches everything. Ctrl+F (Cmd+F on macOS) focuses the field and selects its
  text; Enter in it opens the only matching item, if there is exactly one.
- **Sorting**: openings by Name (default), Progress, Last trained or Line count; folders by Name
  (default), Progress, Number of openings or Last trained. *Name*: alphabetical by the folded
  name, with names not starting with a letter first; a header row (the letter, bold, muted, not
  selectable) stands before each initial letter (the folded first letter, upper-cased; "#" for
  any other first character). The other orders have no headers and put the largest first:
  *Progress* is learn + practice progress; *Last trained* is the latest attempt (§14.3) of any
  line, never-trained items last; *Line count* the lines; *Number of openings* a folder's loaded
  openings. Ties are in name order.
- **Pins**: every opening card, folder card and library row has a pin toggle (a push pin, red
  and filled while pinned, an outline otherwise; tooltip "Pin to Opening training" or "Unpin
  from Opening training"); a folder's page has "Pin" or "Unpin". Pinning adds the item last;
  unpinning removes it from the opening page. A pin change that cannot be saved (§14.7) shows
  an error and the toggle shows the pin as it is saved.
- **Reordering**: the pinned cards on the opening page are reordered by drag and drop only.
  Dragging a card (by more than the platform's drag distance) shows the card under the cursor
  and, while it is over the cards, a drop marker: a vertical bar in the highlight colour
  between the cards where it would go. The insertion index comes from the cursor: the line of
  cards under it (the nearest one above or below them; between two lines, the upper one up to
  half the gap under it), then before the first card of that line whose middle is right of the
  cursor, else after the line's last card. Dropping moves the pin there (`FolderStore.move_pin`,
  at the insertion index less one when the card came from before it) and the page shows the new
  order; a drop where the card already is changes nothing. A click without dragging still opens
  the card.
- **Menus**: a right click on a card or a library row opens its menu (`ui/opening_commands.py`).
  An opening: "Train"; "Statistics" (that opening's line statistics, §14.6); "Add to folder…";
  "In *n* folders", a sub-menu of the folders holding it, each opening that folder's page (or
  "In no folder", disabled); "Show in file manager" (the folder holding the opening's file; not
  for a bundled opening, §14.2);
  "Pin" or "Unpin". A folder: "Open"; "Rename…", "Choose icon…", "Remove icon" (enabled only
  with an icon) and "Edit folder", as on the folder's page (§14.7); "Pin" or "Unpin"; "Delete
  folder…", which asks first as "Edit folder"'s "Delete folder" does (§14.7), then deletes the
  folder, its pin and its icon (never its openings); a folder's page showing it goes back.
- **Add to folder…** opens a modal dialog, "Add to folder": a line naming the opening, a search
  field (as above) and every folder by name; a folder that holds the opening already, or holds
  an opening that conflicts with it (§14.7), is grayed out and its tooltip says why. "Add" (or a
  double click) is enabled for a folder that can take it and adds the opening at the end of the
  folder's openings. Without any folder the dialog says to make one with "New folder".
- **Back navigation** steps back one level at a time (`ui/opening_trail.py`). Opening training
  keeps a *trail* of the places the user came through, the opening page at the bottom: a
  library, a folder's page, the opening statistics, an opening's line statistics, training. The
  sidebar's "Opening training" starts a new trail. Each page's back button (and the platform
  Back shortcut) returns to the place below it and names it: "← Opening training", "←
  Openings", "← Folders", "← *folder name*" (the name as saved now) or "← Opening statistics".
  Opening a place that is already in the trail (the same page with the same folder or opening)
  goes back to it rather than adding it again. So Opening training › Folders › a folder ›
  training goes back to the folder, then to the folders library, then to the opening page.

---

## 15. Analysis board

A PGN editor with continuous engine analysis: a game tree with variations, comments and
annotations, edited on a board and saved as PGN files. The Qt-free code is the `analysis`
package (tree, edits, PGN files, autosave, engine analysis, opening names); the UI is
`ui/analysis/`. The evaluation bar and the engine pool are those of §13.12, shared with the
Evaluation page's analysis board (which keeps its own review machinery; this board has no
graph, move review or book).

### 15.1 Analysis files

- **Folder**: every analysis is a `.pgn` file in `user_data_dir/analysis/` (§4.1), created
  when missing; dot files there are the app's own (below). An analysis is one PGN game.
- **Open** (a file dialog starting in the folder, `*.pgn`): a file with one game opens it; a
  file with several lists them ("n. White – Black, Event, Date (Result)") to pick one; the
  unsaved-changes question (below) comes once a game is chosen. A game opened from the folder
  is *bound* to its file. A game from a
  file elsewhere, or one of several in a file, is opened unbound (an import): its first Save
  asks for a name in the folder (the file's base name suggested).
- **Save** writes the bound file; unbound, it acts as **Save as**: a name (trimmed, at most
  100 characters, path separators and `<>:"/\|?*` and control characters replaced by `_`, a
  `_` after a Windows device name before the first dot (`CON`, `PRN`, `AUX`, `NUL`,
  `COM1`–`COM9`, `LPT1`–`LPT9`, any case, on every system), `.pgn` appended unless present)
  in the folder; an existing name (compared
  case-insensitively) asks before replacing. Saving binds the analysis to the file. Files are
  written atomically (temp file + `os.replace`), UTF-8 without BOM, `\n` line ends.
- **New** starts an unbound analysis from the initial position.
- **Unsaved changes**: an edit (§15.2) marks the analysis changed (a dot before its name);
  saving clears it. New, Open, a paste (below) or *Open in analysis board* (§15.6) while it
  is changed first asks Save / Discard / Cancel.
- **Paste** (Ctrl+V on the page while no text field has focus, and in the menu): clipboard
  text that is one valid FEN starts an unbound analysis from that position; else text that
  parses as PGN opens its game (several: the picker); else the status says "The clipboard
  holds no FEN or PGN." A pasted analysis is unbound and changed, its board oriented for the
  side to move at its root. **Copy PGN** and **Copy FEN** (the shown position) put text on the
  clipboard.
- **Reading** (files and pastes are untrusted, CLAUDE.md: any failure is a reported problem,
  never an exception): bytes decoded as UTF-8 (a BOM dropped), else as Latin-1; a file over
  16 MiB is refused. A game is refused if its `Variant` is not standard chess (absent,
  `Standard`, `Chess` or `From Position`, case-insensitively) or its `FEN` is invalid. A move
  that is not legal is left out with the rest of its line; the status then says "Some moves
  were not legal and were left out." and the analysis is marked changed.
- **Writing**: the Seven Tag Roster always (`?` / `????.??.??` / `*` for missing values), then
  the other headers as read; the tree with its variations, comments, NAGs and the comment
  commands it holds (§15.2). Reading what was written gives the same tree.
- **Autosave**: ≤ 1 s after any change to the tree or to the shown node, when the page is
  left and when the window closes, the analysis is written to `.autosave.pgn` and its state to
  `.autosave.json` (`{"version": 1, "file": <file name in the folder> | null, "changed": bool,
  "node": [variation indices from the root], "orientation": "white" | "black"}`), both
  atomically. The first time the page is shown in a run they are read back: the same analysis,
  bound (unless its file is gone), changed or not, at the same node and orientation. An
  unreadable autosave is logged and gives a new analysis.

### 15.2 The game tree

The tree is a `chess.pgn.Game`: a root (the start position: the initial one, or the `FEN`
header's) and, per node, its child moves, the first being the main continuation and the
others its variations, in order. A node is addressed by its *path*, the child indices from
the root. Per node: a comment (after the move; the root's is the game's comment), NAGs, and
comment commands: `[%cal]` / `[%csl]` (the node's arrows and highlights, below), and any
others (`[%clk]`, `[%eval]`, …) kept as read but not shown.

**Edits** (each one undo step, the shown node restored with it):
- *Move*: a move made on the board at the shown node goes to the child that plays it, if any
  (not an edit); else it is added as the node's last child (its main continuation if it had
  none) and shown.
- *Promote variation*: the variation the node lies in moves one place up among its siblings.
- *Make main line*: every node on the path from the root becomes the first of its siblings.
- *Delete from here*: the node and everything after it are removed; its parent is shown.
- *Comment*: the text box's edit, one step per edit (committed when the box loses focus or
  another node is shown).
- *NAGs*: a move-assessment glyph (`!` 1, `?` 2, `!!` 3, `??` 4, `!?` 5, `?!` 6) and a
  position-assessment glyph (`=` 10, `∞` 13, `⩲` 14, `⩱` 15, `±` 16, `∓` 17, `+−` 18,
  `−+` 19), at most one of each group per move; choosing the set one clears it. Other NAGs
  are kept as read and shown after them.
- *Arrows and highlights*: the user's arrows and highlights (§8) on the board are the shown
  node's, stored as `[%cal]` / `[%csl]` (green G, red R, blue B, yellow Y); drawing or
  clearing them edits the node.
- *Game info*: the headers' dialog (White, Black, WhiteElo, BlackElo, Event, Site, Date,
  Round, Result, TimeControl; an unknown value shows empty). An emptied header is removed, one
  of the Seven Tag Roster set to its unknown value; other headers are kept.

**Undo** / **Redo** (the platform's shortcuts) go through the analysis's steps, at most 500;
undo shows the node the edit was made at, redo the node shown when it was undone; opening
another analysis clears them. Showing a node is never a step.

### 15.3 The page

The sidebar's "Analysis" page (§8; a magnifying glass): the board and a panel of the same
height, laid out like the Evaluation analysis board (§13.12), with the evaluation bar left of
the board. The sidebar does not collapse. The page keeps its analysis and shown node while
other pages show (§8: activating its item does not reset it).

- **Board**: the shown node's position; takes moves for the side to move (no premoves; the
  promotion picker as §8), each animated with its move or capture sound, as do single steps
  of navigation (jumps are instant). **Flip** turns the board and the bar (F).
- **Panel**, top to bottom; everything but the move text stays in view:
  - the analysis's name (the file name without `.pgn`; unbound: "Untitled analysis"), with
    the changed dot; **New**, **Open**, **Save** and a menu: Save as…, Copy PGN, Copy FEN,
    Paste PGN or FEN, Game info…, Flip board, Show the engine's best move (a check item,
    `analysis.best_arrow`), Undo, Redo;
  - "White (WhiteElo) – Black (BlackElo)" from the headers (an unknown name as `?`, Elo left
    out unless a number, the line left out when both names are unknown; in streamer mode a
    configured player's name masked and the other side's hidden, as §13.3), then the opening name (§15.5);
  - a status line, only while there is something to say (a paste or a file that gave
    nothing or dropped moves; cleared by the next edit);
  - the engine box (§15.4);
  - the move text (scrolling, below);
  - the comment box of the shown node and the two NAG groups as buttons (disabled at the
    root, whose box edits the game's comment);
  - the four navigation buttons of §7.2.
- **Move text** (chess.com style): the main line flows as text with move numbers
  (`1. e4 e5 2. Nf3`). A move with one variation is followed by that variation inline, in
  parentheses (`3. Bb5 (3. Bc4 Nf6) 3… a6`). A move with two or more variations ends the row;
  each variation is then its own row, indented one level below it, and the main line resumes
  on a new row (a Black move after a break starts with `n…`). Variations inside variations
  follow the same rule one level deeper. After a move: its NAG glyphs, then its comment in
  muted text (comment commands never shown). The shown node is highlighted and kept in view;
  clicking a move shows it; its context menu offers Promote variation, Make main line,
  Delete from here and Copy PGN from here (the moves from the root to the end of its line).
- **Keys** (while no text field has focus): ← / → one ply back / along the main continuation;
  Home the root; End the end of the shown node's line; ↑ / ↓ the previous / next sibling of
  the shown node; Delete deletes from here; F flips; E toggles the engine; Ctrl+N, Ctrl+O,
  Ctrl+S, Ctrl+Shift+S, Ctrl+V (Cmd on macOS) New, Open, Save, Save as, Paste.

### 15.4 Engine analysis

Uses the engine settings of §13.10 (`engine_path`, `engine_threads`, `engine_count`); its own
settings are `analysis.lines`, `analysis.engine` and `analysis.best_arrow` (§9.1).

- **Quick pass**: when an analysis is opened (Open, New, a paste, the autosave, §15.6) while
  the engine is on — or once the page shows, or the engine is turned on — every position of
  the tree that is not known yet (below) is searched to depth 12 at multipv 1 by the engine
  pool of §13.12 (warm engines kept for the page's life): the main line first, from the root,
  then the variations depth first, each position once, so the bar has a score wherever the
  user steps. Opening another analysis cancels it. Like the live search it runs only while
  the page shows and the window is not minimised: leaving the page cancels it after the
  searches under way, and it starts again on what is still unknown when the page shows. A
  result is kept whichever pass found it (one cancelled meanwhile too). Checkmate, stalemate
  and insufficient material are scored without the engine. Moves added later are covered by
  the live search when shown; the pass's own failures are not reported (the live search
  reports the engine's).
- **Live search**: while the page shows, the engine is on and the shown position is not over,
  one engine searches the shown position with no limit at `analysis.lines` lines (fewer when
  fewer moves are legal), sent with the root and the moves that lead to it (repetitions
  count). Showing another node stops it and starts on the new position at once. It pauses while
  the window is minimised and when the page is left, and goes on when it shows again.
- **Known results**: per position (EPD, as §13.6) the deepest result found is kept in memory
  for the run of the app (50,000 positions, least recently used out): the quick pass's, and
  the live search's lines at each depth it completes for every line (a result as deep with
  more lines replaces one with fewer). Until a new search goes deeper than the known result,
  the known result is shown. Nothing is stored on disk.
- **Threads**: the live engine always has the whole thread budget (§13.10); a quick pass uses
  half of it (at least one thread), split between up to `engine_count` engines, for the
  second or so it runs. The live engine's `Threads` is only sent when it changes; its `Hash`
  is 128 MiB.
- **Engine box**: a toggle (`analysis.engine`, remembered), the engine's name and the depth
  of the shown lines ("Depth 31"), and the number of lines (`analysis.lines`, 1–5); then one
  row per line: the score (White-relative, as the
  bar: `+0.32`, `-1.10`, `#5`, `#-3`) and the line in SAN from the shown position with move
  numbers, cut to one row (whole in its tooltip). Updated at most ten times a second.
  Clicking a move of a line plays the line up to it from the shown node (following moves the
  tree has, adding the rest as one new variation; one undo step) and shows it. In a finished
  position the box says "Checkmate", "Stalemate" or "Insufficient material". Without an engine
  it says so as §13.12 does; an engine that fails says "The engine stopped. Turn it on to try
  again." and turns the toggle off (turning it on tries again). A change of the engine
  settings restarts the search.
- **Evaluation bar**: as §13.12, from the shown position's best known score (the first line).
- **Best-move arrow**: while the engine is on and `analysis.best_arrow` is true, the first
  line's first move as a blue fixed arrow (§8).

### 15.5 Opening names

`resources/eco/eco.tsv` maps positions to their ECO code and name: one row per position,
`EPD<TAB>ECO<TAB>Name`, sorted by EPD, UTF-8. It is built by `scripts/build_eco.py` from
the lichess-org/chess-openings tables (CC0; `a.tsv` … `e.tsv` at a pinned commit, fetched by
the script at build time): each row's moves played from the initial position, its final
position's EPD; when two rows reach one position, the one with the longer move list (then the
lower ECO, then the name) wins. The output is deterministic. The panel shows the entry of the
deepest position on the path from the root to the shown node that the table holds
("C65 Ruy Lopez: Berlin Defense"), so a line that leaves theory keeps its last name; none: no
line. The names are not written to the PGN.

### 15.6 Open in analysis board

A magnifying-glass button ("Open in analysis board" as tooltip and accessible name) in the
puzzle review and free-play panel (§7.1, §7.3), the Evaluation analysis board's panel (§13.12) and the endgame
session's panel (§12.11). It asks about unsaved changes first (§15.1), then shows the Analysis
page (marked in the sidebar) with a new unbound analysis, oriented as the source board and
showing the node of the source's shown position; the source is left as by its back button (an
endgame position unfinished, §12.12; a review ended).

- *Puzzle review* and *free play*: the root is the pre-setup position (`FEN`, `SetUp "1"` headers), the main
  line the moves of §7.2's navigation (the setup move, the correct moves and replies, revealed
  moves); `Event` the set's name, `Round` the puzzle number. Suggested name: "{set} {n}".
- *Evaluation*: the game from the initial position with `Event` ("Rated blitz game" or
  "Casual … game"), `Site` (the platform: `lichess`, `chess.com`), `Date` (the end, local),
  `White`, `Black`, `Result`, `TimeControl`, `WhiteElo` and `BlackElo`, `ECO` and `Opening`
  (when the platform gave them), and each move's clock as `[%clk]`. Suggested name: "{White}
  vs {Black} {date}".
- *Endgame session* (the button is in the playing panel and on the summary): the root is the
  position as it was presented (flip and colour swap applied), the main line the correct moves
  and replies played (wrong moves were taken back), the last one shown. Suggested name: the
  endgame type's name.

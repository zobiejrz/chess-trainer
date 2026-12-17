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

- Python 3.14, PySide6 (Qt Widgets), and the app's own chess core: a Rust extension module
  behind the Python package `chess_trainer.chesscore`.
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
- Progress that moves between computers in save files: backup and restore, and merging another
  computer's progress without losing any (§16).

### 1.2 Non-goals (v1)

- Engine analysis in puzzle and opening training (it belongs to the Evaluation page, §13, and
  the analysis board, §15; in rated endgames, §12, engines play and judge, they do not
  analyse), "show solution" (outside review, §7.1, and free play, §7.3), skipping puzzles.
- Accepting alternative solutions (including alternative mates).
- Chess960 / variants.
- Online accounts, a sync service, or network access of any kind, except the optional,
  user-started download of the Syzygy tablebases (§12.13), player evaluation's downloads
  (§13.7) and the update check the user agreed to (§18). Devices exchange progress only through
  save files the user moves (§16).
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
| **Pool position** | One position of the rated-endgames pool, with a target (win or draw) and a rating, identified by its position id (§12.6). |
| **Endgame attempt** | One decided play of a pool position in rated endgames, recorded as a row of `endgame_attempts` (§5.4, §12.10). |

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

**Squares** are numbered rank by rank from White's side, `square = 8 × rank + file` with
files a–h and ranks 1–8 counted from 0: `a1 = 0, b1 = 1, …, h1 = 7, a2 = 8, …,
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

i.e. `code = piece_type | (8 if black else 0)` with the piece types numbered pawn 1,
knight 2, bishop 3, rook 4, queen 5, king 6.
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

Castling bits MUST be *clean*: a right may only be set if that side's king
stands on its initial square (e1 for White, e8 for Black) and a rook of that
side on the right's corner (h1, a1, h8, a8).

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
suffice. The encoder stores the en passant square only when a pawn of the side
to move attacks it, whether or not taking would leave that side's own king in
check (a *pseudo-legal* en passant capture; in a valid position that square is
then a candidate); otherwise it stores `0` (an uncapturable en passant square
cannot affect move generation). The decoder sets `ep_square` to the skipped
square of the chosen candidate.

**Not stored**: halfmove clock and fullmove number. Decoders set them to `0`
and `1`. The 50-move and repetition rules are irrelevant to puzzles.

**Validity**: the decoded board MUST be a valid position of standard chess
(not Chess960): none of the flags below holds. Readers MUST reject invalid
positions and encoders MUST refuse to write them. Together with clean castling
rights and the en passant rule above, this makes the encoding **canonical**:
equal positions (up to clocks) produce identical bytes.

A position's flags are the sum of those that hold; their names and values
appear in error messages (e.g. `SetFileError`'s `invalid position: … (…)`, the
analysis board's reasons, §15.1).

| Flag | Value | The position has |
|---|---|---|
| `NO_WHITE_KING` | 1 | no white king |
| `NO_BLACK_KING` | 2 | no black king |
| `TOO_MANY_KINGS` | 4 | more than two kings in all |
| `TOO_MANY_WHITE_PAWNS` | 8 | more than 8 white pawns |
| `TOO_MANY_BLACK_PAWNS` | 16 | more than 8 black pawns |
| `PAWNS_ON_BACKRANK` | 32 | a pawn on rank 1 or rank 8 |
| `TOO_MANY_WHITE_PIECES` | 64 | more than 16 white pieces (pawns and king included) |
| `TOO_MANY_BLACK_PIECES` | 128 | more than 16 black pieces |
| `BAD_CASTLING_RIGHTS` | 256 | castling rights that are not clean (above) |
| `INVALID_EP_SQUARE` | 512 | an en passant square a double push cannot have left: not on rank 6 with White to move (rank 3 with Black to move), or occupied, or no pawn of the side not to move on the square in front of it (rank 5 / rank 4), or the square behind it, where that pawn started (rank 7 / rank 2), occupied |
| `OPPOSITE_CHECK` | 1024 | the side not to move in check |
| `EMPTY` | 2048 | no pieces at all (so also no kings: 2051 in all) |
| `RACE_CHECK`, `RACE_OVER`, `RACE_MATERIAL` | 4096, 8192, 16384 | never set: they belong to a chess variant |
| `TOO_MANY_CHECKERS` | 32768 | the side to move checked by more than two pieces (always with `IMPOSSIBLE_CHECK`) |
| `IMPOSSIBLE_CHECK` | 65536 | a check no last move can give: more than two checkers; two checkers on one line (rank, file or diagonal) with a king of the side to move, e.g. rooks on a1 and h1 around a king on e1; or, with a valid en passant square (the last move was that double push), a checker that is neither the pushed pawn nor a piece whose line to the king passes through the square that pawn left |

Two pawns giving check are valid, and so are any two checkers that are not on
one line with the king. Where a colour has several kings (always invalid),
its *king* for checks is the one on the highest-numbered square.

### 3.6 Move encoding

A move is a `u8` index into the position's legal moves, **sorted ascending by
the key `(from_square, to_square, promotion_piece_type or 0)`** using the
square numbering and piece types of §3.5. Castling is the king's two-square
move (`e1g1`, `e1c1`, `e8g8`, `e8c8`: from its square two files towards the
rook), never the king taking its own rook (`e1h1`). The maximum number of legal
moves in any chess position is 218, so a byte always suffices.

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
| Syzygy tablebases (optional download, §12.13) | `user_data_dir/tablebases/*.rtbw`, `*.rtbz` (or the folder `engines.syzygy_path` names, §9.1) |
| Engines for rated endgames (§12.5) | installed by the user wherever they like (`engines.*_path`, §9.1); Maia-3's checkpoint stays in the user's Hugging Face cache; the app writes neither |
| User piece sets | `user_data_dir/pieces/<id>/` |
| Logs | `user_log_dir/trainer.log` (rotated at 1 MiB, 3 old files kept) |
| Player-evaluation reports (§13.1) | `user_data_dir/player_eval/reports/<uuid>.json` |
| Player-evaluation cache (§13.1, disposable) | `user_cache_dir/player_eval/` |
| Analyses and their autosave (§15.1) | `user_data_dir/analysis/*.pgn`, `.autosave.pgn`, `.autosave.json` |
| Backups (§16.8): before a migration, before a restore, merge or undo | `user_data_dir/backups/trainer-v{n}-{stamp}.sqlite3`, `before-{restore,merge,undo}-{stamp}.wpsave` |
| Transfer folder (§16.14) | chosen by the user (`transfer.folder`, §9.1); outside these folders |

Directories are created on startup if missing (`backups/` when first needed). The log receives
INFO and above from every module, plus any exception that escapes a UI event handler or a worker
thread.

Earlier versions kept decoded puzzle sets in `user_cache_dir/sets/` (sets are now decoded when
loaded, §4.2). On startup the app deletes the files that cache wrote there,
`<SHA-256 of a payload, 64 lower-case hex digits>.json` and its temporary files
`.<8 characters>.tmp`, then the folder if that leaves it empty. Nothing else is touched: another
file keeps the folder, and a `sets` that is a link or not a folder is left alone. It is best
effort: what was removed is logged at INFO, and any error only leaves files behind.

**Dev-only: `CHESS_TRAINER_DATA_ROOT`.** When this environment variable is set to a non-empty
path, every location above lies under it (`AppPaths.under(path)`: `config/`, `data/`, `log/`,
`cache/`; a relative path is taken from the working directory), the move from
`chess-puzzle-trainer` is skipped, and the log says which root is used. It lets two "devices"
(§16) run side by side on one machine for development and tests. It is not a user feature: the
UI never mentions it.

Bundled, read-only resources live inside the package and are read through
`importlib.resources` (never via `__file__` paths, so zipped/frozen builds
work):

```
chess_trainer/resources/
  sets/default.wpset, hard_endgames.wpset
  openings/*.wpset            (bundled openings, §14.2)
  endgames/pool.wpend         (rated-endgames position pool, §12.6)
  tablebases/manifest.json    (the Syzygy download's file list, §12.13)
  pieces/<id>/manifest.json, *.svg, LICENSE.md
  sounds/move.ogg, capture.ogg, wrong.ogg, solved.ogg, goal.wav, LICENSE.md
  icons/app.png, LICENSE.md
  i18n/<code>.json            (language files, §8.1)
  eco/eco.tsv                 (opening names, §15.5)
```

`icons/app.png` is the app icon (window icon, About dialog, and the packaged
executables, §11): a square PNG, 1024 px recommended. The current one (CC0) is
rendered from the drawing `scripts/app_icon.png` by `scripts/build_app_icon.py`,
which cuts it to the rounded square of `scripts/app_icon_shape.svg`; replacing the
PNG is all it takes to change the icon. The PNG may fill its whole canvas, as Linux and macOS show it
unchanged. On Windows, whose icons leave a transparent margin, the window icon (title
bar, taskbar) and the build's `.ico` are the PNG shrunk to `WINDOWS_ICON_SCALE` (0.88,
in `chess_trainer/__init__.py`) and centred on a transparent canvas of the same size;
the About dialog shows the PNG unchanged.

### 4.2 Puzzle sets

- **Bundled sets**: read-only, always available, **cannot be removed**; each is
  built from the Lichess puzzle database (CC0-1.0) by a deterministic, checked-in
  build script. They are listed in this order:
  - the **default set** (`default.wpset`), grouped into tiers by difficulty
    (Easy / Intermediate / Advanced) with sections inside each tier (§10.4);
    it is the set used when no other is active (§9.1);
  - the **Hard Endgames Set** (`hard_endgames.wpset`), 1,000 endgame puzzles
    rated 2400–2799, pure and imbalanced endgames by material (§10.5).
- The **rated-puzzle pool** (`resources/puzzles/rated_pool.wpset`, §17.2) is a `.wpset` but not
  a set of the library: it is never listed or trained.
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
- **Decoding**: a set or opening is decoded (§3) each time it is loaded; nothing decoded is
  kept between runs. (Earlier versions kept a cache of decoded sets in `user_cache_dir/sets/`,
  which the app deletes, §4.1.)

---

## 5. Event log (SQLite)

### 5.1 Principles

- The log is four **append-only** tables: `events` (puzzle and opening training, §5.4),
  `endgame_attempts` (rated endgames, §12.10), `puzzle_attempts` (rated puzzles, §17.3) and
  `mistakes` (the puzzles to correct, §5.4 *Mistakes*), in one log order (§5.2). Rows are never
  updated; triggers enforce this. Rows are deleted only by these explicit user actions, each one
  transaction that lifts and restores the delete trigger, after which the file
  is vacuumed so no deleted row lingers. Foreign keys are not enforced in such a
  transaction and are checked (`PRAGMA foreign_key_check`) before it commits, a
  violation rolling it back: enforced, every deleted event would look up the
  moves naming it one by one (`shown_id` has no index), which grows with the
  square of the log (20 s for 25,000 events):
  - **Erase data** (§8): every event, every endgame and puzzle attempt and every mistake row is
    deleted at once; `known_sets` is kept. From M2 an `erase_all` tombstone (§16.3) is written in the same
    transaction.
  - **Deleting a run from the History** (§8): every event of one ended run of
    one set (all events of the set whose `cycle` is one of the run's) is
    deleted. If the deleted run was the set's latest and the run before it
    was ended only by the deleted one starting (§5.4), a `run_archived`
    (`{"reason": "deleted"}`) is appended for it in the same transaction, so
    it does not become active again. From M2 a `delete_run` tombstone (§16.3)
    is written in the same transaction, before that `run_archived`. Attempts and mistake rows
    belong to no run and are kept.
  - **Applying a received tombstone** (merge, §16.3, §16.12): one of the two
    actions above, as the user did it on another device, replayed here: the
    events (and, for an erase, endgame and puzzle attempts and mistake rows) it covers are
    deleted.
  - **Restore** and **Undo** (§16.11, §16.13): the whole log is replaced by a
    save file's, after an automatic backup of it (§16.8).

  Single events, attempts and mistake rows are never removed on their own.
- **All metrics are derived from events** (§5.5). Any other table is either
  metadata (`known_sets`; `sync_meta`, this device's identity, §16.1; and
  `sync_tombstones`, the deletions to replay, §16.3) or a disposable cache that
  can be rebuilt from events at any time. (Until schema 7 the themed endgame trainer kept
  aggregates in `endgame_stats`, which no events backed; migration 7 dropped it, §5.3.) The
  endgame rating is derived from the endgame attempts (§12.11), the puzzle rating from the puzzle
  attempts (§17.5), the puzzles to correct from the mistake rows (§5.4 *Mistakes*).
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
  together with its `user_version` bump; foreign keys are not enforced while
  they run and are checked before each commit, as for the deletions of §5.1
  (a rebuild of `events` drops the old table; with SQLite before 3.26, which
  would not carry a table's reference to itself through the rename, they stay
  enforced). A database whose version is newer
  than the app knows is refused. A migration that may have run on a real
  database is never edited; a change is a new migration.
- **Backup before migrating**: before the first pending migration of an on-disk
  database with 1 ≤ `user_version` < the app's, the database is copied with
  SQLite's backup API to `user_data_dir/backups/trainer-v{old}-{stamp}.sqlite3`
  (§16.8; the newest 3 such copies are kept). If the copy fails, nothing is
  migrated and the app shows the startup failure (§8). A new database (version
  0) is not copied.
- Timestamps: `ts_ms` is Unix epoch milliseconds (UTC, wall clock);
  `utc_offset_s` is the local UTC offset in seconds at the moment of the
  event, so local days can be derived later regardless of travel or DST.
  Durations are differences of `ts_ms`, clamped at 0.
- **Log order** is ascending `(ord, origin, origin_seq)` (§16.1), the same on
  every device, over the events, the endgame and puzzle attempts, the mistake rows and the
  tombstones together; never
  `ts_ms`, and never `id` (a local row id, which after a merge no longer follows the log
  order).

### 5.3 Schema (version 9)

Version 1 had the same tables with only the first five event types; migration
2 added `goal_reached`, migration 3 `run_archived`, migration 4 the
`endgame_stats` table (the themed endgame trainer's aggregates; dropped by migration 7), which
touches nothing else, and migration 5
the `known_sets.lines_digest` column (§3.7), `NULL` in existing rows.
Migrations 2 and 3 each rebuild `events` to widen its `CHECK` (SQLite cannot alter one): it creates the new table
referencing itself under a temporary name, copies every row with its id, drops
the old table (and so its triggers), renames the new one, and recreates the
index and triggers. Existing histories need no other change: their runs are
derived (§5.4).

Migration 6 (M0, §16.1) prepares for save files and merging, with no visible
change: it creates `sync_meta` with `device_id` (`randomblob(16)`) and
`next_seq` (`max(id) + 1`, 1 for an empty log); rebuilds `events` the same way
with the new columns `origin` (= `device_id`), `origin_seq` (= `id`) and `ord`
(§16.1's formula, computed with `ROW_NUMBER()` and a running `MAX()` window over
`id` order, so it needs SQLite ≥ 3.25), the `UNIQUE (origin, origin_seq)`
constraint and the `events_by_ord` index; rebuilds `endgame_stats` with
`origin` (= `device_id`) first in its key; and creates the empty
`sync_tombstones` (written from M2, §16.3). `device_name` is written by the
store when it opens a database without one (§16.1).

Migration 7 (rated endgames, §12) drops `endgame_stats` — the themed trainer's aggregates,
which cannot become attempts and are not kept — and creates `endgame_attempts` with its index
and triggers. Nothing else changes. Being a pending migration, it is preceded by the backup of
§5.2, which keeps the dropped rows.

Migration 8 (rated puzzles, §17) creates `puzzle_attempts` with its index and triggers.

Migration 9 (Correct mistakes) creates the empty `mistakes` log with its index and triggers,
preceded by the backup of §5.2; nothing else changes. No earlier history is read into it: a
puzzle failed before it is not a mistake to correct, and the list of mistakes starts empty.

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
    id            INTEGER PRIMARY KEY AUTOINCREMENT,  -- local row id; never renumbered
    origin        BLOB    NOT NULL CHECK (length(origin) = 16),  -- migration 6: appending device
    origin_seq    INTEGER NOT NULL CHECK (origin_seq >= 1),      -- migration 6: its number there
    ord           INTEGER NOT NULL,                -- migration 6: log order (§16.1)
    type          TEXT    NOT NULL CHECK (type IN (
                      'cycle_started', 'schedule_changed',
                      'puzzle_shown', 'move_attempted', 'puzzle_solved',
                      'goal_reached', 'run_archived')),
    ts_ms         INTEGER NOT NULL,                -- after a pause, moved back by it (§7.4)
    utc_offset_s  INTEGER NOT NULL,
    set_id        BLOB    NOT NULL CHECK (length(set_id) = 16),
    cycle         INTEGER NOT NULL CHECK (cycle >= 1),
    puzzle_index  INTEGER,                         -- puzzle events
    shown_id      INTEGER REFERENCES events(id),   -- move_attempted, puzzle_solved
    ply           INTEGER,                         -- move_attempted
    move_uci      TEXT,                            -- move_attempted
    correct       INTEGER CHECK (correct IN (0, 1)), -- move_attempted
    data          TEXT,                            -- JSON, cycle/schedule events
    UNIQUE (origin, origin_seq)                    -- migration 6: global identity (§16.1)
);
CREATE INDEX events_by_set ON events (set_id, cycle, type);
CREATE INDEX events_by_ord ON events (ord, origin, origin_seq);  -- migration 6

CREATE TRIGGER events_no_update BEFORE UPDATE ON events
    BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events
    BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;

CREATE TABLE endgame_attempts (                    -- migration 7, §12.10
    id              INTEGER PRIMARY KEY AUTOINCREMENT,  -- local row id
    origin          BLOB    NOT NULL CHECK (length(origin) = 16),
    origin_seq      INTEGER NOT NULL CHECK (origin_seq >= 1),
    ord             INTEGER NOT NULL,
    ts_ms           INTEGER NOT NULL,              -- when the outcome was decided
    utc_offset_s    INTEGER NOT NULL,
    position_id     BLOB    NOT NULL CHECK (length(position_id) = 16),  -- §12.6
    target          TEXT    NOT NULL CHECK (target IN ('win', 'draw')),
    orientation     INTEGER NOT NULL CHECK (orientation BETWEEN 0 AND 3),
    seed            INTEGER NOT NULL CHECK (seed BETWEEN 0 AND 4294967295),
    mode            TEXT    NOT NULL CHECK (mode IN ('normal', 'hard', 'harder', 'practice', 'retry')),
    rated           INTEGER NOT NULL CHECK (rated IN (0, 1)),
    outcome         TEXT    NOT NULL CHECK (outcome IN ('success', 'failure')),
    reason          TEXT    NOT NULL,
    position_rating INTEGER NOT NULL CHECK (position_rating BETWEEN 0 AND 5000),
    user_rating     INTEGER NOT NULL CHECK (user_rating BETWEEN 0 AND 5000),
    user_moves      INTEGER NOT NULL CHECK (user_moves >= 0),
    duration_ms     INTEGER NOT NULL CHECK (duration_ms >= 0),
    threshold       INTEGER NOT NULL CHECK (threshold BETWEEN 50 AND 99),
    UNIQUE (origin, origin_seq),
    CHECK (rated = 0 OR mode IN ('normal', 'hard', 'harder')),
    CHECK ((outcome = 'success' AND reason IN ('chance', 'mate', 'held', 'game_end'))
        OR (outcome = 'failure' AND reason IN ('mistake', 'hint', 'stall', 'drawn')))
);
CREATE INDEX endgame_attempts_by_ord ON endgame_attempts (ord, origin, origin_seq);

CREATE TRIGGER endgame_attempts_no_update BEFORE UPDATE ON endgame_attempts
    BEGIN SELECT RAISE(ABORT, 'endgame attempts are append-only'); END;
CREATE TRIGGER endgame_attempts_no_delete BEFORE DELETE ON endgame_attempts
    BEGIN SELECT RAISE(ABORT, 'endgame attempts are append-only'); END;

CREATE TABLE puzzle_attempts (                     -- migration 8, §17.3
    id              INTEGER PRIMARY KEY AUTOINCREMENT,  -- local row id
    origin          BLOB    NOT NULL CHECK (length(origin) = 16),
    origin_seq      INTEGER NOT NULL CHECK (origin_seq >= 1),
    ord             INTEGER NOT NULL,
    ts_ms           INTEGER NOT NULL,              -- when the outcome was decided
    utc_offset_s    INTEGER NOT NULL,
    pool_id         BLOB    NOT NULL CHECK (length(pool_id) = 16),  -- the pool's set id, §17.2
    puzzle_index    INTEGER NOT NULL CHECK (puzzle_index BETWEEN 0 AND 999999),
    mode            TEXT    NOT NULL CHECK (mode IN ('normal', 'hard', 'harder', 'practice')),
    rated           INTEGER NOT NULL CHECK (rated IN (0, 1)),
    outcome         TEXT    NOT NULL CHECK (outcome IN ('success', 'failure')),
    reason          TEXT    NOT NULL,
    puzzle_rating   INTEGER NOT NULL CHECK (puzzle_rating BETWEEN 0 AND 5000),
    user_rating     INTEGER NOT NULL CHECK (user_rating BETWEEN 0 AND 5000),
    duration_ms     INTEGER NOT NULL CHECK (duration_ms >= 0),
    UNIQUE (origin, origin_seq),
    CHECK (rated = 0 OR mode IN ('normal', 'hard', 'harder')),
    CHECK ((outcome = 'success' AND reason = 'solved')
        OR (outcome = 'failure' AND reason IN ('mistake', 'hint')))
);
CREATE INDEX puzzle_attempts_by_ord ON puzzle_attempts (ord, origin, origin_seq);
CREATE TRIGGER puzzle_attempts_no_update BEFORE UPDATE ON puzzle_attempts
    BEGIN SELECT RAISE(ABORT, 'puzzle attempts are append-only'); END;
CREATE TRIGGER puzzle_attempts_no_delete BEFORE DELETE ON puzzle_attempts
    BEGIN SELECT RAISE(ABORT, 'puzzle attempts are append-only'); END;

CREATE TABLE mistakes (                            -- migration 9, §5.4 Mistakes
    id           INTEGER PRIMARY KEY AUTOINCREMENT,  -- local row id
    origin       BLOB    NOT NULL CHECK (length(origin) = 16),
    origin_seq   INTEGER NOT NULL CHECK (origin_seq >= 1),
    ord          INTEGER NOT NULL,
    ts_ms        INTEGER NOT NULL,
    utc_offset_s INTEGER NOT NULL,
    kind         TEXT    NOT NULL CHECK (kind IN ('missed', 'corrected', 'cleared')),
    set_id       BLOB    CHECK (set_id IS NULL OR length(set_id) = 16),  -- a library set or the rated pool
    puzzle_index INTEGER CHECK (puzzle_index IS NULL OR puzzle_index BETWEEN 0 AND 999999),
    mode         TEXT    CHECK (mode IS NULL OR mode IN (
                     'training', 'free_play', 'rated', 'practice', 'correct')),
    UNIQUE (origin, origin_seq),
    CHECK ((kind = 'missed'    AND set_id IS NOT NULL AND puzzle_index IS NOT NULL
                               AND mode IS NOT NULL)
        OR (kind = 'corrected' AND set_id IS NOT NULL AND puzzle_index IS NOT NULL
                               AND mode = 'correct')
        OR (kind = 'cleared'   AND puzzle_index IS NULL AND mode IS NULL))  -- set_id NULL: every set
);
CREATE INDEX mistakes_by_ord ON mistakes (ord, origin, origin_seq);
CREATE TRIGGER mistakes_no_update BEFORE UPDATE ON mistakes
    BEGIN SELECT RAISE(ABORT, 'mistakes are append-only'); END;
CREATE TRIGGER mistakes_no_delete BEFORE DELETE ON mistakes
    BEGIN SELECT RAISE(ABORT, 'mistakes are append-only'); END;

CREATE TABLE sync_meta (                           -- migration 6, §16.1
    key           TEXT PRIMARY KEY,                -- device_id, device_name, next_seq, merged:<id>
    value         BLOB NOT NULL
) WITHOUT ROWID;

CREATE TABLE sync_tombstones (                     -- migration 6, §16.3 (written from M2)
    origin        BLOB    NOT NULL CHECK (length(origin) = 16),
    origin_seq    INTEGER NOT NULL CHECK (origin_seq >= 1),  -- the device's event counter
    ord           INTEGER NOT NULL,
    kind          TEXT    NOT NULL CHECK (kind IN ('erase_all', 'delete_run')),
    set_id        BLOB    CHECK (set_id IS NULL OR length(set_id) = 16),
    cycles        TEXT,                            -- JSON array of cycle numbers, ascending
    PRIMARY KEY (origin, origin_seq),
    CHECK ((kind = 'erase_all' AND set_id IS NULL AND cycles IS NULL)
        OR (kind = 'delete_run' AND set_id IS NOT NULL AND cycles IS NOT NULL))
) WITHOUT ROWID;
```

### 5.4 Event types

| Type | Required columns | Meaning |
|---|---|---|
| `cycle_started` | `data` = `{"program_cycle": int, "strategy": {...}}`, optionally `"start_day": "YYYY-MM-DD"` | Cycle `cycle` of the set begins on the local day of `ts_ms`, or on the planned `start_day` (first cycle of a run only, §6.2). |
| `schedule_changed` | `data` = `{"strategy": {...}}` | Strategy for the current cycle replaced from this local day on. |
| `puzzle_shown` | `puzzle_index`; for an opening optionally `data` = `{"mode": "learn" \| "practice"}` (§14.3) | Puzzle became interactive (setup move finished animating). Starts a *presentation*; its `id` is the presentation id (a local id; a save file names it by `origin_seq`, §16.5). |
| `move_attempted` | `puzzle_index`, `shown_id`, `ply`, `move_uci`, `correct`; for a hint `data` = `{"hint": 1 \| 2}` | User played a **legal** move at solution ply `ply` (even, 0-based). Illegal moves are not events. A hint (§7 rule 9) is recorded as a wrong attempt (`correct = 0`) whose `move_uci` is the hinted solution move, tagged with its level in `data`, so it counts as a mistake in every metric. |
| `puzzle_solved` | `puzzle_index`, `shown_id` | Final correct move played. Written in the same transaction as that `move_attempted`. |
| `run_archived` | `data` = `{"reason": "deleted" \| "set_removed"}` | The set's current run ends: the user deleted the training cycle, or removed the set (§8). Its events stay; it is listed in the History. Until the next `cycle_started` there is no current cycle. Written before reasons existed (when the user restarted a set), `data` is `{}`, read as `deleted`. |
| `goal_reached` | `data` = `{"quota": int, "solved_today": int}` | Today's quota (§6.4) of the current cycle was met and the daily-goal popup shown (§8). At most one per set per local day on each device (a merged log may hold one per device, §16.2). |

Rules:

- `cycle` numbers per set start at 1 and strictly increase in what one device
  appends; a puzzle event always carries the cycle that was current when it
  happened. A new cycle takes the number after the highest `cycle` of any
  event of the set in the log (in a merged log also of events the effective log
  ignores, so it never shares a number with them); after deleting a run that is
  the highest remaining one, so numbers can be reused (§16.3). A merged log may
  hold two `cycle_started` of one cycle (*Merged logs*, below).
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
- Every order of events above (runs, "latest", "follows", "before") is the log
  order (§5.2, §16.1).
- **Merged logs** (M2, §16.2). A merge (§16.12) can bring in two devices'
  histories of a set, recorded apart, which no single store appends. Every
  reader — the derived metrics (§5.5), runs, the openings' progress (§14.3), and
  the store's own checks before an append — reads a set's *effective log*: its
  events in log order, without
  1. every `cycle_started` of a (set, cycle) but the first in log order, which
     defines the cycle (its program cycle, strategy and start day);
  2. every other event of a (set, cycle) that sorts before that cycle's
     defining `cycle_started`, or whose cycle has none (what is left of a run
     that another device deleted while this one trained it, §16.3);
  3. every `move_attempted` and `puzzle_solved` whose presentation is not in it.

  Of several `run_archived` that follow one run's start, the first ends it and
  the others are ignored; a `cycle_started` that follows a `run_archived` starts
  a new run whatever its `program_cycle` (another device kept training the run
  meanwhile). Everything else is a union: the solves, wrong attempts and
  presentations of both devices count in their cycles, also those recorded in a
  run that the other device archived. In a log written by one device the
  effective log is the whole log; the rules of this section then hold as written.

**Endgame attempts** (§12.10) are rows of `endgame_attempts`, not of `events`: they belong to
no set and no cycle. One row is appended, in its own transaction, when an attempt's outcome is
decided; its `origin`, `origin_seq` and `ord` are assigned as for an event (§16.1), from the
same counter, and `ts_ms` is the clock's time then. Columns (§5.3):

| Column | Meaning |
|---|---|
| `position_id`, `target` | the pool position (§12.6) and its target |
| `orientation` | the orientation it was served in (§12.6) |
| `seed` | the opponent's seed (§12.8) |
| `mode` | `normal`, `hard`, `harder` (rated modes), `practice` or `retry` (§12.12, §12.10) |
| `rated` | 1 iff the attempt counts for the rating (§12.11); 1 only in a rated mode, and every attempt of a rated mode is written with 1 (the flag, not the mode, is what the rating reads) |
| `outcome`, `reason` | `success` (`chance`, `mate`, `held`, `game_end`) or `failure` (`mistake`, `hint`, `stall`, `drawn`) (§12.10) |
| `position_rating` | the position's rating in the pool when it was served |
| `user_rating` | the rating it was played at (§12.11) |
| `user_moves`, `duration_ms` | the user's moves before the decision, and the time from the position's first display to it |
| `threshold` | `endgames.threshold` (§9.1) at the time |

Every attempt in the table counts: there is no effective-log filtering for attempts (they have
no runs or presentations), and a merged log is their union by `(origin, origin_seq)`.

**Puzzle attempts** (§17.3) are rows of `puzzle_attempts`, kept exactly as endgame attempts: one
row per decided attempt, appended in its own transaction with `origin`, `origin_seq` and `ord`
from the same counter and clock, every row counting, a merged log their union. Columns (§5.3):

| Column | Meaning |
|---|---|
| `pool_id`, `puzzle_index` | the puzzle: the pool's set id and its index in the pool (§17.2) |
| `mode` | `normal`, `hard`, `harder` (rated modes) or `practice` (§17.4) |
| `rated` | 1 iff the attempt counts for the rating (§17.5); 1 exactly in a rated mode |
| `outcome`, `reason` | `success` (`solved`) or `failure` (`mistake`, `hint`) (§17.3) |
| `puzzle_rating` | the puzzle's rating in the pool |
| `user_rating` | the rating it was served at: the user's shown rating (§17.4), or practice's rating |
| `duration_ms` | the time from the setup move to the decision, pauses left out (§7.4) |

**Mistakes** are rows of `mistakes`, the log of the puzzles to correct. A puzzle is identified as
`(set_id, puzzle_index)`: a library set's, or the rated pool's (§17.2). Each row is appended like
an attempt, with `origin`, `origin_seq` and `ord` from the same counter and clock (§16.1) and
`ts_ms` the time of what it records; a merged log is their union by `(origin, origin_seq)`. Rows
outlive the runs and sets they came from: deleting a training cycle, removing a set and deleting
a run from the History (§5.1) keep them. Only Erase data and the Clear mistakes actions remove
mistakes; a Clear action appends a `cleared` row, and rows are deleted only as §5.1 says.
Columns (§5.3):

| Column | Meaning |
|---|---|
| `kind` | `missed`: the puzzle was failed (a wrong move, a hint or Show solution). `corrected`: it was solved perfectly (no wrong move, hint or Show solution) in Correct mistakes mode. `cleared`: a Clear mistakes action, for one set or every set |
| `set_id`, `puzzle_index` | the puzzle; a `cleared` row has no index, and no set when it cleared every set |
| `mode` | where it was played: `training` (a cycle), `free_play`, `rated` or `practice` (rated puzzles, §17.4), `correct` (Correct mistakes); a `corrected` row's is always `correct`, a `cleared` row has none |

The puzzles to correct are derived, never stored (§5.5 *Mistakes to correct*): for each puzzle,
its latest row in log order that comes after the latest `cleared` row of its set or of every set
decides; it is to be corrected if that row is `missed`. So a new mistake anywhere adds a puzzle
back, and a failure in Correct mistakes mode keeps it. A failure is a wrong move (a wrong premove
included), a hint or Show solution; leaving a puzzle before anything is decided writes nothing.
The writers:

- **Training** (§7): the first wrong move or hint of each presentation appends the puzzle's
  `missed` row (mode `training`, the move's `ts_ms`) in the transaction of the `move_attempted`
  it records (the store's `record_move(miss=True)`), so a presentation with mistakes writes
  exactly one, and a presentation shown again (§7 rule 8) is a new attempt. Openings (§14) and
  endgames (§12) write none.
- **Free play** (§7.3): the presentation's failure appends a `missed` row (mode `free_play`) in
  its own transaction; a success writes nothing.
- **Rated puzzles** (§17.3): a failed rated or practice puzzle appends its `missed` row (mode
  `rated` or `practice`, `set_id` the pool's) in the attempt's transaction.
- **Correct mistakes** (§7.5): at the decision a perfect solve appends `corrected`, a failure
  `missed`, both of mode `correct`, in their own transaction.
- **Clear mistakes**: the About of a puzzle set (§8) appends a `cleared` row with its `set_id`;
  Settings > Data > *Danger zone* (§8) one with no set, which also clears the rated puzzles' (the
  only way to). Either applies to every row before it in log order, so through a merge (§16.12)
  it also clears what another device had recorded before it.

Review (§7.1) and repertoire practice (§14.8) write none.

### 5.5 Derived metrics (non-exhaustive)

All per set and cycle unless stated, over the effective log (§5.4). "First"
and "last" follow the log order (`ord`, `origin`, `origin_seq`; §5.2, §16.1),
not `ts_ms` and not `id`; in a log written by one device it is the `id` order.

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
- **Streak** (puzzles solved in a row): a fold of *hits* and *misses* in log order.
  *Current* = the hits since the last miss; *best* = the longest run of hits; a *new best* = the
  current streak is longer than every streak that ended before it began, and one of those was
  at least 1 (so neither a first-ever streak nor a tie is a new best). There are four, each
  derived and never stored, so Erase data, deleting a run (its hits and misses go with its
  events), a restore, a merge and Undo re-derive them (§5.1):
  - **Training streak**, per set, over the set's effective log across every cycle and run (not
    per cycle or run). A *miss* is every `move_attempted` with `correct = 0` (a hint included,
    §7 rule 9). A *hit* is the first `puzzle_solved` of a puzzle in a cycle, if that puzzle is
    first-try correct in the cycle (judged over the whole cycle, so in a merged log another
    device's mistake on it in that cycle denies the hit, as it denies first-try correct,
    §16.2). A later solve of a puzzle already missed or already solved in the cycle neither
    extends nor breaks it; review, free play and Correct mistakes record no events, so they
    never touch it.
  - **Rated-puzzle streak**, over the puzzle attempts (§17.3) with `rated = 1`, in log order: a
    `success` is a hit, a `failure` a miss. Practice attempts neither extend nor break it.
  - **Rated-endgame streak**, over the endgame attempts (§12.10) with `rated = 1`, in log
    order: a `success` is a hit, a `failure` a miss. Practice and retry attempts neither extend
    nor break it.
  - **Practice streak**, per opening (§14.3), over the opening's effective log across every
    cycle and run, counting only practice presentations (`{"mode": "practice"}`): a *miss* is
    every `move_attempted` with `correct = 0` of one (a hint included), finished or not; a
    *hit* is the `puzzle_solved` of one without such a mistake. Learn mode neither extends nor
    breaks it; repertoire practice (§14.8) records nothing, so it never touches it.

  A Pure Endgames card also counts positions solved in a row, in memory only (§12.19).
  Streaks are shown as text only (§8, §12.14–§12.16, §12.19, §14.4–§14.6, §17.6): a new best
  has no popup and no sound.
- **Mistakes to correct**, per set (a library set's or the rated pool's), over the mistakes log
  (§5.4 *Mistakes*), not per cycle and not over the effective log: rows before the latest
  `cleared` row of the set or of every set are ignored; of the rest, each puzzle's latest
  `missed` or `corrected` row decides, and `missed` means it is to be corrected. They are ordered
  by each puzzle's latest `missed` row, oldest first; an index not below the set's puzzle count
  (a set file with fewer puzzles than the log knows of) is dropped. Deleting a run or removing a
  set leaves them; Erase data, a restore and Undo re-derive them (§5.1). `mistakes/outstanding.py`:
  `to_correct` for one set, `counts` for every set in one pass.
- **Solved today**, per-tier/section breakdowns, cycle-over-cycle
  comparisons.
- **Endgames** (over every endgame attempt, in log order): the endgame rating and its history
  (§12.11), the positions served and when (§12.12), and the statistics of §12.16.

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
never starts one automatically (the user may want rest days), and it asks before
starting one (§8), since a started cycle is never undone (§5.1). A new cycle uses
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
   show success, then advance to the next puzzle on "Next" or by **autoplay**: after
   `auto_advance_delay_ms`, as the panel's *Autoplay* choice says (§8). "On completion" advances
   after every solve; "On success" only after a *perfect* one, solved in this presentation
   without a wrong move (a wrong premove included), a hint or the solution shown; "Off" never.
   Puzzles (training, free play, rated puzzles), openings (§14.5, §14.8) and Pure Endgames
   (§12.19) each have their own choice, `autoplay.puzzles`, `autoplay.openings` and
   `autoplay.endgames` (§9.1). A new choice applies at once to a solved puzzle still on the board
   (whose autoplay nothing else holds back): it advances after the delay or no longer does. Review
   (§7.1) and rated endgames (§12.15) have no autoplay.
7. Puzzles are presented strictly in set order (§5.5 "Next puzzle"; openings: §14.5). There is
   no skip or reveal in v1 (outside review, §7.1, free play, §7.3, Correct mistakes, §7.5, and
   the opening modes, §14.5).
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
   review (§7.1) hints work the same and record nothing; in free play (§7.3) and Correct mistakes
   (§7.5) they record no event either, but fail the puzzle (a mistake, §5.4 *Mistakes*). Rated endgames have
   their own hints with the same two levels, the first of which fails the attempt (§12.10).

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
5. Navigating within a solved puzzle cancels its autoplay (§7 rule 6); "Next"
   still advances. A new or re-presented puzzle starts navigation afresh.

### 7.3 Free play

Any set can be played without training it: its puzzles in random order,
recording only its mistakes. A free-play session, like a review (§7.1), holds the set and
a clock, and writes **no events**: no change to statistics, quota,
cycles, the daily goal or the training streak, no `goal_reached`, and it neither needs nor starts a
run. It does not change `active_set_id` (§9.1). It records a puzzle's failure in the mistakes
log, as training does, so the puzzle can be corrected (§5.4 *Mistakes*, §7.5).

1. Puzzles come in *rounds*. A round is a fresh random order of the whole set,
   so no puzzle comes twice before every other one has come once; after the
   last one the next round starts. A new round never starts with the puzzle
   that ended the previous one (unless the set has only one). Each session
   starts a new first round; nothing about the order is kept.
2. Each puzzle is presented and solved by §7 rules 1–6 (premoves and hints
   included); moves are judged but not recorded as events.
3. A solve advances to the next puzzle as in training (autoplay with the puzzles' choice, §7
   rule 6, else "Next"). **Show solution** (while unsolved) plays the rest of the line as in
   review (§7.1 rule 3); the puzzle then stays until "Next".
4. Each presentation is decided once, as a rated puzzle is (§17.3): its first wrong move (a wrong
   premove included) or hint, or Show solution (asked before the setup move has been played, as
   the puzzle is shown), is a failure and appends the puzzle's `missed` row of mode `free_play`
   (§5.4 *Mistakes*); solving it without any of these is a success and writes nothing. Play goes
   on after a failure as before; nothing more is recorded.
5. Leaving free play (back, the sidebar) simply ends it; a puzzle left before its decision writes
   nothing.

### 7.4 Pause

In training, review, free play and the opening modes (§14.5, §14.8) a round **pause** button
right of the timer pauses the puzzle on the board while it is unsolved, before its setup move
included; it is disabled otherwise. Rated endgames have no pause.

1. Pausing completes a running animation, drops a queued premove and a selection, stops the
   timer and the pending step (setup move, opponent reply, revealed move), and hides the
   position: the board shows its empty squares blurred and frosted, with a large pause symbol in
   the middle. The board takes no input; Hint, Next, Show solution, Reset, move navigation, the
   opening mode and line controls and *Open in analysis board* are disabled. The button shows a
   play triangle.
2. Only the button resumes (no shortcut, no click on the board): the board shows the position as
   it was, the timer goes on and the pending step runs after the delay it had left.
3. The application pauses by itself when its window is minimised or another application becomes
   active, and stays paused on return. The panel's "i" button (§8, §14.10) pauses the same way
   before it shows the About dialog, and the puzzle stays paused after the dialog closes. Leaving the page (back, the sidebar) leaves the puzzle as
   in §7 rule 8; nothing stays paused.
4. Nothing records a pause. Instead the events a presentation records after a pause have their
   `ts_ms` moved back by the time it has been paused so far (from `puzzle_shown` on; a pause
   before it moves nothing), so every duration derived from the log leaves the pauses out (§5.5,
   §14.6). Only `ts_ms` is moved back: their `ord`, and so log order, comes from the clock's
   time as for any append (§16.1). A pause across the rollover hour may put the
   events on the previous local day (§6.1).

### 7.5 Correcting mistakes

A puzzle failed anywhere (training, free play, rated puzzles or practice) is a *mistake to
correct* until it is solved perfectly here (§5.4 *Mistakes*, §5.5 *Mistakes to correct*). A
**Correct mistakes** session plays the puzzles of one set to correct: a library set's, from its
row menu on the home screen, or the rated pool's (§17.2), from the Rated puzzles card (§17.6). It
plays on the solving page as free play does (§7.3; `mistakes/session.py`, `CorrectionPlay`),
writing no events, with these differences:

1. With nothing to correct the session does not start: an information popup ("No mistakes to
   correct": "You have no mistakes to correct in “*set*”.", or "… in the rated puzzles.") with
   OK, and the screen stays as it is.
2. Puzzles come in *rounds*. A round serves the set's list as it is when the round starts, in its
   order (each puzzle's latest `missed` row, oldest first); a puzzle no longer to correct when its
   turn comes (corrected or cleared meanwhile, e.g. by a merge) is skipped. A puzzle failed again
   stays on the list, so it comes back in the next round; a round never starts with the puzzle
   served last while another is left (the first two swap). A list of one serves it again.
3. Each presentation is decided once (as §7.3 rule 4): a **perfect** solve (no wrong move, a
   wrong premove included, no hint and no Show solution) appends the puzzle's `corrected` row; a
   failure appends its `missed` row; both of mode `correct`, each in its own transaction. A row
   that cannot be written stops the puzzle with the reason, as in training. Leaving before the
   decision writes nothing.
4. A solve advances as in free play (autoplay with the puzzles' choice, else "Next"). When the
   last puzzle to correct is corrected, or nothing is left when the next one is due, the status
   line says "All mistakes corrected!" and Next is disabled.
5. Like free play it touches no cycle, quota, statistics, daily goal or training streak, and a
   rated-pool session no puzzle rating or rated-puzzle streak (it writes no puzzle attempt). It
   does not change `active_set_id`. Openings and endgames have no mistakes to correct.

---

## 8. User interface

- **Navigation**: one main window: a *sidebar* down the left edge and the
  current screen beside it. The screens are the *home screen*, the *solving
  view*, the *statistics view*, the *History* (ended training cycles), the *opening training* page, its libraries and the *opening
  statistics* page (§14.4, §14.6, §14.9), the *endgame training* page, the *endgame
  session* view and the *endgame statistics* page (§12.14–§12.16), the *player evaluation* page (§13.12) and the *analysis board* (§15). The app
  starts on the home screen; opening a set (training it, playing it freely,
  §7.3, or correcting its mistakes, §7.5) switches to the solving view, a card's "Statistics" button to that
  set's statistics view, and the History button to the History. Each has a
  "← Puzzle sets" button (or the platform Back shortcut) that returns home
  (the statistics of a run opened from the History return there instead). Leaving a puzzle unfinished is
  allowed; it is presented afresh next time (§7 rule 8). Opening a set to
  train it makes it the `active_set_id` (§9.1); free play and Correct mistakes do not. The *settings dialog* opens from the
  sidebar's gear and from Ctrl+, (Cmd+, on macOS) on any screen; the *About
  dialog* from the sidebar's question mark. A puzzle's play button in the statistics opens it
  in the solving view in *review* (§7.1); its back button (and the platform
  Back shortcut) returns to the statistics with the tab, scroll position,
  sort and filter as they were left.
- **Startup**: only the home screen and the solving view are built when the window opens
  (the analysis board's PGN and engine code, player evaluation's network code, the engine
  code of rated endgames and the tablebase code are not even imported); every other page is built the first time it is
  shown, and from then on kept for the run of the app, as if built at startup. Erasing the
  history (§5.1), and a restore, merge or undo (§16.11–§16.13), refresh the pages built so far;
  the others read the log when built. Once the home screen shows, the transfer folder's offers
  (M3, §16.14) may follow.
- **Quitting**: closing the window cancels every worker thread (downloads, checks, report
  jobs, profile fetches, an endgame session's engines, §12.15) and waits a few seconds for each to stop. A worker still blocked
  then (a network read cannot be interrupted) is detached from the window and left to end
  on its own; the window closes, and the process exits once the worker has ended, or after
  60 s at most without further cleanup. A running thread is never destroyed (Qt would abort).
  A running export, restore or merge (§16) is waited for, never cancelled. Then, with a transfer
  folder set and `transfer.export_on_quit` on (M3, §16.14), this device's file is written there
  ("Saving progress to the transfer folder…", 5 s at most, after which it finishes on its own); a
  failure is shown with OK before the app quits.
- **Sidebar**: at the top, one item per page, each an icon and a label:
  "Puzzle sets" (the home screen; also marked while the History shows, or the
  statistics or the solving view shows a puzzle set), "Opening training" (§14.4; an open book;
  also marked while the solving view shows an opening or the opening
  statistics show), "Endgame training" (the endgame page, §12.14; also marked while an
  endgame session or the endgame statistics show) and,
  below a thin horizontal divider that sets it apart from the three training pages,
  "Evaluation" (§13.12; a bar chart with a rising line) and "Analysis" (§15.3; a magnifying
  glass). The current page's item is marked with a
  filled background, an accent bar on its left edge and a bold label.
  Activating an item shows that page from its start (the home screen, not
  the statistics), also when it is already marked (except Analysis, which keeps its
  analysis and shown position, §15.3); leaving the solving view
  this way leaves the puzzle unfinished and ends a review. At the bottom,
  two icon buttons with tooltips: the settings gear ("Settings") and a
  question mark ("About"). While a newer release is known (§18) the gear carries a small dot in
  the accent colour, and its tooltip and accessible description add "A new version is available:
  see Settings > General"; nothing pops up. The sidebar is always shown; while the solving
  view and the endgame session view show (training, review, or an endgame session) it collapses
  to its icons, animated, with the page labels moved to tooltips and the
  bottom buttons stacked. Keyboard: Tab reaches the items after the current
  screen's controls, ↑ / ↓ move between them (wrapping), Space, Return or
  Enter activate one; a focus ring is shown only for keyboard focus. Every
  item has its label as its accessible name.
- **Home screen** (also the set manager, §4.2): three sections. The two set sections list
  sets in the same order (the bundled sets first, in §4.2 order, then user sets in
  file-name order).

  **Training cycles** (top, always shown, with **History** beside its title; History opens the
  History page, below): one card per loadable set with an active run (§5.4).
  A run that has ended (completed, deleted, or its set removed) has no card;
  it is in the History. Without any card (no set is in use, whether between cycles of
  an ended run or never trained) the section shows, in place of the cards, the muted line
  "Start a training cycle from the “⋯” menu of a puzzle set below." Each card shows the set
  name, puzzle count and source (built-in or file name); the current cycle
  ("Cycle *n* of *planned*", numbered within the run, §6.2) and puzzles solved
  in it; the cycle day ("Day *d* of *length*", day 1 being the cycle's start
  day, with how far past the deadline it is), "Starts on *date*" before a
  planned start, or that the cycle is complete; today's progress against
  the quota (§6.4) with a progress bar; and, once the set has a training streak (§5.5; best at
  least 1), "Streak *n* · best *b*", or "Streak *n* · new best!" when it is a new best (muted;
  the tooltip explains it). The primary button reads:
  - "Start" (nothing solved yet in the cycle), "Start early" (before the
    planned start day; its tooltip says when the run starts) or "Continue":
    opens the set.
  - "Start cycle *n*" when the cycle is complete (and the plan has more):
    asks first, then starts the run's next cycle and opens the set. The
    question ("Start cycle *n* of *set* now?") says how many days the cycle
    has, counted from today, and that a started cycle cannot be undone; its
    buttons are "Start cycle *n*" and "Cancel", the default and Escape button,
    so a stray click or Enter (the card's button has keyboard focus when the
    home screen opens) only shows the question. Until then the card stays as
    it is and the set is not opened.

  A "Statistics" button opens the statistics view on the active run. The card
  menu ("⋯") offers "Edit plan…" (the plan dialog for the run's current and
  remaining cycles), "Delete training cycle…" and, after a separator, "About"
  (the set's About dialog, below). "Delete training cycle…" asks first ("Delete the
  training cycle of *set*?", explaining that the set stays and the run moves
  to the History), then archives the run (`run_archived`, reason `deleted`).
  The card goes; a new run can be planned from the set's row. The active
  set's card is highlighted and has keyboard focus.

  **Rated puzzles** (always shown, below Training cycles): the card of §17.6.

  **Puzzle sets** (below, with "Import set…" beside its title): a table with
  one row per loadable set, trained or not: the set name (its puzzle count
  and source as the tooltip), a round green play button that starts free play
  (§7.3; tooltip "Play the puzzles in random order. Training cycles are not affected; mistakes
  go to Correct mistakes.", accessible name "Play *set*") and a menu offering, first, "Correct
  mistakes (*n*)", *n* the set's puzzles to correct (§5.5), or "Correct mistakes" without a count
  at 0 (it starts a Correct mistakes session, §7.5, or with nothing to correct shows the "No
  mistakes to correct" popup and stays), then after a separator "Plan training cycle…"
  (only without an active run, as a set has one run at a time: it opens the
  *plan dialog*; confirming records the run and returns to the home screen
  with the set's new card ready — **planning never opens the set straight
  away**), "Remove set" (disabled for the bundled sets; confirmed) and, after a
  separator, "About" (the set's About dialog, below). Removing
  a set with an active run also ends the run (`run_archived`, reason
  `set_removed`, once the file is gone; the confirmation says so); the run is
  in the History, and re-adding the file brings the set back without an
  active run. A file deleted outside the app ends nothing: its runs stay as
  they are. When the active set has no card, its row's play button has the
  keyboard focus. "Import set…" opens a file picker and adds the file (§4.2);
  a refused file is reported with its error. Files in `sets/` that do not
  load are listed under "Not loaded" with their error and a Remove button. The counts of
  mistakes are read once per refresh of the screen, for every set in one pass over the
  mistakes log, so they are new whenever the screen is shown again.

  **About a puzzle set** (`ui/set_info_dialog.py`, built by `storage/set_info.py`): the
  dialog of §14.10 with a puzzle set's *General* section (name, description, source,
  author, licence, created, its sections each with its tier label and puzzle count, and any
  other metadata keys), a *Mistakes* section ("To correct: *n* puzzles", §5.5; its only
  statistic) and the same *Technical* section as an opening's; no ECO names, themes
  or ratings. Opened from the home screen (a card's or a row's menu) it ends with a set-specific
  **Danger zone**: a note ("Forget the puzzles of this set to correct. Your training history is
  kept.") and a red "Clear mistakes…" button, enabled while there is something to correct. It
  asks first ("Clear the mistakes of “*set*”?", saying the puzzles to correct are forgotten and
  the training history kept, that it cannot be undone, and that the clear reaches the user's
  other computers when they merge a save file exported afterwards; Cancel is the default), then
  appends the set's `cleared` row (§5.4 *Mistakes*): the dialog shows 0 and the home screen's
  counts are read again. Opened from the solving page's "i" button, the count shows but there is
  no danger zone. This is the only thing the dialog changes.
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
  "Cancel" changes nothing. An unchanged plan records nothing. When the
  current cycle is complete and the edited plan ends with it, saving
  completes the run (§6.2): the app asks first ("Complete training cycle"),
  and the card goes, the run moving to the History.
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
    change against the previous cycle (accuracy in percentage points). A fifth
    tile, *Streak*, shows the set's training streak (§5.5): the current streak
    with "Best *b* · every run", or "New best!"; it is set-wide, over every
    run, whichever cycle or run is shown. A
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
- **Endgame statistics**: the rated-endgames statistics (§12.16) on a page of their own,
  opened by the "Statistics" button of the endgame page (§12.14); "← Endgame training" (or the
  platform Back shortcut) returns to that page. It scrolls vertically, never sideways: the
  rating figures, the rating chart (`ui/charts.py`, as the other statistics), the mode and
  target tables and the recent attempts, each a card.
- **Solving view**: the board on the left (square, resizes with the window,
  keeps aspect ratio, slightly rounded corners) and a side panel on the
  right, centred together in the window with the panel as tall as the board.
  Narrow windows MAY stack the panel below the board.
- **Panel**: a card; back to the home screen and, at the top right, an "i" button (an i in a circle)
  (tooltip "About this opening or puzzle set (pauses the puzzle)") left of *Open in analysis
  board* when that is shown: in every mode (training, review, free play, an opening, repertoire
  practice) it pauses the puzzle as the pause button does whenever pausing is possible (§7.4;
  it stays paused after) and shows the About dialog (§14.10) of the set, the opening or, in
  repertoire practice, the practised folder (nothing for a set or opening that is no longer
  loaded); set name; cycle ("Cycle *n* of
  *planned*") with its due date (or planned start); in training only, the set's training streak
  (§5.5) under it, as on the home screen card but shown also before the first hit ("Streak 0 ·
  best 0"), re-read after every solve, recorded wrong move and hint; today's quota and progress; puzzle number (overall and "section
  label #n") and, below it, the puzzle's rating ("rated *r*") if it has one (§3.4); status line ("Your move", "Wrong — try again", "Solved");
  elapsed-time display; a centred row of four arrow buttons painted in code
  (first, previous, next, live; §7.2; keys Home, ←, →, End) directly above
  the controls; controls (Hint, §7 rule 9; Next, start the next cycle of the
  run once complete, which asks first as the home screen card does); at the foot, the
  *Autoplay* row (`ui/autoplay.py`): "Autoplay" and a box with "Off", "On success" and "On
  completion" (§7 rule 6), showing the puzzles' choice or, for an opening or repertoire
  practice, the openings' choice, with a tooltip that explains the three; a choice is saved at
  once (§9.1) and kept for the next time. The
  solving view never starts a run: without one it says to plan the cycles on
  the home screen. Solving the last puzzle of the run's last
  planned cycle ends the run (§6.2): the status line says "Training cycle
  complete!", the cycle line that it is in the History, and there is no Next
  (and no daily-goal popup). In review (§7.1) the panel instead shows a
  "Review · #*n* · *set*" label and a note that nothing is recorded, hides
  the cycle, today's progress, Next and the Autoplay row, and offers Show solution, Reset and
  (once solved) Back to statistics; its back button reads "← Statistics". In
  free play (§7.3) the panel shows a "Free play" label, a note ("Training cycles are not
  affected; mistakes go to Correct mistakes"), and how
  far the round is ("*n* of *N* puzzles this round") instead of the cycle and
  today's progress; it offers Hint, Show solution (while unsolved), Next and
  *Open in analysis board* (§15.6); its back button reads "← Puzzle sets". In Correct
  mistakes (§7.5) the panel is free play's with the label "Correct mistakes" (for the rated pool
  "Correct mistakes · Rated puzzles"), the note "A puzzle solved without a mistake, hint or Show
  solution is corrected", and in place of the round "*n* mistakes left" (re-read after each
  decision) and, once a puzzle is decided, "Corrected" or "Not yet: it comes back later" under it
  until the next decision; once nothing is left the status line says "All mistakes corrected!"
  and Next is disabled. A correction of a library set shows the puzzle number, the "i" and the
  analysis button as free play does; one of the rated pool hides them as rated puzzles do
  (§17.6), and shows the puzzle's rating.
- **Daily goal**: when a solve brings today's progress up to the quota (a
  quota of at least 1, §6.4) and the set has no `goal_reached` event on
  today's local day yet, the event is recorded and, once the final move's
  animation has finished, the *goal* sound plays and a modal popup interrupts
  the puzzle flow: "Congratulations!", today's goal and the set name; today's
  figures for the current cycle — puzzles solved, first-try accuracy and total
  time (as in §5.5's daily activity); and cycle progress (cycle number,
  solved / puzzle count with a progress bar, "Day *d* of *length*" or that the
  cycle is complete). **Keep going** (the default; also closing the popup)
  returns to solving — autoplay resumes (§7 rule 6) — with a note that extra puzzles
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
  endgame chance meter and the "correct" status stay a fixed green. Controls that would otherwise need image files (move navigation
  arrows, toggle switches, combo-box arrows) are painted in code; the
  sidebar's icons (puzzle piece, open book, king, bar chart, gear, question mark) are line-art SVGs
  written in code and drawn in the palette's button-text colour, so they
  follow the light and dark looks.
- **Settings dialog**: a non-modal window with tabs along the top, left to
  right: **General** (*Appearance*, *Sound*, *User Agent*, *Updates*), **Board** (with a
  preview board), **Moves** (with *Rated endgames*), **Players**, **Engines** and **Data**
  (*This computer*, *Save file*, *Transfer folder*, *Danger zone*). A tab that is too tall scrolls
  down. The dialog keeps its tab while the app runs.
  - *Pending changes*: edits are pending — shown in the controls and the
    preview board, but neither saved nor applied — until **Apply** saves
    them all at once (§9.1) and the app applies them. Buttons at the bottom,
    below the tabs and shared by all of them: **Reset**, **Apply**, **Close**. Apply is disabled (greyed out) while
    nothing is pending; an edit undone by hand leaves nothing pending.
    Reset loads the default values of every setting in the dialog, except
    the language, the remembered custom colours, the User Agent fields, the
    engine paths (`engines.stockfish_path`, `maia_path`, `syzygy_path`) and the
    transfer folder settings (§16.14), as pending edits. Closing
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
    steps), `premoves` ("Allow premoves"), and "Autoplay delay" for `auto_advance_delay_ms`
    (0–5000 ms, 100 ms steps; its tooltip says that autoplay itself is chosen in each page's
    panel, §7 rule 6). A slider edits when released or moved by keyboard, not
    while dragging. A value outside a slider's range (hand-edited file) is
    shown as it is and kept until the slider is moved. Under *Rated endgames* (§12.10), a
    slider "Complete at a chance of" for `endgames.threshold` (70–95 %, steps of 5), with a
    note that rated attempts record it.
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
  - *Updates* (§18; only when the app has a releases repository): the toggle **Check for
    updates automatically** (`updates.check`, a pending edit; Reset keeps it), a line with the
    check's state ("Chess Trainer {version}", "Checking for updates…", "… is the latest
    version.", "Chess Trainer {latest} is available. You have {version}.", or why the last
    check got no answer), **Check now** (at once, whatever the toggle; disabled while a check
    runs) and, while a newer release is known, **Download…**, which opens its release page in
    the browser.
  - *Players* (§13; the tab was called *Evaluation*):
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
      or another failure. That message (or "Added *name*") goes when the username is edited, a
      platform is picked or the widget is shown again; a running check keeps its own. The
      add widget is the one the player page's onboarding uses too (§13.12). Player edits act at once,
      outside Apply; a shared player list announces every change (also
      changes saved elsewhere) so pages that show players follow.
    - *Downloads*: Ask, Always or Never (`player_eval.download`).
  - *Engines* (§12.5, §13.10), every control a pending edit; the checks run in a worker
    thread after an edit, when the tab is first shown each time the dialog opens, and when the
    app becomes active again while the tab is shown with an engine missing (installed meanwhile,
    say, with *How to install*'s commands); switching tabs does not check again. The tables are
    counted again whenever the tab is shown or the app becomes active:
    - *Stockfish*: the engine's path (`engines.stockfish_path`; empty: `stockfish` on `PATH`)
      with Browse…, and below it the engine that would be used (its `id name`, and the AVX2
      note of §12.5) or why there is none. *Analysis and reports* (§13.10, §15.4): *Engines*
      and *Threads* (each 0 = Automatic) and *Search depth*. *Rated endgames*: *Threads*
      (`engines.judge_threads`), *Hash* (`engines.judge_hash_mb`) and *Nodes per check*
      (`engines.judge_nodes`).
    - *Maia-3*: the path of `maia3-uci` (`engines.maia_path`; empty: `maia3-uci` on `PATH`)
      with Browse…, its state ("Maia-3 5M, model verified", or the problem in words: not
      found, not a UCI engine, a missing option, model not downloaded, another model), and an
      expandable *How to install* with the steps of §12.5 for this operating system and a
      copy button (it says "Copied" until the tab is next shown).
    - *Syzygy tablebases* (optional): the folder (`engines.syzygy_path`; empty: the app's
      download folder, §4.1) with Browse… and how many tables it holds, and the download of
      §12.13 while the app's folder is in use and incomplete, with why the last one failed (a
      folder of the user's or complete tables show no failure); closing the dialog cancels a
      running download (what was fetched is kept).
  - *Data* (§16):
    - *This computer*: "Name", a text field with the device name (§16.1) and a note that it
      names this computer's progress in save files. It is not a pending edit: it is saved when
      Return is pressed or the field loses focus; an invalid name shows its problem in red and
      is not saved. Reset leaves it.
    - *Save file* (M1): **Export…** opens a save dialog with the default name (§16.9);
      **Restore from backup…** (§16.11) and, from M2, **Merge from another device…** (§16.12)
      open a file dialog for `*.wpsave`, then the preview (§16.10); **Undo last restore or
      merge** (§16.13) goes straight to its preview. The dialogs start in the folder last used
      by one of them in this run, else Restore in `backups/` (§16.8; the home folder while it does
      not exist) and the others in the home folder. Export's save dialog adds `.wpsave` to a name without it. They are actions, not
      pending edits, and run only from this tab: a restore, merge or undo first stops the
      solving view as Erase data does (below), and the main window's pages and sidebar are
      disabled until it is done, so nothing is recorded meanwhile. While one runs (in a
      worker thread; reading and planning the file for the preview too) the tab's buttons and
      the name field are disabled and a status line says what is happening; afterwards it says
      what was done ("Saved *file* (*size*)", "Restored from *device*", "Undid the restore of
      *when*", "Merged progress from *device*") and lists the problems (§16.15). An operation
      that did not happen or stopped part-way is also shown in a message box. Closing the
      window waits for a running one; it is never cancelled.
    - *Transfer folder* (M3, §16.14): the folder (its path, elided in the middle, or "Not set")
      with **Choose…** and **Clear**, and "Export to it when quitting"
      (`transfer.export_on_quit`); these are pending edits (§9.1), which Reset leaves as they
      are. **Sync now**, enabled while a folder is saved, offers the other devices' files and
      then writes this device's (§16.14); like the save-file actions it is disabled while one
      runs. **Choose…** starts in the folder chosen, else the home folder. A status line says
      when this computer last wrote its file there, what a sync is doing and whose progress it
      merged, and names the folder's problems and the files it could not read (by name, then
      why). The files are the last sync's; whether the folder is there is looked at again
      whenever the tab is shown and when the app becomes active, so a drive plugged in or out
      meanwhile shows at once. The Data tab follows up only the operations it started itself: the transfer
      folder's previews and merges never open its own dialogs.
    - *Danger zone*: **Clear mistakes** (with a note: every puzzle to correct is forgotten, in
      every puzzle set and in the rated puzzles; the history, cycles and ratings are kept) asks
      "Are you sure?", saying so, that it cannot be undone and that it reaches the user's other
      computers when they merge a save file exported afterwards; Cancel is the default.
      Confirming appends one `cleared` row with no set (§5.4 *Mistakes*), the only way to clear
      the rated puzzles' mistakes, and the home screen's counts and a Correct mistakes session's
      are read again. **Erase data** asks "Are you sure?", explaining that all
      progress history, cycles, rated puzzle attempts, endgame attempts and mistakes will be
      permanently deleted while settings and puzzle sets are kept; Cancel is the default.
      Confirming erases the whole event log, endgame and puzzle attempts and mistakes included, at once
      (§5.1) and every view rereads them; it is an action, not a pending edit.
      From M2 the confirmation also says that the erase reaches other devices
      when they merge this computer's save file (§16.3).
  - Not in the dialog: `active_set_id` (set by opening a set),
    `rollover_hour`, `wrong_move_display_ms`, `language_picker_shown`,
    `player_eval.engine_multipv` and `window`.
- **About dialog**: the app icon, name, version and a one-line description;
  the app's legal notice (GPL-3.0 §5(d), §9.3): its copyright (`chess_trainer.COPYRIGHT`,
  "Copyright © 2026 zobiejrz", untranslated), that it is free software under the GNU GPL,
  version 3 or any later version, with ABSOLUTELY NO WARRANTY, a link to the licence text
  (`LICENSE_URL`, gnu.org's GPL-3.0 page) and a "Source code" link to `SOURCE_URL` (§11),
  left out while that is empty;
  links to the user puzzle-set and piece-set folders (§4.1); and every bundled
  asset and library with its author, licence (SPDX) and source (§9.3). Asset
  credits are read from the assets' own metadata where they have it (the
  `.wpset` metadata of each bundled set and each bundled opening, §14.2, the endgame pool's
  metadata, §12.6, piece-set manifests, including installed user piece sets); the sounds and icon, which have none, use constants that
  match their `LICENSE.md`. Library versions are read from the installed
  distributions; the Rust standard library and the crates compiled into the native module
  (§11), which have no distribution metadata, show the versions it is built from, and the C
  code vendored into it (Fathom, the Syzygy prober, §12.3) the upstream commit. A separate list names the engines the app runs but does not ship (Stockfish,
  GPL-3.0; Maia-3, AGPL-3.0, §12.5) and the data it downloads on request (the Syzygy
  tablebases, §12.13).
- **Startup failure**: if the app cannot start (a damaged bundled set,
  a database written by a newer version (§5.2) or not a database at all, a
  backup before migrating that could not be written (§5.2), an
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
same directory + `os.replace`) and without a byte-order mark; one at the start of the file
(some editors write it) is ignored when it is read, here and by export and restore (§16.9,
§16.11). A file that is not UTF-8, or not JSON (nested too deeply included), means all defaults.
Unknown keys are preserved; invalid or missing values fall back to defaults with a logged
warning. Text that cannot be written back as UTF-8 (a `\ud800`-style escape of a lone
surrogate) is invalid: a setting holding it falls back to its default, and in unknown keys the
string (with its object member or array item) is dropped, with a logged warning, so every later
save still works. A missing file means all defaults. A file that cannot be written (read-only folder, full disk) is a logged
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
  "autoplay": {"puzzles": "completion", "openings": "completion", "endgames": "completion"},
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
    "engine_count": 0,
    "engine_threads": 0,
    "engine_depth": 14,
    "engine_multipv": 3
  },
  "analysis": {"lines": 3, "engine": true, "best_arrow": true},
  "engines": {
    "stockfish_path": null, "maia_path": null, "syzygy_path": null,
    "judge_threads": 2, "judge_hash_mb": 64, "judge_nodes": 150000
  },
  "endgames": {"threshold": 85},
  "user_agent": {"username": "", "email": ""},
  "transfer": {"folder": null, "export_on_quit": true},
  "updates": {"check": false, "prompt_shown": true, "last_check_ms": null, "latest_tag": null},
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
`"always"`, `"never"` (§13.11), and the search settings of §13.10 (`engine_count` 0–64;
`engine_threads` 0–256; `engine_depth` 1–30; `engine_multipv` 1–10). Its former
`engine_path` (files written before rated endgames) is read as `engines.stockfish_path` when
that is missing, and the next save writes it there and drops it here. An invalid value inside it falls back to its default like any other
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
`transfer` is an object (M3, §16.14): `folder`, the transfer folder (an absolute path, a
non-empty string of at most 4096 characters) or `null` (default: none); `export_on_quit`
(default `true`), whether this device's save file is written there on quit. It is handled like
`player_eval`.
`engines` is an object (§12.5), handled like `player_eval`: `stockfish_path` (Stockfish, for
rated endgames, player evaluation and the analysis boards; `null`, the default: `stockfish` on
`PATH`), `maia_path` (Maia-3's `maia3-uci`; `null`: `maia3-uci` on `PATH`) and `syzygy_path`
(a folder of Syzygy tables; `null`: the app's download folder, §4.1), each a non-empty string of
at most 4096 characters or `null`; `judge_threads` 1–64 (default 2), `judge_hash_mb` 16–1024
(default 64) and `judge_nodes` 10,000–5,000,000 (default 150,000), the rated-endgames judge's
budget per check. `endgames` is an object, handled the same way: `threshold`, an integer
percentage in `[50, 99]` (default `85`), the chance at which a rated-endgames attempt is
complete (§12.10).
`autoplay` is an object (§7 rule 6), handled like `player_eval`: `puzzles`, `openings` and
`endgames` (Pure Endgames), each `"off"`, `"success"` or `"completion"` (default), set in the
panel of those pages (§8). The former top-level `auto_advance` (a boolean, files written before
these) is read for each of them that is missing, `true` as `"completion"` and `false` as `"off"`,
and dropped on the next save. `auto_advance_delay_ms` (default `800`) is autoplay's delay for all
three.
`updates` is an object (§18), handled like `player_eval`: `check` (default `false`), whether
the app checks for a newer release automatically; `prompt_shown` (default `false`), whether the
first-launch question about it has been asked; `last_check_ms`, when a check last got an answer
(epoch ms before the year 3000, or `null`, the default: never); `latest_tag`, the tag of the newer
release that check found (a tag naming a version, §18, or `null`, the default: none known).

**Synced and device-local settings** (§16.5). Save files carry the *synced* settings: every key
of the file, unknown keys included, except the *device-local* ones, which describe this
computer rather than the user's preferences and are never written to a save file nor replaced
from one:

- device-local: `window`, `language_picker_shown`, `transfer`, `engines` and `updates` (every
  key of both), and
  inside `player_eval` `engine_count` and `engine_threads` (and the former `engine_path`);
- synced: everything else — `schema_version`, `active_set_id`, the board, move and sound
  settings, `autoplay`, `rollover_hour`, `app_theme`, `language`, `streamer_mode`, the rest of
  `player_eval` (`players`, `download`, `engine_depth`, `engine_multipv`), `analysis`,
  `endgames` and `user_agent`.

A restore, or a merge with "Also use this file's settings" (§16.11, §16.12), writes the file's
synced settings together with this device's device-local ones as the new settings file; a key the
file lacks then has its default. Until M4 settings are replaced as a whole, never merged key by
key.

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

- The app's own code (Python, Rust, the build scripts and the tests) is GPL-3.0-or-later,
  Copyright © 2026 zobiejrz: the text is `LICENSE` at the repository root, the same file as
  `packaging/licenses/GPL-3.0.txt`, and `pyproject.toml` (`license`, `license-files`) and
  `rust/Cargo.toml` (`workspace.package.license`) name it, as `chess_trainer.LICENSE` does.
  The bundled assets and libraries keep their own licences, below; the assets original to the
  project are CC0-1.0. `THIRD_PARTY_NOTICES.md` opens with the app's licence and copyright.
- Every bundled asset MUST have a known open licence permitting
  redistribution, recorded in its manifest/metadata *and* in
  `THIRD_PARTY_NOTICES.md` (author, source URL, licence, files).
- The bundled puzzle sets are derived from the Lichess puzzle database
  (CC0-1.0); their `.wpset` metadata records `license` and `source`. The bundled
  openings (§14.2) are original to this project (CC0-1.0); their metadata
  records `license`. The endgame pool (§12.6) is derived from the Lichess game
  database (CC0-1.0); its metadata records `license` and `source`.
- Engines and data the app uses but does not ship (Stockfish, Maia-3, §12.5;
  the Syzygy tablebases, §12.13) are listed with their licences in
  `THIRD_PARTY_NOTICES.md` and in the About dialog's separate list (§8).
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

Stand-alone builds are made with Nuitka (pinned in the `build` extra) by the checked-in script
`packaging/build.py` (build instructions in the README). Nuitka compiles the app's Python code
to C and links it with Python into an executable; it cannot cross-compile, so each OS builds
its own. The script runs Nuitka with the build environment's Python, keeps Nuitka's work in
`build/nuitka/` and writes the outputs to `dist/`, adding what Nuitka does not; an earlier
output at the same path, a file or a folder, is replaced, and nothing else in `dist/` is touched.
A build bundles nothing but the app, the standard library and the app's runtime dependencies
(its requirements and theirs): installed packages that only something else provides are never
followed, and a build whose compilation report holds one fails. The script warns when the
environment has packages `packaging/requirements-build.txt` does not pin (build from a fresh
virtual environment). Only the Linux build has been verified; the macOS and Windows steps below
are written but **unverified**.

- **The app** (`build.py app`): standalone, one folder (not one file: it starts faster and
  keeps the LGPL libraries replaceable), without a console window: `dist/chess-trainer/`
  (executable `chess-trainer`, `chess-trainer.exe` on Windows), on macOS the bundle
  `dist/Chess Trainer.app` (the folder is its `Contents/MacOS`). It holds:
  - in the executable: the app's own code compiled to C; the standard library, fontTools and
    Pillow as bytecode; the distribution metadata of every library the About dialog lists
    (`about.LIBRARIES`, for their versions, §8; a missing one fails the build);
  - every file under `resources/`, as plain files in `chess_trainer/resources/` (read with
    `importlib.resources`, §4.1; the report PDF opens the fonts as files, §13.15), no type
    stubs; Stockfish, Maia-3 and the Syzygy tables are never bundled (§12.5, §12.13);
  - the native module `chess_trainer._chesscore` (below), miniaudio's compiled cffi module
    with `_cffi_backend`, zstandard's C backend (its cffi backend, a duplicate, is left out);
  - Qt for Python through Nuitka's PySide6 plugin: QtCore, QtGui, QtWidgets and QtSvg with
    their Qt libraries; Nuitka's default Qt plugins and, on Linux, the input methods
    (`platforminputcontexts`: IBus and compose), without print support, TLS, Qt PDF and the
    virtual keyboard (unused, or unable to load from PySide6-Essentials) and so without Qt
    QML and Qt Quick, and without Qt's translations (the app's own texts are in its language
    files, §8.1);
  - fpdf2, not compiled: its `.py` files in `fpdf/` and its metadata folder
    (`fpdf2-<version>.dist-info`); the modules its sources import, where they are the standard
    library's or a dependency's, are built in so that it finds them (an optional import of
    anything else, such as NumPy, is not);
  - `LICENSE` (the app's own licence, GPL-3.0, §9.3), `THIRD_PARTY_NOTICES.md` and
    `licenses/` next to the executable. `licenses/` holds the GPL-3.0 and LGPL-3.0 texts (`GPL-3.0.txt`, `LGPL-3.0.txt`, copied from
    `packaging/licenses/`), which LGPL-3.0 §4(b) asks to accompany Qt, PySide6 and fpdf2; the
    Nuitka Runtime Library Exception (`nuitka/LICENSE-RUNTIME.txt`, from the Nuitka that built
    it), under which Nuitka's runtime library, compiled into the executable, is conveyed;
    Fathom's licence; and the bundled libraries' own licence files (`<distribution>/…`, from
    their metadata). The bundled assets' `LICENSE.md` files are next to the assets in
    `chess_trainer/resources/`.
- **LGPL.** Qt and PySide6 (LGPL-3.0) are separate shared libraries in the app folder, which
  the executable loads at run time: Qt's `libQt6*.so.6` and PySide6's `libpyside6` and
  `libshiboken6` at the top, the Python bindings in `PySide6/` (`QtCore.so` …), the Qt plugins
  in `PySide6/qt-plugins/` (`.dll` and `.pyd` files on Windows, the same places on macOS).
  A user replaces them with builds of the same Qt and PySide6 version (the bindings are made
  for that version's ABI) by overwriting those files. fpdf2 (LGPL-3.0) is imported from the
  plain Python files in `fpdf/` the first time a PDF is written; a user replaces any of them,
  or the whole folder, with a modified fpdf2 for Python 3.14, without recompiling anything.
- **Source.** GPL-3.0 §6 and LGPL-3.0 §4 ask that whoever receives a build can get its source.
  A release is built from a clean checkout of the commit tagged with its version (`v<version>`
  or `<version>`, §18) of the public repository `chess_trainer.SOURCE_URL` names; the release
  is published on that tag, whose source archives GitHub attaches. `build.py` warns, once per
  run and without stopping, about each of these a build lacks (`SOURCE_URL` empty, a working
  tree with changes or untracked files, `HEAD` without the version's tag, no git checkout):
  such a build is for trying, not for release. fpdf2 ships as its source. Qt and PySide6 ship
  as the unmodified binaries of the pinned PySide6-Essentials wheels: the "Source code"
  section of `THIRD_PARTY_NOTICES.md` links the Qt Project's source archives of the pinned
  version (pyside-setup, and the Qt modules the build bundles: qtbase, qtsvg, qtwayland,
  qtimageformats), long-lived URLs under `download.qt.io` (`archive/qt/…`); a test checks that
  their version is the pin's.
- **Engines in a build.** Every engine process (§12.5, §13.10, §15.4) starts without the
  build's folder in its search paths, so a user's engine (Maia-3's torch above all) loads its
  own libraries: a build is recognised by Nuitka's `__compiled__` (a standalone build), and
  every entry inside the app folder is removed from `PATH`, `LD_LIBRARY_PATH`,
  `DYLD_LIBRARY_PATH` and `QML2_IMPORT_PATH`, a variable left empty with it (Nuitka's Qt
  support sets `QML2_IMPORT_PATH` to the folder on every OS and puts it first on `PATH` on
  Windows; Nuitka restores everything else it changes while starting before the app runs). On
  Windows the DLL directory the executable sets while starting (`SetDllDirectoryW("")`), which
  child processes inherit, is reset while the process is created and then set back. Run from
  source, engines inherit the environment unchanged.
- **Linux**: `build.py` also copies `packaging/linux/install.sh`, `uninstall.sh` and the icon
  (as `chess-trainer.png`) into the app folder. `install.sh` installs for the current user
  without root: it copies the folder to `~/.local/opt/chess-trainer/`, replacing an earlier
  install (and removing one made under the old name, `chess-puzzle-trainer`, with its desktop
  entry), and writes `chess-trainer.desktop` to `$XDG_DATA_HOME/applications` (default
  `~/.local/share/applications`). The app sets its desktop file name to `chess-trainer` so the
  desktop matches its windows to that entry, and its window icon at run time. `uninstall.sh`
  removes the install folder and the entry, and never the data or settings directories
  (§4.1). Nuitka bundles no system libraries (X11, Wayland, GTK, OpenGL, fontconfig): the
  build uses the system's, so Qt's GTK platform theme follows the desktop's GTK. Needs
  patchelf (the `build` extra) and a C compiler.
- **Windows** (unverified): the `.ico` icon, made from `resources/icons/app.png` with Pillow
  within the Windows margin of §4.1;
  version information (product name, version, the copyright of §9.3); and a manifest with a UTF-8 active code page
  (Windows 10 1903 or later), so that Fathom, which opens the Syzygy tables with the ANSI file
  API, finds a folder whose path has non-ASCII characters. Nuitka and the native module need
  the Visual Studio 2022 Build Tools, 17.5 or later (C11 atomics for Fathom).
- **macOS** (unverified): the bundle has the id `org.chesstrainer.ChessTrainer`, the version
  `__version__` without its pre-release stage (§18.1; Windows' version information likewise), the `.icns` icon made with Pillow, and the Info.plist keys
  `CFBundleDisplayName`, `CFBundleShortVersionString`, `CFBundleVersion`,
  `NSHighResolutionCapable`, `LSApplicationCategoryType` (`public.app-category.board-games`),
  `NSRequiresAquaSystemAppearance: false` (dark mode, §8) and `NSHumanReadableCopyright`
  (§9.3); `build.py` adds the last two after Nuitka and signs the bundle again ad hoc, as Nuitka did. Needs the Xcode Command Line Tools.
- **wpset** (`build.py wpset`): the `wpset` CLI (§10) as one console executable,
  `dist/wpset/wpset` (`wpset.exe`), with the native module and without Qt and miniaudio;
  `LICENSE`, `THIRD_PARTY_NOTICES.md` and `licenses/` (the same texts and exception, Fathom's licence and
  its libraries' licence files) are next to it. It bundles no resources. Each run
  unpacks it into a temporary folder that it deletes on exit.
- Build-only dependencies are the `build` extra: `nuitka`, `patchelf` (Linux) and `pillow`
  (also a runtime dependency).
- **Native module.** The package includes a compiled extension module,
  `chess_trainer._chesscore`, built from the Rust workspace in `rust/` (crates `chesscore`
  and `chesscore-py`, PyO3 bindings). hatchling stays the build backend: its build hook
  (`hatch_build.py`) runs maturin (both pinned in `[build-system] requires`) with
  `--locked`, so the crates are exactly those in `rust/Cargo.lock`. A wheel carries the
  module with a `cp314-cp314-<platform>` tag; an editable install puts it into
  `src/chess_trainer/`. `__version__` stays the only version; the Cargo workspace's is
  `0.0.0` and unused. Building needs rustup (the toolchain `rust-toolchain.toml` pins) and a
  C compiler; a missing `cargo` fails the build with one line naming rustup. The release
  profile strips the module's debug information (`strip = "debuginfo"`): a panic's message
  still names its source file and line, and backtraces keep the function names.
  The Rust standard library and every crate linked into the module are credited in the About
  dialog (§8) and `THIRD_PARTY_NOTICES.md`; proc-macro and build-only crates, which run only
  while compiling, are not. Every crate the build uses, linked or not, must be under a
  licence that `rust/deny.toml` allows (checked by `cargo deny`). The module also links C
  code vendored unchanged at a pinned commit under `rust/core/vendor/` (Fathom, MIT, the
  Syzygy prober), compiled by `rust/core/build.rs` with the build-only crate `cc`; it is
  credited the same way, with its commit, and its folder's `VENDORED.md` lists the files.
- Builds install pinned versions: `pyproject.toml` keeps ranges (what the app supports, used
  by development installs), and `packaging/requirements-build.txt` pins every package of the
  runtime and the `build` extra, transitive ones included, with platform markers, so one file
  serves all three OSes and every build of a commit ships the same libraries. It is generated
  by `uv pip compile --universal` (the command is in its header) and installed with
  `pip install -e ".[build]" -c packaging/requirements-build.txt`. Dependencies change only by
  regenerating it. A test checks that `about.LIBRARIES` names exactly the pinned runtime
  packages the build bundles (the rest, such as the build tools, are listed in the test with
  the reason), and that `THIRD_PARTY_NOTICES.md` lists the same libraries.

---

## 12. Rated endgames

Rated endgames train real endgame positions, mined from the Lichess game database, against a
human-like opponent (Maia-3) while Stockfish judges every move; the user's endgame rating
(Glicko-2) chooses what comes next. Why it is built this way, and the measurements behind its
numbers: `docs/endgames/DESIGN.md`, which "DESIGN §n" means in this section and in the code
that implements it (the spike it rests on is `docs/endgames/spike.md`). This section fixes the
engines (§12.5), the position pool and its build (§12.6, §12.7), the opponent and chance
(§12.8), judging (§12.9), an attempt (§12.10), the rating (§12.11), selection (§12.12), the
optional tablebases (§12.2–§12.4, §12.13) and the pages (§12.14–§12.16).

*Status*: implemented by the work packages of DESIGN §19; the themed trainer this section
replaced (tablebase-generated drills per rating band) is gone (WP 4). Until the full pool is
built (WP 3b) the page reports the missing `pool.wpend` as a pool that does not read (§12.14).

### 12.1 Decisions

1. **One trainer, no themes.** One "Rated endgames" card replaces every themed card and band. A
   themed selection may come later; it is out of scope.
2. **Positions are real and pregenerated.** A bundled pool (`resources/endgames/pool.wpend`,
   §12.6) of ~100k positions from Lichess games (CC0-1.0), any number of pieces, each with a
   target (win or draw), the user's colour and a rating, built by a checked-in deterministic
   script (§12.7). The app never generates or rates positions.
3. **Engines are required for this page only.** Maia-3 (the opponent, and the user's chance) and
   Stockfish (the judge) are installed by the user, never bundled (§12.5); without them the page
   shows how to set them up and the rest of the app is unaffected. Syzygy tablebases are
   optional: with them, positions of at most 5 pieces are judged exactly.
4. **The opponent is a fixed-strength human model**: Maia-3 5M at Elo 2400 for every user,
   sampling its policy, never giving away its result (§12.8).
5. **Difficulty is adaptive**: positions are rated where the user has a 50% chance; the user's
   Glicko-2 rating, derived from the attempts, selects positions at the rating plus the mode's
   offset (§12.11, §12.12). No Woodpecker cycles, no quota.
6. **Every attempt is an event** (`endgame_attempts`, §5.3, §5.4): the rating and the statistics
   are derived from them, never stored.
7. **Network**: none, except the optional, user-started tablebase download (§12.13). The engines
   never touch the network (§12.5).

### 12.2 Dev-only table fetching

`scripts/fetch_tablebases.py` downloads the full 3-4-5 piece WDL+DTZ set (290
files, about 1 GB), or the named tables / files, into `data/syzygy/`
(gitignored), the *dev cache*. It resumes interrupted downloads (`*.part`) and
verifies every file against the committed manifest `scripts/tablebases.sha256`
(`sha256sum` format). The first full fetch creates the manifest; later full
fetches add entries only for files it does not list, and a mismatch deletes
the file and fails. It is dev-only; the app's own download (§12.13) is separate
code in `tablebase/store.py`.

Source: `https://tablebase.lichess.ovh/tables/standard/`, directories
`3-4-5-wdl/` (`*.rtbw`) and `3-4-5-dtz/` (`*.rtbz`). (There is no combined
`3-4-5/` directory.) The server's `3-4-5-dtz-nr/` set is not used.

### 12.3 Tablebase service

`chess_trainer.tablebase.TablebaseService(directory)` (Qt-free) reads the tables in
`directory`: the app passes the Syzygy folder (§12.5), scripts and tests pass the dev cache. A
table counts as available when both its `.rtbw` and `.rtbz` file exist. Files are opened
lazily.

- `supports(board)` is true iff the board is valid, has no castling rights and
  every table it may need is available. "Needed" is the position's own table
  plus every table reachable by captures (of anything but a king) and promotions,
  KvK aside. A table is named by its material, each side `K Q R B N P` in that
  order, the side with more pieces first and, between equal counts, the side with
  the stronger pieces (Q > R > B > N > P): `KRPvKR`, `KBvKN`. Positions with
  insufficient material need no table.
- `result(board)`: `Result.WIN` / `DRAW` / `LOSS` for the side to move, §12.4.
- `probe_wdl(board)`, `probe_dtz(board)`: the raw Syzygy values for the side to
  move, blind to the halfmove clock. WDL: -2 loss, -1 blessed loss (a loss the
  50-move rule saves), 0 draw, 1 cursed win (a win it spoils), 2 win. DTZ: the
  plies to the next capture or pawn move with best play, positive when winning
  (1 to 100 for a win, above 100 for a cursed win), negative when losing (-1 to
  -100, below -100 for a blessed loss), 0 for a draw. Checkmate is WDL -2 / DTZ 0,
  stalemate and insufficient material are 0 / 0.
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
  win exactly on the 50-move boundary (a DTZ value can be one ply short of the
  true distance).
- Checkmate (loss for the mated side, a mating move is a win with `dtz` 1),
  stalemate, insufficient material and en passant (the probes take en passant
  captures into account, including their effect on DTZ) are handled exactly.
- A position the service cannot judge yields a typed `Unsupported(reason,
  detail)` (`INVALID_POSITION`, `CASTLING_RIGHTS`, `MISSING_TABLES`) from every
  method; `MissingTableError` never reaches callers. The judge (§12.9) then uses Stockfish.

The probes run in Fathom (MIT, vendored C compiled into the native module, §11), which does
not check what it reads from a table file, so a damaged file could crash the app. Before
anything is probed, every table the probe may read (the position's own and every table
reachable by captures and promotions) is therefore checked against the tablebase manifest
(§12.13): both files listed, with that size and SHA-256. A file is hashed the first time a
probe needs it, once per run (again if its size or modification time changes). A table
that does not match, or is not in the manifest (tables of more than 5 pieces), is
`MISSING_TABLES` for those probes, with the table names as detail, and the prober never opens
it; `supports()` and `tables` still go by file names only. A folder whose path contains the
path-list separator (`:`, or `;` on Windows) holds no tables for the prober, so its probes are
`MISSING_TABLES` too (Stockfish's `SyzygyPath` cannot use such a folder either).

Thread safety: the prober keeps one index of the tables for the whole process, and every
probe holds one process-wide lock in the native module (the GIL released while waiting and
probing), so probes from several threads and services run one at a time. The index is
rebuilt, only between probes, when a service on another folder probes, or one created since
the last rebuild (a download may have added files); it is freed when the last service
closes. Each public method reads a private copy of the board it is given, and the record of
checked tables is behind a lock, so one instance may be shared between threads.

### 12.4 Tablebase results and the 50-move rule

Syzygy values assume the halfmove clock is 0. The service turns a raw DTZ `d`
at halfmove clock `c` into a result for the side to move:

- `0 < d <= 100` and `c + d <= 100`: **WIN**;
- `-100 <= d < 0` and `c - d <= 100`: **LOSS**;
- anything else (`d = 0`, cursed wins and blessed losses with `|d| > 100`, and
  wins or losses that the clock pushes past 100 plies): **DRAW**.

Checkmate is a loss for the mated side whatever the clock, stalemate and
dead positions are draws. Because the clock is part of the judgement, the same move can keep
a win at clock 0 and lose it at clock 90. Pool positions start with clock 0 (§3.5); the clock
then counts the attempt's moves.

### 12.5 Engines

Neither engine is bundled; their paths are settings of this computer (`engines`, §9.1), edited
on the settings dialog's Engines tab (§8). The Qt-free code is `chess_trainer.engines`
(DESIGN §5.4): Protocols for the opponent (`MaiaEngine`, started by a `MaiaLauncher` with a
seed) and the judge (`Judge`), value types, and `EngineProblem` (kinds `NOT_FOUND`,
`NOT_EXECUTABLE`, `NOT_UCI`, `MISSING_OPTION`, `MODEL_NOT_CACHED`, `WRONG_MODEL`, `CRASHED`,
`TIMEOUT`, each with a detail): every engine failure is such a value, never an exception
reaching the UI. Tests use fakes (`tests/engines/fakes.py`) and never start a real engine.

**Maia-3** (`github.com/CSSLab/maia3`, AGPL-3.0; the user installs it, its torch dependency
and its 5M checkpoint). `engines.maia_path` names the user's `maia3-uci` executable (`null`:
`maia3-uci` on `PATH`). The app always starts it itself as

```
<maia_path> --model 5m --revision b6559de2398d7140b985f28fd2c19fb5e47ddabe
            --local-files-only --device cpu --seed <seed>
```

with `OMP_NUM_THREADS` = max(1, logical CPUs − `engines.judge_threads`), so the model is the
pinned one whatever the user's defaults, and the process never downloads. It is *valid* when,
within 30 s, it answers `uci` with the spin options `SelfElo` and `OppoElo` (ranges covering
0–3000) and `MultiPV` (maximum ≥ 10) and the option `Temperature`, then `readyok`; and the
checkpoint its stderr names (`loading Maia3 checkpoint <path>`) has the SHA-256
`ba14208b2992d85502f5fb501934abf6aaaeb355e9f3fdf90e326911f562524f` (`maia3-5m.pt`; hashed once
per path and modification time in a run). Another hash is `WRONG_MODEL`; a checkpoint missing
from the Hugging Face cache (the process exits with a `--local-files-only` error) is
`MODEL_NOT_CACHED`; when no such stderr line appears the hash cannot be checked, which is logged
and accepted (the flags pin the file). Every attempt runs in a process started with its seed
(§12.8); the session keeps a spare process with the next attempt's seed warm. The UCI options
per attempt: `Temperature` `1.0`, `MultiPV` `10`, `SelfElo` 2400, `OppoElo` the attempt's user
rating.

The Engines tab shows the install steps, with a copy button: clone the repository; create a
virtual environment; on Linux install torch from `https://download.pytorch.org/whl/cpu` first
(the default wheel is a multi-GB CUDA build; macOS and Windows wheels are CPU builds); install
the clone; run `maia3-cache --model 5m --revision b6559de2398d7140b985f28fd2c19fb5e47ddabe`;
point the app at the environment's `maia3-uci` (`Scripts\maia3-uci.exe` on Windows).

**Stockfish** (the *judge*): `engines.stockfish_path` (`null`: `stockfish` on `PATH`), the same
engine player evaluation (§13.10) and the analysis board (§15.4) use. *Valid* when it answers
`uci` and `readyok` within 10 s. For rated endgames one process per session, with `Threads` =
`engines.judge_threads`, `Hash` = `engines.judge_hash_mb`, `SyzygyPath` = the Syzygy folder when
it holds tables, and every check limited to `engines.judge_nodes` nodes. The Engines tab shows
its `id name`, and when its `compiler` output does not list AVX2 a note that a build with AVX2
makes rated endgames faster.

**Syzygy** (optional): the folder is `engines.syzygy_path`, or (`null`) the download folder
`user_data_dir/tablebases/` (§4.1, §12.13). The tablebase service (§12.3) reads it.

### 12.6 The position pool

`resources/endgames/pool.wpend`: the §3.1 container (one checksummed zstd frame, level 19)
around this payload, read with the §3.2 primitives. Readers reject files above 16 MiB, any
failed check and trailing bytes; the bundled pool failing to read makes the page show "Rated
endgames are unavailable" (§12.14). Loading checks every record's framing and fields (piece
codes, state byte, task, band, game id, order and uniqueness); a record's position is fully
checked (§3.5 validity, no castling rights, not game over) when it is served, so a 100k-record
pool loads without decoding every board (`chess_trainer.endgames.pool`); a record failing then
is a reported problem and is never served.

```
payload  := "WPEG" version_major u8 (2) version_minor u8 (0)
            metadata  (varint n, then n × (str key, str value); keys unique, sorted by UTF-8 bytes)
            band_floor varint  band_width varint (≥ 1)  band_count varint (1..64)
            band_size × band_count  (varint each)
            record × Σ band_size
record   := varint length, then: position (§3.5)  task u8  rating varint
            game 6 bytes  ply varint  extension (ignored)
```

- `task`: bit 0 the target (0 win, 1 draw), bit 1 the user's colour (0 White, 1 Black); other
  bits 0. The builder writes the side to move as the user's colour; a reader accepts either (the
  opponent then moves first).
- `rating`: the position's stored rating (§12.7); band *k* holds the records with `band_floor +
  k × band_width ≤ rating < band_floor + (k + 1) × band_width`, `band_size[k]` of them, and the
  records are sorted ascending by (rating, position id), so a band is a contiguous slice.
- `game`: the Lichess game id, 8 characters of `0-9A-Za-z` read as a base-62 number (digit
  values in that order), stored as 48-bit little-endian; `ply`: the plies played before the
  position in that game.
- Positions are valid (§3.5), have **no castling rights**, are not game over, and are unique by
  position id.
- Metadata keys: `license` (`CC0-1.0`), `source`, `created`, `maia.model` (`5m`),
  `maia.revision`, `maia.sha256`, `opponent_elo` (`2400`), `stockfish` (its `id name`),
  `offsets` (§12.7, compact JSON), `inputs` (the months used).
- A **version-1** `.wpend` (the themed trainer's) is rejected by version-2 readers.

**Position id** = the first 16 bytes of SHA-256 of the ASCII bytes `WPEG-id`, the encoded
position (§3.5) and the task byte. It identifies a position across rebuilds (never the file
index); events store it (§5.4).

**Orientation**, applied when a position is served: 0–3, bit 0 a horizontal file flip, bit 1 a
colour swap (every square mirrored onto the same file of the opposite rank, rank 1 ↔ rank 8,
every piece changing colour, the side to move swapped, castling rights and the en passant square
mirrored with their squares, so the user's colour swaps too). Both keep the target result.

**Test vectors** (covered by `tests/endgame/test_pool.py`): the position
`8/8/8/4k3/8/8/4P3/4K3 w - - 0 1` encodes (§3.5) as `10 10 00 00 10 00 00 00 16 0e 00`; with
task 0 (win, White) its position id is `789f8da14dd13dd6f8a0b93bc82fff02`, and the same squares
with Black to move and task 3 (draw, Black) give `41183c7a2f01ab9b1871cec069fd9973`. Game id
`Q8ku5wgM` packs to `c2 4a 03 3d ba 53` (`zzzzzzzz`, 62⁸ − 1, to `ff 00 6f 44 94 c6`). A pool of
that one record (rating 1234, game `Q8ku5wgM`, ply 40) with the single metadata pair `license` =
`CC0-1.0` and bands 600 / 100 / 20 has the 69-byte payload

```
57 50 45 47 02 00 01 07 6c 69 63 65 6e 73 65 07 43 43 30 2d 31 2e 30 d8 04 64 14
00 00 00 00 00 00 01 00 00 00 00 00 00 00 00 00 00 00 00 00
15 10 10 00 00 10 00 00 00 16 0e 00 00 d2 09 c2 4a 03 3d ba 53 28
```

### 12.7 Building the pool

**Build time only**: `scripts/build_endgame_pool.py` with `scripts/endgame_pool/` (DESIGN §4.4);
the only shipped code is the reader, `endgames/pool.py`.

1. **Inputs** (`scripts/endgame_pool/inputs.json`): Lichess monthly game files
   (`lichess_db_standard_rated_YYYY-MM.pgn.zst`, CC0-1.0) by name and SHA-256, each optionally
   cut to a byte prefix with its own SHA-256; read from a local folder or streamed, and verified.
2. **Games**: `Event` beginning with "Rated"; `TimeControl` base + 40 × increment ≥ 180 s
   (correspondence excluded); both Elos 600–2800; `Result` not `*`; `Termination` `Normal` or
   `Time forfeit`.
3. **Entry points**: once the game is in the endgame (at most 6 queens, rooks, bishops and
   knights on the board in all), each capture yields at most one: the first position after it
   whose side to move is not in check and whose next move in the game is not a capture, with at
   least 30 s on the mover's clock and no castling rights (a quiet position failing either is
   skipped, not replaced by a later one). At most 2 per game: those with the smallest *pick
   key*, the SHA-256 of the ASCII text `pick:<game id>:<ply>` (the game id from `Site`,
   `https://lichess.org/<id>` or `https://lichess.org/game/<id>`). Each kept entry's *sampling
   key*, the SHA-256 of `<game id>:<ply>`, orders the sampling and the engine work; the two keys
   are independent, so a game with many entry points is not early in that order more often.
4. **Labels**: Stockfish at 50,000 nodes, 1 thread, with Syzygy, a new game (cleared hash) per
   position, on the position with clocks reset as the pool serves it, from the side to move:
   *win* at ≥ +200 cp or a mate for it, *draw* at |cp| ≤ 50, otherwise dropped. Target = the label;
   the user plays the side to move.
5. **Rating**: r50 = the Elo R at which Maia-3 5M's value head (the pinned checkpoint) gives the
   target result 50% for the user at SelfElo R, OppoElo 2400, user to move (in-process: a
   200-Elo grid over 0–3000, then bisection inside the crossing's bracket to ≤ 10 Elo and linear
   interpolation there, rounded). Dropped: r50 ≥ 2600, a curve crossing 0.5 more than once on
   the grid (or only downwards; ≥ 0.5 already at 0 or still < 0.5 at 3000 is dropped too), and a
   stored rating below 600 or from 2600. **Stored rating** = r50 + the offset of its target and
   the 100-Elo band of its raw r50 (`scripts/endgame_pool/offsets.json`, a target's default
   where a band has no value; starting values +50 win, +100 draw),
   fitted by `scripts/fit_endgame_offsets.py`, which simulates the attempt rules of this section
   with Maia-5M as the user (sampling at SelfElo R, OppoElo 2400; the judge at 50,000 nodes) and
   solves for the shift that makes success 50% at R = the rating (~1,200 attempts per target and
   band), on the candidates of step 7 or on those the engine work has collected so far. Two
   rules then apply: a **flat** cell (success rises by less than 3 standard errors from its
   lowest to its highest tested shift, √(p₁(1−p₁)/n + p₂(1−p₂)/n) with n attempts per shift;
   a fall counts as flat) keeps its target's default offset, and every offset is **capped** at
   ±200. The fit's report lists the cells that fell back or were capped, with their raw values.
   Last, each target's offsets over the raw bands 500–2500 are **smoothed**: a band's offset is
   the rounded mean of its own and up to 2 neighbouring bands' on each side (fewer at the ends),
   and every one of those bands is written to `offsets.json`.
6. **Selection**: bands of 100 from 600 to 2600 (`band_floor` 600, `band_width` 100, 20 bands),
   at most 5,000 positions per band (the lowest sampling keys), duplicates by position id
   removed first (the first by month, then game id, then ply). Sampling and the engine work
   follow the sampling key, so a rerun picks the same positions.
7. **Intermediate**: every rated candidate that lands in a band (up to 1.2 × each band's quota,
   with the offsets of the engine run; a band that had more when the cap was lowered keeps them)
   is written with its engine outputs (label score, raw r50,
   crossings) to the committed `scripts/endgame_pool/candidates.jsonl.zst`, after a header line
   with the engines' identities, the inputs, the date (the pool's `created`) and the funnel
   counts. `--check` redoes step 6 and the writing from it and the offsets, without engines or
   game files, and compares the decompressed payload with the committed pool;
   `tests/test_content_sync.py` runs it. A markdown report (positions per band and target, drops
   by reason, time) goes to stdout. The same script builds the **test pool**
   (`--profile small`: `tests/data/endgame_pool/`, an 8 MiB prefix of one month, 25 positions per
   band) that the endgame tests use.

### 12.8 The opponent and the chance

- **Opponent**: Maia-3 5M (§12.5) at SelfElo **2400** and OppoElo = the attempt's *user
  rating* (§12.11, §12.12), `Temperature` 1: each `go` samples a move from its policy (its
  `bestmove`), and returns 10 candidate lines.
- **Veto**: the judge (§12.9) checks the position after the sampled move. From the previous
  check, the opponent is *winning* if the user's score is ≤ −200 cp or a mate or tablebase loss
  for the user, *losing* if it is ≥ +200 cp or a mate or tablebase win for the user, else
  *holding*. A move is vetoed when, for a holding opponent, the user's score after it is
  ≥ +150 cp or a mate or tablebase win for the user; for a winning one, > −100 cp or a tablebase
  draw or win for the user. A losing opponent is never vetoed. A vetoed move is replaced by
  another `go` on the same position; after 8 vetoes, by the first candidate line (in their
  order) whose check is not vetoed, and if there is none, the judge's best move.
- **Seed**: each attempt's Maia process starts with the attempt's seed (§12.5), recorded in its
  event; a retry (§12.10) starts one with the same seed, so the same user moves meet the same
  replies (except where Stockfish's multi-threaded search varies near a veto threshold).
- **Chance**: after an opponent move, the user's chance is read from that `go`'s candidate line
  of the move played (the position after it, user to move, at SelfElo = user rating, OppoElo =
  2400, from the opponent's side): the line's *loss* permille for a win target, *draw + loss*
  for a draw target. When the move played has no line (the fallback above), the chance of the
  previous turn stands. Before the user's first move there is no chance ("—").

### 12.9 Judging moves

The judge checks a position with the tablebase service (§12.3) when it has at most 5 pieces, no
castling rights and the tables are available, else with Stockfish (§12.5). A check gives the
score for the user — centipawns; a mate as ±(100,000 − its distance in plies); a tablebase win,
draw or loss as +100,000, 0 or −100,000 — and the best move (Stockfish's, or the
result-preserving move with the smallest `dtz`).

Every user move is judged on the check *before* it (of the start position, or of the
opponent's move) and a check *after* it:

- **Line**: +100 cp for a win target, −300 cp for a draw target (only a move into a clear loss
  fails a defender).
- A move is a **mistake** when its *after* score is below the line and either the *before*
  score was not, or (the previous estimate having been optimistic) *after* is more than 100 cp
  below *before*. With tablebase checks on both sides, exactly: a win target's mistake is a move
  that loses the win (§12.4), a draw target's one that loses.
- **Rules of the game**: the attempt's game ends at checkmate, stalemate, insufficient
  material, threefold repetition and when the halfmove clock reaches 100 (the app applies the
  repetition and 50-move rules itself, without a claim, because Maia does not see them). A draw
  is the target result of a draw target and a failure (`drawn`) of a win target; a win reaches
  either target; a loss (the user mated) is a failure, recorded as `mistake`.

### 12.10 An attempt

The Qt-free state machine `endgames/attempt.py` follows one attempt; the engine calls of a turn
are `endgames/turn.py`, run on a worker thread (§12.15).

- **Completion**, the first of: the chance (§12.8) at a user turn ≥ the threshold
  (`endgames.threshold`, default 85%); for a win target, a check after a user move showing a
  mate or a tablebase win for the user; for a draw target, the user's 10th move without a
  mistake (`held`); the game ending with the target result.
- **Decision** of the outcome — and the attempt's event (§5.4), written then — at the first of:
  the user presses **Next** (offered from completion on, also if the chance falls again, except
  while a move played after completion is being judged): success; the game ends (§12.9): success iff the target result, after completion or not;
  a mistake, a hint or the stall rule: failure. Leaving the session (back, another page,
  closing the window) before completion records nothing; leaving after completion records the
  success.
- **Hints**: level 1 highlights the piece of the best move of the *before* check, level 2 also
  draws the move as an arrow. Before the decision, the first hint fails the attempt (`hint`).
- **Stall rule** (win targets, before completion): a user move *makes progress* when the chance
  after the reply exceeds the best chance of the attempt by more than 2 points, when it is a
  capture or a pawn move, or when the check after it shows a shorter mate for the user than any
  before (a mate shown completes the attempt, so in practice this kind never applies). After 8
  user moves in a row without progress the panel warns; after 16 the attempt fails (`stall`).
- **After a failure** play goes on, unrated: the user may take back (their last move and the
  reply before it, repeatedly) and play on against the same opponent; nothing more is recorded.
  Next moves on to a new position.
- **Retry this position**, always offered: the same position, orientation and seed from the
  start, in mode `retry`, never rated. Its outcome is recorded like any attempt's.
- **Reasons**: a success is `chance`, `mate`, `held` (how completion was first reached) or
  `game_end` (the game ended with the target result before completion); a failure is `mistake`,
  `hint`, `stall` or `drawn`.
- Recorded: the position id, its target, orientation, seed, mode, the rated flag, outcome and
  reason, the position's rating, the user rating played at, the user's moves made and the time
  from the position's first display to the decision, and the threshold (§5.4).

### 12.11 The rating

The user's endgame rating is Glicko-2 over the attempts with `rated = 1`, in log order (§5.2,
§16.1), computed by `endgames/rating.py` and never stored:

- start at rating 1000, deviation (RD) 350, volatility 0.06; system constant τ = 0.5;
- each rated attempt is one rating period with one result: against the attempt's
  `position_rating` with an RD of 100, scoring 1 for a success and 0 for a failure;
- before each one, φ² grows by σ² × the days (from `ts_ms`, clamped at 0) since the previous
  rated attempt; RD stays within 45–350;
- shown as a whole number, marked *provisional* (`1000?`) while RD > 110.

The *user rating* of an attempt — the opponent's `OppoElo`, the chance's SelfElo and the
selection's base — is the rating rounded and clamped to 600–2600 in the rated modes, the chosen
rating in practice (§12.12), and the original attempt's in a retry.

### 12.12 Selection

`endgames/picker.py` chooses the next position (pure: pool, attempt rows, random source):

- **Modes**: *Normal*, *Hard* and *Harder* are rated and aim at the user rating plus 0, 150
  and 300; *Practice* aims at a rating the user chooses (600–2600, steps of 25) and is not
  rated. The target rating is clamped to the pool's ratings.
- **Window**: positions whose rating is within 50 of the target, widened by 50 at a time until
  one is eligible (that is, while it is empty: the last kind below is always eligible).
- **Eligible**, in this order of preference: a position never served; one served once, at least
  30 local days and 200 attempts ago (served again in an orientation not used before); failing
  both, the window's least recently served position. *Served* means it has an attempt row
  (retries do not count again as a serving, but the days and attempts count from the position's
  latest row, a retry's included).
- Among the eligible positions of the first kind present, one is chosen uniformly, then a
  uniform orientation (among those unused, for a position served before, while any is left) and
  a 32-bit seed.

### 12.13 Tablebase download

**Required by the endgame page** (§12.14). The Engines tab (§8) offers the download of the full
3-4-5 piece set into
`user_data_dir/tablebases/`, the folder used while `engines.syzygy_path` is `null`.
`resources/tablebases/manifest.json` (`{"schema_version": 1, "tables": [{"file", "size",
"sha256"}, ...]}`, sorted by file name) lists the 290 files of `scripts/tablebases.sha256` with
their sizes (about 1 GB), written by `scripts/build_tablebase_manifest.py` (`--check` compares).
The files are standard Syzygy tables, named by their material as in §12.3 (`KRPvKR.rtbw`,
`.rtbz`). Their
licence is not verified (the Syzygy generator is GPL-2.0 and the probing code unrestricted, but
no licence for the table data was found); the app does not redistribute them: the user downloads
them from the Lichess tablebase server, which `THIRD_PARTY_NOTICES.md` credits.

`TablebaseStore(directory)` (`tablebase/manifest.py`, `tablebase/store.py`; Qt-free) knows the
manifest; a file counts as present when it exists with the manifest's size. `download()` fetches
the missing files one at a time from `https://tablebase.lichess.ovh/tables/standard/`
(`3-4-5-wdl/` for `.rtbw`, `3-4-5-dtz/` for `.rtbz`), into `name.part`, resuming a `.part` file
with a `Range` request (restarting if the server ignores it), hashing as it goes. A file is
renamed to its final name only when its size and SHA-256 match the manifest; otherwise the
partial file is deleted. It reports `Progress` (bytes in place, total, current file) and stops at
the next chunk when its cancel event is set, keeping the `.part` file. Free disk space is checked
first (the missing bytes plus 64 MiB): `NotEnoughSpace`. Any network or HTTP failure is a
`DownloadError` naming the file; calling `download()` again resumes. Only `tablebase/store.py`
imports network modules (a test enforces it, and that only the Engines tab, `ui/settings_engines.py`, reaches it).

The Engines tab's Syzygy section shows the folder, how many tables it holds (and the largest
piece count), and while the download folder is in use and incomplete "Download (N MB)"; during
the download a progress bar, "N MB of M MB", "File i of n: name" and Cancel (keeping what was
fetched); a failure shows the reason (or the free-space shortfall) and "Try again". The download
runs in a worker thread; closing the window cancels it without waiting out a timeout. Downloaded
files are verified as they arrive. Whatever folder is in use, the tablebase service also checks
each table against this manifest, size and SHA-256, the first time a probe needs it in a run
(§12.3): a damaged or unknown table is `MISSING_TABLES` for those probes, and the judge falls
back to Stockfish.

### 12.14 The endgame page

The page (`ui/endgame_view.py`) is a scrolling, centred column of sections (as wide as the home
screen's), one below the other: the downloads notice (below), **Rated endgames** and **Pure
Endgames**.

**Downloads.** Endgame training needs three downloads on this computer: **Stockfish** and
**Maia-3** (valid as in §12.5) and the full 3-4-5 **Syzygy** set (all files of the tablebase
manifest, §12.13, with the manifest's sizes, in the Syzygy folder of §12.5). Until all three are
in place every play button on the page is disabled (rated and pure; a pure card's tooltip says
"Needs the downloads listed at the top of the page") and a notice leads the page: "Endgame
training needs three downloads (*n* of 3 ready)", then one row each, a mark (✓ in place, ✗
missing, … being checked), the name and its state: "Stockfish 19 found" (its `id name`),
"Found" (Maia-3), the engine's problem in words (the `EngineProblem`), or for the tables "*p* of
290 files" / "All 290 files". While an engine is checked the headline reads "Checking the
downloads endgame training needs…" and its row "Checking…". With a download missing the notice
also offers **Set up engines…**, which opens the settings dialog's Engines tab. How the user
gets the downloads is left to that tab.

The engines are checked in a worker thread once per run, again after the engine settings change
and, while one is missing, whenever the page is shown or the app becomes active (it may have been
installed meanwhile); the tables are counted on the UI thread (one `stat` per file) whenever the
page is shown, the app becomes active, the settings change or a download in the Engines tab ends
(the settings dialog is not modal, so
the page may be showing behind it), so a finished download counts at once. Rated endgames also need the
position pool: a pool that does not read shows, in the same notice, "Rated endgames are
unavailable", the reason and a request to reinstall the app, disables the rated play buttons and
the mode selector, and is logged; Pure Endgames do not need it. The notice is hidden when
nothing is missing.

The first section is **Rated endgames**. Its title has **Statistics**
(§12.16) beside it, and below it is one card with two rows, laid out and styled as the home
screen's Rated puzzles card (§17.6; the shared `ui/rated_card.py`), except that the first row
is twice as tall as its content needs:

- **Endgame rating** ("Real endgames against a human-like opponent"): the user's rating (§12.11; provisional marked) with its RD as a tooltip; once there is a
  rated-endgame streak (§5.5; best at least 1), "Streak *n* · best *b*" or "Streak *n* · new
  best!" under the caption (muted, with a tooltip saying practice and retries do not count), as
  on the Rated puzzles card (§17.6); a compact
  Normal / Hard / Harder segmented selector (Normal first; kept for the run of the app; each
  mode's tooltip names its offset) and a round play button, which opens the session (§12.15) in
  that mode;
- **Practice at a fixed rating**: a spin box (600–2600, steps of 25; it follows the user rating,
  rounded to the steps, until the user changes it in that run) and a round play button, which
  opens a practice session at that rating.

Statistics is always available.

Below it is **Pure Endgames** (`ui/pure_endgames_section.py`): the title, "The basic endgames
every player needs, easiest first, against a perfect defender. Nothing is recorded.", and one
card per card of the bundled positions (§12.17), **easiest first**, two to a row (one when the
page is too narrow for two), each styled as the set table. Every card has the same fixed size
(330 pixels wide) and the same fixed slots, so nothing in it moves or resizes with the window:

- left, a 104-pixel thumbnail of the card's textbook position (the first diagram of its How to
  play window, §12.19, in the user's board colours and pieces, painted again when they change);
- right, its name in a two-line slot (K+Q v K is "Queen vs King", K+Q v K+R "Queen vs Rook",
  K+R+P v K+R "Lucena position" / "Philidor position" / "Vancura defence"), what to do in a
  two-line slot ("Checkmate with king and queen"), and on the bottom line its **difficulty** as
  five pips, the first *d* filled (green for 1–2, amber for 3, red for 4–5; tooltip "Difficulty
  *d* of 5"), the badge slot below them, and at the right a round play button, which opens the
  card (§12.19).

The levels, after the usual coaching progression (the learn-by rating is not shown; it places
the badges below):

| Difficulty | Learn by | Cards |
|---|---|---|
| 1 | 800 | Two Rooks vs King, Queen and Rook vs King |
| 1 | 900 | Queen vs King |
| 2 | 1000 | Rook vs King |
| 2 | 1100 | Pawn vs King: win, Pawn vs King: defend |
| 3 | 1300 | Queen vs Pawn |
| 3 | 1400 | Rook vs Pawn |
| 3 | 1500 | Lucena position, Philidor position |
| 4 | 1700 | Two Bishops vs King |
| 5 | 2000 | Bishop and Knight vs King, Vancura defence |
| 5 | 2200 | Queen vs Rook |

Cards go by difficulty, then learn-by rating, then the file's order. From the user's endgame
rating (§12.11, as shown, provisional included) a card is badged in the badge slot (one fixed size for either text): **Should
know** (outlined) when its learn-by rating is at most the user's, **Next to learn** (green)
when it is at most 300 above; others have no badge. The badges follow the rating whenever the
page reads it again. A positions file that does not read shows "Pure
Endgames are unavailable (reason). Please reinstall the app." in place of the cards, and is
logged.

### 12.15 The session view

`ui/endgame_session_view.py` plays one position after another in the chosen mode;
`MainWindow.open_endgame_session(mode, rating=None)` opens it, and its back button returns to
the endgame page. The board is the puzzle view's `ChessBoardWidget`, oriented for the user's side
(after the orientation, §12.6); appearance settings, premoves and the user's arrows and
highlights apply as there; the sidebar collapses as in the solving view.

**Panel**: back; the mode ("Rated · Normal", "Practice · 1600", "Retry"); in a rated session
(Normal, Hard, Harder) the rated-endgame streak (§5.5) under it, as on the card but shown from
the first position on ("Streak 0 · best 0"), read when the session starts and again after each
recorded rated attempt, so a new best shows the moment it is reached; the task ("White to
play and win", "Black to play and hold the draw"); "Position rated *r*"; the chance meter (the
user's chance as a bar and a percentage, the threshold marked on it, "—" before the first
reading); for a draw target "Held *n* of 10"; the stall warning ("No progress for 8 moves: make
progress or the attempt fails"); the status line ("Your move", "Thinking…", "Mistake: that move
gives up the win" / "… loses", "Complete — press Next, or play on", "Failed — you can keep
playing (unrated)", the game's ending; a mistake names the judge's evaluation after it when it
is not a tablebase verdict, "… gives up the win (+0.4)"); after the decision the result line:
the outcome, its reason and, for a rated attempt, the new rating and its change ("Success:
chance reached · 1032 (+18)"); Next, which decides a completed attempt and moves on at once,
keeps it on the next position as "Last position: …"; the buttons Hint (its tooltip: a hint
fails an undecided attempt; a second press of the same turn adds the move's arrow), Take back
(after a failure), **Next**, Retry this position, and *Open in analysis board* (§15.6).

**Turns**: the user's move is shown at once; the board then takes no input (premoves queue) while
the turn's engine work runs on the session's worker thread (DESIGN §10): the check after the
move and Maia's `go` in parallel, then the check of the sampled move (and of resamples). The reply
is shown after at least the opponent reply delay (§9.1). A position whose opponent moves first
gets its reply the same way. The worker thread owns the engine processes; its results reach the
view only through slots of QObjects; each carries the attempt's token, and a result of an
earlier attempt is dropped.

**Robustness**: an engine that fails or crashes mid-attempt ends it unrecorded, with an error
page (the reason, **Set up engines…**, Back), logged; nothing raises into the UI. A pool or
position that does not read, and an attempt the log cannot store, end in the same page without
*Set up engines…*. Leaving the
session or closing the window stops the engines (killed after 2 s) and the thread; a pending
turn's result is discarded.

`scripts/rated_endgame_demo.py` plays a session against the real engines for development.

### 12.16 Endgame statistics

A page of its own (§8), opened by Statistics on the endgame page; "← Endgame training" (or the
platform Back shortcut) returns. Every figure comes from the attempt rows (§5.4), read again
when the page is shown and after Erase data, a restore, merge or undo (`endgames/stats.py`,
Qt-free):

- **Rating**: the current rating (provisional marked) ± RD, the peak rating (the highest after
  any rated attempt while RD ≤ 110), rated attempts and their success rate, and the
  rated-endgame streak (§5.5) as "*n* · best *b*" (or "*n* · new best!"), with the card's
  tooltip;
- **Rating over time**: a line of the rating after each local day's last rated attempt (§6.1),
  with a band of ± RD;
- **By mode**: Normal, Hard, Harder, Practice and Retry, each with attempts, successes, the
  success rate and the average position rating;
- **By target**: win and draw, the same figures;
- **Recent attempts**: the last 50 (newest first): the local date, mode, target, the position's
  rating, the outcome and its reason, and for rated ones the rating change; each with **Retry**,
  which opens the session on that position, orientation and seed (mode `retry`; a position the
  pool no longer holds has no Retry). Such a session's back button reads "← Endgame
  statistics", and its back and Next return to the statistics.

Percentages are whole numbers, but 100% only ever means exactly 1.0. Before any attempt it says
"No endgames played yet."

### 12.17 Pure endgame positions

The Pure Endgames cards are unrated beginner endings played against a perfect defender; nothing
about them is recorded. Their positions are bundled in `resources/pure_endgames/positions.json`,
built by `scripts/build_pure_endgames.py` and read by `chess_trainer.pure_endgames` (Qt-free).

**File.** UTF-8 JSON, canonical: keys sorted, indent 1, ASCII only, a trailing newline, so the
same inputs give the same bytes:

```
{"schema_version": 1,
 "source": {"license": "CC0-1.0",
            "puzzles": {"name", "sha256", "url"},
            "games": [{"name", "sha256", "prefix_bytes", "prefix_sha256", "games_read", "url"}]},
 "cards": [{"id", "material", "task": "win" | "draw",
            "positions": [{"fen", "source", "ply", "reply"?}]}]}
```

`material` is the Syzygy material key, the stronger side first (`KRPvKR`). The trainee plays
the stronger side on a win card and the weaker side on a draw card, and is to move in every
position. `fen` has its clocks reset (halfmove 0, fullmove 1). `source` is the Lichess puzzle
(`https://lichess.org/training/<id>`) or game (`https://lichess.org/<id>`). `ply` counts the
plies from the source's start to the position: from the puzzle's FEN (1 is the position after
the setup move) or from the game's first move. `reply`, when present, is the UCI move of
Syzygy's defence played from that source position; the file's position is the one after it.
`games` is present when the games were scanned and names each pinned month read.

The cards, in file order:

| id | Material | Task |
|---|---|---|
| `kqk` | KQvK | win |
| `krk` | KRvK | win |
| `kpk_win` | KPvK | win |
| `kpk_draw` | KPvK | draw (the lone king) |
| `kqkp` | KQvKP | win |
| `krkp` | KRvKP | win |
| `kbbk` | KBBvK | win |
| `kbnk` | KBNvK | win |
| `krrk` | KRRvK | win |
| `kqrk` | KQRvK | win |
| `kqkr` | KQvKR | win |
| `lucena` | KRPvKR | win (the side with the pawn) |
| `philidor` | KRPvKR | draw (the side without the pawn) |
| `vancura` | KRPvKR | draw (the side without the pawn) |

**Reading.** The reader checks `schema_version` (1), that `source` is an object, that every card
has exactly its four keys, a material key, a known task and a non-empty list of positions, that
card ids are unique, and that every position has `fen`, `source` (non-empty), `ply` (an integer
≥ 0) and optionally `reply` (a string) and nothing else, is a legal position that is not over,
has the card's material, has the trainee to move and appears once in its card (by EPD). Any
failure, and a file that does not read, is a `PureEndgamesError`; the cards are frozen
dataclasses (`Card`, `Position`, with the trainee's colour).

**Sources.** Both CC0-1.0, dev-only inputs under `data/`:

1. The Lichess puzzle database (`lichess_db_puzzle.csv.zst`, its SHA-256 recorded). Puzzle start
   positions are almost never pure endings, so the build replays every puzzle's line (setup
   move and solution) and considers every position reached.
2. Only for cards still short after the puzzles: the Lichess games of the month pinned in
   `scripts/endgame_pool/inputs.json` (§12.7, the same byte prefix and SHA-256), every position
   after every move (no castling rights left) of every game whose movetext has at least 27 `x`
   capture marks. The scan stops after a chunk of 2,000 games once every short card has three
   times its missing positions from distinct games (not mate-in-1), or at the end of the prefix;
   the rest of the prefix is then read and its SHA-256 verified.

The full 3-4-5 Syzygy tables (`data/syzygy`, §12.2) are used at build time only.

**Fitting a card.** A position with a card's material fits it when the trainee is to move, the
game is not over, the card's pattern (below) holds and the Syzygy WDL for the side to move is the
card's task: 2 (a win inside the 50-move rule; a cursed win does not count) for a win card, 0
for a draw card. On a win card a position with the defender to move is first answered with
Syzygy's best defence: of the legal moves, the one with the best root DTZ for the defender (a
win soonest, else a draw, else the loss furthest away), ties to the smallest UCI; the position
after it is then checked, and dropped if the reply changed the material.

- **Lucena**: the side with the pawn (the attacker) to move; the pawn on its 7th rank and not a
  rook pawn; the attacking king on the promotion square; the defending king at least two files
  from the pawn, with the attacking rook on a file between them (the king is cut off); Syzygy
  win. Positions with the defender to move reach the pattern through Syzygy's defence (one ply
  before it).
- **Philidor**: the defender (the side without the pawn) to move; the classic setup: the pawn
  on its 4th or 5th rank and the defending king on the pawn's file, in front of the pawn;
  Syzygy draw.
- **Vancura**: the defender to move; the attacker's rook pawn on its 5th or 6th rank, the
  attacker's rook ahead of it on its file, the defending rook on the pawn's rank (attacking it
  from the side); Syzygy draw.

**Selection.** Candidates are deduplicated per card by EPD, the first in input order kept. Each
card takes up to 12, the puzzle candidates first and game candidates only for what they leave
short (none repeating a chosen EPD). Within each source the candidates are ranked by the SHA-256
of `pure-endgames-1`, the card id and the EPD (NUL-separated), and taken round-robin over
buckets: on cards with a pawn the pawn's rank as its owner counts, otherwise the trainee's DTZ in
bands ≤ 4, 5–10, 11–20, 21–34 and over 34 plies. A first pass takes one position per source
(puzzle or game), a second allows repeats; mate-in-1 positions (a mating move exists) are taken
only after every other candidate. A card's positions are written by bucket, then DTZ, then rank.
The build warns about a card with fewer than 10 positions.

The current file holds 12 positions on every card (25,671 bytes): `kqk`, `krk`, `kpk_win`,
`kpk_draw`, `kqkp`, `krkp`, `kbnk`, `kqkr` and `lucena` all from puzzles; `kbbk` 7 from puzzles
and 5 from games, `philidor` 3 and 9, `krrk`, `kqrk` and `vancura` all from games; no mate-in-1
positions. The games scan read 1,000,000 games. `--check` (no inputs needed) verifies the
bundled file reads, is canonical, has the cards above in this order with at most 12 positions each, and
that the Lucena, Philidor and Vancura positions fit their patterns.

### 12.18 Judging pure endgames

The Pure Endgames (§12.17, §12.19) are judged and played by the Syzygy tables, through the
tablebase service of §12.3 (`TablebaseService`, the 50-move rule applied, §12.4) on the Syzygy
folder of §12.5. The endgame page requires the full 3-4-5 set (§12.14), which holds every
position of every card, so each answer is exact and takes milliseconds (the first probe of a
material also checks its table files, §12.3, a few dozen milliseconds). `pure_endgames/play.py`
(Qt-free) probes through a small `Tables` protocol (`classify_moves`):

- the user's **options**: every legal move judged for the user (win, draw or loss, and its
  signed DTZ, smaller always better: a faster win or a longer resistance). A DTZ can be one ply
  short of the true distance (§12.3), so a winning move that reaches the 50-move limit exactly
  (the clock after it plus its DTZ is 100) and is not a mate or a capture or pawn move is checked
  by looking ahead: every reply of the opponent must leave the user a move that wins in time,
  down to a mate or a capture or pawn move. A move the opponent can hold off counts as a draw
  with its DTZ ("Too slow", §12.19). The look-ahead judges at most 200 positions per turn (a few
  dozen milliseconds); past that the tables are trusted;
- the opponent's **reply**: the best result for it, then the smallest DTZ; when its best is a
  draw (it attacks on draw cards), among the drawing moves those that are not lost on the board
  (a DTZ of 0 or more: not saved only by the 50-move rule) first, then the one after which the
  largest share of the user's replies lose; ties at random;
- the **hint**: the user's best option by the same order (ties to the first in UCI order) among
  the moves that are not mistakes (§12.19).

A position the tables cannot judge (a table missing or damaged) raises `TablesError` with the
service's reason.

### 12.19 Playing the pure endgames

`ui/pure_endgame_view.py` plays one card's positions, one after another;
`MainWindow.open_pure_endgame(card_id)` opens it (the sidebar collapses, as for the session
view) and its back button returns to the endgame page. It plays like a puzzle (§7) where that
fits: the same board, sounds, premoves, hints and move navigation. Nothing is recorded, no event
and no setting (the streak below lives in memory).

- **Serving.** A random position of the card, never the one just played when the card has
  another; the user plays the side to move (the board oriented for it). The tables are probed on
  the view's worker thread; until the user's first options are known the status reads
  "Preparing the endgame…" (premoves may be queued).
- **Judging** (§12.18). On a **win card** (all but K+P v K: defend, Philidor and Vancura) a
  move must keep the win under the 50-move rule, and must neither repeat the position a third
  time nor let the opponent's reply do so (or reach the 50-move rule without mating): the
  opponent would claim the draw. On a **draw card** a move must not lose.
  Moves that keep the result more slowly are fine and get no comment.
- **A failed position.** On a win card, when the user is to move and no move passes these rules
  (slow moves can lead to a position where every winning move repeats it, or the 50-move rule
  closes in), the game is a draw and the position is failed: the board takes no more moves, the
  wrong sound plays and the status names the reason ("Draw by repetition: every winning move now
  lets the position repeat a third time. Position failed", "Draw by the 50-move rule: the win
  can no longer be completed in time. Position failed", or "Draw: no move keeps the win any
  more. Position failed"). Nothing advances by itself; Retry (focused) or Next position goes on.
- **A mistake** is a wrong puzzle move (§7 rule 5): the move is shown with the wrong marker for
  `wrong_move_display_ms`, then animated back, with the wrong sound; the status names it ("That
  move gives up the win: try again", "That move stalemates: try again", "Too slow: the 50-move
  rule would make it a draw. Try again" (the tables still count the position won, but not
  inside the 50-move rule), "That lets the position repeat a third time, a draw: try again",
  "That move loses: try again") until the next move
  stands. The user tries again from the same position, as often as needed; a mistake is never
  in the move history.
- **A sound move** gets the correct marker and "Correct"; the opponent's reply follows after the
  opponent reply delay (§9.1), then "Your move".
- **Success.** Win cards: checkmate, or on the Lucena card a promotion that keeps the win
  ("Promoted safely"). Draw cards: the game ends drawn (stalemate, insufficient material,
  threefold repetition, 50 moves without a capture or pawn move) or the user has held for 25
  moves ("Held *n* of 25 moves" counts them). The success sound plays and the next position
  follows by autoplay (§7 rule 6) with the endgames' choice, `autoplay.endgames`: on completion
  after every success, on success only after a perfect one (no mistake and no hint since the
  position was served or retried), unless the user navigates first (§7.2 rule 5); **Next
  position** (Enter) serves it otherwise. Win cards show the user's moves so far ("3 moves").
- **Premoves** (§7 rule 3a, while `premoves` is on): while the opponent thinks, the user can
  queue a premove; it is played as soon as the reply has landed and judged like a move made
  then. Retry, Next position and leaving drop it.
- **Buttons.** **Retry** starts the position again, **Next position** serves another,
  *Open in analysis board* (top right) opens the position as served and the moves played on the
  analysis board (§15.6, named "Pure endgame: *card name*"). Below them, the *Autoplay* row as
  on the puzzle page (§8), showing and setting the endgames' choice.
- **Move navigation** as on the puzzle page (§7.2): four arrow buttons above the hint (first,
  previous, next, live; Home, ←, →, End) step through the moves played in the position, both
  sides. Away from the live position the board takes no moves and no premoves (a queued one is
  dropped); the opponent's reply first returns the board to the live position. Retry and Next
  position start navigation afresh.
- **Hint**: while it is the user's move at the live position, the first click highlights the
  piece of the best move (§12.18), the second adds the move as an arrow. Nothing is recorded,
  but it breaks the streak; a move starts the hints over.
- **Streak**: under the moves (or held moves) the panel counts the positions solved in a row
  since the card was opened, "Streak *n* · best *b*" (or "Streak *n* · new best!", §5.5), muted, with a tooltip
  saying it is not saved. A perfect success (as for autoplay) extends it; every mistake, every
  hint click and a failed position break it; a position left with Retry or Next position before
  its end does neither. It starts again from 0 each time the card is opened and is never
  recorded.
- **How to play**: a "?" button at the top right of the panel opens a modal window (title "How to
  play: *card name*") with the card's name and goal and a few short steps on how to win or hold
  it, each with a diagram where one helps (in the user's board colours and pieces, captioned
  with the side to move, "Checkmate" or "Stalemate"). Its only button is **Close**. The texts are
  in the language files; the diagrams are in `ui/pure_endgame_help.py`.
- A position the tables cannot judge shows "This position cannot be played (reason)." and is
  logged.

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
- `month_etags` keeps chess.com's `ETag` / `Last-Modified` per archive month, only for
  months the coverage holds from their first day (`covered_from` ≤ the month's start, or
  `account_start_reached`): only then can "not modified" vouch that the cache has the
  month's games. Validators of other months are dropped on the next write and never sent, so
  a month fetched in part (a window starting mid-month) is fetched whole later.
  `cached_counts` the number of cached games per time class.
  `probe_count` (optional, `null` when unknown) is the platform's game count
  (`probe_game_count`, §13.8) when the cache last became current.
- **Satisfied**: a report's criteria can be built from the cache alone when the coverage is
  not empty and, for `last_games` N, at least N cached games inside the coverage match (time
  class, rated-only) or `account_start_reached`; for a window `[start, end)` (local days in the current UTC
  offset, §13.2), `covered_to ≥ start` and the coverage reaches back to `start`. Games after
  `covered_to` are a matter of staleness, not satisfaction.
- **Staleness** is `now − covered_to` (none when nothing is cached). The platforms' game
  counts leave casual games out, so the cache is *current* (every game, casual too, taken as
  cached up to now) when the platform's game count still equals `probe_count` and `covered_to`
  is under an hour old. An unchanged count alone means only that no rated game is new: enough
  for a rated-only report, but it never extends the coverage.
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
not a player of the game). An excluded game is yielded like a game only when it ended in
`[since_ms, until_ms]` (chess.com `end_time`, lichess `lastMoveAt`), or when its record does
not say when it ended.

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

`player_eval/stats/` holds the statistics that need no engine (`stats.py`, `confidence.py`,
`rating_trend.py`, `schedule.py`, `time_management.py`), without numpy or scipy; they read only
`Game` (clocks from `Game.clocks`).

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

**Settings** (§9.1 rules: an invalid value falls back to its default with a warning; edited on
the settings dialog's Engines tab, §8): the engine is `engines.stockfish_path` (string or `null`
= `stockfish` on `PATH`; Stockfish is not bundled; shared with rated endgames, §12.5, and
formerly `player_eval.engine_path`); in the `player_eval` object, `engine_count` (0–64; the engines that run side by side; 0 = one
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

**The pass** (`engine_pass.py`). Up to the engine count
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

1. **Checking.** One request: the platform's game count. A current cache (§13.5) is extended
   to now without downloading; for a rated-only report an unchanged count alone plans no
   forward step (and extends nothing). Otherwise the missing parts are planned: *forward*
   `[covered_to + 1, now]` (lichess: from 6 hours before `covered_to`, since a game running at
   the last fetch that then ended without a move, by resignation, flag or abandonment, is
   dated by its last move, before `covered_to`; games fetched again are merged by id);
   *backward* `[window start, covered_from − 1]` for a window that the coverage does not
   reach, or for `last_games` N with fewer than N matching cached games inside the coverage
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
   warnings, and **saving** the report (§13.2) under a new id. `last_games` takes games inside
   the coverage only (games left outside it after a reset are not the most recent ones).
   `meta.excluded` counts this job's exclusions. When the report has fewer games than requested, the view shows "N of M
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
  small blank gap, a plain **Manage players…** row that opens the settings dialog's Players tab at the player list (focused; the username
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
  Below the table, a *Downloaded games* card: the games cached (all, then the rapid, blitz
  and bullet counts, comma separated), the newest game's date and time, when the cache was last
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
by result (table with the t interval), rating trend (chart and a caption: the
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
sample (n games): read this with care." when the report warns about it, the method note
where it has one, and its content; a section without enough games
says "Not enough data: n games here, at least m needed." instead. A report without engine
sections shows one "Engine analysis" block saying it has none.

**Charts** (`player_eval/svg_charts/`): bar, line, stacked and donut charts, colours (wins
green, losses red with hatching, draws grey dotted), whiskers, a log scale and a date axis,
drawn from the sections by the app's own chart code as SVG (no Qt: a worker thread draws
them) and rendered in the view with QtSvg, while the view shows "Drawing the chart…"; each
chart is shown as soon as it is drawn (leaving the report stops the drawing before the next
chart). Their text is set in DejaVu Sans, bundled in `resources/fonts` (licence in its
`LICENSE.md`): it is measured with fontTools for the layout and drawn as the font's glyph
outlines, so it looks the same on every platform with no font installed. The charts of the
last 8 reports are kept in memory (as SVG) per content, colours and language, so a report
opened again shows them at once. Charts are drawn 860 px wide (scaled down to fit a narrow
view, the height following) and centred. The view never scrolls
sideways: tables shrink their columns and wrap their text and headers, and the PDF save
status wraps on its own line. In the view a chart is drawn on the app's window colour, with its text colours
for titles, labels, axes and whiskers (labels on coloured marks stay black), and drawn again
when the palette changes (light/dark). Every label goes through `tr()`. The PDF embeds the
same charts, drawn again on white (§13.15). fontTools is a runtime dependency
(`about.LIBRARIES`, `THIRD_PARTY_NOTICES.md`, the build's metadata, §11).

A golden test renders the fixture report (`tests/player_eval/fixtures/report_fixture.json`,
made by the real pipeline on generated games) and a variant without engine analysis offscreen
and compares the view's structure — titles, notes, banners, table shapes and headers, charts
drawn — with `tests/ui/golden/`; pixels are not compared.

### 13.15 Report PDF

**Save as PDF…** at the top of the report view asks where to save, suggesting
`<date> <username> report.pdf` in the user's documents folder (the report's creation date,
ISO; ".pdf" is added when missing), then writes the PDF in a worker thread (atomically), and
says "Saved to …" or why it failed.

The PDF (`player_eval/pdf.py`, fpdf2) is made
from the report JSON and its charts only: the view's SVG charts (§13.14), drawn again on white
(not in the view's colours) and embedded as vectors at the full text width. It is the same
document as the view (`player_eval/report_text.py`: title, meta lines, banners, blocks with
their notes, insufficient states and method notes), on A4 portrait in DejaVu Sans (regular,
bold, oblique and bold oblique, bundled in `resources/fonts` with the charts' font; fpdf2's
built-in fonts are Latin-1 only), laid out so: a section
title is never left at the bottom of a page without its notes and content (a chart with its
caption), grey-headed tables, an opening's variations indented under its family, opening
families with at most 2 games folded into one "Other" row, per colour the 3 best-played and
the 3 to-study opening families, table footnotes (Wilson and t intervals) and chart captions
(advantage, mistakes, time, schedule), and "Page n" at the foot. fpdf2 is a runtime dependency;
`pypdf` reads the PDFs back in the tests.

### 13.16 Puzzle set from a report

`player_eval/missed_tactics/` (Qt-free) turns the games of a saved report into a new user
puzzle set (§4.2) of the user's missed tactics. It blocks, for a worker thread; finding the
puzzles (`generate_from_report`) and saving them (`save_puzzle_set`) are separate, so a save
refused for its name can be retried under another without searching again. Every threshold
below is a named constant of the module given, to be tuned on real reports.

**Preconditions** (`unavailable_reason`, `Unavailable`): the report has engine analysis
(`meta.engine` not `null`), else `no_engine_analysis`; an engine is found (§13.10 `engines.stockfish_path`),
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
can be practised as a whole from the first move (§14.8). The opening training page has a board
whose position filters a sidebar of the openings and folders, those the user *pinned* first
(§14.4); libraries list all of them (§14.9). The Qt-free code is
the `openings` package; the UI is `ui/opening_explorer.py`, `ui/opening_view.py`, `ui/opening_library.py`,
`ui/opening_commands.py`, `ui/opening_trail.py`, `ui/opening_stats_view.py`,
`ui/opening_folder_dialog.py`, `ui/folder_icon.py` and `ui/set_info_dialog.py` (§14.10).

### 14.1 Opening files

An opening is a `.wpset` file (§3: same container, compression, records, identity and digest
rules) whose metadata (§3.3) holds:

| Key | Required | Value |
|---|---|---|
| `opening.side` | yes | `white` or `black`: the side the user plays. |
| `opening.fen` | no | A FEN for the opening's thumbnail and the position a click on it shows on the opening page (§14.4); only its piece placement is used. Default: the position after the first line's setup move. |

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
- **Practice streak** of an opening: its lines played in a row in practice without a mistake
  (§5.5): a practice attempt without a mistake extends it, every mistake of a practice
  presentation (finished or not) breaks it; learn mode does neither. A folder has none.

Both are in 0..1; percentages are whole numbers and 100% only means exactly 1.0, as in §12.16.

**The progress bar** (opening cards and rows, the training panel, the statistics table) is one bar with
two layers: the learn progress in yellow from the left, and on top of it the practice progress
in green from the left, so the green part never hides how far learning went unless practice is
further along.

### 14.4 The opening page

The opening training page (`ui/opening_explorer.py`) is a board on the left and a sidebar on the
right, placed as the solving view's board and panel (§8): the board is square, as large as the
page allows beside the sidebar and level with the sidebar's top; the sidebar (a panel a third of
the page wide, within 380 and 460 pixels) is as tall as the page; the two are centred together
and nothing scrolls sideways.

- **The board** takes legal moves for both sides as the analysis board does (§15.3: click or
  drag, the promotion picker, arrows), in the user's board colours and piece set with the
  coordinates, legal-move dots, last-move highlight and animation of the settings (§9.1). The
  board, the chosen side and the highlighted item stay as they are while the app runs (through
  training and back too) but are not saved: each start of the app begins at the initial
  position, playing White.
- **The sidebar**, top to bottom:
  - the title "Opening training" and, at its right, a single square "+" button (tooltip "Add a
    folder or an opening"); a click opens a menu under it, right-aligned with it, of "New
    folder", which makes an opening folder (§14.7; disabled without any opening, its tooltip
    then saying to add opening files first), and "Import Opening", which opens the openings
    folder in the file manager (created if missing; the files are added there by hand, §14.2);
  - "White" and "Black", one of them checked (White at first): the side whose openings are
    listed; choosing a side also turns the board so that side is at the bottom. At the right,
    "Take back" (the board's last move; disabled without one) and "Reset" (back to the initial
    position);
  - the moves on the board in SAN with move numbers ("1. e4 c5 2. Nf3"), or "Starting position";
  - the list (below);
  - "All openings (*n*)" and "All folders (*n*)" (every loaded opening, every folder), which open
    the libraries (§14.9): two rows stacked in one panel with rounded corners, a shade darker
    than the page, with a horizontal line between them, each row's text at its left and a
    chevron pointing right at its right;
  - the files that do not load, under "Not loaded" with their error (and a problem of
    `openings.json`, §14.7).
- **The list** has every folder and opening that applies, in three groups, each under a header
  (bold, muted, not selectable) only when it has an item: "Pinned", the pinned items in the
  order of the pins (§14.7; a pinned opening whose file does not load is left out but keeps its
  pin); "Folders", the other folders; "Openings", the other openings; these two alphabetical as
  in a library (§14.9). No item is listed twice. An **opening applies** when it is played as the
  chosen side and *reaches* the board's position: one of its lines passes through it, where the
  line starts (a White line from the initial position, its first move inferred as training does,
  §14.5), after any of its moves or where it ends. Positions are compared by EPD (pieces, side to
  move, castling rights and a legal en passant square), so a position reached by another move
  order counts, as in repertoire practice (§14.8). At the initial position nothing is filtered
  by position: every opening of the side applies (a line that starts later, from a position with
  no known path to it, applies only once that position is on the board). A **folder applies**
  when it holds a loaded opening that applies. The positions of each opening's lines are indexed
  when the openings folder is scanned and kept per opening by set id and digest (§3.7), so a
  rescan walks only the files that changed (`openings/positions.py`). Without any opening the
  sidebar says so in the list's place, naming the openings folder, with "Open folder"; when
  nothing applies it says "No opening reaches this position." (or, when no opening is played as
  the chosen side at all, "None of your openings is played as this side.").
- **Rows** show what a library row shows (§14.9: the thumbnail, the name, an opening's side and
  lines or a folder's loaded openings, the two-layer progress bar of §14.3 and the pin toggle),
  laid out for the sidebar: the name on a line of its own, under it the subtitle and a short
  progress bar, and a round green **play button** with a white triangle left of the pin. The
  row's tooltip is the name and "Learned: *l*% · Practice: *p*%", and for an opening with a
  practice streak (best at least 1) "Streak *n* · best *b*" (or "Streak *n* · new best!") on a
  third line; over the play button it says
  what the button does ("Train the lines of *name*", "Show the openings in *name*"), over the pin
  what the pin toggle's does.
  - A **click** on an opening's row highlights it and shows the opening's position on the board,
    from the chosen side; nothing is trained. The position is the opening's representative
    position (`opening.fen`, §14.1, by its piece placement) where one of its lines passes through
    it (the first such line, at its first such position), else the first line's position after
    its setup move; the board gets the line's moves from where the line starts, so "Take back"
    steps back along it. The list is then filtered for that position (the opening stays in it).
    A click on a folder's row only highlights it.
  - A **double click** on a row, or **Enter**, trains the opening or opens the folder's page
    (§14.7). A double click acts on the item its first click highlighted, even when that click
    changed the rows under the cursor. Training rescans the openings folder first and trains the
    opening as its file is now; if its `set_id` is no longer loaded (its file was replaced by one
    with another id), the page is refreshed from that scan instead and nothing is trained, so no
    progress is recorded under a version that is gone. Every opening page trains this way.
  - A click on the **play button** does the same at once, without highlighting; a click on the
    pin pins or unpins it (§14.9); a right click opens the item's menu (§14.9). The arrow keys
    move the highlight without changing the board.
  - The highlight stays while its item is listed; a move, "Take back", "Reset" or a side that
    leaves the item out removes it. The highlighted row is scrolled into view.
  - A **pinned row** can be dragged among the pinned rows to reorder the pins (§14.9).

Each time the page scans the openings folder it also prunes the pins (§14.7); the folder is
scanned whenever the page is shown and, while it is shown, whenever the folder changes (§14.2).
Progress is read again whenever the page is shown and after "Erase data". The opening statistics
(§14.6) are opened from the openings library (§14.9).

### 14.5 Training an opening

Training an opening (from a row, a card or a menu) opens it in the solving view (§7, §8): the same board, strict judging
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
  *lines* · Practice *p*%", in practice mode the opening's practice streak under it ("Streak *n*
  · best *b*" or "Streak *n* · new best!", muted, from the first line on; read again after every
  solve, recorded mistake and hint, with a tooltip saying learn mode does not count), the line
  selector, and the line as "Opening #*n* of *lines*" (in place
  of the puzzle number and section), and "Hint" (§7 rule 9). "Next" and autoplay (§7 rule 6, with
  the openings' choice: "On success" only after a line played without a mistake or a hint)
  present the next line of the mode.
- The back button names the page the opening was trained from ("← Opening training", "←
  Openings", "← *folder name*", §14.9) and returns to it (as does the platform Back shortcut).
  Opening an opening does not change `active_set_id`. The sidebar marks
  "Opening training" and collapses as for a puzzle set.

### 14.6 Opening statistics

A page of its own (its back button, or the platform Back shortcut, returns to the page it was
opened from, §14.9) with a table: one row per loaded opening, sorted by side (White first) then name, with the
name, the side, the number of lines, "Learned *n* / *lines*", the practice progress, the practice
streak as "*n* · best *b*" (§14.3; sorted by the current streak, then the best; the header's
tooltip explains it) and, at the right, the two-layer progress bar (§14.3). Clicking a row opens that opening's **line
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
- **Folder rows** (in the opening page's sidebar and the folders library, §14.4, §14.9) show
  as the folder's thumbnail its icon if it has one; otherwise (or if the icon cannot be read)
  the representative position (§14.1) of a folder's only loaded opening, or a 2x2 mosaic of
  those of its first four loaded openings (sorted as in the dialog; empty places drawn faintly),
  each from the user's side; then the name, "*n* openings" (the loaded ones) and the folder's
  two-layer progress bar (§14.3). The folder's progress combines its loaded openings weighted by their lines:
  learn = learned lines / lines, practice = the mean practice score of all their lines (0% with
  no loaded opening).
- **Icons**: a folder has an icon if `icons/<folder id>.png` exists in the openings folder (the
  scan of §14.2 does not look into sub-folders); icons are not listed in `openings.json`.
  "Choose icon…" on the folder's page asks for a picture file (PNG, JPEG, GIF, BMP or WebP), which
  is untrusted: it is decoded (EXIF orientation applied), cropped to its centred square, scaled
  to 256 x 256 pixels and written as PNG atomically (dot temp file, then `os.replace`) over any
  previous icon. A file that cannot be read or decoded shows an error and changes nothing.
  "Remove icon" (enabled only while there is an icon) deletes the file; the folder's rows show
  the mosaic again. Renaming keeps the icon; deleting the folder deletes it.
- **The folder's page** has a back button (or the platform Back shortcut) back to the page it
  was opened from ("← Opening training", "← Folders", §14.9), the folder's name as its title,
  and its loaded openings' cards (below) under "Playing as White" and "Playing as Black" (each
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
- **Opening cards** (on a folder's page) are all as tall as the tallest, with "Train" at the
  bottom. Each shows a static thumbnail of the opening's representative position
  (`opening.fen`, §14.1) in the user's board colours and piece set, from the user's side (no
  coordinates, interaction or animation), as cached pixmaps (per position, size, device pixel
  ratio and side), all painted again when the board colours or the piece set change or the piece
  sets are rescanned, with the pin toggle (§14.9) in its top right corner; the opening's name;
  the two-layer progress bar (§14.3) with "*l*% / *p*%" under it, the learned lines' share and
  the practice score, explained by its tooltip ("Learned: *l*% · Practice: *p*%"); "*n* lines"
  (the opening's line count); and "Train", which trains the opening as the opening page does
  (§14.4). Clicking anywhere on the card does the same.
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
  and line number; "Next line" and autoplay (the openings' choice, §7 rule 6) start a new game.
  The back button reads "←
  *folder name*" and returns to the folder's page (as does the platform Back shortcut); the
  sidebar marks "Opening training". "Erase data" leaves a game in progress as it is.

### 14.9 Libraries, pins and navigation

Every opening and every folder is in a *library*, and in the opening page's sidebar while it
applies to the board's position (§14.4). Search, sorting, the sidebar's rows and where a dragged
pinned row drops are pure functions (`openings/catalog.py`).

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
  change to the folders, the boards as opening cards' are, §14.7), so a library (and the opening
  page's sidebar, which is made the same way) stays smooth with hundreds of
  items. A library is scanned, watched and its progress read like the opening page (§14.2,
  §14.4); pinning or a change to a folder reads only `openings.json` again and keeps the
  scroll position.
- **Rows**: the thumbnail (an opening's representative position from the user's side; a
  folder's icon or mosaic, §14.7), the name (bold, elided), under it the side and lines of an
  opening ("White · 12 lines") or the loaded openings of a folder ("3 openings"), at the right
  the two-layer progress bar (§14.3, a folder's combined) with "*l*% / *p*%" under it, and the
  pin toggle. In a library a click on the row (or Enter) trains the opening as the opening page
  does (§14.4) or opens the folder's page; a click on the pin pins or unpins it; a right click
  opens the item's menu. The opening page's sidebar has the same rows laid out for its width,
  with a play button; a click there highlights and a double click trains or opens (§14.4).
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
- **Pins**: every opening card, sidebar row and library row has a pin toggle (a push pin, red
  and filled while pinned, an outline otherwise; tooltip "Pin to Opening training" or "Unpin
  from Opening training"); a folder's page has "Pin" or "Unpin". Pinning adds the item last
  (the opening page lists it under "Pinned", §14.4); unpinning moves it back among the other
  folders or openings. A pin change that cannot be saved (§14.7) shows an error and the toggle
  shows the pin as it is saved.
- **Reordering**: the pins are reordered by dragging a row of the opening page's "Pinned" group
  (§14.4), and only there. Dragging a pinned row (by more than the platform's drag distance)
  shows the row under the cursor and, while it is over the pinned rows, a drop marker: a
  horizontal bar in the highlight colour between the rows where it would go, before the first
  pinned row whose middle is below the cursor, else after the last pinned row. As the sidebar
  may show only some of the pins (those that apply to the board, §14.4), dropping puts the pin
  next to the row it was dropped by: right before that row's pin, or right after the last pinned
  row's (`FolderStore.move_pin`); the page shows the new order, and a drop where the pin already
  is changes nothing. A press and release without dragging is a click; a press that moves past
  the drag distance is not.
- **Menus**: a right click on a card, a sidebar row or a library row opens its menu
  (`ui/opening_commands.py`).
  An opening: "Train"; "Statistics" (that opening's line statistics, §14.6); "Add to folder…";
  "In *n* folders", a sub-menu of the folders holding it, each opening that folder's page (or
  "In no folder", disabled); "Show in file manager" (the folder holding the opening's file; not
  for a bundled opening, §14.2);
  "Pin" or "Unpin"; after a separator, "About" (§14.10). A folder: "Open"; "Rename…", "Choose
  icon…", "Remove icon" (enabled only with an icon) and "Edit folder", as on the folder's page
  (§14.7); "Pin" or "Unpin"; "Delete folder…", which asks first as "Edit folder"'s "Delete
  folder" does (§14.7), then deletes the folder, its pin and its icon (never its openings); a
  folder's page showing it goes back; after a separator, "About" (§14.10).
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

### 14.10 About an opening or a folder

"About" (the last item of an opening's or a folder's menu, §14.9) and the solving view's "i"
button (§8) open one modal, read-only dialog, "About *name*" (`ui/set_info_dialog.py`): its
sections stacked in a scroll area, and Close. A defined field the file lacks shows "—" rather
than being left out. The Qt-free contents come from `storage/set_info.py` (a set's metadata and
technical details, shared with puzzle sets, §8) and `openings/about.py` (the ECO names and a
folder's totals); a user file is untrusted, so a value that cannot be read (a failed stat) is
"—", never an error.

Values are truncated by default: each is one line (a list, such as the sections or the names
reached, one line per item), elided with "…" to the width it has and elided again whenever the
dialog is resized, with the whole value in its tooltip (and behind its Copy button). Paths elide
in the middle so the file name stays in view; other values on the right. The description is the
one exception: it is prose, so it wraps (a long one makes the dialog scroll vertically). Copy and
"Show in file manager" sit at the right of their row and are always in view: the value takes the
width its row's buttons leave and asks for only a few characters, and the dialog is never
narrower than its names and buttons, so it never scrolls sideways.

- **General** (an opening): name; side; description, source, author, licence and created
  (§3.3); the representative position's FEN (§14.1) with a Copy button; the sections, each with
  its tier label and line count; then every other metadata key as *key* = *value*, sorted by
  key (`opening.side`, `opening.fen` and `themes` are shown elsewhere or derived, so never
  repeated there).
- **ECO** (§15.5): the *trunk*, the deepest table entry on the moves every line shares from the
  initial position; then the *names reached*: for each line the deepest entry it reaches, each
  distinct name listed once with how many lines end on it ("C65 Ruy Lopez: Berlin Defense — 12
  lines"), in the order of the first line reaching it. "—" when there is none. A White line's
  first move (played before its stored pre-setup position, §14.1) is inferred from the initial
  position as repertoire practice does (§14.8); a line that then still does not start at the
  initial position is left out of the trunk, but its own positions name it (the lookup runs
  along the line from its start).
- **Technical**: set ID (Copy); format version as read ("1.0", "1.1"); stored as a file or built
  into the app; file name and full path (Copy) and "Show in file manager" (the folder holding the
  file) — a built-in set has no file name, "Built in" as path and no button; file size (decimal
  units; a built-in set's bundled file); modified time ("—" for a built-in set); first seen
  (`known_sets.first_seen_ms`, §5.3); the content digest (§3.1) and the lines digest (§3.7),
  each showing its first 12 hex characters (and "…") with the whole value in the tooltip and
  behind its Copy button. Times are this computer's local time.
- **A folder**: *Totals*: its openings, loaded and not loaded (their file is gone or does not
  load), and the loaded openings' lines for White, for Black and in total. *Technical*: the
  folder ID (Copy), its icon's path or "—", the path of `openings.json` (Copy) and "Show in file
  manager" (the openings folder).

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
  16 MiB is refused. A game is refused if its `Variant` is not standard chess (absent, empty,
  `Standard`, `Chess` or `From Position`, ignoring case and surrounding whitespace; any of
  these opens as standard chess and is written back as read) or its `FEN` is invalid: it does
  not parse, or is not a legal position (the validity rules of §3.5: e.g. a king missing,
  a pawn on the first or last rank, the side not to move in check), the same rule as a pasted
  FEN; the problem names the reason. A move that is not legal is left out with the rest of its
  line; the status then says "Some moves were not legal and were left out." and the analysis
  is marked changed.
- **Writing**: the Seven Tag Roster always (`?` / `????.??.??` / `*` for missing values), then
  the other headers as read; the tree with its variations, comments, NAGs and the comment
  commands it holds (§15.2). Reading what was written gives the same tree: a brace comment
  cannot hold `}`, so the writer drops it and so does editing a comment's text (the tree never
  holds one).
- **Autosave**: ≤ 1 s after any change to the tree or to the shown node, when the page is
  left and when the window closes, the analysis is written to `.autosave.pgn` and its state to
  `.autosave.json` (`{"version": 1, "file": <file name in the folder> | null, "changed": bool,
  "node": [variation indices from the root], "orientation": "white" | "black"}`), both
  atomically. The first time the page is shown in a run they are read back: the same analysis,
  bound (unless its file is gone), changed or not, at the same node and orientation. An
  unreadable autosave is logged and gives a new analysis.

### 15.2 The game tree

The tree is a game tree as read from PGN (§15.1), with its headers: a root (the start
position: the initial one, or the `FEN` header's) and, per node, its child moves, the first
being the main continuation and the others its variations, in order. A node is addressed by
its *path*, the child indices from the root. Per node: a comment (after the move; the root's
is the game's comment), NAGs, and comment commands: `[%cal]` / `[%csl]` (the node's arrows
and highlights, below), and any others (`[%clk]`, `[%eval]`, …) kept as read but not shown.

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

Uses the engine settings of §13.10 (`engines.stockfish_path`, `engine_threads`, `engine_count`); its own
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
session's panel (§12.15). It asks about unsaved changes first (§15.1), then shows the Analysis
page (marked in the sidebar) with a new unbound analysis, oriented as the source board and
showing the node of the source's shown position; the source is left as by its back button (an
endgame attempt left: unrecorded before completion, a success after it, §12.10; a review
ended).

- *Puzzle review* and *free play*: the root is the pre-setup position (`FEN`, `SetUp "1"` headers), the main
  line the moves of §7.2's navigation (the setup move, the correct moves and replies, revealed
  moves); `Event` the set's name, `Round` the puzzle number. Suggested name: "{set} {n}".
- *Evaluation*: the game from the initial position with `Event` ("Rated blitz game" or
  "Casual … game"), `Site` (the platform: `lichess`, `chess.com`), `Date` (the end, local),
  `White`, `Black`, `Result`, `TimeControl`, `WhiteElo` and `BlackElo`, `ECO` and `Opening`
  (when the platform gave them), and each move's clock as `[%clk]`. Suggested name: "{White}
  vs {Black} {date}".
- *Endgame session*: the root is the position as it was presented (its orientation applied,
  `FEN` and `SetUp "1"` headers), the main line the moves played (after a take-back, the line as
  it now stands), the last one shown; `Event` "Rated endgame", `Site` the Lichess game
  (`https://lichess.org/<game id>`, before any orientation). Suggested name: "Endgame
  {position rating}".

---

## 16. Save files and device merging

The user's progress moves between computers (*devices*) as *save files* (`.wpsave`). A save file
holds everything of one device that is not disposable: the event log (endgame attempts
included), the known sets, the tombstones, the synced settings, the opening folders and the user's own
files. It is used to back up and **restore** (this device's data replaced by the file's, §16.11)
and to **merge** another device's progress into this one's (a union, §16.12); a remembered
**transfer folder** exchanges the files on quit and on startup (§16.14). There is no server and
no network access: files move however the user likes (a USB stick, a cloud-drive folder). Why it
is built this way, and its trade-offs: `docs/sync/DESIGN.md`, which "DESIGN §n" means in this
section and in the code that implements it (§13's DESIGN is player evaluation's). The Qt-free
code is the `savefile` package, with device identity, log order and tombstones in `storage`
(§5); the UI is the settings dialog's Data tab (§8).

It lands in milestones; each part names the card that implements it:

| Milestone | Card | Implements |
|---|---|---|
| **M0** device identity and log order (no visible change) | migration 6 | §4.1 `CHESS_TRAINER_DATA_ROOT`; §5.2 backup before migrating; §5.3 schema 6; log order wherever events are ordered (§5.4, §5.5); §16.1; endgame rows per device (the themed trainer's, dropped by migration 7) |
| **M1** export and restore | `.wpsave` codec | §16.4–§16.7 |
| | export, restore, undo core | §16.8, §16.9, §16.10 (restore), §16.11, §16.13 |
| | Settings Data tab | §8 *Data* without Merge and the transfer folder; Erase data moved there |
| **M2** merge | tombstones and merge core | §5.4 *Merged logs*; §16.3 (Erase data and Delete run write tombstones); §16.12 |
| | merge UI | §8 *Merge from another device…*; §16.10 (merge) |
| **M3** transfer folder | transfer folder | §9.1 `transfer`; §16.14; §8 *Transfer folder*, quitting, startup |
| **M4** automatic sync | later | direction only (§16.16, DESIGN §13) |
| **Rated endgames** | events, migration, Glicko, `.wpsave` (endgames DESIGN §19 WP 2c) | §5.3 schema 7; endgame attempts in §16.1, §16.3, §16.9–§16.12, §16.14; format 2 (§16.5–§16.7, §16.16) |
| **Rated puzzles** | puzzle attempts, migration, `.wpsave` (§17) | §5.3 schema 8; puzzle attempts wherever endgame attempts are (§16.1, §16.3, §16.9–§16.12, §16.14); format 3 (§16.5–§16.7, §16.16) |
| **Correct mistakes** | mistakes log, migration, `.wpsave` (phase 1) | §5.3 schema 9; §5.4 *Mistakes*; mistake rows wherever endgame attempts are (§16.1, §16.3, §16.9–§16.12, §16.14); format 4 (§16.5–§16.7, §16.16) |

**Puzzle attempts** (rated puzzles, §17.3) and **mistake rows** (§5.4 *Mistakes*) are handled
exactly as endgame attempts throughout this section: wherever it names endgame attempts (their
append, log order and counter, §16.1; an `erase_all` covering them, and a `delete_run` never,
§16.3; export, previews, restore, merge, *copied data* and the transfer folder's `max_seq`,
§16.9–§16.14), puzzle attempts and mistake rows are meant too, each with their own member (§16.5)
and their own counts in the previews (§16.10: "Mistake records", in the file and here, those a
restore removes and those a merge adds).

Device ids, origins and set ids written as text (save files, `sync_meta` keys) are 32 lowercase
hexadecimal digits (`uuid.UUID.hex` byte order for sets, §3.2); digests are 64.

### 16.1 Device identity and log order

A *device* is one installation's database (§5.2): copying the database copies its identity
(§16.11 *copied data*). `sync_meta` (§5.3) holds, as `key` → `value`:

| Key | Value | |
|---|---|---|
| `device_id` | 16-byte BLOB | `randomblob(16)`, made by migration 6 (also when a new database is created). Never changes and is never taken from a save file. |
| `device_name` | TEXT | Written when the store opens a database without one: `platform.node()` without surrounding white space, cut to 64 characters, or `This computer` if that is empty or not a valid name. Valid: 1–64 characters after trimming, no control character (Unicode category Cc) and no lone surrogate (Cs); stored trimmed. Edited in the Data tab (§8). It labels the device in save files and previews; two devices may share a name. |
| `next_seq` | INTEGER ≥ 1 | The `origin_seq` of this device's next event, attempt, mistake row or tombstone. Never decreases. |
| `merged:<device id>` | INTEGER | The `created_ms` of the newest save file of that device merged, or found to hold nothing new (§16.12, §16.14). |

**Identity.** An event's *global identity* is `(origin, origin_seq)`: the id of the device that
appended it and that device's sequence number. Its `id` stays a local row id: `shown_id` refers
to local ids, rows are never renumbered, and ids mean nothing on another device. A save file
names a presentation by its `origin_seq` (§16.5). Endgame and puzzle attempts and mistake rows
(§5.4) and tombstones (§16.3) take their `origin_seq` from the same counter, so no event,
attempt, mistake row and tombstone of one origin share a number; an attempt's or a mistake row's
global identity is `(origin, origin_seq)` too.

**Local append.** In the transaction of every append (events, attempts, mistake rows and
tombstones): `origin =
device_id`; `origin_seq = next_seq`, and `next_seq` becomes `next_seq + 1`; `ts_ms` is the
clock's time as before (§5.2), moved back by a pause (§7.4); `ord = max(T, H + 1)`, where T is
the clock's time, never moved back by a pause, and H is the largest `ord` of the database's
events, endgame and puzzle attempts, mistake rows and tombstones (none: `ord = T`). So `ord ≥
ts_ms` always holds, and rows appended in one transaction (a move and its solve, a wrong move and
its `missed` row) take consecutive values when their clock time is the same. An
append whose `ord` would pass 32503679999999 (the last millisecond before the year 3000 UTC,
the largest value a save file holds, §16.4) is refused with an error instead: only a log merged
from a damaged file gets there, and restoring a backup or undoing that merge mends it.

**Log order** is ascending `(ord, origin, origin_seq)`, `origin` compared as bytes. It is a total
order, the same on every device that holds the same events, and replaces `id` wherever an order
of events, attempts or mistake rows is meant (§5.4 runs, §5.5 "first" and "last", every read of `EventStore`). `ord` is a
hybrid logical clock: a device's own events are in append order; an event appended after a merge
sorts after everything merged; `ord ≥ ts_ms`; with clocks in step it equals `ts_ms` save for
events in one millisecond (DESIGN §4). `ts_ms` stays the wall clock: local days and durations
come from it, never from `ord`.

**Migration 6** (§5.3) gives the existing rows `origin = device_id`, `origin_seq = id` and, for
the *k*-th row in `id` order (1-based), `ord_k = k + max_{j ≤ k}(ts_ms_j − j)`: strictly
increasing, at least `ts_ms`, so the log order is exactly the old `id` order. Example: `ts_ms`
1000, 1000, 999, 1005, 1005 gives `ord` 1000, 1001, 1002, 1005, 1006. `next_seq` becomes
`max(id) + 1` (1 for an empty log); the endgame rows get `origin = device_id`.

### 16.2 Merged histories

After a merge the log can hold two devices' histories of one set, recorded apart. Readers then
apply §5.4 *Merged logs*: the first `cycle_started` of a (set, cycle) in log order defines the
cycle, events left over from a run deleted elsewhere are ignored, and everything else is a
union. So (DESIGN §5, §14):

- When both devices trained the same cycle, both devices' solves count in it: a puzzle is solved
  if either solved it, first-try correct only if neither made a mistake on it, its solve time is
  the sum of both devices' presentations, and it was first solved on the earlier day.
- When both started cycle *n* apart, the earlier `cycle_started` (its strategy, program cycle
  and start day) is cycle *n* on both after merging; the other device's events of cycle *n*
  count in it.
- A run archived on one device while the other kept training stays archived; the events the other
  device recorded in its cycles count in those cycles.
- A run's program cycles need not rise in a merged log: when one device plans a new run while
  another keeps training the old one, their cycles interleave in log order, or the new run's
  first `cycle_started` is not the first of its cycle and the new run's cycles join the old run.
  The run is still completed once any of its cycles at or past the plan is complete (§5.4), even
  if a later cycle has a lower program cycle.
- Each device shows the daily-goal popup once a day (§5.4 `goal_reached`); a merged log may hold
  one per device and day.

### 16.3 Tombstones

*Card: tombstones and merge core (M2).* A tombstone records one deletion by the user (§5.1), so
that merges replay it on every device instead of bringing the deleted events back. Table
`sync_tombstones` (§5.3):

- **Kinds**: `erase_all` (Erase data, §8) and `delete_run` (deleting a run from the History,
  §8): `set_id` and the run's `cycles`, a JSON array of cycle numbers, ascending.
- **Writing**: the deletion writes its tombstone in the same transaction, `origin`, `origin_seq`
  and `ord` assigned as for an event (§16.1), so it sorts after every event it deletes.
  Tombstones are never changed or deleted, except that a restore replaces the table (§16.11).
  Deletions made before M2 wrote none, and do not propagate.
- **Coverage**, with key(x) = (`ord`, `origin`, `origin_seq`):
  - an `erase_all` T covers every event, every endgame and puzzle attempt and every mistake row
    e with key(e) < key(T), of any origin;
  - a `delete_run` T covers every event e of `set_id` whose `cycle` is in `cycles` and with
    key(e) < key(T) (cycle numbers are reused after a deletion, §5.4, so a later run's events,
    which sort after T, are not covered);
  - a `move_attempted` or `puzzle_solved` whose presentation is covered is covered too, so no
    `shown_id` dangles.
- **Applying** a tombstone deletes what it covers, in one transaction that lifts and restores the
  delete trigger; the file is vacuumed afterwards (§5.1). A local deletion is the same with a new
  tombstone: Erase data deletes every event, every attempt and every mistake row; Delete run
  deletes the run's events, and the `run_archived` it may append (§5.1) is written after the
  tombstone.
- **Received** tombstones (merge) are stored, by `(origin, origin_seq)`, and applied. An imported
  event, attempt or mistake row covered by any stored tombstone is skipped, so a deletion stays
  deleted whatever order files are merged in.
- An `erase_all` deletes nothing that sorts after it: progress another device recorded after the
  erase survives. A `delete_run` never covers endgame or puzzle attempts or mistake rows: they
  belong to no run, so mistakes survive a run deleted on any device (§5.4 *Mistakes*). (Format-1 save files, §16.5,
  hold the themed trainer's endgame rows, which this app ignores: tombstones no longer apply to
  them.)

### 16.4 Save file container

- A save file is a ZIP archive (Python `zipfile`) whose members are all `ZIP_STORED`, with no
  directory entries, encryption, archive comment or ZIP64; extension `.wpsave` (matched
  case-insensitively).
- A member whose name ends in `.zst` holds its *content* as one zstd frame with its content size
  and a checksum set, as §3.1 requires, but at level 9 rather than §3.1's 19: level 19 is about
  30 times slower for files a quarter smaller, and export on quit (§16.14) must stay fast
  (readers accept any level). Every other member holds its content as it is. Sizes and digests
  (§16.5) are of the content.
- **Canonical JSON**, for every JSON member and every line: `json.dumps(value,
  ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)`, encoded as UTF-8,
  followed by `\n`. A *JSON member* is one canonical JSON value; a *JSONL member* is zero or more
  canonical lines, one record each (no records: an empty member).
- **Determinism**: the same data (`created_ms` included) gives the same bytes. Contents, digests
  and the manifest are canonical; compressed bytes depend on the zstd version, as in §3.1.
  Writers emit the members in the order of §16.5, then the `files/` members sorted by name (code
  point), each with `date_time` 1980-01-01 00:00:00, `create_system` 3, `external_attr`
  `0o100644 << 16` and no extra field, into a seekable file (so without data descriptors);
  `zipfile` sets the UTF-8 flag for names that are not ASCII.
- **Values**: integers are JSON integers (no fraction or exponent, never `true` or `false`) in
  [−(2⁵³ − 1), 2⁵³ − 1] unless a narrower range is given; strings are at most 4096 bytes of UTF-8
  unless stated; times (`ts`, `created_ms`, `first_seen_ms`, `modified_ms`) and every `ord` are
  in [0, 32503679999999], before the year 3000 UTC, so that every date derived from them exists
  (§16.1); other `*_ms` values are ≥ 0; UTC offsets are in (−86400, 86400). These rules are for
  the fields §16.5 defines; the settings, the openings `document` and the other keys inside an
  event's `d` are kept as they are, any JSON whose strings are valid Unicode (no lone surrogate).
- **Portable file names**. A file name (the last component of a `files/` member, §16.5) is
  *portable* if it is 1–255 bytes of NFC-normalised UTF-8, has no control character (U+0000–
  U+001F, U+007F) and none of `< > : " / \ | ? *`, does not start with `.`, does not end with `.`
  or a space, and its part before the first dot is not a Windows device name (`CON`, `PRN`,
  `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`, any case). Names are *the same* when equal after NFC
  normalisation and case folding.

### 16.5 Members and records

| # | Member | Kind | Content |
|---|---|---|---|
| 1 | `manifest.json` | JSON | what the file holds (below) |
| 2 | `events.jsonl.zst` | JSONL | every event, in log order |
| 3 | `known_sets.jsonl.zst` | JSONL | every `known_sets` row, by `set` |
| 4 | `tombstones.jsonl.zst` | JSONL | every tombstone, in log order |
| 5 | `endgame_attempts.jsonl.zst` | JSONL | every endgame attempt, in log order (format 2) |
| 6 | `puzzle_attempts.jsonl.zst` | JSONL | every rated-puzzle attempt, in log order (format 3) |
| 7 | `mistakes.jsonl.zst` | JSONL | every mistake row, in log order (format 4) |
| 8 | `settings.json` | JSON | the synced settings |
| 9 | `openings.json` | JSON | the opening folders and pins; optional |
| 10… | `files/…` | bytes | the user's files, byte for byte; optional |

Members 1–8 are required. This is **format 4**, which writers write. A **format-3** file (written
before the mistakes log, schema 8) has no member 7 (its `settings.json` and `openings.json` follow
member 6) and no `counts.mistakes`; readers read it as a file without mistake rows. A
**format-2** file (written before rated puzzles, schema 7) has neither member 6 nor 7 (its
`settings.json` and `openings.json` follow member 5) and neither count; readers read it as a file
without puzzle attempts or mistake rows. A **format-1** file (written before rated endgames,
schema 6) has `endgames.jsonl.zst` as member 5 instead — one line per row of the themed trainer's
`endgame_stats`, which migration 7 dropped — and no member 6 or 7, and its manifest counts member
5 as `endgame_rows`; readers read such files (§16.6) and ignore that member. The `files/`
members:

| Member | Source (§4.1) | Which files |
|---|---|---|
| `files/analysis/<name>` | `analysis/` (§15.1) | names ending in `.pgn` (any case) |
| `files/opening_icons/<folder id>.png` | `openings/icons/` (§14.7) | `<id>.png`, *id* a canonical lowercase UUID |
| `files/openings/<name>` | `openings/` (§14.2) | names ending in `.wpset` (any case) |
| `files/reports/<report id>.json` | `player_eval/reports/` (§13.2) | `<id>.json`, *id* a canonical lowercase UUID |
| `files/sets/<name>` | `sets/` (§4.2) | names ending in `.wpset` (any case) |

Only regular files directly in those folders whose names do not start with `.` (so never the
analysis autosave, §15.1, nor temporary files); every name is portable (§16.4). A file is taken
whether it loads or not (a backup keeps what is there); bundled sets and openings, piece sets,
tablebases and everything under `user_cache_dir` never are.

**`manifest.json`** (shown indented; the file holds it as canonical JSON):

```json
{
  "format": 4,
  "app_version": "0.15.0",
  "created_ms": 1793836860000,
  "utc_offset_s": 3600,
  "device": {"id": "00112233445566778899aabbccddeeff", "name": "Desk"},
  "schema_version": 9,
  "counts": {"events": 25695, "endgame_attempts": 412, "puzzle_attempts": 960, "mistakes": 518, "tombstones": 1, "known_sets": 9, "files": 14},
  "max_seq": {"00112233445566778899aabbccddeeff": 25012, "9c4e0b6f2a1d47e8b35f6a7c8d9e0f12": 731},
  "sets": {"0f0e0d0c0b0a09080706050403020100": {"events": 20211, "solved": 4380}},
  "members": {
    "events.jsonl.zst": {"sha256": "2f56…", "size": 4710022},
    "files/sets/Endgames.wpset": {"sha256": "9a0c…", "size": 23841}
  }
}
```

| Key | Value |
|---|---|
| `format` | `4` (`3` in files written before the mistakes log, `2` before rated puzzles, `1` before rated endgames). |
| `app_version` | The writer's `chess_trainer.__version__`; at most 100 characters. |
| `created_ms`, `utc_offset_s` | The writer's clock when the export began. |
| `device` | The writer's `device_id` and `device_name` (§16.1). |
| `schema_version` | The writer's database schema version (§5.2): ≥ 9 in format 4; 8 in format 3; 7 in format 2; 6 in format 1. |
| `counts` | Records in `events`, `endgame_attempts`, `puzzle_attempts`, `mistakes`, `tombstones` and `known_sets`, and the number of `files/` members (format 3: no `mistakes`; format 2: neither `mistakes` nor `puzzle_attempts`; format 1: none of these, and `endgame_rows`, the records of `endgames`, instead of `endgame_attempts`). |
| `max_seq` | For every origin with an event, endgame or puzzle attempt, mistake row or tombstone in the file, the largest `origin_seq` among them. |
| `sets` | For every set with an event in the file: its `events` and its `puzzle_solved` events (`solved`), for previews. |
| `members` | Every member but the manifest, with its content's `size` in bytes and `sha256` (hex). |

**`events.jsonl.zst`**, one line per event, in log order:

| Key | Column (§5.3) | Present |
|---|---|---|
| `o` | `origin` | always |
| `s` | `origin_seq` | always; ≥ 1 |
| `ord` | `ord` | always; ≥ `ts` |
| `t` | `type` | always; a §5.4 type |
| `ts`, `off` | `ts_ms`, `utc_offset_s` | always |
| `set` | `set_id` | always; a set of `known_sets.jsonl` |
| `c` | `cycle` | always; ≥ 1 |
| `i` | `puzzle_index` | puzzle events; ≥ 0 and below the set's `puzzle_count` |
| `sh` | `shown_id`, as the presentation's `origin_seq` (always the same origin) | `move_attempted`, `puzzle_solved` |
| `p` | `ply` | `move_attempted`; even, 0–254 |
| `m` | `move_uci` | `move_attempted`; a UCI move, not the null move |
| `ok` | `correct` | `move_attempted`; 0 or 1 |
| `d` | `data`, as a JSON object (not a string) | `cycle_started`, `schedule_changed`, `run_archived`, `goal_reached`; optional for `puzzle_shown` and `move_attempted`; else absent |

A key the event's type does not use is absent. `d` holds what §5.4 allows: `cycle_started`:
`program_cycle` (integer ≥ 1), `strategy` (a valid §6.3 config) and optionally `start_day`
(`YYYY-MM-DD`, only with `program_cycle` 1); `schedule_changed`: `strategy`; `puzzle_shown`:
`mode` (`learn` or `practice`); `move_attempted`: `hint` (1 or 2, with `ok` 0); `run_archived`:
optionally `reason` (`deleted` or `set_removed`); `goal_reached`: `quota` and `solved_today`
(integers ≥ 0). Other keys inside `d` are kept as they are. Across lines: keys strictly ascending
in log order; `(o, s)` unique over events, endgame and puzzle attempts, mistake rows and
tombstones; every `sh` names an earlier line of the same origin that is a `puzzle_shown` of the
same set, cycle and puzzle index.

**`known_sets.jsonl.zst`**, one line per row, sorted by `set`, sets unique: `set`, `digest`,
`lines_digest` (when not `NULL`), `name` (non-empty), `puzzle_count` (1–1,000,000) and
`first_seen_ms`.

**`tombstones.jsonl.zst`**, one line per tombstone, in log order: `o`, `s`, `ord`, `kind`
(`erase_all` or `delete_run`), and for `delete_run` only `set` and `cycles` (non-empty, strictly
ascending integers ≥ 1).

**`endgame_attempts.jsonl.zst`** (format 2), one line per attempt, in log order (keys strictly
ascending, `(o, s)` unique as above): `o`, `s`, `ord` (≥ `ts`), `ts`, `off` as in events, and the
columns of §5.3 under their names — `position` (`position_id`, 32 lowercase hexadecimal digits),
`target`, `orientation`, `seed`, `mode`, `rated`, `outcome`, `reason`, `position_rating`,
`user_rating`, `user_moves`, `duration_ms`, `threshold` — every one present, with the table's
checks.

**`puzzle_attempts.jsonl.zst`** (format 3), one line per attempt, in log order (keys strictly
ascending, `(o, s)` unique as above): `o`, `s`, `ord` (≥ `ts`), `ts`, `off` as in events, and the
columns of §5.3 — `pool` (`pool_id`, 32 lowercase hexadecimal digits), `i` (`puzzle_index`),
`mode`, `rated`, `outcome`, `reason`, `puzzle_rating`, `user_rating`, `duration_ms` — every one
present, with the table's checks.

**`mistakes.jsonl.zst`** (format 4), one line per mistake row, in log order (keys strictly
ascending, `(o, s)` unique as above): `o`, `s`, `ord` (≥ `ts`), `ts`, `off` as in events, `kind`
(`missed`, `corrected` or `cleared`), and, present exactly when the row has them (absent for
`NULL`, never `null`), `set` (`set_id`, 32 lowercase hexadecimal digits), `i` (`puzzle_index`,
0–999,999) and `mode`, with the table's checks: `missed` has all three, `corrected` all three
with `mode` `correct`, `cleared` neither `i` nor `mode`. `set` need not be in
`known_sets.jsonl.zst` (the rated pool's is not, §17.2), and `i` is not checked against a set.

**`endgames.jsonl.zst`** (format 1 only) is read as a member (§16.6 rules 1–3 and its manifest
size and digest); its records are not parsed and nothing uses them, but its lines are counted:
`counts.endgame_rows` must equal their number (§16.6 rule 5).

**`settings.json`**: the settings file (§9.1) as an object without its device-local keys (§9.1),
unknown keys included; not the defaults of missing keys. A missing settings file, or one that is
not a JSON object, gives `{}`.

**`openings.json`**: `{"modified_ms": <the file's modification time, ms>, "document": <its
content>}`, present when `openings/openings.json` exists and parses as JSON (else left out, and
reported, §16.9). The document is taken as it is; it is checked (§14.7) only when applied.

### 16.6 Reading a save file

Restore, merge, undo, their previews and the transfer folder read save files, which are untrusted
(CLAUDE.md): every failure is a reported problem (§16.15), never an exception reaching the UI,
and changes nothing. The whole file is read and checked before any of it is used. It is
rejected for:

1. **Archive**: not a ZIP archive, a damaged one (CRC-32 included), an encrypted member, a method
   other than stored, a directory entry, more than 65,535 members.
2. **Names**: a name that is not UTF-8, is absolute (leading `/`), holds `\` or `:`, or has an
   empty, `.` or `..` component; a name that is not one of §16.5's (*unexpected*), or under
   `files/` with a file name that is not portable or not of its folder's form; two names that are
   the same (§16.4; *duplicate*); a required member *missing*.
3. **Sizes**: `manifest.json`, `settings.json` or `openings.json` above 16 MiB; any content above
   256 MiB; a `.zst` member that is not one frame with its content size and a checksum that
   holds; a line above 1 MiB (before its `\n`); a non-empty JSONL member not ending in `\n`, or
   with an empty line.
4. **Manifest**: a `format` that is not an integer, or above 4 (*newer format*), or below 1; a
   `schema_version` above this app's (*newer schema*), other than 6 in format 1, 7 in format 2 or
   8 in format 3, or below 9 in format 4; a field of the wrong type or range; `members` not listing exactly the other members
   (of its format); a size or SHA-256 that does not match.
5. **Records**: not UTF-8 or not JSON, an object with a repeated key, `NaN` or `Infinity`, a
   field of the wrong type or out of range, a required field missing or one the record does not
   use; the cross-checks of §16.5 (order, uniqueness, a dangling `sh`, an unknown set, an index
   out of range); `counts`, `max_seq` or `sets` not matching the records.

Unknown keys of the manifest, of its `device` and `counts` objects and of a `sets` or `members`
entry, at the top level of a record, and of `openings.json`'s object are ignored (readers stay forward compatible within a
format); device-local keys found in `settings.json` are dropped. A manifest's
`format` and `schema_version` are checked before anything else but the archive and that member,
so a file of a newer version is reported as one (§16.11) whatever else it holds. The transfer
folder's offers (§16.14) first read a manifest alone, with checks 1–4 for that member; the full
read comes before anything is merged. Readers accept format 1 with schema 6, format 2 with schema
7, format 3 with schema 8 and format 4 with every `schema_version` from 9 to their own (§16.16).

### 16.7 Test vectors

With origin `00112233445566778899aabbccddeeff` and set `0f0e0d0c0b0a09080706050403020100`, a
`move_attempted` (`origin_seq` 3, `ord` = `ts_ms` = 1793836805123, offset 3600, cycle 1,
puzzle 0, presentation `origin_seq` 2, ply 0, `e2e4`, correct) is this line, 202 bytes with its
`\n`, SHA-256 `f2ab1be27050ba8242bff720b2af80faef0d52ed21dc60db8714416cb2df17ee`:

```
{"c":1,"i":0,"m":"e2e4","o":"00112233445566778899aabbccddeeff","off":3600,"ok":1,"ord":1793836805123,"p":0,"s":3,"set":"0f0e0d0c0b0a09080706050403020100","sh":2,"t":"move_attempted","ts":1793836805123}
```

A level-1 hint at ply 2 (`origin_seq` 4, `ts_ms` 1793836808990, `ord` 1793836809000), 217 bytes,
SHA-256 `d978a0c0f2bf34e290ac3004de5937beab5d2e328ed1c688b02333de542f02f2`:

```
{"c":1,"d":{"hint":1},"i":0,"m":"g1f3","o":"00112233445566778899aabbccddeeff","off":3600,"ok":0,"ord":1793836809000,"p":2,"s":4,"set":"0f0e0d0c0b0a09080706050403020100","sh":2,"t":"move_attempted","ts":1793836808990}
```

A tiny save of device `Test` (app 0.12.0, exported at 1793836860000, offset 3600): one event,
the `cycle_started` of a halving run (`origin_seq` 1, `ord` = `ts_ms` = 1793836800000), whose
`events.jsonl.zst` content is this line (218 bytes, SHA-256
`2f561f7bb9cb0f7267564f3f020b13298dbbca5c613384871d10e9c689de2f16`):

```
{"c":1,"d":{"program_cycle":1,"strategy":{"kind":"halving"}},"o":"00112233445566778899aabbccddeeff","off":3600,"ord":1793836800000,"s":1,"set":"0f0e0d0c0b0a09080706050403020100","t":"cycle_started","ts":1793836800000}
```

one known set (267 bytes, SHA-256 `deca1d27096557cde736c98f9bca0a2a1dc39e09ae8c8fcbb55c5193be1836aa`):

```
{"digest":"1111111111111111111111111111111111111111111111111111111111111111","first_seen_ms":1793836799000,"lines_digest":"2222222222222222222222222222222222222222222222222222222222222222","name":"Test set","puzzle_count":10,"set":"0f0e0d0c0b0a09080706050403020100"}
```

no tombstones or endgame rows (empty contents, SHA-256 `e3b0c442…b855`), settings `{}` (3 bytes
with the `\n`), no `openings.json` and no files. Its `manifest.json` is this line, 916 bytes,
SHA-256 `e239aecdcf19901ba4a14bfbbb6b5be258a2b40f2fc9ed83885dba5eba6c4816`:

```
{"app_version":"0.12.0","counts":{"endgame_rows":0,"events":1,"files":0,"known_sets":1,"tombstones":0},"created_ms":1793836860000,"device":{"id":"00112233445566778899aabbccddeeff","name":"Test"},"format":1,"max_seq":{"00112233445566778899aabbccddeeff":1},"members":{"endgames.jsonl.zst":{"sha256":"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855","size":0},"events.jsonl.zst":{"sha256":"2f561f7bb9cb0f7267564f3f020b13298dbbca5c613384871d10e9c689de2f16","size":218},"known_sets.jsonl.zst":{"sha256":"deca1d27096557cde736c98f9bca0a2a1dc39e09ae8c8fcbb55c5193be1836aa","size":267},"settings.json":{"sha256":"ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356","size":3},"tombstones.jsonl.zst":{"sha256":"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855","size":0}},"schema_version":6,"sets":{"0f0e0d0c0b0a09080706050403020100":{"events":1,"solved":0}},"utc_offset_s":3600}
```

Those are format 1, which readers still read. In **format 2**, an endgame attempt (`origin_seq`
5, `ord` = `ts_ms` = 1793836900000, offset 3600, position `8899aabbccddeeff0011223344556677`,
target win, orientation 1, seed 123456789, mode normal, rated, success by chance, position rating
1450, user rating 1000, 12 user moves, 83 s, threshold 85) is this line, 348 bytes with its `\n`,
SHA-256 `101390cfef62f50f2961f2874c13ab81655871ecb398793f6836b0cbeedffa58`:

```
{"duration_ms":83000,"mode":"normal","o":"00112233445566778899aabbccddeeff","off":3600,"ord":1793836900000,"orientation":1,"outcome":"success","position":"8899aabbccddeeff0011223344556677","position_rating":1450,"rated":1,"reason":"chance","s":5,"seed":123456789,"target":"win","threshold":85,"ts":1793836900000,"user_moves":12,"user_rating":1000}
```

The tiny save above in format 2 (app 0.13.0, exported at 1793836960000, offset 3600), with the same
event, known set, settings and no tombstones, plus that attempt as its `endgame_attempts.jsonl.zst`
content, has this `manifest.json`, 930 bytes, SHA-256
`833ec48455a4013d5c31ffea36f0f3e926237ff41ad75a5022e71dfa76193572`:

```
{"app_version":"0.13.0","counts":{"endgame_attempts":1,"events":1,"files":0,"known_sets":1,"tombstones":0},"created_ms":1793836960000,"device":{"id":"00112233445566778899aabbccddeeff","name":"Test"},"format":2,"max_seq":{"00112233445566778899aabbccddeeff":5},"members":{"endgame_attempts.jsonl.zst":{"sha256":"101390cfef62f50f2961f2874c13ab81655871ecb398793f6836b0cbeedffa58","size":348},"events.jsonl.zst":{"sha256":"2f561f7bb9cb0f7267564f3f020b13298dbbca5c613384871d10e9c689de2f16","size":218},"known_sets.jsonl.zst":{"sha256":"deca1d27096557cde736c98f9bca0a2a1dc39e09ae8c8fcbb55c5193be1836aa","size":267},"settings.json":{"sha256":"ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356","size":3},"tombstones.jsonl.zst":{"sha256":"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855","size":0}},"schema_version":7,"sets":{"0f0e0d0c0b0a09080706050403020100":{"events":1,"solved":0}},"utc_offset_s":3600}
```

Those are format 2, which readers still read (without its member 6: no puzzle attempts). In
**format 3**, a rated-puzzle attempt (`origin_seq` 6, `ord` = `ts_ms` = 1793836950000, offset
3600, pool `5c1f0f7e9d0a4b8ea6f42f3c8f1d7a91`, puzzle 4242, mode hard, rated, failure by mistake,
puzzle rating 1180, user rating 1030, 21 s) is this line, 271 bytes with its `\n`, SHA-256
`bdb5bf928df28af0fdb88edc7483d451b2ec9395acbfc0672d9466d0f6c0f3e7`:

```
{"duration_ms":21000,"i":4242,"mode":"hard","o":"00112233445566778899aabbccddeeff","off":3600,"ord":1793836950000,"outcome":"failure","pool":"5c1f0f7e9d0a4b8ea6f42f3c8f1d7a91","puzzle_rating":1180,"rated":1,"reason":"mistake","s":6,"ts":1793836950000,"user_rating":1030}
```

The tiny save in format 3 (app 0.14.0, schema 8, exported at 1793836960000, offset 3600), with the
format-2 tiny save's records plus that attempt as its `puzzle_attempts.jsonl.zst` content, has this
`manifest.json`, 1,067 bytes, SHA-256
`032d9b519cc2ceea6c30196c145e1ea83dbb42780d8f610b7d978328865f9f06`:

```
{"app_version":"0.14.0","counts":{"endgame_attempts":1,"events":1,"files":0,"known_sets":1,"puzzle_attempts":1,"tombstones":0},"created_ms":1793836960000,"device":{"id":"00112233445566778899aabbccddeeff","name":"Test"},"format":3,"max_seq":{"00112233445566778899aabbccddeeff":6},"members":{"endgame_attempts.jsonl.zst":{"sha256":"101390cfef62f50f2961f2874c13ab81655871ecb398793f6836b0cbeedffa58","size":348},"events.jsonl.zst":{"sha256":"2f561f7bb9cb0f7267564f3f020b13298dbbca5c613384871d10e9c689de2f16","size":218},"known_sets.jsonl.zst":{"sha256":"deca1d27096557cde736c98f9bca0a2a1dc39e09ae8c8fcbb55c5193be1836aa","size":267},"puzzle_attempts.jsonl.zst":{"sha256":"bdb5bf928df28af0fdb88edc7483d451b2ec9395acbfc0672d9466d0f6c0f3e7","size":271},"settings.json":{"sha256":"ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356","size":3},"tombstones.jsonl.zst":{"sha256":"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855","size":0}},"schema_version":8,"sets":{"0f0e0d0c0b0a09080706050403020100":{"events":1,"solved":0}},"utc_offset_s":3600}
```

Those are format 3, which readers still read (without its member 7: no mistake rows). In
**format 4**, the `missed` row that attempt's failure writes (`origin_seq` 7, `ts_ms`
1793836950000, `ord` 1793836950001, offset 3600, set `5c1f0f7e9d0a4b8ea6f42f3c8f1d7a91` — the
pool's — puzzle 4242, mode rated) is this line, 178 bytes with its `\n`, SHA-256
`d31d2638681c359d2dbd76e1de1fc445f17c8e3964557407765ad1ad18f30a36`:

```
{"i":4242,"kind":"missed","mode":"rated","o":"00112233445566778899aabbccddeeff","off":3600,"ord":1793836950001,"s":7,"set":"5c1f0f7e9d0a4b8ea6f42f3c8f1d7a91","ts":1793836950000}
```

The tiny save in format 4 (app 0.15.0, schema 9, exported at 1793836960000, offset 3600), with the
format-3 tiny save's records plus that row as its `mistakes.jsonl.zst` content, has this
`manifest.json`, 1,190 bytes, SHA-256
`1d770f0f8fd0f488ff54cc5aaf7db4187f82235294b698a28693991ab6e13d68`:

```
{"app_version":"0.15.0","counts":{"endgame_attempts":1,"events":1,"files":0,"known_sets":1,"mistakes":1,"puzzle_attempts":1,"tombstones":0},"created_ms":1793836960000,"device":{"id":"00112233445566778899aabbccddeeff","name":"Test"},"format":4,"max_seq":{"00112233445566778899aabbccddeeff":7},"members":{"endgame_attempts.jsonl.zst":{"sha256":"101390cfef62f50f2961f2874c13ab81655871ecb398793f6836b0cbeedffa58","size":348},"events.jsonl.zst":{"sha256":"2f561f7bb9cb0f7267564f3f020b13298dbbca5c613384871d10e9c689de2f16","size":218},"known_sets.jsonl.zst":{"sha256":"deca1d27096557cde736c98f9bca0a2a1dc39e09ae8c8fcbb55c5193be1836aa","size":267},"mistakes.jsonl.zst":{"sha256":"d31d2638681c359d2dbd76e1de1fc445f17c8e3964557407765ad1ad18f30a36","size":178},"puzzle_attempts.jsonl.zst":{"sha256":"bdb5bf928df28af0fdb88edc7483d451b2ec9395acbfc0672d9466d0f6c0f3e7","size":271},"settings.json":{"sha256":"ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356","size":3},"tombstones.jsonl.zst":{"sha256":"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855","size":0}},"schema_version":9,"sets":{"0f0e0d0c0b0a09080706050403020100":{"events":1,"solved":0}},"utc_offset_s":3600}
```

These vectors MUST be covered by unit tests, together with round trips (export, read, the same
records; the same data, the same bytes), reading the format-1 tiny save (its endgame member
ignored), the format-2 tiny save (no puzzle attempts or mistake rows) and the format-3 tiny save
(no mistake rows), and a rejection test for each rule of §16.6.

### 16.8 Backups

Kept in `user_data_dir/backups/` (§4.1), created when first needed. `{stamp}` is the clock's UTC
time as `YYYYMMDDTHHMMSSZ`; a name that exists gets `-2`, `-3`, … before its extension, and an
automatic backup takes a number past those of every automatic backup with its stamp, whatever its
kind, so two made in one second never tie. *Newest* is by stamp, then number.

- **Before a migration** (§5.2): `trainer-v{old version}-{stamp}.sqlite3`, a copy made with
  SQLite's backup API before the first pending migration of an on-disk database with
  1 ≤ `user_version` < the app's; the copy is one self-contained file (rollback journal, not
  WAL). The newest 3 `trainer-v*-*.sqlite3` are kept, older ones
  deleted. If the copy cannot be written, nothing is migrated and the app shows the startup
  failure (§8).
- **Automatic backups**: `before-restore-{stamp}.wpsave`, `before-merge-{stamp}.wpsave` and
  `before-undo-{stamp}.wpsave`, a full export (§16.9) of this device's state, made by a restore,
  merge or undo before it changes anything. The newest 10 `before-*.wpsave` are kept, older ones
  deleted once a new one is written. If the backup cannot be written, the operation does not
  happen (reported).

Nothing else in the folder is written or deleted.

### 16.9 Export

*Card: export, restore, undo core (M1).* "Export…" (§8) writes this device's save file:

- The database part — `sync_meta`, the events, the endgame and puzzle attempts and the mistake
  rows in log order, the known sets and tombstones — is read in one read transaction, so it is
  consistent; then the settings,
  `openings.json` with its modification time and the files (§16.5) are read. Events appended
  meanwhile are simply not in the file.
- Each file is taken under its NFC-normalised name (a name stored decomposed, as on HFS+, is
  the same name). Left out, each a reported problem, the export going on: a file that cannot be
  read, is above 256 MiB, has a name that is not portable, or has the same name (§16.4) as another (the first
  by code point is kept); an `openings.json` that does not parse.
- A save that would need ZIP64 (more than 65,535 members, or 4 GiB) is not written (reported).
- The file is written to a hidden temporary file in the destination folder, read back by §16.6
  (a failure is reported, the temporary file deleted and the destination left as it was), then
  moved over the destination with `os.replace`.
- Default name: `Chess Trainer {device name} {YYYY-MM-DD}.wpsave` (today's local date, not
  shifted by the rollover hour), each character not allowed in a portable name replaced by `_`.
- It runs in a worker thread with its own database connection; the app stays usable. The result
  names the file and its size, with any problems.

### 16.10 Preview

Before a restore, merge or undo, the file is read (§16.6) and the operation planned without
changing anything. The preview dialog shows:

- **Source**: the device's name ("this computer" when its id is this device's), when the file was
  exported (`created_ms` in this computer's local time) and the app version that wrote it.
- **Per set** with events in the file or here (named from the file's known sets, else this
  computer's): events and solves (`puzzle_solved` events) in the file and on this computer; for a
  merge, the events and solves it adds.
- **Files**: those to be added, replaced and (merge) added under another name or kept as they are
  here (a different or older version), by folder.
- **Endgame attempts**: attempts in the file and on this computer; for a merge, the attempts it
  adds.
- **Restore and undo**: "This computer has *n* events that are not in the file" — the events in
  this computer's database, of any origin, whose `(origin, origin_seq)` the file lacks, per set,
  and likewise its endgame attempts — which the restore removes (they stay in the automatic
  backup).
- **Merge**: each tombstone it would apply ("Erase data on *date*", "A training cycle of *set*
  deleted on *date*", the date from its `ord` in this computer's local time) with the number of
  this computer's events and endgame attempts it deletes, marked as a warning when that is not
  zero; whether the opening folders and pins are replaced; events it
  leaves out (§16.12); the file's events and endgame attempts it does not bring back because a
  stored tombstone covers them (§16.3); and a check box "Also use this file's settings" (unchecked).

A refusal (§16.11, §16.12) is shown instead, with only Close. A merge that would change nothing
says "Nothing new in this file." with only Close (the source, events left out and notes still
shown), and writes nothing (no backup either). The
buttons are **Restore** (or **Undo**) and **Cancel**, Cancel the default; **Merge** and
**Cancel**, Merge the default.

### 16.11 Restore

*Card: export, restore, undo core (M1).* "Restore from backup…" (§8) replaces this device's data
with a save file's: the way to move to a new computer, or back to a backup.

**Refused**, with only Close:

- *Newer format* or *newer schema* (§16.6): "This file was saved by a newer version of Chess
  Trainer (*version*). Update the app on this computer, then try again."
- *Newer bundled set*: the file's known sets record a bundled set or opening (§4.2, §14.2) of
  this app in a version this app's copy does not keep (§3.7: other lines, or fewer): the same
  message.
- *Copied data*: the file has an event, endgame attempt or tombstone of this device's origin with
  `origin_seq ≥ next_seq`, or one with the identity `(origin, origin_seq)` of a local event,
  endgame attempt or tombstone but
  other content (any other column, `sh` compared by identity), so another installation uses
  this device's identity: "This file comes from a
  computer whose data was copied from this one, so their progress cannot be told apart. On that
  computer, export a save file, quit the app, delete `trainer.sqlite3` from its data folder,
  start the app and restore the save file there." (A fresh database gets a new `device_id`.)

**Steps**, after the preview (§16.10) is confirmed:

1. The solving view is stopped, as Erase data does (§8): a puzzle in progress is left unfinished
   (§7 rule 8).
2. Automatic backup `before-restore-{stamp}.wpsave` (§16.8).
3. **Files**: each `files/` member is written into its folder (hidden temporary file +
   `os.replace`), replacing a local file of the same name (§16.4; the local spelling is kept);
   local files the save does not hold are kept. `openings.json` (when the save has it) is written
   from its `document`, then given `modified_ms` as its modification time; a document that is
   not valid (§14.7), or a local `openings.json` that is not loaded (§14.7, never overwritten),
   leaves the local file as it is (reported).
4. **Database**, one transaction that lifts and restores the delete trigger (§5.1): every event
   is deleted and the `events` sequence reset; the file's events are inserted in log order (new
   ids from 1, each `sh` mapped to the presentation's new id), leaving out any covered by the
   file's tombstones (§16.3; a valid file has none); every endgame attempt is deleted and the
   file's are inserted in log order (none from a format-1 file); `known_sets` and
   `sync_tombstones` are replaced by the file's. `sync_meta` keeps the device's `device_id`, name
   and `merged:` keys; `next_seq` is raised above every `origin_seq` of this device's origin
   stored (after the *copied data* check there is nothing to raise), never lowered. The file is
   vacuumed.
5. **Settings**: the file's synced settings plus this device's device-local ones (§9.1) are
   written atomically as the settings file.
6. **Afterwards** the app does what Erase data does (every view rereads the log, §8), rescans the
   sets and openings (the solving view takes its set's or opening's file as rescanned, which
   step 3 may have replaced with another version), and reloads and applies the settings.

A failure after step 2 stops the restore and is reported with the note that "Undo last restore
or merge" (§16.13) brings back the state before it.

### 16.12 Merge

*Cards: tombstones and merge core, merge UI (M2).* "Merge from another device…" (§8) adds another
device's progress to this one's. It is refused for the same reasons as a restore (§16.11). After the
preview is confirmed: the solving view is stopped, the automatic backup
`before-merge-{stamp}.wpsave` is written (§16.8), then:

- **Files**, each written as in §16.11 step 3:
  - *Sets and openings* (`files/sets/`, `files/openings/`): each is decoded (§3; an opening
    checked as §14.1); one that does not decode is skipped (reported). By set id: a set no local
    file of that folder loads (§4.2, §14.2) is added under its name, numbered as §4.2 *Add* if
    the name is taken (one bundled with this app is never added: the app has it); a *newer
    compatible version* of the local file — it keeps the local version's lines and has more of
    them, which only an opening can (lines appended, §3.7) — replaces it; otherwise the local
    file is kept (and reported if their lines differ: another or an older version).
  - *Analyses*: a missing name is added; the same bytes change nothing; different bytes under the
    same name are added as `{stem} (from {device name}).pgn` (the device name's characters not
    allowed in a portable name replaced by `_`, and cut to 100 bytes of UTF-8), numbered ` (2)`,
    … if that name holds other bytes — nothing is added when one of those names holds the same
    bytes. A name made here (this one, or a set's numbered one) is NFC-normalised and its stem
    cut a character at a time until it is at most 255 bytes, so it stays portable (§16.4).
  - *Reports*: one whose id is missing locally is added; others are kept.
  - *Folder icons*: missing ones are added; when `openings.json` is replaced (below), the save's
    icons replace the local ones too.
  - `openings.json` replaces the local one when that is missing or older (the file's
    `modified_ms` is greater than the local file's modification time); it is written from its
    `document`, then given `modified_ms` as its modification time. A document that is not valid
    (§14.7), or a local file that is not loaded, is left as it is (reported).
- **Database**, one transaction:
  - *Known sets*: a row missing locally is inserted as the file has it; a row with the local
    digest changes nothing (a local `lines_digest` of `NULL` takes the file's); a row with another
    digest is taken (digest, lines digest, name and count; `first_seen_ms` kept) only when the
    save's file of that set is a newer compatible version of the local row's (above: it replaces
    the local file, or it is added and keeps the lines the row records and has more); otherwise
    the local row stays (register_set's rules, §3.7: an incompatible version is kept local and
    reported, unless it is a bundled set's or its file was reported already).
  - *Tombstones*: those not stored here are stored and applied (§16.3), in log order.
  - *Events*, in log order: one whose identity is here already changes nothing; one covered by a
    stored tombstone is skipped, and so is one whose presentation was skipped; a puzzle event whose
    `puzzle_index` is not below the local set's puzzle count is skipped, reported per set (a
    newer version of the set on the other device; merging again once this computer has it brings
    them); every other event is inserted with a new local id, its `sh` mapped to the local id of
    `(origin, sh)`.
  - *Endgame attempts*, in log order: one whose identity is here already changes nothing; one
    covered by a stored tombstone is skipped; every other is inserted with a new local id. (A
    format-1 file brings none: its endgame rows are ignored.)
  - `merged:<device id>` becomes the file's `created_ms` if greater.
  - The file is vacuumed if anything was deleted.
- **Settings** only when "Also use this file's settings" is ticked, as §16.11 step 5.
- Afterwards as §16.11 step 6; a failure as there.

**Removals are not propagated** (DESIGN §14): a set or opening file removed (§4.2), or an analysis
or report deleted, on one device comes back with the next merge from a device that still has it.
Removing a set does archive its run (`run_archived`, reason `set_removed`, §5.4), an event that
does propagate: the other device's History shows the run as "Set removed" though the file is
still there.

Merging the same file again changes nothing ("Nothing new in this file."). Merging files in any
order gives the same events, endgame attempts and tombstones (DESIGN §5).

### 16.13 Undo

*Card: export, restore, undo core (M1).* "Undo last restore or merge" (§8) is enabled while the
newest automatic backup (§16.8) is a `before-restore-*` or `before-merge-*` one; its tooltip says
which operation and when. It restores that backup as §16.11 does — preview (what is lost: the
merged events, and anything recorded since), backup `before-undo-{stamp}.wpsave`, replace — so
the newest backup is then a `before-undo` one and Undo is disabled until the next restore or
merge (the `before-undo` backup can be restored with "Restore from backup…"). As in any restore,
files the save does not hold are kept: files a merge added stay.

### 16.14 Transfer folder

*Card: transfer folder (M3).* The `transfer` setting (§9.1, device-local) names a folder shared
between the devices (a cloud drive, a USB stick); every device keeps its own file there and offers
the others' for merging.

- **This device's file** is `{slug}-{first 8 hex digits of device_id}.wpsave`. The slug is the
  device name NFKD-normalised, combining marks removed, lower-cased, each run of characters other
  than `a`–`z` and `0`–`9` replaced by `-`, `-` trimmed at both ends, cut to 32 characters (and
  trimmed again); empty: `device`. "Ben’s MacBook Pro" → `ben-s-macbook-pro-00112233.wpsave`.
  It is exported (§16.9) to that name on quit (while `export_on_quit` is true) and by "Sync now".
  After a rename the old file stays; it is recognised as this device's by its manifest and skipped.
- **Offers**, on startup and by "Sync now": every other `*.wpsave` in the folder (extension any
  case, not dot files) whose manifest names another device and has *something new* — an origin
  whose `max_seq` exceeds the largest `origin_seq` this device holds of it (events, endgame
  attempts and tombstones), or a `created_ms` above `merged:<its device id>` (absent: any) — is read in a worker
  thread and planned (§16.10). A file whose plan changes nothing is remembered as merged
  (`merged:<device id>` = its `created_ms`) and not offered; one whose merge is refused (§16.11:
  a newer bundled set, copied data) is skipped like an unreadable file (below); the others are
  offered one at a time, oldest `created_ms` first: "Merge progress from *device* (exported
  *when*)?" with the merge preview (§16.10), **Merge** (the default) and **Not now** (also closing
  the dialog). Merge merges as §16.12 (its automatic backup, Undo); the files not offered yet are
  then planned again before the next is offered, since what was merged may be in them too. Not now
  changes nothing, so the file is offered again next time (the next startup or "Sync now", not
  again in the same round). Nothing is merged without the user's yes.
- **Startup** offers are the one merge outside the Data tab: they are shown once the main window
  shows the home screen (if the user has left it by the time they are ready, when it next shows),
  so never during a puzzle.
- **Sync now** (Data tab) offers first, merging what the user accepts, then writes this device's
  file, so it holds what was just merged. Pressed while startup offers wait for the home screen,
  it offers them at once. The transfer folder's reading, merges and export run in the Data tab's
  worker, one operation at a time with its own (§8).
- **Quitting** (§8): after the worker threads have stopped (a running restore or merge is waited
  for, never cancelled), the window says "Saving progress to the transfer folder…" while the
  export runs; a failure (the folder missing included) is shown with OK, then the app quits. The
  window waits 5 s at most: an export still running then is logged and left to finish on its own
  (the process waits for it as for any worker, §8), the next export catching up. Nothing is
  exported while a restore or merge still runs after its wait (logged). A missing folder is never
  created, here or by "Sync now".
- Files that cannot be read (half-synced, damaged, a newer version) are skipped, logged, and listed
  in the Data tab's transfer status; an unreadable or missing folder is shown there too. That
  status says when this computer last wrote its file there (the `created_ms` of its file under
  its current name), what a round is doing, and whose progress the last round merged. The files
  skipped are the last round's, but whether the folder is there is looked at again (not as a
  round: nothing is offered or written) whenever the tab is shown and when the app becomes
  active, so a drive plugged in or unplugged since shows at once.

### 16.15 Problems

Every failure is a value the UI shows (with the technical detail where it helps, §8.1), never an
exception reaching it; each is logged:

- *Not a save file or damaged* (§16.6, with the rule that failed and the member);
- *Newer version* (§16.11): newer format, newer schema, newer bundled set;
- *Copied data* (§16.11, §16.12);
- *Backup failed* (§16.8): the operation did not happen;
- *Cannot read or write* a file or folder (an `OSError`, naming the path);
- per item, the operation going on: a file left out of an export (§16.9); a set or opening that
  does not decode, has different lines or is an older version (§16.12); events left out (§16.12);
  an `openings.json` left as it is (§16.11, §16.12);
- the transfer folder's unreadable files and folder (§16.14).

### 16.16 Versioning and automatic sync

- `format` versions the container, the member list and the record layouts: any change to them
  bumps it, and readers refuse a file of a higher format. Within a format, records and the
  manifest may gain keys that older readers can safely ignore. **Format 2** (rated endgames)
  replaced member 5, `endgames.jsonl.zst` (the themed trainer's statistics), by
  `endgame_attempts.jsonl.zst`, and `counts.endgame_rows` by `counts.endgame_attempts`. Readers
  read format 1 as written then, ignoring its member 5 (§16.5): restoring or merging such a file
  brings no endgame data, as migration 7 keeps none locally. Apps before format 2 refuse format-2
  files as *newer format*. **Format 3** (rated puzzles) added member 6,
  `puzzle_attempts.jsonl.zst`, and `counts.puzzle_attempts`; readers read format 2 as a file
  without puzzle attempts, and apps before format 3 refuse format-3 files as *newer format*.
  **Format 4** (Correct mistakes) added member 7, `mistakes.jsonl.zst`, and `counts.mistakes`;
  readers read format 3 as a file without mistake rows, and apps before format 4 refuse format-4
  files as *newer format*.
- `schema_version` versions what the event log may hold. A migration after which the log may hold
  something a schema-6 reader rejects (an event type, a strategy kind, a meaning of `data`) makes
  writers record its version, so older apps refuse those files (*newer schema*). Migration 7
  (schema 7) let the log hold endgame attempts; its files are format 2. Migration 8 (schema 8)
  let it hold rated-puzzle attempts; its files are format 3. Migration 9 (schema 9) let it hold
  mistake rows; its files are format 4. Readers accept schema 6 (format 1), 7 (format 2), 8
  (format 3) and every version from 9 up to their own (format 4); how a file of an older version
  is read is specified with each later migration.
- **M4** (direction only, DESIGN §13): automatic background sync over the same files — each device
  keeps its own save file in the shared folder and merges the others' without asking, which the
  union merge (idempotent, any order) and tombstones already allow. Until then nothing merges
  without the user's yes, and settings are not merged key by key.

## 17. Rated puzzles

Rated puzzles serve single puzzles from a bundled pool at the user's own puzzle rating, outside
any Woodpecker training cycle; a fixed-rating practice serves them at a chosen rating without
touching the rating. The pool, selection and rating mirror rated endgames (§12) where they can.

### 17.1 Decisions

1. **A bundled pool, Lichess's ratings trusted.** No rating of our own is computed for a puzzle.
2. **One puzzle rating**, Glicko-2 from 1000, separate from the endgame rating, derived from the
   attempts and never stored (§17.5).
3. **Modes as rated endgames**: Normal, Hard and Harder aim at the rating plus 0, 150 and 300.
4. **Strict solving** (§7): only the encoded line counts. The first wrong move decides.
5. **No timer, no daily goal, no statistics page** (a statistics page may come later).
6. **No perceived repetition**: the pool is large enough that a puzzle is practically never
   served twice; it is technically possible once everything near the rating has been served.

### 17.2 The pool

`resources/puzzles/rated_pool.wpset`, a `.wpset` (§3) with a fixed set id, built by
`scripts/build_rated_puzzle_pool.py` from `lichess_db_puzzle.csv.zst` (CC0-1.0; its SHA-256 in
the `source_sha256` metadata). The build keeps puzzles with rating 400–2999, rating deviation
≤ 80, popularity ≥ 80 and at least 500 plays; drops a puzzle where a move other than the solution
also mates (as the default set, §10.4); buckets the rest into bands of 50 rating points and takes
up to 2,000 per band, in the order of a seeded SHA-256 of the puzzle id, so one CSV always gives
the same pool. The pool is sorted by rating, then Lichess id, one section per band (labelled
`1500-1549`), every puzzle with its Lichess rating and no themes. The published pool's lines are
immutable under its set id (§3.7); `--check` verifies the bundled file reads, has the set id and
is sorted. The current pool holds 77,397 puzzles (1.6 MB); bands 700–2549 are full, the bands
at the ends thinner.

The pool is not a library set (§4.2): it is never listed, trained in cycles, registered in
`known_sets` or offered for free play. Its puzzles failed in rated puzzles or practice may be
corrected (§7.5), from the card's third row (§17.6). It is read once per run, in a worker thread, when the home
screen's Rated puzzles section is first shown (§17.6; the About dialog's credit, §9.3, takes it
from there, waiting for that read if it is still going). A pool that does not read is logged, and
the section says so (§17.6). A puzzle is identified as `(pool set id, index)`.

### 17.3 An attempt

A run of rated puzzles or practice plays on the solving page as free play does (§7.3), one
puzzle after another (Next, or autoplay with the puzzles' choice, §7 rule 6), with the puzzle's
rating shown (§8):

- The **decision** is the first of: a wrong move (failure, `mistake`), a hint (failure, `hint`),
  **Show solution** (failure, `hint`; asked before the setup move has been played, the failure is
  decided as the puzzle is shown, timed 0), or solving the line without any of these (success,
  `solved`). A row that cannot be written stops the puzzle with the reason, as in training. The attempt's row (§5.4) is written then; with a failure, in the same transaction, the puzzle's `missed` row of the mistakes log (mode `rated`, or `practice` in practice; §5.4 *Mistakes*). After a failure play goes on until the line
  is solved or shown; nothing more is recorded. Leaving before the decision records nothing.
- Recorded: the pool and puzzle index, the mode, the rated flag, outcome and reason, the puzzle's
  rating, the rating it was served at, and the time from the setup move to the decision (pauses
  left out, §7.4).

### 17.4 Selection

`rated_puzzles/picker.py` chooses the next puzzle (pure: the pool's ratings, the attempt rows, a
random source):

- **Modes**: *Normal*, *Hard* and *Harder* are rated and aim at the user's shown rating (not
  limited to 600–2600 as an endgame rating is for Maia-3, §12.11) plus 0, 150 and 300; *Practice* aims at a rating the user
  chooses (600–2600, steps of 25) and is not rated. The target is clamped to the pool's ratings.
- **Window**: puzzles within 50 of the target, widened by 50 at a time while it holds no puzzle
  that has never been served (has no attempt row of the pool), up to ±300; one of those is chosen
  uniformly. Only when none is that near, the least recently served puzzle of the narrowest
  non-empty window is served again. The puzzle just played is never served straight again while
  another is in reach.

### 17.5 The rating

Glicko-2 over the attempts with `rated = 1`, in log order, with exactly the parameters and rules
of the endgame rating (§12.11: start 1000, RD 350, volatility 0.06, τ = 0.5; one rating period per
attempt against the puzzle's rating with RD 100; idle growth; RD 45–350; provisional, `1000?`,
while RD > 110), computed by the same code over the puzzle attempts.

### 17.6 The page

The home screen's **Rated puzzles** section (§8; `ui/rated_puzzles_section.py`), title "Rated
puzzles", holds one card with three rows (styled as the Puzzle sets table):

- **Puzzle rating**: the user's rating (provisional marked; the RD as a tooltip), once there is
  one (best at least 1) the rated-puzzle streak (§5.5) under the caption ("Streak *n* · best *b*"
  or "Streak *n* · new best!", muted, with a tooltip saying practice does not count), a compact
  Normal / Hard / Harder segmented selector (Normal first; kept for the run of the app) and a round play button that
  opens a run in that mode.
- **Practice at a fixed rating** ("Not rated: puzzles at or near the rating you choose."): a spin
  box (600–2600, steps of 25; it follows the rating, rounded to the steps, until the user changes
  it in that run) and a play button that opens a practice run at that rating.
- **Correct mistakes**: a muted hint with the pool's puzzles to correct (§5.5; "*n* to correct",
  "Nothing to correct" at 0), read once the pool has read (it needs the pool's size) and again
  whenever the home screen is, and a play button (tooltip "Correct the rated puzzles you missed")
  that starts a Correct mistakes session of the pool (§7.5), or with nothing to correct shows the
  "No mistakes to correct" popup. The endgame page's card (§12.14) has no such row.

On the solving page a run is labelled "Rated puzzles · *mode*" or "Practice · *rating*"; the panel
counts the puzzles played and, after each decision, says "Solved" or "Failed" with, in a rated
mode, the new rating and its change (e.g. "Failed · rating 987 (−13)"); in a rated mode (not in
practice) a last line gives the rated-puzzle streak as on the card, from the first puzzle on
("Streak 0 · best 0"), so a new best shows the moment it is reached. The puzzle's rating is
shown ("Rated 983"); its place in the pool, the About button, the analysis button and free play's
note are not. Back returns to the home screen, which
reads the rating, the streak and the count of mistakes afresh.

The section reads the pool (§17.2) in a worker thread when first shown, as the endgame page checks
its pool (§12.14). Until it has read, the three play buttons are disabled and the section says "Loading
the puzzles…"; a pool that does not read keeps them disabled and shows "Rated puzzles are
unavailable", the reason and a request to reinstall the app. Closing the window waits briefly
for a read still going.

---

## 18. Update check

The app can tell the user that a newer version has been released. It never downloads or installs
anything: the user downloads the new build from the release page, as they installed this one.

### 18.1 Releases

Releases are published on one GitHub repository, `chess_trainer.RELEASES_URL`
(`https://github.com/<owner>/<repository>`, set in code; a trailing `/` or `.git` is ignored).
Each release is tagged with the version it ships, `__version__` with or without a leading `v`
(`v0.18.0`, `0.18.0`); its assets are the builds of §11. An empty `RELEASES_URL` means no update
check at all: no question, no *Updates* section, no request.

A **version** is one to four numbers separated by dots, optionally followed by a pre-release
stage: `-alpha`, `-beta` or `-rc`, each optionally numbered (`-beta.2`, `-rc1`; no number is 0).
`__version__` is one too (`0.19.0`, `0.20.0-beta`). Versions compare by their numbers, padded with
zeros to four (`0.18` and `0.18.0` are the same), then by stage: `alpha` < `beta` < `rc` < no
stage, then by the stage's number. So `0.19.0-beta` < `0.19.0-beta.2` < `0.19.0-rc1` <
`0.19.0` < `0.19.1-beta`. A **pre-release** is a release GitHub flags as one or whose tag has a
stage. While the app is tested with beta builds, `updates.INCLUDE_PRERELEASES` is true and
pre-releases are offered like any release; turning it off ignores them.

### 18.2 A check

A check is one `GET https://api.github.com/repos/<owner>/<repository>/releases?per_page=10`
(the repository's ten most recent releases, newest first), with the User-Agent
`chess-trainer/{version}`, `Accept: application/vnd.github+json` and a 15 s timeout. It sends
nothing about the user (no username, no email, no settings). The answer is untrusted (§4.2):

- the latest release is the highest version (§18.1) among the listed releases whose `tag_name`
  is a version (optionally after a `v`), leaving out drafts, and pre-releases unless
  `INCLUDE_PRERELEASES`; an entry that is not a release with a version tag is skipped;
- an empty list, 404 (no such repository) and a list of only drafts or left-out pre-releases
  count as "no release": an answer;
- 403 and 429 are *rate limited*; no answer (offline, DNS, timeout, TLS, any other HTTP status)
  is a *connection* failure; an answer over 1 MiB, not JSON, not a list, or with no release
  tagged with a version (and some entry that is not) is a *bad response*. Each is logged and
  shown in the *Updates* section; none is an exception.

A release is newer when its version compares greater than `__version__`'s (§18.1).

Only `updates.py` (the check, Qt-free) and `ui/updates.py` (the monitor) reach this code, and
`urllib` is imported only when a check runs (a test enforces the first).

### 18.3 When the app checks

- **First launch**: when the app has a releases repository and `updates.prompt_shown` is false,
  after the language picker (§8.1) and before the window shows, a question: "Check for updates?"
  — the app can check once a day whether a newer version has been released, asking GitHub with
  only its name and version — with **Check automatically** (the default button) and **Don't
  check** (also Escape and closing the box). The answer is `updates.check`; `prompt_shown`
  becomes true either way, so it is asked once per device (also once after updating from a
  version without update checks).
- **Automatically**, only while `updates.check` is true: when the window first shows and then
  every hour while it is open, a check runs if none got an answer in the last 24 hours
  (`last_check_ms`; a clock that went back also counts as due). Turning the toggle on (Apply)
  checks at once if one is due. A check that got no answer does not count: the next one tries
  again.
- **Check now** in Settings > General > *Updates* checks at once, also with automatic checks
  off.

One check runs at a time, in a worker thread; its result reaches the window through a slot.
Closing the window stops further checks and leaves one still waiting for GitHub to end on its
own (§8, Quitting).

### 18.4 The result

An answer is recorded: `last_check_ms` becomes now and `latest_tag` the release's tag when it is
newer than this version, else `null`. A failure records nothing and keeps what was known. While a
newer release is known — from this session's check, or `latest_tag` at start when it is still
newer than the running version (after the user installs it, it no longer is, and it is
forgotten at the next answer) — the sidebar's gear carries its dot (§8) and Settings > General >
*Updates* names the version and offers **Download…**, which opens
`<RELEASES_URL>/releases/tag/<tag>`. Nothing pops up.

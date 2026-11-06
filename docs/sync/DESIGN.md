# Save files and device merging — design

Moving the user's progress between computers: a manual save file first, merging next, then a
shared transfer folder, and eventually automatic sync over the same files. This file records
*why* it is built this way; the behaviour is fixed in **SPEC §16** (with SPEC §4.1, §5, §8, §9.1
and §12.12), which wins when the two differ (CLAUDE.md: spec and code never drift). Cite as
"DESIGN §n". Below, a whole number (§6) is a section of this file and a number with a dot
(§5.4) a section of SPEC.md.

## 1. Situation and constraints

- **One user, two computers, a trip.** The user trains at home on one computer and wants to keep
  training on a laptop while travelling, then come back without losing anything. Nobody else uses
  the app yet, so the design optimises for one person who sometimes trains on two devices, rarely
  at the same time.
- **No server, no account, no network** (SPEC §1.2). Files move however the user likes: a USB
  stick, a cloud-drive folder, e-mail. Whatever carries them may be slow, partial (a half-synced
  file) or duplicated, so a file must say what it holds and prove it (§9).
- **What must move**: everything that is not disposable. The event log (the source of every
  training metric, SPEC §5.1), `known_sets` (set identity, §3.7), the endgame aggregates (which
  have no events, §12.12), the settings, the opening folders and pins (`openings.json`, §14.7)
  and the user's own files (sets, openings, folder icons, analyses, player-evaluation reports).
  Caches, tablebases and bundled files are rebuilt or reinstalled, never carried.
- **Size**, measured on the user's data: 25,695 events over 32 days (4.2 MB of JSON lines)
  compress to about 425 KB with zstd level 9 in about 47 ms, about 17 bytes per event. A
  whole-log file per export is affordable for years (§14, item 4).
- **No new dependency**: `zipfile` is in the standard library and `zstandard` is already used by
  `.wpset` (§3.1).
- **Never lose data**: the event log is append-only and every metric is derived from it
  (CLAUDE.md). Every step that removes rows is an explicit user action behind an automatic backup
  with a one-click undo, and the database is copied before any migration (§10).

## 2. Milestones

Each milestone is useful on its own, and none needs the file format to change later:

| | What the user gets | Cards (each a fresh session, in order) |
|---|---|---|
| **M0** | Nothing visible: device identity, a device-independent log order, endgame rows per device | 2. migration 6 |
| **M1** | Export / Restore of one `.wpsave` file: backups, moving to a new computer, and the trip done one device at a time (export → restore → train → export → restore) | 3. `.wpsave` codec · 4. export, restore, undo core · 5. Settings Data tab |
| **M2** | Merge another device's file: two devices in use, nothing lost | 6. tombstones and merge core · 7. merge UI |
| **M3** | A remembered transfer folder: export on quit, offers on startup, "Sync now" | 8. transfer folder |
| **M4** | Automatic background sync over the same files (§13) | later |

Card 1 is this design and SPEC §16; card 9 rehearses the trip on two data roots
(`CHESS_TRAINER_DATA_ROOT`, SPEC §4.1) and reviews the whole. SPEC §16's table maps each card to
the sections it implements.

Why this order: M1 already solves the trip, provided the user trains on one device at a time and
restores before switching; M2 removes that rule; M3 removes the file handling; M4 removes the
questions. The format is fixed completely in M1, tombstones included (they are written from M2),
so every file ever written — the trip's included — can be merged later.

## 3. Identity before any file format

A union merge (§5) needs to know whether two events are the same event. The log's `id` cannot
say: it is a local `AUTOINCREMENT`, so two devices number different events 1, 2, 3 …, and after a
merge the imported rows get new local ids anyway. Deduplicating by content would be guesswork
(two identical wrong moves in the same millisecond are possible, and an event's `shown_id` is
itself a local id). So every event gets a **global identity** `(origin, origin_seq)` the moment
it is appended — the device's random id and a per-device counter — and keeps it in every file and
every database it ever reaches.

This has to come first, in M0, before a single file is exported: a file written without
identities could never be merged without heuristics, and identity cannot be reconstructed later
(an event's origin is a fact about where it was appended). Migration 6 assigns the existing
rows to the device that has them, which is true: until now each database was its own device.

Consequences:

- **The id is the installation's, not the data's.** A restore keeps this device's `device_id`
  and never lowers `next_seq` (SPEC §16.11): if it took the file's id, two devices would append
  under one identity and their events would collide. For the same reason a database copied by
  hand copies its identity; it is detected (an own-origin number beyond `next_seq`, or one
  identity with two contents) and refused with a remedy rather than merged into a mess.
- **`id` stays local.** `shown_id` keeps pointing at local ids, rows are never renumbered, and a
  save file names a presentation by its `origin_seq` (a presentation and its moves always come
  from the same device, so the origin is implied).
- **Tombstones share the counter**, so a tombstone has an identity in the same space and can be
  stored, compared and merged exactly like an event (§8).

## 4. Log order: a hybrid logical clock

The log's order mattered before (runs, "first" and "last" in the metrics, openings' latest
attempts) and was `id`. After a merge `id` order is arrival order, which differs per device. Wall
time (`ts_ms`) is no better: clocks differ, a millisecond holds several events, and ordering by
it could put a device's later event before its earlier one. So the log order becomes
`(ord, origin, origin_seq)`, where `ord` is a hybrid logical clock:

```
ord = max(ts_ms, H + 1)      H = the largest ord of the database's events and tombstones
```

- **Append order per device**: every append is above H, hence above the device's own earlier
  events.
- **Causality across a merge**: H includes what was merged, so anything appended afterwards sorts
  after everything that device had seen. In particular a device's events of cycle *n* sort after
  every `cycle_started` of cycle *n* it holds, and a device's `cycle_started` of cycle *n + 1*
  after one of cycle *n*; so the *defining* `cycle_started` of each cycle (§6) precedes every
  genuine event of that cycle, and the defining ones increase with *n*.
- **Close to time**: with clocks in step and no event ahead of the clock, `ord = ts_ms`;
  concurrent events of two devices interleave by time. `ord ≥ ts_ms` always.
- **Total and global**: ties are broken by origin bytes and the device's counter, so every device
  that holds the same events orders them the same way, without any coordination.
- `ts_ms` stays the wall clock, the only time used for local days and durations (SPEC §5.2).

Migration 6 must keep today's order exactly. `ord_k = k + max_{j ≤ k}(ts_ms_j − j)` over the rows
in `id` order is strictly increasing (each step adds at least 1), at least `ts_ms` (take j = k),
and equal to `ts_ms` wherever the clock already increased by at least 1 per event.

H includes tombstones because an erase empties `events`: without them the first event after an
erase could take an `ord` below the erase's tombstone (if H had run ahead of the clock), and the
tombstone, replayed on another device, would delete it.

## 5. Why a union merge suits these metrics

Every training figure is derived from events (SPEC §5.5) and asks *what happened*, not *what is
the current value*. A union of two devices' events is therefore simply more of what happened:

| Figure (SPEC) | Over the union |
|---|---|
| Solved in cycle, cycle complete, next puzzle (§5.5) | A puzzle is solved if either device solved it: set union, monotone. |
| First-try correct, accuracy (§5.5) | A mistake on either device counts: conservative, never flattering. |
| Wrong attempts (§5.5) | They add. |
| Solve time (§5.5) | Per presentation, from its own events, which all come from one device: no arithmetic across two clocks. Presentations add. |
| Daily progress, local days (§5.5, §6.1) | Each event carries its own UTC offset: travel and time zones stay right. |
| Daily quota (§6.4) | Recomputed from the union: progress on either device lowers it. |
| Runs, cycles (§5.4, §6.2) | Derived from `cycle_started` / `run_archived` in the global order (§6). |
| Opening learn/practice (§14.3) | "Latest attempts" in the global order, which follows time. |

Puzzle identity is already global (`(set_id, puzzle_index)`, CLAUDE.md), so events of one set mean
the same on every device. Union is commutative, associative and idempotent: files can be merged in
any order, any number of times, and every device that has seen the same files holds the same
events (a grow-only set, as in state-based CRDTs). The two non-union parts keep that: the first
`cycle_started` rule (§6) is a deterministic function of the global order, and tombstones (§8) are
themselves a grow-only set whose effect depends only on which tombstones and events are present.

The alternatives lose training: *last writer wins* drops a device's sessions; *replace* (restore)
drops whatever the other device did since the export. Restore is still offered — moving to a new
computer and going back to a backup need "make it exactly like the file" — but merge never
removes anything a tombstone does not.

## 6. Concurrent cycles and runs

Two devices that train one set apart can each start "cycle 3": cycle numbers are assigned by the
store as the highest plus one (SPEC §5.4), so they collide. Renumbering is impossible (events are
append-only and carry their cycle), and keeping two cycles 3 would break every reader. Rule: **the
first `cycle_started` of a (set, cycle) in log order defines the cycle**; later ones are ignored,
and every event of cycle 3 from either device counts in it. By §4 this choice is the same on every
device, and the defining event precedes all genuine events of the cycle.

The readers apply it, together with two clean-ups, as the set's *effective log* (SPEC §5.4
*Merged logs*):

1. ignore every `cycle_started` but the defining one;
2. ignore events of a cycle that sort before its defining `cycle_started` or whose cycle has none
   — only leftovers of a run deleted on another device can be there (§8: cycle numbers are reused
   after a deletion, so a new run's cycle 3 must not absorb an old run's late events);
3. ignore moves and solves of a presentation that is not in the effective log.

Runs follow: the first `run_archived` after a run's start ends it, and a `cycle_started` after an
archive starts a new run whatever its program cycle (the store already reads histories that way).
"A run archived on one device while the other kept training" keeps the other device's events in
their cycles: the figures of those cycles include them, the run stays archived. In a log written
by one device the effective log is the whole log, so M0 changes no figure.

## 7. Endgame aggregates per device

The endgame trainer keeps only sums per (type, role) (SPEC §12.12), not events, so a union is not
available: two devices' rows for the same pair cannot be told apart from one row counted twice.
Partitioning by writer solves it (a G-counter, in CRDT terms): each device writes only its own
rows, keyed `(origin, type_id, role)`, and readers combine the partitions — sums for counts and
times, the minimum for the best time, the union for completed featured positions, and the most
recently practiced row for the day last practiced and the learned score. A merge replaces another
origin's row only with a more recently practiced one, so merging an old file, or one device's
stale copy of a third device's rows, never goes backwards.

The learned score is an exponentially weighted average (§12.12), which does not combine; the most
recent row's score is the best single answer. So that alternating devices do not restart it, a
device's update starts from the combined score rather than its own row's: practising on the
laptop after the desktop carries on from the desktop's score.

## 8. Deletions as tombstones

With a pure union, "Erase data" or deleting a run on one device would be undone by the next merge
from a device that still has the events. So each deletion is recorded as a **tombstone** — the
user's action, not the deleted rows — and merges replay it: an `erase_all` deletes everything that
sorts before it, a `delete_run` the set's events in those cycles that sort before it. The bound is
what makes it safe: progress recorded after the deletion (by `ord`) survives, and since cycle
numbers are reused after a run is deleted, a new run's cycles are not touched. Moves of a covered
presentation go with it so no `shown_id` dangles; an imported event covered by a stored tombstone
is skipped, so the order of merges does not matter. Applying a tombstone is the same user action
replayed, so it joins Erase data, Delete run and Restore as the allowed deletion paths (SPEC §5.1,
CLAUDE.md).

Endgame rows are sums and cannot be cut at a point in time: an `erase_all` deletes the rows last
practiced before it and keeps the others whole. Tombstones are tiny and kept forever (no garbage
collection is needed at this scale). They are specified, stored (migration 6) and carried in every
file from M1, and written from M2, so the format never changes; deletions made before M2 simply do
not propagate.

## 9. The file: ZIP of zstd-compressed JSON lines

- **ZIP (stored) as the container**: members can be read separately — the manifest alone for an
  offer or a preview without decompressing the events — and listed, verified and extracted with
  the standard library. Members are stored, not deflated, so each member's compression is chosen
  by us: the large tables as one zstd frame each (§3.1's rules, but level 9: §14, item 4), the
  small JSON as plain text a person can read, the user's files byte for byte.
- **JSON lines** for records: easy to stream with a per-line limit, readable when debugging,
  forward compatible (unknown keys are ignored), and as small as a binary format once compressed —
  short keys for events (`o`, `s`, `t`, …) because there are tens of thousands of them, column
  names elsewhere.
- **Not a copy of the SQLite file**: that would copy the device identity (§3), tie the file to one
  schema and its WAL state, and need the receiver to trust a database it did not write.
- **A manifest that proves the contents**: every member's size and SHA-256, counts, per-origin
  maximum sequence numbers and per-set counts. A truncated or half-synced file is rejected before
  anything is used; the per-origin maxima let the transfer folder decide cheaply whether a file
  holds something new (§12).
- **Deterministic**: canonical JSON (sorted keys, compact), fixed member order, fixed ZIP
  metadata — the same data gives the same bytes, as `.wpset` (CLAUDE.md). Tests can compare files,
  and test vectors pin the encoding.
- **Untrusted on reading** (CLAUDE.md): every limit is explicit (member and line sizes, names that
  are portable and cannot escape their folder, Windows device names refused on every system), and
  every failure is a reported problem, never an exception reaching the UI.
- **Versioned twice**: `format` for the container and record layout, `schema_version` for what the
  event log may hold, so an older app refuses a file it cannot represent ("update the app")
  instead of misreading it.

## 10. Restore, merge, previews, backups and undo

- **Plan, then apply.** Restore, merge and undo are split into a pure *plan* — from the file read
  in full and a snapshot of the local state: what would be inserted, applied, replaced, written,
  left out and why — and an *apply* that carries it out. The preview shows the plan; "nothing new"
  is an empty plan (no backup, no change); the transfer folder plans in a worker before offering
  (§12); and most merge rules are testable without files.
- **Order of apply**: automatic backup, then the files, then one database transaction, then the
  settings. Files first because a newer compatible set file is always acceptable to the old
  database state (SPEC §3.7), while the reverse order could leave a database expecting a version
  the folder lacks. Any failure after the backup stops and points at Undo.
- **Backups everywhere a row can go**: the database is copied before a migration (migrations are
  forward-only), and a full export is written before every restore, merge or undo. Ten automatic
  backups at ≈ 425 KB each cost nothing.
- **Undo is a restore of that backup**, with the same preview and its own backup, so undo can be
  undone with "Restore from backup…". It restores progress, settings and the opening folders;
  files the merge added stay (restore never deletes local files).
- **Only from the Data tab, never during a puzzle**: each operation stops the solving view as
  Erase data does, then every view rereads the log, the sets and openings are rescanned and the
  settings reloaded. The transfer folder's startup offer is the one exception, shown on the home
  screen before anything else.
- **Threads**: export, read-and-plan and apply run in worker threads, each with its own SQLite
  connection; the UI's store sees the changes through `data_version`, as it already does for a
  second instance of the app.

## 11. Settings and files

- **Settings** split into *device-local* keys (window geometry, the engine's path and size, the
  first-launch picker flag, the transfer folder: facts about this computer) and *synced* ones
  (preferences, players, the User Agent). A restore replaces the synced subset; a merge only when
  asked ("Also use this file's settings"). Merging key by key needs per-key modification times,
  which the settings file does not have; that waits for M4 (§13).
- **Files** move byte for byte, by kind:
  - *sets and openings* by set id: missing ones are added; a newer compatible version — more lines
    that begin with the known ones, as an opening grows (SPEC §3.7) — replaces the local one. With
    the same lines and another header neither file can be shown to be newer, so the local one
    stays;
  - *analyses* by name: a differing one is added beside the local one, "(from *device*)", because
    PGN edits cannot be merged and neither should be lost;
  - *reports* by id: they never change once saved;
  - *`openings.json`* (folders and pins) as a whole, the newer by modification time winning; after
    writing it the app sets the file's time to the source's, so a later edit on either device
    still compares correctly.

## 12. Transfer folder: one file per device

Each device writes only its own file in the shared folder, `{name slug}-{first 8 hex of its
id}.wpsave`, replaced atomically on quit and by "Sync now", and only reads the others'. No two
devices ever write one file, so cloud-sync tools never produce "conflicted copies", and a file
seen half-synced fails its SHA-256 check and is skipped until it is complete. Offers use the
manifest first (an origin's maximum sequence above ours, or a newer export than the last merged
from that device), then a full plan in a worker, so the user is asked only when there is something
to merge. "Not now" is not remembered: the file is offered again on the next startup or "Sync
now". Nothing merges without a yes until M4.

## 13. M4: automatic sync

M4 keeps the M3 folder and files and drops the questions: **each device keeps its own save file
in a shared folder and merges the others' automatically.** This works without a new format
because the union merge is idempotent and order-independent (§5), deletions travel as tombstones
(§8), endgame rows are per device (§7), and every file is self-verifying (§9). Left for M4 to
decide and specify:

- when to merge (a watched folder plus a periodic look, since cloud clients replace files in many
  ways) and when not to (never in the middle of a puzzle: a merged `cycle_started` can change the
  current cycle);
- when to export (after a session or idle time, not only on quit);
- settings merged key by key, last writer wins per key, which needs a modification time per key;
- automatic backups at a sensible rate (one per merge would rotate quickly) and a notification
  instead of a dialog, with the same undo;
- if the whole-file rewrite becomes too slow or too large (§14, item 4), a format 2 that splits the
  events into members per month, so an export rewrites only the current month.

## 14. Known trade-offs

1. **Duplicate effort when two devices train the same cycle apart.** Both may solve the same
   puzzles. The union counts each puzzle once as solved, but adds both devices' solve time, keeps
   it first-try correct only if neither erred, and may complete the cycle earlier than either
   device expected, so the next days' quotas jump. Two `cycle_started` of one cycle resolve to the
   earlier (§6); a run archived and replanned on one device while the other trained on can leave
   the other device's later cycles as a run of their own. Training on one device at a time (M3
   offers on startup) avoids all of it.
2. **Removals are not propagated.** A set or opening file removed, an analysis or report deleted
   on one device comes back with the next merge from a device that has it; only the run archived
   by removing a set travels (as an event), so the other device's History says "Set removed" while
   the file is still there. Propagating removals would need a tombstone per file and a notion of
   which device saw which file — not worth it for one user.
3. **Settings are not merged per key until M4**: a restore replaces them, a merge only on request;
   device-local keys never move.
4. **The whole file is rewritten every time.** Measured: 25,695 events over 32 days ≈ 425 KB at
   zstd level 9 in about 47 ms, about 17 bytes per event. At that pace a year is about 290,000
   events, about 5 MB per file, rewritten on every quit and uploaded whole by cloud folders, still
   well under a second to compress. Level 19 (`.wpset`'s, §3.1) gives about 314 KB for the same
   events but takes about 1.6 s, roughly 19 s for a year, too slow for export on quit (SPEC §16.14);
   so `.wpsave` uses level 9 (SPEC §16.4). Acceptable for years; M4 can split members by month.
   A whole export (reading the log, building and checking the records, writing, reading the file
   back by SPEC §16.6) is slower than compressing: measured on the user's copy, 25,695 events
   and 33 files export in 0.9 s to 832 KB (14 % of the 6 MB database); a synthetic year of
   300,000 events (more regular than real ones: 3.1 MB) exports in 8 s, restores in 6 s (16 s over
   an existing log), merges in 14 s with its backup, and plans a merge in 6 s, of which the dry
   run holds the write lock 0.3 s. So at a year's size the export on quit outlasts its 5 s wait
   and finishes on its own (SPEC §16.14); reading a file is the floor (about 10 µs per event,
   all of it validation).
5. **Endgame aggregates cannot be cut in time**: an erase keeps whole the rows practised after it,
   and when two devices practise one endgame apart, the learned score shown is the most recent
   device's (§7).
6. **Clocks**: `ord` tolerates skew, but a clock far ahead pushes `ord` ahead for everyone (order
   stays consistent; `ts_ms`, and so days and durations, are unaffected). Erasing compares the
   tombstone's `ord` with endgame rows' wall-clock times, so a badly skewed clock can delete or
   keep a row it should not.
7. **A copied database** (copied by hand after M0) shares one identity; it is refused, and the
   remedy (a fresh database on one computer, then restore) is manual.
8. **The daily-goal popup** can appear on each device on the same day; a merged log keeps both
   `goal_reached` events (they are records of what was shown, never read by metrics).
9. **Undo keeps files**: a merge's added sets, analyses and reports stay after undoing it.
10. **An older set version on one device**: progress on lines it does not have yet is left out of
    a merge (reported) and arrives with a later merge once the set file is updated.

## 15. Code layout and tests

```
storage/                 core, Qt-free
  db.py                  migration 6; the copy before migrating                     SPEC §5.2–§5.3
  sync_meta.py           device id, name, next_seq, merged:<id>                     §16.1
  events.py              origin/seq/ord on append, log order, effective log;
                         tombstones written by erase_history / delete_run           §5.4, §16.1, §16.3
  tombstones.py          coverage and application of tombstones                     §16.3
  endgame_stats.py       rows per origin, the combined view                         §12.12
savefile/                core, Qt-free (add to tests/test_package.py's core packages)
  format.py              container, canonical JSON, records, portable names,
                         read + validate → SaveFile, write                          §16.4–§16.7
  export.py              consistent snapshot → file, atomic, read back              §16.9
  backups.py             backups/ names, stamps, retention                          §16.8
  restore.py             plan + apply for restore and undo                          §16.10, §16.11, §16.13
  problems.py            the Problem values every operation reports                 §16.15
  merge.py               plan + apply for merge                                     §16.10, §16.12
  transfer.py            own file name, folder scan, "something new", offers        §16.14
ui/settings_data.py      the settings dialog's Data tab                             §8
ui/save_dialogs.py       preview and offer dialogs; worker tasks                    §16.10, §16.14
app.py                   refresh after restore/merge/undo, startup offers, export on quit,
                         CHESS_TRAINER_DATA_ROOT                                    §4.1, §8
```

Tests (no real data folder, no network, injected clocks):

- the SPEC §16.7 vectors; round trips (same data, same bytes; export, read, same records); one
  rejection test per rule of SPEC §16.6;
- migration 6 on a version-5 fixture: ids unchanged, `ord` per the formula, every derived figure
  identical before and after; the copy before migrating and its retention;
- two devices as two `AppPaths.under(tmp / name)` roots: merge A into B and B into A gives the
  same events and figures; merging twice changes nothing; any order of three devices' files gives
  the same result; tombstones survive every order; concurrent cycles follow §6;
- restore and undo keep `device_id` and `next_seq`; *copied data* and *newer version* refusals;
- UI tests of the Data tab with fake workers, and the refresh after an operation.

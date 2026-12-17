//! The events member of a `.wpsave` save file (SPEC §16.4–§16.6, native DESIGN §14.7): its
//! framing (§16.6 rule 3), a fast path for plain event lines, the cross-record checks and the
//! manifest's tallies (rule 5), and canonical lines written from typed fields (§16.4).
//!
//! **The fast path** takes a line only when Python's line reader (`_parse` + `_event_from_json`
//! in `savefile/format.py`) gives a record for it, and builds the same record: valid UTF-8, one
//! JSON object with no whitespace and no `\` anywhere, the keys of an event with the values
//! their checks allow, integers in `-?(0|[1-9][0-9]*)` that fit an `i64` (`-0` excluded), and
//! at most 16 other keys, each once, holding a string, an integer, `true`, `false` or `null`.
//! A line with `d`, a type that needs `d`, a float, a repeated key, a `null` for a known key or
//! anything else is *pending*: the caller reads it with Python's reader, which also words every
//! per-line error, and hands its view back with `EventsTable::add`. The fast path never fails,
//! so the first error of a member is always the reader's or the framing's.
//!
//! **Messages** built here are those of `savefile/format.py`, byte for byte, and hold only
//! integers and hex. Canonical lines are written from integers and ASCII this module controls
//! (hex ids, type names, UCI); an event's `d` arrives as the bytes Python's `json` gave.
//!
//! Member bytes are untrusted (invariant 5): every read is bounds-checked, nothing recurses,
//! and nothing is allocated by a count read from the bytes.

use std::collections::{HashMap, HashSet};
use std::io::BufRead;

/// The longest line, before its `\n` (§16.6 rule 3).
pub const MAX_LINE_BYTES: usize = 1024 * 1024;
/// The largest integer of a field §16.5 defines (§16.4).
pub const MAX_INT: i64 = (1 << 53) - 1;
/// The largest `ts` and `ord`: the last millisecond before the year 3000 UTC (§16.4), as
/// `chess_trainer.clock.MAX_TS_MS`.
pub const MAX_TS_MS: i64 = 32_503_679_999_999;
/// UTC offsets are in (−86400, 86400) seconds.
const MAX_OFFSET_S: i64 = 86_400;
const MAX_PLY: i64 = 254;
const MAX_PUZZLE_COUNT: i64 = 1_000_000;
/// The most keys besides an event's own that a fast-path line may hold (forward compatibility
/// within a format, §16.6); a line with more is pending.
const MAX_UNKNOWN_KEYS: usize = 16;

/// An event type of SPEC §5.4, in `EventType`'s order (its code is the index).
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum EventKind {
    CycleStarted,
    ScheduleChanged,
    PuzzleShown,
    MoveAttempted,
    PuzzleSolved,
    GoalReached,
    RunArchived,
}

impl EventKind {
    pub const ALL: [EventKind; 7] = [
        EventKind::CycleStarted,
        EventKind::ScheduleChanged,
        EventKind::PuzzleShown,
        EventKind::MoveAttempted,
        EventKind::PuzzleSolved,
        EventKind::GoalReached,
        EventKind::RunArchived,
    ];

    /// The type's name, the value of `t`.
    pub fn name(self) -> &'static str {
        match self {
            EventKind::CycleStarted => "cycle_started",
            EventKind::ScheduleChanged => "schedule_changed",
            EventKind::PuzzleShown => "puzzle_shown",
            EventKind::MoveAttempted => "move_attempted",
            EventKind::PuzzleSolved => "puzzle_solved",
            EventKind::GoalReached => "goal_reached",
            EventKind::RunArchived => "run_archived",
        }
    }

    pub fn from_name(name: &[u8]) -> Option<EventKind> {
        EventKind::ALL
            .into_iter()
            .find(|kind| kind.name().as_bytes() == name)
    }

    /// Of the keys only some types use (`i`, `sh`, `p`, `m`, `ok`, `d`), those this type
    /// requires and those it may have at all (`_EVENT_USES` in `savefile/format.py`).
    fn uses(self) -> (u16, u16) {
        match self {
            EventKind::CycleStarted
            | EventKind::ScheduleChanged
            | EventKind::GoalReached
            | EventKind::RunArchived => (key::D, key::D),
            EventKind::PuzzleShown => (key::I, key::I | key::D),
            EventKind::MoveAttempted => {
                let required = key::I | key::SH | key::P | key::M | key::OK;
                (required, required | key::D)
            }
            EventKind::PuzzleSolved => (key::I | key::SH, key::I | key::SH),
        }
    }
}

/// Bits for an event's keys, to find repeated and missing ones.
mod key {
    pub const O: u16 = 1;
    pub const S: u16 = 1 << 1;
    pub const ORD: u16 = 1 << 2;
    pub const T: u16 = 1 << 3;
    pub const TS: u16 = 1 << 4;
    pub const OFF: u16 = 1 << 5;
    pub const SET: u16 = 1 << 6;
    pub const C: u16 = 1 << 7;
    pub const I: u16 = 1 << 8;
    pub const SH: u16 = 1 << 9;
    pub const P: u16 = 1 << 10;
    pub const M: u16 = 1 << 11;
    pub const OK: u16 = 1 << 12;
    pub const D: u16 = 1 << 13;
    /// The keys every event has.
    pub const ALWAYS: u16 = O | S | ORD | T | TS | OFF | SET | C;
    /// The keys only some types use, but `d`, which the fast path never takes.
    pub const SOME: u16 = I | SH | P | M | OK;
}

/// A UCI move as `m` holds it: `[a-h][1-8][a-h][1-8][qrbn]?`, never the null move.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Uci {
    bytes: [u8; 5],
    len: u8,
}

impl Uci {
    /// `text` if it is a UCI move of `m`'s form (`_UCI` in `savefile/format.py`).
    pub fn parse(text: &[u8]) -> Option<Uci> {
        let file = |b: &u8| (b'a'..=b'h').contains(b);
        let rank = |b: &u8| (b'1'..=b'8').contains(b);
        let (squares, promotion) = match text {
            [a, b, c, d] => ([*a, *b, *c, *d], None),
            [a, b, c, d, p] => ([*a, *b, *c, *d], Some(*p)),
            _ => return None,
        };
        let [a, b, c, d] = squares;
        if !(file(&a) && rank(&b) && file(&c) && rank(&d)) {
            return None;
        }
        match promotion {
            None => Some(Uci {
                bytes: [a, b, c, d, 0],
                len: 4,
            }),
            Some(p @ (b'q' | b'r' | b'b' | b'n')) => Some(Uci {
                bytes: [a, b, c, d, p],
                len: 5,
            }),
            Some(_) => None,
        }
    }

    pub fn as_bytes(&self) -> &[u8] {
        self.bytes.get(..usize::from(self.len)).unwrap_or(&[])
    }
}

/// An event line's fields, as `EventRecord` holds them without `d`: ids as 128-bit integers
/// (`UUID.int`), `ok` as a bool.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Event {
    pub origin: u128,
    pub seq: i64,
    pub ord: i64,
    pub kind: EventKind,
    pub ts: i64,
    pub off: i64,
    pub set: u128,
    pub cycle: i64,
    pub index: Option<i64>,
    pub shown: Option<i64>,
    pub ply: Option<i64>,
    pub uci: Option<Uci>,
    pub ok: Option<bool>,
}

/// What the cross-checks and tallies read of an event (`_EventView` in `savefile/format.py`):
/// `ord`, origin, `s`, set, `c`, `i`, type, `sh`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct View {
    pub ord: i64,
    pub origin: u128,
    pub seq: i64,
    pub set: u128,
    pub cycle: i64,
    pub index: Option<i64>,
    pub kind: EventKind,
    pub shown: Option<i64>,
}

impl Event {
    pub fn view(&self) -> View {
        View {
            ord: self.ord,
            origin: self.origin,
            seq: self.seq,
            set: self.set,
            cycle: self.cycle,
            index: self.index,
            kind: self.kind,
            shown: self.shown,
        }
    }
}

// --- errors --------------------------------------------------------------------------------

/// The `SaveFileError` class an error becomes (§16.6 rules 3 and 5).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum ErrorKind {
    /// `FramingError`.
    Framing,
    /// `LimitError`.
    Limit,
    /// `RecordError`.
    Record,
}

/// The member an error is in (§16.5).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Member {
    Events,
    KnownSets,
    Tombstones,
    EndgameAttempts,
    PuzzleAttempts,
    Mistakes,
}

/// A rule of §16.6 that the member breaks: its class, member and line (from 1), and the message
/// `savefile/format.py` gives.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct EventsError {
    pub kind: ErrorKind,
    pub member: Member,
    pub line: usize,
    pub message: String,
}

impl EventsError {
    fn new(kind: ErrorKind, member: Member, line: usize, message: impl Into<String>) -> Self {
        EventsError {
            kind,
            member,
            line,
            message: message.into(),
        }
    }

    fn record(member: Member, line: usize, message: impl Into<String>) -> Self {
        EventsError::new(ErrorKind::Record, member, line, message)
    }
}

/// A call out of order or an input no reader or writer makes (a bug in the caller, never the
/// member's fault).
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct UsageError(pub &'static str);

/// `line above 1048576 bytes`.
fn long_line(line: usize) -> EventsError {
    EventsError::new(
        ErrorKind::Limit,
        Member::Events,
        line,
        format!("line above {MAX_LINE_BYTES} bytes"),
    )
}

// --- the fast path -------------------------------------------------------------------------

/// A bounds-checked cursor over one line.
struct Cursor<'a> {
    bytes: &'a [u8],
    pos: usize,
}

impl<'a> Cursor<'a> {
    fn peek(&self) -> Option<u8> {
        self.bytes.get(self.pos).copied()
    }

    fn eat(&mut self, byte: u8) -> Option<()> {
        (self.peek()? == byte).then(|| self.pos += 1)
    }

    fn literal(&mut self, text: &[u8]) -> Option<()> {
        let end = self.pos.checked_add(text.len())?;
        (self.bytes.get(self.pos..end)? == text).then(|| self.pos = end)
    }

    /// A string without escapes or control characters (the line is valid UTF-8, so its bytes
    /// are the text Python's `json` gives).
    fn string(&mut self) -> Option<&'a [u8]> {
        self.eat(b'"')?;
        let start = self.pos;
        let rest = self.bytes.get(start..)?;
        let len = rest
            .iter()
            .position(|&b| b == b'"' || b == b'\\' || b < 0x20)?;
        if rest.get(len) != Some(&b'"') {
            return None;
        }
        self.pos = start + len + 1;
        rest.get(..len)
    }

    /// An integer of JSON's grammar with no fraction or exponent, in `i64`; `-0` is left to
    /// Python. What follows is the caller's to check (a `,` or the `}`).
    fn integer(&mut self) -> Option<i64> {
        let negative = self.peek()? == b'-';
        if negative {
            self.pos += 1;
        }
        let first = self.peek()?;
        if first == b'0' {
            self.pos += 1;
            return (!negative).then_some(0);
        }
        if !first.is_ascii_digit() {
            return None;
        }
        let mut value: i64 = 0;
        while let Some(digit @ b'0'..=b'9') = self.peek() {
            value = value
                .checked_mul(10)?
                .checked_add(i64::from(digit - b'0'))?;
            self.pos += 1;
        }
        Some(if negative { -value } else { value })
    }

    /// 32 lowercase hex digits in quotes, as an id.
    fn id(&mut self) -> Option<u128> {
        let text = self.string()?;
        if text.len() != 32 {
            return None;
        }
        text.iter().try_fold(0u128, |id, &b| {
            let digit = match b {
                b'0'..=b'9' => b - b'0',
                b'a'..=b'f' => b - b'a' + 10,
                _ => return None,
            };
            Some(id << 4 | u128::from(digit))
        })
    }

    /// A value under a key the record ignores: a scalar, as JSON writes it.
    fn scalar(&mut self) -> Option<()> {
        match self.peek()? {
            b'"' => self.string().map(drop),
            b't' => self.literal(b"true"),
            b'f' => self.literal(b"false"),
            b'n' => self.literal(b"null"),
            _ => self.integer().map(drop),
        }
    }
}

/// The fields of an event line, while it is read.
#[derive(Default)]
struct Fields {
    origin: u128,
    seq: i64,
    ord: i64,
    kind: Option<EventKind>,
    ts: i64,
    off: i64,
    set: u128,
    cycle: i64,
    index: i64,
    shown: i64,
    ply: i64,
    uci: Option<Uci>,
    ok: i64,
}

/// The event of `line` if the fast path takes it (see the module's documentation), else `None`
/// (the line is pending: Python reads it, or says why it cannot).
pub fn parse_line(line: &[u8]) -> Option<Event> {
    std::str::from_utf8(line).ok()?;
    let mut cursor = Cursor {
        bytes: line,
        pos: 0,
    };
    let mut seen = 0u16;
    let mut unknown: [&[u8]; MAX_UNKNOWN_KEYS] = [&[]; MAX_UNKNOWN_KEYS];
    let mut unknown_count = 0usize;
    let mut f = Fields::default();
    cursor.eat(b'{')?;
    loop {
        let name = cursor.string()?;
        cursor.eat(b':')?;
        let bit = match name {
            b"o" => key::O,
            b"s" => key::S,
            b"ord" => key::ORD,
            b"t" => key::T,
            b"ts" => key::TS,
            b"off" => key::OFF,
            b"set" => key::SET,
            b"c" => key::C,
            b"i" => key::I,
            b"sh" => key::SH,
            b"p" => key::P,
            b"m" => key::M,
            b"ok" => key::OK,
            b"d" => return None,
            _ => 0,
        };
        if bit == 0 {
            let earlier = unknown.get(..unknown_count)?;
            if earlier.contains(&name) {
                return None;
            }
            *unknown.get_mut(unknown_count)? = name;
            unknown_count += 1;
            cursor.scalar()?;
        } else {
            if seen & bit != 0 {
                return None;
            }
            seen |= bit;
            match bit {
                key::O => f.origin = cursor.id()?,
                key::SET => f.set = cursor.id()?,
                key::T => f.kind = Some(EventKind::from_name(cursor.string()?)?),
                key::M => f.uci = Some(Uci::parse(cursor.string()?)?),
                _ => {
                    let value = cursor.integer()?;
                    match bit {
                        key::S => f.seq = value,
                        key::ORD => f.ord = value,
                        key::TS => f.ts = value,
                        key::OFF => f.off = value,
                        key::C => f.cycle = value,
                        key::I => f.index = value,
                        key::SH => f.shown = value,
                        key::P => f.ply = value,
                        _ => f.ok = value,
                    }
                }
            }
        }
        match cursor.peek()? {
            b',' => cursor.pos += 1,
            b'}' => break,
            _ => return None,
        }
    }
    if cursor.pos + 1 != line.len() || seen & key::ALWAYS != key::ALWAYS {
        return None;
    }
    let kind = f.kind?;
    let (required, allowed) = kind.uses();
    let some = seen & key::SOME;
    if some & required != required || some & !allowed != 0 {
        return None;
    }
    let within = |value: i64, low: i64, high: i64| (low..=high).contains(&value);
    let checks = within(f.seq, 1, MAX_INT)
        && within(f.ts, 0, MAX_TS_MS)
        && within(f.ord, f.ts, MAX_TS_MS)
        && within(f.off, 1 - MAX_OFFSET_S, MAX_OFFSET_S - 1)
        && within(f.cycle, 1, MAX_INT)
        && (some & key::I == 0 || within(f.index, 0, MAX_PUZZLE_COUNT - 1))
        && (some & key::SH == 0 || within(f.shown, 1, MAX_INT))
        && (some & key::P == 0 || (within(f.ply, 0, MAX_PLY) && f.ply % 2 == 0))
        && (some & key::OK == 0 || within(f.ok, 0, 1));
    if !checks {
        return None;
    }
    let present = |bit: u16, value: i64| (some & bit != 0).then_some(value);
    Some(Event {
        origin: f.origin,
        seq: f.seq,
        ord: f.ord,
        kind,
        ts: f.ts,
        off: f.off,
        set: f.set,
        cycle: f.cycle,
        index: present(key::I, f.index),
        shown: present(key::SH, f.shown),
        ply: present(key::P, f.ply),
        uci: f.uci,
        ok: present(key::OK, f.ok).map(|ok| ok == 1),
    })
}

// --- framing ---------------------------------------------------------------------------------

/// The offset of the first `\n` at or after `from` (std's `memchr`, through `BufRead`).
fn newline(content: &[u8], from: usize) -> Option<usize> {
    let mut rest = content.get(from..)?;
    let skipped = rest.skip_until(b'\n').ok()?;
    let found = skipped > 0 && content.get(from + skipped - 1) == Some(&b'\n');
    found.then(|| from + skipped - 1)
}

/// Rule 3 over a whole JSONL member, as `_lines` checks it before any line is parsed: a
/// non-empty member ends in `\n`, and has no empty line and no line above 1 MiB. Returns the
/// number of lines.
pub fn frame(content: &[u8]) -> Result<usize, EventsError> {
    let Some(&last) = content.last() else {
        return Ok(0);
    };
    if last != b'\n' {
        let mut lines = 1;
        let mut at = 0;
        while let Some(end) = newline(content, at) {
            lines += 1;
            at = end + 1;
        }
        return Err(EventsError::new(
            ErrorKind::Framing,
            Member::Events,
            lines,
            "does not end in a newline",
        ));
    }
    let mut lines = 0;
    let mut start = 0;
    while let Some(end) = newline(content, start) {
        lines += 1;
        if end == start {
            return Err(EventsError::new(
                ErrorKind::Framing,
                Member::Events,
                lines,
                "empty line",
            ));
        }
        if end - start > MAX_LINE_BYTES {
            return Err(long_line(lines));
        }
        start = end + 1;
    }
    Ok(lines)
}

// --- the table -------------------------------------------------------------------------------

/// The distinct 128-bit ids of a table (origins and sets), each kept once.
#[derive(Default, Debug)]
struct Ids {
    values: Vec<u128>,
    index: HashMap<u128, u32>,
    last: Option<(u128, u32)>,
}

impl Ids {
    fn intern(&mut self, id: u128) -> Option<u32> {
        if let Some((last, index)) = self.last
            && last == id
        {
            return Some(index);
        }
        let index = match self.index.get(&id) {
            Some(&index) => index,
            None => {
                let index = u32::try_from(self.values.len()).ok()?;
                self.values.push(id);
                self.index.insert(id, index);
                index
            }
        };
        self.last = Some((id, index));
        Some(index)
    }

    fn value(&self, index: u32) -> u128 {
        self.values.get(index as usize).copied().unwrap_or_default()
    }
}

/// One line of the table: an event with its ids interned; `fast` when the fast path read it
/// (a pending line holds only its view, from the caller).
#[derive(Clone, Copy, Debug)]
struct Row {
    seq: i64,
    ord: i64,
    ts: i64,
    cycle: i64,
    off: i64,
    index: Option<i64>,
    shown: Option<i64>,
    ply: Option<i64>,
    origin: u32,
    set: u32,
    kind: EventKind,
    uci: Option<Uci>,
    ok: Option<bool>,
    fast: bool,
}

/// A line the fast path left to the caller: its number (from 1) and its bytes' range in the
/// member, without the `\n`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Pending {
    pub line: usize,
    pub start: usize,
    pub end: usize,
}

/// The manifest's tallies of a file's records (`_tallies`): per origin the largest `s` of its
/// events, tombstones, endgame and puzzle attempts and mistake rows, and per set its events and
/// `puzzle_solved` events, each in order of first appearance.
#[derive(Clone, PartialEq, Eq, Debug, Default)]
pub struct Tallies {
    pub max_seq: Vec<(u128, i64)>,
    pub sets: Vec<(u128, i64, i64)>,
}

/// The events member of one file, framed, then read line by line: `next_pending` runs the fast
/// path up to the next line it does not take, which the caller reads and gives back with
/// `add`; once every line is in, `check` runs the cross-checks and `fast_events` gives the
/// fast path's events.
#[derive(Debug)]
pub struct EventsTable {
    rows: Vec<Row>,
    ids: Ids,
    /// The member's size and number of lines.
    size: usize,
    lines: usize,
    /// Where the next line not yet read starts, and its index (from 0).
    pos: usize,
    next_line: usize,
    /// The pending line handed out and not yet given back.
    awaiting: Option<usize>,
}

impl EventsTable {
    /// Frames `content` (`frame`): the table of its lines, none read yet.
    pub fn new(content: &[u8]) -> Result<EventsTable, EventsError> {
        let lines = frame(content)?;
        Ok(EventsTable {
            rows: Vec::new(),
            ids: Ids::default(),
            size: content.len(),
            lines,
            pos: 0,
            next_line: 0,
            awaiting: None,
        })
    }

    /// The member's number of lines.
    pub fn len(&self) -> usize {
        self.lines
    }

    pub fn is_empty(&self) -> bool {
        self.lines == 0
    }

    /// Whether every line is read (taken by the fast path or given back).
    pub fn is_complete(&self) -> bool {
        self.next_line == self.lines && self.awaiting.is_none()
    }

    /// Reads lines of `content` (the member `new` framed) with the fast path, from the first not
    /// yet read, up to the next one it does not take: that one is returned, and must be given
    /// back with `add` before this is called again. `None` once every line is read.
    pub fn next_pending(&mut self, content: &[u8]) -> Result<Option<Pending>, UsageError> {
        if self.awaiting.is_some() {
            return Err(UsageError("the pending line was not added"));
        }
        if content.len() != self.size {
            return Err(UsageError("not the member the table was made from"));
        }
        while self.next_line < self.lines {
            let start = self.pos;
            let end = newline(content, start).ok_or(UsageError("the member changed"))?;
            let line = content.get(start..end).unwrap_or_default();
            self.pos = end + 1;
            let index = self.next_line;
            self.next_line += 1;
            if let Some(event) = parse_line(line)
                && let Some(row) = self.row(&event)
            {
                self.rows.push(row);
                continue;
            }
            self.awaiting = Some(index);
            return Ok(Some(Pending {
                line: index + 1,
                start,
                end,
            }));
        }
        Ok(None)
    }

    fn row(&mut self, event: &Event) -> Option<Row> {
        Some(Row {
            seq: event.seq,
            ord: event.ord,
            ts: event.ts,
            cycle: event.cycle,
            off: event.off,
            index: event.index,
            shown: event.shown,
            ply: event.ply,
            origin: self.ids.intern(event.origin)?,
            set: self.ids.intern(event.set)?,
            kind: event.kind,
            uci: event.uci,
            ok: event.ok,
            fast: true,
        })
    }

    /// Gives back the pending line `next_pending` returned, as the caller read it.
    pub fn add(&mut self, view: &View) -> Result<(), UsageError> {
        if self.awaiting.take().is_none() {
            return Err(UsageError("no pending line to add"));
        }
        let too_many = UsageError("too many ids");
        self.rows.push(Row {
            seq: view.seq,
            ord: view.ord,
            ts: 0,
            cycle: view.cycle,
            off: 0,
            index: view.index,
            shown: view.shown,
            ply: None,
            origin: self.ids.intern(view.origin).ok_or(too_many.clone())?,
            set: self.ids.intern(view.set).ok_or(too_many)?,
            kind: view.kind,
            uci: None,
            ok: None,
            fast: false,
        });
        Ok(())
    }

    /// The cross-checks of §16.5, as `_check_records` makes them and in its order, then the
    /// tallies: the known sets (`(set, puzzle_count)`, in the file's order) sorted and unique;
    /// the events in strictly ascending log order, `(o, s)` unique, each set known, each `i`
    /// below its set's count, each `sh` naming an earlier `puzzle_shown` of the same origin,
    /// set, cycle and puzzle; the tombstones, the endgame and the puzzle attempts and the mistake
    /// rows (`(ord, o, s)`) each in strictly ascending log order, their `(o, s)` unique with the
    /// events'.
    pub fn check(
        &self,
        known_sets: &[(u128, i64)],
        tombstones: &[(i64, u128, i64)],
        attempts: &[(i64, u128, i64)],
        puzzle_attempts: &[(i64, u128, i64)],
        mistakes: &[(i64, u128, i64)],
    ) -> Result<Result<Tallies, EventsError>, UsageError> {
        if !self.is_complete() {
            return Err(UsageError("not every line is read"));
        }
        Ok(self.checked(known_sets, tombstones, attempts, puzzle_attempts, mistakes))
    }

    fn checked(
        &self,
        known_sets: &[(u128, i64)],
        tombstones: &[(i64, u128, i64)],
        attempts: &[(i64, u128, i64)],
        puzzle_attempts: &[(i64, u128, i64)],
        mistakes: &[(i64, u128, i64)],
    ) -> Result<Tallies, EventsError> {
        let mut previous_set = None;
        for (n, &(set, _)) in known_sets.iter().enumerate() {
            if previous_set.is_some_and(|previous| set <= previous) {
                return Err(EventsError::record(
                    Member::KnownSets,
                    n + 1,
                    "sets must be unique and sorted by set",
                ));
            }
            previous_set = Some(set);
        }
        let mut puzzle_counts = vec![None; self.ids.values.len()];
        for &(set, count) in known_sets {
            if let Some(&index) = self.ids.index.get(&set)
                && let Some(slot) = puzzle_counts.get_mut(index as usize)
            {
                *slot = Some(count);
            }
        }

        let mut identities: HashSet<(u128, i64)> = HashSet::with_capacity(self.rows.len());
        let mut shown: HashMap<(u32, i64), (u32, i64, Option<i64>)> = HashMap::new();
        let mut previous: Option<(i64, u128, i64)> = None;
        for (n, row) in self.rows.iter().enumerate() {
            let line = n + 1;
            let origin = self.ids.value(row.origin);
            let log_key = (row.ord, origin, row.seq);
            if previous.is_some_and(|previous| log_key <= previous) {
                return Err(EventsError::record(
                    Member::Events,
                    line,
                    "events must be in strictly ascending log order",
                ));
            }
            previous = Some(log_key);
            if !identities.insert((origin, row.seq)) {
                return Err(repeats(Member::Events, line, origin, row.seq));
            }
            let Some(count) = puzzle_counts.get(row.set as usize).copied().flatten() else {
                let set = self.ids.value(row.set);
                return Err(EventsError::record(
                    Member::Events,
                    line,
                    format!("\"set\" {set:032x} is not in known_sets.jsonl.zst"),
                ));
            };
            if let Some(index) = row.index
                && index >= count
            {
                return Err(EventsError::record(
                    Member::Events,
                    line,
                    format!("\"i\" {index} is not below the set's puzzle count {count}"),
                ));
            }
            let place = (row.set, row.cycle, row.index);
            if row.kind == EventKind::PuzzleShown {
                shown.insert((row.origin, row.seq), place);
            } else if let Some(shown_seq) = row.shown
                && shown.get(&(row.origin, shown_seq)) != Some(&place)
            {
                return Err(EventsError::record(
                    Member::Events,
                    line,
                    format!(
                        "\"sh\" {shown_seq} does not name an earlier puzzle_shown of the same \
                         origin, set, cycle and puzzle"
                    ),
                ));
            }
        }
        drop(shown);

        let others = [
            (
                tombstones,
                Member::Tombstones,
                "tombstones must be in strictly ascending log order",
            ),
            (
                attempts,
                Member::EndgameAttempts,
                "endgame attempts must be in strictly ascending log order",
            ),
            (
                puzzle_attempts,
                Member::PuzzleAttempts,
                "puzzle attempts must be in strictly ascending log order",
            ),
            (
                mistakes,
                Member::Mistakes,
                "mistakes must be in strictly ascending log order",
            ),
        ];
        for (records, member, order_message) in others {
            let mut previous: Option<(i64, u128, i64)> = None;
            for (n, &(ord, origin, seq)) in records.iter().enumerate() {
                let log_key = (ord, origin, seq);
                if previous.is_some_and(|previous| log_key <= previous) {
                    return Err(EventsError::record(member, n + 1, order_message));
                }
                previous = Some(log_key);
                if !identities.insert((origin, seq)) {
                    return Err(repeats(member, n + 1, origin, seq));
                }
            }
        }
        drop(identities);
        Ok(self.tallies(&[tombstones, attempts, puzzle_attempts, mistakes]))
    }

    /// The tallies of the events and of the other records (`(ord, o, s)`, each kind a slice).
    fn tallies(&self, others: &[&[(i64, u128, i64)]]) -> Tallies {
        let mut tallies = Tallies::default();
        let mut max_seq_at: HashMap<u128, usize> = HashMap::new();
        let mut max_seq =
            |origin: u128, seq: i64, tallies: &mut Tallies| match max_seq_at.get(&origin) {
                Some(&at) => {
                    if let Some(entry) = tallies.max_seq.get_mut(at)
                        && seq > entry.1
                    {
                        entry.1 = seq;
                    }
                }
                None if seq > 0 => {
                    max_seq_at.insert(origin, tallies.max_seq.len());
                    tallies.max_seq.push((origin, seq));
                }
                None => {}
            };
        let mut set_at: HashMap<u32, usize> = HashMap::new();
        for row in &self.rows {
            max_seq(self.ids.value(row.origin), row.seq, &mut tallies);
            let at = *set_at.entry(row.set).or_insert_with(|| {
                tallies.sets.push((self.ids.value(row.set), 0, 0));
                tallies.sets.len() - 1
            });
            if let Some(entry) = tallies.sets.get_mut(at) {
                entry.1 += 1;
                entry.2 += i64::from(row.kind == EventKind::PuzzleSolved);
            }
        }
        for &(_, origin, seq) in others.iter().copied().flatten() {
            max_seq(origin, seq, &mut tallies);
        }
        tallies
    }

    /// The distinct ids the events name (origins and sets), indexed by `FastEvent`'s `origin`
    /// and `set`.
    pub fn ids(&self) -> &[u128] {
        &self.ids.values
    }

    /// The events the fast path read, in order (the pending lines are the caller's).
    pub fn fast_events(&self) -> impl Iterator<Item = FastEvent> + '_ {
        self.rows
            .iter()
            .filter(|row| row.fast)
            .map(|row| FastEvent {
                origin: row.origin,
                seq: row.seq,
                ord: row.ord,
                kind: row.kind,
                ts: row.ts,
                off: row.off,
                set: row.set,
                cycle: row.cycle,
                index: row.index,
                shown: row.shown,
                ply: row.ply,
                uci: row.uci,
                ok: row.ok,
            })
    }
}

/// An event the fast path read, its ids as indices into `EventsTable::ids`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct FastEvent {
    pub origin: u32,
    pub seq: i64,
    pub ord: i64,
    pub kind: EventKind,
    pub ts: i64,
    pub off: i64,
    pub set: u32,
    pub cycle: i64,
    pub index: Option<i64>,
    pub shown: Option<i64>,
    pub ply: Option<i64>,
    pub uci: Option<Uci>,
    pub ok: Option<bool>,
}

/// `repeats "o", "s" <origin> <s>`.
fn repeats(member: Member, line: usize, origin: u128, seq: i64) -> EventsError {
    EventsError::record(
        member,
        line,
        format!("repeats \"o\", \"s\" {origin:032x} {seq}"),
    )
}

// --- writing ---------------------------------------------------------------------------------

/// Appends `value` in decimal, as Python's `int.__repr__` writes it.
fn push_int(out: &mut Vec<u8>, value: i64) {
    let mut digits = [0u8; 20];
    let mut at = digits.len();
    let mut rest = value.unsigned_abs();
    loop {
        at -= 1;
        if let Some(slot) = digits.get_mut(at) {
            *slot = b'0' + (rest % 10) as u8;
        }
        rest /= 10;
        if rest == 0 || at == 0 {
            break;
        }
    }
    if value < 0 {
        out.push(b'-');
    }
    out.extend_from_slice(digits.get(at..).unwrap_or_default());
}

/// Appends `id` as 32 lowercase hex digits in quotes (`UUID.hex`).
fn push_id(out: &mut Vec<u8>, id: u128) {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    out.push(b'"');
    for shift in (0..32).rev() {
        let digit = (id >> (shift * 4)) as usize & 0xf;
        out.push(HEX.get(digit).copied().unwrap_or(b'0'));
    }
    out.push(b'"');
}

/// Lines of the events member's content (§16.4, §16.5): each event's canonical line, its keys
/// sorted (`c, d, i, m, o, off, ok, ord, p, s, set, sh, t, ts`), with the `d` of the events
/// `data` lists by index (strictly ascending) spliced in as the bytes given: Python's canonical
/// JSON of the value. `first_line` is the first event's line number in the member (a member is
/// written in parts). `Err(Ok(_))` is the first line above 1 MiB (`LimitError`, as `_jsonl`
/// says).
pub fn encode_events(
    events: &[Event],
    data: &[(usize, &[u8])],
    first_line: usize,
) -> Result<Vec<u8>, Result<EventsError, UsageError>> {
    if data.windows(2).any(|pair| match pair {
        [(a, _), (b, _)] => a >= b,
        _ => false,
    }) || data.last().is_some_and(|&(index, _)| index >= events.len())
    {
        return Err(Err(UsageError(
            "data must be by index, ascending, of the events",
        )));
    }
    let data_bytes: usize = data.iter().map(|(_, bytes)| bytes.len()).sum();
    let mut out = Vec::with_capacity(events.len().saturating_mul(210).saturating_add(data_bytes));
    let mut data = data.iter().peekable();
    for (n, event) in events.iter().enumerate() {
        let start = out.len();
        out.extend_from_slice(b"{\"c\":");
        push_int(&mut out, event.cycle);
        if let Some((_, bytes)) = data.next_if(|(index, _)| *index == n) {
            out.extend_from_slice(b",\"d\":");
            out.extend_from_slice(bytes);
        }
        if let Some(index) = event.index {
            out.extend_from_slice(b",\"i\":");
            push_int(&mut out, index);
        }
        if let Some(uci) = event.uci {
            out.extend_from_slice(b",\"m\":\"");
            out.extend_from_slice(uci.as_bytes());
            out.push(b'"');
        }
        out.extend_from_slice(b",\"o\":");
        push_id(&mut out, event.origin);
        out.extend_from_slice(b",\"off\":");
        push_int(&mut out, event.off);
        if let Some(ok) = event.ok {
            out.extend_from_slice(if ok { b",\"ok\":1" } else { b",\"ok\":0" });
        }
        out.extend_from_slice(b",\"ord\":");
        push_int(&mut out, event.ord);
        if let Some(ply) = event.ply {
            out.extend_from_slice(b",\"p\":");
            push_int(&mut out, ply);
        }
        out.extend_from_slice(b",\"s\":");
        push_int(&mut out, event.seq);
        out.extend_from_slice(b",\"set\":");
        push_id(&mut out, event.set);
        if let Some(shown) = event.shown {
            out.extend_from_slice(b",\"sh\":");
            push_int(&mut out, shown);
        }
        out.extend_from_slice(b",\"t\":\"");
        out.extend_from_slice(event.kind.name().as_bytes());
        out.extend_from_slice(b"\",\"ts\":");
        push_int(&mut out, event.ts);
        out.push(b'}');
        if out.len() - start > MAX_LINE_BYTES {
            return Err(Ok(long_line(first_line.saturating_add(n))));
        }
        out.push(b'\n');
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    const MOVE: &[u8] = br#"{"c":1,"i":0,"m":"e2e4","o":"00112233445566778899aabbccddeeff","off":3600,"ok":1,"ord":1793836805123,"p":0,"s":3,"set":"0f0e0d0c0b0a09080706050403020100","sh":2,"t":"move_attempted","ts":1793836805123}"#;

    #[test]
    fn the_vector_line_is_taken_and_written_back() {
        let event = parse_line(MOVE).unwrap();
        assert_eq!(event.origin, 0x0011_2233_4455_6677_8899_aabb_ccdd_eeff);
        assert_eq!(event.uci.unwrap().as_bytes(), b"e2e4");
        assert_eq!(event.ok, Some(true));
        let mut line = encode_events(&[event], &[], 1).unwrap();
        assert_eq!(line.pop(), Some(b'\n'));
        assert_eq!(line, MOVE);
    }

    #[test]
    fn integers_are_written_as_python_does() {
        for value in [0, 7, -7, 10, -86_399, MAX_INT, -MAX_INT, i64::MIN, i64::MAX] {
            let mut out = Vec::new();
            push_int(&mut out, value);
            assert_eq!(out, value.to_string().as_bytes());
        }
    }

    #[test]
    fn the_framing_counts_lines_as_lines_does() {
        assert_eq!(frame(b""), Ok(0));
        assert_eq!(frame(b"a\nb\n"), Ok(2));
        let error = frame(b"a\nb").unwrap_err();
        assert_eq!((error.kind, error.line), (ErrorKind::Framing, 2));
        let error = frame(b"a\n\nb\n").unwrap_err();
        assert_eq!((error.line, error.message.as_str()), (2, "empty line"));
        let error = frame(b"\n").unwrap_err();
        assert_eq!(error.line, 1);
    }
}

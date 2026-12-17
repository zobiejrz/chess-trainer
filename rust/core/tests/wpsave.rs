//! The events member of `.wpsave` files (native DESIGN §14.7, card 13b): SPEC §16.7's vectors,
//! the fast path's acceptance rules, the framing and cross-check messages of
//! `savefile/format.py` byte for byte, the tallies, and seeded garbage, truncated and mutated
//! lines and members (invariant 5: nothing may panic). The Python tests
//! (`tests/savefile/test_native_events.py`) hold the fast path against Python's line reader.

use chesscore::wpsave::{
    ErrorKind, Event, EventKind, EventsError, EventsTable, MAX_LINE_BYTES, MAX_TS_MS, Member,
    Pending, Tallies, Uci, View, encode_events, frame, parse_line,
};

const O1: u128 = 0x0011_2233_4455_6677_8899_aabb_ccdd_eeff;
const O2: u128 = 0x9c4e_0b6f_2a1d_47e8_b35f_6a7c_8d9e_0f12;
const SET: u128 = 0x0f0e_0d0c_0b0a_0908_0706_0504_0302_0100;

/// SPEC §16.7's `move_attempted`.
const MOVE: &str = r#"{"c":1,"i":0,"m":"e2e4","o":"00112233445566778899aabbccddeeff","off":3600,"ok":1,"ord":1793836805123,"p":0,"s":3,"set":"0f0e0d0c0b0a09080706050403020100","sh":2,"t":"move_attempted","ts":1793836805123}"#;
/// SPEC §16.7's hint, a line with `d`.
const HINT: &str = r#"{"c":1,"d":{"hint":1},"i":0,"m":"g1f3","o":"00112233445566778899aabbccddeeff","off":3600,"ok":0,"ord":1793836809000,"p":2,"s":4,"set":"0f0e0d0c0b0a09080706050403020100","sh":2,"t":"move_attempted","ts":1793836808990}"#;
/// SPEC §16.7's tiny save's `cycle_started`.
const CYCLE: &str = r#"{"c":1,"d":{"program_cycle":1,"strategy":{"kind":"halving"}},"o":"00112233445566778899aabbccddeeff","off":3600,"ord":1793836800000,"s":1,"set":"0f0e0d0c0b0a09080706050403020100","t":"cycle_started","ts":1793836800000}"#;
const SHOWN: &str = r#"{"c":1,"i":0,"o":"00112233445566778899aabbccddeeff","off":3600,"ord":1793836801000,"s":2,"set":"0f0e0d0c0b0a09080706050403020100","t":"puzzle_shown","ts":1793836801000}"#;
const SOLVED: &str = r#"{"c":1,"i":0,"o":"00112233445566778899aabbccddeeff","off":3600,"ord":1793836810000,"s":5,"set":"0f0e0d0c0b0a09080706050403020100","sh":2,"t":"puzzle_solved","ts":1793836810000}"#;

/// SplitMix64: small, seeded, the same sequence on every machine.
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        z ^ (z >> 31)
    }

    fn below(&mut self, n: usize) -> usize {
        (self.next() % n as u64) as usize
    }

    fn pick<'a, T>(&mut self, items: &'a [T]) -> &'a T {
        &items[self.below(items.len())]
    }
}

fn shown_event() -> Event {
    parse_line(SHOWN.as_bytes()).unwrap()
}

fn line_of(event: &Event) -> String {
    let mut out = encode_events(std::slice::from_ref(event), &[], 1).unwrap();
    assert_eq!(out.pop(), Some(b'\n'));
    String::from_utf8(out).unwrap()
}

fn member(lines: &[&str]) -> Vec<u8> {
    lines
        .iter()
        .flat_map(|l| [l.as_bytes(), b"\n"].concat())
        .collect()
}

/// Reads a whole member, giving each pending line back as `views` says (by line number).
fn read(content: &[u8], view: impl Fn(usize) -> View) -> (EventsTable, Vec<Pending>) {
    let mut table = EventsTable::new(content).unwrap();
    let mut pending = Vec::new();
    while let Some(p) = table.next_pending(content).unwrap() {
        table.add(&view(p.line)).unwrap();
        pending.push(p);
    }
    (table, pending)
}

fn hint_view() -> View {
    View {
        ord: 1_793_836_809_000,
        origin: O1,
        seq: 4,
        set: SET,
        cycle: 1,
        index: Some(0),
        kind: EventKind::MoveAttempted,
        shown: Some(2),
    }
}

fn cycle_view() -> View {
    View {
        ord: 1_793_836_800_000,
        origin: O1,
        seq: 1,
        set: SET,
        cycle: 1,
        index: None,
        kind: EventKind::CycleStarted,
        shown: None,
    }
}

// --- the vectors -------------------------------------------------------------------------------

#[test]
fn the_vector_lines_are_read_and_written_back() {
    let event = parse_line(MOVE.as_bytes()).unwrap();
    assert_eq!(
        event,
        Event {
            origin: O1,
            seq: 3,
            ord: 1_793_836_805_123,
            kind: EventKind::MoveAttempted,
            ts: 1_793_836_805_123,
            off: 3600,
            set: SET,
            cycle: 1,
            index: Some(0),
            shown: Some(2),
            ply: Some(0),
            uci: Uci::parse(b"e2e4"),
            ok: Some(true),
        }
    );
    assert_eq!(line_of(&event), MOVE);
    for line in [SHOWN, SOLVED] {
        assert_eq!(line_of(&parse_line(line.as_bytes()).unwrap()), line);
    }
}

#[test]
fn lines_with_d_are_left_to_python_and_written_with_their_d() {
    assert_eq!(parse_line(HINT.as_bytes()), None);
    assert_eq!(parse_line(CYCLE.as_bytes()), None);
    let hint = Event {
        seq: 4,
        ord: 1_793_836_809_000,
        ts: 1_793_836_808_990,
        ply: Some(2),
        uci: Uci::parse(b"g1f3"),
        ok: Some(false),
        ..parse_line(MOVE.as_bytes()).unwrap()
    };
    let cycle = Event {
        seq: 1,
        ord: 1_793_836_800_000,
        kind: EventKind::CycleStarted,
        ts: 1_793_836_800_000,
        index: None,
        shown: None,
        ply: None,
        uci: None,
        ok: None,
        ..hint
    };
    let data: [(usize, &[u8]); 2] = [
        (0, br#"{"hint":1}"#),
        (1, br#"{"program_cycle":1,"strategy":{"kind":"halving"}}"#),
    ];
    let content = encode_events(&[hint, cycle], &data, 1).unwrap();
    assert_eq!(content, member(&[HINT, CYCLE]));
}

#[test]
fn the_tiny_saves_member_reads_with_its_line_given_back() {
    let content = member(&[CYCLE]);
    let (table, pending) = read(&content, |_| cycle_view());
    assert_eq!(
        pending,
        [Pending {
            line: 1,
            start: 0,
            end: CYCLE.len()
        }]
    );
    let tallies = table
        .check(&[(SET, 10)], &[], &[], &[], &[])
        .unwrap()
        .unwrap();
    assert_eq!(
        tallies,
        Tallies {
            max_seq: vec![(O1, 1)],
            sets: vec![(SET, 1, 0)]
        }
    );
    assert_eq!(table.fast_events().count(), 0);
}

// --- the fast path -------------------------------------------------------------------------------

/// `MOVE` with `from` replaced by `to` (once).
fn edit(from: &str, to: &str) -> String {
    assert!(MOVE.contains(from), "{from}");
    MOVE.replacen(from, to, 1)
}

#[test]
fn the_fast_path_takes_plain_lines_in_any_key_order_with_scalar_unknown_keys() {
    let expected = parse_line(MOVE.as_bytes()).unwrap();
    let taken = [
        edit(r#"{"c":1,"#, r#"{"#)
            .replace(r#""ts":1793836805123}"#, r#""ts":1793836805123,"c":1}"#),
        edit(r#""p":0,"#, r#""zz":"text","p":0,"#),
        edit(r#""p":0,"#, r#""":-7,"x":true,"y":false,"z":null,"p":0,"#),
        edit(r#""p":0,"#, r#""é😀":"é😀","p":0,"#),
        edit(r#""p":0,"#, r#""big":9223372036854775807,"p":0,"#),
        edit(r#""p":0,"#, &format!(r#"{}"p":0,"#, unknown_keys(16))),
    ];
    for line in &taken {
        assert_eq!(parse_line(line.as_bytes()), Some(expected), "{line}");
    }
}

fn unknown_keys(count: usize) -> String {
    (0..count).map(|n| format!(r#""u{n}":{n},"#)).collect()
}

#[test]
fn the_fast_path_leaves_everything_unusual_to_python() {
    let pending = [
        // JSON the record reads the same, but written another way
        edit(r#""c":1"#, r#""c":1 "#),
        edit(r#""c":1"#, r#""c" :1"#),
        format!(" {MOVE}"),
        format!("{MOVE} "),
        format!("{MOVE}\t"),
        format!("{MOVE}\r"),
        edit(r#""t":"move_attempted""#, r#""t":"move\u005fattempted""#),
        edit(r#""o":"#, r#""\u006f":"#),
        edit(r#""m":"e2e4""#, r#""m":"e2\/e4""#),
        edit(r#""p":0,"#, r#""x":"\ud800","p":0,"#),
        edit(r#""p":0,"#, r#""x":"\"","p":0,"#),
        edit(r#""c":1"#, r#""c":-0"#),
        edit(r#""off":3600"#, r#""off":-0"#),
        edit(r#""c":1"#, r#""c":1.0"#),
        edit(r#""c":1"#, r#""c":1e0"#),
        edit(r#""c":1"#, r#""c":1E0"#),
        edit(r#""c":1"#, r#""c":01"#),
        edit(r#""c":1"#, r#""c":+1"#),
        // not an i64, a float, a constant
        edit(r#""p":0,"#, r#""x":9223372036854775808,"p":0,"#),
        edit(r#""p":0,"#, r#""x":-9223372036854775809,"p":0,"#),
        edit(r#""p":0,"#, r#""x":1.5,"p":0,"#),
        edit(r#""p":0,"#, r#""x":1e400,"p":0,"#),
        edit(r#""p":0,"#, r#""x":NaN,"p":0,"#),
        edit(r#""p":0,"#, r#""x":Infinity,"p":0,"#),
        edit(r#""p":0,"#, r#""x":-Infinity,"p":0,"#),
        // repeated keys, known or not; too many unknown keys; non-scalar unknown values
        edit(r#""c":1,"#, r#""c":1,"c":1,"#),
        edit(r#""p":0,"#, r#""x":1,"x":1,"p":0,"#),
        edit(r#""p":0,"#, &format!(r#"{}"p":0,"#, unknown_keys(17))),
        edit(r#""p":0,"#, r#""x":[],"p":0,"#),
        edit(r#""p":0,"#, r#""x":{},"p":0,"#),
        edit(
            r#""p":0,"#,
            &format!(r#""x":{}1{},"p":0,"#, "[".repeat(2000), "]".repeat(2000)),
        ),
        // d, null for a known key, values the record refuses
        edit(r#""i":0,"#, r#""d":{"hint":1},"i":0,"#),
        edit(r#""m":"e2e4""#, r#""m":null"#),
        edit(r#""i":0"#, r#""i":null"#),
        edit(r#""ok":1"#, r#""ok":true"#),
        edit(r#""ok":1"#, r#""ok":2"#),
        edit(r#""p":0"#, r#""p":1"#),
        edit(r#""p":0"#, r#""p":256"#),
        edit(r#""i":0"#, r#""i":1000000"#),
        edit(r#""off":3600"#, r#""off":86400"#),
        edit(r#""s":3"#, r#""s":0"#),
        edit(r#""s":3"#, r#""s":9007199254740992"#),
        edit(r#""c":1"#, r#""c":0"#),
        edit(r#""ord":1793836805123"#, r#""ord":1793836805122"#),
        edit(r#""ord":1793836805123"#, r#""ord":32503680000000"#),
        edit(r#""ord":1793836805123"#, r#""ord":9007199254740991"#),
        edit(r#""sh":2"#, r#""sh":0"#),
        edit(r#""m":"e2e4""#, r#""m":"E2E4""#),
        edit(r#""m":"e2e4""#, r#""m":"e7e8k""#),
        edit(r#""m":"e2e4""#, r#""m":"0000""#),
        edit(r#""o":"00112233"#, r#""o":"0011223A"#),
        edit(r#""o":"00112233"#, r#""o":"0011223"#),
        edit(r#""t":"move_attempted""#, r#""t":"cycle_started""#),
        edit(r#""t":"move_attempted""#, r#""t":"puzzle_shown""#),
        edit(r#""t":"move_attempted""#, r#""t":"Move_attempted""#),
        // a key missing; not an object; not UTF-8; trailing bytes
        edit(r#""c":1,"#, ""),
        format!("[{MOVE}]"),
        "{}".to_owned(),
        edit(r#""p":0,"#, "\"x\":\"\u{7f}\",\"p\":0,").replace('\u{7f}', "\x01"),
        format!("{MOVE}}}"),
        format!("{MOVE},"),
    ];
    for (n, line) in pending.iter().enumerate() {
        assert_eq!(parse_line(line.as_bytes()), None, "{n} {line:?}");
    }
    let mut bytes = MOVE.as_bytes().to_vec();
    bytes.splice(30..30, [0xff]);
    assert_eq!(parse_line(&bytes), None);
    let mut bytes = MOVE.as_bytes().to_vec();
    bytes.splice(0..0, [0xef, 0xbb, 0xbf]);
    assert_eq!(parse_line(&bytes), None);
}

#[test]
fn the_record_bounds_hold_on_the_fast_path() {
    let at_bounds = [
        edit(r#""p":0"#, r#""p":254"#),
        edit(r#""i":0"#, r#""i":999999"#),
        edit(r#""off":3600"#, r#""off":86399"#),
        edit(r#""off":3600"#, r#""off":-86399"#),
        edit(r#""s":3"#, r#""s":9007199254740991"#),
        edit(r#""ord":1793836805123"#, r#""ord":32503679999999"#),
        edit(r#""sh":2"#, r#""sh":9007199254740991"#),
        edit(r#""m":"e2e4""#, r#""m":"a7a8n""#),
    ];
    for line in &at_bounds {
        let event = parse_line(line.as_bytes()).unwrap();
        assert_eq!(line_of(&event), *line);
    }
}

// --- framing -------------------------------------------------------------------------------------

fn framing(content: &[u8]) -> (ErrorKind, usize, String) {
    let error = EventsTable::new(content).unwrap_err();
    assert_eq!(error.member, Member::Events);
    (error.kind, error.line, error.message)
}

#[test]
fn the_framing_messages_are_lines() {
    let no_newline = (
        ErrorKind::Framing,
        3,
        "does not end in a newline".to_owned(),
    );
    assert_eq!(framing(b"a\n\nb"), no_newline);
    assert_eq!(framing(b"x").1, 1);
    assert_eq!(
        framing(b"a\n\nb\n"),
        (ErrorKind::Framing, 2, "empty line".to_owned())
    );
    assert_eq!(framing(b"\n\n").1, 1);
    let long = [vec![b'x'; MAX_LINE_BYTES + 1], b"\n\n".to_vec()].concat();
    assert_eq!(
        framing(&long),
        (ErrorKind::Limit, 1, "line above 1048576 bytes".to_owned())
    );
    let ok_long = [vec![b'x'; MAX_LINE_BYTES], b"\n".to_vec()].concat();
    assert_eq!(frame(&ok_long), Ok(1));
    assert_eq!(frame(b""), Ok(0));
    // the first broken line wins, whatever it is
    let content = [b"a\n".to_vec(), long.clone()].concat();
    assert_eq!(framing(&content).1, 2);
}

#[test]
fn the_table_protocol_refuses_calls_out_of_order() {
    let content = member(&[CYCLE, MOVE]);
    let mut table = EventsTable::new(&content).unwrap();
    assert!(table.add(&cycle_view()).is_err());
    assert!(table.check(&[], &[], &[], &[], &[]).is_err());
    let pending = table.next_pending(&content).unwrap().unwrap();
    assert_eq!(pending.line, 1);
    assert!(table.next_pending(&content).is_err());
    assert!(table.next_pending(b"other").is_err());
    table.add(&cycle_view()).unwrap();
    assert_eq!(table.next_pending(&content).unwrap(), None);
    assert_eq!(table.next_pending(&content).unwrap(), None);
    assert!(table.is_complete());
    assert_eq!(table.len(), 2);
}

// --- the cross-checks ------------------------------------------------------------------------------

fn check(lines: &[&str], known: &[(u128, i64)], others: [&[(i64, u128, i64)]; 4]) -> EventsError {
    let content = member(lines);
    let (table, _) = read(&content, |line| match lines[line - 1] {
        l if l == HINT => hint_view(),
        _ => cycle_view(),
    });
    table
        .check(known, others[0], others[1], others[2], others[3])
        .unwrap()
        .unwrap_err()
}

fn says(error: &EventsError, member: Member, line: usize, message: &str) {
    assert_eq!(
        (error.kind, error.member, error.line, error.message.as_str()),
        (ErrorKind::Record, member, line, message)
    );
}

#[test]
fn the_cross_check_messages_are_pythons() {
    let known = [(SET, 10)];
    let none: &[(i64, u128, i64)] = &[];
    let error = check(&[SHOWN], &[(SET, 10), (SET, 10)], [none, none, none, none]);
    says(
        &error,
        Member::KnownSets,
        2,
        "sets must be unique and sorted by set",
    );
    let error = check(&[SHOWN], &[(SET, 10), (1, 10)], [none, none, none, none]);
    says(
        &error,
        Member::KnownSets,
        2,
        "sets must be unique and sorted by set",
    );
    let earlier = SHOWN
        .replace(r#""ord":1793836801000"#, r#""ord":1793836800999"#)
        .replace(r#""s":2"#, r#""s":9"#);
    let error = check(&[SHOWN, &earlier], &known, [none, none, none, none]);
    says(
        &error,
        Member::Events,
        2,
        "events must be in strictly ascending log order",
    );
    let error = check(&[SHOWN, SHOWN], &known, [none, none, none, none]);
    says(
        &error,
        Member::Events,
        2,
        "events must be in strictly ascending log order",
    );
    let again = SHOWN.replace(r#""ord":1793836801000"#, r#""ord":1793836801001"#);
    let error = check(&[SHOWN, &again], &known, [none, none, none, none]);
    says(
        &error,
        Member::Events,
        2,
        r#"repeats "o", "s" 00112233445566778899aabbccddeeff 2"#,
    );
    let error = check(&[SHOWN], &[(SET + 1, 10)], [none, none, none, none]);
    says(
        &error,
        Member::Events,
        1,
        r#""set" 0f0e0d0c0b0a09080706050403020100 is not in known_sets.jsonl.zst"#,
    );
    let error = check(&[SHOWN], &[(SET, 0)], [none, none, none, none]);
    says(
        &error,
        Member::Events,
        1,
        r#""i" 0 is not below the set's puzzle count 0"#,
    );
    let error = check(&[MOVE], &known, [none, none, none, none]);
    says(
        &error,
        Member::Events,
        1,
        r#""sh" 2 does not name an earlier puzzle_shown of the same origin, set, cycle and puzzle"#,
    );
    let other_cycle = SHOWN.replace(r#""c":1"#, r#""c":2"#);
    let error = check(&[&other_cycle, MOVE], &known, [none, none, none, none]);
    says(
        &error,
        Member::Events,
        2,
        r#""sh" 2 does not name an earlier puzzle_shown of the same origin, set, cycle and puzzle"#,
    );
    let error = check(
        &[SHOWN],
        &known,
        [&[(5, O2, 1), (5, O2, 1)], none, none, none],
    );
    says(
        &error,
        Member::Tombstones,
        2,
        "tombstones must be in strictly ascending log order",
    );
    let error = check(&[SHOWN], &known, [&[(5, O1, 2)], none, none, none]);
    says(
        &error,
        Member::Tombstones,
        1,
        r#"repeats "o", "s" 00112233445566778899aabbccddeeff 2"#,
    );
    let error = check(
        &[SHOWN],
        &known,
        [none, &[(6, O2, 2), (5, O2, 3)], none, none],
    );
    says(
        &error,
        Member::EndgameAttempts,
        2,
        "endgame attempts must be in strictly ascending log order",
    );
    let error = check(&[SHOWN], &known, [&[(1, O2, 7)], &[(9, O2, 7)], none, none]);
    says(
        &error,
        Member::EndgameAttempts,
        1,
        r#"repeats "o", "s" 9c4e0b6f2a1d47e8b35f6a7c8d9e0f12 7"#,
    );
    let error = check(
        &[SHOWN],
        &known,
        [none, none, &[(6, O2, 2), (5, O2, 3)], none],
    );
    says(
        &error,
        Member::PuzzleAttempts,
        2,
        "puzzle attempts must be in strictly ascending log order",
    );
    let error = check(&[SHOWN], &known, [none, &[(1, O2, 7)], &[(9, O2, 7)], none]);
    says(
        &error,
        Member::PuzzleAttempts,
        1,
        r#"repeats "o", "s" 9c4e0b6f2a1d47e8b35f6a7c8d9e0f12 7"#,
    );
    let error = check(
        &[SHOWN],
        &known,
        [none, none, none, &[(6, O2, 2), (6, O2, 2)]],
    );
    says(
        &error,
        Member::Mistakes,
        2,
        "mistakes must be in strictly ascending log order",
    );
    let error = check(&[SHOWN], &known, [none, none, &[(1, O2, 7)], &[(9, O2, 7)]]);
    says(
        &error,
        Member::Mistakes,
        1,
        r#"repeats "o", "s" 9c4e0b6f2a1d47e8b35f6a7c8d9e0f12 7"#,
    );
    let error = check(&[SHOWN], &known, [none, none, none, &[(5, O1, 2)]]);
    says(
        &error,
        Member::Mistakes,
        1,
        r#"repeats "o", "s" 00112233445566778899aabbccddeeff 2"#,
    );
}

#[test]
fn the_tallies_count_in_order_of_first_appearance() {
    let content = member(&[CYCLE, SHOWN, MOVE, HINT, SOLVED]);
    let (table, pending) = read(
        &content,
        |line| {
            if line == 1 { cycle_view() } else { hint_view() }
        },
    );
    assert_eq!(pending.iter().map(|p| p.line).collect::<Vec<_>>(), [1, 4]);
    let tallies = table
        .check(
            &[(SET, 10)],
            &[(0, O2, 3)],
            &[(1, O2, 9), (2, O1, 1_000)],
            &[(3, O2, 12)],
            &[(4, O2, 13), (5, O1, 1_001)],
        )
        .unwrap()
        .unwrap();
    assert_eq!(tallies.max_seq, [(O1, 1_001), (O2, 13)]);
    assert_eq!(tallies.sets, [(SET, 5, 1)]);
    let fast: Vec<i64> = table.fast_events().map(|e| e.seq).collect();
    assert_eq!(fast, [2, 3, 5]);
    let ids = table.ids();
    let first = table.fast_events().next().unwrap();
    assert_eq!(
        (ids[first.origin as usize], ids[first.set as usize]),
        (O1, SET)
    );
}

// --- writing ---------------------------------------------------------------------------------------

#[test]
fn a_line_above_the_limit_is_refused_with_its_number() {
    let event = shown_event();
    let pad = format!(r#"{{"x":"{}"}}"#, "y".repeat(MAX_LINE_BYTES));
    let error = encode_events(&[event, event, event], &[(1, pad.as_bytes())], 1)
        .unwrap_err()
        .unwrap();
    assert_eq!(
        (error.kind, error.member, error.line, error.message.as_str()),
        (
            ErrorKind::Limit,
            Member::Events,
            2,
            "line above 1048576 bytes"
        )
    );
    let later = encode_events(&[event, event], &[(1, pad.as_bytes())], 8193)
        .unwrap_err()
        .unwrap();
    assert_eq!(later.line, 8194); // a member written in parts numbers its lines on
    let line = line_of(&event);
    let fits = format!(
        r#"{{"x":"{}"}}"#,
        "y".repeat(MAX_LINE_BYTES - line.len() - 13)
    );
    let content = encode_events(&[event], &[(0, fits.as_bytes())], 1).unwrap();
    assert_eq!(content.len(), MAX_LINE_BYTES + 1);
}

#[test]
fn data_must_name_the_events_in_order() {
    let event = shown_event();
    let d: &[u8] = b"{}";
    assert!(
        encode_events(&[event, event], &[(1, d), (0, d)], 1)
            .unwrap_err()
            .is_err()
    );
    assert!(
        encode_events(&[event, event], &[(0, d), (0, d)], 1)
            .unwrap_err()
            .is_err()
    );
    assert!(encode_events(&[event], &[(1, d)], 1).unwrap_err().is_err());
    assert_eq!(encode_events(&[], &[], 1).unwrap(), b"");
}

#[test]
fn random_events_written_read_back_the_same() {
    let mut rng = Rng(13);
    let kinds = [
        EventKind::PuzzleShown,
        EventKind::MoveAttempted,
        EventKind::PuzzleSolved,
    ];
    let max = (1i64 << 53) - 1;
    let max_ts = MAX_TS_MS; // `ts` and `ord` end before the year 3000 (§16.4)
    for _ in 0..20_000 {
        let kind = *rng.pick(&kinds);
        let random = [rng.next(), rng.next(), rng.next()];
        let ts = *rng.pick(&[0, 1, max_ts, (random[0] % (max_ts as u64)) as i64]);
        let uci: &[&[u8]] = &[b"a1h8", b"e7e8q", b"h2h1n", b"b7b8r", b"c2c1b"];
        let event = Event {
            origin: u128::from(rng.next()) << 64 | u128::from(rng.next()),
            seq: *rng.pick(&[1, max, (random[1] % (max as u64)).max(1) as i64]),
            ord: *rng.pick(&[ts, max_ts]),
            kind,
            ts,
            off: *rng.pick(&[0, 86_399, -86_399, -18_000]),
            set: u128::from(rng.next()),
            cycle: *rng.pick(&[1, max]),
            index: Some(*rng.pick(&[0, 999_999, (random[2] % 1_000_000) as i64])),
            shown: (kind != EventKind::PuzzleShown).then(|| *rng.pick(&[1, max])),
            ply: (kind == EventKind::MoveAttempted).then(|| (rng.below(128) * 2) as i64),
            uci: (kind == EventKind::MoveAttempted).then(|| Uci::parse(rng.pick(uci)).unwrap()),
            ok: (kind == EventKind::MoveAttempted).then(|| rng.next().is_multiple_of(2)),
        };
        let line = line_of(&event);
        assert_eq!(parse_line(line.as_bytes()), Some(event), "{line}");
    }
}

// --- untrusted bytes (invariant 5) -----------------------------------------------------------------

const PIECES: [&[u8]; 32] = [
    b"{",
    b"}",
    b"[",
    b"]",
    b":",
    b",",
    b"\"",
    b"\\",
    b"\\u",
    b"d800",
    b"0",
    b"1",
    b"-",
    b"-0",
    b"e",
    b".",
    b"9",
    b"true",
    b"null",
    b" ",
    b"\"o\"",
    b"\"set\"",
    b"\"t\"",
    b"\"m\"",
    b"\"puzzle_shown\"",
    b"\"e2e4\"",
    b"\"00112233445566778899aabbccddeeff\"",
    b"\xff",
    "é".as_bytes(),
    b"\n",
    b"\"c\":1",
    b"9223372036854775808",
];

fn random_line(rng: &mut Rng) -> Vec<u8> {
    match rng.below(3) {
        0 => (0..rng.below(80)).map(|_| rng.next() as u8).collect(),
        1 => (0..rng.below(40))
            .flat_map(|_| rng.pick(&PIECES).to_vec())
            .collect(),
        _ => {
            let mut line = rng
                .pick(&[MOVE, SHOWN, SOLVED, HINT, CYCLE])
                .as_bytes()
                .to_vec();
            for _ in 0..1 + rng.below(3) {
                if line.is_empty() {
                    break;
                }
                let at = rng.below(line.len());
                match rng.below(4) {
                    0 => line[at] ^= 1 << rng.below(8),
                    1 => {
                        line.remove(at);
                    }
                    2 => line.insert(at, *rng.pick(b"{}[]\":,\\-0123456789e. \x00\xff")),
                    _ => line.truncate(at),
                }
            }
            line
        }
    }
}

/// What the fast path takes, it writes back as a line it takes again, the same event.
fn taken_round_trips(line: &[u8]) {
    if let Some(event) = parse_line(line) {
        let again = line_of(&event);
        assert_eq!(parse_line(again.as_bytes()), Some(event));
    }
}

#[test]
fn every_truncation_and_bit_flip_of_the_vectors_is_safe() {
    for line in [MOVE, HINT, CYCLE, SHOWN, SOLVED] {
        let bytes = line.as_bytes();
        for cut in 0..bytes.len() {
            assert_eq!(parse_line(&bytes[..cut]), None);
            let content = [&bytes[..cut], b"\n"].concat();
            if let Ok(mut table) = EventsTable::new(&content) {
                while let Some(_p) = table.next_pending(&content).unwrap() {
                    table.add(&cycle_view()).unwrap();
                }
            }
        }
        for at in 0..bytes.len() {
            for bit in 0..8 {
                let mut flipped = bytes.to_vec();
                flipped[at] ^= 1 << bit;
                taken_round_trips(&flipped);
            }
        }
    }
}

#[test]
fn random_lines_never_panic() {
    let mut rng = Rng(7);
    for _ in 0..200_000 {
        taken_round_trips(&random_line(&mut rng));
    }
}

#[test]
fn random_members_never_panic() {
    let mut rng = Rng(11);
    let views = [cycle_view(), hint_view()];
    for _ in 0..5_000 {
        let mut content = Vec::new();
        for _ in 0..rng.below(30) {
            content.extend(random_line(&mut rng));
            if rng.below(10) > 0 {
                content.push(b'\n');
            }
        }
        let Ok(mut table) = EventsTable::new(&content) else {
            continue;
        };
        while let Some(p) = table.next_pending(&content).unwrap() {
            assert!(p.start <= p.end && p.end < content.len());
            table.add(rng.pick(&views)).unwrap();
        }
        let ids: Vec<u128> = table.ids().to_vec();
        let known: Vec<(u128, i64)> = (0..rng.below(4))
            .map(|_| {
                (
                    *rng.pick(&[SET, O1, 0, u128::MAX]),
                    *rng.pick(&[0, 1, 10, i64::MAX]),
                )
            })
            .collect();
        let others: Vec<(i64, u128, i64)> = (0..rng.below(4))
            .map(|_| {
                (
                    *rng.pick(&[i64::MIN, 0, i64::MAX]),
                    *rng.pick(&[O1, O2, u128::MAX]),
                    *rng.pick(&[i64::MIN, 1, i64::MAX]),
                )
            })
            .collect();
        let _ = table
            .check(&known, &others, &others, &others, &others)
            .unwrap();
        for event in table.fast_events() {
            assert!((event.origin as usize) < ids.len() && (event.set as usize) < ids.len());
        }
    }
}

#[test]
fn random_events_never_panic_when_written() {
    let mut rng = Rng(17);
    for _ in 0..20_000 {
        let wild = |rng: &mut Rng| {
            let random = rng.next() as i64;
            *rng.pick(&[i64::MIN, -1, 0, 1, i64::MAX, random])
        };
        let kind = *rng.pick(&EventKind::ALL);
        let event = Event {
            origin: u128::from(rng.next()),
            seq: wild(&mut rng),
            ord: wild(&mut rng),
            kind,
            ts: wild(&mut rng),
            off: wild(&mut rng),
            set: u128::MAX,
            cycle: wild(&mut rng),
            index: (rng.below(2) == 0).then(|| wild(&mut rng)),
            shown: (rng.below(2) == 0).then(|| wild(&mut rng)),
            ply: (rng.below(2) == 0).then(|| wild(&mut rng)),
            uci: Uci::parse(b"e2e4"),
            ok: (rng.below(2) == 0).then(|| rng.below(2) == 0),
        };
        let content = encode_events(&[event], &[], 1).unwrap();
        assert_eq!(frame(&content), Ok(1));
        taken_round_trips(&content[..content.len() - 1]);
    }
}

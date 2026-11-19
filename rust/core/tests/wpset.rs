//! The `.wpset` record codec (native DESIGN §11.12): the SPEC §3.9 vectors, card 02's
//! app-level pins of the set codec's messages and move indices (`app.json`), every bundled set
//! and opening decoded and re-encoded byte for byte, round trips of random legal lines, and
//! seeded garbage, truncated and mutated payloads (invariant 5: nothing may panic).

use std::io::Read;
use std::path::{Path, PathBuf};

use chesscore::wpset::{
    DecodedRecords, Reader, RecordError, WpsetError, decode_game, decode_records,
    en_passant_candidates, encode_game, encode_line, read_position, sorted_legal_moves,
    write_position, write_varint,
};
use chesscore::{EnPassantMode, Move, Position, RawPosition, STARTING_FEN, Square, Status};
use serde_json::Value;

fn repo() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..")
}

fn hex(text: &str) -> Vec<u8> {
    (0..text.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&text[i..i + 2], 16).unwrap())
        .collect()
}

fn to_hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn fen(text: &str) -> Position {
    Position::from_fen(text).unwrap()
}

fn mv(position: &Position, uci: &str) -> Move {
    position.parse_uci(uci).unwrap()
}

/// Python's `repr` of a `Status` flag (`<Status.NO_WHITE_KING|EMPTY: 2049>`), which the facade
/// writes with the Python class at run time.
fn status_repr(status: Status) -> String {
    let names: Vec<&str> = Status::MEMBERS
        .iter()
        .filter(|(_, flag)| status.contains(*flag))
        .map(|(name, _)| *name)
        .collect();
    format!("<Status.{}: {}>", names.join("|"), status.bits())
}

/// The message `setfile` reports (the illegal move's text as the core writes it).
fn text(error: &WpsetError) -> String {
    match error {
        WpsetError::Message(text) => text.clone(),
        WpsetError::InvalidPosition { fen, status } => {
            format!("invalid position: {fen} ({})", status_repr(*status))
        }
        WpsetError::IllegalMove { uci, fen, .. } => {
            format!("illegal move {} in {fen}", uci.as_deref().unwrap_or("?"))
        }
    }
}

fn record_text(error: &RecordError) -> String {
    match error.puzzle {
        Some(index) => format!("puzzle {index}: {}", text(&error.error)),
        None => text(&error.error),
    }
}

fn sorted_ucis(position: &Position) -> Vec<String> {
    let mut moves = Vec::new();
    sorted_legal_moves(position, &mut moves);
    moves.iter().map(|m| m.uci()).collect()
}

fn decode_position(bytes: &[u8]) -> Result<Position, WpsetError> {
    let mut reader = Reader::new(bytes, 0);
    let position = read_position(&mut reader)?;
    assert_eq!(reader.remaining(), 0);
    Ok(position)
}

fn encode_position(position: &Position) -> Result<Vec<u8>, WpsetError> {
    let mut out = Vec::new();
    write_position(position, &mut out).map(|()| out)
}

// --- SPEC §3.9 -------------------------------------------------------------------------------

#[test]
fn spec_test_vectors() {
    let initial = hex("ffff00000000ffff245336421111111199999999acdbbeca1e");
    let start = fen(STARTING_FEN);
    assert_eq!(encode_position(&start).unwrap(), initial);
    assert_eq!(decode_position(&initial).unwrap(), start);
    let moves = sorted_ucis(&start);
    assert_eq!(moves.len(), 20);
    for (index, uci) in [
        (0, "b1a3"),
        (1, "b1c3"),
        (2, "g1f3"),
        (3, "g1h3"),
        (4, "a2a3"),
        (13, "e2e4"),
        (19, "h2h4"),
    ] {
        assert_eq!(moves[index], uci);
    }

    let after = fen("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3");
    let squares: Vec<String> = en_passant_candidates(&after)
        .iter()
        .map(|s| s.name())
        .collect();
    assert_eq!(squares, ["d6", "f6"]);
    let bytes = encode_position(&after).unwrap();
    assert_eq!(
        to_hex(&bytes),
        "ffef00003800d7ff245336421111119191999999acdbbeca5e"
    );
    assert_eq!(bytes.last(), Some(&0x5e));
    let moves = sorted_ucis(&after);
    assert_eq!((moves.len(), moves[30].as_str()), (31, "e5f6"));
    // Decoded, the clocks are 0 and 1 (SPEC §3.5).
    let decoded = decode_position(&bytes).unwrap();
    assert_eq!(decoded.ep_square(), after.ep_square());
    assert_eq!(
        decoded.fen(EnPassantMode::Fen),
        "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 1"
    );
}

#[test]
fn an_uncapturable_en_passant_square_is_not_stored() {
    let position = fen("4k3/8/8/3p4/8/8/8/4K3 w - d6 0 2");
    assert_eq!(
        to_hex(&encode_position(&position).unwrap()),
        "1000000008000010960e00"
    );
}

// --- card 02's app-level pins (app.json) -----------------------------------------------------

fn app() -> Value {
    let path = repo().join("tests/chesscore/golden/app.json");
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn outcome(result: Result<String, String>) -> Value {
    match result {
        Ok(value) => serde_json::json!({ "ok": value }),
        Err(error) => serde_json::json!({ "error": error }),
    }
}

fn without(case: &Value, keys: &[&str]) -> Value {
    let mut case = case.clone();
    for key in keys {
        case.as_object_mut().unwrap().remove(*key);
    }
    case
}

#[test]
fn position_messages() {
    let app = app();
    for case in app["setfile"]["decode_position"].as_array().unwrap() {
        let bytes = hex(case["hex"].as_str().unwrap());
        let result = decode_position(&bytes)
            .and_then(|position| encode_position(&position))
            .map(|bytes| to_hex(&bytes))
            .map_err(|error| text(&error));
        assert_eq!(outcome(result), without(case, &["hex"]), "{case}");
    }
    for case in app["setfile"]["encode_position"].as_array().unwrap() {
        let position = fen(case["fen"].as_str().unwrap());
        let result = encode_position(&position)
            .map(|bytes| to_hex(&bytes))
            .map_err(|error| text(&error));
        assert_eq!(outcome(result), without(case, &["fen"]), "{case}");
    }
}

#[test]
fn move_indices_and_their_messages() {
    let app = app();
    for case in app["setfile"]["moves"].as_array().unwrap() {
        let position = fen(case["fen"].as_str().unwrap());
        let fen_text = position.fen(EnPassantMode::Legal);
        let moves = sorted_ucis(&position);
        let expected = without(case, &["fen", "uci", "index"]);
        if let Some(uci) = case["uci"].as_str() {
            let index = moves.iter().position(|m| m == uci);
            let actual = match index {
                Some(index) => serde_json::json!({ "ok": index }),
                None => serde_json::json!({ "error": format!("illegal move {uci} in {fen_text}") }),
            };
            assert_eq!(actual, expected, "{case}");
            // The encoder says the same.
            let m = Move::from_uci(uci).unwrap();
            let line = encode_line(&position, Some(m), &[Some(Move::null())]);
            if index.is_none() {
                assert_eq!(
                    line.map_err(|e| text(&e)),
                    Err(format!("illegal move {uci} in {fen_text}"))
                );
            }
        } else {
            let index = case["index"].as_u64().unwrap() as usize;
            let result = moves.get(index).cloned().ok_or_else(|| {
                format!(
                    "move index {index} out of range ({} legal) in {fen_text}",
                    moves.len()
                )
            });
            assert_eq!(outcome(result), expected, "{case}");
        }
    }
    for case in app["indices"].as_array().unwrap() {
        let position = decode_position(&hex(case["position"].as_str().unwrap())).unwrap();
        assert_eq!(
            position.fen(EnPassantMode::Legal),
            case["fen"].as_str().unwrap()
        );
        let expected: Vec<&str> = case["moves"]
            .as_array()
            .unwrap()
            .iter()
            .map(|m| m.as_str().unwrap())
            .collect();
        assert_eq!(sorted_ucis(&position), expected);
        let mut moves = Vec::new();
        sorted_legal_moves(&position, &mut moves);
        let packed: Vec<u64> = moves
            .iter()
            .map(|m| u64::from(m.to_packed().unwrap()))
            .collect();
        let pinned: Vec<u64> = case["move_ints"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_u64().unwrap())
            .collect();
        assert_eq!(packed, pinned);
        let raw = position.to_raw();
        let mut values: Vec<i128> = raw.pieces.iter().map(|&bb| i128::from(bb)).collect();
        values.extend([
            i128::from(raw.white),
            i128::from(raw.black),
            i128::from(raw.promoted),
            i128::from(raw.turn.is_white()),
            i128::from(raw.castling_rights),
            raw.ep_square.map_or(-1, |ep| i128::from(ep.to_u8())),
            i128::from(raw.halfmove_clock),
            i128::from(raw.fullmove_number),
        ]);
        let fields: Vec<i128> = case["fields"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| {
                v.as_u64()
                    .map(i128::from)
                    .or(v.as_i64().map(i128::from))
                    .unwrap()
            })
            .collect();
        assert_eq!(values, fields);
    }
}

/// Where the records start, how many there are, the minor version and the number of theme
/// names: the part of the header the Python caller reads, read here without its checks.
fn header(payload: &[u8]) -> (usize, usize, u8, usize) {
    let mut reader = Reader::new(payload, 0);
    let str = |reader: &mut Reader| -> Vec<u8> {
        let n = reader.varint().unwrap() as usize;
        reader.take(n).unwrap().to_vec()
    };
    assert_eq!(reader.take(4).unwrap(), b"WPST");
    let _major = reader.u8().unwrap();
    let minor = reader.u8().unwrap();
    reader.take(16).unwrap();
    str(&mut reader);
    let mut themes = 0;
    for _ in 0..reader.varint().unwrap() {
        let key = str(&mut reader);
        let value = str(&mut reader);
        if key == b"themes" && minor >= 1 {
            themes = value.split(|&b| b == b' ').count();
        }
    }
    for _ in 0..reader.varint().unwrap() {
        str(&mut reader);
    }
    let mut total = 0;
    for _ in 0..reader.varint().unwrap() {
        str(&mut reader);
        reader.varint().unwrap();
        total += reader.varint().unwrap() as usize;
    }
    (reader.offset(), total, minor, themes)
}

#[test]
fn payload_messages() {
    let app = app();
    for case in app["setfile"]["decode_payload"].as_array().unwrap() {
        let payload = hex(case["hex"].as_str().unwrap());
        let (start, count, minor, themes) = header(&payload);
        let result = decode_records(&payload, start, count, minor, themes);
        match (result, case["error"].as_str()) {
            (Err(error), Some(message)) => assert_eq!(record_text(&error), message),
            (Ok(_), None) => {}
            (result, _) => panic!("{case}: {result:?}"),
        }
    }
}

// --- the bundled sets and openings, byte for byte ------------------------------------------

fn bundled() -> Vec<(PathBuf, Vec<u8>)> {
    let resources = repo().join("src/chess_trainer/resources");
    let mut paths = Vec::new();
    for folder in ["sets", "openings"] {
        for entry in std::fs::read_dir(resources.join(folder)).unwrap() {
            let path = entry.unwrap().path();
            if path.extension().is_some_and(|e| e == "wpset") {
                paths.push(path);
            }
        }
    }
    paths.sort();
    paths
        .into_iter()
        .map(|path| {
            let mut file = std::fs::File::open(&path).unwrap();
            let mut decoder = ruzstd::decoding::StreamingDecoder::new(&mut file).unwrap();
            let mut payload = Vec::new();
            decoder.read_to_end(&mut payload).unwrap();
            (path, payload)
        })
        .collect()
}

fn reencoded(
    payload: &[u8],
    start: usize,
    minor: u8,
    themes: usize,
    decoded: &DecodedRecords,
) -> Vec<u8> {
    let mut out = payload[..start].to_vec();
    for record in &decoded.records {
        let solution: Vec<Option<Move>> = record.solution.iter().copied().map(Some).collect();
        let mut body = encode_line(&record.position, Some(record.setup), &solution).unwrap();
        let mask = decoded.masks[record.mask];
        if minor >= 1 && (record.rating.is_some() || record.mask != 0) {
            write_varint(&mut body, record.rating.map_or(0, |r| r + 1));
            body.extend_from_slice(mask);
            body.resize(body.len() + themes.div_ceil(8) - mask.len(), 0);
        }
        write_varint(&mut out, body.len() as u64);
        out.extend_from_slice(&body);
    }
    out
}

#[test]
fn bundled_sets_decode_and_encode_byte_for_byte() {
    let sets = bundled();
    let names: Vec<_> = sets
        .iter()
        .map(|(path, _)| path.file_name().unwrap().to_str().unwrap().to_owned())
        .collect();
    assert!(names.contains(&"default.wpset".to_owned()), "{names:?}");
    for (path, payload) in &sets {
        let (start, count, minor, themes) = header(payload);
        let decoded = decode_records(payload, start, count, minor, themes).unwrap();
        assert_eq!(decoded.records.len(), count, "{}", path.display());
        assert_eq!(
            reencoded(payload, start, minor, themes, &decoded),
            *payload,
            "{}",
            path.display()
        );
        for record in &decoded.records {
            assert_eq!(record.position.halfmove_clock(), 0);
            assert_eq!(record.position.fullmove_number(), 1);
            assert!(record.position.is_valid());
        }
    }
}

// --- round trips of random legal lines -------------------------------------------------------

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
}

const FENS: [&str; 6] = [
    STARTING_FEN,
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2",
    "1n2k3/P7/8/8/8/8/8/4K3 w - - 0 1",
    "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3",
    "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 b - - 0 1",
];

/// A position as a decoder gives it back: no promoted marks, clean castling rights, an en
/// passant square only if a capture is pseudo-legal, clocks 0 and 1.
fn normalized(position: &Position) -> Position {
    let mut result = *position;
    result.set_promoted(0);
    result.set_castling_rights(result.clean_castling_rights());
    if !result.has_pseudo_legal_en_passant() {
        result.set_ep_square(None);
    }
    result.set_halfmove_clock(0);
    result.set_fullmove_number(1);
    result
}

#[test]
fn random_lines_round_trip() {
    let mut rng = Rng(6);
    let mut records = Vec::new();
    let mut lines = Vec::new();
    for round in 0..600 {
        let mut position = fen(FENS[round % FENS.len()]);
        for _ in 0..rng.below(12) {
            let moves = position.legal_moves();
            if moves.is_empty() {
                break;
            }
            position.play_unchecked(moves[rng.below(moves.len())]);
        }
        let start = position;
        let mut board = position;
        let mut line = Vec::new();
        for _ in 0..1 + 2 * rng.below(6) + 1 {
            let moves = board.legal_moves();
            if moves.is_empty() {
                break;
            }
            let m = moves[rng.below(moves.len())];
            line.push(m);
            board.play_unchecked(m);
        }
        if line.len() < 2 || line.len() % 2 == 1 {
            continue;
        }
        let solution: Vec<Option<Move>> = line[1..].iter().copied().map(Some).collect();
        let body = encode_line(&start, Some(line[0]), &solution).unwrap();
        write_varint(&mut records, body.len() as u64);
        records.extend_from_slice(&body);
        lines.push((normalized(&start), line));
    }
    assert!(lines.len() > 300, "{}", lines.len());
    let decoded = decode_records(&records, 0, lines.len(), 0, 0).unwrap();
    for (record, (position, line)) in decoded.records.iter().zip(&lines) {
        assert_eq!(record.position, *position);
        assert_eq!(record.setup, line[0]);
        assert_eq!(record.solution, line[1..]);
        assert_eq!((record.rating, record.mask), (None, 0));
    }
}

#[test]
fn encoder_checks_in_order() {
    let start = fen(STARTING_FEN);
    let e4 = Some(mv(&start, "e2e4"));
    let e5 = Some(Move::from_uci("e7e5").unwrap());
    // the ply count comes first, then the position, then each move where it is played
    let even = encode_line(&Position::empty(), e4, &[e5, e5]);
    assert_eq!(
        even.map_err(|e| text(&e)),
        Err("solution must have an odd number of plies in 1..255: 2".to_owned())
    );
    assert!(matches!(
        encode_line(&Position::empty(), e4, &[e5]),
        Err(WpsetError::InvalidPosition { status, .. }) if status.bits() == 2051
    ));
    let none = encode_line(&start, None, &[e5]);
    assert!(matches!(
        none,
        Err(WpsetError::IllegalMove {
            ply: 0,
            uci: None,
            ..
        })
    ));
    let late = encode_line(&start, e4, &[e5, e5, e5]);
    assert_eq!(
        late.map_err(|e| text(&e)),
        Err(
            "illegal move e7e5 in rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
                .to_owned()
        )
    );
    let long = vec![e5; 257];
    assert!(
        matches!(encode_line(&start, e4, &long), Err(WpsetError::Message(m)) if m.ends_with(": 257"))
    );
    assert!(encode_line(&start, e4, &[]).is_err());
}

// --- games (`.wpgames`, SPEC §13.4) ----------------------------------------------------------

#[test]
fn random_games_round_trip() {
    let mut rng = Rng(7);
    for _ in 0..300 {
        let mut board = Position::starting();
        let mut moves = Vec::new();
        let mut indices = Vec::new();
        for _ in 0..rng.below(160) {
            let mut legal = Vec::new();
            sorted_legal_moves(&board, &mut legal);
            if legal.is_empty() {
                break;
            }
            let index = rng.below(legal.len());
            indices.push(index as u8);
            moves.push(legal[index]);
            board.play_unchecked(legal[index]);
        }
        let some: Vec<Option<Move>> = moves.iter().copied().map(Some).collect();
        assert_eq!(encode_game(&some).unwrap(), indices);
        assert_eq!(decode_game(&indices).unwrap(), moves);
    }
    assert_eq!(encode_game(&[]).unwrap(), Vec::<u8>::new());
    assert_eq!(decode_game(&[]).unwrap(), Vec::<Move>::new());
}

#[test]
fn game_messages() {
    let start = Position::starting();
    let e4 = Some(mv(&start, "e2e4"));
    let e5 = Some(Move::from_uci("e7e5").unwrap());
    // the first illegal move, with its ply and the position (clocks as played) it is not legal in
    let late = encode_game(&[e4, e5, e5]);
    assert!(matches!(late, Err(WpsetError::IllegalMove { ply: 2, .. })));
    assert_eq!(
        late.map_err(|e| text(&e)),
        Err(
            "illegal move e7e5 in rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
                .to_owned()
        )
    );
    assert!(matches!(
        encode_game(&[e4, None]),
        Err(WpsetError::IllegalMove {
            ply: 1,
            uci: None,
            ..
        })
    ));
    // 20 legal moves at the start: index 20 is out of range
    assert_eq!(
        decode_game(&[13, 20]).map_err(|e| text(&e)),
        Err("move index 20 out of range (20 legal) in \
             rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
            .to_owned())
    );
}

#[test]
fn random_game_bytes_never_panic() {
    let mut rng = Rng(63);
    for _ in 0..20_000 {
        let len = rng.below(120);
        let bytes: Vec<u8> = (0..len).map(|_| rng.next() as u8 % 48).collect();
        let _ = decode_game(&bytes);
    }
}

// --- garbage (invariant 5) -------------------------------------------------------------------

fn default_records() -> (Vec<u8>, usize, usize) {
    let sets = bundled();
    let (_, payload) = sets
        .iter()
        .find(|(path, _)| path.ends_with(Path::new("sets/default.wpset")))
        .unwrap();
    let (start, _, _, _) = header(payload);
    // The first 40 records, as their own payload.
    let mut reader = Reader::new(payload, start);
    for _ in 0..40 {
        let n = reader.varint().unwrap() as usize;
        reader.take(n).unwrap();
    }
    (payload[start..reader.offset()].to_vec(), 0, 40)
}

#[test]
fn truncated_and_mutated_records_never_panic() {
    let (records, start, count) = default_records();
    assert!(decode_records(&records, start, count, 0, 0).is_ok());
    for cut in 0..records.len() {
        let result = decode_records(&records[..cut], start, count, 0, 0);
        assert!(result.is_err(), "cut {cut}");
    }
    let mut rng = Rng(60);
    for _ in 0..4000 {
        let mut mutated = records.clone();
        for _ in 0..1 + rng.below(3) {
            let pos = rng.below(mutated.len());
            match rng.below(4) {
                0 => mutated[pos] = rng.next() as u8,
                1 => {
                    mutated.remove(pos);
                }
                2 => mutated.insert(pos, rng.next() as u8),
                _ => mutated[pos] ^= 1 << rng.below(8),
            }
        }
        let minor = rng.below(3) as u8;
        let themes = rng.below(20);
        let _ = decode_records(&mutated, start, count, minor, themes);
        let _ = decode_records(&mutated, start, count + 1, minor, themes);
    }
}

#[test]
fn random_bytes_and_absurd_arguments_never_panic() {
    let mut rng = Rng(61);
    for _ in 0..20_000 {
        let len = rng.below(200);
        let bytes: Vec<u8> = (0..len).map(|_| rng.next() as u8).collect();
        let start = rng.below(len + 3);
        let count = match rng.below(4) {
            0 => usize::MAX,
            1 => 1_000_000,
            _ => rng.below(5),
        };
        let themes = if rng.below(4) == 0 {
            usize::MAX
        } else {
            rng.below(40)
        };
        let _ = decode_records(&bytes, start, count, rng.next() as u8, themes);
    }
    // A huge count reserves nothing for records that cannot be there.
    assert!(decode_records(&[0; 3], 0, usize::MAX, 1, usize::MAX).is_err());
    assert!(decode_records(&[], 7, 1, 1, 0).is_err());
}

#[test]
fn random_encoder_inputs_never_panic() {
    let mut rng = Rng(62);
    for _ in 0..20_000 {
        let mut pieces = [0u64; 6];
        let mut white = 0;
        let mut black = 0;
        for _ in 0..rng.below(20) {
            let square = 1u64 << rng.below(64);
            if (white | black) & square != 0 {
                continue;
            }
            pieces[rng.below(6)] |= square;
            if rng.below(2) == 0 {
                white |= square
            } else {
                black |= square
            }
        }
        let raw = RawPosition {
            pieces,
            white,
            black,
            promoted: rng.next(),
            turn: if rng.below(2) == 0 {
                chesscore::Color::White
            } else {
                chesscore::Color::Black
            },
            castling_rights: rng.next(),
            ep_square: Square::new(rng.below(70) as u32),
            halfmove_clock: rng.next(),
            fullmove_number: rng.next(),
        };
        let position = Position::from_raw(&raw).unwrap();
        let random_move = |rng: &mut Rng| match rng.below(5) {
            0 => None,
            _ => Move::from_packed(rng.below(1 << 15) as u32),
        };
        let setup = random_move(&mut rng);
        let solution: Vec<Option<Move>> =
            (0..rng.below(300)).map(|_| random_move(&mut rng)).collect();
        let _ = encode_line(&position, setup, &solution);
        // and the legal lines of valid positions encode
        if position.is_valid() {
            let moves = position.legal_moves();
            if let Some(&m) = moves.first() {
                let after = position.play(m);
                if let Some(&reply) = after.legal_moves().first() {
                    assert!(encode_line(&position, Some(m), &[Some(reply)]).is_ok());
                }
            }
        }
    }
}

//! The core against card 02's golden fixtures, read in place from `tests/chesscore/golden/`
//! (native DESIGN §5.6, §11.8): `fen.json`, `edge.json`, `sweep.jsonl.zst` (every record,
//! decompressed with ruzstd), `queries.json`, `moves.json` and `names.json`. Errors are
//! checked by kind, and their messages rebuilt with the mapping the bindings will use
//! (`message()` plus a stand-in for Python's `repr`).

use std::io::Read;
use std::path::PathBuf;

use chesscore::attacks::{
    DIAG_RAYS, FILE_RAYS, KING_ATTACKS, KNIGHT_ATTACKS, PAWN_ATTACKS, RANK_RAYS, between, line,
};
use chesscore::bitboard::{
    BB_A1, BB_ALL, BB_EMPTY, BB_H1, BB_RANK_1, BB_RANK_8, BB_SQUARES, flip_horizontal, popcount,
    scan_forward,
};
use chesscore::fen::{is_python_whitespace, parse_clock_ascii};
use chesscore::{
    Board, ClockValue, Color, EnPassantMode, FenError, FenQuote, Move, ParseUciError, Piece,
    PieceType, Position, STARTING_FEN, SanError, Square, Status, UciError,
};
use serde_json::Value;

fn golden_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../tests/chesscore/golden")
}

fn load(name: &str) -> Value {
    let text = std::fs::read_to_string(golden_dir().join(name)).unwrap();
    serde_json::from_str(&text).unwrap()
}

fn zstd_lines(name: &str) -> Vec<String> {
    let mut file = std::fs::File::open(golden_dir().join(name)).unwrap();
    let mut decoder = ruzstd::decoding::StreamingDecoder::new(&mut file).unwrap();
    let mut text = String::new();
    decoder.read_to_string(&mut text).unwrap();
    text.lines().map(str::to_owned).collect()
}

// --- Small helpers ------------------------------------------------------------------------

fn s(value: &Value) -> &str {
    value.as_str().unwrap()
}

fn u(value: &Value) -> u64 {
    value.as_u64().unwrap()
}

fn b(value: &Value) -> bool {
    value.as_bool().unwrap()
}

fn strings(value: &Value) -> Vec<String> {
    value
        .as_array()
        .unwrap()
        .iter()
        .map(|v| s(v).to_owned())
        .collect()
}

fn square(value: u64) -> Square {
    Square::new(u32::try_from(value).unwrap()).unwrap()
}

fn opt_square(value: &Value) -> Option<Square> {
    value.as_u64().map(square)
}

fn uci(m: Move) -> String {
    m.uci()
}

fn ucis(moves: &[Move]) -> Vec<String> {
    moves.iter().map(|&m| m.uci()).collect()
}

fn mv(text: &str) -> Move {
    Move::from_uci(text).unwrap()
}

/// A stand-in for Python's `repr` of the strings in the fixtures (the bindings use the real
/// one): single quotes unless the text has one and no double quote; backslash, the quote,
/// `\n`, `\r`, `\t` and other control characters escaped; everything else as it is.
fn py_repr(text: &str) -> String {
    let quote = if text.contains('\'') && !text.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::from(quote);
    for c in text.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if (c as u32) < 0x20 || c as u32 == 0x7f => {
                out.push_str(&format!("\\x{:02x}", c as u32))
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

/// A stand-in for the bindings' clock parser (Python's `int()`): the ASCII parser plus the
/// full-width digits the fixtures use.
fn python_int(text: &str) -> ClockValue {
    let ascii: String = text
        .chars()
        .map(|c| match c {
            '\u{ff10}'..='\u{ff19}' => char::from_u32(c as u32 - 0xff10 + u32::from(b'0')).unwrap(),
            c => c,
        })
        .collect();
    parse_clock_ascii(&ascii)
}

/// The Python exception class and message of each error, as the bindings will build them.
fn fen_error(error: FenError, fen: &str) -> (String, String) {
    let (text, quote) = error.message();
    let tail = match quote {
        FenQuote::Nothing => String::new(),
        FenQuote::Whole => py_repr(fen),
        FenQuote::BoardPart => py_repr(
            fen.split(is_python_whitespace)
                .find(|p| !p.is_empty())
                .unwrap_or(""),
        ),
    };
    ("ValueError".to_owned(), format!("{text}{tail}"))
}

fn uci_error(error: UciError, text: &str) -> (String, String) {
    (
        "InvalidMoveError".to_owned(),
        format!("{}{}", error.message(), py_repr(text)),
    )
}

fn parse_uci_error(error: ParseUciError, text: &str, fen: &str) -> (String, String) {
    match error {
        ParseUciError::Invalid(error) => uci_error(error, text),
        ParseUciError::Illegal => (
            "IllegalMoveError".to_owned(),
            format!("illegal uci: {} in {fen}", py_repr(text)),
        ),
    }
}

fn san_error(error: SanError, san: &str, fen: &str) -> (String, String) {
    let r = py_repr(san);
    match error {
        SanError::Invalid => ("InvalidMoveError".to_owned(), format!("invalid san: {r}")),
        SanError::Illegal => (
            "IllegalMoveError".to_owned(),
            format!("illegal san: {r} in {fen}"),
        ),
        SanError::Ambiguous => (
            "AmbiguousMoveError".to_owned(),
            format!("ambiguous san: {r} in {fen}"),
        ),
        SanError::NoMatchingLegalMove(m) => (
            "IllegalMoveError".to_owned(),
            format!(
                "no matching legal move for {} ({} -> {}) in {fen}",
                m.uci(),
                m.from,
                m.to
            ),
        ),
        SanError::MissingPromotion => (
            "IllegalMoveError".to_owned(),
            format!("missing promotion piece type: {r} in {fen}"),
        ),
    }
}

fn expected_error(value: &Value) -> (String, Option<String>) {
    let pair = value.as_array().unwrap();
    (s(&pair[0]).to_owned(), pair[1].as_str().map(str::to_owned))
}

fn assert_error(expected: &Value, actual: (String, String)) {
    let (class, message) = expected_error(expected);
    assert_eq!(actual.0, class);
    if let Some(message) = message {
        assert_eq!(actual.1, message);
    }
}

// --- Shared position checks ---------------------------------------------------------------

const B32: &[u8] = b"0123456789abcdefghijklmnopqrstuv";

fn flags(position: &Position, m: Move) -> u64 {
    u64::from(position.is_capture(m))
        | u64::from(position.is_en_passant(m)) << 1
        | u64::from(position.is_castling(m)) << 2
        | u64::from(position.is_kingside_castling(m)) << 3
        | u64::from(position.gives_check(m)) << 4
}

fn check_moves(
    position: &Position,
    legal: &[String],
    captures: &[String],
    ep: &[String],
    not_legal: &[String],
) {
    assert_eq!(ucis(&position.legal_moves()), legal);
    assert_eq!(position.count_legal_moves(), legal.len());
    assert_eq!(ucis(&position.legal_captures(BB_ALL, BB_ALL)), captures);
    let mut targets: Vec<Square> = captures.iter().map(|c| mv(c).to).collect();
    targets.sort();
    targets.dedup();
    for target in targets {
        let masked: Vec<String> = captures
            .iter()
            .filter(|c| mv(c).to == target)
            .cloned()
            .collect();
        assert_eq!(ucis(&position.legal_captures(BB_ALL, target.bb())), masked);
    }
    assert_eq!(ucis(&position.legal_ep(BB_ALL, BB_ALL)), ep);
    for text in legal {
        assert!(position.is_legal(mv(text)), "{text} legal");
    }
    for text in not_legal {
        assert!(!position.is_legal(mv(text)), "{text} not legal");
    }
}

fn check_full(board: &Board, record: &Value) {
    let p = board.position();
    let fen = p.fen(EnPassantMode::Legal);
    assert_eq!(fen, s(&record["fen"]));
    assert_eq!(p.fen(EnPassantMode::Fen), s(&record["fen_ep"]));
    assert_eq!(p.epd(EnPassantMode::Legal), s(&record["epd"]));
    assert_eq!(p.board_fen(false), s(&record["board_fen"]));
    assert_eq!(u64::from(p.status().bits()), u(&record["status"]), "{fen}");
    assert_eq!(p.is_valid(), b(&record["valid"]));
    assert_eq!(p.turn().is_white(), b(&record["turn"]));
    assert_eq!(p.castling_rights(), u(&record["castling_rights"]));
    assert_eq!(p.clean_castling_rights(), u(&record["clean_castling"]));
    assert_eq!(p.ep_square(), opt_square(&record["ep_square"]));
    assert_eq!(p.halfmove_clock(), u(&record["halfmove_clock"]));
    assert_eq!(p.fullmove_number(), u(&record["fullmove_number"]));
    assert_eq!(board.ply(), u(&record["ply"]));
    assert_eq!(p.has_pseudo_legal_en_passant(), b(&record["pseudo_ep"]));
    assert_eq!(p.has_legal_en_passant(), b(&record["legal_ep"]));
    assert_eq!(p.mirror().fen(EnPassantMode::Fen), s(&record["mirror"]));
    assert_eq!(
        p.transform(flip_horizontal).fen(EnPassantMode::Fen),
        s(&record["flip"])
    );
    if !b(&record["valid"]) {
        assert!(record.get("legal").is_none());
        return;
    }
    let legal = strings(&record["legal"]);
    check_moves(
        p,
        &legal,
        &strings(&record["captures"]),
        &strings(&record["ep_moves"]),
        &strings(&record["not_legal"]),
    );
    let moves: Vec<Move> = legal.iter().map(|t| mv(t)).collect();
    let san: Vec<String> = moves.iter().map(|&m| p.san(m)).collect();
    assert_eq!(san, strings(&record["san"]), "{fen}");
    let expected_flags: Vec<u64> = record["flags"].as_array().unwrap().iter().map(u).collect();
    assert_eq!(
        moves.iter().map(|&m| flags(p, m)).collect::<Vec<_>>(),
        expected_flags,
        "{fen}"
    );
    assert_eq!(p.is_check(), b(&record["check"]));
    assert_eq!(p.is_checkmate(), b(&record["checkmate"]));
    assert_eq!(p.is_stalemate(), b(&record["stalemate"]));
    assert_eq!(
        p.is_insufficient_material(),
        b(&record["insufficient"]),
        "{fen}"
    );
    assert_eq!(board.is_game_over(), b(&record["game_over"]));
    let repetition: Vec<bool> = (1..=5).map(|n| board.is_repetition(n)).collect();
    let expected: Vec<bool> = record["repetition"]
        .as_array()
        .unwrap()
        .iter()
        .map(b)
        .collect();
    assert_eq!(repetition, expected, "{fen}");
}

// --- fen.json -----------------------------------------------------------------------------

#[test]
fn fen_parsing() {
    let fixture = load("fen.json");
    let cases = fixture["cases"].as_array().unwrap();
    assert_eq!(cases.len(), 60);
    for case in cases {
        let input = case["in"].as_str();
        let parsed = match input {
            None => Ok(Position::empty()),
            Some(text) => Position::from_fen_with(text, python_int),
        };
        if let Some(error) = case.get("error") {
            let text = input.unwrap();
            assert_error(error, fen_error(parsed.unwrap_err(), text));
            assert_eq!(Position::from_fen(text).err(), parsed.err(), "{text:?}");
            continue;
        }
        let p = parsed.unwrap_or_else(|e| panic!("{input:?}: {e:?}"));
        let expected = &case["board"];
        assert_eq!(p.fen(EnPassantMode::Legal), s(&expected["fen"]));
        assert_eq!(p.fen(EnPassantMode::Fen), s(&expected["fen_ep"]));
        assert_eq!(p.turn().is_white(), b(&expected["turn"]));
        assert_eq!(
            p.castling_rights(),
            u(&expected["castling_rights"]),
            "{input:?}"
        );
        assert_eq!(p.ep_square(), opt_square(&expected["ep_square"]));
        assert_eq!(p.halfmove_clock(), u(&expected["halfmove_clock"]));
        assert_eq!(p.fullmove_number(), u(&expected["fullmove_number"]));
        assert_eq!(p.promoted(), u(&expected["promoted"]));
        assert_eq!(p.occupied(), u(&expected["occupied"]));
        assert_eq!(
            u64::from(p.status().bits()),
            u(&expected["status"]),
            "{input:?}"
        );
        // The ASCII parser agrees except where a clock needs Python's Unicode digits.
        if let Some(text) = input {
            if text.is_ascii() {
                assert_eq!(Position::from_fen(text), Ok(p));
            } else {
                assert_eq!(Position::from_fen(text), Err(FenError::HalfmoveInvalid));
            }
        }
    }
    let empty = &fixture["empty"];
    let p = Position::empty();
    assert_eq!(p.fen(EnPassantMode::Legal), s(&empty["fen"]));
    assert_eq!(u64::from(p.status().bits()), u(&empty["status"]));
    assert_eq!(p.occupied(), u(&empty["occupied"]));
}

// --- edge.json ----------------------------------------------------------------------------

#[test]
fn edge_scenarios() {
    let fixture = load("edge.json");
    let scenarios = fixture["scenarios"].as_array().unwrap();
    assert_eq!(scenarios.len(), 76);
    let mut records = 0;
    for scenario in scenarios {
        let name = s(&scenario["name"]);
        let start =
            Position::from_fen(s(&scenario["start"])).unwrap_or_else(|e| panic!("{name}: {e:?}"));
        let mut board = Board::new(start);
        let expected = scenario["records"].as_array().unwrap();
        check_full(&board, &expected[0]);
        let moves: Vec<Move> = strings(&scenario["moves"]).iter().map(|t| mv(t)).collect();
        assert_eq!(moves.len() + 1, expected.len());
        for (&m, record) in moves.iter().zip(&expected[1..]) {
            board.push(m);
            check_full(&board, record);
        }
        records += expected.len();
        if let Some(&last) = moves.last() {
            assert_eq!(board.peek(), Some(last));
            let popped: Vec<Move> = moves.iter().map(|_| board.pop().unwrap()).collect();
            assert_eq!(popped, moves.iter().rev().copied().collect::<Vec<_>>());
            assert_eq!(
                board.position().fen(EnPassantMode::Fen),
                s(&expected[0]["fen_ep"])
            );
            assert_eq!(board.move_stack().len(), 0);
        }
    }
    assert_eq!(records, 185);
}

// --- sweep.jsonl.zst ----------------------------------------------------------------------

fn split(value: Option<&Value>) -> Vec<String> {
    value
        .and_then(Value::as_str)
        .map(|t| t.split_whitespace().map(str::to_owned).collect())
        .unwrap_or_default()
}

#[test]
fn sweep_in_full() {
    let lines = zstd_lines("sweep.jsonl.zst");
    let header: Value = serde_json::from_str(&lines[0]).unwrap();
    let expected_records = u(&header["records"]);
    let mut checked = 0;
    for line in &lines[1..] {
        let record: Value = serde_json::from_str(line).unwrap();
        let input = s(&record["in"]);
        let p = Position::from_fen(input).unwrap_or_else(|e| panic!("{input}: {e:?}"));
        let fen = record.get("fen").map_or(input, s);
        assert_eq!(p.fen(EnPassantMode::Legal), fen);
        assert_eq!(
            p.fen(EnPassantMode::Fen),
            record.get("fen_ep").map_or(input, s)
        );
        assert_eq!(
            p.epd(EnPassantMode::Legal),
            fen.split(' ').take(4).collect::<Vec<_>>().join(" ")
        );
        let legal = split(record.get("legal"));
        assert_eq!(ucis(&p.legal_moves()), legal, "{input}");
        assert_eq!(p.board_fen(false), fen.split(' ').next().unwrap());
        assert_eq!(p.status(), Status::VALID, "{input}");
        check_moves(
            &p,
            &legal,
            &split(record.get("captures")),
            &split(record.get("ep")),
            &split(record.get("not_legal")),
        );
        let board = Board::new(p);
        let state = u64::from(p.is_check())
            | u64::from(p.is_checkmate()) << 1
            | u64::from(p.is_stalemate()) << 2
            | u64::from(p.is_insufficient_material()) << 3
            | u64::from(board.is_game_over()) << 4
            | u64::from(p.has_pseudo_legal_en_passant()) << 5
            | u64::from(p.has_legal_en_passant()) << 6;
        assert_eq!(state, u(&record["state"]), "{input}");
        let moves: Vec<Move> = legal.iter().map(|t| mv(t)).collect();
        let san: Vec<String> = moves.iter().map(|&m| p.san(m)).collect();
        assert_eq!(san.join(" "), record.get("san").map_or("", s), "{input}");
        let flag_text: String = moves
            .iter()
            .map(|&m| char::from(B32[usize::try_from(flags(&p, m)).unwrap()]))
            .collect();
        assert_eq!(flag_text, record.get("flags").map_or("", s), "{input}");
        checked += 1;
    }
    assert_eq!(checked, expected_records);
    assert_eq!(checked, 24_410);
}

// --- queries.json -------------------------------------------------------------------------

#[test]
fn queries() {
    let fixture = load("queries.json");
    let positions = fixture["positions"].as_array().unwrap();
    assert_eq!(positions.len(), 157);
    for case in positions {
        let input = s(&case["in"]);
        let p = Position::from_fen(input).unwrap();
        let raw = p.to_raw();
        let fields = case["fields"].as_array().unwrap();
        let bitboards = raw
            .pieces
            .iter()
            .chain([&raw.white, &raw.black, &raw.promoted]);
        for (i, &bb) in bitboards.enumerate() {
            assert_eq!(bb, u(&fields[i]), "{input} field {i}");
        }
        let ep = raw
            .ep_square
            .map_or(-1, |sq| i64::try_from(sq.index()).unwrap());
        assert_eq!(u64::from(raw.turn.is_white()), u(&case["fields"][9]));
        assert_eq!(raw.castling_rights, u(&case["fields"][10]));
        assert_eq!(ep, case["fields"][11].as_i64().unwrap());
        assert_eq!(raw.halfmove_clock, u(&case["fields"][12]));
        assert_eq!(raw.fullmove_number, u(&case["fields"][13]));
        assert_eq!(Position::from_raw(&raw), Ok(p));
        assert_eq!(p.occupied(), u(&case["occupied"]));

        let map: Vec<(u64, String)> = p
            .piece_map(BB_ALL)
            .iter()
            .map(|(sq, pc)| (sq.index() as u64, pc.symbol().to_string()))
            .collect();
        let expected_map: Vec<(u64, String)> = case["piece_map"]
            .as_array()
            .unwrap()
            .iter()
            .map(|pair| (u(&pair[0]), s(&pair[1]).to_owned()))
            .collect();
        assert_eq!(map, expected_map);
        for sq in Square::all() {
            let expected = expected_map.iter().find(|(i, _)| *i == sq.index() as u64);
            let piece =
                expected.and_then(|(_, symbol)| Piece::from_symbol(symbol.chars().next().unwrap()));
            assert_eq!(p.piece_at(sq), piece);
            assert_eq!(p.piece_type_at(sq), piece.map(|pc| pc.piece_type));
            assert_eq!(p.color_at(sq), piece.map(|pc| pc.color));
        }
        for symbol in "PNBRQKpnbrqk".chars() {
            let piece = Piece::from_symbol(symbol).unwrap();
            let squares: Vec<u64> = scan_forward(p.pieces_mask(piece.piece_type, piece.color))
                .map(|sq| sq.index() as u64)
                .collect();
            let expected: Vec<u64> = case["pieces"][symbol.to_string()]
                .as_array()
                .unwrap()
                .iter()
                .map(u)
                .collect();
            assert_eq!(squares, expected);
        }
        let kings: Vec<Option<u64>> = [Color::White, Color::Black]
            .map(|c| p.king(c).map(|sq| sq.index() as u64))
            .to_vec();
        let expected_kings: Vec<Option<u64>> = case["kings"]
            .as_array()
            .unwrap()
            .iter()
            .map(Value::as_u64)
            .collect();
        assert_eq!(kings, expected_kings);
        let attacks: Vec<u64> = Square::all().iter().map(|&sq| p.attacks_mask(sq)).collect();
        let expected_attacks: Vec<u64> =
            case["attacks"].as_array().unwrap().iter().map(u).collect();
        assert_eq!(attacks, expected_attacks);
        let castling = [
            p.has_kingside_castling_rights(Color::White),
            p.has_queenside_castling_rights(Color::White),
            p.has_kingside_castling_rights(Color::Black),
            p.has_queenside_castling_rights(Color::Black),
        ];
        let expected_castling: Vec<bool> =
            case["castling"].as_array().unwrap().iter().map(b).collect();
        assert_eq!(castling.to_vec(), expected_castling);
        assert_eq!(p.mirror().fen(EnPassantMode::Fen), s(&case["mirror"]));
        assert_eq!(
            p.transform(flip_horizontal).fen(EnPassantMode::Fen),
            s(&case["flip"])
        );
        assert_eq!(
            p.mirror()
                .transform(flip_horizontal)
                .fen(EnPassantMode::Fen),
            s(&case["mirror_flip"])
        );
    }
}

// --- moves.json ---------------------------------------------------------------------------

fn piece_type_value(value: &Value) -> Option<PieceType> {
    value
        .as_u64()
        .map(|n| PieceType::from_u8(u8::try_from(n).unwrap()).unwrap())
}

#[test]
fn move_from_uci() {
    let fixture = load("moves.json");
    let cases = fixture["from_uci"].as_array().unwrap();
    assert_eq!(cases.len(), 30);
    for case in cases {
        let input = s(&case["in"]);
        let parsed = Move::from_uci(input);
        if let Some(error) = case.get("error") {
            assert_error(error, uci_error(parsed.unwrap_err(), input));
            continue;
        }
        let m = parsed.unwrap();
        let fields = case["move"].as_array().unwrap();
        assert_eq!(m.from.index() as u64, u(&fields[0]));
        assert_eq!(m.to.index() as u64, u(&fields[1]));
        assert_eq!(m.promotion, piece_type_value(&fields[2]));
        assert_eq!(m.drop, piece_type_value(&fields[3]));
        assert_eq!(uci(m), s(&case["uci"]));
        assert_eq!(m.to_string(), s(&case["str"]));
        assert_eq!(!m.is_null(), b(&case["bool"]));
        assert_eq!(Move::from_uci(&m.uci()), Ok(m));
    }
    for case in fixture["constructed"].as_array().unwrap() {
        let args = case["args"].as_array().unwrap();
        let m = Move::new(
            square(u(&args[0])),
            square(u(&args[1])),
            piece_type_value(&args[2]),
            piece_type_value(&args[3]),
        );
        assert_eq!(uci(m), s(&case["uci"]));
        assert_eq!(!m.is_null(), b(&case["bool"]));
        assert_eq!(m == Move::null(), s(&case["uci"]) == "0000");
    }
}

#[test]
fn parse_and_push_uci() {
    let fixture = load("moves.json");
    let cases = fixture["parse_uci"].as_array().unwrap();
    assert_eq!(cases.len(), 32);
    for case in cases {
        let fen = s(&case["fen"]);
        let text = s(&case["uci"]);
        let mut board = Board::new(Position::from_fen(fen).unwrap());
        if let Some(error) = case.get("error") {
            let parsed = board.position().parse_uci(text);
            assert_error(error, parse_uci_error(parsed.unwrap_err(), text, fen));
            assert_eq!(board.push_uci(text).err(), parsed.err());
            assert_eq!(board.position().fen(EnPassantMode::Legal), fen);
            continue;
        }
        assert_eq!(
            board.position().parse_uci(text).map(uci).as_deref(),
            Ok(s(&case["move"]))
        );
        assert_eq!(
            board.push_uci(text).map(uci).as_deref(),
            Ok(s(&case["move"]))
        );
        assert_eq!(
            board.position().fen(EnPassantMode::Legal),
            s(&case["after"])
        );
    }
}

#[test]
fn parse_and_push_san() {
    let fixture = load("moves.json");
    let cases = fixture["parse_san"].as_array().unwrap();
    assert_eq!(cases.len(), 115);
    for case in cases {
        let fen = s(&case["fen"]);
        let text = s(&case["san"]);
        let mut board = Board::new(Position::from_fen(fen).unwrap());
        if let Some(error) = case.get("error") {
            let parsed = board.position().parse_san(text);
            let error_value = parsed.unwrap_err_or_else(text);
            assert_error(error, san_error(error_value, text, fen));
            assert_eq!(board.push_san(text).err(), Some(error_value));
            assert_eq!(board.position().fen(EnPassantMode::Legal), fen);
            continue;
        }
        let parsed = board.position().parse_san(text);
        assert_eq!(
            parsed.map(uci).as_deref(),
            Ok(s(&case["move"])),
            "{text:?} in {fen}"
        );
        assert_eq!(
            board.push_san(text).map(uci).as_deref(),
            Ok(s(&case["move"]))
        );
        assert_eq!(
            board.position().fen(EnPassantMode::Legal),
            s(&case["after"])
        );
    }
}

trait UnwrapErrOrElse<E> {
    fn unwrap_err_or_else(self, context: &str) -> E;
}

impl<T: std::fmt::Debug, E> UnwrapErrOrElse<E> for Result<T, E> {
    fn unwrap_err_or_else(self, context: &str) -> E {
        match self {
            Ok(value) => panic!("{context:?} parsed as {value:?}"),
            Err(error) => error,
        }
    }
}

#[test]
fn variation_san_and_san_and_push() {
    let fixture = load("moves.json");
    let cases = fixture["variations"].as_array().unwrap();
    assert_eq!(cases.len(), 8);
    for case in cases {
        let fen = s(&case["fen"]);
        let start = Position::from_fen(fen).unwrap();
        let line: Vec<Move> = strings(&case["moves"]).iter().map(|t| mv(t)).collect();
        match case.get("variation_san_error") {
            Some(error) => {
                let refused = start.variation_san(&line).unwrap_err();
                assert_error(error, ("IllegalMoveError".to_owned(), refused.to_string()));
            }
            None => assert_eq!(
                start.variation_san(&line).as_deref(),
                Ok(s(&case["variation_san"]))
            ),
        }
        let mut board = Board::new(start);
        let san: Vec<String> = line.iter().map(|&m| board.san_and_push(m)).collect();
        assert_eq!(san, strings(&case["san_and_push"]));
        assert_eq!(
            board.position().fen(EnPassantMode::Legal),
            s(&case["after"])
        );
    }
}

#[test]
fn is_legal() {
    let fixture = load("moves.json");
    for case in fixture["is_legal"].as_array().unwrap() {
        let p = Position::from_fen(s(&case["fen"])).unwrap();
        assert_eq!(p.is_legal(mv(s(&case["uci"]))), b(&case["legal"]), "{case}");
    }
}

fn pushed(spec: &Value) -> Board {
    let mut board = Board::new(Position::from_fen(s(&spec[0])).unwrap());
    for text in strings(&spec[1]) {
        board.push(mv(&text));
    }
    board
}

#[test]
fn board_equality() {
    let fixture = load("moves.json");
    for case in fixture["equality"].as_array().unwrap() {
        let (a, other) = (pushed(&case["a"]), pushed(&case["b"]));
        assert_eq!(a.board_eq(&other), b(&case["equal"]), "{case}");
        assert_eq!(other.board_eq(&a), b(&case["equal"]), "{case}");
    }
}

#[test]
fn copies_and_the_move_stack() {
    let fixture = load("moves.json");
    for case in fixture["copies"].as_array().unwrap() {
        let mut board = pushed(&serde_json::json!([case["fen"], case["moves"]]));
        for (copy, expected) in [
            (board.copy(true), &case["copy"]),
            (board.copy(false), &case["copy_no_stack"]),
        ] {
            assert_eq!(
                copy.move_stack().map(uci).collect::<Vec<_>>(),
                strings(&expected["stack"])
            );
            assert_eq!(copy.board_eq(&board), b(&expected["equal"]));
            assert_eq!(copy.is_repetition(2), b(&expected["repetition2"]));
            assert_eq!(copy.ply(), u(&expected["ply"]));
        }
        assert_eq!(board.peek().map(uci).as_deref(), Some(s(&case["peek"])));
        let popped: Vec<String> = strings(&case["moves"])
            .iter()
            .map(|_| uci(board.pop().unwrap()))
            .collect();
        assert_eq!(popped, strings(&case["popped"]));
        assert_eq!(
            board.position().fen(EnPassantMode::Legal),
            s(&case["after_pops"])
        );
    }
}

// --- names.json ---------------------------------------------------------------------------

#[test]
fn names_constants_and_tables() {
    let names = load("names.json");
    assert_eq!(STARTING_FEN, s(&names["STARTING_FEN"]));
    assert_eq!(
        chesscore::types::FILE_NAMES.map(String::from).to_vec(),
        strings(&names["FILE_NAMES"])
    );
    assert_eq!(
        chesscore::types::RANK_NAMES.map(String::from).to_vec(),
        strings(&names["RANK_NAMES"])
    );
    assert_eq!(Color::ALL.map(Color::is_white).to_vec(), vec![true, false]);
    let types = &names["piece_types"];
    assert_eq!(
        PieceType::ALL.map(|t| t as u64).to_vec(),
        types["PIECE_TYPES"]
            .as_array()
            .unwrap()
            .iter()
            .map(u)
            .collect::<Vec<_>>()
    );
    assert_eq!(
        PieceType::ALL.map(|t| t.name().to_owned()).to_vec(),
        strings(&types["piece_name"])
    );
    assert_eq!(
        PieceType::ALL.map(|t| t.symbol().to_string()).to_vec(),
        strings(&types["piece_symbol"])
    );

    let squares = &names["squares"];
    assert_eq!(
        Square::all().map(Square::name).to_vec(),
        strings(&squares["square_name"])
    );
    assert_eq!(
        Square::all().map(|sq| u64::from(sq.file())).to_vec(),
        squares["square_file"]
            .as_array()
            .unwrap()
            .iter()
            .map(u)
            .collect::<Vec<_>>()
    );
    assert_eq!(
        Square::all().map(|sq| u64::from(sq.rank())).to_vec(),
        squares["square_rank"]
            .as_array()
            .unwrap()
            .iter()
            .map(u)
            .collect::<Vec<_>>()
    );
    let distances: Vec<String> = Square::all()
        .iter()
        .map(|&a| {
            Square::all()
                .iter()
                .map(|&other| a.distance(other).to_string())
                .collect()
        })
        .collect();
    assert_eq!(distances, strings(&squares["distance"]));
    for case in names["parse_square"].as_array().unwrap() {
        let parsed = Square::parse(s(&case["in"]));
        match case.get("square") {
            Some(sq) => assert_eq!(parsed.map(|p| p.index() as u64), Some(u(sq))),
            None => assert_eq!(parsed, None),
        }
    }
    for case in names["pieces"].as_array().unwrap() {
        let input = s(&case["in"]);
        let mut chars = input.chars();
        let parsed = match (chars.next(), chars.next()) {
            (Some(c), None) => Piece::from_symbol(c),
            _ => None,
        };
        match case.get("symbol") {
            Some(symbol) => {
                let piece = parsed.unwrap();
                assert_eq!(piece.symbol().to_string(), s(symbol));
                assert_eq!(piece.piece_type as u64, u(&case["piece_type"]));
                assert_eq!(piece.color.is_white(), b(&case["color"]));
            }
            None => assert_eq!(parsed, None),
        }
    }

    let status = &names["status"];
    let members: Vec<(String, u64)> = Status::MEMBERS
        .iter()
        .map(|(n, st)| ((*n).to_owned(), u64::from(st.bits())))
        .collect();
    let expected: Vec<(String, u64)> = status["members"]
        .as_array()
        .unwrap()
        .iter()
        .map(|pair| (s(&pair[0]).to_owned(), u(&pair[1])))
        .collect();
    assert_eq!(members, expected);
    assert_eq!(u64::from(Status::VALID.bits()), u(&status["STATUS_VALID"]));

    let bitboards = &names["bitboards"];
    let list = |key: &str| {
        bitboards[key]
            .as_array()
            .unwrap()
            .iter()
            .map(u)
            .collect::<Vec<_>>()
    };
    assert_eq!(BB_EMPTY, u(&bitboards["BB_EMPTY"]));
    assert_eq!(BB_RANK_1, u(&bitboards["BB_RANK_1"]));
    assert_eq!(BB_RANK_8, u(&bitboards["BB_RANK_8"]));
    assert_eq!(BB_A1, u(&bitboards["BB_A1"]));
    assert_eq!(BB_H1, u(&bitboards["BB_H1"]));
    assert_eq!(BB_SQUARES.to_vec(), list("BB_SQUARES"));
    assert_eq!(KNIGHT_ATTACKS.to_vec(), list("BB_KNIGHT_ATTACKS"));
    assert_eq!(KING_ATTACKS.to_vec(), list("BB_KING_ATTACKS"));
    let pawn: Vec<Vec<u64>> = bitboards["BB_PAWN_ATTACKS"]
        .as_array()
        .unwrap()
        .iter()
        .map(|row| row.as_array().unwrap().iter().map(u).collect())
        .collect();
    assert_eq!(
        vec![PAWN_ATTACKS[0].to_vec(), PAWN_ATTACKS[1].to_vec()],
        pawn
    );
    let rays = &bitboards["empty_board_rays"];
    let ray = |key: &str| {
        rays[key]
            .as_array()
            .unwrap()
            .iter()
            .map(u)
            .collect::<Vec<_>>()
    };
    assert_eq!(DIAG_RAYS.to_vec(), ray("diag"));
    assert_eq!(RANK_RAYS.to_vec(), ray("rank"));
    assert_eq!(FILE_RAYS.to_vec(), ray("file"));

    for case in names["masks"].as_array().unwrap() {
        let mask = u(&case["mask"]);
        assert_eq!(u64::from(popcount(mask)), u(&case["popcount"]));
        let scanned: Vec<u64> = scan_forward(mask).map(|sq| sq.index() as u64).collect();
        assert_eq!(
            scanned,
            case["scan_forward"]
                .as_array()
                .unwrap()
                .iter()
                .map(u)
                .collect::<Vec<_>>()
        );
        assert_eq!(flip_horizontal(mask), u(&case["flip_horizontal"]));
    }
}

#[test]
fn rays_between_and_lines_agree() {
    for a in Square::all() {
        for other in Square::all() {
            let aligned = line(a, other) != 0;
            assert_eq!(
                aligned,
                a != other
                    && (DIAG_RAYS[a.index()] | RANK_RAYS[a.index()] | FILE_RAYS[a.index()])
                        & other.bb()
                        != 0
            );
            assert_eq!(between(a, other) & !line(a, other), 0);
        }
    }
}

//! The PGN reader (native DESIGN §12) against card 02's `pgn.json`, read in place: for every
//! text, the games `read_game` finds one after another (headers with the roster's defaults,
//! errors with their messages rebuilt, the root, every node in preorder with its SAN, comment,
//! NAGs and clock, the main line) and the `read_headers` offsets. Then the properties the
//! streaming facade relies on (a game read from a prefix ending at a blank line is the game read
//! from the whole text), seeded garbage and truncated input (nothing may panic, every result is
//! well formed), and variations nested 100,000 deep (no recursion on the input, invariant 5).
//! The facade's own checks (exporter text, arrows, the variant rule) are in
//! `tests/chesscore/test_golden_pgn.py`.

use std::path::PathBuf;

use chesscore::pgn::{
    self, Clock, Game, Nag, ReadErrorKind, ReadOptions, ReadOutcome, Root, RootChoice,
};
use chesscore::{EnPassantMode, FenError, FenQuote, Move, Position, SanError};
use serde_json::Value;

fn golden_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../tests/chesscore/golden")
}

fn load(name: &str) -> Value {
    let text = std::fs::read_to_string(golden_dir().join(name)).unwrap();
    serde_json::from_str(&text).unwrap()
}

const ROSTER: [(&str, &str); 7] = [
    ("Event", "?"),
    ("Site", "?"),
    ("Date", "????.??.??"),
    ("Round", "?"),
    ("White", "?"),
    ("Black", "?"),
    ("Result", "*"),
];

const SUPPORTED_VARIANTS: [&str; 11] = [
    "standard",
    "chess",
    "classical",
    "normal",
    "illegal",
    "from position",
    "chess960",
    "chess 960",
    "fischerandom",
    "fischerrandom",
    "fischer random",
];

fn options(at_eof: bool) -> ReadOptions {
    ReadOptions {
        at_eof,
        ..ReadOptions::default()
    }
}

/// Every game of `text`, as the facade's repeated `read_game` calls find them (the first line
/// of each loses its byte-order marks), with the char offset after each.
fn read_all(text: &str, headers_only: bool) -> (Vec<(usize, Game)>, usize) {
    let options = ReadOptions {
        at_eof: true,
        headers_only,
        ..ReadOptions::default()
    };
    let mut pos = 0;
    let mut games = Vec::new();
    loop {
        match pgn::read_game(&text[pos..], &options) {
            ReadOutcome::Incomplete => panic!("incomplete at the end of the text"),
            ReadOutcome::End { consumed } => return (games, pos + consumed),
            ReadOutcome::Game(game) => {
                let start = pos;
                pos += game.consumed;
                assert!(text.is_char_boundary(pos));
                games.push((start, *game));
            }
        }
    }
}

fn chars(text: &str, bytes: usize) -> usize {
    text[..bytes].chars().count()
}

/// The headers as `Game.headers` lists them: the roster first (its defaults where missing),
/// then the others in text order.
fn game_headers(game: &Game) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for (name, default) in ROSTER {
        let value = game.headers.iter().find(|(n, _)| n == name);
        out.push((
            name.to_owned(),
            value.map_or(default.to_owned(), |(_, v)| v.clone()),
        ));
    }
    for (name, value) in &game.headers {
        if !ROSTER.iter().any(|(n, _)| n == name) {
            out.push((name.clone(), value.clone()));
        }
    }
    out
}

fn read_headers_list(game: &Game) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for (name, _) in ROSTER {
        if let Some((n, v)) = game.headers.iter().find(|(n, _)| n == name) {
            out.push((n.clone(), v.clone()));
        }
    }
    for (name, value) in &game.headers {
        if !ROSTER.iter().any(|(n, _)| n == name) {
            out.push((name.clone(), value.clone()));
        }
    }
    out
}

fn header<'a>(game: &'a Game, name: &str) -> Option<&'a str> {
    game.headers
        .iter()
        .find(|(n, _)| n == name)
        .map(|(_, v)| v.as_str())
}

/// Python's `repr` of the strings these messages quote (ASCII without quotes or backslashes in
/// every fixture message).
fn py_repr(text: &str) -> String {
    assert!(text.is_ascii() && !text.contains(['\'', '\\']), "{text:?}");
    format!("'{text}'")
}

fn fen_message(error: FenError, fen: &str) -> String {
    let (text, quote) = error.message();
    match quote {
        FenQuote::Nothing => text.to_owned(),
        FenQuote::Whole => format!("{text}{}", py_repr(fen)),
        FenQuote::BoardPart => format!(
            "{text}{}",
            py_repr(fen.split_whitespace().next().unwrap_or(""))
        ),
    }
}

/// The game's errors as the facade records them: `[class, message]`.
fn errors(game: &Game) -> Vec<(String, String)> {
    let mut out = Vec::new();
    if let Some(variant) = header(game, "Variant")
        && !SUPPORTED_VARIANTS.contains(&variant.to_lowercase().as_str())
    {
        out.push((
            "ValueError".to_owned(),
            format!("unsupported variant: {variant}"),
        ));
    }
    if game.root == Root::BadFen {
        let fen = header(game, "FEN").unwrap();
        let error = Position::from_fen(fen).unwrap_err();
        out.push(("ValueError".to_owned(), fen_message(error, fen)));
    }
    for error in &game.errors {
        let token = py_repr(&error.token);
        let fen = &error.fen;
        let (class, message) = match &error.kind {
            ReadErrorKind::San(SanError::Invalid) => {
                ("InvalidMoveError", format!("invalid san: {token}"))
            }
            ReadErrorKind::San(SanError::Illegal) => {
                ("IllegalMoveError", format!("illegal san: {token} in {fen}"))
            }
            ReadErrorKind::San(SanError::Ambiguous) => (
                "AmbiguousMoveError",
                format!("ambiguous san: {token} in {fen}"),
            ),
            ReadErrorKind::San(SanError::NoMatchingLegalMove { shown, from, to }) => (
                "IllegalMoveError",
                format!(
                    "no matching legal move for {} ({from} -> {to}) in {fen}",
                    shown.uci()
                ),
            ),
            ReadErrorKind::San(SanError::MissingPromotion) => (
                "IllegalMoveError",
                format!("missing promotion piece type: {token} in {fen}"),
            ),
            ReadErrorKind::Unbalanced => ("ValueError", "unbalanced".to_owned()),
        };
        out.push((class.to_owned(), message));
    }
    out
}

fn nag(nag: &Nag) -> u64 {
    match nag {
        Nag::Small(value) => *value,
        Nag::Big(_) => panic!("no big NAG in the fixtures"),
    }
}

/// The tree in preorder, main continuation first, as the fixture writes it: `[parent, uci,
/// san, comment, sorted nags, clock, is_mainline]` (arrows are the facade's).
fn node_rows(game: &Game, root: &Position) -> Vec<Value> {
    let nodes = &game.nodes;
    let mut children = vec![Vec::new(); nodes.len()];
    for (index, node) in nodes.iter().enumerate().skip(1) {
        children[node.parent.unwrap() as usize].push(index);
    }
    let parents: Vec<Option<u32>> = nodes
        .iter()
        .skip(1)
        .map(|n| n.parent.filter(|&p| p > 0).map(|p| p - 1))
        .collect();
    let moves: Vec<Move> = nodes.iter().skip(1).map(|n| n.mv).collect();
    let (sans, _, _) = pgn::tree_sans_numbered(root, &parents, &moves);
    let mut mainline = vec![false; nodes.len()];
    mainline[0] = true;
    for index in pgn::mainline(nodes) {
        mainline[index] = true;
    }
    let mut rows = Vec::new();
    let mut stack: Vec<(i64, usize)> = vec![(-1, 0)];
    while let Some((parent, index)) = stack.pop() {
        let node = &nodes[index];
        let row_index = rows.len() as i64;
        let (uci, san) = if index == 0 {
            (Value::Null, Value::Null)
        } else {
            (node.mv.uci().into(), sans[index - 1].clone().into())
        };
        let mut nags: Vec<u64> = node.nags.iter().map(nag).collect();
        nags.sort_unstable();
        nags.dedup();
        let clock = match pgn::comment_clock(&node.comment) {
            Clock::Seconds(seconds) => Value::from(seconds),
            Clock::None | Clock::NeedsPython => Value::Null,
        };
        rows.push(serde_json::json!([
            parent,
            uci,
            san,
            node.comment,
            nags,
            clock,
            mainline[index]
        ]));
        for &child in children[index].iter().rev() {
            stack.push((row_index, child));
        }
    }
    rows
}

#[test]
fn fixture_texts() {
    let fixture = load("pgn.json");
    for case in fixture["read"].as_array().unwrap() {
        let name = case["name"].as_str().unwrap();
        let text = case["text"].as_str().unwrap();
        let (games, _) = read_all(text, false);
        let expected = case["games"].as_array().unwrap();
        assert_eq!(games.len(), expected.len(), "{name}");
        for ((_, game), want) in games.iter().zip(expected) {
            let headers: Vec<(String, String)> = want["headers"]
                .as_array()
                .unwrap()
                .iter()
                .map(|h| (h[0].as_str().unwrap().into(), h[1].as_str().unwrap().into()))
                .collect();
            assert_eq!(game_headers(game), headers, "{name}");
            let want_errors: Vec<(String, String)> = want["errors"]
                .as_array()
                .unwrap()
                .iter()
                .map(|e| (e[0].as_str().unwrap().into(), e[1].as_str().unwrap().into()))
                .collect();
            assert_eq!(errors(game), want_errors, "{name}");
            if want.get("board_error").is_some() {
                assert_eq!(game.root, Root::BadFen, "{name}");
                assert_eq!(game.nodes.len(), 1, "{name}: the movetext is skipped");
                continue;
            }
            let Root::Position(root) = game.root else {
                panic!("{name}: no root");
            };
            assert_eq!(
                root.fen(EnPassantMode::Legal),
                want["board"].as_str().unwrap(),
                "{name}"
            );
            let rows = node_rows(game, &root);
            let want_rows: Vec<Value> = want["nodes"]
                .as_array()
                .unwrap()
                .iter()
                .map(|r| {
                    let r = r.as_array().unwrap();
                    serde_json::json!([r[0], r[1], r[2], r[3], r[4], r[5], r[7]])
                })
                .collect();
            assert_eq!(rows, want_rows, "{name}");
        }
        let (heads, end) = read_all(text, true);
        let found: Vec<Value> = heads
            .iter()
            .map(|(offset, game)| {
                let pairs: Vec<Value> = read_headers_list(game)
                    .into_iter()
                    .map(|(k, v)| serde_json::json!([k, v]))
                    .collect();
                serde_json::json!([chars(text, *offset), pairs])
            })
            .collect();
        assert_eq!(&Value::from(found), &case["read_headers"], "{name}");
        assert_eq!(
            chars(text, end),
            case["end"].as_u64().unwrap() as usize,
            "{name}"
        );
    }
}

/// The streaming facade reads a game's lines up to a blank line (or the end) and asks again
/// with more while the game is incomplete; the game it gets must be the one the whole text
/// gives. Checked at every line end of every fixture text.
#[test]
fn prefixes_ending_at_a_line_agree_with_the_whole_text() {
    let fixture = load("pgn.json");
    for case in fixture["read"].as_array().unwrap() {
        let text = case["text"].as_str().unwrap();
        let (games, _) = read_all(text, false);
        let Some((_, first)) = games.first() else {
            continue;
        };
        for (end, _) in text.match_indices('\n') {
            match pgn::read_game(&text[..=end], &options(false)) {
                ReadOutcome::Incomplete => {}
                ReadOutcome::End { .. } => panic!("no game in a prefix of a text with one"),
                ReadOutcome::Game(game) => {
                    assert_eq!(game.consumed, end + 1, "a game ends with its prefix");
                    assert_eq!(*game, *first, "{}", case["name"]);
                    break;
                }
            }
        }
    }
}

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

const TOKENS: [&str; 52] = [
    "e4",
    "e5",
    "Nf3",
    "Nc6",
    "Qxd2",
    "O-O",
    "0-0-0",
    "--",
    "Z0",
    "0000",
    "@@@@",
    "e8=Q",
    "N@e4",
    "1.",
    "1...",
    "(",
    ")",
    "((",
    "))",
    "{c}",
    "{",
    "}",
    ";c\n",
    "\n",
    "\n\n",
    "%x\n",
    "$3",
    "$",
    "!?",
    "??",
    "1-0",
    "0-1",
    "1/2-1/2",
    "*",
    "[A \"b\"]\n",
    "[FEN \"bad\"]\n",
    "[FEN \"8/8/8/8/8/8/8/8 w - - 0 1\"]\n",
    "[FEN \"4k3/8/8/8/8/8/8/4K3 w - - 0 99999999999999999999999\"]\n",
    "[Variant \"foo\"]\n",
    "\u{feff}",
    "\r\n",
    "\t",
    "\u{a0}",
    "é",
    "[%clk 0:01:00]",
    "{[%clk 99999999999999999999999999999999:00:00]}",
    "$99999999999999999999999",
    "x",
    "#",
    "\"",
    "]",
    "[",
];

fn check_game(text: &str, game: &Game) {
    assert!(game.consumed <= text.len() && text.is_char_boundary(game.consumed));
    assert_eq!(game.nodes[0].parent, None);
    for (index, node) in game.nodes.iter().enumerate().skip(1) {
        assert!((node.parent.unwrap() as usize) < index);
        let _ = pgn::comment_clock(&node.comment);
    }
    if let Root::Position(root) = &game.root {
        let parents: Vec<Option<u32>> = game
            .nodes
            .iter()
            .skip(1)
            .map(|n| n.parent.filter(|&p| p > 0).map(|p| p - 1))
            .collect();
        let moves: Vec<Move> = game.nodes.iter().skip(1).map(|n| n.mv).collect();
        let (sans, _, _) = pgn::tree_sans_numbered(root, &parents, &moves);
        assert_eq!(sans.len(), moves.len());
    }
}

fn exercise(text: &str) {
    for at_eof in [false, true] {
        for headers_only in [false, true] {
            let options = ReadOptions {
                at_eof,
                headers_only,
                root: RootChoice::FromHeaders,
                keep_bom: false,
            };
            if let ReadOutcome::Game(game) = pgn::read_game(text, &options) {
                check_game(text, &game);
            }
        }
        let (games, consumed) = pgn::read_games(text, at_eof);
        assert!(consumed <= text.len() && text.is_char_boundary(consumed));
        let mut start = 0;
        for game in &games {
            check_game(&text[start..], game);
            start += game.consumed;
        }
        assert!(start <= consumed);
    }
}

#[test]
fn garbage_does_not_panic() {
    let fixture = load("pgn.json");
    let texts: Vec<&str> = fixture["read"]
        .as_array()
        .unwrap()
        .iter()
        .map(|c| c["text"].as_str().unwrap())
        .collect();
    for seed in 0..2 {
        let mut rng = Rng(seed);
        for _ in 0..1500 {
            let text = match rng.below(3) {
                0 => {
                    let bytes: Vec<u8> = (0..rng.below(200)).map(|_| rng.next() as u8).collect();
                    String::from_utf8_lossy(&bytes).into_owned()
                }
                1 => (0..rng.below(60))
                    .map(|_| TOKENS[rng.below(TOKENS.len())])
                    .collect::<Vec<_>>()
                    .join(["", " ", "\n"][rng.below(3)]),
                _ => {
                    let source = texts[rng.below(texts.len())];
                    let mut text: Vec<char> = source.chars().collect();
                    for _ in 0..rng.below(8) {
                        let at = rng.below(text.len() + 1);
                        match rng.below(3) {
                            0 if at < text.len() => {
                                text.remove(at);
                            }
                            1 => {
                                let token = TOKENS[rng.below(TOKENS.len())];
                                for (k, c) in token.chars().enumerate() {
                                    text.insert(at + k, c);
                                }
                            }
                            _ => text.insert(
                                at,
                                char::from_u32(rng.next() as u32 % 0x3000).unwrap_or('?'),
                            ),
                        }
                    }
                    text.into_iter().collect()
                }
            };
            exercise(&text);
        }
    }
}

#[test]
fn truncated_input_does_not_panic() {
    let fixture = load("pgn.json");
    for case in fixture["read"].as_array().unwrap() {
        let text = case["text"].as_str().unwrap();
        let step = (text.len() / 60).max(1);
        for end in (0..=text.len()).step_by(step) {
            if text.is_char_boundary(end) {
                exercise(&text[..end]);
            }
        }
    }
}

/// `1. e4 ( 1. d4 ( 1. d4 …`: parentheses 100,000 deep (each a sibling of the last), and the
/// fixture's chain, each variation branching from the previous one's second move, 100,000
/// variations deep in the tree. Neither may recurse.
#[test]
fn variations_nested_100000_deep() {
    let depth = 100_000;
    let wide = format!("1. e4 {}{} *", "( 1. d4 ".repeat(depth), ")".repeat(depth));
    let ReadOutcome::Game(game) = pgn::read_game(&wide, &options(true)) else {
        panic!("no game");
    };
    assert!(game.errors.is_empty());
    assert_eq!(game.nodes.len(), depth + 2);
    let block = "( 6. Ra3 a5 ( 6... Ra7 7. Ra1 ( 7. Ra2 a5 ( 7... Ra8 8. Ra1 ";
    let head = "1. a3 ( 1. a4 a5 ( 1... a6 2. Ra2 ( 2. Ra3 a5 ( 2... Ra7 3. Ra1 ( 3. Ra2 a5 ( 3... \
                Ra8 4. Ra1 ( 4. Ra3 a5 ( 4... Ra7 5. Ra1 ( 5. Ra2 a5 ( 5... Ra8 6. Ra1 ";
    let opened = head.matches('(').count() + 4 * (depth / 4);
    let deep = format!("{head}{}{} *", block.repeat(depth / 4), " )".repeat(opened));
    let ReadOutcome::Game(game) = pgn::read_game(&deep, &options(true)) else {
        panic!("no game");
    };
    assert!(game.errors.is_empty());
    let mut tree_depth = 0;
    let mut at = game.nodes.len() - 1;
    while let Some(parent) = game.nodes[at].parent {
        at = parent as usize;
        tree_depth += 1;
    }
    assert!(tree_depth > depth, "{tree_depth}");
    check_game(&deep, &game);
}

#[test]
fn a_fen_clock_above_u64_is_the_cores_refusal() {
    let text = "[FEN \"4k3/8/8/8/8/8/8/4K3 w - - 0 99999999999999999999999\"]\n\n1. Kd2 *";
    let ReadOutcome::Game(game) = pgn::read_game(text, &options(true)) else {
        panic!("no game");
    };
    assert_eq!(game.root, Root::BadFen);
    let fen = header(&game, "FEN").unwrap();
    assert_eq!(Position::from_fen(fen), Err(FenError::FullmoveInvalid));
    assert_eq!(game.nodes.len(), 1);
    let deferred = "[FEN \"4k3/8/8/8/8/8/8/4K3 w - - \u{ff10} 1\"]\n\n1. Kd2 *";
    let ReadOutcome::Game(game) = pgn::read_game(deferred, &options(true)) else {
        panic!("no game");
    };
    assert_eq!(game.root, Root::Deferred);
    let given = ReadOptions {
        root: RootChoice::Given(Some(
            Position::from_fen("4k3/8/8/8/8/8/8/4K3 w - - 0 1").unwrap(),
        )),
        ..options(true)
    };
    let ReadOutcome::Game(game) = pgn::read_game(deferred, &given) else {
        panic!("no game");
    };
    assert_eq!(game.nodes.len(), 2);
}

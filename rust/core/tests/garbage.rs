//! Deterministic garbage-input tests (invariant 5, native DESIGN §11.8): seeded random bytes,
//! strings and mutations of real FENs and SAN go into every parser, and random — mostly
//! impossible — positions and moves through every query, the move generator, SAN and
//! `play_unchecked`. Nothing may panic (the test profile keeps overflow checks on), and what
//! the parsers accept must write back and parse again.

use chesscore::bitboard::{BB_ALL, flip_horizontal, flip_vertical};
use chesscore::{
    Board, Color, EnPassantMode, Move, Piece, PieceType, Position, RawPosition, Square,
};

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

    fn chance(&mut self, percent: u64) -> bool {
        self.next() % 100 < percent
    }

    fn pick<'a, T>(&mut self, items: &'a [T]) -> &'a T {
        &items[self.below(items.len())]
    }

    fn square(&mut self) -> Square {
        Square::new((self.next() % 64) as u32).unwrap()
    }

    fn piece_type(&mut self) -> Option<PieceType> {
        PieceType::from_u8((self.next() % 8) as u8)
    }
}

const SEEDS: u64 = 4;

const FENS: [&str; 6] = [
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2",
    "1n2k3/P7/8/8/8/8/8/4K3 w - - 0 1",
    "4k3/8/8/8/8/2N3N1/8/4K3 w - - 0 1",
    "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 b - - 99 150",
];

const SANS: [&str; 14] = [
    "e4", "Nf3", "O-O", "0-0-0", "exd6", "a8=Q+", "Nce4", "Qb5c4", "e2e4", "--", "Z0", "Kxd7#",
    "axb8N", "R1h2",
];

/// Characters FEN, SAN and UCI are made of, plus some that only look like them.
const ALPHABET: &[char] = &[
    'p',
    'n',
    'b',
    'r',
    'q',
    'k',
    'P',
    'N',
    'B',
    'R',
    'Q',
    'K',
    'a',
    'c',
    'd',
    'e',
    'f',
    'g',
    'h',
    'x',
    'w',
    'Z',
    'O',
    '0',
    '1',
    '2',
    '3',
    '4',
    '5',
    '6',
    '7',
    '8',
    '9',
    '/',
    ' ',
    '\t',
    '\n',
    '-',
    '+',
    '#',
    '=',
    '@',
    '~',
    '_',
    '.',
    '\u{0}',
    '\u{1c}',
    '\u{a0}',
    '\u{ff10}',
    '\u{b9}',
    'é',
    '\u{212a}',
    '\u{1f600}',
];

fn random_bytes(rng: &mut Rng) -> String {
    let len = rng.below(90);
    let bytes: Vec<u8> = (0..len).map(|_| (rng.next() & 0xff) as u8).collect();
    String::from_utf8_lossy(&bytes).into_owned()
}

fn random_text(rng: &mut Rng) -> String {
    let len = rng.below(80);
    (0..len).map(|_| *rng.pick(ALPHABET)).collect()
}

fn mutate(rng: &mut Rng, text: &str) -> String {
    let mut chars: Vec<char> = text.chars().collect();
    for _ in 0..=rng.below(4) {
        let at = if chars.is_empty() {
            0
        } else {
            rng.below(chars.len())
        };
        match rng.below(3) {
            0 if !chars.is_empty() => {
                chars.remove(at);
            }
            1 if !chars.is_empty() => chars[at] = *rng.pick(ALPHABET),
            _ => chars.insert(at, *rng.pick(ALPHABET)),
        }
    }
    chars.into_iter().collect()
}

fn random_move(rng: &mut Rng) -> Move {
    let from = rng.square();
    let to = if rng.chance(70) { rng.square() } else { from };
    let promotion = if rng.chance(20) {
        rng.piece_type()
    } else {
        None
    };
    let drop = if rng.chance(5) {
        rng.piece_type()
    } else {
        None
    };
    Move::new(from, to, promotion, drop)
}

/// Random piece placement (any number of kings, pawns on back ranks…), turn, castling rights,
/// en passant square and clocks: mostly impossible positions.
fn random_position(rng: &mut Rng) -> Position {
    let mut position = Position::empty();
    for _ in 0..rng.below(40) {
        if let Some(piece_type) = rng.piece_type() {
            let color = Color::from_bool(rng.chance(50));
            position.set_piece_at(rng.square(), Piece::new(piece_type, color), rng.chance(10));
        }
    }
    if rng.chance(30) {
        // The kings a real position has, somewhere.
        position.set_piece_at(
            rng.square(),
            Piece::new(PieceType::King, Color::White),
            false,
        );
        position.set_piece_at(
            rng.square(),
            Piece::new(PieceType::King, Color::Black),
            false,
        );
    }
    position.set_turn(Color::from_bool(rng.chance(50)));
    position.set_castling_rights(if rng.chance(50) {
        rng.next()
    } else {
        rng.next() & 0x8100_0000_0000_0081
    });
    position.set_ep_square(if rng.chance(50) {
        Some(rng.square())
    } else {
        None
    });
    position.set_halfmove_clock(if rng.chance(10) {
        u64::MAX - rng.next() % 3
    } else {
        rng.next() % 200
    });
    position.set_fullmove_number(if rng.chance(10) {
        u64::MAX - rng.next() % 3
    } else {
        rng.next() % 200
    });
    position
}

/// Every query, generator, writer and transform on `position`, and SAN and play for its legal
/// moves and some random ones.
fn exercise(rng: &mut Rng, position: &Position) {
    let _ = position.status();
    let fen = position.fen(EnPassantMode::Fen);
    let again = Position::from_fen(&fen).unwrap_or_else(|e| panic!("{fen}: {e:?}"));
    let mut expected = *position; // a fullmove number of 0 (only settable) reads back as 1
    expected.set_fullmove_number(position.fullmove_number().max(1));
    assert_eq!(
        again.fen(EnPassantMode::Fen),
        expected.fen(EnPassantMode::Fen)
    );
    let _ = (
        position.fen(EnPassantMode::Legal),
        position.epd(EnPassantMode::Xfen),
        position.board_fen(true),
    );
    let _ = (
        position.mirror(),
        position.transform(flip_horizontal),
        position.transform(flip_vertical),
    );
    let _ = (
        position.is_check(),
        position.is_checkmate(),
        position.is_stalemate(),
    );
    let _ = (
        position.is_insufficient_material(),
        position.has_legal_en_passant(),
        position.ply(),
    );
    let _ = (
        position.legal_captures(BB_ALL, BB_ALL),
        position.legal_ep(BB_ALL, BB_ALL),
    );
    let _ = position.piece_map(BB_ALL);
    for square in Square::all() {
        let _ = (position.attacks_mask(square), position.piece_at(square));
    }
    let raw = position.to_raw();
    assert_eq!(Position::from_raw(&raw).as_ref(), Ok(position));
    let legal = position.legal_moves();
    for &m in &legal {
        assert!(position.is_legal(m));
        let san = position.san(m);
        let _ = position.parse_san(&san);
        let _ = (
            position.gives_check(m),
            position.is_castling(m),
            position.is_capture(m),
        );
        let _ = position.play(m).status();
    }
    let mut board = Board::new(*position);
    for _ in 0..6 {
        let m = if !legal.is_empty() && rng.chance(50) {
            *rng.pick(&legal)
        } else {
            random_move(rng)
        };
        let _ = (
            board.position().san(m),
            board.position().is_legal(m),
            board.position().gives_check(m),
        );
        board.push(m);
        let _ = (
            board.is_game_over(),
            board.is_repetition(3),
            board.position().legal_moves(),
        );
    }
    while board.pop().is_some() {}
    assert_eq!(board.position(), position);
    let line: Vec<Move> = (0..4).map(|_| random_move(rng)).collect();
    let _ = position.variation_san(&line);
    for _ in 0..4 {
        let _ = position.parse_san(&random_text(rng));
        let uci = random_move(rng).uci();
        let _ = position.parse_uci(&mutate(rng, &uci));
    }
}

#[test]
fn parsers_take_any_bytes() {
    for seed in 0..SEEDS {
        let mut rng = Rng(seed);
        let start = Position::starting();
        for _ in 0..2_000 {
            let text = if rng.chance(50) {
                random_bytes(&mut rng)
            } else {
                random_text(&mut rng)
            };
            if let Ok(position) = Position::from_fen(&text) {
                exercise(&mut rng, &position);
            }
            let _ = Move::from_uci(&text);
            let _ = start.parse_uci(&text);
            let _ = start.parse_san(&text);
            if let Ok(m) = Move::from_uci(&text) {
                assert_eq!(Move::from_uci(&m.uci()), Ok(m));
            }
        }
    }
}

#[test]
fn mutated_fens_and_san() {
    for seed in 0..SEEDS {
        let mut rng = Rng(100 + seed);
        for _ in 0..1_500 {
            let fen = *rng.pick(&FENS);
            let fen = mutate(&mut rng, fen);
            if let Ok(position) = Position::from_fen(&fen) {
                exercise(&mut rng, &position);
                let san = *rng.pick(&SANS);
                let san = mutate(&mut rng, san);
                let _ = position.parse_san(&san);
            }
        }
    }
}

#[test]
fn random_positions_and_moves() {
    for seed in 0..SEEDS {
        let mut rng = Rng(200 + seed);
        for _ in 0..1_000 {
            let position = random_position(&mut rng);
            exercise(&mut rng, &position);
        }
    }
}

#[test]
fn random_raw_integers() {
    let mut rng = Rng(300);
    for _ in 0..5_000 {
        let mut pieces = [0u64; 6];
        for bb in &mut pieces {
            *bb = if rng.chance(50) {
                rng.next() & rng.next() & rng.next()
            } else {
                0
            };
        }
        let occupied = pieces.iter().fold(0, |acc, bb| acc | bb);
        let white = if rng.chance(80) {
            occupied & rng.next()
        } else {
            rng.next()
        };
        let raw = RawPosition {
            pieces,
            white,
            black: if rng.chance(80) {
                occupied & !white
            } else {
                rng.next()
            },
            promoted: rng.next() & rng.next(),
            turn: Color::from_bool(rng.chance(50)),
            castling_rights: rng.next(),
            ep_square: if rng.chance(50) {
                Some(rng.square())
            } else {
                None
            },
            halfmove_clock: rng.next(),
            fullmove_number: rng.next(),
        };
        if let Ok(position) = Position::from_raw(&raw) {
            assert_eq!(position.to_raw(), raw);
            exercise(&mut rng, &position);
        }
    }
}

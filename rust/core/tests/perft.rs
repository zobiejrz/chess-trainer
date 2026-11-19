//! Perft against the published counts of the Chess Programming Wiki's "Perft Results" page
//! (https://www.chessprogramming.org/Perft_Results): the initial position, "Kiwipete"
//! (position 2), positions 3–6 and position 4 mirrored. The default run stops at a cheap
//! depth; the deeper counts are `#[ignore]`d:
//!
//!     cargo test --manifest-path rust/Cargo.toml -p chesscore --release --test perft -- --ignored

use chesscore::{Board, EnPassantMode, Position};

const INITIAL: &str = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
const KIWIPETE: &str = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1";
const POSITION_3: &str = "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1";
const POSITION_4: &str = "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1";
const POSITION_4_MIRRORED: &str =
    "r2q1rk1/pP1p2pp/Q4n2/bbp1p3/Np6/1B3NBn/pPPP1PPP/R3K2R b KQ - 0 1";
const POSITION_5: &str = "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8";
const POSITION_6: &str = "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10";

/// Leaf counts at depths 1, 2, … as published.
const PUBLISHED: [(&str, &[u64]); 7] = [
    (INITIAL, &[20, 400, 8_902, 197_281, 4_865_609, 119_060_324]),
    (KIWIPETE, &[48, 2_039, 97_862, 4_085_603, 193_690_690]),
    (
        POSITION_3,
        &[14, 191, 2_812, 43_238, 674_624, 11_030_083, 178_633_661],
    ),
    (POSITION_4, &[6, 264, 9_467, 422_333, 15_833_292]),
    (POSITION_4_MIRRORED, &[6, 264, 9_467, 422_333, 15_833_292]),
    (POSITION_5, &[44, 1_486, 62_379, 2_103_487, 89_941_194]),
    (POSITION_6, &[46, 2_079, 89_890, 3_894_594, 164_075_551]),
];

/// Perft through `Board::push`/`pop`, the way the Python test counts (`legal_moves` at the
/// last level), so the move stack is exercised too.
fn perft_with_stack(board: &mut Board, depth: u32) -> u64 {
    let moves = board.position().legal_moves();
    if depth <= 1 {
        return if depth == 0 { 1 } else { moves.len() as u64 };
    }
    let mut nodes = 0;
    for m in moves {
        board.push(m);
        nodes += perft_with_stack(board, depth - 1);
        board.pop();
    }
    nodes
}

fn check(fen: &str, max_leaves: u64) {
    let (_, counts) = PUBLISHED
        .iter()
        .find(|(f, _)| *f == fen)
        .copied()
        .unwrap_or((fen, &[]));
    let position = Position::from_fen(fen).unwrap();
    assert_eq!(position.fen(EnPassantMode::Legal), fen);
    for (depth, &count) in (1..).zip(counts) {
        if count > max_leaves {
            break;
        }
        assert_eq!(position.perft(depth), count, "{fen} depth {depth}");
    }
}

/// Every published depth with at most this many leaves runs by default.
const CHEAP: u64 = 5_000_000;

#[test]
fn initial() {
    check(INITIAL, CHEAP);
}

#[test]
fn kiwipete() {
    check(KIWIPETE, CHEAP);
}

#[test]
fn position_3() {
    check(POSITION_3, CHEAP);
}

#[test]
fn position_4() {
    check(POSITION_4, CHEAP);
    check(POSITION_4_MIRRORED, CHEAP);
}

#[test]
fn position_5() {
    check(POSITION_5, CHEAP);
}

#[test]
fn position_6() {
    check(POSITION_6, CHEAP);
}

#[test]
fn through_the_move_stack() {
    let mut board = Board::new(Position::from_fen(KIWIPETE).unwrap());
    assert_eq!(perft_with_stack(&mut board, 3), 97_862);
    assert_eq!(board.move_stack().len(), 0);
    assert_eq!(board.position().fen(EnPassantMode::Legal), KIWIPETE);
}

#[test]
#[ignore = "deep: run with --release -- --ignored"]
fn every_published_count() {
    for (fen, _) in PUBLISHED {
        check(fen, u64::MAX);
    }
}

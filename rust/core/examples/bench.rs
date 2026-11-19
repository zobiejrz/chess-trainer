//! Speed of the core (native DESIGN §11.9): perft from the initial position and legal-move
//! generation over card 02's sweep positions.
//!
//!     cargo run --manifest-path rust/Cargo.toml -p chesscore --release --example bench

use std::io::Read;
use std::path::PathBuf;
use std::time::Instant;

use chesscore::{Board, Position};

fn perft_playing_leaves(board: &mut Board, depth: u32) -> u64 {
    if depth == 0 {
        return 1;
    }
    let mut nodes = 0;
    for m in board.position().legal_moves() {
        board.push(m);
        nodes += perft_playing_leaves(board, depth - 1);
        board.pop();
    }
    nodes
}

fn sweep_positions() -> Vec<Position> {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../tests/chesscore/golden/sweep.jsonl.zst");
    let mut file = std::fs::File::open(path).expect("sweep fixture");
    let mut text = String::new();
    ruzstd::decoding::StreamingDecoder::new(&mut file)
        .expect("zstd frame")
        .read_to_string(&mut text)
        .expect("utf-8");
    text.lines()
        .skip(1)
        .filter_map(|line| {
            let record: serde_json::Value = serde_json::from_str(line).ok()?;
            Position::from_fen(record["in"].as_str()?).ok()
        })
        .collect()
}

fn main() {
    let start = Position::starting();
    let clock = Instant::now();
    let nodes = start.perft(6);
    let seconds = clock.elapsed().as_secs_f64();
    println!(
        "perft(6) initial, last ply counted: {nodes} leaves in {seconds:.3} s = {:.1} M leaves/s",
        nodes as f64 / seconds / 1e6
    );

    let mut board = Board::new(start);
    let clock = Instant::now();
    let nodes = perft_playing_leaves(&mut board, 5);
    let seconds = clock.elapsed().as_secs_f64();
    println!(
        "perft(5) initial, every leaf pushed and popped: {nodes} leaves in {seconds:.3} s = {:.1} M moves/s",
        nodes as f64 / seconds / 1e6
    );

    let positions = sweep_positions();
    let rounds = 20;
    let clock = Instant::now();
    let mut moves = 0;
    for _ in 0..rounds {
        for position in &positions {
            moves += position.legal_moves().len();
        }
    }
    let seconds = clock.elapsed().as_secs_f64();
    let calls = (positions.len() * rounds) as f64;
    println!(
        "legal_moves over the sweep: {} positions x {rounds}, {:.0} ns per position ({:.1} moves on average)",
        positions.len(),
        seconds / calls * 1e9,
        moves as f64 / calls
    );

    let clock = Instant::now();
    let mut chars = 0;
    for position in &positions {
        for m in position.legal_moves() {
            chars += position.san(m).len();
        }
    }
    let seconds = clock.elapsed().as_secs_f64();
    println!(
        "SAN of every legal move over the sweep: {:.1} µs per position ({chars} characters)",
        seconds / positions.len() as f64 * 1e6
    );

    let clock = Instant::now();
    let mut parsed = 0;
    for position in &positions {
        parsed +=
            usize::from(Position::from_fen(&position.fen(chesscore::EnPassantMode::Fen)).is_ok());
    }
    let seconds = clock.elapsed().as_secs_f64();
    println!(
        "FEN write + parse over the sweep: {:.0} ns per position ({parsed} parsed)",
        seconds / positions.len() as f64 * 1e9
    );
}

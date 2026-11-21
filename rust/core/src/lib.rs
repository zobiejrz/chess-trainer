//! The chess core (native DESIGN §8.1, §11): board, move generation in python-chess's
//! observed order, FEN, SAN and UCI, position status and game end, without PyO3; also the
//! `.wpset` record codec (§11.12), the PGN layer (§12), Syzygy probing (§8.8) and the events
//! member of `.wpsave` files (§14.7). Written from the rules of chess and the FEN, SAN and UCI
//! conventions; the behaviour it matches is what card 02's golden fixtures recorded
//! (`tests/chesscore/golden/`, native DESIGN §5.6).
//!
//! FEN, SAN, UCI and raw positions' integers are untrusted input: nothing here may panic on
//! them, so the crate denies `unwrap`, `expect`, `panic!` and indexing outside its tests
//! (invariant 5).
//!
//! `unsafe` is denied everywhere but in `fathom`, the calls into the vendored C Syzygy prober
//! (native DESIGN §8.8), where each call carries its safety argument. (Until card 08 the crate
//! forbade it outright; `forbid` cannot be lifted for one module.)

#![deny(unsafe_code)]
#![cfg_attr(
    not(test),
    deny(
        clippy::unwrap_used,
        clippy::expect_used,
        clippy::panic,
        clippy::indexing_slicing
    )
)]

pub mod attacks;
pub mod bitboard;
pub mod board;
pub mod error;
mod fathom;
pub mod fen;
pub mod movegen;
pub mod pgn;
pub mod position;
pub mod san;
pub mod status;
pub mod syzygy;
pub mod types;
pub mod uci;
pub mod wpsave;
pub mod wpset;

pub use bitboard::Bitboard;
pub use board::Board;
pub use error::{FenError, FenQuote, IllegalMoveInLine, ParseUciError, SanError, UciError};
pub use fen::{ClockValue, EnPassantMode};
pub use position::{Position, RawPosition, RawPositionError, TranspositionKey};
pub use status::Status;
pub use types::{Color, Move, Piece, PieceType, Square};

/// python-chess's `STARTING_FEN`.
pub const STARTING_FEN: &str = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";

/// The crate's name (card 04's smoke check).
pub fn name() -> &'static str {
    env!("CARGO_PKG_NAME")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_the_crate() {
        assert_eq!(name(), "chesscore");
    }

    #[test]
    fn starting_fen_is_the_starting_position() {
        assert_eq!(Position::from_fen(STARTING_FEN), Ok(Position::starting()));
    }
}

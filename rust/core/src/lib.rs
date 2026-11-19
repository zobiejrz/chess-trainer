//! The chess core (native DESIGN §8.1): board, move generation, FEN/SAN/UCI, the `.wpset`
//! codec, PGN and Syzygy probing, without PyO3. Card 05 adds the board; until then the crate
//! only proves that the workspace builds and tests.

/// The crate's name: a placeholder until card 05 adds the chess core.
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
}

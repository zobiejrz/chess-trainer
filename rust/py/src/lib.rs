//! The Python module `chess_trainer._chesscore` (native DESIGN §8.2, §11.10): PyO3 bindings
//! only, that is argument conversion, GIL release and error mapping; the chess logic lives in
//! `chesscore`. Only the facade package `chess_trainer.chesscore` imports it. The stub
//! `src/chess_trainer/_chesscore.pyi` mirrors every name here.
//!
//! Python ints and strings are untrusted input like any other: nothing here may panic on them
//! (invariant 5), so the crate denies `unwrap`, `expect`, `panic!` and indexing.

#![deny(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    clippy::indexing_slicing
)]

mod board;
mod convert;
mod errors;
mod pgn;
mod syzygy;
mod wpsave;
mod wpset;

use pyo3::prelude::*;

#[pymodule]
mod _chesscore {
    use chesscore::attacks::{
        DIAG_RAYS, FILE_RAYS, KING_ATTACKS, KNIGHT_ATTACKS, PAWN_ATTACKS, RANK_RAYS,
    };
    use chesscore::bitboard::scan_forward as scan;
    use chesscore::{Bitboard, Move, bitboard};
    use pyo3::panic::PanicException;
    use pyo3::prelude::*;
    use pyo3::types::PyString;

    use crate::convert::{pack, unpack};
    use crate::errors::uci_error;

    #[pymodule_export]
    use crate::board::Board;
    #[pymodule_export]
    use crate::errors::MoveError;
    #[pymodule_export]
    use crate::pgn::{pgn_read_game, pgn_read_mainlines, pgn_tree_sans};
    #[pymodule_export]
    use crate::syzygy::{
        TableError, Tablebase, syzygy_dependencies, syzygy_is_tablename, syzygy_key,
    };
    #[pymodule_export]
    use crate::wpsave::{EventsError, EventsTable, decode_events, encode_events};
    #[pymodule_export]
    use crate::wpset::{
        RecordError, decode_game_moves, decode_set_records, encode_game_moves, encode_set_lines,
    };

    /// The hash of the Rust sources this module was built from (see `build.rs`).
    #[pyfunction]
    fn build_id() -> &'static str {
        env!("CHESSCORE_BUILD_ID")
    }

    /// Test-only: panics with `message`, so the tests can check that the facade turns PyO3's
    /// `PanicException` into an ordinary exception (native DESIGN §3, invariant 5).
    #[pyfunction]
    #[pyo3(name = "_panic_for_tests")]
    #[allow(clippy::panic)]
    fn panic_for_tests(message: &str) {
        panic!("{message}");
    }

    /// `Move.from_uci` as a packed move (`MoveError` with python-chess's message).
    #[pyfunction]
    fn move_from_uci(uci: &Bound<'_, PyString>) -> PyResult<u32> {
        Move::from_uci(&crate::convert::text(uci))
            .map(pack)
            .map_err(|error| uci_error(error, uci))
    }

    /// The UCI text of a packed move (`e2e4`, `e7e8q`, `P@e4`, `0000`).
    #[pyfunction]
    fn move_uci(packed: u32) -> PyResult<String> {
        Ok(unpack(packed)?.uci())
    }

    #[pyfunction]
    fn flip_vertical(bb: Bitboard) -> Bitboard {
        bitboard::flip_vertical(bb)
    }

    #[pyfunction]
    fn flip_horizontal(bb: Bitboard) -> Bitboard {
        bitboard::flip_horizontal(bb)
    }

    #[pyfunction]
    fn flip_diagonal(bb: Bitboard) -> Bitboard {
        bitboard::flip_diagonal(bb)
    }

    #[pyfunction]
    fn flip_anti_diagonal(bb: Bitboard) -> Bitboard {
        bitboard::flip_anti_diagonal(bb)
    }

    /// The squares of `bb`, ascending.
    #[pyfunction]
    fn scan_forward(bb: Bitboard) -> Vec<u8> {
        scan(bb).map(|square| square.to_u8()).collect()
    }

    /// The attack tables, each by square: knight, king, black pawn, white pawn, and the
    /// empty-board diagonal, rank and file rays.
    #[pyfunction]
    fn attack_tables() -> [Vec<Bitboard>; 7] {
        let [black_pawn, white_pawn] = PAWN_ATTACKS;
        [
            KNIGHT_ATTACKS.to_vec(),
            KING_ATTACKS.to_vec(),
            black_pawn.to_vec(),
            white_pawn.to_vec(),
            DIAG_RAYS.to_vec(),
            RANK_RAYS.to_vec(),
            FILE_RAYS.to_vec(),
        ]
    }

    /// Re-exports `PanicException` (a `BaseException`) so the facade can name it, and adds
    /// `EVENT_TYPES`, the event types' names by the codes of `EventsTable.rows`.
    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        module.add("PanicException", module.py().get_type::<PanicException>())?;
        module.add("EVENT_TYPES", crate::wpsave::event_types())
    }
}

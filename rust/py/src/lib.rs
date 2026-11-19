//! The Python module `chess_trainer._chesscore` (native DESIGN §8.2): PyO3 bindings only, that
//! is argument conversion, GIL release and error mapping; the chess logic lives in `chesscore`.
//! Only the facade package `chess_trainer.chesscore` imports it. The stub
//! `src/chess_trainer/_chesscore.pyi` mirrors every name here.

use pyo3::prelude::*;

#[pymodule]
mod _chesscore {
    use pyo3::panic::PanicException;
    use pyo3::prelude::*;

    /// The hash of the Rust sources this module was built from (see `build.rs`).
    #[pyfunction]
    fn build_id() -> &'static str {
        env!("CHESSCORE_BUILD_ID")
    }

    /// Test-only: panics with `message`, so the tests can check that the facade turns PyO3's
    /// `PanicException` into an ordinary exception (native DESIGN §3, invariant 5).
    #[pyfunction]
    #[pyo3(name = "_panic_for_tests")]
    fn panic_for_tests(message: &str) {
        panic!("{message}");
    }

    /// Re-exports `PanicException` (a `BaseException`) so the facade can name it.
    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        module.add("PanicException", module.py().get_type::<PanicException>())
    }
}

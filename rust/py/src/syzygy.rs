//! Syzygy probing as Python sees it (native DESIGN §8.8): `Tablebase` over one directory, its
//! probes with the GIL released (Fathom is reached under one process-wide lock, which a thread
//! must never wait for while holding the GIL), and the table-name functions. A probe that gives
//! no value is a `TableError(kind, message)`: kind 0 for what python-chess raises as
//! `MissingTableError`, 1 for its plain `KeyError` (castling rights, too many pieces).

use std::path::PathBuf;

use chesscore::syzygy::{self, MoveEnd, ProbeError, Tables};
use pyo3::create_exception;
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyString;

use crate::board::Board;
use crate::convert::{pack, text};

create_exception!(
    chess_trainer._chesscore,
    TableError,
    PyException,
    "A Syzygy probe that gives no value: `args` is `(kind, message)`, kind 0 a table missing \
     or unreadable (or an invalid position), 1 castling rights or too many pieces."
);

fn table_error(error: &ProbeError) -> PyErr {
    let kind: u8 = if error.is_missing_table() { 0 } else { 1 };
    PyErr::new::<TableError, _>((kind, error.message()))
}

/// The tables of one directory (none: no tables). Probes may run from several threads.
#[pyclass(module = "chess_trainer._chesscore", name = "Tablebase", frozen)]
pub struct Tablebase {
    inner: Tables,
}

#[pymethods]
impl Tablebase {
    #[new]
    #[pyo3(signature = (directory=None))]
    fn new(directory: Option<PathBuf>) -> Tablebase {
        Tablebase {
            inner: Tables::open(directory.as_deref()),
        }
    }

    /// Ends the use of the tables (probes then fail); the last open one frees Fathom's maps.
    fn close(&self) {
        self.inner.close();
    }

    /// The raw WDL for the side to move.
    fn probe_wdl(&self, py: Python<'_>, board: PyRef<'_, Board>) -> PyResult<i32> {
        let position = *board.position();
        py.detach(|| self.inner.probe_wdl(&position))
            .map_err(|e| table_error(&e))
    }

    /// The raw DTZ for the side to move.
    fn probe_dtz(&self, py: Python<'_>, board: PyRef<'_, Board>) -> PyResult<i32> {
        let position = *board.position();
        py.detach(|| self.inner.probe_dtz(&position))
            .map_err(|e| table_error(&e))
    }

    /// The raw DTZ and, in `legal_moves` order, every legal move as `(packed move, DTZ from the
    /// root for the mover, zeroing, end)`, end 0 none, 1 checkmate, 2 stalemate, 3 insufficient
    /// material.
    #[allow(clippy::type_complexity)]
    fn probe_root(
        &self,
        py: Python<'_>,
        board: PyRef<'_, Board>,
    ) -> PyResult<(i32, Vec<(u32, i32, bool, u8)>)> {
        let position = *board.position();
        let probe = py
            .detach(|| self.inner.probe_root(&position))
            .map_err(|e| table_error(&e))?;
        let moves = probe
            .moves
            .iter()
            .map(|m| {
                let end = match m.end {
                    MoveEnd::None => 0,
                    MoveEnd::Checkmate => 1,
                    MoveEnd::Stalemate => 2,
                    MoveEnd::InsufficientMaterial => 3,
                };
                (pack(m.mv), m.dtz, m.zeroing, end)
            })
            .collect();
        Ok((probe.dtz, moves))
    }
}

/// python-chess's `calc_key(board)`: `KRPvKR`.
#[pyfunction]
pub fn syzygy_key(board: PyRef<'_, Board>) -> String {
    syzygy::material_key(board.position())
}

/// python-chess's `all_dependencies(targets)`, sorted (`ValueError` for a malformed key or one
/// of more than 7 pieces). The closure is computed with the GIL released (invariant 6).
#[pyfunction]
pub fn syzygy_dependencies(
    py: Python<'_>,
    targets: Vec<Bound<'_, PyString>>,
) -> PyResult<Vec<String>> {
    let targets: Vec<String> = targets.iter().map(|t| text(t).into_owned()).collect();
    py.detach(|| syzygy::dependencies(&targets))
        .map_err(|e| PyValueError::new_err(e.0))
}

/// python-chess's `is_tablename(name, one_king=…, piece_count=…, normalized=…)`.
#[pyfunction]
pub fn syzygy_is_tablename(
    name: &Bound<'_, PyString>,
    one_king: bool,
    piece_count: Option<i128>,
    normalized: bool,
) -> bool {
    let piece_count = piece_count.map(|count| usize::try_from(count.max(0)).unwrap_or(usize::MAX));
    syzygy::is_tablename(&text(name), one_king, piece_count, normalized)
}

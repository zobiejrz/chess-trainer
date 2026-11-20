//! The `.wpset` record codec as Python sees it (native DESIGN §11.12): one call per payload
//! (decoding) or per batch of lines (encoding), the GIL released while the core works.
//! Positions cross as the 14 raw integers (`Board.from_raw`), moves as packed ints
//! (`convert::pack`), theme masks as bytes, failed checks as `RecordError`. The same move
//! indices encode a `.wpgames` record's moves (SPEC §13.4), one call per game.

use chesscore::wpset::{self, RecordError as CoreError, WpsetError};
use chesscore::{Move, Position};
use pyo3::create_exception;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList};

use crate::convert::{pack, raw_position, unpack};

create_exception!(
    chess_trainer._chesscore,
    RecordError,
    PyException,
    "A `.wpset` record that fails a check (SPEC §3.4 to §3.6): `args` is `(puzzle, kind, text, \
     fen, number)`; `puzzle` is the record's index or `None` between records; kind 0: `text` is \
     the message; kind 1, an invalid position: `fen` and the status bits in `number`; kind 2, \
     an illegal move: `fen`, the move's UCI in `text` and its ply in `number`."
);

const MESSAGE: u8 = 0;
const INVALID_POSITION: u8 = 1;
const ILLEGAL_MOVE: u8 = 2;

/// What the encoder says about a board it cannot read (bitboards that contradict each other,
/// or values out of range): the Python writer's refusal of anything but standard chess.
const NOT_STANDARD: &str = "only standard chess positions can be encoded";

fn record_error(error: CoreError) -> PyErr {
    let puzzle = error.puzzle;
    let args = match error.error {
        WpsetError::Message(text) => (puzzle, MESSAGE, text, String::new(), 0u64),
        WpsetError::InvalidPosition { fen, status } => (
            puzzle,
            INVALID_POSITION,
            String::new(),
            fen,
            u64::from(status.bits()),
        ),
        WpsetError::IllegalMove { ply, uci, fen } => (
            puzzle,
            ILLEGAL_MOVE,
            uci.unwrap_or_default(),
            fen,
            ply as u64,
        ),
    };
    PyErr::new::<RecordError, _>(args)
}

/// The 14 integers of `position` as a list (`Board.to_raw`'s form).
pub(crate) fn raw_list<'py>(py: Python<'py>, position: &Position) -> PyResult<Bound<'py, PyList>> {
    let raw = position.to_raw();
    let int = |value: u64| value.into_pyobject(py).map(Bound::into_any);
    let [p, n, b, r, q, k] = raw.pieces;
    let ep = raw.ep_square.map_or(-1, |ep| i64::from(ep.to_u8()));
    PyList::new(
        py,
        [
            int(p)?,
            int(n)?,
            int(b)?,
            int(r)?,
            int(q)?,
            int(k)?,
            int(raw.white)?,
            int(raw.black)?,
            int(raw.promoted)?,
            int(u64::from(raw.turn.is_white()))?,
            int(raw.castling_rights)?,
            ep.into_pyobject(py)?.into_any(),
            int(raw.halfmove_clock)?,
            int(raw.fullmove_number)?,
        ],
    )
}

/// Decodes the `count` records that start at offset `start` of `payload` (SPEC §3.4) and
/// checks that nothing follows them. Returns the records, each `(position as 14 ints, setup
/// move, solution moves, rating or None, mask index)`, and the distinct theme masks as bytes
/// (index 0: no themes).
#[pyfunction]
pub fn decode_set_records<'py>(
    py: Python<'py>,
    payload: &[u8],
    start: usize,
    count: usize,
    minor: u8,
    theme_count: usize,
) -> PyResult<(Bound<'py, PyList>, Bound<'py, PyList>)> {
    let decoded = py
        .detach(|| wpset::decode_records(payload, start, count, minor, theme_count))
        .map_err(record_error)?;
    let records = PyList::empty(py);
    for record in &decoded.records {
        let solution = PyList::new(py, record.solution.iter().map(|&m| pack(m)))?;
        let item = (
            raw_list(py, &record.position)?,
            pack(record.setup),
            solution,
            record.rating,
            record.mask,
        );
        records.append(item)?;
    }
    let masks = PyList::new(py, decoded.masks.iter().map(|mask| PyBytes::new(py, mask)))?;
    Ok((records, masks))
}

type Line = (
    Result<Position, WpsetError>,
    Option<Move>,
    Vec<Option<Move>>,
);

/// Encodes the line of each record (SPEC §3.4): `lines` holds `(position as 14 ints, setup
/// move, solution moves)`; a move that does not unpack is never legal. Stops at the first
/// failed check.
#[pyfunction]
pub fn encode_set_lines<'py>(
    py: Python<'py>,
    lines: Vec<(Vec<i128>, u32, Vec<u32>)>,
) -> PyResult<Bound<'py, PyList>> {
    let lines: Vec<Line> = lines
        .iter()
        .map(|(raw, setup, solution)| {
            let position = raw_position(raw)
                .ok()
                .and_then(|raw| Position::from_raw(&raw).ok())
                .ok_or_else(|| WpsetError::Message(NOT_STANDARD.to_owned()));
            let moves = solution.iter().map(|&m| unpack(m).ok()).collect();
            (position, unpack(*setup).ok(), moves)
        })
        .collect();
    let encoded = py
        .detach(|| {
            lines
                .iter()
                .enumerate()
                .map(|(index, (position, setup, solution))| {
                    let at = |error| CoreError {
                        puzzle: Some(index),
                        error,
                    };
                    wpset::check_plies(solution.len()).map_err(at)?;
                    let position = position.as_ref().map_err(|error| at(error.clone()))?;
                    wpset::encode_line(position, *setup, solution).map_err(at)
                })
                .collect::<Result<Vec<_>, _>>()
        })
        .map_err(record_error)?;
    PyList::new(py, encoded.iter().map(|line| PyBytes::new(py, line)))
}

/// A failed check of a game's moves: not in any record (`puzzle` is `None`).
fn game_error(error: WpsetError) -> PyErr {
    record_error(CoreError {
        puzzle: None,
        error,
    })
}

/// The move indices (SPEC §3.6) of a game from the initial position, one byte per ply, as a
/// `.wpgames` record stores them (SPEC §13.4): `moves` as packed ints (one that does not
/// unpack is never legal). The first illegal move is `RecordError` kind 2 with its ply
/// (`puzzle` is `None`).
#[pyfunction]
pub fn encode_game_moves<'py>(py: Python<'py>, moves: Vec<u32>) -> PyResult<Bound<'py, PyBytes>> {
    let moves: Vec<Option<Move>> = moves.iter().map(|&m| unpack(m).ok()).collect();
    let encoded = py
        .detach(|| wpset::encode_game(&moves))
        .map_err(game_error)?;
    Ok(PyBytes::new(py, &encoded))
}

/// The moves, packed, of a game from the initial position whose move indices (SPEC §3.6) are
/// `indices` (a `.wpgames` record, SPEC §13.4). The first index out of range is `RecordError`
/// kind 0 with the Python reader's message (`puzzle` is `None`).
#[pyfunction]
pub fn decode_game_moves<'py>(py: Python<'py>, indices: &[u8]) -> PyResult<Bound<'py, PyList>> {
    let decoded = py
        .detach(|| wpset::decode_game(indices))
        .map_err(game_error)?;
    PyList::new(py, decoded.iter().map(|&m| pack(m)))
}

//! The core's errors as Python sees them (native DESIGN §11.5): a FEN error is a `ValueError`
//! with python-chess's message; a move error is a `MoveError(kind, message)`, which the facade
//! raises as `InvalidMoveError`, `IllegalMoveError` or `AmbiguousMoveError`. Messages quote
//! the original Python string with Python's own `repr`.

use chesscore::{FenError, FenQuote, IllegalMoveInLine, ParseUciError, SanError, UciError};
use pyo3::create_exception;
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyString;

use crate::convert::repr;

create_exception!(
    chess_trainer._chesscore,
    MoveError,
    PyException,
    "A move the core refused: `args` is `(kind, message)`, kind 0 invalid, 1 illegal, \
     2 ambiguous."
);

const INVALID: u8 = 0;
const ILLEGAL: u8 = 1;
const AMBIGUOUS: u8 = 2;

fn move_error(kind: u8, message: String) -> PyErr {
    PyErr::new::<MoveError, _>((kind, message))
}

/// `ValueError` with the message of `error` for the FEN string `fen`.
pub fn fen_error(error: FenError, fen: &Bound<'_, PyString>) -> PyErr {
    let (text, quote) = error.message();
    let tail = match quote {
        FenQuote::Nothing => Ok(String::new()),
        FenQuote::Whole => repr(fen.as_any()),
        // `fen.split()[0]`, split by Python itself
        FenQuote::BoardPart => fen
            .call_method0("split")
            .and_then(|parts| parts.get_item(0))
            .and_then(|part| repr(&part)),
    };
    match tail {
        Ok(tail) => PyValueError::new_err(format!("{text}{tail}")),
        Err(error) => error,
    }
}

pub fn uci_error(error: UciError, uci: &Bound<'_, PyString>) -> PyErr {
    match repr(uci.as_any()) {
        Ok(quoted) => move_error(INVALID, format!("{}{quoted}", error.message())),
        Err(error) => error,
    }
}

/// `fen` is the board's `fen()` before the move.
pub fn parse_uci_error(error: ParseUciError, uci: &Bound<'_, PyString>, fen: &str) -> PyErr {
    match error {
        ParseUciError::Invalid(error) => uci_error(error, uci),
        ParseUciError::Illegal => match repr(uci.as_any()) {
            Ok(quoted) => move_error(ILLEGAL, format!("illegal uci: {quoted} in {fen}")),
            Err(error) => error,
        },
    }
}

/// `fen` is the board's `fen()` before the move.
pub fn san_error(error: SanError, san: &Bound<'_, PyString>, fen: &str) -> PyErr {
    let quoted = match repr(san.as_any()) {
        Ok(quoted) => quoted,
        Err(error) => return error,
    };
    match error {
        SanError::Invalid => move_error(INVALID, format!("invalid san: {quoted}")),
        SanError::Illegal => move_error(ILLEGAL, format!("illegal san: {quoted} in {fen}")),
        SanError::Ambiguous => move_error(AMBIGUOUS, format!("ambiguous san: {quoted} in {fen}")),
        SanError::NoMatchingLegalMove { shown, from, to } => move_error(
            ILLEGAL,
            format!(
                "no matching legal move for {} ({from} -> {to}) in {fen}",
                shown.uci()
            ),
        ),
        SanError::MissingPromotion => move_error(
            ILLEGAL,
            format!("missing promotion piece type: {quoted} in {fen}"),
        ),
    }
}

pub fn line_error(error: &IllegalMoveInLine) -> PyErr {
    move_error(ILLEGAL, error.to_string())
}

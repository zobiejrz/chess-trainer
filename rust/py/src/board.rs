//! The core's `Board` as a Python class (native DESIGN §11.7, §11.10). The facade's `Board`
//! wraps it and calls every method through its panic guard; this class only converts: moves
//! as packed ints (`convert::pack`), squares, piece types and piece codes as small ints,
//! colours as bools. Every method is a short call; the legal moves cross as one list.

use std::cell::RefCell;

use chesscore::bitboard::{flip_anti_diagonal, flip_diagonal, flip_horizontal, flip_vertical};
use chesscore::fen::parse_clock_ascii;
use chesscore::{Bitboard, ClockValue, Color, EnPassantMode, Move, Position};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyInt, PyString};

use crate::convert::{
    clock_arg, count_arg, pack, pack_all, piece_arg, piece_code, piece_type_arg, raw_position,
    square_arg, text, unpack,
};
use crate::errors::{fen_error, line_error, parse_uci_error, san_error};

/// A clock field as Python's `int()` reads it (native DESIGN §11.6): the ASCII parser agrees
/// with `int()` on what it accepts, so only the rest (full-width digits, …) goes to `int()`.
fn clock(py: Python<'_>, field: &str) -> ClockValue {
    match parse_clock_ascii(field) {
        ClockValue::Invalid => python_int(py, field),
        value => value,
    }
}

fn python_int(py: Python<'_>, field: &str) -> ClockValue {
    let Ok(value) = py.get_type::<PyInt>().call1((field,)) else {
        return ClockValue::Invalid;
    };
    if value.lt(0).unwrap_or(false) {
        return ClockValue::Negative;
    }
    value
        .extract::<u64>()
        .map_or(ClockValue::Invalid, ClockValue::Value)
}

fn parse_fen(py: Python<'_>, fen: &Bound<'_, PyString>) -> PyResult<Position> {
    Position::from_fen_with(&text(fen), |field| clock(py, field))
        .map_err(|error| fen_error(error, fen))
}

/// `fen(en_passant=…)`: 0 legal, 1 fen, 2 xfen.
fn ep_mode(mode: u8) -> PyResult<EnPassantMode> {
    match mode {
        0 => Ok(EnPassantMode::Legal),
        1 => Ok(EnPassantMode::Fen),
        2 => Ok(EnPassantMode::Xfen),
        _ => Err(PyValueError::new_err("unknown en passant mode")),
    }
}

#[pyclass(module = "chess_trainer._chesscore", name = "Board")]
pub struct Board {
    inner: chesscore::Board,
}

impl Board {
    pub(crate) fn position(&self) -> &Position {
        self.inner.position()
    }

    fn uci_move(&self, uci: &Bound<'_, PyString>) -> PyResult<Move> {
        let position = self.position();
        position
            .parse_uci(&text(uci))
            .map_err(|error| parse_uci_error(error, uci, &position.fen(EnPassantMode::Legal)))
    }

    fn san_move(&self, san: &Bound<'_, PyString>) -> PyResult<Move> {
        let position = self.position();
        position
            .parse_san(&text(san))
            .map_err(|error| san_error(error, san, &position.fen(EnPassantMode::Legal)))
    }

    fn wrap(position: Position) -> Board {
        Board {
            inner: chesscore::Board::new(position),
        }
    }
}

#[pymethods]
impl Board {
    /// The board of a FEN (`ValueError` with python-chess's message), or empty for `None`.
    #[new]
    fn new(py: Python<'_>, fen: Option<&Bound<'_, PyString>>) -> PyResult<Board> {
        let position = match fen {
            Some(fen) => parse_fen(py, fen)?,
            None => Position::empty(),
        };
        Ok(Board::wrap(position))
    }

    /// The 14 raw integers (native DESIGN §11.2): pawns … kings, white, black,
    /// promoted, turn (0/1), castling rights, en passant square (−1: none), half-move clock,
    /// fullmove number. `ValueError` unless they are one board.
    #[staticmethod]
    fn from_raw(raw: Vec<i128>) -> PyResult<Board> {
        let raw = raw_position(&raw).map_err(PyValueError::new_err)?;
        Position::from_raw(&raw)
            .map(Board::wrap)
            .map_err(|error| PyValueError::new_err(error.to_string()))
    }

    /// `from_raw`'s 14 integers.
    fn to_raw(&self) -> Vec<i128> {
        let raw = self.position().to_raw();
        let mut values: Vec<i128> = raw.pieces.iter().map(|&bb| i128::from(bb)).collect();
        values.extend([
            i128::from(raw.white),
            i128::from(raw.black),
            i128::from(raw.promoted),
            i128::from(raw.turn.is_white()),
            i128::from(raw.castling_rights),
            raw.ep_square.map_or(-1, |ep| i128::from(ep.to_u8())),
            i128::from(raw.halfmove_clock),
            i128::from(raw.fullmove_number),
        ]);
        values
    }

    /// A copy with the whole move stack (`keep` = `None`) or its last `keep` moves (all of
    /// them when `keep` is larger; `ValueError` when it is negative).
    #[pyo3(signature = (keep))]
    fn copy(&self, keep: Option<&Bound<'_, PyAny>>) -> PyResult<Board> {
        let inner = match keep {
            None => self.inner.copy(true),
            Some(keep) => match count_arg(keep)? {
                Some(n) => self.inner.copy_with_last(n),
                None => return Err(PyValueError::new_err("negative stack length")),
            },
        };
        Ok(Board { inner })
    }

    /// python-chess's `==`: the move stacks, unclean castling rights, an en passant square
    /// nobody can take and promoted marks do not count; the clocks do.
    fn board_eq(&self, other: PyRef<'_, Board>) -> bool {
        self.inner.board_eq(&other.inner)
    }

    // --- Fields ---------------------------------------------------------------------------

    fn turn(&self) -> bool {
        self.position().turn().is_white()
    }

    fn set_turn(&mut self, white: bool) {
        self.inner.position_mut().set_turn(Color::from_bool(white));
    }

    fn castling_rights(&self) -> Bitboard {
        self.position().castling_rights()
    }

    fn set_castling_rights(&mut self, rights: Bitboard) {
        self.inner.position_mut().set_castling_rights(rights);
    }

    fn ep_square(&self) -> Option<u8> {
        self.position().ep_square().map(|ep| ep.to_u8())
    }

    #[pyo3(signature = (ep_square))]
    fn set_ep_square(&mut self, ep_square: Option<&Bound<'_, PyAny>>) -> PyResult<()> {
        let ep_square = ep_square.map(square_arg).transpose()?;
        self.inner.position_mut().set_ep_square(ep_square);
        Ok(())
    }

    fn halfmove_clock(&self) -> u64 {
        self.position().halfmove_clock()
    }

    fn set_halfmove_clock(&mut self, clock: &Bound<'_, PyAny>) -> PyResult<()> {
        let clock = clock_arg(clock, "halfmove clock")?;
        self.inner.position_mut().set_halfmove_clock(clock);
        Ok(())
    }

    fn fullmove_number(&self) -> u64 {
        self.position().fullmove_number()
    }

    fn set_fullmove_number(&mut self, number: &Bound<'_, PyAny>) -> PyResult<()> {
        let number = clock_arg(number, "fullmove number")?;
        self.inner.position_mut().set_fullmove_number(number);
        Ok(())
    }

    fn promoted(&self) -> Bitboard {
        self.position().promoted()
    }

    fn set_promoted(&mut self, mask: Bitboard) {
        self.inner.position_mut().set_promoted(mask);
    }

    /// The pieces of one type, both colours (`pawns` … `kings`).
    fn by_type(&self, piece_type: &Bound<'_, PyAny>) -> PyResult<Bitboard> {
        Ok(self.position().by_type(piece_type_arg(piece_type)?))
    }

    fn occupied(&self) -> Bitboard {
        self.position().occupied()
    }

    /// `(black, white)`: python-chess's `occupied_co`, indexed by colour.
    fn occupied_co(&self) -> (Bitboard, Bitboard) {
        let position = self.position();
        (
            position.occupied_co(Color::Black),
            position.occupied_co(Color::White),
        )
    }

    fn ply(&self) -> u64 {
        self.inner.ply()
    }

    // --- The move stack -------------------------------------------------------------------

    fn move_stack(&self) -> Vec<u32> {
        pack_all(self.inner.move_stack())
    }

    /// Plays the move (not checked for legality) and puts it on the stack.
    fn push(&mut self, packed: u32) -> PyResult<()> {
        self.inner.push(unpack(packed)?);
        Ok(())
    }

    /// Plays the moves in order (none checked for legality), one call for a whole line.
    fn push_many(&mut self, moves: Vec<u32>) -> PyResult<()> {
        let moves = moves
            .into_iter()
            .map(unpack)
            .collect::<PyResult<Vec<_>>>()?;
        for m in moves {
            self.inner.push(m);
        }
        Ok(())
    }

    fn pop(&mut self) -> Option<u32> {
        self.inner.pop().map(pack)
    }

    fn peek(&self) -> Option<u32> {
        self.inner.peek().map(pack)
    }

    // --- Legal moves (python-chess's order, native DESIGN §11.3) --------------------------

    fn legal_moves(&self) -> Vec<u32> {
        pack_all(self.position().legal_moves())
    }

    fn generate_legal(&self, from_mask: Bitboard, to_mask: Bitboard) -> Vec<u32> {
        let mut moves = Vec::new();
        self.position()
            .generate_legal(from_mask, to_mask, &mut moves);
        pack_all(moves)
    }

    fn legal_captures(&self, from_mask: Bitboard, to_mask: Bitboard) -> Vec<u32> {
        pack_all(self.position().legal_captures(from_mask, to_mask))
    }

    fn legal_ep(&self, from_mask: Bitboard, to_mask: Bitboard) -> Vec<u32> {
        pack_all(self.position().legal_ep(from_mask, to_mask))
    }

    fn count_legal_moves(&self) -> usize {
        self.position().count_legal_moves()
    }

    fn has_legal_moves(&self) -> bool {
        self.position().has_legal_moves()
    }

    // --- One move -------------------------------------------------------------------------

    fn is_legal(&self, packed: u32) -> PyResult<bool> {
        Ok(self.position().is_legal(unpack(packed)?))
    }

    fn is_capture(&self, packed: u32) -> PyResult<bool> {
        Ok(self.position().is_capture(unpack(packed)?))
    }

    fn is_en_passant(&self, packed: u32) -> PyResult<bool> {
        Ok(self.position().is_en_passant(unpack(packed)?))
    }

    fn is_castling(&self, packed: u32) -> PyResult<bool> {
        Ok(self.position().is_castling(unpack(packed)?))
    }

    fn is_kingside_castling(&self, packed: u32) -> PyResult<bool> {
        Ok(self.position().is_kingside_castling(unpack(packed)?))
    }

    fn is_queenside_castling(&self, packed: u32) -> PyResult<bool> {
        Ok(self.position().is_queenside_castling(unpack(packed)?))
    }

    fn is_zeroing(&self, packed: u32) -> PyResult<bool> {
        Ok(self.position().is_zeroing(unpack(packed)?))
    }

    fn gives_check(&self, packed: u32) -> PyResult<bool> {
        Ok(self.position().gives_check(unpack(packed)?))
    }

    fn san(&self, packed: u32) -> PyResult<String> {
        Ok(self.position().san(unpack(packed)?))
    }

    fn san_and_push(&mut self, packed: u32) -> PyResult<String> {
        Ok(self.inner.san_and_push(unpack(packed)?))
    }

    /// The SAN of a whole line with move numbers, one call per line.
    fn variation_san(&self, line: Vec<u32>) -> PyResult<String> {
        let moves = line.into_iter().map(unpack).collect::<PyResult<Vec<_>>>()?;
        self.position()
            .variation_san(&moves)
            .map_err(|error| line_error(&error))
    }

    // --- Parsing --------------------------------------------------------------------------

    fn parse_uci(&self, uci: &Bound<'_, PyString>) -> PyResult<u32> {
        self.uci_move(uci).map(pack)
    }

    fn push_uci(&mut self, uci: &Bound<'_, PyString>) -> PyResult<u32> {
        let m = self.uci_move(uci)?;
        self.inner.push(m);
        Ok(pack(m))
    }

    fn parse_san(&self, san: &Bound<'_, PyString>) -> PyResult<u32> {
        self.san_move(san).map(pack)
    }

    fn push_san(&mut self, san: &Bound<'_, PyString>) -> PyResult<u32> {
        let m = self.san_move(san)?;
        self.inner.push(m);
        Ok(pack(m))
    }

    // --- Text -----------------------------------------------------------------------------

    fn fen(&self, mode: u8) -> PyResult<String> {
        Ok(self.position().fen(ep_mode(mode)?))
    }

    fn epd(&self, mode: u8) -> PyResult<String> {
        Ok(self.position().epd(ep_mode(mode)?))
    }

    fn board_fen(&self, promoted: bool) -> String {
        self.position().board_fen(promoted)
    }

    /// The text diagram: letters or chess symbols, rank 8 on top unless `white` is false.
    fn diagram(&self, unicode: bool, invert_color: bool, white: bool) -> String {
        self.position()
            .diagram(unicode, invert_color, Color::from_bool(white))
    }

    // --- State ----------------------------------------------------------------------------

    fn is_check(&self) -> bool {
        self.position().is_check()
    }

    fn is_checkmate(&self) -> bool {
        self.position().is_checkmate()
    }

    fn is_stalemate(&self) -> bool {
        self.position().is_stalemate()
    }

    fn is_insufficient_material(&self) -> bool {
        self.position().is_insufficient_material()
    }

    /// Like python-chess, a count of 1 or less is always true (a negative one too).
    fn is_repetition(&self, count: &Bound<'_, PyAny>) -> PyResult<bool> {
        Ok(self.inner.is_repetition(count_arg(count)?.unwrap_or(0)))
    }

    fn is_game_over(&self) -> bool {
        self.inner.is_game_over()
    }

    /// The `Status` bits.
    fn status(&self) -> u32 {
        self.position().status().bits()
    }

    fn is_valid(&self) -> bool {
        self.position().is_valid()
    }

    fn clean_castling_rights(&self) -> Bitboard {
        self.position().clean_castling_rights()
    }

    fn has_pseudo_legal_en_passant(&self) -> bool {
        self.position().has_pseudo_legal_en_passant()
    }

    fn has_legal_en_passant(&self) -> bool {
        self.position().has_legal_en_passant()
    }

    fn has_kingside_castling_rights(&self, white: bool) -> bool {
        self.position()
            .has_kingside_castling_rights(Color::from_bool(white))
    }

    fn has_queenside_castling_rights(&self, white: bool) -> bool {
        self.position()
            .has_queenside_castling_rights(Color::from_bool(white))
    }

    fn has_castling_rights(&self, white: bool) -> bool {
        self.position().has_castling_rights(Color::from_bool(white))
    }

    // --- Pieces ---------------------------------------------------------------------------

    /// The piece code (`convert::piece_code`) on `square`, if any.
    fn piece_at(&self, square: &Bound<'_, PyAny>) -> PyResult<Option<u8>> {
        Ok(self
            .position()
            .piece_at(square_arg(square)?)
            .map(piece_code))
    }

    fn piece_type_at(&self, square: &Bound<'_, PyAny>) -> PyResult<Option<u8>> {
        Ok(self
            .position()
            .piece_type_at(square_arg(square)?)
            .map(|p| p as u8))
    }

    fn color_at(&self, square: &Bound<'_, PyAny>) -> PyResult<Option<bool>> {
        Ok(self
            .position()
            .color_at(square_arg(square)?)
            .map(Color::is_white))
    }

    fn king(&self, white: bool) -> Option<u8> {
        self.position()
            .king(Color::from_bool(white))
            .map(|k| k.to_u8())
    }

    fn pieces_mask(&self, piece_type: &Bound<'_, PyAny>, white: bool) -> PyResult<Bitboard> {
        Ok(self
            .position()
            .pieces_mask(piece_type_arg(piece_type)?, Color::from_bool(white)))
    }

    /// `(square, piece code)` of the pieces on `mask`, from h8 down to a1.
    fn piece_map(&self, mask: Bitboard) -> Vec<(u8, u8)> {
        self.position()
            .piece_map(mask)
            .into_iter()
            .map(|(square, piece)| (square.to_u8(), piece_code(piece)))
            .collect()
    }

    fn attacks_mask(&self, square: &Bound<'_, PyAny>) -> PyResult<Bitboard> {
        Ok(self.position().attacks_mask(square_arg(square)?))
    }

    /// Puts a piece down (the move stack is cleared, native DESIGN §11.4).
    fn set_piece_at(
        &mut self,
        square: &Bound<'_, PyAny>,
        piece: &Bound<'_, PyAny>,
        promoted: bool,
    ) -> PyResult<()> {
        let (square, piece) = (square_arg(square)?, piece_arg(piece)?);
        self.inner.set_piece_at(square, piece, promoted);
        Ok(())
    }

    /// Takes the piece off (the move stack is cleared) and returns its code.
    fn remove_piece_at(&mut self, square: &Bound<'_, PyAny>) -> PyResult<Option<u8>> {
        Ok(self
            .inner
            .remove_piece_at(square_arg(square)?)
            .map(piece_code))
    }

    // --- Transforms -----------------------------------------------------------------------

    fn mirror(&self) -> Board {
        Board::wrap(self.position().mirror())
    }

    /// `transform` by one of the core's flips: 0 vertical, 1 horizontal, 2 diagonal,
    /// 3 anti-diagonal.
    fn transform(&self, flip: u8) -> PyResult<Board> {
        let f = match flip {
            0 => flip_vertical,
            1 => flip_horizontal,
            2 => flip_diagonal,
            3 => flip_anti_diagonal,
            _ => return Err(PyValueError::new_err("unknown flip")),
        };
        Ok(Board::wrap(self.position().transform(f)))
    }

    /// `transform` by a Python callable, called once per bitboard; its first error is raised.
    fn transform_with(&self, f: &Bound<'_, PyAny>) -> PyResult<Board> {
        let error = RefCell::new(None);
        let position = self.position().transform(|bb| {
            match f
                .call1((bb,))
                .and_then(|result| result.extract::<Bitboard>())
            {
                Ok(result) => result,
                Err(e) => {
                    error.borrow_mut().get_or_insert(e);
                    0
                }
            }
        });
        match error.into_inner() {
            Some(error) => Err(error),
            None => Ok(Board::wrap(position)),
        }
    }
}

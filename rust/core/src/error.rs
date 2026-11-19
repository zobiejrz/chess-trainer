//! Errors (native DESIGN §11.5). Each variant names one of python-chess's messages, which
//! card 02 pinned; the bindings build the exact text from the variant, the input and the
//! board's FEN, quoting with Python's `repr` (which only Python reproduces exactly):
//! `message()` gives the fixed part and what follows it.

use std::fmt;

use crate::types::{Move, Square};

/// What follows a FEN error message's fixed text.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum FenQuote {
    /// Nothing (`empty fen`).
    Nothing,
    /// `repr` of the position part: the first whitespace-separated field.
    BoardPart,
    /// `repr` of the whole FEN string as given.
    Whole,
}

/// Why a FEN string is refused (`ValueError` in Python). The checks run in this order:
/// empty, turn, castling, en passant, half-move clock, fullmove number, extra fields, then
/// the position part (native DESIGN §11.4).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum FenError {
    Empty,
    Turn,
    Castling,
    EnPassant,
    HalfmoveInvalid,
    HalfmoveNegative,
    FullmoveInvalid,
    FullmoveNegative,
    TooManyParts,
    Rows,
    Columns,
    SubsequentDigits,
    InvalidCharacter,
}

impl FenError {
    /// The fixed text and what to append (with no separator) for python-chess's message.
    pub const fn message(self) -> (&'static str, FenQuote) {
        match self {
            FenError::Empty => ("empty fen", FenQuote::Nothing),
            FenError::Turn => (
                "expected 'w' or 'b' for turn part of fen: ",
                FenQuote::Whole,
            ),
            FenError::Castling => ("invalid castling part in fen: ", FenQuote::Whole),
            FenError::EnPassant => ("invalid en passant part in fen: ", FenQuote::Whole),
            FenError::HalfmoveInvalid => ("invalid half-move clock in fen: ", FenQuote::Whole),
            FenError::HalfmoveNegative => ("half-move clock cannot be negative: ", FenQuote::Whole),
            FenError::FullmoveInvalid => ("invalid fullmove number in fen: ", FenQuote::Whole),
            FenError::FullmoveNegative => ("fullmove number cannot be negative: ", FenQuote::Whole),
            FenError::TooManyParts => {
                ("fen string has more parts than expected: ", FenQuote::Whole)
            }
            FenError::Rows => (
                "expected 8 rows in position part of fen: ",
                FenQuote::BoardPart,
            ),
            FenError::Columns => (
                "expected 8 columns per row in position part of fen: ",
                FenQuote::BoardPart,
            ),
            FenError::SubsequentDigits => (
                "two subsequent digits in position part of fen: ",
                FenQuote::BoardPart,
            ),
            FenError::InvalidCharacter => (
                "invalid character in position part of fen: ",
                FenQuote::BoardPart,
            ),
        }
    }
}

impl fmt::Display for FenError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let (text, quote) = self.message();
        match quote {
            FenQuote::Nothing => f.write_str(text),
            FenQuote::BoardPart => write!(f, "{text}<position part>"),
            FenQuote::Whole => write!(f, "{text}<fen>"),
        }
    }
}

impl std::error::Error for FenError {}

/// Why `Move::from_uci` refuses a string (`InvalidMoveError`).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum UciError {
    /// `expected uci string to be of length 4 or 5: {uci!r}` (length in characters).
    Length,
    /// `invalid uci: {uci!r}`.
    Invalid,
    /// `invalid uci (use 0000 for null moves): {uci!r}`: from and to square are equal.
    SameSquare,
}

impl UciError {
    pub const fn message(self) -> &'static str {
        match self {
            UciError::Length => "expected uci string to be of length 4 or 5: ",
            UciError::Invalid => "invalid uci: ",
            UciError::SameSquare => "invalid uci (use 0000 for null moves): ",
        }
    }
}

impl fmt::Display for UciError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}<uci>", self.message())
    }
}

impl std::error::Error for UciError {}

/// Why `Board.parse_uci` refuses a string.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum ParseUciError {
    /// `Move.from_uci` refused it (`InvalidMoveError`, its message).
    Invalid(UciError),
    /// `illegal uci: {uci!r} in {board.fen()}` (`IllegalMoveError`).
    Illegal,
}

impl fmt::Display for ParseUciError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ParseUciError::Invalid(error) => error.fmt(f),
            ParseUciError::Illegal => f.write_str("illegal uci: <uci> in <fen>"),
        }
    }
}

impl std::error::Error for ParseUciError {}

/// Why `Board.parse_san` refuses a string. `{fen}` is the board's `fen()` before the move.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum SanError {
    /// `invalid san: {san!r}` (`InvalidMoveError`): not SAN at all.
    Invalid,
    /// `illegal san: {san!r} in {fen}` (`IllegalMoveError`): no legal move matches.
    Illegal,
    /// `ambiguous san: {san!r} in {fen}` (`AmbiguousMoveError`): several legal moves match.
    Ambiguous,
    /// `no matching legal move for {shown.uci()} ({from} -> {to}) in {fen}`
    /// (`IllegalMoveError`): a from-square and target without a piece letter (`e2e4`,
    /// `e2-e4`) that no legal move has. `from` and `to` are the squares given; `shown` is the
    /// move with them and the promotion given, except that a pawn's move to rank 1 or 8
    /// without a promotion shows as a queen promotion and a king's move from e1 or e8 to a
    /// corner of its rank as castling (`e8a8` as `e8c8`).
    NoMatchingLegalMove {
        shown: Move,
        from: Square,
        to: Square,
    },
    /// `missing promotion piece type: {san!r} in {fen}` (`IllegalMoveError`): such a move
    /// that is only legal with a promotion.
    MissingPromotion,
}

impl fmt::Display for SanError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            SanError::Invalid => f.write_str("invalid san: <san>"),
            SanError::Illegal => f.write_str("illegal san: <san> in <fen>"),
            SanError::Ambiguous => f.write_str("ambiguous san: <san> in <fen>"),
            SanError::NoMatchingLegalMove { shown, from, to } => {
                write!(
                    f,
                    "no matching legal move for {} ({from} -> {to}) in <fen>",
                    shown.uci()
                )
            }
            SanError::MissingPromotion => {
                f.write_str("missing promotion piece type: <san> in <fen>")
            }
        }
    }
}

impl std::error::Error for SanError {}

/// `variation_san` met a move that is not legal where it is played (the null move never is):
/// `illegal move {uci} in position {fen}` (`IllegalMoveError`).
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct IllegalMoveInLine {
    /// The move's index in the line.
    pub index: usize,
    pub mv: Move,
    /// `fen()` of the position the move was to be played in.
    pub fen: String,
}

impl fmt::Display for IllegalMoveInLine {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "illegal move {} in position {}", self.mv.uci(), self.fen)
    }
}

impl std::error::Error for IllegalMoveInLine {}

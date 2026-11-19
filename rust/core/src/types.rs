//! Colours, piece types, pieces, squares and moves (native DESIGN §11.2), numbered like the
//! Python API the facade mirrors: `WHITE = True`, piece types 1–6 (pawn … king), squares
//! a1 = 0 … h8 = 63.

use std::fmt;

use crate::bitboard::Bitboard;

/// A side. The discriminants are python-chess's `bool` values (`BLACK = False = 0`,
/// `WHITE = True = 1`), so `index()` is also the index of `occupied_co` and
/// `BB_PAWN_ATTACKS`.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Color {
    Black = 0,
    White = 1,
}

impl Color {
    /// White, then black: python-chess's `COLORS` order.
    pub const ALL: [Color; 2] = [Color::White, Color::Black];

    pub const fn from_bool(white: bool) -> Color {
        if white { Color::White } else { Color::Black }
    }

    pub const fn is_white(self) -> bool {
        matches!(self, Color::White)
    }

    pub const fn index(self) -> usize {
        self as usize
    }

    pub const fn other(self) -> Color {
        match self {
            Color::White => Color::Black,
            Color::Black => Color::White,
        }
    }

    /// The rank (0–7) of this side's back rank.
    pub const fn back_rank(self) -> u8 {
        match self {
            Color::White => 0,
            Color::Black => 7,
        }
    }
}

impl std::ops::Not for Color {
    type Output = Color;

    fn not(self) -> Color {
        self.other()
    }
}

/// A piece type, numbered 1–6 like python-chess's `PAWN` … `KING`.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Debug)]
pub enum PieceType {
    Pawn = 1,
    Knight = 2,
    Bishop = 3,
    Rook = 4,
    Queen = 5,
    King = 6,
}

impl PieceType {
    /// `PIECE_TYPES` order.
    pub const ALL: [PieceType; 6] = [
        PieceType::Pawn,
        PieceType::Knight,
        PieceType::Bishop,
        PieceType::Rook,
        PieceType::Queen,
        PieceType::King,
    ];

    /// The promotion choices in the order the move generator emits them (`q r b n`).
    pub const PROMOTIONS: [PieceType; 4] = [
        PieceType::Queen,
        PieceType::Rook,
        PieceType::Bishop,
        PieceType::Knight,
    ];

    /// The piece type numbered `n` (1–6), if any.
    pub const fn from_u8(n: u8) -> Option<PieceType> {
        match n {
            1 => Some(PieceType::Pawn),
            2 => Some(PieceType::Knight),
            3 => Some(PieceType::Bishop),
            4 => Some(PieceType::Rook),
            5 => Some(PieceType::Queen),
            6 => Some(PieceType::King),
            _ => None,
        }
    }

    /// 0–5, for arrays indexed by piece type.
    pub const fn index(self) -> usize {
        self as usize - 1
    }

    /// The lowercase symbol (`p n b r q k`).
    pub const fn symbol(self) -> char {
        match self {
            PieceType::Pawn => 'p',
            PieceType::Knight => 'n',
            PieceType::Bishop => 'b',
            PieceType::Rook => 'r',
            PieceType::Queen => 'q',
            PieceType::King => 'k',
        }
    }

    /// The piece type of a symbol in either case.
    pub const fn from_symbol(symbol: char) -> Option<PieceType> {
        match symbol.to_ascii_lowercase() {
            'p' => Some(PieceType::Pawn),
            'n' => Some(PieceType::Knight),
            'b' => Some(PieceType::Bishop),
            'r' => Some(PieceType::Rook),
            'q' => Some(PieceType::Queen),
            'k' => Some(PieceType::King),
            _ => None,
        }
    }

    /// python-chess's `piece_name`.
    pub const fn name(self) -> &'static str {
        match self {
            PieceType::Pawn => "pawn",
            PieceType::Knight => "knight",
            PieceType::Bishop => "bishop",
            PieceType::Rook => "rook",
            PieceType::Queen => "queen",
            PieceType::King => "king",
        }
    }
}

/// A piece: type and colour.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Piece {
    pub piece_type: PieceType,
    pub color: Color,
}

impl Piece {
    pub const fn new(piece_type: PieceType, color: Color) -> Piece {
        Piece { piece_type, color }
    }

    /// Uppercase for white, lowercase for black.
    pub const fn symbol(self) -> char {
        let symbol = self.piece_type.symbol();
        if self.color.is_white() {
            symbol.to_ascii_uppercase()
        } else {
            symbol
        }
    }

    /// The piece of a FEN symbol (`PNBRQK` white, `pnbrqk` black).
    pub const fn from_symbol(symbol: char) -> Option<Piece> {
        match PieceType::from_symbol(symbol) {
            Some(piece_type) => Some(Piece::new(
                piece_type,
                Color::from_bool(symbol.is_ascii_uppercase()),
            )),
            None => None,
        }
    }
}

/// A square, a1 = 0 … h8 = 63. The value is always below 64, so `index()` can index any
/// 64-entry table.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Debug)]
pub struct Square(u8);

pub const FILE_NAMES: [char; 8] = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h'];
pub const RANK_NAMES: [char; 8] = ['1', '2', '3', '4', '5', '6', '7', '8'];

impl Square {
    pub const A1: Square = Square(0);
    pub const C1: Square = Square(2);
    pub const D1: Square = Square(3);
    pub const E1: Square = Square(4);
    pub const F1: Square = Square(5);
    pub const G1: Square = Square(6);
    pub const H1: Square = Square(7);
    pub const A8: Square = Square(56);
    pub const E8: Square = Square(60);
    pub const H8: Square = Square(63);

    /// Every square, a1 … h8.
    pub fn all() -> [Square; 64] {
        std::array::from_fn(|i| Square::from_index_masked(i as u32))
    }

    /// The square numbered `index`, if it is below 64.
    pub const fn new(index: u32) -> Option<Square> {
        if index < 64 {
            Some(Square(index as u8))
        } else {
            None
        }
    }

    /// The square of the low six bits of `index` (callers that already know it is below 64).
    pub const fn from_index_masked(index: u32) -> Square {
        Square((index & 63) as u8)
    }

    /// The square on `file` and `rank` (both 0–7), if they are in range.
    pub const fn from_coords(file: u8, rank: u8) -> Option<Square> {
        if file < 8 && rank < 8 {
            Some(Square(rank * 8 + file))
        } else {
            None
        }
    }

    pub const fn index(self) -> usize {
        (self.0 & 63) as usize
    }

    pub const fn to_u8(self) -> u8 {
        self.0
    }

    /// 0 (a) … 7 (h).
    pub const fn file(self) -> u8 {
        self.0 & 7
    }

    /// 0 (rank 1) … 7 (rank 8).
    pub const fn rank(self) -> u8 {
        self.0 >> 3
    }

    pub const fn bb(self) -> Bitboard {
        1 << (self.0 & 63)
    }

    /// The same file, the rank seen from the other side (a1 ↔ a8).
    pub const fn flip_vertical(self) -> Square {
        Square(self.0 ^ 56)
    }

    /// The same rank, the file mirrored (a1 ↔ h1).
    pub const fn flip_horizontal(self) -> Square {
        Square(self.0 ^ 7)
    }

    /// The king distance (Chebyshev): python-chess's `square_distance`.
    pub const fn distance(self, other: Square) -> u8 {
        let files = self.file().abs_diff(other.file());
        let ranks = self.rank().abs_diff(other.rank());
        if files > ranks { files } else { ranks }
    }

    /// The square `delta` squares further (`+8` is one rank up), if it is on the board.
    pub const fn offset(self, delta: i8) -> Option<Square> {
        let index = self.0 as i16 + delta as i16;
        if index >= 0 && index < 64 {
            Some(Square(index as u8))
        } else {
            None
        }
    }

    /// `e4` and so on.
    pub fn name(self) -> String {
        let mut name = String::with_capacity(2);
        self.write_name(&mut name);
        name
    }

    pub(crate) fn write_name(self, out: &mut String) {
        out.push(char::from(b'a' + self.file()));
        out.push(char::from(b'1' + self.rank()));
    }

    /// A square name exactly as `square_name` writes it (lowercase file, rank digit, nothing
    /// else), else `None`: python-chess's `parse_square`.
    pub fn parse(name: &str) -> Option<Square> {
        match name.as_bytes() {
            &[file @ b'a'..=b'h', rank @ b'1'..=b'8'] => {
                Square::from_coords(file - b'a', rank - b'1')
            }
            _ => None,
        }
    }
}

impl fmt::Display for Square {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "{}{}",
            char::from(b'a' + self.file()),
            char::from(b'1' + self.rank())
        )
    }
}

/// A move as python-chess's `Move` holds it: from and to square, an optional promotion and
/// an optional drop (only ever produced by UCI parsing, never legal in standard chess). The
/// null move is `from == to == a1` with neither. Castling is the king's two-square move
/// (`e1g1`); `e1h1` (king takes own rook) is accepted on input and normalised.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Move {
    pub from: Square,
    pub to: Square,
    pub promotion: Option<PieceType>,
    pub drop: Option<PieceType>,
}

impl Move {
    pub const fn new(
        from: Square,
        to: Square,
        promotion: Option<PieceType>,
        drop: Option<PieceType>,
    ) -> Move {
        Move {
            from,
            to,
            promotion,
            drop,
        }
    }

    pub const fn normal(from: Square, to: Square) -> Move {
        Move {
            from,
            to,
            promotion: None,
            drop: None,
        }
    }

    pub const fn promoting(from: Square, to: Square, promotion: PieceType) -> Move {
        Move {
            from,
            to,
            promotion: Some(promotion),
            drop: None,
        }
    }

    /// `Move(0, 0)`.
    pub const fn null() -> Move {
        Move {
            from: Square::A1,
            to: Square::A1,
            promotion: None,
            drop: None,
        }
    }

    /// Python's `bool(move)` is false exactly for this move (`0000`).
    pub const fn is_null(self) -> bool {
        self.from.0 == 0 && self.to.0 == 0 && self.promotion.is_none() && self.drop.is_none()
    }

    /// The UCI text: `e2e4`, `e7e8q`, `P@e4` for a drop, `0000` for the null move.
    pub fn uci(self) -> String {
        let mut text = String::with_capacity(5);
        if let Some(drop) = self.drop {
            text.push(drop.symbol().to_ascii_uppercase());
            text.push('@');
            self.to.write_name(&mut text);
        } else if self.promotion.is_none() && self.is_null() {
            text.push_str("0000");
        } else {
            self.from.write_name(&mut text);
            self.to.write_name(&mut text);
            if let Some(promotion) = self.promotion {
                text.push(promotion.symbol());
            }
        }
        text
    }

    /// The move as a set-cache integer: `from | to << 6 | promotion << 12` (SPEC §4.2; drops
    /// have no such form and give `None`).
    pub fn to_packed(self) -> Option<u32> {
        if self.drop.is_some() {
            return None;
        }
        let promotion = self.promotion.map_or(0, |p| p as u32);
        Some(self.from.0 as u32 | (self.to.0 as u32) << 6 | promotion << 12)
    }

    /// The inverse of `to_packed`; `None` for a promotion code of 7 or any bit above bit 14.
    pub fn from_packed(packed: u32) -> Option<Move> {
        if packed >> 15 != 0 {
            return None;
        }
        let promotion = match (packed >> 12) & 7 {
            0 => None,
            code => Some(PieceType::from_u8(code as u8)?),
        };
        Some(Move::new(
            Square::from_index_masked(packed),
            Square::from_index_masked(packed >> 6),
            promotion,
            None,
        ))
    }
}

impl fmt::Display for Move {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.uci())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn squares_and_names() {
        assert_eq!(Square::parse("a1"), Some(Square::A1));
        assert_eq!(Square::parse("h8"), Some(Square::H8));
        assert_eq!(Square::parse("e4").map(Square::index), Some(28));
        for bad in ["A1", "a0", "a9", "i1", "", "e44", " e4", "é4"] {
            assert_eq!(Square::parse(bad), None, "{bad}");
        }
        for square in Square::all() {
            assert_eq!(Square::parse(&square.name()), Some(square));
        }
        assert_eq!(Square::A1.distance(Square::H8), 7);
        assert_eq!(Square::new(64), None);
    }

    #[test]
    fn pieces_and_symbols() {
        for symbol in "PNBRQKpnbrqk".chars() {
            let piece = Piece::from_symbol(symbol);
            assert_eq!(piece.map(Piece::symbol), Some(symbol));
        }
        assert_eq!(Piece::from_symbol('x'), None);
        assert_eq!(
            PieceType::ALL.map(PieceType::name),
            ["pawn", "knight", "bishop", "rook", "queen", "king"]
        );
    }

    #[test]
    fn move_text_and_packing() {
        assert_eq!(Move::null().uci(), "0000");
        let e2e4 = Move::normal(Square::from_index_masked(12), Square::from_index_masked(28));
        assert_eq!(e2e4.uci(), "e2e4");
        assert_eq!(Move::from_packed(e2e4.to_packed().unwrap_or(0)), Some(e2e4));
        let drop = Move::new(Square::A1, Square::A1, None, Some(PieceType::Queen));
        assert_eq!(drop.uci(), "Q@a1");
        assert!(!drop.is_null());
        let h8h8 = Move::normal(Square::H8, Square::H8);
        assert_eq!(h8h8.uci(), "h8h8");
        assert_eq!(Move::from_packed(7 << 12), None);
    }
}

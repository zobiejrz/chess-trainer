//! A position without history (native DESIGN §11.2): six piece bitboards, two colour
//! bitboards, the promoted mask, the side to move, castling rights as a bitboard of rook
//! squares, the en passant square and the two clocks. These are the 14 raw integers the
//! `.wpset` codec's results cross as (the decoded-set cache's, native DESIGN §5.4 row 2, until it
//! was removed); `from_raw` and `to_raw` convert exactly.
//!
//! Move generation, FEN, SAN and status live in their own modules as further `impl Position`
//! blocks; `Board` (board.rs) adds the move stack.

use crate::attacks::{
    between, bishop_attacks, king_attacks, knight_attacks, pawn_attacks, queen_attacks,
    rook_attacks,
};
use crate::bitboard::{
    BB_A1, BB_A8, BB_DARK_SQUARES, BB_H1, BB_H8, BB_LIGHT_SQUARES, BB_RANK_1, BB_RANK_8, Bitboard,
    flip_vertical, lsb, msb, scan_reversed,
};
use crate::types::{Color, Piece, PieceType, Square};

/// The 14 raw integers (native DESIGN §11.2): the six piece bitboards (pawns … kings),
/// `occupied_co[WHITE]`, `occupied_co[BLACK]`, `promoted`, `turn`, `castling_rights` (rook
/// squares), `ep_square` (`None` for Python's −1), the half-move clock and the fullmove
/// number.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct RawPosition {
    pub pieces: [Bitboard; 6],
    pub white: Bitboard,
    pub black: Bitboard,
    pub promoted: Bitboard,
    pub turn: Color,
    pub castling_rights: Bitboard,
    pub ep_square: Option<Square>,
    pub halfmove_clock: u64,
    pub fullmove_number: u64,
}

/// Why 14 integers are not a position: the bitboards contradict each other.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum RawPositionError {
    /// A square is in two piece bitboards.
    OverlappingPieces,
    /// A square is in both colour bitboards.
    OverlappingColors,
    /// The piece bitboards and the colour bitboards cover different squares.
    OccupancyMismatch,
}

impl std::fmt::Display for RawPositionError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            RawPositionError::OverlappingPieces => "a square holds two piece types",
            RawPositionError::OverlappingColors => "a square holds both colours",
            RawPositionError::OccupancyMismatch => {
                "piece and colour bitboards cover different squares"
            }
        })
    }
}

impl std::error::Error for RawPositionError {}

/// The parts of a position that decide repetition (`is_repetition`) and, with the clocks,
/// board equality: placement, side to move, clean castling rights and the en passant square
/// only if a legal en passant capture exists (native DESIGN §5.6, §11.4).
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct TranspositionKey {
    pub by_type: [Bitboard; 6],
    pub by_color: [Bitboard; 2],
    pub turn: Color,
    pub castling: Bitboard,
    pub ep_square: Option<Square>,
}

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Position {
    pub(crate) by_type: [Bitboard; 6],
    pub(crate) by_color: [Bitboard; 2],
    pub(crate) promoted: Bitboard,
    pub(crate) turn: Color,
    pub(crate) castling_rights: Bitboard,
    pub(crate) ep_square: Option<Square>,
    pub(crate) halfmove_clock: u64,
    pub(crate) fullmove_number: u64,
}

impl Default for Position {
    fn default() -> Position {
        Position::starting()
    }
}

impl Position {
    /// No pieces, white to move, no castling rights or en passant square, clocks 0 and 1
    /// (`Board.empty()` and `Board(None)`).
    pub const fn empty() -> Position {
        Position {
            by_type: [0; 6],
            by_color: [0; 2],
            promoted: 0,
            turn: Color::White,
            castling_rights: 0,
            ep_square: None,
            halfmove_clock: 0,
            fullmove_number: 1,
        }
    }

    /// The initial position (`STARTING_FEN`).
    pub const fn starting() -> Position {
        Position {
            by_type: [
                0x00ff_0000_0000_ff00,
                0x4200_0000_0000_0042,
                0x2400_0000_0000_0024,
                0x8100_0000_0000_0081,
                0x0800_0000_0000_0008,
                0x1000_0000_0000_0010,
            ],
            by_color: [0xffff_0000_0000_0000, 0x0000_0000_0000_ffff],
            promoted: 0,
            turn: Color::White,
            castling_rights: BB_A1 | BB_H1 | BB_A8 | BB_H8,
            ep_square: None,
            halfmove_clock: 0,
            fullmove_number: 1,
        }
    }

    /// The position of the 14 integers, if its bitboards agree with each other. Everything
    /// else is taken as it is (unclean castling rights, any en passant square, a promoted
    /// mask beyond the pieces), so `to_raw` gives the same integers back.
    pub fn from_raw(raw: &RawPosition) -> Result<Position, RawPositionError> {
        let mut seen = 0;
        for bb in raw.pieces {
            if seen & bb != 0 {
                return Err(RawPositionError::OverlappingPieces);
            }
            seen |= bb;
        }
        if raw.white & raw.black != 0 {
            return Err(RawPositionError::OverlappingColors);
        }
        if seen != raw.white | raw.black {
            return Err(RawPositionError::OccupancyMismatch);
        }
        Ok(Position {
            by_type: raw.pieces,
            by_color: [raw.black, raw.white],
            promoted: raw.promoted,
            turn: raw.turn,
            castling_rights: raw.castling_rights,
            ep_square: raw.ep_square,
            halfmove_clock: raw.halfmove_clock,
            fullmove_number: raw.fullmove_number,
        })
    }

    pub fn to_raw(&self) -> RawPosition {
        RawPosition {
            pieces: self.by_type,
            white: self.occupied_co(Color::White),
            black: self.occupied_co(Color::Black),
            promoted: self.promoted,
            turn: self.turn,
            castling_rights: self.castling_rights,
            ep_square: self.ep_square,
            halfmove_clock: self.halfmove_clock,
            fullmove_number: self.fullmove_number,
        }
    }

    // --- Fields -----------------------------------------------------------------------------

    pub fn turn(&self) -> Color {
        self.turn
    }

    pub fn set_turn(&mut self, turn: Color) {
        self.turn = turn;
    }

    /// The raw castling rights: a bitboard of rook squares, possibly unclean.
    pub fn castling_rights(&self) -> Bitboard {
        self.castling_rights
    }

    pub fn set_castling_rights(&mut self, rights: Bitboard) {
        self.castling_rights = rights;
    }

    /// The en passant square as set (after any double push, or from the FEN), whether or not
    /// a capture is possible.
    pub fn ep_square(&self) -> Option<Square> {
        self.ep_square
    }

    pub fn set_ep_square(&mut self, square: Option<Square>) {
        self.ep_square = square;
    }

    pub fn halfmove_clock(&self) -> u64 {
        self.halfmove_clock
    }

    pub fn set_halfmove_clock(&mut self, clock: u64) {
        self.halfmove_clock = clock;
    }

    pub fn fullmove_number(&self) -> u64 {
        self.fullmove_number
    }

    pub fn set_fullmove_number(&mut self, number: u64) {
        self.fullmove_number = number;
    }

    /// The squares of pieces marked promoted (`~` in a FEN, or a pawn that promoted).
    pub fn promoted(&self) -> Bitboard {
        self.promoted
    }

    pub fn set_promoted(&mut self, mask: Bitboard) {
        self.promoted = mask;
    }

    /// Half-moves since the start as the fullmove number and side to move tell it:
    /// `2 * (fullmove_number - 1) + (1 if black to move)` (saturating).
    pub fn ply(&self) -> u64 {
        self.fullmove_number
            .saturating_sub(1)
            .saturating_mul(2)
            .saturating_add(u64::from(self.turn == Color::Black))
    }

    // --- Pieces -----------------------------------------------------------------------------

    pub fn occupied(&self) -> Bitboard {
        self.by_color[0] | self.by_color[1]
    }

    pub fn occupied_co(&self, color: Color) -> Bitboard {
        self.by_color.get(color.index()).copied().unwrap_or(0)
    }

    /// The pieces of one type, both colours (`board.pawns` … `board.kings`).
    pub fn by_type(&self, piece_type: PieceType) -> Bitboard {
        self.by_type.get(piece_type.index()).copied().unwrap_or(0)
    }

    /// `pieces_mask(piece_type, color)`.
    pub fn pieces_mask(&self, piece_type: PieceType, color: Color) -> Bitboard {
        self.by_type(piece_type) & self.occupied_co(color)
    }

    pub fn piece_type_at(&self, square: Square) -> Option<PieceType> {
        let bb = square.bb();
        if self.occupied() & bb == 0 {
            return None;
        }
        PieceType::ALL
            .into_iter()
            .find(|&t| self.by_type(t) & bb != 0)
    }

    pub fn color_at(&self, square: Square) -> Option<Color> {
        let bb = square.bb();
        if self.occupied_co(Color::White) & bb != 0 {
            Some(Color::White)
        } else if self.occupied_co(Color::Black) & bb != 0 {
            Some(Color::Black)
        } else {
            None
        }
    }

    pub fn piece_at(&self, square: Square) -> Option<Piece> {
        Some(Piece::new(
            self.piece_type_at(square)?,
            self.color_at(square)?,
        ))
    }

    /// The pieces on the squares of `mask`, from h8 down to a1 (python-chess's `piece_map`
    /// iteration order, native DESIGN §5.6).
    pub fn piece_map(&self, mask: Bitboard) -> Vec<(Square, Piece)> {
        scan_reversed(self.occupied() & mask)
            .filter_map(|square| Some((square, self.piece_at(square)?)))
            .collect()
    }

    /// The square of `color`'s king. With several kings of one colour (an invalid position)
    /// it is the highest one.
    pub fn king(&self, color: Color) -> Option<Square> {
        msb(self.pieces_mask(PieceType::King, color))
    }

    /// Puts `piece` on `square` (replacing what is there), marked promoted or not. Castling
    /// rights and the en passant square stay as they are.
    pub fn set_piece_at(&mut self, square: Square, piece: Piece, promoted: bool) {
        self.remove_piece_at(square);
        let bb = square.bb();
        if let Some(pieces) = self.by_type.get_mut(piece.piece_type.index()) {
            *pieces |= bb;
        }
        if let Some(side) = self.by_color.get_mut(piece.color.index()) {
            *side |= bb;
        }
        if promoted {
            self.promoted |= bb;
        }
    }

    /// Takes the piece off `square` (and its promoted mark) and returns it.
    pub fn remove_piece_at(&mut self, square: Square) -> Option<Piece> {
        let piece = self.piece_at(square);
        let keep = !square.bb();
        for bb in &mut self.by_type {
            *bb &= keep;
        }
        for bb in &mut self.by_color {
            *bb &= keep;
        }
        self.promoted &= keep;
        piece
    }

    // --- Attacks ----------------------------------------------------------------------------

    /// The squares the piece on `square` attacks given the current occupancy (each slider ray
    /// up to and including its first blocker of either colour); empty for an empty square.
    pub fn attacks_mask(&self, square: Square) -> Bitboard {
        let Some(piece) = self.piece_at(square) else {
            return 0;
        };
        let occupied = self.occupied();
        match piece.piece_type {
            PieceType::Pawn => pawn_attacks(piece.color, square),
            PieceType::Knight => knight_attacks(square),
            PieceType::Bishop => bishop_attacks(square, occupied),
            PieceType::Rook => rook_attacks(square, occupied),
            PieceType::Queen => queen_attacks(square, occupied),
            PieceType::King => king_attacks(square),
        }
    }

    /// The pieces of `color` attacking `square`, sliders seen through `occupied`.
    pub fn attackers_mask_with(
        &self,
        color: Color,
        square: Square,
        occupied: Bitboard,
    ) -> Bitboard {
        let queens = self.by_type(PieceType::Queen);
        let diagonal =
            bishop_attacks(square, occupied) & (self.by_type(PieceType::Bishop) | queens);
        let straight = rook_attacks(square, occupied) & (self.by_type(PieceType::Rook) | queens);
        let attackers = (knight_attacks(square) & self.by_type(PieceType::Knight))
            | (king_attacks(square) & self.by_type(PieceType::King))
            | (pawn_attacks(color.other(), square) & self.by_type(PieceType::Pawn))
            | diagonal
            | straight;
        attackers & self.occupied_co(color)
    }

    /// The pieces of `color` attacking `square`.
    pub fn attackers_mask(&self, color: Color, square: Square) -> Bitboard {
        self.attackers_mask_with(color, square, self.occupied())
    }

    pub fn is_attacked_by(&self, color: Color, square: Square) -> bool {
        self.attackers_mask(color, square) != 0
    }

    /// The pieces giving check to the side to move (empty without a king).
    pub fn checkers_mask(&self) -> Bitboard {
        match self.king(self.turn) {
            Some(king) => self.attackers_mask(self.turn.other(), king),
            None => 0,
        }
    }

    pub fn is_check(&self) -> bool {
        self.checkers_mask() != 0
    }

    /// Our pieces pinned to `king` by an enemy slider (the only piece between them).
    pub(crate) fn pinned(&self, us: Color, king: Square) -> Bitboard {
        let them = us.other();
        let queens = self.by_type(PieceType::Queen);
        let snipers = ((bishop_attacks(king, 0) & (self.by_type(PieceType::Bishop) | queens))
            | (rook_attacks(king, 0) & (self.by_type(PieceType::Rook) | queens)))
            & self.occupied_co(them);
        let occupied = self.occupied();
        let mut pinned = 0;
        let mut rest = snipers;
        while let Some(sniper) = lsb(rest) {
            rest &= rest - 1;
            let blockers = between(king, sniper) & occupied;
            if blockers.count_ones() == 1 && blockers & self.occupied_co(us) != 0 {
                pinned |= blockers;
            }
        }
        pinned
    }

    // --- Castling rights --------------------------------------------------------------------

    /// The castling rights that can still be used in standard chess: a right on a corner whose
    /// own rook is there, while that side's king stands on e1 or e8. `fen()` writes these;
    /// `status()` flags `BAD_CASTLING_RIGHTS` when they differ from the raw rights.
    pub fn clean_castling_rights(&self) -> Bitboard {
        let rooks = self.castling_rights & self.by_type(PieceType::Rook);
        let kings = self.by_type(PieceType::King);
        let mut clean = 0;
        let white = self.occupied_co(Color::White);
        if kings & white & Square::E1.bb() != 0 {
            clean |= rooks & white & (BB_A1 | BB_H1);
        }
        let black = self.occupied_co(Color::Black);
        if kings & black & Square::E8.bb() != 0 {
            clean |= rooks & black & (BB_A8 | BB_H8);
        }
        clean
    }

    /// Whether `color` may still castle kingside (its clean right on the h-file corner).
    pub fn has_kingside_castling_rights(&self, color: Color) -> bool {
        let corner = if color.is_white() { BB_H1 } else { BB_H8 };
        self.clean_castling_rights() & corner != 0
    }

    pub fn has_queenside_castling_rights(&self, color: Color) -> bool {
        let corner = if color.is_white() { BB_A1 } else { BB_A8 };
        self.clean_castling_rights() & corner != 0
    }

    pub fn has_castling_rights(&self, color: Color) -> bool {
        let back = if color.is_white() {
            BB_RANK_1
        } else {
            BB_RANK_8
        };
        self.clean_castling_rights() & back != 0
    }

    // --- En passant -------------------------------------------------------------------------

    /// The square of the pawn that just double-pushed past the en passant square, if the en
    /// passant square is one a double push can leave: on the third rank seen from the side
    /// that pushed, empty, the pushed pawn in front of it and the square it came from empty.
    pub(crate) fn valid_ep_pawn(&self) -> Option<Square> {
        let ep = self.ep_square?;
        let (rank, front, origin) = match self.turn {
            Color::White => (5, ep.offset(-8)?, ep.offset(8)?),
            Color::Black => (2, ep.offset(8)?, ep.offset(-8)?),
        };
        let occupied = self.occupied();
        let pushed = self.pieces_mask(PieceType::Pawn, self.turn.other()) & front.bb() != 0;
        let free = occupied & (ep.bb() | origin.bb()) == 0;
        (ep.rank() == rank && pushed && free).then_some(front)
    }

    /// The pawns of the side to move that may take en passant: the en passant square is on the
    /// sixth rank seen from the side to move, empty, and they attack it. This asks less than a
    /// valid en passant square does (`valid_ep_pawn`, `status()`), as python-chess does: what
    /// stands in front of the square need not be the pushed pawn, nor the square it came from
    /// empty, and the capture takes whatever stands there (`ep_target`). In a valid position
    /// the two agree.
    pub(crate) fn ep_capturers(&self) -> Bitboard {
        let Some(ep) = self.ep_square else {
            return 0;
        };
        let rank = if self.turn.is_white() { 5 } else { 2 };
        if ep.rank() != rank || self.occupied() & ep.bb() != 0 {
            return 0;
        }
        pawn_attacks(self.turn.other(), ep) & self.pieces_mask(PieceType::Pawn, self.turn)
    }

    /// The square an en passant capture on `ep` empties: the one in front of it, seen from the
    /// side to move.
    pub(crate) fn ep_target(&self, ep: Square) -> Option<Square> {
        ep.offset(if self.turn.is_white() { -8 } else { 8 })
    }

    /// Whether an en passant capture is pseudo-legal (it may still leave the king in check).
    pub fn has_pseudo_legal_en_passant(&self) -> bool {
        self.ep_capturers() != 0
    }

    /// Whether an en passant capture is legal.
    pub fn has_legal_en_passant(&self) -> bool {
        self.legal_ep_square().is_some()
    }

    /// The en passant square if a legal en passant capture exists (what `fen()`, `epd()`,
    /// equality and repetition use).
    pub fn legal_ep_square(&self) -> Option<Square> {
        let ep = self.ep_square?;
        let mut capturers = self.ep_capturers();
        while let Some(from) = lsb(capturers) {
            capturers &= capturers - 1;
            if self.ep_is_safe(from, ep) {
                return Some(ep);
            }
        }
        None
    }

    // --- Equality and keys ------------------------------------------------------------------

    pub fn transposition_key(&self) -> TranspositionKey {
        TranspositionKey {
            by_type: self.by_type,
            by_color: self.by_color,
            turn: self.turn,
            castling: self.clean_castling_rights(),
            ep_square: self.legal_ep_square(),
        }
    }

    /// python-chess's `Board.__eq__` without the move stack: the transposition key and both
    /// clocks. Unclean castling rights, an en passant square nobody can take and promoted
    /// marks do not count (native DESIGN §5.6). The derived `==` compares every field.
    pub fn board_eq(&self, other: &Position) -> bool {
        self.halfmove_clock == other.halfmove_clock
            && self.fullmove_number == other.fullmove_number
            && self.transposition_key() == other.transposition_key()
    }

    // --- Transforms -------------------------------------------------------------------------

    /// Flipped vertically with colours, side to move, castling rights and en passant square
    /// swapped; the clocks kept (`Board.mirror()`, the pool's orientation bit 1).
    pub fn mirror(&self) -> Position {
        let mut mirrored = self.transform(flip_vertical);
        let [black, white] = mirrored.by_color;
        mirrored.by_color = [white, black];
        mirrored.turn = self.turn.other();
        mirrored
    }

    /// Every bitboard (pieces, colours, promoted, castling rights) and the en passant square
    /// mapped through `f`; side to move and clocks kept (`Board.transform(f)`). An en passant
    /// square that `f` maps off the board is dropped; one it maps onto several squares becomes
    /// the lowest.
    pub fn transform(&self, f: impl Fn(Bitboard) -> Bitboard) -> Position {
        Position {
            by_type: self.by_type.map(&f),
            by_color: self.by_color.map(&f),
            promoted: f(self.promoted),
            turn: self.turn,
            castling_rights: f(self.castling_rights),
            ep_square: self.ep_square.and_then(|ep| lsb(f(ep.bb()))),
            halfmove_clock: self.halfmove_clock,
            fullmove_number: self.fullmove_number,
        }
    }

    // --- Material ---------------------------------------------------------------------------

    /// Whether neither side can ever checkmate (native DESIGN §11.4): no pawns, rooks or
    /// queens, and either exactly one knight and no bishops, or no knights and every bishop on
    /// squares of one colour (K v K, KB v K, KN v K, any number of same-coloured bishops).
    pub fn is_insufficient_material(&self) -> bool {
        let heavy = self.by_type(PieceType::Pawn)
            | self.by_type(PieceType::Rook)
            | self.by_type(PieceType::Queen);
        if heavy != 0 {
            return false;
        }
        let knights = self.by_type(PieceType::Knight);
        let bishops = self.by_type(PieceType::Bishop);
        if knights != 0 {
            return knights.count_ones() == 1 && bishops == 0;
        }
        bishops & BB_DARK_SQUARES == 0 || bishops & BB_LIGHT_SQUARES == 0
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::bitboard::flip_horizontal;

    #[test]
    fn raw_round_trip() {
        let start = Position::starting();
        let raw = start.to_raw();
        assert_eq!(raw.white, 0xffff);
        assert_eq!(Position::from_raw(&raw), Ok(start));
        let mut bad = raw;
        bad.pieces[0] |= 1;
        assert_eq!(
            Position::from_raw(&bad),
            Err(RawPositionError::OverlappingPieces)
        );
        let mut bad = raw;
        bad.black |= 1;
        assert_eq!(
            Position::from_raw(&bad),
            Err(RawPositionError::OverlappingColors)
        );
        let mut bad = raw;
        bad.white |= 1 << 20;
        assert_eq!(
            Position::from_raw(&bad),
            Err(RawPositionError::OccupancyMismatch)
        );
    }

    #[test]
    fn queries_on_the_start() {
        let start = Position::starting();
        assert_eq!(start.king(Color::White), Some(Square::E1));
        assert_eq!(start.king(Color::Black), Some(Square::E8));
        assert_eq!(start.piece_map(u64::MAX).len(), 32);
        assert_eq!(
            start.piece_map(u64::MAX).first().map(|p| p.0),
            Some(Square::H8)
        );
        assert_eq!(start.clean_castling_rights(), start.castling_rights());
        assert_eq!(start.attacks_mask(Square::A1), 258);
        assert!(!start.is_check());
        assert_eq!(start.ply(), 0);
    }

    #[test]
    fn transforms() {
        let start = Position::starting();
        assert_eq!(start.mirror().by_type, start.by_type);
        assert_eq!(start.mirror().turn(), Color::Black);
        let flipped = start.transform(flip_horizontal);
        assert_eq!(flipped.king(Color::White).map(Square::index), Some(3));
        assert_eq!(flipped.clean_castling_rights(), 0);
    }
}

//! Legal move generation in python-chess's observed order, move flags, and playing a move
//! (native DESIGN §11.3, §11.4). The order is a rule derived from card 02's fixtures (§5.6):
//!
//! - **Not in check**: every non-pawn piece, the king among them, by from-square descending,
//!   each piece's targets descending; then castling, kingside before queenside; then pawn
//!   captures by from-square descending, each pawn's targets descending, promotions as
//!   `q r b n`; then single pushes, then double pushes, each by square descending; en passant
//!   last, capturers by from-square descending.
//! - **In check**: the king's moves first (targets descending); with a single checker, the
//!   other pieces' captures of the checker and blocks in the order above; en passant last.
//!
//! Masks (`from_mask`, `to_mask`) filter that list without changing its order. A position
//! without a king of the side to move has no checks: every pseudo-legal move is legal.

use crate::attacks::{
    between, bishop_attacks, king_attacks, knight_attacks, line, pawn_attacks, rook_attacks,
};
use crate::bitboard::{
    BB_ALL, BB_RANK_3, BB_RANK_6, Bitboard, lsb, scan_reversed, shift_down, shift_up,
};
use crate::position::Position;
use crate::types::{Color, Move, Piece, PieceType, Square};

/// What a candidate move must respect so as not to leave the king in check.
#[derive(Clone, Copy)]
struct Guard {
    king: Square,
    pinned: Bitboard,
}

impl Guard {
    /// For a non-king move: a pinned piece stays on the line through the king.
    fn allows(self, from: Square, to: Square) -> bool {
        self.pinned & from.bb() == 0 || line(self.king, from) & to.bb() != 0
    }
}

impl Position {
    /// The legal moves in python-chess's order.
    pub fn legal_moves(&self) -> Vec<Move> {
        let mut moves = Vec::with_capacity(48);
        self.generate_legal(BB_ALL, BB_ALL, &mut moves);
        moves
    }

    /// Appends the legal moves from a square of `from_mask` to a square of `to_mask`, in
    /// python-chess's order (`generate_legal_moves(from_mask, to_mask)`). A castling move is
    /// matched by the king's squares (`e1`, `g1`).
    pub fn generate_legal(&self, from_mask: Bitboard, to_mask: Bitboard, out: &mut Vec<Move>) {
        let us = self.turn;
        let ours = self.occupied_co(us);
        let pawns = self.by_type(PieceType::Pawn);
        let Some(king) = self.king(us) else {
            self.gen_pieces(ours & !pawns & from_mask, to_mask, None, out);
            self.gen_pawns(from_mask, to_mask, None, out);
            self.gen_ep(from_mask, to_mask, out);
            return;
        };
        let guard = Guard {
            king,
            pinned: self.pinned(us, king),
        };
        let checkers = self.attackers_mask(us.other(), king);
        if checkers == 0 {
            self.gen_pieces(ours & !pawns & from_mask, to_mask, Some(guard), out);
            self.gen_castling(king, from_mask, to_mask, out);
            self.gen_pawns(from_mask, to_mask, Some(guard), out);
        } else {
            if from_mask & king.bb() != 0 {
                self.gen_king(king, to_mask, out);
            }
            if let (Some(checker), 1) = (lsb(checkers), checkers.count_ones()) {
                let target = (between(king, checker) | checker.bb()) & to_mask;
                let others = ours & !pawns & !king.bb() & from_mask;
                self.gen_pieces(others, target, Some(guard), out);
                self.gen_pawns(from_mask, target, Some(guard), out);
            }
        }
        self.gen_ep(from_mask, to_mask, out);
    }

    /// The legal captures (en passant included) in legal-move order (`generate_legal_captures`).
    pub fn legal_captures(&self, from_mask: Bitboard, to_mask: Bitboard) -> Vec<Move> {
        let mut moves = Vec::new();
        // The en passant square is empty, so the masked generation leaves en passant out.
        self.generate_legal(
            from_mask,
            to_mask & self.occupied_co(self.turn.other()),
            &mut moves,
        );
        self.gen_ep(from_mask, to_mask, &mut moves);
        moves
    }

    /// The legal en passant captures (`generate_legal_ep`).
    pub fn legal_ep(&self, from_mask: Bitboard, to_mask: Bitboard) -> Vec<Move> {
        let mut moves = Vec::new();
        self.gen_ep(from_mask, to_mask, &mut moves);
        moves
    }

    pub fn count_legal_moves(&self) -> usize {
        let mut moves = Vec::with_capacity(48);
        self.generate_legal(BB_ALL, BB_ALL, &mut moves);
        moves.len()
    }

    pub fn has_legal_moves(&self) -> bool {
        self.count_legal_moves() != 0
    }

    /// Whether `m` is legal. `e1h1`-style castling (king takes own rook) counts as the castling
    /// move; drops and the null move are never legal.
    pub fn is_legal(&self, m: Move) -> bool {
        if m.drop.is_some() || m.is_null() {
            return false;
        }
        let m = self.normalize_castling(m);
        let mut moves = Vec::with_capacity(8);
        self.generate_legal(m.from.bb(), m.to.bb(), &mut moves);
        moves.contains(&m)
    }

    /// `e1h1`, `e1a1`, `e8h8`, `e8a8` (the king on its square taking its own rook on the
    /// corner) as the castling move `e1g1` … `e8c8`; any other move unchanged.
    pub fn normalize_castling(&self, m: Move) -> Move {
        if m.promotion.is_some() || m.drop.is_some() {
            return m;
        }
        let us = self.turn;
        let (king_home, kingside, queenside) = match us {
            Color::White => (Square::E1, Square::H1, Square::A1),
            Color::Black => (Square::E8, Square::H8, Square::A8),
        };
        let own_rook = self.pieces_mask(PieceType::Rook, us) & m.to.bb() != 0;
        let own_king = self.pieces_mask(PieceType::King, us) & m.from.bb() != 0;
        if m.from != king_home || !own_king || !own_rook {
            return m;
        }
        let file = if m.to == kingside {
            6
        } else if m.to == queenside {
            2
        } else {
            return m;
        };
        Square::from_coords(file, m.from.rank()).map_or(m, |to| Move::normal(m.from, to))
    }

    // --- Move flags (for pseudo-legal moves, like python-chess's) ----------------------------

    pub fn is_en_passant(&self, m: Move) -> bool {
        self.ep_square == Some(m.to)
            && self.by_type(PieceType::Pawn) & m.from.bb() != 0
            && matches!(m.to.to_u8().abs_diff(m.from.to_u8()), 7 | 9)
            && self.occupied() & m.to.bb() == 0
    }

    pub fn is_capture(&self, m: Move) -> bool {
        self.occupied_co(self.turn.other()) & m.to.bb() != 0 || self.is_en_passant(m)
    }

    /// The king moving more than one file, or onto a rook of the side to move.
    pub fn is_castling(&self, m: Move) -> bool {
        if self.by_type(PieceType::King) & m.from.bb() == 0 {
            return false;
        }
        m.from.file().abs_diff(m.to.file()) > 1
            || self.pieces_mask(PieceType::Rook, self.turn) & m.to.bb() != 0
    }

    pub fn is_kingside_castling(&self, m: Move) -> bool {
        self.is_castling(m) && m.to.file() > m.from.file()
    }

    pub fn is_queenside_castling(&self, m: Move) -> bool {
        self.is_castling(m) && m.to.file() < m.from.file()
    }

    /// A pawn move, a capture or a pawn drop: the moves that reset the half-move clock (never
    /// the null move).
    pub fn is_zeroing(&self, m: Move) -> bool {
        if m.drop.is_some() {
            return m.drop == Some(PieceType::Pawn);
        }
        !m.is_null()
            && (self.by_type(PieceType::Pawn) & m.from.bb() != 0
                || self.occupied_co(self.turn.other()) & m.to.bb() != 0)
    }

    /// Whether `m` gives check (the side to move after it is in check).
    pub fn gives_check(&self, m: Move) -> bool {
        let mut after = *self;
        after.play_unchecked(m);
        after.is_check()
    }

    // --- Playing ----------------------------------------------------------------------------

    /// The position after `m`, which is not checked for legality.
    pub fn play(&self, m: Move) -> Position {
        let mut after = *self;
        after.play_unchecked(m);
        after
    }

    /// Plays `m` without checking it, with python-chess's `push` semantics: the clocks move on
    /// (half-move clock reset by a pawn move or capture, fullmove number after black), the en
    /// passant square is the square a double push passes, the castling rights become the clean
    /// ones less every square the move touches and both corners of a side whose king moves.
    /// Castling is the king's two-square move or the king taking its own rook. The null move
    /// only passes the turn (and cleans the castling rights); a move from an empty square
    /// moves no piece; a drop puts the piece down.
    pub fn play_unchecked(&mut self, m: Move) {
        // Rights that standard chess cannot use go first, whatever the move (null included).
        self.castling_rights = self.clean_castling_rights();
        let us = self.turn;
        let ep_before = self.ep_square.take();
        self.halfmove_clock = self.halfmove_clock.saturating_add(1);
        if us == Color::Black {
            self.fullmove_number = self.fullmove_number.saturating_add(1);
        }
        self.turn = us.other();
        if m.is_null() {
            return;
        }
        if let Some(drop) = m.drop {
            if drop == PieceType::Pawn {
                self.halfmove_clock = 0;
            }
            self.set_piece_at(m.to, Piece::new(drop, us), false);
            return;
        }
        let Some(piece) = self.piece_at(m.from) else {
            return;
        };
        let captured = self.piece_at(m.to);
        if piece.piece_type == PieceType::Pawn || captured.is_some_and(|c| c.color != piece.color) {
            self.halfmove_clock = 0;
        }
        let castling = piece.piece_type == PieceType::King
            && m.from.rank() == m.to.rank()
            && (m.from.file().abs_diff(m.to.file()) > 1
                || captured
                    .is_some_and(|c| c.color == piece.color && c.piece_type == PieceType::Rook));

        self.castling_rights &= !(m.from.bb() | m.to.bb());
        if piece.piece_type == PieceType::King {
            let back = crate::bitboard::BB_RANKS
                .get(usize::from(piece.color.back_rank()))
                .copied()
                .unwrap_or(0);
            self.castling_rights &= !back;
        }

        if castling {
            self.play_castling(m, piece.color);
            return;
        }

        if piece.piece_type == PieceType::Pawn {
            if Some(m.to) == ep_before && m.from.file() != m.to.file() && captured.is_none() {
                let behind = if piece.color.is_white() {
                    m.to.offset(-8)
                } else {
                    m.to.offset(8)
                };
                if let Some(square) = behind {
                    self.remove_piece_at(square);
                }
            }
            if m.from.file() == m.to.file() && m.from.rank().abs_diff(m.to.rank()) == 2 {
                self.ep_square =
                    Square::from_coords(m.from.file(), (m.from.rank() + m.to.rank()) / 2);
            }
        }

        let was_promoted = self.promoted & m.from.bb() != 0;
        self.remove_piece_at(m.from);
        match m.promotion {
            Some(promotion) => self.set_piece_at(m.to, Piece::new(promotion, piece.color), true),
            None => self.set_piece_at(m.to, piece, was_promoted),
        }
    }

    fn play_castling(&mut self, m: Move, color: Color) {
        let kingside = m.to.file() > m.from.file();
        let rank = m.from.rank();
        let rook_from = if self.pieces_mask(PieceType::Rook, color) & m.to.bb() != 0 {
            Some(m.to)
        } else {
            Square::from_coords(if kingside { 7 } else { 0 }, rank)
        };
        let (king_file, rook_file) = if kingside { (6, 5) } else { (2, 3) };
        let king = self.remove_piece_at(m.from);
        let rook = match rook_from {
            Some(square) if self.pieces_mask(PieceType::Rook, color) & square.bb() != 0 => {
                self.remove_piece_at(square)
            }
            _ => None,
        };
        if let (Some(piece), Some(square)) = (king, Square::from_coords(king_file, rank)) {
            self.set_piece_at(square, piece, false);
        }
        if let (Some(piece), Some(square)) = (rook, Square::from_coords(rook_file, rank)) {
            self.set_piece_at(square, piece, false);
        }
    }

    // --- Generation -------------------------------------------------------------------------

    /// The non-pawn pieces of `from`, from-square descending, each one's targets descending.
    /// The king's targets must not be attacked; other pieces respect their pins.
    fn gen_pieces(
        &self,
        from: Bitboard,
        to_mask: Bitboard,
        guard: Option<Guard>,
        out: &mut Vec<Move>,
    ) {
        let occupied = self.occupied();
        let ours = self.occupied_co(self.turn);
        for square in scan_reversed(from) {
            let Some(piece_type) = self.piece_type_at(square) else {
                continue;
            };
            let attacks = match piece_type {
                PieceType::Pawn => 0,
                PieceType::Knight => knight_attacks(square),
                PieceType::Bishop => bishop_attacks(square, occupied),
                PieceType::Rook => rook_attacks(square, occupied),
                PieceType::Queen => {
                    bishop_attacks(square, occupied) | rook_attacks(square, occupied)
                }
                PieceType::King => king_attacks(square),
            };
            let targets = attacks & !ours & to_mask;
            match guard {
                Some(g) if square == g.king => self.push_king_moves(square, targets, out),
                Some(g) => {
                    for to in scan_reversed(targets) {
                        if g.allows(square, to) {
                            out.push(Move::normal(square, to));
                        }
                    }
                }
                None => out.extend(scan_reversed(targets).map(|to| Move::normal(square, to))),
            }
        }
    }

    /// The king's moves to squares of `to_mask` (used when in check).
    fn gen_king(&self, king: Square, to_mask: Bitboard, out: &mut Vec<Move>) {
        let targets = king_attacks(king) & !self.occupied_co(self.turn) & to_mask;
        self.push_king_moves(king, targets, out);
    }

    /// King moves to the targets that no enemy piece attacks once the king has left.
    fn push_king_moves(&self, king: Square, targets: Bitboard, out: &mut Vec<Move>) {
        let them = self.turn.other();
        let occupied = self.occupied() ^ king.bb();
        for to in scan_reversed(targets) {
            if self.attackers_mask_with(them, to, occupied) == 0 {
                out.push(Move::normal(king, to));
            }
        }
    }

    /// Castling for standard chess, kingside first: a clean right, the squares between king
    /// and rook empty, the king not in check (the caller knows) and not passing or landing on
    /// an attacked square.
    fn gen_castling(
        &self,
        king: Square,
        from_mask: Bitboard,
        to_mask: Bitboard,
        out: &mut Vec<Move>,
    ) {
        if from_mask & king.bb() == 0 {
            return;
        }
        let us = self.turn;
        let rank = us.back_rank();
        let clean = self.clean_castling_rights();
        let occupied = self.occupied();
        for (rook_file, king_to_file) in [(7, 6), (0, 2)] {
            let (Some(rook), Some(king_to)) = (
                Square::from_coords(rook_file, rank),
                Square::from_coords(king_to_file, rank),
            ) else {
                continue;
            };
            if clean & rook.bb() == 0 || king.rank() != rank || to_mask & king_to.bb() == 0 {
                continue;
            }
            if between(king, rook) & occupied != 0 {
                continue;
            }
            let path = between(king, king_to) | king_to.bb();
            let safe = crate::bitboard::scan_forward(path)
                .all(|square| !self.is_attacked_by(us.other(), square));
            if safe {
                out.push(Move::normal(king, king_to));
            }
        }
    }

    /// Pawn captures (from-square descending, targets descending), single pushes, double
    /// pushes (each by square descending); promotions as `q r b n`.
    fn gen_pawns(
        &self,
        from_mask: Bitboard,
        to_mask: Bitboard,
        guard: Option<Guard>,
        out: &mut Vec<Move>,
    ) {
        let us = self.turn;
        let pawns = self.pieces_mask(PieceType::Pawn, us) & from_mask;
        if pawns == 0 {
            return;
        }
        let enemies = self.occupied_co(us.other());
        for from in scan_reversed(pawns) {
            let targets = pawn_attacks(us, from) & enemies & to_mask;
            for to in scan_reversed(targets) {
                self.push_pawn_move(from, to, guard, out);
            }
        }
        let empty = !self.occupied();
        let (single, double, back) = match us {
            Color::White => {
                let single = shift_up(pawns) & empty;
                (single, shift_up(single & BB_RANK_3) & empty, -8)
            }
            Color::Black => {
                let single = shift_down(pawns) & empty;
                (single, shift_down(single & BB_RANK_6) & empty, 8)
            }
        };
        for to in scan_reversed(single & to_mask) {
            if let Some(from) = to.offset(back) {
                self.push_pawn_move(from, to, guard, out);
            }
        }
        for to in scan_reversed(double & to_mask) {
            if let Some(from) = to.offset(2 * back) {
                self.push_pawn_move(from, to, guard, out);
            }
        }
    }

    fn push_pawn_move(&self, from: Square, to: Square, guard: Option<Guard>, out: &mut Vec<Move>) {
        if guard.is_some_and(|g| !g.allows(from, to)) {
            return;
        }
        if to.rank() == 0 || to.rank() == 7 {
            out.extend(PieceType::PROMOTIONS.map(|p| Move::promoting(from, to, p)));
        } else {
            out.push(Move::normal(from, to));
        }
    }

    /// En passant captures onto a valid en passant square, capturers by from-square
    /// descending, each played out to see that the king is safe.
    fn gen_ep(&self, from_mask: Bitboard, to_mask: Bitboard, out: &mut Vec<Move>) {
        let Some(ep) = self.ep_square else { return };
        if to_mask & ep.bb() == 0 {
            return;
        }
        for from in scan_reversed(self.ep_capturers() & from_mask) {
            if self.ep_is_safe(from, ep) {
                out.push(Move::normal(from, ep));
            }
        }
    }

    /// Whether capturing en passant from `from` leaves the side to move's king unattacked.
    pub(crate) fn ep_is_safe(&self, from: Square, ep: Square) -> bool {
        let us = self.turn;
        let Some(king) = self.king(us) else {
            return true;
        };
        let Some(captured) = self.ep_target(ep) else {
            return false;
        };
        let occupied = (self.occupied() & !from.bb() & !captured.bb()) | ep.bb();
        let them = self.occupied_co(us.other()) & !captured.bb();
        let queens = self.by_type(PieceType::Queen);
        let attackers = (bishop_attacks(king, occupied)
            & (self.by_type(PieceType::Bishop) | queens))
            | (rook_attacks(king, occupied) & (self.by_type(PieceType::Rook) | queens))
            | (knight_attacks(king) & self.by_type(PieceType::Knight))
            | (king_attacks(king) & self.by_type(PieceType::King))
            | (pawn_attacks(us, king) & self.by_type(PieceType::Pawn));
        attackers & them == 0
    }

    /// Leaf nodes of the legal-move tree to `depth` (perft); counts the last level's moves
    /// without playing them.
    pub fn perft(&self, depth: u32) -> u64 {
        if depth == 0 {
            return 1;
        }
        let moves = self.legal_moves();
        if depth == 1 {
            return moves.len() as u64;
        }
        moves.iter().map(|&m| self.play(m).perft(depth - 1)).sum()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn start_position_moves() {
        let start = Position::starting();
        let ucis: Vec<String> = start.legal_moves().into_iter().map(Move::uci).collect();
        let expected = "g1h3 g1f3 b1c3 b1a3 h2h3 g2g3 f2f3 e2e3 d2d3 c2c3 b2b3 a2a3 h2h4 g2g4 f2f4 e2e4 d2d4 c2c4 \
                        b2b4 a2a4";
        assert_eq!(ucis.join(" "), expected);
        assert_eq!(start.perft(3), 8_902);
    }

    #[test]
    fn null_move_is_not_zeroing() {
        let mut position = Position::empty();
        position.set_piece_at(Square::A1, Piece::new(PieceType::Pawn, Color::White), false);
        assert!(!position.is_zeroing(Move::null()));
        assert!(position.is_zeroing(Move::normal(Square::A1, Square::from_index_masked(8))));
    }

    #[test]
    fn null_move_passes_the_turn() {
        let mut position = Position::starting();
        position.play_unchecked(Move::null());
        assert_eq!(position.turn(), Color::Black);
        assert_eq!(position.halfmove_clock(), 1);
        assert_eq!(position.by_type, Position::starting().by_type);
    }
}

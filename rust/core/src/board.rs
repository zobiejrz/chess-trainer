//! A position with its move stack (native DESIGN §11.2, §11.4): `push`, `pop`, `peek`, repetition
//! and game end. Each stack entry keeps the whole position before its move, so `pop` restores
//! it exactly and `is_repetition` compares earlier positions.

use crate::error::{ParseUciError, SanError};
use crate::position::Position;
use crate::types::{Move, Piece, Square};

#[derive(Clone, PartialEq, Eq, Debug)]
struct Entry {
    mv: Move,
    before: Position,
}

/// python-chess's `Board`: a position and the moves pushed on it.
#[derive(Clone, PartialEq, Eq, Debug, Default)]
pub struct Board {
    position: Position,
    stack: Vec<Entry>,
}

impl Board {
    /// A board at `position` with an empty move stack.
    pub fn new(position: Position) -> Board {
        Board {
            position,
            stack: Vec::new(),
        }
    }

    pub fn position(&self) -> &Position {
        &self.position
    }

    /// The position, for setting its fields (turn, castling rights, en passant square,
    /// clocks). The move stack stays.
    pub fn position_mut(&mut self) -> &mut Position {
        &mut self.position
    }

    /// The pushed moves, first to last.
    pub fn move_stack(&self) -> impl ExactSizeIterator<Item = Move> + '_ {
        self.stack.iter().map(|entry| entry.mv)
    }

    pub fn clear_stack(&mut self) {
        self.stack.clear();
    }

    /// A copy with the move stack (`copy()`) or without it (`copy(stack=False)`).
    pub fn copy(&self, stack: bool) -> Board {
        if stack {
            self.clone()
        } else {
            Board::new(self.position)
        }
    }

    /// A copy keeping only the last `n` moves of the stack (`copy(stack=n)`).
    pub fn copy_with_last(&self, n: usize) -> Board {
        let skip = self.stack.len().saturating_sub(n);
        Board {
            position: self.position,
            stack: self.stack.iter().skip(skip).cloned().collect(),
        }
    }

    /// Plays `m` (not checked for legality) and puts it on the stack.
    pub fn push(&mut self, m: Move) {
        let before = self.position;
        self.position.play_unchecked(m);
        self.stack.push(Entry { mv: m, before });
    }

    /// Takes back the last move and returns it.
    pub fn pop(&mut self) -> Option<Move> {
        let entry = self.stack.pop()?;
        self.position = entry.before;
        Some(entry.mv)
    }

    pub fn peek(&self) -> Option<Move> {
        self.stack.last().map(|entry| entry.mv)
    }

    pub fn ply(&self) -> u64 {
        self.position.ply()
    }

    /// `push_uci`: the move of `parse_uci`, pushed.
    pub fn push_uci(&mut self, uci: &str) -> Result<Move, ParseUciError> {
        let m = self.position.parse_uci(uci)?;
        self.push(m);
        Ok(m)
    }

    /// `push_san`: the move of `parse_san`, pushed.
    pub fn push_san(&mut self, san: &str) -> Result<Move, SanError> {
        let m = self.position.parse_san(san)?;
        self.push(m);
        Ok(m)
    }

    /// `san_and_push`: the SAN of `m` (`--` for the null move), then `m` pushed.
    pub fn san_and_push(&mut self, m: Move) -> String {
        let san = self.position.san(m);
        self.push(m);
        san
    }

    /// Puts a piece on a square; the position no longer follows from the moves, so the stack
    /// is cleared.
    pub fn set_piece_at(&mut self, square: Square, piece: Piece, promoted: bool) {
        self.position.set_piece_at(square, piece, promoted);
        self.stack.clear();
    }

    /// Takes the piece off a square and clears the stack, like `set_piece_at`.
    pub fn remove_piece_at(&mut self, square: Square) -> Option<Piece> {
        self.stack.clear();
        self.position.remove_piece_at(square)
    }

    /// Whether the current position has occurred at least `count` times on the stack, the
    /// current one included. Positions count as the same by their transposition key
    /// (placement, side to move, clean castling rights, legal en passant square); the search
    /// stops at a pawn move or capture, before which no position can be the same.
    pub fn is_repetition(&self, count: usize) -> bool {
        let key = self.position.transposition_key();
        let mut seen = 1;
        for entry in self.stack.iter().rev() {
            if seen >= count {
                break;
            }
            if entry.before.is_zeroing(entry.mv) {
                break;
            }
            let before = &entry.before;
            if before.by_type == key.by_type
                && before.by_color == key.by_color
                && before.turn == key.turn
                && before.transposition_key() == key
            {
                seen += 1;
            }
        }
        seen >= count
    }

    pub fn is_fivefold_repetition(&self) -> bool {
        self.is_repetition(5)
    }

    /// The half-move clock has reached 150 (75 moves by each side without a pawn move or
    /// capture).
    pub fn is_seventyfive_moves(&self) -> bool {
        self.position.halfmove_clock() >= 150
    }

    /// Checkmate, stalemate, insufficient material, the 75-move rule or fivefold repetition
    /// (`is_game_over()` without claims).
    pub fn is_game_over(&self) -> bool {
        !self.position.has_legal_moves()
            || self.position.is_insufficient_material()
            || self.is_seventyfive_moves()
            || self.is_fivefold_repetition()
    }

    /// python-chess's `Board.__eq__`: the positions as `Position::board_eq` compares them;
    /// the move stacks do not count.
    pub fn board_eq(&self, other: &Board) -> bool {
        self.position.board_eq(&other.position)
    }
}

impl Position {
    pub fn is_checkmate(&self) -> bool {
        self.is_check() && !self.has_legal_moves()
    }

    pub fn is_stalemate(&self) -> bool {
        !self.is_check() && !self.has_legal_moves()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fen::EnPassantMode;

    #[test]
    fn push_pop_and_repetition() {
        let mut board = Board::default();
        for uci in ["g1f3", "g8f6", "f3g1", "f6g8"] {
            assert!(board.push_uci(uci).is_ok());
        }
        assert!(board.is_repetition(2));
        assert!(!board.is_repetition(3));
        assert!(!board.copy(false).is_repetition(2));
        assert_eq!(board.ply(), 4);
        assert_eq!(board.peek().map(Move::uci).as_deref(), Some("f6g8"));
        while board.pop().is_some() {}
        assert_eq!(
            board.position().fen(EnPassantMode::Legal),
            Position::starting().fen(EnPassantMode::Legal)
        );
        assert_eq!(board.copy_with_last(0).move_stack().len(), 0);
    }
}

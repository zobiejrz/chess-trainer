//! Attack tables (native DESIGN §11.2), computed at compile time: knight, king and pawn
//! attacks per square, empty-board rays per direction, and the squares between and on the
//! line through two squares. Slider attacks walk the ray to its first blocker.
//!
//! Every lookup takes a `Square`, whose index is always below 64, through `get`, so no lookup
//! can panic.

use crate::bitboard::Bitboard;
use crate::types::{Color, Square};

/// The tables, built by `const` evaluation: an index out of range there fails the build, it
/// cannot panic at runtime.
#[allow(clippy::indexing_slicing, reason = "evaluated at compile time")]
mod tables {
    use crate::bitboard::Bitboard;

    const fn step(square: i32, file_delta: i32, rank_delta: i32) -> Bitboard {
        let file = square % 8 + file_delta;
        let rank = square / 8 + rank_delta;
        if file >= 0 && file < 8 && rank >= 0 && rank < 8 {
            1 << (rank * 8 + file)
        } else {
            0
        }
    }

    const fn leaper_table(deltas: &[(i32, i32)]) -> [Bitboard; 64] {
        let mut table = [0; 64];
        let mut square = 0;
        while square < 64 {
            let mut bb = 0;
            let mut i = 0;
            while i < deltas.len() {
                bb |= step(square as i32, deltas[i].0, deltas[i].1);
                i += 1;
            }
            table[square] = bb;
            square += 1;
        }
        table
    }

    /// `BB_KNIGHT_ATTACKS[square]`.
    pub const KNIGHT_ATTACKS: [Bitboard; 64] = leaper_table(&[
        (1, 2),
        (2, 1),
        (2, -1),
        (1, -2),
        (-1, -2),
        (-2, -1),
        (-2, 1),
        (-1, 2),
    ]);

    /// `BB_KING_ATTACKS[square]`.
    pub const KING_ATTACKS: [Bitboard; 64] = leaper_table(&[
        (0, 1),
        (1, 1),
        (1, 0),
        (1, -1),
        (0, -1),
        (-1, -1),
        (-1, 0),
        (-1, 1),
    ]);

    /// `BB_PAWN_ATTACKS[color][square]`: the squares a pawn of `color` on `square` attacks,
    /// indexed `[BLACK, WHITE]` = `[0, 1]` like the Python API.
    pub const PAWN_ATTACKS: [[Bitboard; 64]; 2] = [
        leaper_table(&[(-1, -1), (1, -1)]),
        leaper_table(&[(-1, 1), (1, 1)]),
    ];

    /// The eight ray directions as `(file, rank)` steps. The first four increase the square
    /// index (their first blocker is the lowest set bit), the last four decrease it.
    pub(super) const DIRECTIONS: [(i32, i32); 8] = [
        (0, 1),
        (1, 1),
        (1, 0),
        (-1, 1),
        (0, -1),
        (-1, -1),
        (-1, 0),
        (1, -1),
    ];

    pub(super) const N: usize = 0;
    pub(super) const NE: usize = 1;
    pub(super) const E: usize = 2;
    pub(super) const NW: usize = 3;
    pub(super) const S: usize = 4;
    pub(super) const SW: usize = 5;
    pub(super) const W: usize = 6;
    pub(super) const SE: usize = 7;

    const fn ray(square: i32, direction: (i32, i32)) -> Bitboard {
        let mut bb = 0;
        let mut file = square % 8 + direction.0;
        let mut rank = square / 8 + direction.1;
        while file >= 0 && file < 8 && rank >= 0 && rank < 8 {
            bb |= 1 << (rank * 8 + file);
            file += direction.0;
            rank += direction.1;
        }
        bb
    }

    /// `RAYS[direction][square]`: the empty-board ray from `square` (excluding it) to the edge.
    pub(super) const RAYS: [[Bitboard; 64]; 8] = {
        let mut rays = [[0; 64]; 8];
        let mut d = 0;
        while d < 8 {
            let mut square = 0;
            while square < 64 {
                rays[d][square] = ray(square as i32, DIRECTIONS[d]);
                square += 1;
            }
            d += 1;
        }
        rays
    };

    const fn combine(a: usize, b: usize) -> [Bitboard; 64] {
        let mut table = [0; 64];
        let mut square = 0;
        while square < 64 {
            table[square] = RAYS[a][square] | RAYS[b][square];
            square += 1;
        }
        table
    }

    /// `BB_FILE_ATTACKS[square][0]`: the square's file without the square.
    pub const FILE_RAYS: [Bitboard; 64] = combine(N, S);
    /// `BB_RANK_ATTACKS[square][0]`: the square's rank without the square.
    pub const RANK_RAYS: [Bitboard; 64] = combine(E, W);
    /// `BB_DIAG_ATTACKS[square][0]`: both diagonals through the square without the square.
    pub const DIAG_RAYS: [Bitboard; 64] = {
        let a = combine(NE, SW);
        let b = combine(NW, SE);
        let mut table = [0; 64];
        let mut square = 0;
        while square < 64 {
            table[square] = a[square] | b[square];
            square += 1;
        }
        table
    };

    /// `BETWEEN[a][b]`: the squares strictly between two squares on a common rank, file or
    /// diagonal; empty otherwise.
    pub(super) static BETWEEN: [[Bitboard; 64]; 64] = {
        let mut table = [[0; 64]; 64];
        let mut a = 0;
        while a < 64 {
            let mut d = 0;
            while d < 8 {
                // Walk the ray; every square reached is `b`, and what was passed lies between.
                let mut passed: Bitboard = 0;
                let mut file = a as i32 % 8 + DIRECTIONS[d].0;
                let mut rank = a as i32 / 8 + DIRECTIONS[d].1;
                while file >= 0 && file < 8 && rank >= 0 && rank < 8 {
                    let b = (rank * 8 + file) as usize;
                    table[a][b] = passed;
                    passed |= 1 << b;
                    file += DIRECTIONS[d].0;
                    rank += DIRECTIONS[d].1;
                }
                d += 1;
            }
            a += 1;
        }
        table
    };

    /// `LINE[a][b]`: the whole rank, file or diagonal through two distinct aligned squares (both
    /// included, edge to edge); empty when they are not aligned.
    pub(super) static LINE: [[Bitboard; 64]; 64] = {
        let mut table = [[0; 64]; 64];
        let mut a = 0;
        while a < 64 {
            let mut d = 0;
            while d < 8 {
                let opposite = (d + 4) % 8;
                let line = RAYS[d][a] | RAYS[opposite][a] | (1 << a);
                let mut rest = RAYS[d][a];
                while rest != 0 {
                    let b = rest.trailing_zeros() as usize;
                    table[a][b] = line;
                    rest &= rest - 1;
                }
                d += 1;
            }
            a += 1;
        }
        table
    };
}

use tables::{BETWEEN, E, LINE, N, NE, NW, RAYS, S, SE, SW, W};
pub use tables::{DIAG_RAYS, FILE_RAYS, KING_ATTACKS, KNIGHT_ATTACKS, PAWN_ATTACKS, RANK_RAYS};

fn at(table: &[Bitboard; 64], square: Square) -> Bitboard {
    table.get(square.index()).copied().unwrap_or(0)
}

fn at2(table: &[[Bitboard; 64]; 64], a: Square, b: Square) -> Bitboard {
    table
        .get(a.index())
        .and_then(|row| row.get(b.index()))
        .copied()
        .unwrap_or(0)
}

pub fn knight_attacks(square: Square) -> Bitboard {
    at(&KNIGHT_ATTACKS, square)
}

pub fn king_attacks(square: Square) -> Bitboard {
    at(&KING_ATTACKS, square)
}

/// The squares a pawn of `color` on `square` attacks.
pub fn pawn_attacks(color: Color, square: Square) -> Bitboard {
    PAWN_ATTACKS
        .get(color.index())
        .map_or(0, |table| at(table, square))
}

fn ray_attacks(direction: usize, square: Square, occupied: Bitboard) -> Bitboard {
    let Some(rays) = RAYS.get(direction) else {
        return 0;
    };
    let ray = at(rays, square);
    let blockers = ray & occupied;
    if blockers == 0 {
        return ray;
    }
    // The first blocker: lowest bit on a rising ray, highest on a falling one.
    let first = if direction < 4 {
        blockers.trailing_zeros()
    } else {
        63 - blockers.leading_zeros()
    };
    ray ^ at(rays, Square::from_index_masked(first))
}

/// Bishop attacks from `square` given the occupied squares (each ray up to and including its
/// first blocker, whatever its colour).
pub fn bishop_attacks(square: Square, occupied: Bitboard) -> Bitboard {
    ray_attacks(NE, square, occupied)
        | ray_attacks(NW, square, occupied)
        | ray_attacks(SW, square, occupied)
        | ray_attacks(SE, square, occupied)
}

/// Rook attacks from `square` given the occupied squares.
pub fn rook_attacks(square: Square, occupied: Bitboard) -> Bitboard {
    ray_attacks(N, square, occupied)
        | ray_attacks(E, square, occupied)
        | ray_attacks(S, square, occupied)
        | ray_attacks(W, square, occupied)
}

pub fn queen_attacks(square: Square, occupied: Bitboard) -> Bitboard {
    bishop_attacks(square, occupied) | rook_attacks(square, occupied)
}

/// The empty-board rays of a slider: diagonals, the rank or the file (the app reads only
/// these, as `BB_DIAG/RANK/FILE_ATTACKS[square][0]`).
pub fn diagonal_rays(square: Square) -> Bitboard {
    at(&DIAG_RAYS, square)
}

pub fn rank_rays(square: Square) -> Bitboard {
    at(&RANK_RAYS, square)
}

pub fn file_rays(square: Square) -> Bitboard {
    at(&FILE_RAYS, square)
}

/// The squares strictly between `a` and `b` if they share a rank, file or diagonal.
pub fn between(a: Square, b: Square) -> Bitboard {
    at2(&BETWEEN, a, b)
}

/// The full line through `a` and `b` if they are distinct and aligned, else empty.
pub fn line(a: Square, b: Square) -> Bitboard {
    at2(&LINE, a, b)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sq(name: &str) -> Square {
        Square::parse(name).unwrap_or(Square::A1)
    }

    #[test]
    fn tables() {
        assert_eq!(KNIGHT_ATTACKS[0], 132_096);
        assert_eq!(KING_ATTACKS[0], 770);
        assert_eq!(PAWN_ATTACKS[1][8], 1 << 17);
        assert_eq!(PAWN_ATTACKS[0][8], 1 << 1);
        assert_eq!(DIAG_RAYS[0], 0x8040_2010_0804_0200);
        assert_eq!(RANK_RAYS[0], 254);
        assert_eq!(FILE_RAYS[0], 0x0101_0101_0101_0100);
    }

    #[test]
    fn lines_and_between() {
        assert_eq!(between(sq("a1"), sq("a4")), sq("a2").bb() | sq("a3").bb());
        assert_eq!(between(sq("a1"), sq("b3")), 0);
        assert_eq!(between(sq("e4"), sq("e5")), 0);
        assert_eq!(line(sq("a1"), sq("h8")), 0x8040_2010_0804_0201);
        assert_eq!(line(sq("a1"), sq("b3")), 0);
        assert_eq!(line(sq("c3"), sq("c3")), 0);
    }

    #[test]
    fn sliders() {
        let occupied = sq("d6").bb() | sq("f4").bb();
        let rook = rook_attacks(sq("d4"), occupied);
        assert_ne!(rook & sq("d6").bb(), 0);
        assert_eq!(rook & sq("d7").bb(), 0);
        assert_ne!(rook & sq("f4").bb(), 0);
        assert_eq!(rook & sq("g4").bb(), 0);
        assert_eq!(rook.count_ones(), 2 + 3 + 3 + 2);
        assert_eq!(bishop_attacks(sq("a1"), 0), DIAG_RAYS[0]);
    }
}

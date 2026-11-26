//! Syzygy tablebases (native DESIGN §8.8; SPEC §12.3): table names with python-chess's
//! conventions, and probes through the vendored Fathom (`fathom.rs`) with python-chess's raw
//! values.
//!
//! **Names.** A material key lists White's pieces, `v`, then Black's, each in the order `K Q R
//! B N P` (`KRPvKR`; python-chess's `calc_key`). A table's name is normalised: the side with
//! more pieces first; between equal counts, the side whose pieces, strongest first, compare
//! higher (Q > R > B > N > P). `dependencies` closes a set of materials under captures (of
//! anything but a king) and promotions, KvK left out (it needs no table). These rules were
//! matched to python-chess by observing it: every material of up to 7 pieces for the names
//! and dependencies, every string of up to 7 characters for `is_tablename`.
//!
//! **Raw values**, for the side to move and blind to the halfmove clock, as python-chess
//! documents them: WDL −2 loss, −1 blessed loss (a loss the 50-move rule saves), 0 draw,
//! 1 cursed win, 2 win; DTZ, the plies to the next capture or pawn move with best play, signed
//! like WDL, 1 to 100 for a win and over 100 for a cursed win (−1 to −100, below −100 for
//! losses), possibly one ply short; 0 for a draw; −1 for a checkmated side, 0 in stalemate.
//!
//! **From Fathom** (its API is for the root of an engine's search):
//! - WDL is `tb_probe_wdl`, which takes no castling rights (refused before) and a zero
//!   halfmove clock (what raw values assume anyway).
//! - DTZ comes from `tb_probe_root`, which probes the position's own DTZ (Ronald de Man's
//!   `probe_dtz`, the algorithm python-chess's probe follows) and then every legal move. Its
//!   result holds |DTZ| and a WDL computed from the DTZ, whose sign is the DTZ's; a checkmate
//!   or a stalemate comes back as such: DTZ −1 or 0.
//! - Per legal move (`probe_root`) it gives the DTZ counted from the root with that move
//!   played, for the mover: 1 for a mate; for a zeroing move (capture or pawn move) −1, −101,
//!   0, 101 or 1 from the WDL of the position it leads to (win, cursed win, draw, blessed
//!   loss, loss for the opponent); for any other move the DTZ of the position it leads to,
//!   negated and moved one ply away from 0. That is the tablebase service's `MoveEval.dtz`
//!   exactly; `tablebase/service.py` recovers the rest from it.
//!
//! **What reaches Fathom.** Every probe first refuses castling rights, more than 7 pieces and
//! invalid positions (`check`), so Fathom only sees what its fixed-size move lists are made
//! for. Which table files it may read is the caller's to decide: the tablebase service checks
//! each against the manifest before any probe that can touch it (SPEC §12.13).

use std::collections::BTreeSet;
use std::ffi::CString;
use std::path::Path;

use crate::fathom::{self, Directory, MAX_MOVES, Pos, Unavailable};
use crate::{Color, EnPassantMode, Move, PieceType, Position};

/// The most pieces (kings included) any Syzygy table has, and the most Fathom is handed.
pub const MAX_PIECES: u32 = 7;

/// Piece letters in the order a side is written.
const ORDER: &str = "KQRBNP";

const PIECE_ORDER: [PieceType; 6] = [
    PieceType::King,
    PieceType::Queen,
    PieceType::Rook,
    PieceType::Bishop,
    PieceType::Knight,
    PieceType::Pawn,
];

// --- names -----------------------------------------------------------------------------------

/// The material key of `position` (python-chess's `calc_key`): `KBNvK`, `KRvKPPP`.
pub fn material_key(position: &Position) -> String {
    let mut key = String::new();
    for color in [Color::White, Color::Black] {
        if color == Color::Black {
            key.push('v');
        }
        for piece_type in PIECE_ORDER {
            let count = position.pieces_mask(piece_type, color).count_ones();
            for _ in 0..count {
                key.push(piece_type.symbol().to_ascii_uppercase());
            }
        }
    }
    key
}

/// The rank of a piece letter in `ORDER`.
fn rank(letter: char) -> Option<usize> {
    ORDER.find(letter)
}

/// How a side compares when normalising: more pieces first, then the stronger pieces.
fn strength(side: &str) -> (usize, Vec<usize>) {
    let values = side
        .chars()
        .map(|letter| ORDER.len() - rank(letter).unwrap_or(ORDER.len()))
        .collect();
    (side.len(), values)
}

fn is_sorted(side: &str) -> bool {
    let ranks: Vec<Option<usize>> = side.chars().map(rank).collect();
    ranks
        .windows(2)
        .all(|pair| matches!(pair, [a, b] if a <= b))
}

/// The two sides of `name` if it has exactly one `v`.
fn sides(name: &str) -> Option<(&str, &str)> {
    let (white, black) = name.split_once('v')?;
    (!black.contains('v')).then_some((white, black))
}

/// python-chess's `is_tablename(name, one_king=…, piece_count=…, normalized=…)`: two non-empty
/// sides of piece letters; with `one_king` each starting with a king, and not KvK; at most
/// `piece_count` pieces; if `normalized`, each side in `K Q R B N P` order and the stronger
/// side first.
pub fn is_tablename(
    name: &str,
    one_king: bool,
    piece_count: Option<usize>,
    normalized: bool,
) -> bool {
    let Some((white, black)) = sides(name) else {
        return false;
    };
    if white.is_empty() || black.is_empty() || !name.chars().all(|c| c == 'v' || rank(c).is_some())
    {
        return false;
    }
    if one_king && (!white.starts_with('K') || !black.starts_with('K') || name == "KvK") {
        return false;
    }
    if piece_count.is_some_and(|count| white.len() + black.len() > count) {
        return false;
    }
    !normalized || (is_sorted(white) && is_sorted(black) && strength(white) >= strength(black))
}

fn sorted_side(side: &str) -> String {
    let mut letters: Vec<char> = side.chars().collect();
    letters.sort_by_key(|&letter| rank(letter));
    letters.into_iter().collect()
}

/// The table name of the material with these two sides.
fn normalize(white: &str, black: &str) -> String {
    let (white, black) = (sorted_side(white), sorted_side(black));
    if strength(&white) >= strength(&black) {
        format!("{white}v{black}")
    } else {
        format!("{black}v{white}")
    }
}

/// A material key or table name that `dependencies` cannot read.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct NameError(pub String);

/// Every table a probe of these materials may read (python-chess's `all_dependencies`), sorted:
/// their own tables and those reachable by captures and promotions, KvK left out.
///
/// A material of more than `MAX_PIECES` pieces is an error, where python-chess computes the
/// closure: no such table exists, and the closure grows combinatorially with the pieces (a
/// 26-piece key took 90 s and gigabytes; 32 pieces would never finish).
pub fn dependencies<S: AsRef<str>>(targets: &[S]) -> Result<Vec<String>, NameError> {
    let mut pending = Vec::new();
    for target in targets {
        let target = target.as_ref();
        let Some((white, black)) = sides(target) else {
            return Err(NameError(format!("not a material key: {target:?}")));
        };
        if !white
            .chars()
            .chain(black.chars())
            .all(|c| rank(c).is_some())
        {
            return Err(NameError(format!("not a material key: {target:?}")));
        }
        let count = white.chars().count() + black.chars().count();
        if count > MAX_PIECES as usize {
            return Err(NameError(format!(
                "syzygy tables support up to {MAX_PIECES} pieces, not {count}: {target:?}"
            )));
        }
        pending.push((white.to_owned(), black.to_owned()));
    }
    let mut found = BTreeSet::new();
    while let Some((white, black)) = pending.pop() {
        let name = normalize(&white, &black);
        if name == "KvK" || !found.insert(name) {
            continue;
        }
        for (side, other, white_moves) in [(&white, &black, true), (&black, &white, false)] {
            let mut next = |side: String, other: String| {
                pending.push(if white_moves {
                    (side, other)
                } else {
                    (other, side)
                });
            };
            // a capture of one of the other side's pieces
            for (index, letter) in other.char_indices() {
                if letter != 'K' {
                    let mut rest = other.clone();
                    rest.remove(index);
                    next(side.clone(), rest);
                }
            }
            // a promotion of one of this side's pawns
            for (index, letter) in side.char_indices() {
                if letter == 'P' {
                    for piece in ['Q', 'R', 'B', 'N'] {
                        let mut promoted = side.clone();
                        promoted.replace_range(index..index + 1, piece.encode_utf8(&mut [0; 4]));
                        next(promoted, other.clone());
                    }
                }
            }
        }
    }
    Ok(found.into_iter().collect())
}

// --- probes ----------------------------------------------------------------------------------

/// Why a probe gives no value. python-chess raises `KeyError` for the first two and its
/// `MissingTableError` (a `KeyError`) for the others.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ProbeError {
    CastlingRights {
        fen: String,
    },
    TooManyPieces {
        count: u32,
        fen: String,
    },
    /// A table the probe needs is not there or did not load (`kind` "wdl" or "dtz"), or the
    /// position is not valid (which python-chess reports the same way in the cases it notices).
    MissingTable {
        kind: &'static str,
        key: String,
    },
    /// Fathom's answer does not fit the legal moves (never seen; a table that misled it).
    Inconsistent {
        key: String,
    },
    /// The tables were closed.
    Closed,
}

impl ProbeError {
    /// python-chess's message (for the first three).
    pub fn message(&self) -> String {
        match self {
            ProbeError::CastlingRights { fen } => {
                format!("syzygy tables do not contain positions with castling rights: {fen}")
            }
            ProbeError::TooManyPieces { count, fen } => {
                format!("syzygy tables support up to {MAX_PIECES} pieces, not {count}: {fen}")
            }
            ProbeError::MissingTable { kind, key } => format!("did not find {kind} table {key}"),
            ProbeError::Inconsistent { key } => {
                format!("the tables gave an inconsistent answer for {key}")
            }
            ProbeError::Closed => "the tablebase is closed".to_owned(),
        }
    }

    /// Whether python-chess would raise `MissingTableError` (rather than a plain `KeyError`).
    pub fn is_missing_table(&self) -> bool {
        !matches!(
            self,
            ProbeError::CastlingRights { .. } | ProbeError::TooManyPieces { .. }
        )
    }
}

/// How the position after a move ends the game, if it does.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum MoveEnd {
    None = 0,
    Checkmate = 1,
    Stalemate = 2,
    InsufficientMaterial = 3,
}

/// One legal move of a root probe: Fathom's DTZ for it, counted from the root for the mover
/// (see the module comment), whether it is a capture or pawn move, and how the position it
/// leads to ends the game.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RootMove {
    pub mv: Move,
    pub dtz: i32,
    pub zeroing: bool,
    pub end: MoveEnd,
}

/// A root probe: the position's raw DTZ and its legal moves in `legal_moves` order.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RootProbe {
    pub dtz: i32,
    pub moves: Vec<RootMove>,
}

// `tbprobe.h`'s result layout.
const WDL_MASK: u32 = 0x0000_000F;
const TO_MASK: u32 = 0x0000_03F0;
const TO_SHIFT: u32 = 4;
const FROM_MASK: u32 = 0x0000_FC00;
const FROM_SHIFT: u32 = 10;
const PROMOTES_MASK: u32 = 0x0007_0000;
const PROMOTES_SHIFT: u32 = 16;
const DTZ_MASK: u32 = 0xFFF0_0000;
const DTZ_SHIFT: u32 = 20;
/// `TB_RESULT_CHECKMATE` and `TB_RESULT_STALEMATE`: a root without legal moves.
const CHECKMATE: u32 = 4;
const STALEMATE: u32 = 2;
/// `TB_DRAW`, a result's WDL for a drawing move.
const DRAW: u32 = 2;

/// The signed DTZ of a result: its magnitude, signed by its WDL (0, 1 losses; 3, 4 wins).
fn signed_dtz(result: u32) -> Option<i32> {
    let magnitude = i32::try_from((result & DTZ_MASK) >> DTZ_SHIFT).ok()?;
    match result & WDL_MASK {
        3 | 4 => Some(magnitude),
        0 | 1 => Some(-magnitude),
        2 if magnitude == 0 => Some(0),
        _ => None,
    }
}

/// The root's raw DTZ from `tb_probe_root`'s result.
fn root_dtz(result: u32) -> Option<i32> {
    match result {
        fathom::FAILED => None,
        CHECKMATE => Some(-1),
        STALEMATE => Some(0),
        _ => signed_dtz(result),
    }
}

/// A move of Fathom's results: from, to, promotion.
fn result_move(result: u32) -> Option<(u32, u32, Option<PieceType>)> {
    let promotion = match (result & PROMOTES_MASK) >> PROMOTES_SHIFT {
        0 => None,
        1 => Some(PieceType::Queen),
        2 => Some(PieceType::Rook),
        3 => Some(PieceType::Bishop),
        4 => Some(PieceType::Knight),
        _ => return None,
    };
    Some((
        (result & FROM_MASK) >> FROM_SHIFT,
        (result & TO_MASK) >> TO_SHIFT,
        promotion,
    ))
}

/// The position as Fathom takes it, if Fathom may be handed it.
fn check(position: &Position) -> Result<Pos, ProbeError> {
    let fen = || position.fen(EnPassantMode::Legal);
    if position.castling_rights() != 0 {
        return Err(ProbeError::CastlingRights { fen: fen() });
    }
    let count = position.occupied().count_ones();
    if count > MAX_PIECES {
        return Err(ProbeError::TooManyPieces { count, fen: fen() });
    }
    if !position.is_valid() {
        return Err(missing("wdl", position));
    }
    Ok(Pos {
        white: position.occupied_co(Color::White),
        black: position.occupied_co(Color::Black),
        kings: position.by_type(PieceType::King),
        queens: position.by_type(PieceType::Queen),
        rooks: position.by_type(PieceType::Rook),
        bishops: position.by_type(PieceType::Bishop),
        knights: position.by_type(PieceType::Knight),
        pawns: position.by_type(PieceType::Pawn),
        ep: position
            .ep_square()
            .map_or(0, |square| u32::from(square.to_u8())),
        white_to_move: position.turn() == Color::White,
    })
}

fn missing(kind: &'static str, position: &Position) -> ProbeError {
    ProbeError::MissingTable {
        kind,
        key: material_key(position),
    }
}

/// Only the two kings are left (KvK, the one material Fathom needs no table for).
fn bare_kings(position: &Position) -> bool {
    position.occupied() == position.by_type(PieceType::King)
}

/// How the position after `m` ends the game, if it does.
fn move_end(position: &Position, m: Move) -> MoveEnd {
    let after = position.play(m);
    if !after.has_legal_moves() {
        if after.is_check() {
            MoveEnd::Checkmate
        } else {
            MoveEnd::Stalemate
        }
    } else if after.is_insufficient_material() {
        MoveEnd::InsufficientMaterial
    } else {
        MoveEnd::None
    }
}

/// The tables of one directory (python-chess's `Tablebase` with one `add_directory`). Safe to
/// share between threads: Fathom is reached under one process-wide lock (`fathom.rs`).
pub struct Tables {
    directory: Directory,
}

impl Tables {
    /// Probes will look in `directory` (none: no tables, only KvK can be probed). A directory
    /// whose path Fathom would misread (it takes a list separated by `:`, `;` on Windows; no
    /// NUL; on Windows UTF-8) holds no tables for Fathom: probes needing one fail as missing.
    pub fn open(directory: Option<&Path>) -> Tables {
        Tables {
            directory: Directory::open(directory.and_then(fathom_path)),
        }
    }

    /// Ends the use of the tables; the last `Tables` to close frees what Fathom holds.
    pub fn close(&self) {
        self.directory.close();
    }

    /// The raw WDL of `position` for the side to move.
    pub fn probe_wdl(&self, position: &Position) -> Result<i32, ProbeError> {
        let pos = check(position)?;
        let found = match self.directory.with(|prober| prober.wdl(&pos)) {
            Ok(found) => found,
            Err(Unavailable::Closed) => return Err(ProbeError::Closed),
            Err(Unavailable::NoDirectory) if bare_kings(position) => return Ok(0),
            Err(Unavailable::NoDirectory) => return Err(missing("wdl", position)),
        };
        match i32::try_from(found) {
            Ok(value @ 0..=4) => Ok(value - 2),
            _ => Err(missing("wdl", position)),
        }
    }

    /// The raw DTZ of `position` for the side to move.
    pub fn probe_dtz(&self, position: &Position) -> Result<i32, ProbeError> {
        self.root(position).map(|(dtz, _)| dtz)
    }

    /// The raw DTZ of `position` and every legal move's (see the module comment).
    pub fn probe_root(&self, position: &Position) -> Result<RootProbe, ProbeError> {
        let (dtz, results) = self.root(position)?;
        let inconsistent = || ProbeError::Inconsistent {
            key: material_key(position),
        };
        let found: Vec<u32> = results
            .iter()
            .copied()
            .take_while(|&result| result != fathom::FAILED)
            .collect();
        let legal = position.legal_moves();
        if found.len() != legal.len() {
            return Err(inconsistent());
        }
        let mut moves = Vec::with_capacity(legal.len());
        for m in legal {
            let key = (
                u32::from(m.from.to_u8()),
                u32::from(m.to.to_u8()),
                m.promotion,
            );
            let result = found
                .iter()
                .copied()
                .find(|&result| result_move(result) == Some(key))
                .ok_or_else(inconsistent)?;
            moves.push(RootMove {
                mv: m,
                dtz: signed_dtz(result).ok_or_else(inconsistent)?,
                zeroing: position.is_zeroing(m),
                end: move_end(position, m),
            });
        }
        Ok(RootProbe { dtz, moves })
    }

    /// `tb_probe_root`: the root's raw DTZ and Fathom's per-move results.
    fn root(&self, position: &Position) -> Result<(i32, [u32; MAX_MOVES]), ProbeError> {
        let pos = check(position)?;
        let mut results = [fathom::FAILED; MAX_MOVES];
        let found = self.directory.with(|prober| {
            let root = prober.root(&pos, &mut results);
            // python-chess names the WDL table when that is the one missing
            let has_wdl = root != fathom::FAILED || prober.wdl(&pos) != fathom::FAILED;
            (root, has_wdl)
        });
        match found {
            Ok((root, has_wdl)) => {
                let kind = if has_wdl { "dtz" } else { "wdl" };
                let dtz = root_dtz(root).ok_or_else(|| missing(kind, position))?;
                Ok((dtz, results))
            }
            Err(Unavailable::Closed) => Err(ProbeError::Closed),
            Err(Unavailable::NoDirectory) if bare_kings(position) => {
                // Fathom's answer for bare kings, the one position it needs no table for:
                // DTZ 0, and every move a draw
                for (slot, m) in results.iter_mut().zip(position.legal_moves()) {
                    *slot = DRAW
                        | (u32::from(m.to.to_u8()) << TO_SHIFT)
                        | (u32::from(m.from.to_u8()) << FROM_SHIFT);
                }
                Ok((0, results))
            }
            Err(Unavailable::NoDirectory) => Err(missing("wdl", position)),
        }
    }
}

/// The path as Fathom takes it, if it can.
fn fathom_path(directory: &Path) -> Option<CString> {
    #[cfg(unix)]
    let bytes = {
        use std::os::unix::ffi::OsStrExt;
        directory.as_os_str().as_bytes().to_vec()
    };
    #[cfg(not(unix))]
    let bytes = directory.to_str()?.as_bytes().to_vec();
    let separator = if cfg!(windows) { b';' } else { b':' };
    if bytes.is_empty() || bytes.contains(&separator) {
        return None;
    }
    CString::new(bytes).ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn material_keys_list_white_then_black() {
        let position = Position::from_fen("8/8/k7/8/8/2B5/N7/7K b - - 0 1").unwrap();
        assert_eq!(material_key(&position), "KBNvK");
        let position = Position::from_fen("R5k1/5ppp/8/8/8/8/8/6K1 b - - 0 1").unwrap();
        assert_eq!(material_key(&position), "KRvKPPP");
        let start = Position::from_fen(crate::STARTING_FEN).unwrap();
        assert_eq!(material_key(&start), "KQRRBBNNPPPPPPPPvKQRRBBNNPPPPPPPP");
    }

    #[test]
    fn table_names() {
        for (name, default, any_count) in [
            ("KQvK", true, true),
            ("KBvKN", true, true),
            ("KNvKB", false, false),
            ("KvK", false, false),
            ("KQRBNPvK", true, true),
            ("KQRBNPPvK", false, true),
            ("KPvKQRBNP", false, false),
            ("KKQvK", true, true),
            ("KQvKK", false, false),
            ("kqvk", false, false),
            ("QKvK", false, false),
            ("KRvK.rtbw", false, false),
            ("", false, false),
        ] {
            assert_eq!(is_tablename(name, true, Some(7), true), default, "{name}");
            assert_eq!(is_tablename(name, true, None, true), any_count, "{name}");
        }
        assert!(is_tablename("KvK", false, None, true));
        assert!(!is_tablename("KKKv", false, None, true));
        assert!(is_tablename("KNvKB", true, Some(7), false));
    }

    #[test]
    fn dependencies_close_under_captures_and_promotions() {
        assert_eq!(dependencies(&["KBNvK"]).unwrap(), ["KBNvK", "KBvK", "KNvK"]);
        assert_eq!(
            dependencies(&["KvKP"]).unwrap(),
            ["KBvK", "KNvK", "KPvK", "KQvK", "KRvK"]
        );
        assert_eq!(dependencies(&["KQvK"]).unwrap(), ["KQvK"]);
        assert!(dependencies(&["KvK"]).unwrap().is_empty());
        assert!(dependencies(&["xyz"]).is_err());
        assert!(dependencies(&["KAvK"]).is_err());
    }

    #[test]
    fn dependencies_refuse_more_than_seven_pieces() {
        // seven pieces is the largest table: its closure is computed
        assert!(
            dependencies(&["KQRPvKQR"])
                .unwrap()
                .contains(&"KQRPvKQR".to_owned())
        );
        let refused = dependencies(&["KQRPvKQRP"]).unwrap_err();
        assert_eq!(
            refused.0,
            "syzygy tables support up to 7 pieces, not 8: \"KQRPvKQRP\""
        );
        // the full board answers at once instead of computing millions of tables
        assert!(dependencies(&["KQRRBBNNPPPPPPPPvKQRRBBNNPPPPPPPP"]).is_err());
        assert!(dependencies(&["KQvK", "KQRPvKQRPP"]).is_err());
    }

    #[test]
    fn results_decode() {
        assert_eq!(root_dtz(fathom::FAILED), None);
        assert_eq!(root_dtz(CHECKMATE), Some(-1));
        assert_eq!(root_dtz(STALEMATE), Some(0));
        // a win in 3: WDL 4, e6f6
        let result = 4 | (45 << TO_SHIFT) | (44 << FROM_SHIFT) | (3 << DTZ_SHIFT);
        assert_eq!(root_dtz(result), Some(3));
        assert_eq!(result_move(result), Some((44, 45, None)));
        let blessed = 1 | (63 << TO_SHIFT) | (101 << DTZ_SHIFT) | (1 << PROMOTES_SHIFT);
        assert_eq!(signed_dtz(blessed), Some(-101));
        assert_eq!(result_move(blessed), Some((0, 63, Some(PieceType::Queen))));
        assert_eq!(signed_dtz(2 | (5 << DTZ_SHIFT)), None);
    }

    #[test]
    fn positions_fathom_must_not_see_are_refused() {
        let tables = Tables::open(None);
        let castling = Position::from_fen("4k3/8/8/8/8/8/8/R3K3 w Q - 0 1").unwrap();
        assert!(matches!(
            tables.probe_wdl(&castling),
            Err(ProbeError::CastlingRights { .. })
        ));
        let start =
            Position::from_fen("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w - - 0 1").unwrap();
        let error = tables.probe_dtz(&start).unwrap_err();
        assert_eq!(
            error.message(),
            "syzygy tables support up to 7 pieces, not 32: \
             rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w - - 0 1"
        );
        let invalid = Position::from_fen("8/8/8/8/8/8/8/K6R w - - 0 1").unwrap();
        assert_eq!(
            tables.probe_wdl(&invalid).unwrap_err().message(),
            "did not find wdl table KRv"
        );
    }

    #[test]
    fn bare_kings_need_no_table() {
        let tables = Tables::open(None);
        let kings = Position::from_fen("8/8/8/8/8/2k5/8/K7 w - - 0 1").unwrap();
        assert_eq!(tables.probe_wdl(&kings), Ok(0));
        assert_eq!(tables.probe_dtz(&kings), Ok(0));
        let bishop = Position::from_fen("8/8/8/8/8/2k5/8/K1B5 w - - 0 1").unwrap();
        assert_eq!(
            tables.probe_wdl(&bishop),
            Err(ProbeError::MissingTable {
                kind: "wdl",
                key: "KBvK".to_owned()
            })
        );
        tables.close();
        assert_eq!(tables.probe_wdl(&kings), Err(ProbeError::Closed));
    }

    #[test]
    fn paths_fathom_would_split_hold_no_tables() {
        assert_eq!(fathom_path(Path::new("")), None);
        let separator = if cfg!(windows) { "a;b" } else { "a:b" };
        assert_eq!(fathom_path(Path::new(separator)), None);
        assert!(fathom_path(Path::new("data")).is_some());
    }
}

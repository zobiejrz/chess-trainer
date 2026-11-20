//! PGN reading as Python sees it (native DESIGN §12.3): one call per game with the GIL
//! released, returning compact data the facade builds its tree from without further native
//! calls; a bulk call for many games that keeps only what the bulk users need (headers, root,
//! main line, clocks, errors); and the SAN of a whole tree in one call for the writer.
//!
//! A game crosses as `(headers, root, parents, moves, comments, starting comments, NAGs,
//! errors, consumed)`: `root` is `(0, the 14 raw integers)`, `(1, None)` for a `FEN` header
//! that does not parse or `(2, None)` when only Python's `int()` can judge its clocks; node
//! `i + 1` has parent `parents[i]` and move `moves[i]` (packed); comments and starting comments
//! are `(node, text)` for the nodes that have one, NAGs `(node, value)` (an int, or the digits
//! of one above `u64::MAX`); an error is `(kind, token, fen, message)`, kinds as `SAN_*` below,
//! `message` only for the no-matching-move text; `consumed` counts characters.

use chesscore::pgn::{
    self, Clock, Game, Nag, ReadErrorKind, ReadOptions, ReadOutcome, Root, RootChoice,
};
use chesscore::{Move, Position, SanError};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyString, PyTuple};

use crate::convert::{pack, raw_position, unpack};
use crate::wpset::raw_list;

const SAN_INVALID: u8 = 0;
const SAN_ILLEGAL: u8 = 1;
const SAN_AMBIGUOUS: u8 = 2;
const SAN_NO_MATCH: u8 = 3;
const SAN_MISSING_PROMOTION: u8 = 4;
const UNBALANCED: u8 = 5;

fn chars(text: &str, bytes: usize) -> usize {
    text.get(..bytes).map_or(0, |s| s.chars().count())
}

fn root_tuple<'py>(py: Python<'py>, root: &Root) -> PyResult<Bound<'py, PyTuple>> {
    match root {
        Root::Position(position) => (0u8, raw_list(py, position)?).into_pyobject(py),
        Root::BadFen => (1u8, py.None()).into_pyobject(py),
        Root::Deferred => (2u8, py.None()).into_pyobject(py),
    }
}

fn nag_object<'py>(py: Python<'py>, nag: &Nag) -> PyResult<Bound<'py, PyAny>> {
    match nag {
        Nag::Small(value) => Ok(value.into_pyobject(py)?.into_any()),
        Nag::Big(digits) => Ok(PyString::new(py, digits).into_any()),
    }
}

fn errors_list<'py>(py: Python<'py>, game: &Game) -> PyResult<Bound<'py, PyList>> {
    let list = PyList::empty(py);
    for error in &game.errors {
        let (kind, message) = match &error.kind {
            ReadErrorKind::San(SanError::Invalid) => (SAN_INVALID, String::new()),
            ReadErrorKind::San(SanError::Illegal) => (SAN_ILLEGAL, String::new()),
            ReadErrorKind::San(SanError::Ambiguous) => (SAN_AMBIGUOUS, String::new()),
            ReadErrorKind::San(SanError::NoMatchingLegalMove { shown, from, to }) => (
                SAN_NO_MATCH,
                format!(
                    "no matching legal move for {} ({from} -> {to}) in {}",
                    shown.uci(),
                    error.fen
                ),
            ),
            ReadErrorKind::San(SanError::MissingPromotion) => {
                (SAN_MISSING_PROMOTION, String::new())
            }
            ReadErrorKind::Unbalanced => (UNBALANCED, String::new()),
        };
        list.append((kind, error.token.as_str(), error.fen.as_str(), message))?;
    }
    Ok(list)
}

fn headers_list<'py>(py: Python<'py>, game: &Game) -> PyResult<Bound<'py, PyList>> {
    PyList::new(
        py,
        game.headers.iter().map(|(k, v)| (k.as_str(), v.as_str())),
    )
}

fn game_tuple<'py>(py: Python<'py>, game: &Game, consumed: usize) -> PyResult<Bound<'py, PyTuple>> {
    let children = game.nodes.get(1..).unwrap_or_default();
    let parents = PyList::new(
        py,
        children.iter().map(|n| n.parent.map_or(0, |p| p as usize)),
    )?;
    let moves = PyList::new(py, children.iter().map(|n| pack(n.mv)))?;
    let comments = PyList::empty(py);
    let starting = PyList::empty(py);
    let nags = PyList::empty(py);
    for (index, node) in game.nodes.iter().enumerate() {
        if !node.comment.is_empty() {
            comments.append((index, node.comment.as_str()))?;
        }
        if !node.starting_comment.is_empty() {
            starting.append((index, node.starting_comment.as_str()))?;
        }
        for nag in &node.nags {
            nags.append((index, nag_object(py, nag)?))?;
        }
    }
    (
        headers_list(py, game)?,
        root_tuple(py, &game.root)?,
        parents,
        moves,
        comments,
        starting,
        nags,
        errors_list(py, game)?,
        consumed,
    )
        .into_pyobject(py)
}

/// The root a caller decided: `None` reads it from the headers; `(True, raw)` is the given
/// position, `(False, ...)` a `FEN` header that does not parse.
fn root_choice(root: Option<(bool, Vec<i128>)>) -> PyResult<RootChoice> {
    Ok(match root {
        None => RootChoice::FromHeaders,
        Some((false, _)) => RootChoice::Given(None),
        Some((true, raw)) => {
            let raw = raw_position(&raw).map_err(PyValueError::new_err)?;
            let position = Position::from_raw(&raw)
                .map_err(|error| PyValueError::new_err(error.to_string()))?;
            RootChoice::Given(Some(position))
        }
    })
}

/// Reads the game at the start of `text` (`chesscore::pgn::read_game`; the caller drops the
/// byte-order marks of the first line it read). `None` when the text ends inside it (or before
/// one) and `at_eof` is false; the characters taken when no game comes before the end; else the
/// game.
#[pyfunction]
#[pyo3(signature = (text, at_eof, headers_only, root=None))]
pub fn pgn_read_game<'py>(
    py: Python<'py>,
    text: &Bound<'py, PyString>,
    at_eof: bool,
    headers_only: bool,
    root: Option<(bool, Vec<i128>)>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let options = ReadOptions {
        at_eof,
        headers_only,
        root: root_choice(root)?,
        keep_bom: true,
    };
    let source = crate::convert::text(text);
    let outcome = py.detach(|| pgn::read_game(&source, &options));
    match outcome {
        ReadOutcome::Incomplete => Ok(None),
        ReadOutcome::End { consumed } => {
            Ok(Some(chars(&source, consumed).into_pyobject(py)?.into_any()))
        }
        ReadOutcome::Game(game) => {
            let consumed = chars(&source, game.consumed);
            Ok(Some(game_tuple(py, &game, consumed)?.into_any()))
        }
    }
}

/// A main-line clock: seconds, `None`, or the comment when Python must decide.
fn clock_object<'py>(py: Python<'py>, comment: &str) -> PyResult<Bound<'py, PyAny>> {
    match pgn::comment_clock(comment) {
        Clock::Seconds(seconds) => Ok(seconds.into_pyobject(py)?.into_any()),
        Clock::None => Ok(py.None().into_bound(py)),
        Clock::NeedsPython => Ok(PyString::new(py, comment).into_any()),
    }
}

/// Reads every complete game of `text` (all if `at_eof`) for the bulk users (native DESIGN
/// §12.3): each `(headers, root, main-line moves, main-line clocks, errors, deferred)`, where
/// `deferred` is the game's text when its root needs Python (`root` kind 2; read it again with
/// `pgn_read_game`), else `None`. Returns the games and the characters they took.
#[pyfunction]
pub fn pgn_read_mainlines<'py>(
    py: Python<'py>,
    text: &Bound<'py, PyString>,
    at_eof: bool,
) -> PyResult<(Bound<'py, PyList>, usize)> {
    let source = crate::convert::text(text);
    let (games, consumed) = py.detach(|| {
        let (games, consumed) = pgn::read_games(&source, at_eof);
        let lines: Vec<Vec<usize>> = games.iter().map(|g| pgn::mainline(&g.nodes)).collect();
        (games.into_iter().zip(lines).collect::<Vec<_>>(), consumed)
    });
    let list = PyList::empty(py);
    let mut offset = 0;
    for (game, line) in &games {
        let start = offset;
        offset += game.consumed;
        let nodes = || line.iter().filter_map(|&i| game.nodes.get(i));
        let moves = PyList::new(py, nodes().map(|n| pack(n.mv)))?;
        let clocks = PyList::empty(py);
        for node in nodes() {
            clocks.append(clock_object(py, &node.comment)?)?;
        }
        let deferred = match game.root {
            Root::Deferred => Some(source.get(start..offset).unwrap_or_default()),
            _ => None,
        };
        list.append((
            headers_list(py, game)?,
            root_tuple(py, &game.root)?,
            moves,
            clocks,
            errors_list(py, game)?,
            deferred,
        ))?;
    }
    Ok((list, chars(&source, consumed)))
}

/// The SAN of every move of a tree, with the fullmove number and side to move before it
/// (`chesscore::pgn::tree_sans`): `parents[i]` is node `i`'s parent among the moves, −1 for a
/// move from the root; every parent comes before its children.
#[pyfunction]
pub fn pgn_tree_sans(
    py: Python<'_>,
    root: Vec<i128>,
    parents: Vec<i64>,
    moves: Vec<u32>,
) -> PyResult<(Vec<String>, Vec<u64>, Vec<bool>)> {
    let raw = raw_position(&root).map_err(PyValueError::new_err)?;
    let root =
        Position::from_raw(&raw).map_err(|error| PyValueError::new_err(error.to_string()))?;
    if parents.len() != moves.len() {
        return Err(PyValueError::new_err("one parent per move"));
    }
    let mut checked = Vec::with_capacity(parents.len());
    for (index, &parent) in parents.iter().enumerate() {
        checked.push(match parent {
            -1 => None,
            p if p >= 0 && (p as usize) < index => Some(p as u32),
            _ => return Err(PyValueError::new_err("a parent must come before its child")),
        });
    }
    let moves: Vec<Move> = moves.into_iter().map(unpack).collect::<PyResult<_>>()?;
    Ok(py.detach(|| pgn::tree_sans_numbered(&root, &checked, &moves)))
}

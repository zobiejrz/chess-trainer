//! PGN reading (native DESIGN §12): a streaming reader written from the PGN standard and the
//! behaviour card 02's fixtures and card 09a's observations pinned (`tests/chesscore/golden/
//! pgn.json`, DESIGN §5.6, §12.2), never from another library's code. It turns one game of a
//! text into headers, a root position and a flat list of nodes (parent index, move, comment,
//! starting comment, NAGs) plus the errors met; the facade builds its game tree from that
//! (`chess_trainer.chesscore.pgn`), and the bulk path keeps only the main line.
//!
//! **Layout.** A text is read line by line, a line ending after `\n`; byte-order marks at the
//! start of the first line are dropped. Before a game, blank lines (only Python whitespace)
//! and lines starting with `%` or `;` are skipped; a line starting with `[` begins the headers,
//! any other line the movetext. In the headers, each `[`-line is a tag pair if it matches
//! `[Name "value"]` whole with no `\r` in the value (else it is dropped), `%` and `;` lines
//! are skipped, and any other
//! line begins the movetext; after a blank line (consumed) a `[`-line continues the headers
//! and another blank line ends the game. The movetext ends after a blank line (consumed)
//! outside a brace comment, or at the end of the text; a `%` line outside a comment is
//! skipped. A brace comment runs to the first `}`, across lines and blank lines, or to the end
//! of the text; one space after `{`, and one before a closing `}`, are not part of it.
//!
//! **Tokens.** Each movetext line is scanned left to right; at each place the first of these
//! that matches is taken, and a character that starts none of them is skipped: `{` comment,
//! `;` comment (to the end of the line), `$` and ASCII digits (a NAG), `(`, `)`, one or two of
//! `!?` (a NAG: `!` 1, `?` 2, `!!` 3, `??` 4, `!?` 5, `?!` 6), a result (`1-0`, `0-1`,
//! `1/2-1/2`, `*`), castling (`O-O-O`, `O-O`, `0-0-0`, `0-0`), a null move (`--`, `Z0`, `0000`,
//! `@@@@`), SAN (`[NBKRQ]?[a-h]?[1-8]?[-x]?[a-h][1-8](=?[nbrqkNBRQK])?`, as a greedy regex
//! would take it) and a drop (`[PNBRQK]?@[a-h][1-8]`). Move numbers are no token: their digits
//! and dots are skipped one by one (so `12e4` holds the SAN `2e4`, a pawn from the second
//! rank). A check sign after a move is skipped like any other character, so the core's
//! `parse_san` sees the token without it.
//!
//! **Reading** keeps two stacks, as the observed recovery needs: the *positions* moves are
//! parsed in (one per open variation, each knowing the position before its last move) and the
//! *nodes* moves are added to. `(` opens a variation from the position before the last move
//! (ignored when there is none) and from the current node's parent; `)` closes one (ignored
//! at the top level). A move that does not parse is recorded with the token and the position;
//! then the rest of its variation is skipped, up to the `)` that closes it (at the top level, a
//! `)` too many; usually the game ends first). That `)` takes the node stack back to the parent
//! line but not the position stack, so later moves of the parent line are parsed in the
//! variation's position (and a result token there is a move that does not parse, as pinned);
//! at the top level it empties the node stack. A node operation on an empty node stack
//! (where the observed library raised `IndexError`) records an `Unbalanced` error and skips the
//! rest of the game. A result at the top level sets the `Result` header if it is missing or
//! `*`; inside a variation it is read as a move. Comments go to the current node, or, from a
//! `(` until the next move is added (even past the `)`), to that move's starting comment;
//! several are joined with a space, empty ones dropped. NAGs go to the current node. A `FEN`
//! header that does not parse skips the whole movetext.
//!
//! Nothing here recurses on the input: variations are explicit stacks, and the positions are
//! an arena of `(position, previous)` entries, so opening a variation copies nothing.

use crate::error::SanError;
use crate::fen::{ClockValue, EnPassantMode, is_python_whitespace, parse_clock_ascii};
use crate::position::Position;
use crate::types::Move;

/// A NAG's number (`$n`, or a `!?` suffix): any number of ASCII digits, so it may not fit.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Nag {
    Small(u64),
    /// The digits, for a number above `u64::MAX` (Python's `int()` reads them).
    Big(String),
}

/// One node of a game read: index 0 is the game itself (no parent, the null move).
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Node {
    pub parent: Option<u32>,
    pub mv: Move,
    pub comment: String,
    pub starting_comment: String,
    pub nags: Vec<Nag>,
}

impl Node {
    fn new(parent: Option<u32>, mv: Move) -> Node {
        Node {
            parent,
            mv,
            comment: String::new(),
            starting_comment: String::new(),
            nags: Vec::new(),
        }
    }
}

/// Why a game's reading stopped early in a line.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum ReadErrorKind {
    /// The core's `parse_san` refused the token.
    San(SanError),
    /// A node operation found no current node: a `)` too many after an error in a variation,
    /// where the observed library raised `IndexError` (native DESIGN §12.4).
    Unbalanced,
}

/// A recorded error: the token and `fen()` of the position it was parsed in (both empty for
/// `Unbalanced`).
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct ReadError {
    pub kind: ReadErrorKind,
    pub token: String,
    pub fen: String,
}

/// The position a game starts from.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Root {
    Position(Position),
    /// The `FEN` header does not parse; the movetext was skipped.
    BadFen,
    /// A clock field of the `FEN` header is not an ASCII integer, which only Python's `int()`
    /// can judge: the caller decides and reads the game again with `RootChoice::Given`.
    Deferred,
}

/// How the reader finds the root position.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum RootChoice {
    /// From the `FEN` header (the initial position without one).
    #[default]
    FromHeaders,
    /// The caller's (`Some`), or a `FEN` header that does not parse (`None`).
    Given(Option<Position>),
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub struct ReadOptions {
    /// No more text follows: a game the text ends in is complete.
    pub at_eof: bool,
    /// Headers only (`read_headers`): the movetext is lexed for its end, nothing else.
    pub headers_only: bool,
    pub root: RootChoice,
    /// Byte-order marks at the start of the text are not dropped (the caller did that): only
    /// the first line a reading starts with loses them.
    pub keep_bom: bool,
}

/// A game read.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Game {
    /// Bytes of the text the game took, from the reading offset (skipped lines before it and
    /// the blank line after it included).
    pub consumed: usize,
    /// The tag pairs in text order; a repeated name keeps its first place and its last value.
    /// A top-level result token may have set `Result` (appended when missing).
    pub headers: Vec<(String, String)>,
    pub root: Root,
    /// Index 0 is the game; every node's parent comes before it.
    pub nodes: Vec<Node>,
    pub errors: Vec<ReadError>,
}

#[derive(Clone, PartialEq, Eq, Debug)]
pub enum ReadOutcome {
    /// The text ended inside a game (or before one) and more may follow.
    Incomplete,
    /// No game before the end of the text: `consumed` bytes of skipped lines.
    End {
        consumed: usize,
    },
    Game(Box<Game>),
}

// --- Characters -----------------------------------------------------------------------------

fn is_blank(line: &str) -> bool {
    line.chars().all(is_python_whitespace)
}

fn is_tag_char(b: u8) -> bool {
    matches!(b, b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'+' | b'#' | b'=' | b':' | b'-')
}

fn is_file(b: Option<&u8>) -> bool {
    matches!(b, Some(b'a'..=b'h'))
}

fn is_rank(b: Option<&u8>) -> bool {
    matches!(b, Some(b'1'..=b'8'))
}

/// The length of the character starting at byte `i` of `s` (1 outside a boundary).
fn char_len(s: &str, i: usize) -> usize {
    s.get(i..)
        .and_then(|rest| rest.chars().next())
        .map_or(1, char::len_utf8)
}

/// `[Name "value"]` as the whole line, with Python's `\s` around: the name starts with an
/// ASCII letter or digit and goes on with those and `_+#=:-`; the value runs to the last `"]`
/// that only whitespace follows, and holds no `\n` or `\r` (a line whose value would hold one
/// is no tag pair, as observed: card 09b).
fn tag_pair(line: &str) -> Option<(&str, &str)> {
    let rest = line.strip_prefix('[')?;
    if !rest
        .bytes()
        .next()
        .is_some_and(|b| b.is_ascii_alphanumeric())
    {
        return None;
    }
    let name_len = rest.bytes().take_while(|&b| is_tag_char(b)).count();
    let (name, rest) = rest.split_at(name_len);
    let after_space = rest.trim_start_matches(is_python_whitespace);
    if after_space.len() == rest.len() {
        return None;
    }
    let value_and_tail = after_space.strip_prefix('"')?;
    let limit = value_and_tail
        .find(['\n', '\r'])
        .unwrap_or(value_and_tail.len());
    let mut end = value_and_tail.len();
    while let Some(k) = value_and_tail.get(..end).and_then(|s| s.rfind("\"]")) {
        let tail = value_and_tail.get(k + 2..).unwrap_or_default();
        if k <= limit && tail.chars().all(is_python_whitespace) {
            return value_and_tail.get(..k).map(|value| (name, value));
        }
        end = k + 1; // the next search ends just past this quote, finding earlier ones
        if k == 0 {
            break;
        }
    }
    None
}

// --- Token matchers (each returns a length, on bytes that are all ASCII) --------------------

fn match_any(rest: &[u8], options: &[&str]) -> Option<usize> {
    options
        .iter()
        .find(|o| rest.starts_with(o.as_bytes()))
        .map(|o| o.len())
}

fn match_result(rest: &[u8]) -> Option<usize> {
    match_any(rest, &["1-0", "0-1", "1/2-1/2", "*"])
}

fn match_castling_or_null(rest: &[u8]) -> Option<usize> {
    match_any(
        rest,
        &["O-O-O", "O-O", "0-0-0", "0-0", "--", "Z0", "0000", "@@@@"],
    )
}

/// `[NBKRQ]?[a-h]?[1-8]?[-x]?[a-h][1-8](=?[nbrqkNBRQK])?`, the optional parts tried present
/// first and given up from the last, as a backtracking regex does.
fn match_san(rest: &[u8]) -> Option<usize> {
    let options = |present: bool| if present { &[1, 0][..] } else { &[0][..] };
    let piece = matches!(rest.first(), Some(b'N' | b'B' | b'K' | b'R' | b'Q'));
    for &p in options(piece) {
        let file = is_file(rest.get(p));
        for &f in options(file) {
            let rank = is_rank(rest.get(p + f));
            for &r in options(rank) {
                let sep = matches!(rest.get(p + f + r), Some(b'-' | b'x'));
                for &s in options(sep) {
                    let at = p + f + r + s;
                    if is_file(rest.get(at)) && is_rank(rest.get(at + 1)) {
                        let end = at + 2;
                        let promotion = |b: Option<&u8>| {
                            matches!(
                                b,
                                Some(
                                    b'n' | b'b'
                                        | b'r'
                                        | b'q'
                                        | b'k'
                                        | b'N'
                                        | b'B'
                                        | b'R'
                                        | b'Q'
                                        | b'K'
                                )
                            )
                        };
                        if rest.get(end) == Some(&b'=') && promotion(rest.get(end + 1)) {
                            return Some(end + 2);
                        }
                        if promotion(rest.get(end)) {
                            return Some(end + 1);
                        }
                        return Some(end);
                    }
                }
            }
        }
    }
    None
}

fn match_drop(rest: &[u8]) -> Option<usize> {
    let p = usize::from(matches!(
        rest.first(),
        Some(b'P' | b'N' | b'B' | b'R' | b'Q' | b'K')
    ));
    (rest.get(p) == Some(&b'@') && is_file(rest.get(p + 1)) && is_rank(rest.get(p + 2)))
        .then_some(p + 3)
}

fn nag_value(digits: &str) -> Nag {
    digits
        .parse::<u64>()
        .map_or_else(|_| Nag::Big(digits.to_owned()), Nag::Small)
}

/// A brace comment's text: one space after `{` dropped, and one before `}` if it closed.
fn comment_text(mut text: String, closed: bool) -> String {
    if text.starts_with(' ') {
        text.remove(0);
    }
    if closed && text.ends_with(' ') {
        text.pop();
    }
    text
}

fn append_comment(target: &mut String, text: &str) {
    if text.is_empty() {
        return;
    }
    if !target.is_empty() {
        target.push(' ');
    }
    target.push_str(text);
}

// --- The reader -----------------------------------------------------------------------------

const NO_PREVIOUS: u32 = u32::MAX;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Skip {
    No,
    /// To the `)` closing the variation (at the top level, the first `)` too many), `depth`
    /// parentheses deep inside it.
    Variation(u32),
    ToEnd,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Phase {
    Before,
    Headers,
    /// Right after the blank line that ends the headers: a `[`-line continues them.
    AfterHeaders,
    Movetext,
}

struct Reader {
    headers_only: bool,
    root_choice: RootChoice,
    headers: Vec<(String, String)>,
    root: Option<Root>,
    /// Positions moves are parsed in: `(position, index of the position before its last
    /// move)`; `boards` holds one index per open variation.
    arena: Vec<(Position, u32)>,
    boards: Vec<u32>,
    nodes: Vec<Node>,
    /// The current node per open variation; `None` where a variation was opened from the game
    /// itself (whose parent does not exist).
    builder: Vec<Option<u32>>,
    variation_start: bool,
    pending: String,
    skip: Skip,
    errors: Vec<ReadError>,
    /// An open brace comment's text so far.
    comment: Option<String>,
}

impl Reader {
    fn new(options: &ReadOptions) -> Reader {
        Reader {
            headers_only: options.headers_only,
            root_choice: options.root,
            headers: Vec::new(),
            root: None,
            arena: Vec::new(),
            boards: Vec::new(),
            nodes: vec![Node::new(None, Move::null())],
            builder: vec![Some(0)],
            variation_start: false,
            pending: String::new(),
            skip: Skip::No,
            errors: Vec::new(),
            comment: None,
        }
    }

    fn header(&mut self, name: &str, value: &str) {
        match self.headers.iter_mut().find(|(n, _)| n == name) {
            Some(entry) => value.clone_into(&mut entry.1),
            None => self.headers.push((name.to_owned(), value.to_owned())),
        }
    }

    fn header_value(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(n, _)| n == name)
            .map(|(_, v)| v.as_str())
    }

    /// Decides the root position when the movetext begins (or the game ends without one).
    fn start_movetext(&mut self) {
        if self.root.is_some() || self.headers_only {
            return;
        }
        let root = match self.root_choice {
            RootChoice::Given(Some(position)) => Root::Position(position),
            RootChoice::Given(None) => Root::BadFen,
            RootChoice::FromHeaders => match self.header_value("FEN") {
                None => Root::Position(Position::starting()),
                Some(fen) => {
                    let mut deferred = false;
                    let parsed = Position::from_fen_with(fen, |field| {
                        let value = parse_clock_ascii(field);
                        deferred |= value == ClockValue::Invalid && !field.is_ascii();
                        value
                    });
                    match parsed {
                        _ if deferred => Root::Deferred,
                        Ok(position) => Root::Position(position),
                        Err(_) => Root::BadFen,
                    }
                }
            },
        };
        match root {
            Root::Position(position) => {
                self.arena.push((position, NO_PREVIOUS));
                self.boards.push(0);
            }
            Root::BadFen | Root::Deferred => self.skip = Skip::ToEnd,
        }
        self.root = Some(root);
    }

    fn depth(&self) -> usize {
        self.boards.len().saturating_sub(1)
    }

    fn position(&self) -> Option<&(Position, u32)> {
        self.boards
            .last()
            .and_then(|&index| self.arena.get(index as usize))
    }

    /// The current node, or `None` (recording `Unbalanced`) where the stack is empty or holds
    /// the game's missing parent.
    fn current(&mut self) -> Option<usize> {
        match self.builder.last() {
            Some(Some(node)) => Some(*node as usize),
            _ => {
                self.unbalanced();
                None
            }
        }
    }

    fn unbalanced(&mut self) {
        self.errors.push(ReadError {
            kind: ReadErrorKind::Unbalanced,
            token: String::new(),
            fen: String::new(),
        });
        self.skip = Skip::ToEnd;
    }

    fn reading(&self) -> bool {
        !self.headers_only && self.skip == Skip::No
    }

    fn on_comment(&mut self, text: String) {
        if !self.reading() {
            return;
        }
        if self.variation_start {
            append_comment(&mut self.pending, &text);
        } else if let Some(node) = self.current()
            && let Some(node) = self.nodes.get_mut(node)
        {
            append_comment(&mut node.comment, &text);
        }
    }

    fn on_nag(&mut self, nag: Nag) {
        if !self.reading() {
            return;
        }
        if let Some(node) = self.current()
            && let Some(node) = self.nodes.get_mut(node)
        {
            node.nags.push(nag);
        }
    }

    fn on_open(&mut self) {
        if self.headers_only {
            return;
        }
        match self.skip {
            Skip::No => {}
            Skip::Variation(depth) => {
                self.skip = Skip::Variation(depth.saturating_add(1));
                return;
            }
            Skip::ToEnd => return,
        }
        let Some(&(_, previous)) = self.position() else {
            return;
        };
        if previous == NO_PREVIOUS {
            return;
        }
        let Some(node) = self.current() else {
            return;
        };
        let parent = self.nodes.get(node).and_then(|n| n.parent);
        self.boards.push(previous);
        self.builder.push(parent);
        self.variation_start = true;
    }

    fn on_close(&mut self) {
        if self.headers_only {
            return;
        }
        match self.skip {
            Skip::No => {}
            Skip::Variation(0) => {
                // The skipped variation ends: the node stack goes back to the parent line,
                // the position stack stays.
                self.skip = Skip::No;
                if self.builder.pop().is_none() {
                    self.unbalanced();
                }
                return;
            }
            Skip::Variation(depth) => {
                self.skip = Skip::Variation(depth - 1);
                return;
            }
            Skip::ToEnd => return,
        }
        if self.boards.len() <= 1 {
            return;
        }
        self.boards.pop();
        if self.builder.pop().is_none() {
            self.unbalanced();
        }
    }

    fn on_result(&mut self, token: &str) {
        if !self.reading() {
            return;
        }
        if self.depth() > 0 {
            self.on_move(token);
            return;
        }
        if matches!(self.header_value("Result"), None | Some("*")) {
            self.header("Result", token);
        }
    }

    fn on_move(&mut self, token: &str) {
        if !self.reading() {
            return;
        }
        let Some(&(position, _)) = self.position() else {
            return;
        };
        match position.parse_san(token) {
            Ok(m) => {
                let Some(parent) = self.current() else {
                    return;
                };
                let index = self.nodes.len() as u32;
                let mut node = Node::new(Some(parent as u32), m);
                node.starting_comment = std::mem::take(&mut self.pending);
                self.nodes.push(node);
                if let Some(top) = self.builder.last_mut() {
                    *top = Some(index);
                }
                let previous = self.boards.last().copied().unwrap_or(NO_PREVIOUS);
                self.arena.push((position.play(m), previous));
                if let Some(top) = self.boards.last_mut() {
                    *top = (self.arena.len() - 1) as u32;
                }
                self.variation_start = false;
            }
            Err(error) => {
                self.errors.push(ReadError {
                    kind: ReadErrorKind::San(error),
                    token: token.to_owned(),
                    fen: position.fen(EnPassantMode::Legal),
                });
                self.skip = Skip::Variation(0);
            }
        }
    }

    /// Scans one movetext line (or what follows a comment that closed on it).
    fn movetext(&mut self, line: &str) {
        let mut i = 0;
        if let Some(mut text) = self.comment.take() {
            match line.find('}') {
                Some(close) => {
                    text.push_str(line.get(..close).unwrap_or_default());
                    self.on_comment(comment_text(text, true));
                    i = close + 1;
                }
                None => {
                    text.push_str(line);
                    self.comment = Some(text);
                    return;
                }
            }
        }
        let bytes = line.as_bytes();
        while let Some(rest) = bytes.get(i..).filter(|r| !r.is_empty()) {
            let Some(&c) = rest.first() else { break };
            match c {
                b'{' => {
                    let body = line.get(i + 1..).unwrap_or_default();
                    match body.find('}') {
                        Some(close) => {
                            let text = body.get(..close).unwrap_or_default().to_owned();
                            self.on_comment(comment_text(text, true));
                            i += close + 2;
                        }
                        None => {
                            self.comment = Some(body.to_owned());
                            return;
                        }
                    }
                }
                b';' => return,
                b'$' => {
                    let digits = rest
                        .get(1..)
                        .unwrap_or_default()
                        .iter()
                        .take_while(|b| b.is_ascii_digit())
                        .count();
                    if digits > 0 {
                        let text = line.get(i + 1..i + 1 + digits).unwrap_or_default();
                        self.on_nag(nag_value(text));
                    }
                    i += 1 + digits;
                }
                b'(' => {
                    self.on_open();
                    i += 1;
                }
                b')' => {
                    self.on_close();
                    i += 1;
                }
                b'!' | b'?' => {
                    let second = rest.get(1).filter(|b| matches!(b, b'!' | b'?'));
                    let nag = match (c, second) {
                        (b'!', Some(b'!')) => 3,
                        (b'?', Some(b'?')) => 4,
                        (b'!', Some(b'?')) => 5,
                        (b'?', Some(b'!')) => 6,
                        (b'!', _) => 1,
                        _ => 2,
                    };
                    self.on_nag(Nag::Small(nag));
                    i += 1 + usize::from(second.is_some());
                }
                _ => {
                    if let Some(n) = match_result(rest) {
                        self.on_result(line.get(i..i + n).unwrap_or_default());
                        i += n;
                    } else if let Some(n) = match_castling_or_null(rest)
                        .or_else(|| match_san(rest))
                        .or_else(|| match_drop(rest))
                    {
                        self.on_move(line.get(i..i + n).unwrap_or_default());
                        i += n;
                    } else {
                        i += char_len(line, i);
                    }
                }
            }
        }
    }

    fn finish(mut self, consumed: usize) -> Game {
        if let Some(text) = self.comment.take() {
            self.on_comment(comment_text(text, false));
        }
        self.start_movetext();
        Game {
            consumed,
            headers: self.headers,
            root: self.root.unwrap_or(Root::Position(Position::starting())),
            nodes: self.nodes,
            errors: self.errors,
        }
    }
}

/// Reads the game that starts at the beginning of `text` (native DESIGN §12.2): the layout,
/// tokens and recovery of the module documentation.
pub fn read_game(text: &str, options: &ReadOptions) -> ReadOutcome {
    let mut reader = Reader::new(options);
    let mut phase = Phase::Before;
    let mut pos = 0;
    if !options.keep_bom {
        pos = text.len() - text.trim_start_matches('\u{feff}').len();
    }
    while pos < text.len() {
        let rest = text.get(pos..).unwrap_or_default();
        let (line, complete) = match rest.find('\n') {
            Some(newline) => (rest.get(..=newline).unwrap_or(rest), true),
            None => (rest, false),
        };
        if !complete && !options.at_eof {
            return ReadOutcome::Incomplete;
        }
        let end = pos + line.len();
        pos = end;
        if phase == Phase::Movetext && reader.comment.is_some() {
            reader.movetext(line);
            continue;
        }
        let blank = is_blank(line);
        let skipped = line.starts_with('%') || (phase != Phase::Movetext && line.starts_with(';'));
        match phase {
            Phase::Before if blank || skipped => {}
            Phase::Before | Phase::Headers | Phase::AfterHeaders if line.starts_with('[') => {
                phase = Phase::Headers;
                if let Some((name, value)) = tag_pair(line) {
                    reader.header(name, value);
                }
            }
            Phase::Headers if blank => phase = Phase::AfterHeaders,
            Phase::Headers | Phase::AfterHeaders if skipped => {}
            Phase::AfterHeaders if blank => {
                reader.start_movetext();
                return ReadOutcome::Game(Box::new(reader.finish(end)));
            }
            Phase::Before | Phase::Headers | Phase::AfterHeaders => {
                phase = Phase::Movetext;
                reader.start_movetext();
                reader.movetext(line);
            }
            Phase::Movetext if blank => return ReadOutcome::Game(Box::new(reader.finish(end))),
            Phase::Movetext if skipped => {}
            Phase::Movetext => reader.movetext(line),
        }
    }
    if !options.at_eof {
        return ReadOutcome::Incomplete;
    }
    match phase {
        Phase::Before => ReadOutcome::End { consumed: pos },
        _ => ReadOutcome::Game(Box::new(reader.finish(pos))),
    }
}

/// Reads every game of `text` that is complete (all of them if `at_eof`): the games and the
/// bytes they took. A game the text ends in, while more may follow, is left for the next call.
pub fn read_games(text: &str, at_eof: bool) -> (Vec<Game>, usize) {
    let options = ReadOptions {
        at_eof,
        ..ReadOptions::default()
    };
    let mut games = Vec::new();
    let mut pos = 0;
    while pos < text.len() {
        let rest = text.get(pos..).unwrap_or_default();
        match read_game(rest, &options) {
            ReadOutcome::Incomplete => break,
            ReadOutcome::End { consumed } => {
                pos += consumed;
                break;
            }
            ReadOutcome::Game(game) => {
                pos += game.consumed;
                games.push(*game);
            }
        }
    }
    (games, pos)
}

/// The main line of a game read: the first child of each node from the game on, as node
/// indices.
pub fn mainline(nodes: &[Node]) -> Vec<usize> {
    let mut first_child = vec![usize::MAX; nodes.len()];
    for (index, node) in nodes.iter().enumerate().rev() {
        if let Some(parent) = node.parent
            && let Some(slot) = first_child.get_mut(parent as usize)
        {
            *slot = index;
        }
    }
    let mut line = Vec::new();
    let mut at = 0;
    while let Some(&child) = first_child.get(at).filter(|&&c| c != usize::MAX) {
        line.push(child);
        at = child;
    }
    line
}

// --- Comment commands -------------------------------------------------------------------------

/// `[%clk h:mm:ss(.f)]` in a comment, in seconds.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Clock {
    Seconds(f64),
    None,
    /// The comment is not ASCII: Python's `\d` also takes other digits, so Python decides.
    NeedsPython,
}

/// The first `[%clk\s(\d+):(\d+):(\d+(\.\d*)?)]` of an ASCII comment: hours and minutes as
/// integers, plus the seconds as a float (native DESIGN §12.5).
pub fn comment_clock(comment: &str) -> Clock {
    if !comment.is_ascii() {
        return Clock::NeedsPython;
    }
    let bytes = comment.as_bytes();
    let digits = |from: usize| {
        bytes
            .get(from..)
            .unwrap_or_default()
            .iter()
            .take_while(|b| b.is_ascii_digit())
            .count()
    };
    let mut from = 0;
    while let Some(found) = comment.get(from..).and_then(|rest| rest.find("[%clk")) {
        let start = from + found;
        from = start + 1;
        let mut at = start + 5;
        if !bytes
            .get(at)
            .is_some_and(|&b| is_python_whitespace(char::from(b)))
        {
            continue;
        }
        at += 1;
        let hours = digits(at);
        if hours == 0 || bytes.get(at + hours) != Some(&b':') {
            continue;
        }
        let h = at;
        at += hours + 1;
        let minutes = digits(at);
        if minutes == 0 || bytes.get(at + minutes) != Some(&b':') {
            continue;
        }
        let m = at;
        at += minutes + 1;
        let s = at;
        let whole = digits(at);
        if whole == 0 {
            continue;
        }
        at += whole;
        if bytes.get(at) == Some(&b'.') {
            at += 1 + digits(at + 1);
        }
        if bytes.get(at) != Some(&b']') {
            continue;
        }
        if hours > 30 || minutes > 30 {
            return Clock::NeedsPython;
        }
        let number = |from: usize, len: usize| {
            comment
                .get(from..from + len)
                .and_then(|t| t.parse::<u128>().ok())
        };
        let seconds = comment.get(s..at).and_then(|t| t.parse::<f64>().ok());
        return match (number(h, hours), number(m, minutes), seconds) {
            (Some(h), Some(m), Some(seconds)) => {
                Clock::Seconds((h * 3600 + m * 60) as f64 + seconds)
            }
            _ => Clock::NeedsPython,
        };
    }
    Clock::None
}

// --- Writing support --------------------------------------------------------------------------

/// The SAN of every move of a tree, with the fullmove number and side to move (white: true)
/// of the position before it (native DESIGN §12.6): `parents[i]` is node `i`'s parent (`None`
/// for a move from the root, else an index below `i`), `moves[i]` its move. Each move is
/// written in the position its path from `root` reaches, as the exporter needs.
pub fn tree_sans_numbered(
    root: &Position,
    parents: &[Option<u32>],
    moves: &[Move],
) -> (Vec<String>, Vec<u64>, Vec<bool>) {
    let mut positions: Vec<Position> = Vec::with_capacity(moves.len());
    let mut sans = Vec::with_capacity(moves.len());
    let mut numbers = Vec::with_capacity(moves.len());
    let mut turns = Vec::with_capacity(moves.len());
    for (&parent, &m) in parents.iter().zip(moves) {
        let before = parent
            .and_then(|p| positions.get(p as usize))
            .unwrap_or(root);
        sans.push(before.san(m));
        numbers.push(before.fullmove_number());
        turns.push(before.turn().is_white());
        let after = before.play(m);
        positions.push(after);
    }
    (sans, numbers, turns)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read(text: &str) -> Game {
        let options = ReadOptions {
            at_eof: true,
            ..ReadOptions::default()
        };
        match read_game(text, &options) {
            ReadOutcome::Game(game) => *game,
            other => panic!("no game: {other:?}"),
        }
    }

    fn ucis(game: &Game) -> Vec<String> {
        mainline(&game.nodes)
            .into_iter()
            .map(|i| game.nodes[i].mv.uci())
            .collect()
    }

    #[test]
    fn tags() {
        assert_eq!(tag_pair("[Event \"x\"]\n"), Some(("Event", "x")));
        assert_eq!(tag_pair("[A \"a\"b\"]\n"), Some(("A", "a\"b")));
        assert_eq!(tag_pair("[A \"x\"] [B \"y\"]"), Some(("A", "x\"] [B \"y")));
        assert_eq!(tag_pair("[A \"x\"]junk\n"), None);
        assert_eq!(tag_pair("[ A \"x\"]\n"), None);
        assert_eq!(tag_pair("[=A \"x\"]\n"), None);
        assert_eq!(tag_pair("[1+#=:-_ \"x\"]\n"), Some(("1+#=:-_", "x")));
        assert_eq!(tag_pair("[A \"\"]\r\n"), Some(("A", "")));
        assert_eq!(tag_pair("[A \"a\rb\"]\n"), None);
        assert_eq!(tag_pair("[A \"a\r\"]\n"), None);
        assert_eq!(tag_pair("[A \"\r\"]\n"), None);
        assert_eq!(tag_pair("[A\r\"x\"]\r\n"), Some(("A", "x")));
        assert_eq!(tag_pair("[A \"x\"] \r\n"), Some(("A", "x")));
    }

    #[test]
    fn tokens() {
        assert_eq!(match_san(b"Nf3Nc6"), Some(4));
        assert_eq!(match_san(b"e4e5e6"), Some(4));
        assert_eq!(match_san(b"1e4"), Some(3));
        assert_eq!(match_san(b"12e4"), None);
        assert_eq!(match_san(b"2e4"), Some(3));
    }

    #[test]
    fn games() {
        let game = read("[Event \"x\"]\n\n1. e4 {a} {b} e5! (1... c5 $14) 2. Nf3 1-0\n");
        assert_eq!(ucis(&game), ["e2e4", "e7e5", "g1f3"]);
        assert_eq!(game.nodes[1].comment, "a b");
        assert!(
            game.headers
                .contains(&("Result".to_owned(), "1-0".to_owned()))
        );
        let game = read("1. e4 (1. d4 Qxd2) e5 *");
        assert_eq!(ucis(&game), ["e2e4", "e7e5"]);
        assert_eq!(game.errors.len(), 2);
    }

    #[test]
    fn clocks() {
        assert_eq!(comment_clock("[%clk 1:02:03.4]"), Clock::Seconds(3723.4));
        assert_eq!(comment_clock("[%clk  0:01:00]"), Clock::None);
        assert_eq!(comment_clock("x [%clk 0:5:7] y"), Clock::Seconds(307.0));
        assert_eq!(comment_clock("é"), Clock::NeedsPython);
    }
}

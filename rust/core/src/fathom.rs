//! The crate's only `unsafe` code: the calls into the vendored Fathom (`vendor/fathom/`, MIT;
//! native DESIGN §8.8), compiled by `build.rs`. `syzygy.rs` is its only user.
//!
//! **Global state and locking.** Fathom keeps process-wide state: `tb_init(path)` indexes the
//! tables of one directory (it opens each file only to check its size) and probes map the
//! tables they need lazily into that state. Every call into Fathom therefore happens while
//! holding `STATE`, one process-wide lock (a `Prober` exists only while it is held):
//! - `tb_init` never runs while a probe is in flight, so re-indexing is safe at any time;
//! - the root probe, which Fathom documents as not thread-safe, is serialised; so is the WDL
//!   probe, which is thread-safe in Fathom: one rule, at the cost of a lock per probe;
//! - the index follows the `Directory` asking: it is rebuilt when another directory asks, or a
//!   `Directory` opened after the last rebuild (its files may have changed since: a finished
//!   download, a new folder in the settings), and freed when the last `Directory` closes.
//!
//! Freeing is `tb_init("")`, which unmaps every table but leaves Fathom's hash index pointing at
//! the freed entries (and its list of paths freed): a probe then would follow dangling
//! pointers. So nothing probes until `tb_init` with a directory has rebuilt the index (`with`
//! does that whenever it was freed), and a `Directory` without a path never probes at all.
//!
//! The bindings release the GIL before calling in here (`Python::detach`), so a thread waiting
//! for the lock never holds the GIL, and nothing under the lock takes it.
//!
//! **What Fathom may be handed** is the caller's duty, and `syzygy.rs` checks it before every
//! probe: a valid position of at most 7 pieces without castling rights (Fathom's move lists
//! are fixed-size arrays sized for that; it checks little itself), and only directories whose
//! table files the app has checked (Fathom does not bounds-check what it reads from a table,
//! so a damaged file could crash the process; SPEC §12.13).

#![allow(unsafe_code)]

use std::ffi::{CString, c_char, c_uint};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Mutex, MutexGuard, PoisonError};

/// `TB_MAX_MOVES` (`tbprobe.h`): the size of the root probe's result array.
pub(crate) const MAX_MOVES: usize = 193;

/// `TB_RESULT_FAILED`: a probe that needed a table that is missing or did not load.
pub(crate) const FAILED: u32 = 0xFFFF_FFFF;

// Fathom's own entry points (`tbprobe.h`). The header's `tb_probe_wdl` and `tb_probe_root` are
// `static inline` wrappers that refuse castling rights (and, for WDL, a non-zero halfmove clock)
// before calling these; `syzygy.rs` refuses castling rights itself and probes with a zero
// clock, as the raw values assume.
unsafe extern "C" {
    fn tb_init(path: *const c_char) -> bool;

    fn tb_probe_wdl_impl(
        white: u64,
        black: u64,
        kings: u64,
        queens: u64,
        rooks: u64,
        bishops: u64,
        knights: u64,
        pawns: u64,
        ep: c_uint,
        turn: bool,
    ) -> c_uint;

    fn tb_probe_root_impl(
        white: u64,
        black: u64,
        kings: u64,
        queens: u64,
        rooks: u64,
        bishops: u64,
        knights: u64,
        pawns: u64,
        rule50: c_uint,
        ep: c_uint,
        turn: bool,
        results: *mut c_uint,
    ) -> c_uint;
}

/// A position as Fathom takes it: the bitboards, the en passant square (0: none) and the side
/// to move (`true`: White).
#[derive(Clone, Copy, Debug)]
pub(crate) struct Pos {
    pub white: u64,
    pub black: u64,
    pub kings: u64,
    pub queens: u64,
    pub rooks: u64,
    pub bishops: u64,
    pub knights: u64,
    pub pawns: u64,
    pub ep: u32,
    pub white_to_move: bool,
}

struct State {
    /// The directory Fathom has indexed, and the first generation opened after that.
    loaded: Option<(CString, u64)>,
    /// `Directory`s not closed yet.
    open: usize,
}

static STATE: Mutex<State> = Mutex::new(State {
    loaded: None,
    open: 0,
});

/// Numbers `Directory`s in the order they were opened (changed only under `STATE`).
static GENERATION: AtomicU64 = AtomicU64::new(1);

fn lock() -> MutexGuard<'static, State> {
    // Nothing under the lock panics; if something ever did, the state is still whole.
    STATE.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Why `Directory::with` runs nothing.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Unavailable {
    Closed,
    /// No directory: Fathom holds no tables for it, and is not called.
    NoDirectory,
}

/// A directory of tables that probes may use. `path` is what Fathom gets: one directory (no
/// path separator, no NUL; `syzygy.rs` checks), or none.
pub(crate) struct Directory {
    path: Option<CString>,
    generation: u64,
    closed: AtomicBool,
}

impl Directory {
    pub(crate) fn open(path: Option<CString>) -> Directory {
        let mut state = lock();
        state.open += 1;
        let generation = GENERATION.fetch_add(1, Ordering::Relaxed);
        Directory {
            path,
            generation,
            closed: AtomicBool::new(false),
        }
    }

    /// Ends this directory's use (once; later probes get `None`). The last one to close frees
    /// Fathom's index and every table it mapped.
    pub(crate) fn close(&self) {
        if self.closed.swap(true, Ordering::AcqRel) {
            return;
        }
        let mut state = lock();
        state.open = state.open.saturating_sub(1);
        if state.open == 0 && state.loaded.is_some() {
            // SAFETY: the lock is held, so no probe is in flight; an empty path makes
            // `tb_init` unmap and free every table it holds. With `loaded` now `None`, the next
            // `with` rebuilds the index before anything probes (see the module comment).
            unsafe { tb_init(c"".as_ptr()) };
            state.loaded = None;
        }
    }

    /// Runs `f` while holding the lock, with Fathom's index on this directory (rebuilt first if
    /// needed).
    pub(crate) fn with<R>(&self, f: impl FnOnce(&Prober<'_>) -> R) -> Result<R, Unavailable> {
        let mut state = lock();
        if self.closed.load(Ordering::Acquire) {
            return Err(Unavailable::Closed);
        }
        let Some(path) = &self.path else {
            return Err(Unavailable::NoDirectory);
        };
        let current = matches!(
            &state.loaded,
            Some((loaded, first_after)) if loaded == path && self.generation < *first_after
        );
        if !current {
            // SAFETY: the lock is held, so no probe is in flight while Fathom frees the old
            // index and builds the new one; `path` is a non-empty NUL-terminated string that
            // outlives the call (Fathom copies it).
            unsafe { tb_init(path.as_ptr()) };
            state.loaded = Some((path.clone(), GENERATION.load(Ordering::Relaxed)));
        }
        Ok(f(&Prober { _state: state }))
    }
}

impl Drop for Directory {
    fn drop(&mut self) {
        self.close();
    }
}

/// Fathom's probes; one exists only while `STATE` is held and Fathom has been initialised.
pub(crate) struct Prober<'a> {
    _state: MutexGuard<'a, State>,
}

impl Prober<'_> {
    /// `tb_probe_wdl`: the WDL value plus 2 (0 loss … 4 win), or `FAILED`.
    pub(crate) fn wdl(&self, pos: &Pos) -> u32 {
        // SAFETY: the lock is held and `tb_init` has run (`Directory::with`); the caller passes
        // a valid position of at most 7 pieces without castling rights, whose tables (if
        // Fathom finds them) the app has checked. Fathom only reads its arguments.
        unsafe {
            tb_probe_wdl_impl(
                pos.white,
                pos.black,
                pos.kings,
                pos.queens,
                pos.rooks,
                pos.bishops,
                pos.knights,
                pos.pawns,
                pos.ep,
                pos.white_to_move,
            )
        }
    }

    /// `tb_probe_root` with a zero halfmove clock: the root's result (or `FAILED`, or the
    /// checkmate / stalemate codes), and in `results` one result per legal move, followed by
    /// `FAILED`.
    pub(crate) fn root(&self, pos: &Pos, results: &mut [u32; MAX_MOVES]) -> u32 {
        // SAFETY: as for `wdl`; besides, `results` holds `TB_MAX_MOVES` entries, the size
        // Fathom requires, and Fathom writes one per legal move plus a terminator, far fewer
        // for the at most 7 pieces the caller allows.
        unsafe {
            tb_probe_root_impl(
                pos.white,
                pos.black,
                pos.kings,
                pos.queens,
                pos.rooks,
                pos.bishops,
                pos.knights,
                pos.pawns,
                0,
                pos.ep,
                pos.white_to_move,
                results.as_mut_ptr(),
            )
        }
    }
}

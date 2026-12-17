//! The events member of a `.wpsave` file as Python sees it (native DESIGN §14.7, card 13b):
//! `decode_events` frames a member and returns an `EventsTable`, whose fast path reads the
//! member's lines with the GIL released, stopping at each line it leaves to Python's reader;
//! `check` runs the cross-checks and tallies once per file; `rows` gives the fast path's events
//! as tuples; `encode_events` writes a member's lines once per member. Ids cross as `UUID.int`,
//! types as their names, failed checks as `EventsError(kind, member, line, message)`.

use std::collections::HashMap;

use chesscore::wpsave::{
    self, ErrorKind, Event, EventKind, EventsError as CoreError, Member, Uci, UsageError, View,
};
use pyo3::create_exception;
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyList, PyString, PyTuple};

create_exception!(
    chess_trainer._chesscore,
    EventsError,
    PyException,
    "A rule of SPEC §16.6 that a save file's records break: `args` is `(kind, member, line, \
     message)`; kind 0 framing, 1 a size limit, 2 a record; member 0 events, 1 known sets, \
     2 tombstones, 3 endgame attempts, 4 puzzle attempts, 5 mistakes; `line` from 1; `message` \
     as `savefile.format` words it."
);

fn events_error(error: CoreError) -> PyErr {
    let kind: u8 = match error.kind {
        ErrorKind::Framing => 0,
        ErrorKind::Limit => 1,
        ErrorKind::Record => 2,
    };
    let member: u8 = match error.member {
        Member::Events => 0,
        Member::KnownSets => 1,
        Member::Tombstones => 2,
        Member::EndgameAttempts => 3,
        Member::PuzzleAttempts => 4,
        Member::Mistakes => 5,
    };
    PyErr::new::<EventsError, _>((kind, member, error.line, error.message))
}

fn usage_error(error: UsageError) -> PyErr {
    PyValueError::new_err(error.0)
}

/// The event types' names, by code (`rows` gives types as these codes' objects).
pub fn event_types() -> Vec<&'static str> {
    EventKind::ALL.iter().map(|kind| kind.name()).collect()
}

fn kind_of(name: &Bound<'_, PyAny>) -> PyResult<EventKind> {
    let name = name.cast::<PyString>()?.to_str()?;
    EventKind::from_name(name.as_bytes())
        .ok_or_else(|| PyValueError::new_err(format!("not an event type: {name}")))
}

/// The events member of one file, framed; see `chesscore::wpsave::EventsTable`. It keeps the
/// member's bytes (no copy) until every line is read.
#[pyclass(module = "chess_trainer._chesscore")]
pub struct EventsTable {
    table: wpsave::EventsTable,
    content: Option<Py<PyBytes>>,
}

/// Frames the events member `content` (SPEC §16.6 rule 3, as `_lines` checks it): its table,
/// no line read yet. `EventsError` (kind 0 or 1) for a member that breaks the rule.
#[pyfunction]
pub fn decode_events(py: Python<'_>, content: Bound<'_, PyBytes>) -> PyResult<EventsTable> {
    let bytes = content.as_bytes();
    let table = py
        .detach(|| wpsave::EventsTable::new(bytes))
        .map_err(events_error)?;
    let content = (!table.is_complete()).then(|| content.unbind());
    Ok(EventsTable { table, content })
}

#[pymethods]
impl EventsTable {
    /// The member's number of lines.
    fn __len__(&self) -> usize {
        self.table.len()
    }

    /// Reads lines with the fast path, the GIL released, up to the next one it does not take:
    /// `(line, start, end)`, its number from 1 and its bytes' range in the member, which must
    /// be given back with `add` before the next call. `None` once every line is read.
    fn next_pending(&mut self, py: Python<'_>) -> PyResult<Option<(usize, usize, usize)>> {
        let Some(content) = self.content.as_ref() else {
            return Ok(None);
        };
        let bytes = content.bind(py).as_bytes();
        let table = &mut self.table;
        let pending = py
            .detach(|| table.next_pending(bytes))
            .map_err(usage_error)?;
        if pending.is_none() {
            self.content = None;
        }
        Ok(pending.map(|p| (p.line, p.start, p.end)))
    }

    /// Gives back the pending line as Python's reader read it: its view `(ord, origin, s, set,
    /// c, i, type, sh)` (`_EventView`, ids as `UUID.int`).
    #[allow(clippy::type_complexity)]
    fn add(
        &mut self,
        view: (
            i64,
            u128,
            i64,
            u128,
            i64,
            Option<i64>,
            Bound<'_, PyAny>,
            Option<i64>,
        ),
    ) -> PyResult<()> {
        let (ord, origin, seq, set, cycle, index, kind, shown) = view;
        let view = View {
            ord,
            origin,
            seq,
            set,
            cycle,
            index,
            kind: kind_of(&kind)?,
            shown,
        };
        self.table.add(&view).map_err(usage_error)
    }

    /// The cross-checks of SPEC §16.5 and the manifest's tallies, the GIL released, once every
    /// line is read: `known_sets` as `(set, puzzle_count)` in the file's order, `tombstones`,
    /// `attempts`, `puzzle_attempts` and `mistakes` as `(ord, origin, s)`. Returns `max_seq` as
    /// `(origin, s)` and the sets as `(set, events, solved)`, each in order of first appearance;
    /// `EventsError` (kind 2) at the first failed check.
    #[allow(clippy::type_complexity)]
    fn check(
        &self,
        py: Python<'_>,
        known_sets: Vec<(u128, i64)>,
        tombstones: Vec<(i64, u128, i64)>,
        attempts: Vec<(i64, u128, i64)>,
        puzzle_attempts: Vec<(i64, u128, i64)>,
        mistakes: Vec<(i64, u128, i64)>,
    ) -> PyResult<(Vec<(u128, i64)>, Vec<(u128, i64, i64)>)> {
        let table = &self.table;
        let tallies = py
            .detach(|| {
                table.check(
                    &known_sets,
                    &tombstones,
                    &attempts,
                    &puzzle_attempts,
                    &mistakes,
                )
            })
            .map_err(usage_error)?
            .map_err(events_error)?;
        Ok((tallies.max_seq, tallies.sets))
    }

    /// The distinct ids the events name, origins and sets, as `UUID.int`.
    fn ids(&self) -> Vec<u128> {
        self.table.ids().to_vec()
    }

    /// The events the fast path read from the `start`-th to before the `stop`-th, in order (so
    /// the caller can take them in parts), each as `EventRecord`'s 14 fields: its ids and type
    /// as the objects `ids` (by `ids()`'s index) and `types` (by `EVENT_TYPES`' index) hold,
    /// `ok` as a bool, `m` as text, missing fields and `data` as `None`. The pending lines are
    /// the caller's.
    fn rows<'py>(
        &self,
        py: Python<'py>,
        ids: Vec<Bound<'py, PyAny>>,
        types: Vec<Bound<'py, PyAny>>,
        start: usize,
        stop: usize,
    ) -> PyResult<Bound<'py, PyList>> {
        if ids.len() != self.table.ids().len() || types.len() != EventKind::ALL.len() {
            return Err(PyValueError::new_err(
                "one object per id and per event type",
            ));
        }
        let object = |objects: &[Bound<'py, PyAny>], index: usize| {
            objects
                .get(index)
                .cloned()
                .ok_or_else(|| PyValueError::new_err("an index out of range"))
        };
        let none = py.None().into_bound(py);
        let mut moves: HashMap<Uci, Bound<'py, PyAny>> = HashMap::new();
        let list = PyList::empty(py);
        let events = self.table.fast_events().skip(start);
        for event in events.take(stop.saturating_sub(start)) {
            let uci = match event.uci {
                None => none.clone(),
                Some(uci) => moves
                    .entry(uci)
                    .or_insert_with(|| {
                        let text = std::str::from_utf8(uci.as_bytes()).unwrap_or_default();
                        PyString::new(py, text).into_any()
                    })
                    .clone(),
            };
            let ok = match event.ok {
                None => none.clone(),
                Some(ok) => PyBool::new(py, ok).to_owned().into_any(),
            };
            let kind = EventKind::ALL
                .iter()
                .position(|&kind| kind == event.kind)
                .unwrap_or_default();
            let fields = [
                object(&ids, event.origin as usize)?,
                event.seq.into_pyobject(py)?.into_any(),
                event.ord.into_pyobject(py)?.into_any(),
                object(&types, kind)?,
                event.ts.into_pyobject(py)?.into_any(),
                event.off.into_pyobject(py)?.into_any(),
                object(&ids, event.set as usize)?,
                event.cycle.into_pyobject(py)?.into_any(),
                event.index.into_pyobject(py)?.into_any(),
                event.shown.into_pyobject(py)?.into_any(),
                event.ply.into_pyobject(py)?.into_any(),
                uci,
                ok,
                none.clone(),
            ];
            list.append(PyTuple::new(py, fields)?)?;
        }
        Ok(list)
    }
}

/// One row of `encode_events`: an `EventRecord`'s fields but `data`, in its order, with the ids
/// as `UUID.int`. Anything but what a valid record holds is a `TypeError`, `ValueError` or
/// `OverflowError` (a caller's bug).
fn event_of(row: &Bound<'_, PyAny>) -> PyResult<Event> {
    let row = row.cast::<PyTuple>()?;
    let [
        origin,
        seq,
        ord,
        kind,
        ts,
        off,
        set,
        cycle,
        index,
        shown,
        ply,
        uci,
        ok,
    ] = row.as_slice()
    else {
        return Err(PyValueError::new_err("an event row has 13 fields"));
    };
    let uci = if uci.is_none() {
        None
    } else {
        let text = uci.cast::<PyString>()?.to_str()?;
        let parsed = Uci::parse(text.as_bytes());
        Some(parsed.ok_or_else(|| PyValueError::new_err(format!("not a UCI move: {text}")))?)
    };
    Ok(Event {
        origin: origin.extract()?,
        seq: seq.extract()?,
        ord: ord.extract()?,
        kind: kind_of(kind)?,
        ts: ts.extract()?,
        off: off.extract()?,
        set: set.extract()?,
        cycle: cycle.extract()?,
        index: index.extract()?,
        shown: shown.extract()?,
        ply: ply.extract()?,
        uci,
        ok: ok.extract()?,
    })
}

/// Lines of the events member's content (SPEC §16.4, §16.5): the canonical line of each row
/// (`event_of`) with the `d` of the rows `data` names by index (ascending) spliced in as the
/// bytes given, Python's canonical JSON of the value; `first_line` is the first row's line in
/// the member (the caller writes a member in parts, so that neither the rows nor the GIL are
/// held long). The rows are read with the GIL held, the lines written with it released.
/// `EventsError` (kind 1, member 0) for the first line above 1 MiB.
#[pyfunction]
pub fn encode_events<'py>(
    py: Python<'py>,
    rows: &Bound<'py, PyList>,
    data: Vec<(usize, Bound<'py, PyBytes>)>,
    first_line: usize,
) -> PyResult<Bound<'py, PyBytes>> {
    let events = rows
        .iter()
        .map(|row| event_of(&row))
        .collect::<PyResult<Vec<Event>>>()?;
    let data: Vec<(usize, &[u8])> = data
        .iter()
        .map(|(index, bytes)| (*index, bytes.as_bytes()))
        .collect();
    let content = py
        .detach(|| wpsave::encode_events(&events, &data, first_line))
        .map_err(|error| match error {
            Ok(error) => events_error(error),
            Err(error) => usage_error(error),
        })?;
    Ok(PyBytes::new(py, &content))
}

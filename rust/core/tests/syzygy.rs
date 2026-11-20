//! Syzygy probing through Fathom against card 02's `tests/chesscore/golden/syzygy.json`
//! (native DESIGN §5.6, §8.8): python-chess's material keys, dependencies, table names and raw
//! WDL/DTZ, and the per-move DTZ the tablebase service pins (`MoveEval.dtz`, which a root probe
//! gives directly). The probes need the local 3-4-5 tables in `data/syzygy`
//! (`scripts/fetch_tablebases.py`); without them those tests pass with a note.

use std::path::PathBuf;

use chesscore::Position;
use chesscore::syzygy::{ProbeError, Tables, dependencies, is_tablename, material_key};
use serde_json::Value;

fn repo() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..")
}

fn fixture() -> Value {
    let path = repo().join("tests/chesscore/golden/syzygy.json");
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn tables() -> Option<Tables> {
    let dir = repo().join("data/syzygy");
    let present = std::fs::read_dir(&dir).is_ok_and(|mut entries| {
        entries.any(|e| e.is_ok_and(|e| e.file_name().to_string_lossy().ends_with(".rtbz")))
    });
    if present {
        Some(Tables::open(Some(&dir)))
    } else {
        eprintln!("no Syzygy tables in {}: probes not checked", dir.display());
        None
    }
}

fn int(value: &Value) -> Option<i32> {
    value.as_i64().map(|v| i32::try_from(v).unwrap())
}

#[test]
fn keys_and_dependencies() {
    let fixture = fixture();
    for case in fixture["probes"].as_array().unwrap() {
        if !case["valid"].as_bool().unwrap() {
            continue;
        }
        let position = Position::from_fen(case["fen"].as_str().unwrap()).unwrap();
        let key = material_key(&position);
        assert_eq!(key, case["key"].as_str().unwrap());
        let expected: Vec<&str> = case["dependencies"]
            .as_array()
            .unwrap()
            .iter()
            .map(|d| d.as_str().unwrap())
            .collect();
        assert_eq!(dependencies(&[key]).unwrap(), expected);
    }
}

#[test]
fn table_names() {
    let fixture = fixture();
    for case in fixture["tablenames"].as_array().unwrap() {
        let name = case["name"].as_str().unwrap();
        assert_eq!(
            is_tablename(name, true, Some(7), true),
            case["default"].as_bool().unwrap(),
            "{name}"
        );
        assert_eq!(
            is_tablename(name, true, None, true),
            case["any_count"].as_bool().unwrap(),
            "{name}"
        );
    }
}

#[test]
fn raw_probes() {
    let Some(tables) = tables() else { return };
    let fixture = fixture();
    for case in fixture["probes"].as_array().unwrap() {
        if !case["valid"].as_bool().unwrap() {
            continue;
        }
        let fen = case["fen"].as_str().unwrap();
        let position = Position::from_fen(fen).unwrap();
        for (name, found) in [
            ("wdl", tables.probe_wdl(&position)),
            ("dtz", tables.probe_dtz(&position)),
        ] {
            match int(&case[name]) {
                Some(expected) => assert_eq!(found, Ok(expected), "{name} {fen}"),
                None => assert!(
                    matches!(found, Err(ProbeError::MissingTable { .. })),
                    "{name} {fen}: {found:?}"
                ),
            }
        }
    }
}

/// The service's `classify` dtz of every move is the root probe's, its `probe_dtz` the root's.
#[test]
fn root_probes_give_the_services_move_dtz() {
    let Some(tables) = tables() else { return };
    let fixture = fixture();
    let mut checked = 0;
    for case in fixture["service"].as_array().unwrap() {
        let Some(classified) = case["classify"].as_array() else {
            continue; // unsupported
        };
        let fen = case["fen"].as_str().unwrap();
        let position = Position::from_fen(fen).unwrap();
        if classified.is_empty() || position.is_insufficient_material() {
            continue; // the service answers these without probing
        }
        let probe = tables.probe_root(&position).unwrap();
        assert_eq!(Some(probe.dtz), int(&case["probe_dtz"]), "{fen}");
        let found: Vec<(String, i32)> = probe.moves.iter().map(|m| (m.mv.uci(), m.dtz)).collect();
        let expected: Vec<(String, i32)> = classified
            .iter()
            .map(|e| (e[0].as_str().unwrap().to_owned(), int(&e[2]).unwrap()))
            .collect();
        assert_eq!(found, expected, "{fen}");
        checked += 1;
    }
    assert!(checked > 40, "{checked}");
}

/// Closing the last `Tables` frees Fathom's index (`tb_init("")`, which leaves dangling index
/// entries behind): probes afterwards, from tables without a directory or from new tables on a
/// directory, must not reach them.
#[test]
fn probes_after_the_last_close_are_safe() {
    let Some(tables) = tables() else { return };
    let rook = Position::from_fen("8/8/8/8/8/2k5/8/K6R w - - 0 1").unwrap();
    let kings = Position::from_fen("8/8/8/8/8/2k5/8/K7 w - - 0 1").unwrap();
    assert_eq!(tables.probe_wdl(&rook), Ok(2));
    tables.close();
    let none = Tables::open(None);
    assert!(matches!(
        none.probe_wdl(&rook),
        Err(ProbeError::MissingTable { .. })
    ));
    assert!(matches!(
        none.probe_root(&rook),
        Err(ProbeError::MissingTable { .. })
    ));
    let bare = none.probe_root(&kings).unwrap();
    assert_eq!(bare.dtz, 0);
    assert_eq!(bare.moves.len(), kings.legal_moves().len());
    assert!(bare.moves.iter().all(|m| m.dtz == 0));
    none.close();
    let again = tables_again();
    assert_eq!(again.probe_wdl(&rook), Ok(2));
    assert_eq!(again.probe_dtz(&rook), tables_again().probe_dtz(&rook));
}

fn tables_again() -> Tables {
    Tables::open(Some(&repo().join("data/syzygy")))
}

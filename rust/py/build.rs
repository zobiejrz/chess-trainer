//! Embeds the build id: a hash of the Rust sources the module was built from (native DESIGN
//! §8.4). `tests/chesscore/test_native.py` computes the same hash from the checkout and fails
//! with the rebuild command when they differ, so tests never run a stale module.
//!
//! The hashed files are `Cargo.toml`, `Cargo.lock` and every `.rs`, `.c` and `.h` file under
//! `rust/`, outside `target` and hidden directories, in byte order of their `/`-separated paths
//! relative to `rust/`. Each adds its path, a NUL byte, its length as 8 bytes little-endian and
//! its bytes to a 64-bit FNV-1a hash, written as 16 lowercase hex digits. Keep the test's copy
//! of this rule in step.

use std::fs;
use std::path::{Path, PathBuf};

const FNV_OFFSET: u64 = 0xcbf2_9ce4_8422_2325;
const FNV_PRIME: u64 = 0x0000_0100_0000_01b3;

fn fnv1a(mut hash: u64, bytes: &[u8]) -> u64 {
    for &byte in bytes {
        hash ^= u64::from(byte);
        hash = hash.wrapping_mul(FNV_PRIME);
    }
    hash
}

fn hashed(name: &str) -> bool {
    name == "Cargo.toml"
        || name == "Cargo.lock"
        || [".rs", ".c", ".h"]
            .iter()
            .any(|suffix| name.ends_with(suffix))
}

fn collect(root: &Path, dir: &Path, files: &mut Vec<(String, PathBuf)>) {
    let entries = fs::read_dir(dir).expect("read a source directory");
    for entry in entries {
        let entry = entry.expect("read a source directory entry");
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().into_owned();
        let kind = entry.file_type().expect("read a file type");
        if kind.is_dir() {
            if name != "target" && !name.starts_with('.') {
                collect(root, &path, files);
            }
        } else if kind.is_file() && hashed(&name) {
            let relative = path.strip_prefix(root).expect("a path under rust/");
            let parts: Vec<String> = relative
                .components()
                .map(|part| part.as_os_str().to_string_lossy().into_owned())
                .collect();
            files.push((parts.join("/"), path));
        }
    }
}

fn main() {
    let manifest_dir = PathBuf::from(std::env::var_os("CARGO_MANIFEST_DIR").expect("set by cargo"));
    let root = manifest_dir
        .parent()
        .expect("rust/py has a parent")
        .to_path_buf();

    let mut files = Vec::new();
    collect(&root, &root, &mut files);
    files.sort();
    let mut hash = FNV_OFFSET;
    for (relative, path) in &files {
        let bytes = fs::read(path).expect("read a source file");
        hash = fnv1a(hash, relative.as_bytes());
        hash = fnv1a(hash, &[0]);
        hash = fnv1a(hash, &(bytes.len() as u64).to_le_bytes());
        hash = fnv1a(hash, &bytes);
    }
    println!("cargo::rustc-env=CHESSCORE_BUILD_ID={hash:016x}");

    // Rerun when any source changes: the top-level files and every directory but `target`
    // (cargo scans a directory recursively). A new crate also changes Cargo.toml.
    for entry in fs::read_dir(&root).expect("read rust/") {
        let entry = entry.expect("read a rust/ entry");
        let name = entry.file_name().to_string_lossy().into_owned();
        if name != "target" && !name.starts_with('.') {
            println!("cargo::rerun-if-changed={}", entry.path().display());
        }
    }
}

//! Compiles the vendored Fathom (`vendor/fathom/`, MIT; native DESIGN §8.8) into a static library
//! that `src/fathom.rs` links against. Only `src/tbprobe.c` is compiled: it includes
//! `tbchess.c` itself.
//!
//! - The include path puts `fathom/` (ours: the `stdendian.h` Fathom includes, written for this
//!   project because Fathom's own copy is not MIT) before `vendor/fathom/src` (`tbprobe.h`,
//!   which includes `<tbconfig.h>` with angle brackets).
//! - C11 for `<stdatomic.h>`: `gnu11` with gcc and clang (Fathom also uses POSIX `mmap` and
//!   `pthread`), `/std:c11 /experimental:c11atomics` with MSVC (Visual Studio 2022 17.5 or
//!   later; written but not yet built, like the macOS build: card 16).
//! - Warnings off for the vendored code only (`-w`, `/w`); our Rust keeps the crate's lints.
//! - `TB_NO_HELPER_API`: Fathom's optional attack and bit helpers are not compiled.
//! - `NDEBUG` is not defined: Fathom's `assert`s stay on, so a table that fails one stops
//!   with a message instead of reading out of bounds (the service checks every table against
//!   the manifest before Fathom opens it, SPEC §12.13, so neither should happen).

use std::path::Path;

fn main() {
    let vendor = Path::new("vendor/fathom/src");
    let ours = Path::new("fathom");
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed={}", vendor.display());
    println!("cargo:rerun-if-changed={}", ours.display());

    let mut build = cc::Build::new();
    build
        .file(vendor.join("tbprobe.c"))
        .include(ours)
        .include(vendor)
        .define("TB_NO_HELPER_API", None)
        .warnings(false);
    if build.get_compiler().is_like_msvc() {
        build
            .flag("/std:c11")
            .flag("/experimental:c11atomics")
            .flag("/w");
    } else {
        build.flag("-std=gnu11").flag("-w");
    }
    build.compile("fathom");
}

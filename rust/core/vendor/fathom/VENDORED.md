# Fathom (vendored)

Syzygy tablebase probing in C, compiled into the native module by `rust/core/build.rs` (native
DESIGN §8.8). Only `rust/core/src/fathom.rs` calls it.

- Upstream: https://github.com/jdart1/Fathom
- Commit: `c9c6fef0dddc05d2e242c183acf5833149ab676d` (2025-12-23, "Fix possible integer
  alignment issues")
- Licence: MIT (`LICENSE`); copyright Ronald de Man (2013-2018), basil00 (2015), Jon Dart
  (2016-2025). Every copied file carries the MIT notice in its header.

Copied unchanged, at their upstream paths:

| File | SHA-256 |
|---|---|
| `LICENSE` | `c8038055839bd02f995cd7d1bba19657720097f5604411a7977ebcb5b4a37759` |
| `src/tbprobe.c` | `7ed0cc80626271342bfe413d6c421756b6851f977a064461f5f555e1b598df35` |
| `src/tbchess.c` | `119f19fa8714686798ca7be011e5b234f99c93aec751e9492f2664757d6c029d` |
| `src/tbprobe.h` | `dc7808dc58c2a1af921a612f94041b917dfac94d3215a76a2b2b0c53c94ea561` |
| `src/tbconfig.h` | `69fe1821b471164bd759cf46c486d55b7fa727e348a5ee306b18d19537ac3a03` |

Not copied: `src/stdendian.h`, which is marked public domain rather than MIT (it comes from a
gist by Michael Clark); `rust/core/fathom/stdendian.h`, written for this project, takes its
place on the include path. Nor the command-line tool (`src/apps/`), `Makefile` or `README.md`.

Never edit these files: update by copying a newer upstream commit and changing this note, the
About row (`about.VENDORED`) and `THIRD_PARTY_NOTICES.md`.

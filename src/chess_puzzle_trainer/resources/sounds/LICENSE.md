# Sound effects — licence and attribution

The four Ogg Vorbis files in this folder are unmodified copies of sounds from
two audio packs by **Kenney** (www.kenney.nl), renamed for the app. The WAV
file is original to this project (see "Daily-goal chime" below). They were
downloaded on 2026-10-03; the SHA-256 of each file matches the file in the pack.

## Licence

Creative Commons Zero v1.0 Universal (`CC0-1.0`), a public-domain dedication:
https://creativecommons.org/publicdomain/zero/1.0/

The `License.txt` in each pack reads: "License: (Creative Commons Zero, CC0)
… This content is free to use in personal, educational and commercial
projects." Crediting Kenney is optional; we do so here.

## Files

| File | Original name | Pack | SHA-256 |
|---|---|---|---|
| `move.ogg` | `Audio/impactWood_light_000.ogg` | Impact Sounds 1.0 | `eb45e35b4bed784d3f120de4afec4b0d6ac09d9e143cce8cfcb7d739e1b1f3c3` |
| `capture.ogg` | `Audio/impactWood_heavy_002.ogg` | Impact Sounds 1.0 | `ce1e06f2a05f2634c645cb72f6a1623e64bc2d92be34917430a61031fb6597d4` |
| `wrong.ogg` | `Audio/error_008.ogg` | Interface Sounds 1.0 | `eba17ecb2a426bfd4a8a6acff5f8a86202b6424a77af0fd842e37809a1ab6d81` |
| `solved.ogg` | `Audio/confirmation_001.ogg` | Interface Sounds 1.0 | `063564703b6094d70718a3e787a55cc9141611e4ecd6b6637f8828f79b4a8c3a` |

## Daily-goal chime

`goal.wav` is synthesised by `scripts/build_goal_sound.py` (four sine-wave
bell notes, C6–E6–G6–C7); it contains no third-party material. Author:
chess-puzzle-trainer contributors. Licence: `CC0-1.0`. Rerunning the script
reproduces the file byte for byte.

| File | Made by | SHA-256 |
|---|---|---|
| `goal.wav` | `scripts/build_goal_sound.py` | `f664575032973f0f9e8fad3d29927dbeebb472d145eecbc22c103bb17ae6ae34` |

## Sources

- Impact Sounds 1.0 (2019-12-19): https://kenney.nl/assets/impact-sounds —
  `kenney_impact-sounds.zip`, 800,850 bytes, SHA-256
  `029d734af1582474edf3a694d1b0cebc97c1c152f2f39fa34d4c2bafc5de77f8`
- Interface Sounds 1.0 (2020-02-11): https://kenney.nl/assets/interface-sounds
  (also https://opengameart.org/content/interface-sounds) —
  `kenney_interface-sounds.zip`, 834,536 bytes, SHA-256
  `f2193d072726d6758a5f7871b2dcc54dcce0d5c35c6f0a62f92549b327c81232`

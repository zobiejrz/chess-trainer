"""Write the engine transcripts in `tests/engines/transcripts/`. See native DESIGN §5.5 H22, §13.6.

Temporary: card 11 deletes this script (the fixtures and their tests stay). Each scenario of
`tests/engines/uci_transcripts.py` runs one of the app's engine call paths through the app's own
wrappers against the logging fake engine (`tests/engines/fake_uci.py`, never a real engine) and
writes what the engine received and answered, line for line. Card 10a recorded them with
python-chess's `chess.engine` under the wrappers; the app on its own UCI client (since card 10b)
reproduces them unchanged, which `tests/engines/test_engine_transcripts.py` checks.

    .venv/bin/python scripts/generate_engine_transcripts.py [--check]
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests" / "engines"))

import uci_transcripts  # tests/engines is not a package


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="compare with the fixtures, write nothing"
    )
    args = parser.parse_args(argv)
    stale = []
    uci_transcripts.FIXTURES.mkdir(exist_ok=True)
    for name in uci_transcripts.SCENARIOS:
        with tempfile.TemporaryDirectory() as tmp:
            text = uci_transcripts.record(name, Path(tmp))
        path = uci_transcripts.fixture(name)
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                stale.append(name)
        else:
            path.write_text(text, encoding="utf-8", newline="\n")
            print(f"wrote {path}")
    if args.check:
        known = {p.stem for p in uci_transcripts.FIXTURES.glob("*.txt")}
        extra = sorted(known - set(uci_transcripts.SCENARIOS))
        for name in stale:
            print(f"out of date: {uci_transcripts.fixture(name)}", file=sys.stderr)
        for name in extra:
            print(f"no such scenario: {uci_transcripts.fixture(name)}", file=sys.stderr)
        if stale or extra:
            return 1
        print(f"{len(uci_transcripts.SCENARIOS)} engine transcripts up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())

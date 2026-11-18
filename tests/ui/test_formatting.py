"""Small display formats shared by the views (SPEC §8)."""

import pytest

from chess_trainer.ui.formatting import format_size


@pytest.mark.parametrize(
    ("size", "text"),
    [
        (0, "0 bytes"),
        (1, "1 byte"),
        (999, "999 bytes"),
        (1_000, "1 KB"),
        (1_999, "1 KB"),
        (215_400, "215 KB"),
        (999_999, "999 KB"),
        (1_000_000, "1.0 MB"),
        (1_999_999, "1.9 MB"),
        (2_400_000, "2.4 MB"),
        (12_345_678, "12.3 MB"),
    ],
)
def test_format_size_truncates_never_rounds_up(size: int, text: str) -> None:
    assert format_size(size) == text

import io

import pytest

from chess_trainer import chesscore
from chess_trainer.chesscore import pgn
from chess_trainer.setbuild.pgn import SetupMode, puzzle_from_game, read_pgn
from chess_trainer.setbuild.source import ConversionError, ImportResult, SourcePuzzle


def chapter(name: str, fen: str | None, movetext: str, **headers: str) -> str:
    """One chapter in the shape of a Lichess study export."""
    tags = {
        "Event": f"Tactics: {name}",
        "Site": "https://lichess.org/study/AbCdEfGh/IjKlMnOp",
        "Result": "*",
        "Variant": "From Position" if fen else "Standard",
        "ECO": "?",
        "Annotator": "https://lichess.org/@/someone",
        **({"FEN": fen, "SetUp": "1"} if fen else {}),
        "UTCDate": "2026.10.01",
        "UTCTime": "12:00:00",
        "StudyName": "Tactics",
        "ChapterName": name,
        **headers,
    }
    head = "\n".join(f'[{key} "{value}"]' for key, value in tags.items())
    return f"{head}\n\n{movetext}\n\n"


BACK_RANK = "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"
STUDY = "".join(
    [
        # Solver to move (Orientation = side to move): setup move is synthesised.
        chapter(
            "Back rank",
            BACK_RANK,
            "{ [%cal Gd1d8] White to play } 1. Rd8# $1 *",
            Orientation="white",
        ),
        # Opponent to move: the first move is the setup move. Black solves.
        chapter(
            "Fork",
            "r3k3/8/8/8/8/8/8/4K3 w q - 0 1",
            "1. Kd1 O-O-O+ (1... Kd7 2. Ke2) 2. Ke2 Rd2+ { comment } *",
            Orientation="black",
        ),
        # No FEN: an intro chapter, skipped.
        chapter("Intro", None, "1. e4 *", Orientation="white"),
        # Promotion with check in the solution; black to solve.
        chapter(
            "Promote",
            "8/8/8/8/k6K/8/1p6/2N5 b - - 0 1",
            "1... bxc1=N *",
            Orientation="black",
        ),
    ]
)


def _results(text: str, mode: SetupMode = SetupMode.AUTO) -> list[ImportResult]:
    return list(read_pgn(io.StringIO(text), "study.pgn", "study", mode))


def test_lichess_study_export() -> None:
    results = _results(STUDY)
    assert len(results) == 4
    back_rank, fork, intro, promote = results

    assert isinstance(back_rank, SourcePuzzle)
    assert back_rank.synthetic_setup
    assert back_rank.group == "Tactics"
    assert back_rank.ref == "study.pgn game 1 (Back rank)"
    assert back_rank.puzzle.user_side == chesscore.WHITE
    assert back_rank.puzzle.puzzle_board().fen().split()[0] == BACK_RANK.split()[0]
    assert [m.uci() for m in back_rank.puzzle.solution] == ["d1d8"]

    assert isinstance(fork, SourcePuzzle)
    assert not fork.synthetic_setup
    assert fork.puzzle.setup_move == chesscore.Move.from_uci("e1d1")
    assert [m.uci() for m in fork.puzzle.solution] == ["e8c8", "d1e2", "d8d2"]
    assert fork.puzzle.user_side == chesscore.BLACK

    assert isinstance(intro, ConversionError)
    assert "no FEN" in intro.message

    assert isinstance(promote, SourcePuzzle)
    assert promote.synthetic_setup
    assert promote.puzzle.user_side == chesscore.BLACK
    assert promote.puzzle.solution[0].promotion == chesscore.KNIGHT


def test_auto_without_orientation_uses_parity() -> None:
    pgn = (
        f'[FEN "{BACK_RANK}"]\n\n1. Rd8# *\n\n'
        '[FEN "r3k3/8/8/8/8/8/8/4K3 w q - 0 1"]\n\n1. Kd1 O-O-O+ *\n\n'
    )
    odd, even = _results(pgn)
    assert isinstance(odd, SourcePuzzle) and odd.synthetic_setup
    assert isinstance(even, SourcePuzzle) and not even.synthetic_setup
    assert odd.group == even.group == "study"  # no StudyName header


def test_explicit_modes_override_orientation() -> None:
    pgn = chapter("Quiet", "3r2k1/5ppp/8/8/8/8/5PPP/6K1 w - - 0 1", "1. Kf1 *", Orientation="black")
    (result,) = _results(pgn, SetupMode.SYNTHESIZE)
    assert isinstance(result, SourcePuzzle)
    assert result.synthetic_setup
    assert result.puzzle.user_side == chesscore.WHITE
    (result,) = _results(pgn, SetupMode.FIRST_MOVE)
    assert isinstance(result, ConversionError)
    assert "setup move and a solution" in result.message


@pytest.mark.parametrize(
    ("pgn", "message"),
    [
        (chapter("Even", BACK_RANK, "1. Rc1 h6 *", Orientation="white"), "must end"),
        (chapter("Empty", BACK_RANK, "*", Orientation="white"), "no moves"),
        (chapter("Illegal", BACK_RANK, "1. Qh5 *"), "PGN error"),
        (
            chapter("960", BACK_RANK, "1. Rd8# *", Variant="Chess960", Orientation="white"),
            "standard chess",
        ),
        (
            chapter("Atomic", BACK_RANK, "1. Rd8# *", Variant="Atomic", Orientation="white"),
            "standard chess",
        ),
        (
            chapter("Castled", "r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1", "1... O-O *"),
            "no quiet setup move",
        ),
    ],
)
def test_bad_games_are_reported(pgn: str, message: str) -> None:
    results = _results(pgn + chapter("Good", BACK_RANK, "1. Rd8# *", Orientation="white"))
    error, good = results
    assert isinstance(error, ConversionError), error
    assert message in error.message
    assert isinstance(good, SourcePuzzle)


def test_puzzle_from_game_reports_synthetic_flag() -> None:
    game = next(pgn.read_mainlines(io.StringIO(f'[FEN "{BACK_RANK}"]\n\n1. Rd8# *')), None)
    assert game is not None
    puzzle, synthetic = puzzle_from_game(game, "ref")
    assert synthetic
    assert puzzle.position.turn == chesscore.BLACK

"""The update check's core: versions, the GitHub answer, when a check is due (SPEC.md §18).
Never the network: every check gets a fake `fetch`."""

from __future__ import annotations

import json
import logging

import pytest

from chess_trainer import RELEASES_URL, __version__
from chess_trainer.settings import (
    DEVICE_LOCAL_SETTINGS,
    DIALOG_FIELDS,
    RESET_FIELDS,
    Settings,
    settings_from_json,
    settings_to_json,
    synced_settings,
)
from chess_trainer.updates import (
    CHECK_INTERVAL_MS,
    MAX_RESPONSE_BYTES,
    CheckFailure,
    FailureKind,
    Fetch,
    FetchError,
    Release,
    check_due,
    check_latest,
    is_newer,
    latest_release_api,
    parse_version,
    release_from_tag,
)

REPO = "https://github.com/someone/chess-trainer-releases"
API = "https://api.github.com/repos/someone/chess-trainer-releases/releases/latest"


def answer(**fields: object) -> bytes:
    return json.dumps({"tag_name": "v9.0.0", "draft": False, "prerelease": False} | fields).encode()


def fetch_returning(body: bytes, asked: list[str] | None = None) -> Fetch:
    def fetch(url: str) -> bytes:
        if asked is not None:
            asked.append(url)
        return body

    return fetch


def test_this_version_and_the_releases_url_are_usable() -> None:
    assert parse_version(__version__) is not None
    if RELEASES_URL:  # once set, it must name a GitHub repository
        latest_release_api(RELEASES_URL)


@pytest.mark.parametrize(
    ("text", "version"),
    [
        ("0.18.0", (0, 18, 0)),
        ("v0.18.0", (0, 18, 0)),
        ("1", (1,)),
        ("v2.0.1.7", (2, 0, 1, 7)),
        ("0.18.0-rc1", None),
        ("V1.0", None),
        ("1.2.3.4.5", None),
        ("", None),
        ("latest", None),
        ("1..2", None),
    ],
)
def test_parse_version(text: str, version: tuple[int, ...] | None) -> None:
    assert parse_version(text) == version


def test_is_newer_compares_numbers_not_text() -> None:
    assert is_newer((0, 10, 0), than="0.9.9")
    assert not is_newer((0, 18), than="0.18.0")  # the same version
    assert not is_newer((0, 17, 9), than="0.18.0")
    assert is_newer((0, 18, 0, 1), than="0.18")
    assert is_newer((0, 0, 1), than="not a version")


def test_release_from_tag_and_its_page() -> None:
    release = release_from_tag("v0.18.0")
    assert release == Release("v0.18.0", (0, 18, 0))
    assert release.version_text == "0.18.0"
    assert release.page_url(REPO + "/") == f"{REPO}/releases/tag/v0.18.0"
    assert release_from_tag("nightly") is None
    assert release_from_tag("1" * 200) is None


@pytest.mark.parametrize("url", [REPO, REPO + "/", REPO + ".git", f"  {REPO}  "])
def test_the_api_url_of_a_repository(url: str) -> None:
    assert latest_release_api(url) == API


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://github.com/someone/repo",
        "https://gitlab.com/someone/repo",
        "https://github.com/someone",
        "https://github.com/someone/repo/releases",
        "https://github.com/-someone/repo",
        "https://github.com/some one/repo",
        "https://github.com.evil.example/someone/repo",
    ],
)
def test_other_urls_are_refused(url: str) -> None:
    with pytest.raises(ValueError):
        latest_release_api(url)
    assert check_latest(url, fetch_returning(answer())) == CheckFailure(
        FailureKind.BAD_RESPONSE, f"not a GitHub repository URL: {url!r}"
    )


def test_check_due() -> None:
    assert check_due(None, 0)
    assert not check_due(1_000, 1_000)
    assert not check_due(1_000, 1_000 + CHECK_INTERVAL_MS - 1)
    assert check_due(1_000, 1_000 + CHECK_INTERVAL_MS)
    assert check_due(1_000 + CHECK_INTERVAL_MS, 1_000)  # the clock went back


def test_check_latest_reads_the_release() -> None:
    asked: list[str] = []
    assert check_latest(REPO, fetch_returning(answer(tag_name="0.20.1"), asked)) == Release(
        "0.20.1", (0, 20, 1)
    )
    assert asked == [API]


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        (b"not json", FailureKind.BAD_RESPONSE),
        (b"\xff\xfe", FailureKind.BAD_RESPONSE),
        (b"[" * 100_000, FailureKind.BAD_RESPONSE),
        (b"[]", FailureKind.BAD_RESPONSE),
        (json.dumps({"name": "no tag"}).encode(), FailureKind.BAD_RESPONSE),
        (answer(tag_name=17), FailureKind.BAD_RESPONSE),
        (answer(tag_name="nightly-2026"), FailureKind.BAD_RESPONSE),
        (answer(draft=True), FailureKind.NO_RELEASE),
        (answer(prerelease=True), FailureKind.NO_RELEASE),
        (b" " * (MAX_RESPONSE_BYTES + 1), FailureKind.BAD_RESPONSE),
    ],
)
def test_a_bad_answer_is_a_failure_never_an_exception(body: bytes, kind: FailureKind) -> None:
    result = check_latest(REPO, fetch_returning(body))
    assert isinstance(result, CheckFailure) and result.kind is kind


@pytest.mark.parametrize("kind", list(FailureKind))
def test_a_failed_request_is_a_failure(kind: FailureKind) -> None:
    def fetch(url: str) -> bytes:
        raise FetchError(kind, "detail")

    assert check_latest(REPO, fetch) == CheckFailure(kind, "detail")


def test_the_updates_settings(caplog: pytest.LogCaptureFixture) -> None:
    """`updates` (§9.1, §18): device-local; off until the user agrees; the dialog edits only
    `check`, and Reset keeps the user's answer."""
    defaults = Settings()
    assert (defaults.update_check, defaults.update_prompt_shown) == (False, False)
    assert (defaults.update_last_check_ms, defaults.update_latest_tag) == (None, None)
    chosen = Settings(
        update_check=True,
        update_prompt_shown=True,
        update_last_check_ms=1_700_000_000_000,
        update_latest_tag="v0.18.0",
    )
    document = settings_to_json(chosen)
    assert document["updates"] == {
        "check": True,
        "prompt_shown": True,
        "last_check_ms": 1_700_000_000_000,
        "latest_tag": "v0.18.0",
    }
    assert settings_from_json(document) == chosen
    assert "updates" in DEVICE_LOCAL_SETTINGS and "updates" not in synced_settings(document)
    assert "update_check" in DIALOG_FIELDS and "update_check" not in RESET_FIELDS

    with caplog.at_level(logging.WARNING):
        bad = settings_from_json(
            {
                "updates": {
                    "check": "yes",
                    "prompt_shown": 1,
                    "last_check_ms": -5,
                    "latest_tag": "nightly",
                    "later": [1],
                }
            }
        )
    assert bad == Settings()
    assert len(caplog.records) == 4
    assert settings_to_json(bad)["updates"]["later"] == [1]  # type: ignore[index]
    assert settings_from_json({"updates": "on"}) == Settings()

"""The dev-only tablebase fetch script (SPEC §12.2), without touching the network."""

import hashlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "fetch_tablebases.py"


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("fetch_tablebases", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_manifest_round_trip(script: ModuleType) -> None:
    entries = {"KRvK.rtbw": sha(b"a"), "KQvK.rtbz": sha(b"b")}
    text = script.format_manifest(entries)
    assert text.splitlines()[0].endswith("  KQvK.rtbz")  # sorted
    assert script.parse_manifest(text) == entries


@pytest.mark.parametrize("line", ["nonsense", f"{sha(b'a')}  ../evil", f"{sha(b'a')}  KvK.txt"])
def test_manifest_rejects_malformed_lines(script: ModuleType, line: str) -> None:
    with pytest.raises(script.FetchError):
        script.parse_manifest(line)


def test_expand_names(script: ModuleType) -> None:
    assert script.expand_names(["KQvK"]) == ["KQvK.rtbw", "KQvK.rtbz"]
    assert script.expand_names(["KRPvKR.rtbz"]) == ["KRPvKR.rtbz"]
    for bad in ("../KQvK", "KQvK.exe", "hello"):
        with pytest.raises(script.FetchError):
            script.expand_names([bad])


def test_urls_use_the_split_directories(script: ModuleType) -> None:
    assert script.url_for("KQvK.rtbw").endswith("/3-4-5-wdl/KQvK.rtbw")
    assert script.url_for("KQvK.rtbz").endswith("/3-4-5-dtz/KQvK.rtbz")


@pytest.fixture
def fake_download(script: ModuleType, monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    served: dict[str, bytes] = {}

    def download(name: str, dest: Path) -> None:
        (dest / name).write_bytes(served[name])

    monkeypatch.setattr(script, "download", download)
    return served


def test_first_full_fetch_creates_the_manifest(
    script: ModuleType, tmp_path: Path, fake_download: dict[str, bytes]
) -> None:
    fake_download.update({"KQvK.rtbw": b"w", "KQvK.rtbz": b"z"})
    manifest = tmp_path / "manifest.sha256"
    script.fetch(["KQvK.rtbw", "KQvK.rtbz"], tmp_path / "cache", manifest, full=True, log=False)
    assert script.parse_manifest(manifest.read_text(encoding="utf-8")) == {
        "KQvK.rtbw": sha(b"w"),
        "KQvK.rtbz": sha(b"z"),
    }


def test_a_named_fetch_does_not_write_the_manifest(
    script: ModuleType, tmp_path: Path, fake_download: dict[str, bytes]
) -> None:
    fake_download["KQvK.rtbw"] = b"w"
    manifest = tmp_path / "manifest.sha256"
    script.fetch(["KQvK.rtbw"], tmp_path / "cache", manifest, full=False, log=False)
    assert not manifest.exists()
    assert (tmp_path / "cache" / "KQvK.rtbw").read_bytes() == b"w"


def test_a_checksum_mismatch_deletes_the_file_and_fails(
    script: ModuleType, tmp_path: Path, fake_download: dict[str, bytes]
) -> None:
    manifest = tmp_path / "manifest.sha256"
    manifest.write_text(script.format_manifest({"KQvK.rtbw": sha(b"expected")}), encoding="utf-8")
    fake_download["KQvK.rtbw"] = b"corrupt"
    with pytest.raises(script.FetchError, match="mismatch"):
        script.fetch(["KQvK.rtbw"], tmp_path / "cache", manifest, full=True, log=False)
    assert not (tmp_path / "cache" / "KQvK.rtbw").exists()


def test_a_later_full_fetch_only_adds_new_entries(
    script: ModuleType, tmp_path: Path, fake_download: dict[str, bytes]
) -> None:
    manifest = tmp_path / "manifest.sha256"
    manifest.write_text(script.format_manifest({"KQvK.rtbw": sha(b"w")}), encoding="utf-8")
    fake_download.update({"KQvK.rtbw": b"w", "KRvK.rtbw": b"r"})
    script.fetch(["KQvK.rtbw", "KRvK.rtbw"], tmp_path / "cache", manifest, full=True, log=False)
    assert script.parse_manifest(manifest.read_text(encoding="utf-8")) == {
        "KQvK.rtbw": sha(b"w"),
        "KRvK.rtbw": sha(b"r"),
    }


def test_existing_files_are_not_downloaded_again(
    script: ModuleType, tmp_path: Path, fake_download: dict[str, bytes]
) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "KQvK.rtbw").write_bytes(b"w")  # nothing is "served", so a download would KeyError
    script.fetch(["KQvK.rtbw"], cache, tmp_path / "manifest.sha256", full=True, log=False)
    assert (tmp_path / "manifest.sha256").exists()

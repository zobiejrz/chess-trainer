"""The tablebase manifest and the one-time download (SPEC §12.10), against a local server."""

import hashlib
import http.server
import json
import shutil
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar

import pytest

from chess_puzzle_trainer.tablebase import (
    DownloadCancelled,
    DownloadError,
    ManifestError,
    NotEnoughSpace,
    Progress,
    TablebaseStore,
    TableFile,
    parse_manifest,
)
from chess_puzzle_trainer.tablebase import store as store_module

BLOBS = {
    "KQvK.rtbw": bytes(range(256)) * 400,  # 100 KB
    "KQvK.rtbz": b"z" * 3_000_000,  # three chunks
    "KRvK.rtbw": b"r" * 50_000,
}


def files_for(blobs: dict[str, bytes]) -> list[TableFile]:
    return [TableFile(n, len(b), hashlib.sha256(b).hexdigest()) for n, b in sorted(blobs.items())]


class Behaviour:
    """What the test server does; tests flip these."""

    ignore_range: ClassVar[bool] = False
    corrupt: ClassVar[set[str]] = set()
    truncate: ClassVar[set[str]] = set()
    status: ClassVar[dict[str, int]] = {}


class Handler(http.server.BaseHTTPRequestHandler):
    blobs: ClassVar[dict[str, bytes]] = BLOBS
    behaviour: ClassVar[type[Behaviour]] = Behaviour
    log: ClassVar[list[tuple[str, str | None]]] = []

    def do_GET(self) -> None:
        name = self.path.rsplit("/", 1)[-1]
        directory = self.path.rsplit("/", 2)[-2]
        self.log.append((self.path, self.headers.get("Range")))
        expected = {".rtbw": "3-4-5-wdl", ".rtbz": "3-4-5-dtz"}[Path(name).suffix]
        if name in self.behaviour.status:
            self.send_error(self.behaviour.status[name])
            return
        if name not in self.blobs or directory != expected:
            self.send_error(404)
            return
        data = self.blobs[name]
        if name in self.behaviour.corrupt:
            data = bytes(b ^ 1 for b in data)
        start, status = 0, 200
        range_header = self.headers.get("Range")
        if range_header and not self.behaviour.ignore_range:
            start, status = int(range_header.split("=")[1].rstrip("-")), 206
        body = data[start:]
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if name in self.behaviour.truncate:
            self.wfile.write(body[: len(body) // 2])  # then the connection closes
            return
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[str]:
    Handler.log = []
    Behaviour.ignore_range = False
    Behaviour.corrupt = set()
    Behaviour.truncate = set()
    Behaviour.status = {}
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/tables/standard"
    httpd.shutdown()
    httpd.server_close()


def make_store(tmp_path: Path, base_url: str) -> TablebaseStore:
    return TablebaseStore(tmp_path / "tablebases", files_for(BLOBS), base_url=base_url)


# --- the manifest ----------------------------------------------------------------------------


def manifest_text(**changes: object) -> str:
    entry = {"file": "KQvK.rtbw", "size": 10, "sha256": "a" * 64, **changes}
    return json.dumps({"schema_version": 1, "tables": [entry]})


def test_a_manifest_parses() -> None:
    assert parse_manifest(manifest_text()) == (TableFile("KQvK.rtbw", 10, "a" * 64),)


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "{}",
        json.dumps({"schema_version": 2, "tables": []}),
        json.dumps({"schema_version": 1, "tables": []}),
        manifest_text(file="../evil.rtbw"),
        manifest_text(file="KQvK.txt"),
        manifest_text(sha256="xyz"),
        manifest_text(size=0),
        manifest_text(size="10"),
        json.dumps({"schema_version": 1, "tables": [json.loads(manifest_text())["tables"][0]] * 2}),
    ],
)
def test_malformed_manifests_are_rejected(text: str) -> None:
    with pytest.raises(ManifestError):
        parse_manifest(text)


# --- what is on disk ---------------------------------------------------------------------------


def test_a_missing_or_short_file_makes_the_store_incomplete(tmp_path: Path, server: str) -> None:
    store = make_store(tmp_path, server)
    assert not store.is_complete()
    assert len(store.missing_files()) == 3
    assert store.total_bytes == sum(len(b) for b in BLOBS.values())
    store.directory.mkdir()
    for name, blob in BLOBS.items():
        (store.directory / name).write_bytes(blob)
    assert store.is_complete()
    (store.directory / "KRvK.rtbw").write_bytes(b"short")  # an interrupted copy
    assert [f.name for f in store.missing_files()] == ["KRvK.rtbw"]
    with pytest.raises(FileNotFoundError):
        store.open_service()


def test_urls_follow_the_lichess_layout() -> None:
    store = TablebaseStore(Path("x"), files_for(BLOBS))
    assert store.url_for("KQvK.rtbw") == (
        "https://tablebase.lichess.ovh/tables/standard/3-4-5-wdl/KQvK.rtbw"
    )
    assert store.url_for("KRPvKR.rtbz").endswith("/3-4-5-dtz/KRPvKR.rtbz")


# --- the download ------------------------------------------------------------------------------


def test_the_download_fetches_verifies_and_reports_progress(tmp_path: Path, server: str) -> None:
    store = make_store(tmp_path, server)
    seen: list[Progress] = []
    store.download(seen.append)
    assert store.is_complete()
    for name, blob in BLOBS.items():
        assert (store.directory / name).read_bytes() == blob
    assert not list(store.directory.glob("*.part"))
    assert seen[-1].done == seen[-1].total == store.total_bytes
    assert [p.done for p in seen] == sorted(p.done for p in seen)
    assert {(p.number, p.count) for p in seen} == {(1, 3), (2, 3), (3, 3)}
    assert {p.name for p in seen} == set(BLOBS)
    assert any(0 < p.done < p.total for p in seen)  # progress within a file


def test_only_missing_files_are_requested(tmp_path: Path, server: str) -> None:
    store = make_store(tmp_path, server)
    store.directory.mkdir()
    (store.directory / "KQvK.rtbw").write_bytes(BLOBS["KQvK.rtbw"])
    seen: list[Progress] = []
    store.download(seen.append)
    assert [path.rsplit("/", 1)[-1] for path, _ in Handler.log] == ["KQvK.rtbz", "KRvK.rtbw"]
    assert seen[0].done >= len(BLOBS["KQvK.rtbw"])  # present bytes count as done
    assert (seen[0].number, seen[0].count) == (1, 2)


def test_a_partial_file_is_resumed_with_a_range_request(tmp_path: Path, server: str) -> None:
    store = make_store(tmp_path, server)
    store.directory.mkdir()
    blob = BLOBS["KQvK.rtbz"]
    (store.directory / "KQvK.rtbz.part").write_bytes(blob[:1_234_567])
    store.download()
    assert (store.directory / "KQvK.rtbz").read_bytes() == blob
    assert ("/tables/standard/3-4-5-dtz/KQvK.rtbz", "bytes=1234567-") in Handler.log


def test_a_server_that_ignores_range_restarts_the_file(tmp_path: Path, server: str) -> None:
    Behaviour.ignore_range = True
    store = make_store(tmp_path, server)
    store.directory.mkdir()
    (store.directory / "KQvK.rtbz.part").write_bytes(BLOBS["KQvK.rtbz"][:500_000])
    store.download()
    assert (store.directory / "KQvK.rtbz").read_bytes() == BLOBS["KQvK.rtbz"]


def test_an_oversized_part_file_is_discarded(tmp_path: Path, server: str) -> None:
    store = make_store(tmp_path, server)
    store.directory.mkdir()
    (store.directory / "KRvK.rtbw.part").write_bytes(b"x" * 999_999)
    store.download()
    assert (store.directory / "KRvK.rtbw").read_bytes() == BLOBS["KRvK.rtbw"]


def test_a_corrupt_file_is_refused_and_never_gets_its_final_name(
    tmp_path: Path, server: str
) -> None:
    Behaviour.corrupt = {"KQvK.rtbz"}
    store = make_store(tmp_path, server)
    with pytest.raises(DownloadError, match=r"KQvK\.rtbz.*corrupt"):
        store.download()
    assert not (store.directory / "KQvK.rtbz").exists()
    assert not (store.directory / "KQvK.rtbz.part").exists()
    assert [f.name for f in store.missing_files()] == ["KQvK.rtbz", "KRvK.rtbw"]


def test_a_cut_connection_leaves_a_part_file_and_the_next_run_resumes(
    tmp_path: Path, server: str
) -> None:
    Behaviour.truncate = {"KQvK.rtbz"}
    store = make_store(tmp_path, server)
    with pytest.raises(DownloadError, match=r"KQvK\.rtbz"):
        store.download()
    part = store.directory / "KQvK.rtbz.part"
    assert 0 < part.stat().st_size < len(BLOBS["KQvK.rtbz"])
    Behaviour.truncate = set()
    store.download()
    assert store.is_complete()


@pytest.mark.parametrize("status", [404, 500])
def test_an_http_error_names_the_file_and_the_status(
    tmp_path: Path, server: str, status: int
) -> None:
    Behaviour.status = {"KRvK.rtbw": status}
    store = make_store(tmp_path, server)
    with pytest.raises(DownloadError, match=rf"KRvK\.rtbw.*{status}"):
        store.download()
    assert (store.directory / "KQvK.rtbw").is_file()  # what came before is kept


def test_an_unreachable_server_is_a_download_error(tmp_path: Path) -> None:
    store = make_store(tmp_path, "http://127.0.0.1:1/tables/standard")
    with pytest.raises(DownloadError):
        store.download()


def test_cancelling_keeps_the_partial_file_for_the_next_run(tmp_path: Path, server: str) -> None:
    store = make_store(tmp_path, server)
    cancel = threading.Event()

    def stop_in_the_big_file(progress: Progress) -> None:
        if progress.name == "KQvK.rtbz" and progress.done > progress.total // 2:
            cancel.set()

    with pytest.raises(DownloadCancelled):
        store.download(stop_in_the_big_file, cancel)
    assert (store.directory / "KQvK.rtbz.part").exists()
    assert not store.is_complete()
    store.download()  # nothing is lost
    assert store.is_complete()


def test_not_enough_free_space_is_reported_before_anything_is_fetched(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Usage:
        free = 1000

    monkeypatch.setattr(shutil, "disk_usage", lambda _path: Usage)
    store = make_store(tmp_path, server)
    with pytest.raises(NotEnoughSpace) as caught:
        store.download()
    assert caught.value.free == 1000
    assert caught.value.needed > store.total_bytes
    assert Handler.log == []


def test_a_partial_file_counts_towards_the_space_needed(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = make_store(tmp_path, server)
    store.directory.mkdir()
    (store.directory / "KQvK.rtbz.part").write_bytes(BLOBS["KQvK.rtbz"][:2_900_000])
    remaining = store.total_bytes - 2_900_000

    class Usage:
        free = remaining + store_module._SPACE_MARGIN

    monkeypatch.setattr(shutil, "disk_usage", lambda _path: Usage)
    store.download()  # exactly enough
    assert store.is_complete()


# --- the hash check of the endgame page (§12.13) -------------------------------------------


def write_blobs(directory: Path, blobs: dict[str, bytes]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, data in blobs.items():
        (directory / name).write_bytes(data)


def test_intact_tables_have_no_damaged_file(tmp_path: Path) -> None:
    write_blobs(tmp_path, BLOBS)
    store = TablebaseStore(tmp_path, files_for(BLOBS))
    reports: list[tuple[int, int]] = []
    assert store.damaged_files(lambda done, total: reports.append((done, total))) == []
    total = sum(len(b) for b in BLOBS.values())
    assert reports[-1] == (total, total)
    assert [done for done, _ in reports] == sorted(done for done, _ in reports)


def test_a_file_of_the_right_size_with_wrong_bytes_is_damaged(tmp_path: Path) -> None:
    write_blobs(tmp_path, BLOBS)
    store = TablebaseStore(tmp_path, files_for(BLOBS))
    flipped = bytearray(BLOBS["KQvK.rtbz"])
    flipped[1_500_000] ^= 1
    (tmp_path / "KQvK.rtbz").write_bytes(flipped)
    assert store.is_complete()  # the size check cannot tell
    assert [f.name for f in store.damaged_files()] == ["KQvK.rtbz"]


def test_missing_files_are_not_hashed(tmp_path: Path) -> None:
    write_blobs(tmp_path, {"KQvK.rtbw": BLOBS["KQvK.rtbw"]})
    store = TablebaseStore(tmp_path, files_for(BLOBS))
    reports: list[tuple[int, int]] = []
    assert store.damaged_files(lambda done, total: reports.append((done, total))) == []
    assert reports[-1] == (len(BLOBS["KQvK.rtbw"]),) * 2


def test_the_check_stops_when_cancelled(tmp_path: Path) -> None:
    write_blobs(tmp_path, BLOBS)
    store = TablebaseStore(tmp_path, files_for(BLOBS))
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(DownloadCancelled):
        store.damaged_files(cancel=cancel)


def test_removed_damaged_files_are_downloaded_again(tmp_path: Path, server: str) -> None:
    write_blobs(tmp_path, BLOBS)
    (tmp_path / "KRvK.rtbw").write_bytes(b"x" * len(BLOBS["KRvK.rtbw"]))
    store = TablebaseStore(tmp_path, files_for(BLOBS), base_url=server)
    damaged = store.damaged_files()
    store.remove(damaged)
    store.remove(damaged)  # already gone: no error
    assert [f.name for f in store.missing_files()] == ["KRvK.rtbw"]
    Handler.log.clear()
    store.download()
    assert [path.rsplit("/", 1)[-1] for path, _ in Handler.log] == ["KRvK.rtbw"]
    assert store.damaged_files() == []

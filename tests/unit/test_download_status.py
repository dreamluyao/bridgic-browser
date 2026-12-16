"""Download status tracking: downloading / completed / failed / canceled."""

import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bridgic.browser.session._download import DownloadedFile, DownloadManager
from bridgic.browser.session._cdp_download_renamer import CdpDownloadRenamer


class _FakeDownload:
    def __init__(self, name="report.pdf", *, fail=None, failure=None, gate=None, content=b"%PDF-1.7 data"):
        self.url = "https://example.com/" + name
        self.suggested_filename = name
        self._fail = fail
        self._failure = failure
        self._gate = gate
        self._content = content

    async def save_as(self, path):
        if self._gate is not None:
            await self._gate.wait()
        if self._fail is not None:
            raise self._fail
        Path(path).write_bytes(self._content)

    async def failure(self):
        return self._failure

    async def path(self):
        return None


async def test_completed_download_is_recorded_with_path_and_size(tmp_path):
    mgr = DownloadManager(downloads_path=tmp_path)
    await mgr._handle_download(_FakeDownload())
    [rec] = mgr.downloads
    assert rec.status == "completed"
    assert rec.path == str(tmp_path / "report.pdf")
    assert rec.file_size == len(b"%PDF-1.7 data")
    assert mgr.downloaded_files == [rec]  # same object, back-compat list


async def test_in_progress_download_is_visible_before_it_finishes(tmp_path):
    mgr = DownloadManager(downloads_path=tmp_path)
    gate = asyncio.Event()
    task = asyncio.create_task(mgr._handle_download(_FakeDownload(gate=gate)))
    await asyncio.sleep(0)
    [rec] = mgr.downloads
    assert rec.status == "downloading"
    assert rec.path == str(tmp_path / "report.pdf")
    assert mgr.downloaded_files == []
    gate.set()
    await task
    assert rec.status == "completed"


async def test_network_error_is_reported_as_failed_with_reason(tmp_path):
    mgr = DownloadManager(downloads_path=tmp_path)
    await mgr._handle_download(_FakeDownload(
        fail=RuntimeError("download failed"), failure="net::ERR_CONNECTION_RESET"))
    [rec] = mgr.downloads
    assert rec.status == "failed"
    assert rec.error == "net::ERR_CONNECTION_RESET"
    assert mgr.downloaded_files == []


async def test_canceled_download(tmp_path):
    mgr = DownloadManager(downloads_path=tmp_path)
    await mgr._handle_download(_FakeDownload(fail=RuntimeError("x"), failure="canceled"))
    assert mgr.downloads[0].status == "canceled"


async def test_handler_cancelled_on_close_marks_canceled(tmp_path):
    mgr = DownloadManager(downloads_path=tmp_path)
    gate = asyncio.Event()
    task = asyncio.create_task(mgr._handle_download(_FakeDownload(gate=gate)))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert mgr.downloads[0].status == "canceled"


def test_existing_constructor_calls_default_to_completed():
    f = DownloadedFile(url="u", path="p", file_name="n", file_size=1)
    assert f.status == "completed" and f.source == "download" and f.error is None


class TestCdpRenamerEvents:
    def test_begin_progress_completed(self, tmp_path):
        events = []
        r = CdpDownloadRenamer(tmp_path, on_event=lambda kind, guid, **i: events.append((kind, guid, i)))
        r._on_will_begin({"guid": "g1", "suggestedFilename": "a.csv", "url": "https://x/a.csv"})
        r._on_progress({"guid": "g1", "state": "inProgress", "receivedBytes": 5, "totalBytes": 10})
        (tmp_path / "g1").write_bytes(b"1234567890")
        r._on_progress({"guid": "g1", "state": "completed"})
        kinds = [e[0] for e in events]
        assert kinds == ["begin", "progress", "completed"]
        assert events[0][2]["url"] == "https://x/a.csv"
        assert events[2][2]["path"] == str(tmp_path / "a.csv") and events[2][2]["size"] == 10

    def test_canceled(self, tmp_path):
        events = []
        r = CdpDownloadRenamer(tmp_path, on_event=lambda kind, guid, **i: events.append(kind))
        r._on_will_begin({"guid": "g2", "suggestedFilename": "b.zip"})
        r._on_progress({"guid": "g2", "state": "canceled"})
        assert events == ["begin", "canceled"]

    def test_hook_errors_never_break_renaming(self, tmp_path):
        def boom(*a, **k):
            raise RuntimeError("hook failed")
        r = CdpDownloadRenamer(tmp_path, on_event=boom)
        r._on_will_begin({"guid": "g3", "suggestedFilename": "c.txt"})
        (tmp_path / "g3").write_text("x")
        r._on_progress({"guid": "g3", "state": "completed"})
        assert (tmp_path / "c.txt").exists()

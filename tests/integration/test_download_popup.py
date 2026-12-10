"""
Real-browser coverage for download-only popups.

A ``target=_blank`` link (or ``window.open``) whose navigation turns straight
into a download makes Playwright report a popup with no document (URL ``""``).
Chrome usually closes that tab itself, but not on every platform (observed
left open on Linux headless). bridgic must never make it the active page -
every page call on it would hang - and closes it after a grace period without
interrupting the download.

Run:
    uv run pytest tests/integration/test_download_popup.py -v -s
"""

from __future__ import annotations

import asyncio
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterator

import pytest

from bridgic.browser import _timeouts
from bridgic.browser.session import Browser

pytestmark = pytest.mark.integration

CHUNKS = 4  # one 1000-byte chunk per second -> a download that outlives the popup

HOME = b"""<html><body><h1>Home</h1>
<a href="/big.zip" target="_blank">Big Download</a>
<a href="/prepare.html" target="_blank">Prepare Download</a>
</body></html>"""
PREPARE = (
    b"<html><body>Preparing...<script>"
    b"setTimeout(()=>location.href='/big.zip',200)</script></body></html>"
)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence test output
        pass

    def do_GET(self):
        if self.path == "/big.zip":
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", 'attachment; filename="big.zip"')
            self.send_header("Content-Length", str(CHUNKS * 1000))
            self.end_headers()
            try:
                for _ in range(CHUNKS):
                    self.wfile.write(b"0" * 1000)
                    self.wfile.flush()
                    time.sleep(1)
            except OSError:
                pass
            return
        body = PREPARE if self.path == "/prepare.html" else HOME
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/"
    srv.shutdown()


async def _click_link(browser: Browser, name: str) -> None:
    tree = (await browser.get_snapshot()).tree
    ref = re.search(r'"%s"[^\n]*\[ref=([0-9a-f]+)\]' % re.escape(name), tree).group(1)
    await browser.click_element_by_ref(ref)


async def _wait_for_file(browser: Browser, timeout: float = CHUNKS + 10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        files = browser._download_manager.downloaded_files
        if files:
            return files[0]
        await asyncio.sleep(0.25)
    pytest.fail("download never completed")


@pytest.mark.parametrize("grace", [0.0, 2.0], ids=["bridgic-closes-first", "default-grace"])
async def test_download_only_popup_is_not_followed_and_download_completes(
    base_url, tmp_path, monkeypatch, grace
):
    monkeypatch.setattr(_timeouts, "DOWNLOAD_POPUP_CLOSE_GRACE_S", grace)
    async with Browser(headless=True, clear_user_data=True, downloads_path=tmp_path) as b:
        await b.navigate_to(base_url)
        home = b._page
        await _click_link(b, "Big Download")

        # While the download streams, the active page must stay on Home and
        # stay usable (a snapshot must not hang).
        for _ in range(3):
            await asyncio.sleep(0.5)
            assert b._page is home
            text = await asyncio.wait_for(b.get_snapshot_text(), 10)
            assert "Big Download" in text

        saved = await _wait_for_file(b)
        assert saved.file_name == "big.zip"
        assert saved.file_size == CHUNKS * 1000  # closing the popup did not truncate it
        assert b._page is home
        assert [p for p in b.get_pages() if not p.is_closed()] == [home]


async def test_popup_with_a_real_page_is_still_followed(base_url, tmp_path):
    """A "Preparing..." page that then downloads has a document: follow it as before."""
    async with Browser(headless=True, clear_user_data=True, downloads_path=tmp_path) as b:
        await b.navigate_to(base_url)
        await _click_link(b, "Prepare Download")
        for _ in range(20):
            if b._page.url.endswith("/prepare.html"):
                break
            await asyncio.sleep(0.1)
        assert b._page.url.endswith("/prepare.html")
        await _wait_for_file(b)

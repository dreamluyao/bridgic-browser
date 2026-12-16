"""
Real-browser coverage for download status tracking, `fill --slowly`, and
network capture of responses (status + bodies).

Run:
    uv run pytest tests/integration/test_downloads_and_network.py -v
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterator

import pytest

from bridgic.browser.session import Browser

pytestmark = pytest.mark.integration

CLI = shutil.which("bridgic-browser") or "bridgic-browser"
FULL = 4000

PAGE = b"""<html><head><title>Docs</title></head><body>
<a href="/ok.zip" download>OK file</a>
<a href="/broken.zip" download>Broken file</a>
<a href="/slow.zip" download>Slow file</a>
<button onclick="window.print()">Print</button>
<input id="d" aria-label="Begin Date">
<p id="keys">0</p>
<button id="api" onclick="fetch('/api/txn').then(r=>r.json()).then(j=>document.title=j.txn)">Load txn</button>
<script>
let n = 0;
document.getElementById('d').addEventListener('keydown', () => {
  document.getElementById('keys').textContent = String(++n);
});
</script></body></html>"""


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _file(self, *, chunks: int, delay: float, cut: bool = False):
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(FULL))
        self.end_headers()
        try:
            for i in range(chunks):
                if cut and i == 1:
                    self.connection.shutdown(2)  # drop the connection mid-download
                    return
                self.wfile.write(b"0" * (FULL // chunks))
                self.wfile.flush()
                time.sleep(delay)
        except OSError:
            pass

    def do_GET(self):
        if self.path == "/ok.zip":
            return self._file(chunks=1, delay=0)
        if self.path == "/broken.zip":
            return self._file(chunks=4, delay=0.2, cut=True)
        if self.path == "/slow.zip":
            return self._file(chunks=4, delay=1.0)
        if self.path == "/api/txn":
            body = json.dumps({"txn": "TXN-20261216-0042", "ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
        else:
            body = PAGE
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/"
    srv.shutdown()


async def _click(page, name):
    await page.get_by_text(name, exact=True).click()


async def _wait_status(b, name, statuses, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for d in b.downloads:
            if d.file_name.startswith(name) and d.status in statuses:
                return d
        await asyncio.sleep(0.2)
    pytest.fail(f"{name} never reached {statuses}: {[(d.file_name, d.status) for d in b.downloads]}")


async def test_sdk_download_statuses_and_print(url, tmp_path):
    async with Browser(headless=True, clear_user_data=True, downloads_path=tmp_path) as b:
        await b.navigate_to(url)
        page = b._page

        await _click(page, "OK file")
        ok = await _wait_status(b, "ok", {"completed"})
        assert ok.path == str(tmp_path / "ok.zip") and ok.file_size == FULL

        await _click(page, "Slow file")
        slow = await _wait_status(b, "slow", {"downloading"})
        assert slow.path == str(tmp_path / "slow.zip")
        assert slow not in b.downloaded_files
        await _wait_status(b, "slow", {"completed"})

        await _click(page, "Broken file")
        broken = await _wait_status(b, "broken", {"failed", "canceled"})
        assert broken.error, "a dropped connection must carry a reason"

        await page.get_by_role("button", name="Print").click()
        printed = await _wait_status(b, "print-", {"completed"})
        assert printed.source == "print" and printed.path.endswith(".pdf")

        assert {d.status for d in b.downloaded_files} == {"completed"}
        listing = await b.get_downloads()
        assert listing.splitlines()[0] == f"Downloads folder: {tmp_path}"
        assert "status=failed" in listing or "status=canceled" in listing
        assert "source=print" in listing


async def test_sdk_network_capture_includes_status_and_bodies(url):
    async with Browser(headless=True, clear_user_data=True) as b:
        await b.navigate_to(url)
        await b.start_network_capture()
        await b._page.click("#api")
        for _ in range(50):
            if await b._page.title() == "TXN-20261216-0042":
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.3)  # body capture runs in the background
        plain = json.loads(await b.get_network_requests(clear=False))
        api = next(r for r in plain if r["url"].endswith("/api/txn"))
        assert api["status"] == 200 and "response_body" not in api
        assert api["response_headers"]["content-type"] == "application/json"
        with_bodies = json.loads(await b.get_network_requests(include_bodies=True))
        api = next(r for r in with_bodies if r["url"].endswith("/api/txn"))
        assert json.loads(api["response_body"])["txn"] == "TXN-20261216-0042"
        assert api["response_body_truncated"] is False


@pytest.fixture
def env() -> Iterator[dict]:
    home = tempfile.mkdtemp(prefix="brd-dl-")
    dl = tempfile.mkdtemp(prefix="brd-dl-files-")
    e = dict(os.environ, BRIDGIC_HOME=home,
             BRIDGIC_BROWSER_JSON=json.dumps({"downloads_path": dl}))
    e["_DL"] = dl
    yield e
    subprocess.run([CLI, "close"], env=e, capture_output=True, timeout=60)
    shutil.rmtree(home, ignore_errors=True)
    shutil.rmtree(dl, ignore_errors=True)


def _cli(env: dict, *args: str) -> str:
    p = subprocess.run([CLI, *args], env=env, capture_output=True, text=True, timeout=120)
    return p.stdout + p.stderr


def _ref(snapshot: str, role: str, name: str) -> str:
    return re.search(rf'{role} "{re.escape(name)}"[^\n]*\[ref=([0-9a-f]+)\]', snapshot).group(1)


def test_cli_downloads_fill_slowly_and_network_bodies(env, url):
    _cli(env, "open", url)
    assert "No downloads yet." in _cli(env, "downloads")

    snap = _cli(env, "snapshot", "-i")
    _cli(env, "click", _ref(snap, "link", "OK file"))
    listing = ""
    for _ in range(30):
        listing = _cli(env, "downloads")
        if "status=completed" in listing:
            break
        time.sleep(0.5)
    assert f"Downloads folder: {env['_DL']}" in listing
    assert "name=ok.zip" in listing and "status=completed" in listing
    assert f"path={os.path.join(env['_DL'], 'ok.zip')}" in listing

    _cli(env, "fill", _ref(snap, "textbox", "Begin Date"), "01/15/2026", "--slowly")
    # One keydown per character (plus any from clearing the field first).
    assert int(_cli(env, "eval", "document.getElementById('keys').textContent").strip()) >= 10

    _cli(env, "network-start")
    _cli(env, "click", _ref(snap, "button", "Load txn"))
    time.sleep(1.5)
    out = _cli(env, "network", "--bodies")
    assert '"status": 200' in out and "TXN-20261216-0042" in out

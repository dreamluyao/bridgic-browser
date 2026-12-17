"""
CLI behaviour on a page whose JavaScript main thread is stuck.

Reported in the field: a date picker went into an endless loop after `fill`,
and every later command (snapshot, screenshot, info) sat out a 30-90s timeout
until the agent force-killed the daemon. bridgic now detects the stuck page,
answers PAGE_UNRESPONSIVE with recovery instructions, fails fast on later page
commands, and `close-tab` + `open` recovers in the same session.

Run:
    uv run pytest tests/integration/test_cli_frozen_page.py -v
"""

from __future__ import annotations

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

pytestmark = pytest.mark.integration

CLI = shutil.which("bridgic-browser") or "bridgic-browser"

PAGE = b"""<html><head><title>Policy Search</title></head><body>
<input id="d" aria-label="Policy Begin Date"><button>Search</button>
<script>
document.getElementById('d').addEventListener('input', e => {
  if (e.target.value.length >= 10) { while (true) {} }   // picker never finishes
});
</script></body></html>"""


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/"
    srv.shutdown()


@pytest.fixture
def env() -> Iterator[dict]:
    home = tempfile.mkdtemp(prefix="brd-frozen-")
    e = dict(os.environ, BRIDGIC_HOME=home)
    yield e
    subprocess.run([CLI, "close"], env=e, capture_output=True, timeout=60)
    shutil.rmtree(home, ignore_errors=True)


def _cli(env: dict, *args: str) -> tuple[float, str]:
    t0 = time.monotonic()
    p = subprocess.run([CLI, *args], env=env, capture_output=True, text=True, timeout=150)
    return time.monotonic() - t0, p.stdout + p.stderr


def test_stuck_page_is_reported_fast_and_recoverable(env, url):
    _cli(env, "open", url)
    _, snap = _cli(env, "snapshot", "-i")
    ref = re.search(r'textbox "Policy Begin Date"[^\n]*\[ref=([0-9a-f]+)\]', snap).group(1)

    _, out = _cli(env, "fill", ref, "01/15/2026")  # freezes the page
    assert "PAGE_UNRESPONSIVE" in out and "close-tab" in out, out

    for cmd in (["snapshot", "-i"], ["info"], ["screenshot", "x.png"]):
        secs, out = _cli(env, *cmd)
        assert "PAGE_UNRESPONSIVE" in out, (cmd, out)
        assert secs < 15, f"{cmd} took {secs:.1f}s - should fail fast once the page is known stuck"

    secs, out = _cli(env, "tabs")  # tab management is never blocked
    assert "page_id=" in out and secs < 15, out

    _cli(env, "close-tab")
    _cli(env, "open", url)
    _, snap = _cli(env, "snapshot", "-i")
    assert 'textbox "Policy Begin Date"' in snap, snap

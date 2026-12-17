"""
Real-browser checks that stealth leaves real-Chrome values alone.

demo.fingerprint.com/web-scraping (Fingerprint Pro bot detection) blocked
bridgic in both modes for two reasons, each verified against a genuine,
non-automated Chrome:

- ``--disable-features=MediaRouter`` (inherited from Playwright's default
  list) changes how the Presentation API answers. That one switch on an
  otherwise untouched Chrome was enough for a ``chromium_automation`` verdict.
- The headless init script overrode values that were already genuine:
  it deleted ``navigator.webdriver``, replaced ``window.chrome``, redefined
  ``languages`` / ``document`` focus state, and rewrote the real ANGLE WebGL
  vendor. That produced a ``browser_automation_studio`` verdict with
  tampering detected, or ``webdriver`` once the other overrides were gone.

These tests assert the invariants directly, without calling the external site.

Run:
    uv run pytest tests/integration/test_stealth_fingerprint.py -v
"""

from __future__ import annotations

import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterator

import pytest

from bridgic.browser.session import Browser

pytestmark = pytest.mark.integration

_NEEDS_DISPLAY = sys.platform.startswith("linux") and not (
    os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
)

PROBE = r"""async () => {
  const gl = document.createElement('canvas').getContext('webgl');
  const dbg = gl && gl.getExtension('WEBGL_debug_renderer_info');
  let presentation;
  try {
    await Promise.race([
      new PresentationRequest(['https://example.invalid/receiver']).start(),
      new Promise(r => setTimeout(r, 1500)),
    ]);
    presentation = 'pending';
  } catch (e) { presentation = e.message; }
  return {
    webdriver: navigator.webdriver,
    webdriverIn: 'webdriver' in navigator,
    navigatorOwn: Object.getOwnPropertyNames(navigator),
    documentOwn: Object.getOwnPropertyNames(document).filter(k => k !== 'location'),
    chromeKeys: Object.keys(window.chrome || {}),
    vendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : null,
    renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : null,
    presentation,
  };
}"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        body = b"<!doctype html><title>probe</title><p>probe</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        pass


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    # 127.0.0.1 is a secure context, which the Presentation API requires.
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


async def _probe(base_url: str, headless: bool, tmp_path) -> dict:
    async with Browser(headless=headless, user_data_dir=str(tmp_path)) as browser:
        await browser.navigate_to(base_url)
        page = await browser.get_current_page()
        return await page.evaluate(PROBE)


@pytest.mark.parametrize(
    "headless",
    [
        True,
        pytest.param(False, marks=pytest.mark.skipif(_NEEDS_DISPLAY, reason="headed needs a display")),
    ],
    ids=["headless", "headed"],
)
async def test_stealth_keeps_real_chrome_values(base_url: str, headless: bool, tmp_path) -> None:
    r = await _probe(base_url, headless, tmp_path)

    # Real Chrome: false, attribute present. Never deleted.
    assert r["webdriver"] is False
    assert r["webdriverIn"] is True

    # MediaRouter enabled: start() without a gesture stays pending instead of
    # rejecting at once with "No screens found."
    assert r["presentation"] == "pending", r["presentation"]

    # No blanket overrides of document state; navigator may only carry the
    # plugin fill (bridgic disables the PDF viewer, which empties the list).
    assert r["documentOwn"] == []
    assert set(r["navigatorOwn"]) <= {"plugins", "mimeTypes"}

    # A genuine chrome object is left as-is (no fake chrome.runtime).
    assert "runtime" not in r["chromeKeys"]

    # WebGL: a real GPU's vendor/renderer pair is never split up.
    renderer = r["renderer"] or ""
    if "SwiftShader" not in renderer and renderer.startswith("ANGLE ("):
        assert r["vendor"].startswith("Google Inc. ("), (r["vendor"], renderer)

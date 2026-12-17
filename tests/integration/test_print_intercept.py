"""
Real-browser coverage for window.print() interception.

window.print() in the top frame is turned into a PDF save. The mechanism must
not inject anything into other frames: Playwright's expose_binding installs
into every frame, and Cloudflare's challenge iframe detects it (the managed
challenge stopped clearing in headed mode until the binding was removed).

Run:
    uv run pytest tests/integration/test_print_intercept.py -v
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from bridgic.browser.session import Browser

pytestmark = pytest.mark.integration

CHILD = "<p>child frame</p>"
PAGE = (
    "<title>Invoice</title><h1>Invoice 42</h1>" + "<p>line</p>" * 120
    + f'<iframe id="f" srcdoc="{CHILD}"></iframe>'
    + "<button onclick=\"window.print(); document.title='after-print'\">Print</button>"
)


@pytest.mark.parametrize("headless", [True, False], ids=["headless", "headed"])
async def test_window_print_saves_pdf_and_leaves_frames_untouched(tmp_path, headless):
    async with Browser(headless=headless, clear_user_data=True, downloads_path=tmp_path) as b:
        await b.navigate_to("about:blank")
        page = b._page
        await page.set_content(PAGE)

        globals_probe = """() => {
          const f = document.getElementById('f').contentWindow;
          const native = fn => Function.prototype.toString.call(fn).includes('[native code]');
          return {top_binding: typeof window.__bridgicPrint__,
                  child_binding: typeof f.__bridgicPrint__,
                  child_print_native: native(f.print)};
        }"""
        probe = await page.evaluate(globals_probe)
        assert probe == {
            "top_binding": "undefined",
            "child_binding": "undefined",
            "child_print_native": True,
        }

        await page.click("button")
        files = []
        for _ in range(40):
            await asyncio.sleep(0.25)
            files = b._download_manager.downloaded_files
            if files:
                break
        assert files, "window.print() did not produce a PDF"
        pdf = files[-1]
        assert pdf.file_type == "pdf"
        assert Path(pdf.path).parent == tmp_path
        assert Path(pdf.path).read_bytes()[:5] == b"%PDF-"
        assert await page.title() == "after-print"  # page kept running

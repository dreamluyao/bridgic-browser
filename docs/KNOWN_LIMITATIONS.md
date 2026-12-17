# Known Limitations

## Chrome "Show in Folder" Does Not Work for Downloads

### Symptom

When using bridgic-browser, files download successfully with correct
filenames to the configured target path. However, clicking **"Show in Folder"**
(or "Show in Finder" on macOS) in Chrome's download panel has no effect — the
button does nothing, or shows "file deleted".

### Root Cause

This is a **Chromium bug**: when the CDP command `Browser.setDownloadBehavior`
is called with `eventsEnabled: true`, links on Chrome's download page and
download bubble become non-clickable. The bug was originally reported by a
Puppeteer user ([puppeteer #11871](https://github.com/puppeteer/puppeteer/issues/11871))
and then filed upstream on the Chromium bug tracker:
[chromium #324282051](https://issues.chromium.org/issues/324282051).

**Any tool that uses this CDP command (Puppeteer, Playwright, etc.) is affected.**

`eventsEnabled: true` is required for download tracking in every bridgic
download pipeline:

- **Non-CDP / CDP-owned**: Playwright sets it internally via
  `Browser.setDownloadBehavior(allowAndName, ..., eventsEnabled: true)` on
  bridgic's context (`crBrowser.ts`); `DownloadManager.save_as()` copies the
  GUID-named tempfile to `downloads_path` with the real filename.
- **CDP-borrowed**: bridgic sets it directly via a page-level CDP session,
  and `CdpDownloadRenamer` renames the GUID → real filename post-completion.
  See [CLAUDE.md → Downloads](../CLAUDE.md#downloads).

All three pipelines therefore trip the same Chromium bug — files end up
at the configured target with correct filenames, but Chrome's *own* "Show
in Folder" UI cannot resolve them.

### Verification

Verified with **raw Playwright** (no bridgic-browser code):

```python
context = await p.chromium.launch_persistent_context(
    user_data_dir="...",
    headless=False,
    accept_downloads=True,
    downloads_path=str(Path.home() / "Downloads"),
)
```

The same "Show in Folder" failure occurs — confirming it is a Chromium-level bug
triggered by the CDP `setDownloadBehavior` command, not a bridgic-browser issue.

### Workarounds

- **Manual navigation**: Open the downloads folder directly in your file
  manager. Files are saved with correct filenames at the target path — see
  the [download path matrix](../README.md#downloads).
- **Programmatic access (non-CDP / CDP-owned)**: Use
  `browser.download_manager.downloaded_files` to get the list of downloaded
  files with their paths.
- **Programmatic access (CDP-borrowed)**: `download_manager` is `None`; the
  renamer logs each completed download to the daemon log
  (`[CdpDownloadRenamer] <guid-prefix> → <real-name>`). For deterministic
  capture, set `downloads_path` and poll the directory after the click.

### References

- **[Chromium #324282051 — setDownloadBehavior breaks download page links and download bubble (root cause)](https://issues.chromium.org/issues/324282051)**
- [Puppeteer #11871 — Original bug report with reproduction steps](https://github.com/puppeteer/puppeteer/issues/11871)
- [Playwright #19885 — Playwright maintainer confirms setDownloadBehavior as the cause](https://github.com/microsoft/playwright/issues/19885)
- [Playwright Downloads Documentation](https://playwright.dev/python/docs/downloads)

---

## Stealth: `bot.incolumitas.com` Reports `WEBDRIVER` as FAIL

### Symptom

`bot.incolumitas.com` lists `"WEBDRIVER": "FAIL"` in both modes. Every other
test on the page passes in headless mode.

### Root Cause

Not a leak. The test fails any browser where the `webdriver` attribute
exists, and a genuine, non-automated Chrome fails it too. Verified by
launching system Chrome by hand with no automation flags and no CDP attached
until after the page had run: `navigator.webdriver === false`,
`'webdriver' in navigator === true`, and the result was `WEBDRIVER: FAIL`.

bridgic used to delete `Navigator.prototype.webdriver` to pass this test.
That is a state no real Chrome is ever in, and Fingerprint Pro classifies it
as a `webdriver` bot (`demo.fingerprint.com/web-scraping` blocked bridgic in
both modes). bridgic now leaves the attribute as real Chrome has it
(`--disable-blink-features=AutomationControlled` already makes it `false`).

### Workaround

None needed. Matching a real browser is the goal, not passing this test.

---

## Stealth: Headed Mode Reports an Empty Plugin List

### Symptom

In headed mode, `bot.sannysoft.com` flags `Plugins Length (Old)`,
`Plugins is of type PluginArray` and `HEADCHR_PLUGINS`, and
`bot.incolumitas.com` flags `pluginArray` / `pluginsLength`.

### Root Cause

bridgic writes `plugins.always_open_pdf_externally: true` to the profile so
PDF links download instead of opening the built-in viewer. Chrome then
reports `navigator.plugins.length === 0` and
`navigator.pdfViewerEnabled === false`, the same as a real user who turned
on "Download PDFs". Headed mode injects no JS patches (see the iframe-safety
rule in CLAUDE.md), so the empty list stays visible.

Headless mode fills in the standard five PDF Viewer entries when the list is
empty. That conflicts with `pdfViewerEnabled === false`. Fingerprint Pro's
tampering signal does not flag it, but a stricter detector could.

### Workaround

None in bridgic. Fingerprint Pro, browserscan and Cloudflare all pass in
headed mode with the empty list.

---

## Stealth: Fingerprint Pro Reports `Developer Tools: Yes`

### Symptom

The Smart Signals table on `demo.fingerprint.com/playground` shows
`Developer Tools: Yes` in both modes, while `Bot` and `Browser Tampering`
show `Not detected` and the web-scraping demo passes.

### Root Cause

Playwright sends `Runtime.enable` on every page. Enabling that one CDP domain
on a hand-launched Chrome is enough to set this signal. It does not affect
the bot verdict: the same hand-launched Chrome with Playwright's whole
per-page CDP init replayed (`Runtime`, `Network`, `Log`, focus emulation,
worker auto-attach) still passes the web-scraping demo.

### Workaround

None without patching Playwright's driver so it doesn't send `Runtime.enable`.

---

## Stealth: `isAutomatedWithCDPInWebWorker` Detected in Headed Mode

### Symptom

`deviceandbrowserinfo.com/are_you_a_bot` reports `isBot: true` in headed mode,
with the single triggered flag being `isAutomatedWithCDPInWebWorker` (the
main-thread `isAutomatedWithCDP` flag is clean). The same site reports
`isBot: false` in headless mode.

### Root Cause

The detector spawns a Web Worker and inside it calls `console.log(error)` with
an `Error` object that has a getter trap on `error.stack`. When a CDP session
is attached to the worker target, `Runtime.consoleAPICalled` serializes the
arguments, which triggers the `error.stack` getter — that's the bot signal.

In **headless mode** bridgic neutralizes this via the R5-lite patch
(pre-stringify any `Error` argument before it hits `console.*`). The worker
patch is delivered through `page.on('worker')` + `worker.evaluate`, which
patches *every* worker the page spawns.

In **headed mode** this patch is intentionally *disabled* — see
[CLAUDE.md → Iframe-safety rule](../CLAUDE.md#stealth) and
`_arm_worker_stealth` in `_browser.py`. Patching workers spawned by a
cross-origin Cloudflare Turnstile iframe would alter their navigator/console
behavior and trip Cloudflare's bot signal.

### Workaround

This is a deliberate trade-off, not a bug:

- **If you only need to bypass `deviceandbrowserinfo`-style worker CDP probes**
  and you are not using Cloudflare Turnstile, you can manually re-enable
  `_arm_worker_stealth` for headed mode (remove the `not self._headless` guard
  in `_browser.py`). Test against your Cloudflare site afterwards.
- **A proper fix** would be same-origin filtering in `_arm_worker_stealth`:
  only patch workers whose origin matches the top frame, skipping
  cross-origin iframe workers. This is feasible (~0.5–1 day of work) but not
  yet implemented.

### Verification

| Mode | `isBot` | Triggered flags |
|---|---|---|
| Headless | `false` | none |
| Headed | `true` | `isAutomatedWithCDPInWebWorker` only |

---

## Stealth: `Worker` Constructor Is Wrapped in Headless Mode

### Symptom

In headless mode with stealth enabled, `Worker.toString()` reports the wrapped
function rather than the native `Worker`. Code that does
`Worker.toString().includes('[native code]')` will fail unless they call
`Function.prototype.toString.call(Worker)` (which our `_mkNative` covers).

More importantly, a `blob:` or `data:` script passed to `new Worker(...)` /
`new SharedWorker(...)` is replaced by a generated blob wrapper that runs our
stealth patches first and then the original script (`importScripts` for
classic workers, ordered static `import`s for `type: "module"`). Inside such a
worker `self.location` is the wrapper's blob URL, not the one the page created.
`URL.createObjectURL` / `revokeObjectURL` are patched (disguised as native) so
a blob URL revoked right after `new Worker` still loads.

### Root Cause

By design (R3 race-proof patch). `page.on('worker') + worker.evaluate()` loses
the race against detector code that synchronously postMessages navigator props
back to the main thread. The constructor wrap is the only way to inject our
worker-stealth code *before* the worker's first instruction.

### Constraints

- Only active in **headless mode + top frame** (gated by both `self._headless`
  and `if (window === window.top)` in the wrapped section).
- Falls through transparently for non-string scriptURL or anything that throws
  during URL re-wrap.
- **Only `blob:` / `data:` scripts are wrapped** - the pattern detector
  libraries use (`URL.createObjectURL(new Blob([code]))`). Workers loaded from
  a real URL, same-origin or not, run untouched: wrapping them made their base
  URL `blob:` and broke every relative path inside them (`fetch('/api')`, XHR,
  `importScripts('x.js')`), and cross-origin ones failed CORS outright
  (reCAPTCHA v3 hung). URL-loaded dedicated workers and service workers receive
  the worker stealth body via post-start CDP injection instead, which is **not
  guaranteed to run before their first line**.
- **`navigator.serviceWorker.register` is never wrapped** - browsers reject
  `blob:` service worker scripts.

### Shared / service worker user agent

Dedicated workers inherit the page's `Emulation.setUserAgentOverride` (R1);
shared and service workers are separate targets and do not. The worker stealth
body rewrites `navigator.userAgent`, `appVersion` and `userAgentData`
(brands, `getHighEntropyValues`, `toJSON`) whenever they still say
`HeadlessChrome`. Remaining gaps:

- A **`SharedWorker` loaded from a URL** gets neither the wrapper nor a
  Playwright worker event, so it still reports `HeadlessChrome` and Chromium's
  default brands.
- The **HTTP `User-Agent` header of a shared worker's own requests** still says
  `HeadlessChrome` (not reachable from JS). Service worker requests send the
  cleaned header.
- Worker requests do not send `Sec-CH-UA` headers the way page requests do.

### Workaround

Disable stealth (`Browser(stealth=False)`) or pass an explicit `user_agent`
(disables R1 + the implicit gating side-effects but keeps other patches).

---

## `is_secret` Does Not Redact a Framework's Recorded Tool Arguments

### Symptom

A password submitted with `is_secret=True` (or CLI `--secret`) still appears
verbatim in an agent framework's step log, in its on-disk trace, and in the
prompt of the next LLM turn.

### Root Cause

`is_secret` reaches every sink bridgic-browser owns - the string the tool
returns, bridgic's own log records, and error text it raises. It cannot reach
the *arguments* record kept by whatever framework invoked the tool. A framework
such as `bridgic-amphibious` stores each tool call's raw `arguments` dict and
fans it out to its own sinks; that code is in a different package and runs
before, not through, the tool body.

### Workaround

Redact at the framework boundary, at whatever hook runs before the arguments are
recorded:

```python
from bridgic.browser import redact_tool_arguments

safe = redact_tool_arguments(tool_name, arguments)
```

It honours the flag the call actually passed (including `fill_form`'s per-field
`"is_secret": true`), leaves unmarked values readable, and is a no-op for tools
that take no secret - so it can wrap every tool call unconditionally.
`BrowserToolSpec.redact_arguments()` is the spec-bound equivalent, and
`BrowserToolSpec.secret_arguments` names the argument each tool's flag guards.

### Also Not Covered

- **Shell history** - `bridgic-browser fill @ref "password" --secret` is
  recorded verbatim by your shell.
- **Snapshots** - a page that echoes the value back (an unmasked input exposes
  its `value`) puts it in the next `get_snapshot_text()`.

### References

- [docs/BROWSER_TOOLS_GUIDE.md - Secret values](BROWSER_TOOLS_GUIDE.md#secret-values-is_secret)
- `bridgic/browser/_secrets.py`

---

## CDP-borrowed Mode: Reconnect Hangs After a Popup That Closes Itself on Load

### Symptom

With `--cdp` / `Browser(cdp=...)` attached to your own running Chrome, a later connect to the same Chrome (the next `bridgic-browser --cdp ...` session, or `Browser(cdp=...)._start()`) hangs until it times out. It follows a page having opened a popup that runs `window.close()` immediately on load.

### Root Cause

An upstream Playwright bug, present in the Playwright versions bridgic 0.1.x uses (1.64.x, also seen on 1.65) and not in 1.61: the instantly self-closing popup is never reported as a `page` and can be left in Chrome as a stuck, blank target that no longer answers CDP. `connect_over_cdp` waits for every existing target to initialise, so one stuck target blocks the whole connect ([microsoft/playwright#42882](https://github.com/microsoft/playwright/issues/42882)). Reproduced with plain Playwright, no bridgic code involved.

Launch modes (bridgic starts its own browser - the default, persistent or ephemeral profile) are not affected beyond the popup not being reported: the browser stays fully usable.

### Workaround

Close the stuck blank tab in that Chrome (it shows no URL), or restart that Chrome, then reconnect. bridgic deliberately does not close tabs it does not own in your Chrome.

### Verification

`tests/integration/test_owned_pages.py::test_self_closing_popup_link_end_to_end` runs this scenario on its own throwaway Chrome (`isolated_chrome` fixture) so the stuck target cannot hang the rest of that module.

# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Bridgic Browser** is an LLM-driven browser automation library built on Playwright with built-in stealth mode. It provides 69 browser tools organized into categories, an accessibility tree-based snapshot system, a stable element reference system (refs like "1f79fe5e", "8d4b03a9", …) designed for reliable AI agent interactions, and a `bridgic-browser` CLI tool backed by a persistent daemon.

## Commands

**Setup** (first time):
```bash
make init-dev          # Create .venv, install deps, install Playwright browsers
```

**Testing**:
```bash
make test-quick        # Run unit tests only (fast, no wheel rebuild)
make test              # Run all tests via wheel install (slower, simulates real install)
make test-integration  # Run integration tests only (requires real browser)

# Run a single test file or test:
uv run pytest tests/unit/test_snapshot_parse.py -v
uv run pytest tests/unit/test_tools.py::test_name -v
```

**Build & publish**:
```bash
make build                                    # Build only
make publish version=0.1.0 repo=testpypi      # Full release: version check → test → build → publish
./scripts/release.sh 0.1.0 pypi               # Or call release.sh directly
```

**Playwright browser binaries**:
```bash
make playwright-install
```

**Mode matrix QA** (real-browser coverage across all link modes × display modes):
```bash
bash scripts/qa/run-mode-matrix.sh                            # full V1..V7 matrix
BRIDGIC_QA_VARIANTS="V1" bash scripts/qa/run-mode-matrix.sh   # single-variant regression
```
Report: `$QA_DIR/mode-matrix/mode-matrix-report.md`. Per-variant semantics and expected N/A in `scripts/qa/mode-matrix-scenarios.md`.

## Architecture

### Package structure

```
bridgic/browser/
├── __main__.py       # Entry point: routes `daemon` subcommand vs CLI
├── _config.py        # Config file loading (shared by SDK + CLI daemon)
├── _cli_catalog.py   # CLI_COMMAND_TO_TOOL_METHOD + CLI_HELP_SECTION_SPECS (SSoT for command/category mapping)
├── _constants.py     # ToolCategory enum + path constants (BRIDGIC_BROWSER_HOME, etc.)
├── _timeouts.py      # Shared timeout budgets + env-var-overridable knobs
├── _redact.py        # Log redaction helpers
├── errors.py         # Public BridgicBrowserError hierarchy
├── session/          # Core browser session
│   ├── _browser.py        # Browser class – main entry point (all 69 tool methods live here)
│   ├── _browser_model.py  # Data models
│   ├── _snapshot.py       # SnapshotGenerator + EnhancedSnapshot + RefData
│   ├── _stealth.py        # StealthConfig + StealthArgsBuilder (50+ Chrome args)
│   ├── _download.py       # DownloadManager
│   ├── _video_recorder.py # VideoRecorder (CDP screencast → ffmpeg)
│   ├── _cdp_discovery.py  # find_cdp_url + resolve_cdp_input (port / file / scan / service modes)
│   ├── _launch.py         # launch-mode helpers (retriable_launch, etc.)
│   ├── _locator_utils.py  # _click_checkable_target and other locator helpers
│   └── _errors.py         # session-internal error types
├── tools/            # 69 automation tools (all implemented in _browser.py)
│   ├── _browser_tool_set_builder.py  # BrowserToolSetBuilder (category/name selection)
│   └── _browser_tool_spec.py         # BrowserToolSpec (wraps tool for agents)
└── cli/              # CLI tool (bridgic-browser command)
    ├── __init__.py    # Exports main()
    ├── _commands.py   # Click command definitions (69 commands, SectionedGroup)
    ├── _client.py     # Socket client: send_command(), ensure_daemon_running()
    ├── _daemon.py     # Daemon: asyncio Unix socket server + Browser instance
    └── _transport.py  # Unix-socket transport layer (used by client and daemon)
```

### Core data flow

1. **`Browser`** (`session/_browser.py`) — instantiate; browser starts lazily on first `navigate_to` / `search`, or explicitly via `async with Browser(...) as b:` (calls `_start()`). `Browser()` **automatically loads config** from `~/.bridgic/bridgic-browser/bridgic-browser.json` → `./bridgic-browser.json` → `BRIDGIC_BROWSER_JSON` env var (via `_config.py:_load_config_sources()`). Explicit constructor params override config values; `headless` and `stealth` default to `None` (resolved to `True` if no config present). Auto-selects:
   - Persistent mode (default, `clear_user_data=False`): `launch_persistent_context(user_data_dir)` — uses provided `user_data_dir`, or `~/.bridgic/bridgic-browser/user_data/` by default. Actual profile is always placed under a mode-specific subdir (`<base>/headed` or `<base>/headless`) so headed/headless Chromium can't collide on `SingletonLock`. The public `Browser.user_data_dir` property still returns the base path the user supplied.
   - Ephemeral mode (`clear_user_data=True`): `launch()` + `new_context()` — no profile, `user_data_dir` ignored

2. **`await browser.get_snapshot()`** → returns `EnhancedSnapshot`:
   - `.tree: str` — accessibility tree lines like `- button "Submit" [ref=8d4b03a9]`
   - `.refs: Dict[str, RefData]` — maps ref IDs to locator data

3. **`await browser.get_element_by_ref(ref)`** → returns a Playwright `Locator` resolved from the snapshot refs dict.

4. **Tools** are bound async methods on the `Browser` class. Pass them to an LLM agent via `BrowserToolSetBuilder`.

### Owned-page tracking

`Browser` maintains an internal `_owned_pages` set + `_focus_stack` so all public tab operations (`get_pages` / `get_tabs` / `switch_tab` / `close_tab`) only see pages bridgic created or adopted. In **CDP borrowed mode** (`connect_over_cdp` against a user's running Chrome) pre-existing user tabs stay invisible to bridgic; in **non-CDP modes** every page in the context is seeded as owned at start, so the filter degenerates to identity and behaviour matches pre-refactor semantics.

- **Adoption**: `context.on("page")` listener calls `_maybe_adopt_page` → adopts iff `await page.opener()` is already owned. Pages bridgic creates via `_new_page()` are owned unconditionally. *Whether `opener()` returns a parent depends on Chromium's navigation disposition, not on who clicked: foreground-tab navigations (programmatic click, user plain left-click, `window.open()` with user gesture) preserve `openerId`; background-tab navigations (Cmd/Ctrl+click, middle-click, Cmd+T, address bar) clear it at the browser-process level. `rel="noopener"` only suppresses JS-level `window.opener` and does NOT prevent adoption. bridgic itself can bypass adoption by holding `Meta` via `key-down` before click (CDP `Input.dispatchMouseEvent.modifiers` propagates the held key) — role-agnostic, behavior-driven. Full matrix in [`docs/INTERNALS.md#adoption-truth-table-cdp-borrowed-mode`](docs/INTERNALS.md#adoption-truth-table-cdp-borrowed-mode).*
- **Popup follow**: when `auto_follow_popups=True` (default) and the popup's opener is `self._page`, `self._page` moves to the popup (mirrors Chrome's "new tab takes foreground" UX). Disable by passing `auto_follow_popups=False` to the constructor or via the same key in the config file. **Exception — document-less popups are never followed**: when a popup's navigation turns straight into a download, Playwright reports it via its error path with a placeholder main frame (`page.url == ""`; legitimately blank popups report `"about:blank"`). Every page call on such a tab (`title`, `evaluate`, snapshot) waits forever for a JS context, so `_maybe_adopt_page` adopts it but keeps `self._page` on the opener. If the opener fired a `download` event within `DOWNLOAD_POPUP_MATCH_WINDOW_S` (Playwright attributes that event to the opener, before the popup is reported), the popup is closed after `BRIDGIC_DOWNLOAD_POPUP_CLOSE_GRACE` (default 2s) unless Chrome already closed it — Chrome does on Windows/macOS, not reliably on Linux headless. Closing doesn't interrupt the download (the download manager owns it once started). As defence in depth, `_get_page_title` bounds `page.title()` to `BRIDGIC_PAGE_TITLE_TIMEOUT` (default 5s) in every mode, falling back to the URL.
- **Close fallback**: `_close_page` resolves a successor via `_select_fallback_page` in four tiers — `closed_page.opener()` → `_focus_stack` top — `get_pages()[0]` → `None`. `closed_page.opener()` is queried *before* `page.close()` is awaited so the opener relationship is still resolvable.

See [`docs/INTERNALS.md` — Owned-page Tracking](docs/INTERNALS.md#owned-page-tracking) for the full design and tradeoffs.

### Downloads

bridgic has two independent download pipelines, picked by mode:

| Mode | Pipeline | Notes |
|---|---|---|
| non-CDP (launch / persistent_context) | Playwright's per-context `setDownloadBehavior(allowAndName, downloadPath=<artifactsDir>)` → `download` events fire → `DownloadManager.save_as()` copies to `downloads_path` with the real filename. | Files land at the real filename in `downloads_path`. If `downloads_path` is unset, DownloadManager is not attached and files are lost when Playwright deletes `artifactsDir` on close. |
| CDP-owned (bridgic creates its own context on the remote Chrome) | Same as non-CDP: Playwright's per-context `allowAndName` routes through `artifactsDir`, DownloadManager copies. | Per-context override targets bridgic's own context, doesn't touch the user. |
| **CDP-borrowed** (`Browser(cdp=...)` against a user's running Chrome) | bridgic's own override on bridgic's tab: `Browser.setDownloadBehavior(allowAndName, downloadPath=<effective>, eventsEnabled=true)` sent **via the page CDP session** (`BrowserContext.new_cdp_session(self._page)`). `CdpDownloadRenamer` subscribes to `Browser.downloadWillBegin/downloadProgress` on the same session and renames `<dir>/<guid>` → `<dir>/<real name>` on completion. | Page-session routing is the *only* form Chrome 138+ honors when the user has "Ask where to save each file" enabled — `Browser.setDownloadBehavior` over a browser-level session and `Page.setDownloadBehavior(allow, ...)` both still pop the dialog. See [empirically-tried alternatives](#empirically-tried-alternatives-for-cdp-borrowed-downloads) below. |

#### Effective download path

`Browser._effective_cdp_downloads_path(client_cwd=None)` resolves the path in CDP-borrowed mode:

1. Explicit `Browser(downloads_path=...)` constructor arg or `bridgic-browser.json` config — always wins.
2. `client_cwd` (per-command) or `self._pending_client_cwd` (set by the daemon before `_start()`). The CLI client puts `os.getcwd()` in every socket request; the daemon sets the hint pre-dispatch so the first lazy-start L1 sees it too. Gives `bridgic-browser` `curl -O`-style ergonomics — files land where the user ran the command.
3. `~/Downloads` fallback.

In non-CDP / CDP-owned modes the path is `self._downloads_path` only (CWD plumbing doesn't apply because DownloadManager is the pipeline). The CLI daemon **skips** its auto-default `downloads_path=~/Downloads` when `BRIDGIC_CDP` is set — otherwise that default would be indistinguishable from a user-explicit value and silently win over the CWD priority above.

#### CDP-borrowed flow detail

**L1 (post-connect, `_set_cdp_download_behavior` with `session=<page CDP session>`)**: after creating bridgic's tab, send `Browser.setDownloadBehavior(allowAndName, downloadPath=<effective>, eventsEnabled=true)` via `self._cdp_download_session = await self._context.new_cdp_session(self._page)`. Same session attaches `CdpDownloadRenamer`. Only runs in CDP-borrowed mode (`not self._cdp_context_owned`).

**Per-command `cwd-update` (`update_cdp_downloads_path`)**: re-sends the same command (still via the page session) when the daemon's `client_cwd` resolves to a different effective path than `self._current_cdp_download_path`. Short-circuits when path is unchanged or in non-borrowed modes. The renamer's default target is updated for *future* downloads — in-flight downloads keep the dir captured at their `downloadWillBegin` time.

**L2 rescue (pre-close, `_rescue_cdp_orphan_downloads`)**: scans every `playwright-artifacts-*` under the OS tempdir and moves orphan files to `~/Downloads/bridgic-rescue-<name>` before `browser.close()` triggers Playwright's `removeFolders([artifactsDir])`. The defense covers downloads from the user's other tabs that Playwright captured into its tempdir (per-context override on the borrowed default context still routes there); skips trace/video/HAR artifacts and files DownloadManager already saved. Mostly a no-op now that bridgic's own tab uses page-session routing, but kept as defense in depth.

**L3 (pre-close)**: send `Browser.setDownloadBehavior(behavior="default")` over the page session, then detach renamer + session. Chrome reverts to its native prefs for any post-disconnect downloads on the user's tabs.

#### Download status (`browser.downloads` / CLI `downloads`)

Every download is recorded as a `DownloadedFile` **when it starts** and updated in place: `status` = `downloading` → `completed` | `failed` (`error` holds e.g. `net::ERR_CONNECTION_RESET`) | `canceled`; `path` is the final local path from the start. Sources: `DownloadManager._handle_download` (non-CDP / CDP-owned, its own `downloads` list), the `CdpDownloadRenamer(on_event=...)` hook → `Browser._on_cdp_download_event` (CDP-borrowed, where Playwright's download events never fire), and `_save_print_pdf` (`source="print"`, also without `downloads_path`). `Browser.downloads` merges them by `started_at`; `Browser.downloaded_files` = the completed ones (long-standing "finished files" contract kept; `DownloadManager.downloaded_files` still lists only its completed downloads plus print PDFs). `get_downloads()` / CLI `downloads` print the downloads folder first, then one `status=...; name=...; size=...; path=...; url=...` line each — so agents never have to search the file system.

#### Filename preservation (CdpDownloadRenamer)

`allowAndName` writes files as `<downloadPath>/<guid>` (e.g. `08d0c134-9231-478e-aca1-08b3e0ec1798`). `_cdp_download_renamer.py:CdpDownloadRenamer`:

1. On `Browser.downloadWillBegin`, records `{guid → (sanitized suggestedFilename, target_dir)}` — target dir snapshotted so a concurrent CWD swap doesn't retarget files mid-flight.
2. On `Browser.downloadProgress.state="completed"`, renames `<target_dir>/<guid>` → `<target_dir>/<real name>`. Conflicts resolve to `name (1).ext`, `name (2).ext` (Chrome's scheme).
3. On `state="canceled"`, removes the GUID stub.

`sanitize_filename()` strips path separators, Windows-forbidden chars (`< > : " | ? *`), control bytes, and truncates to 255 bytes while preserving the extension. Empty result → `"download"`.

#### Empirically-tried alternatives for CDP-borrowed downloads

Verified against Chrome 138, macOS, with "Ask where to save each file" preference **on** (the default in many regions):

| Attempt | Result | Verdict |
|---|---|---|
| `Page.setDownloadBehavior(allow, downloadPath=...)` | Dialog still pops. | ❌ |
| `Browser.setDownloadBehavior(allow, downloadPath=...)` via browser CDP session | Dialog still pops; CDP accepts but Chrome honors user pref. | ❌ |
| `Browser.setDownloadBehavior(allowAndName, downloadPath=...)` via browser CDP session | Dialog still pops. | ❌ |
| `Browser.setDownloadBehavior(allowAndName, downloadPath=..., browserContextId=<defaultBrowserContextId from Target.getBrowserContexts>)` | Chrome rejects: `Failed to find browser context for id <X>`. (Playwright's own call uses `browserContextId=undefined` — see `crBrowser.js:89 new CRBrowserContext(browser, void 0, ...)`.) | ❌ |
| `Browser.setDownloadBehavior(allowAndName, downloadPath=..., eventsEnabled=true)` via **page** CDP session (`ctx.new_cdp_session(page)`) | Silent download, real filename via post-completion rename, `downloadWillBegin/Progress` events fire on the same session. | ✅ chosen |

agent-browser's `Some(session_id)` argument is the same trick — page-level CDP routing.

#### Caveats

- **bridgic's tab gets the override; user's tabs keep their normal Chrome UX** (intentional — the page-session scope is bridgic's tab only). User-initiated downloads in their other tabs still go to their Chrome's configured directory and obey their "Ask where to save" pref. This is by design and matches the "I gave you full control of *my agent's* tab via `--cdp`" semantics — user's private workspace is untouched.
- **DownloadManager is not attached in CDP-borrowed mode.** Chrome writes directly to the final path; Playwright's per-context `download` event doesn't fire when the file is routed away from `artifactsDir`. `wait_for_download()` is correspondingly **unsupported in CDP-borrowed mode** — use CDP-owned or non-CDP for that, or poll `browser.downloads` (fed by the renamer hook in this mode).
- **The renamer is best-effort.** If a CDP event is missed or the OS rename fails (cross-FS, permission, etc.) the file stays at its GUID path with a warning logged. It never deletes content.
- **`last_close_artifacts()`** exposes a `rescued_downloads` list when L2 actually moved anything.
- **"Show in Folder"** in Chrome's download bubble is broken whenever `setDownloadBehavior(allowAndName, eventsEnabled=true)` is active. This is a Chromium bug (`#324282051`) affecting all CDP-using tools. See [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md).

#### PDF viewer and print interception

**PDF viewer disabled (always-on):** `Browser._ensure_pdf_download_preference(user_data_dir)` writes `plugins.always_open_pdf_externally: true` to `<user_data_dir>/Default/Preferences` before `launch_persistent_context`. Clicking any PDF link now triggers a download through the normal pipeline rather than opening the built-in viewer. `--disable-features=ChromePDF` is also added to the disabled-features lists but has no practical effect in Chromium 87+ (the viewer is compiled-in). The Preferences write is the authoritative mechanism.

**Print interception (always-on):** `Browser._setup_print_intercept(context)` is called for all launch modes in `_start()`. It adds an init script that replaces `window.print` with `console.debug(<per-session token>)`, gated to `window === window.top`, and a `context.on("console")` listener that calls `_save_print_pdf(msg.page)` on that token. **Never use `expose_binding` for this** (or anything else always-on): Playwright installs bindings into every frame, Cloudflare's challenge iframe detects it, and the managed challenge stops clearing in headed mode (0.1.0–0.1.1 regression; see `docs/INTERNALS.md#windowprint-interception`). `_save_print_pdf` calls `page.pdf()` and appends a `DownloadedFile(file_type="pdf")` to `_download_manager._downloaded_files`. Save path: `self._downloads_path / "print-<timestamp>.pdf"` if set, else `tempfile.mkstemp`. Works in both headless (where `window.print()` is otherwise a silent no-op) and headed (where it would open a blocking native dialog).

### Tool selection

`BrowserToolSetBuilder` selects tools by category or name (combinable):

```python
builder = BrowserToolSetBuilder.for_categories(browser, "navigation", "element_interaction")
tools = builder.build()["tool_specs"]
```

Also available: `for_tool_names(browser, "click_element_by_ref", ...)` and combining multiple builders. See `docs/BROWSER_TOOLS_GUIDE.md` for full examples.

### Secret values (`is_secret`)

`is_secret=True` (CLI `--secret`) marks a submitted value as a credential on `input_text_by_ref`, `type_text`, and `fill_form` - the latter also accepts `"is_secret": true` on an individual field, which is the right choice on a mixed form. It covers exactly the sinks bridgic owns:

- the string the tool returns (generic confirmation instead of the value; `type_text` also drops the char count, which leaks the password length),
- bridgic's own log records,
- error text bridgic raises or logs - Playwright exceptions can echo back the value they were handed, so `_secrets.scrub_secrets()` substring-replaces it out,
- the accessibility snapshot tree - see "Secret masking in the snapshot" below.

**Secret masking in the snapshot** (two independent layers, `bridgic/browser/session/_snapshot.py` + `_browser.py`):

- **Layer 1 (unconditional):** every `input[type="password"]` value is masked in `get_snapshot()`/`get_snapshot_text()` output regardless of `is_secret` - even a value that arrived via browser autofill or page JS, not just bridgic's own fill tools. `SnapshotGenerator._detect_password_refs` cross-references each `textbox`-role ref's live DOM element via the same `aria-ref=` locator engine `get_element_by_ref`'s fast path uses (the accessibility tree itself carries no `type=password` marker - every text-like input maps to role `"textbox"`). Each check is bounded by `BRIDGIC_PASSWORD_CHECK_TIMEOUT_MS` (default 1000): a textbox removed between the aria snapshot and the check (e.g. a dialog still closing after Escape) would otherwise make the locator auto-wait Playwright's 30 s default on every such snapshot. A timed-out ref is logged at WARNING and left unmasked by this layer.
- **Layer 2 (`is_secret`-gated):** a ref filled via `input_text_by_ref`/`fill_form` with `is_secret=True` stays masked too, for fields Layer 1 doesn't cover (e.g. an API-key input typed as `type="text"`). Tracked in `Browser._secret_marked_refs`, last-fill-wins (refilling without `is_secret` un-masks it). Cleared both proactively (`_invalidate_page_state`, before bridgic's own navigation-causing tool methods) and reactively (`_arm_secret_ref_invalidation`'s `framenavigated` listener, for a navigation none of those methods initiated - e.g. a link click or the page's own redirect). Refs are content-addressed hashes, so a stale entry can only false-positive-mask an unrelated element after navigation - never miss masking a real secret.
- Both layers share `mask_ref_values_in_tree` / `find_value_child_refs`: a filled `<input>`/`<textarea>`'s value renders in one of two shapes depending on whether Playwright's `snapshotForAI` gave the element another AX child alongside its value (a `placeholder` is enough to trigger this) - inlined as a `": <value>"` suffix on the input's own ref line, or promoted into a separate child node's accessible name. Masking the wrong shape against the wrong ref is a real trap: an input's own quoted name is its *label* (e.g. `"Password"`), never its value - only a value-child ref (from `find_value_child_refs`) may go through the quoted-name mask.
- `type_text` has no ref (types into whatever's focused) - it isn't reachable by Layer 2. Accepted, documented gap rather than added complexity; Layer 1 still covers it when the field is `type="password"`.

**The boundary that matters:** it does *not* reach the `arguments` record kept by the calling agent framework. `bridgic-amphibious` stores each tool call's raw arguments and fans them out to its step log, its on-disk trace, and the next LLM prompt - four sinks, none of them ours. `bridgic/browser/_secrets.py` is the machine-readable contract across that boundary:

| Symbol | Purpose |
|---|---|
| `SECRET_TOOL_ARGUMENTS` | `{tool_name: (SecretArgumentRule, ...)}` - every argument that can carry a secret, and the flag that gates it. Tool names are SDK method names, which are also the tool-spec names and the daemon's command names, so one table serves SDK + CLI + agent surfaces. |
| `redact_tool_arguments(tool_name, args)` | Returns a redacted copy. No-op for unlisted tools and ungated calls, so a framework can apply it to every call unconditionally. Handles `fill_form`'s list-of-dicts and the JSON-string form the CLI transports. |
| `BrowserToolSpec.secret_arguments` / `.redact_arguments()` | The same thing reachable from a tool spec, so a framework needn't hard-code bridgic's tool names. |
| `SECRET_SCHEMA_KEY` = `"x-bridgic-secret"` | The import-free half. `BrowserToolSpec.__init__` stamps `{"gated_by": "is_secret", ...}` onto each secret-bearing property of the generated `tool_parameters`, so a framework that already walks a tool's JSON Schema can find the secret without importing from bridgic. The value is a dict, so the naive `if prop.get("x-bridgic-secret")` check degrades to "redact unconditionally" while `gated_by` enables matching bridgic's exact behavior. |

All of these are exported from **both** `bridgic.browser` and `bridgic.browser.tools` (the subpackage a project already imports `BrowserToolSetBuilder` from) - nothing here requires reaching into `_secrets`.

The schema marker is declarative only: **no framework consumes it today.** bridgic-core 0.3.0 has no redaction hook and no `x-` schema handling, and per the AmphiLoop report neither does bridgic-amphibious 0.1.1. Redaction still requires the framework to call `redact_tool_arguments` (or read the marker) at the point it records arguments.

When adding a tool that accepts a secret, add its rule to `SECRET_TOOL_ARGUMENTS` - `tests/unit/test_secrets.py` asserts every declared `value_param`/`gate_param` still exists on the real `Browser` signature, so a renamed parameter fails loudly instead of silently disabling redaction.

Leak paths no flag can close, documented rather than fixed: shell history for a CLI `--secret` invocation, and the page echoing the value back into a later snapshot.

### Snapshot modes

The raw tree comes from Playwright's public `page.aria_snapshot(mode="ai")` (`SnapshotGenerator.page_snapshot_for_ai`). It inlines `<iframe>` and legacy `<frame>` content alike, so frame scoping uses `FRAME_ELEMENT_SELECTOR` (`"iframe, frame"`). Its output format changes between Playwright minors (since 1.62 an element whose name was computed from content is printed unnamed when the parts of that name are printed beneath it - rows, icon links/buttons, wrappers - and duplicate child lines are removed), and bridgic refs hash role + name, so Playwright is pinned to one minor and upgrades are gated on `scripts/qa/compare-snapshots.py`.

`get_snapshot(interactive=False, full_page=True)`:
- `interactive=True` — flattened list of clickable/editable elements only (best for LLM action selection)
- `full_page=False` — limit to viewport content only
- `await browser.get_snapshot_text(...)` — returns a string ready for LLM context; when content exceeds `limit` (default 10000) or `file` is explicitly provided, full snapshot is saved to a file and only a notice with the file path is returned

### Waiting and readiness

Two distinct tools cover two distinct waiting problems — pick the one that matches what you're actually waiting for:

- **`wait_for(time_seconds=…)` / `wait_for(text=…)` / `wait_for(text_gone=…)` / `wait_for(selector=…)`** — general-purpose waits: a fixed delay, or a condition expressed in text/CSS terms. Raises on timeout.
- **`wait_for_element(role, accessible_name, state="visible", timeout=30.0)`** — polls a single element identified the same way `get_snapshot()` reports it (role + accessible name) until it reaches a state (`visible`, `hidden`, `attached`, `enabled`, `disabled`, `checked`, `unchecked`, `editable`). Unlike `wait_for` and the `verify_*` tools, it **never raises on a miss** — it returns `"READY"`, `"TIMEOUT: ..."`, or `"AMBIGUOUS: ..."` as a plain string, so a caller can branch instead of the whole action sequence failing. Use it to gate an action or a data read on the specific element that action/read actually depends on, rather than a fixed-duration wait or a generic "page settled" proxy (`document.readyState`, a spinner count, a nearby heading) — those can all be true before the element that matters has rendered.
  - It identifies exactly one uniquely-named landmark. It is not a way to pick one of several elements that share a role and name (e.g. a repeated icon-only control in a list) — role+name can't disambiguate those, and rather than silently guess, it reports `"AMBIGUOUS"`. For a repeated element, gate on something unique to its container instead, then resolve the specific element via a fresh `get_snapshot()` and its ref.
- **`get_element_by_ref(ref, timeout=...)`** also retries (see "Ref System Internals" below) — every `*_by_ref` tool already passes a small bounded timeout, so a ref that hadn't rendered yet at snapshot time gets a few automatic retries before the tool raises `REF_NOT_AVAILABLE`. This is a safety net for small timing gaps, not a substitute for `wait_for_element` when a target is known to load slowly.

### Stealth

`StealthConfig` (default enabled) applies Chrome arguments and a JS init script to evade bot detection. The strategy is **mode-aware**: headless mode uses a full 50+ flag set; headed mode uses a minimal ~11 flag set to match real Chrome user behavior.

Key decisions and constraints:
- **New headless redirect** (`use_new_headless=True`, default): bridgic passes `headless=False` to Playwright (selecting the full Chromium binary) and manually adds `--headless=new` + scrollbar/audio/blink flags. `Browser._headless` = user's intent; `options["headless"]` = binary selection.
- **Headed mode auto-switches to system Chrome**: Playwright's bundled "Chrome for Testing" is blocked by Google OAuth. When stealth is enabled in headed mode and system Chrome is detected, bridgic sets `channel="chrome"` automatically. `--test-type=` suppresses the "unsupported flag" warning banner.
- **Headed `chromium_sandbox` default is Linux-aware**: headed mode defaults `chromium_sandbox=True` (hides the `--no-sandbox` banner), but `_get_launch_options` turns it off when `_launch._linux_sandbox_unusable()` says it can't start — root, or Ubuntu 23.10+ `kernel.apparmor_restrict_unprivileged_userns=1` with the bundled Chromium (no AppArmor profile; failed with "Chromium sandboxing failed!"). `_launch_with_sandbox_fallback` retries once without it on that error. An explicit `chromium_sandbox` always wins. This is what makes headed-under-Xvfb work on Ubuntu servers, the only setup that passed Cloudflare's managed challenge there (headless is always challenged).
- **User-selected binary (`channel` / `executable_path`)** skips stealth Chrome flags by default. `StealthConfig.apply_to_custom_binary=True` launches it exactly like the bundled Chromium instead (full flags, headless via `--headless=new`, no headed auto-switch) - the supported way to run a patched full Chrome without changing the launch fingerprint. Not for `chrome-headless-shell`.
- **Playwright's `--disable-features` list** is merged into bridgic's own flag (Chrome honours only the last one). `_get_playwright_disabled_features()` reads it from `chromiumSwitches.js` (<= 1.57) or the bundled `coreBundle.js` (>= 1.61); if it ever comes back empty, bridgic's flag silently re-enables everything Playwright disables, so `tests/unit/test_stealth.py` asserts the installed Playwright yields a list. **Exception — `FINGERPRINT_VISIBLE_FEATURES` (`MediaRouter`) is stripped from the merged flag in both modes**: disabling it changes Presentation API answers (`PresentationRequest.start()` rejects at once with "No screens found."), and that one switch on an otherwise untouched Chrome gets a `chromium_automation` verdict from Fingerprint Pro (`demo.fingerprint.com/web-scraping`). Before disabling any new feature, check that pages can't observe it.
- **Patch only what's wrong (headless init script)**: every patch checks the live value and leaves real-Chrome values alone. Blanket overrides (`window.chrome` replaced because `chrome.runtime` was missing, which is normal on real pages; `languages`/`document.hasFocus`/`visibilityState` redefined while already correct; the WebGL vendor rewritten from the genuine `"Google Inc. (Intel)"`) tripped Fingerprint Pro's tampering signal (`browser_automation_studio`). `navigator.webdriver` stays `false` and present, as in real Chrome; deleting it gets a `webdriver` verdict. `bot.incolumitas.com` reports `WEBDRIVER: FAIL` as a result, and so does a genuine Chrome. Regression guard: `tests/integration/test_stealth_fingerprint.py`.
- **JS init script is headless-only**: skipped in headed mode because `add_init_script()` runs in ALL frames including Cloudflare Turnstile's challenge iframe — patching `window.chrome`/`navigator.permissions.query`/WebGL inside it causes detectable inconsistencies that fail the challenge.
- **Anti-toString (`_mkNative`)**: all patched functions return `"function name() { [native code] }"` via intercepted `Function.prototype.toString` to defeat DataDome/PerimeterX/Cloudflare `.toString()` probing.

#### Iframe-safety rule (CRITICAL)

> **Any patch that can propagate into a cross-origin iframe MUST be gated to `self._headless`.**

The Cloudflare Turnstile / hCaptcha challenge runs inside a cross-origin iframe (`challenges.cloudflare.com`). When a patch leaks into that iframe, the challenge worker sees navigator/Worker/UA values that don't match Cloudflare's edge-server expectation → instant bot signal → challenge fails silently.

The currently gated mechanisms are:

| Mechanism | Headless | Headed | Why |
|---|---|---|---|
| Main `_STEALTH_INIT_SCRIPT_TEMPLATE` (webdriver, plugins, chrome obj, WebGL, …) | ✅ injected | ❌ skipped | `add_init_script` runs in all frames |
| **R1 — Context `user_agent` fallback + CDP `Emulation.setUserAgentOverride`** | ✅ active | ❌ skipped | CDP UA override propagates to all frames in the target |
| **R3 — `page.on('worker')` worker stealth injection** | ✅ active | ❌ skipped | `page.workers` includes workers spawned by cross-origin iframes |
| Anti-devtools-detector script | ✅ injected | ✅ injected (with `if (window !== window.top) return;` guard inside) | Self-gates to top frame |
| **R3 — `Worker` / `SharedWorker` constructor wrap** (in main init script) | ✅ wrapped | ❌ (whole script skipped) | Wrapped section has its own `if (window === window.top)` guard so even if main script runs in iframes, this part doesn't |

R3 wrapper mechanics (`_stealth.py`): only `blob:` / `data:` worker scripts (the detector pattern) are swapped for a cached `blob:` wrapper that runs the worker stealth body first — `importScripts` for classic workers, ordered static `import`s for `type: "module"` (module workers can't call `importScripts`). Page `blob:` URLs are tracked through a disguised `URL.createObjectURL`/`revokeObjectURL` so a URL revoked right after `new Worker` still loads. Workers loaded from a real URL are **not** wrapped — a wrapper makes their base URL `blob:` and breaks every relative `fetch`/XHR/`importScripts` inside them — so they (and service workers, via `_arm_service_worker_stealth`) get the body by post-start CDP injection, not guaranteed first-line. `serviceWorker.register` is never wrapped (browsers reject `blob:` service workers). The worker body also rewrites `navigator.userAgent`/`appVersion`/`userAgentData` when they still say `HeadlessChrome` (shared/service workers don't inherit R1's override; in workers `navigator.userAgentData` returns a new object per access, so the patched one is pinned). R1's `build_ua_metadata` sets `fullVersionList` to match `brands`. Remaining gaps are in `docs/KNOWN_LIMITATIONS.md`. CDP pause-on-start (`Target.setAutoAttach` + `waitForDebuggerOnStart`) was measured as an alternative and rejected: Playwright resumes workers itself, so stealth ran first in only ~93% of workers.

#### Iframe-safe checklist (run before merging any new stealth patch)

1. Does the patch live in `_STEALTH_INIT_SCRIPT_TEMPLATE` (runs in all frames)? If yes, ask: would patching this in a cross-origin Cloudflare iframe create an inconsistency vs. what Cloudflare's server logged for the parent page request?
2. Does the patch use a CDP override (`Emulation.*`, `Network.*`, `Page.*`)? CDP overrides apply to the whole target including all its frames. Gate to `self._headless` unless you've verified iframe consistency.
3. Does the patch hook `page.on('worker')` / `context.on('serviceworker')`? Workers can be spawned by any frame in the page tree — same rule.
4. Does the patch wrap a global constructor like `Worker`, `WebSocket`, `RTCPeerConnection`? Wrap inside `if (window === window.top) { ... }` if the wrap result is observably different from the original.
4b. Does the feature use `expose_binding` / `expose_function` (page or context)? Playwright installs bindings into **every** frame and they can't be gated by mode or frame — Cloudflare's challenge iframe detects them (this broke the managed challenge in headed mode via the print intercept). Signal through a console message or CDP instead.
5. Run the 3-site headed verification (`bash scripts/qa/...` or manual): a Cloudflare-Turnstile-protected page (Cloudflare), `https://x.com` (server-side detection), `https://blog.aepkill.com/demos/devtools-detector/` (devtools probe). Any of these breaking is a hard block.

For the full list of patched navigator/window properties, see [`docs/INTERNALS.md` — Stealth JS Init Script](docs/INTERNALS.md#stealth-js-init-script--patched-properties). For the design rationale of mode-aware stealth, see [`docs/INTERNALS.md` — Mode-aware stealth design](docs/INTERNALS.md#mode-aware-stealth-design). For known capability boundaries, see [`docs/KNOWN_LIMITATIONS.md`](docs/KNOWN_LIMITATIONS.md).

### CLI architecture

The `bridgic-browser` CLI uses a **daemon + Unix socket** pattern so the Playwright `Browser` instance persists across multiple short-lived CLI invocations.

```
bridgic-browser click @8d4b03a9
       │
       ▼
  _client.py                 Unix socket                   _daemon.py
 send_command("click",...)   ~/.bridgic/bridgic-browser/run/bridgic-browser.sock    asyncio server
       │──── JSON request ─────────────────────────────►  + Browser instance
       │◄─── JSON response ────────────────────────────   dispatch → tool fn()
```

Key behaviors:
- **Lazy start**: daemon creates `Browser()` but Playwright doesn't launch until the first command that needs a page (e.g. `navigate_to`).
- **Config flags**: `--headed` merges `{"headless": false}` into `BRIDGIC_BROWSER_JSON`; `--clear-user-data` merges `{"clear_user_data": true}`; `--cdp` resolves CDP input via `resolve_cdp_input()` on the client side and passes the `ws://` URL to the daemon via `BRIDGIC_CDP` env var.
- **Close fast-path**: daemon pre-allocates artifact paths, responds immediately, then runs `browser.close()` after the client disconnects. `close-report.json` records status and artifact paths.
- **Stuck page → `PAGE_UNRESPONSIVE`**: when a page command (`_PAGE_COMMANDS` in `_daemon.py`) times out, the daemon probes the page with `Browser._is_page_responsive()` (CDP `Runtime.evaluate("1")`, 2s). If the JS main thread is stuck (e.g. a date picker's endless loop after `fill`), it answers `PAGE_UNRESPONSIVE` with recovery steps and remembers the page; later page commands re-probe and fail fast instead of each waiting 30s. Tab management, `open`, `close`, cookies, tracing and `wait` are never blocked — `close-tab` + `open` recovers in the same session. All CDP session detaches go through `_detach_cdp_session` (2s bound); an unbounded detach on a stuck page turned `info` into a 90s client timeout.
- **Cleanup ownership guard**: after close, the daemon compares the run-info `pid` to `os.getpid()` before deleting the socket — prevents a new daemon's socket from being deleted by an old daemon still shutting down.
- **Socket path**: `BRIDGIC_SOCKET` env var (default `$BRIDGIC_HOME/bridgic-browser/run/bridgic-browser.sock`), directory created with `0o700` permissions.
- **Home directory**: `BRIDGIC_HOME` env var (default `~/.bridgic`). All daemon state paths (run info, socket, logs, tmp, user config, user data) derive from this. Set different values to run multiple independent daemon instances.
For detailed implementation notes on client/daemon/commands, see [`docs/INTERNALS.md` — CLI Architecture](docs/INTERNALS.md#cli-architecture--detailed-implementation).

## Ref System Internals

bridgic has **two co-existing ref systems**: the stable bridgic ref (`"8d4b03a9"`, SHA-256 based, stable across snapshots) and the ephemeral playwright_ref (`"e369"`, per-snapshot incrementing integer, used for O(1) DOM lookup). `get_element_by_ref()` uses a **two-phase lookup**: first tries the aria-ref fast path (O(1) Map lookup via playwright_ref), then falls back to a CSS rebuild path with 6 strategy tiers. All paths chain `frame_locator(FRAME_ELEMENT_SELECTOR).nth(n)` (`"iframe, frame"`) per `frame_path` level for iframe and legacy frame support.

Key constraints:
- `frame_path` (per-level local indices) is unrelated to Playwright's `frame.seq` (page-level global counter).
- **Covered-element check** uses `window.parent !== window` (not `window.frameElement !== null`) to detect iframes — the latter returns `null` under `file://` protocol. Iframe elements skip the check entirely because `bounding_box()` returns main-viewport coordinates while `elementFromPoint()` uses iframe-local coordinates.
- **Small icon rule**: icons 10–50 px are interactive only with `data-action` or `aria-label` (not `classAndId` — too many false positives).
- **Bounded resolution retry**: `get_element_by_ref(ref, timeout=...)` defaults to `timeout=0.0` (original single-shot behavior — a miss returns `None` immediately). Every ref-based action/read tool passes a small non-zero timeout (`_timeouts.REF_RESOLVE_S`, default 10s, env `BRIDGIC_REF_RESOLVE_TIMEOUT`) so a ref that hadn't rendered yet at snapshot time gets a bounded number of re-snapshot-and-retry attempts instead of failing the whole call on a timing race. This is a safety net for small gaps, not a substitute for gating on content known to load slowly — see `wait_for_element` below.

For complete source-level documentation of Playwright internals, ref generation, lookup strategies, and iframe handling, see [`docs/INTERNALS.md`](docs/INTERNALS.md).

## Debug Logging

```bash
BRIDGIC_LOG_LEVEL=DEBUG bridgic-browser snapshot -i
BRIDGIC_LOG_LEVEL=DEBUG bridgic-browser click <ref>
```

Key DEBUG log points (`_browser.py`):
- `[get_element_by_ref] aria-ref fast-path hit/stale/exception` — ref lookup phase transitions
- `[get_element_by_ref] CSS path: ref=... role=... name=... nth=... frame_path=...` — fallback strategy
- `[click_element_by_ref] covered at (x, y), clicking intercepting element` — covered-element redirect

## Testing notes

- All tests are async; `asyncio_mode = "auto"` is configured in `pyproject.toml`.
- `@pytest.mark.integration` tests require a real browser and are excluded from `make test-quick`.
- `@pytest.mark.slow` tests can be skipped with `-m "not slow"`.
- The `tests/conftest.py` provides `event_loop` (session-scoped) and `temp_dir` fixtures.
- CLI unit tests in `tests/unit/test_cli.py` (no real browser required).

## Namespace packaging

`bridgic` is a pkgutil-style namespace package shared with `bridgic-core` and `bridgic-llms-openai`. Do not add an `__init__.py` to `bridgic/` itself. The `uv pip install --force-reinstall` in `make test` ensures all three packages coexist correctly in the venv.

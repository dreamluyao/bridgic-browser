"""
Stealth mode configuration for anti-bot detection.

Based on browser-use (https://github.com/browser-use/browser-use)

This module provides stealth configurations to make automated browsers
appear more like regular user browsers, helping bypass bot detection.
"""

from __future__ import annotations

import json
import logging
import os
import platform as _platform
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ========== UA cleanup helpers (R1) ==========
# Playwright's bundled Chromium reports `HeadlessChrome/<ver>` in `navigator.userAgent`
# and `HeadlessChromium`/`Chromium` in `navigator.userAgentData.brands` — both are
# 1-shot fingerprint giveaways. We strip the Headless marker and also rewrite the
# UA-CH brand list via CDP `Network.setUserAgentOverride` (see _browser.py).

_FALLBACK_REAL_CHROME_UA: Dict[str, str] = {
    "darwin": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36",
    "linux":  "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36",
    "win32":  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36",
}


def clean_headless_ua(ua: str) -> str:
    """Strip the `Headless` marker from a Chromium UA string."""
    return ua.replace("HeadlessChrome", "Chrome")


def get_fallback_real_chrome_ua() -> str:
    """Platform-aware fallback UA used when stealth is on but no UA was probed yet."""
    return _FALLBACK_REAL_CHROME_UA.get(sys.platform, _FALLBACK_REAL_CHROME_UA["linux"])


def build_ua_metadata(chrome_version: str) -> Dict[str, Any]:
    """userAgentMetadata for CDP Network.setUserAgentOverride.
    Keeps Sec-CH-UA brands consistent with our cleaned navigator.userAgent.
    """
    major = (chrome_version.split(".")[0] if chrome_version else "156")
    full = chrome_version or "156.0.0.0"
    plat_name = {"darwin": "macOS", "linux": "Linux", "win32": "Windows"}.get(sys.platform, "Linux")
    plat_ver = "10.15.7" if sys.platform == "darwin" else ("10.0" if sys.platform == "win32" else "6.0")
    arch = "arm" if "arm" in (_platform.machine() or "").lower() else "x86"
    return {
        "brands": [
            {"brand": "Google Chrome", "version": major},
            {"brand": "Not_A Brand",   "version": "8"},
            {"brand": "Chromium",      "version": major},
        ],
        # Without this, getHighEntropyValues(['fullVersionList']) (and the
        # Sec-CH-UA-Full-Version-List header) fall back to Chromium's own
        # default list - "Not:A-Brand"/"Chromium", no "Google Chrome" - which
        # contradicts `brands` above. Keep the same order and brands.
        "fullVersionList": [
            {"brand": "Google Chrome", "version": full},
            {"brand": "Not_A Brand",   "version": "8.0.0.0"},
            {"brand": "Chromium",      "version": full},
        ],
        "fullVersion": full,
        "platform": plat_name,
        "platformVersion": plat_ver,
        "architecture": arch,
        "model": "",
        "mobile": False,
    }


# ========== JS Init Script — navigator/window property patches ==========
# Injected into every page (main world) before any page script runs.
# Targets the most common bot-detection signals as identified by Cloudflare,
# DataDome, PerimeterX and the rebrowser-bot-detector test suite (2024-2025).
_STEALTH_INIT_SCRIPT_TEMPLATE: str = """
(function () {
  // ── Function.prototype.toString spoofing ──────────────────────────────────
  // MUST be first — all subsequent patches register their functions here.
  //
  // Detection technique: Cloudflare Turnstile, DataDome, Akamai call .toString()
  // on browser APIs to detect monkey-patching:
  //   WebGLRenderingContext.prototype.getParameter.toString()
  //   → patched:  "function (parameter) { const _val = ... }"   ← BUSTED
  //   → expected: "function getParameter() { [native code] }"
  //
  // We intercept Function.prototype.toString so every function registered via
  // _mkNative() always reports as native, closing this entire class of detection.
  const _nativeFns = new WeakSet();
  const _nativeFnNames = new WeakMap();
  const _mkNative = (fn, name) => {
    _nativeFns.add(fn);
    if (name !== undefined) _nativeFnNames.set(fn, name);
    return fn;
  };
  const _origFnToString = Function.prototype.toString;
  Function.prototype.toString = _mkNative(function toString() {
    if (_nativeFns.has(this)) {
      const _n = _nativeFnNames.has(this) ? _nativeFnNames.get(this) : (this.name || '');
      return `function ${_n}() { [native code] }`;
    }
    return _origFnToString.call(this);
  }, 'toString');

  // ── navigator.webdriver ────────────────────────────────────────────────────
  // A real user's Chrome reports `navigator.webdriver === false` with the
  // attribute still on Navigator.prototype (`'webdriver' in navigator` is
  // true). --disable-blink-features=AutomationControlled, which bridgic always
  // passes, already produces exactly that, so normally there is nothing to do.
  //
  // Never delete the attribute: no real Chrome lacks it, and Fingerprint Pro
  // classifies the deletion as a `webdriver` bot. Only a `true` value (flag
  // stripped by a custom launch) is rewritten - on the prototype, as `false`.
  if (navigator.webdriver === true) {
    const _wdDesc = Object.getOwnPropertyDescriptor(Navigator.prototype, 'webdriver');
    if (_wdDesc && _wdDesc.configurable) {
      Object.defineProperty(Navigator.prototype, 'webdriver', {
        get: _mkNative(function () { return false; }, 'get webdriver'),
        configurable: true,
        enumerable: _wdDesc.enumerable,
      });
    }
  }

  // ── navigator.plugins / mimeTypes ─────────────────────────────────────────
  // Real Chrome with its PDF viewer on lists the five PDF Viewer entries.
  // bridgic turns the viewer off (always_open_pdf_externally, so PDFs
  // download), which empties the list - a state real users with "Download
  // PDFs" also have, but one that sannysoft / incolumitas flag. Fill it only
  // when empty, never replacing a genuine list. Known trade-off: the fake list
  // coexists with `navigator.pdfViewerEnabled === false`; Fingerprint Pro's
  // tampering signal does not flag it (verified), whereas the blanket
  // `window.chrome` / `languages` / `document` overrides this script used to
  // apply did trip it (as a group; not bisected further).
  // Methods on plugin/mime objects are registered as native so .toString() checks pass.
  if (navigator.plugins.length === 0) {
  const _makeMime = (type, suffixes, description) =>
    ({ type, suffixes, description, enabledPlugin: null });

  const _pdfMimes = [
    _makeMime('application/pdf', 'pdf', 'Portable Document Format'),
    _makeMime('text/pdf',        'pdf', 'Portable Document Format'),
  ];

  const _makePlugin = (name, description) => {
    const p = { name, description, filename: 'internal-pdf-viewer', length: _pdfMimes.length };
    // Create per-plugin mime copies so each plugin's enabledPlugin ref is correct
    // (mutating shared _pdfMimes objects would cause all mimes to point to the last plugin)
    _pdfMimes.forEach((m, i) => {
      const localMime = { type: m.type, suffixes: m.suffixes, description: m.description, enabledPlugin: p };
      Object.defineProperty(p, i, { value: localMime, enumerable: true });
    });
    p.item      = _mkNative(function item(i) { return p[i >>> 0] ?? null; }, 'item');
    p.namedItem = _mkNative(function namedItem(n) { const idx = _pdfMimes.findIndex(m => m.type === n); return idx >= 0 ? p[idx] : null; }, 'namedItem');
    return p;
  };

  const _plugins = [
    _makePlugin('PDF Viewer',                'Portable Document Format'),
    _makePlugin('Chrome PDF Viewer',         'Portable Document Format'),
    _makePlugin('Chromium PDF Viewer',       'Portable Document Format'),
    _makePlugin('Microsoft Edge PDF Viewer', 'Portable Document Format'),
    _makePlugin('WebKit built-in PDF',       'Portable Document Format'),
  ];

  // Link global mimeTypes entries to the primary plugin (PDF Viewer), matching Chrome behaviour
  _pdfMimes.forEach((m) => { m.enabledPlugin = _plugins[0]; });

  const _pluginList = Object.assign([..._plugins], {
    // Web IDL §3.2.4: indexed property access truncates to uint32 (`>>> 0`).
    // Real Chrome's `plugins.item(4294967296)` returns `plugins[0]`; without
    // this truncation we return null, which incolumitas's `overflowTest` flags.
    item:      _mkNative(function item(i) { return _plugins[i >>> 0] ?? null; }, 'item'),
    namedItem: _mkNative(function namedItem(n) { return _plugins.find(p => p.name === n) ?? null; }, 'namedItem'),
    refresh:   _mkNative(function refresh() {}, 'refresh'),
    length:    _plugins.length,
  });

  // Make our fakes inherit the real prototypes so `instanceof PluginArray` and
  // `Object.getPrototypeOf(navigator.plugins).constructor.name === "PluginArray"`
  // checks pass. Without this, our arrays look like plain `Array`.
  try { if (typeof PluginArray !== 'undefined') Object.setPrototypeOf(_pluginList, PluginArray.prototype); } catch (_) {}
  try { if (typeof Plugin      !== 'undefined') _plugins.forEach(p => Object.setPrototypeOf(p, Plugin.prototype)); } catch (_) {}

  Object.defineProperty(navigator, 'plugins', {
    get: _mkNative(function () { return _pluginList; }, ''),
    configurable: true,
  });

  const _mimeList = Object.assign([..._pdfMimes], {
    item:      _mkNative(function item(i) { return _pdfMimes[i >>> 0] ?? null; }, 'item'),
    namedItem: _mkNative(function namedItem(n) { return _pdfMimes.find(m => m.type === n) ?? null; }, 'namedItem'),
    length:    _pdfMimes.length,
  });

  try { if (typeof MimeTypeArray !== 'undefined') Object.setPrototypeOf(_mimeList, MimeTypeArray.prototype); } catch (_) {}
  try { if (typeof MimeType      !== 'undefined') _pdfMimes.forEach(m => Object.setPrototypeOf(m, MimeType.prototype)); } catch (_) {}

  Object.defineProperty(navigator, 'mimeTypes', {
    get: _mkNative(function () { return _mimeList; }, ''),
    configurable: true,
  });
  } // end plugins / mimeTypes

  // ── Worker / SharedWorker wrappers (R3) ─────────────────────────────────
  // page.on('worker') / page.on('serviceworker') are too late: detection libs
  // spawn workers and synchronously postMessage navigator props back. CDP
  // `worker.evaluate` is async — it always loses this race (pausing workers
  // via Target.setAutoAttach was measured at ~93% first-line coverage, since
  // Playwright resumes them itself).
  //
  // Hook the worker constructors and swap in a blob: wrapper that runs our
  // stealth code FIRST, then the real script - via importScripts for classic
  // workers, via ordered static imports for module workers - before any line
  // of detector code touches navigator.
  //
  // __BRIDGIC_WORKER_STEALTH__ is a JS-string-literal placeholder substituted
  // by get_init_script() with the full worker stealth body.
  //
  // **TOP-FRAME ONLY**: Cloudflare Turnstile / hCaptcha challenges run in
  // cross-origin iframes. Wrapping their Worker constructor with a same-origin
  // blob URL + importScripts(externalURL) breaks CORS for the challenge
  // worker. We never touch iframe Workers.
  if ((function () { try { return window === window.top; } catch (_) { return false; } })()) {
  const _BRIDGIC_STEALTH = "__BRIDGIC_WORKER_STEALTH__";
  const _origCreateObjectURL = URL.createObjectURL;
  const _origRevokeObjectURL = URL.revokeObjectURL;
  const _bridgicMakeURL = (parts) =>
    _origCreateObjectURL.call(URL, new Blob(parts, { type: 'text/javascript' }));

  // Page blob: URL -> Blob, held only until the page revokes the URL (the
  // browser keeps the Blob alive exactly that long anyway). Lets the wrapper
  // copy a blob worker's source at construct time: libraries (Vite inline
  // workers, many detectors) revoke the URL right after `new Worker(url)`,
  // while the wrapped worker only fetches it later, from inside the worker.
  const _bridgicPageBlobs = new Map();
  try {
    URL.createObjectURL = _mkNative(function createObjectURL(obj) {
      const url = _origCreateObjectURL.call(URL, obj);
      try { if (obj instanceof Blob) _bridgicPageBlobs.set(url, obj); } catch (_) {}
      return url;
    }, 'createObjectURL');
    URL.revokeObjectURL = _mkNative(function revokeObjectURL(url) {
      try { _bridgicPageBlobs.delete(String(url)); } catch (_) {}
      return _origRevokeObjectURL.call(URL, url);
    }, 'revokeObjectURL');
  } catch (_) {}

  // One wrapper per (script, type): reusing the URL keeps SharedWorker
  // instances shared (identity is keyed by script URL) and avoids leaking a
  // blob per construct.
  const _bridgicWrapCache = new Map();
  let _bridgicStealthModuleURL = null;
  const _bridgicWrapWorkerURL = (scriptURL, options) => {
    try {
      // Absolute first: inside the wrapper the base URL is our blob:, against
      // which a relative URL like 'pdf.worker.mjs' cannot resolve.
      let target = new URL(String(scriptURL), location.href).href;
      const isModule = !!(options && typeof options === 'object' && options.type === 'module');
      const key = (isModule ? 'module ' : 'classic ') + target;
      const cached = _bridgicWrapCache.get(key);
      if (cached) return cached;
      if (target.startsWith('blob:')) {
        const blob = _bridgicPageBlobs.get(target);
        if (!blob) return scriptURL;  // unknown origin of the blob: leave untouched
        target = _origCreateObjectURL.call(URL, blob);
      }
      let wrapped;
      if (isModule) {
        // Module workers cannot call importScripts. Static imports evaluate in
        // order, so the stealth module still runs before any line of the
        // target, and the target's own relative imports resolve against its
        // real URL.
        if (!_bridgicStealthModuleURL) _bridgicStealthModuleURL = _bridgicMakeURL([_BRIDGIC_STEALTH]);
        wrapped = _bridgicMakeURL([
          'import ' + JSON.stringify(_bridgicStealthModuleURL) + ';import ' + JSON.stringify(target) + ';',
        ]);
      } else {
        wrapped = _bridgicMakeURL([_BRIDGIC_STEALTH + ';importScripts(' + JSON.stringify(target) + ');']);
      }
      _bridgicWrapCache.set(key, wrapped);
      return wrapped;
    } catch (_) {
      return scriptURL;
    }
  };
  // Only wrap blob: / data: workers - the pattern detector libraries use
  // (incolumitas, fpscanner, ...: `new Worker(URL.createObjectURL(new
  // Blob([code])))`). Their base URL is already opaque, so the wrapper is
  // transparent to them apart from stealth running first.
  //
  // Workers loaded from a real URL are NOT wrapped: inside a wrapper the base
  // URL and `self.location` become our blob:, which breaks every relative path
  // the worker resolves (fetch('/api'), XHR, importScripts('x.js')) and exposes
  // a blob: location. They run untouched and get the worker stealth body via
  // the post-start CDP injection (`Browser._arm_worker_stealth`), which is not
  // guaranteed to beat the worker's first line. Cross-origin URL workers were
  // never wrapped (importScripts across origins fails CORS - reCAPTCHA v3).
  const _bridgicWorkerWrapSafe = (scriptURL) => {
    try {
      const u = String(scriptURL);
      return u.startsWith('blob:') || u.startsWith('data:');
    } catch (_) {
      return false;
    }
  };

  // Wrapped (blob:/data:) workers see the wrapper's blob: URL as
  // `self.location` instead of the page-created one.
  for (const _name of ['Worker', 'SharedWorker']) {
    try {
      const _Orig = window[_name];
      if (!_Orig) continue;
      const _P = new Proxy(_Orig, {
        construct(target, args, newTarget) {
          try {
            const [scriptURL, options] = args;
            if (scriptURL && (typeof scriptURL === 'string' || scriptURL instanceof URL) && _bridgicWorkerWrapSafe(scriptURL)) {
              const rest = args.slice(1);
              return Reflect.construct(target, [_bridgicWrapWorkerURL(scriptURL, options), ...rest], newTarget);
            }
          } catch (_) {}
          return Reflect.construct(target, args, newTarget);
        }
      });
      _mkNative(_P, _name);
      Object.defineProperty(window, _name, { value: _P, writable: true, configurable: true });
    } catch (_) {}
  }

  // navigator.serviceWorker.register is deliberately NOT wrapped: browsers
  // reject blob: service worker scripts outright ("URL protocol ... is not
  // supported"), so a wrapper can only break registration. Service workers
  // get the late (CDP) worker patch instead.
  } // end top-frame-only Worker wrappers

  // ── navigator.languages ───────────────────────────────────────────────────
  // __BRIDGIC_LANGS__ is replaced by get_init_script() based on the Browser locale setting.
  // Keeping navigator.languages[0] consistent with navigator.language avoids a detectable mismatch.
  // --lang normally gets this right already; override only on a mismatch.
  try {
    const _langs = __BRIDGIC_LANGS__;
    if (JSON.stringify(Array.from(navigator.languages || [])) !== JSON.stringify(_langs)) {
      Object.defineProperty(navigator, 'languages', {
        get: _mkNative(function () { return _langs; }, ''),
        configurable: true,
      });
    }
  } catch (_) {}

  // ── window.chrome ─────────────────────────────────────────────────────────
  // Old headless Chrome may have a missing or incomplete chrome object.
  // A real Chrome page has exactly `loadTimes`, `csi`, `app` (in that order);
  // `chrome.runtime` only appears when an installed extension exposes itself
  // to the page, so its absence is normal and must NOT trigger the patch -
  // replacing a genuine chrome object with fakes is a tampering signal.
  // All methods are wrapped with _mkNative so .toString() checks see native code.
  if (!window.chrome || !window.chrome.csi || !window.chrome.loadTimes) {
    const _chrome = {
      loadTimes: null,  // filled below; keeps real Chrome's key order
      csi: null,
      app: {
        isInstalled:    false,
        getDetails:     _mkNative(function getDetails()     { return null; },            'getDetails'),
        getIsInstalled: _mkNative(function getIsInstalled() { return false; },           'getIsInstalled'),
        installState:   _mkNative(function installState()   { return 'not_installed'; }, 'installState'),
      },
    };
    _chrome.csi = _mkNative(function csi() {
        return {
          onloadT: Date.now(),
          pageT:   Date.now() - (performance.timeOrigin ?? performance.timing?.navigationStart ?? 0),
          startE:  Date.now() - 1000,
          tran:    15,
        };
      }, 'csi');
    _chrome.loadTimes = _mkNative(function loadTimes() {
        return {
          commitLoadTime:               Date.now() / 1000 - 1,
          connectionInfo:               'h2',
          finishDocumentLoadTime:       Date.now() / 1000,
          finishLoadTime:               Date.now() / 1000,
          firstPaintAfterLoadTime:      0,
          firstPaintTime:               Date.now() / 1000 - 0.5,
          navigationType:               'Other',
          npnNegotiatedProtocol:        'h2',
          requestTime:                  Date.now() / 1000 - 1,
          startLoadTime:                Date.now() / 1000 - 1,
          wasAlternateProtocolAvailable: false,
          wasFetchedViaSpdy:            true,
          wasNpnNegotiated:             true,
        };
      }, 'loadTimes');
    try {
      Object.defineProperty(window, 'chrome', {
        value: _chrome, writable: false, enumerable: true, configurable: false,
      });
    } catch (_) { window.chrome = _chrome; }
  }

  // ── navigator.permissions ─────────────────────────────────────────────────
  // Some headless builds report Notification.permission 'denied' without ever
  // prompting, while real Chrome has never been asked ('default', which the
  // Permissions API spells 'prompt'). Only that state is patched (together
  // with Notification.permission below); otherwise query() stays native.
  // Wrapped with _mkNative so permissions.query.toString() returns native code.
  if (navigator.permissions && navigator.permissions.query
      && window.Notification && Notification.permission === 'denied') {
    const _origQuery = navigator.permissions.query.bind(navigator.permissions);
    navigator.permissions.query = _mkNative(function query(params) {
      if (params && params.name === 'notifications') {
        return _origQuery(params).then((status) => {
          try { Object.defineProperty(status, 'state', { get: _mkNative(function () { return 'prompt'; }, 'get state'), configurable: true }); } catch (_) {}
          return status;
        });
      }
      return _origQuery(params);
    }, 'query');
  }

  // ── Notification.permission ────────────────────────────────────────────────
  // Some headless environments default to 'denied'; real Chrome starts at 'default'
  // (never prompted). Consistent with the permissions.query patch above.
  if (window.Notification && Notification.permission === 'denied') {
    try {
      Object.defineProperty(Notification, 'permission', {
        get: _mkNative(function () { return 'default'; }, ''),
        configurable: true,
      });
    } catch (_) {}
  }

  // ── document.hasFocus / visibility ────────────────────────────────────────
  // Headless: the tab is never the OS focus target → hasFocus() returns false,
  // visibilityState = 'hidden'. Cloudflare, DataDome and PerimeterX all probe
  // these to identify headless environments. Real tabs are visible and focused.
  // Playwright's focus emulation usually makes all three genuine already, and
  // an override on `document` itself is visible as an own property, so patch
  // only what is actually wrong when the page starts.
  if (!document.hasFocus()) {
    try { document.hasFocus = _mkNative(function hasFocus() { return true; }, 'hasFocus'); } catch (_) {}
  }
  if (document.visibilityState !== 'visible') {
    try { Object.defineProperty(document, 'hidden',          { get: _mkNative(function () { return false;     }, ''), configurable: true }); } catch (_) {}
    try { Object.defineProperty(document, 'visibilityState', { get: _mkNative(function () { return 'visible'; }, ''), configurable: true }); } catch (_) {}
  }

  // ── window.outerWidth / outerHeight ───────────────────────────────────────
  // Headless may set these to 0. With --headless=new the screen context option
  // provides correct values, but guard here for any remaining edge cases.
  // No +85 offset: new headless has no browser chrome UI, so outerHeight == innerHeight.
  if (window.outerWidth === 0) {
    try { Object.defineProperty(window, 'outerWidth',  { get: _mkNative(function () { return window.innerWidth;  }, ''), configurable: true }); } catch (_) {}
  }
  if (window.outerHeight === 0) {
    try { Object.defineProperty(window, 'outerHeight', { get: _mkNative(function () { return window.innerHeight; }, ''), configurable: true }); } catch (_) {}
  }

  // ── navigator.deviceMemory ────────────────────────────────────────────────
  // Real Chrome returns 4 or 8 GB; some headless environments return undefined.
  if (navigator.deviceMemory === undefined) {
    try { Object.defineProperty(navigator, 'deviceMemory', { get: _mkNative(function () { return 8; }, ''), configurable: true }); } catch (_) {}
  }

  // ── navigator.hardwareConcurrency ─────────────────────────────────────────
  // Real Chrome reports actual CPU core count; headless may return 0 or 1.
  if (!navigator.hardwareConcurrency || navigator.hardwareConcurrency < 2) {
    try { Object.defineProperty(navigator, 'hardwareConcurrency', { get: _mkNative(function () { return 8; }, ''), configurable: true }); } catch (_) {}
  }

  // ── navigator.connection (NetworkInformation API) ─────────────────────────
  // Some headless environments lack this object entirely.
  if (!navigator.connection) {
    try {
      Object.defineProperty(navigator, 'connection', {
        get: _mkNative(function () { return { effectiveType: '4g', downlink: 10, rtt: 100, saveData: false }; }, ''),
        configurable: true,
      });
    } catch (_) {}
  }

  // ── WebGL vendor / renderer ───────────────────────────────────────────────
  // Headless on servers without a real GPU reports "Google SwiftShader" for
  // UNMASKED_VENDOR_WEBGL / UNMASKED_RENDERER_WEBGL — a well-known bot signal.
  // Replace only when the real value is SwiftShader/Google; preserve authentic
  // GPU strings on headed macOS/Windows/Linux with a physical GPU so the WebGL
  // fingerprint stays consistent with DPI, Canvas, and font rendering signals.
  // Both WebGLRenderingContext and WebGL2RenderingContext must be patched
  // because modern bot-detection probes both.
  // _mkNative ensures getParameter.toString() returns "[native code]" — without
  // this, calling .toString() on the patched method immediately reveals the override.
  (function () {
    const _patchWebGL = (Ctx) => {
      if (!Ctx) return;
      const _orig = Ctx.prototype.getParameter;
      // Decide on the RENDERER only, and swap vendor + renderer as a pair. The
      // vendor alone says nothing: real Chrome reports "Google Inc. (<GPU
      // vendor>)" for every ANGLE GPU (e.g. "Google Inc. (Intel)" on Windows),
      // and rewriting that while the genuine ANGLE renderer stays is exactly
      // the mismatched pair anti-detect browsers get caught on.
      Ctx.prototype.getParameter = _mkNative(function getParameter(parameter) {
        const _val = _orig.call(this, parameter);
        if (parameter !== 37445 && parameter !== 37446) return _val;  // UNMASKED_VENDOR/RENDERER_WEBGL
        const _renderer = parameter === 37446 ? _val : _orig.call(this, 37446);
        if (typeof _renderer !== 'string' || !_renderer.includes('SwiftShader')) return _val;
        return parameter === 37445 ? 'Intel Inc.' : 'Intel Iris OpenGL Engine';
      }, 'getParameter');
    };
    _patchWebGL(window.WebGLRenderingContext);
    _patchWebGL(window.WebGL2RenderingContext);
  })();
})();
"""


# ========== Worker Stealth Script (R3) ==========
# Web Workers / Service Workers run their own copy of `navigator` separate from
# the page. Playwright's add_init_script() does NOT reach into worker contexts,
# so detection libs spawn a worker, postMessage navigator props back, and
# compare against main-thread values — any mismatch is a fingerprint.
#
# Patch only the worker-accessible surface (no plugins/chrome/WebGL — those
# don't exist in worker scope and patching them would CREATE inconsistencies):
#   - webdriver: hide from enumeration (matches main-thread R4)
#   - deviceMemory: force 8 (worker default is undefined → mismatch with main)
#   - hardwareConcurrency: align with main-thread fallback
#   - languages: must equal main-thread languages; placeholder substituted by
#     get_worker_init_script(locale=…)
#   - vendor / productSub / vendorSub: WorkerNavigator inherits NavigatorID per
#     spec, but Playwright Chromium leaves them undefined in worker scope,
#     producing a main↔worker diff that incolumitas explicitly probes
#
#   - userAgent / appVersion / userAgentData brands: only when the worker
#     still reports HeadlessChrome. Dedicated workers inherit the page's
#     Emulation.setUserAgentOverride (R1); shared and service workers are
#     separate targets and do not.
_STEALTH_WORKER_SCRIPT: str = """
(function () {
  try {
    if (typeof console !== 'undefined') {
      ['log', 'debug', 'info', 'warn', 'error', 'trace'].forEach(function (m) {
        try {
          var _orig = console[m];
          if (typeof _orig !== 'function') return;
          console[m] = function () {
            var args = new Array(arguments.length);
            for (var i = 0; i < arguments.length; i++) {
              var a = arguments[i];
              args[i] = (a instanceof Error) ? (a.name + ': ' + a.message) : a;
            }
            return _orig.apply(console, args);
          };
        } catch (_) {}
      });
    }
  } catch (_) {}
  try {
    const _proto = Object.getPrototypeOf(navigator);
    if (_proto && Object.getOwnPropertyDescriptor(_proto, 'webdriver')) {
      Object.defineProperty(_proto, 'webdriver', {
        get: function () { return undefined; },
        configurable: true,
        enumerable: false,
      });
    }
  } catch (_) {}
  try {
    Object.defineProperty(navigator, 'deviceMemory', {
      get: function () { return 8; },
      configurable: true,
    });
  } catch (_) {}
  try {
    if (!navigator.hardwareConcurrency || navigator.hardwareConcurrency < 2) {
      Object.defineProperty(navigator, 'hardwareConcurrency', {
        get: function () { return 8; },
        configurable: true,
      });
    }
  } catch (_) {}
  try {
    Object.defineProperty(navigator, 'languages', {
      get: function () { return __BRIDGIC_WORKER_LANGS__; },
      configurable: true,
    });
  } catch (_) {}
  try {
    if (navigator.vendor === undefined || navigator.vendor === '') {
      Object.defineProperty(navigator, 'vendor', {
        get: function () { return 'Google Inc.'; },
        configurable: true,
      });
    }
  } catch (_) {}
  try {
    if (navigator.vendorSub === undefined) {
      Object.defineProperty(navigator, 'vendorSub', {
        get: function () { return ''; },
        configurable: true,
      });
    }
  } catch (_) {}
  try {
    if (navigator.productSub === undefined) {
      Object.defineProperty(navigator, 'productSub', {
        get: function () { return '20030107'; },
        configurable: true,
      });
    }
  } catch (_) {}
  // UA: dedicated workers inherit R1's CDP override, but shared and service
  // workers are separate targets it never reaches, so they report
  // `HeadlessChrome/<ver>` and Chromium's default UA-CH brands. Rewrite only
  // when the marker is present (no-op where the override already applied).
  // Brands mirror build_ua_metadata(); versions come from this UA string,
  // which carries the same Chrome version the page-side override uses.
  // Limit: the HTTP User-Agent header of a shared worker's own requests is
  // not reachable from JS and still says HeadlessChrome.
  try {
    const _rawUA = navigator.userAgent;
    if (_rawUA && _rawUA.indexOf('HeadlessChrome') !== -1) {
      const _cleanUA = _rawUA.replace(/HeadlessChrome/g, 'Chrome');
      const _cleanAV = String(navigator.appVersion || '').replace(/HeadlessChrome/g, 'Chrome');
      Object.defineProperty(navigator, 'userAgent', { get: function () { return _cleanUA; }, configurable: true });
      Object.defineProperty(navigator, 'appVersion', { get: function () { return _cleanAV; }, configurable: true });
      const _m = /Chrome\\/(\\d+)((?:\\.\\d+)*)/.exec(_cleanUA);
      const _uad = navigator.userAgentData;
      if (_m && _uad) {
        const _major = _m[1], _full = _m[1] + _m[2];
        const _mk = function (v, nab) {
          return [
            { brand: 'Google Chrome', version: v },
            { brand: 'Not_A Brand', version: nab },
            { brand: 'Chromium', version: v },
          ];
        };
        const _brands = _mk(_major, '8');
        Object.defineProperty(_uad, 'brands', { get: function () { return _brands.map(function (b) { return Object.assign({}, b); }); }, configurable: true });
        const _origHEV = _uad.getHighEntropyValues;
        if (typeof _origHEV === 'function') {
          _uad.getHighEntropyValues = function getHighEntropyValues(hints) {
            return _origHEV.call(this, hints).then(function (r) {
              const out = Object.assign({}, r);
              out.brands = _mk(_major, '8');
              if ('fullVersionList' in out) out.fullVersionList = _mk(_full, '8.0.0.0');
              if ('uaFullVersion' in out) out.uaFullVersion = _full;
              return out;
            });
          };
        }
        const _origToJSON = _uad.toJSON;
        if (typeof _origToJSON === 'function') {
          _uad.toJSON = function toJSON() {
            const j = _origToJSON.call(this);
            j.brands = _mk(_major, '8');
            return j;
          };
        }
        // In worker scope the getter returns a NEW object on every access, so
        // the patched instance must be pinned or the patches are thrown away.
        Object.defineProperty(navigator, 'userAgentData', { get: function () { return _uad; }, configurable: true });
      }
    }
  } catch (_) {}
  // WebGL vendor/renderer in worker (OffscreenCanvas) — must match main-thread
  // patch (Intel Inc. / Intel Iris OpenGL Engine) or `hasInconsistentWorkerValues` flips.
  try {
    const _patchWG = (Ctx) => {
      if (!Ctx) return;
      const _orig = Ctx.prototype.getParameter;
      // Same rule as the main thread: decide on the renderer, swap as a pair.
      Ctx.prototype.getParameter = function getParameter(parameter) {
        const _val = _orig.call(this, parameter);
        if (parameter !== 37445 && parameter !== 37446) return _val;
        const _renderer = parameter === 37446 ? _val : _orig.call(this, 37446);
        if (typeof _renderer !== 'string' || _renderer.indexOf('SwiftShader') === -1) return _val;
        return parameter === 37445 ? 'Intel Inc.' : 'Intel Iris OpenGL Engine';
      };
    };
    if (typeof WebGLRenderingContext  !== 'undefined') _patchWG(WebGLRenderingContext);
    if (typeof WebGL2RenderingContext !== 'undefined') _patchWG(WebGL2RenderingContext);
  } catch (_) {}
})();
"""


# ========== Anti devtools-detector Script ==========
# Neutralises the devtools-detector library
# (https://github.com/AEPKILL/devtools-detector).
#
# Safe for both headless AND headed modes — only patches console.table,
# window.devtoolsFormatters, and the Function constructor.  Does NOT
# touch navigator/window.chrome properties that would break Cloudflare
# Turnstile challenge iframes.
#
# Uses the same _mkNative / _nativeFns infrastructure defined in the
# main stealth init script when running in headless mode.  In headed
# mode (where the main script is NOT injected), we bootstrap a minimal
# _mkNative locally so .toString() on our patches still reports
# "[native code]".
_ANTI_DEVTOOLS_DETECTOR_SCRIPT: str = """
(function () {
  // Only run in the top-level frame.  CAPTCHA providers (Cloudflare
  // Turnstile, reCAPTCHA, hCaptcha, etc.) use transient iframes for
  // verification — these iframes may start as about:blank so their
  // hostname is unknown at init-script time.  Patching Function or
  // toString inside them causes detectable inconsistencies that fail
  // the challenge.  devtools-detector runs in the main page context,
  // so skipping child frames does not weaken the protection.
  try { if (window !== window.top) return; } catch (_) { return; }

  // ── Bootstrap _mkNative (reuse existing or create minimal version) ──
  // In headless mode the main stealth script has already defined _mkNative
  // in an earlier IIFE scope — we cannot reach it, so we always create our
  // own lightweight copy.  The overhead is negligible (one WeakSet + WeakMap).
  var _nativeFns, _nativeFnNames, _mkNative;
  _nativeFns   = new WeakSet();
  _nativeFnNames = new WeakMap();
  _mkNative = function (fn, name) {
    _nativeFns.add(fn);
    if (name !== undefined) _nativeFnNames.set(fn, name);
    return fn;
  };
  // Intercept Function.prototype.toString for OUR patches only.
  // If the main stealth script already installed a toString override,
  // chain through it — our WeakSet simply won't match functions we
  // didn't register, so the call falls through transparently.
  var _prevToString = Function.prototype.toString;
  Function.prototype.toString = _mkNative(function toString() {
    if (_nativeFns.has(this)) {
      var _n = _nativeFnNames.has(this) ? _nativeFnNames.get(this) : (this.name || '');
      return 'function ' + _n + '() { [native code] }';
    }
    return _prevToString.call(this);
  }, 'toString');

  // ── 1. performanceChecker: console.table timing neutralization ────
  // devtools-detector compares console.table(largeArray) vs
  // console.log(largeArray) execution time.  Under CDP Runtime.enable,
  // console.table incurs extra formatting/serialization overhead.
  // Replacing it with console.log makes both paths identical in cost.
  // devtools-detector caches console.table at module-load time via
  // cacheConsoleMethod('table'), so this must run before page scripts.
  var _origLog = console.log;
  console.table = _mkNative(function table() {
    return _origLog.apply(console, arguments);
  }, 'table');

  // ── 1b. CDP-attach detection via console.<m>(error) (R5-lite) ──
  // When CDP is attached, any console method that receives an Error triggers
  // Runtime.consoleAPICalled, which serializes args — for an Error this calls
  // `.stack` getter. Detection libs (e.g. deviceandbrowserinfo
  // `isAutomatedWithCDP`) install a getter proxy on `error.stack` and watch
  // it fire. Defense: pre-stringify any Error before the underlying console
  // method runs, so CDP never sees the live Error object. Normal logging of
  // strings/numbers/objects is unaffected — only Error args are coerced.
  ['log', 'debug', 'info', 'warn', 'error', 'trace'].forEach(function (m) {
    try {
      var _orig = console[m];
      if (typeof _orig !== 'function') return;
      console[m] = _mkNative(function () {
        var args = new Array(arguments.length);
        for (var i = 0; i < arguments.length; i++) {
          var a = arguments[i];
          args[i] = (a instanceof Error) ? (a.name + ': ' + a.message) : a;
        }
        return _orig.apply(console, args);
      }, m);
    } catch (_) {}
  });

  // ── 2. devtoolsFormatterChecker: freeze devtoolsFormatters ────────
  // devtools-detector registers a custom formatter whose header() fires
  // when CDP serialises console.log output.  Make the property a no-op
  // accessor so the formatter array can never be installed.
  try {
    Object.defineProperty(window, 'devtoolsFormatters', {
      get: _mkNative(function () { return undefined; }, ''),
      set: _mkNative(function () {}, ''),
      configurable: false,
    });
  } catch (_) {}

  // ── 3. debuggerChecker: Function constructor interception ─────────
  // devtools-detector creates debugger-bearing functions dynamically via
  //   (() => {}).constructor('debugger')()
  // Intercept the Function constructor to strip the debugger keyword so
  // the constructed function body is empty (executes instantly, <1 ms).
  // The fallback raw `debugger;` in the catch block is handled at the
  // CDP level (Debugger.setSkipAllPauses).
  var _OrigFunction = Function;
  Function = _mkNative(function Function() {
    var args = [];
    for (var i = 0; i < arguments.length; i++) {
      var a = arguments[i];
      args.push(typeof a === 'string' ? a.replace(/\\bdebugger\\b/g, '') : a);
    }
    return _OrigFunction.apply(this, args);
  }, 'Function');
  Function.prototype = _OrigFunction.prototype;
  Object.defineProperty(Function.prototype, 'constructor', {
    value: Function, writable: true, configurable: true,
  });
  try { Object.setPrototypeOf(Function, Object.getPrototypeOf(_OrigFunction)); } catch (_) {}
  try { Object.defineProperty(Function, 'length', Object.getOwnPropertyDescriptor(_OrigFunction, 'length')); } catch (_) {}
  try { Object.defineProperty(Function, 'name', { value: 'Function', configurable: true }); } catch (_) {}
})();
"""


# ========== Chrome Disabled Components (browser-use/profile.py:29-78) ==========
CHROME_DISABLED_COMPONENTS: List[str] = [
    "AcceptCHFrame",
    "AutoExpandDetailsElement",
    "AvoidUnnecessaryBeforeUnloadCheckSync",
    "CertificateTransparencyComponentUpdater",
    "DestroyProfileOnBrowserClose",
    "DialMediaRouteProvider",
    "ExtensionManifestV2Disabled",
    "GlobalMediaControls",
    "HttpsUpgrades",
    "ImprovedCookieControls",
    "LazyFrameLoading",
    "LensOverlay",
    # "MediaRouter" deliberately absent - see FINGERPRINT_VISIBLE_FEATURES.
    "PaintHolding",
    "ThirdPartyStoragePartitioning",
    "Translate",
    "AutomationControlled",
    "BackForwardCache",
    "OptimizationHints",
    "ProcessPerSiteUpToMainFrameThreshold",
    "InterestFeedContentSuggestions",
    "CalculateNativeWinOcclusion",
    "HeavyAdPrivacyMitigations",
    "PrivacySandboxSettings4",
    "AutofillServerCommunication",
    "CrashReporting",
    "OverscrollHistoryNavigation",
    "InfiniteSessionRestore",
    "ExtensionDisableUnsupportedDeveloper",
    "ExtensionManifestV2Unsupported",
    # Disable the built-in PDF viewer so PDF links trigger a file download instead
    # of opening an in-browser viewer that the agent cannot interact with.
    "ChromePDF",
]

# ========== Features that must stay enabled under stealth ==========
# Disabling these changes behaviour a page can observe, and the change is itself
# the signature of an automation launcher (Playwright disables all of them by
# default), so they are stripped from the merged --disable-features flag in
# every mode, whichever list they came from.
#
# - MediaRouter: without it the Presentation API answers differently -
#   `new PresentationRequest(url).start()` rejects at once with
#   "NotFoundError: No screens found." (real Chrome leaves it pending) and
#   `.reconnect(id)` rejects with "Error joining route: No matching route"
#   (real Chrome: "Route not found"). Fingerprint Pro's bot detection keys on
#   it: with nothing but `--disable-features=MediaRouter` added, an otherwise
#   untouched system Chrome is classified as `bad` bot
#   (`chromium_automation`) and demo.fingerprint.com/web-scraping blocks it.
FINGERPRINT_VISIBLE_FEATURES: frozenset = frozenset({"MediaRouter"})


def _merge_disabled_features(*feature_lists: List[str]) -> List[str]:
    """Merge --disable-features lists in order, dropping duplicates and
    anything in FINGERPRINT_VISIBLE_FEATURES."""
    merged = dict.fromkeys(f for features in feature_lists for f in features)
    return [f for f in merged if f not in FINGERPRINT_VISIBLE_FEATURES]


# ========== Chrome Default Args (browser-use/profile.py:118-186) ==========
CHROME_STEALTH_ARGS: List[str] = [
    "--disable-field-trial-config",
    "--disable-background-networking",
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-back-forward-cache",
    "--disable-breakpad",
    "--disable-client-side-phishing-detection",
    "--disable-component-extensions-with-background-pages",
    "--disable-component-update",
    "--no-default-browser-check",
    "--disable-hang-monitor",
    "--disable-ipc-flooding-protection",
    "--disable-popup-blocking",
    "--disable-prompt-on-repost",
    "--disable-renderer-backgrounding",
    "--metrics-recording-only",
    "--no-first-run",
    "--no-service-autorun",
    "--export-tagged-pdf",
    "--disable-search-engine-choice-screen",
    "--unsafely-disable-devtools-self-xss-warnings",
    "--disable-sync",
    "--allow-legacy-extension-manifests",
    "--allow-pre-commit-input",
    "--disable-blink-features=AutomationControlled",
    "--log-level=2",
    "--lang=en-US",
    "--disable-focus-on-load",
    "--disable-window-activation",
    "--generate-pdf-document-outline",
    "--no-pings",
    "--disable-infobars",
    "--hide-crash-restore-bubble",
    "--disable-domain-reliability",
    "--disable-datasaver-prompt",
    "--disable-speech-synthesis-api",
    "--disable-speech-api",
    "--disable-print-preview",
    "--safebrowsing-disable-auto-update",
    "--disable-external-intent-requests",
    "--disable-desktop-notifications",
    "--noerrdialogs",
    "--silent-debugger-extension-api",
    "--disable-extensions-http-throttling",
    "--extensions-on-chrome-urls",
    "--disable-default-apps",
]

# ========== Linux-only Chrome Args ==========
# These flags are only valid on Linux. Applying them on macOS/Windows causes
# "不支持的命令行标记" warnings in the Chrome title bar.
CHROME_LINUX_ONLY_ARGS: List[str] = [
    "--disable-dev-shm-usage",       # /dev/shm is Linux-specific shared memory
    "--ash-no-nudges",               # ChromeOS Ash shell only
    "--suppress-message-center-popups",  # ChromeOS message center only
]

# ========== Chrome Docker Args (browser-use/profile.py:84-94) ==========
CHROME_DOCKER_ARGS: List[str] = [
    "--no-sandbox",
    "--disable-gpu-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--no-xshm",
    "--no-zygote",
    "--disable-site-isolation-trials",
]

# ========== Chrome Disable Security Args (browser-use/profile.py:97-105) ==========
CHROME_DISABLE_SECURITY_ARGS: List[str] = [
    "--disable-site-isolation-trials",
    "--disable-web-security",
    "--disable-features=IsolateOrigins,site-per-process",
    "--allow-running-insecure-content",
    "--ignore-certificate-errors",
    "--ignore-ssl-errors",
    "--ignore-certificate-errors-spki-list",
]

# ========== Chrome Args for Headed Mode (minimal, close to real user Chrome) ==========
# Used when headless_intent=False. Only keep flags that suppress automation UI
# artifacts. Do NOT include --disable-background-networking or other flags that
# alter observable browser behaviour — they create a detectable fingerprint and
# can interfere with Cloudflare Turnstile's challenge AJAX requests.
CHROME_STEALTH_ARGS_HEADED: List[str] = [
    "--disable-blink-features=AutomationControlled",   # removes navigator.webdriver at Blink level
    "--no-first-run",                                   # suppresses first-run wizard
    "--no-default-browser-check",                       # suppresses "set as default" prompt
    "--disable-infobars",                               # removes "Chrome is controlled by automation" bar
    "--hide-crash-restore-bubble",                      # suppresses crash restore dialog
    "--no-service-autorun",                             # avoids background service start-up noise
    "--log-level=2",                                    # suppress noisy console output (same as headless)
    "--disable-search-engine-choice-screen",            # suppresses EU search-engine choice screen
    "--unsafely-disable-devtools-self-xss-warnings",    # suppresses devtools console XSS warning
    "--disable-popup-blocking",                         # allow test/agent pop-ups (consistent with headless)
]

# ========== Chrome Disabled Components for Headed Mode ==========
# Minimal subset: only suppress automation-detection signals and obvious UI noise.
# The full CHROME_DISABLED_COMPONENTS list disables HttpsUpgrades, MediaRouter,
# Translate, etc. — features that real users have enabled.  Disabling them in
# headed mode makes the browser fingerprint deviate detectably from normal Chrome.
CHROME_DISABLED_COMPONENTS_HEADED: List[str] = [
    "AutomationControlled",   # removes Chrome-level webdriver signal (belt-and-suspenders)
    "InfiniteSessionRestore", # suppresses crash-restore dialog
    # BackForwardCache intentionally omitted: real users have bfcache enabled and
    # JS can detect its absence via page lifecycle events. Agent code should handle
    # bfcache restore correctly (re-run get_snapshot after navigation) rather than
    # disabling the feature.
    "ChromePDF",  # disable built-in PDF viewer so PDFs download instead of opening in-browser
]

# ========== Chrome Ignore Default Args (browser-use/profile.py:390-396) ==========
CHROME_IGNORE_DEFAULT_ARGS: List[str] = [
    "--enable-automation",
    "--hide-scrollbars",
    # NOTE: do NOT include "--disable-features=..." here.
    # Chrome's --disable-features is last-wins; we let Playwright add its own flag
    # and then append our combined flag in build_args() so ours wins with the full
    # merged feature set.  A hardcoded string would silently stop matching whenever
    # Playwright updates its feature list.
]

@dataclass
class StealthConfig:
    """Configuration for stealth mode anti-detection.

    All default values align with browser-use defaults.

    Parameters
    ----------
    enabled : bool
        Whether stealth mode is enabled. Default True.
    disable_security : bool
        Whether to disable security features (CORS, etc.). Default False.
        Only enable for trusted sites.
    use_new_headless : bool
        Use full Chromium binary with ``--headless=new`` instead of the
        stripped ``chromium-headless-shell`` binary. Default True.
        Only active when ``enabled=True``, ``headless=True``, and not using
        system Chrome (``channel`` / ``executable_path``).  Set to False to
        restore the old ``chromium-headless-shell`` behaviour.
    in_docker : bool
        Whether running in Docker environment. Auto-detected by default.
    permissions : list[str]
        Browser permissions to grant.
    apply_to_custom_binary : bool
        Launch a user-selected browser (``channel`` / ``executable_path``)
        exactly the way bridgic launches its bundled Chromium: the full
        stealth Chrome flag set, and in headless mode the full binary with
        ``--headless=new``. Default False, which keeps the long-standing
        behaviour of skipping stealth Chrome flags for a user-selected binary.
        Use it to run a patched full Chrome (system Chrome stable, or Chrome
        for Testing's ``chrome`` build) with the same launch fingerprint as the
        bundled Chromium. Not meant for ``chrome-headless-shell``, which is
        always headless and does not take ``--headless=new``.

    Examples
    --------
    # Default stealth config
    >>> config = StealthConfig()

    # Full stealth with security disabled (for testing)
    >>> config = StealthConfig(disable_security=True)
    """

    enabled: bool = True
    disable_security: bool = False
    use_new_headless: bool = True
    """Use full Chromium binary with --headless=new instead of chromium-headless-shell.
    Only active when stealth.enabled=True and headless=True (and not using system Chrome).
    Set to False to restore old chromium-headless-shell behaviour."""
    in_docker: bool = field(default_factory=lambda: sys.platform != "darwin" and os.path.exists("/.dockerenv"))
    permissions: List[str] = field(
        default_factory=lambda: ["clipboard-read", "clipboard-write", "notifications"]
    )
    # Added last so positional StealthConfig(...) calls keep their meaning.
    apply_to_custom_binary: bool = False
    """Launch a user-selected channel/executable_path with the same stealth flags
    and headless handling as the bundled Chromium. For full Chrome binaries only."""


def _get_playwright_disabled_features() -> List[str]:
    """Read Playwright's default disabled-features list from its bundled JS.

    Playwright generates a single ``--disable-features=A,B,C`` flag whose contents
    change between Playwright versions.  Rather than hardcoding it (which becomes
    stale on every Playwright upgrade), we parse it at runtime so our combined flag
    always stays in sync.

    The list's location depends on the Playwright version:

    - <= 1.57: its own module, ``lib/server/chromium/chromiumSwitches.js``
      (``const disabledFeatures = [...].filter(...)``).
    - >= 1.61 (bundled driver): inlined into ``lib/coreBundle.js``
      (``disabledFeatures = [...].filter(Boolean)``).

    Getting this wrong is not cosmetic: bridgic appends its own
    ``--disable-features`` flag, and Chrome honours only the last one, so an
    empty list here silently re-enables every feature Playwright disables
    (e.g. ``ThirdPartyStoragePartitioning``, and redirect fixes that request
    interception depends on). A warning is logged when nothing is found.
    """
    import re as _re
    lib = None
    try:
        import playwright as _pw
        lib = Path(_pw.__file__).parent / "driver" / "package" / "lib"
        for candidate in (lib / "server" / "chromium" / "chromiumSwitches.js", lib / "coreBundle.js"):
            if not candidate.is_file():
                continue
            text = candidate.read_text(encoding="utf-8")
            # The array body: everything between `disabledFeatures = [` (or, on
            # <= 1.57, `disabledFeatures = (assistantMode) => [`) and `].filter`.
            m = _re.search(r'\bdisabledFeatures\s*=[^\[]*\[(.*?)\]\.filter', text, _re.DOTALL)
            if not m:
                continue
            # Drop `// ...` comments first - they sit between entries and can
            # contain quoted words of their own.
            body = _re.sub(r"//[^\n]*", "", m.group(1))
            features = [f for f in _re.findall(r'"([^"]+)"', body) if f]
            if features:
                return features
    except Exception:
        logger.debug("Reading Playwright's disabled-features list failed", exc_info=True)
    logger.warning(
        "Could not read Playwright's default --disable-features list from %s; "
        "bridgic's stealth --disable-features flag will override Playwright's "
        "defaults. Check the Playwright version is supported.",
        lib,
    )
    return []


class StealthArgsBuilder:
    """Builder for stealth Chrome arguments."""

    def __init__(self, config: StealthConfig):
        self.config = config

    def build_args(
        self,
        viewport_width: int = 1600,
        viewport_height: int = 900,
        headless_intent: bool = True,
        locale: Optional[str] = None,
    ) -> List[str]:
        """Build Chrome launch arguments for stealth mode.

        Parameters
        ----------
        viewport_width : int
            Viewport width for window-size arg.
        viewport_height : int
            Viewport height for window-size arg.
        headless_intent : bool
            Whether the user's intent is headless (default True for backward
            compatibility). Controls both the flag set and window visibility:
            - True  (headless): uses full ``CHROME_STEALTH_ARGS`` (50+ flags) to
              mask headless-specific signals, and appends ``--headless=new`` so
              Chrome runs without a visible window.
            - False (headed): uses minimal ``CHROME_STEALTH_ARGS_HEADED`` (~10
              flags) so the browser fingerprint stays close to a real Chrome user.
              ``--headless=new`` is never added.
        locale : str, optional
            Browser locale (e.g. ``"zh-CN"``). Used to set ``--lang=`` in
            headed mode so the flag matches the browser's actual locale.
            Ignored in headless mode (``--lang=en-US`` is baked into
            ``CHROME_STEALTH_ARGS``).

        Returns
        -------
        List[str]
            Chrome command line arguments.
        """
        if not self.config.enabled:
            return []

        if headless_intent:
            # Full stealth args for headless mode (original behaviour).
            args = list(CHROME_STEALTH_ARGS)
            # Override the hardcoded --lang=en-US with the actual locale so
            # that Chrome's Accept-Language header stays consistent with the
            # navigator.languages array patched by the JS init script.
            # Without this, a locale="zh-CN" user would have --lang=en-US
            # (Accept-Language: en-US) but navigator.languages=["zh-CN",…],
            # which is a detectable inconsistency for bot-detection systems.
            if locale:
                lang = locale.replace("_", "-")
                args = [a for a in args if not a.startswith("--lang=")]
                args.append(f"--lang={lang}")
            # Linux-only args (skip on macOS/Windows to avoid "unsupported flag" warnings)
            if sys.platform == "linux":
                args.extend(CHROME_LINUX_ONLY_ARGS)
            # Combine Playwright's disabled features with bridgic's full set.
            # Chrome's --disable-features is last-wins: since our flag is appended
            # after Playwright's default, ours overrides.  Merging ensures we don't
            # accidentally re-enable features that Playwright disables for stability
            # (e.g. AutoDeElevate, RenderDocument added in newer Playwright versions).
            pw_features = _get_playwright_disabled_features()
            combined = _merge_disabled_features(pw_features, CHROME_DISABLED_COMPONENTS)
            args.append(f"--disable-features={','.join(combined)}")
        else:
            # Minimal stealth args for headed mode.
            # Goal: look like a real Chrome user, not an automated browser.
            # Using 50+ disable-* flags in headed mode creates a unique fingerprint
            # that bot-detection (Cloudflare Turnstile etc.) can identify.
            args = list(CHROME_STEALTH_ARGS_HEADED)
            if sys.platform == "linux":
                # Only --disable-dev-shm-usage is relevant on Linux headed;
                # --ash-no-nudges / --suppress-message-center-popups are ChromeOS-only.
                args.append("--disable-dev-shm-usage")
            # Combine Playwright's stability features with bridgic's stealth features
            # into a single --disable-features flag so it wins the last-wins race.
            # This ensures ThirdPartyStoragePartitioning (and other stability features)
            # stay disabled — without it, cross-origin OAuth iframes (Google login)
            # cannot access cookies, causing bot-detection failures.
            pw_features = _get_playwright_disabled_features()
            combined = _merge_disabled_features(pw_features, CHROME_DISABLED_COMPONENTS_HEADED)
            args.append(f"--disable-features={','.join(combined)}")
            # Set --lang from actual locale so it's consistent with navigator.language
            lang = locale.replace("_", "-") if locale else "en-US"
            args.append(f"--lang={lang}")

        # ── Shared args (both modes) ──────────────────────────────────────────
        # Add window size
        args.append(f"--window-size={viewport_width},{viewport_height}")

        # Docker-specific args
        if self.config.in_docker:
            args.extend(CHROME_DOCKER_ARGS)

        # Security disabled args (optional)
        if self.config.disable_security:
            args.extend(CHROME_DISABLE_SECURITY_ARGS)

        # New headless mode: user wants no window + stealth enabled.
        # _browser.py tells Playwright headless=False so it picks the full chromium
        # binary (not headless-shell), then we supply these args so Chrome itself
        # still runs without a visible window via --headless=new.
        # Playwright normally adds --hide-scrollbars / --mute-audio / --blink-settings
        # only when it receives headless=True; we add them explicitly here instead.
        # Only active when headless_intent=True (headed mode never needs --headless=new).
        if headless_intent and self.config.use_new_headless:
            args.extend([
                "--headless=new",
                "--hide-scrollbars",
                "--mute-audio",
                "--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4",
            ])

        return args

    def get_ignore_default_args(self) -> List[str]:
        """Get list of Playwright default args to ignore.

        Returns
        -------
        List[str]
            Args that Playwright adds by default but should be ignored.
        """
        if not self.config.enabled:
            return []
        return list(CHROME_IGNORE_DEFAULT_ARGS)

    def get_context_options(self) -> Dict[str, Any]:
        """Get stealth-related context options.

        Returns
        -------
        Dict[str, Any]
            Context options for stealth mode.
        """
        if not self.config.enabled:
            return {}

        options: Dict[str, Any] = {
            "permissions": self.config.permissions,
            "accept_downloads": True,
        }
        return options

    def get_init_script(self, locale: Optional[str] = None) -> Optional[str]:
        """Return a JS init script to patch navigator/window properties.

        The script runs in the main world before any page script so that
        property overrides are in place before bot-detection code runs.

        Parameters
        ----------
        locale:
            Browser locale (e.g. ``"zh-CN"``, ``"fr-FR"``). Used to build a
            consistent ``navigator.languages`` array so that
            ``navigator.language === navigator.languages[0]`` (a detectable
            inconsistency when they diverge). When *None*, defaults to
            ``["en-US", "en"]``.

        Returns None when stealth is disabled.
        """
        if not self.config.enabled:
            return None

        # Build navigator.languages from the locale so it matches navigator.language
        if locale:
            normalized = locale.replace("_", "-")
            parts = normalized.split("-")
            base = parts[0]
            langs: list[str] = [normalized]
            if base != normalized:
                langs.append(base)
            # Always include English as fallback unless the locale is already English
            if base.lower() != "en" and "en" not in langs:
                langs.append("en")
        else:
            langs = ["en-US", "en"]

        # Inline the worker stealth body so the Worker-constructor wrapper has
        # something to prepend at construct time (R3 race-proof path).
        worker_body = _STEALTH_WORKER_SCRIPT.replace("__BRIDGIC_WORKER_LANGS__", json.dumps(langs))
        return (
            _STEALTH_INIT_SCRIPT_TEMPLATE
            .replace("__BRIDGIC_LANGS__", json.dumps(langs))
            # JS string literal substitution: must be JSON-encoded (quotes, escapes)
            .replace('"__BRIDGIC_WORKER_STEALTH__"', json.dumps(worker_body))
        )

    def get_anti_devtools_script(self) -> Optional[str]:
        """Return JS to neutralise the devtools-detector library.

        Safe for **both** headless and headed modes — only patches
        ``console.table``, ``window.devtoolsFormatters``, and the
        ``Function`` constructor.  Does NOT touch navigator/window
        properties that would break Cloudflare Turnstile.

        Returns None when stealth is disabled.
        """
        if not self.config.enabled:
            return None
        return _ANTI_DEVTOOLS_DETECTOR_SCRIPT

    def get_worker_init_script(self, locale: Optional[str] = None) -> Optional[str]:
        """JS run in each new Web/Service Worker — closes the main↔worker
        navigator inconsistency that detectors exploit (R3).

        ``locale`` mirrors the main-thread ``navigator.languages`` patch so
        the two sides stay byte-identical.
        """
        if not self.config.enabled:
            return None
        if locale:
            normalized = locale.replace("_", "-")
            base = normalized.split("-")[0]
            langs: list[str] = [normalized]
            if base != normalized:
                langs.append(base)
            if base.lower() != "en" and "en" not in langs:
                langs.append("en")
        else:
            langs = ["en-US", "en"]
        return _STEALTH_WORKER_SCRIPT.replace("__BRIDGIC_WORKER_LANGS__", json.dumps(langs))

def create_stealth_config(
    enabled: bool = True,
    disable_security: bool = False,
    **kwargs: Any,
) -> StealthConfig:
    """Create a stealth configuration.

    Convenience function for creating StealthConfig.

    Parameters
    ----------
    enabled : bool
        Whether stealth mode is enabled.
    disable_security : bool
        Whether to disable security features.
    **kwargs
        Additional StealthConfig parameters.

    Returns
    -------
    StealthConfig
        Configured stealth config.
    """
    return StealthConfig(
        enabled=enabled,
        disable_security=disable_security,
        **kwargs,
    )


__all__ = [
    "StealthConfig",
    "StealthArgsBuilder",
    "create_stealth_config",
    "CHROME_STEALTH_ARGS",
    "CHROME_STEALTH_ARGS_HEADED",
    "CHROME_LINUX_ONLY_ARGS",
    "CHROME_DISABLED_COMPONENTS",
    "CHROME_DISABLED_COMPONENTS_HEADED",
    "CHROME_DOCKER_ARGS",
    "CHROME_DISABLE_SECURITY_ARGS",
    "CHROME_IGNORE_DEFAULT_ARGS",
]

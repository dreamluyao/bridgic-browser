"""
Real-browser coverage for the R3 worker wrapper (headless stealth).

Only blob: / data: Worker and SharedWorker scripts (the detector pattern) are
swapped for a blob: wrapper that runs the worker stealth body first. Workers
loaded from a real URL run untouched - so their relative paths keep working -
and get the body via post-start CDP injection. Service worker registration is
left alone. Every worker kind must still *work*.

Run:
    uv run pytest tests/integration/test_stealth_workers.py -v
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, Iterator

import pytest

from bridgic.browser.session import Browser

pytestmark = pytest.mark.integration

# The worker stealth body defines an own `deviceMemory` on navigator;
# unpatched workers only inherit it from the prototype.
REPORT = (
    "const r={stealth: !!Object.getOwnPropertyDescriptor(navigator,'deviceMemory')};"
)
FILES = {
    "/classic.js": REPORT + "onmessage=()=>postMessage(r);",
    "/module.mjs": "import {r} from './dep.mjs'; onmessage=()=>postMessage(r);",
    "/dep.mjs": "export " + REPORT,
    "/helper.js": REPORT,
    "/classic_helper.js": "importScripts('helper.js'); onmessage=()=>postMessage(r);",
    "/counter.js": "let n=0; onconnect=e=>{n++; const p=e.ports[0]; p.onmessage=()=>p.postMessage(n);};",
    "/sw.js": "self.addEventListener('install',()=>self.skipWaiting());",
}
INLINE = json.dumps(REPORT + "onmessage=()=>postMessage(r);")
PAGE = """<html><body><script>
const T=(p,ms=5000)=>Promise.race([p,new Promise(r=>setTimeout(()=>r('TIMEOUT'),ms))]);
function ask(w){return new Promise(res=>{w.onerror=e=>res('ERROR '+(e.message||'')); w.onmessage=e=>res(e.data); w.postMessage(1);});}
async function run(){
  const src=%(inline)s; const out={}; const cases={
    classic_abs:()=>ask(new Worker(location.origin+'/classic.js')),
    classic_rel:()=>ask(new Worker('classic.js')),
    module_abs:()=>ask(new Worker(location.origin+'/module.mjs',{type:'module'})),
    module_rel:()=>ask(new Worker('module.mjs',{type:'module'})),
    blob:()=>ask(new Worker(URL.createObjectURL(new Blob([src],{type:'text/javascript'})))),
    blob_revoked:()=>{const u=URL.createObjectURL(new Blob([src],{type:'text/javascript'})); const w=new Worker(u); URL.revokeObjectURL(u); return ask(w);},
    module_blob_revoked:()=>{const u=URL.createObjectURL(new Blob([src],{type:'text/javascript'})); const w=new Worker(u,{type:'module'}); URL.revokeObjectURL(u); return ask(w);},
    data:()=>ask(new Worker('data:text/javascript,'+encodeURIComponent(src))),
    classic_helper:()=>ask(new Worker('classic_helper.js')),
    shared_twice:()=>new Promise(res=>{new SharedWorker('counter.js'); setTimeout(()=>{const s=new SharedWorker('counter.js'); s.port.onmessage=e=>res(e.data); s.port.postMessage(1);},300);}),
    service_worker:()=>navigator.serviceWorker.register('/sw.js').then(()=>'registered',e=>'ERROR '+e.message),
    natives:()=>Promise.resolve([Worker, SharedWorker, URL.createObjectURL, URL.revokeObjectURL]
        .map(f=>Function.prototype.toString.call(f)).every(s=>s.includes('[native code]'))),
  };
  for (const [k,f] of Object.entries(cases)) { try { out[k]=await T(f()); } catch(e) { out[k]='THROW '+e.message; } }
  return out;
}
</script></body></html>""" % {"inline": INLINE}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        body = (FILES.get(path) or PAGE).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/javascript" if path in FILES else "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/"
    srv.shutdown()


async def _run(base_url: str, stealth: bool) -> Dict[str, object]:
    async with Browser(headless=True, clear_user_data=True, stealth=stealth) as b:
        await b.navigate_to(base_url)
        return await b._page.evaluate("run()")


WRAPPED = ["blob", "blob_revoked", "module_blob_revoked", "data"]
URL_WORKERS = ["classic_abs", "classic_rel", "module_abs", "module_rel", "classic_helper"]


async def test_every_worker_kind_runs_under_stealth(base_url):
    res = await _run(base_url, stealth=True)
    for case in WRAPPED:  # stealth body ran before the worker's first line
        assert res[case] == {"stealth": True}, (case, res[case])
    for case in URL_WORKERS:  # untouched: runs, relative paths resolve
        assert isinstance(res[case], dict), (case, res[case])
    assert res["shared_twice"] == 2, "SharedWorker instances must stay shared"
    assert res["service_worker"] == "registered"
    assert res["natives"] is True


async def test_baseline_without_stealth(base_url):
    res = await _run(base_url, stealth=False)
    for case in WRAPPED + ["classic_helper"]:
        assert isinstance(res[case], dict), (case, res[case])
    assert res["shared_twice"] == 2
    assert res["service_worker"] == "registered"


UA_PROBE = """async function uaProbe(){
  const hev = navigator.userAgentData ? await navigator.userAgentData.getHighEntropyValues(['fullVersionList']) : {};
  return {headless: navigator.userAgent.includes('Headless'),
          brands: (navigator.userAgentData?.brands||[]).map(b=>b.brand).join('|'),
          fvl: (hev.fullVersionList||[]).map(b=>b.brand).join('|')};
}"""
UA_FILES = {
    "/ua_shared.js": UA_PROBE + "onconnect=e=>{const p=e.ports[0]; p.onmessage=async()=>p.postMessage(await uaProbe());};",
    "/ua_sw.js": UA_PROBE + "self.addEventListener('install',()=>self.skipWaiting());"
                 "self.addEventListener('activate',e=>e.waitUntil(clients.claim()));"
                 "self.addEventListener('message',async e=>e.ports[0].postMessage(await uaProbe()));",
}
FILES.update(UA_FILES)
UA_PAGE_JS = UA_PROBE + """
async function uaRun(){
  const out = {page: await uaProbe()};
  const src = await (await fetch('/ua_shared.js')).text();
  out.shared_blob = await new Promise(r=>{const s=new SharedWorker(URL.createObjectURL(new Blob([src],{type:'text/javascript'})));
      s.port.onmessage=e=>r(e.data); s.port.postMessage(1);});
  const reg = await navigator.serviceWorker.register('/ua_sw.js'); await navigator.serviceWorker.ready;
  const ask = () => new Promise(r=>{const ch=new MessageChannel(); ch.port1.onmessage=e=>r(e.data);
      (reg.active||reg.waiting||reg.installing).postMessage(1,[ch.port2]);});
  // Service workers are patched after start (CDP), so allow a short settle.
  for (let i = 0; i < 20; i++) { out.service = await ask(); if (!out.service.headless) break; await new Promise(r=>setTimeout(r,250)); }
  return out;
}"""


async def test_worker_user_agent_matches_page(base_url):
    async with Browser(headless=True, clear_user_data=True) as b:
        await b.navigate_to(base_url)
        await b._page.add_script_tag(content=UA_PAGE_JS)
        res = await b._page.evaluate("uaRun()")
    expected = "Google Chrome|Not_A Brand|Chromium"
    assert res["page"] == {"headless": False, "brands": expected, "fvl": expected}, res["page"]
    for ctx in ("shared_blob", "service"):
        assert res[ctx]["headless"] is False, (ctx, res[ctx])
        assert res[ctx]["brands"] == expected, (ctx, res[ctx])
        assert res[ctx]["fvl"] == expected, (ctx, res[ctx])

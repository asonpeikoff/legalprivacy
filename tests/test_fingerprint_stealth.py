"""What a website can see: the noise browser must read like a real person in a real GUI browser.
Live checks run the real BrowserTransport against a local probe page; unit checks cover the override
and the fingerprint script without a browser."""
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from legalprivacy import fingerprint  # noqa: E402
from legalprivacy.browser import BrowserTransport, browser_support  # noqa: E402
from legalprivacy.fingerprint_audit import audit_browser_values  # noqa: E402
from legalprivacy.identity import Identity  # noqa: E402

PROBE = """async () => {
  const r = {};
  r.webdriver = navigator.webdriver;
  r.ua = navigator.userAgent;
  r.platform = navigator.platform;
  r.vendor = navigator.vendor;
  r.plugins = navigator.plugins.length;
  r.touch = navigator.maxTouchPoints;
  r.cores = navigator.hardwareConcurrency;
  r.memory = navigator.deviceMemory;
  r.hasChrome = typeof window.chrome !== 'undefined' && window.chrome !== undefined;
  r.hasUAD = typeof navigator.userAgentData !== 'undefined' && navigator.userAgentData !== undefined;
  r.screen = [screen.width, screen.height];
  r.inner = [window.innerWidth, window.innerHeight];
  r.outer = [window.outerWidth, window.outerHeight];
  try { r.he = await navigator.userAgentData.getHighEntropyValues(
    ['uaFullVersion', 'fullVersionList', 'platformVersion', 'architecture', 'bitness', 'model']); }
  catch (e) { r.he = {error: String(e)}; }
  const c = document.createElement('canvas'); c.width = 200; c.height = 50;
  const g = c.getContext('webgl2') || c.getContext('webgl');
  if (g) { const ext = g.getExtension('WEBGL_debug_renderer_info');
    r.webgl = ext ? [g.getParameter(ext.UNMASKED_VENDOR_WEBGL), g.getParameter(ext.UNMASKED_RENDERER_WEBGL)]
                  : [g.getParameter(37445), g.getParameter(37446)]; }
  else { r.webgl = null; }
  const c2 = document.createElement('canvas'); c2.width = 100; c2.height = 100;
  const x = c2.getContext('2d'); x.fillStyle = 'rgb(10,20,30)'; x.fillRect(0, 0, 100, 100);
  const hash = (d) => { let h = 2166136261 >>> 0; for (let i = 0; i < d.length; i++) { h ^= d[i]; h = Math.imul(h, 16777619); } return h >>> 0; };
  const d1 = x.getImageData(0, 0, 100, 100).data;
  const d2 = x.getImageData(0, 0, 100, 100).data;
  r.canvasStable = hash(d1) === hash(d2);
  r.canvasHash = hash(d1);
  return r;
}"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><body>probe</body></html>")


def _server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _probe(tr, ident, base):
    tr._ensure()
    s = tr._session(ident)
    tr._doing(s["page"], "noise: probe")      # the tab guard only lets the noise's own moves through
    s["page"].goto(base, wait_until="domcontentloaded", timeout=30000)
    return s["page"].evaluate(PROBE)


def _observed(ident, r):
    he = r.get("he") or {}
    return {"webdriver": r["webdriver"], "ua_full_version": he.get("uaFullVersion"),
            "high_entropy_brands": [(b.get("brand"), b.get("version")) for b in he.get("fullVersionList") or []],
            "platform_version": he.get("platformVersion"), "webgl": tuple(r["webgl"]) if r["webgl"] else None,
            "screen": tuple(r["screen"]), "inner": tuple(r["inner"]), "outer": tuple(r["outer"]),
            "plugins": r["plugins"], "cores": r["cores"], "memory": r["memory"],
            "touch_points": r["touch"], "vendor": r["vendor"],
            "has_chrome": r["hasChrome"], "has_user_agent_data": r["hasUAD"]}


WIN = Identity(id=1, persona="own", user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36", accept_language="en-US,en;q=0.9",
               pace="normal", query_taste=[], chromium=True, mobile=False, platform="Windows")
IPHONE = Identity(id=2, persona="own", user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
                  "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.0 Mobile/15E148 Safari/604.1",
                  accept_language="en-US,en;q=0.9", pace="normal", query_taste=[], chromium=False,
                  mobile=True, platform="iOS", device="iPhone 13")


def test_a_desktop_browser_reads_like_a_real_windows_chrome():
    ok, _ = browser_support()
    if not ok:
        print("    (skipped: no browser)")
        return
    srv, base = _server()
    import random
    tr = BrowserTransport(scale=lambda: 0.08, rng=random.Random(7))
    try:
        r = _probe(tr, WIN, base)
        assert r["webdriver"] is False, "navigator.webdriver is true"
        assert r["canvasStable"], "two reads of one canvas differ"
        assert r["webgl"] is not None, "no WebGL at all"
        assert "SwiftShader" not in r["webgl"][1] and "SwiftShader" not in r["webgl"][0]
        assert r["screen"][0] > r["inner"][0] and r["screen"][1] > r["inner"][1], \
            f"screen {r['screen']} is not bigger than the window {r['inner']}"
        assert r["outer"][0] > r["inner"][0] and r["outer"][1] > r["inner"][1], \
            f"outer {r['outer']} is not bigger than inner {r['inner']}"
        he = r["he"]
        assert he.get("uaFullVersion", "").startswith("159."), he
        assert {b["brand"] for b in he.get("fullVersionList", [])} >= {"Not_A Brand", "Chromium", "Google Chrome"}, he
        assert he.get("platformVersion") == "10.0.0", he
        assert audit_browser_values(WIN, _observed(WIN, r)) == []
    finally:
        tr.close()
        srv.shutdown()


def test_a_claimed_older_chrome_reports_its_own_full_version_not_the_engines():
    """The full version must be the claimed one even when the engine is newer: the DevTools override
    has no uaFullVersion field, so only the fingerprint script can answer it. (CI's Chrome 158 caught
    this: the claimed 159 came back as the engine's 158, while the same test passed here only because
    the local engine happens to be 159 too.)"""
    ok, _ = browser_support()
    if not ok:
        print("    (skipped: no browser)")
        return
    srv, base = _server()
    import dataclasses
    import random
    old = dataclasses.replace(WIN, id=3, user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36")
    tr = BrowserTransport(scale=lambda: 0.08, rng=random.Random(7))
    try:
        r = _probe(tr, old, base)
        he = r["he"]
        assert he.get("uaFullVersion", "").startswith("157."), he
        assert {b["version"] for b in he.get("fullVersionList", [])} == {"8.0.0.0", "157.0.0.0"}, he
        assert audit_browser_values(old, _observed(old, r)) == []
    finally:
        tr.close()
        srv.shutdown()


def test_an_iphone_reads_like_safari_not_chromium():
    ok, _ = browser_support()
    if not ok:
        print("    (skipped: no browser)")
        return
    srv, base = _server()
    import random
    tr = BrowserTransport(scale=lambda: 0.08, rng=random.Random(7))
    try:
        r = _probe(tr, IPHONE, base)
        assert r["vendor"] == "Apple Computer, Inc.", r["vendor"]
        assert not r["hasChrome"], "window.chrome exists on an iPhone"
        assert not r["hasUAD"], "navigator.userAgentData exists on an iPhone"
        assert r["plugins"] == 0, f"{r['plugins']} plugins on a phone"
        assert r["touch"] == 5, f"{r['touch']} touch points on a phone"
        assert (r["cores"], r["memory"]) == (6, 4), (r["cores"], r["memory"])
        assert audit_browser_values(IPHONE, _observed(IPHONE, r)) == []
    finally:
        tr.close()
        srv.shutdown()


def test_two_identities_do_not_share_one_canvas_fingerprint():
    ok, _ = browser_support()
    if not ok:
        print("    (skipped: no browser)")
        return
    srv, base = _server()
    import random
    tr = BrowserTransport(scale=lambda: 0.08, rng=random.Random(7))
    try:
        import dataclasses
        other = dataclasses.replace(WIN, id=99)
        h1 = _probe(tr, WIN, base)["canvasHash"]
        h2 = _probe(tr, other, base)["canvasHash"]
        assert h1 != h2, "two identities present the same canvas fingerprint"
    finally:
        tr.close()
        srv.shutdown()


def test_the_client_hint_override_agrees_with_the_claimed_browser():
    import random
    tr = BrowserTransport(scale=lambda: 0.08, rng=random.Random(7))
    ov = tr._ua_override(WIN, mobile=False, ios=False, lang="en-US")
    md = ov["userAgentMetadata"]
    assert md["uaFullVersion"] == "159.0.0.0"
    assert [b["brand"] for b in md["fullVersionList"]] == [b["brand"] for b in md["brands"]]
    assert md["fullVersionList"][2] == {"brand": "Google Chrome", "version": "159.0.0.0"}
    assert md["platformVersion"] == "10.0.0"
    assert md["architecture"] == "x86" and md["bitness"] == "64"


def test_the_fingerprint_script_covers_the_platform_it_claims():
    p = fingerprint.profile(123, "Linux")
    assert "Direct3D11" not in p["gpu"][1], "a Linux identity claims a Windows Direct3D GPU"
    assert "Calibri" not in fingerprint.FONTS["Linux"]          # Calibri is Windows-only; not in the Linux pool
    assert all(f in fingerprint.FONTS["Linux"] for f in p["hidden_fonts"])
    p = fingerprint.profile(123, "Windows")
    assert "Calibri" not in p["hidden_fonts"], "a Windows identity hides Calibri, which every Windows machine has"
    assert "Direct3D11" in p["gpu"][1]
    js = fingerprint.init_script(123, platform="Windows")
    assert "webdriver" in js and "outerWidth" in js and "Screen.prototype" in js
    assert fingerprint.seed_for(1) != fingerprint.seed_for(2)


def test_the_fingerprint_script_answers_the_high_entropy_hints():
    js = fingerprint.init_script(123, platform="Windows",
                                 hints={"uaFullVersion": "157.0.0.0", "platformVersion": "10.0.0"})
    assert "getHighEntropyValues" in js
    assert "157.0.0.0" in js and "10.0.0" in js
    js_no_hints = fingerprint.init_script(123, platform="Windows")
    assert '"hints": {}' in js_no_hints        # no claim, nothing answered: the real values pass through

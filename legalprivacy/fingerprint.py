"""Browser fingerprint variation for the clearnet browser lane (not Tor Browser: see window_size()).

A fingerprint that never changes is itself an identifier, but one that changes on every page is a tell too. So the
values here come from one random seed per identity (derived from a seed that lasts 8-24 hours, saved in the app
folder) and then rotate with the seed:

  - canvas: tiny per-seed noise on pixel reads (toDataURL, toBlob, getImageData) — stable for the same canvas,
    so two reads of an unchanged canvas agree, the way a real browser's do
  - WebGL: a plausible vendor/renderer pair per seed and per claimed platform, and noise on readPixels
  - fonts: which uncommon fonts report as installed (document.fonts.check) differs per seed, from the claimed
    platform's own font set — never a combination no real machine of that platform has
  - audio: tiny noise on analyser/channel data
  - hardwareConcurrency and deviceMemory: plausible values per seed (phones get phone values, not desktop ones)
  - window size: a non-maximised size per seed (never the screen's full size), nudged by a few pixels each time
  - screen: a monitor size per seed, bigger than the window, with outerWidth/outerHeight following the window
    the way a real window's chrome does

Phones get their own branch: an iPhone identity must not leak Chromium (vendor, window.chrome, userAgentData,
plugins, touch points, desktop hardware) any more than a desktop identity may leak the real engine.

Tor Browser is left alone on purpose: it already makes every user look the same, and a script (or an extension)
that changed its values would be the one thing that told your session apart. For it only the window size varies
(Tor Browser rounds it to standard steps, so the real size is not exposed)."""
from __future__ import annotations

import json
import random
import time
import zlib

from .paths import app_dir

GPUS = {
    # The spoofed GPU must match the claimed platform: a Linux identity with a Direct3D11 string is a tell.
    "Windows": [("Google Inc. (NVIDIA)", "ANGLE (NVIDIA, NVIDIA GeForce GTX 1660 SUPER Direct3D11 vs_5_0 ps_5_0, D3D11)"),
                ("Google Inc. (NVIDIA)", "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
                ("Google Inc. (Intel)", "ANGLE (Intel, Intel(R) UHD Graphics 630 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
                ("Google Inc. (Intel)", "ANGLE (Intel, Intel(R) Iris(R) Xe Graphics Direct3D11 vs_5_0 ps_5_0, D3D11)"),
                ("Google Inc. (AMD)", "ANGLE (AMD, AMD Radeon RX 580 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
                ("Google Inc. (AMD)", "ANGLE (AMD, AMD Radeon(TM) Graphics Direct3D11 vs_5_0 ps_5_0, D3D11)")],
    "Linux": [("Google Inc. (Google)", "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero) (0x0000C0DE)), SwiftShader driver)"),
              ("Google Inc. (Google)", "ANGLE (Google, Vulkan 1.2.0 (SwiftShader Device (Subzero) (0x0000C0DE)), SwiftShader driver)"),
              ("Google Inc. (Google)", "ANGLE (Google, Vulkan 1.3.0 (llvmpipe (LLVM 15.0.7, 256 bits)), SwiftShader driver)")],
    "macOS": [("Google Inc. (Apple)", "ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Version 2.4)"),
              ("Google Inc. (Apple)", "ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Version 2.4)"),
              ("Google Inc. (Apple)", "ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Version 2.4)")],
    "iOS": [("Apple Inc.", "Apple GPU"),
            ("Apple Inc.", "Apple A15 GPU"),
            ("Apple Inc.", "Apple A16 GPU")],
    "Android": [("Qualcomm", "ANGLE (Qualcomm, Adreno (TM) 740, OpenGL ES 3.2)"),
                ("Qualcomm", "ANGLE (Qualcomm, Adreno (TM) 730, OpenGL ES 3.2)"),
                ("Google Inc. (Google)", "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero) (0x0000C0DE)), SwiftShader driver)")],
}
# Fonts a machine of each platform really has. The hidden set is drawn from these, so a hidden font is one a
# real machine could lack — never one every machine of that platform has (Calibri on Windows, for example).
FONTS = {
    "Windows": ["Calibri", "Cambria", "Candara", "Consolas", "Constantia", "Corbel", "Segoe UI", "Tahoma",
                "Trebuchet MS", "Verdana", "Georgia", "Palatino Linotype", "Book Antiqua", "Century Gothic",
                "Franklin Gothic Medium", "Lucida Console", "Gill Sans MT", "Rockwell", "Garamond", "MS Gothic"],
    "macOS": ["Helvetica Neue", "Helvetica", "Menlo", "Monaco", "SF Pro Text", "SF Pro Display", "Times", "Georgia",
              "Palatino", "Courier New", "Arial", "Verdana", "Trebuchet MS", "Lucida Grande", "Geneva", "Avenir",
              "Baskerville", "Didot", "Futura", "Optima"],
    "Linux": ["DejaVu Sans", "DejaVu Serif", "Liberation Sans", "Liberation Serif", "Ubuntu", "Noto Sans",
              "Noto Serif", "FreeSans", "FreeSerif", "Arial", "Times New Roman", "Courier New", "Verdana", "Georgia"],
    "iOS": ["Helvetica Neue", "Helvetica", "Menlo", "Monaco", "SF Pro Text", "SF Pro Display", "Times", "Georgia",
            "Palatino", "Courier New", "Arial", "Verdana", "Trebuchet MS", "Avenir", "Baskerville", "Didot"],
    "Android": ["Roboto", "Noto Sans", "Noto Serif", "DejaVu Sans", "DejaVu Serif", "Liberation Sans",
                "Liberation Serif", "Ubuntu", "Arial", "Times New Roman", "Courier New", "Verdana", "Georgia"],
}
# Fonts that are never hidden: every real machine of that platform has them.
ALWAYS_PRESENT = {"Windows": {"Calibri", "Segoe UI", "Tahoma", "Verdana", "Georgia", "Arial", "Times New Roman"},
                  "macOS": {"Helvetica Neue", "Helvetica", "Times", "Georgia", "Arial", "Verdana"},
                  "Linux": {"DejaVu Sans", "DejaVu Serif", "Liberation Sans", "Liberation Serif"},
                  "iOS": {"Helvetica Neue", "Helvetica", "Times", "Georgia", "Arial", "Verdana"},
                  "Android": {"Roboto", "Noto Sans", "DejaVu Sans", "Liberation Sans"}}
SCREENS = [(1920, 1080), (2560, 1440), (1536, 864), (1440, 900), (1366, 768), (1680, 1050)]


def _state_path():
    return app_dir() / "fingerprint.json"


def seed_state(now: float | None = None, rng: random.Random | None = None) -> dict:
    """The current seed, rotated (with a new random lifetime of 8-24 hours) when it has run out."""
    now = now if now is not None else time.time()
    p = _state_path()
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
        if st.get("until", 0) > now and "seed" in st:
            return st
    except Exception:
        pass
    r = rng or random.SystemRandom()
    st = {"seed": r.getrandbits(48), "until": now + r.uniform(8, 24) * 3600}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(st), encoding="utf-8")
    except OSError:
        pass
    return st


def seed_for(identity_id) -> int:
    """One identity's fingerprint seed: the shared seed mixed with the identity, so two identities (two
    "people") do not present the same canvas, WebGL and font profile."""
    return seed_state()["seed"] ^ zlib.crc32(str(identity_id).encode())


def profile(seed: int, platform: str = "Windows", mobile: bool = False, ios: bool = False) -> dict:
    r = random.Random(seed)
    gpus = GPUS.get(platform) or GPUS["Windows"]
    if mobile:
        cores, memory = (6, 4) if ios else (8, 8)        # an iPhone 13 has 6 cores / 4 GB; a Pixel 7, 8 / 8
    else:
        cores, memory = r.choice([4, 6, 8, 8, 12, 16]), r.choice([4, 8, 8, 16])
    fonts = FONTS.get(platform) or FONTS["Windows"]
    hideable = [f for f in fonts if f not in ALWAYS_PRESENT.get(platform, set())]
    return {"noise": r.randint(1, 2 ** 31 - 1), "gpu": r.choice(gpus), "cores": cores, "memory": memory,
            "hidden_fonts": sorted(r.sample(hideable, min(r.randint(5, 11), len(hideable))))}


def window_size(seed: int, screen: tuple[int, int] | None = None) -> tuple[int, int]:
    """A browser window that is never maximised (never the full screen) and stays the same for this seed."""
    r = random.Random(seed ^ 0x5EED)
    sw, sh = screen or r.choice(SCREENS)
    w = int(sw * r.uniform(0.62, 0.9)) // 8 * 8 + r.choice([0, 8, 16, 24])
    h = int(sh * r.uniform(0.62, 0.86)) // 8 * 8 + r.choice([0, 8, 16, 24])
    return min(w, sw - 40), min(h, sh - 80)


def monitor_size(seed: int, window: tuple[int, int]) -> tuple[int, int]:
    """A monitor bigger than the window: a real browser's screen is the monitor, not the window."""
    r = random.Random(seed ^ 0xBEEF)
    w, h = window
    big = [s for s in SCREENS if s[0] > w and s[1] > h] or SCREENS
    return r.choice(big)


def init_script(seed: int, *, mobile: bool = False, ios: bool = False, platform: str = "Windows",
                window: tuple[int, int] | None = None, screen: tuple[int, int] | None = None,
                hints: dict | None = None) -> str:
    """The fingerprint a page sees, as a script that runs before any page script.

    `hints` is the claimed high-entropy client hints (uaFullVersion, fullVersionList, platformVersion,
    architecture, bitness, model) for a Chromium identity. They cannot come from the DevTools user-agent
    override: `uaFullVersion` is not a field of that override, so without this script a page asking for
    the high-entropy values would see the real engine's version behind the claimed user agent (CI's
    Chrome 158 caught this: the claimed 159 came back as the engine's 158). The script answers the
    hints itself instead. Safari and Firefox identities get no hints: Safari sends none at all, and
    Firefox's userAgentData must not be answered with Chrome's values."""
    p = profile(seed, platform, mobile, ios)
    sw, sh = screen or monitor_size(seed, window or window_size(seed))
    extra = json.dumps({"p": p, "screen": [sw, sh], "mobile": mobile, "ios": ios, "hints": hints or {}})
    return ("(() => { const X = " + extra + "; const P = X.p;\n" + """
let s = P.noise >>> 0; const rnd = () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
const def = (o, k, v) => { try { Object.defineProperty(o, k, { get: () => v, configurable: true }); } catch (e) {} };
def(Navigator.prototype, 'webdriver', false); def(navigator, 'webdriver', false);
def(Navigator.prototype, 'hardwareConcurrency', P.cores); def(Navigator.prototype, 'deviceMemory', P.memory);
def(navigator, 'hardwareConcurrency', P.cores); def(navigator, 'deviceMemory', P.memory);
// The high-entropy hints are answered here, not by the DevTools override, which has no uaFullVersion
// field: a page asking for them would otherwise read the real engine's version. Values the page did
// not ask for, and hints the identity does not claim, pass through untouched. The patch goes on the
// PROTOTYPE, not the instance: every navigator.userAgentData access returns a fresh object, so a
// property defined on one instance would never be seen again.
if (X.hints && Object.keys(X.hints).length && typeof NavigatorUAData !== 'undefined' && NavigatorUAData.prototype) {
  try {
    const _origHE = NavigatorUAData.prototype.getHighEntropyValues;
    const H = X.hints;
    const spoofed = function (hints) { return _origHE.call(this, hints).then(real => {
      const out = Object.assign({}, real);
      for (const k of (hints || [])) { if (k in H) out[k] = H[k]; }
      return out; }); };
    try { Object.defineProperty(spoofed, 'name', { value: 'getHighEntropyValues' }); } catch (e) {}
    spoofed.toString = () => 'function getHighEntropyValues() { [native code] }';
    Object.defineProperty(NavigatorUAData.prototype, 'getHighEntropyValues', { value: spoofed, configurable: true });
  } catch (e) {}
}
const flip = (d) => { let h = 2166136261 >>> 0; for (let i = 0; i < d.length; i += 4096) { h ^= d[i]; h = Math.imul(h, 16777619); }
  h ^= P.noise; let s2 = h >>> 0; const r2 = () => { s2 = (s2 * 1664525 + 1013904223) >>> 0; return s2 / 4294967296; };
  for (let i = 0; i < d.length; i += 4 * 97) { d[i] = d[i] ^ (r2() < 0.5 ? 1 : 0); } return d; };
// Each patch is guarded on its own: one browser refusing a patch must not stop the rest of the
// script (and the phone branch below it) from running.
let gid = null;
try { gid = CanvasRenderingContext2D.prototype.getImageData;
  CanvasRenderingContext2D.prototype.getImageData = function (...a) { const r = gid.apply(this, a); flip(r.data); return r; };
} catch (e) {}
try { for (const k of ['toDataURL', 'toBlob']) { const o = HTMLCanvasElement.prototype[k];
  HTMLCanvasElement.prototype[k] = function (...a) { try { const c = this.getContext('2d'); if (gid && c && this.width && this.height) { const d = gid.call(c, 0, 0, Math.min(this.width, 16), Math.min(this.height, 16)); flip(d.data); c.putImageData(d, 0, 0); } } catch (e) {} return o.apply(this, a); }; }
} catch (e) {}
try { for (const C of [window.WebGLRenderingContext, window.WebGL2RenderingContext]) { if (!C) continue;
  const gp = C.prototype.getParameter;
  C.prototype.getParameter = function (p) { if (p === 37445) return P.gpu[0]; if (p === 37446) return P.gpu[1]; return gp.call(this, p); };
  const rp = C.prototype.readPixels;
  C.prototype.readPixels = function (...a) { rp.apply(this, a); const b = a[6]; if (b && b.length) flip(b); }; }
} catch (e) {}
if (window.AnalyserNode) { const f = AnalyserNode.prototype.getFloatFrequencyData;
  AnalyserNode.prototype.getFloatFrequencyData = function (arr) { f.call(this, arr); for (let i = 0; i < arr.length; i += 13) arr[i] += (rnd() - 0.5) * 1e-4; }; }
if (document.fonts && document.fonts.check) { const fc = document.fonts.check.bind(document.fonts);
  document.fonts.check = function (spec, text) { for (const f of P.hidden_fonts) { if (String(spec).includes(f)) return false; } return fc(spec, text); }; }
// The screen is the monitor, not the window; the outer size follows the window the way a real window's chrome does.
try { const scr = window.screen;
  Object.defineProperty(Screen.prototype, 'width', { get: () => X.screen[0], configurable: true });
  Object.defineProperty(Screen.prototype, 'height', { get: () => X.screen[1], configurable: true });
  Object.defineProperty(Screen.prototype, 'availWidth', { get: () => X.screen[0], configurable: true });
  Object.defineProperty(Screen.prototype, 'availHeight', { get: () => (X.mobile ? X.screen[1] : X.screen[1] - 40), configurable: true });
  Object.defineProperty(Screen.prototype, 'colorDepth', { get: () => 24, configurable: true });
  if (X.mobile) {
    Object.defineProperty(window, 'outerWidth', { get: () => X.screen[0], configurable: true });
    Object.defineProperty(window, 'outerHeight', { get: () => X.screen[1], configurable: true });
  } else {
    Object.defineProperty(window, 'outerWidth', { get: () => window.innerWidth + 16, configurable: true });
    Object.defineProperty(window, 'outerHeight', { get: () => window.innerHeight + 85, configurable: true });
  }
} catch (e) {}
if (X.mobile) {
  // Both the prototype and the navigator itself: a prototype property a browser refuses to
  // redefine must not leave the real value visible (CI's Chrome 158 kept reporting Google Inc.).
  def(Navigator.prototype, 'maxTouchPoints', 5); def(navigator, 'maxTouchPoints', 5);
  const noPlugins = { length: 0, item: () => null, namedItem: () => null, refresh: () => {} };
  def(Navigator.prototype, 'plugins', noPlugins); def(Navigator.prototype, 'mimeTypes', noPlugins);
  def(navigator, 'plugins', noPlugins); def(navigator, 'mimeTypes', noPlugins);
  if (X.ios) {   // Safari has no window.chrome and no userAgentData at all; Chromium must not show them either.
    def(Navigator.prototype, 'vendor', 'Apple Computer, Inc.'); def(navigator, 'vendor', 'Apple Computer, Inc.');
    const gone = (o, k) => { try { return delete o[k]; } catch (e) { return false; } };
    if (!gone(Navigator.prototype, 'userAgentData')) {
      try { Object.defineProperty(Navigator.prototype, 'userAgentData', { get: () => undefined, configurable: true }); } catch (e) {}
    }
    if (!gone(window, 'chrome')) {
      try { Object.defineProperty(window, 'chrome', { value: undefined, configurable: true }); } catch (e) {}
    }
  }
}
})();""")

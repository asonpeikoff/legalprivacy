"""Real-browser transport: a genuine Chrome/Edge/Chromium driven like a person.

Why: a non-browser HTTPS client fetches HTML only — no JavaScript, images or CSS, no
scrolling, and a TLS/HTTP2 fingerprint that is not a browser's no matter what
User-Agent it claims. Sites (and anyone watching traffic) can tell. Driving a
real browser gives the real network fingerprint plus everything HumanDriver does:
scrolling, reading pauses, mouse movement, clicking/tapping results, the
occasional file download (fetched and discarded, never written to disk).

Desktop personas use the browser's own, honest User-Agent (no spoofing, so the
header, JS navigator and TLS all agree). Mobile personas (~25%) get touch
emulation, a phone viewport and an Android UA built from the browser's real
major version, with matching client-hint metadata.

Optional: needs the `playwright` Python package and a Chromium-family browser.
If either is missing, legalPrivacy falls back to fetching without a browser (still HTTPS).
"""
from __future__ import annotations

import glob
import itertools
import json
import os
import random
import re
import shutil
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from collections.abc import Callable

from .useragents import DEFAULT_DEVICE, MOBILE_DEVICES
from .humanize import HumanDriver, lognormal_clipped
from .transports import ClearnetTransport, HitResult, Target, Transport
from .paths import getenv

MULTI_TAB = True        # set from Settings (extras.multi_tab)
DESKTOP_VIEWPORTS = [((1920, 1080), 30), ((1536, 864), 14), ((1366, 768), 12), ((1440, 900), 9),
                     ((1280, 720), 8), ((2560, 1440), 7), ((1600, 900), 6), ((1280, 800), 5)]
MOBILE_VIEWPORTS = [((390, 844), 3.0, 30), ((412, 915), 2.625, 25), ((393, 873), 2.75, 20), ((360, 800), 3.0, 15)]
MOBILE_SHARE = 0.25
# The first is what present Chromium listens to (measured: without it, packets left past the proxy); the second, older ones.
NO_WEBRTC_AROUND_PROXY = ["--webrtc-ip-handling-policy=disable_non_proxied_udp",
                          "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]
DOWNLOAD_EXT = (".pdf", ".zip", ".epub", ".csv", ".xlsx", ".docx", ".mp3")
MAX_DOWNLOAD = 8_000_000


def find_browser() -> str | None:
    """Locate a Chromium-family browser executable on this machine."""
    env = getenv("BROWSER")
    if env and Path(env).exists():
        return env
    cands: list[str] = []
    if sys.platform == "win32":
        for base in (os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                     os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
                     os.environ.get("LOCALAPPDATA", "")):
            cands += [rf"{base}\Google\Chrome\Application\chrome.exe",
                      rf"{base}\Microsoft\Edge\Application\msedge.exe",
                      rf"{base}\BraveSoftware\Brave-Browser\Application\brave.exe",
                      rf"{base}\Chromium\Application\chrome.exe"]
    elif sys.platform == "darwin":
        cands += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                  "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
                  "/Applications/Chromium.app/Contents/MacOS/Chromium"]
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                     "microsoft-edge", "microsoft-edge-stable", "brave-browser"):
            p = shutil.which(name)
            if p:
                cands.append(p)
    # Playwright-managed Chromium (e.g. after `python -m playwright install chromium`)
    pw = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or str(
        Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright" if sys.platform == "win32"
        else Path.home() / ("Library/Caches/ms-playwright" if sys.platform == "darwin" else ".cache/ms-playwright"))
    for pat in ("chromium-*/chrome-linux*/chrome", "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
                "chromium-*/chrome-win*/chrome.exe"):
        cands += sorted(glob.glob(os.path.join(pw, pat)), reverse=True)
    for c in cands:
        if c and Path(c).exists():
            return c
    return None


def find_playwright_firefox() -> str | None:
    """Playwright's own Firefox build (installed with `python -m playwright install firefox`).
    Playwright cannot drive an ordinary Firefox install, only this build."""
    bases = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")]
    home = Path.home()
    if sys.platform == "win32":
        bases.append(os.path.join(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")), "ms-playwright"))
        pats = ["firefox-*/firefox/firefox.exe"]
    elif sys.platform == "darwin":
        bases.append(str(home / "Library" / "Caches" / "ms-playwright"))
        pats = ["firefox-*/firefox/Nightly.app/Contents/MacOS/firefox"]
    else:
        bases.append(str(home / ".cache" / "ms-playwright"))
        pats = ["firefox-*/firefox/firefox"]
    for base in filter(None, bases):
        for pat in pats:
            hits = sorted(glob.glob(os.path.join(base, pat)))
            if hits:
                return hits[-1]
    return None


def chromium_name(exe: str | None) -> str:
    """A person's name for a Chromium-family program: "Chrome", "Edge", "Brave" or "Chromium"."""
    low = Path(str(exe or "")).name.lower()
    full = str(exe or "").lower()
    if "edge" in low:
        return "Edge"
    if "brave" in low:
        return "Brave"
    if "google" in low or ("chrome" in low and "chromium" not in full and "ms-playwright" not in full):
        return "Chrome"
    return "Chromium"


def describe_transport(tr) -> dict:
    """What the noise browser really is right now: {"engines": [...], "hidden": bool, "note": str}.
    Used for the dashboard's browser line, so it names the browsers in use, not the first one found on disk."""
    if tr is None:
        return {"engines": [], "hidden": True, "note": ""}
    fn = getattr(tr, "describe", None)
    if callable(fn):
        try:
            return fn()
        except Exception:
            pass
    return {"engines": [], "hidden": bool(getattr(tr, "headless", True)), "note": ""}


def browser_summary(now: dict) -> str:
    """One plain line for the dashboard: which browsers, and whether their windows are hidden."""
    eng = list(now.get("engines") or [])
    if not eng:
        return "no real browser (pages are fetched without one)"
    names = eng[0] if len(eng) == 1 else ", ".join(eng[:-1]) + " and " + eng[-1]
    where = ("in a hidden window (headless: nothing shows on screen)" if now.get("hidden")
             else "in a real window kept off the screen" if now.get("offscreen") else "in a window you can see")
    note = f". Note: {now['note']}" if now.get("note") else ""
    return f"{names}, {where}{note}"


def playwright_problem() -> str:
    """Why Playwright can't be used here, or "". A distribution may package its Python half and its Node half separately,
    and then the second can be missing or of another version, which only shows when a browser is started."""
    try:
        import playwright  # noqa: F401
    except ImportError:
        return "Python package 'playwright' is not installed (pip install playwright)"
    try:
        from playwright._impl._driver import compute_driver_executable
        drv = compute_driver_executable()
        files = [Path(str(x)) for x in (drv if isinstance(drv, (tuple, list)) else [drv])]
        missing = next((f for f in files if not f.exists()), None)
        if missing:
            return f"Playwright's driver is missing ({missing})"
        if str(files[-1]).startswith("/usr/share/nodejs/"):
            from playwright._repo_version import version
            for pkg in (files[-1].parent.parent / "playwright-core" / "package.json", files[-1].parent / "package.json"):
                if pkg.exists():
                    node = str(json.loads(pkg.read_text(encoding="utf-8")).get("version", ""))
                    if node.split(".")[:2] != str(version).split(".")[:2]:
                        return f"Playwright's driver is version {node}, but its Python package is {version}"
                    break
    except Exception:
        return ""                                  # laid out some other way: starting it will tell
    return ""


def browser_support() -> tuple[bool, str]:
    """(available, human-readable reason)."""
    why = playwright_problem()
    if why:
        return False, why
    exe = find_browser()
    if not exe:
        return False, "No Chrome, Edge, Brave or Chromium found on this computer"
    return True, exe


class PlaywrightActuator:
    """Adapts a Playwright page to HumanDriver's Actuator protocol."""

    def __init__(self, page, mobile: bool, stop: threading.Event | None, cdp=None):
        self.page, self.mobile, self._stop, self.cdp = page, mobile, stop, cdp

    def viewport(self) -> tuple[int, int]:
        v = self.page.viewport_size or {"width": 1280, "height": 720}
        return v["width"], v["height"]

    # Many sites scroll an inner container instead of the page itself; measure whichever
    # element really scrolls, or depth would read 0%.
    _SCROLLER_JS = """() => {
      const se = document.scrollingElement || document.documentElement;
      if (se.scrollHeight > innerHeight + 40) return [se.scrollTop, se.scrollHeight];
      let best = null, bh = 0;
      for (const el of document.querySelectorAll('main, article, div, section')) {
        if (el.clientHeight < innerHeight * 0.5 || el.scrollHeight <= el.clientHeight + 40) continue;
        const oy = getComputedStyle(el).overflowY;
        if ((oy === 'auto' || oy === 'scroll') && el.scrollHeight > bh) { best = el; bh = el.scrollHeight; }
      }
      return best ? [best.scrollTop, best.scrollHeight] : [se.scrollTop, se.scrollHeight];
    }"""

    def _scroller(self) -> tuple[float, int]:
        try:
            y, hgt = self.page.evaluate(self._SCROLLER_JS)
            return float(y), int(hgt)
        except Exception:
            return 0.0, 0

    def page_height(self) -> int:
        return self._scroller()[1]

    def scroll_y(self) -> float:
        return self._scroller()[0]

    def move(self, x: float, y: float) -> None:
        self.page.mouse.move(x, y)

    def wheel(self, dy: float) -> None:
        self.page.mouse.wheel(0, dy)

    def swipe(self, dy: float) -> None:
        """A finger drag (real touch events; Chrome adds its own fling momentum)."""
        if self.cdp is None:
            self.page.mouse.wheel(0, dy)
            return
        w, h = self.viewport()
        x = w * random.uniform(0.35, 0.7)
        travel = max(-h * 0.7, min(h * 0.7, dy * random.uniform(0.55, 0.8)))
        if abs(travel) < 60:          # a very short finger movement would count as a tap on whatever is there
            travel = 60 if travel >= 0 else -60
        y0 = h * (0.72 if travel > 0 else 0.3) + random.uniform(-30, 30)
        n = random.randint(7, 13)
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y0}]})
        for i in range(1, n + 1):
            t = i / n
            t = t * t * (3 - 2 * t)
            self.cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [
                {"x": x + random.uniform(-2, 2) + 6 * t, "y": y0 - travel * t}]})
            self.page.wait_for_timeout(random.uniform(10, 22))
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    def sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while not self.stopped():
            left = end - time.monotonic()
            if left <= 0:
                return
            self.page.wait_for_timeout(min(250, left * 1000))

    def select_text(self, x: float, y: float, dx: float) -> bool:
        """Press, drag across a line of plain text, release: only on text, never on a link,
        button or form field, so it can never click anything."""
        try:
            ok = self.page.evaluate(
                "([x, y]) => { const e = document.elementFromPoint(x, y); if (!e) return false;"
                " if (e.closest('a,button,input,select,textarea,label,summary,[onclick],[role=button],[contenteditable]')) return false;"
                " return ['P','SPAN','LI','H1','H2','H3','H4','TD','BLOCKQUOTE','ARTICLE','DIV'].includes(e.tagName)"
                " && (e.innerText || '').trim().length > 40; }", [x, y])
            if not ok:
                return False
            m = self.page.mouse
            m.down()
            for i in range(1, 9):
                m.move(x + dx * i / 8, y + (i % 3 - 1) * 0.6)
                time.sleep(0.03)
            m.up()
            return True
        except Exception:
            return False

    def stopped(self) -> bool:
        return bool(self._stop and self._stop.is_set())


def host_listed(host: str, hosts) -> bool:
    """True when the host, or a domain it belongs to, is on the list (a set of lower-case names)."""
    if not hosts or not host:
        return False
    parts = host.lower().strip(".").split(".")
    return any(".".join(parts[i:]) in hosts for i in range(len(parts) - 1))


def _site(host: str) -> str:
    """The site a host belongs to: news.example.co.uk -> example.co.uk, www.google.com -> google.com."""
    labels = (host or "").lower().strip(".").split(".")
    if len(labels) <= 2:
        return ".".join(labels)
    two = ".".join(labels[-2:])
    if labels[-2] in ("co", "com", "org", "net", "ac", "gov", "edu") and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return two


def _born_file(jar: Path) -> Path:
    return jar.with_suffix(".born")


def _jar_born(jar: Path) -> tuple[float, float | None]:
    """(when this cookie jar was first created, its own lifetime in seconds if one was drawn).
    The wipe counts from creation, not from the last save."""
    try:
        parts = _born_file(jar).read_text().split()
        return float(parts[0]), (float(parts[1]) if len(parts) > 1 else None)
    except (OSError, ValueError, IndexError):
        return time.time(), None


# Only a plain "I am 18 or older / Enter" button is pressed, never a link away or a proof-of-age step.
ADULT_PAGE_JS = """(play) => {
  const yes = /^(yes,? ?)?(i('| a)?m (over |at least )?18|enter$|enter (site|here|now)|over 18|18\\+ ?enter)/i;
  const no = /under|not |exit|leave|verify|upload|scan|log ?in|sign/i;
  const b = [...document.querySelectorAll('button, a, input[type=button], input[type=submit]')].find(e => {
    const t = (e.innerText || e.value || '').trim();
    return e.offsetParent && t.length < 45 && yes.test(t) && !no.test(t);
  });
  if (b) b.click();
  for (const v of document.querySelectorAll('video')) v.muted = true;
  if (play) { const v = document.querySelector('video'); if (v) { const p = v.play(); if (p) p.catch(() => {}); } }
}"""


# The link on this page that leads to an address (its path, so a tracking tail does not matter), if one can be seen.
LINK_TO_JS = """(want) => [...document.links].find(a => a.href.includes(want) && a.getClientRects().length) || null"""
PLAY_VIDEO_JS = """() => {
  const v = [...document.querySelectorAll('video')].sort((a, b) => b.clientWidth - a.clientWidth)[0];
  if (!v) return false;
  v.muted = true;
  if (v.paused) { const p = v.play(); if (p) p.catch(() => {}); }
  return !v.paused && v.readyState > 1 && v.currentTime > 0;
}"""
# Nobody is there to close a tab at the right second: the page stops its own video, so nothing plays on for hours.
PAUSE_LATER_JS = """() => { setTimeout(() => { for (const v of document.querySelectorAll('video')) v.pause(); }, %d); }"""
WATCH_BYTES_PER_S = 250_000            # what a playing video is counted as (about 2 Mbit/s): browsers don't tell


def link_path(url: str) -> str:
    """What to look for in the links of a page that leads to `url` ("" = nothing to go by: a site's front page)."""
    p = urllib.parse.urlparse(url)
    path = p.path + (f"?{p.query}" if p.query else "")
    return path if len(path) > 3 else ""


def watch_video(driver: HumanDriver, run: Callable[[str], object], dwell: float) -> tuple[dict, float]:
    """Play the page's video, muted, and look at it for a while. Returns the behaviour notes and how many seconds it goes on
    by itself in this tab while other pages are read (0 = over, or there was no video to play)."""
    playing = False
    for _ in range(12):                                        # the player is often there a few seconds after the page
        try:
            playing = bool(run(PLAY_VIDEO_JS))
        except Exception:
            pass
        if playing or driver.act.stopped():
            break
        driver.act.sleep(1.0)
    if not playing:                                            # blocked, or wants an account: a look at the page, then on
        return {**driver.browse(dwell=min(dwell, driver.rng.uniform(5, 20))), "playing": False}, 0.0
    here = min(dwell, driver.rng.uniform(25, 110))
    left = dwell - here if dwell - here > 30 else 0.0
    if left:
        try:
            run(PAUSE_LATER_JS % int(dwell * 1000))
        except Exception:
            left = 0.0
    return {**driver.watch(here), "playing": True}, left


def video_note(left: float, stats: dict) -> str:
    if not stats.get("playing"):
        return "no video played"
    return f"video goes on in its tab for {left / 60:.0f} min" if left >= 60 else "video"


class BrowserTransport(Transport):
    is_browser = True
    can_watch = True             # a video goes on in its own tab while the next pages are opened in another
    silent = False               # no sound from this browser (set when adult pages are on: a video may start by itself)

    def __init__(self, proxy: str | None = None, headless: bool = True, executable: str | None = None,
                 stop_event: threading.Event | None = None, scale: Callable[[], float] = lambda: 1.0,
                 download_prob: float = 0.03, on_event: Callable[[str, str], None] | None = None,
                 rng: random.Random | None = None, low_data: bool = False, image_prob: float = 0.04,
                 offscreen: bool = False, engine: str = "chromium", cookie_hours: float = 1.0,
                 cookie_vary: bool = True):
        self.cookie_hours = max(0.0, float(cookie_hours or 0))   # 0 = forget cookies when a session ends
        self.cookie_vary = bool(cookie_vary)
        self.member_id = ""  # Set before the first tab. Keep the original paths for the primary person.
        self.engine = engine if engine in ("chromium", "firefox") else "chromium"
        self.offscreen = offscreen and not headless and self.engine == "chromium"
        self.low_data = low_data
        self.image_prob = 0.0 if low_data else image_prob     # no images loaded in low-data mode
        self.proxy, self.headless = proxy, headless
        self.executable = executable or find_browser()
        self.stop_event, self.scale, self.download_prob = stop_event, scale, download_prob
        self.on_event = on_event or (lambda level, msg: None)
        self.rng = rng or random.Random()
        # DoH and anything non-page: the same impersonating transport as the plain lane when
        # curl_cffi is installed, so even the non-page fetches do not carry Python's handshake.
        from .transports import CurlCffiTransport, curl_cffi_available
        self.fallback = (CurlCffiTransport(proxy=proxy) if curl_cffi_available()
                         else ClearnetTransport(proxy=proxy))
        self.dimmed = False
        self._pw = self._browser = None
        self._owner_thread = None          # the thread that started the browser: only it may use it (see _ensure)
        self._ensure_lock = threading.Lock()
        self._sessions: dict[int, dict] = {}               # identity id -> {ctx, page, mobile, cdp}
        self._video: tuple | None = None                   # the session whose tab is playing a video, and until when
        self._contexts: dict[tuple, object] = {}           # desktop / phone model -> browser context (tabs live in it)
        self._our_pages: set = set()
        self._expect_tab = False
        self._tab_seq = 0
        self._tabs: dict[int, object] = {}             # tab number -> page
        self._why: dict[int, str] = {}                  # tab number -> what the noise is doing in it right now
        self._burst_warned: dict[int, float] = {}
        from collections import deque
        self.nav_log = deque(maxlen=400)               # troubleshooting: every address change in every tab
        self._sent_to: dict[int, str] = {}             # tab number -> the site the noise last sent it to
        self.blocked_navs = 0
        # Hosts spreading malware right now (feeds.malware_hosts, abuse.ch URLhaus), set by the controller. A page,
        # frame or script from one of them is refused before it loads, so an ad on an ordinary page cannot pull one in
        # (Chromium engine; see _guard_tab). Ordinary ad and tracker hosts are left alone on purpose: blocking them
        # would hide the noise from the very trackers it is meant to be seen by.
        self.deny_hosts: set | None = None
        self.blocked_bad = 0
        self._major = "0"

    # ── lifecycle ──────────────────────────────────────────────────────────
    def _check_owner(self) -> None:
        """A Playwright browser belongs to the thread that started it: the sync API's driver is tied to that
        thread, and another thread using it does not just fail — it breaks the browser for its own thread too,
        so every later visit says "browser unavailable" until the next start. Say so plainly, before any
        Playwright call is made, so the driver stays usable."""
        from .transports import WrongThreadError
        if self._owner_thread is not None and threading.get_ident() != self._owner_thread:
            raise WrongThreadError("this browser was started on another thread, so it cannot be used from this one; "
                                   "each thread needs its own browser")

    def _ensure(self) -> None:
        if self._browser is not None:
            self._check_owner()
            return
        with self._ensure_lock:                       # two threads must not both start a driver at once
            if self._browser is not None:
                self._check_owner()
                return
            self._ensure_locked()

    def _ensure_locked(self) -> None:
        from playwright.sync_api import sync_playwright
        if self.engine == "firefox":
            # Firefox (Gecko): its own TLS/HTTP fingerprint, the same as people browsing with Firefox.
            self._pw = sync_playwright().start()
            try:
                # A Firefox build without Mozilla's Safe Browsing key gets "400" from its list updates and logs it again and
                # again, so those updates are off for this browser (the lists only protect against bad pages).
                sb_off = {"browser.safebrowsing.malware.enabled": False, "browser.safebrowsing.phishing.enabled": False,
                          "browser.safebrowsing.downloads.enabled": False,
                          "browser.safebrowsing.downloads.remote.enabled": False,
                          "browser.safebrowsing.blockedURIs.enabled": False,
                          "browser.safebrowsing.provider.google.updateURL": "",
                          "browser.safebrowsing.provider.google4.updateURL": "",
                          "browser.safebrowsing.provider.google5.updateURL": ""}
                # No side-effect lookups: the noise browser must not prefetch DNS or pages for links on a
                # noise page, or speculatively connect to address-bar suggestions — those lookups would go
                # out for hosts the noise did not choose to visit (same set as realfirefox.NOISE_PREFS).
                from .realfirefox import NOISE_PREFS
                sb_off.update(NOISE_PREFS)
                # Firefox's own protections that need no Google key stay on, as in any Firefox: cryptominers and
                # fingerprinting scripts blocked, pop-ups blocked (its lists come from Mozilla, not Safe Browsing).
                sb_off.update({"privacy.trackingprotection.cryptomining.enabled": True,
                               "privacy.trackingprotection.fingerprinting.enabled": True,
                               "dom.disable_open_during_load": True})
                if self.silent:
                    sb_off["media.volume_scale"] = "0.0"
                if self.proxy:                         # no WebRTC around the proxy, and never a direct connection instead
                    sb_off.update({"media.peerconnection.ice.proxy_only": True, "network.proxy.failover_direct": False})
                self._browser = self._pw.firefox.launch(headless=self.headless, firefox_user_prefs=sb_off,
                                                        proxy={"server": self.proxy} if self.proxy else None)
            except Exception:
                self._drop_driver()
                raise
            self._major = (self._browser.version or "0").split(".")[0]
            self._owner_thread = threading.get_ident()
            self.on_event("info", f"Real browser started: Firefox {self._browser.version}"
                                  f" ({'headless' if self.headless else 'visible'})")
            return
        if not self.executable:
            raise RuntimeError("no Chromium-family browser found")
        self._pw = sync_playwright().start()
        args = ["--disable-blink-features=AutomationControlled", "--no-default-browser-check",
                "--no-first-run", "--disable-background-networking",
                "--enable-unsafe-swiftshader"]      # software WebGL: without it there is no WebGL at all headless,
                                                    # and no real desktop Chrome lacks WebGL
        args.append("--log-level=3")                       # the browser's own console chatter (dbus, update checks) stays out of ours
        exe = os.path.basename(str(self.executable or "")).lower()
        if "chromium" in exe or "headless" in exe:
            # A Chromium build has no Google API key, so its Safe Browsing list update is answered with HTTP 400 and
            # retried again and again ("returned a 400 during update request"). Harmless, and Google Chrome / Edge / Brave
            # (which have a key) are left alone because their update is what a real browser does.
            args.append("--safebrowsing-disable-auto-update")
        if self.silent:
            args.append("--mute-audio")
        if self.proxy:                                     # no WebRTC around the proxy: it would show your own address
            args += NO_WEBRTC_AROUND_PROXY
        if self.offscreen:                                 # a real window, placed where no screen is
            args += ["--window-position=-32000,-32000", "--window-size=1366,850"]
        if getenv("NO_SANDBOX") == "1" or (hasattr(os, "geteuid") and os.geteuid() == 0):
            args.append("--no-sandbox")                    # Chromium refuses to sandbox as root
        try:
            self._browser = self._launch_as_itself(args)
        except Exception:
            self._drop_driver()
            raise
        self._major = (self._browser.version or "0").split(".")[0]
        self._owner_thread = threading.get_ident()
        self.on_event("info", f"Real browser started: {Path(self.executable).name} {self._browser.version}"
                              f" ({'headless' if self.headless else 'off-screen window' if self.offscreen else 'visible'})")

    _PLAIN_UA: dict[str, str] = {}       # browser program -> its user agent as people see it (no "Headless")

    def _launch_as_itself(self, args: list[str]):
        """Launch Chromium so that nothing in it can ever say "HeadlessChrome".

        Each tab gets its identity's user agent (_session), but that alone is not enough: service and shared workers
        are not part of any tab and fall back to the browser's own user agent, which names the automation outright in
        a hidden window. So the browser is started with its normal user agent as the fallback."""
        exe = str(self.executable)
        known = self._PLAIN_UA.get(exe)
        b = self._launch_chromium(args + ([f"--user-agent={known}"] if known else []))
        if not self.headless:
            return b
        major = (b.version or "0").split(".")[0]
        if known and f"Chrome/{major}." in known:
            return b
        ua = known or b.new_browser_cdp_session().send("Browser.getVersion")["userAgent"]
        plain = re.sub(r"Chrome/\d+", f"Chrome/{major}", ua.replace("HeadlessChrome/", "Chrome/"))
        b.close()
        self._PLAIN_UA[exe] = plain
        return self._launch_chromium(args + [f"--user-agent={plain}"])

    def _launch_chromium(self, args: list[str]):
        """Launch Chromium. "BrowserType.launch: Target page, context or browser has been closed" means the browser process
        died at once; the reason is in the lines Playwright appends ("Browser logs"), which used to be cut off. Those are
        logged, and the launch is retried with what usually fixes it: no window when there is no display (a server), then
        no sandbox, no GPU and no shared-memory use (small containers). The first launch that works is remembered."""
        proxy = {"server": self.proxy} if self.proxy else None
        has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) or not sys.platform.startswith("linux")
        plan = [(self.headless, list(getattr(self, "_extra_args", [])))]
        if not self.headless and not has_display:
            plan.insert(0, (True, []))                      # a visible browser cannot start with no screen
        plan += [(True, ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"]),
                 (True, ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage", "--single-process", "--no-zygote"])]
        last = None
        for i, (headless, extra) in enumerate(plan):
            use = args + [a for a in extra if a not in args]
            try:
                b = self._pw.chromium.launch(executable_path=self.executable, headless=headless, args=use, proxy=proxy,
                                             ignore_default_args=["--enable-automation"])
                if i:
                    self.on_event("warn", "The browser only started with changed settings "
                                          f"({'no window' if headless != self.headless else 'same window'}"
                                          f"{', ' + ' '.join(extra) if extra else ''}); using those from now on.")
                    self.headless, self._extra_args = headless, extra
                return b
            except Exception as exc:
                last = exc
                why = " ".join(str(exc).split())[:700]
                self.on_event("warn", f"The browser failed to start (try {i + 1} of {len(plan)}): {why}")
        raise last

    def _drop_driver(self) -> None:
        """A failed launch must not leave Playwright's driver process behind: every retry would start another."""
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._pw = self._browser = None

    def describe(self) -> dict:
        name = "Firefox" if self.engine == "firefox" else chromium_name(self.executable)
        return {"engines": [f"the app's own {name}"], "hidden": bool(self.headless), "note": ""}

    def apply_shaping(self, profile) -> None:
        """Take a freshly drawn shaping profile: the browser's own randomness is re-seeded
        for this session, so dwell, mouse and scroll draws differ every session."""
        self.rng = random.Random(profile.seed)

    def close(self) -> None:
        if self._browser is not None and self._owner_thread is not None \
                and threading.get_ident() != self._owner_thread:
            return                 # the thread that started it closes it, when its lane stops
        for s in list(self._sessions.values()):
            self._close_session(s)
        self._sessions.clear()
        for ctx in list(self._contexts.values()):
            try:
                ctx.close()
            except Exception:
                pass
        self._contexts.clear()
        for obj, meth in ((self._browser, "close"), (self._pw, "stop")):
            try:
                if obj:
                    getattr(obj, meth)()
            except Exception:
                pass
        self._browser = self._pw = None

    # ── cookies kept for a while (like a real browser), then wiped ──────────────
    def _jar(self, mobile: bool) -> Path:
        from .paths import app_dir
        # One jar per engine: identities are tabs in one window, and tabs share cookies, like a real person's.
        # (Per-identity jars were tried: they need a context per identity, which breaks the one-window model.)
        folder = app_dir() / "browser" / getattr(self, "member_id", "")
        return folder / f"cookies-{self.engine}-{'mobile' if mobile else 'desktop'}.json"

    def _lifetime(self) -> float:
        """Seconds a new jar lives: the setting, or 60-140% of it when 'vary' is on."""
        base = self.cookie_hours * 3600
        return base * random.uniform(0.6, 1.4) if self.cookie_vary else base

    def _load_jar(self, mobile: bool) -> str | None:
        if not self.cookie_hours:
            return None
        f = self._jar(mobile)
        try:
            born, life = _jar_born(f)
            life = life if life is not None else self.cookie_hours * 3600
            if f.exists() and time.time() - born > life:
                f.unlink(missing_ok=True)
                _born_file(f).unlink(missing_ok=True)
                self.on_event("info", f"Cleared the noise browser's cookies (kept {life / 3600:.1f} hours)")
                return None
            return str(f) if f.exists() else None
        except OSError:
            return None

    def _save_jar(self, s: dict) -> None:
        if not self.cookie_hours:
            return
        try:
            f = self._jar(bool(s.get("mobile")))
            f.parent.mkdir(parents=True, exist_ok=True)
            if not _born_file(f).exists():
                _born_file(f).write_text(f"{int(time.time())} {int(self._lifetime())}")
            s["ctx"].storage_state(path=str(f))
        except Exception:
            pass

    def _close_session(self, s: dict) -> None:
        """An identity retires: close its tab (the browser and its other tabs stay)."""
        self._save_jar(s)
        try:
            s["page"].close()
        except Exception:
            pass

    # Sites sometimes try to open new windows (pop-ups, links with target=_blank). The noise
    # stays in its own tab instead, and anything that opens anyway is closed straight away, so
    # no page ever runs without the identity's user agent.
    _NO_POPUPS_JS = """(() => {
        window.open = function () { return null; };
        document.addEventListener('click', e => {
            const a = e.target && e.target.closest && e.target.closest('a[target]');
            if (a) { a.setAttribute('target', '_self'); }
        }, true);
    })();"""

    def _context(self, key: tuple, make):
        """One browser context per kind of device: desktop, or one phone model. Identities are tabs in it.
        The fingerprint script is NOT added here: it is per identity, so it goes on the tab itself
        (see _session) — one shared script would give every identity the same fingerprint."""
        ctx = self._contexts.get(key)
        if ctx is not None:
            return ctx
        ctx = make()
        ctx.add_init_script(self._NO_POPUPS_JS)
        ours = self._our_pages

        def _stray(pg):
            if not self._expect_tab and pg not in ours:
                try:
                    pg.close()
                except Exception:
                    pass
        ctx.on("page", _stray)
        if self.low_data:              # optional: skip images, video and fonts to save data
            ctx.route("**/*", lambda route: route.abort()
                      if route.request.resource_type in ("image", "media", "font") else route.continue_())
        self._contexts[key] = ctx
        return ctx

    def _new_tab(self, ctx):
        """Open a tab in ctx, registered as ours before it can be mistaken for a pop-up."""
        self._expect_tab = True
        try:
            page = ctx.new_page()
        finally:
            self._expect_tab = False
        self._our_pages.add(page)
        self._tab_seq += 1
        tab = self._tab_seq
        self._tabs[tab] = page
        page.on("close", lambda pg: (self._our_pages.discard(pg), self._tabs.pop(tab, None)))

        def _nav(frame):
            if frame is not page.main_frame:
                return
            url = frame.url
            if not url.startswith("http"):
                return
            self._note_nav(tab, url)
        page.on("framenavigated", _nav)
        return page

    # ── troubleshooting: every address each tab shows, and why it changed ─────────
    def _note_nav(self, tab: int, url: str) -> None:
        now = time.time()
        why = self._why.get(tab) or "the page itself (redirect or script)"
        last = next((n for n in reversed(self.nav_log) if n["tab"] == tab), None)
        if last and last["url"] == url:
            return                                     # the same address again (a page updating itself)
        self.nav_log.append({"ts": now, "tab": tab, "url": url, "why": why})
        recent = [n for n in self.nav_log if n["tab"] == tab and now - n["ts"] <= 3]
        sites = {_site(urllib.parse.urlparse(n["url"]).hostname or "") for n in recent}
        if len(sites) >= 4 and now - self._burst_warned.get(tab, 0) > 30:
            self._burst_warned[tab] = now
            self.on_event("warn", f"Tab {tab} went through {len(sites)} different sites in 3 seconds: "
                          + " → ".join(f"{urllib.parse.urlparse(n['url']).hostname} ({n['why']})" for n in recent))

    def _tab_of(self, page) -> int | None:
        return next((k for k, pg in self._tabs.items() if pg is page), None)

    def _doing(self, page, why: str | None, target_url: str | None = None) -> None:
        """Mark what the noise itself is doing in a tab, so the trace can tell it from the page's own moves.
        While it's set, the tab may go anywhere (redirects of the page it was sent to); once cleared, only
        within the site it's on, or to the site it was sent to."""
        tab = self._tab_of(page)
        if tab is None:
            return
        if why:
            self._why[tab] = why
            if target_url:
                self._sent_to[tab] = _site(urllib.parse.urlparse(target_url).hostname or "")
        else:
            self._why.pop(tab, None)

    def _undressed(self, exc: Exception) -> None:
        """Frames could not take the identity: still never "Headless" (see _launch_as_itself), only less exact. Said once."""
        if not getattr(self, "_undressed_said", False):
            self._undressed_said = True
            self.on_event("warn", "This browser won't let frames from other sites take the identity's user agent "
                                  f"({' '.join(str(exc).split())[:120]}); they send the browser's own version.")

    @staticmethod
    def _dress_children(cdp, override: dict, problem=lambda exc: None) -> None:
        """Give the tab's identity to everything the page starts: frames from other sites (ads, trackers, "are you a
        robot?" checks) and workers run in processes of their own, which the tab's user agent does not reach. Each one is
        held at the start, given the user agent, and only then let go; the same again for whatever it starts itself."""
        seq = itertools.count(1)

        def send(path: list[str], method: str, params: dict | None = None) -> None:
            msg = {"id": next(seq), "method": method, "params": params or {}}
            for sid in reversed(path[1:]):               # a child of a child is reached through its parent
                msg = {"id": next(seq), "method": "Target.sendMessageToTarget",
                       "params": {"sessionId": sid, "message": json.dumps(msg)}}
            cdp.send("Target.sendMessageToTarget", {"sessionId": path[0], "message": json.dumps(msg)})

        attach = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": False}

        def dress(path: list[str]) -> None:
            for method, params in (("Emulation.setUserAgentOverride", override),
                                   ("Network.setUserAgentOverride", override),       # the one workers understand
                                   ("Target.setAutoAttach", attach), ("Runtime.runIfWaitingForDebugger", None)):
                try:
                    send(path, method, params)
                except Exception as exc:
                    if not re.search(r"closed|no session|not found", str(exc), re.I):     # closed already: nothing to dress
                        problem(exc)
                    return

        def message(ev: dict, path: tuple = ()) -> None:
            here = [*path, ev.get("sessionId", "")]
            try:
                m = json.loads(ev.get("message") or "{}")
            except ValueError:
                return
            if m.get("method") == "Target.attachedToTarget":
                dress([*here, m["params"]["sessionId"]])
            elif m.get("method") == "Target.receivedMessageFromTarget":
                message(m["params"], tuple(here))
        cdp.on("Target.attachedToTarget", lambda ev: dress([ev["sessionId"]]))
        cdp.on("Target.receivedMessageFromTarget", message)
        cdp.send("Target.setAutoAttach", attach)

    def _guard_tab(self, page, cdp) -> None:
        """Stop a page from sending its tab somewhere else on its own.

        Some sites (mostly through their ads) redirect the whole tab through a chain of other sites a
        moment after loading, or open an ad when the page is touched. A person would never ask for that,
        so once a page has loaded, the tab may only move within that site (or to the site the noise was
        going to); anything else is blocked and noted in the log. Only page loads are checked, through
        DevTools, so the browser's cache and everything else work as usual."""
        tab = self._tab_of(page)
        try:
            main = cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
        except Exception:
            return

        def paused(ev):
            rid = ev.get("requestId")
            url = (ev.get("request") or {}).get("url", "")
            host = urllib.parse.urlparse(url).hostname or ""
            if host_listed(host, self.deny_hosts):
                # A host spreading malware, usually pulled in by an ad: never loaded, in any frame.
                try:
                    cdp.send("Fetch.failRequest", {"requestId": rid, "errorReason": "BlockedByClient"})
                except Exception:
                    pass
                self.blocked_bad += 1
                self.nav_log.append({"ts": time.time(), "tab": tab, "url": url,
                                     "why": "blocked: a host on the malware list"})
                self.on_event("info", f"Blocked {host}, a host on the malware list "
                                      f"(pulled in by {urllib.parse.urlparse(page.url).hostname})")
                return
            block = False
            if ev.get("resourceType", "Document") == "Document" and ev.get("frameId") == main \
                    and tab not in self._why and url.startswith("http"):
                to = _site(urllib.parse.urlparse(url).hostname or "")
                here = _site(urllib.parse.urlparse(page.url).hostname or "")
                block = bool(to) and to not in (here, self._sent_to.get(tab))
            try:
                if block:
                    # "No content": the browser stays on the page it's on, as if nothing happened
                    cdp.send("Fetch.fulfillRequest", {"requestId": rid, "responseCode": 204, "responseHeaders": []})
                    self.blocked_navs += 1
                    self.nav_log.append({"ts": time.time(), "tab": tab, "url": url,
                                         "why": "blocked: the page tried to send the tab to another site"})
                    self.on_event("info", f"Blocked {urllib.parse.urlparse(page.url).hostname} from sending the "
                                          f"tab to {urllib.parse.urlparse(url).hostname} (an ad or redirect)")
                else:
                    cdp.send("Fetch.continueRequest", {"requestId": rid})
            except Exception:
                pass
        cdp.on("Fetch.requestPaused", paused)
        patterns = [{"resourceType": "Document", "requestStage": "Request"}]
        if self.deny_hosts:                     # scripts too: malvertising mostly arrives as an ad's script
            patterns.append({"resourceType": "Script", "requestStage": "Request"})
        cdp.send("Fetch.enable", {"patterns": patterns})

    def _ua_override(self, identity, mobile: bool, ios: bool, lang: str) -> dict:
        """The identity's own user agent, with client hints that agree with it.

        Chromium-family user agents get a matching brand list; Firefox and Safari send no client
        hints at all, so for those none are sent either."""
        ua = getattr(identity, "user_agent", "") or ""
        plat = getattr(identity, "platform", "") or ("Android" if mobile else "Windows")
        nav = {"Windows": "Win32", "macOS": "MacIntel", "Linux": "Linux x86_64", "Android": "Linux armv8l",
               "iOS": "iPhone", "Chrome OS": "Linux x86_64"}.get(plat, "Win32")
        if ios or "iPhone" in ua:
            return {"userAgent": ua, "acceptLanguage": lang, "platform": "iPhone"}
        m = re.search(r"Chrome/(\d+)", ua)
        if not m or "Firefox/" in ua or not getattr(identity, "chromium", True):
            return {"userAgent": ua, "acceptLanguage": lang, "platform": nav}
        major = m.group(1)
        brand = ("Microsoft Edge" if "Edg/" in ua else "Opera" if "OPR/" in ua
                 else None if "Chromium/" in ua else "Google Chrome")
        brands = [{"brand": "Not_A Brand", "version": "8"}, {"brand": "Chromium", "version": major}]
        if brand:
            brands.append({"brand": brand, "version": major})
        # The high-entropy values must say the same thing as the low-entropy ones: a site that asks for them
        # would otherwise see the real engine (its own major, no "Google Chrome", an empty platform version)
        # behind the claimed user agent. Note `uaFullVersion` is NOT a field Chrome reads from this metadata
        # — it is kept here as the claim, and the fingerprint script answers it (see fingerprint.init_script);
        # without the script the page would read the engine's own version.
        full = [{"brand": b["brand"], "version": (b["version"] + ".0.0.0" if b["version"] != "8" else "8.0.0.0")}
                for b in brands]
        if plat == "Windows":
            platform_version = "10.0.0"                    # the UA says Windows NT 10.0, as Win 10 and 11 both do
        elif plat == "macOS":
            platform_version = "10.15.7"                   # the UA's frozen Mac OS X 10_15_7 token
        elif plat == "Android":
            am = re.search(r"Android (\d+)", ua)
            platform_version = f"{am.group(1)}.0.0" if am else "13.0.0"
        elif plat == "Chrome OS":
            cm = re.search(r"CrOS \S+ (\d+\.\d+\.\d+)", ua)
            platform_version = cm.group(1) if cm else ""
        else:
            platform_version = ""                          # a real Linux Chrome reports an empty platform version
        return {"userAgent": ua, "acceptLanguage": lang, "platform": nav, "userAgentMetadata": {
            "brands": brands, "fullVersionList": full, "uaFullVersion": f"{major}.0.0.0",
            "platform": plat, "platformVersion": platform_version,
            "architecture": "arm" if (mobile and plat == "Android") else "x86" if not mobile else "",
            "bitness": "64" if (not mobile or plat == "Android") else "",
            "model": getattr(identity, "device", "") if (mobile and plat == "Android") else "",
            "mobile": bool(mobile)}}

    def _session(self, identity) -> dict:
        key = getattr(identity, "id", 0)
        s = self._sessions.get(key)
        if s:
            return s
        while len(self._sessions) >= 2:                    # an identity retires: close its tab
            old_key = next(iter(self._sessions))
            self._close_session(self._sessions.pop(old_key))
        rng = random.Random(f"{key}-{id(self)}")
        # The identity decides: phone (and which phone) or desktop. Older identities without
        # that information fall back to a random share.
        mobile = bool(identity.mobile) if hasattr(identity, "mobile") else rng.random() < MOBILE_SHARE
        if self.engine == "firefox":
            mobile = False          # Playwright's Firefox can't emulate a phone; those visits run as desktop
        device_name = getattr(identity, "device", "") or ""
        device = MOBILE_DEVICES.get(device_name)
        ios = bool(mobile and "iPhone" in (getattr(identity, "user_agent", "") or ""))
        if mobile and device is None:
            device_name = DEFAULT_DEVICE if ios else "Pixel 7"
            device = MOBILE_DEVICES[device_name]
        lang = (getattr(identity, "accept_language", "") or "en-US").split(",")[0]
        ua = getattr(identity, "user_agent", "") or None
        plat = getattr(identity, "platform", "") or ("Android" if mobile else "Windows")
        from . import fingerprint
        member = getattr(self, "member_id", "")
        fseed = fingerprint.seed_for((member, key) if member else key)
        # The client-hint override is computed once: the DevTools override below sets the low-entropy hints,
        # and the same values go into the fingerprint script, which answers the high-entropy ones.
        # Safari and Firefox identities get no metadata and no hints.
        override = self._ua_override(identity, mobile, ios, lang) if self.engine == "chromium" else None
        hints = None
        if override is not None:
            md = override.get("userAgentMetadata") or {}
            if md:
                hints = {k: md[k] for k in ("uaFullVersion", "fullVersionList", "platformVersion",
                                            "architecture", "bitness", "model") if k in md}
        if self.engine == "firefox":
            # Firefox has no DevTools user-agent override: the user agent is set on the context instead.
            w, h = fingerprint.window_size(fseed)      # not maximised; steady for hours
            scr = fingerprint.monitor_size(fseed, (w, h))
            ctx = self._context(("firefox", ua), lambda: self._browser.new_context(
                user_agent=ua, locale=lang, storage_state=self._load_jar(False)))
        elif mobile:
            (w, h), dpr = device["viewport"], device["dpr"]
            scr = device.get("screen") or (w, h)
            # No user_agent here: Playwright's own override keeps "HeadlessChrome" client hints
            # and a Linux navigator.platform. The DevTools override below sets everything per tab.
            ctx = self._context(("phone", device_name), lambda: self._browser.new_context(
                viewport={"width": w, "height": h}, device_scale_factor=dpr, is_mobile=True, has_touch=True,
                locale=lang, storage_state=self._load_jar(True)))
        else:
            w, h = fingerprint.window_size(fseed)      # not maximised; steady for hours
            scr = fingerprint.monitor_size(fseed, (w, h))
            ctx = self._context(("desktop",), lambda: self._browser.new_context(
                locale=lang, storage_state=self._load_jar(False)))
        page = self._new_tab(ctx)
        try:
            # The fingerprint lives on the tab, not the window: two tabs in one window are two
            # identities, each with its own canvas, WebGL, fonts, screen and hardware. It must go on
            # before the tab's first page loads (the first hit navigates right after this).
            page.add_init_script(fingerprint.init_script(
                fseed, mobile=mobile, ios=ios, platform=plat, window=(w, h), screen=scr, hints=hints))
        except Exception as exc:                   # never in silence: without it the tab shows what it really is
            page.close()
            raise RuntimeError(f"couldn't set this identity's fingerprint: {exc}") from exc
        if not mobile:
            w += rng.choice([0, 0, 8]); vh = h - 85          # browser chrome eats some height
            try:
                page.set_viewport_size({"width": w, "height": vh})
            except Exception:
                pass
        counter = {"bytes": 0}
        try:
            page.on("response", lambda r: counter.__setitem__(
                "bytes", counter["bytes"] + int(r.headers.get("content-length") or 0)))
        except Exception:
            pass
        try:                                   # label this address in the Proof tab's network map
            def _learn(r):
                try:
                    sa = r.server_addr()
                    if sa:
                        from .observe import note
                        note(sa.get("ipAddress", ""), urllib.parse.urlparse(r.url).hostname or "")
                except Exception:
                    pass
            page.on("response", _learn)
        except Exception:
            pass
        cdp = None
        if self.engine == "chromium":
            # Always the identity's own user agent, never the browser's: if it can't be set, the tab
            # is closed and nothing is visited with it.
            try:
                cdp = ctx.new_cdp_session(page)
                cdp.send("Emulation.setUserAgentOverride", override)
                try:
                    self._dress_children(cdp, override, self._undressed)
                except Exception as exc:
                    self._undressed(exc)
                try:
                    self._guard_tab(page, cdp)
                except Exception:
                    pass
            except Exception as exc:
                try:
                    page.close()
                except Exception:
                    pass
                raise RuntimeError(f"couldn't set the user agent: {exc}") from exc
        s = {"ctx": ctx, "page": page, "mobile": mobile, "cdp": cdp, "last_url": None, "counter": counter,
             "ident": key}
        self._sessions[key] = s
        return s

    # ── a hit ──────────────────────────────────────────────────────────────
    def hit(self, identity, target: Target) -> HitResult:
        if target.kind != "html":
            return self.fallback.hit(identity, target)
        try:
            self._ensure()
            self._end_video(only_if_over=not target.watch)
            s = self._session(identity)
        except Exception as exc:
            return HitResult(None, error=f"browser unavailable: {exc}")
        page, mobile = s["page"], s["mobile"]
        act = PlaywrightActuator(page, mobile, self.stop_event, s["cdp"])
        bytes_before = s.get("counter", {}).get("bytes", 0)
        driver = HumanDriver(self.rng, act, scale=self.scale())
        how = "open"
        if target.role == "chat" and target.script:
            return self._chat_hit(page, driver, target, s)
        try:
            resp = None
            t_load = time.time()
            if target.activity and target.referer:
                resp, how = self._activity_click(page, driver, target, mobile, s)
            from_serp = not target.activity and target.role == "result" and target.referer and s.get("serp_ref") == target.referer
            if from_serp and not s.get("on_serp"):
                try:                                           # back to the results, like pressing Back
                    driver.pause(lognormal_clipped(driver.rng, 1.2, 0.5, 0.4, 4))
                    self._doing(page, "noise: back to the results")
                    page.go_back(wait_until="domcontentloaded", timeout=15000)
                    s["on_serp"] = True
                    driver.pause(lognormal_clipped(driver.rng, 2.5, 0.5, 0.8, 8))   # re-scan the list
                except Exception:
                    pass
            if (from_serp and s.get("on_serp")) or \
                    (not target.activity and target.role == "result" and target.referer
                     and s["last_url"] == target.referer):
                resp, how = self._click_through(page, driver, target, mobile)
            if resp is None and how == "open":
                self._doing(page, f"noise: open ({target.role})", target.url)
                resp = page.goto(target.url, referer=target.referer, wait_until="domcontentloaded",
                                 timeout=int(target.timeout * 1000))
            load_ms = (time.time() - t_load) * 1000.0
            self._doing(page, None)              # from here on, address changes are the page's own
            status = resp.status if resp is not None else 200
            title = (page.title() or "").lower()
            if ("/sorry/" in page.url or "captcha" in page.url.lower()
                    or any(t in title for t in ("captcha", "unusual traffic", "are you a robot", "just a moment",
                                                "access denied", "attention required"))
                    or (status == 202 and "duckduckgo" in page.url)):
                status = 429          # a bot check: back off instead of counting it as a visit
            walled = foreign = False                      # foreign kept for the result object; the language filter was removed
            if status < 400 and target.role != "search":
                from .loginwall import looks_like_login_wall
                try:
                    probe = page.evaluate(
                        "() => [[...document.querySelectorAll('input[type=password]')].filter(e => e.offsetParent).length,"
                        " (document.body ? document.body.innerText : '').slice(0, 3000)]")
                except Exception:
                    probe = [0, ""]
                walled = looks_like_login_wall(page.url, title, probe[1], password_fields=probe[0])
            side, adult, left = None, target.role == "adult", 0.0
            watch = target.watch and not adult and not walled
            if not walled and target.role != "search" and not adult and not watch:
                side = self._open_side_tab(page, mobile)            # now and then a link is opened in a second tab, as people do
            try:
                if walled:                # needs an account: a quick glance, then elsewhere
                    stats = driver.browse(dwell=self.rng.uniform(2, 6))
                elif adult:
                    self._start_video(page, target.watch)
                    stats = driver.watch(target.dwell or 60.0) if target.watch else driver.browse(dwell=target.dwell)
                elif watch:
                    stats, left = watch_video(driver, lambda js: page.evaluate(js), target.dwell or 60.0)
                else:
                    stats = driver.serp() if target.role == "search" else \
                        driver.browse(dwell=target.dwell if target.activity else None)
            finally:
                if side is not None:
                    self._glance_and_close(side, page, mobile)
            downloaded = None if walled or adult or watch else (self._maybe_download(page) or self._maybe_save_image(page))
            s["last_url"] = page.url
            s["on_serp"] = target.role == "search"
            if target.role == "search":
                s["serp_ref"] = target.url
            html = "" if walled else page.content()[:4_000_000 if target.activity else 2_000_000]   # never follow links off a login wall
            parts = [f"{how} {'📱' if mobile else '🖥'}", f"{stats['scrolls']} scrolls",
                     f"{int(stats['depth'] * 100)}% depth", f"{stats['seconds']:.0f}s on page"]
            if stats.get("serp"):
                parts.insert(1, f"results: {stats['serp']}")
            if walled:
                parts.insert(1, "login required: moved on")
            if stats["back_scrolls"]:
                parts.append(f"{stats['back_scrolls']} scroll-back")
            if stats.get("selections"):
                parts.append(f"{stats['selections']} text selected")
            if downloaded:
                parts.append(downloaded)
            if watch:
                parts.insert(1, video_note(left, stats))
            self.on_event("debug", f"{urllib.parse.urlparse(page.url).hostname}: " + ", ".join(parts))
            res = HitResult(status, html)
            res.detail = ", ".join(parts)
            res.load_ms = load_ms
            res.login_wall = walled
            res.foreign = foreign
            res.final_url = page.url
            res.on_page_s = stats["seconds"]
            # content-length is missing for some compressed responses, so this is a floor
            res.bytes = max(len(html), s.get("counter", {}).get("bytes", 0) - bytes_before)
            if watch and stats.get("playing"):
                res.bytes += int((stats["seconds"] + left) * WATCH_BYTES_PER_S)
                if left > 0:                                   # it goes on in this tab; the next page gets a new one
                    self._video = (self._sessions.pop(getattr(identity, "id", 0), s), time.time() + left)
            return res
        except Exception as exc:
            msg = str(exc).splitlines()[0][:200]
            if "Target page, context or browser has been closed" in msg:
                self._sessions.pop(getattr(identity, "id", 0), None)
                self._contexts = {k: c for k, c in self._contexts.items() if c is not s.get("ctx")}
            return HitResult(None, error=msg)

    def _chat_hit(self, page, driver: HumanDriver, target: Target, s: dict) -> HitResult:
        """A short chat on a chat site (duck.ai): open it, type each message like a person, wait for the reply to finish
        streaming, read it, then the next message. The messages are made up from a topic (never from you). The site's
        terms screen is clicked through only when the user switched chat noise on (target.accept_terms)."""
        t0 = time.time()
        sc = self.scale()
        try:
            self._doing(page, "noise: chat", target.url)      # the tab guard blocks a move the noise did not announce
            page.goto(target.url, wait_until="domcontentloaded", timeout=int(target.timeout * 1000))
            self._doing(page, None)
            # duck.ai shows its welcome / terms screen BEFORE the chat box exists: deal with that screen first, then look
            # for the box (waiting for the box first is why every chat used to fail with "the chat box did not appear").
            ready = self._chat_ready(page, target.accept_terms)
            if ready == "terms":
                driver.browse(dwell=self.rng.uniform(3, 8))
                res = HitResult(200, "")
                res.detail, res.final_url, res.load_ms = "chat not started: its terms screen needs your OK", page.url, 0.0
                return res
            if ready != "box":
                return HitResult(None, error="the chat box did not appear (" + self._chat_page_hint(page) + ")")
            sent = pics = 0
            for i, msg in enumerate(target.script or []):
                if self._stopped():
                    break
                driver.pause(lognormal_clipped(self.rng, 2.0 if i == 0 else 4.0, 0.5, 0.8, 15))     # think about what to ask
                box = self._chat_box(page)
                box.click()
                if target.images and i > 0 and self.rng.random() < 0.3 and self._attach_picture(page):
                    from .chatpics import PICTURE_QUESTIONS
                    msg = self.rng.choice(PICTURE_QUESTIONS)               # a question about the picture just attached
                    pics += 1
                    box = self._chat_box(page)
                    box.click()
                self._type_like_a_person(page, msg, sc)
                page.keyboard.press("Enter")
                self._send_if_still_typed(page, msg)
                sent += 1
                self._wait_for_reply(page, sc)
                driver.pause(lognormal_clipped(self.rng, 6.0, 0.6, 2.0, 40))                          # read the answer
            if not sent:
                return HitResult(None, error="chat stopped before the first message")
            res = HitResult(200, "")
            res.detail = f"chat: {sent} message{'s' if sent != 1 else ''}" + (f", {pics} with a picture" if pics else "")
            res.final_url, res.load_ms = page.url, (time.time() - t0) * 1000.0
            res.on_page_s = time.time() - t0
            res.bytes = 0
            return res
        except Exception as exc:
            return HitResult(None, error=str(exc).splitlines()[0][:200])

    def _stopped(self) -> bool:
        return bool(self.stop_event is not None and self.stop_event.is_set())

    def _attach_picture(self, page) -> bool:
        """Attach a made-up picture through the page's own file button, if it has one (nothing is invented if it does not:
        no file input, no picture). The picture is built in memory (chatpics.py); nothing of yours is read."""
        try:
            fin = page.locator("input[type=file]")
            if not fin.count():
                return False
            from .chatpics import make_png
            fin.first.set_input_files({"name": f"IMG_{self.rng.randrange(1000, 9999)}.png", "mimeType": "image/png",
                                       "buffer": make_png(self.rng)})
            page.wait_for_timeout(int(self.rng.uniform(900, 2200) * max(self.scale(), 0.05)))      # the preview appears
            return True
        except Exception:
            return False

    CHAT_BOX = "textarea, [contenteditable=true][role=textbox], div[contenteditable=true]"
    CHAT_BUTTONS = re.compile(r"^\s*(continue|agree and continue|i agree|agree|accept|get started|start chatting|"
                              r"start a new chat|new chat|let.s go|got it|ok|okay|next|skip)\s*$", re.I)

    def _chat_box(self, page):
        return page.locator(self.CHAT_BOX).first

    def _chat_ready(self, page, accept: bool, limit: float = 25.0) -> str:
        """Get past the welcome / terms screens (only when accept is True) until the chat box shows.
        'box': ready to type; 'terms': a terms screen needs the user's OK; 'none': no box after `limit` seconds."""
        end = time.time() + limit
        clicks = 0
        while time.time() < end and not self._stopped():
            try:
                box = self._chat_box(page)
                if box.count() and box.is_visible() and box.is_enabled():
                    blocker = page.get_by_role("dialog")
                    if not (blocker.count() and blocker.first.is_visible()):
                        return "box"
                btn = page.get_by_role("button", name=self.CHAT_BUTTONS)
                if btn.count() and btn.first.is_visible() and clicks < 6:
                    if not accept:
                        return "terms"
                    btn.first.click()
                    clicks += 1
                    page.wait_for_timeout(int(800 * self.scale() + 300))
                    continue
            except Exception:
                pass
            page.wait_for_timeout(500)
        return "none"

    def _chat_page_hint(self, page) -> str:
        """A few words on what the page showed instead of the chat box, for the log."""
        try:
            title = (page.title() or "").strip()[:60]
            btns = page.evaluate("() => [...document.querySelectorAll('button')].filter(b => b.offsetParent)"
                                 ".map(b => (b.innerText || b.getAttribute('aria-label') || '').trim()).filter(Boolean)"
                                 ".slice(0, 4)")
            return f"page '{title}'" + (f", buttons: {', '.join(b[:24] for b in btns)}" if btns else "")
        except Exception:
            return "page unreadable"

    def _send_if_still_typed(self, page, msg: str) -> None:
        """Some chat boxes send with a button, not Enter: if the text is still in the box, press the send button."""
        try:
            page.wait_for_timeout(400)
            box = self._chat_box(page)
            left = box.input_value() if box.evaluate("e => 'value' in e") else box.inner_text()
            if left.strip() and left.strip()[:20] == msg.strip()[:20]:
                send = page.locator("button[type=submit], button[aria-label*='Send' i], button[aria-label*='submit' i]")
                if send.count():
                    send.first.click()
        except Exception:
            pass

    def _type_like_a_person(self, page, text: str, scale: float) -> None:
        for ch in text:
            page.keyboard.type(ch, delay=0)
            d = self.rng.lognormvariate(-2.6, 0.45) * scale           # about 70 ms a key, with a slow tail
            if ch in " ,." and self.rng.random() < 0.08:
                d += self.rng.uniform(0.2, 0.7) * scale               # a pause between words
            page.wait_for_timeout(int(max(5, d * 1000)))

    def _wait_for_reply(self, page, scale: float, limit: float = 90.0) -> None:
        """The reply is done when the page stops changing for a few seconds (or after `limit` seconds)."""
        end, last, still = time.time() + limit * max(scale, 0.05), -1, 0
        while time.time() < end and not self._stopped():
            page.wait_for_timeout(int(600 * max(scale, 0.05) + 100))
            n = page.evaluate("() => document.body.innerText.length")
            still = still + 1 if n == last else 0
            if still >= 4:
                return
            last = n

    def _end_video(self, only_if_over: bool = True) -> None:
        """Close the tab a video was playing in, once its time is up or another one is about to start."""
        if self._video is not None and (not only_if_over or time.time() >= self._video[1]):
            s, self._video = self._video[0], None
            try:
                s["page"].close()
            except Exception:
                pass                                           # closed with its window already

    def _start_video(self, page, play: bool) -> None:
        """An adult page: answer its "I am 18 or older" question (the user said so by ticking the box) and, on a video
        page, start the video without sound. A site that wants proof of age gets none."""
        try:
            page.evaluate(ADULT_PAGE_JS, play)
        except Exception:
            pass                                               # no video, or the page moved on: it is still a visit

    def _open_side_tab(self, page, mobile: bool):
        """About one visit in eight on a desktop: open a link of this page in a second tab (it loads while you read the first)."""
        if mobile or not MULTI_TAB or self.rng.random() > 0.12:
            return None
        try:
            hrefs = page.evaluate(
                "() => [...document.querySelectorAll('a[href]')].filter(a => a.offsetParent && a.origin === location.origin"
                " && a.pathname !== location.pathname && !a.hasAttribute('download')).map(a => a.href).slice(0, 40)")
            from .engines import _looks_like_page        # never a sign-in, cart, wallet or buy/sell page
            hrefs = [h for h in hrefs if _looks_like_page(urllib.parse.urlparse(h))]
            if not hrefs:
                return None
            side = self._new_tab(page.context)
            side.goto(self.rng.choice(hrefs), referer=page.url, wait_until="domcontentloaded", timeout=15000)
            page.bring_to_front()
            return side
        except Exception:
            return None

    def _glance_and_close(self, side, page, mobile: bool) -> None:
        """Switch to the second tab, look at it for a few seconds, close it and go back to the first."""
        try:
            side.bring_to_front()
            HumanDriver(self.rng, PlaywrightActuator(side, mobile, self.stop_event, None),
                        scale=self.scale()).browse(dwell=self.rng.uniform(3, 9))
        except Exception:
            pass
        finally:
            try:
                side.close()
                page.bring_to_front()
            except Exception:
                pass

    def _activity_click(self, page, driver: HumanDriver, target: Target, mobile: bool, s: dict):
        """A step of an activity: back to the list it was on and a click on the link, as a person gets there. Shops show a page
        that was opened by its address alone as an empty one."""
        want, cut = link_path(target.url), int(target.timeout * 1000)
        try:
            if page.url != target.referer:
                if s.get("clicked_from") == target.referer and s["last_url"] == page.url:
                    self._doing(page, "noise: back to the list")
                    page.go_back(wait_until="domcontentloaded", timeout=cut)
                elif target.role == "result" and \
                        urllib.parse.urlparse(target.referer).hostname == urllib.parse.urlparse(target.url).hostname:
                    self._doing(page, "noise: open the list again", target.referer)
                    page.goto(target.referer, wait_until="domcontentloaded", timeout=cut)
                driver.pause(driver.rng.uniform(0.8, 4.0))
            s["clicked_from"] = None
            link = page.evaluate_handle(LINK_TO_JS, want).as_element() if want and page.url == target.referer else None
            if link is None:
                return None, "open"
            link.evaluate("el => el.removeAttribute('target')")
            link.scroll_into_view_if_needed(timeout=3000)
            box, before = link.bounding_box(), page.url
            if not box:
                return None, "open"
            x = box["x"] + box["width"] * driver.rng.uniform(0.25, 0.7)
            y = box["y"] + box["height"] * driver.rng.uniform(0.3, 0.7)
            driver.hover_then_click_point(x, y)
            self._doing(page, "noise: click a link", target.url)
            with page.expect_navigation(wait_until="domcontentloaded", timeout=min(cut, 15000)) as nav:
                if mobile:
                    page.touchscreen.tap(x, y)
                else:
                    page.mouse.click(x, y, delay=int(lognormal_clipped(driver.rng, 90, 0.4, 40, 250)))
            if page.url == before:
                return None, "open"
            s["clicked_from"] = target.referer
            return nav.value, ("tap" if mobile else "click")
        except Exception:
            return None, "open"                            # something lay over the link: the address is opened instead

    def _click_through(self, page, driver: HumanDriver, target: Target, mobile: bool):
        """Find the result's link on the results page and click (or tap) it like a person."""
        host = urllib.parse.urlparse(target.url).hostname or ""
        bare = host.removeprefix("www.")
        try:
            loc = page.locator(f'a[href*="{bare}"]').first
            if loc.count() == 0:
                return None, "open"
            loc.evaluate("el => el.removeAttribute('target')")     # stay in this tab
            loc.scroll_into_view_if_needed(timeout=3000)
            box = loc.bounding_box()
            if not box:
                return None, "open"
            x = box["x"] + box["width"] * driver.rng.uniform(0.2, 0.7)
            y = box["y"] + box["height"] * driver.rng.uniform(0.3, 0.7)
            driver.hover_then_click_point(x, y)
            self._doing(page, "noise: click a result", target.url)
            with page.expect_navigation(wait_until="domcontentloaded", timeout=int(target.timeout * 1000)) as nav:
                if mobile:
                    page.touchscreen.tap(x, y)
                else:
                    page.mouse.click(x, y, delay=int(lognormal_clipped(driver.rng, 90, 0.4, 40, 250)))
            return nav.value, ("tap" if mobile else "click")
        except Exception:
            return None, "open"

    # Page JavaScript fetch() goes out through the browser's own network stack (its TLS and
    # HTTP/2 fingerprint, cookies, cache). Playwright's context.request would not: it is a
    # separate HTTP client with its own fingerprint, so it is not used for noise.
    _FETCH_JS = """async ([u, cap, cors]) => {
        const ac = new AbortController(); const t = setTimeout(() => ac.abort(), 30000);
        try {
            const r = await fetch(u, {credentials: 'include', mode: cors ? 'cors' : 'no-cors', signal: ac.signal});
            if (r.type === 'opaque') { return [0, -1]; }            // cross-site image: fetched, size hidden
            const n = +(r.headers.get('content-length') || 0);
            if (n > cap) { ac.abort(); return [r.status, n]; }
            const b = await r.arrayBuffer(); return [r.status, b.byteLength];
        } catch (e) { return [-1, 0]; } finally { clearTimeout(t); }
    }"""

    def _maybe_download(self, page) -> str | None:
        """Occasionally fetch a linked document (same site) the way the browser would, then discard it."""
        if self.rng.random() >= self.download_prob:
            return None
        try:
            hrefs = page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
        except Exception:
            return None
        host = urllib.parse.urlparse(page.url).hostname
        files = [h for h in hrefs if urllib.parse.urlparse(h).hostname == host
                 and urllib.parse.urlparse(h).path.lower().endswith(DOWNLOAD_EXT)]
        if not files:
            return None
        url = self.rng.choice(files)
        try:
            status, size = page.evaluate(self._FETCH_JS, [url, MAX_DOWNLOAD, True])
        except Exception:
            return None
        if status < 0:
            return None
        return f"downloaded {Path(urllib.parse.urlparse(url).path).name} ({max(size, 0) // 1024} KB, discarded)"

    def _maybe_save_image(self, page) -> str | None:
        """Now and then 'save' a picture from the page: fetch it again through the browser, discard it."""
        if self.rng.random() >= self.image_prob:
            return None
        try:
            srcs = page.eval_on_selector_all(
                "img", "els => els.filter(e => e.naturalWidth >= 200 && e.naturalHeight >= 150"
                       " && /^https?:/.test(e.currentSrc || e.src)).map(e => e.currentSrc || e.src)")
        except Exception:
            return None
        if not srcs:
            return None
        src = self.rng.choice(srcs)
        same = urllib.parse.urlparse(src).hostname == urllib.parse.urlparse(page.url).hostname
        try:
            status, _ = page.evaluate(self._FETCH_JS, [src, MAX_DOWNLOAD, same])
        except Exception:
            return None
        return "saved an image (discarded)" if status >= 0 else None


class MixedBrowserTransport:
    """Uses every real browser that was found, one per identity: Firefox-style identities go to Firefox,
    the rest to Chromium. A single identity always stays in one engine, so its fingerprint never flips.
    The engine MUST follow the identity's user agent: sending a Chrome user agent from a Firefox
    engine (or the reverse) would contradict the browser's own fingerprint. The mix itself — which
    browser an identity claims — is drawn where user agents are drawn (useragents.UaChooser, with
    your own browser leading 60–85% of the time, re-drawn every run), so the engines still mix, but
    never against the user agent."""
    is_browser = True

    def __init__(self, chromium: "BrowserTransport", firefox: "BrowserTransport | None"):
        self.chromium, self.firefox = chromium, firefox

    def _pick(self, identity) -> "BrowserTransport":
        wants_firefox = not getattr(identity, "chromium", True) and "Firefox/" in (getattr(identity, "user_agent", "") or "")
        return self.firefox if (wants_firefox and self.firefox) else self.chromium

    def apply_shaping(self, profile) -> None:
        """Take a freshly drawn shaping profile: both browsers' randomness is re-seeded."""
        for child in (self.chromium, self.firefox):
            if child is not None:
                child.apply_shaping(profile)

    def hit(self, identity, target):
        return self._pick(identity).hit(identity, target)

    @property
    def dimmed(self) -> bool:
        return self.chromium.dimmed and (self.firefox is None or self.firefox.dimmed)

    @dimmed.setter
    def dimmed(self, v: bool) -> None:
        self.chromium.dimmed = v
        if self.firefox:
            self.firefox.dimmed = v

    def describe(self) -> dict:
        parts = [t.describe() for t in (self.firefox, self.chromium) if t is not None]     # Firefox first: it leads
        engines = [e for p in parts for e in p["engines"]]
        note = "" if self.firefox else "Firefox for the noise browser is still being installed"
        return {"engines": engines, "hidden": all(p["hidden"] for p in parts), "note": note}

    def close(self) -> None:
        for t in (self.chromium, self.firefox):
            if t:
                t.close()

    def __getattr__(self, name):               # nav_log, blocked_navs, ... come from the main (Chromium) one
        return getattr(self.__dict__["chromium"], name)

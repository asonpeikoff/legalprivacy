"""Browse with YOUR Firefox: the real program, with a copy of your settings, add-ons and bookmarks.

A blank browser looks like a blank browser. To look like you, the noise browser is your own installed
Firefox, started with a private COPY of your profile:

  copied   settings (prefs.js, user.js), add-ons and their settings, search engines, bookmarks,
           site-specific styling (userChrome)
  never    cookies, saved logins and passwords, form history, history of visited pages, sessions, caches
           (your bookmarks keep their places, but the list of pages you visited is wiped from the copy)

Your real profile is only read, never written, and never opened by the noise: Firefox locks a profile
while it is in use, and noise visits must not end up in your own history. The copy lives in the app's own
folder and is thrown away when the noise browser closes.

Firefox is driven with Selenium and geckodriver (Playwright's Firefox is a patched build, not yours).
Not supported: Firefox installed as a Snap or Flatpak (their sandboxes block this); the app says so and
falls back to its own browsers.
"""
from __future__ import annotations

import configparser
import os
import random
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.parse
from collections import deque
from pathlib import Path
from typing import Callable

from .humanize import HumanDriver
from .transports import ClearnetTransport, HitResult, Target

# What is copied from the profile folder (file or folder names). Everything else is left behind.
COPY_FILES = ("prefs.js", "user.js", "handlers.json", "containers.json", "search.json.mozlz4", "extensions.json",
              "extension-settings.json", "extension-preferences.json", "xulstore.json", "compatibility.ini")
COPY_DIRS = ("extensions", "browser-extension-data", "chrome")
# (The last one is legalPrivacy's own extension: in the noise browser it would start making searches of its own.)
NEVER = ("cookies.sqlite", "logins.json", "logins-backup.json", "key4.db", "cert9.db", "formhistory.sqlite",
         "sessionstore.jsonlz4", "sessionstore-backups", "storage", "cache2", "saved-telemetry-pings", "legalprivacy@peikoff.net*")


def find_firefox(override: str = "") -> tuple[str | None, str]:
    """(path, why-not). The system Firefox, or None with the reason it can't be used. `override` is a path you gave (Settings):
    it is tried first, and if it is wrong the reason says so instead of guessing elsewhere."""
    if override:
        p = Path(os.path.expanduser(override))
        if not p.is_file():
            return None, f"the Firefox path you set does not exist: {override}"
        real = str(p.resolve())
        if "/snap/" in real or "flatpak" in real:
            return None, "the Firefox you pointed at is a Snap or Flatpak build, which can't be driven; point at Mozilla's own build"
        return real, ""
    cands = [shutil.which("firefox"), shutil.which("firefox-esr")]
    if sys.platform == "win32":
        cands += [r"C:\Program Files\Mozilla Firefox\firefox.exe", r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe"]
    elif sys.platform == "darwin":
        cands += ["/Applications/Firefox.app/Contents/MacOS/firefox"]
    else:
        home = Path.home()
        cands += ["/usr/bin/firefox", "/usr/lib/firefox/firefox", "/opt/firefox/firefox", "/usr/local/bin/firefox",
                  "/usr/lib/firefox-esr/firefox-esr", "/usr/bin/firefox-esr", "/opt/firefox-esr/firefox-esr",
                  str(home / "firefox" / "firefox"), str(home / ".local" / "firefox" / "firefox"),
                  str(home / "opt" / "firefox" / "firefox"), str(home / "Applications" / "firefox" / "firefox")]
    for c in cands:
        if c and Path(c).exists():
            real = str(Path(c).resolve())
            if "/snap/" in real or "/snap/" in c or "flatpak" in real:
                return None, "Firefox from Snap or Flatpak can't be driven (its sandbox blocks it); install Mozilla's own build"
            return real, ""
    return None, ("Firefox wasn't found in the usual places: set its path in Settings (Browser engine), or install Mozilla's "
                  "own Firefox")


def default_profile() -> Path | None:
    """The profile your Firefox uses day to day (the one marked default in profiles.ini)."""
    from .history import _firefox_bases
    best, best_size = None, -1
    for base in _firefox_bases():
        root = Path(base)
        ini = root / "profiles.ini"
        if not ini.exists():
            ini = root.parent / "profiles.ini"
        if ini.exists():
            cp = configparser.RawConfigParser()
            try:
                cp.read(ini, encoding="utf-8")
            except configparser.Error:
                continue
            for sec in cp.sections():
                if sec.startswith("Install") and cp.has_option(sec, "Default"):
                    p = Path(cp.get(sec, "Default"))
                    p = p if p.is_absolute() else ini.parent / p
                    if p.is_dir():
                        return p
            for sec in cp.sections():
                if cp.has_option(sec, "Default") and cp.get(sec, "Default") == "1" and cp.has_option(sec, "Path"):
                    p = Path(cp.get(sec, "Path"))
                    p = p if cp.get(sec, "IsRelative", fallback="1") == "0" else ini.parent / p
                    if p.is_dir():
                        return p
        for places in root.glob("*/places.sqlite"):                    # no ini: the profile with the most in it
            try:
                size = places.stat().st_size
            except OSError:
                continue
            if size > best_size:
                best, best_size = places.parent, size
    return best


def proxy_prefs(proxy: str | None) -> dict:
    """Firefox settings that send everything through `proxy`. Raises when Firefox can't be told how: then the app's own browser
    is used. It used to set only "use a proxy", never which, and Firefox went straight out from your own address."""
    if not proxy:
        return {}
    u = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
    scheme = u.scheme.lower()
    if not u.hostname or not u.port:
        raise RuntimeError("the proxy needs an address and a port")
    if u.username:
        raise RuntimeError("Firefox can't be given a proxy with a user name and password")
    # never fall back to a direct connection, and no WebRTC around the proxy
    out = {"network.proxy.type": 1, "network.proxy.failover_direct": False, "network.proxy.no_proxies_on": "",
           "media.peerconnection.ice.proxy_only": True}
    if scheme in ("http", "https"):
        for kind in ("http", "ssl"):
            out |= {f"network.proxy.{kind}": u.hostname, f"network.proxy.{kind}_port": u.port}
    elif scheme.startswith("socks"):
        out |= {"network.proxy.socks": u.hostname, "network.proxy.socks_port": u.port,
                "network.proxy.socks_version": 4 if scheme.startswith("socks4") else 5, "network.proxy.socks_remote_dns": True}
    else:
        raise RuntimeError(f"Firefox can't use a {scheme} proxy")
    return out


def clear_old_copies() -> None:
    """Delete private profile copies left behind by a run that was killed: they hold your bookmarks and settings."""
    import psutil
    tmp = Path(tempfile.gettempdir())
    for d in [*tmp.glob("lp-firefox-*"), *tmp.glob("lp-chromium-*")]:
        try:
            m = re.fullmatch(r"lp-(?:firefox|chromium)-(\d+)-.*", d.name)
            left = not psutil.pid_exists(int(m.group(1))) if m else time.time() - d.stat().st_mtime > 2 * 86400
            if left and d.is_dir() and not d.is_symlink():
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            continue


def _copy_bookmarks(src: Path, dst: Path) -> None:
    """Bookmarks (and the places they point at) without the list of pages you visited."""
    uri = f"file:{src}?mode=ro&immutable=1"
    try:
        s = sqlite3.connect(uri, uri=True, timeout=5)
    except sqlite3.Error:
        return
    try:
        d = sqlite3.connect(str(dst))
        try:
            s.backup(d)
            for stmt in ("DELETE FROM moz_historyvisits", "DELETE FROM moz_inputhistory",
                         "UPDATE moz_places SET visit_count = 0, last_visit_date = NULL, frecency = -1"):
                try:
                    d.execute(stmt)
                except sqlite3.Error:
                    pass
            d.commit()
            try:
                d.execute("VACUUM")
            except sqlite3.Error:
                pass
        finally:
            d.close()
    except sqlite3.Error:
        dst.unlink(missing_ok=True)
    finally:
        s.close()


# Prefs the noise browser gets on top of your settings: no prefetching DNS or pages for links on a
# noise page, no speculative connects to address-bar suggestions. A noise page's links are not
# yours to look up. Your real profile is never touched — these go into the copy's user.js only.
NOISE_PREFS = {"network.dns.disablePrefetch": True, "network.prefetch-next": False,
               "network.http.speculative-parallel-limit": 0, "network.predictor.enabled": False,
               "browser.urlbar.speculativeConnect.enabled": False}


def copy_profile(src: Path, dst: Path) -> list[str]:
    """Copy the parts of a Firefox profile that make the browser look like yours. Returns what was copied.
    The copy also gets the noise prefs (see NOISE_PREFS) appended to its user.js, so the noise browser
    never prefetches a host you did not choose to visit."""
    dst.mkdir(parents=True, exist_ok=True)
    done = []
    for name in COPY_FILES:
        f = src / name
        if f.is_file():
            shutil.copy2(f, dst / name)
            done.append(name)
    for name in COPY_DIRS:
        d = src / name
        if d.is_dir():
            shutil.copytree(d, dst / name, dirs_exist_ok=True, ignore=shutil.ignore_patterns(*NEVER, "*.lock", "lock"))
            done.append(name + "/")
    if (src / "places.sqlite").is_file():
        _copy_bookmarks(src / "places.sqlite", dst / "places.sqlite")
        if (dst / "places.sqlite").exists():
            done.append("bookmarks")
    try:
        with open(dst / "user.js", "a", encoding="utf-8") as fh:
            for k, v in NOISE_PREFS.items():
                fh.write(f'\nuser_pref("{k}", {str(v).lower()});')
    except OSError:
        pass
    return done


LOOK_PREFS = {"accent": "ui.accentcolor", "accent_text": "ui.accentcolortext", "font": "ui.font.menu", "font_size": "ui.font.menu.size"}
READABLE = 200               # characters on a page that is still loading, for it to count as a page you can read
MAX_DEATHS = 3               # after closing by itself this often without a page in between, Firefox is given up on


class SeleniumActuator:
    """Adapts a Selenium Firefox to HumanDriver's Actuator protocol (a desktop browser)."""
    mobile = False

    def __init__(self, driver, stop: threading.Event | None):
        self.d, self._stop = driver, stop

    def viewport(self) -> tuple[int, int]:
        try:
            w, h = self.d.execute_script("return [window.innerWidth, window.innerHeight]")
            return int(w), int(h)
        except Exception:
            return 1280, 720

    def page_height(self) -> int:
        try:
            return int(self.d.execute_script("return document.documentElement.scrollHeight"))
        except Exception:
            return 0

    def scroll_y(self) -> float:
        try:
            return float(self.d.execute_script("return window.scrollY"))
        except Exception:
            return 0.0

    def move(self, x: float, y: float) -> None:
        try:
            from selenium.webdriver.common.actions.action_builder import ActionBuilder
            ActionBuilder(self.d).pointer_action.move_to_location(int(x), int(y)).perform()
        except Exception:
            pass

    def wheel(self, dy: float) -> None:
        try:
            from selenium.webdriver import ActionChains
            ActionChains(self.d).scroll_by_amount(0, int(dy)).perform()
        except Exception:
            try:
                self.d.execute_script("window.scrollBy(0, arguments[0])", int(dy))
            except Exception:
                pass

    def sleep(self, seconds: float) -> None:
        if self._stop is not None:
            self._stop.wait(max(0.0, seconds))
        else:
            time.sleep(max(0.0, seconds))

    def stopped(self) -> bool:
        return bool(self._stop and self._stop.is_set())


class RealFirefoxTransport:
    """The clearnet lane's browser: your own Firefox, started on a copy of your profile."""
    is_browser = True
    silent = False               # see BrowserTransport.silent
    can_watch = True             # see BrowserTransport.can_watch
    _clicked: tuple | None = None    # (the page with the link, the page it opened): Back leads there
    _video: tuple | None = None  # the tab a video is playing in, and until when
    label = "your Firefox"

    def __init__(self, firefox: str, profile: Path, proxy: str | None = None, headless: bool = True,
                 stop_event: threading.Event | None = None, scale: Callable[[], float] = lambda: 1.0,
                 on_event: Callable[[str, str], None] | None = None, rng: random.Random | None = None,
                 cookie_hours: float = 1.0, driver_factory=None, alt_factory=None, deny_hosts=None,
                 screen: Callable[[], dict] | None = None, offscreen: bool = False):
        self.firefox, self.profile_src, self.proxy, self.headless = firefox, Path(profile), proxy, headless
        self.stop_event, self.scale, self.cookie_hours = stop_event, scale, max(0.0, float(cookie_hours or 0))
        self.on_event = on_event or (lambda level, msg: None)
        self.rng = rng or random.Random()
        self.dimmed = False
        self.fallback = ClearnetTransport(proxy=proxy)           # DoH and anything that isn't a page
        self.nav_log: deque = deque(maxlen=400)
        self.blocked_navs = 0
        self.user_agent: str | None = None
        self._driver = None
        self._copy: Path | None = None
        self._cookies_at = time.time()
        self._factory = driver_factory
        self._alt_factory, self._alt = alt_factory, None       # the app's own browser, if yours can't be started
        self._other = None       # the app's own browsers for identities that are not "you" (another UA, a phone)
        self.start_error = ""    # why your Firefox could not be started, if it couldn't
        self.deny_hosts = deny_hosts                            # hosts spreading malware: refused in every page and frame
        self.screen = screen                                    # your screen, for a hidden window (see screeninfo.py)
        self.offscreen = offscreen and not headless             # a real window, moved to where no screen is
        self.window_note = ""    # why it is hidden although a window was asked for
        self._deaths = 0         # how often it closed by itself without a page in between

    # ── lifecycle ──────────────────────────────────────────────────────────
    def _ensure(self) -> None:
        if self._driver is not None:
            return
        clear_old_copies()
        self._copy = Path(tempfile.mkdtemp(prefix=f"lp-firefox-{os.getpid()}-"))
        done = copy_profile(self.profile_src, self._copy)
        if self._factory is not None:
            self._driver = self._factory(self._copy)
        else:
            try:
                self._driver = self._launch(self.headless)
            except Exception as exc:
                if self.headless:
                    raise
                self._go_hidden(f"no screen to show it on ({(str(exc).splitlines() or [repr(exc)])[0][:90]})")
                self._driver = self._launch(True)
            if self.offscreen and not self._move_away(self._driver):
                self._go_hidden("a window can't be kept off the screen here")
                self._quit(self._driver)
                self._driver = self._launch(True)
        try:                                          # never maximised
            from . import fingerprint
            sc = self.screen() if self.screen else None
            css = (int(sc["size"][0] / sc["scale"]), int(sc["size"][1] / sc["scale"])) if sc else None
            self._driver.set_window_size(*fingerprint.window_size(fingerprint.seed_state()["seed"], css))
        except Exception:
            pass
        try:
            self.user_agent = self._driver.execute_script("return navigator.userAgent")
        except Exception:
            self.user_agent = None
        self.on_event("info", f"Your Firefox started on a private copy of your profile ({', '.join(done) or 'no settings found'}). "
                              f"Logins, cookies and history were not copied.")

    VIA = "own"

    def _go_hidden(self, why: str) -> None:
        self.headless, self.offscreen, self.window_note = True, False, why
        self.on_event("warn", f"Your Firefox runs hidden instead of in a window: {why}.")

    def _options(self, headless: bool):
        from selenium import webdriver
        from selenium.webdriver.firefox.options import Options
        opts = Options()
        opts.binary_location = self.firefox
        # A page is there once it can be read. Waiting for everything on it meant that one advert that never finished
        # turned a page anyone could read into a failed visit.
        opts.page_load_strategy = "eager"
        opts.add_argument("--no-remote")          # no desktop-bus "remote" listener (it complains when stopped)
        opts.set_capability("webSocketUrl", True)             # needed by the second way to hide that it is driven
        opts.set_preference("dom.disable_open_during_load", True)      # pop-ups blocked, as in your own Firefox
        if self.silent:
            opts.set_preference("media.volume_scale", "0.0")
        if headless:
            opts.add_argument("-headless")
            sc = self.screen() if self.screen else {}
            if sc.get("dark") is not None:
                opts.set_preference("ui.systemUsesDarkTheme", int(sc["dark"]))
            if sc.get("scale", 1.0) != 1.0:
                opts.set_preference("layout.css.devPixelsPerPx", str(float(sc["scale"])))
            for key, pref in LOOK_PREFS.items():
                if key in (sc.get("look") or {}):
                    opts.set_preference(pref, sc["look"][key])
        opts.profile = webdriver.FirefoxProfile(str(self._copy))
        for k, v in proxy_prefs(self.proxy).items():
            opts.set_preference(k, v)
        return opts

    def _environment(self, headless: bool) -> dict[str, str]:
        """A hidden Firefox says its screen is 1366 x 768 unless it is told yours."""
        env = dict(os.environ)
        if headless and self.screen:
            w, h = self.screen()["size"]
            env |= {"MOZ_HEADLESS_WIDTH": str(w), "MOZ_HEADLESS_HEIGHT": str(h)}
        return env

    def _launch(self, headless: bool):
        from selenium import webdriver
        from selenium.webdriver.firefox.service import Service

        from . import drivers
        driver = drivers.geckodriver(self.firefox, self.proxy, self.on_event)

        def start(path: str):
            full = drivers.allows_system_access(path)
            return full, webdriver.Firefox(options=self._options(headless), service=Service(
                executable_path=path, service_args=["--allow-system-access"] if full else [], env=self._environment(headless)))
        try:
            full, d = start(driver)
        except Exception:
            newer = ""
            if "selenium" in driver and headless:          # one fetched long ago may be too old for today's Firefox
                try:
                    newer = drivers.fetch(self.firefox, self.proxy)
                except Exception:
                    pass
            if not newer or newer == driver:
                raise
            full, d = start(newer)
        try:
            if not (full and self._leave_no_trace(d)):
                self._hide_driving(d)
        except Exception as exc:
            self._quit(d)
            raise RuntimeError("it can't be kept from telling sites it is automated: "
                               + (str(exc).splitlines() or [repr(exc)])[0][:90]) from exc
        if self.deny_hosts and not (full and self._refuse_hosts(d)):
            self.on_event("warn", "Your Firefox would not take the list of malware hosts, so only visits that go straight to "
                                  "one are refused.")
        return d

    @staticmethod
    def _quit(d) -> None:
        try:
            d.quit()
        except Exception:
            pass

    def _move_away(self, d) -> bool:
        """Put the window where no screen is. False when the system won't have it there (Wayland and macOS never do)."""
        if sys.platform == "darwin" or os.environ.get("WAYLAND_DISPLAY"):
            return False
        try:
            d.set_window_position(-20000, -20000)
            time.sleep(0.3)                                       # a window manager may move it back
            r = d.get_window_rect()
            return r["x"] + r["width"] <= 0 or r["y"] + r["height"] <= 0
        except Exception:
            return False

    # While a program drives it, Firefox tells its page processes so in four shared flags, and navigator.webdriver reads
    # them. With the flags off, the browser answers for itself and nothing on the page was changed.
    _NO_TRACE_JS = """for (const n of ['Marionette:Active', 'RemoteAgent:Active', 'Marionette:IsBrowserAutomationRunning',
        'RemoteAgent:IsBrowserAutomationRunning']) Services.ppmm.sharedData.set(n, false);
        Services.ppmm.sharedData.flush();"""
    _REFUSE_JS = """const deny = new Set(arguments[0]);
        window.__refuse = {observe(s) { try {
            const c = s.QueryInterface(Ci.nsIHttpChannel);
            for (let h = c.URI.host; ;) {
                if (deny.has(h)) { c.cancel(Cr.NS_ERROR_ABORT); return; }
                const i = h.indexOf('.'); if (i < 0) return; h = h.slice(i + 1); }
        } catch (e) {} }};
        Services.obs.addObserver(window.__refuse, 'http-on-modify-request'); return deny.size;"""

    @classmethod
    def _leave_no_trace(cls, d) -> bool:
        try:
            with d.context("chrome"):
                d.execute_script(cls._NO_TRACE_JS)
            d.get("about:blank")
            return d.execute_script("return navigator.webdriver") is False
        except Exception:
            return False

    def _refuse_hosts(self, d) -> bool:
        try:
            with d.context("chrome"):
                return bool(d.execute_script(self._REFUSE_JS, sorted(self.deny_hosts or ())))
        except Exception:
            return False

    # The second way, for a geckodriver older than 0.36. Firefox tells every page navigator.webdriver = true while a program drives it, and no longer has a setting for that.
    # The real getter is kept and only its answer changes, in every page and frame, before any of their scripts run.
    _NOT_DRIVEN_JS = """() => {
        const d = Object.getOwnPropertyDescriptor(Navigator.prototype, 'webdriver');
        d.get = new Proxy(d.get, {apply(f, me, args) { Reflect.apply(f, me, args); return false; }});
        Object.defineProperty(Navigator.prototype, 'webdriver', d);
    }"""

    @classmethod
    def _hide_driving(cls, d) -> None:
        """Raises when it did not work: then the app's own browser takes over rather than visiting as a robot."""
        if not hasattr(getattr(d, "script", None), "pin"):
            raise RuntimeError("update the 'selenium' package (pip install -U selenium)")
        d.script.pin(cls._NOT_DRIVEN_JS)
        d.get("about:blank")
        if d.execute_script("return navigator.webdriver") is not False:
            raise RuntimeError("navigator.webdriver still says so")

    def describe(self) -> dict:
        """Your Firefox, plus the app's own browsers when they are in play (another identity, or your Firefox failed)."""
        from .browser import describe_transport
        if self._alt is not None:
            alt = describe_transport(self._alt)
            return {"engines": alt["engines"], "hidden": alt["hidden"],
                    "note": f"your Firefox could not be used ({self.start_error or 'unknown reason'})"}
        engines = ["your own Firefox"]
        if self._other is not None:
            engines += describe_transport(self._other)["engines"]
        return {"engines": engines, "hidden": bool(self.headless), "offscreen": self.offscreen, "note": self.window_note}

    def _forget_browser(self) -> None:
        d, self._driver, self._video = self._driver, None, None
        if d is not None:
            self._quit(d)
        if self._copy is not None:
            shutil.rmtree(self._copy, ignore_errors=True)                    # the copy never outlives the browser
            self._copy = None

    def close(self) -> None:
        if self._alt is not None and hasattr(self._alt, "close"):
            self._alt.close()
        if self._other is not None and hasattr(self._other, "close"):
            self._other.close()
        self._forget_browser()

    # ── a hit ──────────────────────────────────────────────────────────────
    @staticmethod
    def _status(d) -> int:
        try:
            s = d.execute_script("const n = performance.getEntriesByType('navigation')[0]; return n ? n.responseStatus : 0")
            return int(s) or 200
        except Exception:
            return 200

    def _click_through(self, d, hd: HumanDriver, target: Target) -> bool:
        """Click the result on the search page we are still on, like a person (False: open the address instead)."""
        import urllib.parse
        bare = (urllib.parse.urlparse(target.url).hostname or "").removeprefix("www.")
        try:
            from selenium.webdriver import ActionChains
            from selenium.webdriver.common.by import By
            links = d.find_elements(By.CSS_SELECTOR, f'a[href*="{bare}"]')
            if not bare or not links:
                return False
            link = links[0]
            d.execute_script("arguments[0].removeAttribute('target'); arguments[0].scrollIntoView({block:'center'})", link)
            hd.pause(hd.rng.uniform(0.3, 1.2))
            ActionChains(d).move_to_element(link).pause(hd.rng.uniform(0.08, 0.3)).click().perform()
            return True
        except Exception:
            return False

    def _activity_click(self, d, hd: HumanDriver, target: Target) -> bool:
        """A step of an activity: back to the list it was on and a click on the link, as a person gets there. Shops show a page
        that was opened by its address alone as an empty one."""
        from selenium.webdriver import ActionChains

        from .browser import LINK_TO_JS, link_path
        want, came_from, self._clicked = link_path(target.url), self._clicked, None
        try:
            if d.current_url != target.referer:
                if came_from == (target.referer, d.current_url):
                    d.back()
                elif target.role == "result" and \
                        urllib.parse.urlparse(target.referer).hostname == urllib.parse.urlparse(target.url).hostname:
                    self._open(d, target.referer)
                hd.pause(hd.rng.uniform(0.8, 4.0))
            before = d.current_url
            link = d.execute_script(f"return ({LINK_TO_JS})(arguments[0])", want) if want and before == target.referer else None
            if link is None:
                return False
            d.execute_script("arguments[0].removeAttribute('target'); arguments[0].scrollIntoView({block:'center'})", link)
            hd.pause(hd.rng.uniform(0.4, 1.4))
            try:
                ActionChains(d).move_to_element(link).pause(hd.rng.uniform(0.08, 0.3)).click().perform()
            except Exception:
                pass
            if not self._moved(d, before, 4.0):               # a banner lay over the link: press it as the keyboard would
                d.execute_script("arguments[0].click()", link)
                if not self._moved(d, before, 8.0):
                    return False
            self._clicked = (target.referer, d.current_url)
            return True
        except Exception:
            return False

    @staticmethod
    def _moved(d, before: str, within: float) -> bool:
        """Wait for a click to open another page, and for that page to be there."""
        end = time.time() + within
        while time.time() < end and d.current_url == before:
            time.sleep(0.1)
        if d.current_url == before:
            return False
        end = time.time() + 10
        while time.time() < end and d.execute_script("return document.readyState") == "loading":
            time.sleep(0.1)
        return True

    @staticmethod
    def _not_you(identity) -> bool:
        """Not your own browser. (It went by the persona's name, but your own browser's persona is "desktop-firefox" or the
        like, never "own": so your Firefox was never used at all.)"""
        return bool(getattr(identity, "mobile", False)) or not (
            getattr(identity, "own", False) or getattr(identity, "persona", "own") in ("own", "", None))

    @staticmethod
    def _page_now(d) -> tuple[float, int]:
        """(when the page on screen was opened, how much text it has)."""
        try:
            at, text = d.execute_script("return [performance.timeOrigin, document.body ? document.body.innerText.length : 0]")
            return float(at), int(text)
        except Exception:
            return 0.0, 0

    def _open(self, d, url: str) -> None:
        """Open an address. When its time is up but there is a new page with something to read on it, loading is stopped
        there, as with the Stop button, and the visit goes on."""
        from selenium.common.exceptions import TimeoutException
        before = self._page_now(d)[0]
        try:
            d.get(url)
        except TimeoutException:
            at, text = self._page_now(d)
            if at == before or text < READABLE:
                raise
            d.execute_script("window.stop()")

    def _end_video(self, d, only_if_over: bool = True) -> None:
        """Close the tab a video was playing in, once its time is up or another one is about to start."""
        if self._video is None or (only_if_over and time.time() < self._video[1]):
            return
        tab, self._video = self._video[0], None
        try:
            here = d.current_window_handle
            d.switch_to.window(tab)
            d.close()
            d.switch_to.window(here)
        except Exception:
            try:
                d.switch_to.window(d.window_handles[-1])
            except Exception:
                pass                                     # the browser itself is gone: the visit finds out and starts it again

    def _gone(self) -> bool:
        """Has the browser itself crashed or been closed?"""
        try:
            self._driver.execute_script("return 1")
            return False
        except Exception:
            return True

    def _use_alt(self, reason: str) -> bool:
        self.start_error = reason
        if self._alt_factory is None:
            return False
        self._alt = self._alt_factory()
        return self._alt is not None

    def hit(self, identity, target: Target) -> HitResult:
        if target.kind != "html":
            return self.fallback.hit(identity, target)
        from .browser import host_listed
        if host_listed(urllib.parse.urlparse(target.url).hostname or "", self.deny_hosts):
            return HitResult(None, error="blocked: a host on the malware list")
        if self._alt is not None:
            return self._alt.hit(identity, target)
        if self._alt_factory is not None and self._not_you(identity):
            # User agent "Mix": the identities that don't use your own browser's user agent (and phones, which your
            # Firefox can't be) browse in the app's own browsers, so the noise also looks like other machines.
            if self._other is None:
                self._other = self._alt_factory()
            if self._other is not None:
                return self._other.hit(identity, target)
        try:
            self._ensure()
        except Exception as exc:
            reason = str(exc).splitlines()[0][:150] if str(exc) else repr(exc)
            self._forget_browser()
            if self._alt_factory is not None:                    # don't fail forever: use the app's own browser
                self.on_event("warn", f"Your Firefox could not be started ({reason}). Using the app's own browsers instead.")
            if self._use_alt(reason):
                return self._alt.hit(identity, target)
            return HitResult(None, error=f"{self.label} unavailable: {reason}")
        res = self._visit(target)
        res.via = self.VIA
        if res.ok or not self._gone():
            self._deaths = 0 if res.ok else self._deaths
            return res
        # It crashed, or its window was closed. It used to stay that way, and every visit after it failed until the app
        # was started again.
        self._deaths += 1
        self._forget_browser()
        if self._deaths >= MAX_DEATHS:
            why = f"it closed by itself {self._deaths} times in a row"
            if self._alt_factory is not None:
                self.on_event("warn", f"{self.label[:1].upper() + self.label[1:]} is not used any more: {why}. "
                                      "Using the app's own browsers instead.")
            if self._use_alt(why):
                return self._alt.hit(identity, target)
        elif self._deaths == 1:
            self.on_event("info", f"{self.label[:1].upper() + self.label[1:]} had closed, so it is started again.")
            return self.hit(identity, target)
        return HitResult(None, error=f"{self.label} closed during the visit")

    def _visit(self, target: Target) -> HitResult:
        d = self._driver
        if self.cookie_hours and time.time() - self._cookies_at > self.cookie_hours * 3600 * self.rng.uniform(.6, 1.4):
            try:
                d.delete_all_cookies()
            except Exception:
                pass
            self._cookies_at = time.time()
        self._end_video(d, only_if_over=not target.watch)
        hd = HumanDriver(self.rng, SeleniumActuator(d, self.stop_event), scale=self.scale())
        t0 = time.time()
        try:
            d.set_page_load_timeout(max(10.0, float(target.timeout)))
            clicked = bool(target.activity and target.referer) and self._activity_click(d, hd, target)
            if not target.activity and target.role == "result" and target.referer and d.current_url == target.referer:
                clicked = self._click_through(d, hd, target)
            if not clicked:
                self._open(d, target.url)
            load_ms = (time.time() - t0) * 1000.0
            status = self._status(d)
            html = d.page_source or ""
            self.nav_log.append({"t": time.time(), "url": d.current_url, "via": "click" if clicked else "address"})
            if target.role == "adult":
                from .browser import ADULT_PAGE_JS
                try:
                    d.execute_script(f"({ADULT_PAGE_JS})(arguments[0])", bool(target.watch))
                except Exception:
                    pass
            left, watch = 0.0, target.watch and target.role != "adult"
            if watch:
                from .browser import WATCH_BYTES_PER_S, video_note, watch_video
                stats, left = watch_video(hd, lambda js: d.execute_script(f"return ({js})()"), target.dwell or 60.0)
            else:
                stats = hd.serp() if target.role == "search" else hd.watch(target.dwell or 60.0) if target.watch \
                    else hd.browse(dwell=target.dwell)
            try:                             # results that arrived while reading (a page is opened before all of it is there)
                html = d.page_source or html
            except Exception:
                pass
            res = HitResult(status, html[:4_000_000 if target.activity else 400_000])     # (shops' lists of products are long pages)
            res.load_ms, res.final_url = load_ms, d.current_url
            res.on_page_s = float(stats.get("seconds", 0) or 0)
            res.bytes = len(html)
            parts = [self.label + " " + ("click" if clicked else "address") + " 🖥",
                     f"{stats.get('scrolls', 0)} scrolls", f"{int(float(stats.get('depth', 0) or 0) * 100)}% depth",
                     f"{float(stats.get('seconds', 0) or 0):.0f}s on page"]
            if stats.get("serp"):
                parts.insert(1, f"results: {stats['serp']}")
            if stats.get("back_scrolls"):
                parts.append(f"{stats['back_scrolls']} scroll-back")
            if stats.get("selections"):
                parts.append(f"{stats['selections']} text selected")
            res.detail = ", ".join(parts)                 # the same behaviour notes the app's own browsers give
            res.login_wall = res.foreign = False
            if watch:
                res.detail += f", {video_note(left, stats)}"
                if stats.get("playing"):
                    res.bytes += int((float(stats.get("seconds", 0) or 0) + left) * WATCH_BYTES_PER_S)
                if left:                                 # it goes on in this tab; the next pages open in a new one
                    tab = d.current_window_handle
                    d.switch_to.new_window("tab")
                    self._video = (tab, time.time() + left)
            return res
        except Exception as exc:
            msg = str(exc).splitlines()[0][:200] if str(exc) else repr(exc)
            if "timeout" in msg.lower() or "timed out" in msg.lower():
                msg = "page took too long to load"
            return HitResult(None, error=msg)


def support(override: str = "") -> tuple[bool, str]:
    """(usable, reason): Selenium installed, Firefox found, and a profile to copy."""
    try:
        import selenium  # noqa: F401
    except ImportError:
        return False, "the 'selenium' package is not installed (pip install selenium)"
    exe, why = find_firefox(override)
    if not exe:
        return False, why
    if default_profile() is None:
        return False, "no Firefox profile was found to copy"
    return True, exe

"""The user-agent pool: browsers from the last two years, desktop and phone.

Nothing here is a raw string copied from one machine. Every browser UA is built from
a template and a release: Chrome, Chromium and Firefox majors come from ua_catalog.py
(which tools/build_ua_catalog.py regenerates from the official release calendars), and
iPhone Safari releases are listed below. Commonness is modelled from release age, so
the newest two or three versions of each browser are the ones most often chosen.

Only real browsers are listed: no command-line or library clients.

Phones: by default noise identities are phones 10% of the time, and phones are an
iPhone 13 (Safari). Other devices, or a mix of phones, can be chosen in Settings.
"""
from __future__ import annotations

import hashlib
import random
import re
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

from . import ua_catalog

# Desktop browsers, relative to each other (sums to 1).
DESKTOP_WEIGHTS = {
    "desktop-chrome": 0.60,
    "desktop-firefox": 0.34,
    "desktop-chromium": 0.06,
}
# When the noise browser has Firefox, Firefox leads (it is tried before Chromium); when it does not, no
# noise identity claims to be Firefox, so a user agent never disagrees with the engine that runs it.
_FIREFOX_ENGINE: bool | None = None          # None = the plain weights above


def set_firefox_engine(available: bool | None) -> None:
    global _FIREFOX_ENGINE
    _FIREFOX_ENGINE = available


def desktop_weights() -> dict:
    if _FIREFOX_ENGINE is None:
        return dict(DESKTOP_WEIGHTS)
    if _FIREFOX_ENGINE:
        return {"desktop-firefox": 0.55, "desktop-chrome": 0.38, "desktop-chromium": 0.07}
    return {"desktop-firefox": 0.0, "desktop-chrome": 0.90, "desktop-chromium": 0.10}


DEFAULT_MOBILE_SHARE = 0.10
DEFAULT_DEVICE = "iPhone 13"

# Phones we can emulate. viewport = the page area a person sees in the browser (CSS px);
# screen = the whole device screen (CSS px), which is what `screen.width/height` report.
MOBILE_DEVICES = {
    "iPhone 13": {"kind": "ios", "viewport": (390, 664), "screen": (390, 844), "dpr": 3.0},
    "iPhone 15": {"kind": "ios", "viewport": (393, 659), "screen": (393, 852), "dpr": 3.0},
    "iPhone SE (3rd gen)": {"kind": "ios", "viewport": (375, 553), "screen": (375, 667), "dpr": 2.0},
    "Pixel 7": {"kind": "android", "viewport": (412, 839), "screen": (412, 915), "dpr": 2.625},
    "Galaxy S24": {"kind": "android", "viewport": (360, 780), "screen": (360, 780), "dpr": 3.0},
}
# "Mix of phones": how often each device is picked.
DEVICE_MIX = {"iPhone 13": 0.45, "iPhone 15": 0.20, "iPhone SE (3rd gen)": 0.10,
              "Pixel 7": 0.15, "Galaxy S24": 0.10}

# iPhone Safari releases (Safari version, OS token in the UA, release month, weight).
# Since iOS 26, Safari freezes the OS token (18_6, then 18_6_2, then 18_7) and only the
# Version/ token tracks the real release. 27.x is assumed to keep 18_7 (not yet confirmed).
# Maintained by hand: Apple publishes no machine-readable calendar.
IOS_SAFARI = [
    ("27.0", "18_7", "2026-09", 1.0),
    ("26.6", "18_7", "2026-07", 0.55),
    ("26.5", "18_7", "2026-05", 0.30),
    ("26.4", "18_7", "2026-03", 0.16),
    ("26.3", "18_7", "2026-01", 0.09),
    ("26.2", "18_7", "2025-12", 0.05),
    ("26.1", "18_6_2", "2025-11", 0.03),
    ("26.0", "18_6", "2025-09", 0.02),
    ("18.6", "18_6", "2025-07", 0.02),
    ("18.5", "18_5", "2025-05", 0.01),
    ("18.4", "18_4", "2025-03", 0.01),
    ("18.3", "18_3", "2025-01", 0.005),
    ("18.2", "18_2", "2024-12", 0.005),
    ("18.1", "18_1", "2024-10", 0.005),
]

_WIN = "Windows NT 10.0; Win64; x64"
_MAC = "Macintosh; Intel Mac OS X 10_15_7"
_LINUX = "X11; Linux x86_64"
PERSONAS = list(DESKTOP_WEIGHTS) + ["mobile-iphone", "mobile-chrome"]


def _entry(ua: str, platform: str, *, persona: str, chromium: bool = False, mobile: bool = False,
           weight: float = 1.0, release: str = "") -> dict:
    return {"ua": ua, "platform": platform, "persona": persona, "chromium": chromium,
            "mobile": mobile, "weight": weight, "release": release, "id": ua_id(ua)}


def ua_id(ua: str) -> str:
    """Short, stable id for a user agent string (used for pinning)."""
    return hashlib.sha1(ua.encode("utf-8")).hexdigest()[:10]


def _chrome(major: int) -> str:
    return f"Chrome/{major}.0.0.0"


def iphone_safari_ua(version: str, os_token: str) -> str:
    return (f"Mozilla/5.0 (iPhone; CPU iPhone OS {os_token} like Mac OS X) AppleWebKit/605.1.15 "
            f"(KHTML, like Gecko) Version/{version} Mobile/15E148 Safari/604.1")


def build_pool() -> dict[str, list[dict]]:
    pool: dict[str, list[dict]] = {p: [] for p in PERSONAS}

    for major, released, w in ua_catalog.CHROME:
        for os_tok, plat in ((_WIN, "Windows"), (_MAC, "macOS"), (_LINUX, "Linux")):
            pool["desktop-chrome"].append(_entry(
                f"Mozilla/5.0 ({os_tok}) AppleWebKit/537.36 (KHTML, like Gecko) "
                f"{_chrome(major)} Safari/537.36", plat, persona="desktop-chrome", chromium=True,
                weight=w / 3, release=released))
        pool["mobile-chrome"].append(_entry(
            f"Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) "
            f"{_chrome(major)} Mobile Safari/537.36", "Android", persona="mobile-chrome",
            chromium=True, mobile=True, weight=w, release=released))

    for major, released, w in ua_catalog.CHROMIUM:
        pool["desktop-chromium"].append(_entry(
            f"Mozilla/5.0 ({_LINUX}) AppleWebKit/537.36 (KHTML, like Gecko) "
            f"Chromium/{major}.0.0.0 {_chrome(major)} Safari/537.36", "Linux",
            persona="desktop-chromium", chromium=True, weight=w, release=released))

    for major, released, w in ua_catalog.FIREFOX + ua_catalog.FIREFOX_ESR:
        for os_tok, plat in (("Windows NT 10.0; Win64; x64", "Windows"),
                             ("Macintosh; Intel Mac OS X 10.15", "macOS"),
                             ("X11; Linux x86_64", "Linux")):
            pool["desktop-firefox"].append(_entry(
                f"Mozilla/5.0 ({os_tok}; rv:{major}.0) Gecko/20100101 Firefox/{major}.0",
                plat, persona="desktop-firefox", weight=w / 3, release=released))

    for version, os_token, released, w in IOS_SAFARI:      # Safari sends no client hints
        pool["mobile-iphone"].append(_entry(
            iphone_safari_ua(version, os_token), "iOS", persona="mobile-iphone",
            mobile=True, weight=w, release=released))
    return pool


def latest_firefox_esr() -> int:
    return max(m for m, _, _ in ua_catalog.FIREFOX_ESR)


def latest_firefox() -> int:
    return max(m for m, _, _ in ua_catalog.FIREFOX)


def _phone_kinds(device: str) -> dict[str, float]:
    """Share of phones that are iPhones vs Android for a device setting."""
    if device == "mix":
        ios = sum(w for d, w in DEVICE_MIX.items() if MOBILE_DEVICES[d]["kind"] == "ios")
        return {"mobile-iphone": ios, "mobile-chrome": 1 - ios}
    kind = MOBILE_DEVICES.get(device, MOBILE_DEVICES[DEFAULT_DEVICE])["kind"]
    return {"mobile-iphone": 1.0, "mobile-chrome": 0.0} if kind == "ios" else \
        {"mobile-iphone": 0.0, "mobile-chrome": 1.0}


def persona_weights(mobile_share: float = DEFAULT_MOBILE_SHARE, device: str = DEFAULT_DEVICE) -> dict:
    out = {p: (1 - mobile_share) * w for p, w in desktop_weights().items()}
    for p, w in _phone_kinds(device).items():
        out[p] = mobile_share * w
    return out


def library(mobile_share: float = DEFAULT_MOBILE_SHARE, device: str = DEFAULT_DEVICE) -> list[dict]:
    """Every browser user agent, flattened, with its share of picks (percent)."""
    pool = build_pool()
    pw = persona_weights(mobile_share, device)
    rows = []
    for persona, entries in pool.items():
        wsum = sum(e["weight"] for e in entries) or 1.0
        for e in entries:
            rows.append({**e, "group": persona, "share": round(100 * pw[persona] * e["weight"] / wsum, 2)})
    return rows


def pick_device(rng: random.Random, device: str, kind: str) -> str:
    """A concrete phone model for this identity."""
    if device != "mix" and MOBILE_DEVICES.get(device, {}).get("kind") == kind:
        return device
    names = [d for d in DEVICE_MIX if MOBILE_DEVICES[d]["kind"] == kind]
    return rng.choices(names, weights=[DEVICE_MIX[d] for d in names])[0]


def sample_entry(rng: random.Random, mobile_share: float = DEFAULT_MOBILE_SHARE,
                 device: str = DEFAULT_DEVICE) -> dict:
    """One user agent drawn the same way new identities are drawn (phones get a device)."""
    pool = build_pool()
    pw = persona_weights(mobile_share, device)
    personas = [p for p in pw if pw[p] > 0]
    persona = rng.choices(personas, weights=[pw[p] for p in personas])[0]
    entries = pool[persona]
    e = dict(rng.choices(entries, weights=[x["weight"] for x in entries])[0])
    if e["mobile"]:
        e["device"] = pick_device(rng, device, "ios" if persona == "mobile-iphone" else "android")
    return e


def entry_from_ua(ua: str) -> dict:
    """Describe a user agent string (e.g. your own browser's) in the same shape as the pool."""
    ua = ua.strip()
    if "iPhone" in ua or "iPad" in ua:
        persona = "mobile-iphone"
    elif "Android" in ua and "Mobile" in ua:
        persona = "mobile-chrome"
    elif "Chromium/" in ua:
        persona = "desktop-chromium"
    elif "Chrome/" in ua:
        persona = "desktop-chrome"
    elif "Firefox/" in ua:
        persona = "desktop-firefox"
    else:
        persona = "own"
    chromium = ("Chrome/" in ua or "Chromium/" in ua) and "CriOS" not in ua
    mobile = "Mobile" in ua or "iPhone" in ua or "iPad" in ua
    if "Android" in ua:
        plat = "Android"
    elif "iPhone" in ua or "iPad" in ua:
        plat = "iOS"
    elif "Windows" in ua:
        plat = "Windows"
    elif "Macintosh" in ua:
        plat = "macOS"
    else:
        plat = "Linux"
    e = _entry(ua, plat, persona=persona, chromium=chromium, mobile=mobile, weight=1.0)
    if mobile:
        e["device"] = DEFAULT_DEVICE if plat == "iOS" else "Pixel 7"
    return e


class UaChooser:
    """Decides which user agent new noise identities use.

    mode "pin": always the pinned one (your own browser, or one library entry).
    mode "rotate": a random library entry, re-drawn every hour or every day.
    mode "mix": each new identity uses your own browser's user agent with probability ua_own_share and a
    freshly drawn random library entry otherwise (so "70% real, 30% random").
    The draw is cached for the whole period, so one period looks like one device.
    `mobile` returns (phone share, device setting) and may change hour to hour.

    The own-browser share is the setting (`ua_own_share`), honoured as it stands:
    each identity draws its own browser against it, so the mix is probabilistic
    per identity — which browser any one identity gets is never fixed — while the
    share over many identities is the share you asked for.
    """

    def __init__(self, rng: random.Random, cfg, clock=time.time, mobile=None):
        self.rng, self.cfg, self.clock = rng, cfg, clock
        self.mobile = mobile or (lambda: (DEFAULT_MOBILE_SHARE, DEFAULT_DEVICE))
        self._key = None
        self._entry: dict | None = None

    def _refresh(self, entry: dict) -> dict:
        if getattr(self.cfg, "ua_refresh", "installed") != "catalog":
            return entry
        from .ua_refresh import version_for
        ua, _ = version_for(entry["ua"], "catalog", self.cfg.ua_delay_days, date.fromtimestamp(self.clock()))
        return dict(entry, ua=ua, id=ua_id(ua)) if ua != entry["ua"] else entry

    def _own_entry(self) -> dict | None:
        """Your own browser, marked as yours: with "your own Firefox" as the engine, these visits run in it."""
        if not self.cfg.own_ua.strip():
            return None
        return self._refresh(dict(entry_from_ua(self.cfg.own_ua), own=True))

    def pinned_entry(self) -> dict | None:
        pin = (self.cfg.ua_pin or "").strip()
        if pin == "own":
            return self._own_entry()
        for e in library():
            if e["id"] == pin:
                e = {k: v for k, v in e.items() if k not in ("group", "share")}
                if e["mobile"]:
                    e["device"] = DEFAULT_DEVICE if e["persona"] == "mobile-iphone" else "Pixel 7"
                return self._refresh(e)
        return None

    def _period_key(self) -> str:
        t = time.localtime(self.clock())
        if self.cfg.rotate_every == "day":
            return f"{t.tm_year}-{t.tm_yday}"
        return f"{t.tm_year}-{t.tm_yday}-{t.tm_hour}"

    def choose(self) -> dict:
        if self.cfg.ua_mode == "mix":
            own, mine = self._own_entry(), float(self.cfg.ua_own_share)
            share, device = self.mobile()
            if own is None or own.get("mobile"):           # nobody to share with, or your own browser is the phone
                return own if own is not None and self.rng.random() < mine else sample_entry(self.rng, share, device)
            # Both settings count out of all identities: 85% yours and 10% phones leave 5% for other computers. Your own
            # browser used to be drawn first and the phones out of the rest, so "10% phones" came out as 1.5%. Where the two
            # add up to more than everything, yours gives way, unless it is set to 100%.
            share = 0.0 if mine >= 1 else min(1.0, max(0.0, float(share)))
            x = self.rng.random()
            if x < share:
                return sample_entry(self.rng, 1.0, device)
            return own if x < share + min(mine, 1.0 - share) else sample_entry(self.rng, 0.0, device)
        if self.cfg.ua_mode == "pin":
            e = self.pinned_entry()
            if e is not None:
                return e
        key = self._period_key()
        if key != self._key or self._entry is None:
            self._key = key
            share, device = self.mobile()
            self._entry = sample_entry(self.rng, share, device)
        return self._entry


def installed_major(exe: str) -> str:
    """The main version number of an installed browser ("158"), without opening it; "" when it can't be told."""
    p = Path(exe)
    for ini in (p.parent / "application.ini", p.parent.parent / "Resources" / "application.ini"):      # Firefox
        try:
            m = re.search(r"^Version=(\d+)", ini.read_text(encoding="utf-8", errors="replace"), re.M)
        except OSError:
            continue
        if m:
            return m.group(1)
    if sys.platform == "win32":                       # --version would open a window; Chrome keeps a folder per version
        try:
            found = [int(d.name.split(".")[0]) for d in p.parent.iterdir() if re.fullmatch(r"\d+(\.\d+){3}", d.name)]
        except OSError:
            found = []
        return str(max(found)) if found else ""
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"\b(\d+)\.\d", out)
    return m.group(1) if m else ""


def _this_os() -> str:
    return {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, "Linux")


def firefox_ua(exe: str) -> dict:
    """{"ua": ...} for the Firefox installed here, or {"error": ...}. Firefox's user agent holds only system and version."""
    major = installed_major(exe)
    if not major:
        return {"error": "could not read your Firefox's version"}
    ua = next(e["ua"] for e in build_pool()["desktop-firefox"] if e["platform"] == _this_os())
    return {"ua": re.sub(r"(rv:|Firefox/)\d+", rf"\g<1>{major}", ua)}


def refreshed_ua(ua: str, exe: str) -> str:
    """`ua` moved up to the version of the same browser installed here now. A user agent learned months ago would
    otherwise claim a version you have long left. Another browser's or another system's is returned as it is."""
    e = entry_from_ua(ua)
    m = re.search(r"(?:Firefox|Chrome)/(\d+)", ua)
    if e["mobile"] or e["platform"] != _this_os() or not m:
        return ua
    name = Path(exe).name.lower()
    fam = "firefox" if "firefox" in name else "edge" if "edge" in name else "chrome"
    if fam != ("firefox" if "Firefox/" in ua else "edge" if "Edg/" in ua else "chrome"):
        return ua
    new = installed_major(exe)
    if not new or int(new) <= int(m.group(1)):
        return ua
    return re.sub(rf"(rv:|Firefox/|Chrome/|Chromium/|Edg/){m.group(1)}\b", rf"\g<1>{new}", ua)


def detect_own_ua(timeout: float = 45) -> dict:
    """Read this computer's installed browser user agent by starting it briefly (headless).

    Returns {"ua": ...} or {"error": ...}. Needs the playwright package and a
    Chromium-family browser; otherwise paste your UA by hand (chrome://version).
    """
    from .browser import find_browser, playwright_problem
    if playwright_problem():
        from . import systembrowser
        if not systembrowser.usable():
            return {"error": "Playwright is not installed here; paste your browser's user agent instead."}
        t = systembrowser.SystemBrowserTransport(systembrowser.support()[1])
        try:
            t._ensure()
            return {"ua": t.user_agent}
        except Exception as exc:
            return {"error": f"Could not start your browser to read its user agent: {exc}"}
        finally:
            t.close()
    from playwright.sync_api import sync_playwright
    exe = find_browser()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=exe, timeout=timeout * 1000)
            try:
                page = browser.new_page()
                ua = page.evaluate("navigator.userAgent")
            finally:
                browser.close()
    except Exception as exc:
        return {"error": f"Could not start your browser to read its user agent: {exc}"}
    return {"ua": ua.replace("HeadlessChrome/", "Chrome/")}

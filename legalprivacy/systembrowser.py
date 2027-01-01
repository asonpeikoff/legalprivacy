"""The clearnet lane's browser without Playwright: this computer's own Chromium or Chrome, through its ChromeDriver.

Playwright is what the app prefers. Linux distributions ship Chromium with a matching ChromeDriver and Selenium, but no
working Playwright (Fedora has none; Debian's Python half and Node half don't match, Debian bug 1129581), so a copy installed
from a distribution uses this. It browses with a blank profile that is deleted when the browser closes. Every identity is this
one browser with its real user agent, because pretending to be another browser needs what only Playwright's lane does.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import urllib.parse
from pathlib import Path

from .realfirefox import RealFirefoxTransport
from .transports import HitResult

DRIVERS = ("chromedriver", "chromium.chromedriver", "/usr/lib/chromium/chromedriver", "/usr/lib/chromium-browser/chromedriver",
           "/usr/lib64/chromium-browser/chromedriver")

CHECK_HOST = "legalprivacy-check.localhost"      # on the block list too: opened once to see that the list works
CHECK_URL = f"http://{CHECK_HOST}:47991/"        # (it is this computer, so without the list the error is another one)
MAX_ARG = 120_000                                # Linux takes no single argument over 128 KiB


def find_driver() -> str | None:
    return next((p for p in map(shutil.which, DRIVERS) if p), None)


def support() -> tuple[bool, str]:
    """(usable, the browser program or why not)."""
    from .browser import find_browser
    try:
        import selenium  # noqa: F401
    except ImportError:
        return False, "the 'selenium' package is not installed"
    exe = find_browser()
    if not exe:
        return False, "No Chrome, Edge, Brave or Chromium found on this computer"
    if not find_driver():
        return False, "ChromeDriver is not installed (package chromium-driver or chromedriver)"
    return True, exe


class SystemBrowserTransport(RealFirefoxTransport):
    """RealFirefoxTransport's visits (people-like reading, clicks from results), in Chromium with a blank profile."""
    label = "Chromium"

    def __init__(self, executable: str, deny_hosts=None, low_data: bool = False, **kw):
        super().__init__(firefox=executable, profile=Path("."), **kw)
        self.executable, self.deny_hosts, self.low_data = executable, deny_hosts, low_data
        self._extra_args: list[str] = []
        self._by_name = False                    # block by name instead of by rule list (Google Chrome)
        from .browser import chromium_name
        self.name = chromium_name(executable)
        self.label = f"this computer's {self.name}"

    def _arguments(self, user_agent: str | None) -> list[str]:
        from . import fingerprint
        from .browser import NO_WEBRTC_AROUND_PROXY
        from .paths import getenv
        w, h = fingerprint.window_size(fingerprint.seed_state()["seed"])
        args = [f"--user-data-dir={self._copy}", "--disable-blink-features=AutomationControlled", "--no-default-browser-check",
                "--no-first-run", "--disable-background-networking", "--enable-unsafe-swiftshader", "--log-level=3",
                "--safebrowsing-disable-auto-update", "--dns-prefetch-disable", "--password-store=basic", f"--window-size={w},{h}"]
        if self.headless:
            args.append("--headless=new")
        if self.silent:
            args.append("--mute-audio")
        if self.low_data:
            args.append("--blink-settings=imagesEnabled=false")
        if self.deny_hosts and self._by_name:
            args.append("--host-resolver-rules=" + self._name_rules())
        elif self.deny_hosts:
            args += [f"--load-extension={self._blocker()}", "--disable-features=DisableLoadExtensionCommandLineSwitch"]
        if self.proxy:
            args += [f"--proxy-server={self.proxy}", *NO_WEBRTC_AROUND_PROXY]
        if user_agent:
            args.append(f"--user-agent={user_agent}")
        if getenv("NO_SANDBOX") == "1" or (hasattr(os, "geteuid") and os.geteuid() == 0):
            args.append("--no-sandbox")
        return args + [a for a in self._extra_args if a not in args]

    def _blocker(self) -> Path:
        """Hosts spreading malware, refused by the browser itself in every page, frame and worker (subdomains too). It is a
        rule list with no code in it, and pages can't see that it is there."""
        d = Path(self._copy) / "lp-blocker"
        d.mkdir(exist_ok=True)
        (d / "manifest.json").write_text(json.dumps({
            "manifest_version": 3, "name": "Malware hosts", "version": "1", "permissions": ["declarativeNetRequest"],
            "declarative_net_request": {"rule_resources": [{"id": "hosts", "enabled": True, "path": "rules.json"}]}}))
        kinds = ["main_frame", "sub_frame", "stylesheet", "script", "image", "font", "object", "xmlhttprequest", "ping",
                 "media", "websocket", "other"]
        (d / "rules.json").write_text(json.dumps([{"id": 1, "action": {"type": "block"}, "condition": {
            "requestDomains": sorted({*(self.deny_hosts or ()), CHECK_HOST}), "resourceTypes": kinds}}]))
        return d

    def _name_rules(self) -> str:
        """The same list as names that don't exist, for Google Chrome, which no longer takes a rule list from its command line."""
        out, size = [], 0
        for h in (CHECK_HOST, *sorted(self.deny_hosts or ())):
            rule = f"MAP {h} ~NOTFOUND,MAP *.{h} ~NOTFOUND"
            size += len(rule) + 1
            if size > MAX_ARG:
                self.on_event("info", f"Google Chrome takes only {len(out)} of the {len(self.deny_hosts)} malware hosts; "
                                      "Chromium takes them all.")
                break
            out.append(rule)
        return ",".join(out)

    def _refuses(self, d) -> bool:
        """Does it really refuse a host on the list? (Chrome shows its own "blocked" page; an unknown name is an error.)"""
        try:
            d.get(CHECK_URL)
            return "ERR_BLOCKED_BY_CLIENT" in d.page_source
        except Exception as exc:
            return "ERR_NAME_NOT_RESOLVED" in str(exc)

    def _launch(self, user_agent: str | None):
        """Start it; where it can't have its sandbox (a small container), start it as the Playwright lane then does."""
        make = self._factory or self._start
        try:
            return make(user_agent)
        except Exception as exc:
            if self._extra_args or self._factory is not None:
                raise
            self._extra_args = ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"]
            d = make(user_agent)
            self.on_event("warn", "The browser only started with changed settings (" + " ".join(self._extra_args)
                                  + f"); using those from now on. The reason: {' '.join(str(exc).split())[:200]}")
            return d

    def _start(self, user_agent: str | None):
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
        opts = Options()
        opts.binary_location = self.executable
        for a in self._arguments(user_agent):
            opts.add_argument(a)
        opts.add_experimental_option("excludeSwitches", ["enable-automation"])
        opts.add_experimental_option("prefs", {"download_restrictions": 3,               # a page can't save files here
                                               "credentials_enable_service": False})
        return webdriver.Chrome(options=opts, service=Service(find_driver()))

    def _ensure(self) -> None:
        if self._driver is not None:
            return
        from .browser import BrowserTransport
        self._copy = Path(tempfile.mkdtemp(prefix=f"lp-chromium-{os.getpid()}-"))
        try:
            d, ua = self._start_as_itself()
            if self.deny_hosts and not self._refuses(d):
                if not self._by_name and not self.proxy:         # (through a proxy, names are looked up by the proxy)
                    d.quit()
                    self._by_name = True
                    d, ua = self._start_as_itself()
                if not self._refuses(d):
                    self.on_event("warn", "This browser would not take the list of malware hosts, so only visits that go straight "
                                          "to one are refused.")
            d.get("about:blank")
            d.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": BrowserTransport._NO_POPUPS_JS})
            if "Headless" in ua or d.execute_script("return navigator.webdriver"):
                raise RuntimeError("it can't be kept from telling sites it is automated")
        except Exception:
            self.close()                      # nothing left running, and the next visit starts afresh
            raise
        self.user_agent = ua
        version = (re.search(r"Chrome/(\d+)", ua) or ["", "?"])[1]
        self.on_event("info", f"Real browser started: {self.name} {version} ({'headless' if self.headless else 'visible'}), "
                              "through ChromeDriver")

    def _start_as_itself(self):
        """(driver, user agent). A hidden browser is started again with its normal name, so its workers don't say "Headless"."""
        d = self._driver = self._launch(None)
        ua = str(d.execute_script("return navigator.userAgent"))
        if "Headless" in ua:
            d.quit()
            d = self._driver = self._launch(ua.replace("HeadlessChrome/", "Chrome/"))
            ua = str(d.execute_script("return navigator.userAgent"))
        return d, ua

    VIA = "app"

    def hit(self, identity, target):
        from .browser import host_listed
        if host_listed(urllib.parse.urlparse(target.url).hostname or "", self.deny_hosts):
            return HitResult(None, error="blocked: a host on the malware list")
        return super().hit(identity, target)

    def describe(self) -> dict:
        return {"engines": [self.label], "hidden": bool(self.headless), "note": ""}


def usable() -> bool:
    return sys.platform.startswith("linux") and support()[0]

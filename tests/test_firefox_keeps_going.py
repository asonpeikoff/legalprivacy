"""Your own Firefox as the noise browser: it survives crashes and unfinished pages, matches your screen, and asks nobody for a driver."""
import random
import threading
from types import SimpleNamespace as NS

import pytest

from legalprivacy import drivers, screeninfo
from legalprivacy import realfirefox as RF
from legalprivacy.transports import HitResult, Target

selenium_errors = pytest.importorskip("selenium.common.exceptions")


class Fake:
    """Enough of a Selenium Firefox. `stuck`: pages never finish; `text`: how much of them can be read by then."""
    def __init__(self, stuck=False, text=4000):
        self.dead, self.stuck, self.text, self.gets, self.opened, self.quits = False, stuck, text, [], 1.0, 0
        self.current_url, self.page_source, self.stopped = "about:blank", "<html>ok</html>", 0

    def _alive(self):
        if self.dead:
            raise selenium_errors.InvalidSessionIdException("Tried to run command without establishing a connection")

    def execute_script(self, script, *a):
        self._alive()
        if "window.stop" in script:
            self.stopped += 1
        if "timeOrigin" in script:
            return [self.opened, self.text]
        return {"navigator.userAgent": "Mozilla/5.0 Firefox/162.0", "responseStatus": 200}.get(
            next((k for k in ("navigator.userAgent", "responseStatus") if k in script), ""), 1000 if "scrollHeight" in script else 0) \
            if "innerWidth" not in script else [1280, 720]

    def get(self, url):
        self._alive()
        self.gets.append(url)
        if self.stuck:
            if self.text:
                self.opened += 1                # the new page arrived, it just never finishes
            raise selenium_errors.TimeoutException("Navigation timed out after 10000 ms")
        self.opened, self.current_url = self.opened + 1, url

    def quit(self):
        self.quits += 1

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: []


def _tr(tmp_path, made, said=None, **kw):
    prof = tmp_path / "real"
    prof.mkdir(exist_ok=True)
    it = iter(made)
    return RF.RealFirefoxTransport("/usr/bin/firefox", prof, stop_event=threading.Event(), scale=lambda: 0.001,
                                   rng=random.Random(1), driver_factory=lambda copy: next(it),
                                   on_event=lambda lvl, msg: said is not None and said.append((lvl, msg)), **kw)


URL = "https://www.example.org/story"


def test_a_page_you_can_read_counts_even_when_an_advert_never_finishes(tmp_path):
    d = Fake(stuck=True)
    r = _tr(tmp_path, [d]).hit(None, Target(url=URL, dwell=1.0))
    assert r.ok and d.stopped == 1                                         # loading was stopped, as with the Stop button


def test_a_page_that_never_arrives_is_still_a_failure_in_plain_words(tmp_path):
    r = _tr(tmp_path, [Fake(stuck=True, text=0)]).hit(None, Target(url=URL, dwell=1.0))
    assert not r.ok and r.error == "page took too long to load"


def test_firefox_is_started_again_when_it_crashed_or_was_closed(tmp_path):
    first, second, said = Fake(), Fake(), []
    t = _tr(tmp_path, [first, second], said)
    assert t.hit(None, Target(url=URL, dwell=1.0)).ok
    old_copy, first.dead = t._copy, True
    assert t.hit(None, Target(url=URL, dwell=1.0)).ok and second.gets == [URL]
    assert not old_copy.exists() and t._copy != old_copy
    assert any("started again" in m for _l, m in said)


def test_a_firefox_that_keeps_dying_gives_way_to_the_apps_own_browsers(tmp_path):
    def dying():
        d = Fake()
        d.get = lambda url: setattr(d, "dead", True) or d._alive()
        return d
    alt = NS(hit=lambda i, t: HitResult(200, "from the app's browser"))
    t = _tr(tmp_path, [dying() for _ in range(9)], alt_factory=lambda: alt)
    out = [t.hit(None, Target(url=URL, dwell=1.0)) for _ in range(4)]
    assert out[-1].ok and "app's browser" in out[-1].html and "closed" in t.start_error


def test_a_visible_window_without_a_screen_stays_hidden_with_your_firefox(tmp_path, monkeypatch):
    said, tried = [], []
    t = _tr(tmp_path, [], said, headless=False)
    t._factory = None

    def launch(headless):
        tried.append(headless)
        if not headless:
            raise RuntimeError("Process unexpectedly closed with status 1")
        return Fake()
    monkeypatch.setattr(t, "_launch", launch)
    assert t.hit(None, Target(url=URL, dwell=1.0)).ok and tried == [False, True]
    assert t.describe()["hidden"] and "no screen" in t.describe()["note"] and t._alt is None
    assert any(lvl == "warn" and "hidden" in m for lvl, m in said)


def test_your_firefox_refuses_hosts_on_the_malware_list(tmp_path):
    d = Fake()
    r = _tr(tmp_path, [d], deny_hosts={"bad.example"}).hit(None, Target(url="https://cdn.bad.example/x"))
    assert not r.ok and "malware" in r.error and d.gets == []


def test_an_installed_geckodriver_is_used_and_nobody_is_asked(tmp_path, monkeypatch):
    monkeypatch.delenv("SE_GECKODRIVER", raising=False)
    monkeypatch.setattr(drivers.shutil, "which", lambda n: None)
    monkeypatch.setattr(drivers, "fetch", lambda *a: pytest.fail("contacted GitHub"))
    monkeypatch.setenv("SE_CACHE_PATH", str(tmp_path))
    for v in ("0.9.0", "0.37.1", "0.36.0"):
        p = tmp_path / "geckodriver" / "linux64" / v / drivers.NAME
        p.parent.mkdir(parents=True)
        p.write_text("")
    assert "0.37.1" in drivers.geckodriver("/usr/bin/firefox")
    monkeypatch.setenv("SE_CACHE_PATH", str(tmp_path / "none"))
    said = []
    monkeypatch.setattr(drivers, "fetch", lambda *a: "/fetched")
    assert drivers.geckodriver("/usr/bin/firefox", None, lambda lvl, m: said.append(m)) == "/fetched" and "GitHub" in said[0]


def test_a_driver_download_goes_through_your_proxy_and_sends_no_statistics(monkeypatch):
    from selenium.webdriver.common import selenium_manager as SM
    got = []
    monkeypatch.setattr(SM.SeleniumManager, "binary_paths", lambda self, args: got.extend(args) or {"driver_path": "/d"})
    assert drivers.fetch("/usr/bin/firefox", "socks5://127.0.0.1:9") == "/d"
    assert "--avoid-stats" in got and got[got.index("--proxy") + 1] == "socks5://127.0.0.1:9"


def test_the_screen_is_the_one_your_firefox_reported(monkeypatch):
    ff = {"ua": "Mozilla/5.0 (X11; Linux x86_64; rv:162.0) Gecko/20100101 Firefox/162.0", "w": 1280, "h": 720, "dpr": 2, "dark": True}
    seen = screeninfo.from_page(ff)
    assert seen == {"size": [2560, 1440], "scale": 2, "dark": True}
    zoomed = screeninfo.from_page(ff | {"w": 2560 / 1.1, "h": 1440 / 1.1, "dpr": 1.1})       # the dashboard zoomed to 110%
    assert zoomed["size"] == [2560, 1440] and zoomed["scale"] is None
    assert screeninfo.from_page(ff | {"ua": "Mozilla/5.0 Chrome/150.0"}) is None
    assert screeninfo.from_page(ff | {"ua": ff["ua"] + " Mobile"}) is None and screeninfo.from_page(ff | {"w": "x"}) is None
    assert screeninfo.yours(seen, dict) == {"size": (2560, 1440), "scale": 2.0, "dark": True, "look": {}}
    assert screeninfo.yours(None, lambda: {"size": (1366, 768), "dark": False}) == {"size": (1366, 768), "scale": 1.0, "dark": False,
                                                                                         "look": {}}
    assert screeninfo.yours(None, dict) == {"size": screeninfo.COMMON, "scale": 1.0, "dark": None, "look": {}}
    look = screeninfo.from_page(ff | {"accent": "rgb(21, 83, 158)", "accent_text": "url(x)", "font": '"Segoe UI", sans-serif 13.3333px'})["look"]
    assert look == {"accent": "#15539e", "font": "Segoe UI", "font_size": "13.3333"}                 # anything odd is dropped


def test_a_hidden_firefox_gets_your_screen_dark_mode_and_scaling(tmp_path):
    t = _tr(tmp_path, [], screen=lambda: {"size": (2560, 1440), "scale": 2.0, "dark": True, "look": {"font": "Cantarell"}})
    t._copy = tmp_path
    env, opts = t._environment(True), t._options(True)
    assert env["MOZ_HEADLESS_WIDTH"] == "2560" and env["MOZ_HEADLESS_HEIGHT"] == "1440"
    assert opts.preferences["ui.systemUsesDarkTheme"] == 1 and opts.preferences["layout.css.devPixelsPerPx"] == "2.0"
    assert opts.page_load_strategy == "eager" and opts.preferences["ui.font.menu"] == "Cantarell"
    assert "ui.systemUsesDarkTheme" not in t._options(False).preferences                # a real window has the real ones

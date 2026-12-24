"""What really leaves the noise browser: your own browser is used for "you", and nothing ever says it is automated."""
import http.server
import random
import threading
from types import SimpleNamespace as NS

import pytest

from legalprivacy import browser as B
from legalprivacy import useragents as U
from legalprivacy.config import IdentityConfig
from legalprivacy.identity import make_identity
from legalprivacy.realfirefox import RealFirefoxTransport
from legalprivacy.transports import HitResult, Target

FX = "Mozilla/5.0 (X11; Linux x86_64; rv:150.0) Gecko/20100101 Firefox/150.0"
CH = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"


@pytest.mark.parametrize("mode", ["mix", "pin"])
def test_your_own_firefox_really_makes_your_visits(tmp_path, mode):
    rng = random.Random(3)
    ch = U.UaChooser(rng, IdentityConfig(ua_mode=mode, own_ua=FX))
    used = {"yours": 0, "app": 0}

    class Other:
        def hit(self, identity, target):
            used["app"] += 1
            return HitResult(200)
    t = RealFirefoxTransport(firefox="/x/firefox", profile=tmp_path, alt_factory=Other)

    def ensure():
        used["yours"] += 1
        raise RuntimeError("no Firefox in the tests")
    t._ensure = ensure
    for i in range(400):
        t._alt = None
        t.hit(make_identity(rng, i, ["a"], entry=ch.choose()), Target("https://a.org/", "html"))
    share = used["yours"] / 400
    assert share == 1 if mode == "pin" else 0.78 < share < 0.92, used       # the 85% that is set, not 0%


def _firefox(tmp_path, version):
    d = tmp_path / "firefox"
    d.mkdir(exist_ok=True)
    (d / "firefox").write_text("")
    (d / "application.ini").write_text(f"[App]\nName=Firefox\nVersion={version}\n[Gecko]\nMinVersion={version}\n")
    return str(d / "firefox")


def test_your_user_agent_is_read_from_your_firefox_and_follows_its_updates(tmp_path, monkeypatch):
    monkeypatch.setattr(U.sys, "platform", "linux")
    exe = _firefox(tmp_path, "152.0.1")
    assert U.firefox_ua(exe) == {"ua": FX.replace("150", "152")}
    assert U.refreshed_ua(FX, exe) == FX.replace("150", "152")
    assert U.refreshed_ua(FX.replace("150", "153"), exe) == FX.replace("150", "153")            # never backwards
    assert U.refreshed_ua(CH, exe) == CH                                                        # another browser's
    win = FX.replace("X11; Linux x86_64", "Windows NT 10.0; Win64; x64")
    assert U.refreshed_ua(win, exe) == win                                                      # another computer's


class _Site(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):
        pass

    def _note(self, extra=""):
        self.seen.append((self.path.split("?")[0], self.headers.get("user-agent", ""), self.headers.get("sec-ch-ua") or "",
                          self.headers.get("sec-ch-ua-platform") or "", extra))

    def do_POST(self):
        self._note(self.rfile.read(int(self.headers.get("content-length") or 0)).decode())
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        self._note()
        port = self.server.server_port
        say = ("fetch('/said-by-%s',{method:'POST',body:navigator.userAgent+'|'+"
               "JSON.stringify((navigator.userAgentData||{}).brands||[])});")
        name = self.path.strip("/").removesuffix(".js")
        kind, body = "text/html", ""
        if self.path == "/":
            body = (f"<p>{'word ' * 2000}</p><iframe src='http://ads.localhost:{port}/frame'></iframe><script>{say % 'page'}"
                    "new Worker('/worker.js');new SharedWorker('/shared.js');"
                    "navigator.serviceWorker.register('/service.js')</script>")
        elif self.path == "/frame":
            body = f"<script>{say % 'frame'}new Worker('/frameworker.js')</script>"
        elif self.path.endswith(".js"):
            kind, body = "text/javascript", say % name
        self.send_response(200)
        self.send_header("content-type", kind)
        self.end_headers()
        self.wfile.write(body.encode())


def test_no_request_from_the_hidden_browser_ever_says_headless(tmp_path, monkeypatch):
    """A real Chromium, a real page with an ad-like frame and every kind of worker, and what the server received."""
    pytest.importorskip("playwright.sync_api")
    exe = B.find_browser()
    if not exe:
        pytest.skip("no Chromium here")
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    _Site.seen = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
    ident = make_identity(random.Random(1), 1, ["a"], entry=U.entry_from_ua(ua))      # not this browser: the hardest case
    bt = B.BrowserTransport(headless=True, executable=exe, scale=lambda: 0.02)
    try:
        assert bt.hit(ident, Target(f"http://site.localhost:{srv.server_port}/", "html")).ok
        for _ in range(50):
            said = {p for p, *_ in _Site.seen if p.startswith("/said-by-")}
            if len(said) == 6:
                break
            bt._sessions[1]["page"].wait_for_timeout(100)
    finally:
        bt.close()
        srv.shutdown()
    assert said == {"/said-by-" + n for n in ("page", "frame", "worker", "frameworker", "shared", "service")}
    assert not [s for s in _Site.seen if "headless" in " ".join(s).lower()]
    # the page, the ad-like frame and their workers are the identity, whole; shared and service workers belong to no tab
    for path, sent, brands, plat, body in _Site.seen:
        if path in ("/", "/frame", "/worker.js", "/frameworker.js", "/said-by-page", "/said-by-frame", "/said-by-worker",
                    "/said-by-frameworker"):
            assert sent == ua, path
            assert not body or (body.startswith(ua) and "Google Chrome" in body), path
            assert (not brands or 'v="140"' in brands) and plat in ("", '"Windows"'), path


def _runner():
    from legalprivacy.scheduler import Runner
    r = Runner.__new__(Runner)
    r.rng, r.profile = random.Random(5), NS(realtime_scale=1.0)
    r._stopped = lambda: False
    r.slept = []
    r.sleep_fn = r.slept.append
    return r


def test_lookups_wait_for_a_page_but_not_for_ever():
    r = _runner()
    r._current_all = lambda: []
    waits = []
    for _ in range(400):
        r.slept.clear()
        r._wait_for_a_page(30.0)
        waits.append(sum(r.slept))
    assert 0.65 < sum(w > 0 for w in waits) / 400 < 0.85 and max(waits) <= 30.001
    r.slept.clear()
    r._current_all = lambda: [{"engine": "crawl", "lane": "clearnet"}]
    for _ in range(50):
        r._wait_for_a_page(30.0)
    assert not r.slept                                                  # a page is open: at once
    r._current_all = lambda: [{"engine": "onion", "lane": "tor"}, {"engine": "dns", "lane": "clearnet"}]
    for _ in range(50):
        r._wait_for_a_page(30.0)
    assert r.slept                                                      # neither of those is a web page


def _app_runner(tmp_path, monkeypatch, answer):
    from legalprivacy.config import Profile
    from legalprivacy.scheduler import Runner, build_lanes
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    p = Profile(name="t")
    p.transports["tor"].enabled = False
    now = [1000.0]
    r = Runner(profile=p, lanes=build_lanes(p, ["alpha"]), wordlist=["alpha"], clock=lambda: now[0],
               local_hour_fn=lambda: 12.0, probe_fn=lambda *_a: answer())
    r.sleep_fn = lambda s: now.__setitem__(0, now[0] + s)
    r.now = now
    return r


def test_dead_pages_never_stop_the_web_for_minutes(tmp_path, monkeypatch):
    r = _app_runner(tmp_path, monkeypatch, lambda: HitResult(None, error="page took too long to load"))
    lane = r.lanes[0]
    waits = []
    from legalprivacy.pacing import Pacer
    real = Pacer.on_failure
    monkeypatch.setattr(Pacer, "on_failure", lambda self, n: waits.append(real(self, n)) or waits[-1])
    for b in lane.budgets.values():
        b.per_day = 1000
    for _ in range(30):
        r.run_once_lane(lane, wait=False)
    assert len(waits) >= 25 and max(waits) < 15, waits          # was ten minutes from the tenth failure on


def test_a_lookup_held_back_on_purpose_is_not_a_failure(tmp_path, monkeypatch):
    calls = []

    def answer():
        calls.append(1)
        if len(calls) >= 5:
            r._stopped = lambda: True
        return HitResult(None, error="skipped: no secure DNS resolver is answering")
    r = _app_runner(tmp_path, monkeypatch, answer)
    lane = r.lanes[0]
    r.hour, r._hour_end, r.paused = 12, 1e9, False
    lane.budgets["dns"].per_day = 10
    start = r.now[0]
    r._hour_end = start + 3600
    r._side_loop("dns")
    assert len(calls) == 5 and lane.failures_total == 0 and r.day_failures == 0 and not lane.last_error
    assert not [h for h in r.hit_log if h["engine"] == "dns"]


def test_your_firefox_is_not_used_when_it_would_say_it_is_driven():
    said = []

    class Driver:
        script = NS(pin=lambda js: said.append(js))
        answer = False

        def get(self, url):
            pass

        def execute_script(self, js):
            return self.answer
    d = Driver()
    RealFirefoxTransport._hide_driving(d)
    assert "webdriver" in said[0]
    d.answer = True
    with pytest.raises(RuntimeError, match="still says so"):
        RealFirefoxTransport._hide_driving(d)
    d.script = NS()                                     # an old selenium
    with pytest.raises(RuntimeError, match="update the 'selenium'"):
        RealFirefoxTransport._hide_driving(d)


def test_every_random_fingerprint_can_be_made_for_every_kind_of_device():
    from legalprivacy import fingerprint as F
    for plat in ("Windows", "macOS", "Linux", "Android", "iOS", "Chrome OS"):
        for seed in range(400):                        # one iPhone in six used to raise here, and went out undisguised
            assert F.init_script(seed * 7919, mobile=plat in ("Android", "iOS"), ios=plat == "iOS", platform=plat)

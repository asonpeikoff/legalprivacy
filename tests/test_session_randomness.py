"""Per-session shaping, burst shaping, the impersonating plain lane and interleaving:
no two sessions shape their traffic the same way, and the lanes' sittings start together."""
import http.server
import os
import random
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(__file__))
from test_extras import _runner  # noqa: E402
from test_transports import PAGE, _site  # noqa: E402

from legalprivacy.browser import MixedBrowserTransport  # noqa: E402
from legalprivacy.config import Profile, apply_overrides  # noqa: E402
from legalprivacy.identity import make_identity  # noqa: E402
from legalprivacy.pacing import (  # noqa: E402
    SessionPacer, ShapingProfile, diurnal_factor,
)
from legalprivacy.rate import RatePlanner  # noqa: E402
from legalprivacy.scheduler import Runner, build_lanes  # noqa: E402
from legalprivacy.transports import (  # noqa: E402
    ClearnetTransport, CurlCffiTransport, HitResult, Target, curl_cffi_available,
    fetch_subresources, impersonate_for, subresource_urls,
)

WORDS = ["weather", "news", "books", "travel", "history", "recipes"]


def _identity(ident_id=3, seed=42):
    return make_identity(random.Random(seed), ident_id, WORDS)


# --- #1: a fresh shaping profile per session, per lane ------------------------

def test_two_profiles_drawn_from_the_same_base_are_never_the_same_machine():
    a = ShapingProfile.draw(random.Random(1), 3.0, 25.0)
    b = ShapingProfile.draw(random.Random(2), 3.0, 25.0)
    assert a != b
    changed = sum([
        a.min_delay != b.min_delay, a.max_delay != b.max_delay,
        a.sitting_median != b.sitting_median, a.burst_max != b.burst_max,
        a.diurnal_peak != b.diurnal_peak, a.fragment != b.fragment,
    ])
    assert changed >= 4, "the draw must jitter the parameters themselves, not just the draws"
    for p in (a, b):
        assert 0.8 <= p.min_delay < p.max_delay
        assert 3 <= p.burst_max <= 8 and 2 <= p.burst_parallel <= 6
        assert 2 <= p.fragment_chunks <= 4
        assert 0.5 <= p.diurnal_strength <= 1.0 and 18.0 <= p.diurnal_peak <= 23.0


def test_a_lane_redraws_its_shaping_when_its_identity_rotates():
    r = _runner({})
    r.rng = random.Random(7)
    r.plan_hour(12)
    lane = r.lanes[0]
    now = [10_000.0]
    r.clock = lambda: now[0]
    r._identity_pacer_for(lane)
    first = lane.shaping
    assert first is not None and lane.session_pacer is not None
    assert lane.pacer.min_delay == first.min_delay and lane.pacer.max_delay == first.max_delay
    assert lane.session_pacer.sitting_median == first.sitting_median
    assert lane.transport.rng is not None
    now[0] = lane.ident_expires + 1
    r._identity_pacer_for(lane)
    second = lane.shaping
    assert second is not first and second != first
    assert len(r._shaping_history) == 2
    assert r._shaping_history[0]["lane"] == lane.name
    assert "waits_s" in r._shaping_history[0] and "burst" in r._shaping_history[0]


def test_two_lanes_draw_different_profiles_and_keep_their_own_sittings():
    p = Profile(name="t")
    apply_overrides(p, {"rate": {"mode": "steady", "level": 5}})
    lanes = build_lanes(p, ["w"], plain_transport=ClearnetTransport(rng=random.Random(1),
                                                                     sleep_fn=lambda s: None))
    lanes = [ln for ln in lanes if ln.name in ("clearnet", "clearnet-plain")]
    assert [ln.name for ln in lanes] == ["clearnet", "clearnet-plain"]
    r = Runner(profile=p, lanes=lanes, wordlist=["w"], sleep_fn=lambda s: None,
               probe_fn=lambda *a: HitResult(200, "x" * 1000),
               rate=RatePlanner(random.Random(1), p.rate), mix=True)
    r.rng = random.Random(11)
    r.plan_hour(12)
    now = [10_000.0]
    r.clock = lambda: now[0]
    for lane in lanes:
        r._identity_pacer_for(lane)
    a, b = lanes[0], lanes[1]
    assert a.shaping != b.shaping
    assert a.session_pacer is not b.session_pacer
    assert a.session_pacer.sitting_median == a.shaping.sitting_median
    assert b.session_pacer.sitting_median == b.shaping.sitting_median


def test_diurnal_strength_zero_means_no_day_night_swing():
    for h in range(24):
        assert diurnal_factor(float(h), strength=0.0) == 1.0
    assert diurnal_factor(21.0) > diurnal_factor(4.5)          # the old curve still peaks in the evening
    assert diurnal_factor(18.0, peak=18.0) > diurnal_factor(18.0, peak=21.0)   # the peak moves with the profile


# --- #2: the burst, measured — and the gaps in it ------------------------------

def test_a_plain_visit_bursts_like_a_browser_and_the_order_changes_every_session():
    srv, seen = _site()
    try:
        tr = ClearnetTransport(rng=random.Random(1), sleep_fn=lambda s: None)
        t0 = time.monotonic()
        res = tr.hit(_identity(), Target(url=f"http://127.0.0.1:{srv.server_port}/", timeout=5.0))
        span = time.monotonic() - t0
        assert res.status == 200
        assert seen[0] == "/"
        assert set(seen[1:]) == {"/style.css", "/app.js", "/img/cat.png"}
        assert span < 1.0, f"the burst took {span:.2f}s: a browser's takes ~0.07s"
        # The order itself changes with the session: same page, different profile seeds.
        orders = set()
        for seed in range(1, 6):
            urls = subresource_urls(PAGE, "http://site.example/a/", 6, random.Random(seed))
            orders.add(tuple(urls))
        assert len(orders) >= 2, "the subresource order must differ across sessions"
    finally:
        srv.shutdown()


def test_fetch_subresources_uses_the_profiles_stagger_and_parallelism():
    starts: list[float] = []
    t0 = time.monotonic()

    def fetch(u, kind):
        starts.append(time.monotonic() - t0)

    fetch_subresources(fetch, [(f"http://x/{i}.png", "image") for i in range(6)], random.Random(1),
                       lambda s: time.sleep(s), max_parallel=2, stagger_max=0.25)
    assert len(starts) == 6
    assert max(starts) < 1.0


def test_a_big_page_arrives_in_range_request_pieces_and_a_small_server_falls_back():
    body = (b"<html><head>" + b"<p>hello</p>" * 9000 + b"</head><body></body></html>")
    assert len(body) > 32_768
    seen_ranges: list[str] = []
    seen_paths: list[str] = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            seen_paths.append(self.path)

        def do_GET(self):
            rng = self.headers.get("Range")
            if rng:
                seen_ranges.append(rng)
                lo, hi = (int(x) for x in rng.split("=")[1].split("-"))
                chunk = body[lo:hi + 1]
                self.send_response(206)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Range", f"bytes {lo}-{hi}/{len(body)}")
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        tr = ClearnetTransport(rng=random.Random(1), sleep_fn=lambda s: None)
        tr.fragment = True
        tr.fragment_chunks = 3
        res = tr.hit(_identity(), Target(url=f"http://127.0.0.1:{srv.server_port}/", timeout=5.0))
        assert res.status == 200 and len(res.html) == len(body)
        assert 2 <= len(seen_ranges) <= 4, f"expected 2-4 range requests, saw {seen_ranges}"
        assert res.detail and "range requests" in res.detail
    finally:
        srv.shutdown()


def test_a_server_that_ignores_ranges_gets_one_plain_get_instead():
    seen_ranges: list[str] = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            pass

        def do_GET(self):
            if self.headers.get("Range"):
                seen_ranges.append(self.headers["Range"])
            body = b"<html><body>hi</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        tr = ClearnetTransport(rng=random.Random(1), sleep_fn=lambda s: None)
        tr.fragment = True
        res = tr.hit(_identity(), Target(url=f"http://127.0.0.1:{srv.server_port}/", timeout=5.0))
        assert res.status == 200 and res.html.startswith("<html>")
        assert len(seen_ranges) == 1, "one range attempt, then one plain GET — never a broken visit"
    finally:
        srv.shutdown()


# --- #3: the plain lane looks like a real browser -------------------------------

def test_impersonation_follows_the_user_agent_exactly():
    chrome = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    assert impersonate_for(chrome) == "chrome131"
    firefox = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:135.0) Gecko/20100101 Firefox/135.0"
    assert impersonate_for(firefox) == "firefox135"
    assert impersonate_for(firefox.replace("Firefox/135", "Firefox/128")) == "firefox133"   # older: the oldest there is
    safari = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
    assert impersonate_for(safari).startswith("safari18")
    assert impersonate_for("weird agent") == "chrome131"


def test_a_newer_browser_gets_the_newest_handshake_curl_cffi_has_that_is_not_newer_than_it():
    from legalprivacy.transports import impersonation_targets
    chromes = sorted(v[0] for f, v, var, _ in impersonation_targets() if f == "chrome" and not var)
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{v}.0.0.0 Safari/537.36"
    newest = chromes[-1]
    assert impersonate_for(ua.format(v=newest + 5)).startswith(f"chrome{newest}")      # no longer stuck at 133
    mid = next(v for v in chromes if v > 131)
    assert impersonate_for(ua.format(v=mid + 1)).startswith(f"chrome{mid}")
    phone = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Mobile Safari/537.36"
    assert impersonate_for(phone).endswith("_android")                                  # a phone shakes hands as a phone
    iphone = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
              "Version/18.4 Mobile/15E148 Safari/604.1")
    assert impersonate_for(iphone).startswith("safari") and impersonate_for(iphone).endswith("_ios")


def test_the_impersonating_plain_lane_loads_a_page_and_its_subresources():
    assert curl_cffi_available()
    srv, seen = _site()
    try:
        tr = CurlCffiTransport(rng=random.Random(1), sleep_fn=lambda s: None)
        res = tr.hit(_identity(), Target(url=f"http://127.0.0.1:{srv.server_port}/", timeout=5.0))
        assert res.status == 200
        assert seen[0] == "/"
        assert set(seen[1:]) == {"/style.css", "/app.js", "/img/cat.png"}
    finally:
        srv.shutdown()


def test_the_plain_lane_is_the_impersonating_one_by_default():
    p = Profile(name="t")
    lanes = build_lanes(p, ["w"])
    assert isinstance(lanes[0].transport, CurlCffiTransport)


def test_without_curl_cffi_there_is_no_plain_lane_at_all(monkeypatch, tmp_path):
    import legalprivacy.transports as transports
    from legalprivacy.controller import Controller
    monkeypatch.setattr(transports, "curl_cffi_available", lambda: False)
    c = Controller(str(tmp_path / "config.yaml"))
    assert c._plain_transport() is None


class _StubBrowser:
    is_browser = True

    def __init__(self, name):
        self.name = name
        self.hits: list[int] = []

    def hit(self, identity, target):
        self.hits.append(identity.id)
        return HitResult(200, "ok")

    def apply_shaping(self, profile):
        pass


def test_the_mixed_browser_follows_the_identity_s_user_agent():
    # The engine must match the user agent: a Chrome user agent sent from a Firefox engine
    # would contradict the browser's own fingerprint. The mix is drawn where user agents
    # are drawn, not here.
    from types import SimpleNamespace as NS
    chromium, firefox = _StubBrowser("chromium"), _StubBrowser("firefox")
    mix = MixedBrowserTransport(chromium, firefox)
    firefox_id = NS(id=1, chromium=False,
                    user_agent="Mozilla/5.0 (X11; rv:140.0) Gecko/20100101 Firefox/140.0")
    chrome_id = NS(id=2, chromium=True, user_agent="Mozilla/5.0 Chrome/140")
    safari_id = NS(id=3, chromium=False, user_agent="Mozilla/5.0 (iPhone) Safari/604.1")
    assert mix.hit(firefox_id, Target(url="https://example.org/")).status == 200
    assert firefox.hits == [1] and chromium.hits == []
    mix.hit(chrome_id, Target(url="https://example.org/"))
    mix.hit(safari_id, Target(url="https://example.org/"))
    assert chromium.hits == [2, 3], "Chrome and Safari identities go to the Chromium engine"
    assert MixedBrowserTransport(chromium, None).hit(firefox_id, None).status == 200
    assert chromium.hits == [2, 3, 1], "with no Firefox installed, everyone uses Chromium"
    for _ in range(3):
        mix.hit(firefox_id, Target(url="https://example.org/"))
    assert firefox.hits.count(1) == 4, "one identity always stays in one engine"


def test_your_own_browser_leads_the_mix_at_the_share_you_set():
    # The share is the setting, honoured as it stands: a setting of 70% must give about
    # 70% of identities your own browser, not a jittered-down share. The randomness is
    # per identity — which browser any one identity gets is a fresh draw, never fixed.
    # (An earlier version drew the share itself fresh each run, 60–85% for the 0.85
    # default; that broke the setting's meaning and the ua_mix test that pins it.)
    from types import SimpleNamespace as NS
    from legalprivacy.useragents import UaChooser
    own_ua = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
    cfg = NS(ua_mode="mix", ua_own_share=0.85, own_ua=own_ua, ua_pin="", rotate_every="day")
    chooser = UaChooser(random.Random(7), cfg)
    own = sum(1 for _ in range(200) if chooser.choose()["ua"] == own_ua)
    assert 150 <= own <= 190, f"most identities use your own browser, the rest mix in: {own} of 200"
    low = UaChooser(random.Random(4), NS(ua_mode="mix", ua_own_share=0.3, own_ua=own_ua,
                                         ua_pin="", rotate_every="day"))
    low_own = sum(1 for _ in range(200) if low.choose()["ua"] == own_ua)
    assert 40 <= low_own <= 80, f"a 30% setting gives about 30% your own browser: {low_own} of 200"


# --- #4: sittings start together -------------------------------------------------

def test_a_new_sitting_waits_for_the_shared_window_but_a_sitting_does_not():
    sp = SessionPacer(random.Random(3))
    gap = sp.next_gap(20, 3600.0, now=1000.0, align_to=1500.0)
    assert gap >= 500.0, "a new sitting starts with the others, not alone"
    inside = sp.next_gap(19, 3600.0, now=1000.0, align_to=99999.0)
    assert inside <= 90.0, "gaps inside a sitting are never held back"


def test_lanes_share_one_next_window_until_it_passes():
    r = _runner({})
    now = [1000.0]
    r.clock = lambda: now[0]
    first = r._next_shared_window()
    assert r._next_shared_window() == first
    assert 1120.0 <= first <= 1300.0, "windows a few minutes apart, drawn fresh"
    now[0] = first + 1
    assert r._next_shared_window() > first

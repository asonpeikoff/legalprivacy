"""The Adult checkbox: off means nothing changes; on means now and then one sitting on a well-known adult site, in the web
lanes only, that searches, stays on a video and searches again."""
import os
import random
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_extras import _runner  # noqa: E402

from legalprivacy import adult  # noqa: E402
from legalprivacy.config import ConfigError, Profile, apply_overrides  # noqa: E402
from legalprivacy.safety import safe_domain, safe_query  # noqa: E402
from legalprivacy.transports import HitResult, Target  # noqa: E402

RESULTS = ('<a href="/video-1234/a-nice-one">A nice one</a><a href="/video-1235/another">Another</a>'
           '<a href="/video-1236/teen-something">x</a><a href="/video-1237/plain">barely legal</a>'
           '<a href="/video-1237/plain"><img></a><a href="/premium/video-9">Premium</a>'
           '<a href="https://elsewhere.example/video-1/x">ad</a><a href="/login">Log in</a>')


def _evening(r):
    clock = [1_000_000.0]
    r.clock, r.local_hour_fn = (lambda: clock[0]), (lambda: 22.0)
    r.plan_hour(22)
    for ln in r.lanes:                  # the plan is drawn at random, and now and then an hour gets no page visits at all
        if "crawl" in ln.budgets:
            ln.budgets["crawl"].per_day = max(200, ln.budgets["crawl"].per_day)
    return clock


def _page(lane, ident, target):
    return HitResult(200, RESULTS)


def _sitting(r, clock):
    """Every page of the first sitting."""
    lane = next(ln for ln in r.lanes if ln.name.startswith("clearnet"))
    r._adult_due(lane)                              # sets the time of the first one
    clock[0] += 4 * 3600
    out = []
    for _ in range(80):
        got = r._adult_due(lane)
        if got is None:
            break
        _lane, eng, target = got
        assert eng == "crawl" and target.role == "adult"
        out.append(target)
        r._settle(lane, eng, target, HitResult(200, RESULTS))
        clock[0] += 60
    return out


def test_it_is_off_by_default_and_saved_when_switched_on(tmp_path, monkeypatch):
    from legalprivacy.controller import Controller
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = str(tmp_path / "config.yaml")
    c = Controller(path)
    assert c.profile.extras.adult is False
    c.apply_config({"extras": {"adult": True}})
    assert Controller(path).profile.extras.adult is True


def test_switched_off_nothing_ever_goes_there():
    r = _runner({}, _page)
    clock = _evening(r)
    for _ in range(50):
        clock[0] += 6 * 3600
        assert r._adult_due() is None


def test_the_safety_filter_is_the_same_as_before():
    assert not any(safe_domain(h) for h in ("pornhub.com", "www.xvideos.com", "chaturbate.com")) and not safe_query("porn videos")
    with pytest.raises(ConfigError):
        apply_overrides(Profile(name="t"), {"extras": {"adult": True, "custom_interests": {
            "Mine": {"sites": ["pornhub.com"], "queries": ["porn"]}}}})


def test_there_are_twenty_sites_of_both_the_old_and_the_new_kind():
    assert len(adult.SITES) == 20 and {k for k, _w, _s in adult.SITES.values()} == {"tube", "live", "classic"}
    assert adult.is_adult_host("de.pornhub.com") and not adult.is_adult_host("notpornhub.com")
    assert not any(adult._NEVER.search(p) for p in adult.PHRASES)


def test_a_sitting_searches_watches_and_searches_again():
    seen = 0
    for seed in range(60):
        r = _runner({"adult": True}, _page)
        r.rng = random.Random(seed)
        clock = _evening(r)
        pages = _sitting(r, clock)
        assert pages, seed
        host = next(t.host for t in pages if adult.is_adult_host(t.host))
        assert all(t.host == host for t in pages if t.note != "adult: looking up the site")       # one site per sitting
        if adult.SITES[host][0] == "tube":
            kinds = ["w" if t.watch else "s" if "searching" in t.note else "-" for t in pages]
            assert "sw" in "".join(kinds) and kinds.count("s") >= 2
            assert all(15 <= t.dwell <= 900 for t in pages if t.watch)
            seen += 1
        assert r._adult_due() is None                       # over: the next one is half a day or more away
    assert seen > 20


def test_links_that_hint_at_minors_or_force_and_links_off_the_site_are_never_followed():
    got = adult.pick_links(RESULTS, "https://www.xnxx.com/search/x", "www.xnxx.com", "tube")
    assert got == ["https://www.xnxx.com/video-1234/a-nice-one", "https://www.xnxx.com/video-1235/another"]
    for bad in ("/video-1/school-girl", "/video-1/hidden%20cam", "/video-1/forced", "/video-1/stepsister", "/video-1/18-yo"):
        assert not adult.clean_link("https://www.xnxx.com" + bad, "www.xnxx.com"), bad


def test_only_the_web_lane_takes_part_and_only_one_sitting_at_a_time():
    r = _runner({"adult": True}, _page)
    clock = _evening(r)
    r.lanes[0].name = "tor"
    r._adult_due()
    clock[0] += 5 * 3600
    assert r._adult_due() is None or r._adult_due()[0].name != "tor"


def test_a_sitting_survives_visit_counts_but_ends_when_the_site_fails_or_wants_an_account():
    for bad in ("fail", "wall"):
        def probe(lane, ident, target, bad=bad):
            res = HitResult(None, error="refused") if bad == "fail" else HitResult(200, RESULTS)
            res.login_wall = bad == "wall"
            return res
        r = _runner({"adult": True}, probe)
        clock = _evening(r)
        lane = r.lanes[0]
        r._adult_due(lane)
        clock[0] += 4 * 3600
        _l, eng, target = r._adult_due(lane)
        ident, pacer = r._identity_pacer_for(lane)
        lane.hits_by_identity = 10_000
        assert r._identity_pacer_for(lane)[0] is ident       # the same person until the sitting is over
        r._run_once_lane(lane, eng, target, ident, pacer, wait=False)
        assert lane.adult is None and lane.linger is None


def test_these_pages_do_not_leak_into_the_ordinary_browsing():
    r = _runner({"adult": True}, _page)
    clock = _evening(r)
    lane = r.lanes[0]
    for t in _sitting(r, clock):
        r._remember_site(lane, t, HitResult(200, RESULTS))
        r._maybe_linger(lane, "crawl", t)
    assert not lane.__dict__.get("recent_sites") and lane.crawl_next is None and lane.follow_next is None and lane.linger is None


def test_the_plugin_never_opens_them_in_your_own_firefox():
    from legalprivacy.plugin_transport import PluginTransport

    class Ctl:
        def extension_connected(self, *_a):
            return True

        def extension_enqueue(self, _v):
            raise AssertionError("sent to the user's own Firefox")

    class Fallback:
        def hit(self, _i, _t):
            return HitResult(200, "ok")
    assert PluginTransport(Ctl(), Fallback()).hit(None, Target(url="https://xhamster.com/", role="adult")).ok


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        body = (b"<title>v</title><button onclick=\"document.title='in'\">I am 18 or older - Enter</button>"
                b"<button onclick=\"document.title='out'\">I am under 18 - Exit</button><video></video><p>text</p>"
                b"<a href='/file.pdf'>file</a>")
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def test_a_real_browser_stays_on_the_video_silently_and_saves_nothing():
    from legalprivacy.browser import BrowserTransport, browser_support
    if not browser_support()[0]:
        pytest.skip("no browser")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    class Ident:
        id, accept_language = 1, "en-US,en;q=0.9"
    tr = BrowserTransport(scale=lambda: 0.02, rng=random.Random(3))
    tr.silent, tr.download_prob, tr.image_prob = True, 1.0, 1.0
    tr._maybe_download = tr._maybe_save_image = tr._open_side_tab = lambda *a: pytest.fail("not on an adult page")
    try:
        r = tr.hit(Ident(), Target(url=f"http://127.0.0.1:{srv.server_address[1]}/", role="adult", watch=True, dwell=100))
        assert r.ok, r.error
        page = tr._sessions[next(iter(tr._sessions))]["page"]
        assert page.title() == "in" and page.evaluate("document.querySelector('video').muted") is True
        assert r.on_page_s >= 1.5                                    # the 100 seconds asked for, at this speed
    finally:
        tr.close()
        srv.shutdown()

"""What Daniel Howe's questions about legalPrivacy (TrackMeNot issue #2, Dec 2026) led to: the persona decides the
engines and the hours, a person keeps one search engine, cover topics, a plain lane that looks more like its browser,
malware hosts refused in the noise browser, and the paired browser extension taking over the searches."""
import http.server
import json
import os
import random
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("LEGALPRIVACY_HOME", tempfile.mkdtemp(prefix="legalprivacy-test-"))

from legalprivacy import engines  # noqa: E402
from legalprivacy.cover import CoverTopics, clean_topics  # noqa: E402
from legalprivacy.engines import ENGINE_NAMES, PERSONA_SEARCH, SEARCH_ENDPOINTS, SearchTargetFactory  # noqa: E402
from legalprivacy.identity import (firefox_accept_language, make_identity, navigation_headers,  # noqa: E402
                                   subresource_headers)
from legalprivacy.interests import PERSONA_RHYTHM, PERSONAS  # noqa: E402
from legalprivacy.pacing import ShapingProfile  # noqa: E402

FF_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:147.0) Gecko/20100101 Firefox/147.0"


def _engine(url: str) -> str:
    for ep, name in zip(SEARCH_ENDPOINTS, ENGINE_NAMES):
        if url.startswith(ep) or ("html.duckduckgo.com" in url and name == "DuckDuckGo"):
            return name
    return "?"


def _fresh():
    engines._ENGINE_HITS.clear()
    engines._ENGINE_COOLDOWN.clear()
    engines._HOME.clear()


# --- the persona picks the engines -------------------------------------------------------------------

def test_every_persona_has_its_own_engine_mix_and_your_own_choice_still_wins():
    assert set(PERSONA_SEARCH) == set(PERSONAS)
    for name, mix in PERSONA_SEARCH.items():
        assert set(mix) == {"Google", "DuckDuckGo", "Bing"} and sum(mix.values()) == 100 and mix["Bing"] == 1, name
        assert mix.get("Google", 0) <= 60, f"{name}: Google shows robot checks sooner, keep it at 60% or less"
    assert PERSONA_SEARCH["Renaissance Man"]["DuckDuckGo"] > PERSONA_SEARCH["Renaissance Man"]["Google"]   # the author's own
    assert PERSONA_SEARCH["Developer"]["DuckDuckGo"] > PERSONA_SEARCH["Home cook and gardener"]["DuckDuckGo"]
    try:
        engines.configure_search({}, False, "Sports fan")
        w = dict(zip(ENGINE_NAMES, engines._current_weights()))
        assert w["Google"] == 60 and w["DuckDuckGo"] == 39 and w["Bing"] == 1 and w["Brave"] == 0
        engines.configure_search({"Mojeek": 3}, False, "Sports fan")               # Settings wins over the persona
        assert dict(zip(ENGINE_NAMES, engines._current_weights()))["Mojeek"] == 3
        assert engines.engine_defaults("") == dict(zip(ENGINE_NAMES, engines.SEARCH_WEIGHTS))
    finally:
        engines.configure_search({})


def test_a_one_percent_engine_stays_a_trace_when_the_main_engines_are_full_or_resting():
    _fresh()
    engines.configure_search({}, False, "Default")
    try:
        rng = random.Random(4)
        picks = [engines.pick_search_endpoint(rng, now=1e6 + i) for i in range(200)]
        names = [_engine(p) for p in picks if p]
        assert names.count("Google") == names.count("DuckDuckGo") == 20 and names.count("Bing") <= 1
        assert picks[-1] is None                          # all full: the search waits, no engine is overrun
        assert engines.pick_search_endpoint(rng, now=1e6 + 4000) is not None
    finally:
        _fresh()
        engines.configure_search({})


def test_a_made_up_person_keeps_a_home_engine_for_most_searches():
    _fresh()
    engines.configure_search({}, False, "Developer")
    try:
        rng = random.Random(5)
        picks = [engines.pick_search_endpoint(rng, now=1e6 + i * 4000, home_for=7) for i in range(400)]
        home = engines.home_engine(7)
        share = sum(p == home for p in picks) / len(picks)
        assert 0.8 < share < 0.95, share                  # mostly the home engine, now and then another
        homes = {engines.pick_search_endpoint(random.Random(i), now=1e9 + i * 4000, home_for=1000 + i)
                 for i in range(60)} and {engines.home_engine(1000 + i) for i in range(60)}
        assert len(homes) >= 2                            # different people have different home engines
    finally:
        _fresh()
        engines.configure_search({})


def test_a_run_of_related_searches_stays_on_one_engine():
    _fresh()
    engines.configure_search({}, False, "Student")
    try:
        f = SearchTargetFactory(rng=random.Random(3), words=["alpha"], html_mode=False)
        ident = make_identity(random.Random(1), 42, ["alpha"])
        f.queries.narrative_share = 1.0                   # every search starts a run
        seen = []
        for _ in range(40):
            engines._ENGINE_HITS.clear()                  # (a capped home engine sends one search elsewhere)
            t = f.make(ident)
            seen.append((t.url, f.queries.last_follow, t.note))
        follows = [_engine(u) for u, follow, note in seen if follow and note != "same search, another engine"]
        assert follows and set(follows) == {_engine(engines.home_engine(42))}
    finally:
        _fresh()
        engines.configure_search({})


def test_now_and_then_the_same_search_is_tried_on_another_engine():
    _fresh()
    engines.configure_search({}, False, "Renaissance Man")
    old = engines.RECHECK_CHANCE
    engines.RECHECK_CHANCE = 1.0
    try:
        f = SearchTargetFactory(rng=random.Random(9), words=["alpha"], html_mode=False)
        f.queries.narrative_share = 0.0
        ident = make_identity(random.Random(2), 5, ["alpha"])
        first = f.make(ident)
        again = f.make(ident)
        assert again.note == "same search, another engine"
        assert first.url.split("=", 1)[1] == again.url.split("=", 1)[1]           # the same words
        assert _engine(first.url) != _engine(again.url)
    finally:
        engines.RECHECK_CHANCE = old
        _fresh()
        engines.configure_search({})


# --- the persona decides when ---------------------------------------------------------------------------

def test_the_persona_decides_when_its_sessions_are_busy():
    assert set(PERSONA_RHYTHM) == set(PERSONAS)
    cook = [ShapingProfile.draw(random.Random(i), rhythm=PERSONA_RHYTHM["Home cook and gardener"]) for i in range(50)]
    student = [ShapingProfile.draw(random.Random(i), rhythm=PERSONA_RHYTHM["Student"]) for i in range(50)]
    assert all(17.0 <= p.diurnal_peak <= 20.5 for p in cook)
    assert all(p.diurnal_peak >= 21.0 or p.diurnal_peak <= 1.5 for p in student)       # late nights, past midnight too
    assert any(p.diurnal_peak < 2 for p in student)
    plain = ShapingProfile.draw(random.Random(1))
    assert 18.0 <= plain.diurnal_peak <= 23.0                                          # no persona: the general range


# --- cover topics ------------------------------------------------------------------------------------------

def test_cover_topics_skip_what_the_noise_never_searches():
    ok, skipped = clean_topics("Knee Surgery\nstudent visa, knee surgery\nonline casino")
    assert ok == ["knee surgery", "student visa"] and skipped == ["online casino"]


def test_cover_topic_searches_are_about_the_topic_and_its_neighbours():
    pools = ["how long does a student visa take", "visa interview questions", "best pizza near me",
             "knee replacement recovery time", "student loan forgiveness"]
    c = CoverTopics(random.Random(4), ["student visa", "knee surgery"], pools)
    assert "visa interview questions" in c.neighbours["student visa"]
    assert "best pizza near me" not in c.neighbours["student visa"]
    qs = [c.query() for _ in range(300)]
    from legalprivacy.narrative import tokens
    assert all(tokens(q) & (tokens("student visa") | tokens("knee surgery") | {"interview", "loan", "replacement"})
               or q.startswith(("how", "what", "is", "best")) for q in qs)
    assert any(q in pools for q in qs) and any(q not in pools for q in qs)


def test_a_share_of_searches_go_to_the_cover_topics_in_runs_like_a_persons():
    from legalprivacy.queries import QuerySource
    qs = QuerySource(random.Random(8), None, words=[])
    qs.cover, qs.cover_share = CoverTopics(random.Random(8), ["sourdough starter"]), 0.15
    origins = [qs.next(None)[1] for _ in range(600)]
    share = origins.count("cover") / len(origins)
    assert 0.08 < share < 0.4, share                      # its share, plus the follow-ups that keep its origin


def test_cover_topics_round_trip_through_the_settings_file():
    from legalprivacy.config import ConfigError, apply_overrides, load_profile
    p = load_profile(None)
    apply_overrides(p, {"extras": {"cover_topics": "knee surgery\n\nstudent visa"}})
    assert p.extras.cover_topics == ["knee surgery", "student visa"] and p.extras.cover_share == 0.15
    apply_overrides(p, {"extras": {"cover_topics": ["a"] * 3, "cover_share": 0.3}})
    assert p.extras.cover_share == 0.3
    try:
        apply_overrides(p, {"extras": {"cover_topics": [f"t{i}" for i in range(12)]}})
        raise AssertionError("eleven or more topics must be refused")
    except ConfigError:
        pass


# --- the plain lane looks more like its browser --------------------------------------------------------------

def test_firefox_writes_its_language_weights_its_own_way():
    assert firefox_accept_language("en-US,en;q=0.9") == "en-US,en;q=0.5"
    assert firefox_accept_language("es-ES,es;q=0.9,en;q=0.6") == "es-ES,es;q=0.7,en;q=0.3"


def test_a_firefox_identity_sends_firefoxs_page_headers():
    ident = make_identity(random.Random(1), 1, ["a"])
    ident.user_agent, ident.chromium = FF_UA, False
    h = navigation_headers(ident, "https://b.example.org/x", "https://a.example.com/", full_encodings=True)
    assert list(h)[:4] == ["User-Agent", "Accept", "Accept-Language", "Accept-Encoding"]
    assert h["Accept-Language"].endswith("q=0.5") or "," not in h["Accept-Language"]
    assert h["Sec-Fetch-User"] == "?1" and h["Priority"] == "u=0, i" and h["Sec-Fetch-Site"] == "cross-site"
    assert "zstd" in h["Accept-Encoding"] and "Sec-CH-UA" not in h and "sec-ch-ua" not in h
    sub = subresource_headers(ident, "https://b.example.org/a.css", "https://b.example.org/x", "style",
                              full_encodings=True)
    assert "zstd" in sub["Accept-Encoding"] and sub["Accept-Language"] == h["Accept-Language"]


def test_the_curl_lane_keeps_each_made_up_persons_cookies_and_only_theirs():
    from legalprivacy.transports import CurlCffiTransport, Target
    seen: list[str] = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Cookie") or "")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Set-Cookie", "visitor=abc123; Path=/")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        tr = CurlCffiTransport(subresources=False)
        a = make_identity(random.Random(1), 1, ["x"])
        b = make_identity(random.Random(2), 2, ["x"])
        url = f"http://127.0.0.1:{srv.server_port}/"
        for ident in (a, a, b):
            assert tr.hit(ident, Target(url=url, timeout=5.0)).status == 200
        assert seen[0] == "" and "visitor=abc123" in seen[1] and seen[2] == ""     # the same person comes back
        tr.forget_cookies()
        tr.hit(a, Target(url=url, timeout=5.0))
        assert seen[3] == ""                                                       # gone when the run ends
    finally:
        srv.shutdown()


# --- malware hosts -----------------------------------------------------------------------------------------

def test_the_malware_list_is_read_from_a_hosts_file_and_matches_subdomains():
    from legalprivacy.browser import host_listed
    from legalprivacy.feeds import parse_hostfile
    hosts = set(parse_hostfile("# URLhaus\n127.0.0.1\tbad.example\n127.0.0.1 evil.test # note\nlocalhost\n"))
    assert hosts == {"bad.example", "evil.test"}
    assert host_listed("cdn.bad.example", hosts) and host_listed("BAD.example", hosts)
    assert not host_listed("notbad.example", hosts) and not host_listed("example", hosts)
    assert not host_listed("bad.example", set())


# --- paired with the browser extension -------------------------------------------------------------------------

def test_while_the_paired_extension_searches_the_app_holds_its_own_searches_back():
    from legalprivacy.controller import Controller
    c = Controller(os.path.join(tempfile.mkdtemp(), "config.yaml"))
    out = c.extension_hello({"searching": True, "browser": "firefox", "version": "0.2.0"})
    assert out["persona"] == c.profile.extras.persona and out["engines"] and out["lease_s"] > 0
    assert c.extension_handles_searches() and c.extension_state()["searching"]
    c._extension_search_until = time.monotonic() - 1                              # the browser closed: lease ran out
    assert not c.extension_handles_searches()
    c.extension_hello({"searching": False})
    assert not c.extension_handles_searches()
    assert json.dumps(out)                                                         # all of it goes over the wire


def test_the_runner_leaves_search_out_while_the_extension_has_it():
    from legalprivacy.transports import HitResult
    from tests.test_scheduler import make_profile, make_runner
    roles = []

    def probe(lane, identity, target):
        roles.append(target.role or "")
        return HitResult(200, "<html></html>")
    r = make_runner(make_profile(tor=False), probe)
    r.searches_elsewhere = lambda: True
    for _ in range(30):
        r.run_once(wait=False)
    assert roles and "search" not in roles and "result" not in roles
    r.searches_elsewhere = lambda: False
    for _ in range(60):
        r.run_once(wait=False)
    assert "search" in roles                                                       # back when the lease ends
    r.searches_elsewhere = lambda: (_ for _ in ()).throw(RuntimeError("gone"))
    assert r._searching_elsewhere() is False                                       # a broken hook never stops noise


def test_a_question_is_followed_by_somewhere_else_to_ask_it_not_a_garbled_rewording():
    from legalprivacy.narrative import follow_ups
    for seed in range(40):
        for q in follow_ups(random.Random(seed), "how does a heat pump work"):
            assert q.startswith("how does a heat pump work ") and q.split()[-1] in ("reddit", "youtube", "forum", "quora")

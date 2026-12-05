"""Clearnet browsing habits: going back to sites from earlier, switching between a few, or staying on one."""
import random
import sys
import os

sys.path.insert(0, os.path.dirname(__file__))
from test_extras import _runner  # noqa: E402
from legalprivacy.transports import HitResult, Target  # noqa: E402


def _fed(r, n=4):
    lane = next(l for l in r.lanes if l.name == "clearnet")
    for i in range(n):
        r._remember_site(lane, Target(url=f"https://site{i}.example/page"), HitResult(200, "x"))
    return lane


def test_pages_read_are_remembered_once_per_site_and_searches_are_not():
    r = _runner({})
    lane = _fed(r, 3)
    r._remember_site(lane, Target(url="https://site0.example/other"), HitResult(200, "x"))
    r._remember_site(lane, Target(url="https://duckduckgo.com/?q=x", role="search"), HitResult(200, "x"))
    hosts = [h for h, _u in lane.recent_sites]
    assert hosts == ["site1.example", "site2.example", "site0.example"]


def test_each_habit_goes_back_the_way_it_should():
    r = _runner({"polite": False})
    lane = _fed(r)
    opts = [(lane, "crawl")]
    for name, pick in (("focused", {"site3.example"}), ("multitask", {"site1.example", "site2.example"}),
                       ("wander", {"site0.example", "site1.example", "site2.example"})):
        lane.habit = {"name": name, "back": 1.0, "until": r.clock() + 1e9}
        seen = set()
        for _ in range(60):
            _l, eng, t = r._habit_due(opts)
            assert eng == "crawl" and t.role == "revisit" and t.note
            seen.add(t.url.split("/")[2])
        assert seen == pick, name


def test_habits_are_a_mix_and_change_over_time():
    r = _runner({})
    r.rng = random.Random(3)
    lane = _fed(r)
    names = set()
    for k in range(200):
        lane.habit = None
        names.add(r._habit(lane)[0])
    assert names == {"wander", "multitask", "focused"}


def test_never_on_the_tor_lane_and_not_during_a_long_session():
    r = _runner({"polite": False})
    lane = _fed(r)
    lane.habit = {"name": "focused", "back": 1.0, "until": r.clock() + 1e9}
    lane.linger = {"mode": "work"}
    assert r._habit_due([(lane, "crawl")]) is None
    lane.linger = None
    assert r._habit_due([(lane, "search")]) is None

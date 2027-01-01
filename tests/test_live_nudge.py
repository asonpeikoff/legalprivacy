"""The Nudge works at once on the running noise, phones are as many as it says, and lookups and failures are told apart."""
import random
import threading
import time
from types import SimpleNamespace as NS

import pytest

from legalprivacy import graphhistory, mixnudge, packages
from legalprivacy.config import IdentityConfig, Profile
from legalprivacy.controller import Controller, move_old_defaults_v10
from legalprivacy.engines import RelatedNames, burst_hosts
from legalprivacy.mixturn import MixTurn
from legalprivacy.useragents import UaChooser

OWN = "Mozilla/5.0 (X11; Linux x86_64; rv:162.0) Gecko/20100101 Firefox/162.0"


@pytest.fixture
def running(tmp_path, monkeypatch):
    """The app with its noise "running": real lanes and planner, no threads and no traffic."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    c = Controller(str(tmp_path / "p.yaml"))
    monkeypatch.setattr(c, "_start_packet_shaper", lambda p: None)
    monkeypatch.setattr(c, "_plain_transport", lambda proxy=None: NS(is_browser=False, describe=lambda: {"engines": []}))
    tr = NS(is_browser=True, hit=None, describe=lambda: {"engines": ["your own Firefox", "Chromium"], "hidden": True, "note": ""})
    monkeypatch.setattr(c, "_clearnet_transport", lambda stop: tr)
    monkeypatch.setattr(c, "browser_info", lambda: {"active": True, "detail": ""})
    c.apply_config({"transports": {"tor": {"enabled": False}}, "traffic": {"browser": 60, "plain": 40, "onion": 0}})
    import copy
    c.runner = c._make_runner(copy.deepcopy(c.profile), ["word"], None)
    c._stop = threading.Event()
    monkeypatch.setattr(type(c), "running", property(lambda self: True))
    c.runner.plan_hour(12)
    return c


def test_presses_add_up_and_never_restart_the_noise(running, monkeypatch):
    c, r = running, running.runner
    monkeypatch.setattr(c, "reapply", lambda: pytest.fail("restarted"))
    r.hour_target, r._hour_end = 100.0, r.clock() + 1800
    spent = r.lanes[0].budgets["search"].spent = 3
    crowd = [threading.Thread(target=c.nudge_mix, args=("browser", 1)) for _ in range(3)]
    [t.start() for t in crowd]
    [t.join() for t in crowd]
    assert c.profile.traffic.browser == 90.0 and r.profile.traffic.browser == 90.0 and c.runner is r
    assert c.settings_status()["in_effect"] is True                       # what runs is what is saved
    left = {ln.name: sum(b.remaining for e, b in ln.budgets.items() if e not in r.side_streams) for ln in r.lanes}
    assert sum(left.values()) == pytest.approx(50, abs=4) and left["clearnet"] > 6 * left["clearnet-plain"]
    assert r.lanes[0].budgets["search"].spent == spent
    c.nudge_mix("phones", 1)
    assert r._mobile_now == 0.2                                           # it used to stay at the old share while held


def test_a_kind_that_is_not_running_yet_is_started_in_the_background(running, monkeypatch):
    c, done = running, threading.Event()
    c.runner.lanes = [ln for ln in c.runner.lanes if ln.name == "clearnet"]
    monkeypatch.setattr(c, "reapply", done.set)
    monkeypatch.setattr("legalprivacy.controller.time.sleep", lambda s: None)
    c.nudge_mix("plain", 1)
    assert done.wait(5)


def test_the_nudge_says_which_browser_and_how_much_of_each(running):
    c, r = running, running.runner
    for via, phone, n in (("own", False, 14), ("app", True, 2), ("app", False, 1), ("", False, 3)):
        for _ in range(n):
            r.turns.done("clearnet-plain" if not via else "clearnet", r.clock(), via, phone)
    m = c.mix_status()
    assert m["browser_label"] == "Your Firefox (hidden) and the app's browsers"
    assert m["served"] == "Web pages: 70% your Firefox (hidden), 15% the app's browsers, 15% no browser."
    assert m["phones_actual"] == 10.0 and m["actual"]["browser"] == 85.0
    c.browser_info = lambda: {"active": False, "detail": ""}
    assert "none here" in c.mix_status()["browser_label"]


def test_small_shares_move_in_small_steps():
    assert [mixnudge.nudge_phones(x, -1) for x in (0.2, 0.1, 0.05)] == [0.1, 0.05, 0.0]
    assert [mixnudge.nudge_phones(x, 1) for x in (0.0, 0.05, 0.1)] == [0.05, 0.1, 0.2]


@pytest.mark.parametrize("own,phones,want", [(0.85, 0.10, (0.85, 0.10)), (0.85, 0.40, (0.60, 0.40)), (1.0, 0.4, (1.0, 0.0))])
def test_phones_are_as_many_as_the_setting_says(own, phones, want):
    ch = UaChooser(random.Random(5), IdentityConfig(ua_mode="mix", own_ua=OWN, ua_own_share=own), mobile=lambda: (phones, "iPhone 13"))
    got = [ch.choose() for _ in range(6000)]
    assert sum(bool(e.get("own")) for e in got) / 6000 == pytest.approx(want[0], abs=0.02)
    assert sum(bool(e["mobile"]) for e in got) / 6000 == pytest.approx(want[1], abs=0.02)


def test_visits_owed_under_the_old_mix_are_forgotten():
    t = MixTurn(random.Random(1))
    t.owed = {"tor": 3}
    t._wants = "tor"
    t.new_mix()
    assert t.take("clearnet", {"clearnet": 1.0, "tor": 0.0}, 0.0) and not t.is_behind("tor")


PAGE = """<a href="https://shop.example.org/x">a</a><script src='//cdn.example.net/a.js'></script>
<a href=https://abcdefghij.onion/>o</a><img src="/local.png"><a href="https://www.paper.example.com/two">own</a>
<a href="https://evil.example.biz/">bad</a><a href="http://10.0.0.1/">ip</a>"""


def test_lookups_come_from_the_pages_that_were_opened():
    r = RelatedNames(random.Random(1))
    assert r.pick() is None and r.near("x.org") == []
    r.learn("https://www.paper.example.com/one", PAGE, {"example.biz"})
    names = set(r.near("paper.example.com"))
    assert names == {"shop.example.org", "cdn.example.net"}              # no Tor address, malware host, number or the site itself
    assert r.pick()[0] in names and r.pick()[1] == "paper.example.com"
    assert r.near("shop.example.org") == r.near("www.paper.example.com")
    seen = {h for s in range(40) for h in burst_hosts(random.Random(s), None, "shop.example.org", r.near("shop.example.org"))}
    assert "cdn.example.net" in seen and "shop.example.org" not in seen


def test_old_amounts_move_to_more_pages_once_and_chosen_ones_stay():
    p = Profile(name="old")
    for n, v in (("search", 120), ("crawl", 40), ("dns", 480)):
        p.engines[n].budget_per_day = v
    assert move_old_defaults_v10(p)
    assert p.engines == Profile(name="new").engines and move_old_defaults_v10(p) == []
    p.engines["crawl"].budget_per_day = 90
    assert move_old_defaults_v10(p) == [] and p.engines["crawl"].budget_per_day == 90


def test_a_failed_install_says_why_not_where_the_log_is():
    out = ("npm error code E404\nnpm error 404 Not Found - GET https://registry.npmjs.org/nope\nnpm error 404\n"
           "npm error A complete log of this run can be found in: /x/_logs/2027-debug-0.log\n")
    assert packages.why_failed(out) == "E404: 404 Not Found - GET https://registry.npmjs.org/nope"
    net = "npm error code ECONNRESET\nnpm error syscall read\nnpm error errno ECONNRESET\nnpm error network read ECONNRESET\n"
    assert packages.why_failed(net) == "ECONNRESET: network read ECONNRESET"
    assert packages.why_failed("Collecting x\nERROR: No matching distribution found for x\n").startswith("ERROR: No matching")
    assert packages.why_failed("") == ""


def test_failed_lookups_are_counted_apart_from_failed_pages(tmp_path):
    h = graphhistory.History(tmp_path / "h.json", 7)
    h.note("clearnet", False, "x", page=True)
    h.note("clearnet", False, "x", page=False)
    h.note("clearnet", True, page=False)
    assert [sum(col) for col in zip(*h.series(0.5)["series"], strict=True)] == [0, 0, 1, 1, 1]
    now = int(time.time() // 60)
    (tmp_path / "old.json").write_text('{"v": 1, "min": {"%d": [4, 3, 2, 1]}}' % now)           # saved by an older version
    assert [sum(col) for col in zip(*graphhistory.History(tmp_path / "old.json", 7).series(0.5)["series"], strict=True)] == [4, 3, 2, 1, 0]

"""The runner is multi-threaded: one thread per lane, so a long session on one lane never blocks the others.

This is the design rule for the whole app — several rule sets acting at the same time, like a person with
several things going on at once — not one thing after another in sequence. A long dwell (up to 30 minutes)
or a long session (up to 2 hours) on a clearnet page must not stop the Tor lane visiting onion sites.
"""
import os
import random
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("LEGALPRIVACY_HOME", tempfile.mkdtemp(prefix="legalprivacy-test-"))

from legalprivacy.config import Profile, apply_overrides  # noqa: E402
from legalprivacy.events import EventLog  # noqa: E402
from legalprivacy.rate import RatePlanner  # noqa: E402
from legalprivacy.scheduler import Runner, build_lanes  # noqa: E402
from legalprivacy.transports import HitResult  # noqa: E402


def _runner_with_slow_clearnet():
    p = Profile(name="t")
    apply_overrides(p, {"rate": {"mode": "steady", "level": 6}})
    stop = threading.Event()
    started = {"clearnet": None, "tor": None}

    def probe(lane, identity, target):
        started[lane.name] = time.time()
        if lane.name == "clearnet":
            time.sleep(2.5)              # a long dwell on one clearnet page
        return HitResult(200, "")

    r = Runner(profile=p, lanes=build_lanes(p, ["w"]), wordlist=["w"],
               sleep_fn=lambda s: time.sleep(min(s, 0.05)),
               probe_fn=probe, rate=RatePlanner(random.Random(2), p.rate),
               stop_event=stop)
    r.plan_hour(14)
    return r, stop, started


def test_a_long_clearnet_dwell_does_not_block_the_tor_lane():
    r, stop, started = _runner_with_slow_clearnet()
    assert {ln.name for ln in r.lanes} >= {"clearnet", "tor"}
    threads = [threading.Thread(target=r._lane_loop, args=(ln,), daemon=True) for ln in r.lanes]
    for th in threads:
        th.start()
    deadline = time.time() + 5
    while time.time() < deadline and not [h for h in r.hit_log if h["lane"] == "tor"]:
        time.sleep(0.02)
    tor_hits = [h for h in r.hit_log if h["lane"] == "tor"]
    clearnet_hits = [h for h in r.hit_log if h["lane"] == "clearnet"]
    assert tor_hits, "the Tor lane made no visit while the clearnet lane was still on its page"
    assert not clearnet_hits, "the clearnet lane's first visit finished too fast to be a long dwell"
    stop.set()
    for th in threads:
        th.join(5)


def test_each_lane_thread_only_runs_its_own_lane():
    r, stop, _started = _runner_with_slow_clearnet()
    tor_lane = [ln for ln in r.lanes if ln.name == "tor"][0]
    assert r.run_once_lane(tor_lane, wait=False) is True
    assert r.hit_log[-1]["lane"] == "tor"
    assert all(h["lane"] == "tor" for h in r.hit_log)


def test_a_dimmed_lane_tries_about_one_pass_in_ten():
    r, stop, _started = _runner_with_slow_clearnet()
    lane = [ln for ln in r.lanes if ln.name == "clearnet"][0]
    lane.transport.dimmed = True
    r.rng = random.Random(7)
    r._activity_says_wait = lambda: False
    attempts = {"n": 0}

    def counted(_lane):
        attempts["n"] += 1
        return False

    r.run_once_lane = counted
    calls = {"n": 0}

    def sleep_n(s):
        calls["n"] += 1
        if calls["n"] >= 300:
            stop.set()

    r.sleep_fn = sleep_n
    r._lane_loop(lane)
    assert 5 < attempts["n"] < 80, f"a dimmed lane tried {attempts['n']} of 300 passes"
    # And undimmed, the same lane tries every pass.
    lane.transport.dimmed = False
    stop.clear()
    attempts["n"] = 0
    calls["n"] = 0
    r._lane_loop(lane)
    assert attempts["n"] == 300


def test_run_forever_starts_one_thread_per_lane():
    r, stop, _started = _runner_with_slow_clearnet()
    th = threading.Thread(target=r.run_forever, daemon=True)
    th.start()
    deadline = time.time() + 5
    while time.time() < deadline and len(r._lane_threads) < len(r.lanes):
        time.sleep(0.02)
    assert len(r._lane_threads) == len(r.lanes)
    assert {t.name for t in r._lane_threads} == {f"lane-{ln.name}" for ln in r.lanes}
    stop.set()
    th.join(15)
    assert not th.is_alive()


def test_plan_hour_resets_failures():
    r, stop, _started = _runner_with_slow_clearnet()
    for ln in r.lanes:
        for b in ln.budgets.values():
            b.failures, b.spent = 7, 3
    r.plan_hour(15)
    assert all(b.failures == 0 and b.spent == 0 for ln in r.lanes for b in ln.budgets.values())


def test_a_lane_loop_exception_is_logged_and_the_lane_carries_on():
    r, stop, _started = _runner_with_slow_clearnet()
    r.log = EventLog()
    r._activity_says_wait = lambda: False
    lane = r.lanes[0]
    calls = {"n": 0}

    def flaky(_lane):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        if calls["n"] >= 3:
            stop.set()
        return True

    r.run_once_lane = flaky
    r._lane_loop_body(lane)
    assert calls["n"] >= 3, "the lane stopped after its first problem instead of carrying on"
    msgs = [e["message"] for e in r.log.since(0)]
    assert any("boom" in m and lane.name in m for m in msgs), f"nothing in the log about the problem: {msgs}"


def test_run_forever_restarts_a_dead_lane_thread():
    r, stop, _started = _runner_with_slow_clearnet()
    r.log = EventLog()
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("lane loop broke")      # outside the body's own try: the thread dies
        return False

    r._activity_says_wait = flaky
    th = threading.Thread(target=r.run_forever, daemon=True)
    th.start()
    deadline = time.time() + 10
    while time.time() < deadline and not any("started it again" in e["message"] for e in r.log.since(0)):
        time.sleep(0.05)
    assert any("started it again" in e["message"] for e in r.log.since(0)), \
        "a dead lane thread was not restarted by the supervisor"
    assert any(t.is_alive() for t in r._lane_threads)
    stop.set()
    th.join(15)
    assert not th.is_alive()

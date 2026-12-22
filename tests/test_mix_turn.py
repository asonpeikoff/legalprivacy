"""The traffic mix you set is the traffic you get: mixturn.py draws which kind of page visit comes next."""
import heapq
import random

from legalprivacy import scheduler as S
from legalprivacy.config import Profile, apply_overrides
from legalprivacy.graphhistory import History
from legalprivacy.mixturn import MixTurn
from legalprivacy.rate import RatePlanner
from legalprivacy.transports import ClearnetTransport, HitResult


def _simulate(tor_share, tor_s, fail, hours=30, seed=1, balance=True, down=(0, 0)):
    """Web visits take 20 s, onion visits `tor_s` and fail with chance `fail`; two extra onion visits may run alongside."""
    r = random.Random(seed)
    m = MixTurn(r)
    shares = {"web": 1 - tor_share, "tor": tor_share}
    got, n = {"web": 0, "tor": 0}, 10
    ev = [(0.0, i, who) for i, who in enumerate(("web", "tor", "extra", "extra"))]
    while ev:
        t, _i, who = heapq.heappop(ev)
        if t > hours * 3600:
            break
        n += 1
        lane = "web" if who == "web" else "tor"
        if balance and who == "extra" and not m.is_behind("tor"):
            heapq.heappush(ev, (t + 10, n, who))
            continue
        if balance and not m.take(lane, shares, t):
            heapq.heappush(ev, (t + r.uniform(2, 9), n, who))
            continue
        took = r.lognormvariate(0, 0.6) * (20 if lane == "web" else tor_s)
        ok = lane == "web" or (r.random() > fail and not down[0] <= t < down[1])
        if ok:
            m.done(lane, t + took)
            got[lane] += 1
        else:
            m.failed(lane)
        heapq.heappush(ev, (t + took + (r.expovariate(1 / 60) if ok else 1), n, who))
    return got


def test_a_slow_and_failing_tor_still_gets_the_share_that_was_set():
    for share, slow, fail in ((0.6, 60, 0.3), (0.6, 150, 0.4), (0.1, 60, 0.3), (0.3, 90, 0.35), (0.9, 40, 0.3)):
        got = _simulate(share, slow, fail)
        assert abs(got["tor"] / sum(got.values()) - share) < 0.05, (share, slow, got)


def test_web_noise_carries_on_when_tor_gets_nothing_done():
    got = _simulate(0.6, 60, 1.0, hours=6)
    assert got["tor"] == 0 and got["web"] > 60                    # held back for a while, never stopped
    back = _simulate(0.6, 60, 0.3, hours=40, down=(3600, 3 * 3600))
    assert abs(back["tor"] / sum(back.values()) - 0.6) < 0.05       # and the mix is kept again once Tor is back


def test_a_lane_that_is_not_live_is_never_waited_for():
    m = MixTurn(random.Random(1))
    assert all(m.take("web", {"web": 0.1}, float(i)) for i in range(50))
    assert not m.take("tor", {"web": 0.1}, 60.0)                    # not in the mix now: no turn


def test_the_click_on_a_search_result_uses_up_the_next_turn():
    m = MixTurn(random.Random(1))
    m.went_early("web")
    assert m.owed["web"] == -1
    for i in range(200):
        if m.take("web", {"web": 0.5, "tor": 0.5}, float(i)):
            break
        m.take("tor", {"web": 0.5, "tor": 0.5}, float(i))
    assert m.owed["web"] == 0


def _runner(level=5, onion=60, **traffic):
    p = Profile(name="t")
    apply_overrides(p, {"traffic": {"pattern": "blend", "browser": 100 - onion, "plain": 0, "onion": onion, **traffic},
                        "transports": {"tor": {"enabled": True}}, "rate": {"mode": "steady", "level": level}})
    return S.Runner(profile=p, lanes=S.build_lanes(p, ["w"], clearnet_transport=ClearnetTransport()), wordlist=["w"],
                    sleep_fn=lambda s: None, probe_fn=lambda *a: HitResult(200, ""), mix=True,
                    rate=RatePlanner(random.Random(2), p.rate), side_streams=S.SIDE_KINDS)


def test_the_hours_plan_is_the_mix_in_pages_with_lookups_on_top():
    r = _runner()
    pages, tor, dns = 0, 0, 0
    for h in range(12, 24):
        r.plan_hour(h)
        for ln in r.lanes:
            for e, b in ln.budgets.items():
                pages += b.per_day if e not in S.SIDE_KINDS else 0
                tor += b.per_day if e == "onion" else 0
                dns += b.per_day if e == "dns" else 0
    assert abs(tor / pages - 0.6) < 0.05                           # was 0.86: lookups used to eat the web's share
    assert dns > 0


def test_onion_visits_are_capped_and_the_whole_amount_with_them_so_the_mix_holds():
    r = _runner(level=10, onion=80)
    r.plan_hour(14)
    tor = next(ln for ln in r.lanes if ln.name == "tor").budgets["onion"].per_day
    web = sum(b.per_day for ln in r.lanes for e, b in ln.budgets.items() if e in ("search", "crawl"))
    assert tor <= S.ONION_MAX_PER_HOUR + 1 and abs(tor / (tor + web) - 0.8) < 0.08
    assert "held to" in r.plan_note


def test_a_lane_never_takes_another_lanes_click_through():
    """Each lane's browser belongs to its own thread: a lane with nothing left must not run another lane's click."""
    from legalprivacy.transports import Target
    r = _runner()
    r.plan_hour(14)
    web, tor = (next(ln for ln in r.lanes if ln.name == n) for n in ("clearnet", "tor"))
    tor.budgets["onion"].spent = tor.budgets["onion"].per_day
    web.follow_next = Target(url="https://example.org/", role="result")
    assert r.run_once_lane(tor, wait=False) is False and web.follow_next is not None


def test_an_extra_tor_visit_is_counted_on_the_tor_lane():
    r = _runner()
    r.plan_hour(14)
    tor = next(ln for ln in r.lanes if ln.name == "tor")
    extra = S.Lane(name="tor", transport=tor.transport, engines=["onion"], budgets=tor.budgets, parent=tor)
    assert r.run_once_lane(extra, wait=False)
    assert tor.hits_total == 1 and tor.last_result_ok and tor.budgets["onion"].spent == 1 and extra.hits_total == 0


def test_lookups_have_their_own_column_in_the_graph(tmp_path):
    h = History(tmp_path / "h.json", 7, lambda: 1_800_000_000.0)
    h.note("clearnet", True)
    h.note("clearnet", True, page=False)
    h.note("tor", True)
    assert [sum(b[i] for b in h.series(1)["series"]) for i in range(4)] == [1, 1, 0, 1]


def test_the_real_mix_is_shown_next_to_the_one_you_set(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    from legalprivacy.controller import Controller
    from legalprivacy.gui_logic import mix_real_text
    c = Controller(str(tmp_path / "config.yaml"))
    assert c.mix_status()["actual"] is None                       # nothing runs: nothing is claimed
    c.runner = _runner()
    monkeypatch.setattr(Controller, "running", property(lambda self: True))
    for i in range(20):
        c.runner.turns.done("tor" if i % 5 < 3 else "clearnet", c.runner.clock())
    m = c.mix_status()
    assert m["actual"]["onion"] == 60.0 and m["pages"] == 20
    assert "20 pages" in mix_real_text(m)

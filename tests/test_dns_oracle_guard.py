"""The DNS-oracle guard: noise never looks up or visits a site you really visited.

Offline, seeded, probe_fn injected (no network). DnsNoise.fire / resolve_system are
monkeypatched to raise if called, so a test fails loudly if the guard lets a lookup through.
"""
import random

from legalprivacy.config import Profile
from legalprivacy.dnsplan import DnsPlan
from legalprivacy.oracle_guard import RealVisitGuard, hosts_from_urls, norm_host
from legalprivacy.transports import HitResult, Target
from tests.test_scheduler import make_profile, make_runner


def test_the_guard_blocks_a_site_you_really_visited_and_nothing_else():
    guard = RealVisitGuard(["bank.example", "niche-forum.example"], ["example.com"])
    assert guard.blocks("bank.example")
    assert guard.blocks("WWW.BANK.EXAMPLE.")                 # same host, different spelling
    assert not guard.blocks("example.com")                    # seeded: the noise may use it
    assert not guard.blocks("never-visited.example")          # unknown: not your real browsing
    assert guard.stats()["blocked"] == 2 and guard.stats()["last_blocked"] == "bank.example"


def test_a_seeded_host_is_allowed_even_when_you_really_visited_it():
    guard = RealVisitGuard(["reddit.com"], ["reddit.com"])
    assert not guard.blocks("reddit.com")                     # you listed it, so it stays usable


def test_the_guard_re_reads_your_history_when_it_goes_stale():
    seen = {"old.example"}
    guard = RealVisitGuard([], [], real_hosts_fn=lambda: seen)
    assert not guard.blocks("new.example")
    seen.add("new.example")
    guard._refreshed_at = 0.0                                # stale: the next check re-reads
    assert guard.blocks("new.example")


def test_hosts_come_out_of_visit_urls():
    assert hosts_from_urls(["https://WWW.Bank.example:443/a?b=c", "plain.example/x"]) \
        == {"bank.example", "plain.example"}
    assert norm_host("  Www.Example.COM. ") == "example.com"


def _probe_runner(guard=None, dns_plan=None):
    r = make_runner(make_profile(clearnet=True, tor=False),
                    lambda lane, ident, target: HitResult(200, ""))
    r.guard = guard
    if dns_plan is not None:
        r.dns_plan = dns_plan
    return r


def test_a_dns_lookup_for_a_real_visit_is_refused_before_it_is_sent(monkeypatch):
    from legalprivacy.engines import DnsNoise
    monkeypatch.setattr(DnsNoise, "fire", lambda *a, **k: (_ for _ in ()).throw(AssertionError("fire called")))
    guard = RealVisitGuard(["bank.example"], [])
    r = _probe_runner(guard)
    res = r._dns_probe(Target(url="dns://system/bank.example", kind="dns"))
    assert res.error and "you really visit bank.example" in res.error


def test_a_dns_lookup_in_secure_mode_never_falls_back_to_your_normal_dns(monkeypatch):
    from legalprivacy.engines import DnsNoise
    monkeypatch.setattr(DnsNoise, "resolve_system",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("resolve_system called")))
    cfg = Profile(name="t").dns
    assert cfg.mode == "secure"                              # the default, since this change
    plan = DnsPlan(random.Random(1), cfg, [])
    r = _probe_runner(None, dns_plan=plan)
    res = r._dns_probe(Target(url="dns://system/anything.example", kind="dns"))
    assert res.error and "not sent to your normal DNS" in res.error


def test_a_blocked_visit_is_re_made_and_never_reaches_the_transport():
    captured = []
    guard = RealVisitGuard(["bank.example"], [])
    r = make_runner(make_profile(clearnet=True, tor=False, seeds=["https://bank.example/a"]),
                    lambda lane, ident, target: (captured.append(target.url), HitResult(200, ""))[1])
    r.guard = guard
    for _ in range(20):
        r.run_once()
    assert not any("bank.example" in u for u in captured)     # the noise never visited it
    assert guard.stats()["blocked"] >= 5                      # five tries, then the round is skipped


def test_a_seeded_host_is_still_visited_by_the_noise():
    captured = []
    guard = RealVisitGuard(["bank.example"], ["bank.example"])
    r = make_runner(make_profile(clearnet=True, tor=False, seeds=["https://bank.example/a"]),
                    lambda lane, ident, target: (captured.append(target.url), HitResult(200, ""))[1])
    r.guard = guard
    for _ in range(20):
        r.run_once()
    assert any("bank.example" in u for u in captured)
    assert guard.stats()["blocked"] == 0


def test_a_dns_burst_never_includes_a_site_you_really_visited(monkeypatch):
    from legalprivacy import engines
    monkeypatch.setattr(engines, "burst_hosts", lambda rng, domains, domain, near: ["bank.example", "fonts.example"])
    looked_up = []
    monkeypatch.setattr(engines.DnsNoise, "resolve_system",
                        lambda host, timeout=2.0: looked_up.append(host) or True)
    guard = RealVisitGuard(["bank.example"], [])
    r = _probe_runner(guard)
    r.profile.extras.dns_bursts = True
    r.DNS_BURST_CHANCE = 2.0                                 # the burst always happens in this test
    r._dns_burst("system", "seed.example", object())
    assert looked_up == ["fonts.example"]                     # bank.example was never looked up

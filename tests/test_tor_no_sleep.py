"""A failed Tor visit never sleeps: new identity, fresh circuits, a different site, at once.

Before this fix, every failure fed the cumulative failure count into an exponential backoff
(min(2**attempt, 600) seconds, only cleared at midnight), so after 8 failures the Tor lane slept
about 5 minutes after every failure and looked dead while Tor itself said "connected". The test
below is the bug report as a test: 12 always-failing onion visits must finish in seconds of
recorded sleep, not 52 minutes.
"""
import random

from legalprivacy.config import Profile, apply_overrides
from legalprivacy.pacing import Pacer
from legalprivacy.scheduler import Runner, _tor_side_failure, build_lanes
from legalprivacy.transports import HitResult

WORDS = ["weather", "news", "books"]
INTRO_FAILED = "onion site didn't respond (introduction failed)"


def _tor_runner(clock, sleep_fn, probe_fn):
    p = Profile(name="t")
    apply_overrides(p, {"transports": {"clearnet": {"enabled": False}, "tor": {"enabled": True}}})
    lanes = build_lanes(p, WORDS, tor_gate=lambda: True)
    tor = lanes[0]
    renewals = []
    tor.transport.renew_circuits = lambda: renewals.append("renew") or True
    tor.transport.reconnect = lambda: renewals.append("reconnect") or True
    r = Runner(profile=p, lanes=lanes, wordlist=WORDS, clock=clock, local_hour_fn=lambda: 12.0,
               sleep_fn=sleep_fn, probe_fn=probe_fn)
    return r, tor, renewals


def _failing_probe(latency_ms=5000):
    def probe(lane, ident, target):
        res = HitResult(None, error=INTRO_FAILED)
        res.latency_ms = latency_ms
        return res
    return probe


def test_twelve_tor_failures_take_no_backoff_sleep():
    clock = [1000.0]
    sleeps = []
    r, tor, renewals = _tor_runner(lambda: clock[0], lambda s: sleeps.append(s), _failing_probe())
    r.rng = random.Random(3)
    for _ in range(12):
        assert r.run_once(wait=True) is True
        clock[0] += 15.0                    # past the 10-second identity-request cap, so every failure can ask
        assert tor.pacer.backoff_pending() == 0
    assert sum(sleeps) == 0, f"Tor failures slept {sum(sleeps)}s in total: {sleeps}"
    assert renewals, "no fresh circuits were ever requested"
    assert r.stats()["lanes"][0]["failures"] == 12


def test_tor_failure_rotates_identity_and_moves_to_another_site():
    clock = [1000.0]
    seen = []
    r, tor, renewals = _tor_runner(lambda: clock[0], lambda s: None, _failing_probe())

    def probe(lane, ident, target):
        seen.append(target.url)
        res = HitResult(None, error=INTRO_FAILED)
        res.latency_ms = 5000
        return res
    r.probe_fn = probe
    r.rng = random.Random(3)
    for _ in range(4):
        assert r.run_once(wait=True) is True
        clock[0] += 15.0
    assert len(set(seen)) > 1, f"kept visiting the same site: {seen}"
    assert renewals, "a failed Tor visit did not ask for fresh circuits"


def test_tor_side_failure_does_not_rest_the_site():
    clock = [1000.0]
    r, tor, _ = _tor_runner(lambda: clock[0], lambda s: None, _failing_probe())
    r.rng = random.Random(3)
    assert _tor_side_failure(HitResult(None, error=INTRO_FAILED))
    assert not _tor_side_failure(HitResult(None, error="site offline (common for .onion sites; skipped for a while)"))
    assert not _tor_side_failure(HitResult(200, "<html></html>"))
    for _ in range(2):
        assert r.run_once(wait=True) is True
        clock[0] += 15.0
    urls = [h["url"] for h in r.hit_log]
    assert urls and not any(r._onion_is_dead(u) for u in urls)


def test_an_instant_tor_failure_pauses_one_second_at_most():
    clock = [1000.0]
    sleeps = []
    r, tor, _ = _tor_runner(lambda: clock[0], lambda s: sleeps.append(s), _failing_probe(latency_ms=0))
    r.rng = random.Random(3)
    assert r.run_once(wait=True) is True
    assert sleeps == [1.0], f"instant failure slept {sleeps}, not the 1-second spin guard"


def test_clearnet_failure_still_backs_off():
    p = Profile(name="t")
    apply_overrides(p, {"transports": {"tor": {"enabled": False}}})
    lanes = build_lanes(p, WORDS)
    clear = lanes[0]
    r = Runner(profile=p, lanes=lanes, wordlist=WORDS, clock=lambda: 1000.0, local_hour_fn=lambda: 12.0,
               sleep_fn=lambda s: None, probe_fn=lambda *a: HitResult(None, error="timeout"))
    r.rng = random.Random(3)
    assert r.run_once_lane(clear, wait=False) is True
    assert clear.pacer.backoff_pending() > 0, "clearnet backoff was removed along with Tor's"


def test_pacer_clear_backoff_forgets_a_pending_backoff():
    p = Pacer(random.Random(7))
    p.on_failure(4)
    assert p.backoff_pending() > 0
    p.clear_backoff()
    assert p.backoff_pending() == 0

"""Spray and Pray (fast DNS lookups for many domains) and running as a service."""
import random
import threading
import time
import xml.etree.ElementTree as ET
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from legalprivacy import feeds as feeds_mod
from legalprivacy.config import ConfigError, Profile, apply_overrides
from legalprivacy.service import first_run_answers, launchd_plist, systemd_unit
from legalprivacy.spray import LEVELS, Spray


class _Feeds:
    def __init__(self, items):
        self._i = items

    def items(self, name):
        return list(self._i) if name == "spray" else []


def _spray(on=True, active=True, level="medium", items=None, send=None, rng=None):
    items = items or [f"c|common{i}.com" for i in range(2000)] + [f"t|tail{i}.net" for i in range(2000)]
    sent = []
    sp = Spray(_Feeds(items), lambda: {"on": on, "level": level}, lambda: active, lambda: ["9.9.9.9"],
               rng=rng or random.Random(1), sleep=lambda s: None, send_fn=send or (lambda pk: sent.append(len(pk)) or len(pk)))
    sp._test_sent = sent
    return sp


def test_it_is_off_by_default_and_validates_its_level():
    p = Profile(name="d")
    assert p.extras.spray is False and p.extras.spray_level == "medium"
    apply_overrides(p, {"extras": {"spray": True, "spray_level": "high"}})
    assert p.extras.spray is True and p.extras.spray_level == "high"
    with pytest.raises(ConfigError):
        apply_overrides(Profile(name="x"), {"extras": {"spray_level": "insane"}})


def test_it_sends_nothing_unless_switched_on_and_the_noise_is_running():
    assert _spray(on=False).tick() == 0
    assert _spray(active=False).tick() == 0
    sp = _spray()
    assert sp.tick() > 0 and sp.sent > 0 and sp.answered == sp.sent


def test_spray_uses_the_active_hours_of_the_running_household(monkeypatch, tmp_path):
    from legalprivacy.controller import Controller
    from legalprivacy.scheduler import Runner

    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    monkeypatch.setattr(Spray, "loop", lambda *args: None)  # Step the controller's own stream by hand.
    ctl = Controller(str(tmp_path / "config.yaml"))
    sp = ctl.spray
    sp.send_fn, sp.sleep = len, lambda _: None
    sp.feeds = None
    ctl.profile.extras.spray = True

    def person(start, end):
        p = Profile(name="test")
        p.extras.active_hours, p.extras.active_from, p.extras.active_to = True, start, end
        return Runner(p, [], [], stop_event=ctl._stop)

    with patch("legalprivacy.controller.time", wraps=time) as clock:
        def tick(hour):
            clock.localtime.return_value = SimpleNamespace(tm_hour=hour)
            return sp.tick()

        ctl.runner = first = person(8, 18)
        assert tick(8) == 0  # Not started.
        ctl._thread = threading.current_thread()
        assert tick(8) > 0 and tick(18) == 0
        second = person(22, 3)
        second.primary = first
        first.members["night"] = second
        assert tick(21) == 0 and tick(22) > 0 and tick(0) > 0 and tick(3) == 0
        first.paused = True
        assert tick(23) == 0
        first.paused = False
        second.profile.extras.daily_data_mb = 1
        second.bytes_today = 1_000_000
        assert tick(23) == 0 and tick(10) > 0
        first.profile.extras.daily_data_mb = 1
        assert tick(10) == 0  # The household cap includes the second person's traffic.
        first.profile.extras.daily_data_mb = 0
        first.profile.extras.active_hours = False
        assert tick(21) > 0
        ctl._stop.set()
        assert tick(21) == 0  # Still winding down, but no new lookups.
        ctl._thread = None


def test_most_queries_are_for_common_sites_with_a_long_tail_and_popular_names_come_first():
    sp = _spray()
    sp.load()
    picks = [sp.pick() for _ in range(4000)]
    common = sum(1 for d in picks if d.startswith("common")) / len(picks)
    assert 0.55 < common < 0.75
    assert len({d for d in picks}) > 600                         # hundreds of different names
    assert sum(1 for d in picks if d in ("common0.com", "common1.com", "common2.com")) > \
        sum(1 for d in picks if d in ("common1990.com", "common1991.com", "common1992.com"))


def _run_for_two_minutes(level):
    """A sprayer on a fake clock: sleep advances the clock instead of waiting."""
    clock = {"t": 0.0}
    sp = _spray(level=level, rng=random.Random(3))
    sp.sleep = lambda s: clock.__setitem__("t", clock["t"] + s)
    sp.clock = lambda: clock["t"]
    while clock["t"] < 120:
        sp.tick()
    return sp, clock["t"]


def test_a_level_means_about_that_many_queries_a_second_in_bursts():
    # The rate is set by the gap between bursts, not by a fixed burst size: a burst is usually one lookup,
    # sometimes two or three, and the gap is drawn at random every time. Over two simulated minutes each level
    # must average about its rate — low about one every 3-4 seconds, medium about one a second, high about three.
    for level, rate in LEVELS.items():
        sp, secs = _run_for_two_minutes(level)
        per_s = sp.sent / secs
        assert 0.4 * rate < per_s < 2.5 * rate, (level, per_s, rate)
        assert sp.sent > 20


@pytest.mark.parametrize("level", LEVELS)
def test_backoff_reduces_the_actual_rate_even_when_every_burst_is_one_query(level, monkeypatch):
    # Hold the random draws steady so a change in the measured rate can only come from backoff.
    sp = _spray(level=level)
    monkeypatch.setattr(sp.rng, "uniform", lambda a, b: 1.0)
    monkeypatch.setattr(sp.rng, "lognormvariate", lambda mu, sigma: 1.0)
    waits = []
    sp.sleep = waits.append

    def rate():
        assert sp.tick() == 1
        return 1 / waits[-1]

    normal = rate()
    sp.send_fn = lambda packets: 0
    for _ in range(100):
        rate()
    assert rate() == pytest.approx(normal * 0.05)
    sp.send_fn = len
    for _ in range(200):
        rate()
    assert rate() == pytest.approx(normal)


def test_it_slows_when_the_resolver_stops_answering_and_recovers_when_it_answers_again():
    # A burst is one lookup now, so the resolver is judged over windows of about ten lookups: thirty
    # unanswered ticks slow it well down, and answering again brings it back up.
    sp = _spray(send=lambda pk: 0)
    for _ in range(30):
        sp.tick()
    assert sp.factor < 0.3
    sp.send_fn = lambda pk: len(pk)
    for _ in range(60):
        sp.tick()
    assert sp.factor > 0.5 and sp.state()["answered"] > 0


class _Resp:
    def __init__(self, text):
        self.text = text


def test_the_domain_feed_is_built_from_big_lists_and_passes_the_safety_filter(monkeypatch, tmp_path):
    common = "\n".join(["google.com", "facebook.com", "bad-example-xxx.com", "wikipedia.org"])
    million = "\n".join([f"site{i}.org" for i in range(200)])
    rnd = "\n".join(["random-one.net", "random-two.net"])
    urls = feeds_mod.SPRAY_URLS

    def fake_get(url, timeout=0, **k):
        return _Resp({urls["opendns_top"]: common, urls["opendns_random"]: rnd, urls["top_million"]: million}[url])
    monkeypatch.setattr(feeds_mod, "_get", fake_get)
    monkeypatch.setattr(feeds_mod, "safe_domain", lambda d, deny=None: "xxx" not in d)
    f = feeds_mod.FeedStore(path=tmp_path / "f.json", bundled=False)
    items = f._fetch_spray(tail_keep=50, common_top=20)
    c = [i for i in items if i.startswith("c|")]
    t = [i for i in items if i.startswith("t|")]
    assert "c|google.com" in c and not any("xxx" in i for i in items)
    assert "t|random-one.net" in t and len(t) > 40 and len(set(items)) == len(items)


def test_the_service_unit_restarts_always_and_stops_everything_with_it():
    u = systemd_unit(["/usr/bin/python3", "-m", "legalprivacy.launcher", "--service"])
    assert "Restart=always" in u and "ExecStart=/usr/bin/python3 -m legalprivacy.launcher --service" in u
    assert "KillMode=control-group" in u and "WantedBy=default.target" in u
    root = ET.fromstring(launchd_plist(["/x/legalprivacy-launch", "--service"]))
    assert root.tag == "plist" and "KeepAlive" in ET.tostring(root, encoding="unicode")


def test_the_first_run_of_a_service_asks_nothing_and_uses_the_recommended_setup():
    assert first_run_answers(True) == {"rate_mode": "random", "level": 5, "tor": "onion", "autostart": True}
    assert first_run_answers(False)["tor"] == "off" and first_run_answers(False)["autostart"] is True


def test_a_chromium_without_a_google_key_does_not_keep_asking_safe_browsing_for_updates():
    from pathlib import Path
    src = (Path(__file__).parent.parent / "legalprivacy" / "browser.py").read_text(encoding="utf-8")
    assert '"--log-level=3"' in src and '"--safebrowsing-disable-auto-update"' in src and 'if "chromium" in exe' in src


def test_the_browsers_do_not_chatter_about_safe_browsing_or_the_accessibility_bus():
    import os
    from pathlib import Path
    src = (Path(__file__).parent.parent / "legalprivacy" / "browser.py").read_text(encoding="utf-8")
    assert "firefox_user_prefs=sb_off" in src and "browser.safebrowsing.malware.enabled" in src
    import legalprivacy  # noqa: F401
    assert os.environ.get("NO_AT_BRIDGE") == "1"


class _Log:
    def __init__(self):
        self.lines = []

    def info(self, _a, m):
        self.lines.append(("info", m))

    def warn(self, _a, m):
        self.lines.append(("warn", m))


def test_a_missing_browser_is_installed_in_the_background_once_and_a_failure_is_retried_later(monkeypatch):
    import threading

    from legalprivacy import autoinstall as AI
    monkeypatch.setenv("LEGALPRIVACY_AUTOINSTALL", "1")
    ran, done = [], threading.Event()

    class R:
        returncode = 0
        stderr = ""
    now = [1000.0]
    inst = AI.Installer(_Log(), run=lambda cmd, **k: ran.append(cmd) or R(), clock=lambda: now[0])
    results = []

    def fin(ok):
        results.append(ok)
        done.set()
    assert inst.ensure("firefox", fin) is True
    assert done.wait(5) and results == [True] and ran and ran[0][-2:] == ["install", "firefox"]
    assert inst.ensure("firefox") is False                       # done: not again
    assert inst.status("firefox") == "ok"

    class Bad:
        returncode = 1
        stderr = "network is unreachable"
    inst2 = AI.Installer(_Log(), run=lambda cmd, **k: Bad(), clock=lambda: now[0])
    done.clear()
    assert inst2.ensure("chromium", lambda ok: done.set()) and done.wait(5)
    assert inst2.status("chromium") == "failed" and inst2.ensure("chromium") is False       # not at once...
    now[0] += AI.RETRY_AFTER + 1
    assert inst2.ensure("chromium") is True                      # ...but after six hours, yes
    assert any("Could not install" in m for _l, m in inst2.log.lines)


def test_installing_is_off_in_tests_and_by_the_switch(monkeypatch):
    from legalprivacy import autoinstall as AI
    monkeypatch.setenv("LEGALPRIVACY_AUTOINSTALL", "0")
    assert AI.Installer(_Log()).ensure("firefox") is False


class _FakeDoT:
    """A DNS-over-TLS connection to a fake resolver that closes connections left idle too long."""

    def __init__(self, resolver):
        self.r, self.closed, self.sent, self._pending = resolver, False, 0, 0
        self.last = resolver.clock()

    def settimeout(self, t):
        pass

    def sendall(self, data):
        if self.closed:
            raise OSError("broken pipe")
        n, i = 0, 0
        while i + 2 <= len(data):
            i += 2 + int.from_bytes(data[i:i + 2], "big")
            n += 1
        self.sent += n
        self._pending = n

    def recv(self, size):
        # The resolver hung up while the connection sat idle: the next read sees the close.
        if self.closed or self.r.clock() - self.last > self.r.idle_timeout:
            self.closed = True
            return b""
        if not self.r.up:
            raise TimeoutError("timed out")
        self.last = self.r.clock()
        n, self._pending = self._pending, 0
        return b"".join((12).to_bytes(2, "big") + bytes(12) for _ in range(n))

    def close(self):
        self.closed = True


class _FakeResolver:
    def __init__(self, idle_timeout=10.0):
        self.now, self.up, self.idle_timeout, self.opened = 0.0, True, idle_timeout, []

    def clock(self):
        return self.now

    def open(self, server):
        if not self.up:
            raise OSError("unreachable")
        c = _FakeDoT(self)
        self.opened.append(c)
        return c


def _tls_spray(res, level="medium", seed=3):
    sp = Spray(_Feeds([f"c|common{i}.com" for i in range(200)]), lambda: {"on": True, "level": level},
               lambda: True, lambda: ["9.9.9.9"], rng=random.Random(seed), clock=res.clock)
    sp._connect = res.open
    sp._system_ips = lambda: set()

    def sleep(s):
        res.now += s
    sp.sleep = sleep
    return sp


def test_a_reused_connection_the_resolver_closed_is_reopened_and_the_lookup_answered():
    res = _FakeResolver(idle_timeout=10.0)
    sp = _tls_spray(res)
    assert sp._send_tls("9.9.9.9", [b"x" * 20]) == 1
    sp._tls_idle["9.9.9.9"] = 1e9          # pretend the idle limit allows reuse, so only the retry can save it
    res.now += 30.0                        # the resolver closed it meanwhile
    assert sp._send_tls("9.9.9.9", [b"x" * 20]) == 1
    assert len(res.opened) == 2 and res.opened[0].closed


def test_a_connection_idle_past_its_random_limit_is_replaced_before_it_is_used():
    res = _FakeResolver(idle_timeout=1e9)  # this resolver never hangs up, so a new connection means the limit worked
    sp = _tls_spray(res)
    sp._send_tls("9.9.9.9", [b"x" * 20])
    limit = sp._tls_idle["9.9.9.9"]
    assert 4.0 <= limit <= 9.0
    res.now += limit + 0.1
    assert sp._send_tls("9.9.9.9", [b"x" * 20]) == 1
    assert len(res.opened) == 2 and res.opened[0].sent == 1 and res.opened[1].sent == 1
    res.now += limit / 2                   # well within the limit: reused
    sp._send_tls("9.9.9.9", [b"x" * 20])
    assert len(res.opened) == 2


def test_idle_limits_differ_from_connection_to_connection():
    res = _FakeResolver(idle_timeout=1e9)
    sp = _tls_spray(res)
    limits = set()
    for _ in range(5):
        sp._send_tls("9.9.9.9", [b"x" * 20])
        limits.add(sp._tls_idle["9.9.9.9"])
        sp._drop_tls("9.9.9.9")
    assert len(limits) == 5


def test_a_fresh_connection_that_fails_is_not_retried():
    res = _FakeResolver()
    res.up = False
    sp = _tls_spray(res)
    calls = []
    sp._connect = lambda server: calls.append(server) or res.open(server)
    assert sp._send_tls("9.9.9.9", [b"x" * 20]) == 0
    assert len(calls) == 1 and "9.9.9.9" not in sp._tls


@pytest.mark.parametrize("level", ["low", "medium", "high"])
@pytest.mark.parametrize("idle_timeout", [10.0, 30.0])
def test_spray_gets_back_to_full_speed_after_an_outage_when_the_resolver_closes_idle_connections(level, idle_timeout):
    # The regression: after an outage Spray slows to 5%, the gaps then outlast the resolver's idle timeout, and every
    # reused connection was found closed, counted as unanswered, and kept it slow for good.
    from legalprivacy import engines
    res = _FakeResolver(idle_timeout=idle_timeout)
    sp = _tls_spray(res, level=level)
    with patch.dict(engines.DNS_OPTIONS, {"encrypted": True}):
        for _ in range(50):
            sp.tick()
        res.up = False
        while sp.factor > 0.06:
            sp.tick()
        res.up = True
        recovered_at, start = None, res.now
        while res.now - start < 4 * 3600:
            sp.tick()
            if sp.factor >= 1.0:
                recovered_at = res.now - start
                break
    assert recovered_at is not None, (level, idle_timeout, sp.factor)

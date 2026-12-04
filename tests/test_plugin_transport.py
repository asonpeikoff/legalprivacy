"""The scheduler hands browser visits to the Firefox plugin instead of Playwright (offline)."""
import os
import random
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("LEGALPRIVACY_HOME", tempfile.mkdtemp(prefix="legalprivacy-test-"))

from legalprivacy.config import ConfigError, Profile, TransportConfig  # noqa: E402
from legalprivacy.controller import Controller  # noqa: E402
from legalprivacy.plugin_transport import PluginTransport  # noqa: E402
from legalprivacy.scheduler import Runner, build_lanes  # noqa: E402
from legalprivacy.transports import HitResult, Target, Transport  # noqa: E402

WORDS = ["weather", "news", "books"]


class _StubFallback(Transport):
    """Stands in for the usual browser transport: answers every visit with a marker result."""

    def __init__(self):
        self.calls = []

    def hit(self, identity, target):
        self.calls.append(target.url)
        res = HitResult(201, "<html>fallback</html>")
        res.detail = "fallback browser"
        return res


def _ctl():
    return Controller(os.path.join(tempfile.mkdtemp(), "config.yaml"))


def _fake_plugin(ctl, stop, answer=True):
    """A thread acting as the plugin: polls for visits and reports them done."""
    def _run():
        while not stop.is_set():
            try:
                next_visit = ctl.extension_next()["visit"]
            except Exception:
                next_visit = None
            if next_visit is not None and answer:
                time.sleep(0.05)
                ctl.extension_report({"id": next_visit["id"], "ok": True, "loaded_ms": 800,
                                      "final_url": "https://example.com/",
                                      "status": 200, "bytes": 1234})
            else:
                time.sleep(0.02)
    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


def test_plugin_visit_becomes_a_hit_with_status_and_bytes():
    ctl, stop = _ctl(), threading.Event()
    _fake_plugin(ctl, stop)
    tr = PluginTransport(ctl, fallback=_StubFallback(), rng=random.Random(0))
    res = tr.hit(None, Target(url="https://example.com", dwell=1.0))
    stop.set()
    assert res.ok and res.status == 200 and res.bytes == 1234 and res.latency_ms == 800
    assert "plugin" in (res.detail or "") and res.on_page_s == 1.0
    assert tr.nav_log and tr.nav_log[-1]["url"] == "https://example.com/"


def test_plugin_visit_that_loads_an_error_page_is_not_a_hit():
    ctl, stop = _ctl(), threading.Event()

    def _run():
        while not stop.is_set():
            visit = ctl.extension_next()["visit"]
            if visit is not None:
                ctl.extension_report({"id": visit["id"], "ok": True, "loaded_ms": 300,
                                      "final_url": visit["url"], "status": 404, "bytes": 50})
            time.sleep(0.02)
    threading.Thread(target=_run, daemon=True).start()
    tr = PluginTransport(ctl, fallback=_StubFallback(), rng=random.Random(0))
    res = tr.hit(None, Target(url="https://example.com/nope", dwell=1.0))
    stop.set()
    assert not res.ok and res.status == 404


def test_plugin_not_connected_falls_back_to_the_browser():
    ctl = _ctl()                                    # no plugin ever polls: never connected
    fb = _StubFallback()
    tr = PluginTransport(ctl, fallback=fb, rng=random.Random(0))
    res = tr.hit(None, Target(url="https://example.com", dwell=1.0))
    assert res.status == 201 and fb.calls == ["https://example.com"]


def test_plugin_visit_unanswered_falls_back_to_the_browser():
    ctl, stop = _ctl(), threading.Event()
    _fake_plugin(ctl, stop, answer=False)           # polls (so connected) but never reports
    fb = _StubFallback()
    tr = PluginTransport(ctl, fallback=fb, rng=random.Random(0), pickup_slack_s=0.2)
    res = tr.hit(None, Target(url="https://example.com", dwell=0.5))
    stop.set()
    assert res.status == 201 and fb.calls == ["https://example.com"]


def test_non_page_targets_and_chats_use_the_fallback():
    ctl = _ctl()
    fb = _StubFallback()
    tr = PluginTransport(ctl, fallback=fb, rng=random.Random(0))
    assert tr.hit(None, Target(url="https://example.com/f.zip", kind="download")).status == 201
    assert tr.hit(None, Target(url="https://duck.ai", role="chat", script=["hello"])).status == 201
    assert fb.calls == ["https://example.com/f.zip", "https://duck.ai"]


def test_browser_engine_plugin_is_a_valid_setting():
    TransportConfig(browser_engine="plugin").validate("clearnet")
    try:
        TransportConfig(browser_engine="banana").validate("clearnet")
    except ConfigError:
        pass
    else:
        raise AssertionError("expected ConfigError")


def test_clearnet_transport_is_the_plugin_when_the_engine_is_plugin(monkeypatch):
    ctl = _ctl()
    ctl.profile.transports["clearnet"].browser_engine = "plugin"
    fb = _StubFallback()
    monkeypatch.setattr(Controller, "_browser_transport_inner", lambda self, stop: fb)
    tr = ctl._clearnet_transport(threading.Event())
    assert isinstance(tr, PluginTransport) and tr.fallback is fb


def test_lane_base_counts_the_plugin_as_a_browser():
    from legalprivacy.config import EngineConfig
    p = Profile(name="test")
    p.engines = {"search": EngineConfig(budget_per_day=10), "crawl": EngineConfig(budget_per_day=6)}
    p.transports = {"clearnet": TransportConfig(enabled=True), "tor": TransportConfig(enabled=False)}
    runner = Runner(profile=p, lanes=build_lanes(p, WORDS), wordlist=WORDS,
                    clock=lambda: 0.0, local_hour_fn=lambda: 12.0,
                    sleep_fn=lambda s: None, probe_fn=lambda *a: HitResult(200, ""), max_iterations=10)
    clearnet = next(l for l in runner.lanes if l.name == "clearnet")
    clearnet.transport = PluginTransport(_ctl(), fallback=_StubFallback(), rng=random.Random(0))
    base = runner._lane_base()
    assert base["clearnet"] == p.traffic.browser          # the browser weight only, not browser + plain
    clearnet.transport = _StubFallback()                  # a non-browser transport: the plain share joins it
    assert runner._lane_base()["clearnet"] == p.traffic.browser + p.traffic.plain

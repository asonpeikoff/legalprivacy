"""The Tor exit check is opt-in: nothing sends clearnet traffic through Tor by default.

"Test Tor" used to ask check.torproject.org through a Tor exit every time, and a 10-minute watch did the
same for as long as Tor was up, then showed "sites see Tor exit …". An exit relay sees that request's
destination, and the noise never uses a Tor exit at all — it only visits .onion sites. So Test Tor is
onion-only by default, the watch and the leak checks only run the exit test when opted in, and "Show Tor
exit IP" is the one explicit way to ask for it once.
"""
import os
import tempfile
import time
from types import SimpleNamespace

from legalprivacy import gui_logic as L
from legalprivacy import leakcheck
from legalprivacy.controller import Controller
from legalprivacy.keepalive import KeepAlive


def _ctl():
    return Controller(os.path.join(tempfile.mkdtemp(), "config.yaml"))


class _Resp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data or {}

    def json(self):
        return self._data


def _fake_tor(c, monkeypatch, calls):
    """Tor is ready; requests.get records its URLs and answers both endpoints."""
    tm = SimpleNamespace(ready=True, socks_addr="127.0.0.1:9050")

    def fake_get(url, **kw):
        calls.append(url)
        if "check.torproject.org" in url:
            return _Resp(200, {"IsTor": True, "IP": "5.6.7.8"})
        return _Resp(200)

    import requests
    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(c, "tor_manager", lambda: tm)
    return tm


def _wait_done(c, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not (getattr(c, "tor_test", None) or {}).get("running"):
            return c.tor_test
        time.sleep(0.02)
    raise AssertionError("tor_selftest did not finish")


def test_test_tor_is_onion_only_by_default_and_a_page_that_loads_ends_the_tor_alarm(monkeypatch):
    c = _ctl()
    assert c.app.get("tor_exit_check") is False
    calls = []
    _fake_tor(c, monkeypatch, calls)
    c._keepalive._tor_alarm_since = 1.0          # an alarm is on
    c.tor_selftest()
    res = _wait_done(c)
    assert not any("check.torproject.org" in u for u in calls), calls
    assert any(".onion" in u for u in calls)
    assert "exit" not in res and res["onion"]["ok"]
    assert res["summary"] == "Tor works: onion sites load through Tor."
    assert c._keepalive._tor_alarm_since is None   # an onion page loaded through Tor: Tor is usable, the alarm ends


def test_test_tor_includes_the_exit_check_when_opted_in(monkeypatch):
    c = _ctl()
    c.update_app({"tor_exit_check": True})
    calls = []
    _fake_tor(c, monkeypatch, calls)
    c.tor_selftest()
    res = _wait_done(c)
    assert res["exit"] == {"ok": True, "ip": "5.6.7.8", "ms": res["exit"]["ms"]}
    assert any("check.torproject.org" in u for u in calls)
    assert res["summary"] == "Tor works: traffic leaves through the Tor network and onion sites load."


def test_show_tor_exit_ip_is_one_explicit_request_and_nothing_else(monkeypatch):
    c = _ctl()
    calls = []
    _fake_tor(c, monkeypatch, calls)
    res = c.tor_exit_check()
    assert res["ok"] and res["ip"] == "5.6.7.8"
    assert calls == ["https://check.torproject.org/api/ip"]
    assert c.app.get("tor_exit_check") is False     # the button does not switch the check on
    assert (c.tor_test or {}).get("exit", {}).get("ip") == "5.6.7.8"


def test_the_ten_minute_ip_watch_never_runs_unless_opted_in(monkeypatch):
    ctl = SimpleNamespace(app={}, tor=SimpleNamespace(ready=True, socks_addr="127.0.0.1:9050"),
                          log=SimpleNamespace(info=lambda *a: None, warn=lambda *a: None), runner=None)
    ka = KeepAlive(ctl)
    ka._ip_next = 0.0
    called = []
    monkeypatch.setattr(ka, "_ip_check", lambda tm: called.append(tm))
    ka._ip_watch(time.time())
    assert called == [] and not ka._ip_busy
    ctl.app = {"tor_exit_check": True}
    ka._ip_watch(time.time())
    assert ka._ip_busy
    time.sleep(0.05)
    assert called


def test_run_checks_does_not_ask_for_the_exit_unless_opted_in(monkeypatch):
    def fake_ctl(app):
        return SimpleNamespace(
            running=True, app=app,
            profile=SimpleNamespace(dns=SimpleNamespace(mode="system"),
                                    identity=SimpleNamespace(ua_mode="mix", ua_pin="")),
            runner=None,
            dns_report=lambda: {"resolvers": [], "system_egress": None, "system_real": None, "public": None},
            _tor_cfg=lambda: SimpleNamespace(enabled=True, dns_port=0),
            tor_manager=lambda: SimpleNamespace(ready=True, state="ready", bootstrap_pct=100),
            browser_info=lambda: {}, av=SimpleNamespace(proof_fact=lambda: None))
    monkeypatch.setattr(leakcheck, "_exit_test", lambda tm: (_ for _ in ()).throw(AssertionError("exit test ran")))
    f = leakcheck.gather(fake_ctl({}))
    assert "exit" not in f and f.get("exit_off") is True
    cs = {c["id"]: c for c in leakcheck.build_checks(f)}
    assert cs["exit"]["status"] == "unknown" and "Show Tor exit IP" in cs["exit"]["hint"]
    monkeypatch.setattr(leakcheck, "_exit_test", lambda tm: {"direct_ip": "1.2.3.4", "tor_ip": "5.6.7.8", "is_tor": True})
    f = leakcheck.gather(fake_ctl({"tor_exit_check": True}))
    assert f["exit"]["is_tor"] is True


def test_the_test_result_says_the_exit_was_not_checked():
    t = L.tor_test_text({"summary": "Tor works: onion sites load through Tor.", "onion": {"ok": True, "ms": 90}})
    assert "not checked — off by default" in t and "only visits .onion sites" in t
    t = L.tor_test_text({"summary": "Tor works", "exit": {"ok": True, "ip": "1.2.3.4", "ms": 90},
                         "onion": {"ok": False, "error": "timeout"}})
    assert "exit 1.2.3.4" in t and "✗ timeout" in t


def test_the_automatic_tor_check_varies_its_page_looks_like_tor_browser_and_tries_a_second_site(monkeypatch):
    """No fixed page (a pattern of its own) and no python-requests user agent: a random plain-http built-in onion,
    Tor Browser's headers, its own login; a site that is down gets one other try before Tor is called down."""
    from legalprivacy.transports import TOR_BROWSER_HEADERS
    c = _ctl()
    calls, firsts = [], set()
    tm = SimpleNamespace(ready=True, socks_addr="127.0.0.1:9050")

    def fake_get(url, **kw):
        calls.append((url, kw))
        return _Resp(500 if len(calls) % 2 else 200)      # the first site is down, the second answers

    import requests
    monkeypatch.setattr(requests, "get", fake_get)
    c.tor = tm
    for _ in range(6):
        calls.clear()
        assert c.tor_probe() is True
        assert len(calls) == 2 and calls[0][0] != calls[1][0]
        firsts.add(calls[0][0])
        for url, kw in calls:
            assert url.startswith("http://") and ".onion" in url
            assert kw["headers"]["User-Agent"] == TOR_BROWSER_HEADERS["User-Agent"]
            assert "socks5h://probe:" not in kw["proxies"]["http"]
    assert len(firsts) > 1                                    # not the same page every time

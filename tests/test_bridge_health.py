"""Dead bridges are found, dropped and replaced. The log lines replayed here are the ones from Ason's Tor log of Dec 11:
a webtunnel bridge (cute.wf) whose certificate expired on Nov 13 kept being handed to Tor, while Tor itself worked."""
import json
import ssl

import pytest

from legalprivacy import bridgehealth as BH
from legalprivacy.bridgehealth import BridgeHealth, check_bridge, check_bridges
from legalprivacy.events import EventLog
from tests.test_tor_resilience import OBFS_DE, SNOW, _tm, bundle  # noqa: F401  (fixture)

FP = "D694118BFB" + "0" * 30
DEAD = f"webtunnel [2001:db8:7b3e::1]:443 {FP} url=https://cute.wf/s3cr3tpath ver=0.0.1"
GOOD = f"webtunnel [2001:db8:7b3e::2]:443 {'E' * 40} url=https://good.example/p ver=0.0.1"
LYRE = '"/home/ason/.local/share/legalPrivacy/tor/bundle/tor/pluggable_transports/lyrebird"'
ASON_LOG = [
    "Dec 11 00:19:29.000 [notice] Circuit build expiry ... open_channel=3 other_channel=0 late_firsthop=0 completed=31",
    "Dec 11 00:20:33.000 [notice] New control connection opened from 127.0.0.1.",
    f"Dec 11 00:20:34.000 [notice] Managed proxy {LYRE}: dialing webtunnel https://cute.wf/s3cr3tpath",
    f"Dec 11 00:20:35.000 [err] Managed proxy {LYRE}: tls: failed to verify certificate: x509: certificate has expired "
    "or is not yet valid: current time 2026-12-11T06:20:35Z is after 2026-11-13T14:43:07Z",
    "Dec 11 00:20:35.000 [warn] Proxy Client: unable to connect OR connection (handshaking (proxy)) with "
    f"[2001:db8:7b3e::1]:443 ID=<none> RSA_ID={FP} (\"general SOCKS server failure\")",
]


class Clock:
    def __init__(self, t=1_765_430_000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_ason_log_marks_the_expired_webtunnel_bridge_dead_and_keeps_the_others(tmp_path):
    clk = Clock()
    h = BridgeHealth(tmp_path / "h.json", clock=clk)
    hits = [x for x in (h.feed(ln, [DEAD, GOOD]) for ln in ASON_LOG) if x]
    assert [x[2] for x in hits] == [True, False]                             # found once; Tor's next line is a repeat
    line, rec, new = hits[0]
    assert new and line == DEAD and "expired on 2026-11-13" in rec["reason"] and "cute.wf" in rec["bridge"]
    assert h.alive([DEAD, GOOD]) == [GOOD]
    assert BridgeHealth(tmp_path / "h.json", clock=clk).is_dead(DEAD)        # remembered across restarts
    clk.t += BH.CERT_DEAD_FOR + 1
    assert not h.is_dead(DEAD)                                               # tried again a week later


def test_the_certificate_failure_is_tied_to_the_bridge_by_its_fingerprint_when_no_host_was_named(tmp_path):
    h2 = BridgeHealth(None, clock=Clock())
    lines = [ASON_LOG[3].replace("cute.wf", "x"), ASON_LOG[4]]
    hits = [x for x in (h2.feed(ln, [DEAD, GOOD]) for ln in lines) if x]
    assert hits and hits[0][0] == DEAD


def test_a_bridge_tor_cannot_reach_three_times_is_left_out_for_a_day(tmp_path):
    clk = Clock()
    h = BridgeHealth(None, clock=clk)
    warn = ASON_LOG[4]
    assert h.feed(warn, [DEAD]) is None
    clk.t += 60
    assert h.feed(warn, [DEAD]) is None
    clk.t += 60
    line, rec, _new = h.feed(warn, [DEAD])
    assert line == DEAD and "could not reach" in rec["reason"]
    clk.t += BH.UNREACHABLE_DEAD_FOR + 1
    assert h.alive([DEAD]) == [DEAD]


def test_tor_manager_drops_the_dead_bridge_logs_once_and_never_puts_it_in_the_torrc(bundle, tmp_path):  # noqa: F811
    tm = _tm(bundle, bridges=[DEAD, GOOD], bridge_mode="custom", exclude_nodes=[])
    tm.state = "ready"
    lines = [ln + "\n" for ln in ASON_LOG] + [ln + "\n" for ln in ASON_LOG[2:]] * 5

    class P:
        stdout = iter(lines)

        def wait(self):
            return 0
    tm._proc = None
    tm._pump_output(P())
    msgs = [e["message"] for e in tm.log.since(0) if e["level"] in ("warn", "error")]
    told = [m for m in msgs if "stopped working" in m]
    assert len(told) == 1 and "cute.wf" in told[0] and "expired on 2026-11-13" in told[0]
    assert not any("certificate has expired" in m for m in msgs)              # no red repeat for every retry
    assert tm.usable_bridges() == [GOOD]
    torrc = tm._write_torrc(tmp_path / "data").read_text()
    assert "cute.wf" not in torrc and "good.example" in torrc
    snap = tm.snapshot()
    assert snap["bridges_dead"] and "cute.wf" in snap["bridges_dead"][0]["bridge"]


def test_when_every_saved_bridge_dies_fresh_ones_are_asked_for_and_tor_moves_on(bundle):  # noqa: F811
    tm = _tm(bundle, bridges=[DEAD], bridge_mode="custom", exclude_nodes=[])
    tm.state, tm.started_at, tm.mode = "bootstrapping", 5.0, "managed"
    asked, recovered = [], []
    tm.on_bridges_dead = asked.append
    tm._recover = lambda why, started=None: recovered.append(why)
    for ln in ASON_LOG:
        tm._bridge_line_seen(ln)
    assert asked and recovered and "custom" not in tm.ladder()


class _Sock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_webtunnel_is_tested_with_a_real_certificate_check():
    class Ctx:
        def __init__(self, exc=None):
            self.exc = exc

        def wrap_socket(self, sock, server_hostname=None):
            if self.exc:
                raise self.exc
            return _Sock()
    expired = ssl.SSLCertVerificationError("certificate verify failed: certificate has expired")
    expired.verify_message = "certificate has expired"
    assert check_bridge(DEAD, connect=lambda *a, **k: _Sock(), ssl_context=Ctx(expired)) == (False, "its certificate has expired")
    assert check_bridge(GOOD, connect=lambda *a, **k: _Sock(), ssl_context=Ctx())[0] is True


def test_obfs4_needs_to_answer_and_brokered_ones_are_left_to_tor():
    def refused(*a, **k):
        raise ConnectionRefusedError("refused")
    assert check_bridge(OBFS_DE, connect=refused)[0] is False
    assert check_bridge(OBFS_DE, connect=lambda *a, **k: _Sock())[0] is True
    assert check_bridge(SNOW, connect=refused)[0] is None


def test_fetched_bridges_are_tested_dated_and_only_working_ones_saved(bundle, monkeypatch, tmp_path):  # noqa: F811
    from legalprivacy import controller as C
    from legalprivacy import tormanager as T
    monkeypatch.setattr(T, "fetch_bridges_for_country", lambda cc="": {
        "country": "us", "source": "defaults",
        "sets": [{"type": "webtunnel", "lines": [DEAD, GOOD]}, {"type": "obfs4", "lines": [OBFS_DE]}]})
    monkeypatch.setattr(BH, "check_bridge", lambda ln, **k: (False, "its certificate has expired") if ln == DEAD
                        else (True, "ok"))
    saved = {}

    class Ctl:
        log = EventLog()
        sidecar = None
        get_bridges = C.Controller.get_bridges

        def tor_manager(self):
            return self.tm

        def apply_config(self, patch):
            saved.update(patch["transports"]["tor"])
    ctl = Ctl()
    ctl.tm = _tm(bundle, exclude_nodes=[])
    res = ctl.get_bridges()
    assert res["ok"] and res["failed"] == 1 and saved["bridges"] == [GOOD, OBFS_DE]
    msgs = " ".join(e["message"] for e in ctl.log.since(0))
    assert "cute.wf" in msgs and "not saved" in msgs and "bridges.torproject.org" in msgs
    h = ctl.tm.health
    assert h.from_service([GOOD, OBFS_DE]) and "bridges.torproject.org" in h.source_label()


def test_stale_and_dead_saved_bridges_are_refetched_but_a_working_tor_is_never_torn_down(bundle, monkeypatch):  # noqa: F811
    from legalprivacy import controller as C
    tm = _tm(bundle, bridges=[GOOD], bridge_mode="custom", exclude_nodes=[])
    tm.mode, tm.state = "managed", "ready"
    tm.health.set_source("bridges.torproject.org", "us", [GOOD])
    tm.health.meta["fetched_at"] -= BH.REFRESH_AFTER + 10
    calls = []

    class Ctl:
        log = EventLog()
        tor = tm
        BRIDGE_CHECK_EVERY = C.Controller.BRIDGE_CHECK_EVERY
        refresh_bridges_if_stale = C.Controller.refresh_bridges_if_stale

        def get_bridges(self, country="", keep=None, why=""):
            calls.append((country, keep, why))
            return {"ok": True}
    ctl = Ctl()
    assert ctl.refresh_bridges_if_stale(now=1e10) is None and not calls        # old, but carrying Tor right now
    tm.state = "bootstrapping"
    ctl.refresh_bridges_if_stale(now=1e10)
    assert calls and calls[0][1] == [] and "days old" in calls[0][2]           # service bridges are replaced
    ctl.refresh_bridges_if_stale(now=1e10 + 60)
    assert len(calls) == 1                                                      # never more than once an hour


def test_bridges_you_typed_are_kept_when_fresh_ones_are_added(bundle):  # noqa: F811
    from legalprivacy import controller as C
    tm = _tm(bundle, bridges=[DEAD], bridge_mode="custom", exclude_nodes=[])
    tm.mode = "managed"
    tm.health.mark(DEAD, "its certificate expired on 2026-11-13", BH.CERT_DEAD_FOR)
    calls = []

    class Ctl:
        log = EventLog()
        tor = tm
        BRIDGE_CHECK_EVERY = 3600
        refresh_bridges_if_stale = C.Controller.refresh_bridges_if_stale

        def get_bridges(self, country="", keep=None, why=""):
            calls.append(keep)
            return {"ok": True}
    Ctl().refresh_bridges_if_stale(now=1e10)
    assert calls == [[DEAD]]


def test_health_file_is_plain_json(tmp_path):
    h = BridgeHealth(tmp_path / "h.json", clock=Clock())
    h.mark(DEAD, "why", 10)
    d = json.loads((tmp_path / "h.json").read_text())
    assert FP in d["dead"] and d["dead"][FP]["reason"] == "why"


@pytest.mark.parametrize("line,expect", [(DEAD, "webtunnel bridge at cute.wf"), (OBFS_DE, "obfs4 bridge 212.83.43.95:443")])
def test_bridges_are_named_plainly(line, expect):
    assert BH.describe(line) == expect


def test_several_bridges_are_tested_side_by_side():
    out = check_bridges([DEAD, GOOD], tester=lambda ln: (ln == GOOD, "x"))
    assert [ok for _ln, ok, _w in out] == [False, True]


def test_each_failed_try_at_a_bridge_is_kept_out_of_the_warnings(bundle):  # noqa: F811
    """'Proxy Client: unable to connect … general SOCKS server failure' is one try at one bridge; Tor tries the others.
    Those lines stay at the Details (debug) level; only a bridge that keeps failing gets one plain warning."""
    other = f"obfs4 212.83.43.95:443 {'C' * 40} cert=abc iat-mode=0"
    tm = _tm(bundle, bridges=[DEAD, other], bridge_mode="custom", exclude_nodes=[])
    tm.state = "ready"
    unknown = ("Dec 11 01:00:00.000 [warn] Proxy Client: unable to connect OR connection (handshaking (proxy)) with "
               f"198.51.100.7:443 ID=<none> RSA_ID={'A' * 40} (\"general SOCKS server failure\")")
    for ln in [unknown] * 20 + [ASON_LOG[4]] * 3:
        tm._bridge_line_seen(ln)
    warns = [e["message"] for e in tm.log.since(0, "warn")]
    assert not any("Proxy Client" in m for m in warns)
    assert sum("stopped working" in m for m in warns) == 1
    assert sum("Proxy Client" in e["message"] for e in tm.log.since(0, "debug")) == 23

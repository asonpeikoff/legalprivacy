"""Send a test visit: the answer (what was visited, worked or not, and why not) shows on the same screen (offline)."""
import time

from legalprivacy import gui_logic as L
from legalprivacy.controller import Controller, failure_reason
from legalprivacy.transports import HitResult

from .test_scheduler import make_profile, make_runner


def _ctl(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    return Controller(str(tmp_path / "config.yaml"))


class FakeRunner:
    def __init__(self, fill=None, sent=True, boom=None, *args, **kwargs):
        self.fill, self.sent, self.boom = fill, sent, boom

    def run_once(self, wait=True, report=None):
        if self.boom:
            raise self.boom
        if self.fill and report is not None:
            report.update(self.fill)
        return self.sent

    def close(self):
        pass


def _wait(c):
    t = c.test_state()
    end = time.time() + 5
    while t["state"] == "running" and time.time() < end:
        time.sleep(0.02)
        t = c.test_state()
    return t


def _run(c, runner, monkeypatch):
    """The test visit runs in its own throwaway runner (built by test_once), never on the live noise
    runner: `live` stands in for the running noise, and must not be touched at all."""
    live = FakeRunner(sent=False)
    live.calls = 0

    def _counting_run_once(*args, **kwargs):
        live.calls += 1
        return FakeRunner.run_once(live, *args, **kwargs)

    live.run_once = _counting_run_once
    with monkeypatch.context() as m:
        m.setattr(Controller, "running", property(lambda self: True))
        m.setattr("legalprivacy.controller.Runner", lambda *args, **kwargs: runner)
        c.runner = live
        first = c.test_once()
        assert first["state"] in ("running", "done")
        out = _wait(c)
    c.runner = None
    assert live.calls == 0, "a test visit used the live noise runner's transports"
    return out


def test_a_visit_that_worked_says_where_it_went(tmp_path, monkeypatch):
    c = _ctl(tmp_path, monkeypatch)
    t = _run(c, FakeRunner({"ok": True, "url": "https://example.org/a", "lane": "clearnet", "engine": "crawl",
                            "status": 200, "latency_ms": 321.0, "seq": 7}), monkeypatch)
    assert t["state"] == "done" and t["ok"] and t["url"] == "https://example.org/a" and "seq" not in t
    tone, text = L.test_visit_text(t)
    assert tone == "ok" and "worked: https://example.org/a (Web (browser), crawl, 321 ms)" in text
    assert any("Test visit: https://example.org/a → worked" in e["message"] for e in c.log.since(0))


def test_a_visit_that_failed_says_why(tmp_path, monkeypatch):
    c = _ctl(tmp_path, monkeypatch)
    t = _run(c, FakeRunner({"ok": False, "url": "https://blocked.example/", "lane": "clearnet", "engine": "search",
                            "status": 403, "error": None}), monkeypatch)
    assert not t["ok"] and "refused the visit (HTTP 403" in t["why"]
    tone, text = L.test_visit_text(t)
    assert tone == "bad" and text.startswith("✗ Test visit failed: https://blocked.example/. Why: the site refused")
    t = _run(c, FakeRunner({"ok": False, "url": "http://x.onion/", "lane": "tor", "engine": "onion",
                            "status": None, "error": "site offline (common for .onion sites; skipped for a while)"}), monkeypatch)
    assert t["why"].startswith("site offline")


def test_nothing_sent_and_a_crash_are_both_explained(tmp_path, monkeypatch):
    c = _ctl(tmp_path, monkeypatch)
    t = _run(c, FakeRunner(sent=False), monkeypatch)
    assert not t["ok"] and t["why"].startswith("nothing was sent: every kind of noise")
    t = _run(c, FakeRunner(boom=RuntimeError("the browser would not start")), monkeypatch)
    assert not t["ok"] and t["why"] == "nothing was sent: the browser would not start"
    assert c.test_state()["id"] == 2


def test_the_scheduler_hands_back_the_record_of_the_visit_it_made():
    r = make_runner(make_profile(), lambda lane, ident, target: HitResult(404, ""))
    rep: dict = {}
    assert r.run_once(wait=False, report=rep)
    assert rep["ok"] is False and rep["status"] == 404 and rep["url"] and rep["lane"]
    assert failure_reason(rep) in ("the page was not found (HTTP 404)",) or rep.get("error")


def test_failure_reasons_are_plain_words():
    assert failure_reason({"status": 429}).startswith("the site said too many visits")
    assert failure_reason({"status": 503}) == "the site had a problem of its own (HTTP 503)"
    assert failure_reason({"status": None}) == "no answer from the site"
    assert failure_reason({"status": None, "error": "timed out"}) == "timed out"
    assert L.test_visit_text({"state": "running"}) == ("info", "Sending a test visit…")
    assert L.test_visit_text({}) == ("off", "")
    assert "a name lookup of example.com" in L.test_visit_text({"state": "done", "ok": True, "engine": "dns",
                                                                "url": "example.com"})[1]

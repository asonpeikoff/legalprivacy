"""Browser plugin API: the desktop queues visits, the plugin polls for the next one and reports back (offline)."""
import http.client
import json
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("LEGALPRIVACY_HOME", tempfile.mkdtemp(prefix="legalprivacy-test-"))

from legalprivacy.controller import Controller  # noqa: E402
from legalprivacy.webui import UIServer  # noqa: E402


def _serve():
    c = Controller(os.path.join(tempfile.mkdtemp(), "config.yaml"))
    srv = UIServer(c, port=0)
    threading.Thread(target=srv.httpd.serve_forever, daemon=True).start()
    return c, srv


def _req(srv, method, path, body=None, token=True):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    h = {"X-Token": srv.token} if token else {}
    raw = json.dumps(body).encode() if body is not None else None
    conn.request(method, path, body=raw, headers=h)
    r = conn.getresponse()
    data = json.loads(r.read() or b"{}")
    conn.close()
    return r.status, data


def test_plugin_round_trip_enqueue_next_report_state():
    c, srv = _serve()
    try:
        status, out = _req(srv, "GET", "/api/extension/next")
        assert (status, out) == (200, {"visit": None})                     # empty queue: nothing to do
        status, out = _req(srv, "POST", "/api/extension/enqueue",
                           {"url": "https://example.com", "dwell_s": 5, "actions": ["scroll"]})
        assert status == 200 and out["ok"] and out["queued"] == 1
        status, out = _req(srv, "GET", "/api/extension/next")
        assert status == 200
        visit = out["visit"]
        assert visit["url"] == "https://example.com" and visit["dwell_s"] == 5
        assert _req(srv, "GET", "/api/extension/next")[1] == {"visit": None}   # a visit is handed out once
        status, out = _req(srv, "POST", "/api/extension/report",
                           {"id": visit["id"], "ok": True, "loaded_ms": 1234,
                            "final_url": "https://example.com/"})
        assert status == 200 and out["ok"]
        status, out = _req(srv, "GET", "/api/extension/state")
        assert out["queued"] == 0 and out["reports"][0]["id"] == visit["id"] and out["reports"][0]["ok"]
        assert c.log.since(0, "info")                                          # the report is in the app log
    finally:
        srv.httpd.shutdown()


def test_plugin_routes_need_the_token_and_valid_visits():
    _, srv = _serve()
    try:
        assert _req(srv, "GET", "/api/extension/next", token=False)[0] == 401
        assert _req(srv, "POST", "/api/extension/report",
                    {"id": "x", "ok": True}, token=False)[0] == 401
        assert _req(srv, "POST", "/api/extension/enqueue",
                    {"url": "not a url"})[0] == 400                          # only full http(s) addresses
        assert _req(srv, "POST", "/api/extension/enqueue",
                    {"url": "https://example.com", "dwell_s": "soon"})[0] == 400
        assert _req(srv, "POST", "/api/extension/report", {"ok": True})[0] == 400   # a report needs the visit id
        status, out = _req(srv, "POST", "/api/extension/enqueue",
                           {"url": "https://example.com", "dwell_s": 99999})
        assert status == 200 and out["queued"] == 1
        _, out = _req(srv, "GET", "/api/extension/next")
        assert out["visit"]["dwell_s"] == 600.0                              # dwell is capped at ten minutes
    finally:
        srv.httpd.shutdown()

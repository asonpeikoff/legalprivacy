"""A browser driver belongs to the thread that started it: another thread using it does not just fail,
it breaks the driver for its own thread too, so every later visit says "browser unavailable" until the
next start. (Playwright's sync API ties its driver to its thread.)"""
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from legalprivacy.browser import BrowserTransport, browser_support  # noqa: E402
from legalprivacy.transports import Target  # noqa: E402

from .test_scheduler import make_profile, make_runner  # noqa: E402

PAGE = b"<html><body>" + b"<p style='height:300px'>para</p>" * 10 + b"</body></html>"


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)


class Ident:
    id = 1
    accept_language = "en-US,en;q=0.9"


def _server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_a_browser_used_from_another_thread_fails_cleanly_and_keeps_working_for_its_owner():
    ok, _ = browser_support()
    if not ok:
        print("    (skipped: no browser)")
        return
    srv, base = _server()
    import random
    tr = BrowserTransport(scale=lambda: 0.08, rng=random.Random(7))
    results = {}
    first_done = threading.Event()
    go_again = threading.Event()

    def owner():
        # One living thread owns the browser, the way a lane thread does: it starts the driver, then uses it
        # again after another thread has tried it, and closes it when it is done (only it can).
        results["first"] = tr.hit(Ident(), Target(url=base + "/page"))
        first_done.set()
        go_again.wait(120)
        results["owner-again"] = tr.hit(Ident(), Target(url=base + "/page"))
        tr.close()

    def stranger():
        results["other-thread"] = tr.hit(Ident(), Target(url=base + "/page"))

    try:
        owner_thread = threading.Thread(target=owner, name="owner")
        owner_thread.start()
        assert first_done.wait(120)
        assert results["first"].ok, results["first"].error
        t = threading.Thread(target=stranger, name="stranger")
        t.start()
        t.join(120)
        assert not results["other-thread"].ok
        assert "another thread" in (results["other-thread"].error or "")
        go_again.set()
        owner_thread.join(120)
        assert results["owner-again"].ok, results["owner-again"].error
    finally:
        go_again.set()
        owner_thread.join(30)
        srv.shutdown()


def test_a_lane_closes_its_own_transport_when_it_stops():
    closed_on = {}
    r = make_runner(make_profile(), lambda lane, ident, target: None)
    lane = r.lanes[0]
    transport = lane.transport

    def close():
        closed_on["thread"] = threading.current_thread().name

    transport.close = close
    r.stop_event = threading.Event()
    r.stop_event.set()
    th = threading.Thread(target=r._lane_loop, args=(lane,), name="lane-test")
    th.start()
    th.join(10)
    assert closed_on.get("thread") == "lane-test", "the lane's transport was not closed by its own thread"

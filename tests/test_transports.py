"""Plain and Tor transports: a visit loads the page's own subresources, like a browser (offline, seeded)."""

import http.server
import random
import threading

from legalprivacy.identity import make_identity
from legalprivacy.transports import ClearnetTransport, Target, fetch_subresources, subresource_urls

WORDS = ["weather", "news", "books", "travel", "history", "recipes"]

PAGE = """<html><head><link rel="stylesheet" href="/style.css"><script src="/app.js"></script></head><body>
<img src="/img/cat.png"><img src="https://other.example/track.png"><img src="data:image/png;base64,AAA">
<a href="/docs.html">docs</a></body></html>"""

BROKEN_PAGE = """<html><body><img src="/missing.png"><img src="/img/cat.png"></body></html>"""


def _site():
    seen: list[str] = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            seen.append(self.path)

        def do_GET(self):
            if self.path == "/":
                body = PAGE.encode()
            elif self.path == "/broken":
                body = BROKEN_PAGE.encode()
            elif self.path == "/plain":
                body = b"just text"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            elif self.path == "/missing.png":
                self.send_error(404)
                return
            else:
                body = b"x"
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def _identity():
    return make_identity(random.Random(42), 3, WORDS)


def _transport(**kw):
    return ClearnetTransport(rng=random.Random(1), sleep_fn=lambda s: None, **kw)


def test_a_plain_visit_fetches_the_pages_own_subresources_but_nothing_off_site():
    srv, seen = _site()
    try:
        res = _transport().hit(_identity(), Target(url=f"http://127.0.0.1:{srv.server_port}/", timeout=5.0))
    finally:
        srv.shutdown()
    assert res.status == 200
    assert seen[0] == "/"                                        # the page itself, first
    assert set(seen[1:]) == {"/style.css", "/app.js", "/img/cat.png"}
    assert "/docs.html" not in seen                             # a link is not a subresource: following it is a new visit


def test_subresources_can_be_switched_off():
    srv, seen = _site()
    try:
        res = _transport(subresources=False).hit(_identity(), Target(url=f"http://127.0.0.1:{srv.server_port}/", timeout=5.0))
    finally:
        srv.shutdown()
    assert res.status == 200 and seen == ["/"]


def test_a_missing_subresource_does_not_change_the_visit():
    srv, seen = _site()
    try:
        res = _transport().hit(_identity(), Target(url=f"http://127.0.0.1:{srv.server_port}/broken", timeout=5.0))
    finally:
        srv.shutdown()
    assert res.status == 200 and set(seen) == {"/broken", "/missing.png", "/img/cat.png"}


def test_a_plain_text_page_loads_no_subresources():
    srv, seen = _site()
    try:
        res = _transport().hit(_identity(), Target(url=f"http://127.0.0.1:{srv.server_port}/plain", timeout=5.0))
    finally:
        srv.shutdown()
    assert res.status == 200 and seen == ["/plain"]


def test_subresource_urls_finds_images_styles_and_scripts_same_site_only():
    urls = subresource_urls(PAGE, "http://site.example/a/", 6, random.Random(1))
    assert set(urls) == {"http://site.example/style.css", "http://site.example/app.js",
                         "http://site.example/img/cat.png"}
    assert not any("other.example" in u or u.startswith("data:") for u in urls)


def test_fetch_subresources_keeps_going_after_a_failure():
    tried: list[str] = []

    def fetch(u):
        tried.append(u)
        if u.endswith("bad.png"):
            raise ConnectionError("gone")

    fetch_subresources(fetch, ["http://x/bad.png", "http://x/good.png"], random.Random(1), lambda s: None)
    assert set(tried) == {"http://x/bad.png", "http://x/good.png"}      # parallel: order is not promised


def test_an_onion_visit_fetches_its_own_subresources(monkeypatch):
    from legalprivacy.transports import TorTransport

    calls: list[str] = []

    class Resp:
        def __init__(self, status, text, ctype="text/html"):
            self.status_code = status
            self.text = text
            self.headers = {"Content-Type": ctype}
            self.is_redirect = False

    def fake_get(url, **kw):
        calls.append(url)
        if url.endswith(".onion/"):
            return Resp(200, PAGE)
        return Resp(200, "x", "image/png")

    monkeypatch.setattr("requests.get", fake_get)
    tr = TorTransport(socks="127.0.0.1:9050", rng=random.Random(1), sleep_fn=lambda s: None)
    res = tr.hit(_identity(), Target(url="http://exampleabcdef.onion/", timeout=5.0))
    assert res.status == 200
    assert calls[0] == "http://exampleabcdef.onion/"
    assert {u.split(".onion")[1] for u in calls[1:]} == {"/style.css", "/app.js", "/img/cat.png"}
    assert not any("other.example" in u for u in calls)

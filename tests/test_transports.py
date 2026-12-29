"""Plain and Tor transports: a visit loads the page's own subresources, like a browser (offline, seeded)."""

import asyncio
import http.server
import random
import threading

from legalprivacy.identity import make_identity
from legalprivacy.transports import (ClearnetTransport, CurlCffiTransport, Target,
                                     fetch_subresources, fetch_subresources_async, subresource_urls)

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


def _curl_transport(**kw):
    return CurlCffiTransport(rng=random.Random(1), sleep_fn=lambda s: None, **kw)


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


def test_a_curl_visit_fetches_the_pages_own_subresources_but_nothing_off_site():
    srv, seen = _site()
    try:
        res = _curl_transport().hit(_identity(), Target(url=f"http://127.0.0.1:{srv.server_port}/", timeout=5.0))
    finally:
        srv.shutdown()
    assert res.status == 200
    assert seen[0] == "/"                                        # the page itself, first
    assert set(seen[1:]) == {"/style.css", "/app.js", "/img/cat.png"}
    assert "/docs.html" not in seen                             # a link is not a subresource: following it is a new visit


def test_a_curl_visit_keeps_going_after_a_broken_subresource():
    srv, seen = _site()
    try:
        res = _curl_transport().hit(_identity(), Target(url=f"http://127.0.0.1:{srv.server_port}/broken", timeout=5.0))
    finally:
        srv.shutdown()
    assert res.status == 200 and set(seen) == {"/broken", "/missing.png", "/img/cat.png"}


def test_a_curl_visit_falls_back_to_the_sync_visit_inside_a_running_loop(monkeypatch):
    def unexpected_async(*args):
        raise AssertionError("Do not create a coroutine inside a running loop")

    monkeypatch.setattr(CurlCffiTransport, "_hit_async", unexpected_async)
    srv, seen = _site()

    async def _run():
        return _curl_transport().hit(_identity(), Target(url=f"http://127.0.0.1:{srv.server_port}/", timeout=5.0))

    try:
        res = asyncio.run(_run())
    finally:
        srv.shutdown()
    assert res.status == 200 and "/img/cat.png" in seen


def test_a_plain_text_page_loads_no_subresources():
    srv, seen = _site()
    try:
        res = _transport().hit(_identity(), Target(url=f"http://127.0.0.1:{srv.server_port}/plain", timeout=5.0))
    finally:
        srv.shutdown()
    assert res.status == 200 and seen == ["/plain"]


def test_subresource_urls_finds_images_styles_and_scripts_same_site_only():
    urls = subresource_urls(PAGE, "http://site.example/a/", 6, random.Random(1))
    assert set(urls) == {("http://site.example/style.css", "style"),
                         ("http://site.example/app.js", "script"),
                         ("http://site.example/img/cat.png", "image")}
    assert not any("other.example" in u or u.startswith("data:") for u, _k in urls)


def test_fetch_subresources_keeps_going_after_a_failure():
    tried: list[str] = []

    def fetch(u, kind):
        tried.append(u)
        if u.endswith("bad.png"):
            raise ConnectionError("gone")

    fetch_subresources(fetch, [("http://x/bad.png", "image"), ("http://x/good.png", "image")],
                       random.Random(1), lambda s: None)
    assert set(tried) == {"http://x/bad.png", "http://x/good.png"}      # parallel: order is not promised


def test_fetch_subresources_async_fetches_everything_and_ignores_failures():
    tried: list[str] = []

    async def fetch(u, kind):
        tried.append(u)
        if u.endswith("bad.png"):
            raise ConnectionError("gone")

    asyncio.run(fetch_subresources_async(fetch, [("http://x/bad.png", "image"), ("http://x/good.png", "image")],
                                        random.Random(1), stagger_max=0))
    assert set(tried) == {"http://x/bad.png", "http://x/good.png"}      # parallel: order is not promised


def _headers_site():
    """A local site that records every request's headers, by path."""
    hits: list[tuple[str, dict]] = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            hits.append((self.path, {k: v for k, v in self.headers.items()}))

        def do_GET(self):
            if self.path == "/":
                body = PAGE.encode()
            elif self.path == "/style.css":
                body = b"body {}"
                self.send_response(200)
                self.send_header("Content-Type", "text/css")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            elif self.path == "/app.js":
                body = b""
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.send_header("Content-Length", "0")
                self.end_headers()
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
    return srv, hits


def test_a_plain_visit_sends_browser_like_subresource_headers():
    srv, hits = _headers_site()
    try:
        page = f"http://127.0.0.1:{srv.server_port}/"
        res = _transport().hit(_identity(), Target(url=page, timeout=5.0))
    finally:
        srv.shutdown()
    assert res.status == 200
    by_path = {p: h for p, h in hits}
    main = by_path["/"]
    assert main["Sec-Fetch-Dest"] == "document" and main["Sec-Fetch-Mode"] == "navigate"
    style = by_path["/style.css"]
    assert style["Accept"] == "text/css,*/*;q=0.1"
    assert style["Sec-Fetch-Dest"] == "style" and style["Sec-Fetch-Mode"] == "no-cors"
    assert style["Sec-Fetch-Site"] == "same-origin" and style["Referer"] == page
    assert "Sec-Fetch-User" not in style and "Upgrade-Insecure-Requests" not in style
    script = by_path["/app.js"]
    assert script["Accept"] == "*/*" and script["Sec-Fetch-Dest"] == "script"
    assert script["Referer"] == page
    img = by_path["/img/cat.png"]
    assert img["Accept"].startswith("image/") and img["Sec-Fetch-Dest"] == "image"
    assert img["Referer"] == page


def test_subresource_headers_use_the_file_type_not_the_navigation():
    from legalprivacy.identity import make_identity, subresource_headers
    page = "http://site.example/a/"
    chrome = make_identity(random.Random(1), 1, WORDS, entry={
        "persona": "own",
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36",
        "chromium": True, "mobile": False, "platform": "Windows"})
    h = subresource_headers(chrome, "http://site.example/img/cat.png", page, "image")
    assert h["Accept"].startswith("image/") and h["Sec-Fetch-Dest"] == "image"
    assert h["Sec-Fetch-Mode"] == "no-cors" and h["Sec-Fetch-Site"] == "same-origin"
    assert h["Referer"] == page and "Sec-CH-UA" in h
    assert "Sec-Fetch-User" not in h and "Upgrade-Insecure-Requests" not in h
    assert subresource_headers(chrome, "http://site.example/style.css", page, "style")["Accept"] == \
        "text/css,*/*;q=0.1"
    firefox = make_identity(random.Random(1), 2, WORDS, entry={
        "persona": "own",
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:161.0) Gecko/20100101 Firefox/161.0",
        "chromium": False, "mobile": False, "platform": "Windows"})
    hf = subresource_headers(firefox, "http://site.example/app.js", page, "script")
    assert hf["Accept"] == "*/*" and hf["Sec-Fetch-Dest"] == "script"
    assert "Sec-CH-UA" not in hf and hf["Referer"] == page


def test_an_onion_visit_fetches_its_own_subresources(monkeypatch):
    from legalprivacy.transports import TorTransport

    calls: list[tuple[str, dict]] = []

    class Resp:
        def __init__(self, status, text, ctype="text/html"):
            self.status_code = status
            self.text = text
            self.headers = {"Content-Type": ctype}
            self.is_redirect = False

    def fake_get(url, **kw):
        calls.append((url, kw.get("headers", {})))
        if url.endswith(".onion/"):
            return Resp(200, PAGE)
        return Resp(200, "x", "image/png")

    monkeypatch.setattr("requests.get", fake_get)
    tr = TorTransport(socks="127.0.0.1:9050", rng=random.Random(1), sleep_fn=lambda s: None)
    res = tr.hit(_identity(), Target(url="http://exampleabcdef.onion/", timeout=5.0))
    assert res.status == 200
    assert calls[0][0] == "http://exampleabcdef.onion/"
    assert {u.split(".onion")[1] for u, _h in calls[1:]} == {"/style.css", "/app.js", "/img/cat.png"}
    assert not any("other.example" in u for u, _h in calls)
    subs = {u.split(".onion")[1]: h for u, h in calls[1:]}
    assert subs["/style.css"]["Sec-Fetch-Dest"] == "style"
    assert subs["/style.css"]["Accept"] == "text/css,*/*;q=0.1"
    assert subs["/app.js"]["Sec-Fetch-Dest"] == "script"
    assert subs["/img/cat.png"]["Sec-Fetch-Dest"] == "image"
    assert subs["/img/cat.png"]["Referer"] == "http://exampleabcdef.onion/"
    assert "Upgrade-Insecure-Requests" not in subs["/style.css"]

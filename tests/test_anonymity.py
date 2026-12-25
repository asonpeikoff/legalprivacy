"""Ways the noise could give itself or its user away, each found by looking at what really left (Dec 2026)."""
import http.client
import json
import os
import random
import threading

import pytest

from legalprivacy import files as F
from legalprivacy import realfirefox as RF
from legalprivacy.identity import make_identity
from legalprivacy.transports import proxy_map
from legalprivacy.useragents import entry_from_ua

FX = "Mozilla/5.0 (X11; Linux x86_64; rv:150.0) Gecko/20100101 Firefox/150.0"


def test_a_proxy_is_really_given_to_your_firefox_and_it_never_goes_around_it():
    p = RF.proxy_prefs("http://10.0.0.5:8080")
    assert (p["network.proxy.type"], p["network.proxy.ssl"], p["network.proxy.ssl_port"], p["network.proxy.http"]) == (1, "10.0.0.5", 8080, "10.0.0.5")
    s = RF.proxy_prefs("socks5://10.0.0.5:1080")
    assert (s["network.proxy.socks"], s["network.proxy.socks_port"], s["network.proxy.socks_remote_dns"]) == ("10.0.0.5", 1080, True)
    for x in (p, s):
        assert x["network.proxy.failover_direct"] is False and x["media.peerconnection.ice.proxy_only"] is True
    assert RF.proxy_prefs(None) == {}
    for bad in ("http://name:pass@10.0.0.5:8080", "http://10.0.0.5", "ftp://10.0.0.5:21"):      # the app's own browser instead
        with pytest.raises(RuntimeError):
            RF.proxy_prefs(bad)


def test_names_are_looked_up_by_the_proxy_not_by_your_dns():
    assert proxy_map("socks5://1.2.3.4:1080") == {"http": "socks5h://1.2.3.4:1080", "https": "socks5h://1.2.3.4:1080"}
    assert proxy_map("SOCKS4://1.2.3.4:1080")["https"] == "socks4a://1.2.3.4:1080"
    assert proxy_map("http://1.2.3.4:80")["https"] == "http://1.2.3.4:80" and proxy_map("") is None


def test_file_transfers_never_name_this_app():
    me = make_identity(random.Random(1), 1, ["a"], entry=entry_from_ua(FX))
    assert F.file_headers(me)["User-Agent"] == FX
    assert "Firefox/" in F.file_headers()["User-Agent"]
    src = open(F.__file__, encoding="utf-8").read()
    assert "USER_AGENT" not in src


def test_your_own_browser_speaks_your_language(monkeypatch):
    import locale
    own = dict(entry_from_ua(FX), own=True)
    for name, want in (("en_US", "en-US,en;q=0.9"), ("de_DE", "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7"), (None, "en-US,en;q=0.9")):
        monkeypatch.setattr(locale, "getlocale", lambda *a, n=name: (n, "UTF-8"))
        monkeypatch.setenv("LANG", "C")
        assert {make_identity(random.Random(i), i, ["a"], entry=own).accept_language for i in range(20)} == {want}
    others = {make_identity(random.Random(i), i, ["a"], entry=entry_from_ua(FX)).accept_language for i in range(60)}
    assert len(others) > 2


def test_profile_copies_of_a_killed_run_are_deleted_and_a_running_ones_are_not(tmp_path, monkeypatch):
    monkeypatch.setattr(RF.tempfile, "gettempdir", lambda: str(tmp_path))
    dead, alive = tmp_path / "lp-firefox-999999999-x", tmp_path / f"lp-firefox-{os.getpid()}-y"
    old, recent = tmp_path / "lp-firefox-abc", tmp_path / "lp-firefox-def"
    for d in (dead, alive, old, recent):
        d.mkdir()
        (d / "places.sqlite").write_text("bookmarks")
    os.utime(old, (1, 1))
    RF.clear_old_copies()
    assert not dead.exists() and not old.exists() and alive.exists() and recent.exists()


def test_the_noise_firefox_never_gets_legalprivacys_own_extension(tmp_path):
    src = tmp_path / "p"
    (src / "extensions").mkdir(parents=True)
    for n in ("legalprivacy@peikoff.net.xpi", "uBlock0@raymondhill.net.xpi"):
        (src / "extensions" / n).write_bytes(b"x")
    RF.copy_profile(src, tmp_path / "c")
    assert [p.name for p in (tmp_path / "c" / "extensions").iterdir()] == ["uBlock0@raymondhill.net.xpi"]


def test_the_paired_extension_is_let_in_and_nobody_else(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    from legalprivacy.controller import Controller
    from legalprivacy.webui import UIServer
    srv = UIServer(Controller(str(tmp_path / "config.yaml")), 0)
    threading.Thread(target=srv.httpd.serve_forever, daemon=True).start()

    def post(path, origin, token=srv.token):
        c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
        c.request("POST", path, body=json.dumps({"searching": False}),
                  headers={"X-Token": token, "Content-Type": "application/json", "Origin": origin})
        return c.getresponse().status
    try:
        for ext in ("chrome-extension://abcdefghijklmnop", "moz-extension://11111111-2222"):
            assert post("/api/extension/hello", ext) == 200                 # was 403: pairing never worked in a real browser
            assert post("/api/extension/hello", ext, "wrong") == 401
            assert post("/api/config", ext) == 403                          # never the settings
        assert post("/api/extension/hello", "https://evil.example") == 403
    finally:
        srv.httpd.shutdown()


def test_webrtc_does_not_leave_chromium_around_the_proxy(tmp_path, monkeypatch):
    """A real Chromium with a proxy asks a STUN server for its address: no packet may arrive outside the proxy."""
    pytest.importorskip("playwright.sync_api")
    import http.server
    import socket

    from legalprivacy import browser as B
    from legalprivacy.transports import Target
    exe = B.find_browser()
    if not exe:
        pytest.skip("no Chromium here")
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))

    class Page(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("content-type", "text/html")
            self.end_headers()
            self.wfile.write(b"<p>hello</p>")
    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))                 # sends nothing: only asks which address this computer would use
        here = probe.getsockname()[0]
    except OSError:
        pytest.skip("no network address here")
    finally:
        probe.close()
    stun = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    stun.bind(("0.0.0.0", 0))
    stun.settimeout(0.2)
    js = """([ip, port]) => new Promise(async done => {
        const p = new RTCPeerConnection({iceServers: [{urls: `stun:${ip}:${port}`}]});
        p.createDataChannel('x'); await p.setLocalDescription(await p.createOffer()); setTimeout(done, 1500); })"""
    me = make_identity(random.Random(1), 1, ["a"], entry=entry_from_ua(
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"))

    def escaped(proxy, url):
        bt = B.BrowserTransport(proxy=proxy, headless=True, executable=exe, scale=lambda: 0.02)
        try:
            assert bt.hit(me, Target(url, "html")).ok
            bt._sessions[1]["page"].evaluate(js, [here, stun.getsockname()[1]])
        finally:
            bt.close()
        n = 0
        try:
            while True:
                stun.recvfrom(500)
                n += 1
        except TimeoutError:
            return n
    try:
        if not escaped(None, f"http://127.0.0.1:{web.server_port}/"):
            pytest.skip("WebRTC sends nothing here even without a proxy")
        assert escaped(f"http://127.0.0.1:{web.server_port}", "http://some.example/") == 0
    finally:
        web.shutdown()
        stun.close()

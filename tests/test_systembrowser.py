"""Chromium through its own ChromeDriver, for a copy installed from a distribution, where Playwright can't be used."""
import http.server
import random
import sys
import threading
import types

import pytest

from legalprivacy import browser as B
from legalprivacy import controller as C
from legalprivacy import systembrowser as SB
from legalprivacy.transports import Target


class FakeChrome:
    blocks = True
    def __init__(self, ua, driven=False):
        self.ua, self.driven, self.cdp, self.quits = ua, driven, [], 0

    def execute_script(self, js, *a):
        return self.ua if "userAgent" in js else self.driven if "webdriver" in js else 0

    def execute_cdp_cmd(self, cmd, args):
        self.cdp.append((cmd, args))

    def get(self, url):
        self.page_source = "ERR_BLOCKED_BY_CLIENT" if self.blocks else ""

    def quit(self):
        self.quits += 1


def _transport(made, driven=False, **kw):
    t = SB.SystemBrowserTransport("/usr/bin/chromium", **kw)

    def make(ua):
        made.append(FakeChrome(ua or "Mozilla/5.0 (X11; Linux x86_64) HeadlessChrome/150.0.0.0 Safari/537.36", driven))
        return made[-1]
    t._factory = make
    return t


def test_a_hidden_browser_never_says_headless_and_leaves_no_profile_behind():
    made = []
    t = _transport(made, deny_hosts={"bad.example"})
    t._ensure()
    copy = t._copy
    assert len(made) == 2 and made[0].quits == 1 and "Headless" not in t.user_agent and "Chrome/150" in t.user_agent
    assert copy.exists()
    t.close()
    assert not copy.exists() and made[1].quits == 1


def test_a_browser_that_says_it_is_driven_is_not_used():
    made = []
    t = _transport(made, driven=True)
    res = t.hit(None, Target(url="https://example.org/"))
    assert not res.ok and "automated" in res.error and made[-1].quits == 1 and t._copy is None


def test_a_block_list_that_does_not_work_is_said(monkeypatch):
    monkeypatch.setattr(FakeChrome, "blocks", False)
    said = []
    t = _transport([], deny_hosts={"bad.example"}, on_event=lambda lvl, msg: said.append((lvl, msg)))
    t._ensure()
    t.close()
    assert t._by_name and any(lvl == "warn" and "malware hosts" in msg for lvl, msg in said)


def test_a_packaged_copy_leaves_installing_and_updating_to_the_system(monkeypatch, tmp_path):
    from legalprivacy import autoinstall, tormanager
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    c = C.Controller()
    assert c.update_state()["enabled"] and c.tor_manager().auto_install
    monkeypatch.setenv("LEGALPRIVACY_PACKAGED", "1")
    c = C.Controller()
    assert not c.update_state()["enabled"] and not c.tor_manager().auto_install and not autoinstall.enabled()
    monkeypatch.setattr(tormanager, "find_tor_binary", lambda: None)
    with pytest.raises(RuntimeError, match="package manager"):
        c.tor_manager()._launch_managed()


def test_a_proxy_is_never_gone_around(tmp_path):
    t = SB.SystemBrowserTransport("/usr/bin/chromium", proxy="socks5://127.0.0.1:9")
    t._copy, t.deny_hosts = tmp_path, {"bad.example"}
    args = t._arguments(None)
    assert "--proxy-server=socks5://127.0.0.1:9" in args and set(B.NO_WEBRTC_AROUND_PROXY) <= set(args)
    t._by_name = True
    assert any("MAP *.bad.example ~NOTFOUND" in a for a in t._arguments(None))
    t.deny_hosts = {f"host{i}.example" for i in range(20_000)}
    assert max(map(len, t._arguments(None))) < 128 * 1024
    assert '"bad.example"' in (tmp_path / "lp-blocker" / "rules.json").read_text()


def _fake_playwright(monkeypatch, cli):
    drv = types.ModuleType("playwright._impl._driver")
    drv.compute_driver_executable = lambda: (sys.executable, str(cli))
    for name, mod in (("playwright", types.ModuleType("playwright")), ("playwright._impl", types.ModuleType("playwright._impl")),
                      ("playwright._impl._driver", drv)):
        monkeypatch.setitem(sys.modules, name, mod)


def test_playwright_without_its_driver_counts_as_not_there(monkeypatch, tmp_path):
    cli = tmp_path / "cli.js"
    _fake_playwright(monkeypatch, cli)
    assert "driver is missing" in B.playwright_problem() and not B.browser_support()[0]
    cli.write_text("")
    assert B.playwright_problem() == ""


def test_your_user_agent_is_read_without_playwright(monkeypatch):
    from legalprivacy import useragents
    made = []
    t = _transport(made)
    monkeypatch.setattr(B, "playwright_problem", lambda: "no Playwright here")
    monkeypatch.setattr(SB, "usable", lambda: True)
    monkeypatch.setattr(SB, "support", lambda: (True, "/usr/bin/chromium"))
    monkeypatch.setattr(SB, "SystemBrowserTransport", lambda exe: t)
    assert "Chrome/150" in useragents.detect_own_ua()["ua"] and made[-1].quits == 1


def test_the_app_uses_it_when_playwright_cannot_be(monkeypatch, tmp_path):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    monkeypatch.setattr(B, "playwright_problem", lambda: "no Playwright here")
    monkeypatch.setattr(SB, "usable", lambda: True)
    monkeypatch.setattr(SB, "support", lambda: (True, "/usr/bin/chromium"))
    c = C.Controller()
    cfg = c.profile.transports["clearnet"]
    cfg.browser, cfg.browser_engine = "auto", "mix"
    t = c._own_browsers_transport(threading.Event())
    assert isinstance(t, SB.SystemBrowserTransport) and c.browser_info()["active"]
    cfg.browser = "off"
    assert c._clearnet_transport(threading.Event()) is None


@pytest.mark.skipif(not SB.usable(), reason="no Chromium with a ChromeDriver here")
@pytest.mark.parametrize("by_name", [False, True])           # Chromium's way of blocking, and Google Chrome's
def test_a_real_visit(monkeypatch, by_name):
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    seen = []

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("User-Agent", "")))
            js = self.path == "/w.js"
            body = f"<iframe src='http://a.bad.localhost:{srv.server_port}/bad-frame'></iframe>".encode() + b"<title>t</title><script>new Worker('w.js')</script>" + b"<p>words to read</p>" * 200
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript" if js else "text/html")
            self.end_headers()
            self.wfile.write(b"fetch('/from-worker')" if js else body)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    said = []
    t = SB.SystemBrowserTransport(SB.support()[1], scale=lambda: 0.05, rng=random.Random(1),
                                  deny_hosts={"bad.localhost"}, on_event=lambda lvl, msg: said.append(msg))
    t._by_name = by_name
    try:
        res = t.hit(None, Target(url=f"http://127.0.0.1:{srv.server_port}/page", dwell=2.0))
        assert res.ok and res.status == 200 and "words to read" in res.html and "scrolls" in res.detail, res.error
        assert {"/page", "/from-worker"} <= {p for p, _ in seen} and not any("Headless" in ua for _, ua in seen), seen
        assert t._driver.execute_script("return navigator.webdriver") is False
        blocked = f"http://bad.localhost:{srv.server_port}/bad-page"
        assert "malware" in t.hit(None, Target(url=blocked, dwell=1.0)).error
        try:
            t._driver.get(blocked)                                        # a redirect or script there: refused by the browser
        except Exception as exc:
            assert "ERR_NAME_NOT_RESOLVED" in str(exc)
        assert not any("bad" in p for p, _ in seen) and not any("malware hosts" in m for m in said), (seen, said)
    finally:
        t.close()
        srv.shutdown()

"""Local web dashboard (stdlib only). Binds to 127.0.0.1, token-protected."""
from __future__ import annotations

import re
import json
import os
import secrets
import sys
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .config import ConfigError
from .controller import Controller
from .paths import getenv
from .paths import resource_root

_INDEX = None


def _index_html() -> bytes:
    global _INDEX
    if _INDEX is None:
        for cand in (Path(__file__).parent / "web" / "index.html",
                     resource_root() / "legalprivacy" / "web" / "index.html"):
            if cand.exists():
                _INDEX = cand.read_bytes()
                js = cand.parent / "netmap.js"          # inlined: a <script src> can't carry the token
                if js.exists():
                    _INDEX = _INDEX.replace(b"<!--NETMAP-->", b"<script>" + js.read_bytes() + b"</script>")
                break
        else:
            _INDEX = b"<h1>legalPrivacy UI files missing</h1>"
    return _INDEX


def _public_error(exc: Exception) -> str:
    """What the browser may be told about a failure: our own deliberate messages, never raw internals
    (file paths, library text). The details go to the Logs tab instead."""
    if isinstance(exc, (RuntimeError, ConfigError)):
        return str(exc)[:300]
    return f"Unexpected {type(exc).__name__}; the details are in the Logs tab."


def _qint(q: dict, key: str, default: str) -> int:
    try:
        return int((q.get(key) or [default])[0])
    except ValueError:
        raise ConfigError(f"'{key}' must be a whole number") from None


def _qfloat(q: dict, key: str, default: str) -> float:
    try:
        return float((q.get(key) or [default])[0])
    except ValueError:
        raise ConfigError(f"'{key}' must be a number") from None


def _load_token() -> str:
    """Per-install dashboard token, kept between launches so a bookmarked link keeps working."""
    from .paths import app_dir
    p = app_dir() / "ui_token"
    try:
        tok = p.read_text(encoding="utf-8").strip()
        if len(tok) >= 20:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(18)
    try:
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)     # private from the first byte
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(tok)
        p.chmod(0o600)                       # a pre-existing file keeps its old mode with O_CREAT
    except OSError:
        pass
    return tok


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        """A browser tab closing mid-response is normal, not an error worth a traceback on the console."""
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class UIServer:
    def __init__(self, ctl: Controller, port: int = 8765):
        self.ctl = ctl
        self.token = _load_token()
        self.httpd = self._bind(port)
        self.port = self.httpd.server_address[1]
        self.httpd.RequestHandlerClass = self._make_handler()
        self.quit_event = threading.Event()

    @staticmethod
    def _bind(port: int) -> ThreadingHTTPServer:
        for p in (port, 0):
            try:
                # LEGALPRIVACY_BIND=0.0.0.0 is only for running inside a container, whose port is then
                # published to 127.0.0.1 on the host (see docs/DOCKER.md). Default: this computer only.
                srv = _Server((getenv("BIND", "127.0.0.1"), p), BaseHTTPRequestHandler)
                return srv
            except OSError:
                continue
        raise OSError("cannot open a local port for the dashboard")

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?t={self.token}"

    def serve_forever(self) -> None:
        t = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="webui")
        t.start()
        self.quit_event.wait()
        self.httpd.shutdown()

    def open_browser(self) -> bool:
        try:
            return webbrowser.open(self.url)
        except Exception:
            return False

    # ── request handling ───────────────────────────────────────────────────
    def _make_handler(self):
        srv = self

        class H(BaseHTTPRequestHandler):
            server_version = "legalPrivacy"
            timeout = 120                    # a stalled or half-open client must not hold a thread forever

            def log_message(self, *a):       # silence default stderr logging
                pass

            # -- security
            def _host_ok(self) -> bool:
                host = (self.headers.get("Host") or "").lower()
                return host in (f"127.0.0.1:{srv.port}", f"localhost:{srv.port}")

            def _auth(self, query: dict) -> bool:
                tok = self.headers.get("X-Token") or (query.get("t") or [""])[0]
                return secrets.compare_digest(tok.encode("utf-8", "replace"), srv.token.encode("utf-8"))

            def _send(self, code: int, body: bytes, ctype: str = "application/json",
                      extra: dict | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _fail(self, exc: Exception) -> None:
                srv.ctl.log.error("ui", f"{self.command} {self.path.split('?')[0]} failed: {type(exc).__name__}: {exc}")
                self._json({"error": _public_error(exc)}, 500)

            def _json(self, obj, code: int = 200) -> None:
                self._send(code, json.dumps(obj).encode())

            # -- routes
            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(u.query)
                if not self._host_ok():
                    return self._json({"error": "bad host"}, 403)
                if u.path == "/":
                    if not self._auth(q):
                        # The token is per-install and kept between launches, so a rejected link is a
                        # stale one (reinstall, settings reset, or an old copy still running): say where
                        # the current link is instead of just refusing.
                        return self._send(403, b"<h3>This link is not the current one.</h3>"
                                          b"<p>The dashboard link changes when the app is reinstalled or its "
                                          b"settings are reset. The current link is on "
                                          b"<code>systemctl status legalprivacy</code>, or run "
                                          b"<code>./start-legalprivacy.sh --url</code>.</p>", "text/html")
                    return self._send(200, _index_html(), "text/html; charset=utf-8",
                                      {"Content-Security-Policy":
                                       "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                       "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; "
                                       "form-action 'none'"})
                if not self._auth(q):
                    return self._json({"error": "unauthorized"}, 401)
                if re.fullmatch(r"/logo/egg/[a-z0-9-]+\.(webp|mp4)", u.path):       # the Easter egg logos
                    f = Path(__file__).parent / "web" / "logos" / u.path[len("/logo/"):]
                    if f.is_file():
                        return self._send(200, f.read_bytes(), "video/mp4" if f.suffix == ".mp4" else "image/webp")
                    return self._json({"error": "not found"}, 404)
                ctl = srv.ctl
                try:
                    if u.path == "/api/test":
                        return self._json(ctl.test_state())
                    if u.path == "/api/update":
                        return self._json(ctl.update_state())
                    if u.path == "/api/torbrowser":
                        return self._json(ctl.torbrowser_state())
                    if u.path == "/api/defaults":
                        return self._json(ctl.defaults_info())
                    if u.path == "/api/map/info":
                        return self._json(ctl.map_info((q.get("ip") or [""])[0], (q.get("name") or [""])[0],
                                                       (q.get("kind") or [""])[0]))
                    if u.path == "/api/loadtest":
                        return self._json(ctl.loadtest_state())
                    if u.path == "/api/scrape":
                        return self._json(ctl.scrape_state())
                    if u.path == "/api/proxies":
                        return self._json(ctl.proxy_state())
                    if u.path == "/api/accounts":
                        return self._json(ctl.accounts.status())
                    if u.path == "/api/activity":
                        return self._json(ctl.activity_state())
                    if u.path == "/api/av":
                        return self._json(ctl.av_state())
                    if u.path == "/api/har":
                        return self._json(ctl.har_state())
                    if u.path == "/api/observe":
                        return self._json(ctl.observe_state())
                    if u.path == "/api/health":
                        status = ctl.health_status()
                        return self._json({"legalprivacy": status}, 503 if status == "degraded" else 200)
                    if u.path == "/api/state":
                        return self._json(ctl.state())
                    if u.path == "/api/traffic":
                        return self._json(ctl.traffic_state())
                    if u.path in ("/api/traffic.csv", "/api/traffic.json"):
                        fmt = u.path.rsplit(".", 1)[1]
                        ctype = "text/csv; charset=utf-8" if fmt == "csv" else "application/json"
                        return self._send(200, ctl.traffic_export(fmt).encode(), ctype,
                                          {"Content-Disposition": f"attachment; filename=legalprivacy-history.{fmt}"})
                    if u.path == "/api/history":
                        return self._json(ctl.history_series(_qfloat(q, "hours", "24")))
                    if u.path == "/api/hits":
                        return self._json({"hits": ctl.hits(_qint(q, "after", "0"))})
                    if u.path == "/api/logs":
                        after = _qint(q, "after", "0")
                        level = (q.get("level") or ["debug"])[0]
                        return self._json({"events": ctl.log.since(after, level)})
                    if u.path == "/api/logs.txt":
                        import time
                        lines = [f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(e['ts']))} "
                                 f"{e['level'].upper():5s} [{e['source']}] {e['message']}"
                                 for e in ctl.log.since(0, "debug", limit=5000)]
                        return self._send(200, "\n".join(lines).encode(), "text/plain; charset=utf-8")
                    if u.path == "/api/leakcheck":
                        return self._json(ctl.leak_runner().state())
                    if u.path == "/api/relay":
                        return self._json(ctl.relay_state())
                    if u.path == "/api/remote":
                        return self._json(ctl.remote_state())
                    if u.path == "/api/tor/dns/addresses":
                        return self._json(ctl.tor_dns_addresses())
                    if u.path == "/api/tools/resolvers":
                        return self._json(ctl.resolvers_check())
                    if u.path == "/api/mylist":
                        return self._json(ctl.mylist_state())
                    if u.path == "/api/useragents":
                        return self._json(ctl.ua_state())
                    if u.path == "/api/tools/speed":
                        return self._json(ctl.speed_status())
                    if u.path in ("/api/hits.json", "/api/hits.csv"):
                        rows = ctl.hits(0)
                        if u.path.endswith(".json"):
                            return self._send(200, json.dumps(rows, indent=1).encode(), "application/json",
                                              {"Content-Disposition": "attachment; filename=legalprivacy-activity.json"})
                        import csv
                        import io
                        buf = io.StringIO()
                        cols = ["seq", "ts", "lane", "engine", "url", "status", "ok", "latency_ms", "note", "role", "detail", "error"]
                        w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
                        w.writeheader()
                        w.writerows(rows)
                        return self._send(200, buf.getvalue().encode(), "text/csv; charset=utf-8",
                                          {"Content-Disposition": "attachment; filename=legalprivacy-activity.csv"})
                    if u.path == "/api/tools/estimate":
                        return self._json(ctl.estimate())
                    if u.path == "/api/tools/selftest":
                        return self._json(ctl.selftest(_qfloat(q, "days", "14"), demo=(q.get("demo") or ["0"])[0] == "1"))
                    if u.path == "/api/ml":
                        return self._json(ctl.ml_state())
                    if u.path == "/api/ml/predict":
                        g = lambda k, d: (q.get(k) or [d])[0]                     # noqa: E731
                        return self._json(ctl.ml_predict(g("site", ""), _qint(q, "hour", "12"), _qint(q, "weekday", "2")))
                    if u.path == "/api/tools/mac":
                        return self._json(ctl.mac_status())
                    if u.path == "/api/tools/privacy":
                        return self._json({"checks": ctl.privacy_check()})
                    if u.path == "/api/browser/trace":
                        return self._json(ctl.browser_trace())
                    if u.path == "/api/extension/next":
                        return self._json(ctl.extension_next())
                    if u.path == "/api/extension/state":
                        return self._json(ctl.extension_state())
                    if u.path == "/api/interests":
                        return self._json(ctl.interests_state())
                    if u.path == "/metrics":
                        if not ctl.profile.extras.metrics:
                            return self._json({"error": "metrics are off (Settings → Extras)"}, 404)
                        st = ctl.state()
                        lines = ["# legalPrivacy metrics", f"legalprivacy_running {int(bool(st['running']))}",
                                 f"legalprivacy_bytes_today {st.get('bytes_today', 0)}"]
                        for ln in st["lanes"]:
                            lines += [f'legalprivacy_hits_total{{lane="{ln["name"]}"}} {ln["hits"]}',
                                      f'legalprivacy_failures_total{{lane="{ln["name"]}"}} {ln["failures"]}']
                        return self._send(200, ("\n".join(lines) + "\n").encode(), "text/plain; version=0.0.4")
                    if u.path == "/api/doctor":
                        return self._json({"checks": ctl.doctor()})
                except ConfigError as exc:
                    return self._json({"error": str(exc)}, 400)
                except Exception as exc:
                    return self._fail(exc)
                self._json({"error": "not found"}, 404)

            def do_POST(self):
                u = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(u.query)
                if not self._host_ok() or not self._auth(q):
                    return self._json({"error": "unauthorized"}, 401)
                origin = self.headers.get("Origin")
                ours = (f"http://127.0.0.1:{srv.port}", f"http://localhost:{srv.port}")
                # The paired browser extension has an origin of its own (no website can claim one), and the token was checked
                # above. It gets its own addresses only, never the settings.
                ext = u.path.startswith("/api/extension/") and (origin or "").startswith(("chrome-extension://", "moz-extension://"))
                if origin and origin not in ours and not ext:
                    return self._json({"error": "bad origin"}, 403)
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if n < 0:
                        raise ValueError("negative length")
                    if u.path == "/api/har/import":      # a browser recording can be large (limit 50 MB)
                        if n > 52 * 1024 * 1024:
                            return self._json({"error": "That file is larger than 50 MB. Record a shorter session and try again."}, 413)
                    elif n > 1_000_000:
                        return self._json({"error": "request too large"}, 413)
                    body = json.loads(self.rfile.read(n) or b"{}")
                    if not isinstance(body, dict):
                        raise ValueError("body must be an object")
                except (ValueError, json.JSONDecodeError):
                    return self._json({"error": "invalid JSON"}, 400)
                ctl, path = srv.ctl, u.path
                try:
                    if path == "/api/start":
                        ctl.start()
                    elif path == "/api/extension/enqueue":
                        return self._json(ctl.extension_enqueue(body))
                    elif path == "/api/extension/report":
                        return self._json(ctl.extension_report(body))
                    elif path == "/api/extension/hello":
                        return self._json(ctl.extension_hello(body))
                    elif path == "/api/stop":              # a 3-second break: only quitting ends the noise
                        return self._json(ctl.user_stop())
                    elif path == "/api/apply":
                        ctl.reapply()
                    elif path == "/api/leakcheck/run":
                        ctl.leak_runner().run()
                    elif path in ("/api/accounts/signin", "/api/accounts/forget", "/api/accounts/resume"):
                        return self._json(ctl.accounts_action(path.rsplit("/", 1)[1], str(body.get("provider", ""))))
                    elif path.startswith("/api/av/"):
                        return self._json(ctl.av_action(path.rsplit("/", 1)[1], body))
                    elif path == "/api/har/import":
                        return self._json(ctl.har_import(body))
                    elif path == "/api/har/forget":
                        return self._json(ctl.har_forget(str(body.get("what", "all"))))
                    elif path == "/api/panic":
                        return self._json(ctl.panic(str(body.get("level", "soft"))))
                    elif path == "/api/pause":
                        return self._json(ctl.user_pause(bool(body.get("paused", True))))
                    elif path == "/api/test":
                        return self._json(ctl.test_once(str(body.get("lane", "clearnet"))))
                    elif path == "/api/dns/check":
                        ctl.check_dns()
                    elif path == "/api/screen":
                        return self._json(ctl.learn_screen(body))
                    elif path == "/api/feeds/refresh":
                        if body.get("only"):
                            return self._json(ctl.refresh_feed(str(body["only"])))
                        ctl.refresh_feeds()
                    elif path == "/api/tor/getbridges":
                        return self._json(ctl.get_bridges(str(body.get("country", ""))))
                    elif path == "/api/tor/selftest":
                        ctl.tor_selftest(site=str(body.get("site") or "") or None)
                    elif path == "/api/tor/exit":
                        return self._json(ctl.tor_exit_check())
                    elif path == "/api/tor/dns/test":
                        return self._json(ctl.tor_dns_test())
                    elif path == "/api/relay/preview":
                        return self._json(ctl.relay_preview(body))
                    elif path == "/api/relay/start":
                        return self._json(ctl.relay_start(body))
                    elif path == "/api/relay/stop":
                        return self._json(ctl.relay_stop())
                    elif path.startswith("/api/remote/") and path[12:] in (
                            "add", "test", "trust", "forget_key", "configure", "start", "stop", "remove"):
                        return self._json(getattr(ctl, "remote_" + path[12:])(body))
                    elif path.startswith("/api/tor/"):
                        return self._json(ctl.tor_action(path.rsplit("/", 1)[1]))
                    elif path == "/api/household":
                        return self._json(ctl.household_action(body))
                    elif path == "/api/config":
                        return self._json(ctl.apply_config(body))
                    elif path == "/api/maxtraffic":
                        on = body.get("on")
                        return self._json(ctl.set_max_traffic(None if on is None else bool(on)))
                    elif path == "/api/nudge":
                        return self._json(ctl.nudge_mix(str(body.get("what", "")), int(body.get("direction", 0))))
                    elif path == "/api/torbrowser/open":
                        return self._json(ctl.torbrowser_open())
                    elif path == "/api/update/check":
                        return self._json(ctl.update_check())
                    elif path == "/api/update/install":
                        return self._json(ctl.update_install())
                    elif path == "/api/torbrowser/check":
                        return self._json(ctl.torbrowser_check())
                    elif path == "/api/defaults/recommended":
                        return self._json(ctl.reset_to_recommended())
                    elif path == "/api/defaults/save":
                        return self._json(ctl.save_my_defaults())
                    elif path == "/api/defaults/mine":
                        return self._json(ctl.apply_my_defaults())
                    elif path == "/api/app":
                        ctl.update_app(body)
                    elif path == "/api/wizard":
                        return self._json(ctl.wizard(body))
                    elif path == "/api/upgrade":
                        return self._json(ctl.resolve_upgrade(body.get("keep") is not False))
                    elif path == "/api/mylist":
                        return self._json(ctl.mylist_save(body))
                    elif path == "/api/mylist/bookmarks":
                        return self._json(ctl.mylist_bookmarks(body.get("urls")))
                    elif path == "/api/map/block":
                        return self._json(ctl.map_block(str(body.get("host", "")), str(body.get("mode", ""))))
                    elif path == "/api/scrape/start":
                        return self._json(ctl.scrape_start(body))
                    elif path == "/api/loadtest/start":
                        return self._json(ctl.loadtest_start(body))
                    elif path == "/api/loadtest/stop":
                        return self._json(ctl.loadtest_stop())
                    elif path == "/api/scrape/open":
                        return self._json(ctl.scrape_open(str(body.get("which", "last"))))
                    elif path == "/api/scrape/stop":
                        return self._json(ctl.scrape_stop())
                    elif path == "/api/proxies/clear":
                        return self._json(ctl.proxy_clear())
                    elif path == "/api/proxies/refresh":
                        return self._json(ctl.proxy_refresh())
                    elif path == "/api/proxies/source":
                        return self._json(ctl.proxy_source(str(body.get("action", "")), str(body.get("url", ""))))
                    elif path == "/api/mylist/recording":
                        return self._json(ctl.mylist_from_recording())
                    elif path == "/api/mylist/scan":
                        return self._json(ctl.mylist_scan(body.get("days", 30)))
                    elif path == "/api/mylist/watch":
                        return self._json(ctl.mylist_watch(str(body.get("action")), body.get("hours")))
                    elif path == "/api/useragents":
                        return self._json(ctl.ua_save(body))
                    elif path == "/api/useragents/detect":
                        return self._json(ctl.ua_detect())
                    elif path == "/api/tools/speed":
                        return self._json(ctl.speed_start())
                    elif path == "/api/traffic/set":
                        on = body.get("enabled")
                        return self._json(ctl.traffic_set(None if on is None else on is True, body.get("keep_days"),
                                                          body.get("delete") is True))
                    elif path == "/api/traffic/delete":
                        return self._json(ctl.traffic_delete())
                    elif path == "/api/history/clear":
                        return self._json(ctl.history_clear())
                    elif path == "/api/logs/clear":
                        ctl.log.clear()
                        return self._json({"ok": True})
                    elif path == "/api/shutdown":
                        self._json({"ok": True})
                        threading.Thread(target=srv.shutdown, daemon=True).start()
                        return
                    else:
                        return self._json({"error": "not found"}, 404)
                except ConfigError as exc:
                    return self._json({"error": str(exc)}, 400)
                except Exception as exc:
                    return self._fail(exc)
                self._json({"ok": True})

        return H

    def shutdown(self) -> None:
        try:
            self.ctl.stop(stop_tor=True, quitting=True)
        finally:
            self.quit_event.set()


def running_instance(port: int) -> str | None:
    """Link of a legalPrivacy dashboard already running on this port (same install token), else None."""
    import urllib.request
    tok = _load_token()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/state", headers={"X-Token": tok})
        with urllib.request.urlopen(req, timeout=2) as r:           # nosec - loopback only
            if r.status == 200 and "version" in json.loads(r.read().decode() or "{}"):
                return f"http://127.0.0.1:{port}/?t={tok}"
    except Exception:
        pass
    return None


UPGRADE_ANSWER_WAIT = 180      # seconds: with nobody answering the after-update question, the defaults are used


def start_services(ctl) -> None:
    """Background pieces every front end needs once the dashboard server is up."""
    ctl._start_feed_timer()
    ctl.start_keepalive()                 # the noise never stops while the app is open (keepalive.py)
    if ctl.app.get("observe", True):
        ctl.observer.start()              # Proof tab: local connection counts, never leaves this computer
    if getattr(ctl, "upgrade_pending", None):
        # After an update: the noise, Tor and the relay wait for "keep or reset", so they start on the settings you
        # choose. With no answer (no window open, as under a service) the new defaults are used, then everything starts.
        ctl._deferred_start = lambda: _start_rest(ctl)
        t = threading.Timer(UPGRADE_ANSWER_WAIT, lambda: ctl.resolve_upgrade(False, " (no answer)"))
        t.daemon = True
        t.start()
        ctl.log.info("app", f"Updated from {ctl.upgrade_pending['from']} to {ctl.upgrade_pending['to']}: keep your settings, "
                            "or start from the new defaults? (Asked in the window; the defaults are used if there is no answer in 3 minutes.)")
        return
    _start_rest(ctl)


def _start_rest(ctl) -> None:
    if not ctl.first_run:                 # Start is always pressed: the noise runs whenever the app is open
        ctl.keep_running()
    ctl.torbrowser_watch()
    ctl.update_watch()
    ctl.relay_autostart()                 # "start the relay with the app" is on by default, as a public middle relay


def _stop_on_sigterm() -> None:
    """`kill` / `killall` (SIGTERM) stop the app the same tidy way Ctrl+C does: Tor and the relay are stopped too."""
    import signal
    import threading
    if threading.current_thread() is not threading.main_thread():
        return

    def term(*_a):
        raise KeyboardInterrupt
    try:
        signal.signal(signal.SIGTERM, term)
    except (ValueError, OSError):
        pass


def run_ui(profile_path: str | None = None, port: int | None = None, open_browser: bool | None = None,
           print_fn=lambda *a: print(*a, flush=True)) -> int:
    """Start controller + dashboard; block until Quit. Returns exit code."""
    ctl = Controller(profile_path)
    want = port or int(ctl.app.get("port", 8765))
    other = running_instance(want)
    if other:                                  # already running: reuse it, never start a second copy
        print_fn(f"\n  legalPrivacy is already running: {other}\n")
        if open_browser if open_browser is not None else ctl.app.get("open_browser", True):
            try:
                webbrowser.open(other)
            except Exception:
                pass
        return 0
    srv = UIServer(ctl, want)
    if os.environ.get("LEGALPRIVACY_BACKGROUND") == "1":
        print_fn(f"\n  ⚖️ legalPrivacy dashboard: {srv.url}\n  (running in the background; stop it with: killall legalprivacy)\n")
    else:
        print_fn(f"\n  ⚖️ legalPrivacy dashboard: {srv.url}\n  (keep this window open; use Quit in the page, or Ctrl+C, to stop)\n")
    if os.environ.get("INVOCATION_ID"):                       # under systemd: the link on `systemctl status` and in the journal
        from .service import notify_status
        notify_status(f"Dashboard: {srv.url}")
    _stop_on_sigterm()
    ctl.log.info("app", f"Dashboard listening on 127.0.0.1:{srv.port}")
    start_services(ctl)
    if open_browser if open_browser is not None else ctl.app.get("open_browser", True):
        if not srv.open_browser():
            print_fn("  Could not open a browser automatically — copy the link above into one.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        ctl.stop(stop_tor=True, quitting=True)
    return 0

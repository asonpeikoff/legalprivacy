"""No VPN, DNS or public lookups. Exercise the same health and forwarding contracts on loopback."""
import http.server
import json
import threading

import pytest

from legalprivacy import cli, vpn
from legalprivacy.config import ConfigError
from legalprivacy.controller import Controller


@pytest.fixture
def endpoint():
    class Handler(http.server.BaseHTTPRequestHandler):
        status = 200
        body = {}
        requests = []

        def do_GET(self):
            Handler.requests.append((self.path, self.headers.get("X-API-Key")))
            self.send_response(self.status)
            if self.status == 302:
                self.send_header("Location", "/redirect")
            self.end_headers()
            self.wfile.write(json.dumps(self.body).encode())

        def log_message(self, *args):
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield Handler, server.server_port
        finally:
            server.shutdown()
            worker.join(2)


@pytest.mark.parametrize("url", ["", "Gluetun", "http://localhost:8000", "http://127.0.0.1:0", "http://example.org",
                                 "http://127.0.0.1:9999@bad.test", "http://127.0.0.1:9999/a\r\nb"])
def test_bad_health_settings_never_turn_into_an_unguarded_route(url):
    with pytest.raises(ConfigError):
        vpn.Health.parse(url)


def test_gluetun_uses_only_local_health_and_a_single_forward_never_redirects(tmp_path, monkeypatch, endpoint):
    handler, port = endpoint
    key = tmp_path / "key"
    key.write_text("example-token\n")
    source = vpn.Forwarding(key_file=key)
    health = vpn.Health.parse("gluetun")
    real = vpn.http.client.HTTPConnection
    destinations = []

    def connect(host, target, timeout):
        destinations.append((host, target))
        return real("127.0.0.1", port, timeout=timeout)

    monkeypatch.setattr(vpn.http.client, "HTTPConnection", connect)
    monkeypatch.setenv("HTTP_PROXY", "http://bad.test")
    assert health.ready()
    handler.body = {"port": 4567, "ports": [4567]}
    assert source.read() == 4567
    assert destinations == [("127.0.0.1", 9999), ("127.0.0.1", 8000)]
    assert handler.requests == [("/", None), ("/v1/portforward", "example-token")]
    for body in ({"ports": [4567]}, {"port": 4567}):
        handler.body = body
        assert source.read() == 4567
    for body in ({"port": 0}, {"port": "4567"}, {"ports": []}, {"port": 4567, "ports": [4568]},
                 {"ports": [4567, 4568]}, {"port": 8765}, {"port": True}, {"ports": None}, None):
        handler.body = body
        assert source.read() is None
    handler.status, handler.body = 302, {"port": 4567}
    assert not health.ready() and source.read() is None
    assert all(path != "/redirect" for path, _ in handler.requests)
    key.unlink()
    assert source.read() is None


def test_only_a_dedicated_valid_port_can_be_used(tmp_path):
    path = tmp_path / "forward"
    source = vpn.Forwarding(port_file=path)
    assert source.read() is None and vpn.Forwarding().read() is None
    with pytest.raises(ConfigError, match="one source"):
        vpn.Forwarding(port_file=path, fixed=12345)
    assert vpn.Forwarding(fixed=12345).read() == 12345
    for text in ("", "9050", "65536", "80", "1234,5678", "1234\nExitRelay 1", "-2000", "8000"):
        path.write_text(text)
        assert source.read() is None
    path.write_text("12345\n")
    assert source.read() == 12345


def test_dashboard_noise_waits_for_vpn_and_keeps_its_restart_intent(tmp_path, monkeypatch, endpoint):
    handler, port = endpoint
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    monkeypatch.setenv("LEGALPRIVACY_VPN_HEALTH", f"http://127.0.0.1:{port}/ready")
    handler.status = 503
    c = Controller(str(tmp_path / "config.yaml"))
    c.keep_running()
    assert c.wanted_running and not c.running and c.health_status() == "degraded"
    with pytest.raises(ConfigError, match="VPN"):
        c.test_once()
    with pytest.raises(ConfigError, match="outside the VPN"):
        c.extension_enqueue({"url": "https://example.org"})
    with pytest.raises(ConfigError, match="outside the VPN"):
        c.extension_hello({"searching": True})
    assert c.extension_next() == {"visit": None}
    c.profile.transports["clearnet"].browser_engine = "plugin"
    built_in = object()
    monkeypatch.setattr(c, "_own_browsers_transport", lambda stop: built_in)
    assert c._clearnet_transport(threading.Event()) is built_in
    assert cli.main(["run", "--once"]) == 2
    handler.status = 200
    assert c._check_vpn() and "VPN ready" in c.vpn_note()
    monkeypatch.setattr(c, "_thread", threading.current_thread())
    stopped = []
    monkeypatch.setattr(c, "stop", lambda: stopped.append(True))
    handler.status = 500
    assert not c._check_vpn() and stopped and c.wanted_running
    assert all(item == ("/ready", None) for item in handler.requests)


def test_vpn_containers_share_the_vpns_own_dns_file():
    """A second /etc/resolv.conf is ignored by Docker, and it stops `docker compose up` from starting a stopped container."""
    from pathlib import Path

    import yaml

    class Loader(yaml.SafeLoader):
        pass

    Loader.add_constructor("!reset", lambda loader, node: None)
    root = Path(__file__).resolve().parent.parent
    joined = set()
    for name in ("docker-compose.vpn.yml", "docker-compose.vpn-all.yml"):
        text = (root / name).read_text(encoding="utf-8")
        assert "target: /etc/resolv.conf" not in text
        for service, cfg in yaml.load(text, Loader)["services"].items():
            if cfg.get("network_mode") == "service:gluetun":
                joined.add(service)
                assert cfg["depends_on"]["gluetun"]["condition"] == "service_healthy"     # its firewall and DNS come first
    assert joined == {"tor", "legalprivacy"}

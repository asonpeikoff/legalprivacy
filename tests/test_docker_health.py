"""Run the Docker probe against a real local dashboard without starting services or making visits."""
import http.client
import json
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from legalprivacy.config import Profile
from legalprivacy.controller import Controller
from legalprivacy.healthcheck import check
from legalprivacy.webui import UIServer


@pytest.fixture
def ctl():
    c = Controller.__new__(Controller)
    c.profile = Profile(name="private profile")
    c._keepalive = SimpleNamespace(alarm=lambda: None)
    c.relay = SimpleNamespace(state="stopped")
    c.tor = None
    c.wanted_running = False
    c.resume_at = 0
    c._thread = c.runner = None
    return c


def test_an_expected_stop_is_healthy_but_a_missing_runner_is_not(ctl):
    assert ctl.health_status() == "idle"  # Before setup or waiting for the upgrade answer.
    ctl.wanted_running = True
    assert ctl.health_status() == "degraded"
    ctl.resume_at = time.time() + 60
    assert ctl.health_status() == "idle"


def test_running_paused_quiet_and_failed_services(ctl):
    ctl.wanted_running = True
    ctl._thread = threading.current_thread()
    ctl.runner = SimpleNamespace(paused=False, hour_target=10, lanes=[SimpleNamespace(name="tor")])
    assert ctl.health_status() == "running"
    for pause in (True, "failures"):  # A user pause or the daily data limit.
        ctl.runner.paused = pause
        assert ctl.health_status() == "idle"
    ctl.runner.paused = False
    ctl.runner.hour_target = 0
    assert ctl.health_status() == "idle"
    ctl.runner.hour_target = 10
    ctl.tor = SimpleNamespace(state="error")
    assert ctl.health_status() == "degraded"
    ctl.tor_user_stopped = True
    assert ctl.health_status() == "running"
    ctl.relay.state = "error"
    assert ctl.health_status() == "degraded"
    ctl.profile.relay.enabled = False
    assert ctl.health_status() == "running"


def test_probe_checks_the_private_dashboard_and_never_prints_its_token(tmp_path, monkeypatch, ctl):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    monkeypatch.setenv("LEGALPRIVACY_BIND", "127.0.0.1")
    srv = UIServer(ctl, port=0)
    thread = threading.Thread(target=srv.httpd.serve_forever, daemon=True)
    thread.start()

    def get(headers):
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        try:
            conn.request("GET", "/api/health", headers=headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    try:
        auth = {"X-Token": srv.token}
        assert get({})[0] == 401
        assert get({**auth, "Host": "wrong.example"})[0] == 403
        assert get(auth) == (200, {"legalprivacy": "idle"})
        cmd = [sys.executable, "-m", "legalprivacy.healthcheck", str(srv.port)]
        good = subprocess.run(cmd, capture_output=True, timeout=10)
        assert good.returncode == 0 and not good.stdout and not good.stderr
        ctl._keepalive.alarm = lambda: {"message": "private details"}
        assert get(auth) == (503, {"legalprivacy": "degraded"})
        bad = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        assert bad.returncode == 1 and "degraded" in bad.stderr
        assert all(s not in bad.stdout + bad.stderr for s in (srv.token, "private details"))
        ctl.health_status = lambda: "unknown"  # HTTP 200 alone is not enough.
        assert check(srv.port) is not None
        token = tmp_path / "ui_token"
        token.unlink()
        assert check(srv.port) is not None and not token.exists()
    finally:
        srv.httpd.shutdown()
        srv.httpd.server_close()
        thread.join(timeout=5)

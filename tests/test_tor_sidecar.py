"""The private Tor link, a fake client, and a real relay subprocess running a fake Tor. No outside traffic."""
import os
import socket
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from legalprivacy import cli, torservice
from legalprivacy.config import ConfigError
from legalprivacy.controller import Controller
from legalprivacy.sidecar import SidecarTor
from legalprivacy.tormanager import TorManager
from legalprivacy.vpn import Forwarding
from tests.test_relay_run import ALL_TICKED, free_port, make_fake, wait_for

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Unix sockets between Linux containers")


@pytest.fixture
def service(tmp_path, monkeypatch):
    # macOS limits Unix socket names to less than a typical pytest temporary folder path.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        path = Path(directory)
        monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
        monkeypatch.setenv("LEGALPRIVACY_TOR_SIDECAR", directory)
        monkeypatch.delenv("LEGALPRIVACY_RELAY_AUTOSTART", raising=False)
        health = SimpleNamespace(name="Gluetun", up=True)
        health.ready = lambda: health.up
        worker = torservice.TorService(path, health, Forwarding(port_file=tmp_path / "port"))
        fake = make_fake(tmp_path)
        worker.relay._find_binary = lambda: fake
        monkeypatch.setattr(torservice, "find_tor_binary", lambda: fake)

        def start(tm):
            assert tm.socks_socket == path / torservice.SOCKS  # no local Tor fallback
            tm.state, tm.bootstrap_pct = "ready", 100

        monkeypatch.setattr(TorManager, "start", start)
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(path / torservice.CONTROL))
            listener.listen(1)

            def serve():
                conn, _ = listener.accept()
                with conn:
                    worker.session(conn)

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            ctl = Controller(str(tmp_path / "config.yaml"))
            try:
                assert ctl.sidecar.sync()["healthy"]
                yield ctl, worker
            finally:
                ctl.sidecar.close()
                thread.join(timeout=5)
                assert not thread.is_alive()
                worker.stop()


def test_only_the_relay_follows_port_changes_and_both_stop_on_vpn_loss(service):
    ctl, worker = service
    port = free_port()
    worker.forward.port_file.write_text(str(port))
    ctl.sidecar.sync()
    ctl.relay_autostart()
    assert not worker.relay.running and ctl.relay_startup_blocked()
    assert ctl.relay_state()["forwarded_port"] == port
    with pytest.raises(ConfigError, match="checklist"):
        ctl.relay_start({})
    ctl.tor_action("start")
    client = worker.client
    assert client and ctl.tor.ready and client.exclude_nodes == ctl._tor_cfg().exclude_nodes
    args = {"checklist": ALL_TICKED, "or_port": 1234, "nickname": "Demo", "bandwidth_rate": "25 Mbps"}
    assert f"ORPort {port}\n" in ctl.relay_preview(args)["torrc"]
    result = ctl.relay_start(args)
    assert result["settings"]["or_port"] == 9001 and result["via_vpn"]
    assert f"ORPort {port}\n" in result["torrc"] and "DirPort 0" in result["torrc"]
    assert "ExitRelay 0" in result["torrc"] and "ExitPolicy reject *:*" in result["torrc"]
    assert wait_for(lambda: worker.relay.reachable is True)
    old = worker.relay._proc
    other = free_port()
    worker.forward.port_file.write_text(str(other))
    ctl.sidecar.sync()
    assert old.poll() is not None and worker.relay.spec.or_port == other
    assert worker.relay.spec.nickname == "Demo" and worker.relay.spec.bandwidth_rate == "25 Mbps"
    worker.forward.port_file.unlink()
    ctl.sidecar.sync()
    assert not worker.relay.running and ctl.relay_state()["status"]["requested"]
    assert not ctl.relay_state()["torrc"] and ctl.tor.ready and worker.client is client
    worker.health.up = False
    worker.forward.port_file.write_text(str(port))
    ctl.sidecar.sync()
    assert not ctl.tor.ready and not worker.relay.running and client._retired
    worker.health.up = True
    ctl.sidecar.sync()
    assert ctl.tor.ready and worker.client is not client and worker.relay.spec.or_port == port
    assert worker.relay.running
    worker.health.up = False
    ctl.sidecar.sync()
    assert not worker.relay.running
    ctl.relay_stop()
    worker.health.up = True
    ctl.sidecar.sync()
    assert ctl.tor.ready and not worker.relay.running


def test_a_crashed_relay_only_retries_on_a_fresh_lease_with_a_valid_port(service, monkeypatch):
    ctl, worker = service
    port = free_port()
    worker.forward.port_file.write_text(str(port))
    monkeypatch.setattr(worker.relay, "restart_delay", lambda: 0)
    ctl.relay_start({"checklist": ALL_TICKED})
    with ctl.sidecar.lock:
        first = worker.relay._proc
        first.terminate()
        assert wait_for(lambda: worker.relay.state == "error")
        ctl.sidecar.sync()
        second = worker.relay._proc
        assert second and second is not first and worker.relay.spec.or_port == port
        second.terminate()
        assert wait_for(lambda: worker.relay.state == "error")
        worker.forward.port_file.unlink()
        ctl.sidecar.sync()
        assert not worker.relay.running and ctl.relay_state()["status"]["requested"]


def test_an_unassigned_port_cannot_enable_a_relay_or_reuse_home_settings(service, monkeypatch):
    ctl, worker = service
    ctl.profile.relay.enabled = False
    with pytest.raises(ConfigError, match="forwarded TCP port"):
        ctl.relay_start({"checklist": ALL_TICKED})
    assert not ctl.profile.relay.enabled
    monkeypatch.setenv("LEGALPRIVACY_RELAY_AUTOSTART", "1")
    ctl.relay_autostart()
    worker.forward.port_file.write_text(str(free_port()))
    ctl.sidecar.sync()
    assert not worker.relay.running
    ctl.profile.relay.enabled = True
    worker.health.up = False
    ctl.relay_autostart()
    assert not worker.relay.running
    worker.health.up = True
    ctl.sidecar.sync()
    assert worker.relay.running
    ctl.sidecar.close()
    assert wait_for(lambda: not worker.relay.running)


def test_the_onion_lane_uses_only_the_private_socket_even_with_an_old_external_tor(service, monkeypatch):
    ctl, worker = service
    ctl._tor_cfg().manage = False
    ctl._tor_cfg().socks = "192.0.2.1:9050"
    ctl._tor_cfg().control_password = "not-for-the-service"
    with socket.socket(socket.AF_UNIX) as onion:
        onion.bind(str(worker.directory / torservice.SOCKS))
        onion.listen(1)
        onion.settimeout(3)
        state = ctl.tor_action("start")
        assert state["sidecar"] and state["socks"].startswith("127.0.0.1:") and not state["control"]
        assert isinstance(ctl.tor, SidecarTor) and worker.client.control_password is None
        assert "dashboard network" in state["vpn_note"]
        ctl._tor_cfg().enabled = ctl._tor_cfg().onion = True
        ctl._tor_cfg().onion_browser = False
        ctl.profile.engines["onion"].enabled = True
        ctl.profile.transports["clearnet"].browser = "off"
        ctl.profile.dns.mode = "system"
        runner = ctl._make_runner(ctl.profile, ["sample"], ctl.tor)
        lane = next(lane for lane in runner.lanes if lane.name == "tor")
        assert lane.open and lane.transport.control is None
        assert (lane.transport.socks_host, lane.transport.socks_port) == ("127.0.0.1", ctl.tor.socks_port)
        with socket.create_connection(("127.0.0.1", ctl.tor.socks_port), timeout=3) as local:
            local.sendall(b"\x05\x01\x00")
            peer, _ = onion.accept()
            with peer:
                peer.settimeout(3)
                assert peer.recv(3) == b"\x05\x01\x00"
                peer.sendall(b"\x05\x00")
                assert local.recv(2) == b"\x05\x00"
        client = worker.client
        monkeypatch.setattr(client, "new_identity", lambda: True)
        assert ctl.tor.new_identity()
        ctl.tor_action("restart")
        assert client._retired and ctl.tor.ready
        ctl.tor_action("stop")
        assert worker.client is None and ctl.tor.state == "stopped" and not lane.open
        with pytest.raises(ConfigError, match="VPN service manages Tor"):
            ctl.apply_config({"transports": {"tor": {"manage": False}}})
        with pytest.raises(ConfigError, match="home connection"):
            ctl.torbrowser_open()
        with pytest.raises(ConfigError, match="outside the VPN service"):
            ctl.get_bridges()


def test_disconnected_dashboard_cannot_launch_local_tor_or_relay(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    monkeypatch.setenv("LEGALPRIVACY_TOR_SIDECAR", "/missing/tor-service")
    ctl = Controller(str(tmp_path / "config.yaml"))
    try:
        ctl.tor_action("start")
        assert not ctl.tor.ready and "not answering" in ctl.tor.error
        with pytest.raises(ConfigError, match="not answering"):
            ctl.relay_start({"checklist": ALL_TICKED})
        assert not (tmp_path / "relay" / "torrc").exists()
        assert cli.main(["tor", "start"]) == 2
        assert cli.main(["run", "--once"]) == 2
    finally:
        ctl.stop(stop_tor=True, quitting=True)

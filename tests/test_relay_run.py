"""Relay screen: torrc generation (practice mode, injection), the separate relay process (fake Tor), the
controller's checklist and state changes, and panic cleanup. Offline: no real Tor is started."""
import os
import stat
import sys
import time

import psutil
import pytest

from legalprivacy.config import ConfigError, Profile, apply_overrides
from legalprivacy.relay import RelayConfigError, RelaySpec, generate_torrc, warn_if_exit_requested

ALL_TICKED = {k: True for k in ("address", "always_on", "bandwidth", "not_exit", "public_ip")}


# ── torrc generation ────────────────────────────────────────────────────────
def lines_of(t):
    return [ln.strip() for ln in t.splitlines()]


@pytest.mark.parametrize("mode", ["middle", "bridge"])
def test_never_an_exit_and_never_wildcard(mode):
    t = generate_torrc(RelaySpec(mode=mode, contact="me@example.org"), data_dir="/tmp/x")
    assert "ExitPolicy accept" not in t and "ExitPolicy accept6" not in t
    assert "ExitRelay 0" in t and "ExitPolicy reject *:*" in t
    assert "0.0.0.0" not in t and "[::]" not in t
    assert t.endswith("ExitPolicy reject6 *:*\n")
    assert warn_if_exit_requested(t) == []
    assert "SocksPort 0" in t                                    # nobody can use it as a proxy


def test_the_relay_is_always_public():
    t = lines_of(generate_torrc(RelaySpec(mode="middle")))
    assert "ORPort 9001" in t and "PublishServerDescriptor 0" not in t and "AssumeReachable 0" in t
    assert not any("NoListen" in x or "NoAdvertise" in x or x.startswith("ORPort 127.") for x in t)
    assert "PublishServerDescriptor bridge" in lines_of(generate_torrc(RelaySpec(mode="bridge")))


@pytest.mark.parametrize("field,value", [
    ("contact", "me@example.org\nExitPolicy accept *:*"),
    ("contact", "a\rExitRelay 1"),
    ("contact", "a\0b"),
    ("nickname", "nick\nExitRelay 1"),
    ("nickname", "nïck"),
    ("bandwidth_rate", "5Mbit\nExitRelay 1"),
    ("bandwidth_rate", "1 MBytes; ExitRelay 1"),
])
def test_injection_rejected(field, value):
    with pytest.raises(RelayConfigError):
        generate_torrc(RelaySpec(**{field: value}))


def test_data_dir_cannot_inject():
    for bad in ('/x"\nExitRelay 1', "/x\nExitRelay 1", '/x"'):
        with pytest.raises(RelayConfigError):
            generate_torrc(RelaySpec(), data_dir=bad)


def test_config_reuses_relay_validators():
    for bad in ({"nickname": "a\nb"}, {"bandwidth_rate": "1 MBytes\nz"}, {"mode": "exit"},
                {"or_port": 80}):
        with pytest.raises(ConfigError):
            apply_overrides(Profile(name="x"), {"contribute": {"relay": bad}})


def test_relay_defaults_are_on_and_never_an_exit():
    r = Profile(name="x").relay
    assert r.enabled is True and r.autostart is True and r.acknowledged is True
    assert r.mode == "middle"                                   # a non-exit relay: it exits nothing for anyone


# ── a fake Tor ──────────────────────────────────────────────────────────────
FAKE = """#!{py}
import signal, sys, time
torrc = open(sys.argv[2]).read()
mode = {mode!r}
print("Nov 21 [notice] Opened OR listener on 127.0.0.1", flush=True)
if mode == "crash":
    print("[err] Could not bind to the ORPort", flush=True)
    sys.exit(1)
print("Nov 21 [notice] You are running a new relay. Thanks for helping the Tor network!", flush=True)
print("Nov 21 [notice] Your Tor server's identity key fingerprint is 'practice1 9239E26B0ED8850765F51573C40F6A6725CD2AB7'", flush=True)
print("Bootstrapped 10% (conn_done): Connected", flush=True)
if "PublishServerDescriptor 0" not in torrc:
    print("[notice] Self-testing indicates your ORPort is reachable from the outside. Excellent.", flush=True)
time.sleep(60)
"""


def make_fake(tmp_path, mode="ok"):
    p = tmp_path / ("faketor_" + mode)
    p.write_text(FAKE.format(py=sys.executable, mode=mode))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def wait_for(cond, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture()
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(h))
    return h


@pytest.fixture()
def ctl(home, tmp_path):
    from legalprivacy.controller import Controller
    c = Controller(str(home / "config.yaml"))
    c.relay._find_binary = lambda: make_fake(tmp_path)
    yield c
    c.relay.stop()


# ── manager and controller state transitions ────────────────────────────────
def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.parametrize("endpoint", ["", " 192.0.2.1:9001", " [2001:db8::1]:9001"])
def test_only_the_relay_self_test_confirms_reachability_with_or_without_an_address(ctl, endpoint, monkeypatch):
    from unittest.mock import Mock
    relay = ctl.relay
    proc = Mock()
    monkeypatch.setattr(relay, "_proc", proc)
    relay._line(proc, f"[notice] Checking whether your ORPort{endpoint} is reachable from the outside.")
    assert relay.reachable is None
    relay._line(proc, f"[notice] Self-testing indicates your ORPort{endpoint} is reachable from the outside. "
                      "Excellent. Publishing server descriptor.")
    assert relay.reachable is True
    relay._line(proc, f"[warn] Your ORPort{endpoint} is not reachable.")
    assert relay.reachable is False


def test_state_machine(ctl, home):
    assert ctl.relay_state()["status"]["state"] == "stopped"
    port = free_port()
    st = ctl.relay_start({"checklist": ALL_TICKED, "or_port": port, "nickname": "practice1"})
    assert st["status"]["state"] in ("starting", "running")
    assert wait_for(lambda: ctl.relay_state()["status"]["state"] == "running")
    s = ctl.relay_state()["status"]
    assert s["fingerprint"].startswith("9239E26B")
    assert any("running a new relay" in ln for ln in s["log"])
    # torrc on disk: own data dir, owner-only permissions
    torrc = (home / "relay" / "torrc").read_text()
    assert f"ORPort {port}\n" in torrc and "ExitRelay 0" in torrc
    assert f'DataDirectory "{(home / "relay" / "data").as_posix()}"' in torrc
    if os.name == "posix":
        assert stat.S_IMODE((home / "relay").stat().st_mode) == 0o700
        assert stat.S_IMODE((home / "relay" / "data").stat().st_mode) == 0o700
        assert stat.S_IMODE((home / "relay" / "torrc").stat().st_mode) == 0o600
    ctl.relay_stop()
    assert ctl.relay_state()["status"]["state"] == "stopped"
    assert ctl.relay.pid is None


def test_second_start_refused_while_running(ctl):
    ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})
    with pytest.raises(RuntimeError):
        ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})


def test_crash_becomes_error_with_plain_message(home, tmp_path):
    from legalprivacy.controller import Controller
    c = Controller(str(home / "config.yaml"))
    c.relay._find_binary = lambda: make_fake(tmp_path, "crash")
    c.relay.auto_restart = False                      # (restarting is tested on its own below)
    c.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})
    assert wait_for(lambda: c.relay_state()["status"]["state"] == "error")
    err = c.relay_state()["status"]["error"]
    assert "refused to keep running (exit code 1)" in err and "Could not bind to the ORPort" in err   # its own words


def test_a_clean_exit_is_not_called_a_crash_and_the_relay_is_started_again(monkeypatch):
    from legalprivacy.events import EventLog
    from legalprivacy.relayrun import RelayManager
    why = RelayManager.stop_reason(0, ["[notice] Interrupt: exiting cleanly."])
    assert "told to stop and exited cleanly" in why and "Interrupt: exiting cleanly." in why
    m, started = RelayManager(EventLog()), []
    import legalprivacy.relayrun as rr
    monkeypatch.setattr(rr.time, "sleep", lambda s: None)
    monkeypatch.setattr(m, "start", lambda spec: started.append(spec))
    m._proc = proc = object()
    for _ in range(5):
        m._maybe_restart(proc, "spec")
    import time as _t
    deadline = _t.time() + 2
    while len(started) < 3 and _t.time() < deadline:
        _t.sleep(0.01)
    assert started == ["spec"] * 3                    # started again, but never more than 3 times an hour


@pytest.fixture
def locked_relay(home, monkeypatch):
    """Use a real lock file, but never inspect or signal a process on the test host."""
    from unittest.mock import Mock

    from legalprivacy.events import EventLog
    from legalprivacy.relayrun import RelayManager

    manager = RelayManager(EventLog())
    data = manager.data_dir()
    relay = Mock(spec=psutil.Process, pid=900000001)
    parent = Mock(spec=psutil.Process, pid=900000002)
    relay.cmdline.return_value = ["tor", "-f", str(data.parent / "torrc")]
    relay.ppid.return_value = parent.pid
    parent.cmdline.return_value = ["init"]
    processes = {relay.pid: relay, parent.pid: parent}
    monkeypatch.setattr(psutil, "Process", processes.__getitem__)
    (data / "lock").write_text(f"{relay.pid}\n")
    return manager, data, relay, parent


def test_a_relay_left_over_from_an_earlier_run_is_stopped(locked_relay):
    manager, data, relay, _ = locked_relay
    manager._reap_orphan(data)
    relay.terminate.assert_called_once_with()
    relay.wait.assert_called_once()
    relay.kill.assert_not_called()


def test_a_relay_owned_by_another_window_is_left_alone(locked_relay):
    manager, data, relay, parent = locked_relay
    parent.cmdline.return_value = ["python", "-m", "legalprivacy"]
    with pytest.raises(RuntimeError, match="Another legalPrivacy window"):
        manager._reap_orphan(data)
    relay.terminate.assert_not_called()
    relay.kill.assert_not_called()


def test_an_unrelated_process_named_in_the_lock_is_left_alone(locked_relay):
    manager, data, relay, _ = locked_relay
    relay.cmdline.return_value = ["tor", "-f", "elsewhere/torrc"]
    with pytest.raises(RuntimeError, match="Another program"):
        manager._reap_orphan(data)
    relay.terminate.assert_not_called()
    relay.kill.assert_not_called()


@pytest.mark.parametrize("error", [psutil.NoSuchProcess, psutil.AccessDenied])
def test_a_missing_or_unreadable_lock_owner_is_left_alone(locked_relay, error):
    manager, data, relay, _ = locked_relay
    relay.cmdline.side_effect = error(relay.pid)
    manager._reap_orphan(data)
    relay.cmdline.assert_called_once_with()
    relay.terminate.assert_not_called()
    relay.kill.assert_not_called()


def test_no_tor_installed_is_a_plain_error(ctl):
    ctl.relay._find_binary = lambda: None
    with pytest.raises(RuntimeError, match="not installed"):
        ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})
    assert ctl.relay_state()["status"]["state"] == "stopped"


def test_port_in_use_is_refused(ctl):
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        with pytest.raises(RuntimeError, match="already in use"):
            ctl.relay_start({"checklist": ALL_TICKED, "or_port": s.getsockname()[1]})


def test_public_relay_needs_every_checklist_item(ctl):
    port = free_port()
    with pytest.raises(ConfigError, match="checklist"):
        ctl.relay_start({"or_port": port})
    partial = dict(ALL_TICKED, public_ip=False)
    with pytest.raises(ConfigError, match="checklist"):
        ctl.relay_start({"or_port": port, "checklist": partial})
    with pytest.raises(ConfigError, match="checklist"):
        ctl.relay_start({"or_port": port, "checklist": dict(ALL_TICKED, not_exit="yes")})
    assert ctl.relay_state()["status"]["state"] == "stopped"


def test_public_relay_with_checklist(ctl, home):
    port = free_port()
    ctl.relay_start({"or_port": port, "checklist": ALL_TICKED, "bandwidth_mb": 2})
    assert wait_for(lambda: ctl.relay_state()["status"]["reachable"] is True)
    torrc = (home / "relay" / "torrc").read_text()
    assert f"ORPort {port}" in torrc and "RelayBandwidthRate 2 MBytes" in torrc
    assert "PublishServerDescriptor 0" not in torrc and "ExitPolicy accept" not in torrc
    assert ctl.profile.relay.acknowledged is True


def test_injection_through_the_controller(ctl):
    ctl.relay_stop()
    ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port(), "contact": "a@b.c\nExitRelay 1"})   # ignored: never published
    assert "ExitRelay 1" not in ctl.relay_state()["torrc"] and "ContactInfo" not in ctl.relay_state()["torrc"]
    ctl.relay_stop()
    with pytest.raises(ConfigError):
        ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port(), "nickname": "x\nExitRelay 1"})
    with pytest.raises(ConfigError):
        ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port(), "bandwidth_mb": "9\nExitRelay 1"})
    assert ctl.relay_state()["status"]["state"] == "stopped"


@pytest.mark.parametrize("rate", ["5Mbit", "500KBytes", "25 Mbps", "1.23456789 MiB/s", "1 GB"])
def test_restart_with_no_new_speed_keeps_the_preview_and_the_saved_limit(ctl, home, rate):
    ctl.apply_config({"contribute": {"relay": {"bandwidth_rate": rate}}})
    state = ctl.relay_state()
    assert state["settings"]["bandwidth_rate"] == rate
    preview = ctl.relay_preview({"bandwidth_rate": rate})
    assert preview["estimate_text"] == state["estimate_text"]
    assert preview["torrc"] == state["torrc"]
    ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})
    assert ctl.profile.relay.bandwidth_rate == rate
    actual = (home / "relay" / "torrc").read_text()
    for line in preview["torrc"].splitlines():
        if line.startswith("RelayBandwidth"):
            assert line in actual.splitlines()


def test_bad_saved_rate_neither_resets_other_settings_nor_starts_a_relay(home):
    from legalprivacy.controller import Controller

    path = home / "config.yaml"
    source = "profile: {name: mine, contribute: {relay: {bandwidth_rate: 2oops, autostart: true}}}"
    path.write_text(source, encoding="utf-8")
    ctl = Controller(str(path))
    assert ctl.profile.name == "mine" and not ctl.profile.relay.autostart
    assert next(home.glob("config.unreadable-*.yaml")).read_text() == source
    assert any("Invalid relay speed" in entry["message"] for entry in ctl.log.since(min_level="warn"))


def test_bandwidth_bounds(ctl):
    for bad in (0, -1, 5000):
        with pytest.raises(ConfigError):
            ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port(), "bandwidth_mb": bad})


def test_state_has_estimate_and_torrc_preview(ctl):
    st = ctl.relay_state()
    assert st["settings"]["bandwidth_rate"] == "5Mbit"
    assert st["settings"]["bandwidth_mb"] == 5 / 8
    assert st["estimate"]["max_gb_per_direction"] == pytest.approx(655360 * 86400 * 30 / 1e9, abs=0.1)
    assert "ExitPolicy reject *:*" in st["torrc"] and "ExitRelay 0" in st["torrc"]
    assert "ORPort 127.0.0.1:" not in st["torrc"]                # public by default, not practice mode
    assert st["settings"]["autostart"] is True


# ── relay startup preferences ───────────────────────────────────────────────
@pytest.mark.parametrize("acknowledged", [True, False])
def test_disabled_relay_stays_off_when_loading_settings_even_before_the_old_upgrade(home, acknowledged):
    from legalprivacy.controller import Controller
    path = home / "config.yaml"
    path.write_text("contribute:\n  relay:\n    enabled: false\n    autostart: true\n"
                    f"    acknowledged: {str(acknowledged).lower()}\n")
    c = Controller(str(path))
    assert c.relay_state()["settings"]["enabled"] is False
    assert "disabled" in c.relay_state()["status"]["hint"]
    assert c.profile.relay.autostart is True
    assert c.profile.relay.acknowledged is acknowledged
    c.relay._find_binary = lambda: pytest.fail("a disabled relay must not try to start")
    c.relay_autostart()
    assert c.relay_state()["status"]["state"] == "stopped"


def test_manual_start_enables_a_disabled_relay_only_after_launch_and_keeps_autostart_off(ctl, home):
    from legalprivacy.controller import Controller
    ctl.apply_config({"contribute": {"relay": {"enabled": False, "autostart": False}}})
    port = free_port()
    with pytest.raises(ConfigError, match="checklist"):
        ctl.relay_start({"or_port": port})
    assert not ctl.profile.relay.enabled
    state = ctl.relay_start({"checklist": ALL_TICKED, "or_port": port})
    assert state["settings"]["enabled"] is True
    ctl.relay_stop()
    saved = Controller(str(home / "config.yaml")).profile.relay
    assert saved.enabled and not saved.autostart


def test_failed_manual_start_does_not_enable_the_relay_for_next_time(ctl):
    ctl.apply_config({"contribute": {"relay": {"enabled": False}}})
    ctl.relay._find_binary = lambda: None
    with pytest.raises(RuntimeError, match="not installed"):
        ctl.relay_start({"checklist": ALL_TICKED})
    assert not ctl.profile.relay.enabled



def test_a_save_error_does_not_leave_the_new_relay_running(ctl, monkeypatch):
    ctl.apply_config({"contribute": {"relay": {"enabled": False}}})

    def cannot_save():
        raise OSError("read only")

    monkeypatch.setattr(ctl, "_save", cannot_save)
    with pytest.raises(OSError, match="read only"):
        ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})
    assert not ctl.profile.relay.enabled
    assert not ctl.relay.running


def test_starts_with_the_app_by_default_as_a_public_non_exit_relay(home, tmp_path):
    from legalprivacy.controller import Controller
    c = Controller(str(home / "config.yaml"))
    c.relay._find_binary = lambda: make_fake(tmp_path)
    c.apply_config({"contribute": {"relay": {"or_port": free_port()}}})
    assert c.profile.relay.autostart is True
    c.relay_autostart()
    try:
        assert c.relay_state()["status"]["state"] in ("starting", "running")
        assert c.relay.spec.mode == "middle"
    finally:
        c.relay.stop()


@pytest.mark.parametrize("value", ["0", " false ", "OFF", "no", "", "typo"])
def test_environment_can_prevent_automatic_starts_without_changing_settings(ctl, monkeypatch, value):
    monkeypatch.setenv("LEGALPRIVACY_RELAY_AUTOSTART", value)
    monkeypatch.setattr(ctl.relay, "_find_binary", lambda: pytest.fail("unexpected Tor lookup"))
    ctl.relay_autostart()
    assert ctl.relay_state()["startup_blocked"]
    assert ctl.profile.relay.autostart is True


def test_startup_override_does_not_block_manual_start(ctl, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_RELAY_AUTOSTART", "0")
    st = ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})
    assert st["status"]["state"] in ("starting", "running")


def test_environment_cannot_turn_on_autostart(ctl, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_RELAY_AUTOSTART", "1")
    ctl.profile.relay.autostart = False
    assert not ctl.relay_startup_blocked()
    monkeypatch.setattr(ctl.relay, "_find_binary", lambda: pytest.fail("unexpected Tor lookup"))
    ctl.relay_autostart()


def test_default_autostart_is_quiet_when_tor_is_not_installed(home):
    from legalprivacy.controller import Controller
    c = Controller(str(home / "config.yaml"))
    c.relay._find_binary = lambda: None
    c.relay_autostart()
    assert c.relay_state()["status"]["state"] == "stopped"


def test_running_is_not_saved_and_autostart_can_be_turned_off(ctl, home, tmp_path):
    from legalprivacy.controller import Controller
    ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})
    ctl.relay_stop()
    ctl.apply_config({"contribute": {"relay": {"autostart": False}}})
    c2 = Controller(str(home / "config.yaml"))                 # a new launch reads the saved settings
    c2.relay._find_binary = lambda: make_fake(tmp_path)
    c2.relay_autostart()
    assert c2.relay_state()["status"]["state"] == "stopped"     # the opt-out is respected
    assert c2.profile.relay.autostart is False
    c2.apply_config({"contribute": {"relay": {"autostart": True, "or_port": free_port()}}})
    c2.relay_autostart()
    try:
        assert c2.relay_state()["status"]["state"] in ("starting", "running")
    finally:
        c2.relay.stop()


def test_autostart_of_a_public_relay_is_skipped_if_the_checklist_was_unaccepted(home, tmp_path):
    from legalprivacy.controller import Controller
    c = Controller(str(home / "config.yaml"))
    c.relay._find_binary = lambda: make_fake(tmp_path)
    c.apply_config({"contribute": {"relay": {"autostart": True, "practice": False, "acknowledged": False,
                                              "or_port": free_port()}}})
    c.relay_autostart()
    assert c.relay_state()["status"]["state"] == "stopped"


# ── stop on quit and on Panic ───────────────────────────────────────────────
def test_quit_stops_the_relay(ctl):
    ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})
    assert wait_for(lambda: ctl.relay.running)
    ctl.stop(stop_tor=True)
    assert not ctl.relay.running and ctl.relay_state()["status"]["state"] == "stopped"


def test_stop_without_tor_flag_leaves_the_relay_alone(ctl):
    ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})
    ctl.stop()                                                 # stops the noise only
    assert ctl.relay.running


@pytest.mark.parametrize("level", ["soft", "medium"])
def test_panic_stops_relay_but_keeps_data(ctl, home, level):
    ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})
    assert wait_for(lambda: ctl.relay_state()["status"]["state"] == "running")
    r = ctl.panic(level)
    assert "relay stopped" in r["done"] and not ctl.relay.running
    assert (home / "relay" / "torrc").exists()


def test_hard_panic_deletes_relay_data_only_after_stop(ctl, home):
    ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})
    assert wait_for(lambda: ctl.relay_state()["status"]["state"] == "running")
    (home / "relay" / "data").mkdir(exist_ok=True)
    (home / "relay" / "data" / "keys").write_text("secret")
    order = []
    real_stop, real_wipe = ctl.relay.stop, ctl.relay.wipe_data
    ctl.relay.stop = lambda: (order.append("stop"), real_stop())[1]
    ctl.relay.wipe_data = lambda: (order.append(("wipe", ctl.relay.running)), real_wipe())[1]
    r = ctl.panic("hard")
    assert order == ["stop", ("wipe", False)]
    assert not (home / "relay").exists()
    assert any("relay data deleted" in d for d in r["done"])


def test_wipe_refuses_while_running(ctl, home):
    ctl.relay_start({"checklist": ALL_TICKED, "or_port": free_port()})
    assert wait_for(lambda: ctl.relay.running)
    assert ctl.relay.wipe_data() is False
    assert (home / "relay").exists()


# ── the dashboard routes ────────────────────────────────────────────────────
def test_dashboard_routes(home, tmp_path):
    import http.client
    import json
    import threading
    from legalprivacy.controller import Controller
    from legalprivacy.webui import UIServer
    c = Controller(str(home / "config.yaml"))
    c.relay._find_binary = lambda: make_fake(tmp_path)
    srv = UIServer(c, port=0)
    threading.Thread(target=srv.httpd.serve_forever, daemon=True).start()
    try:
        def call(path, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=15)
            conn.request("GET" if body is None else "POST", path,
                         body=None if body is None else json.dumps(body), headers={"X-Token": srv.token})
            r = conn.getresponse()
            out = (r.status, json.loads(r.read()))
            conn.close()
            return out
        code, st = call("/api/relay")
        assert code == 200 and st["status"]["state"] == "stopped"
        code, err = call("/api/relay/start", {"or_port": free_port()})
        assert code == 400 and "checklist" in err["error"]
        code, st = call("/api/relay/start", {"checklist": ALL_TICKED, "or_port": free_port()})
        assert code == 200 and st["status"]["state"] in ("starting", "running")
        code, st = call("/api/relay/stop", {})
        assert code == 200 and st["status"]["state"] == "stopped"
        code, a = call("/api/tor/dns/addresses")
        assert code == 200 and isinstance(a["addresses"], list)
        code, r = call("/api/tor/dns/test", {})
        assert code == 200 and r["ok"] is False and "off" in r["error"]
    finally:
        c.relay.stop()
        srv.httpd.shutdown()

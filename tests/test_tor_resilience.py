"""Tor must connect with a country on the avoid list (the US by default) and recover by itself, never by loosening the list."""
import io
import json
import threading
import time

import pytest

from legalprivacy import geoban, tormanager
from legalprivacy.events import EventLog
from legalprivacy.tormanager import TorManager, bridge_refusal, fetch_bridges_for_country

US_IP, DE_IP = "146.57.248.225", "212.83.43.95"
SNOW = ("snowflake 192.0.2.3:80 2B280B23E1107BB62ABFC40DDCC8824814F80A72 fingerprint=2B280B23E1107BB62ABFC40DDCC8824814F80A72 "
        "url=https://example.cdn/ fronts=a.example,b.example utls-imitate=hellorandomizedalpn")
WEBT = "webtunnel [2001:db8:e673:640c::1]:443 985302D69D7D0284CE24A22DCFD451EE239B082F url=https://example.com/x ver=0.0.7"
OBFS_US = f"obfs4 {US_IP}:22 10A6CD36A537FCE513A322361547444B393989F0 cert=abc iat-mode=0"
OBFS_DE = f"obfs4 {DE_IP}:443 {'C' * 40} cert=abc iat-mode=0"
MEEK = "meek_lite 192.0.2.20:80 url=https://meek.example/ front=www.example.com utls=HelloRandomizedNoALPN"


def _ip(s):
    a, b, c, d = map(int, s.split("."))
    return ((a * 256 + b) * 256 + c) * 256 + d


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path / "home"))
    tormanager._geoip_cache.clear()
    tor = tmp_path / "bundle" / "tor"
    (tor / "pluggable_transports").mkdir(parents=True)
    (tor / "tor").write_text("")
    (tmp_path / "bundle" / "data").mkdir()
    (tmp_path / "bundle" / "data" / "geoip").write_text(
        f"# test\n{_ip(US_IP)},{_ip(US_IP) + 255},US\n{_ip(DE_IP)},{_ip(DE_IP) + 255},DE\n")
    (tor / "pluggable_transports" / "pt_config.json").write_text(json.dumps({
        "pluggableTransports": {"lyrebird": "ClientTransportPlugin meek_lite,obfs4,webtunnel exec ${pt_path}lyrebird",
                                "snowflake": "ClientTransportPlugin snowflake exec ${pt_path}lyrebird"},
        "bridges": {"obfs4": [OBFS_US, OBFS_DE], "snowflake": [SNOW], "meek": [MEEK]}}))
    return tmp_path


def _tm(bundle, **kw):
    tm = TorManager(EventLog(), auto_install=False, **{"exclude_nodes": ["{us}"], **kw})
    tm.geoban = False
    tm.binary = str(bundle / "bundle" / "tor" / "tor")
    tm.socks_port, tm.control_port, tm.cookie_path = 19050, 19051, str(bundle / "cookie")
    return tm


def _geo(bundle):
    return bundle / "bundle" / "data" / "geoip"


def test_snowflake_meek_and_webtunnel_placeholders_are_never_refused_by_a_country_exclusion(bundle):
    for line in (SNOW, MEEK, WEBT):
        assert bridge_refusal(line, {"us"}, [], set(), _geo(bundle)) is None


def test_bridges_in_an_avoided_country_range_or_identity_are_left_out(bundle):
    import ipaddress
    assert "{us}" in bridge_refusal(OBFS_US, {"us"}, [], set(), _geo(bundle))
    assert bridge_refusal(OBFS_DE, {"us"}, [], set(), _geo(bundle)) is None
    assert "in 212.0.0.0/8" in bridge_refusal(OBFS_DE, set(), [ipaddress.ip_network("212.0.0.0/8")], set(), _geo(bundle))
    assert "avoid list" in bridge_refusal(OBFS_DE, set(), [], {"C" * 40}, _geo(bundle))


def test_torrc_keeps_the_us_strictly_excluded_and_lets_placeholder_bridges_through(bundle):
    tm = _tm(bundle, bridge_mode="snowflake")
    text = tm._write_torrc(bundle / "data").read_text()
    excl = text.split("ExcludeNodes ", 1)[1].splitlines()[0].split(",")
    assert "{us}" in excl and "StrictNodes 1" in text
    assert "GeoIPExcludeUnknown 0" in text                       # Tor's 'auto' would refuse the Snowflake bridge
    assert "Bridge " + SNOW in text


def test_without_a_country_tors_own_unknown_handling_is_left_alone(bundle):
    text = _tm(bundle, exclude_nodes=["A" * 40]).\
        _write_torrc(bundle / "data").read_text()
    assert "GeoIPExcludeUnknown" not in text


def test_relays_with_no_known_country_are_excluded_one_by_one(bundle, monkeypatch):
    class G:
        unknown_country = ["D" * 40]
        def tor_excludes(self): return []
    monkeypatch.setattr(geoban, "shared", lambda: G())
    tm = _tm(bundle)
    tm.geoban = True
    assert "$" + "D" * 40 in tm._write_torrc(bundle / "data").read_text().split("ExcludeNodes ", 1)[1].splitlines()[0]


def test_system_tor_uses_both_country_files_and_filters_bridges_before_launch(bundle):
    tm = _tm(bundle, bridge_mode="custom", bridges=[OBFS_US, OBFS_DE])
    prefix = bundle / "usr"
    (prefix / "bin").mkdir(parents=True)
    tm.binary = str(prefix / "bin" / "tor")
    data = prefix / "share" / "tor"
    data.mkdir(parents=True)
    (data / "geoip").write_bytes(_geo(bundle).read_bytes())
    (data / "geoip6").write_text("# IPv6 test data\n")
    text = tm._write_torrc(bundle / "data").read_text()
    assert f'GeoIPFile "{data.resolve().as_posix()}/geoip"' in text
    assert f'GeoIPv6File "{data.resolve().as_posix()}/geoip6"' in text
    assert "Bridge " + OBFS_DE in text and US_IP not in text


def test_bundle_keeps_its_own_country_files_when_both_layouts_exist(bundle):
    system = bundle / "bundle" / "share" / "tor"
    system.mkdir(parents=True)
    (system / "geoip").write_text("# not the bundle\n")
    assert _tm(bundle)._bundle_data() == _geo(bundle).resolve().parent


def test_only_usable_obfs4_bridges_go_into_the_torrc(bundle):
    tm = _tm(bundle, bridge_mode="obfs4")
    text = tm._write_torrc(bundle / "data").read_text()
    assert "Bridge " + OBFS_DE in text and US_IP not in text


def test_ladder_skips_a_way_whose_bridges_are_all_ruled_out(bundle):
    tm = _tm(bundle, bridge_mode="off", bridges=[OBFS_US])
    assert tm.ladder() == ["off", "obfs4", "snowflake", "meek"]          # 'custom' (only a US bridge) is skipped
    assert _tm(bundle, bridge_mode="obfs4", bridge_auto=False).ladder() == ["obfs4"]


def test_recovery_walks_the_ladder_then_resets_everything_and_never_touches_the_avoid_list(bundle, monkeypatch):
    tm = _tm(bundle, bridge_mode="obfs4")
    starts, wipes = [], []
    monkeypatch.setattr(tm, "stop", lambda: None)
    monkeypatch.setattr(tm, "_wipe_state", lambda: wipes.append(1))

    def fake_start():
        tm.started_at = time.time() + len(starts)
        starts.append(tm.bridge_mode)
    monkeypatch.setattr(tm, "start", fake_start)
    tm.MAX_BACKOFF = tm.RETRY_DELAY = 0
    tm.started_at = 1.0
    for _ in range(5):
        before = len(starts)
        tm._recover("stuck")
        deadline = time.time() + 5
        while len(starts) == before and time.time() < deadline:
            time.sleep(0.02)
    assert starts == ["off", "snowflake", "meek", "obfs4", "off"]       # after the last way: a full reset, then again
    assert wipes == [1] and tm.exclude_nodes == ["{us}"]


def test_a_stop_you_asked_for_ends_recovery(bundle):
    tm = _tm(bundle)
    tm._stop_evt.set()
    tm._recover("stuck")
    assert tm._recovering is None


def test_the_bridge_in_use_is_named_from_tors_guard_list(bundle):
    tm = _tm(bundle, bridge_mode="obfs4")
    tm.state = "ready"
    tm.bridge_in_use = tm._bridge_now(f"${'C' * 40}~bridge up\n$10A6CD36A537FCE513A322361547444B393989F0~x down")
    assert tm.bridge_in_use["transport"] == "obfs4" and tm.bridge_in_use["country"] == "de"
    assert tm.bridge_label().startswith(f"obfs4 {DE_IP}:443, DE, CCCCCCCC")
    tm.bridge_mode = "snowflake"
    tm.bridge_in_use = tm._bridge_now("$2B280B23E1107BB62ABFC40DDCC816EB173884A7~x up\n"
                                      "$2B280B23E1107BB62ABFC40DDCC8824814F80A72~flakey up")
    assert tm.bridge_label().startswith("snowflake via the snowflake network, 2B280B23") and "automatically" in tm.bridge_label()
    assert _tm(bundle, bridge_mode="off").bridge_label() == "none (direct)"


class _Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def test_bridge_service_names_the_country_and_falls_back_to_its_defaults():
    calls = []

    def opener(req, timeout=0):
        calls.append(req.full_url)
        if req.full_url.endswith("/settings"):
            return _Resp(json.dumps({"settings": [], "country": "us"}).encode())
        return _Resp(json.dumps({"settings": [{"bridges": {"type": "obfs4", "source": "builtin",
                                                           "bridge_strings": [OBFS_DE]}}]}).encode())
    got = fetch_bridges_for_country("", opener=opener)
    assert got["country"] == "us" and got["source"] == "defaults" and got["sets"][0]["lines"] == [OBFS_DE]
    assert calls[1].endswith("/defaults")


def test_bridge_service_errors_are_reported_not_mistaken_for_no_bridges():
    def opener(req, timeout=0):
        return _Resp(json.dumps({"errors": [{"code": 406, "detail": "Country not found"}]}).encode())
    with pytest.raises(RuntimeError, match="Country not found"):
        fetch_bridges_for_country("zz", opener=opener)


def test_relay_list_records_relays_with_no_country(tmp_path):
    g = geoban.GeoBan(path=tmp_path / "g.json")
    data = {"relays": [{"fingerprint": "A" * 40, "or_addresses": ["20.0.0.5:9001"], "country": "de"},
                       {"fingerprint": "E" * 40, "or_addresses": ["20.0.0.6:9001"]}]}
    g.update_relays(opener=lambda *a, **k: _Resp(json.dumps(data).encode()))
    assert g.unknown_country == ["E" * 40]
    assert geoban.GeoBan(path=tmp_path / "g.json").unknown_country == ["E" * 40]


def test_tors_repeated_bridge_refusal_is_logged_once(bundle):
    tm = _tm(bundle)
    lines = [f"Nov 27 01:18:{i:02d}.000 [warn] Not using bridge at [scrubbed]: it is in ExcludeNodes.\n" for i in range(50)]
    lines.append("Nov 27 01:19:00.000 [notice] Bootstrapped 100% (done): Done\n")

    class P:
        stdout = iter(lines)
        def wait(self): return 0
    tm._proc = None                                   # an old process: its exit is not a failure
    tm._pump_output(P())
    msgs = [e["message"] for e in tm.log.since(0)]
    assert sum("Not using bridge" in m for m in msgs) == 1 and tm._refused_n == 50
    assert any("Bootstrapped 100%" in m for m in msgs)


def test_an_unexpected_tor_exit_auto_recovers(bundle, monkeypatch):
    tm = _tm(bundle, bridge_mode="off", bridge_auto=False)
    tm.started_at, tm.state = 100.0, "ready"              # Tor was up, then the process died
    recovered = []
    monkeypatch.setattr(tm, "_recover", lambda why, *a: recovered.append(why))

    class P:
        stdout = iter(["Nov 27 [notice] Bootstrapped 100% (done): Done"])
        def wait(self): return -2                         # killed by a signal, as in the report

    tm._proc = p = P()                                    # make the pumped proc the current one
    tm._pump_output(p)
    assert tm.state == "error" and recovered == ["Tor exited with code -2"]


def test_a_requested_stop_does_not_trigger_recovery(bundle, monkeypatch):
    tm = _tm(bundle)
    tm._stop_evt.set()                                    # the user asked Tor to stop
    recovered = []
    monkeypatch.setattr(tm, "_recover", lambda *a, **k: recovered.append(1))

    class P:
        stdout = iter([])
        def wait(self): return 0

    tm._proc = p = P()
    tm._pump_output(p)
    assert recovered == [] and tm.state != "error"


def test_recover_restarts_tor_after_an_exit(bundle, monkeypatch):
    tm = _tm(bundle, bridge_mode="off", bridge_auto=True)    # ladder has several ways, so the first retry is quick
    tm.RETRY_DELAY = 0
    tm.started_at = 100.0
    started = []
    monkeypatch.setattr(tm, "stop", lambda: None)
    monkeypatch.setattr(tm, "_wipe_state", lambda: None)
    monkeypatch.setattr(tm, "start", lambda: started.append(1))
    tm._recover("Tor exited with code -2")
    deadline = time.time() + 5
    while not started and time.time() < deadline:
        time.sleep(0.02)
    assert started == [1] and tm.exclude_nodes == ["{us}"]        # recovered without touching the avoid list


def test_tor_log_names_a_built_in_bridge_instead_of_its_reserved_address():
    from legalprivacy.tormanager import _name_transport_only
    out = _name_transport_only("Problem bootstrapping. Stuck at 10%: handshaking (proxy). (192.0.2.18:80)", "meek")
    assert "192.0.2" not in out and "built-in meek bridge" in out


def test_the_ladder_resets_tor_and_tries_the_next_way_before_the_alarm():
    from legalprivacy import keepalive as K
    assert K.TOR_RESET_AT < K.TOR_ALARM_AT and K.TOR_RESTART_AT < K.TOR_RESET_AT

def test_watchdog_tries_newnym_then_recovers_when_circuits_die_post_ready(bundle, monkeypatch):
    """After connecting, if circuits stay at 0 (SOCKS failures, dead bridge), try NEWNYM first, then recover."""
    tm = _tm(bundle, bridge_mode="off", bridge_auto=True)
    tm.POST_READY_DEAD_SECS = 0
    tm.NEWNYM_GRACE_SECS = 0
    tm.RETRY_DELAY = 0
    tm._CHECK_SECS = 0.05    # fast poll so the test doesn't take 10 s
    tm.started_at = time.time()
    tm.state = "ready"
    tm.stats["circuits_built"] = 0

    newnyms, recovered = [], []
    monkeypatch.setattr(tm, "new_identity", lambda **k: newnyms.append(k) or True)
    monkeypatch.setattr(tm, "_recover", lambda why, *a, **k: recovered.append(why))

    # Run the watchdog for this started_at
    t = threading.Thread(target=tm._watchdog, args=(tm.started_at,), daemon=True)
    t.start()
    deadline = time.time() + 5
    while not recovered and time.time() < deadline:
        time.sleep(0.02)
    tm._stop_evt.set()
    t.join(timeout=2)
    assert newnyms == [{"spare_browser": False}], "NEWNYM should be tried before recovery, even with Tor Browser open"
    assert recovered and "circuits" in recovered[0]
def test_sharing_with_tor_browser_skips_a_new_identity_only_while_tor_browser_is_really_open(monkeypatch):
    from legalprivacy import torbrowser
    t = TorManager(EventLog(), auto_install=False, share_browser=True)
    monkeypatch.setattr(torbrowser, "running", lambda for_people_only=False: False)
    assert t.browser_open() is False          # sharing is just a setting: nothing open, nothing to protect
    monkeypatch.setattr(torbrowser, "running", lambda for_people_only=False: for_people_only)
    assert t.browser_open() is True
    assert t.new_identity() is False          # a Tor Browser someone is using: Tor's signal spares its circuits


def test_a_new_identity_is_never_skipped_the_noise_gets_new_logins_when_tor_browser_is_open():
    from types import SimpleNamespace

    from legalprivacy.controller import Controller
    resets, log = [], EventLog()
    tor = SimpleNamespace(new_identity=lambda spare_browser=True: not spare_browser, browser_open=lambda: True)
    ctl = SimpleNamespace(tor=tor, log=log, _reset_tor_lanes=lambda: resets.append(1))
    assert Controller.new_identity(ctl) is False              # Tor's signal spared Tor Browser's circuits...
    assert resets == [1]                                      # ...but the noise got new logins and a new browser
    msgs = [e["message"] for e in log.since(0)]
    assert any("New identity for the noise" in m for m in msgs) and not any("skipped" in m for m in msgs)
    assert Controller.new_identity(ctl, spare_browser=False) is True    # the New identity button always sends it


def test_every_tor_fix_gives_the_noise_tor_lane_a_fresh_start():
    from types import SimpleNamespace

    from legalprivacy.controller import Controller
    resets = []
    lane = SimpleNamespace(name="tor", transport=SimpleNamespace(reconnect=lambda: resets.append(1) or True))
    other = SimpleNamespace(name="clearnet", transport=SimpleNamespace(reconnect=lambda: resets.append(2) or True))
    ctl = SimpleNamespace(runner=SimpleNamespace(lanes=[lane, other]), log=EventLog())
    Controller._reset_tor_lanes(ctl)
    assert resets == [1]                      # only the Tor lane: clearnet is left alone


def test_switching_bridges_on_by_itself_keeps_your_choice_and_does_not_start_tor_over_without_them(tmp_path, monkeypatch):
    """Bridges switched on by the trouble handler are for this run only. Overwriting your saved choice in the manager made
    the next tor_manager() call (Test Tor, any restart of the noise) see changed settings and start a new Tor without the
    bridges, so a Tor that needed bridges kept losing them."""
    import os
    from types import SimpleNamespace

    from legalprivacy.controller import Controller
    c = Controller(os.path.join(str(tmp_path), "config.yaml"))
    c._tor_cfg().bridge_mode = "off"                       # you chose to connect directly
    monkeypatch.setattr(c, "anon_os", lambda: None)
    tm = c.tor_manager()
    restarts = []
    monkeypatch.setattr(tm, "restart", lambda: restarts.append(tm.bridge_mode))
    monkeypatch.setattr(tm, "browser_open", lambda: False)
    tm.state = "ready"
    lane = SimpleNamespace(name="tor", last_error="Can't reach the introduction point",
                           transport=SimpleNamespace(reconnect=lambda: True))
    c.runner = SimpleNamespace(lanes=[lane])
    c._tor_trouble(1)
    assert restarts == ["obfs4"]                           # restarted on the bridges
    assert tm.configured_bridge_mode == "off"              # your choice is untouched
    assert c.tor_manager() is tm                           # so nothing starts Tor over again without the bridges


def test_waiting_for_ports_returns_at_once_when_they_are_free_and_gives_up_when_they_are_not():
    import socket
    import time
    from legalprivacy import tormanager as tmod
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        busy = s.getsockname()[1]
        t0 = time.time()
        tmod.TorManager._wait_ports_free([busy], 0.6)          # held: waits out the time, then carries on
        assert 0.5 <= time.time() - t0 < 3
    t0 = time.time()
    tmod.TorManager._wait_ports_free([busy], 5.0)             # now free: no waiting
    assert time.time() - t0 < 1


def test_change_bridge_type_picks_a_different_way(tmp_path, monkeypatch):
    from legalprivacy import tormanager as tmod
    from legalprivacy.events import EventLog
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    tm = tmod.TorManager(EventLog())
    monkeypatch.setattr(tm, "ladder", lambda: ["off", "obfs4", "snowflake"])
    monkeypatch.setattr(tm, "stop", lambda: None)
    monkeypatch.setattr(tm, "start", lambda: None)
    monkeypatch.setattr(tmod.time, "sleep", lambda s: None)
    for cur, want in (("off", "obfs4"), ("obfs4", "snowflake"), ("snowflake", "off")):
        tm.bridge_mode = cur
        assert tm.change_bridge_type() == want
    monkeypatch.setattr(tm, "ladder", lambda: ["off"])
    tm.bridge_mode = "off"
    assert tm.change_bridge_type() == "off"


def test_the_tor_check_tries_duckduckgo_and_the_tor_project_first():
    from legalprivacy.controller import Controller
    c = Controller.__new__(Controller)
    for _ in range(5):
        top = Controller._probe_sites(c)[:4]
        assert {n for n, _u in top} == set(Controller._PROBE_FIRST) and all(u.startswith("http://") for _n, u in top)

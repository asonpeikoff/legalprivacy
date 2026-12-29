"""The torrc preview shown in the relay card (nothing is saved or started)."""
import pytest


@pytest.fixture()
def ctl(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    from legalprivacy.controller import Controller
    return Controller(str(tmp_path / "config.yaml"))


@pytest.mark.parametrize("rate,expected", [
    ("5Mbit", 655360), ("500 KBytes", 512000), ("1 megabyte", 1024**2), ("75KiB", 75 * 1024),
    ("1 MB", 1024**2), ("1 mb", 1024**2), ("1 GB", 1024**3), ("1 gb", 1024**3), ("1048576", 1024**2),
    ("8 mib", 1024**2), ("8 Mib/s", 1024**2), ("1 MiB", 1024**2), ("1 GiB/s", 1024**3),
    ("25 Mbps", 25_000_000 // 8), ("25 mb/s", 25_000_000 // 8), ("1 MB/s", 1_000_000),
    (".5 Gbps", 500_000_000 // 8), ("1.25 GBps", 1_250_000_000), ("0.1 MBytes", 104857),
])
def test_speed_units_resolve_to_whole_bytes_per_second(rate, expected):
    from legalprivacy.relay import bandwidth_bytes
    assert bandwidth_bytes(rate) == expected


def test_both_tor_limits_use_the_speed_shown_in_the_preview(ctl):
    r = ctl.relay_preview({"bandwidth_rate": "25 Mbps"})
    assert r["error"] is None
    for field in ("RelayBandwidthRate", "RelayBandwidthBurst"):
        assert f"{field} {25_000_000 // 8}" in r["torrc"].splitlines()
    assert "25 Mbps" in r["estimate_text"]


@pytest.mark.parametrize("bad", ["1 MB/secjunk", "1 Mbps\nExitRelay 1", "1 MiB\n", "1\n2", "0", None, True,
                                 "NaN", "75 KB/s", "2 GiB", "10e6", "9" * 200, "1.2.3 MB"])
def test_bad_units_or_limits_do_not_change_the_saved_speed(ctl, bad):
    from legalprivacy.config import ConfigError
    r = ctl.relay_preview({"bandwidth_rate": bad})
    assert r["error"] and not r["torrc"]
    with pytest.raises(ConfigError, match="speed"):
        ctl.relay_start({"bandwidth_rate": bad})
    assert ctl.profile.relay.bandwidth_rate == "5Mbit"


def test_preview_follows_the_unsaved_settings(ctl):
    r = ctl.relay_preview({"mode": "bridge", "or_port": 9443, "bandwidth_mb": 2, "nickname": "abc"})
    assert r["error"] is None
    assert "ORPort 9443" in r["torrc"] and "BridgeRelay 1" in r["torrc"] and "RelayBandwidthRate 2 MBytes" in r["torrc"]
    assert "ExitPolicy accept" not in r["torrc"] and r["torrc"].endswith("ExitPolicy reject6 *:*\n")
    assert ctl.profile.relay.or_port == 9001                  # nothing was saved


@pytest.mark.parametrize("bad", [{"nickname": "a\nExitRelay 1"}, {"mode": "exit"},
                                 {"or_port": 80}, {"or_port": "abc"}, {"bandwidth_mb": 0}, {"bandwidth_mb": "1\n2"}])
def test_preview_explains_invalid_settings(ctl, bad):
    r = ctl.relay_preview(bad)
    assert r["torrc"] == "" and r["error"]

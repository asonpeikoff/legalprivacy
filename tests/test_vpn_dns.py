import pytest

from legalprivacy import dnsplan, leakcheck, vpndns
from legalprivacy.timing import about


@pytest.mark.parametrize("ip,name", [
    ("103.86.96.100", "NordVPN"), ("162.252.172.57", "Surfshark"), ("194.242.2.4", "Mullvad"),
    ("2a07:e340:0::9", "Mullvad"), ("198.245.51.147", "IVPN"),
])
def test_public_resolvers_are_known_with_or_without_a_vpn(ip, name):
    assert vpndns.provider_of(ip, False) == name
    assert dnsplan.describe_ip(ip) == f"{name}'s resolver"


@pytest.mark.parametrize("ip,name", [
    ("10.2.0.1", "Proton VPN"), ("10.64.0.1", "Mullvad"), ("10.0.0.242", "Private Internet Access"),
    ("172.16.0.1", "IVPN"), ("10.255.255.3", "Windscribe"),
])
def test_private_resolvers_count_only_while_a_vpn_is_seen(ip, name):
    assert vpndns.provider_of(ip, True) == name
    assert vpndns.provider_of(ip, False) is None


def test_advice_and_status():
    assert vpndns.assess(["192.168.1.1", "not an ip"], []) is None
    assert vpndns.assess(["10.2.0.1"], ["proton0"])["status"] == "ok"
    mixed = vpndns.assess(["127.0.0.53", "10.2.0.1", "192.168.1.1"], ["proton0"])
    assert mixed["status"] == "info" and "192.168.1.1" in mixed["detail"]
    off = vpndns.assess(["103.86.96.100"], [])
    assert off["status"] == "bad" and "Connect NordVPN" in off["advice"]
    assert vpndns.assess(["103.86.96.100"], [], "Some Host", "host")["status"] == "info"
    assert vpndns.assess(["194.242.2.2"], [])["status"] == "info"       # public encrypted service, fine without the VPN
    other = vpndns.assess(["103.86.96.100"], ["tun0"], "Mullvad VPN AB", "vpn")
    assert other["status"] == "info" and "Mullvad" in other["advice"]


def test_leak_check_scores_it():
    real = {"ip": "103.86.96.100", "label": "NordVPN", "flags": ["your network"]}
    good = leakcheck.build_checks({"system_real": real, "vpn_dns": vpndns.assess([real["ip"]], ["nordlynx"])})
    assert {c["id"]: c["status"] for c in good}["vpndns"] == "ok"
    assert {c["id"]: c["status"] for c in good}["realdns"] == "ok"
    bad = leakcheck.build_checks({"system_real": real, "vpn_dns": vpndns.assess([real["ip"]], [])})
    assert {c["id"]: c["status"] for c in bad}["vpndns"] == "bad"


def test_waits_are_random_within_range():
    got = {about(10) for _ in range(50)}
    assert len(got) > 1 and all(7 <= x <= 13 for x in got)

import random
import socket
from types import SimpleNamespace

import pytest

from legalprivacy import dnsplan, leakcheck, nettools, vpndns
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
    assert vpndns.assess(["198.245.51.147"], [])["status"] == "info"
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


def test_a_mesh_network_or_an_unconfirmed_vpn_is_not_called_safe():
    assert vpndns.assess(["103.86.96.100"], ["tailscale0"], "Comcast Cable")["status"] == "bad"
    assert vpndns.assess(["172.16.0.1"], ["tailscale0"]) is None                      # a home router, not IVPN
    d = vpndns.assess(["103.86.96.100"], ["tun0"], "Comcast Cable")                   # a work VPN, say
    assert d["status"] == "info" and "Comcast Cable" in d["detail"]
    assert vpndns.assess(["103.86.96.100"], ["nordlynx"], "Comcast Cable")["status"] == "ok"
    assert vpndns.assess(["103.86.96.100"], ["tun0"], "unknown")["status"] == "ok"


def test_encrypted_lookups_and_owners_under_another_name():
    assert vpndns.assess(["194.242.2.2"], [])["status"] == "ok"                       # Mullvad's only answer encrypted
    assert vpndns.assess(["103.86.96.100"], [], encrypted=True)["status"] == "ok"
    assert vpndns.assess(["194.242.2.2", "8.8.8.8"], [])["status"] == "info"
    d = vpndns.assess(["103.86.96.100"], ["wg0"], "31173 Services AB", "vpn")         # Mullvad's network
    assert d["status"] == "info" and "Mullvad" in d["detail"]


@pytest.mark.parametrize("org,host,kind", [
    ("AS5650 Frontier Communications", "static.dllstx.fios.frontier.net", None), ("AS1 Olympia Fiber", "", None),
    ("AS1 Utopia Networks", "", None), ("AS1 Some ISP", "node1.tier.net", "host"), ("AS1 PIA Inc", "", "vpn"),
    ("AS1 Host", "us1.expressvpn.example", "vpn"), ("AS62371 Proton AG", "", "vpn"), ("AS9009 M247 Europe SRL", "", "host"),
])
def test_a_vpn_company_is_matched_by_whole_words(org, host, kind):
    assert nettools.vpn_provider({"org": org, "hostname": host})[0] == kind


def test_macos_built_in_tunnels_are_not_a_vpn(monkeypatch):
    psutil = pytest.importorskip("psutil")
    from types import SimpleNamespace as N
    up, down = N(isup=True), N(isup=False)
    monkeypatch.setattr(psutil, "net_if_stats", lambda: {"utun0": up, "utun4": up, "wg0": down, "en0": up, "NordLynx": up})
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: {"utun0": [N(family=socket.AF_INET6)], "utun4": [N(family=socket.AF_INET)]})
    assert nettools.vpn_interfaces() == ["utun4", "NordLynx"]


def test_a_dns_check_says_it_is_checking_before_its_thread_runs(monkeypatch):
    started = []
    monkeypatch.setattr(dnsplan.threading, "Thread", lambda **k: SimpleNamespace(start=lambda: started.append(k["name"])))
    plan = dnsplan.DnsPlan(random.Random(1), SimpleNamespace(resolvers=[]))
    plan.check_async()
    plan.check_async()                                 # already on its way: not twice
    assert plan.checking and started == ["dns-check"]

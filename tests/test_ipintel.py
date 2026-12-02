import struct

from legalprivacy import gui_logic as L
from legalprivacy import ipintel, leakcheck, nettools
from legalprivacy.keepalive import KeepAlive


def _answer(qid, txt):
    head = struct.pack(">HHHHHH", qid, 0x8180, 1, 1, 0, 0)
    q = b"\x01x\x00" + struct.pack(">HH", 16, 1)
    rd = bytes([len(txt)]) + txt.encode()
    return head + q + b"\xc0\x0c" + struct.pack(">HHIH", 16, 1, 60, len(rd)) + rd


def _ask(table):
    def ask(ip, packet):
        qid = struct.unpack(">H", packet[:2])[0]
        name = []
        i = 12
        while packet[i]:
            name.append(packet[i + 1:i + 1 + packet[i]].decode())
            i += 1 + packet[i]
        return _answer(qid, table[".".join(name)])
    return ask


def test_owner_and_flags():
    ipintel._cache.clear()
    ask = _ask({"4.3.2.73.origin.asn.cymru.com": "7922 | 73.0.0.0/8 | US | arin | 2005-07-01",
                "AS7922.asn.cymru.com": "7922 | US | arin | 1997-02-14 | COMCAST-7922, US"})
    d = ipintel.describe("73.2.3.4", my_asn="7922", ask=ask)
    assert d["asn"] == "7922" and d["cc"] == "US" and "COMCAST-7922" in d["label"]
    assert "your network" in d["flags"]


def test_government_by_name():
    assert ipintel.is_gov_name("DNIC-AS-00749 - DoD Network Information Center, US")
    assert not ipintel.is_gov_name("COMCAST-7922, US")
    assert ipintel.owner("192.168.1.1") == {"ip": "192.168.1.1", "private": True}


def test_dns_lines_show_real_resolver_not_lan():
    dns = {"system": [{"ip": "192.168.1.1"}],
           "system_real": {"ip": "75.75.75.75", "label": "COMCAST-7922 (AS7922, US)", "flags": ["your network"]},
           "public": {"ip": "73.2.3.4", "label": "COMCAST-7922 (AS7922, US)"}}
    lines = L.real_dns_lines(dns)
    assert lines[0].startswith("Your normal DNS really ends at 75.75.75.75") and "via 192.168.1.1" in lines[0]
    assert "your own provider" in lines[0] and "73.2.3.4" in lines[1]


def test_checks_flag_isp_resolver_and_score():
    f = {"running": True, "system_resolvers": [{"ip": "192.168.1.1"}], "ipv6": {"global": True, "temporary": False},
         "system_real": {"ip": "75.75.75.75", "label": "Comcast", "flags": ["your network"]},
         "public": {"ip": "73.2.3.4", "label": "Comcast"}, "dns": {"mode": "system"}}
    checks = {c["id"]: c for c in leakcheck.build_checks(f)}
    assert checks["realdns"]["status"] == "bad" and checks["ipv6"]["status"] == "bad"
    assert "sysdns" not in checks
    sm = leakcheck.summarize(list(checks.values()))
    assert sm["score"] == 33 and sm["headline"].startswith("Privacy score 33/100")


def test_ipv6_privacy(tmp_path):
    p = tmp_path / "if6"
    p.write_text("fe800000000000000000000000000001 02 40 20 80 eth0\n"
                 "20010db8000000000000000000000001 02 40 00 00 eth0\n")
    assert nettools.ipv6_privacy(str(p)) == {"global": True, "temporary": False}
    p.write_text(p.read_text() + "20010db8000000001111111111111111 02 40 00 01 eth0\n")
    assert nettools.ipv6_privacy(str(p))["temporary"] is True


class _Log:
    def __init__(self):
        self.lines = []

    def warn(self, *a):
        self.lines.append(a)

    info = warn


def test_alarm_when_tor_shows_real_ip():
    ctl = type("C", (), {"log": _Log(), "tor": None, "runner": None})()
    ka = KeepAlive(ctl)
    tm = type("T", (), {"socks_addr": "127.0.0.1:9050"})()
    same = lambda timeout=15, proxies=None: {"ip": "73.2.3.4", "is_tor": False}  # noqa: E731
    ka._ip_check(tm, lookup=same)
    a = ka.alarm()
    assert a["kind"] == "ip" and "73.2.3.4" in a["message"]
    assert L.run_status({"running": False, "alarm": a})[1] == "Stopped"
    hidden = lambda timeout=15, proxies=None: {"ip": "5.6.7.8" if proxies else "73.2.3.4", "is_tor": bool(proxies)}  # noqa: E731
    ka._ip_check(tm, lookup=hidden)
    assert ka.ip_exposed is None

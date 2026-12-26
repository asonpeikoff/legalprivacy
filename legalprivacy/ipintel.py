"""Who runs an IP address, and is it someone you would not want seeing your traffic?

`owner(ip)` asks Team Cymru's free IP-to-ASN service (https://www.team-cymru.com/ip-asn-mapping) over DNS, the way
`dig TXT 4.3.2.1.origin.asn.cymru.com` does. The questions go over DNS over TLS to Quad9 (falling back to Cloudflare),
so nobody on the path sees which address you asked about. Answers are cached for a day.

`judge(ip, owner, my_asn)` flags an address that belongs to a government network (the same list geoban.py avoids, plus
networks whose registered name says so) or to the same network as your own public address (your ISP, or your VPN).

`public_ip()` is your address as the internet sees it, from the Tor Project's check page (the same one the Tor test uses).
"""
from __future__ import annotations

import ipaddress
import random
import struct
import threading
import time

from .timing import about

TXT = 16
RESOLVERS = ("9.9.9.9", "149.112.112.112", "1.1.1.1", "1.0.0.1")
TTL = 24 * 3600
CHECK_URL = "https://check.torproject.org/api/ip"     # {"IsTor": bool, "IP": "..."}
# registered network names that mean a government (matched as whole words, case-insensitive)
GOV_WORDS = ("dod", "dnic", "disa", "usaf", "army", "navy", "usmc", "military", "defense", "defence", "government",
             "federal", "gov", "usg", "dhs", "nsa", "fbi", "ministry")

_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()


def _query(name: str, qid: int) -> bytes:
    head = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    q = b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.split(".") if p) + b"\x00"
    return head + q + struct.pack(">HH", TXT, 1)


def _skip_name(data: bytes, i: int) -> int:
    while i < len(data):
        n = data[i]
        if n == 0:
            return i + 1
        if n & 0xC0 == 0xC0:
            return i + 2
        i += 1 + n
    raise ValueError("truncated name")


def parse_txt(data: bytes) -> list[str]:
    """The TXT strings in a DNS answer (each record's strings joined)."""
    if len(data) < 12:
        return []
    qd, an = struct.unpack(">HH", data[4:8])
    i = 12
    for _ in range(qd):
        i = _skip_name(data, i) + 4
    out = []
    for _ in range(an):
        i = _skip_name(data, i)
        rtype, _cls, _ttl, rdlen = struct.unpack(">HHIH", data[i:i + 10])
        i += 10
        rd, i = data[i:i + rdlen], i + rdlen
        if rtype != TXT:
            continue
        parts, j = [], 0
        while j < len(rd):
            n = rd[j]
            parts.append(rd[j + 1:j + 1 + n].decode("utf-8", "replace"))
            j += 1 + n
        out.append("".join(parts))
    return out


def _udp(ip: str, packet: bytes, timeout: float | None = None) -> bytes | None:
    import socket
    fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
    with socket.socket(fam, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout or about(3))
        try:
            s.sendto(packet, (ip, 53))
            data, addr = s.recvfrom(4096)
        except OSError:
            return None
    return data if addr[0] == ip else None


def _txt(name: str, ask=None) -> list[str]:
    """Over TLS to Quad9 or Cloudflare first; if port 853 is blocked, through your own normal DNS (as your system would)."""
    from .engines import dot_query
    tries = [(ip, ask or dot_query) for ip in RESOLVERS]
    if ask is None:
        from .nettools import system_resolvers
        tries += [(ip, _udp) for ip in system_resolvers()["resolvers"]]
    for ip, fn in tries:
        qid = random.randint(0, 0xFFFF)
        data = fn(ip, _query(name, qid))
        if data and len(data) >= 12 and struct.unpack(">H", data[:2])[0] == qid:
            return parse_txt(data)
    return []


def _fields(line: str) -> list[str]:
    return [x.strip() for x in line.split("|")]


def owner(ip: str, ask=None) -> dict:
    """{"ip", "asn", "prefix", "cc", "name"} for a public address ({"ip", "private": True} for a local one,
    {"ip", "error"} when the lookup failed)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return {"ip": ip, "error": "not an IP address"}
    if not a.is_global:
        return {"ip": ip, "private": True}
    now = time.time()
    with _lock:
        hit = _cache.get(ip)
        if hit and now - hit[0] < TTL:
            return hit[1]
    if a.version == 4:
        q = ".".join(reversed(ip.split("."))) + ".origin.asn.cymru.com"
    else:
        q = ".".join(reversed(a.exploded.replace(":", ""))) + ".origin6.asn.cymru.com"
    rows = _txt(q, ask)
    if not rows:
        return {"ip": ip, "error": "no answer from the network registry"}
    f = _fields(rows[0])                                   # "7922 | 73.0.0.0/8 | US | arin | 2005-07-01"
    asn = f[0].split()[0] if f and f[0] else ""
    info = {"ip": ip, "asn": asn, "prefix": f[1] if len(f) > 1 else "", "cc": f[2] if len(f) > 2 else "", "name": ""}
    if asn:
        names = _txt(f"AS{asn}.asn.cymru.com", ask)        # "7922 | US | arin | 1997-02-14 | COMCAST-7922, US"
        if names:
            g = _fields(names[0])
            info["name"] = g[4] if len(g) > 4 else ""
    with _lock:
        _cache[ip] = (now, info)
    return info


def is_gov_name(name: str) -> bool:
    import re
    words = set(re.findall(r"[a-z]+", (name or "").lower()))
    return any(w in words for w in GOV_WORDS)


def judge(ip: str, info: dict, my_asn: str | None = None) -> list[str]:
    """Flags for an address: "government", "your network" (same network as your own public address)."""
    flags = []
    try:
        from . import geoban
        gov = bool(geoban.shared().reason(ip))
    except Exception:
        gov = False
    if gov or is_gov_name(info.get("name", "")):
        flags.append("government")
    if my_asn and info.get("asn") and info["asn"] == my_asn:
        flags.append("your network")
    return flags


def label(info: dict) -> str:
    """'Comcast Cable (AS7922, US)' style text for the UI."""
    if info.get("private"):
        return "a local address"
    if info.get("error"):
        return "owner unknown"
    name = (info.get("name") or "").rsplit(",", 1)[0].strip() or "unknown network"
    bits = [f"AS{info['asn']}" if info.get("asn") else "", info.get("cc") or ""]
    return f"{name} ({', '.join(b for b in bits if b)})" if any(bits) else name


def public_ip(timeout: float | None = None, proxies: dict | None = None) -> dict:
    """{"ip", "is_tor"} as a website sees this computer (through `proxies` if given), or {"error"}."""
    import requests
    try:
        from .transports import TOR_BROWSER_HEADERS     # a browser's headers, not "python-requests"
        j = requests.get(CHECK_URL, timeout=timeout or about(15), proxies=proxies, headers=dict(TOR_BROWSER_HEADERS)).json()
        return {"ip": j.get("IP"), "is_tor": bool(j.get("IsTor"))}
    except Exception as exc:
        return {"error": str(exc)[:160]}


def describe(ip: str, my_asn: str | None = None, ask=None) -> dict:
    """owner() plus the flags and a ready-made label."""
    info = owner(ip, ask)
    return {**info, "flags": judge(ip, info, my_asn), "label": label(info)}

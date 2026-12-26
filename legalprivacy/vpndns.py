"""Recognise VPN providers' own DNS resolvers, and say what that means.

Every address comes from the provider's own documentation (the `source` link). `tunnel` addresses are private: they
exist only inside that VPN, but a home router can use the same numbers, so they count only while a VPN is seen.
`public` addresses are recognised with or without one. Pure functions: nothing here touches the network.
Providers that publish no fixed address (ExpressVPN, AirVPN) are deliberately left out.
"""
from __future__ import annotations

import ipaddress

PROVIDERS: dict[str, dict] = {
    "NordVPN": {
        "public": ("103.86.96.100", "103.86.99.100"),
        "source": "https://support.nordvpn.com/hc/en-us/articles/19587726859793-What-are-NordVPN-DNS-server-addresses"},
    "Proton VPN": {
        "tunnel": ("10.2.0.1/32",), "source": "https://protonvpn.com/support/openwrt-wireguard"},
    "Mullvad": {
        "tunnel": ("10.64.0.1/32",),
        "public": tuple(f"194.242.2.{n}" for n in (2, 3, 4, 5, 6, 9))
        + tuple(f"2a07:e340::{n}" for n in (2, 3, 4, 5, 6, 9)),
        "source": "https://mullvad.net/en/help/dns-over-https-and-dns-over-tls",
        "tunnel_source": "https://mullvad.net/en/help/pfsense-with-wireguard"},
    "Surfshark": {
        "public": ("162.252.172.57", "149.154.159.92"),
        "source": "https://support.surfshark.com/hc/en-us/articles/360003207373-How-to-set-custom-DNS-on-a-Windows-device"},
    "Private Internet Access": {
        "tunnel": ("10.0.0.241/32", "10.0.0.242/32", "10.0.0.243/32", "10.0.0.244/32"),
        "source": "https://helpdesk.privateinternetaccess.com/hc/en-us/articles/46777085837339-Using-PIA-DNS-in-Custom-Configurations"},
    "IVPN": {
        "tunnel": ("172.16.0.1/32",) + tuple(f"10.0.254.{n}/32" for n in (*range(1, 8), *range(10, 16), *range(18, 26))),
        "public": ("198.245.51.147",),
        "source": "https://www.ivpn.net/knowledgebase/troubleshooting/what-is-the-ip-address-of-your-dns-servers/"},
    "Windscribe": {
        "tunnel": ("10.255.255.0/24",), "source": "https://windscribe.com/knowledge-base/articles/dns-leak"},
}


def provider_of(ip: str, vpn_seen: bool) -> str | None:
    """The VPN whose resolver `ip` is, or None. Private addresses count only while a VPN is seen."""
    try:
        a = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return None
    for name, p in PROVIDERS.items():
        if any(a == ipaddress.ip_address(x) for x in p.get("public", ())):
            return name
        if vpn_seen and any(a in ipaddress.ip_network(n) for n in p.get("tunnel", ())):
            return name
    return None


def assess(resolvers: list[str], vpn_interfaces: list[str], vpn_owner: str = "", owner_kind: str | None = None) -> dict | None:
    """What the computer's resolvers say when one of them belongs to a VPN company; None when none does.

    vpn_owner / owner_kind describe who owns the public address (nettools.vpn_provider). Returns
    {"provider", "ip", "status" (ok, bad or info: only ok and bad move the score), "detail", "advice", "vpn_on"}.
    """
    vpn_on = bool(vpn_interfaces) or owner_kind == "vpn"
    found = [(ip, name) for ip in resolvers if (name := provider_of(ip, vpn_on))]
    if not found:
        return None
    ip, name = found[0]
    others = []
    for x in resolvers:
        try:
            loopback = ipaddress.ip_address(x).is_loopback
        except ValueError:
            continue
        if not loopback and not provider_of(x, vpn_on):
            others.append(x)

    def out(status: str, detail: str, advice: str) -> dict:
        return {"provider": name, "ip": ip, "status": status, "detail": detail, "advice": advice, "vpn_on": vpn_on}

    seen = f"{name}'s resolver {ip}"
    other_vpn = next((n for n in PROVIDERS if owner_kind == "vpn" and n != name
                      and n.split()[0].lower() in vpn_owner.lower()), None)
    if other_vpn:
        return out("info", f"{seen}, but your public address belongs to {other_vpn}.",
                   f"Two companies now see parts of your traffic. Unless you chose that, use {other_vpn}'s own DNS.")
    if vpn_on and others:
        return out("info", f"{seen}, and also {', '.join(others)}.",
                   "Some lookups may skip the VPN. Turn on the VPN app's DNS leak protection, then run a leak test.")
    if vpn_on:
        return out("ok", f"{seen}: lookups stay inside the VPN tunnel.",
                   f"{name} can still see every name you look up; the noise helps blur which ones are yours.")
    if owner_kind == "host":
        return out("info", f"{seen}. A VPN may be running on your router, but that can't be confirmed from here.",
                   f"Check that the VPN is on. Without it, lookups to {name} can be read on the way.")
    if name in ("NordVPN", "Surfshark"):
        return out("bad", f"{seen} is set, but no VPN is seen.",
                   f"Connect {name}, or remove this DNS setting and use encrypted DNS (DoH or DoT). Plain lookups "
                   "can be read by your internet provider.")
    return out("info", f"{seen} is used without a VPN.",
               f"Make sure your system uses it over DNS over TLS or HTTPS. {name} sees every name you look up.")

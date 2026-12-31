"""Read-only signals from a VPN sharing this process's network namespace.

The VPN's firewall is the kill switch. A successful HTTP probe alone cannot route or protect traffic.
Only talk to numeric loopback, without redirects, proxies, DNS, or public IP lookups.
"""
from __future__ import annotations

import http.client
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .config import ConfigError


@dataclass(frozen=True)
class Health:
    port: int
    path: str
    name: str

    @classmethod
    def parse(cls, value: str) -> Health:
        if value == "gluetun":
            return cls(9999, "/", "Gluetun")
        m = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{1,5})(/[a-zA-Z0-9_./-]*)?", value)
        if not m or not 1 <= int(m[1]) <= 65535:
            raise ConfigError("Set VPN health to gluetun or a local address like http://127.0.0.1:9999/health.")
        return cls(int(m[1]), m[2] or "/", "VPN")

    @classmethod
    def dashboard(cls) -> Health | None:
        setting = os.environ.get("LEGALPRIVACY_VPN_HEALTH")
        return cls.parse(setting) if setting is not None else None

    def ready(self) -> bool:
        """Gluetun's health server (or equivalent) returns exactly 200 while connected."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            conn.request("GET", self.path)
            return conn.getresponse().status == 200
        except (OSError, http.client.HTTPException):
            return False
        finally:
            conn.close()


def _gluetun_port(key_file: Path) -> int | None:
    """GET only /v1/portforward. Never log the key, server response or an HTTP exception."""
    conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=2)
    try:
        key = key_file.read_text(encoding="ascii").strip()
        if not re.fullmatch(r"[!-~]{1,256}", key):
            return None
        conn.request("GET", "/v1/portforward", headers={"X-API-Key": key})
        response = conn.getresponse()
        if response.status != 200:
            return None
        body = response.read(1025)
        if len(body) > 1024:
            return None
        data = json.loads(body)
        if not isinstance(data, dict):
            return None
        # Don't guess which port belongs to this relay when other services share the VPN.
        ports = data.get("ports", [data.get("port")])
        if isinstance(ports, list) and len(ports) == 1:
            single = data.get("port", ports[0])
            if type(single) is int and single == ports[0]:
                return ports[0]
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        conn.close()
    return None


@dataclass(frozen=True)
class Forwarding:
    key_file: Path | None = None
    port_file: Path | None = None
    fixed: int | None = None

    def __post_init__(self) -> None:
        if sum(x is not None for x in (self.key_file, self.port_file, self.fixed)) > 1:
            raise ConfigError("Choose only one source for the VPN's forwarded port.")

    def read(self) -> int | None:
        """One dedicated TCP forward, or no relay. Never substitute the saved residential ORPort."""
        port = self.fixed
        if self.key_file is not None:
            port = _gluetun_port(self.key_file)
        elif self.port_file is not None:
            try:
                text = self.port_file.read_text(encoding="ascii").strip()
            except (OSError, UnicodeError):
                return None
            port = int(text) if re.fullmatch(r"[0-9]{1,5}", text) else None
        reserved = (8000, 8765, 9050, 9051, 9999, 19050, 19051, 19053, 19150)
        if type(port) is int and 1024 <= port <= 65535 and port not in reserved:
            return port
        return None

    @property
    def configured(self) -> bool:
        return any(x is not None for x in (self.key_file, self.port_file, self.fixed))

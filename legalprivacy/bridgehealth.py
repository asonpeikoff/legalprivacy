"""Bridges that no longer work are found, dropped and replaced, instead of being handed to Tor at every start.

Why this exists (Dec 2026): a webtunnel bridge saved by "Get bridges that work here" stopped working on Nov 13, when its
operator let its TLS certificate lapse. Nothing in the app dated, tested or re-checked saved bridges, so Tor was given
that dead bridge at every start for weeks, and its helper program logged "certificate has expired" in red each time.

What happens now:
  * every bridge the bridge service hands out is TESTED before it is saved: an obfs4 or plain bridge must accept a TCP
    connection, a webtunnel bridge must complete a TLS handshake whose certificate checks out (the same check its helper
    program makes). Snowflake and meek go through a broker or a CDN, so only Tor can test them;
  * where the bridges came from (the service, for which country, or typed in by you) and when is recorded;
  * while Tor runs, its log is read for a bridge that fails: a certificate that does not check out marks that bridge
    dead at once, a bridge Tor cannot reach three times in ten minutes too. A dead bridge is left out of every later
    start (a certificate failure for 7 days, an unreachable bridge for a day: it may come back);
  * bridges from the service are fetched again after 7 days, and at once when every one of them is dead.
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

REFRESH_AFTER = 7 * 86400          # bridges from the service are fetched again after this long
CERT_DEAD_FOR = 7 * 86400           # a bridge whose certificate failed is left out this long
UNREACHABLE_DEAD_FOR = 86400        # a bridge Tor could not reach (several times) is left out this long
UNREACHABLE_TIMES, UNREACHABLE_WINDOW = 3, 600
TEST_TIMEOUT = 8.0
BROKERED = ("snowflake", "meek", "meek_lite", "conjure")       # no server of its own to test: Tor tests these

_FP = re.compile(r"\b([0-9A-Fa-f]{40})\b")
_RSA_ID = re.compile(r"RSA_ID=([0-9A-Fa-f]{40})")
_URL = re.compile(r"\burl=(https?://[^\s]+)")
_CERT_FAIL = re.compile(r"(certificate has expired|failed to verify certificate|x509:|certificate is not valid|"
                        r"unknown authority)", re.I)
_EXPIRED_AT = re.compile(r"after (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)")
_UNREACHABLE = ("Proxy Client: unable", "unable to connect OR connection")


def transport_of(line: str) -> str:
    first = line.split()[0] if line.split() else ""
    return first if re.match(r"[A-Za-z_]", first) and not first[0].isdigit() and ":" not in first else "vanilla"


def fingerprint(line: str) -> str | None:
    m = _FP.search(line)
    return m.group(1).upper() if m else None


def url_host(line: str) -> str | None:
    m = _URL.search(line)
    if not m:
        return None
    from urllib.parse import urlparse
    return (urlparse(m.group(1)).hostname or "").lower() or None


def key(line: str) -> str:
    """How a bridge is known: its fingerprint, else its URL host, else the line itself."""
    return fingerprint(line) or url_host(line) or line.strip()


def describe(line: str) -> str:
    t = transport_of(line)
    host = url_host(line)
    if host:
        return f"{t} bridge at {host}"
    parts = line.split()
    addr = parts[1] if t != "vanilla" and len(parts) > 1 else (parts[0] if parts else "?")
    return f"{t} bridge {addr}"


def _address(line: str) -> tuple[str, int] | None:
    parts = line.split()
    addr = parts[1] if transport_of(line) != "vanilla" and len(parts) > 1 else (parts[0] if parts else "")
    m = re.match(r"^\[?([0-9A-Fa-f:.]+?)\]?:(\d+)$", addr)
    if not m:
        return None
    return m.group(1), int(m.group(2))


def _transport_only(host: str) -> bool:
    try:
        a = ipaddress.ip_address(host)
    except ValueError:
        return False
    return a in ipaddress.ip_network("192.0.2.0/24") if a.version == 4 else a in ipaddress.ip_network("2001:db8::/32")


def check_bridge(line: str, timeout: float = TEST_TIMEOUT, connect: Callable = socket.create_connection,
                ssl_context: ssl.SSLContext | None = None) -> tuple[bool | None, str]:
    """(True, how) if the bridge answers, (False, why) if it does not, (None, why) if only Tor can test it."""
    t = transport_of(line)
    if t in BROKERED:
        return None, "goes through a broker; Tor tests it when it connects"
    if t == "webtunnel":
        host = url_host(line)
        if not host:
            return False, "no url= in the line"
        from urllib.parse import urlparse
        port = urlparse(_URL.search(line).group(1)).port or 443
        ctx = ssl_context or ssl.create_default_context()
        try:
            with connect((host, port), timeout=timeout) as sock, ctx.wrap_socket(sock, server_hostname=host):
                return True, "its certificate checks out"
        except ssl.SSLCertVerificationError as exc:
            msg = str(getattr(exc, "verify_message", "") or exc)
            return False, ("its certificate has expired" if "expired" in msg.lower() else f"its certificate does not check out ({msg[:80]})")
        except (OSError, ssl.SSLError) as exc:
            return False, f"it did not answer ({str(exc)[:80]})"
    addr = _address(line)
    if not addr:
        return False, "no address in the line"
    host, port = addr
    if _transport_only(host):
        return None, "its helper program makes the real connection; Tor tests it"
    try:
        with connect((host, port), timeout=timeout):
            return True, "it accepts connections"
    except OSError as exc:
        return False, f"it did not answer ({str(exc)[:80]})"


def check_bridges(lines: list[str], tester: Callable | None = None, workers: int = 8) -> list[tuple[str, bool | None, str]]:
    """Each line with its test result, in the same order (tests run side by side)."""
    if not lines:
        return []
    tester = tester or check_bridge
    with ThreadPoolExecutor(max_workers=min(workers, len(lines))) as ex:
        res = list(ex.map(tester, lines))
    return [(ln, ok, why) for ln, (ok, why) in zip(lines, res)]


class BridgeHealth:
    """Which bridges are dead (and why, since when, until when) and where the saved bridges came from. Kept in a small
    JSON file next to Tor's data, so a dead bridge stays out across restarts of the app."""

    def __init__(self, path: Path | None = None, clock: Callable[[], float] = time.time):
        self.path, self.clock = path, clock
        self._lock = threading.Lock()
        self.dead: dict[str, dict] = {}
        self.meta: dict = {}
        self._fails: dict[str, list[float]] = {}
        self._cert_seen: tuple[float, str] | None = None     # (when, why) of a certificate failure not yet tied to a bridge
        self._host_seen: tuple[float, str] | None = None     # (when, host) of the bridge the helper program last named
        self._load()

    # -- storage -------------------------------------------------------------
    def _load(self) -> None:
        if not self.path:
            return
        try:
            d = json.loads(Path(self.path).read_text(encoding="utf-8"))
            self.dead = {str(k): dict(v) for k, v in (d.get("dead") or {}).items() if isinstance(v, dict)}
            self.meta = dict(d.get("meta") or {})
        except (OSError, ValueError, AttributeError):
            pass

    def _save(self) -> None:
        if not self.path:
            return
        try:
            Path(self.path).write_text(json.dumps({"dead": self.dead, "meta": self.meta}, indent=1), encoding="utf-8")
        except OSError:
            pass

    # -- dead bridges --------------------------------------------------------
    def is_dead(self, line: str) -> bool:
        k = key(line)
        d = self.dead.get(k)
        if not d:
            return False
        if self.clock() >= float(d.get("until", 0)):
            with self._lock:
                self.dead.pop(k, None)
                self._save()
            return False
        return True

    def mark(self, line: str, reason: str, for_secs: float) -> dict:
        now = self.clock()
        rec = {"bridge": describe(line), "reason": reason, "since": now, "until": now + for_secs}
        with self._lock:
            self.dead[key(line)] = rec
            self._save()
        return rec

    def clear(self) -> None:
        with self._lock:
            self.dead, self._fails = {}, {}
            self._save()

    def dead_list(self) -> list[dict]:
        now = self.clock()
        return [dict(v) for v in self.dead.values() if float(v.get("until", 0)) > now]

    def alive(self, lines: list[str]) -> list[str]:
        return [ln for ln in lines if not self.is_dead(ln)]

    # -- reading Tor's log -----------------------------------------------------
    def feed(self, log_line: str, bridges: list[str]) -> tuple[str, dict, bool] | None:
        """One line of Tor's log. Returns (bridge line, record, new) when it is about a dead bridge: new is True when
        this line is what showed it to be dead, False for a repeat about one already known to be dead. Else None."""
        now = self.clock()
        by_fp = {fingerprint(b): b for b in bridges if fingerprint(b)}
        by_host = {url_host(b): b for b in bridges if url_host(b)}
        if "Managed proxy" in log_line:
            host = next((h for h in by_host if h and h in log_line.lower()), None)
            if host:
                self._host_seen = (now, host)
            if not _CERT_FAIL.search(log_line):
                return None
            exp = _EXPIRED_AT.search(log_line)
            why = (f"its certificate expired on {exp.group(1)[:10]}" if exp and "expired" in log_line.lower()
                   else "its certificate does not check out")
            seen = self._host_seen
            if host is None and seen and now - seen[0] <= 10:      # the helper named the bridge a moment before
                host = seen[1]
            if host:
                self._host_seen = None
                return self._hit(by_host[host], why, CERT_DEAD_FOR)
            self._cert_seen = (now, why)                           # tied to a bridge by Tor's next line (RSA_ID)
            return None
        if any(k in log_line for k in _UNREACHABLE):
            m = _RSA_ID.search(log_line)
            line = by_fp.get(m.group(1).upper()) if m else None
            if line is None:
                return None
            cert = self._cert_seen
            if cert and now - cert[0] <= 10:                      # the certificate failure just before was this bridge's
                self._cert_seen = None
                return self._hit(line, cert[1], CERT_DEAD_FOR)
            if self.is_dead(line):
                return line, self.dead[key(line)], False
            fails = [t for t in self._fails.get(key(line), []) if now - t <= UNREACHABLE_WINDOW] + [now]
            self._fails[key(line)] = fails
            if len(fails) >= UNREACHABLE_TIMES:
                self._fails.pop(key(line), None)
                return self._hit(line, f"Tor could not reach it {len(fails)} times in {UNREACHABLE_WINDOW // 60} minutes",
                                 UNREACHABLE_DEAD_FOR)
        return None

    def _hit(self, line: str, why: str, for_secs: float) -> tuple[str, dict, bool]:
        if self.is_dead(line):
            return line, self.dead[key(line)], False
        return line, self.mark(line, why, for_secs), True

    # -- where the saved bridges came from -----------------------------------
    def set_source(self, source: str, country: str = "", lines: list[str] | None = None) -> None:
        with self._lock:
            self.meta = {"source": source, "country": country, "fetched_at": self.clock(),
                         "keys": sorted({key(ln) for ln in lines or []})}
            self.dead = {k: v for k, v in self.dead.items() if k not in set(self.meta["keys"])}
            self._save()

    def from_service(self, lines: list[str]) -> bool:
        """The saved bridges are the ones the bridge service handed out (not lines you typed in)."""
        keys = set(self.meta.get("keys") or [])
        return bool(self.meta.get("source", "").startswith("bridges.torproject.org") and lines
                    and {key(ln) for ln in lines} <= keys)

    def stale(self, lines: list[str]) -> str | None:
        """Why the saved bridges should be fetched again now, or None."""
        if not lines:
            return None
        if not self.alive(lines):
            return "every saved bridge is dead"
        if self.from_service(lines) and self.clock() - float(self.meta.get("fetched_at", 0)) > REFRESH_AFTER:
            return f"they are over {REFRESH_AFTER // 86400} days old"
        return None

    def source_label(self) -> str:
        m = self.meta
        if not m.get("source"):
            return ""
        when = time.strftime("%Y-%m-%d", time.localtime(float(m.get("fetched_at", 0))))
        cc = f" ({m['country'].upper()})" if m.get("country") else ""
        return f"{m['source']}{cc}, {when}"

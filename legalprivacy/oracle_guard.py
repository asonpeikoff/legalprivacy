"""The DNS-oracle guard: noise must never look up or visit a site you really visited.

An "oracle" is anything that can answer "did this person visit X?" — a DNS resolver keeping
logs, an OCSP responder, an ad exchange. The noise is safe from them only while its targets
come from somewhere else than your real browsing. The seeded persona (the sites you listed in
My List, your interests, the public top-site lists) stays: you told the app about those, and a
lookup for a site millions of people visit says nothing about you. What the guard blocks is
the other direction: a host the noise only knows because YOU visited it — learned from your
saved real browsing (a HAR file) or your browser history. A lookup for one of those, made by
the noise, would hand the oracle your real visits in the noise's own traffic.

The guard is a choke point, not a list you maintain: the controller builds it once from your
real browsing and the seeded lists, and the scheduler checks every noise visit and every noise
DNS lookup against it before anything leaves this computer. Blocked means skipped, in plain
words in the log — never looked up, never visited.
"""
from __future__ import annotations

import time
import urllib.parse as _up


def norm_host(host: str) -> str:
    """One spelling for a host: lowercase, no www., no trailing dot, no port."""
    host = (host or "").strip().lower()
    if ":" in host and not host.startswith("["):
        host = host.split(":", 1)[0]
    return host.removeprefix("www.").rstrip(".")


def hosts_from_urls(urls) -> set[str]:
    """Hosts out of visit URLs (browser history, HAR top hosts are already hosts)."""
    out = set()
    for u in urls or []:
        h = _up.urlparse(u if "://" in str(u) else "https://" + str(u)).hostname or ""
        h = norm_host(h)
        if h:
            out.add(h)
    return out


class RealVisitGuard:
    """Blocks noise from a host you really visited, unless you seeded it.

    `real_hosts` are hosts from your real browsing (HAR top hosts, browser history).
    `seeded_hosts` are hosts the noise may use anyway: My List, the public top-site lists.
    `real_hosts_fn`, when given, is called to refresh the real set (browser history loads
    in the background, so it may not be there when the noise starts).
    """

    REFRESH_AFTER = 600.0          # history is re-read at most every 10 minutes

    def __init__(self, real_hosts=(), seeded_hosts=(), real_hosts_fn=None):
        self._real = {norm_host(h) for h in real_hosts if norm_host(h)}
        self._seeded = {norm_host(h) for h in seeded_hosts if norm_host(h)}
        self._real_hosts_fn = real_hosts_fn
        self._refreshed_at = time.time()
        self.blocked_count = 0
        self.last_blocked: str | None = None

    def refresh(self) -> None:
        """Re-read the real set when it is stale (a no-op without a source function)."""
        if self._real_hosts_fn is None or time.time() - self._refreshed_at < self.REFRESH_AFTER:
            return
        try:
            fresh = {norm_host(h) for h in self._real_hosts_fn() if norm_host(h)}
        except Exception:
            return
        self._real = fresh
        self._refreshed_at = time.time()

    def blocks(self, host: str) -> bool:
        """True when noise must not look this host up or visit it."""
        self.refresh()
        h = norm_host(host)
        if not h or h in self._seeded:
            return False
        if h in self._real:
            self.blocked_count += 1
            self.last_blocked = h
            return True
        return False

    def stats(self) -> dict:
        """How many lookups and visits the guard has stopped, and what it knows."""
        return {"blocked": self.blocked_count, "last_blocked": self.last_blocked,
                "real_known": len(self._real), "seeded_known": len(self._seeded)}

"""Spray and Pray: an extra layer of DNS lookups for a lot of different domains.

Everything else stays the same. This only adds one more stream: bursts of DNS queries (names only, no page is ever loaded) for
dozens of different domains a minute, so the list of names your computer looks up is buried in far more of them.
It leans hard on common sites (most queries are for the popular ones) with a long tail of random ones, from big public lists
(OpenDNS's top and random lists, a top-million list) that pass the same safety filter as the rest of the app (no adult,
gambling or hostile names).

How it sends: to the resolvers the DNS settings say (encrypted over TLS by default, a few queries sent back to back on one
connection; otherwise plain UDP to them or, in "your normal DNS" mode, to this computer's own resolver). It watches how many
answers come back and slows down when the resolver starts ignoring it (some resolvers rate-limit), and speeds up again when they
answer. It is off by default. The household shares one stream during its active hours; pausing the noise pauses it too.
"""
from __future__ import annotations

import random
import socket
import time

LEVELS = {"low": 0.3, "medium": 1.0, "high": 3.0}            # queries a second on average, over a minute or so:
# low is about one lookup every 3-4 seconds, medium about one a second, high about three a second. A real
# person looks up a handful of names a minute, not hundreds a second — the old rates (25/120/400 a second)
# were so fast that resolvers rate-limited them down to the 5% floor, which is what the log was showing.
# There is no Tor rate here: Spray only ever asks clearnet resolvers (see _spray_resolvers). The Tor side
# is the onion lane, whose page loads are already several times slower than a clearnet page load.
COMMON_SHARE = 0.65                                           # most queries are for popular sites
TICK = (0.4, 1.2)                                             # seconds between bursts, before the rate stretches it
TLS_IDLE = (4.0, 9.0)                                         # seconds an open TLS connection may sit unused, drawn
# afresh for each connection. Resolvers close idle connections (often after about 10 seconds), and once Spray slows
# down the gaps between lookups outlast that; reusing the closed connection would lose every lookup and keep it slow.
FALLBACK = ["google.com", "youtube.com", "facebook.com", "wikipedia.org", "amazon.com", "reddit.com", "twitter.com",
            "instagram.com", "linkedin.com", "netflix.com", "microsoft.com", "apple.com", "github.com", "yahoo.com"]


class Spray:
    def __init__(self, feeds, cfg_fn, active_fn, resolvers_fn, log=None, rng=None, clock=time.time, sleep=time.sleep,
                 send_fn=None):
        self.feeds, self.cfg_fn, self.active_fn, self.resolvers_fn = feeds, cfg_fn, active_fn, resolvers_fn
        self.log, self.rng, self.clock, self.sleep = log, rng or random.Random(), clock, sleep
        self.send_fn = send_fn or self._send
        self.sent = self.answered = 0
        self.factor = 1.0                     # slowed when the resolver stops answering
        self.started = None
        self._common: list[str] = []
        self._tail: list[str] = []
        self._tls = {}                        # resolver -> an open TLS connection
        self._tls_used: dict = {}             # resolver -> when its connection last got answers
        self._tls_idle: dict = {}             # resolver -> how long its connection may sit unused (random)

    # -- domains -----------------------------------------------------------
    def load(self) -> None:
        items = self.feeds.items("spray") if self.feeds is not None else []
        self._common = [i[2:] for i in items if i.startswith("c|")]
        self._tail = [i[2:] for i in items if i.startswith("t|")]
        if not self._common and self.feeds is not None:
            self._common = list(self.feeds.items("tranco")) or []
        if not self._common:
            self._common = list(FALLBACK)

    def pick(self) -> str:
        pool = self._common if (not self._tail or self.rng.random() < COMMON_SHARE) else self._tail
        # popular names first within each pool: a power-law pick, not a flat one
        i = min(len(pool) - 1, int(len(pool) * self.rng.random() ** 2.2))
        return pool[i]

    # -- one burst ---------------------------------------------------------
    def burst_size(self, rate: float, dt: float) -> int:
        n = rate * dt * self.rng.lognormvariate(0.0, 0.5)    # bursty, never a steady drip
        return max(1, int(round(n)))

    def tick(self) -> int:
        """One burst, if on. Returns how many queries were sent."""
        cfg = self.cfg_fn()
        if not cfg.get("on") or not self.active_fn():
            return 0
        if not self._common:
            self.load()
        from .engines import build_dns_query
        rate = LEVELS.get(cfg.get("level"), LEVELS["medium"])
        # Draw the normal gap and burst size before applying backoff.
        dt = self.rng.uniform(*TICK) / rate
        n = self.burst_size(rate, dt)
        names = [self.pick() for _ in range(n)]
        packets = [build_dns_query(d, self.rng.randrange(0, 0x10000)) for d in names]
        if self.started is None:
            self.started = self.clock()
        got = self.send_fn(packets)
        self.sent += len(packets)
        self.answered += got
        self._adapt(len(packets), got)
        # Most bursts are already a single lookup. They can't shrink, so stretch the gap instead.
        self.sleep(dt / self.factor)
        return len(packets)

    def _adapt(self, sent: int, got: int) -> None:
        # A burst is usually one lookup now, so one burst says nothing about the resolver: judge the last
        # ten or so lookups together, and only then slow down or speed back up.
        self._win_sent = getattr(self, "_win_sent", 0) + sent
        self._win_got = getattr(self, "_win_got", 0) + got
        if self._win_sent < 10:
            return
        ratio = self._win_got / self._win_sent
        self._win_sent, self._win_got = 0, 0
        if ratio < 0.3 and self.factor > 0.05:
            self.factor = max(0.05, self.factor * 0.6)
            self._say(f"Spray and Pray: the resolver is answering few of the queries; slowing to {self.factor:.0%}.")
        elif ratio > 0.8 and self.factor < 1.0:
            self.factor = min(1.0, self.factor * 1.25)

    def _say(self, text: str) -> None:
        if self.log is not None:
            try:
                self.log.info("dns", text)
            except Exception:
                pass

    def _system_ips(self) -> set:
        """This computer's own resolvers, looked up at most once a minute (that lookup can be slow)."""
        import time as _t
        cached = getattr(self, "_sys_cache", None)
        if cached is None or _t.time() - cached[0] > 60:
            try:
                from .dnsplan import system_resolvers
                ips = set(system_resolvers() or [])
            except Exception:
                ips = set()
            self._sys_cache = cached = (_t.time(), ips)
        return cached[1]

    # -- sending -----------------------------------------------------------
    def _send(self, packets: list[bytes]) -> int:
        servers = self.resolvers_fn() or []
        if not servers:
            return 0
        server = self.rng.choice(servers)
        from .engines import DNS_OPTIONS, DOT_HOSTS
        # your normal DNS is used exactly as your computer uses it; every other resolver only over TLS
        if DNS_OPTIONS["encrypted"] and server in DOT_HOSTS and server not in self._system_ips():
            return self._send_tls(server, packets)
        return self._send_udp(server, packets)

    @staticmethod
    def _send_udp(server: str, packets: list[bytes], wait: float = 0.6) -> int:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        got = 0
        try:
            s.setblocking(False)
            for p in packets:
                try:
                    s.sendto(p, (server, 53))
                except OSError:
                    break
            end = time.time() + wait
            while time.time() < end and got < len(packets):
                try:
                    s.settimeout(max(0.01, end - time.time()))
                    data, _ = s.recvfrom(1024)
                    got += 1 if len(data) >= 12 else 0
                except OSError:
                    break
        finally:
            s.close()
        return got

    @staticmethod
    def _connect(server: str):
        """A DNS-over-TLS connection to one resolver, on port 853 (a network call)."""
        import ssl

        from .engines import DOT_HOSTS
        raw = socket.create_connection((server, 853), timeout=3.0)
        return ssl.create_default_context().wrap_socket(raw, server_hostname=DOT_HOSTS[server])

    def _open_tls(self, server: str):
        """Open a connection to one resolver and give it its own random idle limit."""
        conn = self._connect(server)
        self._tls[server] = conn
        self._tls_idle[server] = self.rng.uniform(*TLS_IDLE)
        self._tls_used[server] = self.clock()
        return conn

    def _drop_tls(self, server: str) -> None:
        conn = self._tls.pop(server, None)
        self._tls_used.pop(server, None)
        self._tls_idle.pop(server, None)
        try:
            if conn is not None:
                conn.close()
        except OSError:
            pass

    @staticmethod
    def _exchange(conn, packets: list[bytes], wait: float) -> int:
        """Send the queries back to back on one connection and count the answers that come back in time."""
        conn.settimeout(wait)
        conn.sendall(b"".join(len(p).to_bytes(2, "big") + p for p in packets))
        got, buf, end = 0, b"", time.time() + wait
        while got < len(packets) and time.time() < end:
            chunk = conn.recv(65536)
            if not chunk:
                raise OSError("closed")
            buf += chunk
            while len(buf) >= 2 and len(buf) >= 2 + int.from_bytes(buf[:2], "big"):
                n = int.from_bytes(buf[:2], "big")
                got += 1 if n >= 12 else 0
                buf = buf[2 + n:]
        return got

    def _send_tls(self, server: str, packets: list[bytes], wait: float = 1.5) -> int:
        """DNS over TLS: the queries go back to back on one open connection (RFC 7858 allows it) and the answers are counted.

        A connection that sat unused past its idle limit is replaced before use. If a reused connection turns out to be
        closed or dead, the lookups are sent once more on a fresh connection, so a resolver's idle timeout is not mistaken
        for a resolver that stopped answering. A fresh connection that fails is not retried: that is a real failure."""
        import ssl

        conn = self._tls.get(server)
        if conn is not None and self.clock() - self._tls_used.get(server, 0.0) > self._tls_idle.get(server, 0.0):
            self._drop_tls(server)
            conn = None
        reused = conn is not None
        while True:
            try:
                if conn is None:
                    conn = self._open_tls(server)
                got = self._exchange(conn, packets, wait)
                self._tls_used[server] = self.clock()
                return got
            except (OSError, ssl.SSLError):
                self._drop_tls(server)
                conn = None
                if not reused:
                    return 0
                reused = False

    # -- the loop and what it reports -------------------------------------
    def loop(self, stopped) -> None:
        while not stopped():
            try:
                if not self.tick():
                    self.sleep(1.0)
            except Exception as exc:                     # this layer must never take the app down
                self._say(f"Spray and Pray: {exc!r}")
                self.sleep(5.0)

    def state(self) -> dict:
        cfg = self.cfg_fn()
        secs = max(1.0, (self.clock() - self.started)) if self.started else 0.0
        return {"on": bool(cfg.get("on")), "level": cfg.get("level"), "sent": self.sent, "answered": self.answered,
                "per_second": round(self.sent / secs, 1) if secs else 0.0, "domains": len(self._common) + len(self._tail),
                "slowed": round(self.factor, 2)}

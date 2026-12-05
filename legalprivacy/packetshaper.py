"""Packet shaping through a local proxy.

Why this exists: every byte of noise traffic travels as packets, and a
packet-level observer sees packet sizes, timing and order even when the
traffic is encrypted. The request layer (which sites, how often, in what
order) is shaped by the scheduler and pacer; this module shapes the packet
layer. It runs a small proxy on this computer only (127.0.0.1) that the plain
clearnet lane routes through. See docs/packet-layer-design.md for the full
design, the research behind it, and what it deliberately does not do.

What it does, per mode:
- ``pad``: plain-HTTP response bodies are padded with random bytes up to a
  multiple of the block size. Encrypted traffic cannot be padded without
  breaking TLS, so it falls back to timing-only shaping.
- ``block`` (default): bytes are held and released in blocks with small gaps
  between them — deliberate delay/blocking, the defence with the strongest
  evidence behind it (Pulls et al., PoPETs 2026). Under repeated failures the
  block size shrinks instead of the delays growing (backpressure).
- ``fragment``: plain-HTTP bodies go out as several chunks of random size
  with small gaps; encrypted traffic is relayed in small chunks with gaps.
- ``off``: the proxy runs but passes bytes through untouched, so the cost of
  the proxy itself can be measured apart from the cost of shaping.

Standard library only. Nothing here touches the network except through the
proxy's own loopback socket and the upstream connection it forwards to.
"""

from __future__ import annotations

import http.client
import os
import random
import select
import socket
import threading
import time
import urllib.parse
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

MODES = ("pad", "block", "fragment")

#: Bodies bigger than this are relayed in blocks but never padded, so the
#: proxy never holds a whole download in memory. Matches the 2,000,000-byte
#: cap the transports already truncate page text to.
MAX_PADDED_BODY = 2_000_000

#: Smallest block size allowed: below this, the per-block overhead (a gap
#: and a write) dominates and the proxy spends its time on bookkeeping.
MIN_BLOCK_BYTES = 256

#: Block sizes a fresh run draws from, in bytes.
BLOCK_CHOICES = (512, 1024, 2048)


@dataclass
class ShapingProfile:
    """One run's shaping choices, drawn fresh so no two runs share one
    shaping fingerprint (the per-connection randomisation lesson)."""

    mode: str = "block"
    block_bytes: int = 1024
    gap_min: float = 0.002            # smallest gap between blocks, seconds
    gap_max: float = 0.015            # largest gap between blocks, seconds
    extra_block_chance: float = 0.25  # pad mode: chance of one extra block

    @classmethod
    def for_session(cls, rng: random.Random, mode: str = "block") -> "ShapingProfile":
        """Draw a fresh profile. The mode comes from settings; the numbers
        are drawn per run so the shaping itself is not a stable fingerprint."""
        return cls(mode=mode, block_bytes=rng.choice(BLOCK_CHOICES),
                   gap_min=0.002, gap_max=0.015, extra_block_chance=0.25)

    def gap(self, rng: random.Random) -> float:
        """One inter-block gap, drawn fresh each time so the gaps are not a
        fixed beat an observer could learn."""
        return rng.uniform(self.gap_min, self.gap_max)


def pad_to_block(data: bytes, block: int, rng: random.Random,
                 extra_block_chance: float = 0.25) -> bytes:
    """Pad ``data`` with random bytes up to a multiple of ``block``.

    A body that is already an exact multiple gets one full block anyway, so
    an exact multiple does not itself leak the length; about a quarter of the
    time one extra block is added on top, so the padded size is not a fixed
    function of the original size. Padding is random bytes, never zeros —
    a run of zeros is itself a signal."""
    if block < 1:
        raise ValueError("block must be positive")
    remainder = len(data) % block
    pad = block - remainder if remainder else block
    if rng.random() < extra_block_chance:
        pad += block
    return data + os.urandom(pad)


def fragment_bytes(data: bytes, rng: random.Random, min_chunk: int = 256,
                   max_chunk: int = 4096) -> list[bytes]:
    """Split ``data`` into chunks of random size between ``min_chunk`` and
    ``max_chunk`` (the last chunk takes what is left). The chunk sizes are
    drawn per call, so the same body is split differently every time."""
    if min_chunk < 1 or max_chunk < min_chunk:
        raise ValueError("need 1 <= min_chunk <= max_chunk")
    chunks: list[bytes] = []
    pos = 0
    while pos < len(data):
        left = len(data) - pos
        take = left if left <= max_chunk else rng.randint(min_chunk, max_chunk)
        chunks.append(data[pos:pos + take])
        pos += take
    return chunks


class BlockGate:
    """Releases bytes in blocks with gaps between them, and shrinks the
    block size when things fail (backpressure).

    Bursty padding under a packets-per-second bottleneck makes delays
    explode, so when the upstream is struggling the gate sends *smaller*
    blocks instead of waiting longer — the same bytes, less burstiness.
    ``sleep_fn`` is injectable so tests can watch the gaps without waiting.
    """

    def __init__(self, profile: ShapingProfile, rng: random.Random,
                 sleep_fn: Callable[[float], None] | None = None):
        self.profile = profile
        self.rng = rng
        self.sleep_fn = sleep_fn or time.sleep
        self.block_bytes = profile.block_bytes
        self.gaps: list[float] = []          # gaps actually waited, for tests
        self.failures = 0

    def release(self, data: bytes):
        """Yield ``data`` in blocks, waiting a fresh gap between blocks
        (never before the first one)."""
        pos = 0
        first = True
        while pos < len(data):
            if not first:
                gap = self.profile.gap(self.rng)
                self.gaps.append(gap)
                self.sleep_fn(gap)
            first = False
            take = min(self.block_bytes, len(data) - pos)
            yield data[pos:pos + take]
            pos += take

    def note_failure(self) -> None:
        """The upstream is struggling: halve the block size (down to a
        floor), so the next release is less bursty. Returns nothing; the
        caller keeps going with smaller blocks."""
        self.failures += 1
        self.block_bytes = max(MIN_BLOCK_BYTES, self.block_bytes // 2)

    def reset(self) -> None:
        """Back to the profile's block size after a good stretch."""
        self.block_bytes = self.profile.block_bytes
        self.failures = 0


#: Headers that belong to one hop only and must never be forwarded upstream.
_HOP_HEADERS = {"connection", "proxy-connection", "keep-alive", "te", "trailer",
                "transfer-encoding", "upgrade", "proxy-authorization"}


def _clean_headers(raw) -> dict[str, str]:
    return {k: v for k, v in raw.items() if k.lower() not in _HOP_HEADERS}


class _ShapingHandler(BaseHTTPRequestHandler):
    """One proxied request. Plain HTTP is forwarded, shaped, and answered;
    CONNECT tunnels are relayed in blocks with gaps (timing only — the bytes
    inside TLS are opaque and must stay that way)."""

    protocol_version = "HTTP/1.1"
    server_version = "legalPrivacyShaper/1"

    def log_message(self, fmt, *args):  # keep the proxy quiet on stdout
        pass

    # -- plain HTTP ------------------------------------------------------
    def _handle_plain(self) -> None:
        proxy = self.server.shaper  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        target = urllib.parse.urlsplit(self.path)
        if not target.netloc:  # requests always sends the absolute form to a proxy
            self.send_error(400, "this proxy needs the full address, not just a path")
            return
        try:
            status, headers, resp_body = proxy.forward_plain(
                self.command, target, _clean_headers(self.headers), body)
        except Exception as exc:  # upstream dead or unreachable: say so, plainly
            proxy.note_event("warn", f"shaping proxy: upstream failed ({exc})")
            self.send_error(502, f"the site did not answer: {exc}")
            return
        shaped, encoding = proxy.shape_body(resp_body, self.command)
        self.send_response(status)
        for key, value in headers:
            low = key.lower()
            if low in ("content-length", "transfer-encoding", "connection"):
                continue
            self.send_header(key, value)
        if encoding == "chunked":
            self.send_header("Transfer-Encoding", "chunked")
        else:
            self.send_header("Content-Length", str(len(shaped)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command == "HEAD" or not shaped:
            return
        if encoding == "chunked":
            proxy.write_chunked(self.wfile, shaped)
        else:
            self.wfile.write(shaped)

    do_GET = _handle_plain
    do_POST = _handle_plain
    do_PUT = _handle_plain
    do_DELETE = _handle_plain
    do_HEAD = _handle_plain
    do_OPTIONS = _handle_plain
    do_PATCH = _handle_plain

    # -- CONNECT tunnels (HTTPS) ------------------------------------------
    def do_CONNECT(self) -> None:
        proxy = self.server.shaper  # type: ignore[attr-defined]
        host, _, port = self.path.partition(":")
        try:
            upstream = proxy.connect_target(host, int(port or 443))
        except Exception as exc:
            proxy.note_event("warn", f"shaping proxy: tunnel to {self.path} failed ({exc})")
            self.send_error(502, f"could not reach {self.path}: {exc}")
            return
        try:
            self.send_response(200, "Connection Established")
            self.send_header("Connection", "close")
            self.end_headers()
            proxy.relay_tunnel(self.connection, upstream)
        finally:
            try:
                upstream.close()
            except OSError:
                pass


class ShapingProxy:
    """A localhost shaping proxy. Binds 127.0.0.1 only — never the wider
    network — on a port the system picks (``port=0``) unless one is given.
    ``upstream_proxy`` is the proxy the user already configured, if any: the
    shaping proxy forwards through it instead of connecting directly, so the
    two proxies chain rather than fight."""

    def __init__(self, profile: ShapingProfile, upstream_proxy: str | None = None,
                 host: str = "127.0.0.1", port: int = 0,
                 rng: random.Random | None = None,
                 on_event: Callable[[str, str], None] | None = None):
        self.profile = profile
        self.upstream_proxy = upstream_proxy
        self.host = host
        self.port = port
        self.rng = rng or random.Random()
        self._on_event = on_event or (lambda level, msg: None)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._gate = BlockGate(profile, self.rng)

    def note_event(self, level: str, msg: str) -> None:
        self._on_event(level, msg)

    @property
    def url(self) -> str | None:
        if self._server is None:
            return None
        return f"http://{self.host}:{self._server.server_address[1]}"

    def start(self) -> str:
        """Start serving in a background thread; returns the proxy URL
        (``http://127.0.0.1:<port>``) the transport should use."""
        server = ThreadingHTTPServer((self.host, self.port), _ShapingHandler)
        server.daemon_threads = True
        server.shaper = self  # type: ignore[attr-defined]
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, daemon=True,
                                        name="legalprivacy-shaper")
        self._thread.start()
        url = self.url or ""
        self.note_event("info", f"packet shaping on (mode {self.profile.mode}, "
                                f"{self.profile.block_bytes}-byte blocks) through {url}")
        return url

    def stop(self) -> None:
        """Stop serving. Safe to call twice, and safe to call before start."""
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()

    # -- forwarding --------------------------------------------------------
    def _upstream_target(self, target) -> tuple[str, int, str]:
        """Where a plain-HTTP request goes: the user's proxy (absolute form)
        or straight to the site. Returns (host, port, path-to-send)."""
        if self.upstream_proxy:
            up = urllib.parse.urlsplit(self.upstream_proxy)
            return up.hostname or "127.0.0.1", up.port or 80, self._absolute(target)
        path = (target.path or "/") + (("?" + target.query) if target.query else "")
        return target.hostname or "", target.port or 80, path

    @staticmethod
    def _absolute(target) -> str:
        url = urllib.parse.urlunsplit(target)
        return url

    def forward_plain(self, method: str, target, headers: dict[str, str],
                      body: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
        """Fetch one plain-HTTP request upstream and return
        (status, headers, body). Raises on upstream failure so the caller can
        answer 502 with the reason."""
        host, port, path = self._upstream_target(target)
        conn = http.client.HTTPConnection(host, port, timeout=25)
        try:
            conn.request(method, path, body=body or None, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, list(resp.getheaders()), data
        finally:
            conn.close()

    def connect_target(self, host: str, port: int) -> socket.socket:
        """Open the far end of a CONNECT tunnel: direct, or through the
        user's proxy with a CONNECT of our own. Raises on failure."""
        if self.upstream_proxy:
            up = urllib.parse.urlsplit(self.upstream_proxy)
            sock = socket.create_connection((up.hostname or "127.0.0.1", up.port or 80), timeout=25)
            req = (f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                   "Proxy-Connection: close\r\n\r\n")
            sock.sendall(req.encode())
            reply = sock.recv(4096)
            if b" 200 " not in reply.split(b"\r\n", 1)[0]:
                sock.close()
                raise OSError(f"upstream proxy refused the tunnel to {host}:{port}")
            return sock
        return socket.create_connection((host, port), timeout=25)

    # -- shaping -----------------------------------------------------------
    def shape_body(self, body: bytes, method: str) -> tuple[bytes, str]:
        """Shape one plain-HTTP response body. Returns (body, encoding):
        encoding is ``"chunked"`` when the body goes out as chunks with gaps,
        ``"length"`` when it goes out whole with a Content-Length. Bodies over
        the cap are never padded (see MAX_PADDED_BODY); they are relayed in
        blocks instead, so the proxy never holds a whole download in memory.
        Uploads (request bodies) pass through unshaped."""
        if self.profile.mode == "off" or method == "HEAD":
            return body, "length"
        if len(body) > MAX_PADDED_BODY:
            return body, "chunked"  # too big to pad: chunk it out instead
        if self.profile.mode == "pad":
            return pad_to_block(body, self.profile.block_bytes, self.rng,
                                self.profile.extra_block_chance), "length"
        return body, "chunked"  # block / fragment both go out as chunks

    def write_chunked(self, wfile, body: bytes) -> None:
        """Write ``body`` as HTTP chunks with gaps. ``block`` mode uses the
        profile's fixed block size and the gate (which shrinks blocks under
        failure); ``fragment`` mode uses random chunk sizes. Chunked encoding
        is the wire format; the chunk sizes are the shaping."""
        if self.profile.mode == "block":
            for chunk in self._gate.release(body):
                self._write_chunk(wfile, chunk)
        else:  # fragment (and anything else that asked for chunks)
            for chunk in fragment_bytes(body, self.rng):
                self._write_chunk(wfile, chunk)
                gap = self.profile.gap(self.rng)
                time.sleep(gap)
        self._write_chunk(wfile, b"")  # terminating chunk

    @staticmethod
    def _write_chunk(wfile, chunk: bytes) -> None:
        wfile.write(f"{len(chunk):X}\r\n".encode())
        if chunk:
            wfile.write(chunk)
        wfile.write(b"\r\n")
        wfile.flush()

    def relay_tunnel(self, client: socket.socket, upstream: socket.socket) -> None:
        """Relay a CONNECT tunnel both ways. Bytes inside TLS are opaque, so
        the only shaping possible here is timing and chunking: in ``block``
        mode each direction is released in blocks with gaps; in the other
        modes bytes pass through in 8 KB reads with no added delay. A gap
        that only separated inbound from outbound would *help* a classifier
        (Nym, PoPETs 2026), so both directions go through the same gate."""
        sockets = [client, upstream]
        while True:
            try:
                ready, _, _ = select.select(sockets, [], [], 30.0)
            except (OSError, ValueError):
                return
            if not ready:
                return  # idle tunnel: close it rather than hold it forever
            for sock in ready:
                other = upstream if sock is client else client
                try:
                    data = sock.recv(65536)
                except OSError:
                    return
                if not data:
                    return  # one end closed: the tunnel is done
                try:
                    if self.profile.mode == "block":
                        for chunk in self._gate.release(data):
                            other.sendall(chunk)
                    else:
                        other.sendall(data)
                except OSError:
                    return

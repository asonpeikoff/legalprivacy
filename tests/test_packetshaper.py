"""Packet shaping through the local proxy (offline, seeded, no Tor).

Every test here runs against a local server on 127.0.0.1 or against pure
functions; nothing touches the real network, and nothing needs Tor (the
sandbox cannot bootstrap Tor, so live-Tor evaluation is out of scope here).
"""

import http.server
import random
import socket
import threading

import pytest
import requests

from legalprivacy.config import ConfigError, TransportConfig
from legalprivacy.packetshaper import (
    MAX_PADDED_BODY,
    BlockGate,
    ShapingProfile,
    ShapingProxy,
    fragment_bytes,
    pad_to_block,
)

BODY = b"hello world, this is a test page body. " * 40  # 1,520 bytes


# --- pure shaping -------------------------------------------------------


def test_padding_lands_on_a_block_multiple_and_keeps_the_body():
    rng = random.Random(7)
    out = pad_to_block(BODY, 1024, rng)
    assert len(out) % 1024 == 0
    assert out.startswith(BODY)
    assert len(out) >= len(BODY)


def test_padding_an_exact_multiple_still_adds_a_block():
    rng = random.Random(1)
    data = b"x" * 2048
    out = pad_to_block(data, 1024, rng, extra_block_chance=0.0)
    assert len(out) == 3072  # one full block, so the multiple itself leaks nothing
    assert out.startswith(data)


def test_padding_is_random_bytes_not_zeros():
    rng = random.Random(3)
    out = pad_to_block(b"abc", 512, rng, extra_block_chance=0.0)
    assert out[3:] != b"\x00" * (len(out) - 3)


def test_fragmenting_splits_into_bounded_chunks_that_rejoin():
    rng = random.Random(11)
    chunks = fragment_bytes(BODY, rng, min_chunk=256, max_chunk=512)
    assert len(chunks) > 1
    assert b"".join(chunks) == BODY
    assert all(256 <= len(c) <= 512 for c in chunks[:-1])
    assert len(chunks[-1]) <= 512


def test_a_fresh_profile_draws_a_block_size_from_the_set():
    rng = random.Random(5)
    prof = ShapingProfile.for_session(rng, mode="block")
    assert prof.block_bytes in (512, 1024, 2048)
    assert prof.mode == "block"


def test_two_fresh_profiles_do_not_shape_bytes_identically():
    rng = random.Random(9)
    a = ShapingProfile.for_session(rng, mode="pad")
    b = ShapingProfile.for_session(rng, mode="pad")
    gaps_a = [a.gap(rng) for _ in range(5)]
    gaps_b = [b.gap(rng) for _ in range(5)]
    assert gaps_a != gaps_b  # the gaps are drawn fresh, never a fixed beat


def test_the_gate_releases_in_blocks_with_gaps_between():
    waited: list[float] = []
    gate = BlockGate(ShapingProfile(mode="block", block_bytes=512),
                     random.Random(2), sleep_fn=waited.append)
    out = b"".join(gate.release(b"y" * 1500))
    assert out == b"y" * 1500
    assert len(waited) == 2  # three blocks, a gap between each pair
    assert all(0.002 <= g <= 0.015 for g in waited)


def test_repeated_failures_shrink_the_blocks_instead_of_growing_the_waits():
    gate = BlockGate(ShapingProfile(mode="block", block_bytes=1024),
                     random.Random(4), sleep_fn=lambda s: None)
    gate.note_failure()
    assert gate.block_bytes == 512
    gate.note_failure()
    assert gate.block_bytes == 256  # the floor: smaller than this is bookkeeping
    gate.note_failure()
    assert gate.block_bytes == 256
    gate.reset()
    assert gate.block_bytes == 1024


# --- the proxy against a local server ------------------------------------


def _site(body: bytes):
    seen: list[str] = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            seen.append(self.path)

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _through_proxy(proxy_url: str, url: str, timeout: float = 10.0):
    return requests.get(url, proxies={"http": proxy_url, "https": proxy_url},
                        timeout=timeout)


def test_pad_mode_pads_a_plain_page_to_a_block_multiple():
    srv = _site(BODY)
    try:
        proxy = ShapingProxy(ShapingProfile(mode="pad", block_bytes=1024),
                             rng=random.Random(12))
        url = proxy.start()
        try:
            resp = _through_proxy(url, f"http://127.0.0.1:{srv.server_address[1]}/")
            assert resp.status_code == 200
            assert resp.content.startswith(BODY)
            assert len(resp.content) % 1024 == 0
        finally:
            proxy.stop()
    finally:
        srv.shutdown()


def test_fragment_mode_returns_the_page_whole_but_chunked():
    srv = _site(BODY)
    try:
        proxy = ShapingProxy(ShapingProfile(mode="fragment", block_bytes=1024),
                             rng=random.Random(13))
        url = proxy.start()
        try:
            resp = _through_proxy(url, f"http://127.0.0.1:{srv.server_address[1]}/")
            assert resp.status_code == 200
            assert resp.content == BODY  # chunked on the wire, whole to the reader
            assert resp.headers.get("Transfer-Encoding") == "chunked"
        finally:
            proxy.stop()
    finally:
        srv.shutdown()


def test_shaping_off_passes_a_page_through_untouched():
    srv = _site(BODY)
    try:
        proxy = ShapingProxy(ShapingProfile(mode="off"), rng=random.Random(14))
        url = proxy.start()
        try:
            resp = _through_proxy(url, f"http://127.0.0.1:{srv.server_address[1]}/")
            assert resp.status_code == 200
            assert resp.content == BODY
            assert resp.headers.get("Content-Length") == str(len(BODY))
        finally:
            proxy.stop()
    finally:
        srv.shutdown()


def test_a_body_over_the_cap_is_relayed_but_never_padded():
    big = b"z" * (MAX_PADDED_BODY + 100)
    srv = _site(big)
    try:
        proxy = ShapingProxy(ShapingProfile(mode="pad", block_bytes=1024),
                             rng=random.Random(15))
        url = proxy.start()
        try:
            resp = _through_proxy(url, f"http://127.0.0.1:{srv.server_address[1]}/",
                                  timeout=30.0)
            assert resp.status_code == 200
            assert resp.content == big  # too big to hold and pad: relayed whole
        finally:
            proxy.stop()
    finally:
        srv.shutdown()


def test_an_unreachable_site_gets_a_plain_502_not_a_hang():
    proxy = ShapingProxy(ShapingProfile(mode="block"), rng=random.Random(16))
    url = proxy.start()
    try:
        resp = _through_proxy(url, "http://127.0.0.1:1/", timeout=10.0)
        assert resp.status_code == 502
    finally:
        proxy.stop()


def test_a_connect_tunnel_relays_bytes_both_ways():
    received: list[bytes] = []
    echo = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    echo.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    echo.bind(("127.0.0.1", 0))
    echo.listen(1)
    port = echo.getsockname()[1]

    def _serve_once():
        conn, _ = echo.accept()
        try:
            while True:
                data = conn.recv(4096)
                if not data:
                    return
                received.append(data)
                conn.sendall(data)
        finally:
            conn.close()

    threading.Thread(target=_serve_once, daemon=True).start()
    proxy = ShapingProxy(ShapingProfile(mode="block", block_bytes=512),
                         rng=random.Random(17))
    proxy.start()
    try:
        sock = socket.create_connection(("127.0.0.1", proxy._server.server_address[1]),
                                        timeout=5)
        try:
            sock.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n"
                         f"Host: 127.0.0.1:{port}\r\n\r\n".encode())
            reply = sock.recv(4096)
            assert b"200" in reply.split(b"\r\n", 1)[0]
            sock.sendall(b"ping-through-the-tunnel")
            sock.settimeout(5)
            got = sock.recv(4096)
            assert got == b"ping-through-the-tunnel"
            assert b"".join(received) == b"ping-through-the-tunnel"
        finally:
            sock.close()
    finally:
        proxy.stop()
        echo.close()


def test_the_proxy_binds_loopback_only():
    proxy = ShapingProxy(ShapingProfile(mode="off"))
    proxy.start()
    try:
        assert proxy._server.server_address[0] == "127.0.0.1"
    finally:
        proxy.stop()


# --- settings ------------------------------------------------------------


def test_bad_shaping_settings_are_refused_in_plain_words():
    with pytest.raises(ConfigError, match="packet_shaping_mode"):
        TransportConfig(packet_shaping_mode="scramble").validate("clearnet")
    with pytest.raises(ConfigError, match="packet_block_bytes"):
        TransportConfig(packet_block_bytes=100).validate("clearnet")
    with pytest.raises(ConfigError, match="packet_shaping_port"):
        TransportConfig(packet_shaping_port=80).validate("clearnet")


def test_the_controller_starts_and_stops_the_shaping_proxy(tmp_path):
    from legalprivacy.controller import Controller

    ctl = Controller(str(tmp_path / "p.yaml"))
    ctl.profile.transports["clearnet"].packet_shaping = True
    ctl.profile.transports["clearnet"].packet_shaping_mode = "pad"
    url = ctl._start_packet_shaper(ctl.profile)
    try:
        assert url is not None and url.startswith("http://127.0.0.1:")
        with socket.create_connection(("127.0.0.1", int(url.rsplit(":", 1)[1])),
                                      timeout=2):
            pass  # the proxy is listening
    finally:
        ctl._stop_packet_shaper()
    # starting again after a stop works: no leftover proxy is in the way
    url2 = ctl._start_packet_shaper(ctl.profile)
    assert url2 is not None and url2.startswith("http://127.0.0.1:")
    ctl._stop_packet_shaper()
    ctl.profile.transports["clearnet"].packet_shaping = False
    assert ctl._start_packet_shaper(ctl.profile) is None
    ctl._stop_packet_shaper()  # stopping nothing is safe


def test_shaping_settings_survive_a_save_and_reload(tmp_path):
    from legalprivacy.config import profile_to_dict, save_profile
    from legalprivacy.controller import Controller

    ctl = Controller(str(tmp_path / "p.yaml"))
    ctl.profile.transports["clearnet"].packet_shaping = True
    ctl.profile.transports["clearnet"].packet_shaping_mode = "fragment"
    ctl.profile.transports["clearnet"].packet_block_bytes = 2048
    saved = profile_to_dict(ctl.profile)
    assert saved["profile"]["transports"]["clearnet"]["packet_shaping"] is True
    assert saved["profile"]["transports"]["clearnet"]["packet_shaping_mode"] == "fragment"
    assert saved["profile"]["transports"]["clearnet"]["packet_block_bytes"] == 2048
    save_profile(ctl.profile, str(tmp_path / "p.yaml"))
    reloaded = Controller(str(tmp_path / "p.yaml"))
    again = reloaded.profile.transports["clearnet"]
    assert again.packet_shaping is True
    assert again.packet_shaping_mode == "fragment"
    assert again.packet_block_bytes == 2048

"""Tor side of a split deployment. Run inside the VPN's firewall, not on the dashboard's network.

One dashboard holds a short lease over a private Unix socket. Each refresh describes the two processes it
still wants. There is no persistent start flag here: losing the dashboard, health or forward stops the
corresponding process. No Docker socket, public API, arbitrary torrc, paths or commands from the peer.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import threading
import time
from pathlib import Path

from .config import ConfigError, RelayConfig, TransportConfig
from .events import EventLog
from .relay import RelaySpec
from .relayrun import RelayManager
from .tormanager import TorManager, find_tor_binary
from .vpn import Forwarding, Health

CONTROL = "service.sock"
SOCKS = "onion.sock"
MAX_MESSAGE = 1024 * 1024
CLIENT_FIELDS = ("bridges", "bridge_mode", "bridge_auto", "exclude_nodes", "auto_install")
RELAY_FIELDS = ("mode", "nickname", "bandwidth_rate", "private")


class TorService:
    def __init__(self, directory: Path, health: Health, forward: Forwarding):
        self.directory, self.health, self.forward = directory, health, forward
        self.log = EventLog()
        self.client: TorManager | None = None
        self.settings: dict | None = None
        self.relay = RelayManager(self.log)
        # The lease loop owns restarts. A delayed retry with an old port must never run.
        self.relay.auto_restart = False
        self._requested: RelaySpec | None = None
        self._retry_at: float | None = None
        self._start_error: str | None = None

    def _stop_client(self) -> None:
        if self.client:
            self.client.retire()
            self.client = self.settings = None

    def _stop_relay(self) -> None:
        self.relay.stop()
        self._requested = self._retry_at = self._start_error = None

    def stop(self) -> None:
        self._stop_relay()
        self._stop_client()

    def _client(self, settings: dict | None, action: str) -> dict:
        if self.settings != settings or action == "restart":
            self._stop_client()
        if not settings:
            return {}
        if not self.client:
            # Revalidate at the receiving end. In particular, never let settings add a line to the torrc.
            options = {k: settings[k] for k in CLIENT_FIELDS}
            cfg = TransportConfig(**options)
            cfg.validate("tor")
            tm = TorManager(self.log, **options, socks_socket=self.directory / SOCKS)
            self.client, self.settings = tm, settings
            tm.start()
        tm = self.client
        sent = action == "newnym" and tm.ready and tm.new_identity()
        return {**tm.snapshot(), "circuits": tm.circuits(), "version_status": tm.version_status,
                "alert": tm.alert, "sent": sent}

    def _relay(self, settings: dict | None, port: int | None) -> dict:
        if not settings or not port:
            if self._requested:
                self._stop_relay()
        else:
            cfg = RelayConfig(**{k: settings[k] for k in RELAY_FIELDS}, or_port=port, dir_port=0)
            cfg.validate()
            spec = cfg.spec()
            # Retry a crash only on a fresh lease and a fresh assignment, never on an independent timer.
            if self._requested == spec and (self.relay.state == "error" or self._start_error):
                if self._retry_at is None:
                    delay = self.relay.restart_delay()
                    self._retry_at = time.monotonic() + delay if delay is not None else float("inf")
            if self._requested != spec or (self._retry_at is not None and time.monotonic() >= self._retry_at):
                self._stop_relay()
                self._requested = spec
                try:
                    self.relay.start(spec)
                except (OSError, RuntimeError) as exc:
                    self._start_error = str(exc)
                    self.log.warn("relay", self._start_error)
        status = self.relay.snapshot()
        if self._start_error:
            status.update(state="error", error=self._start_error)
        if status["reachable"] is False:
            status["hint"] = "Tor could not reach the forwarded port. Check the VPN's inbound TCP forwarding."
        return {**status, "torrc": self.relay.torrc if self.relay.running else ""}

    def refresh(self, request: dict) -> dict:
        """Read the local VPN health server and, if configured, the VPN's dedicated port assignment."""
        healthy = self.health.ready()
        port = self.forward.read() if healthy else None
        if not healthy:
            self.stop()
        # A port loss affects the relay alone. Stop it first, before a potentially slow client shutdown.
        relay = self._relay(request.get("relay"), port)
        action = request.get("action", "")
        wiped = action == "wipe" and not request.get("relay") and self.relay.wipe_data()
        client = self._client(request.get("client") if healthy else None, action)
        return {"vpn": self.health.name, "healthy": healthy, "forward": self.forward.configured,
                "port": port, "installed": bool(find_tor_binary()), "relay": relay, "client": client, "wiped": wiped}

    def session(self, conn: socket.socket) -> None:
        """Only one owner at a time. EOF, a missed renewal or malformed input releases both processes."""
        conn.settimeout(10)
        last_event = 0
        try:
            with conn.makefile("rb") as stream:
                while True:
                    line = stream.readline(MAX_MESSAGE)
                    if not line.endswith(b"\n"):
                        return
                    state = self.refresh(json.loads(line))
                    events = self.log.since(last_event, sources={"tor", "relay"}, limit=80)
                    if events:
                        last_event = events[-1]["id"]
                        state["events"] = [[e["level"], e["source"], e["message"][:1024]] for e in events]
                    conn.sendall(json.dumps(state).encode() + b"\n")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.log.warn("tor", "Lost the dashboard connection. Stopping the VPN relay and Tor client.")
        finally:
            self.stop()
            self.log.clear()


def serve(args) -> int:
    """Serve a private socket only. The health probe never configures routes or the VPN firewall."""
    import fcntl

    from . import geoban
    health = Health.parse(args.health)
    forward = Forwarding(args.gluetun_key_file, args.port_file, args.port)
    if args.port is not None and not forward.read():
        raise ConfigError("Choose a dedicated forwarded TCP port, not a service port.")
    path = args.socket_dir
    if not path.is_absolute() or any(c in str(path) for c in '\r\n"\\'):
        raise ConfigError("Choose an absolute path for the private Tor socket folder.")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ConfigError("The Tor socket folder must belong to this user with permissions 0700.")
    service = TorService(path, health, forward)
    address = path / CONTROL
    with (path / "service.lock").open("a") as lock, socket.socket(socket.AF_UNIX) as server:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ConfigError("A Tor service is already using this socket folder.") from None
        address.unlink(missing_ok=True)
        server.bind(str(address))
        server.listen(1)
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        threading.Thread(target=geoban.maintain, args=(service.log,), daemon=True).start()
        print("Waiting for the dashboard. Neither Tor nor the relay starts on its own.", flush=True)
        try:
            while True:
                conn, _ = server.accept()
                with conn:
                    service.session(conn)
        except KeyboardInterrupt:
            return 0
        finally:
            service.stop()
            address.unlink(missing_ok=True)

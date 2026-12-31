"""Dashboard end of the private Tor service. Never fall back to a local Tor or relay."""
from __future__ import annotations

import json
import os
import select
import socket
import socketserver
import threading
from pathlib import Path

from .config import ConfigError
from .events import EventLog
from .relay import RelaySpec
from .tormanager import TorManager
from .torservice import CLIENT_FIELDS, CONTROL, MAX_MESSAGE, RELAY_FIELDS, SOCKS


class _OnionConnection(socketserver.BaseRequestHandler):
    """Adapt the app's existing loopback SOCKS clients to Tor's private Unix listener, byte for byte."""

    def handle(self) -> None:
        link = self.server.link
        client = link.client
        if not client or not client.ready:
            return
        try:
            with socket.socket(socket.AF_UNIX) as onion:
                onion.settimeout(30)
                self.request.settimeout(30)
                onion.connect(str(link.directory / SOCKS))
                peers = {onion: self.request, self.request: onion}
                while True:
                    readable, _, _ = select.select(list(peers), [], [], 120)
                    if not readable:
                        return
                    for source in readable:
                        data = source.recv(65536)
                        if not data:
                            return
                        peers[source].sendall(data)
        except OSError:
            return  # Tor stopped or the visitor hung up. There is no second destination.


class Sidecar:
    def __init__(self, directory: Path, log: EventLog):
        self.directory, self.log = directory, log
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.stream = None
        self.status: dict = {}
        self.client: SidecarTor | None = None
        self.relay = SidecarRelay(self)
        self._proxy: socketserver.ThreadingTCPServer | None = None

    @classmethod
    def configured(cls, log: EventLog) -> Sidecar | None:
        value = os.environ.get("LEGALPRIVACY_TOR_SIDECAR")
        if value is None:
            return None
        if not Path(value).is_absolute() or not hasattr(socket, "AF_UNIX"):
            raise ConfigError("Set LEGALPRIVACY_TOR_SIDECAR to the private Tor service's absolute socket folder.")
        link = cls(Path(value), log)
        threading.Thread(target=link._watch, name="tor-service", daemon=True).start()
        return link

    def socks_port(self) -> int:
        if self._proxy is None:
            server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _OnionConnection)
            server.daemon_threads = True
            server.link = self
            threading.Thread(target=server.serve_forever, name="tor-socks", daemon=True).start()
            self._proxy = server
        return self._proxy.server_address[1]

    def _watch(self) -> None:
        while not self.closed.is_set():
            self.sync()
            self.closed.wait(2)

    def _disconnect(self) -> None:
        if self.stream:
            try:
                self.stream.close()
            except OSError:
                pass  # the socket has already gone away
            self.stream = None

    def close(self) -> None:
        self.closed.set()
        with self.lock:
            self._disconnect()  # EOF also stops both processes after a dashboard crash.
            self.status = {}
            if self.client:
                self.client.update({})
                self.client = None
            if self._proxy:
                self._proxy.shutdown()
                self._proxy.server_close()

    def sync(self, action: str = "") -> dict:
        """Renew a single connection's lease. Do not replay one-shot actions on an uncertain response."""
        with self.lock:
            if self.closed.is_set():
                return {}
            request = {"client": {k: getattr(self.client, k) for k in CLIENT_FIELDS} if self.client else None,
                       "relay": {k: getattr(self.relay.spec, k) for k in RELAY_FIELDS} if self.relay.spec else None,
                       "action": action}
            before = self.problem, self.relay.problem, self.status.get("port")
            try:
                if not self.stream:
                    with socket.socket(socket.AF_UNIX) as sock:
                        sock.settimeout(25)  # include a clean Tor shutdown
                        sock.connect(str(self.directory / CONTROL))
                        self.stream = sock.makefile("rwb")
                self.stream.write(json.dumps(request).encode() + b"\n")
                self.stream.flush()
                reply = json.loads(self.stream.readline(MAX_MESSAGE))
                if not isinstance(reply.get("relay"), dict) or not isinstance(reply.get("client"), dict):
                    raise ValueError
                for level, source, message in reply.pop("events", []):
                    self.log.add(level, source, message)
                self.status = reply
            except (OSError, ValueError, TypeError, AttributeError):
                self._disconnect()
                self.status = {}
            if self.client:
                self.client.update(self.status.get("client", {}))
            if before != (self.problem, self.relay.problem, self.status.get("port")):
                if self.problem:
                    self.log.warn("tor", self.problem)
                elif self.relay.problem and self.relay.spec:
                    self.log.warn("relay", self.relay.problem)
                else:
                    port = self.status.get("port")
                    self.log.info("tor", "VPN service answered." + (f" Forwarded TCP port: {port}." if port else ""))
            return self.status

    @property
    def problem(self) -> str:
        if not self.status:
            return "The VPN Tor service is not answering. Check the shared socket folder and service."
        if self.status.get("healthy") is not True:
            return "The VPN is not ready. The Tor client and relay wait for it to reconnect."
        return ""


class SidecarTor(TorManager):
    """Like an external client, but the service owns its lifecycle and reports actual bootstrap progress."""

    def __init__(self, link: Sidecar, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.link = link
        self.remote: dict = {}

    def start(self) -> None:
        with self.link.lock:
            self.socks_port = self.link.socks_port()
            self.link.client = self
            self.link.sync("restart" if self.state == "error" else "")

    def stop(self) -> None:
        with self.link.lock:
            if self.link.client is self:
                self.link.client = None
                self.link.sync()
            self.remote = {}
            self.state, self.error, self.bootstrap_pct = "stopped", None, 0

    def restart(self) -> None:
        with self.link.lock:
            if self.link.client is self:
                self.link.sync("restart")
            else:
                self.start()

    def new_identity(self, spare_browser: bool = True) -> bool:
        with self.link.lock:
            return self.link.client is self and bool(self.link.sync("newnym").get("client", {}).get("sent"))

    def update(self, remote: dict) -> None:
        self.remote = remote
        self.state = remote.get("state", "error")
        self.error = self.link.problem or remote.get("error")
        self.bootstrap_pct = remote.get("bootstrap_pct", 0)
        self.version_status, self.alert = remote.get("version_status"), remote.get("alert")
        self.stats = remote

    def snapshot(self) -> dict:
        return {**(self.remote or super().snapshot()), "mode": "VPN service", "state": self.state,
                "error": self.error, "socks": self.socks_addr if self.socks_port else None, "control": None,
                "sidecar": True, "dns": self.dns_info()}


class SidecarRelay:
    """Retain an outstanding start across VPN reconnects, never across Stop or a failed manual start."""

    def __init__(self, link: Sidecar):
        self.link = link
        self.spec: RelaySpec | None = None

    @property
    def problem(self) -> str:
        if self.link.problem:
            return self.link.problem
        if not self.link.status.get("forward"):
            return "No port forwarding configured. Assign a dedicated VPN port to the Tor service to run a relay."
        if not self.link.status.get("port"):
            return "Waiting for one valid forwarded TCP port. Check the VPN and its port settings."
        if not self.link.status.get("installed"):
            return "Install Tor in the VPN service."
        return self.link.status.get("relay", {}).get("error") or ""

    @property
    def state(self) -> str:
        if not self.spec:
            return "stopped"
        return self.link.status.get("relay", {}).get("state", "error") if not self.problem else "error"

    @property
    def running(self) -> bool:
        return self.state in ("starting", "running")

    @property
    def torrc(self) -> str:
        return self.link.status.get("relay", {}).get("torrc", "")

    def snapshot(self) -> dict:
        status = self.link.status.get("relay", {})
        return {"log": [], "reachable": None, "fingerprint": None, **status, "state": self.state,
                "requested": bool(self.spec), "error": self.problem if self.spec else None,
                "hint": self.problem or status.get("hint")}

    def start(self, spec: RelaySpec, *, automatic: bool = False) -> None:
        spec.validate()
        with self.link.lock:
            if self.spec:
                raise RuntimeError("The VPN relay is already requested. Stop it first.")
            self.spec = spec
            self.link.sync()
            if not self.running:
                why = self.problem or "The VPN relay could not start."
                self.link.log.warn("relay", why)
                if not automatic:
                    self.spec = None
                    self.link.sync()
                    raise ConfigError(why)

    def stop(self) -> None:
        with self.link.lock:
            self.spec = None
            if not self.link.sync():
                self.link.log.warn("relay", "Could not confirm the relay stopped. The service stops on loss of contact.")

    def wipe_data(self) -> bool:
        with self.link.lock:
            return not self.spec and bool(self.link.sync("wipe").get("wiped"))

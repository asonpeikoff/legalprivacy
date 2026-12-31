"""Runs the optional Tor relay as its OWN Tor process.

It is separate from the client Tor that the noise uses: its own data directory under app_dir()/relay/,
its own ports (an ORPort only: no SOCKS, no control port), its own log. It starts with the app by default (a public non-exit relay), and it
only ever runs a middle relay or a bridge (never an exit): the torrc comes from relay.generate_torrc, which pins
the exit policy to reject-all.
"""
from __future__ import annotations

import atexit
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import weakref
from collections import deque
from pathlib import Path
from typing import Any, Callable

from .events import EventLog
from .paths import relay_dir, write_private
from .relay import RelaySpec, generate_torrc
from .tormanager import _IS_WIN, find_tor_binary

TAIL_LINES = 200
# Tor can include the tested IPv4 or IPv6 endpoint between "ORPort" and the result.
ORPORT_RE = r"\bORPort(?: \S+:\d+)?"
REACHABLE_RE = re.compile(r"Self-testing indicates your " + ORPORT_RE + r" is reachable\b")
UNREACHABLE_RE = re.compile(ORPORT_RE + r" is not reachable\b")
BOOTSTRAP_RE = re.compile(r"Bootstrapped (\d+)%")
FINGERPRINT_RE = re.compile(r"identity key fingerprint is '([A-Za-z0-9]{1,19}) ([0-9A-F]{40})'")


def monthly_estimate(megabytes_per_second: float) -> dict:
    """The most a bandwidth cap lets through, per month, in each direction (a relay rarely fills it)."""
    gb = megabytes_per_second * 86400 * 30 / 1000
    return {"max_gb_per_direction": round(gb, 1), "max_gb_total": round(gb * 2, 1)}


def relay_estimate_text(speed: int) -> str:
    estimate = monthly_estimate(speed / 1_000_000)
    return (f"{speed:,} bytes/s ({speed * 8 / 1_000_000:g} Mbps) each way. At full speed, up to about "
            f"{estimate['max_gb_per_direction']:,.0f} GB a month each way ({estimate['max_gb_total']:,.0f} GB in total). "
            "A relay usually uses much less.")


def _port_free(host: str, port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


class RelayManager:
    """start / stop / status for one relay process. Thread-safe; start() returns quickly."""

    def __init__(self, log: EventLog, find_binary: Callable[[], str | None] = find_tor_binary):
        self.log = log
        self._find_binary = find_binary
        self.state = "stopped"              # stopped | starting | running | error
        self.error: str | None = None
        self.spec: RelaySpec | None = None
        self.torrc: str = ""
        self.pid: int | None = None
        self.started_at: float | None = None
        self.bootstrap_pct = 0
        self.reachable: bool | None = None  # None = not known yet
        self.fingerprint: str | None = None
        self.tail: deque[str] = deque(maxlen=TAIL_LINES)
        self._proc: subprocess.Popen | None = None
        self._lock = threading.RLock()
        self._stopping = False
        self._registered = False
        self.auto_restart = True            # a relay that stops by itself is started again (at most RESTARTS_PER_HOUR)
        self._restarts: list[float] = []

    RESTARTS_PER_HOUR = 3

    # ── paths ───────────────────────────────────────────────────────────────
    @staticmethod
    def data_dir() -> Path:
        d = relay_dir() / "data"
        d.mkdir(parents=True, exist_ok=True)
        try:
            d.chmod(0o700)
        except OSError:
            pass
        return d

    # ── lifecycle ───────────────────────────────────────────────────────────
    @property
    def running(self) -> bool:
        return self.state in ("starting", "running")

    def start(self, spec: RelaySpec) -> None:
        """Validate, write the torrc and launch. Raises RelayConfigError for a bad setting and RuntimeError
        for anything else the user can act on (no Tor installed, port in use)."""
        torrc_dir_preview = str(relay_dir() / "data")
        generate_torrc(spec, data_dir=torrc_dir_preview)          # validates before anything is touched
        with self._lock:
            if self.running:
                raise RuntimeError("The relay is already running. Stop it first to change its settings.")
            binary = self._find_binary()
            if not binary:
                raise RuntimeError("Tor is not installed yet. Start Tor once from the Tor tab (it installs the "
                                   "official bundle), then come back.")
            if not _port_free("0.0.0.0", spec.or_port):
                raise RuntimeError(f"Port {spec.or_port} is already in use on this computer. Pick another one.")
            data = self.data_dir()
            self._reap_orphan(data)
            self.torrc = generate_torrc(spec, data_dir=str(data))
            torrc_path = relay_dir() / "torrc"
            write_private(torrc_path, self.torrc)
            env = os.environ.copy()
            libdir = str(Path(binary).parent)
            env["LD_LIBRARY_PATH"] = libdir + os.pathsep + env.get("LD_LIBRARY_PATH", "")
            env["DYLD_LIBRARY_PATH"] = libdir + os.pathsep + env.get("DYLD_LIBRARY_PATH", "")
            self.spec, self.error, self.pid = spec, None, None
            self.bootstrap_pct, self.reachable, self.fingerprint = 0, None, None
            self.tail.clear()
            self._stopping = False
            try:
                proc = subprocess.Popen(
                    [binary, "-f", str(torrc_path)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
                    creationflags=0x08000000 if _IS_WIN else 0)
            except OSError as exc:
                self.state, self.error = "error", f"Could not start Tor: {exc.strerror or exc}"
                self.log.error("relay", self.error)
                raise RuntimeError(self.error) from None
            self._proc, self.pid, self.started_at, self.state = proc, proc.pid, time.time(), "starting"
            if not self._registered:
                ref = weakref.ref(self)
                atexit.register(lambda: (lambda m: m and m.stop())(ref()))      # never outlive the app
                self._registered = True
        self.log.info("relay", f"Starting a {spec.mode} relay (public).")
        threading.Thread(target=self._pump, args=(proc,), daemon=True, name="relay-log").start()

    def _reap_orphan(self, data: Path) -> None:
        """A relay Tor left over from an earlier run (the app was killed or crashed) still holds the data folder's lock
        and the new one exits with 'another Tor process is running with the same data directory'. If the process that
        holds it is clearly this app's own relay (its command line names our relay folder), stop it; otherwise explain."""
        try:
            pid = int((data / "lock").read_text(encoding="utf-8", errors="ignore").strip().split()[0])
        except (OSError, ValueError, IndexError):
            return
        if pid == os.getpid():
            return
        try:
            import psutil
            proc = psutil.Process(pid)
            cmd = " ".join(proc.cmdline())
        except Exception:
            return                                   # not running (the lock file is stale: Tor ignores it) or unreadable
        if str(relay_dir()) not in cmd:
            raise RuntimeError(f"Another program (process {pid}) is using the relay's data folder. Close it, or stop that "
                               "process, then start the relay again.")
        try:                                         # still owned by a running legalPrivacy window: leave it alone
            parent = " ".join(psutil.Process(proc.ppid()).cmdline()).lower()
        except Exception:
            parent = ""
        if proc.ppid() == os.getpid():               # this very process started it (an update restart keeps the pid): ours
            parent = ""
        if "legalprivacy" in parent:
            raise RuntimeError("Another legalPrivacy window is already running the relay. Use that window, or close it "
                               "first.")
        self.log.info("relay", f"Stopping a relay left running by an earlier run (process {pid}).")
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=4)
            except Exception:
                raise RuntimeError(f"A relay from an earlier run (process {pid}) would not stop. Stop that process, "
                                   "then start the relay again.") from None

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._stopping = True
        if proc and proc.poll() is None:
            self.log.info("relay", "Stopping the relay…")
            try:
                proc.terminate()
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    pass
            except OSError:
                pass
            self.log.info("relay", "Relay stopped.")
        with self._lock:
            if proc is self._proc:
                self._proc, self.pid = None, None
                self.state, self.error = "stopped", None
                self.bootstrap_pct, self.reachable = 0, None

    def wipe_data(self) -> bool:
        """Delete the relay's keys and data. Refuses (returns False) while the relay is running."""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return False
        shutil.rmtree(relay_dir(), ignore_errors=True)
        self.fingerprint = None
        return True

    # ── reading the process output ──────────────────────────────────────────
    def _pump(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:                      # type: ignore[union-attr]
            line = line.rstrip()
            if line:
                self._line(proc, line)
        code = proc.wait()
        with self._lock:
            if proc is not self._proc or self._stopping:
                return
            self.state, self.pid = "error", None
            self.error = self.stop_reason(code, list(self.tail))
            spec = self.spec
        self.log.error("relay", self.error)
        self._maybe_restart(proc, spec)

    @staticmethod
    def stop_reason(code: int | None, tail: list[str]) -> str:
        """Why the relay's Tor ended, in plain words, with the last thing it said. Exit code 0 is not a crash: Tor was
        told to stop (by another program, the system, or a cleanup) and exited cleanly; a signal shows as a negative
        code; anything else is Tor refusing to run, and its last error line says why."""
        said = next((ln for ln in reversed(tail) if "[err]" in ln), None) or \
            next((ln for ln in reversed(tail) if "[warn]" in ln), None) or (tail[-1] if tail else "")
        said = said.split("] ", 1)[-1].strip()[:240] if said else ""
        if code == 0 or (code is not None and code < 0):
            why = (f"The relay's Tor was told to stop and exited cleanly (exit code {code}): another program, the "
                   "system or a cleanup ended it; it did not crash.")
        else:
            why = (f"The relay's Tor refused to keep running (exit code {code}). Common causes are a port that is "
                   "already in use or a folder the app can't write to.")
        return why + (f" Its last words: “{said}”" if said else "")

    def restart_delay(self) -> float | None:
        """Share the retry budget with the VPN service, which must recheck the forward before a retry."""
        import random
        now = time.time()
        self._restarts = [t for t in self._restarts if now - t < 3600]
        if len(self._restarts) >= self.RESTARTS_PER_HOUR:
            self.log.warn("relay", f"The relay stopped {len(self._restarts) + 1} times within an hour, so it is left "
                                   "off. Read its log on the Tor tab, then start it again there.")
            return None
        self._restarts.append(now)
        return random.uniform(20.0, 90.0)

    def _maybe_restart(self, proc, spec) -> None:
        """Start a relay that stopped by itself again, after a short wait; at most RESTARTS_PER_HOUR an hour."""
        if not self.auto_restart or spec is None:
            return
        wait = self.restart_delay()
        if wait is None:
            return

        def again():
            time.sleep(wait)
            with self._lock:
                if self._proc is not proc or self._stopping or self.running:
                    return                          # stopped, or started again by you in the meantime
            try:
                self.log.info("relay", "Starting the relay again after it stopped by itself.")
                self.start(spec)
            except Exception as exc:
                self.log.warn("relay", f"The relay could not be started again: {exc}")
        threading.Thread(target=again, daemon=True, name="relay-restart").start()
        self.log.info("relay", f"The relay will be started again in about {wait:.0f} seconds.")

    def _line(self, proc: subprocess.Popen, line: str) -> None:
        with self._lock:
            if proc is not self._proc:
                return
            self.tail.append(line)
            m = BOOTSTRAP_RE.search(line)
            if m:
                self.bootstrap_pct = int(m.group(1))
            f = FINGERPRINT_RE.search(line)
            if f:
                self.fingerprint = f.group(2)
            if self.state == "starting" and (f or "You are running a new relay" in line or self.bootstrap_pct >= 100):
                self.state = "running"
                self.log.info("relay", "The relay is running.")
            if REACHABLE_RE.search(line):
                self.reachable = True
            elif "not managed to confirm reachability" in line or UNREACHABLE_RE.search(line):
                self.reachable = False
            if "[err]" in line and self.state != "error":
                self.error = line.split("] ", 1)[-1][:300]

    # ── status ──────────────────────────────────────────────────────────────
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            sp = self.spec
            uptime = int(time.time() - self.started_at) if self.started_at and self.running else 0
            return {
                "state": self.state, "error": self.error, "pid": self.pid, "uptime": uptime,
                "mode": sp.mode if sp else None,
                "or_port": sp.or_port if sp else None, "bootstrap_pct": self.bootstrap_pct,
                "reachable": self.reachable, "fingerprint": self.fingerprint,
                "hint": self._hint(uptime),
                "log": list(self.tail)[-80:],
            }

    def _hint(self, uptime: int) -> str | None:
        if self.state != "running":
            return None
        if self.reachable is False:
            return ("Tor could not connect to your relay from the outside. Check that the router forwards the "
                    "ORPort to this computer and that the firewall allows it.")
        if self.reachable is None and uptime > 600:
            return "Still waiting for Tor's reachability check. A new relay can take a while; keep the log open."
        return None

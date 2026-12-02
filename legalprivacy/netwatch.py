"""How busy is this computer's connection? (optional; ideas from NoisyCompany and DNoiSe)

Reads the operating system's own byte counters for all network interfaces (loopback
excluded) and turns them into a rate. Nothing is captured or inspected: only totals.

Modes (Settings → Extras → Your own activity):
  balance  keep your total traffic steady (default): the more you use the connection, the less noise, and the
           reverse, so your traffic plus the noise stays about the same (see Balancer)
  off      ignore it: the noise keeps its own schedule
"""
from __future__ import annotations

import platform
import re
import subprocess
import time


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def total_bytes() -> int | None:
    """Received + sent bytes on all non-loopback interfaces since boot, or None if unknown."""
    system = platform.system()
    try:
        if system == "Linux":
            total = 0
            with open("/proc/net/dev", encoding="utf-8") as fh:
                for line in fh.readlines()[2:]:
                    name, _, data = line.partition(":")
                    if name.strip() == "lo":
                        continue
                    f = data.split()
                    total += int(f[0]) + int(f[8])
            return total
        if system == "Darwin":
            seen, total = set(), 0
            for line in _run(["netstat", "-ibn"]).splitlines()[1:]:
                f = line.split()
                if len(f) >= 10 and f[0] not in seen and not f[0].startswith("lo") and f[6].isdigit():
                    seen.add(f[0])
                    total += int(f[6]) + int(f[9])
            return total or None
        if system == "Windows":
            m = re.search(r"Bytes\s+(\d+)\s+(\d+)", _run(["netstat", "-e"]))
            return int(m.group(1)) + int(m.group(2)) if m else None
    except (OSError, ValueError, IndexError):
        return None
    return None


class NetWatch:
    """Your own traffic rate, minus what legalPrivacy itself moved."""

    def __init__(self, reader=total_bytes, clock=time.monotonic):
        self.reader, self.clock = reader, clock
        self._last: tuple[float, int] | None = None
        self.rate_kbps = 0.0
        self.last_active = clock()

    def sample(self, own_bytes_since_last: int = 0) -> float | None:
        now, total = self.clock(), self.reader()
        if total is None:
            return None
        if self._last is not None:
            dt = max(0.5, now - self._last[0])
            mine = max(0, total - self._last[1] - own_bytes_since_last)
            self.rate_kbps = mine * 8 / 1000 / dt
            if self.rate_kbps > 20:
                self.last_active = now
        self._last = (now, total)
        return self.rate_kbps

    def idle_for(self) -> float:
        return self.clock() - self.last_active


class Balancer:
    """Keeps your total traffic steady: the more you use the connection yourself, the less noise, and the reverse.

    `full` is what the noise moves when nothing holds it back (estimated from what it moves now, scaled up by the share
    it was skipping). `skip` is the share of noise turns to skip: your own rate over that full rate, at most 1. Then
    your traffic plus the noise stays near `full` whatever you do (own + full * (1 - own / full) = full)."""

    def __init__(self, alpha: float = 0.2):
        self.alpha, self.full, self.skip = alpha, None, 0.0

    def update(self, own_kbps: float, noise_kbps: float) -> float:
        est = max(0.0, noise_kbps) / max(0.05, 1.0 - self.skip)
        a = self.alpha * (1.0 - self.skip)         # a mostly-skipped stretch says little about the full rate
        self.full = est if self.full is None else (1 - a) * self.full + a * est
        self.skip = min(1.0, max(0.0, own_kbps) / self.full) if self.full > 1e-6 else 0.0
        return self.skip

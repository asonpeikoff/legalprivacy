"""Graph history: how many hits succeeded or failed in each minute, per kind of traffic, for the dashboard's graphs.

Only counts are kept: no address, site, search or identity ever goes in here. It is separate from the App log and
Requests list, so clearing those never touches it (and it never touches them). With history_keep_days above 0 the counts
are also saved in one owner-only file for that many days, so the graphs survive a restart. With 0 nothing is written to
disk (any older file is deleted) and the counts live only until the app quits. Clearing it, or Panic (medium and hard),
wipes both the memory and the file.
"""
from __future__ import annotations

import atexit
import json
import threading
import time
from pathlib import Path
from typing import Callable

MAX_DAYS = 30
SAVE_EVERY = 60.0


class History:
    def __init__(self, path: Path, keep_days: int = 7, clock: Callable[[], float] = time.time):
        self.path, self.clock = Path(path), clock
        self.keep_days = max(0, min(MAX_DAYS, int(keep_days)))
        self._m: dict[int, list[int]] = {}        # minute (epoch // 60) → [web, tor, failed pages, lookups etc., failed lookups etc.]
        self._lock = threading.Lock()
        self._dirty, self._last_save = False, 0.0
        self._load()
        atexit.register(self.flush)

    # ── recording ──
    def note(self, lane: str, ok: bool, error: str | None = None, page: bool = True) -> None:
        """One finished hit. A site that is simply offline is not counted as a failure (as on the dashboard)."""
        if not ok and "offline" in (error or ""):
            return
        now = self.clock()
        k = int(now // 60)
        with self._lock:
            row = self._m.setdefault(k, [0, 0, 0, 0, 0])
            row[(2 if page else 4) if not ok else 3 if not page else 1 if lane == "tor" else 0] += 1
            self._dirty = True
            due = now - self._last_save >= SAVE_EVERY
        if due:
            self.flush()

    # ── reading ──
    def series(self, hours: float) -> dict:
        """Buckets for the last `hours`: 5 minutes each up to 6 h, 15 up to 24 h, otherwise 1 hour."""
        hours = max(0.5, min(MAX_DAYS * 24, float(hours)))
        size = 1 if hours <= 1 else 5 if hours <= 6 else 15 if hours <= 24 else 60       # minutes per bucket
        end = int(self.clock() // 60) // size * size + size                               # exclusive, bucket aligned
        n = int(-(-hours * 60 // size))
        start = end - n * size
        out = [[0, 0, 0, 0, 0] for _ in range(n)]
        with self._lock:
            for k, row in self._m.items():
                if start <= k < end:
                    b = out[(k - start) // size]
                    for i in range(5):
                        b[i] += row[i]
        return {"bucket_min": size, "start": start * 60, "keep_days": self.keep_days,
                "series": out, "oldest": (min(self._m) * 60) if self._m else None}

    # ── settings, saving, clearing ──
    def set_keep_days(self, days: int) -> None:
        self.keep_days = max(0, min(MAX_DAYS, int(days)))
        if self.keep_days == 0:
            self._remove_file()
        else:
            with self._lock:
                self._dirty = True
            self.flush()

    def _prune(self) -> None:
        cutoff = int(self.clock() // 60) - max(self.keep_days, 1) * 1440
        for k in [k for k in self._m if k < cutoff]:
            del self._m[k]

    def flush(self) -> None:
        if self.keep_days <= 0:
            return
        with self._lock:
            self._prune()
            if not self._dirty:
                return
            data = {"v": 1, "min": {str(k): v for k, v in self._m.items()}}
            self._dirty, self._last_save = False, self.clock()
        try:
            from .paths import write_private
            write_private(self.path, json.dumps(data, separators=(",", ":")))
        except Exception:
            with self._lock:
                self._dirty = True

    def clear(self) -> None:
        with self._lock:
            self._m.clear()
            self._dirty = False
        self._remove_file()

    def _remove_file(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass

    def _load(self) -> None:
        if self.keep_days <= 0:
            self._remove_file()
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._m = {int(k): ([int(x) for x in v[:5]] + [0, 0])[:5] for k, v in raw.get("min", {}).items() if len(v) >= 3}
            self._prune()
        except (OSError, ValueError, TypeError, AttributeError):
            self._m = {}


ACTIVE: History | None = None        # the app's one History; the scheduler reports each finished hit to it


def note_hit(lane: str, ok: bool, error: str | None = None, page: bool = True) -> None:
    h = ACTIVE
    if h is not None:
        try:
            h.note(lane, ok, error, page)
        except Exception:
            pass

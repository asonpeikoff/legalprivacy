"""Saved traffic history: an opt-in SQLite copy of the Requests list and per-minute totals (OFF by default).

When on, each finished noise request is written: time, lane, engine, address, result, load time and what was done
on the page, plus counts per minute. Never written: cookies, tokens, passwords, page contents, or anything about your
own browsing (only the noise's requests reach this module). The file lives in the app's data folder (not the program
folder, so updates leave it alone), readable by its owner only. Anyone who can read it can tell noise from your real
traffic, which is why it is off until you turn it on. Deleting it (the Delete button, or Panic medium and hard)
removes the database and its WAL files.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable

SCHEMA_VERSION = 1
MAX_DAYS = 365
DEFAULT_DAYS = 30
PRUNE_EVERY = 3600.0
SUFFIXES = ("", "-wal", "-shm", "-journal")
FIELDS = ("ts", "lane", "engine", "url", "status", "ok", "error", "latency_ms", "actions")
# One entry per schema version, applied in order. Only ever add to a database: an update must never drop data.
MIGRATIONS = (
    ("CREATE TABLE IF NOT EXISTS requests (id INTEGER PRIMARY KEY, ts REAL NOT NULL, lane TEXT, engine TEXT, url TEXT, "
     "status INTEGER, ok INTEGER, error TEXT, latency_ms REAL, actions TEXT)",
     "CREATE INDEX IF NOT EXISTS requests_ts ON requests (ts)",
     "CREATE TABLE IF NOT EXISTS totals (minute INTEGER NOT NULL, lane TEXT NOT NULL, ok INTEGER NOT NULL, "
     "failed INTEGER NOT NULL, PRIMARY KEY (minute, lane))"),
)
_USERINFO = re.compile(r"([a-z][a-z0-9+.\-]*://)[^/\s?#]*@", re.I)
_SECRET = re.compile(r"([?&#;](?:[\w\-]*(?:token|passw(?:or)?d|secret|session|signature|api_?key)[\w\-]*|key|sig|auth|sid)=)"
                     r"[^&#;\s]*", re.I)


def clean(text) -> str | None:
    """Text safe to keep: no user:password@ in an address, no value of a token or password parameter."""
    if text is None:
        return None
    return _SECRET.sub(r"\1[removed]", _USERINFO.sub(r"\1", str(text)))[:2000]


def clamp_days(days) -> int:
    return max(1, min(MAX_DAYS, int(float(days))))


class TrafficLog:
    def __init__(self, path: Path, enabled: bool = False, keep_days: int = DEFAULT_DAYS,
                 clock: Callable[[], float] = time.time, on_error: Callable[[str], None] | None = None):
        self.path, self.clock, self.on_error = Path(path), clock, on_error
        self.enabled, self.keep_days = bool(enabled), clamp_days(keep_days)
        self.error = ""
        self._db: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._last_prune = 0.0
        try:
            if self.enabled:
                self._open()
            if self.path.exists():
                self.prune()          # the age limit also applies to history kept after switching off
        except Exception as exc:
            self._fail(exc)

    def _fail(self, exc: Exception) -> None:
        msg = f"Traffic history problem: {exc}"
        if msg != self.error and self.on_error:
            self.on_error(msg)
        self.error = msg

    def _open(self) -> sqlite3.Connection:
        with self._lock:
            if self._db is not None:
                if self.path.exists():
                    return self._db
                self._close()                        # removed from outside: start a new file
            self.path.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600))    # SQLite gives -wal the same mode
            try:
                self.path.chmod(0o600)
            except OSError:
                pass
            db = sqlite3.connect(str(self.path), timeout=5, check_same_thread=False)
            try:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version > SCHEMA_VERSION:
                    raise sqlite3.DatabaseError("the saved history was made by a newer legalPrivacy; it was left as it is")
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA synchronous=NORMAL")
                db.execute("PRAGMA secure_delete=ON")
                for v in range(version, SCHEMA_VERSION):
                    with db:
                        db.execute("BEGIN")
                        for statement in MIGRATIONS[v]:
                            db.execute(statement)
                        db.execute(f"PRAGMA user_version={v + 1}")
            except Exception:
                db.close()
                raise
            self._db = db
            return db

    def _close(self) -> None:
        with self._lock:
            if self._db is not None:
                try:
                    self._db.close()
                finally:
                    self._db = None

    # ── writing ──
    def record(self, rec: dict) -> None:
        with self._lock:
            if not self.enabled:
                return
            try:
                db = self._open()
                ok = bool(rec.get("ok"))
                with db:
                    db.execute(f"INSERT INTO requests ({', '.join(FIELDS)}) VALUES ({', '.join('?' * len(FIELDS))})",
                               (rec["ts"], rec.get("lane"), rec.get("engine"), clean(rec.get("url")), rec.get("status"),
                                int(ok), clean(rec.get("error")), rec.get("latency_ms"), clean(rec.get("detail"))))
                    db.execute("INSERT INTO totals VALUES (?, ?, ?, ?) ON CONFLICT (minute, lane) DO UPDATE SET "
                               "ok = ok + excluded.ok, failed = failed + excluded.failed",
                               (int(rec["ts"] // 60), rec.get("lane") or "", int(ok), int(not ok)))
                self.error = ""
                if self.clock() - self._last_prune >= PRUNE_EVERY:
                    self.prune()
            except Exception as exc:
                self._fail(exc)

    def prune(self) -> None:
        with self._lock:
            db = self._open()
            cutoff = self.clock() - self.keep_days * 86400
            with db:
                db.execute("DELETE FROM requests WHERE ts < ?", (cutoff,))
                db.execute("DELETE FROM totals WHERE minute < ?", (int(cutoff // 60),))
            self._last_prune = self.clock()
            if not self.enabled:
                self._close()

    # ── settings ──
    def enable(self) -> None:
        """Start saving. Raises if the file cannot be opened, so the switch never shows on while nothing is saved."""
        with self._lock:
            self._open()
            self.enabled, self.error = True, ""

    def disable(self) -> None:
        with self._lock:
            self.enabled, self.error = False, ""
            self._close()

    def set_keep_days(self, days) -> None:
        with self._lock:
            self.keep_days = clamp_days(days)
            if self.path.exists():
                self.prune()

    def delete(self) -> None:
        """Remove the database and its side files. Raises OSError if a file could not be removed."""
        with self._lock:
            self._close()
            self.error = ""
            for suffix in SUFFIXES:
                Path(f"{self.path}{suffix}").unlink(missing_ok=True)

    # ── reading ──
    def size(self) -> int:
        total = 0
        for suffix in SUFFIXES:
            try:
                total += os.path.getsize(f"{self.path}{suffix}")
            except OSError:
                pass
        return total

    def _read(self, sql: str) -> list:
        """Rows from the saved file; an empty list when there is no file. Never creates one."""
        with self._lock:
            if not self.path.exists():
                return []
            if self._db is not None:
                return self._db.execute(sql).fetchall()
            db = sqlite3.connect(str(self.path), timeout=5)
            try:
                return db.execute(sql).fetchall()
            finally:
                db.close()

    def status(self) -> dict:
        records, error = 0, self.error
        try:
            rows = self._read("SELECT COUNT(*) FROM requests")
            records = rows[0][0] if rows else 0
        except sqlite3.Error as exc:
            error = error or f"The saved history cannot be read: {exc}"
        return {"enabled": self.enabled, "keep_days": self.keep_days, "records": records, "bytes": self.size(),
                "exists": self.path.exists(), "path": str(self.path), "error": error}

    def export(self, fmt: str) -> str:
        rows = [dict(zip(FIELDS, r)) for r in self._read(f"SELECT {', '.join(FIELDS)} FROM requests ORDER BY ts, id")]
        if fmt == "json":
            totals = [{"minute_start": m * 60, "lane": lane, "ok": ok, "failed": failed} for m, lane, ok, failed in
                      self._read("SELECT minute, lane, ok, failed FROM totals ORDER BY minute, lane")]
            hourly = [{"hour_start": h * 3600, "lane": lane, "ok": ok, "failed": failed} for h, lane, ok, failed in
                      self._read("SELECT minute / 60, lane, SUM(ok), SUM(failed) FROM totals GROUP BY 1, 2 ORDER BY 1, 2")]
            return json.dumps({"requests": rows, "minute_totals": totals, "hourly_totals": hourly}, indent=1)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(FIELDS)
        for row in rows:    # a leading = + - @ would run as a formula in a spreadsheet
            w.writerow([f"'{v}" if isinstance(v, str) and v[:1] in "=+-@" else v for v in row.values()])
        return out.getvalue()


ACTIVE: TrafficLog | None = None     # the app's one TrafficLog; the scheduler reports each finished request to it


def record(rec: dict) -> None:
    log = ACTIVE
    if log is not None:
        log.record(rec)

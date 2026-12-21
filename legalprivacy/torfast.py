"""Fast recovery for a Tor whose SOCKS door fails right after it starts.

The slow rules (keepalive.py's ladder, the scheduler's "4 failed onion visits in a row") count onion VISITS, and visits
are sparse on purpose, so a Tor that could not serve anything at startup took about ten minutes to be given a different
way of connecting. This watches Tor itself instead, every few seconds:

  * does the SOCKS door answer (a SOCKS5 greeting), and has Tor got circuits (GETINFO status/circuit-established)?
  * did the noise's own onion visits just fail with an error about the door itself ("Tor isn't accepting connections")?

Two or three failed checks in a row (about 8 to 12 seconds) ask for new circuits. If it still fails after about 25 seconds
(and Tor has been ready for about 30), Tor is stopped and started again with a DIFFERENT way of connecting (direct, then each
bridge type); then again after a wait that doubles each time, until 5 to 8 ways have been tried. Every number above is a
centre times a fresh draw (0.6 to 1.5), the check interval included, and a new set is drawn for each recovery. Each step is logged, and `snapshot()` is what the Tor pill and the Tor tab show.

The decision (`fast_step`) takes plain numbers, like core_logic.py; every wait is a centre times a drawn number, never a
fixed delay.
"""
from __future__ import annotations

import random
import time
from typing import Callable

from . import core_logic as core

CHECK_EVERY = 4.0            # seconds between checks while starting up or recovering
CALM_EVERY = 20.0            # seconds between checks once Tor has been fine for a while
STARTUP_WINDOW = 600.0       # after Tor becomes ready, check often for this long
FAILS_FOR_NEWID = 2          # failed checks in a row before new circuits are asked for (about 8 s)
ROTATE_AFTER = 25.0          # centre: seconds after the new circuits request, still failing, before another way is tried
ROTATE_EVERY = 45.0          # centre: and every this often after that
OK_TO_CLEAR = 2              # good checks in a row that end a recovery
MIN_READY_BEFORE_ROTATE = 30.0   # Tor must have been "ready" this long before another way is tried (a slow bridge has finished)
MAX_ROTATIONS = 6            # ways tried in one recovery; after that the slower rules (keepalive.py) carry on alone
ROTATE_BACKOFF_CAP = 600.0   # the wait between ways doubles each time, up to this (centre)

_DOOR_WORDS = ("isn't accepting", "isnt accepting", "socks", "proxy", "connection refused")
_SITE_WORDS = ("0xf", "onion address", "hidden service", "descriptor", "offline", "moved")


def door_fault(error: str | None) -> bool:
    """True when a failed visit's error is about Tor's SOCKS door and not about one dead onion site."""
    e = (error or "").lower()
    return bool(e) and not any(w in e for w in _SITE_WORDS) and any(w in e for w in _DOOR_WORDS)


def fast_step(fails: int, steps_done: int, since_last_step: float, u: float = 4 / 9,
              ready_for: float = 1e9, rotations: int = 0, fails_needed: int = FAILS_FOR_NEWID,
              min_ready: float = MIN_READY_BEFORE_ROTATE, max_rotations: int = MAX_ROTATIONS) -> str | None:
    """What to do now. fails: failed checks in a row. steps_done: steps taken in this recovery. since_last_step: seconds
    since the last one. u: a uniform(0, 1) draw that scales the wait. ready_for: seconds Tor has been ready. rotations: other
    ways of connecting tried so far in this recovery. Returns None, "newid" or "rotate".
    A new way is only tried once Tor has been ready for MIN_READY_BEFORE_ROTATE seconds (so a slow bridge is never cut off
    while it is still connecting), the wait doubles with every way tried (45, 90, 180, 360, 600 s ...), and after
    MAX_ROTATIONS the rule stops, leaving the slower rules to carry on. fails_needed, min_ready and max_rotations default to the
    centres above; FastWatch draws its own for every recovery, so none of them is a fixed number."""
    if fails < fails_needed:
        return None
    if steps_done == 0:
        return "newid"
    if rotations >= max_rotations or ready_for < min_ready:
        return None
    base = ROTATE_AFTER if rotations == 0 else min(ROTATE_BACKOFF_CAP, ROTATE_EVERY * 2 ** (rotations - 1))
    return "rotate" if since_last_step >= base * core.scale(u) else None


class FastWatch:
    """The state behind the rule. `tick(now, ready, ok, why)` is one check; it returns the step to take (or None).
    Driven by a thread in the controller; no clocks or threads in here, so tests feed it times."""

    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.redraw()
        self.fails = 0
        self.oks = 0
        self.steps = 0
        self.rotations = 0
        self.last_step_at = 0.0
        self.active_since: float | None = None
        self.last_why = ""
        self.last_action = ""
        self.ready_since: float | None = None
        self.history: list[tuple[float, str]] = []

    def redraw(self) -> None:
        """This recovery's own numbers (a new set after each recovery ends): nothing here runs on a fixed, trackable amount."""
        r = self.rng
        self.fails_needed = r.choice((2, 2, 3))                         # failed checks in a row before new circuits
        self.min_ready = MIN_READY_BEFORE_ROTATE * core.scale(r.random())
        self.max_rotations = r.randint(5, 8)
        self.startup_window = STARTUP_WINDOW * core.scale(r.random())
        self.door_window = 40.0 * core.scale(r.random())                # seconds in which door-faulting visits are counted
        self.door_need = r.choice((2, 2, 3))                            # ...and how many of them count as a failed check
        self.greet_timeout = 2.0 * core.scale(r.random())               # seconds the SOCKS greeting is given

    def note_action(self, now: float, text: str) -> None:
        self.last_action = text
        self.history = (self.history + [(now, text)])[-20:]

    def interval(self, now: float) -> float:
        """Seconds until the next check: often while starting up or recovering, rarely once Tor has been fine a while."""
        base = CHECK_EVERY if (self.active_since is not None or self.ready_since is None
                               or now - self.ready_since < self.startup_window) else CALM_EVERY
        return base * core.scale(self.rng.random())             # every wait is its own draw

    def tick(self, now: float, ready: bool, ok: bool, why: str = "") -> str | None:
        if not ready:                          # Tor is starting or being restarted: its own watchdog handles that
            self.ready_since = None
            self.fails = self.oks = 0
            return None
        if self.ready_since is None:
            self.ready_since = now
        if ok:
            self.fails = 0
            self.oks += 1
            if self.active_since is not None and self.oks >= OK_TO_CLEAR:
                self.note_action(now, f"Tor works again (after {int(now - self.active_since)} s).")
                self.active_since, self.steps, self.rotations = None, 0, 0
                self.redraw()
            return None
        self.oks = 0
        self.fails += 1
        self.last_why = why
        step = fast_step(self.fails, self.steps, now - self.last_step_at, self.rng.random(),
                         now - (self.ready_since if self.ready_since is not None else now), self.rotations,
                         self.fails_needed, self.min_ready, self.max_rotations)
        if step is not None:
            if step == "rotate":
                self.rotations += 1
            if self.active_since is None:
                self.active_since = now
            self.steps += 1
            self.last_step_at = now
            self.fails = 0                     # the next step needs its own failed checks
        return step

    def snapshot(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        return {"active": self.active_since is not None, "since": self.active_since, "steps": self.steps,
                "why": self.last_why, "last": self.last_action, "history": [(t, s) for t, s in self.history[-6:]]}


def run(watch: FastWatch, stop: Callable[[], bool], sleep: Callable[[float], bool],
        check: Callable[[], tuple[bool, bool, str]], act: Callable[[str, str], None],
        clock: Callable[[], float] = time.time) -> None:
    """The loop: check, decide, act, wait. `check()` returns (tor is ready, it is healthy, why not). `act(step, why)`
    does what the step says. `sleep(seconds)` returns True when it is time to stop. Never raises."""
    while not stop():
        now = clock()
        try:
            ready, ok, why = check()
            step = watch.tick(now, ready, ok, why)
            if step:
                act(step, why)
        except Exception:
            pass
        if sleep(watch.interval(clock())):
            return

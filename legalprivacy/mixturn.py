"""Whose turn is it? Keeps the traffic mix you set and the traffic you get the same.

Each kind of page noise (the real browser, the plain lane, Tor) runs on its own thread, so several visits go on at once.
Left alone, a fast lane runs far ahead of a slow one: "60% Tor" used to come out as 10%, because Tor pages take much
longer. So the kind of the NEXT visit is drawn at random, with the mix as the odds:

  * the kind that was drawn is owed one visit; it starts as soon as its lane is free, alongside whatever else is running;
  * the other lanes go on meanwhile, but only until a slow lane is owed MAX_OWED visits. Then they wait for it to start
    one. The order stays random, the lanes overlap, and no lane can run away from the mix;
  * a visit that failed does not count as traffic, so it is still owed;
  * a lane that gets nothing done for about five minutes while the others wait (Tor down, a very long read) is left out of
    the draw until it works again, so one stuck lane never stops the noise.

Only rules and counts here: no network, no sleeping, the clock is passed in.
"""
from __future__ import annotations

import random
import threading
from collections import deque

MAX_OWED = 3                 # visits a lane may owe before the others wait for it
PATIENCE = (4 * 60, 7 * 60)   # how long the others wait for a lane that gets nothing done (drawn each time, seconds)
IDLE_FOR = (30.0, 75.0)      # a lane that turned out to have nothing to do is left out of the draw this long
WINDOW = 3600.0              # "what you really get" is measured over the last hour
ENOUGH = 10                  # visits needed before the measured mix means anything
CORRECT_SLACK = 4.0          # how many visits off the mix it takes to change the odds noticeably


class MixTurn:
    def __init__(self, rng: random.Random):
        self.rng = rng
        self._lock = threading.RLock()
        self.owed: dict[str, int] = {}          # lane -> visits drawn for it and not started (below 0: started early)
        self._wants: str | None = None          # the lane that was drawn while already owing the most: all others wait
        self._held_since: dict[str, float] = {}  # lane -> since when others wait for it with nothing to show for it
        self._patience = self.rng.uniform(*PATIENCE)
        self._out_until: dict[str, float] = {}  # lane -> left out of the draw until then
        self._stuck: set[str] = set()           # lanes left out until they next get a visit done
        self._recent: deque[tuple[float, str, str, bool]] = deque()  # (time, lane, which browser, phone?) of each that worked

    # ── what really happened ──
    def done(self, lane: str, now: float, via: str = "", phone: bool = False) -> None:
        with self._lock:
            self._recent.append((now, lane, via, phone))
            self._stuck.discard(lane)
            self._held_since.pop(lane, None)
            self._trim(now)

    def failed(self, lane: str) -> None:
        """The visit did not work: it is still owed."""
        with self._lock:
            self.owed[lane] = min(2 * MAX_OWED, self.owed.get(lane, 0) + 1)

    def _trim(self, now: float) -> None:
        while self._recent and now - self._recent[0][0] > WINDOW:
            self._recent.popleft()

    def counts(self, now: float) -> dict[str, int]:
        """Visits that worked in the last hour, per lane."""
        with self._lock:
            self._trim(now)
            out: dict[str, int] = {}
            for _t, lane, *_ in self._recent:
                out[lane] = out.get(lane, 0) + 1
            return out

    def served(self, now: float) -> tuple[dict[str, int], int]:
        """Of the web pages (not Tor) that loaded in the last hour: how many each kind of browser opened, and how many were
        opened as a phone."""
        with self._lock:
            self._trim(now)
            web = [(via, phone) for _t, lane, via, phone in self._recent if lane != "tor"]
        out: dict[str, int] = {}
        for via, _ in web:
            out[via] = out.get(via, 0) + 1
        return out, sum(phone for _, phone in web)

    def new_mix(self) -> None:
        """The mix was just changed: visits still owed under the old one are forgotten."""
        with self._lock:
            self.owed.clear()
            self._held_since.clear()
            self._clear_wait()

    def copy_recent(self, other: "MixTurn") -> None:
        with other._lock:
            recent = list(other._recent)
        with self._lock:
            self._recent = deque(recent)

    def left_out(self, now: float) -> set[str]:
        """Lanes that are not getting anything done, so the others no longer wait for them."""
        with self._lock:
            return set(self._stuck)

    # ── the draw ──
    def _odds(self, shares: dict[str, float], now: float) -> dict[str, float]:
        """The mix, leaning a little (at most to half or double) towards a lane that got less than its share lately."""
        got = self.counts(now)
        total = sum(got.get(n, 0) for n in shares)
        whole = sum(shares.values()) or 1.0
        odds = {}
        for n, s in shares.items():
            ahead = got.get(n, 0) - total * s / whole
            odds[n] = s * min(2.0, max(0.5, 2.0 ** (-ahead / CORRECT_SLACK)))
        return odds

    def take(self, lane: str, shares: dict[str, float], now: float) -> bool:
        """May `lane` start its next visit now? shares: every lane that could run now -> its part of the mix."""
        with self._lock:
            for n in [n for n, t in self._out_until.items() if now >= t]:
                del self._out_until[n]
            live = {n: s for n, s in shares.items()
                    if s > 0 and (n == lane or (n not in self._out_until and n not in self._stuck))}
            if lane not in live:
                return False
            if len(live) == 1 or lane in self._stuck:        # nobody to keep in step with, or trying to come back
                self._clear_wait()
                return True
            if self.owed.get(lane, 0) > 0:
                if self._wants == lane:
                    self._clear_wait()                       # the draw that made the others wait takes this one's place
                else:
                    self.owed[lane] -= 1
                return True
            if self._wants is not None and self._wants not in live:
                self._clear_wait()
            if self._wants is not None:
                if now - self._held_since.get(self._wants, now) < self._patience:
                    return False                             # the slow lane goes first
                self._held_since.pop(self._wants, None)
                self._stuck.add(self._wants)
                self.owed[self._wants] = 0
                live.pop(self._wants, None)
                self._clear_wait()
            odds = self._odds(live, now)
            names = list(odds)
            for _ in range(200):
                pick = self.rng.choices(names, weights=[odds[n] for n in names])[0]
                n = self.owed.get(pick, 0)
                if pick == lane and n >= 0:
                    return True
                if n >= MAX_OWED:
                    self._wants = pick
                    if pick not in self._held_since:         # the clock runs until a visit of its works, not just starts
                        self._held_since[pick] = now
                        self._patience = self.rng.uniform(*PATIENCE)
                    return False
                self.owed[pick] = n + 1
            return False

    def _clear_wait(self) -> None:
        self._wants = None

    def went_early(self, lane: str) -> None:
        """A visit that could not wait for its turn (the click on a search result): it uses up the lane's next turn."""
        with self._lock:
            self.owed[lane] = max(-MAX_OWED, self.owed.get(lane, 0) - 1)

    def nothing_to_do(self, lane: str, now: float) -> None:
        """The lane had its turn and had nothing to do with it: draw without it for a moment."""
        with self._lock:
            self.owed[lane] = 0
            self._out_until[lane] = now + self.rng.uniform(*IDLE_FOR)

    def others_wait_for(self, lane: str) -> bool:
        with self._lock:
            return self._wants == lane

    def is_behind(self, lane: str) -> bool:
        """The lane owes more than one visit: it could use a second visit alongside the one it is on."""
        with self._lock:
            return self.owed.get(lane, 0) >= 2

"""The noise never stops while the app is open. A watchdog checks every few seconds and brings it back:

  * it STOPPED (the runner crashed, a restart half-failed, Start at launch failed): it is started again, for ever, with a
    growing wait between tries (5 seconds, then 10, 20 ... up to 5 minutes) so a crash that repeats does not spin;
  * you pressed STOP or PAUSE: that lasts 3 seconds, then it carries on by itself. Only quitting the app ends the noise;
  * it PAUSED ITSELF for any reason except your own daily data limit (that one ends by itself at midnight): it is woken;
  * it is STUCK (the main loop has not moved for twenty minutes) or SILENT (nothing sent for half an hour while some is
    due this hour, or for an hour and a half at all): it is stopped and started;
  * TOR went down (crashed, or failed to start) while onion noise is on: Tor is started again, again with a growing wait.

While the noise is down when it should not be, `alarm()` says why; both windows then flash red and whine until it is back.
After the computer wakes from sleep the stuck and silent checks wait two minutes first, so a lid that was closed overnight
is not mistaken for a hang.
"""
from __future__ import annotations

import time

STALL_SECONDS = 20 * 60
SILENT_SECONDS = 30 * 60          # nothing sent although some of this hour's plan is still to do
SILENT_ANYWAY_SECONDS = 90 * 60   # nothing sent at all: every hour gets a new plan, so this is never right
TOR_FAILING_SECONDS = 4 * 60      # Tor is up, onion visits are being tried and none has worked for this long
TOR_SILENT_SECONDS = 10 * 60      # Tor is up and none was even tried for this long (while some are due)
TOR_RESTART_EVERY = 30 * 60       # Tor itself is restarted at most this often while it is up but not working
TICK_SECONDS = 5
PAUSE_SECONDS = 3                 # how long Stop and Pause last
BACKOFF_FIRST, BACKOFF_MAX = 5.0, 300.0
ALARM_AFTER = 15                  # seconds down before the alarm goes off (a normal restart takes a few)


def backoff(tries: int) -> float:
    """Seconds to wait before try number `tries` + 1: 0 for the first, then 5, 10, 20 ... at most 300."""
    return 0.0 if tries <= 0 else min(BACKOFF_MAX, BACKOFF_FIRST * 2 ** (tries - 1))


class KeepAlive:
    def __init__(self, ctl, clock=time.time):
        self.ctl, self.clock = ctl, clock
        self._tries = 0                    # restarts in a row that did not lead to a healthy run
        self._next_try = 0.0
        self._last_tick = clock()
        self._grace_until = 0.0
        self._tor_nudged_at = 0.0
        self._tor_restart_at = -1e9
        self._tor_nudges = 0
        self._tor_tries, self._tor_next = 0, 0.0
        self._down_since: float | None = None
        self._why = ""
        self._healthy_since: float | None = None

    @staticmethod
    def enabled() -> bool:
        """Always on: the noise never stops while the app is open (the old "Keep it running" switch is gone)."""
        return True

    # ── helpers ───────────────────────────────────────────────────────────────
    def _down(self, now: float, why: str) -> None:
        if self._down_since is None:
            self._down_since = now
        self._why = why
        self._healthy_since = None

    def _up(self, now: float) -> None:
        self._down_since, self._why = None, ""
        if self._healthy_since is None:
            self._healthy_since = now
        elif now - self._healthy_since > 600:       # ten good minutes: the next trouble starts the waits afresh
            self._tries = 0

    def _try(self, now: float, what, label: str) -> str | None:
        """Run `what` (a start or a restart) unless the back-off says wait. Never raises."""
        if now < self._next_try:
            return None
        self._tries += 1
        self._next_try = now + backoff(self._tries)
        try:
            what()
        except Exception as exc:
            wait = backoff(self._tries)
            self.ctl.log.warn("app", f"Could not start the noise again: {exc}. Trying again in {wait:.0f} seconds.")
            return None
        return label

    def alarm(self) -> dict | None:
        """{"reason", "since"} while the noise is down when it should not be (for ALARM_AFTER seconds or more), else None."""
        now = self.clock()
        if self._down_since is None or now - self._down_since < ALARM_AFTER:
            return None
        return {"reason": self._why, "since": self._down_since, "next_try": max(0.0, self._next_try - now)}

    @staticmethod
    def _last_sent(r) -> float:
        last = max([getattr(ln, "last_hit_ts", None) or 0.0 for ln in getattr(r, "lanes", [])] + [0.0])
        log = getattr(r, "hit_log", None)
        if log:
            last = max(last, float(log[-1].get("ts", 0) or 0))
        return max(last, float(getattr(r, "started_at", 0.0) or 0.0))

    @staticmethod
    def _plan_left(r) -> bool:
        """Some of this hour's plan is still to do (an engine with allowance left on an open route)."""
        for ln in getattr(r, "lanes", []):
            if not getattr(ln, "open", True):
                continue
            for e, b in ln.budgets.items():
                if e not in getattr(r, "side_streams", ()) and not b.exhausted:
                    return True
        return False

    def _tor_down(self, now: float) -> str | None:
        """Onion noise is on but Tor itself is not running (it crashed, or failed to start): start it again."""
        ctl = self.ctl
        tm = getattr(ctl, "tor", None)
        r = ctl.runner
        if tm is None or r is None or getattr(ctl, "tor_user_stopped", False) \
                or not any(ln.name == "tor" for ln in r.lanes):
            return None
        if getattr(tm, "state", "") not in ("stopped", "error"):
            self._tor_tries = 0
            return None
        if now < self._tor_next:
            return None
        self._tor_tries += 1
        self._tor_next = now + max(60.0, backoff(self._tor_tries))
        ctl.log.warn("tor", f"Tor is not running ({getattr(tm, 'error', None) or tm.state}). Starting it again.")
        try:
            tm.start()
        except Exception as exc:
            ctl.log.warn("tor", f"Could not start Tor: {exc}")
        return "tor"

    def _tor_check(self, r, now: float) -> str | None:
        """Tor says it is connected but onion visits are not working: after 4 minutes of failures (or 10 minutes in which none was
        even tried while some are due) ask Tor for fresh circuits; if that does not help 4 minutes later, restart Tor (not more
        than every 30 minutes). Never stops anything."""
        lane = next((ln for ln in r.lanes if ln.name == "tor"), None)
        if lane is None or not lane.open or "onion" not in lane.engines or lane.budgets["onion"].exhausted \
                or not getattr(r, "hour_target", 0):
            return None
        idle = time.time() - max(getattr(r, "last_onion_ok", 0.0), getattr(r, "started_at", 0.0))
        limit = TOR_FAILING_SECONDS if getattr(r, "onion_streak", 0) > 0 else TOR_SILENT_SECONDS
        if idle < limit:
            self._tor_nudges = 0
            return None
        if now - self._tor_nudged_at < limit:
            return None
        level = 1 if self._tor_nudges == 0 else 2
        if level == 2 and now - self._tor_restart_at < TOR_RESTART_EVERY:
            level = 1                                    # a restart was done recently: fresh circuits only
        self._tor_nudged_at = now
        self._tor_nudges += 1
        if level == 2:
            self._tor_restart_at = now
        self.ctl.log.warn("tor", f"Tor is connected but no onion visit has worked for {int(idle // 60)} minutes; "
                                 + ("asking for fresh circuits." if level == 1 else "restarting Tor."))
        try:
            self.ctl._tor_trouble(level)
        except Exception as exc:
            self.ctl.log.warn("tor", f"Could not fix Tor: {exc}")
        return "tor"

    # ── the check ─────────────────────────────────────────────────────────────
    def tick(self) -> str | None:
        """One check. Returns what it did ("restarted", "resumed", "woke", "unstuck", "tor") or None."""
        ctl, now = self.ctl, self.clock()
        gap, self._last_tick = now - self._last_tick, now
        if gap > 120:                                   # the computer was asleep: give the loop time to catch up
            self._grace_until = now + 120
        if not getattr(ctl, "wanted_running", False):   # the app is quitting (or has not started the noise yet)
            self._down_since = None
            return None
        resume_at = float(getattr(ctl, "resume_at", 0.0) or 0.0)
        if now < resume_at:                             # your Stop or Pause: it lasts a few seconds
            return None
        r = ctl.runner
        if not ctl.running:
            self._down(now, "The noise is not running.")
            if resume_at:                               # the end of your 3-second Stop
                ctl.resume_at = 0.0
                self._next_try = 0.0
            did = self._try(now, lambda: ctl.start(reason="carrying on by itself (only quitting ends the noise)"),
                            "restarted")
            if did:
                ctl.log.warn("app", "The noise had stopped. Started it again: it only ends when you quit the app.")
            return did
        if r is None:
            return None
        if r.paused is True:                            # your Pause: over after a few seconds
            r.paused = False
            ctl.resume_at = 0.0
            ctl.log.info("app", "Pause over: carrying on (only quitting the app ends the noise).")
            return "resumed"
        if r.paused:                                    # it paused itself ("failures" is the name an old version gave it)
            if r._data_capped():                        # your own daily data limit: it ends at midnight
                self._up(now)
                return None
            r.paused = False
            ctl.log.info("app", "The noise had paused itself. Woke it up.")
            return "woke"
        did = self._tor_down(now) or self._tor_check(r, now)
        if did:
            self._up(now)
            return did
        if now < self._grace_until:
            self._up(now)
            return None
        wall = time.time()
        why = None
        if wall - r.last_beat > STALL_SECONDS:
            why = f"The noise looks stuck (nothing moved for {STALL_SECONDS // 60} minutes)."
        elif getattr(r, "hour_target", 0) >= 1:
            silent = wall - self._last_sent(r)
            if silent > SILENT_ANYWAY_SECONDS or (silent > SILENT_SECONDS and self._plan_left(r)):
                why = f"Nothing has been sent for {int(silent // 60)} minutes although some is due."
        if why is None:
            self._up(now)
            return None
        self._down(now, why)
        did = self._try(now, ctl.restart_for_keepalive, "unstuck")
        if did:
            ctl.log.warn("app", f"{why} Restarted it.")
        return did

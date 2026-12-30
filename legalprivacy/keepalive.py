"""The noise never stops while the app is open. A watchdog checks every few seconds and brings it back:

  * it STOPPED (the runner crashed, a restart half-failed, Start at launch failed): it is started again, for ever, with a
    growing wait between tries (5 seconds, then 10, 20 ... up to 5 minutes) so a crash that repeats does not spin;
  * you pressed STOP or PAUSE: that lasts 3 seconds, then it carries on by itself. Only quitting the app ends the noise;
  * it PAUSED ITSELF for any reason except your own daily data limit (that one ends by itself at midnight): it is woken;
  * it is STUCK (the main loop has not moved for twenty minutes) or SILENT (nothing sent for half an hour while some is
    due this hour, or for an hour and a half at all): it is stopped and started;
  * TOR went down (crashed, or failed to start) while onion noise is on: Tor is started again, again with a growing wait.
  * TOR has just connected: a test page is loaded within a minute. If nothing loads, the fixes below follow one after the
    other, each with its own test page, instead of waiting for their times;
  * TOR is up but no onion page has loaded: after 5 minutes a test page is loaded at once. If it loads, Tor works and that is
    the end of it (only the noise's Tor lane gets a fresh start if its own visits were failing). If it does not, after 8 a
    new identity, after 11 Tor is restarted, after 13 its saved state is deleted and the next way of connecting is tried,
    and at 15 minutes the alarm goes off (the restarts go on every 10 minutes until a page loads);

While the noise is down when it should not be, `alarm()` says why; both windows then flash red and whine until it is back.
After the computer wakes from sleep the stuck and silent checks wait two minutes first, so a lid that was closed overnight
is not mistaken for a hang.
"""
from __future__ import annotations

import random
import threading
import time

from . import core_logic as core
from .members import runners
from .timing import about

STALL_SECONDS = 20 * 60
SILENT_SECONDS = 30 * 60          # nothing sent although some of this hour's plan is still to do
SILENT_ANYWAY_SECONDS = 90 * 60   # nothing sent at all: every hour gets a new plan, so this is never right
# The Tor ladder: how long (seconds) the Tor lane may go without ONE successful onion page before each step. These are only
# the centres: every episode draws its own times around them (see KeepAlive._lad_draw), so nothing happens at exact,
# repeatable minutes after anything else.
TOR_PROBE_AT = core.PROBE_AT              # 1. load a test page now, whatever the pacing says
TOR_NEWID_AT = core.NEWID_AT              # 2. still nothing: ask for a new identity, then test again
TOR_RESTART_AT = core.RESTART_AT           # 3. still nothing: restart Tor completely, then test again
TOR_RESET_AT = core.RESET_AT             # 4. still nothing: wipe Tor's saved state and try the next way of connecting
TOR_ALARM_AT = core.ALARM_AT             # 5. still nothing: the alarm (red bar and whine); the restarts go on
TOR_RESTART_AGAIN = core.AGAIN        # while the alarm is on, Tor is restarted again this often
TOR_RETEST_AFTER_NEWID = core.RETEST_NEWID      # seconds to let the new circuits build before the test page
TOR_RETEST_AFTER_RESTART = core.RETEST_RESTART    # seconds before the test page after a restart (it also waits for Tor to be ready)
TICK_SECONDS = 5
PAUSE_SECONDS = 3                 # how long Stop and Pause last
BACKOFF_FIRST, BACKOFF_MAX = core.BACKOFF_FIRST, core.BACKOFF_MAX
SWAP_SETTLE = 150.0               # a Tor the ladder just restarted is left this long before a bridge switch
SWAP_EVERY = 240.0                # while no onion page loads past the alarm time, the bridge type is switched this often (seconds)
ALARM_AFTER = 15                  # seconds down before the alarm goes off (a normal restart takes a few)


backoff = core.backoff


IP_CHECK_EVERY = 600              # while Tor is up: check every 10 minutes that it does not show your real IP
IP_RECHECK = 60                   # once it did: check every minute until it is hidden again


PROBE_LIMIT = 4 * 60.0            # a test page still not back after this long is hung: counted as failed, so the fixes go on
PROOF_FRESH = 10 * 60             # an onion page that loaded this recently proves Tor works now (a check comes sooner than that)


def tor_proof(last_ok: float, ready_since: float, now: float, quiet: bool = False) -> dict:
    """Is a Tor that says "ready" proven to work? {"state", "ts"}: "ok" (an onion page loaded lately), "checking" (Tor
    only just became ready, the first check is on its way), "quiet" (nothing is planned this hour, so nothing is
    checked) or "stale" (no page for PROOF_FRESH seconds). ts is when a page last loaded, 0 for never."""
    if last_ok and now - last_ok < PROOF_FRESH:
        state = "ok"
    elif quiet:
        state = "quiet"
    elif ready_since and now - ready_since < PROOF_FRESH and last_ok < ready_since:
        state = "checking"
    else:
        state = "stale"
    return {"state": state, "ts": last_ok}


class KeepAlive:
    def __init__(self, ctl, clock=time.time):
        self.ctl, self.clock = ctl, clock
        self._tries = 0                    # restarts in a row that did not lead to a healthy run
        self._next_try = 0.0
        self._last_tick = clock()
        self._grace_until = 0.0
        self.wall = time.time              # wall clock for "last onion page" (the runner stamps it with time.time())
        self._expected_since: float | None = None   # since when onion pages have been expected (the lane open, budget left)
        self.rng = random.Random()
        self._draw_u = self.rng.random                                  # tests replace this with a fixed number
        self._lad_draw()
        self._lad_step = 0                 # 0 nothing done yet, 1 test page, 2 new identity, 3 restart, 4 reset + next way of connecting
        self._lad_last_ok = 0.0            # the last_onion_ok this episode started from
        self._lad_restart_at = -1e9
        self._swap_u = 0.5
        self._lad_swap_at = -1e9           # when the bridge type was last changed by the ladder (stop Tor, switch, start)
        self._lad_probe_at: float | None = None     # when the next test page is due
        self._lad_probe: dict | None = None         # {"done", "ok", "at"} of a test page running in a thread
        self._tor_was_up = False                    # Tor was usable at the last tick (so a (re)connect is noticed)
        self._lad_fresh = False                     # this connection has not loaded a page yet: failed checks are acted on at once
        self._lad_lead = 0.0                        # seconds the ladder is ahead of the clock after such a failed check
        self._last_probe_ok: float = 0.0             # when a test page last loaded (a probe, not a real visit)
        self._tor_alarm_since: float | None = None
        self._tor_tries, self._tor_next = 0, 0.0
        self._down_since: float | None = None
        self._why = ""
        self._healthy_since: float | None = None
        self.ip_exposed: dict | None = None         # {"since", "ip"} while Tor traffic leaves from your real address
        self._ip_next, self._ip_busy = 0.0, False
        self._bridge_next = 0.0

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
        """{"reason", "since"} while the noise is down when it should not be (for ALARM_AFTER seconds or more), else None.
        Your real IP showing through Tor comes first: it is the worst thing that can go wrong."""
        if self.ip_exposed:
            ip = self.ip_exposed.get("ip") or "?"
            return {"reason": "Your real IP address is exposed through Tor", "since": self.ip_exposed["since"],
                    "next_try": 0.0, "kind": "ip",
                    "message": f"\u26a0  Your real IP address ({ip}) is showing through Tor: traffic meant for Tor leaves "
                               "from your own address. Checking again every minute; this bar goes away once Tor hides it."}
        now = self.clock()
        if self._down_since is None or now - self._down_since < ALARM_AFTER:
            return self._tor_alarm()
        return {"reason": self._why, "since": self._down_since, "next_try": max(0.0, self._next_try - now)}

    def _tor_alarm(self) -> dict | None:
        """The Tor lane is up but no onion page has loaded for TOR_ALARM_AT seconds (the ladder keeps trying meanwhile)."""
        if self._tor_alarm_since is None:
            return None
        mins = int((self.wall() - self._tor_alarm_since) // 60) + int(self._lad_t["alarm"] // 60)
        return {"reason": f"No Tor page has loaded for {mins} minutes", "since": self._tor_alarm_since, "next_try": 0.0,
                "kind": "tor", "message": f"\u26a0  No Tor page has loaded for {mins} minutes. Restarting Tor by itself and "
                                          "testing again. This bar goes away once a Tor page loads."}

    # ── is your real IP showing through Tor? ─────────────────────────────────
    # Off by default: checking means one clearnet request through a Tor exit (to check.torproject.org) every
    # 10 minutes, for as long as Tor is up. The noise only ever visits .onion sites through Tor, never the open
    # web, so that trade is opt-in only (Settings → "Check the Tor exit", or the "Show Tor exit IP" button for a
    # single check). With it off, this watch never runs and the IP-exposed alarm never fires.
    def _ip_watch(self, now: float) -> None:
        app = getattr(self.ctl, "app", None)
        if not isinstance(app, dict) or not app.get("tor_exit_check"):
            return
        tm = getattr(self.ctl, "tor", None)
        if tm is None or getattr(tm, "ready", False) is not True or self._ip_busy or now < self._ip_next:
            return
        self._ip_busy = True
        self._ip_next = now + about(IP_RECHECK if self.ip_exposed else IP_CHECK_EVERY)
        threading.Thread(target=self._ip_check, args=(tm,), daemon=True, name="ip-watch").start()

    def _ip_check(self, tm, lookup=None) -> None:
        """Your address seen directly, then through Tor. The same address both ways means it is exposed."""
        try:
            if lookup is None:
                from .ipintel import public_ip as lookup
            real = lookup()
            from .transports import tor_request_kwargs
            via = lookup(timeout=60, proxies=tor_request_kwargs(tm.socks_addr)["proxies"])
            if real.get("ip") and via.get("ip") == real["ip"]:
                if not self.ip_exposed:
                    self.ip_exposed = {"since": self.wall(), "ip": real["ip"]}
                    self.ctl.log.warn("tor", f"Your real IP address ({real['ip']}) showed through Tor. The alarm is on.")
            elif via.get("ip") and real.get("ip"):
                if self.ip_exposed:
                    self.ctl.log.info("tor", "Tor hides your real IP address again.")
                self.ip_exposed = None
        except Exception as exc:
            self.ctl.log.warn("tor", f"Could not check whether Tor hides your IP: {exc!r}"[:200])
        finally:
            self._ip_busy = False

    def _bridge_watch(self, now: float) -> None:
        """Once an hour: saved bridges that are all dead, or that came from the bridge service over a week ago, are
        replaced with fresh, tested ones (Controller.refresh_bridges_if_stale; it does nothing when they are fine)."""
        fn = getattr(self.ctl, "refresh_bridges_if_stale", None)
        if fn is None or now < self._bridge_next:
            return
        self._bridge_next = now + about(3600)
        threading.Thread(target=lambda: self._quiet(fn), daemon=True, name="tor-bridges").start()

    def _quiet(self, fn) -> None:
        try:
            fn()
        except Exception as exc:
            self.ctl.log.warn("tor", f"Could not check the saved bridges: {exc}")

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
                or not any(ln.name == "tor" for p in runners(r) for ln in p.lanes):
            return None
        if getattr(tm, "state", "") not in ("stopped", "error"):
            self._tor_tries = 0
            return None
        if now < self._tor_next:
            return None
        self._tor_tries += 1
        self._tor_next = now + core.tor_start_wait(self._tor_tries)
        ctl.log.warn("tor", f"Tor is not running ({getattr(tm, 'error', None) or tm.state}). Starting it again.")
        try:
            tm.start()
        except Exception as exc:
            ctl.log.warn("tor", f"Could not start Tor: {exc}")
        return "tor"

    def _tor_check(self, r, now: float) -> str | None:
        """The Tor ladder: Tor is up, no onion page loads. From the noise's last onion page: ~5 min an automatic check;
        ~8 a new identity; ~11 a restart; ~13 delete Tor's state, next way; ~15 the alarm; then round again (times drawn
        per episode). Any onion page that loads through Tor ends the episode, the noise's own or a check's (the check
        proves Tor is usable, and a usable Tor is never restarted). A Tor restart is a wait, not an end. Never stops
        the noise."""
        wall = self.wall()
        group = runners(r)
        # Look at an active person's lane first. A quiet primary does not turn off the shared client's watchdog.
        lanes = [(p, ln) for p in group for ln in p.lanes if ln.name == "tor"]
        r, lane = next(((p, ln) for p, ln in lanes if getattr(p, "hour_target", 0) and not p.paused),
                       lanes[0] if lanes else (r, None))
        tm = getattr(self.ctl, "tor", None)
        if lane is None or "onion" not in lane.engines or tm is None or getattr(self.ctl, "tor_user_stopped", False):
            self._expected_since = None                   # onion noise is off (or you stopped Tor): no episode
            self._tor_was_up = False
            self._lad_reset(loaded=False)
            return None
        unplanned = (getattr(r, "rate", None) is not None and getattr(r, "hour", 0) is None
                     and not getattr(r, "hour_target", 0))          # a fresh run, its first hour not planned yet
        if getattr(tm, "state", "ready") != "ready":
            self._tor_was_up = False                      # when it is back, that is a new connection: checked soon
        if getattr(tm, "state", "ready") in ("stopped", "error") or not lane.open or unplanned:
            # Tor is (re)starting — very often the ladder's own fix — or a fresh run has not planned its hour yet.
            # That is a wait, not the end of the episode: the ladder keeps its place and an alarm stays on. Ending
            # the episode here made every restart start the ladder over, so it never got past the restart step,
            # never tried the next way of connecting, and a restart switched the alarm off with nothing loaded.
            return None
        if not getattr(r, "hour_target", 0):
            # A quiet hour (nothing at all is planned): no checks either, they would be the only traffic. An onion
            # allowance that is used up is different: Tor is still in use, so it is still checked. It used to end the
            # episode here, and a Tor that died after the hour's last visit went unnoticed until the next hour.
            self._expected_since = None
            self._tor_was_up = False                      # after it, one early check as for a new connection
            self._lad_reset(loaded=False)
            return None
        up = getattr(tm, "state", "ready") == "ready"
        just_back = up and not self._tor_was_up         # Tor has just become usable (a (re)connect, however it came about)
        self._tor_was_up = up
        if self._expected_since is None:
            self._expected_since = wall
        # Tor is usable when an onion page loaded through it: one the noise visited, or the ladder's own test page. A
        # test page that loads proves Tor works, so it ends the episode too: before this, a working Tor (test page
        # loaded, onion visits just not due yet) was still given a new identity, restarted, wiped and switched to other
        # bridges every 10-15 minutes, and the alarm went off over a Tor that was fine.
        ok_at = self._last_ok(group)
        if ok_at > self._lad_last_ok:                     # a page loaded since: all clear
            self._lad_last_ok = ok_at
            self._lad_reset(loaded=True)
        since = float(getattr(r, "tor_since", None) or getattr(r, "started_at", 0.0) or 0.0)   # kept across restarts
        idle = wall - max(ok_at, since, self._expected_since)
        did = None
        # (Only a loaded page counts here, not how lately the noise started: that used to skip this check whenever Tor
        # connected within a minute of the app opening, and the pill said "checking" for minutes with no check coming.)
        if just_back and wall - ok_at > 60 and self._lad_probe is None and self._lad_probe_at is None:
            # Tor just (re)connected and no onion page has loaded in the last minute: check one onion page soon,
            # instead of waiting up to 5 minutes for the ladder's first step. Soon, not at once: a fetch seconds
            # after every Tor connect would be a timing pattern of its own, so the wait is drawn (10-40 s). The
            # check proves Tor works, and that ends the episode.
            wait = 10.0 + 30.0 * self._draw_u()
            self._lad_fresh = True
            self._lad_probe_at = now + wait
            self.ctl.log.info("tor", f"Tor connected: an automatic check with one onion page follows in about "
                                     f"{wait:.0f} s (listed in Requests).")
            did = "tor"
        probe = self._lad_probe
        if probe is not None and not probe["done"] and wall - probe["at"] > PROBE_LIMIT:
            # A hung check used to block every later step for as long as it hung. Its thread is left to finish alone.
            probe = self._lad_probe = {"done": True, "ok": False, "at": probe["at"]}
            self.ctl.log.warn("tor", "The automatic Tor check hung and got no answer: counting it as failed and carrying on.")
        if probe is not None and probe["done"]:
            self._lad_probe = None
            if probe["ok"]:                               # the test page loaded: Tor itself works
                # The noise's own counters (last_onion_ok, its failure streak) are left alone: the check is not a
                # visit. But Tor is usable, so the ladder starts over and no Tor alarm is shown: restarting or
                # rewiring a Tor that works only breaks it. If the noise's own onion visits are what fail, its Tor
                # lane is given a fresh start instead.
                self.tor_usable("the automatic check")
                r = getattr(self.ctl, "runner", None)
                streak = int(getattr(r, "onion_streak", 0) or 0) if r is not None else 0
                if streak:                                # Tor works, the lane's visits fail: the lane is what's stuck
                    self.ctl.log.warn("tor", f"Tor works (the automatic check loaded), but the noise's last {streak} "
                                             "onion visit(s) failed: giving its Tor lane a fresh start.")
                    try:
                        self.ctl._reset_tor_lanes()
                    except Exception as exc:
                        self.ctl.log.warn("tor", f"Could not give the Tor lane a fresh start: {exc}")
                else:
                    self.ctl.log.info("tor", "Tor works: the automatic check loaded an onion page.")
                return "tor"
            if self._lad_fresh and getattr(tm, "state", "ready") == "ready" and self._lad_step < 4:
                # Tor says connected, but nothing has loaded since it connected and the check (two reliable sites) got
                # nothing either. A person would not wait here: take the next step now (new identity, restart, then
                # the next way of connecting), each followed by its own check.
                self._lad_step = max(self._lad_step, 1)
                nxt = ("newid", "restart", "reset")[self._lad_step - 1]
                self._lad_lead = max(self._lad_lead, self._lad_t[nxt] - idle)
                self.ctl.log.warn("tor", "Tor says it is connected, but the automatic check loaded nothing: trying the "
                                         "next fix now.")
            if self._lad_step >= 3 and self._lad_probe_at is None:
                # The post-restart test page failed: before this fix nothing was scheduled next, so the ladder
                # sat idle until the 10-minute restart loop came round again. Try the test page again in a
                # minute instead — a failed probe must schedule the next probe, not a long silence.
                self._lad_probe_at = now + self._lad_t["retest_failed"]
                self.ctl.log.info("tor", "The automatic Tor check still did not load: trying again in about a minute.")
        busy = self._lad_probe is not None
        if (not busy and idle >= self._lad_t["alarm"] - 30 and getattr(tm, "state", "") == "ready"
                and wall - self._lad_swap_at >= SWAP_EVERY * core.scale(self._swap_u)
                and wall - self._lad_restart_at >= SWAP_SETTLE):
            # (never on top of a restart or reset the ladder just made: that Tor gets its test page first)
            # From just before the alarm until a page loads: do what a person does by hand (stop Tor, change the type
            # of bridges while it is down, start it). Repeated every few minutes, each time a different type, not once.
            self._lad_swap_at = wall
            self._swap_u = self._draw_u()
            try:
                if self.ctl.tor_change_bridge_type():
                    self._lad_restart_at = wall
                    self._lad_probe_at = now + self._lad_t["retest_restart"] + 60.0
                    did = "tor"
            except Exception as exc:
                self.ctl.log.warn("tor", f"Could not switch the type of bridges: {exc}")
        if core.alarm_on(idle, self._lad_t):
            if self._tor_alarm_since is None:
                self._tor_alarm_since = wall - (idle - self._lad_t["alarm"])
                self.ctl.log.warn("tor", f"No Tor page has loaded for {int(idle // 60)} minutes: alarm.")
        since = wall - self._lad_restart_at
        if self._lad_probe_at is not None and now >= self._lad_probe_at and not busy:
            action = "probe-due"                        # a scheduled test page goes first; the ladder waits a tick
        else:
            action, self._lad_step = core.ladder_decide(self._lad_step, idle + self._lad_lead, self._lad_t, busy,
                                                        self._lad_probe_at is not None, since)
        if action == "probe-due":
            self._lad_probe_at = None
            self._start_probe()
            did = "tor"
        elif action == "reset":
            self.ctl.log.warn("tor", f"No Tor page for {int(idle // 60)} minutes and a restart did not help: "
                                     "deleting Tor's saved state and trying the next way of connecting.")
            self._tor_fix(3)
            self._lad_swap_at = wall                       # the bridge switch waits its turn after this fix
            self._lad_probe_at = now + self._lad_t["retest_restart"]
            did = "tor"
        elif action == "restart":
            self._lad_restart_at = wall
            self.ctl.log.warn("tor", f"No Tor page for {int(idle // 60)} minutes and a new identity did not help: restarting Tor.")
            self._tor_fix(2)
            self._lad_probe_at = now + self._lad_t["retest_restart"]
            did = "tor"
        elif action == "newid":
            self.ctl.log.warn("tor", f"No Tor page for {int(idle // 60)} minutes: asking for a new identity.")
            self._tor_fix(1)
            self._lad_probe_at = now + self._lad_t["retest_newid"]
            did = "tor"
        elif action == "probe":
            self.ctl.log.warn("tor", f"No Tor page for {int(idle // 60)} minutes: loading a test page now.")
            self._start_probe()
            did = "tor"
        return did

    def _last_ok(self, group) -> float:
        return max(self._last_probe_ok, *(float(getattr(p, "last_onion_ok", 0) or 0) for p in group))

    def proof(self) -> dict | None:
        """Whether Tor is proven to work right now, for the status pill (see tor_proof). None while no onion noise runs."""
        r = getattr(self.ctl, "runner", None)
        if r is None or not getattr(self.ctl, "running", False):
            return None
        group = [p for p in runners(r) if any(ln.name == "tor" and "onion" in ln.engines for ln in p.lanes)]
        if not group:
            return None
        quiet = all(getattr(p, "hour", 0) is not None and not getattr(p, "hour_target", 0) for p in group)
        return tor_proof(self._last_ok(group), float(self._expected_since or getattr(r, "started_at", 0.0) or 0.0),
                         self.wall(), quiet=quiet)

    def tor_usable(self, why: str = "a Tor check") -> None:
        """A page loaded through Tor outside the noise (the automatic check, Test Tor, the exit check): Tor is usable.
        The Tor episode and its alarm end at once, not at the next tick, and whatever the noise's own lane is doing."""
        wall = self.wall()
        self._last_probe_ok = max(self._last_probe_ok, wall)
        self._lad_last_ok = max(self._lad_last_ok, wall)
        if self._tor_alarm_since is not None:
            self.ctl.log.info("tor", f"Tor works ({why} loaded).")
        if self._lad_step or self._tor_alarm_since is not None or self._lad_probe_at is not None:
            self._lad_reset(loaded=True)

    def _lad_reset(self, loaded: bool = False) -> None:
        """End a ladder episode. loaded: a real onion page loaded — only then does the alarm go off, and the
        log says so. When onion pages are simply no longer expected (loaded=False), the alarm is cleared
        silently: nothing loaded, so claiming a page loaded would be a lie."""
        if self._lad_step or self._tor_alarm_since is not None:
            self._lad_draw()                               # the next episode gets its own times
        self._lad_step, self._lad_probe_at = 0, None
        self._lad_fresh, self._lad_lead = False, 0.0
        self._lad_swap_at = -1e9
        if loaded and self._tor_alarm_since is not None:
            self.ctl.log.info("tor", "An onion page has loaded through Tor: the Tor alarm is off.")
        self._tor_alarm_since = None

    def _tor_fix(self, level: int) -> None:
        try:
            self.ctl._tor_trouble(level)
        except Exception as exc:
            self.ctl.log.warn("tor", f"Could not fix Tor: {exc}")

    def _start_probe(self) -> None:
        """Load a test onion page in a thread (it can take a minute) and note the result for the next tick."""
        res = {"done": False, "ok": False, "at": self.wall()}
        self._lad_probe = res

        def go():
            try:
                res["ok"] = bool(self.ctl.tor_probe())
            except Exception as exc:
                self.ctl.log.warn("tor", f"The automatic Tor check failed: {exc}")
            finally:
                res["done"] = True
        import threading
        threading.Thread(target=go, daemon=True, name="tor-probe").start()

    def _lad_draw(self) -> None:
        """Draw this episode's own times for each ladder step (the rules are in core_logic.draw_ladder_times)."""
        self._lad_t = core.draw_ladder_times([self._draw_u() for _ in range(core.LAD_DRAWS)])

    # ── the check ─────────────────────────────────────────────────────────────
    def tick(self) -> str | None:
        """One check. Returns what it did ("restarted", "resumed", "woke", "unstuck", "tor") or None."""
        ctl, now = self.ctl, self.clock()
        gap, self._last_tick = now - self._last_tick, now
        self._ip_watch(now)
        self._bridge_watch(now)
        if gap > 120:                                   # the computer was asleep: give the loop time to catch up
            self._grace_until = now + 120
            self._expected_since = None                 # the Tor clock starts afresh too: Tor was asleep, not broken
            self._tor_was_up = False                    # ...and it is checked soon, as after a new connection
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
        if getattr(r, "members", None) and r._data_capped():  # a child may have crossed the household cap
            self._up(now)
            return None
        did = self._tor_down(now) or self._tor_check(r, now)
        if did:
            self._up(now)
            return did
        if now < self._grace_until:
            self._up(now)
            return None
        wall = self.wall()
        why = None
        for person in runners(r):
            if wall - person.last_beat > STALL_SECONDS:
                why = f"The noise looks stuck (nothing moved for {STALL_SECONDS // 60} minutes)."
                break
            if not person.paused and getattr(person, "hour_target", 0) >= 1:
                silent = wall - self._last_sent(person)
                if silent > SILENT_ANYWAY_SECONDS or (silent > SILENT_SECONDS and self._plan_left(person)):
                    why = f"Nothing has been sent for {int(silent // 60)} minutes although some is due."
                    break
        if why is None:
            self._up(now)
            return None
        self._down(now, why)
        did = self._try(now, ctl.restart_for_keepalive, "unstuck")
        if did:
            ctl.log.warn("app", f"{why} Restarted it.")
        return did

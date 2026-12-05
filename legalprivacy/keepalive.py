"""The noise never stops while the app is open. A watchdog checks every few seconds and brings it back:

  * it STOPPED (the runner crashed, a restart half-failed, Start at launch failed): it is started again, for ever, with a
    growing wait between tries (5 seconds, then 10, 20 ... up to 5 minutes) so a crash that repeats does not spin;
  * you pressed STOP or PAUSE: that lasts 3 seconds, then it carries on by itself. Only quitting the app ends the noise;
  * it PAUSED ITSELF for any reason except your own daily data limit (that one ends by itself at midnight): it is woken;
  * it is STUCK (the main loop has not moved for twenty minutes) or SILENT (nothing sent for half an hour while some is
    due this hour, or for an hour and a half at all): it is stopped and started;
  * TOR went down (crashed, or failed to start) while onion noise is on: Tor is started again, again with a growing wait.
  * TOR is up but no onion page has loaded: after 5 minutes a test page is loaded at once, after 8 a new identity, after 11 Tor is
    restarted, after 13 its saved state is deleted and the next way of connecting is tried, and at 15 minutes the alarm goes off (the restarts go on every 10 minutes until a page loads);

While the noise is down when it should not be, `alarm()` says why; both windows then flash red and whine until it is back.
After the computer wakes from sleep the stuck and silent checks wait two minutes first, so a lid that was closed overnight
is not mistaken for a hang.
"""
from __future__ import annotations

import random
import threading
import time

STALL_SECONDS = 20 * 60
SILENT_SECONDS = 30 * 60          # nothing sent although some of this hour's plan is still to do
SILENT_ANYWAY_SECONDS = 90 * 60   # nothing sent at all: every hour gets a new plan, so this is never right
# The Tor ladder: how long (seconds) the Tor lane may go without ONE successful onion page before each step. These are only
# the centres: every episode draws its own times around them (see KeepAlive._lad_draw), so nothing happens at exact,
# repeatable minutes after anything else.
TOR_PROBE_AT = 5 * 60             # 1. load a test page now, whatever the pacing says
TOR_NEWID_AT = 8 * 60             # 2. still nothing: ask for a new identity, then test again
TOR_RESTART_AT = 11 * 60          # 3. still nothing: restart Tor completely, then test again
TOR_RESET_AT = 13 * 60            # 4. still nothing: wipe Tor's saved state and try the next way of connecting
TOR_ALARM_AT = 15 * 60            # 5. still nothing: the alarm (red bar and whine); the restarts go on
TOR_RESTART_AGAIN = 10 * 60       # while the alarm is on, Tor is restarted again this often
TOR_RETEST_AFTER_NEWID = 20.0     # seconds to let the new circuits build before the test page
TOR_RETEST_AFTER_RESTART = 30.0   # seconds before the test page after a restart (it also waits for Tor to be ready)
TICK_SECONDS = 5
PAUSE_SECONDS = 3                 # how long Stop and Pause last
BACKOFF_FIRST, BACKOFF_MAX = 5.0, 300.0
ALARM_AFTER = 15                  # seconds down before the alarm goes off (a normal restart takes a few)


def backoff(tries: int) -> float:
    """Seconds to wait before try number `tries` + 1: 0 for the first, then 5, 10, 20 ... at most 300."""
    return 0.0 if tries <= 0 else min(BACKOFF_MAX, BACKOFF_FIRST * 2 ** (tries - 1))


IP_CHECK_EVERY = 600              # while Tor is up: check every 10 minutes that it does not show your real IP
IP_RECHECK = 60                   # once it did: check every minute until it is hidden again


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
        self._jit = lambda base: base * self.rng.uniform(0.6, 1.5)     # tests replace this with an exact one
        self._lad_draw()
        self._lad_step = 0                 # 0 nothing done yet, 1 test page, 2 new identity, 3 restart, 4 reset + next way of connecting
        self._lad_last_ok = 0.0            # the last_onion_ok this episode started from
        self._lad_restart_at = -1e9
        self._lad_probe_at: float | None = None     # when the next test page is due
        self._lad_probe: dict | None = None         # {"done", "ok"} of a test page running in a thread
        self._last_probe_ok: float = 0.0             # when a test page last loaded (a probe, not a real visit)
        self._tor_alarm_since: float | None = None
        self._tor_tries, self._tor_next = 0, 0.0
        self._down_since: float | None = None
        self._why = ""
        self._healthy_since: float | None = None
        self.ip_exposed: dict | None = None         # {"since", "ip"} while Tor traffic leaves from your real address
        self._ip_next, self._ip_busy = 0.0, False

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
        self._ip_next = now + (IP_RECHECK if self.ip_exposed else IP_CHECK_EVERY)
        threading.Thread(target=self._ip_check, args=(tm,), daemon=True, name="ip-watch").start()

    def _ip_check(self, tm, lookup=None) -> None:
        """Your address seen directly, then through Tor. The same address both ways means it is exposed."""
        try:
            if lookup is None:
                from .ipintel import public_ip as lookup
            real = lookup()
            px = f"socks5h://ipwatch:{int(self.wall())}@{tm.socks_addr}"
            via = lookup(timeout=60, proxies={"http": px, "https": px})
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
        """The Tor ladder. Tor says it is connected but no onion page loads. Measured from the last page that loaded:
        after 5 minutes load one test page at once (ignoring the pacing); after 8 ask for a new identity and test again;
        after 11 restart Tor completely and test again; at 15 raise the alarm, and keep restarting every 10 minutes.
        Any page that loads (a normal visit or a test) ends the episode. Never stops the noise."""
        wall = self.wall()
        lane = next((ln for ln in r.lanes if ln.name == "tor"), None)
        expected = lane is not None and lane.open and "onion" in lane.engines and not lane.budgets["onion"].exhausted \
            and bool(getattr(r, "hour_target", 0))
        tm = getattr(self.ctl, "tor", None)
        if not expected or tm is None or getattr(tm, "state", "ready") in ("stopped", "error"):
            self._expected_since = None                   # nothing is expected now (or Tor is down: _tor_down handles that)
            self._lad_reset(loaded=False)
            return None
        just_back = self._expected_since is None        # Tor has just become usable (a (re)connect)
        if just_back:
            self._expected_since = wall
        ok_at = float(getattr(r, "last_onion_ok", 0.0) or 0.0)
        if ok_at > self._lad_last_ok:                     # a real page loaded since: all clear
            self._lad_last_ok = ok_at
            self._lad_reset(loaded=True)
        idle = wall - max(ok_at, float(getattr(r, "started_at", 0.0) or 0.0), self._expected_since)
        did = None
        if just_back and wall - ok_at > 60 and self._lad_probe is None and self._lad_probe_at is None:
            # Tor just (re)connected and no onion page has loaded in the last minute: try one Tor address
            # right now, instead of waiting up to 5 minutes for the ladder's first step. If it loads, the
            # alarm clears at once; if it doesn't, the ladder takes over from step 1.
            self.ctl.log.info("tor", "Tor connected: loading a test page right away to check it works.")
            self._start_probe()
            did = "tor"
        probe = self._lad_probe
        if probe is not None and probe["done"]:
            self._lad_probe = None
            if probe["ok"]:                               # the test page loaded: Tor itself works
                # A probe is not a visit: it must not stamp last_onion_ok, reset the streak, or clear the
                # alarm — it only proves Tor can reach its own test page. Until a real onion visit loads,
                # the ladder keeps its place and the alarm stays, so a Tor lane that visits nothing is
                # never reported as healthy by its own test page.
                self._last_probe_ok = wall
                self.ctl.log.info("tor", "The Tor test page loaded: Tor itself is working, but no onion "
                                  "visit has loaded yet — the alarm stays until a real onion page loads.")
                return "tor"
            if self._lad_step >= 3 and self._lad_probe_at is None:
                # The post-restart test page failed: before this fix nothing was scheduled next, so the ladder
                # sat idle until the 10-minute restart loop came round again. Try the test page again in a
                # minute instead — a failed probe must schedule the next probe, not a long silence.
                self._lad_probe_at = now + 60
                self.ctl.log.info("tor", "The Tor test page still did not load: trying it again in a minute.")
        busy = self._lad_probe is not None
        if idle >= self._lad_t["alarm"]:
            if self._tor_alarm_since is None:
                self._tor_alarm_since = wall - (idle - self._lad_t["alarm"])
                self.ctl.log.warn("tor", f"No Tor page has loaded for {int(idle // 60)} minutes: alarm.")
            if self._lad_step >= 4 and wall - self._lad_restart_at >= self._lad_t["again"] and not busy:
                self._lad_step = 2                       # go round again: restart Tor, then reset on the next way
        if self._lad_probe_at is not None and now >= self._lad_probe_at and not busy:
            self._lad_probe_at = None
            self._start_probe()
            did = "tor"
        elif idle >= self._lad_t["reset"] and self._lad_step == 3 and not busy \
                and wall - self._lad_restart_at >= self._lad_t["reset_gap"]:
            self._lad_step = 4
            self.ctl.log.warn("tor", f"No Tor page for {int(idle // 60)} minutes and a restart did not help: "
                                     "deleting Tor's saved state and trying the next way of connecting.")
            self._tor_fix(3)
            self._lad_probe_at = now + self._lad_t["retest_restart"]
            did = "tor"
        elif idle >= self._lad_t["restart"] and self._lad_step < 3 and not busy and self._lad_probe_at is None:
            self._lad_step, self._lad_restart_at = 3, wall
            self.ctl.log.warn("tor", f"No Tor page for {int(idle // 60)} minutes and a new identity did not help: restarting Tor.")
            self._tor_fix(2)
            self._lad_probe_at = now + self._lad_t["retest_restart"]
            did = "tor"
        elif idle >= self._lad_t["newid"] and self._lad_step < 2 and not busy and self._lad_probe_at is None:
            self._lad_step = 2
            self.ctl.log.warn("tor", f"No Tor page for {int(idle // 60)} minutes: asking for a new identity.")
            self._tor_fix(1)
            self._lad_probe_at = now + self._lad_t["retest_newid"]
            did = "tor"
        elif idle >= self._lad_t["probe"] and self._lad_step < 1 and not busy and self._lad_probe_at is None:
            self._lad_step = 1
            self.ctl.log.warn("tor", f"No Tor page for {int(idle // 60)} minutes: loading a test page now.")
            self._start_probe()
            did = "tor"
        return did

    def _lad_reset(self, loaded: bool = False) -> None:
        """End a ladder episode. loaded: a real onion page loaded — only then does the alarm go off, and the
        log says so. When onion pages are simply no longer expected (loaded=False), the alarm is cleared
        silently: nothing loaded, so claiming a page loaded would be a lie."""
        if self._lad_step or self._tor_alarm_since is not None:
            self._lad_draw()                               # the next episode gets its own times
        self._lad_step, self._lad_probe_at = 0, None
        if loaded and self._tor_alarm_since is not None:
            self.ctl.log.info("tor", "A Tor page has loaded: the Tor alarm is off.")
        self._tor_alarm_since = None

    def _tor_fix(self, level: int) -> None:
        try:
            self.ctl._tor_trouble(level)
        except Exception as exc:
            self.ctl.log.warn("tor", f"Could not fix Tor: {exc}")

    def _start_probe(self) -> None:
        """Load a test onion page in a thread (it can take a minute) and note the result for the next tick."""
        res = {"done": False, "ok": False}
        self._lad_probe = res

        def go():
            try:
                res["ok"] = bool(self.ctl.tor_probe())
            except Exception as exc:
                self.ctl.log.warn("tor", f"The Tor test page failed: {exc}")
            finally:
                res["done"] = True
        import threading
        threading.Thread(target=go, daemon=True, name="tor-probe").start()

    def _lad_draw(self) -> None:
        """Draw this episode's own times for each ladder step, in the same order but never at fixed minutes."""
        gap = 45.0
        t = sorted(self._jit(b) for b in (TOR_PROBE_AT, TOR_NEWID_AT, TOR_RESTART_AT, TOR_RESET_AT, TOR_ALARM_AT))
        for i in range(1, len(t)):
            t[i] = max(t[i], t[i - 1] + gap)
        self._lad_t = dict(zip(("probe", "newid", "restart", "reset", "alarm"), t))
        self._lad_t["again"] = self._jit(TOR_RESTART_AGAIN)
        self._lad_t["retest_newid"] = self._jit(TOR_RETEST_AFTER_NEWID)
        self._lad_t["retest_restart"] = self._jit(TOR_RETEST_AFTER_RESTART)
        self._lad_t["reset_gap"] = self._jit(120.0)

    # ── the check ─────────────────────────────────────────────────────────────
    def tick(self) -> str | None:
        """One check. Returns what it did ("restarted", "resumed", "woke", "unstuck", "tor") or None."""
        ctl, now = self.ctl, self.clock()
        gap, self._last_tick = now - self._last_tick, now
        self._ip_watch(now)
        if gap > 120:                                   # the computer was asleep: give the loop time to catch up
            self._grace_until = now + 120
            self._expected_since = None                 # the Tor clock starts afresh too: Tor was asleep, not broken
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
        wall = self.wall()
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

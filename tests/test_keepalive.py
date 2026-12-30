"""The noise must keep going: failures never pause it, a stuck or stopped run is woken, and a pause you asked for is left alone."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from test_extras import _runner  # noqa: E402

from legalprivacy.keepalive import KeepAlive  # noqa: E402
from legalprivacy.transports import HitResult  # noqa: E402


def test_failures_never_pause_or_stop_the_run():
    r = _runner({}, probe=lambda *a: HitResult(None, error="connection refused"))
    r.plan_hour(12)
    for _ in range(80):                       # far more than the old limit of 30 failures a day
        r.run_once(wait=False)                # must never raise
    assert r.day_failures + r.day_onion_failures >= 30 and not r.paused


def test_a_long_run_of_failed_onions_asks_tor_for_help_but_not_more_than_every_ten_minutes():
    r = _runner({})
    calls = []
    r.on_tor_trouble = calls.append
    now = [1000.0]
    r.clock = lambda: now[0]
    for _ in range(8):
        r._onion_trouble()
    assert calls == [1]                       # first: fresh circuits
    for _ in range(8):
        r._onion_trouble()
    assert calls == [1]                       # too soon after the last fix
    now[0] += 700
    for _ in range(8):
        r._onion_trouble()
    assert calls == [1, 2]                    # still failing: restart Tor


class _Log:
    def __init__(self):
        self.lines = []

    def warn(self, _a, m):
        self.lines.append(m)

    info = warn


class _Ctl:
    def __init__(self, runner):
        self.runner, self.log, self.wanted_running, self.resume_at = runner, _Log(), True, 0.0
        self._alive, self.started, self.restarted, self.fail_start = True, 0, 0, None
        self.tor = None

    @property
    def running(self):
        return self._alive

    def start(self, reason=""):
        self.started += 1
        if self.fail_start:
            raise RuntimeError(self.fail_start)
        self._alive = True

    def restart_for_keepalive(self):
        self.restarted += 1


def test_it_wakes_a_run_that_paused_itself_and_ends_your_pause_after_three_seconds():
    r = _runner({})
    now = [1000.0]
    ctl = _Ctl(r)
    ka = KeepAlive(ctl, clock=lambda: now[0])
    r.paused = "failures"
    assert ka.tick() == "woke" and r.paused is False
    r.paused, ctl.resume_at = True, now[0] + 3     # the person pressed Pause
    assert ka.tick() is None and r.paused is True
    now[0] += 4
    assert ka.tick() == "resumed" and r.paused is False


def test_your_own_daily_data_limit_is_respected():
    r = _runner({"daily_data_mb": 0.002})
    r.bytes_today = 10_000_000
    r.paused = "failures"
    ka = KeepAlive(_Ctl(r))
    assert ka.tick() is None and r.paused == "failures" and ka.alarm() is None


def test_a_crashing_run_is_started_again_for_ever_waiting_longer_each_time():
    r = _runner({})
    ctl = _Ctl(r)
    now = [0.0]
    ka = KeepAlive(ctl, clock=lambda: now[0])
    starts = []
    for step in range(2 * 3600):                 # two hours, one tick a second, crashing after every start
        ctl._alive = False
        before = ctl.started
        ka.tick()
        if ctl.started > before:
            starts.append(now[0])
        now[0] += 1
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert len(starts) > 20                       # never gives up (the old watchdog stopped after six an hour)
    assert gaps[:4] == [5, 10, 20, 40] and max(gaps) == 300


def test_a_start_that_fails_is_tried_again_and_only_quitting_ends_it():
    r = _runner({})
    ctl = _Ctl(r)
    now = [0.0]
    ka = KeepAlive(ctl, clock=lambda: now[0])
    ctl._alive, ctl.fail_start = False, "Tor is still starting"
    assert ka.tick() is None and ctl.started == 1 and ctl.wanted_running
    assert any("Trying again in 5 seconds" in m for m in ctl.log.lines)
    now[0] += 20
    alarm = ka.alarm()
    assert alarm and "not running" in alarm["reason"]       # the red bar and the whine
    ctl.fail_start = None
    assert ka.tick() == "restarted" and ctl.running
    now[0] += 5
    assert ka.tick() is None and ka.alarm() is None         # back: the alarm stops
    ctl.wanted_running, ctl._alive = False, False           # the app is quitting
    assert ka.tick() is None and ctl.started == 2


def test_your_stop_lasts_three_seconds():
    r = _runner({})
    ctl = _Ctl(r)
    now = [0.0]
    ka = KeepAlive(ctl, clock=lambda: now[0])
    ctl._alive, ctl.resume_at = False, 3.0
    assert ka.tick() is None and ctl.started == 0 and ka.alarm() is None
    now[0] = 3.5
    assert ka.tick() == "restarted" and ctl.started == 1 and ctl.resume_at == 0.0


def test_a_stuck_loop_is_restarted_but_not_right_after_the_computer_wakes():
    r = _runner({})
    ctl = _Ctl(r)
    now = [5000.0]
    ka = KeepAlive(ctl, clock=lambda: now[0])
    r.last_beat = time.time() - 3600          # nothing has moved for an hour
    assert ka.tick() == "unstuck" and ctl.restarted == 1
    now[0] += 7200                            # the computer was asleep for two hours
    assert ka.tick() is None                  # a grace period before judging it
    now[0] += 100
    assert ka.tick() is None                  # still inside the grace period
    now[0] += 100
    assert ka.tick() == "unstuck"


def test_a_run_that_has_gone_quiet_while_some_is_due_is_restarted():
    r = _runner({})
    r.plan_hour(12)
    r.started_at = time.time() - 3 * 3600
    for ln in r.lanes:
        ln.last_hit_ts = time.time() - 45 * 60       # nothing sent for 45 minutes, plenty of this hour's plan left
    r.last_beat = time.time()
    ctl = _Ctl(r)
    ka = KeepAlive(ctl)
    assert ka.tick() == "unstuck" and any("Nothing has been sent for 45 minutes" in m for m in ctl.log.lines)
    for ln in r.lanes:
        ln.last_hit_ts = time.time()
    ka2 = KeepAlive(ctl)
    assert ka2.tick() is None


def test_the_old_keep_it_running_switch_no_longer_turns_it_off():
    r = _runner({"keep_alive": False})
    ctl = _Ctl(r)
    ctl._alive = False
    assert KeepAlive(ctl).tick() == "restarted"


def test_tor_that_went_down_is_started_again():
    r = _runner({})
    r.lanes = list(r.lanes) + [_TorLane()]
    r.last_beat = time.time()
    ctl = _Ctl(r)

    class _Tm:
        state, error, starts = "error", "Tor exited", 0

        def start(self):
            self.starts += 1
    ctl.tor = _Tm()
    now = [0.0]
    ka = KeepAlive(ctl, clock=lambda: now[0])
    assert ka.tick() == "tor" and ctl.tor.starts == 1
    now[0] += 10
    ka.tick()
    assert ctl.tor.starts == 1                    # waits at least a minute between tries
    now[0] += 60
    assert ka.tick() == "tor" and ctl.tor.starts == 2


class _Budget:
    exhausted = False


class _TorLane:
    name, open, engines = "tor", True, ["onion", "files"]
    budgets = {"onion": _Budget()}


def _ladder_setup(probe_ok=False):
    from legalprivacy import keepalive as K
    r = _runner({})
    r.lanes = list(r.lanes) + [_TorLane()]
    r.hour_target = 5.0
    wall = [1_000_000.0]
    r.started_at = r.tor_since = r.last_onion_ok = wall[0]
    r.last_beat = wall[0]
    ctl = _Ctl(r)
    ctl.tor = type("T", (), {"state": "ready"})()
    steps, probes = [], []
    ctl._tor_trouble = steps.append

    def probe():
        probes.append(wall[0])
        return probe_ok
    ctl.tor_probe = probe
    ctl.log = _Log() if "_Log" in globals() else ctl.log
    now = [10_000.0]
    ka = K.KeepAlive(ctl, clock=lambda: now[0])
    ka.wall = lambda: wall[0]
    ka._draw_u = lambda: 4 / 9                                      # the centre of every range: exact times, so the order can be checked
    ka._lad_draw()

    ka.tick()                                                       # the watchdog is already ticking before the quiet starts

    def advance(sec):
        while sec > 60:                                             # ticks come every few seconds, never a gap that looks like sleep
            wall[0] += 60
            now[0] += 60
            sec -= 60
            r.last_beat = wall[0]
            ka.tick()
        wall[0] += sec
        now[0] += sec
        r.last_beat = wall[0]
        ka.tick()
        for t in __import__("threading").enumerate():          # let a test-page thread finish
            if t.name == "tor-probe":
                t.join(2)
        ka.tick()
    return ka, r, ctl, steps, probes, advance, wall


def test_the_tor_ladder_tests_then_new_identity_then_restart_then_alarms_at_15_minutes():
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=False)
    advance(4 * 60)
    assert not probes and not steps and ka.alarm() is None
    advance(70)                                                     # 5 min: one test page, pacing or not
    assert len(probes) == 1 and not steps
    advance(3 * 60)                                                 # 8 min: new identity
    assert steps == [1]
    advance(30)                                                     # then a test page
    assert len(probes) == 2
    advance(2 * 60 + 40)                                            # 11+ min: full restart
    assert steps == [1, 2]
    advance(60)
    assert len(probes) == 3 and ka.alarm() is None                  # still under 15 minutes
    advance(4 * 60)                                                 # 13 min: reset + next way; 15+ min: the alarm
    assert steps[:3] == [1, 2, 3]
    al = ka.alarm()
    assert al and al["kind"] == "tor" and "No Tor page has loaded" in al["message"]
    advance(11 * 60)                                                # still nothing: it restarts again
    assert steps.count(2) >= 2 and steps.count(3) >= 2 and ka.alarm()


def test_a_working_tor_is_never_restarted_or_alarmed_over_while_onion_visits_are_simply_not_due():
    """Dec 11 report: Tor worked (circuits built, an onion page loaded) yet the app kept restarting it and the alarm
    went off. A test page that loads proves Tor is usable: it ends the episode, so no new identity, restart, wipe,
    bridge switch or alarm follows, however long the noise's own onion visits are not due."""
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=True)
    swaps = []
    ctl.tor_change_bridge_type = lambda: swaps.append(wall[0]) or "obfs4"
    start_ok = r.last_onion_ok
    for _ in range(9):                                              # 45 minutes with no onion visit by the noise
        advance(5 * 60)
        assert ka.alarm() is None
    assert steps == [] and swaps == []                              # never torn down
    assert probes and len(probes) <= 9                              # one check per quiet stretch, not a burst
    assert r.last_onion_ok == start_ok                              # the check is not counted as a visit by the noise


def test_a_passing_check_gives_a_failing_noise_lane_a_fresh_start_not_a_tor_restart():
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=True)
    resets = []
    ctl._reset_tor_lanes = lambda: resets.append(1)
    r.onion_streak = 4                                              # the noise's own onion visits keep failing
    advance(5 * 60 + 5)
    assert probes and resets and steps == [] and ka.alarm() is None


def test_the_alarm_still_fires_when_tor_really_is_unusable_and_clears_on_a_page():
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=False)
    advance(16 * 60)
    al = ka.alarm()
    assert al and al["kind"] == "tor" and "No Tor page has loaded" in al["message"]
    ka._last_probe_ok = wall[0]                                     # Test Tor (or a check) loaded a page
    advance(5)
    assert ka.alarm() is None


def _fresh_connection(probe_ok):
    """The noise and Tor have only just started, and no onion page has loaded yet."""
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=probe_ok)
    ctl.tor.state = "bootstrapping"
    advance(5)
    r.started_at = r.tor_since = wall[0]
    r.last_onion_ok = 0.0
    ka._lad_last_ok = 0.0
    ctl.tor.state = "ready"
    return ka, r, ctl, steps, probes, advance, wall


def test_a_tor_that_connects_right_after_the_app_opens_is_checked_within_a_minute():
    """Dec 30 report: "connected · checking" for minutes, until Test Tor was pressed. No check had been scheduled."""
    ka, r, ctl, steps, probes, advance, wall = _fresh_connection(probe_ok=True)
    advance(20)
    advance(40)
    assert len(probes) == 1 and ka.proof()["state"] == "ok" and not steps


def test_every_reconnect_is_checked_soon_not_only_the_first_connection():
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=True)
    advance(120)
    assert not probes
    ctl.tor.state = "bootstrapping"
    advance(5)
    ctl.tor.state = "ready"
    advance(5)
    advance(45)
    assert len(probes) == 1


def test_a_fresh_tor_that_loads_nothing_gets_every_fix_one_after_the_other_without_the_long_waits():
    ka, r, ctl, steps, probes, advance, wall = _fresh_connection(probe_ok=False)
    for _ in range(36):                                             # 6 minutes
        advance(10)
    assert steps[:3] == [1, 2, 3] and len(probes) >= 3              # new identity, restart, next way of connecting
    assert ka.alarm() is None                                       # the alarm keeps its own, real time


def test_a_check_that_hangs_counts_as_failed_and_does_not_block_the_fixes():
    import threading
    ka, r, ctl, steps, probes, advance, wall = _fresh_connection(probe_ok=False)
    gate = threading.Event()
    ctl.tor_probe = lambda: gate.wait(30)
    try:
        ka._start_probe()
        ka._lad_fresh = True
        ka._tor_was_up = True
        wall[0] += 200
        ka._tor_check(r, 1.0)
        assert not steps                                            # still within its time
        wall[0] += 60
        ka._tor_check(r, 2.0)
        assert steps == [1] and any("hung" in m for m in ctl.log.lines)
    finally:
        gate.set()


def test_no_ladder_or_alarm_while_no_onion_pages_are_expected():
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup()
    r.hour_target = 0                                               # nothing planned this hour
    advance(30 * 60)
    assert not probes and not steps and (ka.alarm() or {}).get('kind') != 'tor'


def test_tor_is_still_watched_after_the_hours_onion_visits_are_used_up():
    """Dec 21: "last result success, 31 minutes ago", a green pill and no alarm. With the allowance used up nothing was
    checked, so a Tor that died after the last visit went unnoticed until the next hour."""
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=False)
    budget = next(ln for ln in r.lanes if ln.name == "tor").budgets["onion"]
    budget.spent = budget.per_day
    advance(16 * 60)
    assert probes and steps and (ka.alarm() or {}).get("kind") == "tor"
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=True)
    budget = next(ln for ln in r.lanes if ln.name == "tor").budgets["onion"]
    budget.spent = budget.per_day
    advance(31 * 60)
    assert probes and not steps and ka.alarm() is None                # a working Tor is only checked, never touched
    assert ka.proof()["state"] == "ok"


def test_shared_tor_uses_an_active_members_visit_when_the_first_person_is_quiet():
    ka, first, ctl, steps, probes, advance, wall = _ladder_setup()
    second = _runner({})
    second.lanes = [_TorLane()]
    second.hour_target = 5
    second.primary = first
    first.members["second"] = second
    first.hour, first.hour_target = 2, 0
    first.lanes = [lane for lane in first.lanes if lane.name != "tor"]
    for _ in range(20):
        second.last_beat = second.last_onion_ok = wall[0]
        advance(60)
    assert ka.proof()["state"] == "ok"
    assert not steps and not probes and not ctl.restarted


def test_tor_is_only_proven_by_a_page_that_loaded_lately():
    from legalprivacy.keepalive import tor_proof
    now = 1_000_000.0
    assert tor_proof(now - 60, now - 9000, now)["state"] == "ok"
    assert tor_proof(now - 31 * 60, now - 9000, now) == {"state": "stale", "ts": now - 31 * 60}
    assert tor_proof(0.0, now - 30, now)["state"] == "checking"
    assert tor_proof(0.0, now - 9000, now)["state"] == "stale"
    assert tor_proof(now - 31 * 60, now - 9000, now, quiet=True)["state"] == "quiet"


def test_the_desktop_tor_chip_is_not_green_without_recent_proof():
    import time

    from legalprivacy import gui_logic as L
    chip = L.tor_chip({"state": "ready", "proof": {"state": "stale", "ts": time.time() - 31 * 60}}, True)
    assert chip == ("Tor: not confirmed · last worked 31 min ago", "warn")
    assert L.tor_chip({"state": "ready", "proof": {"state": "ok", "ts": time.time() - 120}}, True)[1] == "ok"


def _controller(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    from legalprivacy.controller import Controller
    c = Controller(str(tmp_path / "config.yaml"))
    c.apply_config({"transports": {"clearnet": {"enabled": True, "browser": "off"}}})
    return c


def test_stop_is_a_three_second_break_and_only_quitting_ends_the_noise(tmp_path, monkeypatch):
    c = _controller(tmp_path, monkeypatch)
    c.start()
    try:
        note = c.user_stop()["note"]
        assert "3 seconds" in note and not c.running and c.wanted_running
        assert c.state()["resume_in"] > 0
        deadline = time.time() + 8
        while not c.running and time.time() < deadline:
            time.sleep(0.1)
        assert c.running                                   # it came back by itself
        c.user_pause(True)
        assert c.runner.paused is True
        deadline = time.time() + 8
        while c.runner.paused and time.time() < deadline:
            time.sleep(0.1)
        assert c.runner.paused is False                    # the pause ended by itself too
    finally:
        c.stop(quitting=True)
    assert not c.running and not c.wanted_running


def test_a_restart_whose_start_fails_is_never_mistaken_for_an_end(tmp_path, monkeypatch):
    """Tonight's stop: a stuck-run restart stopped the noise, the start half failed, and the watchdog took it for your Stop."""
    c = _controller(tmp_path, monkeypatch)
    c.start()
    try:
        def boom(reason=""):
            raise RuntimeError("The previous run is still shutting down")
        monkeypatch.setattr(c, "start", boom)
        try:
            c.restart_for_keepalive()
        except RuntimeError:
            pass
        assert not c.running and c.wanted_running         # still wanted: the watchdog brings it back
        monkeypatch.undo()
        monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
        assert c._keepalive.tick() == "restarted" and c.running
    finally:
        c.stop(quitting=True)


def test_no_hsdir_errors_for_several_sites_trigger_fresh_circuits_then_a_restart():
    r = _runner({})
    calls = []
    r.on_tor_trouble = calls.append
    now = [1000.0]
    r.clock = lambda: now[0]
    r._emit = lambda *a, **k: None
    r._onion_nodesc()
    assert calls == []                      # one site alone is just a dead site
    r._onion_nodesc()
    assert calls == [1]                     # two different sites in a row: new circuits
    for _ in range(3):
        r._onion_nodesc()
    assert calls == [1]                     # not again within the drawn gap (about 90 s)
    assert 0.6 * 90 <= r._nodesc_gap <= 1.5 * 90
    now[0] += r._nodesc_gap + 1
    r._onion_nodesc()
    assert calls == [1, 2]                  # still failing: restart Tor


def test_a_lane_keeps_its_last_error_after_a_later_success():
    from legalprivacy.scheduler import Lane
    ln = Lane.__new__(Lane)
    ln.last_result_ok = ln.last_result_ts = ln.err_kept = ln.err_kept_ts = None
    ln.err_times = []
    ln.note_result(False, "timed out")
    ln.note_result(True)
    assert ln.last_result_ok is True and ln.err_kept == "timed out" and len(ln.err_times) == 1


def test_a_failed_post_restart_probe_is_retried_in_a_minute_not_at_the_next_restart():
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=False)
    advance(11 * 60 + 40)                                            # restart done, post-restart test page tried
    assert steps == [1, 2] and len(probes) == 3
    advance(70)                                                      # the retry: a minute, not the 10-minute restart loop
    assert len(probes) == 4, "a failed test page must schedule the next test page, not a long silence"


def test_the_ladder_times_are_drawn_afresh_never_fixed_minutes_but_always_in_order():
    from legalprivacy import keepalive as K
    seen = set()
    for _ in range(20):
        ka = K.KeepAlive(_Ctl(_runner({})))
        t = ka._lad_t
        assert t["probe"] < t["newid"] < t["restart"] < t["reset"] < t["alarm"]
        seen.add(round(t["probe"]))
    assert len(seen) > 5
def test_a_tor_restart_during_an_episode_keeps_the_ladder_and_the_alarm():
    """Tor restarting (often the ladder's own fix) closes the onion lane for a while. That is a wait, not the end of
    the episode: the ladder used to start over at every restart, so it never reached the next way or the alarm."""
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=False)
    lane = next(ln for ln in r.lanes if ln.name == "tor")
    advance(16 * 60)
    assert ka.alarm() and ka._lad_step >= 3
    step = ka._lad_step
    lane.gate = lambda: False                                       # Tor is restarting: the lane is closed
    advance(90)
    assert ka.alarm() and ka._lad_step >= step                      # nothing loaded, so nothing is cleared
    lane.gate = None
    advance(10)
    assert ka.alarm()


def test_a_restart_of_the_noise_keeps_todays_counts_this_hours_spending_and_tor_history():
    import time as _t
    old = _runner({})
    old.plan_hour(_t.localtime().tm_hour)
    lane = old.lanes[0]
    lane.hits_total, lane.failures_total = 7, 2
    eng = next(iter(lane.budgets))
    lane.budgets[eng].spent = 3
    old.bytes_today, old.last_onion_ok, old._hit_seq = 12345, 111.0, 40
    old.session_started = old.tor_since = old.started_at - 600
    new = _runner({})
    new.carry_over(old)
    new.plan_hour(_t.localtime().tm_hour)
    nl = next(ln for ln in new.lanes if ln.name == lane.name)
    assert (nl.hits_total, nl.failures_total, new.bytes_today) == (7, 2, 12345)      # Hits today means today
    assert nl.budgets[eng].spent == 3                         # a restart is no way round this hour's allowance
    assert new.last_onion_ok == 111.0 and new.tor_since == old.tor_since          # the Tor alarm's clock is kept
    assert new._hit_seq == 40 and new.stats()["uptime"] >= 600                     # numbers and Running for go on
    fresh = _runner({})
    assert fresh.last_onion_ok == 0.0                         # a fresh run claims no onion page has loaded


def test_the_bridge_type_is_changed_just_before_the_alarm_not_at_the_start_of_the_quiet():
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=False)
    swaps = []
    ctl.tor_change_bridge_type = lambda: swaps.append(wall[0]) or "snowflake"
    advance(9 * 60)
    assert not swaps                                                # well before the alarm: nothing yet
    advance(14 * 60)                       # past the alarm time (the reset's own switch of way gets its turn first)
    assert len(swaps) >= 1
    n = len(swaps)
    advance(60)
    assert len(swaps) == n                                          # not on every tick


def test_the_bridge_type_keeps_being_switched_every_few_minutes_until_a_page_loads():
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=False)
    swaps = []
    ctl.tor_change_bridge_type = lambda: swaps.append(wall[0]) or "snowflake"
    advance(17 * 60)
    first = len(swaps)
    advance(20 * 60)
    assert len(swaps) >= first + 3                                  # not once per round: again and again
    gaps = [b - a for a, b in zip(swaps, swaps[1:])]
    assert min(gaps) >= 140


def test_test_tor_or_any_check_that_loads_ends_the_alarm_at_once_even_while_the_lane_waits():
    """Dec 11, second report: Test Tor and the automatic check both got HTTP 200 three times, a minute apart, and the
    alarm stayed on. A page that loads through Tor ends the alarm the moment it loads, not at some later tick."""
    ka, r, ctl, steps, probes, advance, wall = _ladder_setup(probe_ok=False)
    advance(16 * 60)
    assert (ka.alarm() or {}).get("kind") == "tor"
    ka.tor_usable("Test Tor")
    assert ka.alarm() is None                                       # at once, no tick needed
    advance(3 * 60)
    assert ka.alarm() is None

"""Fast recovery of a Tor whose SOCKS door fails right after it starts (torfast.py)."""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(__file__))

from legalprivacy import torfast as F  # noqa: E402


def test_door_faults_are_told_apart_from_dead_onion_sites():
    assert F.door_fault("Tor isn't accepting connections on 127.0.0.1:9050 (is it still starting?)")
    assert F.door_fault("SOCKS5 proxy server sent invalid data")
    assert not F.door_fault("onion address not found (no hidden-service directory had it) - the site is offline or moved")
    assert not F.door_fault("timed out - onion sites are often slow")
    assert not F.door_fault(None) and not F.door_fault("")


def test_the_rule_asks_for_new_circuits_after_two_failed_checks_then_rotates_the_way():
    assert F.fast_step(1, 0, 0.0) is None
    assert F.fast_step(2, 0, 0.0) == "newid"
    assert F.fast_step(2, 1, 5.0) is None                      # too soon after the new circuits
    assert F.fast_step(2, 1, 60.0) == "rotate"
    assert F.fast_step(2, 2, 10.0) is None and F.fast_step(2, 2, 120.0) == "rotate"
    for u in (0.0, 0.5, 1.0):                                  # never a fixed delay, but always inside the range
        assert F.fast_step(2, 1, F.ROTATE_AFTER * 1.5 + 0.1, u) == "rotate"
        assert F.fast_step(2, 1, F.ROTATE_AFTER * 0.6 - 0.1, u) is None


def test_a_door_that_fails_at_startup_is_acted_on_within_seconds_and_cleared_when_it_works():
    w = F.FastWatch(random.Random(1))
    t, acts = 1000.0, []

    def tick(ready=True, ok=True, why=""):
        s = w.tick(t, ready, ok, why)
        if s:
            acts.append((s, round(t - 1000)))
        return s
    assert tick(ready=False) is None                           # starting: Tor's own watchdog handles it
    assert tick(ok=False, why="door") is None                  # one failed check: not yet
    for _ in range(w.fails_needed - 1):
        t += F.CHECK_EVERY
        step = tick(ok=False, why="door")
    assert step == "newid" and acts[0][0] == "newid" and acts[0][1] <= 12          # within seconds of ready, not minutes
    assert w.snapshot()["active"] and w.snapshot()["steps"] == 1
    for _ in range(40):                                        # keeps failing: another way is tried within about a minute
        t += F.CHECK_EVERY
        if tick(ok=False, why="door") == "rotate":
            break
    assert acts[-1][0] == "rotate" and acts[-1][1] < 130
    tick(ready=False)                                          # Tor restarts on the other way
    t += 10
    tick(ok=True)
    assert w.snapshot()["active"]                              # one good check is not enough
    t += F.CHECK_EVERY
    tick(ok=True)
    assert not w.snapshot()["active"] and "works again" in w.snapshot()["last"]


def test_checks_are_often_during_startup_and_rare_once_tor_has_been_fine_a_while():
    w = F.FastWatch(random.Random(5))
    w.tick(0.0, True, True)
    often = [w.interval(10.0) for _ in range(50)]
    assert all(F.CHECK_EVERY * 0.6 <= x <= F.CHECK_EVERY * 1.5 for x in often)
    calm = [w.interval(F.STARTUP_WINDOW * 2) for _ in range(50)]
    assert all(F.CALM_EVERY * 0.6 <= x <= F.CALM_EVERY * 1.5 for x in calm)
    assert min(calm) > max(often) * 0.9 and len(set(often)) > 40          # never the same wait twice in a row


def test_nothing_in_the_recovery_runs_on_a_fixed_number():
    seen = {k: set() for k in ("fails_needed", "min_ready", "max_rotations", "startup_window", "door_window", "door_need",
                               "greet_timeout")}
    for seed in range(60):
        w = F.FastWatch(random.Random(seed))
        for k in seen:
            seen[k].add(round(getattr(w, k), 3))
        assert w.fails_needed in (2, 3) and w.door_need in (2, 3) and 5 <= w.max_rotations <= 8
        assert F.MIN_READY_BEFORE_ROTATE * 0.6 <= w.min_ready <= F.MIN_READY_BEFORE_ROTATE * 1.5
        assert 40 * 0.6 <= w.door_window <= 40 * 1.5 and 2.0 * 0.6 <= w.greet_timeout <= 2.0 * 1.5
    assert all(len(v) > 1 for v in seen.values())                          # every one of them varies
    w = F.FastWatch(random.Random(9))
    before = (w.min_ready, w.door_window, w.greet_timeout)
    w.tick(0.0, True, True)
    w.tick(4.0, True, False)
    w.tick(8.0, True, False)
    w.tick(12.0, True, False)
    w.tick(16.0, True, True)
    w.tick(20.0, True, True)                                                 # the recovery ended: a new set is drawn
    assert (w.min_ready, w.door_window, w.greet_timeout) != before


def test_the_tor_pill_says_recovering(tmp_path):
    from legalprivacy import gui_logic as L
    text, tone = L.tor_chip({"enabled": True, "state": "ready", "recovery": {"active": True}})
    assert text == "Tor: recovering" and tone == "warn"
    text, _ = L.tor_chip({"enabled": True, "state": "bootstrapping", "bootstrap_pct": 40, "recovery": {"active": True}})
    assert text == "Tor: recovering (connecting 40%)"
    assert L.tor_chip({"enabled": True, "state": "ready", "recovery": {"active": False}})[0] == "Tor: connected"


class _Tor:
    mode, bridge_mode, state = "managed", "obfs4", "ready"
    socks_addr = "127.0.0.1:1"
    control_host, control_port, control_password, cookie_path = "127.0.0.1", 1, None, None

    def __init__(self):
        self.calls = []

    def browser_open(self):
        return False

    def change_bridge_type(self):
        self.calls.append("rotate")
        return "snowflake"

    def new_identity(self, spare_browser=True):
        self.calls.append("newid")
        return True


def _ctl(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    from legalprivacy.controller import Controller
    c = Controller(str(tmp_path / "config.yaml"))
    c.tor = _Tor()
    return c


def test_the_controller_acts_and_says_what_it_did(tmp_path, monkeypatch):
    c = _ctl(tmp_path, monkeypatch)
    c._tor_fast_act("newid", "nothing is listening")
    c._tor_fast_act("rotate", "nothing is listening")
    assert c.tor.calls == ["newid", "rotate"]
    snap = c._tor_fast.snapshot()
    assert "snowflake" in snap["last"] and "switching from its obfs4 bridges to its snowflake bridges" in snap["last"]
    assert any("SOCKS door" in str(e) for e in c.log.tail(10)) if hasattr(c.log, "tail") else True


def test_a_dead_socks_door_is_a_failed_check(tmp_path, monkeypatch):
    c = _ctl(tmp_path, monkeypatch)
    c.profile.transports["tor"].enabled = True
    ready, ok, why = c._tor_fast_check()                       # port 1: nothing listens
    assert ready and not ok and "nothing is listening" in why
    c.tor.state = "bootstrapping"
    assert c._tor_fast_check() == (False, True, "")            # starting: not this watcher's business


def test_a_slow_bridge_is_never_cut_off_and_restarts_back_off_and_stop():
    # not ready long enough: no new way yet, however long ago the last step was
    assert F.fast_step(2, 1, 600.0, ready_for=5.0) is None
    assert F.fast_step(2, 1, 600.0, ready_for=F.MIN_READY_BEFORE_ROTATE) == "rotate"
    # the wait doubles with every way tried (centres 25, 45, 90, 180, 360, 600 s (capped); each scaled by 0.6 to 1.5)
    waits = []
    for rot in range(F.MAX_ROTATIONS):
        base = F.ROTATE_AFTER if rot == 0 else min(F.ROTATE_BACKOFF_CAP, F.ROTATE_EVERY * 2 ** (rot - 1))
        waits.append(base)
        assert F.fast_step(2, rot + 1, base * 1.51, 1.0, 1e9, rot) == "rotate"
        assert F.fast_step(2, rot + 1, base * 0.59, 0.0, 1e9, rot) is None
    assert waits == sorted(waits) and waits[-1] == F.ROTATE_BACKOFF_CAP
    # after MAX_ROTATIONS the rule leaves it to the slower rules
    assert F.fast_step(2, F.MAX_ROTATIONS + 1, 10_000.0, 0.5, 1e9, F.MAX_ROTATIONS) is None
    assert F.fast_step(2, 7, 10_000.0, 0.5, 1e9, 7, 2, 30.0, 8) == "rotate"                # the cap is a drawn number too


def test_a_watch_that_keeps_failing_gives_up_after_the_cap_but_starts_afresh_once_tor_works():
    import random as _r
    w = F.FastWatch(_r.Random(3))
    t, rotated = 0.0, 0
    w.tick(t, True, True)
    for _ in range(4000):                                       # about 4.5 hours of failing checks, Tor always "ready"
        t += F.CHECK_EVERY
        if w.tick(t, True, False, "door") == "rotate":
            rotated += 1
    assert rotated == w.max_rotations                          # and no more, however long it fails
    w.tick(t + 10, True, True)
    w.tick(t + 14, True, True)
    assert not w.snapshot()["active"] and w.rotations == 0     # it works again: the next trouble starts from scratch

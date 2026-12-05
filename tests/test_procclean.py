import os
import shutil
import subprocess
import sys
import time

import pytest

from legalprivacy import procclean, selfupdate
from legalprivacy.events import EventLog

pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("sleep"), reason="needs a POSIX shell and sleep")


def _fake_tor(folder):
    """A long-running process named "tor" whose command line names its folder. A shell script, not a copy of `sleep`:
    on runners where `sleep` is a multi-call binary (uutils coreutils), a copy named "tor" picks its job from its own
    name and exits at once ("unknown program 'tor'")."""
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / "tor"
    exe.write_text("#!/bin/sh\nwhile :; do sleep 1; done\n")
    exe.chmod(0o755)
    p = subprocess.Popen([str(exe), "60"])
    time.sleep(0.3)                     # let the kernel name it before the scan
    return p


def test_leftover_tor_in_our_folder_is_stopped(tmp_path):
    mine, other = tmp_path / "ours", tmp_path / "someone-elses"
    a, b = _fake_tor(mine), _fake_tor(other)
    try:
        assert procclean.kill_stale_tors(EventLog(), folders=[str(mine)], own_children=True) == 1
        a.wait(timeout=10)
        assert a.poll() is not None and b.poll() is None     # a Tor that is not ours is never touched
    finally:
        for p in (a, b):
            p.kill()
            p.wait()


def test_a_tor_this_app_is_running_now_such_as_the_relay_is_not_a_leftover(tmp_path):
    mine = tmp_path / "ours"
    a = _fake_tor(mine)
    try:
        assert procclean.kill_stale_tors(EventLog(), folders=[str(mine)]) == 0
        assert a.poll() is None                              # restarting the managed Tor must not stop the relay
    finally:
        a.kill()
        a.wait()


def test_nothing_to_stop_is_fine(tmp_path):
    assert procclean.kill_stale_tors(folders=[str(tmp_path / "none")]) == 0


def test_update_restart_stops_leftovers_and_resets_the_bundle_environment(tmp_path, monkeypatch):
    calls = {}
    monkeypatch.setattr(procclean, "kill_stale_tors", lambda log=None, folders=None, own_children=False: calls.update(killed=own_children))
    monkeypatch.setattr(os, "execve", lambda exe, argv, env: calls.update(exe=exe, env=env))

    class Ctl:
        log = EventLog()
        def stop(self, stop_tor=False, quitting=False):
            calls["stopped"] = stop_tor and quitting
    selfupdate._restart(Ctl())
    assert calls["stopped"] is True and calls["killed"] is True
    assert calls["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1" and calls["exe"] == sys.executable


def test_failed_restart_keeps_the_old_one_running(monkeypatch):
    def boom(*a):
        raise OSError("no such file")
    monkeypatch.setattr(os, "execve", boom)
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.setattr(procclean, "kill_stale_tors", lambda *a, **k: 0)

    class Ctl:
        log = EventLog()
        def stop(self, stop_tor=False): ...
    selfupdate._restart(Ctl())                                 # returns instead of dying
    time.sleep(0)

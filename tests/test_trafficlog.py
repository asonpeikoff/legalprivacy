"""Saved traffic history: off by default, survives updates, and Delete and Panic really remove it."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from types import SimpleNamespace

import pytest

from legalprivacy import trafficlog
from legalprivacy.config import ConfigError, Profile
from legalprivacy.controller import Controller
from legalprivacy.transports import HitResult, Target
from legalprivacy.scheduler import Runner


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    return tmp_path


def make(home):
    return Controller(str(home / "config.yaml"))


def hit(**kw):
    return {"ts": time.time(), "lane": "clearnet", "engine": "crawl", "url": "https://example.org/", "status": 200,
            "ok": True, "error": None, "latency_ms": 12.0, "detail": "3 scrolls"} | kw


def files(home):
    return sorted(p.name for p in home.glob("traffic_history*"))


def test_off_by_default_writes_no_file(home):
    ctl = make(home)
    trafficlog.record(hit())
    assert ctl.traffic_state()["enabled"] is False
    assert files(home) == []


def test_on_saves_requests_and_totals_without_secrets(home):
    ctl = make(home)
    ctl.traffic_set(enabled=True)
    trafficlog.record(hit(url="https://user:pw@example.org/a?q=cats&access_token=abc123", ok=False,
                          error="proxy http://me:hunter2@10.0.0.1 refused"))
    out = ctl.traffic_export("json")
    assert "cats" in out and "abc123" not in out and "hunter2" not in out and "user:pw" not in out
    data = json.loads(out)
    assert data["minute_totals"][0]["failed"] == 1 and data["hourly_totals"][0]["failed"] == 1
    assert ctl.traffic_export("csv").splitlines()[0].startswith("ts,lane,engine,url")
    if os.name == "posix":
        for p in home.glob("traffic_history*"):
            assert p.stat().st_mode & 0o077 == 0


def test_history_and_the_choice_survive_an_update_that_resets_settings(home):
    ctl = make(home)
    ctl.traffic_set(enabled=True, keep_days=90)
    ctl.update_app({"history_keep_days": 25})
    trafficlog.record(hit())
    ctl._save()
    ctl.traffic.disable()                       # the old copy quits
    path = home / "config.yaml"
    path.write_text(path.read_text().replace(ctl.app["settings_version"], "an-older-build"))
    new = make(home)
    assert new.upgrade_pending
    new.resolve_upgrade(keep=False)
    st = new.traffic_state()
    assert (st["enabled"], st["keep_days"], st["records"]) == (True, 90, 1)
    assert new.app["history_keep_days"] == 25 == new.history.keep_days


def test_reset_all_settings_keeps_the_database(home):
    ctl = make(home)
    ctl.traffic_set(enabled=True)
    trafficlog.record(hit())
    ctl.reset_to_recommended()
    assert ctl.traffic_state()["enabled"] and ctl.traffic_state()["records"] == 1


def test_turning_off_keeps_or_deletes_and_stops_writing(home):
    ctl = make(home)
    ctl.traffic_set(enabled=True)
    trafficlog.record(hit())
    ctl.traffic_set(enabled=False)
    trafficlog.record(hit())
    assert ctl.traffic_state()["records"] == 1
    ctl.traffic_set(enabled=False, delete=True)
    assert files(home) == []


@pytest.mark.parametrize("level", ["medium", "hard"])
def test_panic_wipes_the_database_and_its_wal_files(home, monkeypatch, level):
    ctl = make(home)
    monkeypatch.setattr(ctl, "_resume_later", lambda: None)
    ctl.traffic_set(enabled=True)
    trafficlog.record(hit())
    assert "traffic_history.sqlite3-wal" in files(home)
    ctl.panic(level)
    assert files(home) == []


def test_old_entries_are_deleted_after_the_age_limit(home):
    ctl = make(home)
    ctl.traffic_set(enabled=True, keep_days=2)
    trafficlog.record(hit(ts=time.time() - 3 * 86400))
    trafficlog.record(hit())
    ctl.traffic.prune()
    assert ctl.traffic_state()["records"] == 1


def test_a_file_from_a_newer_version_is_left_alone_and_the_switch_stays_off(home):
    db = sqlite3.connect(home / "traffic_history.sqlite3")
    db.execute("PRAGMA user_version=99")
    db.close()
    ctl = make(home)
    with pytest.raises(ConfigError, match="newer"):
        ctl.traffic_set(enabled=True)
    assert ctl.traffic_state()["enabled"] is False and (home / "traffic_history.sqlite3").exists()


def test_the_scheduler_reports_requests_until_panic_stops_it(home):
    ctl = make(home)
    ctl.traffic_set(enabled=True)
    runner = Runner(Profile(name="t"), [], [])
    lane, target = SimpleNamespace(name="clearnet"), Target("https://example.org/", "html")
    result = HitResult(200)
    runner._record_hit(lane, "crawl", None, target, result)
    runner.save_history = False
    runner._record_hit(lane, "crawl", None, target, result)
    assert ctl.traffic_state()["records"] == 1

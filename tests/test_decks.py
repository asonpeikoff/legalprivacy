import pytest

from legalprivacy import decks
from legalprivacy.config import ConfigError
from legalprivacy.controller import Controller
from legalprivacy.scheduler import Runner, build_lanes


@pytest.fixture
def ctl(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    return Controller(str(tmp_path / "config.yaml"))


def test_a_preview_saves_and_changes_nothing(ctl):
    before = decks.settings_of(ctl.profile)
    out = ctl.decks_preview({"draft": {"level": 9, "polite": not before["polite"]}})
    assert decks.settings_of(ctl.profile) == before
    assert out["changed"] == ["level", "polite"]
    assert sum(out["cue"]["day"]["browser"]) > sum(out["live"]["day"]["browser"])


def test_the_same_draft_draws_the_same_wave(ctl):
    assert ctl.decks_preview({"draft": {"level": 7}}) == ctl.decks_preview({"draft": {"level": 7}})


@pytest.mark.parametrize("draft", [
    {"level": 11}, {"level": True}, {"level": "5"}, {"level": float("nan")}, {"randomness": -1},
    {"browser": 90, "plain": 90, "onion": 0}, {"persona": "Nobody I know"}, {"polite": "yes"},
    {"daily_data_mb": 0}, {"dns_port": 53}, "not a draft"])
def test_a_bad_draft_is_refused_and_nothing_is_applied(ctl, draft):
    before = decks.settings_of(ctl.profile)
    with pytest.raises(ConfigError):
        ctl.decks_drop(draft)
    assert decks.settings_of(ctl.profile) == before


def test_dropping_applies_only_what_differs(ctl):
    before = decks.settings_of(ctl.profile)
    out = ctl.decks_drop({"level": 8, "polite": before["polite"]})
    assert out["changed"] == ["level"]
    assert decks.settings_of(ctl.profile) == dict(before, level=8.0)


def test_dropping_every_control_saves_every_control(ctl):
    draft = {"level": 3, "randomness": 0, "browser": 60, "plain": 20, "onion": 20, "phones": 30, "persona": "Student",
             "auto_correct": False, "polite": False, "low_data": True, "packet_shaping": True}
    ctl.decks_drop(draft)
    now = decks.settings_of(ctl.profile)
    assert {k: now[k] for k in draft} == draft
    assert ctl.profile.rate.mode == "steady"


def test_a_knob_press_keeps_the_mix_at_100(ctl):
    out = ctl.decks_preview({"draft": {}, "nudge": {"what": "plain", "direction": 1}})
    mix = out["cue"]["settings"]
    assert mix["plain"] > 0 and mix["browser"] + mix["plain"] + mix["onion"] == pytest.approx(100, abs=0.5)
    with pytest.raises(ConfigError):
        ctl.decks_preview({"nudge": {"what": "level", "direction": 1}})


def test_max_traffic_blocks_a_drop_so_switching_it_off_cannot_undo_it(ctl):
    ctl.set_max_traffic(True)
    with pytest.raises(ConfigError, match="Max traffic"):
        ctl.decks_drop({"level": 2})


def test_the_wave_matches_what_the_scheduler_plans(ctl):
    ctl.decks_drop({"randomness": 0, "auto_correct": False})
    ctl.apply_config({"traffic": {"pattern": "blend"}})       # the other patterns wander hour to hour
    prof = ctl.profile
    runner = Runner(prof, build_lanes(prof, ["apple", "river"]), ["apple", "river"], rate=ctl._planner(prof), mix=True, side_streams=("dns", "packages", "files"))
    runner._update_mix = lambda: None                        # and the scheduler varies each kind a little by day
    planned = runner.plan_hour(12)
    cue = decks.day(decks.settings_of(prof), prof)
    assert sum(cue[k][12] for k in ("browser", "plain", "onion")) == pytest.approx(planned, rel=0.05)


def test_filling_the_settings_form_cannot_take_over_the_level_description():
    """Every input on the Settings page gets an oninput when the form fills, so the level text must be a listener."""
    from pathlib import Path
    page = (Path(__file__).parent.parent / "legalprivacy" / "web" / "index.html").read_text(encoding="utf-8")
    assert "$('#sLevel').addEventListener('input',()=>{rateInfo(" in page
    assert "$('#sLevel').oninput" not in page

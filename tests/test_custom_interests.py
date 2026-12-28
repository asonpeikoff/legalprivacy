"""Custom themes are profile data, not extensions of the global persona catalogue."""
import random

import pytest

from legalprivacy.config import ConfigError, Profile, apply_overrides, load_profile, save_profile
from legalprivacy.controller import Controller
from legalprivacy.interests import CATEGORIES, Persona


def test_custom_theme_survives_partial_settings_and_steers_visits_and_searches(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text('''profile:
  extras:
    persona: ""
    interests: true
    custom_interests:
      Bird watching:
        sites: [Ebird.org]
        queries: [spring bird migration]
''', encoding="utf-8")
    ctl = Controller.__new__(Controller)  # Only the offline settings and source factories, no background threads.
    ctl.feeds = None
    ctl.profile = load_profile(str(path))
    assert ctl.interests_state()["themes"] == [*CATEGORIES, "Bird watching"]
    assert "Bird watching" in ctl._interests().allowed
    apply_overrides(ctl.profile, {"extras": {"interest_list": ["Bird watching"], "interest_share": 1}})
    save_profile(ctl.profile, str(path))
    ctl.profile = load_profile(str(path))
    assert ctl.interests_state()["active"] == ["Bird watching"]
    assert ctl._domain_pool(random).visit_host().removeprefix("www.") == "ebird.org"
    source = ctl._query_source([])
    assert source.interests.query() == "spring bird migration"
    assert source.next()[1] == "interest"
    apply_overrides(ctl.profile, {"extras": {"persona": "Default"}})
    assert isinstance(ctl._interests(), Persona)
    assert "Bird watching" not in ctl.interests_state()["active"]


def test_resetting_settings_keeps_definitions_but_resets_theme_choices(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = str(tmp_path / "config.yaml")
    ctl = Controller(path)
    themes = {"Bird watching": {"sites": ["ebird.org"], "queries": ["spring bird migration"]}}
    ctl.apply_config({"extras": {"custom_interests": themes, "interest_list": ["Bird watching"],
                                 "interests": True, "persona": ""}})
    ctl = Controller(path)
    assert ctl.interests_state()["active"] == ["Bird watching"]
    ctl.reset_to_recommended()
    assert ctl.profile.extras.custom_interests == themes
    assert ctl.profile.extras.interest_list == []
    ctl.upgrade_pending = {"from": "2.0.0", "to": "new"}
    ctl.resolve_upgrade(False)
    assert Controller(path).profile.extras.custom_interests == themes


def test_custom_themes_mix_with_builtins_without_affecting_other_profiles():
    theme = {"sites": ["ebird.org"], "queries": ["spring bird migration"]}
    extras = {"custom_interests": {"Bird watching": theme}, "interest_list": ["Bird watching", "Books"],
              "interests": True, "persona": "", "interest_active": len(CATEGORIES) + 1}
    ctl = Controller.__new__(Controller)
    ctl.profile = apply_overrides(Profile(name="one"), {"extras": extras})
    assert set(ctl._interests().active()) == {"Bird watching", "Books"}
    theme["sites"].clear()
    assert ctl.profile.extras.custom_interests["Bird watching"]["sites"] == ["ebird.org"]
    assert "Bird watching" not in CATEGORIES
    other = Profile(name="two")
    assert other.extras.custom_interests == {}
    with pytest.raises(ConfigError, match="unknown theme"):
        apply_overrides(other, {"extras": {"interest_list": ["Bird watching"]}})


@pytest.mark.parametrize("custom", [
    None, [], {"": {}}, {123: {}}, {"books": {"sites": ["example.org"], "queries": ["book reviews"]}},
    {"Birds": {"sites": []}}, {"Birds": {"sites": "example.org", "queries": ["birds"]}},
    {"Birds": {"sites": ["example.org"], "queries": []}},
    {"Birds": {"sites": ["example.org"], "queries": ["birds"], "script": "unused"}},
    *[{"Birds": {"sites": [site], "queries": ["birds"]}} for site in
      (None, "https://example.org", "example.org/path", "127.0.0.1", "test.local", "test.onion", "example.mil")],
    *[{"Birds": {"sites": ["example.org"], "queries": [q]}} for q in (True, " ", "casino", "birds {t}")],
])
def test_invalid_custom_themes_report_the_setting(custom):
    with pytest.raises(ConfigError, match=r"extras\.custom_interests"):
        apply_overrides(Profile(name="test"), {"extras": {"custom_interests": custom}})

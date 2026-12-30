"""Custom themes are profile data, not extensions of the global persona catalogue."""
import random

import pytest
import yaml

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


def test_a_custom_site_can_start_with_its_own_search_and_follow_the_result(monkeypatch):
    from legalprivacy import engines
    from legalprivacy.rate import RatePlanner
    from legalprivacy.scheduler import Runner, build_lanes
    from legalprivacy.transports import HitResult, Target

    monkeypatch.setattr(engines, "_ENGINE_HITS", {})
    monkeypatch.setattr(engines, "_ENGINE_COOLDOWN", {})
    ctl = Controller.__new__(Controller)
    ctl.feeds = None
    ctl.profile = p = apply_overrides(Profile(name="birds"), {"extras": {
        "persona": "", "interests": True, "interest_share": 1, "interest_list": ["Bird watching"],
        "custom_interests": {"Bird watching": {"sites": ["ebird.org"], "queries": ["birds & migration"]}},
        "custom_search_engines": {"Find": "https://find.example.org/?q={query}"}, "search_engines": {"Find": 1},
    }})
    runner = Runner(p, build_lanes(p, ["w"]), ["w"], domains=ctl._domain_pool(random),
                    rate=RatePlanner(random.Random(1), p.rate))
    lane = next(lane for lane in runner.lanes if "crawl" in lane.engines and "search" in lane.engines)
    monkeypatch.setattr(runner.rng, "random", lambda: 0.0)  # Draw from the domain pool and take the search path.
    search = runner._make_target(lane, "crawl", None)
    assert search.role == "search" and search.url == "https://find.example.org/?q=birds+%26+migration"
    assert lane.pending_visit.host.removeprefix("www.") == "ebird.org"
    page = '<a href="https://ebird.org/explore">Explore bird sightings</a>'
    runner._settle(lane, "search", search, HitResult(200, page))
    assert lane.follow_next.url == "https://ebird.org/explore" and lane.follow_next.referer == search.url

    # The same host can come from a seed or My List even when custom themes are not in use.
    visit = Target(url="https://ebird.org/")
    for changes in ({"interest_share": 0}, {"interest_share": 1, "persona": "Default"},
                    {"persona": "", "interests": False}):
        apply_overrides(p, {"extras": changes})
        runner.domains = ctl._domain_pool(random)
        assert runner._search_led(lane, visit) is None


def test_only_active_custom_themes_supply_phrases_for_matching_sites():
    from legalprivacy.interests import Interests, query_for_site

    rng = random.Random(2)
    custom = {"Birds": {"sites": ["ebird.org"], "queries": ["spring migration"]},
              "Optics": {"sites": ["www.ebird.org"], "queries": ["small binoculars"]}}
    interests = Interests(rng, list(custom), active=1, clock=lambda: 0, custom=custom)
    active = interests.active()[0]
    assert query_for_site(rng, "WWW.EBIRD.ORG/", interests=interests) == custom[active]["queries"][0]
    assert query_for_site(rng, "ebird.org.example", interests=interests) is None
    assert query_for_site(rng, "ebird.org") is None  # Another profile has no such definition.
    books = Interests(rng, ["Books"], custom=custom)
    assert query_for_site(rng, "ebird.org", interests=books) is None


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


def test_duplicate_interests_warn_once_per_name_and_keep_the_first_occurrence(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = tmp_path / "config.yaml"
    extras = {"persona": "", "interests": True, "interest_active": 4,
              "custom_interests": {"Birds": {"sites": ["ebird.org"], "queries": ["bird migration"]}},
              "interest_list": ["Cooking", "Birds", "Cooking", "Books", "Birds", "Birds", "Gaming"]}
    path.write_text(yaml.safe_dump({"profile": {"extras": extras}}), encoding="utf-8")
    ctl = Controller(str(path))
    expected = ["Cooking", "Birds", "Books", "Gaming"]
    assert ctl.profile.extras.interest_list == expected
    assert sorted(ctl._interests().active()) == sorted(expected)
    assert ctl.interests_state()["next_rotation"] is None
    messages = [e["message"] for e in ctl.log.since(min_level="warn") if "interest_list" in e["message"]]
    assert len(messages) == 2
    assert all(any(name in msg for msg in messages) for name in ("Birds", "Cooking"))
    assert not list(tmp_path.glob("config.unreadable-*.yaml"))

    ctl.apply_config({"extras": {"interest_list": ["Books", "Cooking", "Books"]}})
    assert load_profile(str(path)).extras.interest_list == ["Books", "Cooking"]
    assert any("Books" in e["message"] and "interest_list" in e["message"] for e in ctl.log.since(min_level="warn"))
    with pytest.raises(ConfigError, match="unknown theme"):
        ctl.apply_config({"extras": {"interest_list": ["Books", "Books", "Deleted"]}})


def test_startup_keeps_good_themes_and_other_settings_and_backs_up_bad_entries(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = tmp_path / "config.yaml"
    original = b"""app:
  autostart: false
profile:
  name: personal
  extras:
    typos: true
    persona: ""
    interests: true
    custom_interests:
      Broken:
        sites: [example.org, "https://example.org/private"]
        queries: [rainfall]
      Bird watching:
        sites: [ebird.org]
        queries: [spring bird migration]
      Unsafe:
        sites: [example.org]
        queries: [casino]
    interest_list: [Broken, Books, Removed, Bird watching, Unsafe]
"""
    path.write_bytes(original)
    ctl = Controller(str(path))
    assert ctl.profile.name == "personal" and ctl.profile.extras.typos and not ctl.app["autostart"]
    assert list(ctl.profile.extras.custom_interests) == ["Bird watching"]
    assert ctl._interests().allowed == ["Books", "Bird watching"]
    messages = "\n".join(event["message"] for event in ctl.log.since(min_level="warn"))
    assert "Broken.sites item 2" in messages and "without a URL" in messages
    assert "Unsafe.queries item 1" in messages and "Removed" in messages and "interest_list" in messages
    assert "/private" not in messages and "casino" not in messages and "using defaults" not in messages
    ctl._save()
    backup, = tmp_path.glob("config.unreadable-*.yaml")
    assert backup.read_bytes() == original
    assert load_profile(str(path)).extras.interest_list == ["Books", "Bird watching"]


@pytest.mark.parametrize("selection", [["Deleted"], "Books", [None]])
def test_an_unusable_selection_stops_rotation_instead_of_allowing_every_theme(tmp_path, monkeypatch, selection):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = tmp_path / "config.yaml"
    extras = {"persona": "", "interests": True, "interest_list": selection,
              "interest_active": len(CATEGORIES) + 1, "typos": True}
    path.write_text(yaml.safe_dump({"extras": extras}), encoding="utf-8")
    ctl = Controller(str(path))
    assert ctl.profile.extras.typos and ctl.profile.extras.interest_active == len(CATEGORIES)
    assert not ctl.profile.extras.interests and ctl._interests() is None
    assert any("Turned off rotation" in e["message"] for e in ctl.log.since(min_level="warn"))
    ctl._save()
    assert Controller(str(path))._interests() is None


def test_an_explicitly_empty_selection_still_allows_every_theme(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = tmp_path / "config.yaml"
    extras = {"persona": "", "interests": True, "interest_list": [], "custom_interests": ["wrong format"]}
    path.write_text(yaml.safe_dump({"extras": extras}), encoding="utf-8")
    ctl = Controller(str(path))
    assert ctl._interests().allowed == list(CATEGORIES)
    assert any("extras.custom_interests" in e["message"] for e in ctl.log.since(min_level="warn"))
    with pytest.raises(ConfigError, match="custom_interests"):
        ctl.apply_config({"extras": extras})

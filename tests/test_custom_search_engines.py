"""Public search templates, settings recovery and per-profile engine choice. No live searches."""
import random
from types import SimpleNamespace

import pytest
import yaml

from legalprivacy import engines
from legalprivacy.config import ConfigError, Profile, apply_overrides, load_profile, save_profile
from legalprivacy.controller import Controller
from legalprivacy.scheduler import Runner, build_lanes
from legalprivacy.selftest import simulate_noise
from legalprivacy.transports import HitResult

HOST = "find.example.org"
URL = "https://find.example.org/results?src=web&term={query}&lang=en"
EXTRAS = {"custom_search_engines": {"Find it": URL}, "search_engines": {"Find it": 3}}


@pytest.fixture(autouse=True)
def fresh_counts(monkeypatch):
    monkeypatch.setattr(engines, "_ENGINE_HITS", {})
    monkeypatch.setattr(engines, "_ENGINE_COOLDOWN", {})


def _profile():
    p = apply_overrides(Profile(name="custom"), {"extras": EXTRAS})
    for name, cfg in p.engines.items():
        cfg.enabled = name == "search"
    return p


def test_templates_survive_saves_and_resets_but_are_off_until_selected(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = str(tmp_path / "config.yaml")
    ctl = Controller(path)
    state = ctl.apply_config({"extras": {"custom_search_engines": {"Find it": URL}}})
    assert state["engine_names"] == [*engines.ENGINE_NAMES, "Find it"]
    assert "Find it" not in state["engine_defaults"]
    assert URL not in engines.SearchMix.from_extras(ctl.profile.extras).weights
    ctl.apply_config({"extras": {"search_engines": {"Find it": 3, "Bing": 1}}})
    ctl.apply_config({"extras": {"typos": True}})
    saved = load_profile(path)
    assert saved.extras.custom_search_engines == {"Find it": URL}
    assert saved.extras.search_engines == {"Find it": 3, "Bing": 1}
    assert engines.SearchMix.from_extras(saved.extras).weights[URL] == 3
    ctl.reset_to_recommended()
    assert not ctl.profile.extras.search_engines
    ctl.upgrade_pending = {"from": "2.0.0", "to": "new"}
    ctl.resolve_upgrade(False)
    assert load_profile(path).extras.custom_search_engines == {"Find it": URL}
    assert URL not in engines.SEARCH_ENDPOINTS and "Find it" not in engines.ENGINE_NAMES


@pytest.mark.parametrize("html", [True, False])
def test_every_search_path_encodes_one_value_without_changing_other_parameters(html):
    text = "tea & café + #1? x=y/50%"
    expected = "https://find.example.org/results?src=web&term=tea+%26+caf%C3%A9+%2B+%231%3F+x%3Dy%2F50%25&lang=en"
    mix = engines.SearchMix.from_extras(_profile().extras)
    queries = SimpleNamespace(next=lambda _: (text, "test"))
    factory = engines.SearchTargetFactory(random.Random(7), [], queries, html, mix)
    identity = SimpleNamespace(id=1)
    assert factory.make(identity).url == expected
    assert factory.for_query(text, identity=identity).url == expected
    assert mix.homes[1] == URL
    assert factory._url(engines.SEARCH_ENDPOINTS[1], "a b") == (
        "https://html.duckduckgo.com/html/?q=a+b" if html else "https://duckduckgo.com/?q=a+b")
    page = '<a href="/settings">Search engine preferences</a><a href="https://example.com/">An actual search result</a>'
    assert engines.extract_result_links(page, expected) == ["https://example.com/"]


def test_runners_and_simulation_do_not_share_templates_or_home_engines(tmp_path):
    profile = _profile()
    path = str(tmp_path / "config.yaml")
    save_profile(profile, path)
    profile = load_profile(path)
    runner = Runner(profile, [], [])
    other = Runner(Profile(name="other"), [], [])
    assert URL not in other.search_mix.weights
    assert engines.pick_search_endpoint(random.Random(5), mix=runner.search_mix, home_for=1) == URL
    assert not other.search_mix.homes
    events = simulate_noise(profile, None, 1_800_000_000, 1_800_086_400)
    assert {site for _, site in events} == {HOST}


def test_custom_only_mix_waits_during_cooldown_or_at_limit_instead_of_switching_to_defaults():
    mix = engines.SearchMix.from_extras(_profile().extras)
    rng = random.Random(0)
    assert engines.cool_down_engine("https://other.org/?q=" + HOST, 60, now=1, mix=mix) is None
    assert engines.cool_down_engine(URL, 60, now=1, mix=mix) == HOST
    assert engines.pick_search_endpoint(rng, now=2, mix=mix) is None
    for _ in range(engines.MAX_SEARCHES_PER_ENGINE_PER_HOUR):
        assert engines.pick_search_endpoint(rng, now=61, mix=mix) == URL
    assert engines.pick_search_endpoint(rng, now=62, mix=mix) is None
    assert engines.pick_search_endpoint(rng, now=3662, mix=mix) == URL


def test_mixed_search_uses_only_selected_engines_even_for_a_recheck():
    extras = {**EXTRAS, "search_engines": {"Find it": 1, "Bing": 2}}
    mix = engines.SearchMix.from_extras(apply_overrides(Profile(name="mixed"), {"extras": extras}).extras)
    rng = random.Random(12)
    bing = "https://www.bing.com/search?q="
    assert engines.pick_search_endpoint(rng, now=1, avoid=bing, mix=mix) == URL
    assert engines.pick_search_endpoint(rng, now=2, avoid=URL, mix=mix) == bing
    engines.cool_down_engine(URL, 60, now=3, mix=mix)
    assert engines.pick_search_endpoint(rng, now=4, mix=mix) == bing
    assert engines.pick_search_endpoint(rng, now=5, avoid=bing, mix=mix) is None
    engines.cool_down_engine(bing, 60, now=6, mix=mix)
    assert engines.pick_search_endpoint(rng, now=7, mix=mix) is None


def test_scheduler_checks_dns_before_sending_and_rests_on_a_429(monkeypatch):
    profile = _profile()
    queries = SimpleNamespace(next=lambda _: ("green tea", "test"))
    sent = []

    def probe(lane, identity, target):
        sent.append(target.url)
        return HitResult(429)

    addresses = ["8.8.8.8", "::1"]
    monkeypatch.setattr(engines.socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", (ip, 443)) for ip in addresses])
    runner = Runner(profile, build_lanes(profile, ["tea"]), ["tea"], queries=queries, probe_fn=probe)
    assert not runner.run_once(wait=False)
    assert not sent and HOST in engines._ENGINE_COOLDOWN
    engines._ENGINE_COOLDOWN.clear()
    addresses.pop()
    runner.run_once(wait=False)
    assert sent == [URL.replace("{query}", "green+tea")]
    assert not runner.run_once(wait=False)
    assert len(sent) == 1


@pytest.mark.parametrize("custom", [
    None, [], {"": URL}, {123: URL}, {"bing": URL}, {"A": URL, "a": "https://example.net/?q={query}"},
    {"One": URL, "Two": URL + "&region=us"},
    *[{"Find": value} for value in (
        True, "http://example.org/?q={query}", "https://user:pass@example.org/?q={query}",
        "https://example.org:8443/?q={query}", "https://127.0.0.1/?q={query}", "https://[::1]/?q={query}",
        "https://test.local/?q={query}", "https://site.onion/?q={query}", "https://site.mil/?q={query}",
        "https://casino.example.org/?q={query}", "https://www.bing.com/?q={query}",
        "https://{query}.example.org/", "https://example.org/{query}", "https://example.org/?q=x#{query}",
        URL + "&q={query}", URL + "&bad={other}", URL + "&token=private", URL + "\n", URL + "\\", URL + "%xx",
        "https://example.org/login?q={query}", "https://example.org/?q=%s",
    )],
])
def test_rejects_bad_templates_instead_of_visiting_them(custom):
    with pytest.raises(ConfigError, match="custom_search_engines"):
        apply_overrides(Profile(name="bad"), {"extras": {"custom_search_engines": custom}})


@pytest.mark.parametrize("weights", [{"Unknown": 1}, {"Bing": -1}, {"Bing": float("nan")}, {"Bing": "inf"}, [1]])
def test_invalid_weights_are_rejected(weights):
    with pytest.raises(ConfigError, match="search_engines"):
        apply_overrides(Profile(name="bad"), {"extras": {"search_engines": weights}})


@pytest.mark.parametrize("valid", [True, False])
def test_startup_backs_up_and_skips_only_invalid_providers_without_widening_the_mix(tmp_path, monkeypatch, valid):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = tmp_path / "config.yaml"
    extras = {"custom_search_engines": {"Bad": URL + "&key=privatevalue", "Find it": URL},
              "search_engines": {"Bad": 2, "Removed": 1, "Find it": 3 if valid else 0}, "typos": True}
    original = yaml.safe_dump({"profile": {"extras": extras}})
    path.write_text(original, encoding="utf-8")
    ctl = Controller(str(path))
    assert ctl.profile.extras.typos and ctl.profile.extras.custom_search_engines == {"Find it": URL}
    assert ctl.profile.extras.search_engines == ({"Find it": 3} if valid else {})
    assert ctl.profile.engines["search"].enabled is valid
    messages = "\n".join(e["message"] for e in ctl.log.since(min_level="warn"))
    assert "Bad" in messages and "Removed" in messages and "privatevalue" not in messages
    ctl._save()
    backup, = tmp_path.glob("config.unreadable-*.yaml")
    assert backup.read_text(encoding="utf-8") == original
    assert load_profile(str(path)).engines["search"].enabled is valid

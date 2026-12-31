"""Named household members. Real local controller, schedulers and API, no live visits."""
import http.client
import json
import random
import threading
import time
from types import SimpleNamespace

import pytest
import yaml

from legalprivacy import engines, members
from legalprivacy.browser import BrowserTransport
from legalprivacy.config import ConfigError, Profile, apply_overrides, load_profile, profile_to_dict
from legalprivacy.controller import Controller
from legalprivacy.scheduler import Runner
from legalprivacy.transports import HitResult, Target
from legalprivacy.webui import UIServer


@pytest.fixture
def ctl(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    monkeypatch.setenv("LEGALPRIVACY_BIND", "127.0.0.1")
    c = Controller(str(tmp_path / "config.yaml"))
    c.apply_config({"name": "First", "transports": {"tor": {"enabled": False}, "clearnet": {"browser": "off"}},
                    "dns": {"mode": "system"}, "rate": {"mode": "steady", "level": 3},
                    "identity": {"ua_mode": "rotate"},
                    "extras": {"persona": "", "packages": "off", "interest_list": ["News"], "interests": True,
                               "interest_share": 1, "activity": "off", "file_transfers": False}})
    yield c
    c.stop(quitting=True)


def incoming():
    return {"app": {"port": 9555}, "profile": {
        "name": "Second", "members": [{"name": "do not copy"}],
        "contribute": {"relay": {"enabled": True, "contact": "not for import"}},
        "accounts": {"google": {"enabled": True}}, "dns": {"mode": "secure"},
        "transports": {"tor": {"control_password": "not for import"},
                       "clearnet": {"proxy": "not for import", "firefox_path": "not for import"}},
        "engines": {"search": {"wordlist": "not for import", "budget_per_day": 19}},
        "traffic": {"device": "iPhone 13", "mobile_share": 0.35, "browser": 78, "plain": 20, "onion": 2},
        "identity": {"ua_mode": "pin", "own_ua": "Example browser", "ua_refresh": "fixed"},
        "extras": {"persona": "", "interest_list": ["Birding"], "interest_salt": "second-seed",
                   "active_hours": True, "active_from": 20, "active_to": 3, "interest_rotate_days": 17,
                   "custom_interests": {"Birding": {"sites": ["ebird.org"], "queries": ["spring bird migration"]}},
                   "interests": True, "interest_share": 1, "search_engines": {"Bing": 1}, "adult": True},
        "rate": {"mode": "steady", "level": 6}}}


def add(ctl):
    before = profile_to_dict(ctl.profile)
    preview = ctl.household_action({"action": "preview", "yaml": yaml.safe_dump(incoming())})
    assert "not for import" not in json.dumps(preview)
    assert profile_to_dict(ctl.profile) == before
    ctl.household_action({"action": "save", **preview})
    return ctl.profile.members[0]["id"]


def test_two_imports_in_one_installation(ctl):
    first = incoming()
    first["profile"]["name"] = "One"
    first["profile"]["identity"]["own_ua"] = "A different browser"
    first["profile"]["extras"].update(interest_list=["News"], interest_salt="first-seed", active_to=20,
                                       active_from=6, search_engines={"Brave": 1})
    first["profile"]["rate"]["level"] = 2
    ctl.apply_config({"contribute": {"relay": {"mode": "middle", "bandwidth_rate": "3 MBytes"}}})
    relay = profile_to_dict(ctl.profile)["profile"]["contribute"]
    draft = ctl.household_action({"action": "preview", "id": "primary", "yaml": yaml.safe_dump(first)})
    ctl.household_action({"action": "save", "id": "primary", **draft})
    add(ctl)
    p = load_profile(ctl.profile_path)
    assert p.name == "One" and p.identity.own_ua == "A different browser" and p.rate.level == 2
    assert p.extras.search_engines == {"Brave": 1} and p.extras.interest_list == ["News"]
    assert p.extras.interest_salt == "first-seed" and p.extras.active_to == 20
    assert profile_to_dict(p)["profile"]["contribute"] == relay
    assert not p.transports["tor"].enabled and p.transports["clearnet"].browser == "off"
    other = members.member_profile(p, p.members[0])
    assert other.name == "Second" and other.extras.interest_list == ["Birding"]
    assert other.extras.custom_interests == p.extras.custom_interests
    assert other.extras.active_to == 3 and other.extras.interest_salt == "second-seed"


def test_import_keeps_personal_settings_but_not_credentials_or_services(ctl):
    key = add(ctl)
    ctl.apply_config({"rate": {"level": 2}})
    owner = load_profile(ctl.profile_path)
    row, = owner.members
    p = members.member_profile(owner, row)
    assert p.name == "Second" and row["id"] == key
    assert p.rate.level == 6 and owner.rate.level == 2
    assert p.extras.search_engines == {"Bing": 1} and p.engines["search"].budget_per_day == 19
    assert p.extras.interest_salt == "second-seed" and p.extras.interest_rotate_days == 17
    assert p.extras.interest_list == ["Birding"] and owner.extras.interest_list == ["News"]
    assert p.traffic.mobile_share == 0.35 and p.identity.own_ua == "Example browser"
    assert not p.relay.enabled and not p.transports["tor"].enabled and p.dns.mode == "system"
    assert not p.extras.adult and not p.members and not p.accounts["google"].enabled
    assert "not for import" not in json.dumps(profile_to_dict(owner))
    assert "custom_interests" not in row["extras"] and "Birding" in owner.extras.custom_interests
    assert "second-seed" not in str(ctl._settings_diff({}, profile_to_dict(owner)))
    assert Controller(ctl.profile_path).profile.members == owner.members


def test_edit_disable_reenable_and_remove(ctl):
    key = add(ctl)
    draft = ctl.household_action({"action": "preview", "id": key})
    draft["member"].update(name="New name", enabled=False)
    ctl.household_action({"action": "save", "id": key, **draft})
    assert ctl.profile.members[0]["name"] == "New name" and not ctl.profile.members[0]["enabled"]
    ctl.apply_config({"extras": {"household": True}})
    draft["member"]["enabled"] = True
    with pytest.raises(ConfigError, match="random household"):
        ctl.household_action({"action": "save", "id": key, **draft})
    ctl.apply_config({"extras": {"household": False}})
    ctl.household_action({"action": "save", "id": key, **draft})
    assert ctl.profile.members[0]["id"] == key
    ctl.household_action({"action": "remove", "id": key})
    assert not load_profile(ctl.profile_path).members and "Birding" in ctl.profile.extras.custom_interests


def test_name_limit_import_conflict_and_invalid_fields_are_atomic(ctl):
    key = add(ctl)
    before = profile_to_dict(ctl.profile)
    for invalid in [{"name": "first"}, {"name": "Second"}, {"name": ""},
                    {"name": "Third", "traffic": {"plain": float("inf")}},
                    {"name": "Third", "extras": {"interest_list": ["Unknown"]}}]:
        with pytest.raises(ConfigError):
            ctl.household_action({"action": "save", "member": invalid})
    bad = incoming()
    bad["profile"]["extras"]["custom_interests"]["Birding"]["sites"] = ["example.org"]
    with pytest.raises(ConfigError, match="shared library"):
        ctl.household_action({"action": "preview", "yaml": yaml.safe_dump(bad)})
    for value in ["broken: [", "profile: &x {identity: *x}", "!!python/object:bad {}", "x" * 750001]:
        with pytest.raises(ConfigError):
            ctl.household_action({"action": "preview", "yaml": value})
    assert profile_to_dict(ctl.profile) == before
    for name in ("Third", "Fourth", "Fifth"):
        ctl.household_action({"action": "save", "member": {"name": name}})
    with pytest.raises(ConfigError):
        ctl.household_action({"action": "save", "member": {"name": "Sixth"}})
    for invalid in ["../cookies", key]:
        with pytest.raises(ConfigError):
            apply_overrides(Profile(name="test"), {"members": [{"name": "One", "id": key},
                                                                {"name": "Two", "id": invalid}]})


def test_two_schedulers_run_at_once_and_restart_with_separate_budgets(ctl, monkeypatch):
    key = add(ctl)
    entered = {n: threading.Event() for n in ("First", "Second")}
    # Keep a real lane thread busy in each runner. Never start a transport or send a request.
    def visit(r, lane):
        entered[r.profile.name].set()
        r.stop_event.wait(15)
    monkeypatch.setattr(Runner, "_lane_loop_body", visit)
    monkeypatch.setattr(Runner, "_start_side_streams", lambda r: None)
    ctl.start()
    assert all(e.wait(4) for e in entered.values())
    a, b = ctl._people()
    assert a.stop_event is b.stop_event and a.lanes[0].transport is not b.lanes[0].transport
    assert a.dns_plan is b.dns_plan and a.guard is b.guard
    assert a.domains.interests.active() == ["News"] and b.queries.interests.query() == "spring bird migration"
    assert b._entry_for_next_identity()["ua"] == "Example browser"
    assert a.rate is not b.rate and a.search_mix is not b.search_mix
    assert not b._active_hour(12) and b._active_hour(2) and a._active_hour(12)
    b.lanes[0].hits_total = 3
    b.bytes_today = 123
    b._record_hit(b.lanes[0], "search", None, Target("https://example.org"), HitResult(200))
    assert ctl.hits()[-1]["member"] == "Second"
    state = ctl.state()
    assert state["household"][1]["hits"] == 3 and state["lanes"][0]["hits"] == 3
    assert state["bytes_today"] == 123 and not a.bytes_today
    a._set_current(a.lanes[0], {"started": 10})
    b._set_current(b.lanes[0], {"started": 11})
    assert ctl.state()["current"]["member"] == "Second"
    ctl.pause(True)
    assert b.paused
    ctl.pause(False)
    assert not b.paused
    ctl.apply_config({"extras": {"daily_data_mb": 0.0001}})
    ctl.reapply()
    new = ctl.runner.members[key]
    assert new is not b and new.bytes_today == 123 and new._data_capped() and ctl.runner._data_capped()
    assert a.stop_event.is_set() and not any(t.is_alive() for t in b._lane_threads)
    ctl.stop()
    assert not ctl.running and new.stop_event.is_set()


def test_each_person_measures_their_own_loaded_pages_not_the_combined_log(ctl, monkeypatch):
    add(ctl)
    monkeypatch.setattr(engines, "_ENGINE_HITS", {})
    monkeypatch.setattr(engines, "_ENGINE_COOLDOWN", {})
    monkeypatch.setattr(Runner, "run_forever", lambda r: r.stop_event.wait(15))
    ctl.start()
    a, b = ctl._people()
    for r in (a, b):
        r.guard = None
        r.profile.extras.geoban = False
        r.probe_fn = lambda *_: HitResult(200, "private response")
    first = SimpleNamespace(id=1, mobile=False)
    second = SimpleNamespace(id=1, mobile=True)
    visit = engines.CrawlTargetFactory(random.Random(1), [], domains=a.domains).make(first)
    assert a._run_once_lane(a.lanes[0], "crawl", visit, first, None, wait=False)
    search = b._make_target(b.lanes[0], "search", second)
    assert b._run_once_lane(b.lanes[0], "search", search, second, None, wait=False)
    assert [h["member"] for h in ctl.hits()] == ["First", "Second"]
    b._record_hit(b.lanes[0], "search", first, search, HitResult(503))
    a.adopt_hits([{"ok": True, "url": "test visit"}] * a.hit_log.maxlen)
    one, two = ctl.state()["household"]
    assert one["today"]["themes"] == {"News": 1} and not one["today"]["searches"]
    assert two["today"]["themes"] == {"Birding": 1} and two["today"]["searches"] == {"Bing": 1}
    assert one["today"]["devices"] == {"Desktop": 1, "Mobile": 0}
    assert two["today"]["devices"] == {"Desktop": 0, "Mobile": 1}
    for row in (one, two):
        assert row["today"]["pages"] == {"Browser": 0, "Plain": 1, "Tor": 0}
        assert row["hits"] == sum(row["today"]["hourly"]) == 1
        assert row["bytes"] == len("private response")
        assert row["today"]["theme_share"] == 1 and row["active"] == list(row["today"]["themes"])
    assert not any(s in json.dumps([one, two]) for s in (visit.url, search.url, "migration", "private response"))
    ctl.reapply()
    assert ctl.state()["household"] == [one, two]
    ctl.stop()
    assert all(p["today"] is None for p in ctl.state()["household"])


def test_theme_stays_with_the_draw_when_two_themes_use_the_same_site_and_search(ctl, monkeypatch):
    monkeypatch.setattr(engines, "_ENGINE_HITS", {})
    monkeypatch.setattr(engines, "_ENGINE_COOLDOWN", {})
    monkeypatch.setattr(engines, "RECHECK_CHANCE", 1.0)
    common = {"sites": ["ebird.org"], "queries": ["spring bird migration"]}
    ctl.apply_config({"extras": {"interest_list": ["Birding", "Spring"], "interest_active": 1,
                                 "custom_interests": {"Birding": common, "Spring": common}}})
    pool = ctl._domain_pool(random)
    source = ctl._query_source([])
    source.interests.active = pool.interests.active = lambda: ["Spring"]
    crawl = engines.CrawlTargetFactory(random.Random(3), [], domains=pool)
    search = engines.SearchTargetFactory(random.Random(4), [], queries=source,
                                         mix=engines.SearchMix.from_extras(ctl.profile.extras))
    who = SimpleNamespace(id=1)
    page, query = crawl.make(who), search.make(who)
    source.interests.active = pool.interests.active = lambda: ["Birding"]
    assert crawl.make(who).theme == "Birding"
    assert page.theme == query.theme == search.make(who).theme == "Spring"


def test_only_successful_pages_get_a_mix_and_only_searches_get_an_engine(ctl, monkeypatch):
    ctl.profile.extras.custom_search_engines = {"Find it": "https://find.example.org/?q={query}"}
    r = Runner(ctl.profile, [], [])
    web = SimpleNamespace(name="clearnet", transport=SimpleNamespace(is_browser=True))
    tor = SimpleNamespace(name="tor", transport=web.transport)
    ident = SimpleNamespace(id=1, mobile=True)
    ok = HitResult(200)
    first = r._record_hit(web, "search", ident, Target("https://html.duckduckgo.com/html/?q=secret",
                                                      role="search", theme="News"), ok)
    r._record_hit(web, "search", ident, Target("https://find.example.org/?q=private", role="search"), ok)
    r._record_hit(web, "search", ident, Target("https://site.example.org/", role="result", theme="News"), ok)
    r._record_hit(tor, "onion", ident, Target("http://hidden.onion/"), ok)
    r._record_hit(tor, "onion", ident, Target("http://hidden.onion/file", kind="download"), ok)
    monkeypatch.setattr(engines.DnsNoise, "resolve_system", lambda *a, **kw: True)
    monkeypatch.setattr(r, "_dns_burst", lambda *_: ["one.example", "two.example"])
    dns = Target("dns://system/domain.example", kind="dns")
    r._record_hit(web, "dns", None, dns, r._dns_probe(dns))
    r._record_hit(web, "dns", None, dns, HitResult(None))
    data = r.activity_today()
    assert data["hourly"][time.localtime(first["ts"]).tm_hour] >= 1 and sum(data["hourly"]) == 6
    assert data["dns"] == 3
    assert data["pages"] == {"Browser": 3, "Plain": 0, "Tor": 1}
    assert data["devices"] == {"Desktop": 0, "Mobile": 3}
    assert data["themes"] == {"News": 2} and data["searches"] == {"DuckDuckGo": 1, "Find it": 1}
    assert not any(s in json.dumps(data) for s in ("example", "private", "secret", "hidden"))
    assert "theme" not in first  # no extra detail in Requests or optional history
    r.reset_budgets()
    assert not sum(r.activity_today()["hourly"]) and not r.activity_today()["themes"]
    r._record_hit(web, "crawl", ident, Target("https://site.example.org/"), ok)
    r.forget_history()
    r._record_hit(web, "crawl", ident, Target("https://site.example.org/"), ok)
    assert not sum(r.activity_today()["hourly"]) and data["dns"] == 3


def test_former_member_data_still_counts_against_the_cap_but_not_as_the_first_person(ctl):
    a, b = Runner(ctl.profile, [], []), Runner(ctl.profile, [], [])
    a.members["guest"] = b
    a.bytes_today, b.bytes_today = 15, 100
    ctl.profile.extras.daily_data_mb = 0.0001
    for _ in range(2):
        new = Runner(ctl.profile, [], [])
        new.carry_over(a)
        assert new._data_capped() and new.personal_bytes == 15
        a = new
    a.reset_budgets()
    assert not a._data_capped() and not a.personal_bytes


def test_member_jars_never_share_a_path_or_an_identity(ctl, monkeypatch):
    key = add(ctl)
    monkeypatch.setattr(ctl, "browser_info", lambda: {"active": True, "detail": "/mock/chrome"})
    monkeypatch.setattr("legalprivacy.browser.playwright_problem", lambda: "")
    p = members.member_profile(ctl.profile, ctl.profile.members[0])
    p.transports["clearnet"].browser_engine = "chromium"
    stop = threading.Event()
    first = BrowserTransport(executable="mock")
    second = ctl._own_browsers_transport(stop, member_id=key, profile=p)
    assert second._jar(False).parent.name == key
    assert len({t._jar(m) for t in [first, second] for m in [True, False]}) == 4
    assert second._contexts is not first._contexts


def test_two_chromium_sessions_keep_different_cookies_across_a_restart(ctl, monkeypatch):
    from legalprivacy.browser import browser_support

    if not browser_support()[0]:
        pytest.skip("no Chromium and Playwright")
    key = add(ctl)
    ctl.apply_config({"transports": {"clearnet": {"browser": "on", "browser_engine": "chromium",
                                                    "cookie_hours": 1, "browser_window": "hidden"}},
                      "identity": {"ua_mode": "pin", "own_ua": "First browser", "ua_refresh": "fixed"}})
    ready = threading.Barrier(3, timeout=30)
    values, errors = {}, []
    url = "http://127.0.0.1/"
    # Exercise the actual lane thread, identity, Chromium context and storage. No external pages.
    def local(r, lane):
        if lane.name != "clearnet":
            return
        try:
            identity, _ = r._identity_pacer_for(lane)
            browser = lane.transport
            browser._ensure()
            context = browser._session(identity)["ctx"]
            cookies = [v["value"] for v in context.cookies(url) if v["name"] == "example"]
            values[r.profile.name] = cookies
            context.add_cookies([{"url": url, "name": "example", "value": r.profile.name}])
            ready.wait()
            r.stop_event.wait(30)
        except Exception as exc:
            errors.append(exc)
            ready.abort()

    monkeypatch.setattr(Runner, "_lane_loop_body", local)
    monkeypatch.setattr(Runner, "_start_side_streams", lambda r: None)
    for expected in ({"First": [], "Second": []}, {"First": ["First"], "Second": ["Second"]}):
        values.clear()
        ctl.start()
        try:
            ready.wait()
        except threading.BrokenBarrierError:
            if errors:
                raise errors[0] from None
            raise
        assert values == expected
        ctl.stop()
        assert not errors and key in ctl.runner.members
    a, b = ctl._people()
    first = a.lanes[0].transport._jar(False)
    second = b.lanes[0].transport._jar(False)
    assert first.exists() and second.exists()
    ctl.household_action({"action": "remove", "id": key})
    assert first.exists() and not second.exists()


def test_household_web_form_previews_and_applies_a_profile(ctl, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    from legalprivacy.browser import find_browser
    exe = find_browser()
    if not exe:
        pytest.skip("no Chrome/Chromium found")
    server = UIServer(ctl, port=0)
    threading.Thread(target=server.httpd.serve_forever, daemon=True).start()
    try:
        with pw.sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=exe)
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(8000)
            page.goto(server.url)
            page.wait_for_function("() => !!document.querySelector('#memberList button')")
            page.eval_on_selector("button[data-t=set]", "e => e.click()")
            page.locator("#memberFile").set_input_files({
                "name": "config.yaml", "mimeType": "text/plain", "buffer": yaml.safe_dump(incoming()).encode()})
            name = page.locator('#memberFields [data-field="name"]')
            assert name.input_value() == "Second" and not ctl.profile.members
            name.fill("Another <person>")
            page.locator("#memberSave").click()
            page.wait_for_function("() => document.querySelector('#memberList').textContent.includes('Another <person>')")
            assert not page.locator("#memberList person").count()
            row, = ctl.profile.members
            assert row["rate"]["level"] == 6 and row["extras"]["interest_list"] == ["Birding"]
            assert row["extras"]["search_engines"] == {"Bing": 1}
            monkeypatch.setattr(Runner, "run_forever", lambda r: r.stop_event.wait(30))
            ctl.start()
            page.eval_on_selector("button[data-t=dash]", "e => e.click()")
            page.locator("#memberSummary summary").click()
            b = ctl.runner.members[row["id"]]
            target = Target("https://www.bing.com/search?q=private", role="search", theme="Birding")
            b._record_hit(b.lanes[0], "search", SimpleNamespace(id=1, mobile=True), target, HitResult(200))
            page.wait_for_function("() => document.querySelector('#memberActivity').textContent.includes('Bing 1')")
            cards = page.locator("#memberActivity article")
            assert cards.nth(1).is_visible() and "Birding 1 (100%)" in cards.nth(1).inner_text()
            assert "Birding" not in cards.first.inner_text() and "private" not in cards.nth(1).inner_text()
            assert not page.locator("#memberSummary person").count()
            assert cards.nth(1).locator(".memberHours span").count() == 24
            page.eval_on_selector("button[data-t=set]", "e => e.click()")
            page.locator("#memberList button").nth(1).click()
            page.locator('#memberFields [data-field="enabled"]').uncheck()
            page.locator("#memberSave").click()
            page.wait_for_function("() => document.querySelector('#memberList').textContent.includes('Off')")
            assert not ctl.profile.members[0]["enabled"] and not errors
            browser.close()
    finally:
        server.httpd.shutdown()
        server.httpd.server_close()


def test_only_authenticated_dashboard_can_import(ctl):
    server = UIServer(ctl, port=0)
    thread = threading.Thread(target=server.httpd.serve_forever, daemon=True)
    thread.start()
    def send(body, token):
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
        try:
            conn.request("POST", "/api/household", json.dumps(body), {"X-Token": token})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()
    try:
        body = {"action": "preview", "yaml": yaml.safe_dump(incoming())}
        assert send(body, "wrong")[0] == 401
        code, draft = send(body, server.token)
        assert code == 200 and "not for import" not in json.dumps(draft)
        assert send({"action": "save", **draft}, server.token)[0] == 200
        assert ctl.state()["household"][1]["state"] == "Stopped"
        assert send({"action": "save", **draft}, server.token)[0] == 400
    finally:
        server.httpd.shutdown()
        server.httpd.server_close()
        thread.join(2)

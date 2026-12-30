"""Release timing and Settings, with a fixed offline browser catalog."""
import random
from datetime import date, datetime

import pytest

from legalprivacy import gui_fields, ua_catalog, useragents
from legalprivacy.config import ConfigError, IdentityConfig, Profile, apply_overrides, load_profile
from legalprivacy.controller import Controller
from legalprivacy.identity import headers_for, make_identity
from legalprivacy.ua_refresh import version_for

MAC = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/156.0.0.0 Safari/537.36")


@pytest.fixture(autouse=True)
def catalog(monkeypatch):
    releases = [(161, "2026-04-01", 1), (160, "2026-03-10", 1), (159, "2026-02-14", 1),
                (158, "2026-02-01", 1), (157, "2026-01-20", 1), (156, "2026-01-01", 1)]
    for name in ("CHROME", "CHROMIUM", "FIREFOX"):
        monkeypatch.setattr(ua_catalog, name, releases)
    monkeypatch.setattr(useragents, "IOS_SAFARI", [("26.1", "18_6_2", "2026-02", 1), ("26.0", "18_6", "2026-01", 1)])


@pytest.mark.parametrize("mode", ["mix", "pin"])
def test_refresh_waits_from_release_day_and_only_changes_new_identities(mode, monkeypatch):
    monkeypatch.setattr(useragents.sys, "platform", "linux")
    cfg = IdentityConfig(ua_mode=mode, own_ua=MAC, ua_own_share=1, ua_refresh="catalog", ua_delay_days=5)
    now = datetime(2026, 3, 14, 23, 59)
    rng = random.Random(4)
    chooser = useragents.UaChooser(rng, cfg, clock=lambda: now.timestamp())
    before = chooser.choose()
    assert before["ua"] == MAC.replace("156", "159")
    assert "2026-03-15" in version_for(MAC, "catalog", 5, now.date())[1]
    now = datetime(2026, 3, 15)
    after = chooser.choose()
    assert after["ua"] == MAC.replace("156", "160") and after["own"] and after["platform"] == "macOS"
    assert before["ua"] == MAC.replace("156", "159") and cfg.own_ua == MAC
    identity = make_identity(rng, 1, ["test"], entry=after)
    headers = headers_for(identity)
    assert headers["User-Agent"] == after["ua"] and '"Chromium";v="160"' in headers["Sec-CH-UA"]


def test_age_warnings_use_released_versions_and_do_not_downgrade_or_guess():
    today = date(2026, 3, 10)
    for major, label in [(156, "Outdated"), (157, "Aging"), (158, "Aging"), (159, "Current"), (160, "Current")]:
        ua = MAC.replace("156", str(major))
        saved, note = version_for(ua, "fixed", 0, today)
        assert saved == ua and note.startswith(label)
    assert version_for(MAC, "catalog", 0, today)[0] == MAC.replace("156", "160")
    newer = MAC.replace("156", "170")
    assert version_for(newer, "catalog", 0, today)[0] == newer
    for ua in [MAC + " Edg/156.0.0.0", MAC + " OPR/120", "unknown"]:
        assert version_for(ua, "catalog", 0, today)[0] == ua


@pytest.mark.parametrize("group", ["desktop-chromium", "desktop-firefox", "mobile-chrome"])
def test_a_pin_keeps_its_family_system_and_device(group):
    rows = useragents.build_pool()[group]
    old = next(r for r in rows if "156.0" in r["ua"])
    cfg = IdentityConfig(ua_mode="pin", ua_pin=old["id"], ua_refresh="catalog", ua_delay_days=0)
    pick = useragents.UaChooser(random.Random(), cfg, clock=lambda: datetime(2026, 3, 10).timestamp()).choose()
    assert pick["ua"] == old["ua"].replace("156.0", "160.0")
    assert pick["platform"] == old["platform"] and pick["persona"] == group
    assert cfg.ua_pin == old["id"] and pick["id"] == useragents.ua_id(pick["ua"])
    if old["mobile"]:
        assert pick["device"] == "Pixel 7"


def test_catalog_updates_leave_random_entries_alone_and_warn_when_a_pin_is_missing(monkeypatch):
    cfg = IdentityConfig(ua_mode="rotate", ua_refresh="catalog", ua_delay_days=0)
    old = useragents.entry_from_ua(MAC)
    monkeypatch.setattr(useragents, "sample_entry", lambda *args: old)
    assert useragents.UaChooser(random.Random(), cfg).choose() is old
    ctl = Controller.__new__(Controller)
    ctl.profile = Profile(name="test")
    ctl.profile.identity = cfg
    cfg.ua_mode, cfg.ua_pin = "pin", "not-in-the-library"
    assert "no longer in the library" in ctl.ua_version_note()


def test_iphone_uses_the_end_of_the_release_month_and_catalog_os_token():
    old = useragents.iphone_safari_ua("26.0", "18_6")
    assert version_for(old, "catalog", 5, date(2026, 3, 4))[0] == old
    assert version_for(old, "catalog", 5, date(2026, 3, 5))[0] == useragents.iphone_safari_ua("26.1", "18_6_2")


def test_saved_settings_and_both_dashboards_agree(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = str(tmp_path / "p.yaml")
    ctl = Controller(path)
    assert ctl.ua_state()["ua_refresh"] == "installed"
    state = ctl.ua_save({"ua_mode": "pin", "ua_pin": "own", "own_ua": MAC, "ua_refresh": "catalog", "ua_delay_days": 0})
    assert state["ua_note"] == ctl.state()["ua_note"] and state["ua_delay_days"] == 0
    values = gui_fields.profile_values(load_profile(path), ctl.app)
    assert values["ua_refresh"] == "catalog" and values["ua_delay_days"] == 0
    ident = gui_fields.build_config_payload({"ua_refresh": "fixed", "ua_delay_days": 5})["identity"]
    assert ident == {"ua_refresh": "fixed", "ua_delay_days": 5}
    monkeypatch.setattr(ctl, "browser_info", lambda: pytest.fail("installed version bypassed the selected policy"))
    ctl._learn_own_ua()
    apply_overrides(ctl.profile, {"identity": ident})
    ctl._learn_own_ua()
    assert useragents.UaChooser(random.Random(), ctl.profile.identity).choose()["ua"] == MAC


@pytest.mark.parametrize("bad", [-1, 366, 1.5, True, "5", None])
def test_delay_must_be_a_whole_number_of_days(bad):
    with pytest.raises(ConfigError, match="ua_delay_days"):
        apply_overrides(Profile(name="test"), {"identity": {"ua_delay_days": bad}})

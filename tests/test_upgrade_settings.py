"""After an update the app asks once: keep the settings, or start from the new defaults. History and own data stay."""
import threading
from pathlib import Path

import yaml

from legalprivacy import __version__, controller as controller_mod, webui
from legalprivacy.controller import Controller


def _old_install(tmp_path, monkeypatch, version="2.0.0"):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = tmp_path / "config.yaml"
    c = Controller(str(path))
    c.apply_config({"extras": {"duck_chat": False, "typos": True},
                    "mylist": {"sites": ["example.org"], "weights": {"example.org": 7}},
                    "transports": {"tor": {"bridges": ["obfs4 198.51.100.7:443 " + "A" * 40 + " cert=x iat-mode=0"]}}})
    c.app["ml_history"] = [{"at": 1, "score": 0.5}]
    c.app["autostart"] = False
    c._save()
    d = yaml.safe_load(path.read_text())
    d["app"]["settings_version"] = version
    path.write_text(yaml.safe_dump(d))
    return path


def test_upgrading_keeps_rotating_interests_and_only_the_selected_themes(tmp_path, monkeypatch):
    from legalprivacy.interests import Interests

    path = _old_install(tmp_path, monkeypatch)
    saved = yaml.safe_load(path.read_text())
    del saved["app"]["migrated_defaults_v3"]
    themes = ["News", "Data science"]
    saved["profile"]["extras"].update(persona="", interests=True, interest_list=themes, persona_share=0.9)
    path.write_text(yaml.safe_dump(saved))

    ctl = Controller(str(path))
    assert ctl.profile.extras.persona_share == 0.8  # the other old defaults still move
    assert ctl.profile.extras.persona == ""
    assert ctl.profile.extras.interest_list == themes
    ctl.resolve_upgrade(True)

    reloaded = Controller(str(path))
    assert reloaded.app["migrated_defaults_v3"] is True
    rotation = reloaded._interests()
    assert isinstance(rotation, Interests)
    assert rotation.allowed == themes


def test_an_update_reset_cannot_turn_the_relay_back_on(tmp_path, monkeypatch):
    path = _old_install(tmp_path, monkeypatch)
    saved = yaml.safe_load(path.read_text())
    saved["profile"]["contribute"]["relay"].update(enabled=False, autostart=False, acknowledged=False)
    path.write_text(yaml.safe_dump(saved))
    c = Controller(str(path))
    assert c.resolve_upgrade(False)["ok"]
    relay = Controller(str(path)).profile.relay
    assert not relay.enabled and not relay.autostart and not relay.acknowledged


def test_a_fresh_install_asks_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    c = Controller(str(tmp_path / "config.yaml"))
    assert c.upgrade_pending is None and c.state()["upgrade"] is None
    c._save()
    assert Controller(str(tmp_path / "config.yaml")).upgrade_pending is None


def test_an_update_asks_and_keeping_changes_nothing(tmp_path, monkeypatch):
    path = _old_install(tmp_path, monkeypatch)
    c = Controller(str(path))
    assert c.upgrade_pending == {"from": "2.0.0", "to": controller_mod.build_id()} and c.state()["upgrade"]["from"] == "2.0.0"
    c._save()                                                         # an autosave meanwhile does not answer it
    assert Controller(str(path)).upgrade_pending is not None
    r = c.resolve_upgrade(True)
    assert r["kept"] and c.profile.extras.typos is True and c.profile.extras.duck_chat is False
    assert Controller(str(path)).upgrade_pending is None              # asked once


def test_starting_from_the_defaults_keeps_history_and_your_own_data_and_backs_up_the_rest(tmp_path, monkeypatch):
    path = _old_install(tmp_path, monkeypatch)
    c = Controller(str(path))
    nick = c.profile.relay.nickname
    r = c.resolve_upgrade(False)
    p = c.profile
    assert p.extras.typos is False and p.extras.duck_chat is True                   # options: defaults again
    assert p.mylist.sites == ["example.org"] and p.mylist.weights == {"example.org": 7}
    assert p.transports["tor"].bridges and p.relay.nickname == nick
    assert c.app["ml_history"] == [{"at": 1, "score": 0.5}]                         # history stays
    backup = Path(r["backup"])
    assert backup.exists() and yaml.safe_load(backup.read_text())["profile"]["extras"]["typos"] is True
    again = Controller(str(path))
    assert again.upgrade_pending is None and again.profile.extras.typos is False


def test_with_no_answer_the_defaults_are_used_and_everything_starts(tmp_path, monkeypatch):
    path = _old_install(tmp_path, monkeypatch)
    c = Controller(str(path))
    started = threading.Event()
    monkeypatch.setattr(webui, "UPGRADE_ANSWER_WAIT", 0.05)
    monkeypatch.setattr(webui, "_start_rest", lambda ctl: started.set())
    monkeypatch.setattr(c, "_start_feed_timer", lambda: None)
    c.app["observe"] = False
    webui.start_services(c)
    assert started.wait(5) and c.upgrade_pending is None and c.profile.extras.typos is False      # back to defaults
    assert c.profile.mylist.sites == ["example.org"]                                              # your list stays


def test_keep_my_settings_on_update_skips_the_question(tmp_path, monkeypatch):
    path = _old_install(tmp_path, monkeypatch)
    d = yaml.safe_load(path.read_text())
    d["app"]["keep_settings_on_update"] = True
    path.write_text(yaml.safe_dump(d))
    c = Controller(str(path))
    assert c.upgrade_pending is None and c.profile.extras.typos is True
    c._save()
    assert yaml.safe_load(path.read_text())["app"]["settings_version"] == controller_mod.build_id()


def test_a_git_pull_counts_as_an_update(tmp_path, monkeypatch):
    monkeypatch.setattr(controller_mod, "build_id", lambda: __version__ + "+abc1234")
    path = _old_install(tmp_path, monkeypatch, version=__version__ + "+0000000")
    assert Controller(str(path)).upgrade_pending == {"from": __version__ + "+0000000", "to": __version__ + "+abc1234"}


def test_reset_all_turns_tor_dns_off(tmp_path, monkeypatch):
    from legalprivacy.controller import TOR_DNS_ACK
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    c = Controller(str(tmp_path / "config.yaml"))
    c.apply_config({"transports": {"tor": {"dns_port": 19053, "dns_ack": TOR_DNS_ACK}}, "extras": {"typos": True}})
    c.reset_to_recommended()
    assert c.profile.transports["tor"].dns_port == 0 and c.profile.extras.typos is False


def test_an_answer_releases_what_was_held_back(tmp_path, monkeypatch):
    path = _old_install(tmp_path, monkeypatch)
    c = Controller(str(path))
    calls = []
    c._deferred_start = lambda: calls.append(1)
    c.resolve_upgrade(False)
    c.resolve_upgrade(True)                                  # a late second answer (the timer) does nothing
    assert calls == [1]


def test_switching_duck_chat_off_now_sticks_across_restarts(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = tmp_path / "config.yaml"
    c = Controller(str(path))
    c.apply_config({"extras": {"duck_chat": False}})
    assert "migrated_defaults_v4" in controller_mod.APP_DEFAULTS
    assert Controller(str(path)).profile.extras.duck_chat is False


def test_duck_chat_is_moved_on_once_and_then_stays_as_you_set_it():
    from legalprivacy.config import Profile
    from legalprivacy.controller import move_old_defaults_v8, move_old_defaults_v9
    p = Profile(name="d")
    p.extras.duck_chat = False
    assert move_old_defaults_v8(p) == [] and p.extras.duck_chat is False   # the old force-off is retired
    assert move_old_defaults_v9(p) and p.extras.duck_chat is True
    p.extras.duck_chat = False                                   # switched off again by you: the move does not run again
    assert p.extras.duck_chat is False


def _old_install_with_v9_pending(tmp_path, monkeypatch):
    """An install from before the duck.ai move: duck.ai chats off, the v9 flag not yet set, old build."""
    path = _old_install(tmp_path, monkeypatch)
    d = yaml.safe_load(path.read_text())
    d["app"]["migrated_defaults_v9"] = False
    path.write_text(yaml.safe_dump(d))
    return path


def _log_text(c):
    return "\n".join(e["message"] for e in c.log.since(0))


def test_a_packaged_copy_build_id_changes_with_the_release_file(tmp_path, monkeypatch):
    import hashlib
    from pathlib import Path as _Path
    from legalprivacy import updatecheck
    monkeypatch.setattr(updatecheck, "local_commit", lambda *a, **k: None)   # no .git: a packaged copy
    controller_mod.build_id.cache_clear()
    try:
        h = hashlib.sha256((_Path(controller_mod.__file__).with_name("__init__.py")).read_bytes()).hexdigest()[:7]
        assert controller_mod.build_id() == f"{__version__}+rel-{h}" and controller_mod.build_id() != __version__
        monkeypatch.setattr(updatecheck, "local_commit", lambda *a, **k: "abc1234" + "0" * 33)
        controller_mod.build_id.cache_clear()
        assert controller_mod.build_id() == f"{__version__}+abc1234"        # a git checkout still uses the commit
    finally:
        controller_mod.build_id.cache_clear()


def test_a_packaged_copy_update_asks(tmp_path, monkeypatch):
    from legalprivacy import updatecheck
    monkeypatch.setattr(updatecheck, "local_commit", lambda *a, **k: None)   # no .git: a packaged copy
    controller_mod.build_id.cache_clear()
    try:
        path = _old_install(tmp_path, monkeypatch, version="2.26.2")        # saved by the previous release
        c = Controller(str(path))
        assert c.upgrade_pending == {"from": "2.26.2", "to": controller_mod.build_id()}
        assert c.state()["settings_version"] == "2.26.2"                    # and the dashboard can see it
        assert "Updated from 2.26.2" in _log_text(c) and "asking whether to keep" in _log_text(c)
    finally:
        controller_mod.build_id.cache_clear()


def test_duck_chat_move_waits_for_the_upgrade_answer(tmp_path, monkeypatch):
    path = _old_install_with_v9_pending(tmp_path, monkeypatch)
    c = Controller(str(path))
    assert c.upgrade_pending is not None and c.profile.extras.duck_chat is False   # not moved yet: no silent change
    assert "UPGRADE CHANGE" not in _log_text(c)
    assert c.resolve_upgrade(True)["kept"] and c.profile.extras.duck_chat is True
    assert "UPGRADE CHANGE" in _log_text(c) and "chat noise on duck.ai" in _log_text(c)
    again = Controller(str(path))
    assert again.upgrade_pending is None and again.profile.extras.duck_chat is True


def test_duck_chat_move_does_not_run_when_you_reset(tmp_path, monkeypatch):
    path = _old_install_with_v9_pending(tmp_path, monkeypatch)
    c = Controller(str(path))
    assert c.resolve_upgrade(False)["kept"] is False
    assert c.profile.extras.duck_chat is True                   # the fresh defaults have it on already
    assert "UPGRADE CHANGE" not in _log_text(c)
    assert yaml.safe_load(path.read_text())["app"]["migrated_defaults_v9"] is True


def test_keep_my_settings_on_update_still_moves_duck_chat_on(tmp_path, monkeypatch):
    path = _old_install_with_v9_pending(tmp_path, monkeypatch)
    d = yaml.safe_load(path.read_text())
    d["app"]["keep_settings_on_update"] = True
    path.write_text(yaml.safe_dump(d))
    c = Controller(str(path))
    assert c.upgrade_pending is None and c.profile.extras.duck_chat is True
    assert "UPGRADE CHANGE" in _log_text(c)


def test_startup_log_says_plainly_when_there_is_no_update(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    first = Controller(str(tmp_path / "config.yaml"))           # first run: nothing to ask
    first._save()                                               # so the next start is a restart, not a first run
    c = Controller(str(tmp_path / "config.yaml"))
    assert c.upgrade_pending is None
    assert "No update: your settings were saved by this copy" in _log_text(c)
    assert c.state()["settings_version"] == controller_mod.build_id()

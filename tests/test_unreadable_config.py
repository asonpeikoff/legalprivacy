"""A settings file with a mistake in it is copied before the defaults are saved over it."""
import os

import pytest
import yaml

from legalprivacy.controller import Controller


def _copies(tmp_path):
    return sorted(tmp_path.glob("config.unreadable-*.yaml"))


@pytest.mark.parametrize("bad", [
    b"profile:\n  extras:\n    interest_list: [No such theme]\n",       # a value the app refuses
    b"profile:\n  extras: [unclosed\n",                                  # not YAML
    b"profile:\r\n  name: \xff\xfe\r\n",                                 # not UTF-8
])
def test_a_config_that_cannot_be_read_is_kept_before_it_is_replaced(tmp_path, monkeypatch, bad):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = tmp_path / "config.yaml"
    path.write_bytes(bad)
    ctl = Controller(str(path))
    ctl.apply_config({"extras": {"typos": True}})
    assert path.read_bytes() != bad                       # the save did replace it
    (copy,) = _copies(tmp_path)
    assert copy.read_bytes() == bad
    if os.name == "posix":
        assert copy.stat().st_mode & 0o777 == 0o600
    assert any(copy.name in e["message"] for e in ctl.log.since(0))


def test_the_same_mistake_is_copied_once_and_a_good_file_never(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    path = tmp_path / "config.yaml"
    bad = b"profile:\n  extras:\n    interest_list: [No such theme]\n"
    for _ in range(2):
        path.write_bytes(bad)
        Controller(str(path))
    assert len(_copies(tmp_path)) == 1

    ctl = Controller(str(path))
    ctl.apply_config({"extras": {"typos": True}})
    for old in _copies(tmp_path):
        old.unlink()
    assert yaml.safe_load(path.read_text(encoding="utf-8"))
    Controller(str(path))
    assert not _copies(tmp_path)

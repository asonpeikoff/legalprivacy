"""The settings folder moves from its pre-rename name to the new one, once, with the old folder left as a backup."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import legalprivacy.paths as paths  # noqa: E402
from legalprivacy.paths import app_dir  # noqa: E402


@pytest.fixture
def home(monkeypatch, tmp_path):
    """A home folder with no explicit app folder, so app_dir() uses ~/.legalprivacy / ~/.noisycricket."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("LEGALPRIVACY_HOME", raising=False)
    monkeypatch.delenv("CRICKET_HOME", raising=False)
    return tmp_path


def test_an_old_folder_moves_to_the_new_name_and_stays_as_a_backup(home):
    old = home / ".noisycricket"
    (old / "tor").mkdir(parents=True)
    (old / "config.yaml").write_text("level: 5\n", encoding="utf-8")
    (old / "tor" / "state").write_text("tor-state\n", encoding="utf-8")
    assert app_dir() == home / ".legalprivacy"
    assert (home / ".legalprivacy" / "config.yaml").read_text(encoding="utf-8") == "level: 5\n"
    assert (home / ".legalprivacy" / "tor" / "state").read_text(encoding="utf-8") == "tor-state\n"
    assert (old / "config.yaml").read_text(encoding="utf-8") == "level: 5\n"   # the backup stays behind
    assert app_dir() == home / ".legalprivacy"          # second start: already moved in, nothing to do


def test_a_new_folder_is_used_as_it_is(home):
    (home / ".legalprivacy").mkdir()
    (home / ".legalprivacy" / "config.yaml").write_text("new\n", encoding="utf-8")
    (home / ".noisycricket").mkdir()
    (home / ".noisycricket" / "config.yaml").write_text("old\n", encoding="utf-8")
    assert app_dir() == home / ".legalprivacy"
    assert (home / ".legalprivacy" / "config.yaml").read_text(encoding="utf-8") == "new\n"
    assert (home / ".noisycricket" / "config.yaml").read_text(encoding="utf-8") == "old\n"


def test_a_new_folder_missing_the_settings_gets_them_from_the_old_one(home):
    """The hole that showed the setup wizard after an upgrade: the new folder was already in use (a fresh
    dashboard token, a Tor download) while the settings were still in the old folder — and the old code then
    used the new folder as-is, so the app started as a first run with no upgrade question. The missing files
    are copied in; what the new folder already has is never overwritten."""
    old = home / ".noisycricket"
    (old / "tor").mkdir(parents=True)
    (old / "config.yaml").write_text("level: 5\n", encoding="utf-8")
    (old / "ui_token").write_text("old-token-that-the-saved-link-uses\n", encoding="utf-8")
    new = home / ".legalprivacy"
    (new / "tor").mkdir(parents=True)
    (new / "tor" / "bundle").mkdir()
    assert app_dir() == new
    assert (new / "config.yaml").read_text(encoding="utf-8") == "level: 5\n"
    assert (new / "ui_token").read_text(encoding="utf-8") == "old-token-that-the-saved-link-uses\n"
    assert (new / "tor" / "bundle").is_dir()            # the new folder's own files are untouched
    assert (old / "config.yaml").read_text(encoding="utf-8") == "level: 5\n"   # the backup stays behind


def test_a_new_folder_keeps_its_own_token_when_the_old_one_has_one_too(home):
    new = home / ".legalprivacy"
    new.mkdir()
    (new / "ui_token").write_text("new-token\n", encoding="utf-8")
    old = home / ".noisycricket"
    old.mkdir()
    (old / "ui_token").write_text("old-token\n", encoding="utf-8")
    (old / "config.yaml").write_text("old\n", encoding="utf-8")
    assert app_dir() == new
    assert (new / "ui_token").read_text(encoding="utf-8") == "new-token\n"   # never overwritten
    assert (new / "config.yaml").read_text(encoding="utf-8") == "old\n"     # but the missing settings come over


def test_no_old_folder_creates_a_new_one(home):
    assert app_dir() == home / ".legalprivacy"
    assert (home / ".legalprivacy").is_dir()
    assert (home / ".legalprivacy").stat().st_mode & 0o777 == 0o700


def test_an_empty_new_folder_lets_the_old_one_move_in(home):
    (home / ".legalprivacy").mkdir()
    (home / ".noisycricket").mkdir()
    (home / ".noisycricket" / "config.yaml").write_text("old\n", encoding="utf-8")
    assert app_dir() == home / ".legalprivacy"
    assert (home / ".legalprivacy" / "config.yaml").read_text(encoding="utf-8") == "old\n"


def test_a_failed_copy_keeps_using_the_old_folder(home, monkeypatch):
    old = home / ".noisycricket"
    old.mkdir()
    (old / "config.yaml").write_text("old\n", encoding="utf-8")

    def _boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(paths.shutil, "copytree", _boom)
    assert app_dir() == old
    assert not (home / ".legalprivacy").exists()        # no half-moved folder left behind


def test_an_explicit_home_is_left_alone(home, monkeypatch):
    elsewhere = home / "elsewhere"
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(elsewhere))
    (home / ".noisycricket").mkdir()
    assert app_dir() == elsewhere
    assert not (home / ".legalprivacy").exists()

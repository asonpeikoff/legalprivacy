"""./start-legalprivacy.sh --update works whether or not the script is marked executable."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SH = ROOT / "start-legalprivacy.sh"
URL = "https://github.com/asonpeikoff/legalprivacy.git"
pytestmark = pytest.mark.skipif(sys.platform != "linux" or not shutil.which("git"), reason="needs bash and git")


def git(cwd, *args):
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.mark.parametrize("flags", [["--update"], ["--update", "--force"]])
@pytest.mark.parametrize("mine_executable", [True, False])
def test_an_update_restarts_the_new_script_whatever_its_executable_mark(tmp_path, flags, mine_executable):
    up, mine = tmp_path / "up", tmp_path / "mine"
    up.mkdir()
    git(up, "init", "-q", "-b", "master")
    script = up / SH.name
    script.write_text(SH.read_text())
    script.chmod(0o644)
    (up / "pyproject.toml").write_text("")
    (up / ".gitignore").write_text(".venv\n")
    git(up, "add", ".")
    git(up, "commit", "-qm", "old")
    git(tmp_path, "clone", "-q", str(up), str(mine))
    script.write_text('echo "NEW SCRIPT RAN"\n')
    git(up, "commit", "-qam", "new")
    if mine_executable:
        (mine / SH.name).chmod(0o755)            # what people did to get past "Permission denied"
    python = mine / ".venv" / "bin" / "python"   # stands in for a finished environment
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\nexit 0\n")
    python.chmod(0o755)
    # the script always updates from the public address; send that to the local copy
    env = {**os.environ, "HOME": str(tmp_path), "GIT_CONFIG_COUNT": "1",
           "GIT_CONFIG_KEY_0": f"url.{up}.insteadOf", "GIT_CONFIG_VALUE_0": URL}
    env.pop("SUDO_USER", None)
    r = subprocess.run(["bash", str(mine / SH.name), *flags], cwd=mine, env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "NEW SCRIPT RAN" in r.stdout, r.stdout + r.stderr


@pytest.mark.skipif(not (ROOT / ".git").exists(), reason="needs the git checkout")
def test_every_shell_script_is_marked_executable_in_git():
    listed = subprocess.run(["git", "ls-files", "-s", "*.sh", "*.command"], cwd=ROOT, check=True,
                            capture_output=True, text=True).stdout.splitlines()
    assert listed and [x for x in listed if not x.startswith("100755")] == []

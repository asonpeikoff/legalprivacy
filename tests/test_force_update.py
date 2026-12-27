"""./start-legalprivacy.sh --update --force gets a stuck checkout onto the newest master without losing anything."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SH = Path(__file__).resolve().parent.parent / "start-legalprivacy.sh"


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("git"), reason="needs bash and git")
def test_a_forced_update_recovers_a_conflicted_checkout_and_keeps_the_users_changes(tmp_path):
    def git(cwd, *args, check=True):
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args]
        return subprocess.run(cmd, cwd=cwd, check=check, capture_output=True, text=True).stdout

    up, mine = tmp_path / "up", tmp_path / "mine"
    up.mkdir()
    git(up, "init", "-q", "-b", "master")
    (up / "a").write_text("one\n")
    git(up, "add", "a")
    git(up, "commit", "-qm", "one")
    git(tmp_path, "clone", "-q", str(up), str(mine))
    (up / "a").write_text("two\n")
    git(up, "commit", "-qam", "two")
    git(mine, "checkout", "-qb", "other")
    (mine / "a").write_text("mine\n")
    git(mine, "commit", "-qam", "mine")
    old = git(mine, "rev-parse", "HEAD")
    git(mine, "fetch", "-q")
    git(mine, "merge", "origin/master", check=False)       # leaves a conflict
    (mine / "new").write_text("kept\n")

    func = "force_update() {" + SH.read_text().split("\nforce_update() {", 1)[1].split("\n}\n", 1)[0] + "\n}"
    run = f'public_url() {{ echo "{up}"; }}\n{func}\nforce_update'
    subprocess.run(["bash", "-c", run], cwd=mine, check=True)

    assert git(mine, "rev-parse", "--abbrev-ref", "HEAD").strip() == "master"
    assert (mine / "a").read_text() == "two\n" and not (mine / "new").exists()
    assert "before forced update" in git(mine, "stash", "list")
    assert old.strip() in git(mine, "for-each-ref", "--format=%(objectname)", "refs/heads/backup-*")
    assert "kept" in git(mine, "show", "stash@{0}^3:new")

"""The start scripts rebuild a .venv that has a python but no pip (a cancelled first run)."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(os.name == "nt", reason="shell scripts")
@pytest.mark.parametrize("script", ["start-legalprivacy.sh", "start-legalprivacy.command"])
def test_a_venv_without_pip_is_made_again(tmp_path, script):
    shutil.copy(ROOT / script, tmp_path / script)
    (tmp_path / "pyproject.toml").write_text("x")
    # A stand-in venv python: pip works only once "venv --clear" has been run.
    broken = '#!/bin/sh\n[ "$2" = pip ] && [ ! -f .venv/fixed ] && exit 1\nexit 0\n'
    venv_py = tmp_path / ".venv" / "bin" / "python"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text(broken)
    fake = tmp_path / "bin" / "python3"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\n[ "$3" = --clear ] && touch .venv/fixed\nexit 0\n')
    for f in (venv_py, fake):
        f.chmod(0o755)
    env = {**os.environ, "PATH": f"{fake.parent}{os.pathsep}{os.environ['PATH']}"}
    r = subprocess.run(["bash", str(tmp_path / script), "--url"], env=env, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tmp_path / ".venv" / "fixed").exists() and (tmp_path / ".venv" / ".installed").exists()

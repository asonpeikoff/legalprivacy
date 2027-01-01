"""The source archive for the official Debian and Fedora packages holds only what a distribution may ship."""
import gzip
import importlib.util
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "packaging" / "distro" / "make_source.py"


@pytest.mark.skipif(not TOOL.exists() or not (ROOT / ".git").exists() or not shutil.which("git"), reason="needs the git checkout")
def test_only_what_may_be_shipped_is_in_the_source_archive(tmp_path):
    if subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True).returncode:
        pytest.skip("not a usable checkout")
    spec = importlib.util.spec_from_file_location("make_source", TOOL)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    with tarfile.open(tool.build("HEAD", tmp_path)) as tar:
        names = {n.split("/", 1)[1] for n in tar.getnames()}
        top = tar.getnames()[0].split("/")[0]
        feeds = json.loads(gzip.decompress(tar.extractfile(f"{top}/data/feeds/snapshot.json.gz").read()))
    assert {"legalprivacy/launcher.py", "LICENSE", "data/wordlists/words.txt"} <= names
    assert not [n for n in names if n.startswith(("android/", "browser-extension/", "legalprivacy/web/logos/", "data/themes/"))]
    assert set(feeds) <= {"built", *tool.KEEP}                       # no MS MARCO, Google Trends, BBC or Tranco data
    assert feeds["malware"]["items"] and feeds["spray"]["items"]
    bad = set(gzip.decompress(tool.NOT_FREE.read_bytes()).decode().split())
    assert len(feeds["deny"]["items"]) > 90_000 and not bad & set(feeds["deny"]["items"])

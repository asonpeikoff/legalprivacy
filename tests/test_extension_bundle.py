"""The browser extension (browser-extension/legalprivacy/) follows the app's own personas, and its own tests pass."""
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")


def test_the_extensions_data_is_built_from_the_apps_current_personas_engines_and_themes():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "build_extension_data.py"), "--check"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr + "\nRun: python tools/build_extension_data.py"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_the_extensions_own_tests_pass():
    r = subprocess.run(["node", "--test", os.path.join(ROOT, "browser-extension", "legalprivacy", "test", "engine.test.js")],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]


def test_each_store_package_asks_only_for_what_its_browser_uses(tmp_path, monkeypatch):
    import importlib.util
    import json
    import zipfile
    spec = importlib.util.spec_from_file_location("bed", os.path.join(ROOT, "tools", "build_extension_data.py"))
    bed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bed)
    ext = bed.EXT
    monkeypatch.setattr(bed, "ROOT", tmp_path)               # the packages go to a throw-away folder
    assert ext == bed.EXT
    m = {p.stem.split("-")[1]: json.loads(zipfile.ZipFile(p).read("manifest.json")) for p in bed.pack()}
    assert len(m["chromium"]["description"]) <= 132                                # the Chrome Web Store refuses more
    assert m["chromium"]["permissions"] == ["storage", "alarms", "declarativeNetRequestWithHostAccess", "tabs", "history"]
    assert "<all_urls>" not in json.dumps(m["chromium"]) and "browser_specific_settings" not in m["chromium"]
    assert m["firefox"]["optional_host_permissions"] == ["<all_urls>"]           # asked for only when you switch visits on
    assert m["firefox"]["browser_specific_settings"]["gecko"]["data_collection_permissions"] == {"required": ["none"]}

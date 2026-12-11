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

"""geckodriver, the small program that starts and steers Firefox.

Selenium's own finder runs at every start of the browser and contacts GitHub and a statistics service (plausible.io) each
time, outside the noise and outside your proxy. So a geckodriver that is already on this computer is used directly and
nobody is asked. Only when there is none is it fetched, once, through your proxy and without the statistics.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable

NAME = "geckodriver.exe" if os.name == "nt" else "geckodriver"


def _version(p: Path) -> tuple[int, ...]:
    return tuple(int(x) for x in p.parent.name.split(".") if x.isdigit())


def installed() -> str:
    """A geckodriver already on this computer: the one you named, one on the PATH, or the newest fetched earlier. "" = none."""
    named = os.environ.get("SE_GECKODRIVER", "")
    if named and Path(named).is_file():
        return named
    if found := shutil.which("geckodriver"):
        return found
    cache = Path(os.environ.get("SE_CACHE_PATH") or Path.home() / ".cache" / "selenium") / "geckodriver"
    try:
        kept = sorted((p for p in cache.glob(f"*/*/{NAME}") if p.is_file()), key=_version)
    except OSError:
        kept = []
    return str(kept[-1]) if kept else ""


def fetch(firefox: str, proxy: str | None = None) -> str:
    """Download geckodriver from Mozilla's GitHub page. Raises when that does not work."""
    from selenium.webdriver.common.selenium_manager import SeleniumManager
    args = ["--browser", "firefox", "--browser-path", firefox, "--avoid-stats", "--avoid-browser-download"]
    if proxy:
        args += ["--proxy", proxy]
    return str(SeleniumManager().binary_paths(args)["driver_path"])


def geckodriver(firefox: str, proxy: str | None = None, say: Callable[[str, str], None] = lambda level, msg: None) -> str:
    have = installed()
    if have:
        return have
    say("info", "Downloading geckodriver, which steers Firefox, from Mozilla's GitHub page. This happens once.")
    return fetch(firefox, proxy)


def allows_system_access(driver: str) -> bool:
    """Whether this geckodriver can let the app reach Firefox's own settings (0.36 and newer)."""
    try:
        r = subprocess.run([driver, "--help"], capture_output=True, text=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    return "--allow-system-access" in r.stdout

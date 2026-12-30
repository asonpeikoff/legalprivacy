"""Filesystem locations: per-user app dir and bundled resources (PyInstaller-aware)."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def getenv(name: str, default: str | None = None) -> str | None:
    """LEGALPRIVACY_<name>, or the name it had before the rename (CRICKET_<name>)."""
    return os.environ.get(f"LEGALPRIVACY_{name}") or os.environ.get(f"CRICKET_{name}") or default


def packaged() -> bool:
    """Installed from a distribution's own repository, which sets this in the start script. Then programs and updates come
    from the system's package manager: the app doesn't look for a newer version of itself, or fetch Tor or browsers unasked."""
    return getenv("PACKAGED") == "1"


def app_dir() -> Path:
    """Per-user writable directory (config, managed Tor, browser cookies). Created on demand.
    A folder from before the rename (noisyCricket) is moved to the new name once, with the old folder left
    behind as a backup, so nothing is lost and nobody has to move it by hand."""
    override = getenv("HOME")
    if override:
        base = Path(override)
    else:
        if sys.platform == "win32":
            parent = Path(os.environ.get("APPDATA", Path.home()))
            base, old = parent / "legalPrivacy", parent / "noisyCricket"
        else:
            base, old = Path.home() / ".legalprivacy", Path.home() / ".noisycricket"
        base = _migrate_old_dir(base, old)
    if not base.exists():
        base.mkdir(parents=True, exist_ok=True)
        try:
            base.chmod(0o700)                 # settings, tokens and saved sessions live here: owner only
        except OSError:
            pass
    return base


def _migrate_old_dir(base: Path, old: Path) -> Path:
    """Use the new folder name for an existing pre-rename folder, once. The old folder is copied to the new name
    (a copy, not a move, so a failure halfway leaves the old folder untouched) and stays behind as the backup:
    delete it yourself once the new folder works. Any failure returns the old folder, so it keeps being used
    exactly as before and the move is tried again on the next start.

    A new folder that is already in use is not left alone, though: it may have started life without the old
    folder's files — a fresh dashboard token, a Tor download — while the settings (config.yaml) and the old
    token are still in the old folder. Starting from the new folder as-is would then look like a first run
    (setup wizard, no upgrade question, new token). So whatever the new folder is missing is copied in from
    the old one; nothing already there is ever overwritten."""
    try:
        if not old.is_dir():
            return base
        if base.exists():
            if any(base.iterdir()):
                for entry in old.iterdir():
                    if (base / entry.name).exists():
                        continue
                    try:
                        if entry.is_dir() and not entry.is_symlink():
                            shutil.copytree(entry, base / entry.name, symlinks=True)
                        else:
                            shutil.copy2(entry, base / entry.name, follow_symlinks=False)
                    except OSError:
                        pass           # the next start tries the rest again; what copied stays copied
                return base
            base.rmdir()             # empty folder, nothing in it yet: the old folder moves in instead
    except OSError:
        return base
    try:
        shutil.copytree(old, base, symlinks=True)
        try:
            base.chmod(0o700)        # settings, tokens and saved sessions live here: owner only
        except OSError:
            pass
    except OSError:
        shutil.rmtree(base, ignore_errors=True)
        return old
    return base


def write_private(path: Path, text: str) -> None:
    """Atomically write a text file that only its owner can read (0600 where the OS supports it)."""
    write_private_bytes(path, text.replace("\n", os.linesep).encode("utf-8"))


def write_private_bytes(path: Path, data: bytes) -> None:
    """write_private for contents that must stay exactly as they are."""
    import threading
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def ensure_utf8_console() -> None:
    """Windows consoles default to cp1252, which cannot print the symbols in our messages (a crash on the
    first print). Switch the standard streams to UTF-8 with replacement; harmless elsewhere and when a
    stream is missing (windowed launch) or already redirected."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and (getattr(stream, "encoding", "") or "").lower().replace("-", "") != "utf8":
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def resource_root() -> Path:
    """Where bundled read-only files live (repo root, or PyInstaller's _MEIPASS)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parents[1]


def resolve_resource(rel: str) -> str:
    """Return an existing path for a possibly-relative resource (cwd first, then bundle)."""
    p = Path(rel)
    if p.is_absolute() or p.exists():
        return str(p)
    bundled = resource_root() / rel
    return str(bundled) if bundled.exists() else rel


def config_path() -> Path:
    return app_dir() / "config.yaml"


def tor_dir() -> Path:
    d = app_dir() / "tor"
    d.mkdir(parents=True, exist_ok=True)
    return d


def relay_dir() -> Path:
    """Where the optional relay keeps its own data (separate from the client Tor). Owner-only."""
    d = app_dir() / "relay"
    d.mkdir(parents=True, exist_ok=True)
    try:
        d.chmod(0o700)
    except OSError:
        pass
    return d

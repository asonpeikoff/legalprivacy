"""Your screen, as your own browser reports it: size in real pixels, scaling, and dark mode.

A hidden browser has no screen, so it invents one (1366 x 768, light, no scaling). Beside your real browser, which uses the same
add-ons and settings from the same address, that is a difference a site can see. What the dashboard saw when you opened it in
Firefox is best; otherwise the system is asked; otherwise nothing is claimed beyond a common screen size.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

COMMON = (1920, 1080)
SCALES = (1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 3.0)


def _run(*cmd: str, timeout: float = 5) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _linux(env, drm: Path = Path("/sys/class/drm")) -> dict:
    out: dict = {}
    if env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
        rows = re.findall(r"^(\S+) connected (primary )?(\d+)x(\d+)\+", _run("xrandr", "--current"), re.M)
        if rows:
            r = next((x for x in rows if x[1]), rows[0])
            out["size"] = (int(r[2]), int(r[3]))
    if "size" not in out:
        try:
            for st in sorted(drm.glob("card*-*/status")):
                if st.read_text().strip() == "connected":
                    m = re.match(r"(\d+)x(\d+)", (st.parent / "modes").read_text())
                    if m:
                        out["size"] = (int(m[1]), int(m[2]))
                        break
        except OSError:
            pass
    try:
        out["scale"] = float(env.get("GDK_SCALE") or "")
    except ValueError:
        pass
    scheme = _run("gsettings", "get", "org.gnome.desktop.interface", "color-scheme")
    if scheme.strip():
        out["dark"] = "prefer-dark" in scheme
    return out


def _windows() -> dict:
    out: dict = {}
    try:
        import ctypes
        import winreg
        from ctypes import wintypes

        def reg(path: str, name: str):
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:             # type: ignore[attr-defined]
                return winreg.QueryValueEx(k, name)[0]                             # type: ignore[attr-defined]
        dc = ctypes.windll.user32.GetDC(wintypes.HWND(0))                          # type: ignore[attr-defined]
        caps = ctypes.windll.gdi32.GetDeviceCaps                                   # type: ignore[attr-defined]
        w, h = caps(dc, 118), caps(dc, 117)                                        # DESKTOPHORZRES, DESKTOPVERTRES
        ctypes.windll.user32.ReleaseDC(wintypes.HWND(0), dc)                       # type: ignore[attr-defined]
        if w and h:
            out["size"] = (w, h)
        for key, path, name, read in (
                ("scale", r"Control Panel\Desktop\WindowMetrics", "AppliedDPI", lambda v: int(v) / 96),
                ("dark", r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize", "AppsUseLightTheme", lambda v: v == 0)):
            try:
                out[key] = read(reg(path, name))
            except OSError:
                pass
    except Exception:
        pass
    return out


def _mac() -> dict:
    out: dict = {"dark": _run("defaults", "read", "-g", "AppleInterfaceStyle").strip() == "Dark"}
    try:
        cards = json.loads(_run("system_profiler", "SPDisplaysDataType", "-json", timeout=15))["SPDisplaysDataType"]
        shown = [d for c in cards for d in c.get("spdisplays_ndrvs", [])]
        d = next((x for x in shown if x.get("spdisplays_main") == "spdisplays_yes"), shown[0])
        px = re.search(r"(\d+) x (\d+)", d["_spdisplays_pixels"])
        pt = re.search(r"(\d+) x (\d+)", d["_spdisplays_resolution"])
        if px and pt:
            scale = round(int(px[1]) / int(pt[1]))
            out |= {"size": (int(pt[1]) * scale, int(pt[2]) * scale), "scale": float(scale)}
    except (ValueError, KeyError, IndexError, TypeError, ZeroDivisionError):
        pass
    return out


def system() -> dict:
    return _windows() if sys.platform == "win32" else _mac() if sys.platform == "darwin" else _linux(os.environ)


def from_page(body: dict) -> dict | None:
    """What the dashboard's page reported about the browser it is open in. None unless that is Firefox on a computer."""
    ua = str(body.get("ua", ""))
    if "Firefox/" not in ua or "Mobile" in ua or "Android" in ua:
        return None
    try:
        w, h, dpr = float(body["w"]), float(body["h"]), float(body["dpr"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (0.3 <= dpr <= 5 and 600 <= w * dpr <= 16000 and 400 <= h * dpr <= 16000):
        return None
    # Zooming the dashboard changes the pixel ratio and the size by the same factor, so their product is the real size.
    out = {"size": [round(w * dpr), round(h * dpr)], "scale": dpr if dpr in SCALES else None, "dark": bool(body.get("dark"))}
    look = {}                                       # your system's highlight colour and menu font, which a page can also read
    for key in ("accent", "accent_text"):
        m = re.fullmatch(r"rgb\((\d{1,3}), (\d{1,3}), (\d{1,3})\)", str(body.get(key, "")))
        if m and all(int(x) < 256 for x in m.groups()):
            look[key] = "#%02x%02x%02x" % tuple(map(int, m.groups()))
    font = re.fullmatch(r'"?([\w .-]{1,60}?)"?(?:,.*)? (\d{1,2}(?:\.\d+)?)px', str(body.get("font", "")))
    if font:
        look["font"], look["font_size"] = font[1], font[2]
    return out | ({"look": look} if look else {})


def yours(seen: dict | None, ask=system) -> dict:
    """{"size": (w, h) in real pixels, "scale": float, "dark": bool | None (unknown)}."""
    seen, sys_says = seen or {}, ask()
    scale = float(sys_says.get("scale") or seen.get("scale") or 1.0)
    dark = seen.get("dark") if seen.get("dark") is not None else sys_says.get("dark")
    size = seen.get("size") or sys_says.get("size") or COMMON
    return {"size": (int(size[0]), int(size[1])), "scale": scale if 0.5 <= scale <= 4 else 1.0, "dark": dark,
            "look": seen.get("look") or {}}

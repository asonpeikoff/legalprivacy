"""Consistency auditor: does an identity add up the way a real browser's does?

Bot detection looks less for a "bad" value than for values that contradict each other: a Windows user agent with a Linux
platform hint, a phone that reports a 1920-pixel window, Firefox sending client hints, a Chrome 150 string with Chrome 148
brands. Each check here names one such contradiction; an identity (or a browser window) passes when none is found."""
from __future__ import annotations

import re

from .identity import Identity, navigation_headers

_UA_PLATFORM = {"Windows": "Windows NT", "Linux": "X11; Linux", "macOS": "Macintosh", "Android": "Android", "iOS": "iPhone"}


def audit_identity(identity: Identity) -> list[str]:
    ua, out = identity.user_agent, []
    want = _UA_PLATFORM.get(identity.platform)
    if want and want not in ua:
        out.append(f"platform {identity.platform} but the user agent has no '{want}'")
    is_chrome = bool(re.search(r"Chrome/\d+", ua)) and "Firefox/" not in ua
    if identity.chromium != is_chrome:
        out.append("the Chromium flag and the user agent disagree")
    if identity.mobile != bool(re.search(r"Mobile|iPhone|Android", ua)):
        out.append("the mobile flag and the user agent disagree")
    if identity.mobile and not identity.device:
        out.append("a phone identity without a device model")
    langs = re.findall(r";q=([0-9.]+)", identity.accept_language)
    if "q=" in identity.accept_language.split(",")[0] or langs != sorted(langs, reverse=True):
        out.append("Accept-Language is not in descending preference order")
    h = {k.lower(): v for k, v in navigation_headers(identity, "https://example.com/").items()}
    if not identity.chromium:
        if any(k.startswith("sec-ch-") for k in h):
            out.append("client hints sent by a non-Chromium browser")
    else:
        major = re.search(r"Chrome/(\d+)", ua)
        if major and f'v="{major.group(1)}"' not in h.get("sec-ch-ua", ""):
            out.append("the client hint brands do not match the Chrome version")
        if h.get("sec-ch-ua-platform") != f'"{identity.platform}"':
            out.append("the client hint platform does not match")
        if h.get("sec-ch-ua-mobile") != ("?1" if identity.mobile else "?0"):
            out.append("the client hint mobile flag does not match")
    return out


def audit_window(identity: Identity, width: int, height: int) -> list[str]:
    """A phone is narrow and tall; a desktop window is wide and never the odd shape of a phone. A small
    desktop window is fine (people resize windows); a phone-shaped desktop window is not."""
    if identity.mobile and not (width <= 520 and height > width):
        return [f"a phone window of {width}x{height}"]
    if not identity.mobile and (width < 600 or height < 300):
        return [f"a desktop window of {width}x{height}"]
    return []


def audit_browser_values(identity: Identity, observed: dict) -> list[str]:
    """Check what a page actually saw against what the identity claims. `observed` holds the page's own
    readings: webdriver, ua_full_version, high_entropy_brands [(brand, version)], platform_version,
    webgl (None, or (vendor, renderer)), screen (w, h), inner (w, h), outer (w, h), plugins (count),
    cores, memory, touch_points, vendor, has_chrome, has_user_agent_data. A contradiction here is what a
    detector sees; an identity object that agrees with itself can still betray itself in the browser."""
    out = []
    ua = identity.user_agent
    if observed.get("webdriver"):
        out.append("the page can see the browser is driven (navigator.webdriver is true)")
    major = re.search(r"Chrome/(\d+)", ua)
    full = str(observed.get("ua_full_version") or "")
    if major and full and not full.startswith(major.group(1) + "."):
        out.append(f"the high-entropy full version ({full}) disagrees with the user agent ({ua})")
    brands = {b for b, _ in observed.get("high_entropy_brands") or []}
    if major and "Google Chrome" not in brands and "Chromium" not in [b for b, _ in observed.get("high_entropy_brands") or []]:
        out.append("the high-entropy brands do not name the claimed browser")
    if major and "Chromium" in ua and "Google Chrome" in ua and "Google Chrome" not in brands:
        out.append("the high-entropy brands omit 'Google Chrome' while the user agent claims it")
    pv = observed.get("platform_version")
    if pv is not None:
        if identity.platform == "Windows" and pv not in ("10.0.0", "15.0.0"):
            out.append(f"the platform version ({pv}) is not one a Windows browser reports")
        elif identity.platform == "macOS" and pv != "10.15.7":
            out.append(f"the platform version ({pv}) disagrees with the user agent's Mac OS X 10_15_7")
        elif identity.platform == "Linux" and pv != "":
            out.append(f"the platform version ({pv}) is not empty, as a Linux browser's is")
    webgl = observed.get("webgl")
    if webgl is None:
        out.append("the browser has no WebGL at all, which almost no real desktop browser lacks")
    else:
        vendor, renderer = webgl
        if "SwiftShader" in (renderer or "") or "SwiftShader" in (vendor or ""):
            out.append("the WebGL renderer is the software renderer, not the claimed graphics card")
        if identity.platform in ("Linux", "macOS") and "Direct3D11" in (renderer or ""):
            out.append(f"the WebGL renderer ({renderer}) is a Windows one on a {identity.platform} identity")
    screen = observed.get("screen") or (0, 0)
    inner = observed.get("inner") or (0, 0)
    outer = observed.get("outer") or (0, 0)
    if not identity.mobile:
        if screen[0] and screen == inner:
            out.append("the screen is exactly the window size, as if there were no monitor behind it")
        if outer[0] and outer == inner:
            out.append("the window has no chrome (outer size equals inner size)")
    plugins = observed.get("plugins")
    if plugins is not None:
        if identity.mobile and plugins != 0:
            out.append(f"a phone reports {plugins} plugins; a real phone browser has none")
        if not identity.mobile and getattr(identity, "chromium", True) and plugins == 0:
            out.append("a desktop Chromium browser reports no plugins at all")
    if identity.mobile:
        if observed.get("touch_points") not in (None, 5):
            out.append(f"a phone reports {observed.get('touch_points')} touch points; a real phone reports 5")
        if "iPhone" in ua:
            if observed.get("vendor") not in (None, "Apple Computer, Inc."):
                out.append(f"an iPhone reports vendor {observed.get('vendor')!r}, not Apple Computer, Inc.")
            if observed.get("has_chrome"):
                out.append("window.chrome exists on an iPhone identity; Safari has none")
            if observed.get("has_user_agent_data"):
                out.append("navigator.userAgentData exists on an iPhone identity; Safari has none")
            if observed.get("cores") not in (None, 6) or observed.get("memory") not in (None, 4):
                out.append("an iPhone reports desktop hardware "
                           f"({observed.get('cores')} cores, {observed.get('memory')} GB)")
    return out

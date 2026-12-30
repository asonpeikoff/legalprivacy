"""Offline release dates for saved and pinned user agents. Never change a running identity."""
from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

from . import ua_catalog


def _release_day(stamp: str) -> date:
    if len(stamp) == 7:  # The iPhone list only specifies a month. Wait until its last day.
        first = date.fromisoformat(stamp + "-01")
        return first.replace(day=calendar.monthrange(first.year, first.month)[1])
    return date.fromisoformat(stamp)


def _versions(ua: str):
    """Return family, saved version and (version, date, replacement) candidates for known formats only."""
    from .useragents import IOS_SAFARI, iphone_safari_ua

    # Match the complete suffix: Edge and Opera also contain Chrome/. Never change their engine alone.
    chrome = re.fullmatch(r"(Mozilla/5\.0 \([^)]+\) AppleWebKit/537\.36 \(KHTML, like Gecko\) )"
                          r"(?:Chromium/(\d+)\.0\.0\.0 )?Chrome/(\d+)\.\d+\.\d+\.\d+( Mobile)? Safari/537\.36", ua)
    if chrome and "; wv)" not in ua:
        prefix, chromium, current, mobile = chrome.groups()
        if chromium and chromium != current:
            return None
        releases = ua_catalog.CHROMIUM if chromium else ua_catalog.CHROME
        candidates = []
        for major, stamp, _ in releases:
            brand = f"Chromium/{major}.0.0.0 " if chromium else ""
            text = f"{prefix}{brand}Chrome/{major}.0.0.0{mobile or ''} Safari/537.36"
            candidates.append(((major,), stamp, text))
        return "Chromium" if chromium else "Chrome", (int(current),), candidates
    firefox = re.fullmatch(r"(Mozilla/5\.0 \([^)]+; )rv:(\d+)\.0\) Gecko/20100101 Firefox/\2\.0", ua)
    if firefox and "Mobile" not in ua and "Android" not in ua:
        candidates = [((major,), stamp, f"{firefox[1]}rv:{major}.0) Gecko/20100101 Firefox/{major}.0")
                      for major, stamp, _ in ua_catalog.FIREFOX]
        return "Firefox", (int(firefox[2]),), candidates
    safari = re.fullmatch(r"Mozilla/5\.0 \(iPhone; CPU iPhone OS [\d_]+ like Mac OS X\) AppleWebKit/605\.1\.15 "
                          r"\(KHTML, like Gecko\) Version/(\d+)\.(\d+) Mobile/15E148 Safari/604\.1", ua)
    if safari:
        candidates = [(tuple(map(int, version.split("."))), stamp, iphone_safari_ua(version, os_token))
                      for version, os_token, stamp, _ in IOS_SAFARI]
        return "iPhone Safari", tuple(map(int, safari.groups())), candidates
    return None


def version_for(ua: str, policy: str, delay: int, today: date) -> tuple[str, str]:
    """The user agent for a new identity and the matching Settings message. Never go below the saved version."""
    versions = _versions(ua)
    if versions is None:
        return ua, "No matching release list for this user agent. Catalog updates do not apply."
    family, current, candidates = versions
    released = sorted((version, day, text) for version, stamp, text in candidates
                      if (day := _release_day(stamp)) <= today)
    if not released:
        return ua, "No release dates available yet for this browser."
    effective, result = current, ua
    next_change = None
    if policy == "catalog":
        for version, day, text in released:
            if version > effective and day + timedelta(days=delay) <= today:
                effective, result = version, text
        next_change = min((day + timedelta(days=delay) for version, day, _ in released if version > effective),
                          default=None)
    latest = released[-1][0]
    behind = sum(version > effective for version, _, _ in released)
    label = "Outdated" if behind >= 4 else "Aging" if behind >= 2 else "Current"
    if effective > latest:
        label = "Newer than the catalog"
    used = ".".join(map(str, effective))
    newest = ".".join(map(str, latest))
    note = f"{label}: new identities use {family} {used}. Latest in the app's catalog: {newest}."
    if next_change:
        note += f" Next eligible release: {next_change.isoformat()}."
    elif behind >= 2:
        note += " Check the saved version or choose Auto-update from catalog."
    return result, note

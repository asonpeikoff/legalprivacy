"""Browser visits through the Firefox plugin instead of Playwright (Phase 2).

The plugin runs inside the user's real Firefox: the scheduler hands it a visit (URL +
dwell), the plugin opens it in a dedicated container tab, acts human for a while, wipes
the visit from history and reports back. This transport is that handover: it enqueues
the visit on the controller, waits for the report, and turns it into the HitResult the
scheduler already knows how to record.

When the plugin is not connected — it polls the dashboard every few seconds, so "not
connected" means no poll lately — or when a visit goes unanswered, the visit falls back
to the usual browser transport for that one visit, so a missing plugin never stops the
noise. Non-page targets (downloads, uploads, DNS) and chats always go to the fallback:
the plugin opens pages, nothing else.
"""
from __future__ import annotations

import random
import threading
import time
from collections import deque

from .humanize import sample_dwell
from .transports import HitResult, Target, Transport

# A visit unanswered for this long past its dwell is treated as lost: the plugin may
# have died or its tab may have crashed, and the visit goes to the fallback instead.
PICKUP_SLACK_S = 90.0
# The plugin polls every 5 seconds; no poll for this long means it is not there.
CONNECTED_WITHIN_S = 15.0


class PluginTransport(Transport):
    """The clearnet lane's browser, when the Firefox plugin is driving it."""

    is_browser = True

    def __init__(self, ctl, fallback: Transport | None, stop_event: threading.Event | None = None,
                 rng: random.Random | None = None, on_event=None,
                 connected_within_s: float = CONNECTED_WITHIN_S, pickup_slack_s: float = PICKUP_SLACK_S):
        self.ctl = ctl
        self.fallback = fallback
        self.stop_event = stop_event
        self.rng = rng or random.Random()
        self.on_event = on_event or (lambda lvl, msg: None)
        self.connected_within_s = connected_within_s
        self.pickup_slack_s = pickup_slack_s
        self.nav_log: deque = deque(maxlen=400)   # every address the plugin showed, for the dashboard trace
        self.blocked_navs = 0

    def describe(self) -> dict:
        """What the dashboard's browser line shows."""
        engines = ["Firefox (plugin)"]
        if self.fallback is not None and hasattr(self.fallback, "describe"):
            try:
                engines.extend(self.fallback.describe().get("engines") or [])
            except Exception:
                pass
        note = "" if self.ctl.extension_connected() else "plugin not connected: using the fallback browser"
        return {"engines": engines, "hidden": False, "note": note}

    def hit(self, identity, target: Target) -> HitResult:
        if target.kind != "html" or (target.role == "chat" and target.script):
            return self._fallback_hit(identity, target, "the plugin only opens pages")
        if target.role == "adult":                 # never in your own Firefox: it would be in your history and on your screen
            return self._fallback_hit(identity, target, "adult pages stay out of your own Firefox")
        if not self.ctl.extension_connected(self.connected_within_s):
            return self._fallback_hit(identity, target, "the plugin is not connected")
        dwell = target.dwell if target.dwell is not None else sample_dwell(self.rng)
        visit = self.ctl.extension_enqueue({"url": target.url, "dwell_s": dwell, "actions": ["scroll"]})
        report = self.ctl.extension_wait_report(visit["id"], timeout_s=dwell + self.pickup_slack_s)
        if report is None:
            self.on_event("warn", f"Plugin visit to {target.url} went unanswered; using the browser instead.")
            return self._fallback_hit(identity, target, "plugin visit went unanswered")
        self.nav_log.append({"ts": time.time(), "tab": "plugin",
                             "url": report.get("final_url") or target.url, "why": "noise: plugin visit"})
        if not report.get("ok"):
            self.on_event("warn", f"Plugin visit to {target.url} failed "
                                  f"({report.get('error') or 'no reason given'}); using the browser instead.")
            return self._fallback_hit(identity, target, "plugin visit failed")
        final_url = report.get("final_url") or target.url
        status = report.get("status") or 200
        if status < 400 and ("captcha" in final_url.lower() or "/sorry/" in final_url):
            status = 429          # a bot check: back off instead of counting it as a visit
        res = HitResult(status, "")
        res.latency_ms = float(report.get("loaded_ms") or 0)
        res.bytes = int(report.get("bytes") or 0)
        res.via = "plugin"
        res.detail = f"plugin, {dwell:.0f}s on page"
        res.on_page_s = dwell
        res.final_url = final_url
        return res

    def _fallback_hit(self, identity, target: Target, why: str) -> HitResult:
        if self.fallback is None:
            return HitResult(None, error=f"plugin visit not possible ({why}) and no fallback browser is set up")
        return self.fallback.hit(identity, target)

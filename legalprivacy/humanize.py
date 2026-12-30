"""Human browsing behaviour, independent of any browser library.

HumanDriver turns a page "visit" into the kind of activity a person produces:
settle pause, idle mouse drift, bursts of wheel/touch scrolling that start and
end slowly, reading pauses (log-normal, occasionally very long), small
scroll-backs, depth that varies from "glanced at the top" to "read to the end",
and curved mouse paths with a human-sized hover before clicking.

It talks to an Actuator (move / wheel / sleep / page geometry), so the same
logic is unit-tested with a fake and driven for real by Playwright.
"""
from __future__ import annotations

import math
import random
from typing import Protocol


class Actuator(Protocol):
    mobile: bool
    def viewport(self) -> tuple[int, int]: ...
    def page_height(self) -> int: ...
    def scroll_y(self) -> float: ...
    def move(self, x: float, y: float) -> None: ...
    def wheel(self, dy: float) -> None: ...
    def sleep(self, seconds: float) -> None: ...
    def stopped(self) -> bool: ...


def lognormal_clipped(rng: random.Random, median: float, sigma: float, lo: float, hi: float) -> float:
    return min(hi, max(lo, rng.lognormvariate(math.log(median), sigma)))


def reading_pause(rng: random.Random) -> float:
    """Seconds spent reading between scrolls. Median ~2.8s; ~3% are long 'got distracted' pauses."""
    if rng.random() < 0.03:
        return rng.uniform(20, 55)
    return lognormal_clipped(rng, 2.8, 0.7, 0.5, 18.0)


def target_depth(rng: random.Random) -> float:
    """Fraction of the scrollable page this visit reads.

    Three kinds of visit, mixed: a quick skim (a little way down), a partial read
    (about half the page), and a full read to the end.
    """
    roll = rng.random()
    if roll < 0.35:
        return rng.uniform(0.05, 0.30)     # skim
    if roll < 0.80:
        return rng.uniform(0.30, 0.70)     # partial read
    return rng.uniform(0.70, 1.00)         # read to the end


def sample_dwell(rng: random.Random) -> float:
    """Seconds spent on a page. Mostly short, with a long, rare tail:
    1 in 25 visits last a minute or more, 1 in 100 three minutes or more, 1 in 500 ten
    minutes or more. The rest are 1-59 seconds, weighted towards the short end."""
    r = rng.random()
    if r < 1 / 500:
        return rng.uniform(600, 1200) if rng.random() < 0.8 else rng.uniform(1200, 1800)
    if r < 1 / 100:
        return rng.uniform(180, 600)
    if r < 1 / 25:
        return rng.uniform(60, 180)
    return lognormal_clipped(rng, 10.0, 0.85, 1.0, 59.0)


def scroll_steps(rng: random.Random, distance: float, mobile: bool) -> list[tuple[float, float]]:
    """(dy, delay_seconds) steps for one scroll burst, eased: slow start, fast middle, slow end."""
    steps: list[tuple[float, float]] = []
    remaining = abs(distance)
    sign = 1 if distance >= 0 else -1
    notch = rng.uniform(55, 95) if mobile else rng.choice([100, 100, 100, 120, 53, 80]) + rng.uniform(-6, 6)
    total = max(1, math.ceil(remaining / notch))
    for i in range(total):
        x = (i + 0.5) / total
        speed = 0.35 + 0.65 * math.sin(math.pi * x)             # 0.35 .. 1.0 .. 0.35
        dy = min(remaining, notch * (0.6 + 0.8 * speed) * rng.uniform(0.85, 1.15))
        remaining -= dy
        steps.append((sign * dy, (0.045 if not mobile else 0.03) / speed * rng.uniform(0.6, 1.5)))
        if remaining <= 1:
            break
    return steps


def bezier_path(rng: random.Random, start: tuple[float, float], end: tuple[float, float],
                steps: int | None = None) -> list[tuple[float, float]]:
    """A slightly curved, eased cursor path (cubic Bézier with jittered control points)."""
    (x0, y0), (x1, y1) = start, end
    dist = math.hypot(x1 - x0, y1 - y0)
    n = steps or max(8, min(40, int(dist / 25) + rng.randint(4, 10)))
    spread = max(10.0, dist * 0.18)
    c1 = (x0 + (x1 - x0) * 0.3 + rng.uniform(-spread, spread), y0 + (y1 - y0) * 0.1 + rng.uniform(-spread, spread))
    c2 = (x0 + (x1 - x0) * 0.75 + rng.uniform(-spread, spread), y0 + (y1 - y0) * 0.9 + rng.uniform(-spread, spread))
    pts = []
    for i in range(1, n + 1):
        t = i / n
        t = t * t * (3 - 2 * t)                                  # ease in/out
        u = 1 - t
        pts.append((u**3 * x0 + 3 * u**2 * t * c1[0] + 3 * u * t**2 * c2[0] + t**3 * x1,
                    u**3 * y0 + 3 * u**2 * t * c1[1] + 3 * u * t**2 * c2[1] + t**3 * y1))
    return pts


class HumanDriver:
    def __init__(self, rng: random.Random, act: Actuator, scale: float = 1.0):
        self.rng, self.act, self.scale = rng, act, max(0.01, scale)
        self.pos: tuple[float, float] = (rng.uniform(200, 600), rng.uniform(200, 500))
        self.stats = {"scrolls": 0, "pauses": 0, "back_scrolls": 0, "re_reads": 0, "moves": 0,
                      "hovers": 0, "selections": 0, "depth": 0.0, "seconds": 0.0}

    # -- primitives --------------------------------------------------------
    def pause(self, seconds: float) -> None:
        s = seconds * self.scale
        self.stats["pauses"] += 1
        self.stats["seconds"] += s
        self.act.sleep(s)

    def move_to(self, x: float, y: float) -> None:
        if self.act.mobile:
            self.pos = (x, y)
            return
        for px, py in bezier_path(self.rng, self.pos, (x, y)):
            if self.act.stopped():
                return
            self.act.move(px, py)
            self.act.sleep(self.rng.uniform(0.004, 0.016) * self.scale)
        self.pos = (x, y)
        self.stats["moves"] += 1

    def scroll_burst(self, distance: float) -> None:
        swipe = getattr(self.act, "swipe", None)
        if self.act.mobile and swipe is not None:            # phones: one finger swipe per burst
            swipe(distance)
            self.act.sleep(self.rng.uniform(0.35, 0.9) * self.scale)   # let the fling settle
            self.stats["scrolls"] += 1
            return
        for dy, delay in scroll_steps(self.rng, distance, self.act.mobile):
            if self.act.stopped():
                return
            self.act.wheel(dy)
            self.act.sleep(delay * self.scale)
        self.stats["scrolls"] += 1

    # -- a whole visit -----------------------------------------------------
    def browse(self, dwell: float | None = None, max_seconds: float | None = None) -> dict:
        """Behave like a person who just opened this page, for `dwell` seconds (drawn from
        sample_dwell() if not given). Long visits keep moving: slow scrolls, glances back up,
        the mouse wandering, instead of sitting still."""
        rng, act = self.rng, self.act
        dwell = sample_dwell(rng) if dwell is None else float(dwell)
        if max_seconds is not None:
            dwell = min(dwell, max_seconds)
        self.stats["planned_seconds"] = round(dwell, 1)
        left = [dwell]

        def spend(sec: float) -> None:
            sec = max(0.2, min(sec, left[0])) if left[0] > 0.2 else 0.2
            self.pause(sec)
            left[0] -= sec

        w, h = act.viewport()
        spend(lognormal_clipped(rng, 1.2, 0.5, 0.4, 4.0))               # page settles / eyes land
        if left[0] > 0.5:
            self.move_to(rng.uniform(0.2, 0.8) * w, rng.uniform(0.25, 0.7) * h)
        scrollable = max(0, act.page_height() - h)
        depth = target_depth(rng) if scrollable > 60 else 0.0             # most pages get at least a skim
        if dwell > 60 and scrollable > 60:
            depth = max(depth, rng.uniform(0.6, 1.0))                     # a long visit reads further
        goal = depth * scrollable
        while left[0] > 0.3 and not act.stopped():
            if act.scroll_y() < goal - 5:
                burst = h * rng.uniform(0.25, 0.9) if rng.random() < 0.8 else h * rng.uniform(0.08, 0.25)
                self.scroll_burst(burst)                                   # scroll down…
                spend(reading_pause(rng))                                  # …pause and read
                roll = rng.random()
                if roll < 0.30:                                            # …then glance back up a little
                    self.scroll_burst(-h * rng.uniform(0.1, 0.4))
                    self.stats["back_scrolls"] += 1
                    spend(lognormal_clipped(rng, 1.4, 0.5, 0.4, 5.0))
                elif roll < 0.40:                                          # …or re-read something higher up
                    self.scroll_burst(-h * rng.uniform(0.5, 1.0))
                    self.stats["re_reads"] += 1
                    spend(lognormal_clipped(rng, 4.0, 0.5, 1.5, 12.0))
            elif scrollable <= 60:                                         # nothing to scroll: read, fidget
                spend(lognormal_clipped(rng, 5.0, 0.6, 1.0, 30.0))
            else:                                                          # reached the part they read:
                if act.scroll_y() >= scrollable - 5 or rng.random() < 0.3:  # keep moving slowly while staying
                    self.scroll_burst(-h * rng.uniform(0.1, 0.35))
                    self.stats["back_scrolls"] += 1
                else:
                    self.scroll_burst(h * rng.uniform(0.08, 0.3))
                spend(lognormal_clipped(rng, 8.0 if dwell > 120 else 4.0, 0.6, 1.5, 40.0))
            if not act.mobile and rng.random() < 0.12:                    # hover over something, linger
                self.move_to(rng.uniform(0.15, 0.85) * w, rng.uniform(0.2, 0.8) * h)
                spend(lognormal_clipped(rng, 0.9, 0.5, 0.3, 3.0))
                self.stats["hovers"] += 1
            select = getattr(act, "select_text", None)
            if select is not None and not act.mobile and rng.random() < 0.05:   # highlight a line while reading
                x, y = rng.uniform(0.2, 0.5) * w, rng.uniform(0.3, 0.7) * h
                self.move_to(x, y)
                if select(x, y, rng.uniform(80, 260)):
                    self.stats["selections"] += 1
                    spend(lognormal_clipped(rng, 1.2, 0.5, 0.4, 4.0))
            if rng.random() < 0.25:                                        # fidget with the mouse
                self.move_to(rng.uniform(0.1, 0.9) * w, rng.uniform(0.15, 0.85) * h)
            if act.page_height() - h <= 0:
                scrollable = 0
        self.stats["depth"] = round(min(1.0, act.scroll_y() / scrollable), 2) if scrollable else 0.0
        return self.stats

    def watch(self, seconds: float) -> dict:
        """Stay on a video: hardly any scrolling, the mouse now and then, for about `seconds`."""
        rng, left = self.rng, float(seconds)
        self.stats["planned_seconds"] = round(left, 1)
        w, h = self.act.viewport()
        while left > 0.3 and not self.act.stopped():
            nap = min(left, lognormal_clipped(rng, 14.0, 0.7, 2.0, 60.0))
            self.pause(nap)
            left -= nap
            roll = rng.random()
            if roll < 0.35:
                self.move_to(rng.uniform(0.15, 0.8) * w, rng.uniform(0.2, 0.7) * h)
            elif roll < 0.43:                                              # a glance at what is below, and back up
                self.scroll_burst(h * rng.uniform(0.2, 0.5))
                back = min(left, rng.uniform(1.5, 6.0))
                self.pause(back)
                left -= back
                self.scroll_burst(-h * rng.uniform(0.3, 0.7))
                self.stats["back_scrolls"] += 1
        return self.stats

    def serp(self) -> dict:
        """A search results page. People scan results in a few typical ways:
        a quick glance; a look, half a screen down, a longer pause; or one smooth skim, then stop."""
        rng, act = self.rng, self.act
        w, h = act.viewport()
        self.pause(lognormal_clipped(rng, 1.4, 0.5, 0.5, 4.0))              # eyes land on the first results
        self.move_to(rng.uniform(0.15, 0.6) * w, rng.uniform(0.25, 0.6) * h)
        scrollable = max(0, act.page_height() - h)
        mode = rng.random()
        if scrollable > 60:
            if mode < 0.35:                                                # quick glance, maybe a nudge
                self.stats["serp"] = "glance"
                if rng.random() < 0.5:
                    self.scroll_burst(h * rng.uniform(0.1, 0.3))
                    self.pause(lognormal_clipped(rng, 1.5, 0.5, 0.5, 5.0))
            elif mode < 0.70:                                              # look, half a screen, pause a while
                self.stats["serp"] = "half-screen"
                self.pause(lognormal_clipped(rng, 2.5, 0.5, 1.0, 6.0))
                self.scroll_burst(h * rng.uniform(0.4, 0.6))
                self.pause(lognormal_clipped(rng, 5.0, 0.6, 2.0, 20.0))
                if rng.random() < 0.3:
                    self.scroll_burst(h * rng.uniform(0.3, 0.6))
                    self.pause(lognormal_clipped(rng, 3.0, 0.6, 1.0, 12.0))
            else:                                                          # one smooth skim, then stop
                self.stats["serp"] = "skim"
                self.scroll_burst(h * rng.uniform(0.9, 2.2))
                self.pause(lognormal_clipped(rng, 3.0, 0.6, 1.0, 10.0))
                if rng.random() < 0.4:
                    self.scroll_burst(-h * rng.uniform(0.3, 0.8))
                    self.stats["back_scrolls"] += 1
                    self.pause(lognormal_clipped(rng, 2.0, 0.5, 0.6, 6.0))
        else:
            self.pause(lognormal_clipped(rng, 2.5, 0.5, 1.0, 8.0))
        self.stats["depth"] = round(min(1.0, act.scroll_y() / scrollable), 2) if scrollable else 0.0
        return self.stats

    def hover_then_click_point(self, x: float, y: float) -> None:
        """Curve to (x, y), settle a human-sized beat; the caller issues the click/tap."""
        self.move_to(x + self.rng.uniform(-4, 4), y + self.rng.uniform(-3, 3))
        self.pause(lognormal_clipped(self.rng, 0.25, 0.5, 0.08, 1.2))

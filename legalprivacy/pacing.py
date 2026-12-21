"""Human-cadence pacing: lognormal delays, diurnal curve, failure backoff."""

from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import dataclass, field

from .humanize import lognormal_clipped


@dataclass
class ShapingProfile:
    """One session's whole shaping machine, drawn fresh every time: the delay range, how big a
    sitting is, where the day's busy evening sits, how a page load bursts, and whether big pages
    are fetched in pieces. Nothing in here is a fixed number from the settings — every value is
    drawn from a range, so no two sessions (on any lane) shape their traffic the same way.

    Drawn by :meth:`draw` from the hour's base delay range; applied to a lane's pacer, sitting
    pacer and transport by the scheduler when a lane starts a new identity.
    """
    min_delay: float = 3.0
    max_delay: float = 25.0
    min_gap: float = 1.5
    sitting_median: float = 3.0    # typical hits in one sitting before a long idle gap
    sitting_sigma: float = 0.6
    gap_median: float = 9.0        # typical gap inside a sitting, seconds
    diurnal_peak: float = 21.0     # the hour the day's busy evening centres on
    diurnal_strength: float = 1.0  # 1.0 = the full day/night curve, 0.0 = flat all day
    burst_max: int = 6             # most subresources fetched after one page load
    burst_stagger_max: float = 0.1  # most delay before each burst fetch starts, seconds
    burst_parallel: int = 4        # most burst fetches running at once
    fragment: bool = False         # fetch big pages in Range-request pieces instead of one GET
    fragment_chunks: int = 3
    seed: int = 0                  # re-seeds the lane's transport randomness for this session

    @classmethod
    def draw(cls, rng: random.Random, base_min: float = 3.0, base_max: float = 25.0,
             rhythm: dict | None = None) -> "ShapingProfile":
        """Draw a fresh profile around the hour's base delay range, jittering the parameters
        themselves — not just the draws from them — so the machine differs every session.

        `rhythm` is the persona's online hours (interests.PERSONA_RHYTHM): the ranges its busy evening, day/night
        swing and sitting size are drawn from. Without one, the general ranges below."""
        r = rhythm or {}
        sit = r.get("sitting", (2.0, 6.0))
        peak = r.get("peak", (18.0, 23.0))
        strength = r.get("strength", (0.5, 1.0))
        min_delay = max(0.8, base_min * rng.uniform(0.6, 1.5))
        max_delay = max(min_delay + 2.0, base_max * rng.uniform(0.7, 1.6))
        return cls(
            min_delay=min_delay,
            max_delay=max_delay,
            min_gap=min(min_delay, rng.uniform(0.8, 2.5)),
            sitting_median=rng.uniform(*sit),
            sitting_sigma=rng.uniform(0.4, 0.9),
            gap_median=rng.uniform(6.0, 15.0),
            diurnal_peak=rng.uniform(*peak) % 24.0,
            diurnal_strength=rng.uniform(*strength),
            burst_max=rng.randint(3, 8),
            burst_stagger_max=rng.uniform(0.05, 0.25),
            burst_parallel=rng.randint(2, 6),
            fragment=rng.random() < 0.5,
            fragment_chunks=rng.randint(2, 4),
            seed=rng.getrandbits(64),
        )

    def summary(self) -> dict:
        """The drawn numbers, rounded, for the shaping history (troubleshooting, in memory only)."""
        return {
            "waits_s": [round(self.min_delay, 1), round(self.max_delay, 1)],
            "min_gap_s": round(self.min_gap, 1),
            "sitting_hits": round(self.sitting_median, 1),
            "busy_evening_h": round(self.diurnal_peak, 1),
            "burst": f"up to {self.burst_max} extras",
            "fragmented": self.fragment,
        }


@dataclass
class Pacer:
    """Randomized pacing within configurable ranges with natural human entropy."""
    rng: random.Random
    min_delay: float = 3.0     # min bound for standard interval
    max_delay: float = 25.0    # max bound for standard interval
    mu: float = 2.2            # legacy parameter preserved for backwards-compatibility
    sigma: float = 0.9         # legacy parameter preserved
    min_gap: float = 1.5       # burst suppression lower bound
    realtime_scale: float = 1.0
    pace_multiplier: float = 1.0
    diurnal: bool = True
    diurnal_peak: float = 21.0     # the hour the day's busy evening centres on (from the session's profile)
    diurnal_strength: float = 1.0  # 1.0 = the full day/night curve, 0.0 = flat all day
    _backoff: float = 0.0
    sleep_fn: object = time.sleep

    def apply_profile(self, profile: ShapingProfile) -> None:
        """Take a freshly drawn shaping profile: this pacer's whole timing machine changes with it."""
        self.min_delay, self.max_delay = profile.min_delay, profile.max_delay
        self.min_gap = min(profile.min_gap, profile.min_delay)
        self.diurnal_peak, self.diurnal_strength = profile.diurnal_peak, profile.diurnal_strength

    def next_delay(self, now_local_hour: float | None = None) -> float:
        """Seconds until next hit: randomly selected within reasonable range."""
        if self._backoff:
            delay = self._backoff          # backoff is real time, never scaled down
            self._backoff = 0.0
            return delay

        # Random sampling across natural human browsing activities:
        roll = self.rng.random()
        if roll < 0.20:
            # Rapid follow-up (clicking a search result or related link)
            base = self.rng.uniform(self.min_gap, max(self.min_gap, self.min_delay))
        elif roll < 0.85:
            # Standard browsing: randomly drawn within the user's reasonable range
            base = self.rng.uniform(self.min_delay, self.max_delay) * self.pace_multiplier
        else:
            # Reading / dwell pause (looking through an article or reading results)
            base = self.rng.uniform(self.max_delay, self.max_delay * 2.2) * self.pace_multiplier

        # Optional diurnal context modulation with high-entropy jitter (never a rigid mathematical divisor)
        if self.diurnal and now_local_hour is not None:
            df = diurnal_factor(now_local_hour, peak=self.diurnal_peak, strength=self.diurnal_strength)
            jitter = self.rng.uniform(0.85, 1.15)
            base = base / (df * jitter)

        return max(base, self.min_gap) * self.realtime_scale

    def backoff_pending(self) -> float:
        return self._backoff

    def wait(self, now_local_hour: float | None = None) -> float:
        delay = self.next_delay(now_local_hour)
        self.sleep_fn(delay)
        return delay

    def on_failure(self, attempt: int) -> float:
        """Exponential backoff with jitter after a 403/429/timeout."""
        self._backoff = min(2 ** attempt, 600) * (0.8 + 0.4 * self.rng.random())
        return self._backoff

    def clear_backoff(self) -> None:
        """Forget any failure backoff at once: the next visit goes out now, not after a wait. Used by the Tor
        lane, which recovers by changing identity and site instead of sleeping (see scheduler._tor_recover)."""
        self._backoff = 0.0


def diurnal_factor(hour: float, peak: float = 21.0, strength: float = 1.0) -> float:
    """Local-hour activity multiplier: smooth diurnal curve peaking near `peak` (the evening),
    trough 04:00–05:00. `strength` fades the curve toward flat: 1.0 is the full day/night
    swing, 0.0 is no swing at all (every hour the same).

    Returns a factor in [0.35, 1.6]; divide drawn delays by it. Defaults reproduce the
    original curve exactly (peak 21:00, full strength).
    """
    h = hour % 24.0
    phase = 2 * math.pi * ((h - 4.5) % 24.0) / 24.0
    wave = 0.5 - 0.5 * math.cos(phase)
    d_eve = min((h - peak) % 24.0, (peak - h) % 24.0)
    eve_boost = math.exp(-0.5 * (d_eve / 2.5) ** 2)
    combined = 0.5 * wave + 0.5 * eve_boost
    norm = max(0.0, min(1.0, (combined - 0.005) / 0.84))
    full = 0.35 + 1.25 * norm
    return 1.0 + (full - 1.0) * max(0.0, min(1.0, strength))


@dataclass
class SessionPacer:
    """People come in sittings: a few searches close together, then a long gap, then again.

    Inside a sitting the gaps are seconds to a minute (clicking through, next search).
    Between sittings the gap is sized from the time and the hits left in the hour, so the
    planned hourly total still fits. The result is irregular: never a steady drip.

    One instance belongs to one lane: each lane has its own sittings, so lanes never
    share a sitting rhythm. `sitting_median` / `gap_median` come from the lane's
    shaping profile (drawn fresh each session); the defaults reproduce the old
    behaviour exactly.
    """
    rng: random.Random
    left: int = 0                       # hits left in the current sitting
    sitting_median: float = 3.0
    sitting_sigma: float = 0.6
    gap_median: float = 9.0

    @classmethod
    def from_profile(cls, rng: random.Random, profile: "ShapingProfile") -> "SessionPacer":
        """A sitting pacer shaped by one session's profile."""
        return cls(rng, sitting_median=profile.sitting_median, sitting_sigma=profile.sitting_sigma,
                   gap_median=profile.gap_median)

    def next_gap(self, hits_left: int, seconds_left: float, scale: float = 1.0,
                 now: float | None = None, align_to: float | None = None) -> float:
        """Wall-clock seconds to wait before the next hit.

        `align_to` (with `now`) holds a new sitting back until a shared moment — the
        lanes' sittings start together, so their traffic lands in one timeline instead
        of each lane keeping its own separate rhythm. Only a sitting start is held;
        gaps inside a sitting are never delayed.
        """
        if self.left > 0:
            self.left -= 1
            return lognormal_clipped(self.rng, self.gap_median, 0.7, 2.0, 90.0) * scale
        self.left = max(0, int(round(self.rng.lognormvariate(math.log(self.sitting_median),
                                                             self.sitting_sigma))) - 1)
        sittings_left = max(1.0, hits_left / self.sitting_median)
        mean_idle = max(20.0, seconds_left / sittings_left)
        idle = lognormal_clipped(self.rng, mean_idle * 0.7, 0.8, 20.0, 7200.0)
        gap = min(idle, max(30.0, seconds_left))
        if align_to is not None and now is not None:
            gap = max(gap, align_to - now)          # a sitting starts with the others, not alone
            gap = min(gap, max(30.0, seconds_left))
        return gap


@dataclass
class Budget:
    """Daily per-engine budget drain."""
    per_day: int
    spent: int = 0
    failures: int = 0
    history: list[float] = field(default_factory=list)  # spent timestamps for shrinkage
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    @property
    def remaining(self) -> int:
        return max(0, self.per_day - self.spent)

    @property
    def exhausted(self) -> bool:
        return self.remaining <= 0

    def record_hit(self, t: float) -> None:
        # Lane threads record hits at the same time: the count and the history must move together.
        with self._lock:
            self.spent += 1
            self.history.append(t)

    def record_failure(self, t: float) -> None:
        """Failures don't drain the hit budget and never stop the run (they are only counted for the statistics)."""
        with self._lock:
            self.failures += 1
            self.history.append(t)

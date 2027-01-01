"""Scheduler: identity lifetimes, budgets, engine dispatch across transports."""

from __future__ import annotations

import copy
import math
import random
import sys
import threading
import time
import urllib.parse
from collections import deque
from dataclasses import asdict, dataclass, field
from collections.abc import Callable

from . import core_logic as core
from .config import Profile
from .engines import RelatedNames
from .identity import Identity, make_identity
from .useragents import UaChooser
from .events import EventLog
from .members import DailyActivity
from .mixturn import MixTurn
from .pacing import Budget, Pacer, SessionPacer, ShapingProfile
from .transports import ClearnetTransport, HitResult, Target, TorTransport, Transport


def _onion_offline(result) -> bool:
    """Tor reports an unreachable .onion (offline, moved, or descriptor not found) with these."""
    e = (result.error or "").lower()
    return any(k in e for k in ("host unreachable", "ttl expired", "general socks server failure",
                                "0x04", "0x06", "0x01", "connection refused", "timed out", "timeout",
                                "sslerror", "ssl:", "certificate", "wrong version number"))   # a broken certificate: unusable too


def _no_descriptor(result) -> bool:
    """Tor could not fetch the onion service's descriptor (SOCKS 0xF0, "no HSDir available"): when it happens for several
    different sites in a row the fault is the hidden-service-directory lookup on this Tor, not those sites."""
    e = (result.error or "").lower()
    return any(k in e for k in ("0xf0", "hsdir", "hidden service director", "descriptor", "address not found"))


def _tor_side_failure(result) -> bool:
    """The visit failed inside Tor itself (introduction/rendezvous failed, no descriptor, Tor timed out), not at the
    site: the site did not get a chance to answer, so it must not be rested and the failure must not count against it."""
    e = (result.error or "").lower()
    return any(k in e for k in ("introduction failed", "rendezvous failed", "no hidden-service directory",
                                "descriptor", "0xf0", "0xf2", "0xf3", "onion connection timed out",
                                "timed out inside tor", "hsdir"))


SIDE_KINDS = ("dns", "packages", "files")     # not pages: they run alongside and are not part of the traffic mix
ONION_MAX_PER_HOUR = 60          # most onion pages planned in one hour, whatever the level and the mix
TOR_HELPERS = 2                  # most extra onion visits running alongside the Tor lane's own when it is behind the mix


class MaxFailuresExceeded(RuntimeError):
    """Raised when the daily data cap you set is reached (failures never stop the noise: a dead site is not a reason to quit)."""


@dataclass
class Lane:
    """One transport + its budget state and currently pinned identity."""
    name: str
    transport: Transport
    engines: list[str]
    budgets: dict[str, Budget]
    identity: Identity | None = None
    pacer: Pacer | None = None
    shaping: ShapingProfile | None = None   # this session's whole shaping machine, drawn fresh with the identity
    session_pacer: SessionPacer | None = None  # this lane's own sittings (never shared with another lane)
    hits_by_identity: int = 0
    ident_limit: int = 0                      # visits before the next new identity, drawn at random each time
    ident_expires: float = 0.0                # the identity is never kept past this time (at most two hours), drawn at random
    consecutive_failures: int = 0
    crawl_factory: object | None = None
    crawl_next: Target | None = None
    crawl_depth: int = 0
    follow_next: Target | None = None         # click-through chain: search -> result -> page
    search_factory: object | None = None
    onion_factory: object | None = None
    onion_next: Target | None = None
    onion_depth: int = 0
    gate: Callable[[], bool] | None = None    # e.g. "is Tor bootstrapped?"; closed = lane idles
    hits_total: int = 0
    failures_total: int = 0
    last_error: str | None = None
    last_hit_ts: float | None = None
    last_result_ok: bool | None = None        # how the latest visit went (True = worked), with its time
    last_result_ts: float | None = None
    err_kept: str | None = None               # the latest error, kept after later successes so you can see how long ago it was
    err_kept_ts: float | None = None
    err_times: list = field(default_factory=list)   # when errors happened (last hour only), for the count
    last_latency_ms: float | None = None
    pending_visit: Target | None = None       # a site we are searching for; the search's click goes to it
    visit_s: float | None = None              # how long a visit on this lane takes, a running average
    parent: "Lane | None" = None              # a helper's main lane: its visits are counted there (see _helper_loop)
    adult: object | None = None               # an adult.Session this lane is in the middle of (only when the user ticked Adult)
    linger: dict | None = None                # a long session on one page: {mode, url, engine, until, next_at}
    activity: object | None = None            # an activities.Activity this lane is in the middle of (shopping, reading up...)

    def note_result(self, ok: bool, error: str | None = None) -> None:
        now = time.time()
        self.last_result_ok, self.last_result_ts = ok, now
        if not ok:
            self.err_kept, self.err_kept_ts = error or "failed", now
            self.err_times.append(now)
        self.err_times = [t for t in self.err_times if now - t < 3600][-500:]

    @property
    def open(self) -> bool:
        return self.gate is None or bool(self.gate())


def build_lanes(profile: Profile, wordlist: list[str],
                rng: random.Random | None = None,
                tor_gate: Callable[[], bool] | None = None,
                tor_endpoint: Callable[[], tuple[str, str | None]] | None = None,
                clearnet_transport: Transport | None = None,
                plain_transport: Transport | None = None,
                tor_transport: Transport | None = None) -> list[Lane]:
    """Build the active lanes.

    The tor lane exists only when Tor is enabled and carries the onion engine only; ordinary web noise,
    DNS and package installs never go through Tor.
    `tor_endpoint` lets a managed Tor supply its (dynamic) socks/control address.
    """
    rng = rng or random.Random()
    lanes = []
    tr = profile.transports
    share = profile.clearnet_lane_count()

    def _budget(name: str, divisor: int) -> Budget:
        return Budget(per_day=max(1, profile.engines[name].budget_per_day // divisor))

    if tr.get("clearnet") and tr["clearnet"].enabled:
        names = profile.active_engines("clearnet")
        if clearnet_transport is None:
            # The plain lane's handshake must be a real browser's, not Python's: curl_cffi
            # when it is installed, plain requests only when it is not (and the app's
            # controller says so out loud and drops the plain lane instead — see
            # controller._plain_transport). The command line has no browser lane to fall
            # back on, so it keeps the requests lane and the dependency is required there.
            from .transports import CurlCffiTransport, curl_cffi_available
            clearnet_transport = (CurlCffiTransport(proxy=tr["clearnet"].proxy) if curl_cffi_available()
                                  else ClearnetTransport(proxy=tr["clearnet"].proxy))
        lanes.append(Lane(
            name="clearnet",
            transport=clearnet_transport,
            engines=names,
            budgets={n: _budget(n, share) for n in names},
        ))
        page_engines = [n for n in names if n not in ("dns", "packages", "files")]   # not browser work
        if plain_transport is not None and page_engines:
            lanes.append(Lane(name="clearnet-plain", transport=plain_transport, engines=page_engines,
                              budgets={n: _budget(n, share) for n in page_engines}))

    if tr.get("tor") and tr["tor"].enabled:
        t = tr["tor"]
        socks, control = (tor_endpoint() if tor_endpoint else (t.socks, t.control))
        names = profile.active_engines("tor")
        lanes.append(Lane(
            name="tor",
            transport=tor_transport or TorTransport(socks=socks, control=control,
                                                    identities_per_circuit=t.identities_per_circuit,
                                                    control_password=t.control_password,
                                                    share_browser=bool(getattr(t, "share_browser", False))),
            engines=names,
            budgets={n: _budget(n, 1 if n == "onion" else share) for n in names},
            gate=tor_gate,
        ))
    return [lane for lane in lanes if lane.engines]


def _shown(target) -> str:
    """How a request is shown to people: a DNS lookup by its name (not dns://server/name), a package or upload by
    what was run, anything else by its address."""
    if target.kind == "dns":
        return target.url.split("/", 3)[-1]
    if target.kind in ("pkg", "upload"):
        return target.note or target.url
    return target.url


@dataclass
class Runner:
    profile: Profile
    lanes: list[Lane]
    wordlist: list[str]
    clock: object = time.time          # injectable for tests
    local_hour_fn: object = None       # injectable: () -> float hour
    sleep_fn: object = time.sleep
    probe_fn: object = None            # injectable: (lane, identity, target) -> HitResult
    max_iterations: int = 10_000       # safety net for --once-style testing
    verbose: bool = False
    log: EventLog | None = None        # shared event log (UI visibility)
    stop_event: threading.Event | None = None
    tor_seeds: list[str] | None = None  # extra onion seeds from the profile
    queries: object | None = None      # QuerySource shared by all lanes (live/real queries)
    domains: object | None = None      # DomainPool (real popular domains)
    click_prob: float = 0.85           # chance a search is followed by opening a result
    rate: object | None = None         # RatePlanner: hourly plan (app mode). None = daily budgets (CLI/tests)
    dns_plan: object | None = None     # DnsPlan: which resolver DNS noise uses
    guard: object | None = None        # RealVisitGuard: hosts you really visited, which noise never looks up or visits
    mix: bool = False                  # app mode: lane shares + pattern from profile.traffic
    side_streams: tuple = ()           # engines that run on their own thread, alongside the main stream
    searches_elsewhere: object = None  # () -> bool: the browser extension is making this persona's searches now

    def __post_init__(self) -> None:
        self.rng = random.Random()
        self._ident_counter = 0
        if self.clock is None:
            self.clock = time.time
        self.hit_log: deque[dict] = deque(maxlen=500)
        self._activity = DailyActivity()
        self._former_member_bytes = 0
        self.save_history = True        # Panic turns this off so late visits are not written back to disk
        self.started_at = time.time()
        self.day = time.localtime().tm_yday
        self.members: dict[str, Runner] = {}
        self.primary: Runner | None = None
        self.paused = False
        self._hit_seq = 0
        self.day_failures = 0           # counted for the statistics only: failures never pause or stop the noise
        self.day_onion_failures = 0
        self.last_beat = time.time()    # the main loop's heartbeat, for the keep-alive watchdog
        self.last_onion_ok = 0.0        # the last successful onion visit (0 = none yet), for the keep-alive watchdog.
        # Never "now" at start: the watchdog takes a newer time for a page that loaded, so a restart of the noise
        # used to switch the Tor alarm off and send the Tor ladder back to its first step with nothing loaded.
        self.tor_since = self.started_at        # the Tor ladder's clock; a restart of the noise keeps it (carry_over)
        self.session_started = self.started_at  # "Running for": a restart (settings, Max traffic, keep-alive) keeps it
        self._carry_hour: dict | None = None    # this hour's spending from the run before, applied by plan_hour
        self.onion_streak = 0           # onion hits failed in a row (across different sites)
        self.door_faults: list[float] = []   # when onion visits failed on Tor's SOCKS door itself (torfast.py reads these)
        self.nodesc_streak = 0          # of those, how many in a row could not fetch the site's descriptor (no HSDir)
        self._nodesc_fix_at: float = 0.0
        self.on_tor_trouble = None      # callback(level): 1 = ask Tor for fresh circuits, 2 = restart Tor
        self._tor_fix_at: list[float] = []
        self._onion_gap = core.ONION_FIX_EVERY * core.scale(self.rng.random())   # least time between fixes, drawn
        self._nodesc_gap = core.NODESC_EVERY * core.scale(self.rng.random())
        self.hour: int | None = None
        self.hour_target = 0.0
        self._pace: tuple[float, float] | None = None   # (min_delay, max_delay) for this hour
        self._rec_lock = threading.RLock()               # the main stream and side streams both record hits;
                                                       # re-entrant: a side stream holds it while recording a hit
        self._side_threads: list[threading.Thread] = []
        # One thread per lane (see run_forever): a long session on one lane must never block the others.
        # Each lane has its own transport, budgets, identity, pacer, shaping profile, sitting pacer and
        # linger state, so a lane thread only touches its own lane; what lanes share (the hit log, the hit
        # counter and the Tor streaks) is guarded by _rec_lock or is thread-safe. Nothing mutable about
        # timing is shared between lanes: a trigger on one lane can never change another lane's rhythm.
        self._lane_threads: list[threading.Thread] = []
        self._helper_threads: list[threading.Thread] = []     # extra Tor visits alongside, when Tor is behind the mix
        self.related = RelatedNames(random.Random())     # names on the pages that were opened, for lookups (in memory only)
        self._related_share = random.Random().uniform(0.35, 0.65)
        self.deny_hosts: set[str] = set()                # hosts spreading malware: not even looked up
        self.turns = MixTurn(random.Random())            # draws which kind of page visit comes next (app mode)
        self.plan_note = ""                              # why this hour's amount is lower than the level says, if it is
        self._current: dict[str, dict] = {}              # lane name -> the visit that lane is on right now
        self._current_lock = threading.Lock()
        self._shaping_history: deque[dict] = deque(maxlen=200)   # each fresh profile, for troubleshooting;
        # in memory only: gone when the app stops, like everything else. The history is what lets a developer
        # (or a future version of this app) see what shaping past sessions actually used, instead of guessing.
        self._next_window_at: float = 0.0                # when the lanes' next shared sitting starts (see below)
        tc = getattr(self.profile, "traffic", None)
        self._mobile_now = tc.mobile_share if tc else 0.35
        self._lane_factor: dict[str, float] = {}
        self.mix_hold_until = 0.0          # after a nudge: keep the mix exactly as set (no drift or alternating) until then
        self._lane_wobble: dict[str, float] = {}
        self._engine_factor: dict[str, float] = {}
        self._engine_wobble: dict[str, float] = {}
        self._mobile_wobble = 0.0
        self._alt_lane, self._alt_left = None, 0
        self.bytes_today = 0
        self._host_last: dict[str, float] = {}
        ex = getattr(self.profile, "extras", None)
        from .engines import SearchMix, configure_dns
        self.search_mix = SearchMix.from_extras(ex)
        configure_dns(True)       # away from your normal DNS, lookups are always encrypted
        self._ua = UaChooser(self.rng, self.profile.identity,
                             mobile=lambda: (self._mobile_now, tc.device if tc else "iPhone 13"))
        self._hour_end = 0.0

    @property
    def paused(self):
        return (self.primary and self.primary.paused) or self._paused

    @paused.setter
    def paused(self, value):
        self._paused = value

    def _emit(self, level: str, source: str, msg: str, **data) -> None:
        if self.log:
            if self.primary is not None:
                msg = f"{self.profile.name}: {msg}"
            self.log.add(level, source, msg, data or None)

    def _stopped(self) -> bool:
        return bool(self.stop_event and self.stop_event.is_set())

    def _set_current(self, lane: Lane, rec: dict) -> None:
        # Keyed by lane and thread: the main stream and the side streams can be on the same lane at once.
        with self._current_lock:
            if self.primary or self.members:
                rec = dict(rec, member=self.profile.name)
            self._current[f"{lane.name}#{threading.get_ident()}"] = rec

    def _clear_current(self, lane: Lane) -> None:
        with self._current_lock:
            self._current.pop(f"{lane.name}#{threading.get_ident()}", None)

    def _current_all(self) -> list[dict]:
        """Every visit in progress right now (any number, across lanes and side streams), oldest first."""
        with self._current_lock:
            return sorted((dict(r) for r in self._current.values()), key=lambda r: r.get("started", 0))

    def _current_snapshot(self) -> dict | None:
        """The visit in progress, for the UI: the most recently started one across all lanes, if any."""
        with self._current_lock:
            if not self._current:
                return None
            return dict(max(self._current.values(), key=lambda r: r.get("started", 0)))

    @property
    def current(self) -> dict | None:
        """Backwards-compatible view of the visit in progress (single-threaded callers)."""
        return self._current_snapshot()

    @property
    def personal_bytes(self) -> int:
        # A former member still uses part of the household cap, not part of the first person's own total.
        return self.bytes_today - self._former_member_bytes

    def activity_today(self) -> dict:
        with self._rec_lock:
            return asdict(self._activity)

    def forget_history(self) -> None:
        with self._rec_lock:
            self.save_history = False
            self._activity = DailyActivity()

    def stats(self) -> dict:
        """Snapshot for the UI: per-lane and per-engine budgets and health."""
        lanes = []
        for lane in self.lanes:
            lanes.append({
                "name": lane.name, "open": lane.open,
                "dimmed": bool(getattr(lane.transport, "dimmed", False)),
                "hits": lane.hits_total, "failures": lane.failures_total,
                "last_error": lane.last_error, "last_hit_ts": lane.last_hit_ts,
                "last_result": (None if lane.last_result_ok is None else "success" if lane.last_result_ok else "fail"),
                "last_result_ts": lane.last_result_ts,
                "last_error_kept": lane.err_kept, "last_error_ts": lane.err_kept_ts,
                "errors_last_hour": sum(1 for t in lane.err_times if time.time() - t < 3600),
                "latency_ms": lane.last_latency_ms,
                "linger": (lane.linger or {}).get("mode"),
                "identity": (lane.identity.persona if lane.identity and hasattr(lane.identity, "persona") else None),
                "engines": {e: {"spent": b.spent, "per_day": b.per_day, "failures": b.failures}
                            for e, b in lane.budgets.items()},
            })
        ex = getattr(self.profile, "extras", None)
        return {"lanes": lanes, "paused": self.paused, "uptime": int(time.time() - self.session_started),
                "current": self._current_snapshot(), "current_all": self._current_all(),
                "bytes_today": self.bytes_today, "data_cap_mb": ex.daily_data_mb if ex else 0}

    # ── hourly plan (app mode) ──────────────────────────────────────────────
    def _lane_base(self) -> dict[str, float]:
        """Relative weight of each lane from Settings → Traffic mix."""
        tc = self.profile.traffic
        names = {l.name for l in self.lanes}
        has_plain = "clearnet-plain" in names
        main_tr = next((l.transport for l in self.lanes if l.name == "clearnet"), None)
        main_is_browser = bool(getattr(main_tr, "is_browser", False))   # any real browser, plugin included
        base = {"clearnet": tc.browser + (0 if has_plain or main_is_browser else tc.plain),
                "clearnet-plain": tc.plain, "tor": tc.onion}
        return {n: max(0.0, base.get(n, 1.0)) for n in names}

    def _update_mix(self) -> None:
        """Once an hour: move the lane shares and the phone share according to the pattern."""
        tc = self.profile.traffic
        base = self._lane_base()
        # every kind of activity (searches, link-following, DNS, installs) also wanders on its own, a little, whatever
        # the pattern: no two kinds keep a fixed ratio hour after hour
        for e in {e for lane in self.lanes for e in lane.engines}:
            self._engine_wobble[e] = 0.6 * self._engine_wobble.get(e, 0.0) + self.rng.gauss(0, 0.25)
            self._engine_factor[e] = math.exp(self._engine_wobble[e])
        if time.time() < self.mix_hold_until:            # just nudged: give the person the mix they asked for
            self._lane_factor = {n: 1.0 for n in base}
            self._mobile_now = tc.mobile_share
        elif tc.pattern == "drift":                       # wander slowly; each hour keeps most of the last
            for n in base:
                self._lane_wobble[n] = 0.7 * self._lane_wobble.get(n, 0.0) + self.rng.gauss(0, 0.2)
                self._lane_factor[n] = math.exp(self._lane_wobble[n])
            self._mobile_wobble = 0.7 * self._mobile_wobble + self.rng.gauss(0, 0.3)
            self._mobile_now = min(0.95, max(0.0, tc.mobile_share * math.exp(self._mobile_wobble)))
        elif tc.pattern == "alternate":                   # one kind at a time, for 1-3 hours
            if self._alt_left <= 0 or self._alt_lane not in base:
                live = [n for n, w in base.items() if w > 0] or list(base)
                self._alt_lane = self.rng.choices(live, weights=[base[n] or 1 for n in live])[0]
                self._alt_left = self.rng.randint(1, 3)
                self._mobile_now = 0.9 if self.rng.random() < tc.mobile_share else 0.05
            self._alt_left -= 1
            # the active kind gets ~95% of this hour whatever its weight; the rest share ~5%
            others = sum(w for n, w in base.items() if n != self._alt_lane) or 1.0
            self._lane_factor = {n: (1.0 / (base[n] or 1.0) if n == self._alt_lane else 0.05 / others)
                                 for n in base}
        else:                                             # blend: the same mix every hour
            self._lane_factor = {n: 1.0 for n in base}
            self._mobile_now = tc.mobile_share

    def engine_shares(self) -> dict[tuple[str, str], float]:
        """(lane, engine) -> share of all actions.

        App mode (mix): lane shares from Settings → Traffic mix (moved by the pattern), then
        the engines' relative weights inside each lane. Otherwise: engine weights only."""
        if self.mix and getattr(self.profile, "traffic", None) is not None:
            base = self._lane_base()
            lane_w = {n: base[n] * self._lane_factor.get(n, 1.0) for n in base}
            tot_l = sum(lane_w.values()) or 1.0
            out = {}
            for lane in self.lanes:
                ew = {e: max(0.0, float(self.profile.engines[e].budget_per_day)) * self._engine_factor.get(e, 1.0)
                      for e in lane.engines}
                # The mix is about pages. Lookups, installs and file transfers run alongside, in proportion to their
                # lane's pages; counted inside the lane's share they used to eat most of it, so "60% Tor" was planned
                # as nearly 90% of the pages and about 90 onion visits an hour, which Tor cannot do.
                tot_e = sum(v for e, v in ew.items() if e not in self.side_streams) or sum(ew.values()) or 1.0
                for e, v in ew.items():
                    out[(lane.name, e)] = lane_w[lane.name] / tot_l * v / tot_e
            return out
        w = {}
        for lane in self.lanes:
            for e in lane.engines:
                w[(lane.name, e)] = max(0.0, float(self.profile.engines[e].budget_per_day))
        tot = sum(w.values()) or 1.0
        return {k: v / tot for k, v in w.items()}

    def _page_shares(self) -> dict[tuple[str, str], float]:
        shares = self.engine_shares()
        if self.side_streams:
            # side streams (DNS lookups, package installs) run alongside, not instead: the main kinds share
            # 100% between themselves, and each side stream adds its own proportional amount on top.
            main = sum(v for (ln, e), v in shares.items() if e not in self.side_streams) or 1.0
            shares = {k: v / main for k, v in shares.items()}
        return shares

    def _next_shared_window(self) -> float:
        """The next moment every lane's new sitting starts together.

        Lanes used to start their sittings whenever each one happened to go quiet, so each
        lane kept its own separate rhythm — an observer could pull the streams apart by
        timing alone. Now sittings start on shared windows, a few minutes apart, so the
        lanes' traffic lands in one mixed timeline: fragments of every lane's noise in
        the same window, not one clean stream per lane. A window is only a starting
        point — each lane still waits its own jittered gap inside the sitting, and a
        sitting is never held past what the hour has left.
        """
        now = self.clock()
        if self._next_window_at <= now:
            self._next_window_at = now + self.rng.uniform(120.0, 300.0)   # windows every 2–5 minutes
        return self._next_window_at

    def plan_hour(self, hour: int) -> float:
        """Set this hour's per-engine allowances and pacing from the RatePlanner."""
        if self.mix:
            self._update_mix()
        if not self._active_hour(hour):                  # outside your active hours: nothing this hour
            self.hour, self.hour_target = hour, 0.0
            for lane in self.lanes:
                for b in lane.budgets.values():
                    b.per_day, b.spent, b.failures = 0, 0, 0
            self._emit("info", "scheduler", f"Hour {hour:02d}:00 is outside your active hours: resting.")
            return 0.0
        shares = self._page_shares()
        search_share = sum(v for (ln, e), v in shares.items() if e == "search") or 0.3
        total = self.rate.actions_for_hour(hour, search_share)
        onion = sum(v for (ln, e), v in shares.items() if e == "onion")
        self.plan_note = ""
        if self.mix and onion * total > ONION_MAX_PER_HOUR:
            # Onion sites are small and Tor is slow: past this the mix could only be kept by falling behind it.
            total = ONION_MAX_PER_HOUR / onion
            self.plan_note = (f"The amount is held to about {total:.0f} pages this hour: more would need over "
                              f"{ONION_MAX_PER_HOUR} onion visits to keep your mix.")
        self.hour, self.hour_target = hour, total
        now = time.localtime()
        self._hour_end = self.clock() + (3600 - now.tm_min * 60 - now.tm_sec)
        for lane in self.lanes:
            for e, b in lane.budgets.items():
                x = total * shares.get((lane.name, e), 0)
                b.per_day = int(x) + (1 if self.rng.random() < x - int(x) else 0)   # unbiased rounding
                b.spent = b.failures = 0          # failures are this hour's, not the day's: yesterday's failures
                                                  # used to feed the backoff all day (see the Tor lane fix)
        carry, self._carry_hour = self._carry_hour, None
        if carry and carry.get("day") == self.day and carry.get("hour") == hour:
            # The noise was restarted this hour (settings applied, Max traffic, keep-alive): what was already sent
            # counts, so a restart never hands out a fresh hour's allowance on top.
            for lane in self.lanes:
                for e, b in lane.budgets.items():
                    spent, fails = carry["spent"].get((lane.name, e), (0, 0))
                    b.spent, b.failures = spent, fails
        gap = 3600.0 / max(total, 0.25)
        # The hour's base delay range only: each lane draws its own shaping profile around
        # it when its identity rotates (see _identity_pacer_for), so lanes never share one
        # timing machine. A new hour never reaches into a lane mid-session and re-times it.
        self._pace = (max(1.0, gap * 0.35), max(2.0, gap * 1.35))
        self._emit("info", "scheduler", f"Hour {hour:02d}:00 plan: about {total:.0f} actions "
                   f"({self.profile.rate.mode}, level {self.profile.rate.level:g})."
                   + (f" {self.plan_note}" if self.plan_note else ""))
        return total

    def _activity_says_wait(self) -> bool:
        """Settings → Extras → Your own activity. True = skip a turn (after sleeping)."""
        ex = getattr(self.profile, "extras", None)
        if ex is None or ex.activity == "off":
            return False
        if not hasattr(self, "_netwatch"):
            from .netwatch import Balancer, NetWatch
            self._netwatch, self._nw_next, self._nw_bytes, self._nw_said = NetWatch(), 0.0, 0, ""
            self._balancer, self._nw_at = Balancer(), time.monotonic()
        now = time.monotonic()
        if now >= self._nw_next:
            noise = self.bytes_today - self._nw_bytes
            self._netwatch.sample(noise)
            if hasattr(self, "_balancer"):
                self._balancer.update(self._netwatch.rate_kbps, noise * 8 / 1000 / max(0.5, now - self._nw_at))
            self._nw_bytes, self._nw_next, self._nw_at = self.bytes_today, now + 15, now
        nw = self._netwatch
        if ex.activity == "balance" and hasattr(self, "_balancer") and self.rng.random() < self._balancer.skip:
            if self._nw_said != "balance":
                self._emit("info", "scheduler", f"You're using the connection ({nw.rate_kbps:.0f} kbit/s): less noise, "
                                                "so your total traffic stays the same.")
                self._nw_said = "balance"
            lo, hi = getattr(self, "_pace", None) or (5.0, 15.0)
            self.sleep_fn(self.rng.uniform(lo, hi))
            return True
        self._nw_said = ""
        return False

    def _entry_for_next_identity(self) -> dict:
        """Whose browser makes the next requests: you, or (household masking) another member."""
        ex = getattr(self.profile, "extras", None)
        if ex is None or not ex.household:
            return self._ua.choose()
        if not hasattr(self, "_household"):
            from .household import Household
            from .useragents import sample_entry
            tc = self.profile.traffic
            self._household = Household(ex.household_size, ex.interest_salt, sample_entry=sample_entry,
                                        mobile_share=tc.mobile_share, device=tc.device)
        member = self._household.pick(self.rng)
        return member["entry"] if member["entry"] is not None else self._ua.choose()

    def _tor_recover(self, lane: Lane) -> None:
        """Recover from a failed Tor visit at once: new identity, fresh circuits, a different site — never a sleep.
        A Tor failure is usually Tor's circuit or the site's introduction point, and waiting 5 minutes after each
        one left the Tor lane nearly idle all day. So: rotate the lane identity immediately, ask Tor for fresh
        circuits (NEWNYM) at most once every 10 seconds — Tor itself ignores faster NEWNYM signals, and hammering
        the control port buys nothing — and let the next visit draw a fresh site from the walk (the failure branch
        below resets onion_next). If no control port is available the lane still moves on to another site at once.
        The 10-second cap is the only guard here, and it caps identity requests, not visits: visits never wait."""
        now = self.clock()
        last = self.__dict__.get("_tor_recover_at")
        if not core.may_ask_for_identity(now, last):
            return
        self.__dict__["_tor_recover_at"] = now
        ok = False
        for fn in ("renew_circuits", "reconnect"):
            try:
                ok = bool(getattr(lane.transport, fn, lambda: False)())
            except Exception:
                ok = False
            if ok:
                break
        if not ok and self.on_tor_trouble is not None:
            try:
                self.on_tor_trouble(1)
                ok = True
            except Exception as exc:
                self._emit("warn", "scheduler", f"Could not fix Tor: {exc!r}")
        self._emit("info", "tor", "A Tor visit failed: asked Tor for a new identity and fresh circuits, "
                   f"moving on to another site at once{'' if ok else ' — control port unavailable, new circuits only'}.")

    def _tor_patience(self, lane: Lane, eng_name: str, target: Target, result: HitResult) -> None:
        """Act like a patient person on Tor: a failed onion page is usually worth one more try (80% of the time,
        decided by a random draw, never every time — a person doesn't always reload), a minute or so later; get a
        new identity after a run of failures, and let circuits change every so often on their own. A site that
        fails twice in a row is rested instead (see _onion_seen_dead), so it is not retried while it is resting."""
        now = self.clock()
        st = self.__dict__.setdefault("_tor_state", {"streak": 0, "retried": set(),
                                                     "next_newnym": now + self.rng.uniform(*core.ROUTINE_NEWNYM)})
        st.setdefault("limit", self.rng.randint(*core.FAIL_LIMIT))
        if result.ok:
            st["streak"] = 0
        else:
            # People don't react the same way every time: usually reload a bit later, sometimes just
            # go elsewhere, sometimes ask for a new identity first and then reload (rules: core.patience).
            p = core.patience(self.rng.random(), eng_name == "onion", target.url in st["retried"],
                              eng_name == "onion" and self._onion_is_dead(target.url), len(st["retried"]),
                              st["streak"], st["limit"])
            st["streak"] = p["streak"]
            if p["retry"]:
                st["retried"].add(target.url)
                lane.__dict__["onion_retry"] = (target.url, now + self.rng.uniform(*core.RETRY_WAIT))
            if p["reconnect"]:
                st["streak"] = 0
                st["limit"] = self.rng.randint(*core.FAIL_LIMIT)
                ok = getattr(lane.transport, "reconnect", lambda: False)()
                self._emit("info", "tor", "Several Tor requests failed in a row; asked Tor for a new identity "
                           f"(fresh circuits){'' if ok else ' — control port unavailable, new circuits only'}.")
                st["next_newnym"] = now + self.rng.uniform(*core.ROUTINE_NEWNYM)
                return
        if now >= st["next_newnym"]:
            st["next_newnym"] = now + self.rng.uniform(*core.ROUTINE_NEWNYM)
            if getattr(lane.transport, "renew_circuits", lambda: False)():
                self._emit("info", "tor", "Switched to new Tor circuits (routine, every 10-40 minutes).")

    def _rest_host(self, host: str, seconds: float) -> None:
        self.__dict__.setdefault("_rested", {})[host] = time.time() + seconds

    def _host_rested(self, url: str) -> bool:
        import urllib.parse as _up
        h = (_up.urlparse(url).hostname or "").removeprefix("www.")
        return time.time() < self.__dict__.get("_rested", {}).get(h, 0.0)

    def _dead_path(self):
        from .paths import app_dir
        return app_dir() / "onion_dead.json"

    def _dead_sites(self) -> dict:
        """Onion sites that kept failing: host -> (misses, rest until). Kept between runs, so a site that is
        down is not retried every time the app starts."""
        d = self.__dict__.get("_onion_dead")
        if d is None:
            import json
            try:
                if self.rate is None or self.primary:       # only the primary owns the on-disk cache
                    raise OSError
                raw = json.loads(self._dead_path().read_text(encoding="utf-8"))
                d = {h: (int(v[0]), float(v[1])) for h, v in raw.items()}
            except (OSError, ValueError, TypeError, IndexError):
                d = {}
            self.__dict__["_onion_dead"] = d
        return d

    def _onion_seen_dead(self, url: str) -> None:
        import urllib.parse as _up
        host = _up.urlparse(url).hostname or ""
        dead = self._dead_sites()
        fails, _ = dead.get(host, (0, 0.0))
        fails += 1
        if fails >= 2:
            # Two failures in a row: give up on it for a long while — an hour or two, drawn at random, and
            # never more than that. Two hours is also the longest a session lasts, so the rest never outlives
            # the session it happened in. After the rest it may be tried (and retried once) again.
            scale = getattr(self.profile, "realtime_scale", 1.0) or 1.0
            dead[host] = (fails, time.time() + self.rng.uniform(3600, 7200) * scale)
            st = self.__dict__.get("_tor_state")
            if st is not None:
                st.get("retried", set()).discard(url)
        else:
            dead[host] = (fails, 0.0)
        self._save_dead()

    def _onion_seen_alive(self, url: str) -> None:
        import urllib.parse as _up
        host = _up.urlparse(url).hostname or ""
        if self._dead_sites().pop(host, None) is not None:
            self._save_dead()

    def _save_dead(self) -> None:
        import json
        if self.rate is None or self.primary:
            return
        try:
            self._dead_path().write_text(json.dumps({h: list(v) for h, v in self._dead_sites().items()}), encoding="utf-8")
        except OSError:
            pass

    def _onion_is_dead(self, url: str) -> bool:
        import urllib.parse as _up
        fails, until = self._dead_sites().get(_up.urlparse(url).hostname or "", (0, 0.0))
        return fails >= 2 and time.time() < until

    def _active_hour(self, hour: int) -> bool:
        ex = getattr(self.profile, "extras", None)
        if ex is None or not ex.active_hours:
            return True
        a, b = int(ex.active_from), int(ex.active_to)
        return (a <= hour < b) if a < b else (hour >= a or hour < b) if a > b else True

    def _onion_nodesc(self) -> None:
        """Several different onion sites in a row could not be looked up ("no HSDir available"). Retry quickly instead of
        waiting for the slower general rule: 2 in a row = fresh circuits (new identity); 4 in a row, and 90 s after that, =
        restart Tor. At most one step every 90 s. Never stops the noise."""
        now = self.clock()
        level, streak, fix_at = core.nodesc(self.nodesc_streak, now, self._nodesc_fix_at, self._nodesc_gap)
        self.nodesc_streak = streak
        if level is None or self.on_tor_trouble is None:
            return
        self._nodesc_fix_at = fix_at
        self._nodesc_gap = core.NODESC_EVERY * core.scale(self.rng.random())     # the next gap is its own
        self._emit("warn", "tor", f"{self.nodesc_streak or 4} onion sites in a row could not be looked up (no hidden-service "
                   f"directory answered): {'restarting Tor' if level == 2 else 'asking Tor for fresh circuits'}.")
        try:
            self.on_tor_trouble(level)
        except Exception as exc:
            self._emit("warn", "scheduler", f"Could not fix Tor: {exc!r}")

    def _onion_trouble(self) -> None:
        """Many onion hits failing in a row: one dead site is normal (the walk simply moves to another), but a long run of
        them may mean Tor itself is stuck. Ask for fresh circuits first, then restart Tor if that does not help. Never stops."""
        if self.on_tor_trouble is None:
            self.onion_streak += 1
            return
        level, self.onion_streak, self._tor_fix_at = core.onion_trouble(self.onion_streak, self.clock(), self._tor_fix_at,
                                                                         self._onion_gap)
        if level is None:
            return
        self._onion_gap = core.ONION_FIX_EVERY * core.scale(self.rng.random())   # the next gap is its own
        try:
            self.on_tor_trouble(level)
        except Exception as exc:
            self._emit("warn", "scheduler", f"Could not fix Tor: {exc!r}")

    def _data_capped(self) -> bool:
        ex = getattr(self.profile, "extras", None)
        if self.primary and self.primary._data_capped():
            return True
        return bool(ex and ex.daily_data_mb > 0
                    and self.bytes_today + sum(r.bytes_today for r in self.members.values()) >= ex.daily_data_mb * 1_000_000)

    def reset_budgets(self) -> None:
        for lane in self.lanes:
            for b in lane.budgets.values():
                b.spent = b.failures = 0
                b.history.clear()
            lane.hits_by_identity = lane.consecutive_failures = 0
            lane.hits_total = lane.failures_total = 0          # "Hits today" and "Failures" start again at midnight
        self.day_failures = self.day_onion_failures = 0
        with self._rec_lock:
            self.bytes_today = self._former_member_bytes = 0
            self._activity = DailyActivity()
        self._emit("info", "scheduler", "New day — daily budgets reset.")

    def _probe(self, lane: Lane, identity: Identity, target: Target) -> HitResult:
        if self.probe_fn:
            return self.probe_fn(lane, identity, target)
        if target.kind == "dns":
            return self._dns_probe(target)
        if target.kind == "pkg":
            return self._pkg_probe(lane, target)
        t0 = time.time()
        res = lane.transport.hit(identity, target)
        total = (time.time() - t0) * 1000.0
        res.latency_ms = getattr(res, "load_ms", None) or total     # page load only; time on page separate
        return res

    def _guard_host(self, target: Target) -> str | None:
        """The host a noise target would look up or visit, whatever kind it is (None when it has none)."""
        if target.kind == "dns":
            return target.url[len("dns://"):].partition("/")[2] or None
        if target.kind == "html":
            import urllib.parse as _up
            return _up.urlparse(target.url).hostname
        return None

    def _dns_probe(self, target: Target) -> HitResult:
        """Raw crafted-UDP DNS on the clearnet lane; the hit IS the packet."""
        from .engines import DnsNoise, build_dns_query
        rest = target.url[len("dns://"):]
        server, _, domain = rest.partition("/")
        if not domain:
            return HitResult(None, error="malformed dns target")
        if self.guard is not None and self.guard.blocks(domain):
            # A site you really visited: the noise leaves it alone, so this lookup never happens.
            return HitResult(None, error=f"skipped: you really visit {domain}, so the noise leaves it alone")
        if server == "system" and self.dns_plan is not None \
                and getattr(self.dns_plan.cfg, "mode", None) == "secure":
            # No secure resolver is answering, and the plan fell back to your normal DNS: refuse instead.
            # Your normal DNS is the oracle for your real browsing — noise must never ask it anything.
            return HitResult(None, error="skipped: no secure DNS resolver is answering, so this lookup "
                                         "was not sent to your normal DNS")
        packet = build_dns_query(domain, qid=self.rng.randint(0, 0xFFFF))
        ex = getattr(self.profile, "extras", None)
        if server == "system":
            if DnsNoise.resolve_system(domain, timeout=target.timeout):
                res = HitResult(200, "")
                burst = self._dns_burst(server, domain, None)
                res.burst_answers = len(burst)
                res.bytes, res.detail = 100 * (1 + len(burst)), self._burst_text(burst)
                return res
            return HitResult(None, error="lookup via your normal DNS failed")
        noise = DnsNoise(self.rng, self.wordlist, self.domains)
        if noise.fire(packet, server, timeout=target.timeout):
            if ex is not None and ex.browser_dns:        # browsers also ask for IPv6 and HTTPS records
                for qtype in ("AAAA", "HTTPS"):
                    noise.fire(build_dns_query(domain, self.rng.randint(0, 0xFFFF), qtype), server, timeout=1.5)
            res = HitResult(200, "")
            burst = self._dns_burst(server, domain, noise)
            res.burst_answers = len(burst)
            res.bytes = (300 if ex is not None and ex.browser_dns else 100) * (1 + len(burst))
            res.detail = self._burst_text(burst)
            return res
        return HitResult(None, error=f"dns query to {server} failed")

    DNS_BURST_CHANCE = 0.85          # most lookups in real traffic come from a page load, so most are followed by a burst

    @staticmethod
    def _burst_text(hosts: list[str]) -> str | None:
        """Shown with the lookup in Requests and the App log, so the burst is visible."""
        if not hosts:
            return None
        more = f" and {len(hosts) - 4} more" if len(hosts) > 4 else ""
        return f"+ page-load burst of {len(hosts)} lookups: {', '.join(hosts[:4])}{more}"

    def _dns_burst(self, server: str, domain: str, noise) -> list[str]:
        """The lookups a page load makes right after the site's own (fonts, scripts, other sites), a few tens of
        milliseconds apart. Returns the names that answered. They are part of the one DNS hit, not extra hits."""
        ex = getattr(self.profile, "extras", None)
        if ex is None or not getattr(ex, "dns_bursts", False) \
                or self.rng.random() >= self.DNS_BURST_CHANCE * self.rng.uniform(0.85, 1.1):
            return []
        from .engines import DnsNoise, build_dns_query, burst_hosts
        done: list[str] = []
        for host in burst_hosts(self.rng, self.domains, domain, self.related.near(domain)):
            if self.guard is not None and self.guard.blocks(host):
                continue                               # a site you really visit: not even in a burst
            if self._stopped():
                break
            self.sleep_fn(self.rng.uniform(0.02, 0.35))
            if server == "system":
                ok = bool(DnsNoise.resolve_system(host, timeout=2.0))
            else:
                ok = bool(noise.fire(build_dns_query(host, self.rng.randint(0, 0xFFFF)), server, timeout=1.5))
            if ok:
                done.append(host)
        return done

    def _packages(self, lane: Lane):
        pk = self.__dict__.get("_pkg")
        if pk is None:
            from .packages import PackageNoise
            from .paths import app_dir
            proxy = getattr(lane.transport, "proxy", None)
            pk = self.__dict__["_pkg"] = PackageNoise(app_dir() / "packages", self.rng,
                                                      persona=self.profile.extras.persona,
                                                      proxy=proxy if isinstance(proxy, str) else None)
        return pk

    def _pkg_probe(self, lane: Lane, target: Target) -> HitResult:
        """A real pip/npm command in legalPrivacy's own throwaway environment."""
        action, _, pkg = target.url[len("pkg://"):].partition("/")
        t0 = time.time()
        r = self._packages(lane).do(action, pkg)
        res = HitResult(200 if r["ok"] else None, "", error=r["error"])
        res.bytes, res.latency_ms = r["bytes"], (time.time() - t0) * 1000.0
        return res

    def _dns_label(self, server: str) -> str:
        if self.dns_plan is not None:
            for ip, label in self.dns_plan.secure_servers():
                if ip == server:
                    return f"{label} ({ip})"
        return server

    def _local_hour(self) -> float | None:
        if self.local_hour_fn:
            return self.local_hour_fn()
        return ((time.localtime().tm_hour * 60 + time.localtime().tm_min) / 60.0)

    def _identity_pacer_for(self, lane: Lane) -> tuple[Identity, Pacer]:
        """Pin one identity (and its pacer) per circuit/proxy lifetime.

        Tor rotations also signal NEWNYM so the circuit itself turns over,
        not just the fingerprint.
        """
        base = getattr(lane.transport, "identities_per_circuit", None) or 10
        limit = getattr(lane, "ident_limit", None) or base
        now = self.clock()
        aged = lane.identity is not None and lane.ident_expires and now >= lane.ident_expires
        if aged:
            lane.linger = None            # a session ends with its identity: nothing goes on for more than two hours
            lane.adult = None
            lane.activity = None
        busy = lane.adult is not None or lane.activity is not None      # the same person finishes what they are doing
        if lane.identity is None or (lane.hits_by_identity >= limit and not busy) or aged:
            # A new identity after a random number of visits, usually a handful and now and then more (log-normal, median
            # about 40% of the configured number), instead of every Nth visit exactly: a fixed count is itself a pattern.
            lane.ident_limit = max(1, round(base * self.rng.lognormvariate(-0.9, 0.7)))
            self._ident_counter += 1
            lane.identity = make_identity(self.rng, self._ident_counter, self.wordlist,
                                          entry=self._entry_for_next_identity())
            # A new identity starts a new session, and a new session draws a fresh shaping
            # machine for this lane only: its own waits, sitting size, evening peak, burst
            # shape and whether big pages arrive in pieces — every value drawn from a range,
            # so no two sessions on any lane shape their traffic the same way. The hour's
            # base range centres the draw; it never fixes it.
            base_min, base_max = self._pace or (3.0, 25.0)
            from .interests import persona_rhythm   # the persona decides when its person is online, too
            lane.shaping = ShapingProfile.draw(self.rng, base_min, base_max,
                                               rhythm=persona_rhythm(getattr(self.profile.extras, "persona", "")))
            lane.pacer = Pacer(self.rng,
                               pace_multiplier=lane.identity.pace_multiplier,
                               realtime_scale=self.profile.realtime_scale)
            lane.pacer.sleep_fn = self.sleep_fn
            lane.pacer.apply_profile(lane.shaping)
            lane.session_pacer = SessionPacer.from_profile(self.rng, lane.shaping)
            shaping = getattr(lane.transport, "apply_shaping", None)
            if shaping is not None:
                shaping(lane.shaping)      # the burst's size and order change with the session too
            self._shaping_history.append({"ts": time.time(), "lane": lane.name,
                                          "identity": lane.identity.id, **lane.shaping.summary()})
            s = lane.shaping.summary()
            self._emit("info", lane.name,
                       f"New shaping for this session: waits {s['waits_s'][0]}–{s['waits_s'][1]}s, "
                       f"sittings of about {s['sitting_hits']}, {s['burst']}"
                       + (", big pages in pieces" if lane.shaping.fragment else "") + ".")
            lane.hits_by_identity = 0
            lane.ident_expires = now + self.rng.uniform(35, 120) * 60 * self.profile.realtime_scale
            renew = getattr(lane.transport, "renew_circuits", None)
            if renew is not None and lane.parent is None:      # (a helper's own login already gives it its own circuits)
                renew()
        return lane.identity, lane.pacer

    def run_once(self, wait: bool = True, report: dict | None = None) -> bool:
        """Run one scheduled job if any lane wants it. Returns True if a hit was made. `report`, when given, is filled
        with that hit's record (what was visited and how it went), for the dashboard's "Send a test visit".
        Single-threaded entry point: picks a lane, then runs it. The long-running runner (run_forever) instead runs
        one thread per lane, each calling run_once_lane — see below."""
        options: list[tuple[Lane, str]] = [
            (lane, eng_name)
            for lane in self.lanes for eng_name in lane.engines
            if not lane.budgets[eng_name].exhausted and lane.open and eng_name not in self.side_streams
            and not self._lane_away(lane) and not self._staying_on_page(lane, eng_name)
            and not (eng_name == "search" and self._searching_elsewhere())
        ]
        forced = self._follow_due(options) or self._adult_due() or self._linger_due(options) \
            or self._activity_due(options) or self._habit_due(options)
        if not options and forced is None:
            return False
        if forced is not None:
            lane, eng_name, target = forced
            identity, pacer = self._identity_pacer_for(lane)
            return self._run_once_lane(lane, eng_name, target, identity, pacer, wait, report)
        weights = []
        for lane, eng_name in options:
            w = float(lane.budgets[eng_name].remaining)
            if getattr(lane.transport, "dimmed", False) and lane.name != "tor":
                w *= 0.1  # down-weight dimmed transport so traffic prefers healthy lanes (never the Tor route)
            weights.append(max(w, 0.01))
        lane, eng_name = self.rng.choices(options, weights=weights)[0]
        identity, pacer = self._identity_pacer_for(lane)
        target = self._make_target(lane, eng_name, identity)
        return self._run_once_lane(lane, eng_name, target, identity, pacer, wait, report)

    def run_once_lane(self, lane: Lane, wait: bool = True, report: dict | None = None) -> bool:
        """One scheduled job for a single lane, if that lane wants it. This is what a lane thread runs: a long
        dwell or a long session on this lane blocks only this lane's thread, never the other lanes."""
        options: list[tuple[Lane, str]] = [
            (lane, eng_name)
            for eng_name in lane.engines
            if not lane.budgets[eng_name].exhausted and lane.open and eng_name not in self.side_streams
            and not self._lane_away(lane) and not self._staying_on_page(lane, eng_name)
            and not (eng_name == "search" and self._searching_elsewhere())
        ]
        forced = self._follow_due(options, lane) or self._adult_due(lane) or self._linger_due(options, lane) \
            or self._activity_due(options) or self._habit_due(options)
        if not options and forced is None:
            return False
        if forced is not None:
            lane, eng_name, target = forced
            identity, pacer = self._identity_pacer_for(lane)
        else:
            lane, eng_name = self.rng.choices(options, weights=[max(float(l.budgets[e].remaining), 0.01)
                                                                 for l, e in options])[0]
            identity, pacer = self._identity_pacer_for(lane)
            target = self._make_target(lane, eng_name, identity)
        return self._run_once_lane(lane, eng_name, target, identity, pacer, wait, report)

    def _lane_loop(self, lane: Lane) -> None:
        """One lane's own thread: keep doing that lane's jobs until stopped. A dwell of 10-30 minutes, or a long
        session of hours, sleeps only this thread; the other lanes carry on, and the Tor lane keeps visiting onion
        sites while a clearnet lane sits on a page."""
        try:
            self._lane_loop_body(lane)
        finally:
            # This thread started this lane's browser (if it has one); only it can close it — a close from the
            # supervising thread would not work and could break the driver instead.
            fn = getattr(lane.transport, "close", None)
            if fn:
                try:
                    fn()
                except Exception:
                    pass

    def _lane_loop_body(self, lane: Lane) -> None:
        while not self._stopped():
            if self.paused or self.hour is None or self._data_capped():
                self.sleep_fn(1.0)
                continue
            if self._activity_says_wait():
                continue
            if getattr(lane.transport, "dimmed", False) and lane.name != "tor" \
                    and self.rng.random() < 0.9:
                # A failing transport is down-weighted, the way run_once() used to do it with a x0.1 pick
                # weight: this lane tries about one pass in ten while it is dimmed, so traffic prefers the
                # healthy lanes. Drawn fresh every pass, so no fixed pattern. (The factor cannot live in
                # run_once_lane: there every option shares this lane, so it would scale them all equally.)
                self.sleep_fn(1.0)
                continue
            turn = self._my_turn(lane)
            if turn is None:                     # another kind of visit comes first (see mixturn.py)
                self.sleep_fn(self.rng.uniform(2.0, 9.0) * self.profile.realtime_scale)
                continue
            try:
                worked = self.run_once_lane(lane)
                if turn and not worked:
                    self.turns.nothing_to_do(lane.name, self.clock())
            except MaxFailuresExceeded:
                self.paused = "failures"
                continue
            except Exception as exc:
                # One lane must never take the others down with it — but it must never fail silently
                # either: a lane that kept throwing here used to sit dead with nothing in the log at all.
                self._emit("warn", lane.name, f"The {lane.name} lane hit a problem ({exc!r}) and is carrying "
                           "on with the next visit.")
                self.sleep_fn(1.0)
                continue
            if not worked:
                self.sleep_fn(2.0)

    def _page_done(self, lane: Lane, identity, result: HitResult) -> None:
        via = result.via or ("app" if getattr(lane.transport, "is_browser", False) else "")
        phone = bool(getattr(identity, "mobile", False)) and via not in ("own", "plugin")
        self.turns.done(lane.name, self.clock(), via, phone)

    def steer(self, traffic, hold_until: float) -> None:
        """A new traffic mix for the noise that is running: nothing is restarted and no visit is cut short. What is left of
        this hour's pages is shared out again by the new mix."""
        self.profile.traffic = traffic
        self.mix_hold_until = hold_until
        self._update_mix()
        self.turns.new_mix()
        if self.hour is None or not self.hour_target:
            return
        left = self.hour_target * min(1.0, max(0.0, self._hour_end - self.clock()) / 3600.0)
        for (name, e), share in self._page_shares().items():
            for lane in self.lanes:
                if lane.name == name and e in lane.budgets:
                    b = lane.budgets[e]
                    x = left * share
                    b.per_day = b.spent + int(x) + (1 if self.rng.random() < x - int(x) else 0)

    def _mix_shares(self) -> dict[str, float]:
        """The page lanes that could make a visit now -> their part of this hour's mix."""
        base = self._lane_base()
        out = {}
        for ln in self.lanes:
            share = base.get(ln.name, 0.0) * self._lane_factor.get(ln.name, 1.0)
            left = any(not ln.budgets[e].exhausted for e in ln.engines if e not in self.side_streams
                       and not (e == "search" and self._searching_elsewhere()))
            if share > 0 and left and ln.open and not (getattr(ln.transport, "dimmed", False) and ln.name != "tor"):
                out[ln.name] = share
        return out

    def _my_turn(self, lane: Lane) -> bool | None:
        """True: this lane's turn. None: not yet, another lane goes first. False: the mix has no say (the command line,
        or a lane with nothing left this hour), carry on as usual."""
        if not self.mix:
            return False
        if lane.follow_next is not None and lane.open:         # the click on a search result cannot wait
            self.turns.went_early(lane.name)
            return False
        shares = self._mix_shares()
        if lane.name not in shares:
            return False
        return True if self.turns.take(lane.name, shares, self.clock()) else None

    def _helper_loop(self, main: Lane) -> None:
        """One more Tor visit alongside the Tor lane's own, like a second tab, but only while Tor owes visits: onion
        pages are slow, and one at a time could not keep up with the mix. Its own made-up person and circuits; what it
        does is counted on the main lane."""
        lane = Lane(name=main.name, transport=main.transport, engines=["onion"], budgets=main.budgets, gate=main.gate,
                    parent=main)
        while not self._stopped():
            self.sleep_fn(self.rng.uniform(4.0, 20.0) * self.profile.realtime_scale)
            if self._stopped():
                return
            if self.paused or self.hour is None or self._data_capped() or not self.turns.is_behind(lane.name) \
                    or lane.budgets["onion"].exhausted or not lane.open or self._my_turn(lane) is not True:
                continue
            try:
                self.run_once_lane(lane, wait=False)
            except MaxFailuresExceeded:
                self.paused = "failures"
            except Exception as exc:
                self._emit("warn", lane.name, f"An extra onion visit hit a problem ({exc!r}); carrying on.")

    def _start_helpers(self) -> None:
        """Only for the plain Tor lane: the real Tor Browser is one window and does one visit at a time."""
        main = next((ln for ln in self.lanes if ln.name == "tor" and "onion" in ln.engines), None)
        if not self.mix or main is None or getattr(main.transport, "is_browser", False) or self._helper_threads:
            return
        for i in range(TOR_HELPERS):
            th = threading.Thread(target=self._helper_loop, args=(main,), daemon=True, name=f"lane-tor-extra-{i + 1}")
            th.start()
            self._helper_threads.append(th)

    def _run_once_lane(self, lane: Lane, eng_name: str, target: Target | None, identity: Identity, pacer: Pacer,
                       wait: bool = True, report: dict | None = None) -> bool:
        """Execute one already-chosen visit for a lane: probe it, record it, pace the next one. Called by run_once
        (any lane) and by run_once_lane (one lane). The probe itself — the page load and the dwell on it — runs
        without holding any lock, so it can take as long as it likes without blocking another lane."""
        if target is None:  # every selected search engine is resting
            return False
        hour = self._local_hour()
        step = target if target.activity else None
        ex = getattr(self.profile, "extras", None)
        if ex is not None and getattr(ex, "geoban", True) and target.kind == "html" and target.role != "search":
            import urllib.parse as _up
            from . import geoban as _gb
            for _ in range(5):                            # never visit an address in Virginia or a government range
                host = _up.urlparse(target.url).hostname or ""
                if not _gb.shared().host_reason(host):
                    break
                target = self._make_target(lane, eng_name, identity)
                if target is None:
                    return False
        if ex is not None and ex.polite and target.kind == "html" and target.role not in ("search", "adult"):
            import urllib.parse as _up
            for _ in range(3):                            # polite: no site twice within a minute
                host = _up.urlparse(target.url).hostname or ""
                if self.clock() - self._host_last.get(host, -1e9) >= 60:
                    break
                target = self._make_target(lane, eng_name, identity)
                if target is None:
                    return False
        if target.kind == "html" and target.role != "search" and self._host_rested(target.url):
            for _ in range(4):                     # that site asked for a login recently: go elsewhere
                target = self._make_target(lane, eng_name, identity)
                if target is None:
                    return False
                if target.kind != "html" or target.role == "search" or not self._host_rested(target.url):
                    break
        if self.guard is not None and eng_name != "onion" and target.kind in ("html", "dns"):
            # The oracle guard, last: never visit or look up a site you really visited, unless you seeded it.
            # A search result or a link on a noise page can still lead to one — that is exactly the lookup
            # this stops. (.onion names never leave this computer as DNS, and the onion lane's list is
            # vetted by the app, so it is exempt.)
            ok = True
            for _ in range(5):
                host = self._guard_host(target)
                if host is None or not self.guard.blocks(host):
                    ok = True
                    break
                ok = False
                self._emit("info", lane.name,
                           f"Skipped {host}: you really visit it, so the noise leaves it alone.")
                target = self._make_target(lane, eng_name, identity)
                if target is None:
                    return False
            if not ok:
                host = self._guard_host(target)
                if host is not None and self.guard.blocks(host):
                    return False                    # five other tries were blocked too: this round is skipped
        if target.role == "search" and self.search_mix.custom_hosts:
            from .engines import cool_down_engine, search_host_problem
            host = urllib.parse.urlsplit(target.url).hostname
            if host in self.search_mix.custom_hosts and (why := search_host_problem(host)):
                cool_down_engine(target.url, 900, mix=self.search_mix)
                self._emit("warn", lane.name, f"Skipped {host}: {why}. Waiting 15 minutes before trying again.")
                lane.pending_visit = None
                if step is not None and lane.activity is not None:
                    lane.activity.skipped()
                return False
        if lane.adult is not None and target.role != "adult":
            lane.adult = None                       # one of the checks above sent the visit elsewhere: the sitting is over
        if step is not None and target is not step and lane.activity is not None:
            lane.activity.skipped()                 # the same for a step of an activity: it goes on with the next one
        if target.role == "search" and eng_name != "search":           # a visit that starts with a search
            eng_name = "search"
        if lane.linger and lane.linger["mode"] == "work" and lane.linger["engine"] == eng_name \
                and target.role != "linger" and self.clock() >= lane.linger.get("other_at", 0.0):
            lane.linger["other_at"] = self.clock() + self._other_site_gap()     # a detour: the next one is far off
        elif lane.linger and lane.linger["mode"] == "away" and target.role != "linger" \
                and self.clock() >= lane.linger.get("other_at", math.inf):
            lane.linger["other_at"] = self.clock() + self._away_detour_gap()    # a detour while away, then quiet again
        self._set_current(lane, {"lane": lane.name, "engine": eng_name, "url": _shown(target),
                                 "started": time.time(), "role": target.role})
        began = self.clock()
        try:
            result = self._probe(lane, identity, target)
        finally:
            self._clear_current(lane)
        took = max(0.0, self.clock() - began)
        lane.visit_s = took if lane.visit_s is None else 0.8 * lane.visit_s + 0.2 * min(took, 600.0)
        if target.kind == "html" and target.role != "search" and result.ok:
            if not getattr(result, "login_wall", False) \
                    and not getattr(lane.transport, "is_browser", False):
                from .loginwall import looks_like_login_wall
                if looks_like_login_wall(target.url, html=result.html or ""):
                    result.login_wall, result.html = True, ""
                    result.detail = "login required: moved on"
            if getattr(result, "login_wall", False):
                import urllib.parse as _up
                for u in (target.url, getattr(result, "final_url", "") or ""):
                    h = (_up.urlparse(u).hostname or "").removeprefix("www.")
                    if h and not any(x in h for x in ("accounts.", "login.", "auth.")):
                        self._rest_host(h, self.rng.uniform(3, 8) * 3600)    # rest the site for a few hours
        if eng_name == "onion" and not result.ok:
            if _onion_offline(result):
                result.error = "site offline (common for .onion sites; skipped for a while)"
                result.offline = True
            if not _tor_side_failure(result):
                self._onion_seen_dead(target.url)   # any failure counts: two in a row and the site is rested
            # A Tor-side failure (introduction failed, no descriptor) says nothing about the site: resting it
            # for 1-2 hours would hide a healthy site behind a broken circuit, so it is not rested.
        if lane.name == "tor":
            self._tor_patience(lane, eng_name, target, result)
        if target.role == "search" and result.status == 429:
            from .engines import cool_down_engine
            hours = self.rng.uniform(2, 8)
            host = cool_down_engine(target.url, hours * 3600, mix=self.search_mix)
            if host:
                self._emit("warn", lane.name, f"{host} showed its “are you a robot?” check. Using other search "
                           f"engines for about {hours:.0f} h, the way a person would switch.")
        if target.role == "search" and not result.ok and any(
                k in (result.error or "") for k in ("ERR_HTTP2_PROTOCOL_ERROR", "ERR_CONNECTION_RESET",
                                                   "ERR_EMPTY_RESPONSE", "ERR_QUIC_PROTOCOL_ERROR")):
            from .engines import cool_down_engine       # the engine is cutting the connection: use others for a while
            minutes = self.rng.uniform(30, 120)
            host = cool_down_engine(target.url, minutes * 60, mix=self.search_mix)
            if host:
                self._emit("warn", lane.name, f"{host} cut the connection ({result.error[:60]}). Using other search "
                           f"engines for about {minutes:.0f} minutes.")
        if target.kind == "html":
            import urllib.parse as _up
            self._host_last[_up.urlparse(target.url).hostname or ""] = self.clock()
        self.bytes_today += int(getattr(result, "bytes", 0) or len(result.html or ""))
        budget = lane.budgets[eng_name]
        tally = lane.parent or lane                 # where the counts people see are kept
        if result.ok:
            budget.record_hit(self.clock())
            self._page_done(lane, identity, result)
            if eng_name == "onion":
                self.onion_streak = 0
                self.nodesc_streak = 0
                self.door_faults = []
                self.last_onion_ok = time.time()
                self._onion_seen_alive(target.url)
                try:                                       # remember what the site calls itself, for Tor Browser's bookmarks
                    from .onion import learn_title
                    learn_title(target.url, result.html or "")
                except Exception:
                    pass
            lane.hits_by_identity += 1
            tally.hits_total += 1
            lane.consecutive_failures = 0
            tally.last_hit_ts = time.time()
            tally.last_error = None
            tally.note_result(True)
            if getattr(lane.transport, "dimmed", False):
                lane.transport.dimmed = False
            self._settle(lane, eng_name, target, result)
            self._maybe_linger(lane, eng_name, target)
            self._remember_site(lane, target, result)
        else:
            budget.record_failure(self.clock())
            if result.status in (404, 410):          # a page that is gone still was a page: the visit took place
                self._page_done(lane, identity, result)
            else:
                self.turns.failed(lane.name)
            if target.role == "adult":
                lane.adult = None                       # the site does not answer: another day
            if target.activity and lane.activity is not None:
                lane.activity.seen(target, result)      # it may try another page, or give up after two
            tally.failures_total += 1
            tally.last_error = result.error or f"HTTP {result.status}"
            tally.note_result(False, tally.last_error)
            lane.consecutive_failures += 1
            if lane.name == "tor":
                # Never sleep on a Tor failure: cumulative failures used to feed an exponential backoff
                # (min(2**attempt, 600)s, only cleared at midnight), so after 8 failures the lane slept ~5
                # minutes after every failure and looked dead. Instead, clear any backoff, rotate the identity
                # at once, and let _tor_recover ask Tor for fresh circuits; the next visit draws a fresh site.
                pacer.clear_backoff()
                lane.identity = None
                lane.hits_by_identity = 0
                lane.consecutive_failures = 0
                self._tor_recover(lane)
            else:
                # Failures in a row, not all of this hour's: that count only grew, so after nine dead pages in an hour every
                # further one stopped the web for ten minutes.
                pacer.on_failure(max(1, lane.consecutive_failures))
                # Rotate identity & request new circuit if failing repeatedly
                if lane.consecutive_failures >= 3:
                    lane.identity = None
                    lane.hits_by_identity = 0
                    lane.consecutive_failures = 0
            if eng_name == "onion":          # a dead onion is normal; restart the walk
                lane.onion_next, lane.onion_depth = None, 0
                if target.role == "linger" and lane.linger and lane.linger.get("engine") == "onion":
                    lane.linger = None       # the session's site stopped answering: end it, the walk carries on
        lane.last_latency_ms = getattr(result, "latency_ms", None)
        # Onion services are routinely offline: they don't count toward the clearnet failure cap
        # (they get their own, more generous one).
        if not result.ok:
            if eng_name == "onion":
                self.day_onion_failures += 1
                from .torfast import door_fault
                if door_fault(result.error):
                    self.door_faults = (self.door_faults + [time.time()])[-20:]
                if _no_descriptor(result):
                    self._onion_nodesc()
                else:
                    self.nodesc_streak = 0
                self._onion_trouble()
            else:
                self.day_failures += 1
        rec = self._record_hit(lane, eng_name, identity, target, result)
        if report is not None:
            report.update(rec)
        if self._data_capped():
            raise MaxFailuresExceeded("daily data cap reached")
        # A dead or busy .onion site is normal on Tor: it never slows the Tor route (that left it nearly idle, showing
        # "slowed down" with nothing visited). The walk simply moves on to another site on the list.
        if result.dim_transport and hasattr(lane.transport, "dimmed") and eng_name != "onion" and lane.name != "tor":
            lane.transport.dimmed = True
        if wait:
            if lane.follow_next is not None:       # about to click a result: a few seconds
                pacer.sleep_fn(self.rng.uniform(4, 18) * self.profile.realtime_scale)
            elif lane.name == "tor" and not result.ok:
                # A failed Tor visit never waits: no failure backoff, no session gap. The visit itself took
                # time (a Tor probe is seconds, not milliseconds); only if it came back instantly — Tor down,
                # connection refused before it started — do we pause 1 second, so a dead Tor cannot spin the
                # lane in a tight loop. That 1 second is the only guard, and it is not a backoff.
                if (getattr(result, "latency_ms", None) or 0) < 1000:
                    pacer.sleep_fn(1.0)
            elif self.rate is None or pacer.backoff_pending():
                pacer.wait(hour)                       # CLI/tests, or honouring a failure backoff
            else:
                # app mode: irregular sittings whose hourly total still fits the hour. Each
                # lane waits on its own sitting pacer, and a new sitting starts on the lanes'
                # next shared window (plus a small per-lane jitter), so the lanes' sittings
                # overlap in time instead of each lane keeping its own separate rhythm.
                if lane.session_pacer is None:
                    lane.session_pacer = SessionPacer.from_profile(
                        self.rng, lane.shaping or ShapingProfile())
                # this lane's own visits: counting every lane's made each lane hurry as if it had to do them all
                hits_left = sum(b.remaining for e, b in lane.budgets.items() if e not in self.side_streams)
                # what the visits themselves will take is not free time: left out, a slow lane never met its plan
                busy = hits_left * (lane.visit_s or 0.0) if self.mix else 0.0
                seconds_left = max(60.0, self._hour_end - self.clock() - busy)
                gap = lane.session_pacer.next_gap(
                    hits_left, seconds_left, self.profile.realtime_scale, now=self.clock(),
                    align_to=self._next_shared_window() + self.rng.uniform(-20.0, 20.0))
                if self.mix:
                    self._pause(lane, gap)
                else:
                    pacer.sleep_fn(gap)
        return True

    def _pause(self, lane: Lane, gap: float) -> None:
        """The wait before this lane's next visit. It is cut short, after a moment drawn at random, once the other lanes
        are held up waiting for this one: a long pause here must not become a long silence everywhere."""
        end = self.clock() + gap
        slice_max = 20.0 * self.profile.realtime_scale
        while not self._stopped() and (left := end - self.clock()) > 0:
            if self.turns.others_wait_for(lane.name):
                self.sleep_fn(min(left, self.rng.uniform(4.0, 45.0) * self.profile.realtime_scale))
                return
            self.sleep_fn(min(left, max(0.05, slice_max * self.rng.uniform(0.5, 1.0))))

    def carry_over(self, prev: "Runner") -> None:
        """A restart of the noise inside the same run of the app (settings applied, Max traffic, the keep-alive) is the
        same day, the same session and the same Tor. Today's counts and data, this hour's spending, "Running for", the
        request numbers and Tor's health all carry over: "Hits today" means today, a restart is no way round the daily
        limits, and the Tor ladder and alarm do not forget how long no onion page has loaded."""
        # A late child hit locks child then primary. Never take their locks in the opposite order.
        for key, member in self.members.items():
            if key in prev.members:
                member.carry_over(prev.members[key])
        with prev._rec_lock:
            self._hit_seq = max(self._hit_seq, prev._hit_seq)
            self.session_started = prev.session_started
            self.tor_since = prev.tor_since
            self.last_onion_ok = prev.last_onion_ok
            self.onion_streak, self.nodesc_streak = prev.onion_streak, prev.nodesc_streak
            self._nodesc_fix_at, self._tor_fix_at = prev._nodesc_fix_at, list(prev._tor_fix_at)
            self.door_faults = list(getattr(prev, "door_faults", []))
            for k in ("_onion_dead", "_tor_recover_at", "_tor_state", "_adult_next", "_activity_later"):
                if k in prev.__dict__:
                    self.__dict__[k] = prev.__dict__[k]
            if prev.day != self.day:
                return                                  # a new day: today's counts start at zero, as they should
            # Disabling/removing someone must not refund their use against the shared daily cap.
            former = sum(r.bytes_today for k, r in prev.members.items() if k not in self.members)
            self.bytes_today = prev.bytes_today + former
            self._former_member_bytes = prev._former_member_bytes + former
            self._activity = copy.deepcopy(prev._activity)
            if self._lane_base() == prev._lane_base():       # a changed mix is measured afresh
                self.turns.copy_recent(prev.turns)
            self.day_failures, self.day_onion_failures = prev.day_failures, prev.day_onion_failures
            old = {ln.name: ln for ln in prev.lanes}
            spent = {}
            for ln in self.lanes:
                o = old.get(ln.name)
                if o is None:
                    continue
                for a in ("hits_total", "failures_total", "last_error", "last_hit_ts", "last_result_ok",
                          "last_result_ts", "err_kept", "err_kept_ts", "last_latency_ms"):
                    setattr(ln, a, getattr(o, a))
                ln.err_times = list(o.err_times)
                for e, b in o.budgets.items():
                    spent[(ln.name, e)] = (b.spent, b.failures)
            if prev.hour is not None:
                self._carry_hour = {"day": prev.day, "hour": prev.hour, "spent": spent}

    def adopt_hits(self, recs) -> None:
        """Add hits made elsewhere (a test visit's own runner) to this runner's list, so Requests shows them."""
        for rec in recs:
            with self._rec_lock:
                self._hit_seq += 1
                self.hit_log.append(dict(rec, seq=self._hit_seq))

    def _record_hit(self, lane: Lane, eng_name: str, identity: Identity,
                    target: Target, result: HitResult) -> dict:
        status = (result.ok and {"dns": "answered", "packages": "done"}.get(eng_name)) or (
            f"HTTP {result.status}" if result.status else (result.error or "ERROR"))
        shown = _shown(target)
        rec = {
            "ts": time.time(), "lane": lane.name, "engine": eng_name,
            "url": shown, "status": result.status, "ok": result.ok,
            "error": result.error, "latency_ms": getattr(result, "latency_ms", None),
            "identity": getattr(identity, "id", None),
            "note": target.note, "role": target.role, "detail": getattr(result, "detail", None),
            "on_page_s": round(getattr(result, "on_page_s", 0) or 0, 1),
        }
        if eng_name == "onion" and target.kind == "html":
            from .onion import builtin_site_name
            rec["site"] = builtin_site_name(target.url) or "a site from your own list"
        if self.members or self.primary:
            rec["member"] = self.profile.name
        # Publish in order so a dashboard polling after a sequence number cannot miss a slower lane.
        with self._rec_lock:
            # Do not count adopted child hits or manual test visits from the shared Requests list.
            if result.ok and self.save_history:
                self._activity.hit(time.localtime(rec["ts"]).tm_hour, lane, identity, target, result,
                                   self.profile.extras)
            self._hit_seq += 1
            rec["seq"] = self._hit_seq
            self.hit_log.append(rec)
        if self.primary:
            self.primary.adopt_hits([rec])
        from . import graphhistory as _history
        _history.note_hit(lane.name, bool(result.ok), result.error, page=eng_name not in SIDE_KINDS)
        if self.save_history:
            from . import trafficlog as _trafficlog
            _trafficlog.record(rec)
        short = shown if len(shown) <= 90 else shown[:87] + "…"
        if rec.get("site"):
            short = f"{rec['site']} · {short}"
        tag = f" [{target.note}]" if target.note else (" [click]" if target.role == "result" else "")
        if target.kind == "dns" and rec["detail"]:
            tag += f" {rec['detail']}"
        self._emit("info" if result.ok or getattr(result, "offline", False) else "warn", lane.name,
                   f"{eng_name:6s} {short}{tag} → {status}"
                   + (f" ({rec['latency_ms']:.0f} ms)" if rec["latency_ms"] else ""), **{"hit": rec["seq"]})
        if self.verbose:
            print(f"[{time.strftime('%H:%M:%S')}] [{lane.name}] {eng_name:6s} -> {target.url[:65]} ({status})")
        if not result.ok and lane.name == "tor" and self.verbose:
            print(f"  [tor notice] {result.error or 'Hit failed'}.", file=sys.stderr)
        return rec

    def _settle(self, lane: Lane, eng_name: str, target: Target, result: HitResult) -> None:
        """Post-hit bookkeeping: advance the crawl random-walk from fetched HTML."""
        if target.kind == "html" and lane.name != "tor" and target.role not in ("adult", "chat"):
            self.related.learn(target.url, result.html or "", self.deny_hosts)
        if target.role == "adult":
            if getattr(result, "login_wall", False):       # wants an account: leave it there
                lane.adult = None
            elif lane.adult is not None:
                lane.adult.seen(target, result)
            return
        if target.activity:
            if eng_name == "onion" and result.html and target.kind == "html":
                self._harvest_onion_files(result.html, getattr(result, "final_url", "") or target.url)
            if lane.activity is not None:
                lane.activity.seen(target, result)
            return
        if eng_name == "onion":
            if result.html and target.kind == "html":
                self._harvest_onion_files(result.html, target.url)
            nxt = lane.onion_factory.next_from(result.html, target.url) \
                if lane.onion_factory is not None and result.html else None
            max_depth = self.profile.engines["onion"].max_depth
            if target.role == "linger":                    # an onion session: its next page comes from this one
                if lane.linger and nxt is not None:
                    lane.linger["next_page"] = nxt.url
                return
            if nxt is not None and lane.onion_depth < max_depth:
                lane.onion_next, lane.onion_depth = nxt, lane.onion_depth + 1
            else:
                lane.onion_next, lane.onion_depth = None, 0
            return
        if eng_name == "search":
            lane.follow_next = None
            if target.role == "result" and self.domains is not None and hasattr(self.domains, "remember"):
                import urllib.parse as _u
                self.domains.remember(_u.urlparse(target.url).hostname or "")
            if result.html:
                if target.role == "search" and lane.pending_visit is not None:
                    pv, lane.pending_visit = lane.pending_visit, None
                    pick = lane.search_factory.result_target(result.html, target.url, prefer_host=pv.host) \
                        if lane.search_factory is not None else None
                    if pick is None or pv.host.removeprefix("www.") not in pick.url:
                        pick = Target(url=pv.url, referer=target.url, role="result")   # the site we were after
                    pick.note = "found by searching"
                    lane.follow_next = pick
                elif target.role == "search" and self.rng.random() < self.click_prob * self.rng.uniform(0.88, 1.1) \
                        and lane.search_factory is not None:
                    lane.follow_next = lane.search_factory.result_target(result.html, target.url)
                elif target.role == "result" and self.rng.random() < 0.25:
                    from .engines import CrawlTargetFactory
                    lane.follow_next = CrawlTargetFactory(rng=self.rng, seeds=[]).next_from(
                        result.html, target.url)
                if lane.follow_next is not None:
                    lane.follow_next.theme = target.theme
            return
        if eng_name != "crawl" or not result.html:
            return
        nxt = lane.crawl_factory.next_from(result.html, target.url) \
            if lane.crawl_factory is not None else None
        max_depth = self.profile.engines["crawl"].max_depth
        if nxt is not None and lane.crawl_depth < max_depth:
            nxt.theme = target.theme
            lane.crawl_next = nxt
            lane.crawl_depth += 1
        else:
            lane.crawl_next = None
            lane.crawl_depth = 0

    def _harvest_onion_files(self, html: str, base: str) -> None:
        """File links seen on onion pages (images, documents, archives...) become candidates for an onion download."""
        ex = getattr(self.profile, "extras", None)
        if ex is None or not ex.file_transfers or ex.low_data:
            return
        from .scrape import extract, kind_of
        from .transports import is_onion_host
        got = self.__dict__.setdefault("_onion_files", [])
        for f in extract(html, base)["files"]:
            if kind_of(f) in ("images", "documents", "archives", "audio") and is_onion_host(f) and f not in got:
                got.append(f)
        del got[:-60]

    def _files_target(self, lane: Lane | None = None) -> Target:
        """A download of a real public file (most often a photo), or now and then an upload of random bytes. Sizes vary a lot.
        Never over Tor: these are ordinary websites, and the Tor lane only visits .onion sites."""
        from . import files as F
        cat = self._file_catalog(lane)
        pick = None if self.rng.random() < F.UPLOAD_SHARE else cat.pick(F.DEFAULT_CAP)
        if pick is None:
            n = F.upload_size(self.rng)
            return Target(url=F.UP_URL, kind="upload", size=n, timeout=120.0, note=f"upload {F.human(n)} of random bytes")
        return Target(url=pick.url, kind="download", size=pick.size, timeout=300.0,
                      note=f"download {pick.kind} {F.human(pick.size)}")

    def _file_catalog(self, lane: Lane | None, name: str = "_catalog"):
        from . import files as F
        from .transports import proxy_map
        cat = self.__dict__.get(name)
        if cat is None:
            cat = self.__dict__[name] = F.FileCatalog(self.rng)
        px = getattr(lane.transport, "proxy", None) if lane is not None else None
        cat.headers = F.file_headers(lane.identity if lane is not None else None)
        cat.proxies = proxy_map(px if isinstance(px, str) else None)
        return cat

    def _file_item(self, lane: Lane, n: int) -> dict | None:
        """For "getting files": an item, the pages someone reads on the way to it, and up to `n` of its files."""
        from . import files as F
        return self._file_catalog(lane, f"_catalog_{lane.name}").item(F.DEFAULT_CAP, n)      # (each lane has its own thread)

    def _make_target(self, lane: Lane, eng_name: str, identity: Identity) -> Target | None:
        from .engines import CrawlTargetFactory, DnsNoise, SearchTargetFactory
        words = self.wordlist
        if eng_name == "onion":
            from .onion import OnionTargetFactory
            retry = lane.__dict__.get("onion_retry")
            if retry and self.clock() >= retry[1]:      # the page that failed a minute ago: try once more
                lane.__dict__["onion_retry"] = None
                if not self._onion_is_dead(retry[0]):
                    from .transports import Target as _T
                    return _T(url=retry[0], timeout=60.0, note="retry")
            if lane.onion_next is not None:
                return lane.onion_next
            files = self.__dict__.get("_onion_files")
            if files and self.rng.random() < 0.08:                  # now and then, a file an onion page offered
                f = files.pop(self.rng.randrange(len(files)))
                return Target(url=f, kind="download", size=8_000_000, timeout=180.0, note="download from an onion site")
            tor_cfg = self.profile.transports.get("tor")
            if lane.onion_factory is None:
                lane.onion_factory = OnionTargetFactory(
                    rng=self.rng, seeds=list(tor_cfg.onion_seeds) if tor_cfg and tor_cfg.onion_seeds else [],
                    max_depth=self.profile.engines["onion"].max_depth,
                    follow_offsite=bool(tor_cfg.onion_follow_offsite) if tor_cfg else True)
            for _ in range(8):                       # skip sites that were offline recently
                t = lane.onion_factory.make(identity)
                if not self._onion_is_dead(t.url):
                    return t
            return t
        if eng_name == "files":
            return self._files_target(lane)
        if eng_name == "search":
            if lane.follow_next is not None:
                nxt, lane.follow_next = lane.follow_next, None
                return nxt
            if lane.search_factory is None:
                lane.search_factory = SearchTargetFactory(
                    rng=self.rng, words=words, queries=self.queries, mix=self.search_mix,
                    html_mode=not getattr(lane.transport, "is_browser", False))
            return lane.search_factory.make(identity)
        if eng_name == "crawl":
            if lane.crawl_next is not None:
                return lane.crawl_next
            cfg = self.profile.engines["crawl"]
            lane.crawl_factory = CrawlTargetFactory(rng=self.rng, seeds=cfg.seeds,
                                                    max_depth=cfg.max_depth,
                                                    same_site_only=cfg.same_site_only,
                                                    domains=self.domains)
            visit = lane.crawl_factory.make(identity)
            led = self._search_led(lane, visit)
            return led or visit
        if eng_name == "dns":
            fac = DnsNoise(rng=self.rng, words=words, domains=self.domains, plan=self.dns_plan)
            _packet, domain, server = fac.make_query()
            linked = self.related.pick() if self.rng.random() < self._related_share else None
            if linked:
                domain = linked[0]
            via = "your normal DNS" if server == "system" else self._dns_label(server)
            return Target(url=f"dns://{server}/{domain}", kind="dns", timeout=4.0,
                          note=f"via {via}" + (f", named on {linked[1]}" if linked else ""))
        if eng_name == "packages":
            pk = self._packages(lane)
            action, pkg = pk.choose()
            label = pk.label(action, pkg)
            return Target(url=f"pkg://{action}/{pkg}", kind="pkg", timeout=600.0, note=label)
        raise ValueError(f"unknown engine '{eng_name}'")

    def run(self) -> dict[str, dict[str, int]]:
        """Drain budgets across lanes (respects max_iterations safety net)."""
        iterations = 0
        while iterations < self.max_iterations and not self._stopped():
            if all(lane.budgets[e].exhausted
                   for lane in self.lanes for e in lane.engines):
                break
            if not self.run_once():
                self.sleep_fn(1.0)       # lanes gated (e.g. Tor still bootstrapping)
            iterations += 1
        return {lane.name: {eng: lane.budgets[eng].spent for eng in lane.engines}
                for lane in self.lanes}

    # ── search-led visits: look the topic up first, then click through to the site ──────────────────
    def _searching_elsewhere(self) -> bool:
        """True while the paired browser extension makes the searches for this same persona: the app then holds its own
        searches back, so the one made-up person does not search from two places at once."""
        try:
            return bool(self.searches_elsewhere and self.searches_elsewhere())
        except Exception:
            return False

    def _search_led(self, lane: Lane, visit: Target) -> Target | None:
        """Most visits to a site from the persona begin with a search that would lead there."""
        if self._searching_elsewhere():
            return None
        if self.rate is None or "search" not in lane.engines or lane.budgets["search"].exhausted \
                or self.rng.random() > 0.65 * self.rng.uniform(0.8, 1.15):
            return None
        from .interests import query_for_site
        url = urllib.parse.urlparse(visit.url)
        interests = self.domains.interests if getattr(self.domains, "interest_share", 0) > 0 else None
        query = query_for_site(self.rng, url.netloc + url.path, interests=interests)
        if not query:
            return None
        from .engines import SearchTargetFactory
        if lane.search_factory is None:
            lane.search_factory = SearchTargetFactory(
                rng=self.rng, words=self.wordlist, queries=self.queries, mix=self.search_mix,
                html_mode=not getattr(lane.transport, "is_browser", False))
        search = lane.search_factory.for_query(query, note=f"looking for {url.netloc}", identity=lane.identity)
        lane.pending_visit = visit if search else None
        if search:
            search.theme = visit.theme
        return search

    def _follow_due(self, options, only: Lane | None = None):
        """A search was just done: its click-through comes next, right away, not whenever the dice allow.
        Only for a lane in `options`: in the multi-threaded runner each lane thread asks for its own lane, and a
        click-through belonging to another lane must stay with that lane, even when this lane (`only`) has nothing
        left to do: another lane's browser cannot be used from this thread."""
        wanted = {id(only)} if only is not None else \
            {id(lane) for lane, _eng in options} or {id(lane) for lane in self.lanes}
        for lane in self.lanes:
            if id(lane) not in wanted:
                continue
            nxt = lane.follow_next
            if nxt is not None and lane.open and not self._lane_away(lane):
                lane.follow_next = None
                return lane, "search", nxt
        return None

    # ── adult sites: only when the user ticked "Adult" (adult.py) ─────────────────────────────────
    def _adult_due(self, only: Lane | None = None) -> tuple | None:
        """The next page of a sitting on an adult site, or the start of one when it is time: (lane, "crawl", target).
        About one sitting a day, mostly in the evening or at night; one lane at a time, never the Tor lane."""
        ex = getattr(self.profile, "extras", None)
        if self.rate is None or ex is None or not getattr(ex, "adult", False):
            return None
        now, scale = self.clock(), self.profile.realtime_scale
        due = self.__dict__.setdefault("_adult_next", now + self.rng.uniform(0.5, 3) * 3600 * scale)
        web = [ln for ln in self.lanes if ln.name.startswith("clearnet") and "crawl" in ln.engines]
        web = [ln for ln in web if getattr(ln.transport, "is_browser", False)] or web       # a real browser if there is one
        for lane in web:
            if (only is not None and lane is not only) or not lane.open or lane.budgets["crawl"].exhausted:
                continue
            if lane.adult is None:
                if now < due or lane.linger or any(ln.adult is not None for ln in web):
                    continue
                if 6 <= (self._local_hour() or 0.0) < 19 and self.rng.random() < 0.8:
                    self._adult_next = now + self.rng.uniform(0.5, 2) * 3600 * scale        # daytime: usually later
                    return None
                self._adult_next = now + self.rng.uniform(12, 36) * 3600 * scale
                lane.adult = self._new_adult_session(lane, now, scale)
                if lane.adult is None:
                    continue
                lane.crawl_next, lane.crawl_depth = None, 0
            target = lane.adult.next_step(now)
            if target is not None:
                return lane, "crawl", target
            lane.adult = None
        return None

    def _new_adult_session(self, lane: Lane, now: float, scale: float):
        from .adult import Session
        s = Session.draw(self.rng, now, scale, blocked=lambda h: self._host_rested(f"https://{h}/")
                         or bool(self.guard is not None and self.guard.blocks(h)))
        if s is None:
            return None
        if self.rng.random() < 0.4 and not self._searching_elsewhere():     # often found through a search engine
            from .engines import SearchTargetFactory
            name = s.host.removeprefix("www.").split(".")[0]
            found = SearchTargetFactory(rng=self.rng, words=self.wordlist, queries=self.queries,
                                        html_mode=not getattr(lane.transport, "is_browser", False),
                                        mix=self.search_mix).for_query(name, identity=lane.identity)
            if found is not None:                        # None: every selected engine is resting
                s.lookup = found.url
        self._emit("info", lane.name, f"Adult: a sitting on {s.host.removeprefix('www.')} (you switched this on in Settings).")
        return s

    # ── activities: shopping, reading up, watching, getting files, and sittings on .onion sites (activities.py) ───
    ACTIVITY_START = 0.30           # per ordinary visit, so the traffic slider sets how often; one ends before the next starts
    ACTIVITY_STEP = 0.72            # how often the next visit belongs to it; the rest are ordinary visits in between

    def _activity_due(self, options) -> tuple | None:
        """The next step of what a lane is in the middle of, or the start of something new: (lane, engine, target)."""
        if self.rate is None:
            return None
        for lane, eng in options:
            if eng not in ("crawl", "onion") or lane.linger or lane.adult is not None or lane.parent is not None:
                continue
            if lane.activity is None:
                if self.rng.random() >= self.ACTIVITY_START:
                    continue
                lane.activity = self._new_activity(lane, eng)
                if lane.activity is None:
                    continue
            elif self.rng.random() >= self.ACTIVITY_STEP:
                continue
            target = self._activity_step(lane, eng)
            if target is not None:
                return lane, eng, target
        return None

    def _activity_step(self, lane: Lane, eng: str) -> Target | None:
        import urllib.parse as _up
        ex = self.profile.extras
        for _ in range(4):
            act = lane.activity
            target = act.next_step()
            if target is None:                                     # done, or given up
                if act.later():
                    due = self.clock() + self.rng.uniform(2, 40) * 3600 * self.profile.realtime_scale
                    with self._rec_lock:
                        later = self.__dict__.setdefault("_activity_later", [])
                        later.append((due, act))
                        del later[:-5]
                lane.activity = None
                return None
            host = _up.urlparse(target.url).hostname or ""
            if eng != "onion" and target.role != "search" and (
                    self._host_rested(target.url) or (self.guard is not None and self.guard.blocks(host))):
                act.skipped()
                continue
            if getattr(ex, "polite", False) and target.kind == "html" \
                    and self.clock() - self._host_last.get(host, -1e9) < 60:
                return None                                        # polite: not the same site within a minute; an ordinary visit now
            if target.dwell:
                target.dwell *= self.profile.realtime_scale
            return target
        return None

    def _new_activity(self, lane: Lane, eng: str):
        from . import activities as A
        ex = self.profile.extras
        on = {k for k in A.SWITCHES if getattr(ex, k, False)}
        files_ok = ex.file_transfers and not ex.low_data and self.bytes_today < A.DATA_PER_DAY
        if eng == "onion":
            if "act_onion" not in on:
                return None
            act = A.OnionSitting(self._activity_world(lane, files_ok))
        else:
            transport = lane.transport
            if not getattr(transport, "is_browser", False):
                on -= {"act_shopping", "act_watching"}             # shops turn plain fetches away, and video needs a browser
            if not getattr(transport, "can_watch", False) or ex.low_data or self.bytes_today >= A.DATA_PER_DAY:
                on.discard("act_watching")
            if not files_ok:
                on.discard("act_files")
            if not self.profile.engines["search"].enabled:
                on.discard("act_reading")
            world = self._activity_world(lane, files_ok)
            with self._rec_lock:                                   # (every lane has its own thread)
                later, now = self.__dict__.get("_activity_later", []), self.clock()
                due = next((x for x in later if x[0] <= now), None) if "act_shopping" in on else None
                if due is not None:
                    later.remove(due)
            if due is not None:
                act = A.Shopping(world, again=due[1])
            else:
                act = A.draw(world, on, self._local_hour() if self._local_hour() is not None else 12.0)
        if act is None or act.next_step() is None:
            return None
        self._emit("info", lane.name, f"Started {act.label}.")
        return act

    def _activity_world(self, lane: Lane, files_ok: bool):
        from .activities import World
        from .engines import SearchTargetFactory, extract_result_links
        from .interests import PERSONAS
        ex = self.profile.extras

        def search(words: str):
            if not self.profile.engines["search"].enabled or lane.budgets.get("search") is None \
                    or lane.budgets["search"].exhausted or self._searching_elsewhere():
                return None
            return SearchTargetFactory(rng=self.rng, words=self.wordlist, queries=self.queries,
                                       html_mode=not getattr(lane.transport, "is_browser", False),
                                       mix=self.search_mix).for_query(words, identity=lane.identity)

        def onion_site():
            factory = lane.onion_factory
            for _ in range(8 if factory is not None else 0):
                url = factory.make(lane.identity).url
                if not self._onion_is_dead(url):
                    return url
            return None

        def onion_links(html: str, url: str) -> list[str]:
            factory = lane.onion_factory
            return factory.links_from(html, url) if factory is not None else []

        def onion_files(host: str) -> list[str]:
            pool = self.__dict__.get("_onion_files") or []
            mine = [f for f in pool if host in f] if files_ok else []
            pool[:] = [f for f in pool if f not in mine]
            self.rng.shuffle(mine)
            return mine

        return World(rng=self.rng, topic=self._chat_topic, search=search, results=extract_result_links,
                     blocked=lambda h: self._host_rested(f"https://{h}/") or bool(self.guard is not None and self.guard.blocks(h)),
                     themes=dict(PERSONAS.get(getattr(ex, "persona", ""), {})), files=lambda n: self._file_item(lane, n),
                     onion_site=onion_site, onion_links=onion_links, onion_files=onion_files)

    def activities_now(self) -> list[dict]:
        """What the lanes are in the middle of, for the dashboard."""
        out = []
        for lane in self.lanes:
            act = lane.activity
            if act is not None:
                out.append({"lane": lane.name, "what": act.label})
        for r in list(self.members.values()):
            out += [{**a, "member": r.profile.name} for a in r.activities_now()]
        return out

    # ── browsing habits (clearnet): going back to sites, switching between a few, or staying on one ─────────
    # People don't visit a site once and never again. Each clearnet lane takes on a habit for a stretch of 5 to 25
    # minutes, then picks again: "wander" (mostly new sites, now and then back to one from earlier), "multitask" (2 or 3
    # sites open, switching between them like tabs) or "focused" (staying on one site, page after page).
    HABITS = (("wander", 0.5, 0.12), ("multitask", 0.25, 0.45), ("focused", 0.25, 0.5))   # name, how often, return chance

    def _habit(self, lane: Lane) -> tuple[str, float]:
        h, now = lane.__dict__.get("habit"), self.clock()
        if h is None or now >= h["until"]:
            name, _w, back = self.rng.choices(self.HABITS, weights=[w for _n, w, _b in self.HABITS])[0]
            h = lane.__dict__["habit"] = {"name": name, "back": back,
                                          "until": now + self.rng.uniform(5, 25) * 60 * self.profile.realtime_scale}
        return h["name"], h["back"]

    def _remember_site(self, lane: Lane, target: Target, result) -> None:
        """Pages the clearnet lanes really read (not searches, not files), so a later visit can go back to them."""
        if not lane.name.startswith("clearnet") or target.kind != "html" or target.role in ("search", "linger", "adult"):
            return
        import urllib.parse as _up
        url = getattr(result, "final_url", "") or target.url
        host = (_up.urlparse(url).hostname or "").removeprefix("www.")
        if not host or getattr(result, "login_wall", False):
            return
        recent = lane.__dict__.setdefault("recent_sites", [])
        recent[:] = [r for r in recent if r[0] != host] + [(host, url)]       # newest last, one entry per site
        del recent[:-8]

    def _habit_due(self, options):
        """Now and then the next clearnet visit goes back to a site from earlier, as the lane's current habit says."""
        import urllib.parse as _up
        ex = getattr(self.profile, "extras", None)
        for lane, eng in options:
            if eng != "crawl" or not lane.name.startswith("clearnet") or lane.linger or lane.crawl_next is not None:
                continue
            recent = lane.__dict__.get("recent_sites") or []
            if not recent:
                continue
            name, back = self._habit(lane)
            if self.rng.random() >= back:
                continue
            if name == "focused":
                host, url = recent[-1]
                note = "staying on the same site"
            elif name == "multitask":
                pool = recent[-3:-1] or recent[-1:]                          # another of the 2 or 3 sites "open"
                host, url = self.rng.choice(pool)
                note = "switching back to a site open in another tab"
            else:
                host, url = self.rng.choice(recent[:-1] or recent)
                note = "back to a site from earlier"
            if ex is not None and getattr(ex, "polite", False) and \
                    self.clock() - self._host_last.get(_up.urlparse(url).hostname or "", -1e9) < 60:
                continue                                                     # polite: not the same site within a minute
            if self._host_rested(url):
                continue
            return lane, "crawl", Target(url=url, role="revisit", note=note)
        return None

    # ── long sessions: one page for a long time, or away for hours and back to it ──────────────
    def _lane_away(self, lane: Lane) -> bool:
        lg = lane.linger
        now = self.clock()
        return bool(lg and lg.get("exclusive", True) and lg["mode"] == "away" and now < lg["until"]
                    and now < lg.get("other_at", math.inf))

    # For these two personas, a share of the long sessions (both kinds) are a chat on duck.ai.
    DUCK_AI_URL = "https://duck.ai/"
    DUCK_AI_CHANCE = 0.55           # a long session is on duck.ai this often: the chat noise is meant to be a heavy user

    def _away_detour_gap(self) -> float:
        """While stepped away, the odd thing still happens (a mail check, a quick lookup), about every 10-40 min."""
        return self.rng.uniform(600, 2400) * self.profile.realtime_scale

    # Most long sessions run alongside everything else: the page is revisited on its own schedule while other visits
    # carry on. Now and then (EXCLUSIVE_CHANCE, itself varied a little) one takes over: then the same kind of visit
    # elsewhere is rare, about a 15% chance in any 10 minutes, and while stepped away little else happens.
    EXCLUSIVE_CHANCE = 0.12
    OTHER_SITE_CHANCE_10MIN = 0.15

    MAX_SESSION_S = 2 * 3600.0             # no session (and no identity) goes on longer than this

    def _exclusive(self) -> bool:
        """Long sessions never take over: they run alongside the shorter ones (the page is revisited on its own schedule)."""
        return False

    def _other_site_gap(self) -> float:
        mean_s = -600.0 / math.log(1.0 - self.OTHER_SITE_CHANCE_10MIN)            # about 61 minutes
        return self.rng.expovariate(1.0 / mean_s) * self.profile.realtime_scale

    def _staying_on_page(self, lane: Lane, eng_name: str) -> bool:
        lg = lane.linger
        return bool(lg and lg.get("exclusive", True) and lg["mode"] == "work" and lg["engine"] == eng_name
                    and self.clock() < lg.get("other_at", 0.0))

    def _linger_due(self, options, only: Lane | None = None) -> tuple | None:
        """The page a long session goes back to now, if one is due: (lane, engine, target)."""
        now = self.clock()
        wanted = {id(only)} if only is not None else \
            {id(lane) for lane, _eng in options} or {id(lane) for lane in self.lanes}
        for lane in self.lanes:
            if id(lane) not in wanted:
                continue
            lg = lane.linger
            if not lg or not lane.open:
                continue
            if lg["mode"] == "work" and now >= lg["until"]:
                lane.linger = None                         # finished with it: the next visit is as someone new
                lane.identity = None
                continue
            due = now >= (lg["until"] if lg["mode"] == "away" else lg["next_at"])
            if not due or lane.budgets[lg["engine"]].exhausted:
                continue
            scale = self.profile.realtime_scale
            if lg["mode"] == "away":                       # back at the computer: carry on with the same page
                note = "back after being away, same page"
                lane.linger = {**lg, "mode": "work",
                               "until": min(now + self.rng.uniform(600, 2400) * scale,
                                            lg.get("started", now) + self.MAX_SESSION_S * scale),
                               "next_at": now + self.rng.uniform(120, 600) * scale,
                               "other_at": now + self._other_site_gap()}
            else:
                note = "still working on the same page"
                lg["next_at"] = now + self.rng.uniform(120, 600) * scale
            ex = getattr(self.profile, "extras", None)
            if lg.get("chat") and ex is not None and getattr(ex, "duck_chat", False) and lg.get("chats", 0) < 6 \
                    and self.rng.random() < (0.95 if not lg.get("chats") else 0.7):
                from .narrative import chat_script
                lg["chats"] = lg.get("chats", 0) + 1
                topic = self._chat_topic()
                return lane, lg["engine"], Target(url=lg["url"], timeout=60.0, note=f"chat about {topic}", role="chat",
                                                  script=chat_script(self.rng, topic), accept_terms=True,
                                                  images=bool(getattr(ex, "duck_images", False)))
            if lg["engine"] == "onion":
                return lane, "onion", self._onion_session_target(lg, scale)
            return lane, lg["engine"], Target(url=lg["url"], timeout=25.0,
                                              note=note, role="linger", theme=lg.get("theme"),
                                              dwell=self.rng.uniform(60, 300) * scale)
        return None

    # An onion site that takes searches the way its own search box does: an onion session there types queries.
    ONION_SEARCH = {"duckduckgogg42xjoc72x3sjasowoarfbgcmvfimaftt6twagswzczad.onion": "/html/?q="}

    def _onion_session_target(self, lg: dict, scale: float) -> Target:
        """The next step of an interactive onion session: on a search site, a new search typed into it; elsewhere,
        another page of the same site (or the start page again), read for a while."""
        import urllib.parse as _u
        url = lg["url"]
        host = (_u.urlparse(url).hostname or "").lower()
        lg["steps"] = lg.get("steps", 0) + 1
        if host in self.ONION_SEARCH:
            q = self._chat_topic()
            base = f"{_u.urlparse(url).scheme}://{host}"
            return Target(url=base + self.ONION_SEARCH[host] + _u.quote_plus(q), timeout=60.0, role="linger",
                          note=f"searching: {q}", dwell=self.rng.uniform(20, 90) * scale)
        page = lg.get("next_page") or url
        return Target(url=page, timeout=60.0, role="linger", note="reading on the same site",
                      dwell=self.rng.uniform(45, 240) * scale)

    def _chat_topic(self) -> str:
        """What a made-up chat is about: a topic from the same sources as the searches, so a person's day hangs together."""
        if self.queries is not None:
            try:
                return self.queries.next(None)[0]
            except Exception:
                pass
        from .queries import BUILTIN_TOPICS
        return self.rng.choice(BUILTIN_TOPICS)

    def _maybe_linger(self, lane: Lane, eng_name: str, target: Target) -> None:
        """Now and then a page becomes something you work on for a long time, or leave open for hours."""
        ex = getattr(self.profile, "extras", None)
        if (self.rate is None or ex is None or not getattr(ex, "long_sessions", False) or lane.linger or getattr(lane, "parent", None)
                or target.kind != "html" or target.role in ("search", "linger", "adult") or eng_name not in ("crawl", "onion")
                or target.activity):
            return
        r, now, scale = self.rng.random(), self.clock(), self.profile.realtime_scale
        chat = False
        if r < 0.11 and eng_name == "crawl" and getattr(ex, "persona", "") in ("Default", "Renaissance Man") \
                and self.rng.random() < self.DUCK_AI_CHANCE:
            target = Target(url=self.DUCK_AI_URL, role="linger", note="duck.ai chat")   # the page to come back to
            chat = True
        if eng_name == "onion":                        # Tor: now and then a 20-30 minute interactive session on one site
            if r < 0.15:
                minutes = self.rng.uniform(20, 30)
                lane.linger = {"mode": "work", "url": target.url, "engine": eng_name, "exclusive": False, "chat": False,
                               "started": now, "until": now + minutes * 60 * scale,
                               "next_at": now + self.rng.uniform(45, 180) * scale, "other_at": now + self._other_site_gap()}
                self._emit("info", lane.name, f"Active session on an onion site for about {minutes:.0f} minutes"
                                              " (searching or reading page after page), alongside other onion visits.")
            return
        if r < 0.008:                                  # rare, and shorter than before: mostly continued use
            hours = self.rng.uniform(0.5, 2.0)
            excl = self._exclusive()
            lane.linger = {"mode": "away", "url": target.url, "engine": eng_name, "exclusive": excl, "chat": chat,
                           "theme": target.theme,
                           "started": now,
                           "until": now + hours * 3600 * scale, "next_at": 0.0,
                           "other_at": now + self._away_detour_gap()}
            self._emit("info", lane.name, f"Long session: left a page open for about {hours:.1f} h to come back to "
                                          + ("(stepped away: a little other activity continues meanwhile)."
                                             if excl else "(other activity carries on as usual)."))
        elif r < 0.11:
            minutes = min(self.MAX_SESSION_S / 60, max(15.0, self.rng.lognormvariate(3.7, 0.6)))   # typically ~40; never over 2 h
            excl = self._exclusive()
            lane.linger = {"mode": "work", "url": target.url, "engine": eng_name, "exclusive": excl, "chat": chat,
                           "theme": target.theme,
                           "started": now,
                           "until": now + minutes * 60 * scale, "next_at": now + self.rng.uniform(120, 600) * scale,
                           "other_at": now + self._other_site_gap()}
            self._emit("info", lane.name, f"Long session: keeps coming back to the same page for about "
                                          f"{minutes:.0f} minutes" + (", mostly on it alone." if excl else
                                                                      ", alongside everything else."))

    LOOKUPS_WITH_PAGES = 0.75        # most lookups come while a page is open; the rest on their own, as background apps do

    def _wait_for_a_page(self, limit: float) -> None:
        """Hold a lookup until a web page is being read (at most `limit` seconds), so lookups come in the same stretches as
        the browsing instead of as an even drip through hours when nobody seems to be there."""
        if self.rng.random() >= self.LOOKUPS_WITH_PAGES:
            return
        waited = 0.0
        while waited < limit and not self._stopped():
            if any(r.get("engine") not in SIDE_KINDS and r.get("lane") != "tor" for r in self._current_all()):
                return
            nap = min(limit - waited, self.rng.uniform(1.0, 4.0))
            self.sleep_fn(nap * self.profile.realtime_scale)
            waited += nap

    def _side_loop(self, eng_name: str) -> None:
        """One kind of noise on its own schedule, at the same time as everything else."""
        while not self._stopped():
            if self.paused or self.hour is None or self._data_capped():
                self.sleep_fn(1.0)
                continue
            lanes = [ln for ln in self.lanes
                     if eng_name in ln.engines and ln.open and not ln.budgets[eng_name].exhausted]
            if not lanes:
                self.sleep_fn(5.0)
                continue
            tor = [ln for ln in lanes if ln.name == "tor"]
            rest = [ln for ln in lanes if ln.name != "tor"]
            lane = self.rng.choice(tor) if tor and (not rest or self.rng.random() < 0.4) else rest[0]
            budget = lane.budgets[eng_name]
            # spread what's left of this hour's allowance over what's left of the hour, irregularly
            seconds_left = max(30.0, self._hour_end - self.clock())
            # (mostly short gaps and now and then a long one, as lookups really come, around the same average)
            gap = seconds_left / max(1, budget.remaining) * min(5.0, self.rng.lognormvariate(-0.45, 0.95))
            self.sleep_fn(min(gap, seconds_left) * self.profile.realtime_scale)
            if eng_name == "dns":
                self._wait_for_a_page(min(gap, 120.0))
            if self._stopped() or self.paused or self._data_capped():
                continue
            ident = lane.identity or self._identity_pacer_for(lane)[0]
            target = self._make_target(lane, eng_name, ident)
            for _ in range(5):                         # a site you really visit: pick another name, as the page lanes do
                host = self._guard_host(target) if self.guard is not None else None
                if host is None or not self.guard.blocks(host):
                    break
                target = self._make_target(lane, eng_name, ident)
            self._set_current(lane, {"lane": lane.name, "engine": eng_name, "url": _shown(target),
                                     "started": time.time(), "role": target.role})
            try:
                result = self._probe(lane, ident, target)
            except Exception as exc:                       # a side stream must never take the app down
                result = HitResult(None, error=f"{type(exc).__name__}: {exc}")
            finally:
                self._clear_current(lane)
            if (result.error or "").startswith("skipped:"):
                # Held back on purpose, nothing was sent: not a failure of the web lane, and no reason to hurry the next one.
                if self.clock() - self.__dict__.get("_skip_said", -1e9) > 900:
                    self.__dict__["_skip_said"] = self.clock()
                    self._emit("info", lane.name, f"{eng_name}: {result.error}")
                self.sleep_fn(self.rng.uniform(20.0, 90.0) * self.profile.realtime_scale)
                continue
            with self._rec_lock:
                self.bytes_today += int(getattr(result, "bytes", 0) or 0)
                if result.ok:
                    budget.record_hit(self.clock())
                    lane.hits_total += 1
                    lane.last_hit_ts = time.time()
                    lane.note_result(True)
                else:
                    budget.record_failure(self.clock())
                    lane.failures_total += 1
                    lane.last_error = result.error or f"HTTP {result.status}"
                    lane.note_result(False, lane.last_error)
                    self.day_failures += 1
                self._record_hit(lane, eng_name, lane.identity, target, result)
                if self._data_capped():
                    self.paused = "failures"

    def _start_side_streams(self) -> None:
        for eng in self.side_streams:
            th = threading.Thread(target=self._side_loop, args=(eng,), daemon=True, name=f"side-{eng}")
            th.start()
            self._side_threads.append(th)

    def _restart_dead_lanes(self) -> None:
        """Start a fresh thread for any lane thread that stopped. A lane thread only stops if something escaped
        its own loop (its body catches a failed visit, so that is not it) — until now that lane then sat dead
        for the rest of the run, silently, while the other lanes carried on. A thread in a long dwell is alive
        (it is sleeping, not dead), so this never restarts a lane that is merely busy."""
        for i, th in enumerate(list(self._lane_threads)):
            if th.is_alive() or i >= len(self.lanes):
                continue
            lane = self.lanes[i]
            self._emit("warn", "scheduler", f"The {lane.name} lane thread stopped; started it again.")
            new = threading.Thread(target=self._lane_loop, args=(lane,), daemon=True, name=f"lane-{lane.name}")
            new.start()
            self._lane_threads[i] = new

    def run_forever(self) -> None:
        """Long-running mode for the app: honours stop/pause, resets budgets daily.

        Multi-threaded, by design: one thread per lane (plus the side streams), and this thread only supervises —
        day/hour rollover, the heartbeat, and stopping. A lane thread does only its own lane's visits, so a long
        dwell (up to 30 minutes) or a long session (up to 2 hours) on one lane sleeps only that lane's thread:
        the Tor lane keeps visiting onion sites while a clearnet lane sits on a page, and vice versa. Several
        rule sets — pacing, linger sessions, habits, the Tor keep-alive — are therefore acting at the same time,
        the way a person has several things going on at once, instead of one thing after another in sequence."""
        self._emit("info", "scheduler", "Noise generation started.")
        self._start_side_streams()
        if not self._lane_threads:
            for lane in self.lanes:
                th = threading.Thread(target=self._lane_loop, args=(lane,), daemon=True, name=f"lane-{lane.name}")
                th.start()
                self._lane_threads.append(th)
            self._start_helpers()
        while not self._stopped():
            self.last_beat = time.time()
            self._restart_dead_lanes()
            now = time.localtime()
            if now.tm_yday != self.day:
                self.day = now.tm_yday
                self.reset_budgets()
                if self._paused == "failures":
                    self.paused = False
            if self.rate is not None and now.tm_hour != self.hour:
                first = self.hour is None
                total = self.plan_hour(now.tm_hour)
                # first plan after Start: begin within seconds. Later hours: a short, random offset,
                # never a burst exactly on the hour mark.
                wait = self.rng.uniform(3, 20) if first else self.rng.uniform(0, min(120.0, 3600.0 / max(total, 0.25)))
                if first:
                    self._emit("info", "scheduler", f"First action in about {wait:.0f} seconds.")
                self.sleep_fn(wait * self.profile.realtime_scale)
                continue
            self.sleep_fn(1.0)       # the lane threads do the visits; this thread supervises
        for th in self._lane_threads:      # a lane in a dwell yields on stop, so this is normally quick
            th.join(timeout=10.0)
        self.close()
        self._emit("info", "scheduler", "Noise generation stopped.")

    def close(self) -> None:
        """Release transport resources. A lane's own transport is closed by its lane thread when it stops
        (only that thread can close its browser); this is the fallback for transports that never ran on a
        lane thread, such as a one-off runner's."""
        for lane in self.lanes:
            fn = getattr(lane.transport, "close", None)
            if fn:
                try:
                    fn()
                except Exception:
                    pass

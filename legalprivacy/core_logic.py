"""The decision rules for Tor recovery and DNS resolver choice, in one file, with no threads, logging, clocks or
network. Every function takes plain numbers and lists and returns a plain answer, so the same rules can be written
in another language and checked against this one with the same inputs (see tests/core_vectors.json and tools/core_logic.R).

Randomness is never drawn in here: callers pass in the uniform(0, 1) numbers they drew, so a test can feed both
languages the same numbers. Nothing here may use fixed, repeatable delays: every time is a centre scaled by a draw.
"""
from __future__ import annotations

# ── Tor ladder: how long Tor may go without ONE onion page loading before each step (seconds, the centres) ──────────────
PROBE_AT = 5 * 60            # load a test page now
NEWID_AT = 8 * 60            # ask for a new identity
RESTART_AT = 11 * 60         # restart Tor completely
RESET_AT = 13 * 60           # delete Tor's saved state and try the next way of connecting
ALARM_AT = 15 * 60           # raise the alarm (the steps go on)
AGAIN = 10 * 60              # while the alarm is on, go round again this often
RETEST_NEWID = 20.0          # wait for new circuits before the test page
RETEST_RESTART = 30.0        # wait after a restart before the test page
RESET_GAP = 120.0            # least time between a restart and the reset
MIN_GAP = 45.0               # the ordered steps are never closer together than this
RETEST_FAILED = 60.0         # a failed test page after a restart is tried again about this much later
LAD_DRAWS = 10               # uniform numbers needed by draw_ladder_times
SCALE_LO, SCALE_HI = 0.6, 1.5    # each time is its centre times a number in this range

# ── DNS ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────
DNS_FACTOR_LO, DNS_FACTOR_HI = 0.75, 1.5   # the "too slow" cutoff is the setting times a fresh number in this range
RTT_HISTORY = 3              # a server's speed is the best of its last this-many answers
MAX_SHARE = 0.50             # no server answers more than this share of recent lookups (when there are others)
DISPUTED_WEIGHT = 0.3        # a server the others disagree with is used this much less


def scale(u: float) -> float:
    """Turn a uniform(0, 1) draw into the factor applied to a centre."""
    return SCALE_LO + (SCALE_HI - SCALE_LO) * u


def draw_ladder_times(u: list[float]) -> dict[str, float]:
    """One episode's own times from LAD_DRAWS uniform numbers. The five ordered steps keep their order and are at
    least MIN_GAP apart; the rest are single draws."""
    if len(u) < LAD_DRAWS:
        raise ValueError(f"need {LAD_DRAWS} numbers")
    ordered = sorted(c * scale(x) for c, x in zip((PROBE_AT, NEWID_AT, RESTART_AT, RESET_AT, ALARM_AT), u[:5]))
    for i in range(1, len(ordered)):
        ordered[i] = max(ordered[i], ordered[i - 1] + MIN_GAP)
    t = dict(zip(("probe", "newid", "restart", "reset", "alarm"), ordered))
    t["again"] = AGAIN * scale(u[5])
    t["retest_newid"] = RETEST_NEWID * scale(u[6])
    t["retest_restart"] = RETEST_RESTART * scale(u[7])
    t["reset_gap"] = RESET_GAP * scale(u[8])
    t["retest_failed"] = RETEST_FAILED * scale(u[9])
    return t


def ladder_decide(step: int, idle: float, t: dict[str, float], busy: bool, probe_pending: bool,
                  since_restart: float) -> tuple[str | None, int]:
    """What the Tor ladder does next. step: 0 nothing done, 1 test page, 2 new identity, 3 restart, 4 reset.
    idle: seconds since the last onion page loaded. busy: a test page is loading now. probe_pending: a later test
    page is already scheduled. since_restart: seconds since Tor was last restarted by the ladder.
    Returns (action, new_step); action is None, "newid", "restart", "reset" or "probe".
    Once the alarm time has passed and the last round is done, it goes round again (back to step 2) every t["again"]."""
    if idle >= t["alarm"] and step >= 4 and since_restart >= t["again"] and not busy:
        step = 2
    if idle >= t["reset"] and step == 3 and not busy and since_restart >= t["reset_gap"]:
        return "reset", 4
    if idle >= t["restart"] and step < 3 and not busy and not probe_pending:
        return "restart", 3
    if idle >= t["newid"] and step < 2 and not busy and not probe_pending:
        return "newid", 2
    if idle >= t["probe"] and step < 1 and not busy and not probe_pending:
        return "probe", 1
    return None, step


def alarm_on(idle: float, t: dict[str, float]) -> bool:
    return idle >= t["alarm"]


# ── DNS ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def dns_cutoff(slow_ms: float, u: float) -> float:
    """This check's "too slow" limit in ms, from the setting and one uniform(0, 1) draw."""
    return slow_ms * (DNS_FACTOR_LO + (DNS_FACTOR_HI - DNS_FACTOR_LO) * u)


def smooth_rtt(history: list[int], answered: bool, rtt_ms: int | None) -> tuple[list[int], int | None]:
    """A server's speed is the best of its last RTT_HISTORY answers; one that did not answer is down at once and
    forgets its history. Returns (new history, speed to use)."""
    if answered and rtt_ms is not None:
        history = (list(history) + [rtt_ms])[-RTT_HISTORY:]
        return history, min(history)
    return [], rtt_ms


def is_usable(verdict: str, checked: bool, ok: bool, rtt_ms: int | None, fast_only: bool, cutoff: float,
              any_checked: bool) -> bool:
    """Whether one resolver may be used. A server caught lying is out. One not checked yet is usable until a check
    says otherwise (for the fast pool only while nothing at all has been checked). Otherwise it must answer, and for
    the fast pool answer within the cutoff."""
    if verdict in ("hijack", "disagrees"):
        return False
    if not checked:
        return (not fast_only) or (not any_checked)
    return ok and ((not fast_only) or (rtt_ms or 0) <= cutoff)


def cap_share(pool: list[str], recent: list[str]) -> list[str]:
    """Drop any server that answered more than MAX_SHARE of the recent lookups, if there are at least 3 to choose
    from and at least 10 recent lookups; if that would leave none, keep them all."""
    if len(pool) < 3 or len(recent) < 10:
        return list(pool)
    keep = [ip for ip in pool if recent.count(ip) / len(recent) <= MAX_SHARE]
    return keep or list(pool)


def choice_weights(weights: list[float], disputed: list[bool]) -> list[float]:
    return [w * (DISPUTED_WEIGHT if d else 1.0) for w, d in zip(weights, disputed)]


def first_pool(fast_primaries: list, fallbacks: list, slow_primaries: list) -> list:
    """Fast primaries; else fallbacks; else primaries that answer but slowly; else nothing."""
    for pool in (fast_primaries, fallbacks, slow_primaries):
        if pool:
            return pool
    return []


# ── Tor: ways of connecting, and retrying a failed start (tormanager) ───────────────────────────────────────────────────
POST_READY_DEAD = 90         # connected but no circuits for about this long: ask for a new identity (centre)
NEWNYM_GRACE = 20            # about this long after that before a full recovery (centre)
RETRY_DELAY = 2              # seconds before the next way is tried
MAX_BACKOFF = 600            # longest wait between whole rounds of ways
ROUND_BACKOFF_FIRST = 30     # first wait between rounds; doubles each round
STALL_SECS = 90              # no bootstrap progress for this long (and not connected) = stuck
REFUSED_SECS = 20            # every bridge refused by the avoid list for this long = stuck


def way_ladder(configured: str, auto: bool, has_own_bridges: bool, usable: dict[str, bool]) -> list[str]:
    """Ways to connect, in order: what you chose, then (if automatic) direct and each built-in bridge type, then your
    own bridges. A way with no usable bridges is skipped. usable: bridge type -> whether any bridge of it is allowed."""
    order = [configured] + (["off", "obfs4", "snowflake", "meek", "custom"] if auto else [])
    out: list[str] = []
    for m in order:
        if m in out or (m == "custom" and not has_own_bridges):
            continue
        if m != "off" and not usable.get(m, False):
            continue
        out.append(m)
    return out or ["off"]


def next_way(ladder: list[str], current: str) -> str:
    """The way after `current`, wrapping round; the first if `current` is not on the ladder."""
    return ladder[(ladder.index(current) + 1) % len(ladder)] if current in ladder else ladder[0]


def recover_step(attempt: int, rounds: int, ladder_len: int, retry_delay: float = RETRY_DELAY,
                 max_backoff: float = MAX_BACKOFF, u: float = 4 / 9) -> tuple[int, int, float, bool]:
    """A start failed: which way next. Returns (attempt, rounds, wait seconds, wipe Tor's state first). After the last
    way, Tor is reset completely and the ladder starts again, waiting longer each round. u: a uniform(0, 1) draw that
    scales the wait (4/9 gives the centre), so reconnects never come at a fixed delay."""
    attempt += 1
    delay = float(retry_delay)
    wipe = False
    if attempt >= ladder_len:
        attempt, rounds = 0, rounds + 1
        delay = float(min(ROUND_BACKOFF_FIRST * 2 ** (rounds - 1), max_backoff))
        wipe = True
    return attempt, rounds, delay * scale(u), wipe


def post_ready_step(dead_secs: float, newnym_sent: bool, dead_limit: float, grace_limit: float) -> str:
    """Tor says it is connected but has no circuits. dead_limit and grace_limit are this watch's own drawn times
    (the centres times scale(u)). Returns "wait", "newnym" (ask for a new identity) or "recover" (start over)."""
    if not newnym_sent and dead_secs >= dead_limit:
        return "newnym"
    if newnym_sent and dead_secs >= dead_limit + grace_limit:
        return "recover"
    return "wait"


def stuck(state: str, secs_since_progress: float, secs_refused: float | None, pct: int) -> str | None:
    """Why a start counts as stuck, or None."""
    if state == "error":
        return "Tor stopped"
    if secs_refused is not None and secs_refused > REFUSED_SECS and pct < 10:
        return "every bridge was refused by the avoid list"
    if secs_since_progress > STALL_SECS:
        return "no progress"
    return None


# ── keep-alive: restarting the noise and Tor itself ─────────────────────────────────────────────────────────────────────
BACKOFF_FIRST, BACKOFF_MAX = 5.0, 300.0
TOR_START_FLOOR = 60.0       # least wait between tries to start a dead Tor


def backoff(tries: int) -> float:
    """Seconds to wait before try number tries + 1: 0 for the first, then 5, 10, 20 ... at most 300."""
    return 0.0 if tries <= 0 else min(BACKOFF_MAX, BACKOFF_FIRST * 2 ** (tries - 1))


def tor_start_wait(tries: int) -> float:
    return max(TOR_START_FLOOR, backoff(tries))


# ── the onion lane: when several visits fail in a row (scheduler) ──────────────────────────────────────────────────────
ONION_STREAK = 4             # failed onion visits in a row before Tor is blamed
ONION_FIX_EVERY = 300.0      # at most one fix this often
NODESC_STREAK = 2            # sites in a row with no directory answer before fresh circuits
NODESC_RESTART_STREAK = 4    # ...and this many before a restart
NODESC_EVERY = 90.0          # at most one step this often
TOR_RECOVER_EVERY = 10.0     # at most one identity request this often after a failed visit


def onion_trouble(streak: int, now: float, fix_times: list[float],
                  gap: float = ONION_FIX_EVERY) -> tuple[int | None, int, list[float]]:
    """One more failed onion visit. Returns (level or None, new streak, new fix times). level 1 = fresh circuits,
    2 = restart Tor (when a fix was already made in the last hour). At most one fix per gap seconds (the caller
    draws it around ONION_FIX_EVERY)."""
    streak += 1
    if streak < ONION_STREAK:
        return None, streak, fix_times
    if fix_times and now - fix_times[-1] < gap:
        return None, streak, fix_times
    level = 2 if sum(1 for x in fix_times if now - x < 3600) >= 1 else 1
    return level, 0, [x for x in fix_times if now - x < 3600] + [now]


def nodesc(streak: int, now: float, last_fix_at: float, gap: float = NODESC_EVERY) -> tuple[int | None, int, float]:
    """One more site whose directory lookup failed. Returns (level or None, new streak, new last fix time).
    2 in a row = fresh circuits (1); 4 in a row after an earlier fix = restart (2). One step per gap seconds (drawn
    by the caller around NODESC_EVERY)."""
    streak += 1
    if streak < NODESC_STREAK or now - last_fix_at < gap:
        return None, streak, last_fix_at
    level = 2 if streak >= NODESC_RESTART_STREAK and last_fix_at else 1
    return level, (0 if level == 2 else streak), now


def may_ask_for_identity(now: float, last_at: float | None) -> bool:
    return last_at is None or now - last_at >= TOR_RECOVER_EVERY


# ── patience after a failed Tor visit (scheduler) ──────────────────────────────────────────────────────────────────────
RETRY_CHANCE = 0.80          # a failed onion page is retried this often
NEWID_FIRST_CHANCE = 0.15    # ...and this share of those ask for a new identity first
RETRY_WAIT = (30.0, 180.0)   # the retry comes this many seconds later (uniform)
ROUTINE_NEWNYM = (600.0, 2400.0)   # routine fresh circuits every this many seconds (uniform)
FAIL_LIMIT = (2, 5)          # this many failures in a row (random integer) = new identity


def patience(r: float, is_onion: bool, already_retried: bool, site_dead: bool, retried_count: int, streak: int,
             limit: int) -> dict:
    """After one failed Tor visit. r: a uniform(0, 1) draw. Returns {"retry": bool, "streak": int, "reconnect": bool}.
    A retry (onion pages only) is planned with probability RETRY_CHANCE unless the site was already retried or is resting; a small share
    of those first ask for a new identity (the streak jumps to the limit). At the limit, ask for a new identity."""
    retry = is_onion and (not already_retried) and retried_count < 500 and r < RETRY_CHANCE and not site_dead
    streak += 1
    if retry and r < NEWID_FIRST_CHANCE:
        streak = limit
    return {"retry": retry, "streak": streak, "reconnect": streak >= limit}


# ── Tor health: when the app switches on bridges by itself (controller) ─────────────────────────────────────────────────
UNHEALTHY_PER_10_MIN = 3     # fixes in the last 10 minutes that mean Tor's health is bad


def tor_health(fix_times: list[float], now: float, last_error: str, managed: bool, bridges_off: bool,
               ready: bool, level: int) -> dict:
    """What to do when the ladder asks for a fix. Returns {"fixes": new list, "unhealthy": bool, "bridges": bool,
    "level": int}. Bridges go on when fixes are too frequent, or the last error is an unreachable introduction
    point, for a Tor this app runs that is not using bridges yet. Tor not yet connected raises level 1 to a restart."""
    fixes = [x for x in fix_times if now - x < 3600] + [now]
    unhealthy = sum(1 for x in fixes if now - x < 600) >= UNHEALTHY_PER_10_MIN
    bridges = (unhealthy or "introduction point" in last_error.lower()) and managed and bridges_off
    if bridges:
        level = 2                # switching bridges on is the change: restart on them, do not skip on to the next way
    if not ready:
        level = max(level, 2)
    return {"fixes": fixes, "unhealthy": unhealthy, "bridges": bridges, "level": level}

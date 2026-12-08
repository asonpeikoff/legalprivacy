"""Write tests/core_vectors.json: inputs and the answers legalprivacy/core_logic.py gives, for checking another port.
Run: python tools/make_core_vectors.py"""
import json
import random
from pathlib import Path

from legalprivacy import core_logic as c

rng = random.Random(20261205)
V = {}

# ladder times
V["draw_ladder_times"] = [{"u": u, "out": c.draw_ladder_times(u)}
                          for u in ([4 / 9] * 10, [0.0] * 10, [1.0] * 10, [0.5, 0.1, 0.9, 0.3, 0.7, 0.2, 0.8, 0.4, 0.6, 0.35])
                          + tuple([rng.random() for _ in range(10)] for _ in range(6))]

# ladder decisions
t0 = c.draw_ladder_times([4 / 9] * 10)
cases = []
for _ in range(400):
    a = dict(step=rng.randint(0, 4), idle=round(rng.uniform(0, 1500), 1), busy=rng.random() < 0.2,
             probe_pending=rng.random() < 0.3, since_restart=round(rng.uniform(0, 900), 1))
    act, step = c.ladder_decide(a["step"], a["idle"], t0, a["busy"], a["probe_pending"], a["since_restart"])
    cases.append({"in": a, "action": act, "step": step, "alarm": c.alarm_on(a["idle"], t0)})
V["ladder_decide"] = {"t": t0, "cases": cases}

# dns
V["dns_cutoff"] = [{"slow_ms": s, "u": u, "out": c.dns_cutoff(s, u)} for s, u in ((700, 0), (700, 1), (700, 0.5), (250, 0.3))]
seqs = []
for _ in range(12):
    hist, out = [], []
    for _ in range(8):
        ok = rng.random() < 0.8
        rtt = rng.randint(40, 1200) if ok else None
        hist, spd = c.smooth_rtt(hist, ok, rtt)
        out.append({"ok": ok, "rtt": rtt, "speed": spd, "history": hist})
    seqs.append(out)
V["smooth_rtt"] = seqs
V["is_usable"] = []
for verdict in ("ok", "slow", "hijack", "disagrees"):
    for checked in (True, False):
        for ok in (True, False):
            for rtt in (None, 100, 900):
                for fast in (True, False):
                    for anyc in (True, False):
                        a = dict(verdict=verdict, checked=checked, ok=ok, rtt_ms=rtt, fast_only=fast, cutoff=700.0,
                                 any_checked=anyc)
                        V["is_usable"].append({"in": a, "out": c.is_usable(**a)})
V["cap_share"] = []
for _ in range(30):
    pool = rng.sample(["a", "b", "c", "d", "e"], rng.randint(1, 5))
    recent = [rng.choice(["a", "a", "a", "b", "c", "d"]) for _ in range(rng.randint(0, 40))]
    V["cap_share"].append({"pool": pool, "recent": recent, "out": c.cap_share(pool, recent)})
V["choice_weights"] = [{"weights": [1, 2, 0.5], "disputed": d, "out": c.choice_weights([1, 2, 0.5], d)}
                       for d in ([False] * 3, [True, False, True])]
V["first_pool"] = [{"a": a, "b": b, "c": cc, "out": c.first_pool(a, b, cc)}
                   for a, b, cc in (([1], [2], [3]), ([], [2], [3]), ([], [], [3]), ([], [], []))]

# tor connecting
V["way_ladder"] = []
for conf in ("off", "obfs4", "snowflake", "custom"):
    for auto in (True, False):
        for own in (True, False):
            for use in ({"obfs4": True, "snowflake": True, "meek": True, "custom": True},
                        {"obfs4": False, "snowflake": True, "meek": False, "custom": True}, {}):
                a = dict(configured=conf, auto=auto, has_own_bridges=own, usable=use)
                V["way_ladder"].append({"in": a, "out": c.way_ladder(**a)})
V["next_way"] = [{"ladder": ld, "current": cur, "out": c.next_way(ld, cur)}
                 for ld in (["off", "obfs4", "snowflake"], ["off"]) for cur in ("off", "obfs4", "snowflake", "meek")]
V["recover_step"] = [{"in": [a, r, n, u], "out": list(c.recover_step(a, r, n, c.RETRY_DELAY, c.MAX_BACKOFF, u))}
                     for a in range(0, 5) for r in range(0, 8) for n in (1, 3, 5) for u in (0.0, 4 / 9, 1.0)]
V["stuck"] = [{"in": dict(state=s, secs_since_progress=p, secs_refused=r, pct=g),
               "out": c.stuck(s, p, r, g)}
              for s in ("ready", "error", "bootstrapping") for p in (0, 89, 91) for r in (None, 10, 25) for g in (5, 50)]
V["post_ready_step"] = [{"in": dict(dead_secs=d, newnym_sent=n, dead_limit=90.0, grace_limit=20.0),
                         "out": c.post_ready_step(d, n, 90.0, 20.0)}
                        for d in (0, 89, 90, 100, 109, 110, 500) for n in (False, True)]
V["backoff"] = [{"tries": n, "backoff": c.backoff(n), "tor_start_wait": c.tor_start_wait(n)} for n in range(-1, 12)]

# onion failures
streak, fixes, now, rows = 0, [], 1000.0, []
for _ in range(60):
    now += rng.uniform(1, 200)
    gap = round(c.ONION_FIX_EVERY * c.scale(rng.random()), 3)
    level, streak, fixes = c.onion_trouble(streak, now, fixes, gap)
    rows.append({"now": now, "gap": gap, "level": level, "streak": streak, "fixes": fixes})
V["onion_trouble"] = rows
streak, last, now, rows = 0, 0.0, 1000.0, []
for _ in range(60):
    now += rng.uniform(1, 60)
    gap = round(c.NODESC_EVERY * c.scale(rng.random()), 3)
    level, streak, last = c.nodesc(streak, now, last, gap)
    rows.append({"now": now, "gap": gap, "level": level, "streak": streak, "last": last})
V["nodesc"] = rows
V["may_ask_for_identity"] = [{"now": n, "last": l, "out": c.may_ask_for_identity(n, l)}
                             for n, l in ((100.0, None), (100.0, 95.0), (100.0, 90.0), (100.0, 80.0))]
V["patience"] = [{"in": dict(r=r, is_onion=o, already_retried=a, site_dead=d, retried_count=n, streak=s, limit=lim),
                  "out": c.patience(r, o, a, d, n, s, lim)}
                 for r in (0.05, 0.5, 0.85) for o in (True, False) for a in (False, True) for d in (False, True) for n in (0, 600)
                 for s in (0, 2) for lim in (2, 5)]
V["tor_health"] = []
for _ in range(60):
    a = dict(fix_times=sorted(round(1000 - rng.uniform(0, 4000), 1) for _ in range(rng.randint(0, 6))), now=1000.0,
             last_error=rng.choice(["", "could not reach introduction point", "other"]), managed=rng.random() < 0.8,
             bridges_off=rng.random() < 0.7, ready=rng.random() < 0.6, level=rng.randint(1, 3))
    V["tor_health"].append({"in": a, "out": c.tor_health(**a)})

Path(__file__).resolve().parent.parent.joinpath("tests", "core_vectors.json").write_text(json.dumps(V, indent=1), encoding="utf-8")
print({k: len(v) if isinstance(v, list) else len(v["cases"]) for k, v in V.items()})

"""Traffic Decks (experimental): try settings as a draft, see the day they would plan, then apply them in one go.

The live settings are "deck A", a draft is "deck B". The preview runs the same hourly planner the scheduler uses
(rate.RatePlanner, through activity.intended), so the waveform is what would be planned, on average. It is a plan,
not a promise: daily budgets, the data cap, pacing and failures can all make the real day smaller.
Nothing here sends traffic, and nothing changes until Controller.decks_drop.

A draft holds only the settings in FIELDS. The safety rules are not among them.
"""
from __future__ import annotations

from typing import Any, Callable

from .activity import intended
from .config import ConfigError, Profile, _persona_name
from .interests import PERSONAS
from .mixnudge import KINDS, nudge_phones, nudge_shares, shares
from .rate import RateConfig
from .scheduler import ONION_MAX_PER_HOUR

SWITCHES = ("auto_correct", "polite", "low_data", "packet_shaping")
FIELDS = ("level", "randomness", "browser", "plain", "onion", "phones", "persona") + SWITCHES


def onion_on(profile: Profile) -> bool:
    tor = profile.transports.get("tor")
    engine = profile.engines.get("onion")
    return bool(tor and tor.enabled and tor.onion and engine and engine.enabled)


def web_on(profile: Profile) -> bool:
    return any(n in profile.engines and profile.engines[n].enabled for n in ("search", "crawl"))


def kinds_on(profile: Profile) -> tuple[str, ...]:
    """The parts of the mix the knobs move. The same rule as the dashboard's nudge buttons: .onion needs Tor on."""
    tor = profile.transports.get("tor")
    return KINDS if tor and tor.enabled else ("browser", "plain")


def settings_of(profile: Profile) -> dict[str, Any]:
    """The draft that changes nothing: what is set right now."""
    tc, ex = profile.traffic, profile.extras
    kinds = kinds_on(profile)
    sh = shares({"browser": tc.browser, "plain": tc.plain, "onion": tc.onion}, kinds)
    return {"level": float(profile.rate.level),
            "randomness": 0 if profile.rate.mode == "steady" else round(profile.rate.randomness * 100),
            "browser": round(sh.get("browser", 0.0), 1), "plain": round(sh.get("plain", 0.0), 1),
            "onion": round(sh.get("onion", 0.0), 1), "phones": round(tc.mobile_share * 100, 1),
            "persona": ex.persona, "auto_correct": bool(profile.rate.auto_correct), "polite": bool(ex.polite),
            "low_data": bool(ex.low_data), "packet_shaping": bool(profile.transports["clearnet"].packet_shaping)}


def check(draft: Any, profile: Profile) -> dict[str, Any]:
    """The live settings with the draft's changes laid over them, every value checked. Raises ConfigError."""
    if not isinstance(draft, dict):
        raise ConfigError("decks: the draft must be a set of settings")
    unknown = sorted(set(draft) - set(FIELDS))
    if unknown:
        raise ConfigError(f"decks: '{unknown[0]}' cannot be changed here")
    out = settings_of(profile)
    limits = {"level": (1, 10), "randomness": (0, 100), "browser": (0, 100), "plain": (0, 100),
              "onion": (0, 100), "phones": (0, 100)}
    for key, value in draft.items():
        if key in limits:
            lo, hi = limits[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
                raise ConfigError(f"decks: {key} must be a number from {lo} to {hi}")
            out[key] = float(value)
        elif key in SWITCHES:
            if not isinstance(value, bool):
                raise ConfigError(f"decks: {key} must be on or off")
            out[key] = value
        else:                                                   # persona
            if not isinstance(value, str):
                raise ConfigError("decks: persona must be a name")
            name = _persona_name(value)
            if name and name not in PERSONAS:
                raise ConfigError(f"decks: unknown persona '{name}'")
            out[key] = name
    if any(k in draft for k in KINDS):
        total = sum(out[k] for k in kinds_on(profile))
        if abs(total - 100.0) > 0.5:
            raise ConfigError("decks: the traffic mix must add up to 100%")
    return out


def nudge(draft: Any, profile: Profile, what: str, direction: int) -> dict[str, Any]:
    """One knob press on the draft."""
    cur = check(draft, profile)
    d = 1 if direction > 0 else -1
    if what == "phones":
        cur["phones"] = round(nudge_phones(cur["phones"] / 100.0, d) * 100.0, 1)
    elif what in kinds_on(profile):
        cur.update(nudge_shares({k: cur[k] for k in KINDS}, what, d, kinds_on(profile)))
    else:
        raise ConfigError("decks: that part of the mix cannot be moved (.onion needs Tor on)")
    return cur


def changes(draft: Any, profile: Profile) -> dict[str, Any]:
    """Only what differs from the live settings, so applying never rewrites something you did not touch."""
    live, new = settings_of(profile), check(draft, profile)
    diff = {k: v for k, v in new.items() if v != live[k]}
    if any(k in diff for k in KINDS):                           # the mix is one setting: its parts go together
        diff.update({k: new[k] for k in kinds_on(profile)})
    return diff


def to_config(diff: dict[str, Any]) -> dict[str, Any]:
    """The partial profile that carries those changes."""
    raw: dict[str, dict] = {}
    for key, value in diff.items():
        if key == "level":
            raw.setdefault("rate", {})["level"] = value
        elif key == "randomness":
            raw.setdefault("rate", {}).update(mode="random" if value > 0 else "steady", randomness=value / 100.0)
        elif key == "auto_correct":
            raw.setdefault("rate", {})[key] = value
        elif key in KINDS:
            raw.setdefault("traffic", {})[key] = value
        elif key == "phones":
            raw.setdefault("traffic", {})["mobile_share"] = round(value / 100.0, 3)
        elif key == "packet_shaping":
            raw["transports"] = {"clearnet": {"packet_shaping": value}}
        else:                                                   # persona, polite, low_data
            raw.setdefault("extras", {})[key] = value
    return raw


def search_share(settings: dict[str, Any], profile: Profile) -> float:
    """Searches as a part of the pages planned, as Runner.plan_hour counts them (lookups, installs and files run
    alongside and are not pages). The planner turns "searches an hour" into "pages an hour" with this."""
    amount = {n: float(profile.engines[n].budget_per_day) for n in ("search", "crawl")
              if n in profile.engines and profile.engines[n].enabled}
    if not amount.get("search"):
        return 0.3                                              # the scheduler's own fallback
    part = 1.0
    if onion_on(profile):
        web = settings["browser"] + settings["plain"]
        part = web / (web + settings["onion"]) if web + settings["onion"] else 1.0
    return part * amount["search"] / sum(amount.values()) or 0.3


def day(settings: dict[str, Any], profile: Profile,
        gain: Callable[[int], float] | None = None) -> dict[str, list[float]]:
    """Planned pages per hour of the day for each route, averaged over many simulated days (fixed seed, so the
    same settings always draw the same wave)."""
    ex = profile.extras
    rnd = settings["randomness"] / 100.0
    rate = RateConfig(mode="random" if rnd > 0 else "steady", level=settings["level"], randomness=rnd,
                      auto_correct=settings["auto_correct"])
    mean = intended(rate, search_share(settings, profile), ex.active_hours, ex.active_from, ex.active_to)["mean"]
    kinds = [k for k in KINDS if (k == "onion" and onion_on(profile)) or (k != "onion" and web_on(profile))]
    part = shares(settings, tuple(kinds))
    out: dict[str, list[float]] = {k: [] for k in KINDS}
    for hour, total in enumerate(mean):
        if gain is not None and settings["auto_correct"]:
            total *= gain(hour)
        onion = part.get("onion", 0.0) / 100.0
        if onion * total > ONION_MAX_PER_HOUR:                 # the scheduler holds the whole hour to this
            total = ONION_MAX_PER_HOUR / onion
        for k in KINDS:
            out[k].append(round(total * part.get(k, 0.0) / 100.0, 1))
    return out

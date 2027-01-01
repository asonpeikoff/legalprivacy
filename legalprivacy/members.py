"""Named people in one dashboard. Only portable browsing preferences cross the import boundary."""
from __future__ import annotations

import copy
import math
import re
import secrets
import time
from dataclasses import asdict, dataclass, field as dc_field

import yaml

from .config import ConfigError, Profile, apply_overrides

MAX_EXTRA = 4
MAX_IMPORT = 750_000
# Not a nested Profile: no app settings, credentials, executable paths, proxies, Tor, accounts,
# plugins, relay consent, observation, lists of personal sites, or other members. Never open an imported path.
PERSONAL = {
    "identity": ("ua_mode", "ua_pin", "own_ua", "ua_own_share", "rotate_every", "ua_refresh", "ua_delay_days"),
    "traffic": ("browser", "plain", "onion", "pattern", "mobile_share", "device"),
    "rate": ("level", "mode", "randomness", "auto_correct"),
    "queries": ("live", "dataset", "builtin", "words"),
    "extras": ("active_hours", "active_from", "active_to", "interests", "interest_salt", "interest_list",
               "interest_active", "interest_rotate_days", "interest_share", "persona", "persona_share",
               "custom_search_engines", "search_engines", "typos", "low_data", "daily_data_mb", "long_sessions",
               "site_list", "polite", "activity"),
}


def _pick(section: dict, keys) -> dict:
    if not isinstance(section, dict):
        raise ConfigError("Expected a section of member settings.")
    return {k: section[k] for k in keys if k in section}


def portable(raw: dict) -> dict:
    data = {k: _pick(raw.get(k, {}), fields) for k, fields in PERSONAL.items()}
    engines = raw.get("engines", {})
    if not isinstance(engines, dict):
        raise ConfigError("Expected a section of engines.")
    data["engines"] = {k: _pick(engines[k], ("enabled", "budget_per_day"))
                       for k in ("search", "crawl", "dns", "onion") if k in engines}
    return data


def snapshot(p: Profile) -> dict:
    return {"name": p.name, **portable({**{k: asdict(getattr(p, k)) for k in PERSONAL},
                                      "engines": {k: asdict(v) for k, v in p.engines.items()}})}


def _name(value) -> str:
    if not isinstance(value, str) or not value.isprintable() or not 1 <= len(value.strip()) <= 60:
        raise ConfigError("Give each person a name of 1 to 60 characters on one line.")
    return value.strip()


def _finite(value) -> bool:
    try:
        return type(value) in (float, int) and math.isfinite(value)
    except OverflowError:
        return False


def member_profile(owner: Profile, row: dict) -> Profile:
    """Build a separate scheduler profile; network and security policy come only from the host."""
    p = Profile(name=_name(row.get("name")))
    p.transports = copy.deepcopy(owner.transports)
    p.dns, p.realtime_scale = owner.dns, owner.realtime_scale
    p.extras.custom_interests = owner.extras.custom_interests
    p.extras.browser_dns, p.extras.dns_bursts = owner.extras.browser_dns, owner.extras.dns_bursts
    p.extras.duck_chat = p.extras.duck_images = p.extras.file_transfers = False
    for k in ("act_shopping", "act_reading", "act_watching", "act_files", "act_onion"):      # the switches are for everyone
        setattr(p.extras, k, getattr(owner.extras, k))
    p.extras.packages = "off"
    p.relay.enabled = p.relay.autostart = p.relay.acknowledged = False
    data = portable(row)
    for key, engine in data["engines"].items():
        weight = engine.get("budget_per_day", 0)
        if type(engine.get("enabled", True)) is not bool or type(weight) is not int or weight > 1_000_000:
            raise ConfigError(f"Invalid {key} engine settings.")
    for section in PERSONAL:
        for field, value in data[section].items():
            default = getattr(getattr(p, section), field)
            if isinstance(default, (str, bool, int)) and type(value) is not type(default):
                raise ConfigError(f"Invalid value for {section}.{field}.")
            if isinstance(default, float) and not _finite(value):
                raise ConfigError(f"Invalid number for {section}.{field}.")
    try:
        apply_overrides(p, data)
    except ConfigError:
        raise
    except (ValueError, TypeError, AttributeError, OverflowError) as exc:
        raise ConfigError("Check the member's browsing settings.") from exc
    if not 1 <= p.extras.interest_active <= len(p.extras.interest_themes):
        raise ConfigError("Choose at least one theme and no more than the library contains.")
    if not p.extras.interest_salt:
        p.extras.interest_salt = secrets.token_hex(8)
    if any(not v.isprintable() for v in (p.identity.own_ua, p.extras.interest_salt) if v):
        raise ConfigError("Use one line for each identity setting.")
    return p


def validate_members(owner: Profile, rows: list) -> list[dict]:
    if not isinstance(rows, list) or len(rows) > MAX_EXTRA:
        raise ConfigError("Use at most four additional household members.")
    result, ids, names = [], set(), {str(owner.name).strip().casefold()}
    for row in rows:
        if not isinstance(row, dict) or type(row.get("enabled", True)) is not bool:
            raise ConfigError("Expected a household member with a name and an on/off setting.")
        key = row.get("id", secrets.token_hex(12))
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{24}", key) or key in ids:
            raise ConfigError("Each member needs a different generated ID.")
        person = member_profile(owner, row)
        if person.name.casefold() in names:
            raise ConfigError("Each household member needs a different name.")
        if row.get("enabled", True):
            if owner.extras.household:
                raise ConfigError("Turn off the random household before enabling named members, or vice versa.")
            if not any(person.transports[k].enabled and person.active_engines(k) for k in ("clearnet", "tor")):
                raise ConfigError("No enabled member engines match the household transports.")
        ids.add(key)
        names.add(person.name.casefold())
        result.append({"id": key, "enabled": row.get("enabled", True), **snapshot(person)})
    return result


class _ImportLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ConfigError("Import a profile without YAML aliases.")
        return super().compose_node(parent, index)


def _import(text: str) -> dict:
    if not isinstance(text, str) or len(text.encode(errors="replace")) > MAX_IMPORT:
        raise ConfigError("Choose a config.yaml file of at most 750,000 bytes.")
    try:
        raw = yaml.load(text, Loader=_ImportLoader)
        if isinstance(raw, dict):
            raw = raw.get("profile", raw)
        if not isinstance(raw, dict) or not PERSONAL.keys() & raw.keys():
            raise ConfigError("Choose a legalPrivacy profile or config.yaml file.")
        return raw
    except ConfigError:
        raise
    except (yaml.YAMLError, RecursionError, TypeError, ValueError, OverflowError) as exc:
        raise ConfigError("Could not read the YAML profile. Check the file and its indentation.") from exc


def _merge(owner: Profile, additions: dict) -> None:
    if not isinstance(additions, dict):
        raise ConfigError("Expected a library of custom interests.")
    library = owner.extras.custom_interests
    for name, theme in additions.items():
        if name in library and theme != library[name]:
            raise ConfigError(f"The shared library already has a different '{name}'. Rename it before importing.")
    if additions:
        apply_overrides(owner, {"extras": {"custom_interests": library | additions}})


def _find(owner: Profile, key: str) -> dict:
    for row in owner.members:
        if row["id"] == key:
            return row
    raise ConfigError("Member not found. Reopen the household settings.")


def form_sections(row: dict, primary: bool) -> list:
    """Both dashboards edit the same portable fields. Paths here never come from imported keys."""
    from .interests import PERSONAS
    from .useragents import MOBILE_DEVICES, library

    who = [("name", "Name")]
    if not primary:
        who.append(("enabled", "Run this person"))
    pins = list(dict.fromkeys(["own", row["identity"]["ua_pin"], *(e["id"] for e in library())]))
    return [
        ("Person", who + [
            ("rate.level", "Activity level (1–10)"),
            ("rate.mode", "Pace", ["steady", "random"]),
            ("rate.randomness", "Randomness (0–1)"),
            ("rate.auto_correct", "Adjust to the household rhythm"),
            ("extras.activity", "Balance against local activity", ["off", "balance"]),
            ("extras.active_hours", "Use active hours"),
            ("extras.active_from", "Start hour (0–23, local)"),
            ("extras.active_to", "End hour (0–23, overnight is OK)"),
            ("extras.daily_data_mb", "Daily MB (0 = no limit)" if not primary else "Household daily MB (0 = no limit)"),
        ]),
        ("Interests", [
            ("extras.persona", "Persona (overrides rotation)", ["", *PERSONAS]),
            ("extras.persona_share", "Share following persona (0–1)"),
            ("extras.interests", "Rotate interests when there is no persona"),
            ("extras.interest_active", "Themes at once"),
            ("extras.interest_rotate_days", "Days between selections (1–365)"),
            ("extras.interest_share", "Share following themes (0–1)"),
        ]),
        ("Browser and phone", [
            ("identity.ua_mode", "Browser identity", ["mix", "pin", "rotate"]),
            ("identity.own_ua", "Saved user agent (blank = automatic)"),
            ("identity.ua_own_share", "Saved browser share in mix (0–1)"),
            ("identity.ua_pin", "Pin to (own = saved)", pins),
            ("identity.rotate_every", "Rotate every", ["hour", "day"]),
            ("identity.ua_refresh", "Browser version", ["installed", "fixed", "catalog"]),
            ("identity.ua_delay_days", "Catalog delay in days (0–365)"),
            ("traffic.mobile_share", "Phone share of random identities (0–1)"),
            ("traffic.device", "Phone model", ["mix", *MOBILE_DEVICES]),
        ]),
        ("Searches", [
            ("extras.typos", "Occasional typos"),
            ("queries.live", "Use current topics"),
            ("queries.dataset", "Use search datasets"),
            ("queries.builtin", "Use built-in topics"),
            ("queries.words", "Use dictionary words"),
        ]),
        ("Browsing", [
            ("traffic.pattern", "Pattern", ["blend", "alternate", "drift"]),
            ("traffic.browser", "Browser weight"),
            ("traffic.plain", "Plain HTTPS weight"),
            ("traffic.onion", "Onion weight (if Tor is on)"),
            ("extras.low_data", "Use less data"),
            ("extras.long_sessions", "Allow long sessions"),
            ("extras.polite", "Space out visits to the same site"),
            ("extras.site_list", "Source of sites", ["both", "tranco"]),
        ]),
        ("Activities", [
            (f"engines.{key}.{field}", label)
            for key, kind in (("search", "Searches"), ("crawl", "Pages"), ("dns", "DNS"), ("onion", "Onion visits"))
            for field, label in (("enabled", kind), ("budget_per_day", f"{kind} weight"))
        ]),
    ]


def editor(owner: Profile, body: dict) -> dict:
    """Preview only. Return the same form to Tk and the authenticated dashboard, never the raw file."""
    from .engines import ENGINE_NAMES

    key = body.get("id")
    primary = key == "primary"
    # Importing into an existing household must not silently overwrite another person's session.
    if key and not primary and "yaml" in body:
        raise ConfigError("Import a new person or select Import first person.")
    additions = {}
    if "yaml" in body:
        raw = _import(body["yaml"])
        row = portable(raw)
        row["name"] = raw.get("name", "Imported person")
        net = _pick(raw.get("transports", {}), ("tor", "clearnet"))
        for lane, engines in (("tor", ("onion",)), ("clearnet", ("search", "crawl", "dns"))):
            cfg = _pick(net.get(lane, {}), ("enabled", "onion"))
            if cfg.get("enabled", True) is not True or (lane == "tor" and cfg.get("onion", True) is not True):
                for engine in engines:
                    row["engines"].setdefault(engine, {})["enabled"] = False
        candidate = copy.deepcopy(owner)
        _merge(candidate, raw.get("extras", {}).get("custom_interests", {}))
        additions = {k: v for k, v in candidate.extras.custom_interests.items() if k not in owner.extras.custom_interests}
        owner = candidate
        row = snapshot(member_profile(owner, row))
    elif primary:
        row = snapshot(owner)
    elif key:
        row = copy.deepcopy(_find(owner, key))
    else:
        row = snapshot(owner)
        row["name"] = ""
        row["extras"]["interest_salt"] = secrets.token_hex(8)
    if not primary:
        row.setdefault("enabled", not owner.extras.household)
    return {"member": row, "library": additions, "themes": owner.extras.interest_themes,
            "engines": [*ENGINE_NAMES, *row["extras"]["custom_search_engines"]],
            "sections": form_sections(row, primary)}


def change(owner: Profile, body: dict) -> Profile:
    """Apply one edit to a copy. Neither an invalid profile nor a conflict can partly merge a library."""
    p = copy.deepcopy(owner)
    key, action = body.get("id"), body.get("action")
    if action == "remove":
        p.members.remove(_find(p, key))
    elif action == "save" and isinstance(body.get("member"), dict):
        raw = body["member"]
        row = {"enabled": raw.get("enabled", True), "name": raw.get("name"), **portable(raw)}
        if key == "primary":
            _merge(p, body.get("library", {}))
            # Only portable fields may be replaced, not the app or its safety and network settings.
            normalized = snapshot(member_profile(p, row))
            apply_overrides(p, normalized)
            if not any(p.transports[k].enabled and p.active_engines(k) for k in ("clearnet", "tor")):
                raise ConfigError("Enable at least one activity on a household connection.")
        elif key:
            _find(p, key).update(row)
        else:
            _merge(p, body.get("library", {}))
            p.members.append(row)
    else:
        raise ConfigError("Choose a member to add, edit or remove.")
    p.members = validate_members(p, p.members)
    return p


def runners(primary) -> list:
    """The live group is a snapshot, independent of edits that have not yet taken effect."""
    return [primary, *getattr(primary, "members", {}).values()] if primary is not None else []


def _combine_lane(target: dict, lane: dict) -> None:
    for field in ("hits", "failures", "errors_last_hour"):
        target[field] += lane[field]
    for name, other in lane["engines"].items():
        if name not in target["engines"]:
            target["engines"][name] = other
        else:
            for field, value in other.items():
                target["engines"][name][field] += value
    for stamp, fields in (("last_hit_ts", ()), ("last_result_ts", ("last_result", "last_error", "latency_ms")),
                          ("last_error_ts", ("last_error_kept",))):
        if (lane[stamp] or 0) > (target[stamp] or 0):
            target[stamp] = lane[stamp]
            for field in fields:
                target[field] = lane[field]


@dataclass
class DailyActivity:
    """One runner's counters, updated under its record lock. No request log, even temporarily."""
    pages: dict[str, int] = dc_field(default_factory=lambda: {"Browser": 0, "Plain": 0, "Tor": 0})
    devices: dict[str, int] = dc_field(default_factory=lambda: {"Desktop": 0, "Mobile": 0})
    searches: dict[str, int] = dc_field(default_factory=dict)
    themes: dict[str, int] = dc_field(default_factory=dict)
    hourly: list[int] = dc_field(default_factory=lambda: [0] * 24)
    dns: int = 0

    def hit(self, hour: int, lane, identity, target, result, extras) -> None:
        """Count successful actions by local hour. Only loaded web pages have a web identity or theme."""
        self.hourly[hour] += 1
        if target.kind == "dns":
            self.dns += 1 + getattr(result, "burst_answers", 0)
            return
        if target.kind != "html":
            return
        if lane.name == "tor":
            self.pages["Tor"] += 1
            return
        browser = getattr(getattr(lane, "transport", None), "is_browser", False)
        self.pages["Browser" if browser else "Plain"] += 1
        if identity is not None:
            self.devices["Mobile" if getattr(identity, "mobile", False) else "Desktop"] += 1
        if target.role == "search":
            from .engines import search_name
            name = search_name(target.url, extras)
            self.searches[name] = self.searches.get(name, 0) + 1
        if target.theme:
            self.themes[target.theme] = self.themes.get(target.theme, 0) + 1


def dashboard(owner: Profile, primary, stats: dict) -> list[dict]:
    """Per-person totals plus combined counts for the existing dashboard. Don't start a second controller."""
    people = []
    by_name = {lane["name"]: lane for lane in stats["lanes"]}
    members = primary.members if primary else {}
    for row in [{"id": "", "name": owner.name, "enabled": True}, *owner.members]:
        r = members.get(row["id"]) if row["id"] else primary
        state = "Off" if not row["enabled"] else ("Pending" if primary else "Stopped")
        hits = 0
        active = []
        today = None
        if r:
            today = r.activity_today()
            hits = sum(l.hits_total for l in r.lanes)
            state = ("Data cap" if r._data_capped() else "Paused" if r.paused else
                     "Quiet hours" if not r._active_hour(time.localtime().tm_hour) else
                     "Running" if r.hour_target else "Idle")
            it = getattr(r.domains, "interests", None)
            if it:
                active = it.active()
            today["theme_share"] = r.domains.interest_share if it else 0.0
            if r is not primary:
                other = r.stats()
                stats["bytes_today"] += other["bytes_today"]
                stats["current_all"].extend(other["current_all"])
                for lane in other["lanes"]:
                    target = by_name.get(lane["name"])
                    if target is None:
                        stats["lanes"].append(lane)
                        by_name[lane["name"]] = lane
                    else:
                        _combine_lane(target, lane)
        people.append({"id": row["id"], "name": row["name"], "state": state, "hits": hits,
                       "bytes": r.personal_bytes if r else 0, "active": active, "today": today})
    if primary and stats["current_all"]:
        stats["current_all"].sort(key=lambda item: item.get("started", 0))
        stats["current"] = stats["current_all"][-1]
    return people

"""Application controller: one object the UI (and CLI) drives.

Owns the profile, the Tor manager, the scheduler thread and the event log, and
exposes simple start/stop/configure operations plus a JSON-friendly state()
snapshot for the dashboard.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import platform
import queue
import random
import re
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any

import yaml

from . import __version__, members
from . import core_logic as core
from .config import (ConfigError, ExtrasConfig, Profile, apply_overrides, profile_to_dict, valid_bridge_line)
from .engines import ENGINE_NAMES, PERSONA_SEARCH, SEARCH_WEIGHTS, load_wordlist
from .dnsplan import DnsPlan
from .domains import DomainPool
from .rate import RatePlanner, describe as describe_rate
from .events import EventLog
from .feeds import SITES, FeedStore
from .queries import QueryConfig, QuerySource
from .onion import BUILTIN_ONION_SEEDS, clean_seed_list
from .paths import app_dir, config_path, packaged, resolve_resource, write_private, write_private_bytes
from .scheduler import MaxFailuresExceeded, Runner, build_lanes
from .timing import about
from .tormanager import TorManager, find_tor_binary, port_open

PRESETS = {   # budgets per day: search / crawl / dns / onion
    "light":  {"search": 50,  "crawl": 20,  "dns": 80,  "onion": 100},
    "normal": {"search": 120, "crawl": 40,  "dns": 200, "onion": 240},
    "heavy":  {"search": 300, "crawl": 100, "dns": 500, "onion": 600},
}
def wipe_old_log_files() -> None:
    """Delete any cricket.log left by an older version. The app keeps no log files."""
    for name in ("cricket.log", "cricket.log.1"):
        try:
            (app_dir() / name).unlink()
        except OSError:
            pass


APP_DEFAULTS = {"max_traffic": None, "migrated_ason": False, "migrated_share": False, "migrated_tb_lane": False, "migrated_cookie_day": False, "observe": True, "update_check": True, "auto_update": True, "autostart": True, "open_browser": True, "port": 8765, "intensity": "normal",
                "own_screen": None,             # your screen, as the dashboard saw it in your Firefox (screeninfo.py)
                "auto_refresh_sources": False,   # off: use the snapshot shipped with the app (no lookups)
                "ml_auto": False, "ml_history": [],
                "clear_logs_on_restart": True,   # on start, clear App log and Requests entries older than…
                "log_keep_days": 7,              # …this many days (0 = clear everything)
                "keep_traffic_history": False,    # off: requests are not saved to disk (trafficlog.py)
                "traffic_keep_days": 30,
                "history_keep_days": 7,          # the dashboard graphs' counts are kept this many days (0 = memory only, nothing on disk)
                "migrated_defaults_v3": False, "migrated_defaults_v4": False, "migrated_defaults_v5": False, "migrated_defaults_v6": False, "migrated_defaults_v7": False, "migrated_defaults_v9": False, "migrated_defaults_v10": False,
                "migrated_anon_off": False, "migrated_tor_dns_off": False, "migrated_dns_secure": False, "migrated_dns_slow": False,
                "alarm": True,                    # on: the page flashes red and whines while the noise is down when it should run
                "tor_exit_check": False,          # off: checking the Tor exit means one clearnet request through a Tor exit
                                                # (to check.torproject.org). The noise itself only ever visits .onion sites
                                                # through Tor, never the open web, so this is opt-in only — see tor_selftest().
                "keep_settings_on_update": False,  # off: an update (a new version, or a git pull) resets settings to the defaults
                "settings_version": ""}          # the build that last saved these settings (an update asks keep or reset)


@__import__("functools").lru_cache(maxsize=1)
def build_id() -> str:
    """This copy's version, plus the commit for a git checkout ("2.20.0+1a2b3c4"), so a git pull counts as an update.
    A packaged copy has no .git, so its build id used to be just the version — and a release that shipped the same
    version number (or a copy that never saw the version change) never counted as an update at all, so the
    after-update question never fired. Now a packaged copy also carries a short hash of the release file
    ("2.27.0+rel-1a2b3c4"), so a new release changes the build id even when the version number does not."""
    try:
        from .updatecheck import local_commit
        c = local_commit()
    except Exception:
        c = None
    if c:
        return f"{__version__}+{c[:7]}"
    try:
        h = hashlib.sha256(Path(__file__).with_name("__init__.py").read_bytes()).hexdigest()[:7]
        return f"{__version__}+rel-{h}"
    except Exception:
        return __version__


# Turning on Tor DNS (ordinary website names answered by Tor exit relays) needs this typed, word for word.
TOR_DNS_ACK = "I understand my ordinary website lookups will go through Tor exit relays"


def tor_dns_ack_ok(text: str) -> bool:
    norm = lambda t: " ".join(str(t or "").lower().replace(".", " ").split())   # noqa: E731
    return norm(text) == norm(TOR_DNS_ACK)


def move_old_defaults(profile, *, recovering_interests: bool = False) -> list[str]:
    """Once: settings still on what an older version used as its default move to the current default.
    Settings files hold every value, so an old default looks like a choice; these were not."""
    moved = []
    ex, ident = profile.extras, profile.identity
    # Older web pages could save a blank persona before the list loaded. Rotation needs that blank.
    if ex.persona == "" and not ex.interests and not recovering_interests:
        from .interests import APP_DEFAULT_PERSONA
        ex.persona = APP_DEFAULT_PERSONA
        moved.append(f"persona: {APP_DEFAULT_PERSONA}")
    if abs(float(ex.persona_share) - 0.9) < 1e-9:
        ex.persona_share = 0.8
        moved.append("persona followed 80% (20% random)")
    clear = profile.transports.get("clearnet")
    if clear is not None and clear.browser_engine in ("auto", "mix"):
        clear.browser_engine = "mine"
        moved.append("browser engine: your own Firefox")
    if ident.ua_mode == "pin" and ident.ua_pin == "own":
        ident.ua_mode, ident.ua_own_share = "mix", 0.85
        moved.append("user agent: Mix, 85% your own")
    elif ident.ua_mode == "mix" and abs(float(ident.ua_own_share) - 0.7) < 1e-9:
        ident.ua_own_share = 0.85
        moved.append("user agent: 85% your own")
    tc = getattr(profile, "traffic", None)
    if tc is not None and abs(float(tc.mobile_share) - 0.55) < 1e-9:
        tc.mobile_share = 0.10
        moved.append("phones: 10%")
    eng = profile.engines
    dns = eng.get("dns")
    if dns is not None and dns.enabled:
        base = sum(eng[n].budget_per_day for n in ("search", "crawl") if n in eng and eng[n].enabled)
        if base and dns.budget_per_day < base:
            dns.budget_per_day = base
            moved.append("DNS lookups: Normal")
    return moved


def move_old_defaults_v10(profile) -> list[str]:
    """Twice as many web pages, and one lookup on its own for each page instead of three: nearly all of the ordinary
    traffic used to be lookups. Only amounts still on the old defaults move."""
    eng = profile.engines
    search, crawl, dns = (eng.get(n) for n in ("search", "crawl", "dns"))
    if not (search and crawl and search.enabled and crawl.enabled and (search.budget_per_day, crawl.budget_per_day) == (120, 40)):
        return []
    crawl.budget_per_day = 200
    if dns is not None and dns.enabled and dns.budget_per_day in (160, 480):
        dns.budget_per_day = 320
    return ["twice as many web pages, and fewer lookups on their own"]


def move_old_defaults_v6(profile) -> list[str]:
    """DNS noise defaults to Mix again: about 85% on your normal DNS (your router, ISP or VPN), the rest on the secure
    resolvers. "Secure resolvers only" had been the default. Settings still on that default move over once."""
    if profile.dns.mode != "secure":
        return []
    profile.dns.mode = "mix"
    if not 0 < float(profile.dns.system_share) < 1:
        profile.dns.system_share = 0.85
    return [f"DNS: mix, {round(float(profile.dns.system_share) * 100)}% on your normal DNS"]


def move_old_defaults_v8(profile) -> list[str]:
    """Retired: this once switched duck.ai chats off because the chat method did not work yet. The method works
    now (see move_old_defaults_v9), so the force-off no longer applies to anyone it has not reached yet."""
    return []


def move_old_defaults_v9(profile) -> list[str]:
    """duck.ai chats are on again: the chat method works now (it used to fail before the page even loaded, because
    the chat opened the page without saying so and the tab guard blocked it). Moves once; switch "Chat noise on
    duck.ai" off again in Settings and it stays off."""
    if not profile.extras.duck_chat:
        profile.extras.duck_chat = True
        return ["chat noise on duck.ai: on again (the chat method works now)"]
    return []


def move_old_defaults_v7(profile) -> list[str]:
    """The recommended secure resolvers changed (Nov 2026): only OpenNIC servers with no logs, DNSSEC and DNSCrypt, DoH and
    DoT, and the app can now use them encrypted. A saved copy of the old list, unchanged, moves to the new one once."""
    from .config import OLD_RECOMMENDED_IPS, RECOMMENDED_RESOLVERS
    if [r.get("ip") for r in profile.dns.resolvers] != OLD_RECOMMENDED_IPS:
        return []
    profile.dns.resolvers = [dict(r) for r in RECOMMENDED_RESOLVERS]
    return ["DNS: the new recommended secure resolvers (OpenNIC, no logs, encrypted)"]


def move_old_defaults_v5(profile) -> list[str]:
    """Tor on and the built-in obfs4 bridges are the defaults now (they were off): settings still on those old defaults move
    over once, and the log says so. Turn either off again in Settings and it stays off."""
    moved = []
    tor = profile.transports.get("tor")
    if tor is not None:
        if not tor.enabled:
            tor.enabled = True
            moved.append("Tor: on")
        if tor.bridge_mode == "off":
            tor.bridge_mode = "obfs4"
            moved.append("Tor bridges: built-in obfs4")
    return moved


def move_old_defaults_v4(profile) -> list[str]:
    """Once more: settings still on what version 2.20 or older used as its default move to the new default (a saved
    settings file holds every value, so an old default looks like a choice; these were not)."""
    moved = []
    rc = profile.relay
    if rc.enabled and not rc.acknowledged:           # never enable a disabled relay during the old practice-mode upgrade
        rc.acknowledged = True
        moved.append("relay: public non-exit relay (practice mode is gone)")
    tc = getattr(profile, "traffic", None)
    if tc is not None and abs(float(tc.onion) - 40.0) < 1e-9:
        tc.onion = 100.0
        moved.append("Tor onion visits: as much as the browser pages")
    if not profile.extras.duck_chat:
        profile.extras.duck_chat = True
        moved.append("chat noise on duck.ai: on")
    return moved



MIX_HOLD_S = 2 * 3600        # how long a nudged traffic mix is held exactly as set
TEST_VISIT_FIELDS = ("url", "lane", "engine", "status", "error", "latency_ms", "site", "detail")
TEST_VISIT_MAX_S = 180        # a test visit with no answer by then is reported as having none
BOOT_ID = f"{os.getpid():x}-{time.time_ns():x}"   # this run of the app: a page left open across an update or restart
                                                 # sees it change and starts its log and Requests afresh (numbers restart)
MAX_TRAFFIC_RATE = {"mode": "steady", "level": 10.0, "auto_correct": False}   # what Max traffic sets (see set_max_traffic)
FILE_MANAGERS = ("xdg-open", "gio", "nautilus", "thunar", "dolphin", "nemo", "caja", "pcmanfm", "pcmanfm-qt")


def open_folder(target: Path) -> str:
    """Open a folder in this computer's file manager and say which program did it. The old way (a bare xdg-open with its
    output thrown away) failed silently: in the packaged app every child inherits PyInstaller's LD_LIBRARY_PATH and the
    file manager cannot start, and with no xdg-open handler nothing happens either. Now the original environment is
    handed back, each opener's exit status is checked, and the next one is tried; if none works the error says so."""
    import os
    import shutil
    import subprocess
    import tempfile
    from .torbrowser import clean_env
    if sys.platform == "darwin":
        cands = [["open", str(target)]]
    else:
        cands = [[n, "open", str(target)] if n == "gio" else [n, str(target)] for n in FILE_MANAGERS if shutil.which(n)]
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            raise ConfigError(f"No desktop session to open a file manager in (the app runs without a display). "
                              f"The folder is {target}")
    env = clean_env()
    errors = []
    for cmd in cands:
        with tempfile.TemporaryFile() as err_f:          # an opener that keeps running never fills a pipe
            try:
                p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err_f, env=env, start_new_session=True)
            except OSError as exc:
                errors.append(f"{cmd[0]}: {exc}")
                continue
            try:
                rc = p.wait(timeout=4)                  # xdg-open and gio hand off and exit; a file manager keeps running
            except subprocess.TimeoutExpired:
                return cmd[0]                           # still running: it is the window
            if rc == 0:
                return cmd[0]
            err_f.seek(0)
            err = err_f.read().decode(errors="replace").strip().splitlines()
        errors.append(f"{cmd[0]} exited {rc}" + (f": {err[-1][:160]}" if err else ""))
    why = "; ".join(errors) if errors else "no file manager found (install xdg-utils or a file manager)"
    raise ConfigError(f"Could not open a file manager ({why}). The folder is {target}")



def failure_reason(rec: dict) -> str:
    """Why a visit failed, in plain words, from its record (the Requests row)."""
    st, err = rec.get("status"), (rec.get("error") or "").strip()
    if err:
        return err
    if isinstance(st, int):
        if st == 403:
            return "the site refused the visit (HTTP 403, often a block on automated visits)"
        if st == 404:
            return "the page was not found (HTTP 404)"
        if st == 429:
            return "the site said too many visits (HTTP 429); it is given a rest"
        if st >= 500:
            return f"the site had a problem of its own (HTTP {st})"
        return f"the site answered HTTP {st}"
    return "no answer from the site"

class Controller:
    def __init__(self, profile_path: str | None = None):
        wipe_old_log_files()                      # older versions wrote cricket.log to disk
        self.log = EventLog()                     # app log is memory-only (never written to disk)
        from .vpn import Health
        self.vpn = Health.dashboard()
        self.vpn_ready = self.vpn is None or self.vpn.ready()
        self._extension_queue: queue.Queue = queue.Queue()   # visits waiting for the browser plugin
        self._extension_reports: list[dict] = []             # what the plugin reported back (last 200)
        self._extension_reports_by_id: dict[str, dict] = {}  # the same reports, keyed by visit id, for waiters
        self._extension_report_cond = threading.Condition()
        self._extension_last_poll: float | None = None       # last time the plugin asked for its next visit
        self._extension_search_until: float = 0.0            # the extension makes the searches until then (monotonic)
        self._extension_hello: dict = {}                     # what the extension last said about itself
        self._save_lock = threading.RLock()       # autosave: concurrent saves are serialised
        self.profile_path = profile_path or str(config_path())
        self.first_run = not Path(self.profile_path).exists()
        # Which settings file this copy is reading: when an upgrade shows the setup wizard instead of the
        # keep-or-reset question, the answer is almost always here (a first run means no settings file was
        # found), so it belongs in the log where `journalctl -u legalprivacy` can show it.
        self.log.info("app", f"Settings: {self.profile_path}"
                      + (" (first run — no settings file yet)" if self.first_run else ""))
        self.app: dict[str, Any] = dict(APP_DEFAULTS)
        self.profile: Profile = Profile(name="default")
        self._pending_v9 = False                 # _load may defer the duck.ai chat move; see _apply_pending_v9
        self._load()
        if self.first_run:                        # a new install already has today's defaults: no old ones to move
            self.app |= {k: True for k in APP_DEFAULTS if k.startswith("migrated_")}
            self._pending_v9 = False
        prev = str(self.app.get("settings_version") or "")
        # After an update (a new version, or a git pull that changed the code) the app asks once: keep your settings, or
        # start from the new defaults (traffic history, My List, sign-ins and the relay's identity are kept either way).
        # With no answer the defaults win, unless "Keep my settings when legalPrivacy updates" is on. None = nothing to ask.
        now_build = build_id()
        self.upgrade_pending: dict | None = (None if self.first_run or prev == now_build
                                             else {"from": prev or "an earlier version", "to": now_build})
        if self.upgrade_pending and self.app.get("keep_settings_on_update"):
            self.upgrade_pending = None                   # you said to keep them: nothing to ask
            self.log.info("app", f"Updated to {now_build}; your settings were kept (Settings: keep my settings when "
                                 "legalPrivacy updates).")
            self.app["settings_version"] = now_build
            self._apply_pending_v9(keep=True, upgrade=True)
        elif self.upgrade_pending:
            self.log.info("app", f"Updated from {prev or 'an earlier version'} to {now_build}: asking whether to "
                                 "keep your settings or start from the new defaults.")
        elif self._pending_v9:
            self._apply_pending_v9(keep=True, upgrade=False)   # no update to ask about: the move runs at once
        elif prev:
            self.log.info("app", f"No update: your settings were saved by this copy ({now_build}), so nothing to ask.")
        if self.profile.extras.persona == ExtrasConfig().persona and self.app.get("migrated_ason") and not self.first_run:
            self._save()                          # remember that the one-time switch to the new default happened
        if getattr(self, "_moved_defaults", None):
            self._save()
            self.log.info("app", "Settings that were still on an older default now use the new one: "
                                 + "; ".join(self._moved_defaults) + ".")
        self._fresh_relay_nickname()
        from . import graphhistory as _history
        self.history = _history.History(app_dir() / "graph_history.json", int(self.app.get("history_keep_days", 7) or 0))
        _history.ACTIVE = self.history
        from . import trafficlog as _trafficlog
        self.traffic = _trafficlog.TrafficLog(
            app_dir() / "traffic_history.sqlite3", bool(self.app.get("keep_traffic_history")),
            self.app.get("traffic_keep_days", 30), on_error=lambda m: self.log.warn("app", m))
        _trafficlog.ACTIVE = self.traffic
        self.tor: TorManager | None = None
        self.feeds = FeedStore(self.log)
        from .observe import TrafficObserver
        self.observer = TrafficObserver(
            noise_on=lambda: self.running and not (self.runner and self.runner.paused),
            noise_requests=self._requests_in_minute,
            tor_pid=lambda: (self.tor.pid if self.tor else None),
            path=app_dir() / "observe.json")
        try:
            self.feeds.set_user_block(set(self.blocked()))
        except Exception:
            pass
        from .proxies import ProxyManager
        self.proxies = ProxyManager(app_dir() / "proxies.json")       # tested free proxies, for jobs the user starts
        from .har import HarStore
        self.har = HarStore(app_dir() / "har.json")      # derived counts from an imported browser recording
        self._hist_cache: tuple | None = None            # (read at, [(time, site)]) for the baseline fallback
        self._hist_thread: threading.Thread | None = None
        self.observer.baseline_fn = self._baseline
        self._feed_timer_started = False
        from .relayrun import RelayManager
        from .sidecar import Sidecar
        self.sidecar = Sidecar.configured(self.log)
        self.relay = self.sidecar.relay if self.sidecar else RelayManager(self.log)
        from .remoterun import RemoteManager
        self.remote = RemoteManager(self.log, pools=self._remote_pools)   # other computers you own, over SSH
        from .torbrowser import TorBrowserManager
        self.torbrowser = TorBrowserManager(self.log)   # Tor Browser for your own use: separate from the noise
        from .accounts import AccountsManager
        self.accounts = AccountsManager(          # optional signed-in accounts; clearnet only, never Tor
            self.log, config=lambda: self.profile.accounts,
            running=lambda: self.running and not (self.runner and self.runner.paused),
            proxy=lambda: self.profile.transports["clearnet"].proxy,
            tor_addrs=lambda: tuple(filter(None, (getattr(self.tor, "socks_addr", None),
                                                  self.profile.transports["tor"].socks))))
        from .av import AvManager
        self.av = AvManager(self.log)             # optional ClamAV manager; runs nothing until you press a button
        self.runner: Runner | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self.wanted_running = False      # set by Start; only quitting the app clears it (the watchdog keeps it true)
        self.resume_at = 0.0             # while a Stop or Pause you asked for lasts (3 seconds): when it ends
        from .autoinstall import Installer
        self.installer = Installer(self.log)          # installs a missing noise browser by itself (see autoinstall.py)
        from .keepalive import KeepAlive
        self._keepalive = KeepAlive(self)
        from .torfast import FastWatch
        self._tor_fast = FastWatch()                   # startup SOCKS failure: fast recovery (torfast.py)
        self._tor_fast_thread: threading.Thread | None = None
        self._keepalive_thread: threading.Thread | None = None
        from .spray import Spray
        self.spray = Spray(self.feeds, lambda: {"on": self.profile.extras.spray, "level": self.profile.extras.spray_level},
                           self._spray_active, self._spray_resolvers, log=self.log)
        threading.Thread(target=lambda: self.spray.loop(lambda: False), daemon=True, name="spray").start()
        from . import geoban
        threading.Thread(target=lambda: geoban.maintain(self.log), daemon=True, name="geoban").start()
        self.log.info("app", f"legalPrivacy {__version__} on {platform.system()} {platform.release()} "
                             f"(Python {platform.python_version()})")
        self.log.info("app", f"Config: {self.profile_path}")
        threading.Thread(target=self._ml_auto_loop, daemon=True, name="ml-auto").start()   # needs self.app, so last

    # ── config ──────────────────────────────────────────────────────────────
    def _load(self) -> None:
        p = Path(self.profile_path)
        if not p.exists():
            return
        try:
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            relay_warning = None
            # Older profiles accepted arbitrary unit names. Do not let one reset the whole
            # profile or start the public relay at a guessed speed.
            relay = (raw.get("profile", raw).get("contribute") or {}).get("relay")
            if isinstance(relay, dict) and "bandwidth_rate" in relay:
                from .relay import RelayConfigError, bandwidth_bytes
                try:
                    bandwidth_bytes(str(relay["bandwidth_rate"]))
                except RelayConfigError as exc:
                    relay.pop("bandwidth_rate")
                    relay["autostart"] = False
                    relay_warning = f"Invalid relay speed. Automatic relay startup is off. {exc}"
            interest_warnings: list[str] = []
            search_warnings: list[str] = []
            self.profile = apply_overrides(Profile(name="default"), raw, interest_warnings=interest_warnings,
                                           search_warnings=search_warnings, warn=lambda msg: self.log.warn("app", msg))
            if relay_warning or interest_warnings or search_warnings:
                # A migration can save immediately. Keep even the rejected entries available for repair.
                self._keep_unreadable_config(p)
                if relay_warning:
                    self.log.warn("relay", relay_warning)
                for warning in interest_warnings + search_warnings:
                    self.log.warn("app", warning)
            self.app |= {k: v for k, v in (raw.get("app") or {}).items() if k in APP_DEFAULTS}
            saved = ((raw.get("profile") or raw).get("extras") or {}).get("persona")
            if saved in ("Default mix", "Ason"):
                self.log.info("app", f"The old default persona is now called Renaissance Man; yours is {self.profile.extras.persona}. "
                                     "There is also a new one, Default: an ordinary person. Both are in Settings, Persona.")
            if self.profile.extras.persona == "Data scientist" and not self.app.get("migrated_ason"):
                self.profile.extras.persona = ExtrasConfig().persona  # the new default persona replaces the old default once
                self.app["migrated_ason"] = True
            if not self.app.get("migrated_share"):
                tor = self.profile.transports.get("tor")
                if tor is not None:
                    tor.share_browser = True               # sharing the app's Tor with Tor Browser is now on by default
                self.app["migrated_share"] = True
            if not self.app.get("migrated_defaults_v3"):
                self._moved_defaults = move_old_defaults(self.profile, recovering_interests=bool(interest_warnings))
                self.app["migrated_defaults_v3"] = True
            if not self.app.get("migrated_defaults_v4"):
                self._moved_defaults = list(getattr(self, "_moved_defaults", None) or []) + move_old_defaults_v4(self.profile)
                self.app["migrated_defaults_v4"] = True
            if not self.app.get("migrated_defaults_v5"):
                self._moved_defaults = list(getattr(self, "_moved_defaults", None) or []) + move_old_defaults_v5(self.profile)
                self.app["migrated_defaults_v5"] = True
            if not self.app.get("migrated_defaults_v6"):
                self._moved_defaults = list(getattr(self, "_moved_defaults", None) or []) + move_old_defaults_v6(self.profile)
                self.app["migrated_defaults_v6"] = True
            if not self.app.get("migrated_defaults_v7"):
                self._moved_defaults = list(getattr(self, "_moved_defaults", None) or []) + move_old_defaults_v7(self.profile)
                self.app["migrated_defaults_v7"] = True
            if not self.app.get("migrated_defaults_v8"):
                self._moved_defaults = list(getattr(self, "_moved_defaults", None) or []) + move_old_defaults_v8(self.profile)
                self.app["migrated_defaults_v8"] = True
            if not self.app.get("migrated_defaults_v10"):
                self._moved_defaults = list(getattr(self, "_moved_defaults", None) or []) + move_old_defaults_v10(self.profile)
                self.app["migrated_defaults_v10"] = True
            if not self.app.get("migrated_defaults_v9"):
                # Deferred, not run here: moving duck.ai chats back on is an upgrade-time change, and _load runs
                # before the after-update question is answered — running it here changed a setting with no
                # prompt, before the user had chosen keep or reset. It runs in _apply_pending_v9 once the
                # question is answered (or at once, if there is no question to ask — see __init__).
                self._pending_v9 = True
            if not self.app.get("migrated_anon_off"):
                tor = self.profile.transports.get("tor")
                if tor is not None and tor.anon_os == "auto":
                    tor.anon_os = "off"                    # the old default: using the Whonix gateway's Tor is now off by default
                self.app["migrated_anon_off"] = True
            if not self.app.get("migrated_tor_dns_off"):
                tor = self.profile.transports.get("tor")
                if tor is not None and tor.dns_port:
                    # It was pushed as a one-click "strongly recommended" fix on the Health tab, so people turned it on
                    # without meaning to. It sends ordinary lookups to Tor exit relays: off, once; turning it back on
                    # now needs the typed acknowledgement.
                    tor.dns_port, tor.dns_lan = 0, False
                    self.log.warn("tor", "Tor DNS (ordinary website names answered through Tor exit relays) was on and has "
                                         "been switched off. Turn it back on in the Tor tab if you really want it.")
                self.app["migrated_tor_dns_off"] = True
            if not self.app.get("migrated_cookie_day"):
                cl = self.profile.transports.get("clearnet")
                if cl is not None and cl.cookie_hours == 1.0:
                    cl.cookie_hours = 24.0                 # the old default: a returning visitor keeps its cookies for a day now
                self.app["migrated_cookie_day"] = True
            if not self.app.get("migrated_tb_lane"):
                tor = self.profile.transports.get("tor")
                if tor is not None:
                    tor.onion_browser = False              # it opens a Tor Browser window: only when you switch it on
                self.app["migrated_tb_lane"] = True
            if not self.app.get("migrated_dns_secure"):
                dns = self.profile.dns
                if dns is not None and dns.mode == "mix":
                    # The old default sent noise DNS through your normal resolver 85% of the time — the same
                    # resolver that sees your real browsing. Noise DNS now uses the secure resolvers only.
                    dns.mode = "secure"
                    self.log.warn("dns", "DNS noise used your normal resolver most of the time; it now uses the "
                                         "secure resolvers only, so the noise never asks your normal DNS anything. "
                                         "Put it back to Mix in Settings if you want the old mix.")
                self.app["migrated_dns_secure"] = True
            if not self.app.get("migrated_dns_slow"):
                dns = self.profile.dns
                if dns is not None and dns.slow_ms == 250:
                    dns.slow_ms = 700                      # 250 ms was too strict for volunteer servers far away
                self.app["migrated_dns_slow"] = True
        except Exception as exc:
            self.log.error("app", f"Could not read config ({exc}); using defaults.")
            self._keep_unreadable_config(p)

    def _keep_unreadable_config(self, path: Path) -> None:
        """Copy a settings file that could not be read, before the next save puts the defaults over it. The name
        comes from the contents, so starting again with the same file makes no second copy."""
        import hashlib
        try:
            data = path.read_bytes()
            copy_to = path.with_name(f"{path.stem}.unreadable-{hashlib.sha256(data).hexdigest()[:8]}{path.suffix}")
            if not copy_to.exists():
                write_private_bytes(copy_to, data)         # like the settings: it can hold bridges and passwords
        except OSError as exc:
            self.log.error("app", f"Could not keep a copy of that settings file ({exc}). Copy {path} yourself "
                                  "before you change any setting, or it will be replaced.")
            return
        self.log.warn("app", f"Your settings file was kept as {copy_to}. To get your settings back, quit the app, correct "
                             f"the mistake in that copy and save it as {path.name}.")

    def _planner(self, prof):
        import random as _r
        pl = RatePlanner(_r.Random(), prof.rate)
        pl.gain_fn = self.observer.hour_gain             # the correction toward your own rhythm (Proof tab)
        return pl

    def _fresh_relay_nickname(self) -> None:
        """The relay's public nickname starts as the app's name plus four random characters (so two relays never clash),
        and the old app's name is replaced once. Anything the user chose themselves is left alone."""
        import secrets
        r = self.profile.relay
        if r.nickname.lower() in ("noisycricket", "legalprivacy", ""):
            r.nickname = "legalPrivacy" + secrets.token_hex(2)
            if not self.first_run:
                self._save()

    def _save(self) -> None:
        # Settings save themselves, so two saves can arrive together: serialise them, and give
        # each its own temporary file so one can never move the other's away.
        with self._save_lock:
            if not getattr(self, "upgrade_pending", None):
                self.app["settings_version"] = build_id()      # while an update's question is open, it stays unanswered
            data = profile_to_dict(self.profile)
            data["app"] = self.app
            path = Path(self.profile_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            write_private(path, yaml.safe_dump(data, sort_keys=False))     # holds bridges and passwords
            self.first_run = False

    # Kept when the settings go back to the defaults after an update: things you entered or that identify you,
    # not options. (Traffic history, sign-in sessions and the relay's keys are separate files and are never touched.)
    def _carry_user_data(self, old: Profile, new: Profile) -> None:
        new.mylist.sites, new.mylist.weights = list(old.mylist.sites), dict(old.mylist.weights)
        new.extras.custom_interests = copy.deepcopy(old.extras.custom_interests)
        new.members = copy.deepcopy(old.members)
        if new.members:
            new.name = old.name
        new.extras.custom_search_engines = dict(old.extras.custom_search_engines)
        new.extras.interest_salt = old.extras.interest_salt        # keeps your interest themes yours
        new.extras.persona, new.extras.persona_share = old.extras.persona, old.extras.persona_share   # who the noise is: it must
        # not turn into somebody else overnight because the app was updated
        new.relay.nickname = old.relay.nickname                     # the relay keeps its public name
        # An unattended update can reset settings just before startup. Never undo a relay opt-out.
        new.relay.enabled = old.relay.enabled
        new.relay.autostart = old.relay.autostart
        new.relay.acknowledged = old.relay.acknowledged
        new.transports["tor"].bridges = list(old.transports["tor"].bridges)   # private bridge lines are hard to get again

    def _apply_pending_v9(self, keep: bool, upgrade: bool) -> None:
        """Run the deferred duck.ai chat move (see _load): once, after the after-update question is answered.
        keep: the settings were kept, so a saved duck.ai off moves back to on. Not keep: the fresh defaults
        already have duck.ai chats on, so there is nothing to move. Either way the flag is set, so it never
        runs again. upgrade: whether an update was behind the answer — the log says so, so the change is never
        a silent migration."""
        if not getattr(self, "_pending_v9", False):
            return
        self._pending_v9 = False
        self.app["migrated_defaults_v9"] = True
        if not keep:
            self._save()
            return
        moved = move_old_defaults_v9(self.profile)
        if moved:
            self.log.info("app", ("UPGRADE CHANGE: " if upgrade else "Settings change: ") + "; ".join(moved) +
                          " — the chat method works now, so saved settings move back to on once; switch it off "
                          "in Settings and it stays off.")
        self._save()

    def resolve_upgrade(self, keep: bool, reason: str = "") -> dict:
        """Answer the after-update question. keep: carry on with your settings. Otherwise: save them as a backup file and
        start from this version's defaults, keeping only your own data (see _carry_user_data)."""
        with self._save_lock:                           # the window's answer and the no-answer timer can meet
            if not self.upgrade_pending:
                return {"ok": True, "pending": False}
            return self._resolve_upgrade(keep, reason)

    def _resolve_upgrade(self, keep: bool, reason: str) -> dict:
        backup = None
        if not keep:
            src = Path(self.profile_path)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            backup = src.with_name(f"config.before-{__version__}-{stamp}.yaml")
            try:
                write_private(backup, src.read_text(encoding="utf-8"))
            except OSError as exc:
                return {"ok": False, "message": f"Could not back up your settings first, so nothing was changed: {exc}"}
            old = self.profile
            fresh = Profile(name="default")
            self._carry_user_data(old, fresh)
            # Choices about saved history are about your data, not options: they survive the reset.
            saved = {k: self.app[k] for k in ("keep_traffic_history", "traffic_keep_days", "history_keep_days")}
            history = self.app.get("ml_history", [])
            self.app = dict(APP_DEFAULTS) | {k: True for k in APP_DEFAULTS if k.startswith("migrated_")}
            self.app["ml_history"] = history                            # history stays until you clear it
            self.app |= saved
            self.profile = fresh
            self._fresh_relay_nickname()
        self.upgrade_pending = None
        self._save()
        if keep:
            self.log.info("app", f"Updated to {__version__}; your settings were kept{reason}.")
        else:
            self.log.info("app", f"Updated to {__version__}; settings are back to their defaults{reason}. Your previous "
                                 f"settings are saved in {backup}. Traffic history, My List, sign-ins and the relay's "
                                 "identity were kept.")
            if self.running:
                self.reapply()
        self._after_upgrade_answer()
        self._apply_pending_v9(keep=keep, upgrade=True)
        return {"ok": True, "pending": False, "kept": keep, "backup": str(backup) if backup else None}

    def _after_upgrade_answer(self) -> None:
        """What start_services held back while the after-update question was open."""
        cb, self._deferred_start = getattr(self, "_deferred_start", None), None
        if cb:
            cb()

    def wizard(self, answers: dict[str, Any]) -> dict:
        """Apply the 2–3 first-run answers and save.

        intensity: light|normal|heavy       tor: off|onion
        autostart: bool
        """
        raw: dict[str, Any] = {"rate": {"mode": answers.get("rate_mode", "random"),
                                        "level": float(answers.get("level", 5))},
                               "transports": {"tor": {"enabled": answers.get("tor", "off") != "off",
                                                      "onion": True}}}
        self.apply_config(raw, save=False)
        self.app["autostart"] = True              # kept for older files: the noise now always runs while the app is open
        self._save()
        self.wanted_running = True                # from now on Start is always pressed; the watchdog starts it
        self.log.info("app", f"Setup saved: {self.profile.rate.mode} noise at level {self.profile.rate.level:g}, "
                             f"tor={answers.get('tor', 'off')}.")
        return self.state()

    def apply_config(self, raw: dict[str, Any], save: bool = True) -> dict:
        """Validate+apply a partial profile dict. Takes effect on next (re)start."""
        with self._save_lock:
            return self._apply_config(raw, save)

    def _apply_config(self, raw: dict[str, Any], save: bool = True) -> dict:
        new = copy.deepcopy(self.profile)
        tor_raw = (raw.get("transports") or {}).get("tor") or {}
        if "onion_seeds" in tor_raw:
            seeds = tor_raw["onion_seeds"]
            if isinstance(seeds, str):
                seeds = seeds.splitlines()
            good, bad = clean_seed_list(list(seeds))
            if bad:
                raise ConfigError("invalid onion address(es): " + ", ".join(bad[:3]))
            tor_raw["onion_seeds"] = good
        if "exclude_nodes" in tor_raw and isinstance(tor_raw["exclude_nodes"], str):
            tor_raw["exclude_nodes"] = [x.strip() for x in re.split(r"[\s,]+", tor_raw["exclude_nodes"]) if x.strip()]
        if "bridges" in tor_raw and isinstance(tor_raw["bridges"], str):
            tor_raw["bridges"] = [ln.strip() for ln in tor_raw["bridges"].splitlines() if ln.strip()]
        ack = tor_raw.pop("dns_ack", "") or getattr(self, "pending_dns_ack", "")
        self.pending_dns_ack = ""                       # the desktop app's typed acknowledgement counts once
        try:
            want_dns = int(tor_raw.get("dns_port") or 0) if "dns_port" in tor_raw else None
        except (TypeError, ValueError):
            want_dns = None                                 # apply_overrides reports the bad number
        if want_dns and not self.profile.transports["tor"].dns_port and not tor_dns_ack_ok(ack):
            raise ConfigError("Tor DNS stays off. It sends ordinary website-name lookups through Tor exit relays. "
                              f'To turn it on anyway, type exactly: "{TOR_DNS_ACK}"')
        apply_overrides(new, raw, warn=lambda msg: self.log.warn("app", msg))
        if self.sidecar:
            cfg = new.transports["tor"]
            if (("manage" in tor_raw and not cfg.manage) or ("anon_os" in tor_raw and cfg.anon_os != "off")
                    or ("dns_port" in tor_raw and cfg.dns_port)):
                raise ConfigError("The VPN service manages Tor. Leave the external gateway and Tor DNS off.")
        was_on = self.profile.transports["tor"].onion_browser
        self.profile = new
        if save:
            self._save()
        if new.transports["tor"].onion_browser and not was_on:
            self._install_for_onion_visits()
        self.log.info("app", "Settings saved." + (" Restart noise to apply." if self.running else ""))
        return self.state()

    # ── defaults: recommended, and the user's own ───────────────────────────
    # Personal data that "back to recommended" must not wipe: your own browser, your list, your sign-ins,
    # your relay and Tor set-up.
    _KEEP_ON_RESET = ("mylist", "accounts", "relay")

    def _my_defaults_path(self) -> Path:
        return app_dir() / "my_defaults.json"

    def defaults_info(self) -> dict:
        return {"has_mine": self._my_defaults_path().exists()}

    def reset_to_recommended(self) -> dict:
        """Put every setting back to the recommended value. Keeps your list, sign-ins, relay and Tor set-up."""
        fresh = profile_to_dict(Profile(name="default"))
        cur = profile_to_dict(self.profile)
        for k in self._KEEP_ON_RESET:
            if k in cur["profile"]:
                fresh["profile"][k] = cur["profile"][k]
        if self.profile.members:
            fresh["profile"]["name"] = self.profile.name
        for key in ("custom_interests", "custom_search_engines"):
            fresh["profile"]["extras"][key] = cur["profile"]["extras"][key]
        fresh["profile"].get("identity", {})["own_ua"] = self.profile.identity.own_ua
        tor_now = (cur["profile"].get("transports") or {}).get("tor")
        if tor_now:
            fresh["profile"]["transports"]["tor"] = dict(tor_now) | {"dns_port": 0, "dns_lan": False}   # Tor DNS: off
        self.log.info("app", "Settings put back to the recommended defaults.")
        return self.apply_config(fresh["profile"])

    def save_my_defaults(self) -> dict:
        """Remember the current settings as 'my defaults'."""
        data = profile_to_dict(self.profile)["profile"]
        write_private(self._my_defaults_path(), json.dumps(data))
        self.log.info("app", "Current settings saved as your defaults.")
        return self.defaults_info()

    def apply_my_defaults(self) -> dict:
        p = self._my_defaults_path()
        if not p.exists():
            raise ConfigError("You haven't saved your own defaults yet.")
        self.log.info("app", "Settings put back to your saved defaults.")
        return self.apply_config(json.loads(p.read_text(encoding="utf-8")))

    def update_app(self, raw: dict[str, Any]) -> None:
        for k in ("autostart", "open_browser", "auto_refresh_sources", "ml_auto", "observe", "clear_logs_on_restart", "update_check", "auto_update",
                  "keep_settings_on_update", "alarm", "tor_exit_check"):
            if k in raw:
                self.app[k] = bool(raw[k])
        if "log_keep_days" in raw:
            self.app["log_keep_days"] = max(0, min(365, int(float(raw["log_keep_days"] or 0))))
        if "history_keep_days" in raw:
            self.app["history_keep_days"] = max(0, min(30, int(float(raw["history_keep_days"] or 0))))
            self.history.set_keep_days(self.app["history_keep_days"])
        if "observe" in raw:
            (self.observer.start if self.app["observe"] else self.observer.stop)()
        self._save()
        self._start_feed_timer()

    # ── Tor ─────────────────────────────────────────────────────────────────
    def _tor_cfg(self):
        return self.profile.transports["tor"]

    def anon_os(self) -> dict | None:
        """Whonix / Qubes-Whonix, when detected and not switched off (Tor tab); None otherwise."""
        if self.sidecar or self._tor_cfg().anon_os == "off":
            return None
        from . import anonos
        return anonos.current()

    def _tor_endpoint(self, cfg) -> tuple[str, str, str | None]:
        """(mode, socks, control): the gateway's Tor on Whonix, else what the settings say."""
        if self.sidecar:
            return "sidecar", cfg.socks, None
        aos = self.anon_os()
        if aos:
            return "external", aos["socks"], aos["control"]
        return ("managed" if cfg.manage else "external"), cfg.socks, cfg.control

    def tor_manager(self) -> TorManager:
        cfg = self._tor_cfg()
        mode, socks, control = self._tor_endpoint(cfg)
        if self.tor is None or self.tor.mode != mode or self.tor.ext_socks != socks \
                or self.tor.bridges != [b.strip() for b in cfg.bridges if b.strip()] \
                or self.tor.configured_bridge_mode != cfg.bridge_mode or self.tor.bridge_auto != cfg.bridge_auto \
                or (self.tor.dns_port_cfg, self.tor.dns_lan, self.tor.dns_lan_addr) != (
                    cfg.dns_port, cfg.dns_lan, cfg.dns_lan_addr) \
                or self.tor.share_browser != bool(cfg.share_browser) \
                or self.tor.exclude_nodes != [e.strip() for e in cfg.exclude_nodes if e.strip()]:
            if self.tor and self.tor.state not in ("stopped",):
                self.tor.stop()
            aos = self.anon_os()
            if aos:
                self.log.info("tor", f"{aos['name']} detected: using its gateway's Tor at {socks} instead of starting a second "
                                     "Tor (that would be Tor over Tor). Switch this off on the Tor tab if you want otherwise.")
                if [e for e in cfg.exclude_nodes if e.strip()] or cfg.bridge_mode != "off":
                    self.log.warn("tor", "Your relays to avoid and bridges are not applied here: the Whonix-Gateway's Tor "
                                         "chooses the relays. To keep avoiding them, add them on the gateway in "
                                         "/usr/local/etc/torrc.d/50_user.conf, for example: ExcludeNodes "
                                         + ",".join(e.strip() for e in cfg.exclude_nodes if e.strip())
                                         + " / StrictNodes 1 (and GeoIPExcludeUnknown 0 if it uses Snowflake or meek "
                                           "bridges), then restart Tor on the gateway.")
            options = dict(mode=mode, socks=socks, control=control, bridges=cfg.bridges, auto_install=cfg.auto_install,
                           bridge_mode=cfg.bridge_mode, bridge_auto=cfg.bridge_auto, exclude_nodes=cfg.exclude_nodes,
                           dns_port=cfg.dns_port, dns_lan=cfg.dns_lan, dns_lan_addr=cfg.dns_lan_addr,
                           share_browser=cfg.share_browser)
            if self.sidecar:
                from .sidecar import SidecarTor
                self.tor = SidecarTor(self.sidecar, self.log, **options)
            else:
                self.tor = TorManager(self.log, control_password=cfg.control_password, **options)
            self.tor.anon_os = aos
            self.tor.on_bridges_dead = self._bridges_dead
        self.tor.geoban = bool(self.profile.extras.geoban)
        return self.tor

    # ── DNS resolver table: health + verification ──────────────────────────
    def _requests_in_minute(self, t: int) -> int:
        r = self.runner
        if not r:
            return 0
        return sum(1 for h in list(r.hit_log) if t <= h["ts"] < t + 60)

    # ── imported browser recording (HAR): counts and site names only ───────
    def har_state(self) -> dict:
        from .har import summary
        return summary(self.har.load())

    def har_import(self, body: dict) -> dict:
        from .har import HarError, parse_har
        src = body if isinstance(body.get("log"), dict) else body.get("text")
        if src is None:
            raise ConfigError("Choose a HAR file to import.")
        try:
            data = parse_har(src, denylist=self.feeds.denylist())
        except HarError as exc:
            raise ConfigError(str(exc)) from None
        finally:
            src = body = None                              # the file's contents are not kept
        self.har.save(data)
        self.log.info("har", f"Imported a browser recording: {data['entries']} requests "
                             f"({data['skipped']} skipped). Only times and site names were kept.")
        return self.har_state()

    def har_forget(self, what: str = "all") -> dict:
        self.har.forget("hosts" if what == "hosts" else "all")
        self.log.info("har", "Removed the imported browser recording's " + ("site list." if what == "hosts" else "data."))
        return self.har_state()

    def _history_events(self) -> list | None:
        """Browser history as a last-resort baseline: read in the background (it can take seconds), kept in
        memory for 10 minutes, never saved. None until the first read finishes."""
        c, now = self._hist_cache, time.time()
        if (c is None or now - c[0] > 600) and not (self._hist_thread and self._hist_thread.is_alive()):
            def go():
                try:
                    from .history import visit_events
                    ev = sorted(visit_events(time.time() - 14 * 86400, time.time())["events"])
                except Exception:
                    ev = []
                self._hist_cache = (time.time(), ev)
            self._hist_thread = threading.Thread(target=go, daemon=True, name="history-baseline")
            self._hist_thread.start()
        return c[1] if c else None

    def _baseline(self) -> dict:
        """Your baseline: imported HAR, else noise-off minutes, else browser history; see baseline.py."""
        from .baseline import select
        har, obs = self.har.load(), self.observer.rows()
        sel = select(har, obs, None)
        if sel["source"] == "none":                          # only touch browser history when nothing else will do
            ev = self._history_events()
            sel = select(har, obs, ev, history_pending=ev is None)
        return sel

    def baseline_status(self) -> dict:
        from .baseline import public
        return public(self._baseline())

    def activity_state(self) -> dict:
        """Data for the Proof tab's activity graphs: intended pattern, this session, baseline vs noise."""
        from .activity import baseline_vs_noise, intended, session
        ex = self.profile.extras
        plan = intended(self.profile.rate, self._search_share(), ex.active_hours, ex.active_from, ex.active_to, ex.persona)
        return {"intended": plan, "session": session(self.observer.timeline(6), plan, self.running),
                "baseline": baseline_vs_noise(self._baseline(), self.observer.rows()), "har": self.har_state(),
                "now": time.time()}

    def observe_state(self) -> dict:
        st = self.observer.state()
        st["enabled"] = bool(self.app.get("observe", True))
        st["running"] = self.running
        return st

    def _fresh_dns_plan(self) -> DnsPlan:
        """One shared plan (keeps health results); re-checks resolvers when they'll be used."""
        plan = getattr(self, "dns_plan", None)
        if plan is None:
            plan = self.dns_plan = DnsPlan(random.Random(), self.profile.dns, self.feeds.items("opennic"))
        plan.cfg = self.profile.dns
        if self.profile.dns.mode != "system":
            plan.check_async()
            with self._lock:
                first = not getattr(self, "_dns_timer", False)
                self._dns_timer = True
            if first:
                def loop():
                    while True:
                        time.sleep(about(600))
                        if self.running and self.profile.dns.mode != "system":
                            plan.check_async()
                threading.Thread(target=loop, daemon=True, name="dns-recheck").start()
        return plan

    def check_dns(self) -> None:
        plan = getattr(self, "dns_plan", None) or self._fresh_dns_plan()
        plan.cfg = self.profile.dns
        plan.check_async()

    def dns_report(self) -> dict:
        plan = getattr(self, "dns_plan", None)
        if plan is None:
            plan = self.dns_plan = DnsPlan(random.Random(), self.profile.dns, self.feeds.items("opennic"))
        plan.cfg = self.profile.dns
        return plan.report()

    def get_bridges(self, country: str = "", keep: list[str] | None = None, why: str = "") -> dict:
        """Ask the Tor Project's bridge service for bridges that work in a country, TEST each one, and save the ones that
        answer, with where and when they came from (see bridgehealth.py: a bridge the service still hands out can be
        dead, as a webtunnel bridge whose certificate had expired was). keep: lines to keep after the new ones."""
        if self.sidecar:
            raise ConfigError("Automatic bridge tests would run outside the VPN service. Paste trusted bridge lines instead.")
        from .bridgehealth import check_bridges, describe
        from .tormanager import bridge_refusal, fetch_bridges_for_country
        got = fetch_bridges_for_country(country)
        cc = (got.get("country") or "").upper() or "unknown"
        where = f"your country as the bridge service sees it ({cc})" if not country else cc
        tm = self.tor_manager()
        _excl, countries, nets, fps = tm.avoid_list()
        geo = tm._bundle_data() / "geoip"
        offered, dropped = [], 0
        for s in got["sets"]:
            for ln in s["lines"]:
                if valid_bridge_line(ln) and not bridge_refusal(ln, countries, nets, fps, geo):
                    offered.append((ln, s["type"]))
                else:
                    dropped += 1
        tested = check_bridges([ln for ln, _t in offered])
        kind = dict(offered)
        lines = [ln for ln, ok, _w in tested if ok is not False]
        dead = [(ln, w) for ln, ok, w in tested if ok is False]
        types = {kind[ln] for ln in lines}
        for ln, w in dead:
            self.log.warn("tor", f"bridges.torproject.org offered a bridge that does not work ({describe(ln)}: {w}); "
                                 "not saved.")
        skipped = f" {dropped} more were left out because your avoid list rules them out." if dropped else ""
        failed = f" {len(dead)} did not work when tested and were not saved." if dead else ""
        if not lines:
            return {"ok": False, "country": cc,
                    "message": f"bridges.torproject.org had no working bridges for {where}.{skipped}{failed} The "
                               "automatic fallback (direct, then the built-in obfs4, Snowflake and meek) still runs; you "
                               "can also request private bridges by email (bridges@torproject.org)."}
        saved = lines + [k for k in (keep or []) if k not in lines]
        source = "bridges.torproject.org" + ("" if got["source"] == "country" else " defaults")
        self.apply_config({"transports": {"tor": {"bridges": saved, "bridge_mode": "custom"}}})
        self.tor_manager().health.set_source(source, cc.lower() if cc != "UNKNOWN" else "", lines)
        note = ("" if got["source"] == "country" else
                f" The service sees no blocking in {cc}, so these are its general default bridges.")
        untested = sum(1 for _ln, ok, _w in tested if ok is None)
        checked = (f" {len(lines) - untested} answered a test" + (f", {untested} (Snowflake/meek) are tested by Tor itself"
                                                                    if untested else "") + ".")
        self.log.info("tor", f"Got {len(lines)} bridge(s) for {where} from bridges.torproject.org "
                             f"({', '.join(sorted(types))}){' because ' + why if why else ''}; saved as your bridges."
                             f"{checked}{note}{skipped}{failed}")
        return {"ok": True, "count": len(lines), "types": sorted(types), "country": cc, "source": got["source"],
                "failed": len(dead),
                "message": f"Saved {len(lines)} working bridge(s) for {where}: {', '.join(sorted(types))}.{note}"
                           f"{skipped}{failed}"}

    BRIDGE_CHECK_EVERY = 3600

    def refresh_bridges_if_stale(self, why: str | None = None, now: float | None = None) -> dict | None:
        """Fetch fresh bridges when the saved ones are dead, or came from the bridge service over a week ago. Only with
        "try other ways by itself" on and only for a Tor this app runs; never more than once an hour. Bridges you typed
        in yourself are kept (after the fresh ones): only bridges the service handed out are replaced."""
        now = time.time() if now is None else now
        t = self.tor
        if t is None or getattr(t, "mode", "") != "managed" or not getattr(t, "bridge_auto", False) or not t.bridges:
            return None
        if now - getattr(self, "_bridges_checked_at", 0.0) < self.BRIDGE_CHECK_EVERY:
            return None
        reason = why or t.health.stale(t.bridges)
        if not reason or (why is None and t.ready and t.health.alive(t.bridges) and t.bridge_mode == "custom"):
            return None              # old but still carrying Tor: replaced at a later start, never by tearing down a working Tor
        self._bridges_checked_at = now
        keep = [] if t.health.from_service(t.bridges) else list(t.bridges)
        try:
            res = self.get_bridges(t.health.meta.get("country", ""), keep=keep, why=reason)
        except Exception as exc:
            self.log.warn("tor", f"Your bridges need replacing ({reason}), but bridges.torproject.org could not be "
                                 f"reached: {exc}. The app falls back to the built-in bridges meanwhile and tries "
                                 "again in an hour.")
            return {"ok": False, "error": str(exc)}
        if not res.get("ok"):
            self.log.warn("tor", res.get("message", "No fresh bridges."))
        return res

    def _bridges_dead(self, why: str) -> None:
        threading.Thread(target=self.refresh_bridges_if_stale, args=(why,), daemon=True, name="tor-bridges").start()

    def _tor_exit_check(self, tm) -> dict:
        """One clearnet request through a Tor exit, to check.torproject.org, and nothing else. An exit relay sees
        that request (its destination, not its content — it is HTTPS), so this is never done by default and never
        as part of the noise: the noise only ever visits .onion sites through Tor, never the open web. Callers are
        the explicit "Show Tor exit IP" button and, when opted in, Test Tor / the leak checks."""
        import requests
        from .transports import explain_tor_error, tor_request_kwargs
        try:
            t0 = time.time()
            j = requests.get("https://check.torproject.org/api/ip", timeout=60, **tor_request_kwargs(tm.socks_addr)).json()
            return {"ok": bool(j.get("IsTor")), "ip": j.get("IP"), "ms": round((time.time() - t0) * 1000)}
        except Exception as exc:
            return {"ok": False, "error": explain_tor_error(str(exc), tm.socks_addr)}

    def _tor_usable(self, why: str) -> None:
        ka = getattr(self, "_keepalive", None)
        if ka is not None:
            try:
                ka.tor_usable(why)
            except Exception as exc:
                self.log.warn("tor", f"Could not clear the Tor alarm: {exc}")

    def tor_exit_check(self) -> dict:
        """User-initiated, one-off: show the Tor exit IP. One request to check.torproject.org through Tor, at the
        user's explicit request — this is the only way the exit address is ever shown, and it does not turn the
        check on for anything else. Returns the exit result; also records it on the last self-test, if any."""
        tm = self.tor_manager()
        if not tm.ready:
            res = {"ok": False, "error": "Tor isn't ready yet — start it and wait for 100%."}
        else:
            res = self._tor_exit_check(tm)
        res = {**res, "ts": time.time()}
        if res.get("ok"):
            self._tor_usable("the Tor exit check")
        self.tor_exit = res
        cur = getattr(self, "tor_test", None) or {}
        if not cur.get("running"):
            self.tor_test = {**cur, "exit": res, "ts": time.time()}
        self.log.add("info" if res.get("ok") else "warn", "tor",
                     "Tor exit IP (one request to check.torproject.org through Tor, at your request): "
                     + (res.get("ip") or res.get("error") or "not via Tor"))
        return res

    def tor_selftest(self, check_exit: bool | None = None, site: str | None = None) -> None:
        """User-initiated check: does an onion site load through Tor? Onion-only by default — proving Tor works
        for this app needs no clearnet request at all, because the noise never uses a Tor exit. The exit check
        (one clearnet request to check.torproject.org through an exit) runs only when opted in
        (Settings → Tor exit check) or when `check_exit` is passed True. An onion page that loads proves Tor is usable,
        so it ends a Tor alarm (the keep-alive watchdog counts it like its own automatic check). When it works while the
        noise's own onion visits keep failing, the Tor lane is given a fresh start, since then the lane is what is stuck."""
        tm = self.tor_manager()
        self.tor_test = {"running": True, "ts": time.time()}
        want_exit = self.app.get("tor_exit_check", False) if check_exit is None else bool(check_exit)

        def go():
            from .transports import explain_tor_error
            res = {"running": False, "ts": time.time(), "exit_checked": bool(want_exit)}
            if not tm.ready:
                res["summary"] = "Tor isn't ready yet — start it and wait for 100%."
                self.tor_test = res
                return
            if want_exit:
                res["exit"] = self._tor_exit_check(tm)
            # The page: one you picked from the built-in onion sites, or (the default) a random one each time, so
            # pressing Test Tor never makes a pattern of its own (always the same page at each press).
            chosen = next(((n, u) for n, u in BUILTIN_ONION_SEEDS if site and u == site), None)
            name, url = chosen or self._probe_sites()[0]
            ok1, status, ms, err = self._probe_one(tm, url)
            res["onion"] = {"ok": ok1, "status": status, "ms": ms, "site": name}
            if err:
                res["onion"]["error"] = explain_tor_error(err, tm.socks_addr)
            self._list_check(url, ok1, status, ms, err, "Test Tor")
            if ok1:
                self._tor_usable("Test Tor")                 # Tor is usable: any Tor alarm ends now
            if ok1 and self.runner is not None and getattr(self.runner, "onion_streak", 0):
                self._reset_tor_lanes()      # Tor works but the noise's onion visits fail: the lane is what's stuck
            ok = res["onion"].get("ok") and (not want_exit or res.get("exit", {}).get("ok"))
            res["summary"] = ("Tor works: onion sites load through Tor."
                              if ok and not want_exit else
                              "Tor works: traffic leaves through the Tor network and onion sites load."
                              if ok else "Tor test found a problem — see details.")
            self.log.add("info" if ok else "warn", "tor", "Self-test: " + res["summary"])
            self.tor_test = res
        threading.Thread(target=go, daemon=True, name="tor-selftest").start()

    # ── Tools tab: network checks (user-initiated, clearnet only) ───────────
    def resolvers_check(self) -> dict:
        from . import nettools
        dns = self.profile.dns
        secure = [r["ip"] for r in DnsPlan(random.Random(), dns, self.feeds.items("opennic")).configured()]
        return nettools.dns_leak_check(secure)

    def speed_start(self) -> dict:
        from . import nettools
        st = getattr(self, "_speed", None)
        if st and st.get("state") == "running":
            return st
        self._speed = {"state": "running", "progress": "Starting…", "result": None}
        proxy = self.profile.transports["clearnet"].proxy

        def work():
            res = nettools.speed_test(proxy, progress=lambda s: self._speed.update(progress=s))
            self._speed.update(state="done", progress="", result=res)
            self.log.info("tools", f"Speed test: down {res['down_mbps']} Mbit/s, up {res['up_mbps']} Mbit/s"
                          + (f" ({'; '.join(res['errors'])})" if res["errors"] else ""))
        threading.Thread(target=work, daemon=True).start()
        return self._speed

    def _oracle_guard(self):
        """The DNS-oracle guard: hosts you really visited, which noise must never look up or visit.
        Real hosts come from your saved real browsing (a HAR file) and your browser history (which
        loads in the background, so the guard re-reads it as it arrives). Seeded hosts stay allowed:
        My List, and the public top-site lists — the noise could have learned those anywhere."""
        guard = self.__dict__.get("_guard")
        if guard is None:
            from .oracle_guard import RealVisitGuard, hosts_from_urls
            real: set[str] = set()
            har = self.har.load() if getattr(self, "har", None) is not None else None
            if har:
                real |= {str(h) for h, _ in har.get("top_hosts", [])}
            def _history_hosts():
                ev = self._history_events() or []
                return hosts_from_urls([u for _, u in ev])
            seeded: set[str] = set()
            ml = self.profile.mylist
            if ml.enabled:
                seeded |= hosts_from_urls(ml.sites)
            try:
                seeded |= set(self.feeds.items("tranco")) | set(self.feeds.items("crux"))
            except Exception:
                pass
            guard = self.__dict__["_guard"] = RealVisitGuard(real, seeded, real_hosts_fn=_history_hosts)
        return guard

    # ── My List ──────────────────────────────────────────────────────────────
    def _domain_pool(self, _r, profile=None):
        profile = profile or self.profile
        ml = profile.mylist
        pool = DomainPool(_r.Random(), self.feeds, my_sites=ml.sites if ml.enabled else None,
                          random_share=ml.random_share, my_weights=ml.weights)
        pool.interests, pool.interest_share = self._interests(profile), self._interest_share(profile)
        pool.site_list = profile.extras.site_list
        pool.avoid_entertainment = profile.extras.persona == "Renaissance Man"
        return pool

    def household_action(self, body: dict) -> dict:
        with self._save_lock:
            try:
                if body.get("action") == "preview":
                    return members.editor(self.profile, body)
                old = self.profile
                self.profile = members.change(old, body)
                try:
                    self._save()
                except Exception:
                    self.profile = old
                    raise
            except ConfigError:
                self.log.warn("household", "Could not apply household settings. Check the member details.")
                raise
        if body.get("action") == "remove":
            self._clear_member_cookies(body["id"])
        self.log.info("household", "Household settings saved.")
        return {"running": self.running}

    def _clear_member_cookies(self, key: str) -> None:
        """Remove only this person's noise jars. A closing browser may write again; repeat after it stops."""
        if not re.fullmatch("[0-9a-f]{24}", key):
            return
        folder = app_dir() / "browser" / key
        if folder.is_symlink() or not folder.is_dir():
            return
        try:
            for engine in ("chromium", "firefox"):
                for device in ("desktop", "mobile"):
                    for ext in ("json", "born"):
                        (folder / f"cookies-{engine}-{device}.{ext}").unlink(missing_ok=True)
            if not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            self.log.warn("household", "Could not clear a removed person's browser cookies. Check file permissions.")

    def interests_state(self) -> dict:
        it = self._interests()
        ex = self.profile.extras
        hh = []
        if ex.household and ex.interest_salt:
            from .household import Household
            from .useragents import sample_entry
            hh = Household(ex.household_size, ex.interest_salt, sample_entry=sample_entry,
                           mobile_share=self.profile.traffic.mobile_share, device=self.profile.traffic.device).describe()
        from .interests import PERSONAS, Interests
        if isinstance(it, Interests):
            active, next_pick = it.selection()
        else:
            active, next_pick = (it.active() if it else []), None
        return {"themes": ex.interest_themes, "active": active, "next_rotation": next_pick, "household": hh,
                "personas": {k: v for k, v in PERSONAS.items()}, "persona": ex.persona, "default": ExtrasConfig().persona}

    def estimate(self) -> dict:
        """Rough data use before running (idea from NoisyCompany): per day and per month."""
        from .rate import searches_per_hour
        prof, ex, tc = self.profile, self.profile.extras, self.profile.traffic
        eng = {n: (c.budget_per_day if c.enabled else 0) for n, c in prof.engines.items()}
        if not self._tor_cfg().enabled:
            eng["onion"] = 0
        tot = sum(eng.values()) or 1
        actions_h = searches_per_hour(prof.rate.level) / max(eng.get("search", 0) / tot, 0.05)
        hours = 15.0
        if ex.active_hours:
            a, b = ex.active_from, ex.active_to
            hours = float((b - a) % 24 or 24)
        page_mb = 0.4 if ex.low_data else 2.5            # a real-browser page with images vs without
        b_share = (tc.browser / ((tc.browser + tc.plain) or 1)) if self.browser_info()["active"] else 0.0
        per_page = b_share * page_mb + (1 - b_share) * 0.15
        if ex.act_watching and not ex.low_data:
            per_page += b_share * 2.75                   # videos: about one watching activity per 100 browser pages (activities.py)
        per = {"search": per_page, "crawl": per_page, "dns": 0.0003, "onion": 0.4}
        mb_h = actions_h * sum(eng[n] / tot * per.get(n, 0.2) for n in eng)
        day = mb_h * hours
        if ex.daily_data_mb:
            day = min(day, ex.daily_data_mb)
        return {"mb_per_day": round(day, 1), "gb_per_month": round(day * 30 / 1000, 2),
                "actions_per_hour": round(actions_h), "hours_per_day": hours,
                "real_browser": b_share > 0, "low_data": ex.low_data, "cap_mb": ex.daily_data_mb}

    def selftest(self, days: float = 14, demo: bool = False) -> dict:
        """How easily the noise could be told apart from your real browsing (local only).
        demo=True compares it with a built-in typical person instead, so the test can be tried with no history."""
        import random as _r
        from .history import visit_events
        from .selftest import demo_person, evaluate, simulate_noise
        days = max(2.0, min(60.0, float(days)))
        now = time.time()
        since = now - days * 86400
        from .baseline import HOWTO, har_events, human_span
        har = self.har.load()
        real_note, until, from_har = "", now, False
        if (not demo and har and har.get("top_hosts") and har["entries"] >= 50
                and (har["last"] - har["first"]) >= 2 * 3600):
            real = {"events": har_events(har), "errors": []}          # your imported recording comes first
            since, until, from_har = har["first"], har["last"], True  # compare only over the hours it covers
            real_note = ("Your baseline is the browser recording you imported. Site names for each moment were "
                         "re-drawn from its top-sites list, so revisit habits are approximate, and noise was "
                         "compared only over the hours the recording covers.")
        elif demo:
            real = {"events": demo_person(since, now, [d for d in self.feeds.items("tranco")[:300]
                                                      if d.count(".") == 1 and not d.endswith(".gov")] or None), "errors": []}
        else:
            real = visit_events(since, now)
        hits = [h for h in (self.runner.hit_log if self.runner else []) if h["lane"] != "tor"]
        session_span = (hits[-1]["ts"] - hits[0]["ts"]) if len(hits) > 1 else 0
        if len(hits) >= 200 and session_span >= 86400 and not from_har and not demo:
            import urllib.parse as up
            noise = [(h["ts"], (up.urlparse(h["url"]).hostname if "://" in h["url"] else h["url"]) or "")
                     for h in hits]
            source = "this session's noise"
        else:
            noise = simulate_noise(self.profile, self._domain_pool(_r), since, until)
            source = "noise simulated from your current settings"
        ranks = {d: i for i, d in enumerate(self.feeds.items("tranco"))}
        res = evaluate(real["events"], [(t, s.removeprefix("www.")) for t, s in noise if s], ranks)
        n_real = len(real["events"])
        if demo and not from_har:
            res["baseline"] = {"source": "demo", "status": "Demo: a made-up typical person (evening and weekend sittings, a few "
                                                           "favourite sites visited again and again) against the noise your "
                                                           "current settings would make. It is not your history, and the noise "
                                                           "is not tuned to this person: the real test uses your own "
                                                           "browsing, so the noise can be matched to you."}
        elif from_har:
            res["baseline"] = {"source": "har", "status": f"Your baseline: {human_span(until - since)} from your HAR file "
                                                          f"(approximate: see the note below)."}
        elif n_real >= 50 and not demo:
            res["baseline"] = {"source": "history", "status": f"Your baseline: {n_real:,} visits from your browser "
                                                              f"history over the last {days:g} days."}
        else:
            res["baseline"] = {"source": "none", "status": "Not enough data yet to say how you browse, so no score is "
                                                           "shown. " + HOWTO}
        if "error" in res and n_real < 50:
            res["error"] = ("Not enough data to compare. " + ("Your browser history is empty, erased or too short. "
                            if not n_real else f"Only {n_real} of your visits were found (at least 50 are needed). ") + HOWTO)
        if real_note:
            res.setdefault("warnings", []).append(real_note)
        res.update({"real_visits": len(real["events"]), "noise_events": len(noise), "noise_source": source,
                    "days": days, "errors": real["errors"], "ran_at": time.time()})
        model = res.pop("_model", None)
        if model is not None:
            self._ml_model, self._ml_ranks = model, ranks
            if not demo:                              # a demo score says nothing about you: keep it out of the trend
                hist = list(self.app.get("ml_history") or [])[-29:] + [[round(time.time()), res["score"]]]
                self.app["ml_history"] = hist         # scores only: no browsing data is kept
                self._save()
        self._ml_last = res
        self.log.info("tools", f"Self-test{' (demo)' if demo else ''}: {res.get('score', '—')}% "
                               f"({res.get('verdict', res.get('error', ''))}).")
        return res

    def ml_state(self) -> dict:
        return {"last": getattr(self, "_ml_last", None), "history": self.app.get("ml_history") or [],
                "baseline": self.baseline_status(),
                "auto": bool(self.app.get("ml_auto")), "can_predict": getattr(self, "_ml_model", None) is not None}

    def ml_predict(self, site: str, hour: int, weekday: int) -> dict:
        from .history import site_of
        from .selftest import predict
        if getattr(self, "_ml_model", None) is None:
            raise ConfigError("Run the test once first: predictions use its model.")
        host = site_of(site if "://" in site else "https://" + site) or ""
        if not host:
            raise ConfigError("Enter a site like example.com")
        return {"site": host, "hour": hour, "weekday": weekday,
                "noise_probability": predict(self._ml_model, host, int(hour) % 24, int(weekday) % 7, self._ml_ranks)}

    def _ml_auto_loop(self) -> None:
        """Settings → ML → run automatically: once a day, in the background."""
        while True:
            time.sleep(600)
            try:
                hist = self.app.get("ml_history") or []
                if self.app.get("ml_auto") and (not hist or time.time() - hist[-1][0] > 86400):
                    self.selftest(14)
            except Exception as exc:  # keep the loop alive; report
                self.log.warn("tools", f"Automatic self-test failed: {exc}")

    def privacy_check(self) -> list[dict]:
        from .nettools import privacy_check
        return privacy_check(self)

    def mac_status(self) -> dict:
        """Read-only MAC address overview for the Tools tab (changing it needs root: `legalprivacy mac`)."""
        from .macspoof import MacSpoofer
        sp = MacSpoofer()
        return {"interfaces": [i for i in sp.status() if i["eligible"]], "environment": sp.environment()}

    def mylist_state(self) -> dict:
        from .history import history_files
        ml = self.profile.mylist
        now = time.time()
        ends = ml.watch_started + ml.watch_hours * 3600 if ml.watch_started else 0
        return {"enabled": ml.enabled, "sites": ml.sites, "weights": ml.weights, "random_share": ml.random_share,
                "watch_hours": ml.watch_hours, "watch_started": ml.watch_started, "watch_ends": ends,
                "watch_done": bool(ml.watch_started) and now >= ends, "now": now,
                "browsers": sorted({f"{f['browser']} ({f['profile']})" for f in history_files()}),
                "running": self.running}

    def mylist_scan(self, days: float) -> dict:
        from .history import top_sites
        try:
            days = max(1.0, min(365.0, float(days)))
        except (TypeError, ValueError):
            raise ConfigError("days must be a number") from None
        res = top_sites(time.time() - days * 86400, denylist=self.feeds.denylist())
        self.log.info("mylist", f"Scanned browser history (last {days:g} days): {len(res['sites'])} sites found.")
        return res

    # ── network map: click a node ──────────────────────────────────────────
    def _blocked_file(self) -> Path:
        return app_dir() / "blocked.json"

    def blocked(self) -> dict[str, float]:
        """host -> expiry (0 = until removed). Expired entries are dropped."""
        try:
            data = json.loads(self._blocked_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        now = time.time()
        return {h: float(t) for h, t in data.items() if isinstance(h, str) and (float(t) == 0 or float(t) > now)}

    def _apply_blocks(self, blocks: dict[str, float]) -> None:
        try:
            self._blocked_file().write_text(json.dumps(blocks), encoding="utf-8")
        except OSError:
            pass
        self.feeds.set_user_block(set(blocks))

    @staticmethod
    def _firewall_commands(ip: str) -> list[dict]:
        return [
            {"name": "nftables (Linux)", "add": f"sudo nft add rule inet filter output ip daddr {ip} drop",
             "note": "Needs an existing `inet filter output` chain; list rules with `sudo nft -a list ruleset` to remove it."},
            {"name": "iptables (Linux)", "add": f"sudo iptables -I OUTPUT -d {ip} -j DROP", "remove": f"sudo iptables -D OUTPUT -d {ip} -j DROP"},
            {"name": "ufw (Linux)", "add": f"sudo ufw deny out to {ip}", "remove": f"sudo ufw delete deny out to {ip}"},
            {"name": "Windows (administrator)", "add": f'netsh advfirewall firewall add rule name="Block {ip}" dir=out action=block remoteip={ip}',
             "remove": f'netsh advfirewall firewall delete rule name="Block {ip}"'},
        ]

    def map_info(self, ip: str, name: str = "", kind: str = "") -> dict:
        """What a node on the map is, as far as this computer can tell. The reverse lookup is a normal DNS question and is
        made only because the person clicked Info."""
        import ipaddress
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            raise ConfigError("That is not an address.") from None
        rdns = ""
        out: list[str] = []

        def ask() -> None:
            try:
                out.append(socket.gethostbyaddr(str(addr))[0])
            except OSError:
                pass
        t = threading.Thread(target=ask, daemon=True)
        t.start()
        t.join(3.0)
        rdns = out[0] if out else ""
        host = (name or "").split("/")[0].removeprefix("www.")
        blocks = self.blocked()
        return {"ip": str(addr), "name": name, "kind": kind, "rdns": rdns, "private": addr.is_private,
                "blocked": host in blocks, "block_host": host if host and host != str(addr) else "",
                "whois": f"https://bgp.he.net/ip/{addr}", "firewall": self._firewall_commands(str(addr))}

    def map_block(self, host: str, mode: str) -> dict:
        """Tell the noise to leave a site alone (temporarily for a day, or until removed), or undo that. This is the app's own
        deny list; it cannot block your other programs (that is the firewall, which needs administrator rights: map_info
        gives the commands to copy)."""
        host = (host or "").strip().lower().removeprefix("www.")
        if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", host) or "." not in host or re.fullmatch(r"[0-9.]+", host):
            raise ConfigError("Only a site name can be blocked this way. For an address, use the firewall commands.")
        blocks = self.blocked()
        if mode == "temporary":
            blocks[host] = time.time() + 86400
        elif mode == "permanent":
            blocks[host] = 0.0
        elif mode == "unblock":
            blocks.pop(host, None)
        else:
            raise ConfigError("mode must be temporary, permanent or unblock")
        self._apply_blocks(blocks)
        self.log.info("tools", f"{'Unblocked' if mode == 'unblock' else 'Blocked'} {host} for the noise ({mode}).")
        return {"blocked": sorted(blocks)}

    # ── scraping jobs (Tools) ──────────────────────────────────────────────
    def scrape_state(self) -> dict:
        job = getattr(self, "_scrape", None)
        root = app_dir() / "scrapes"
        last = Path(job.status["folder"]) if job else max((d for d in root.glob("*") if d.is_dir()), default=None,
                                                           key=lambda d: d.stat().st_mtime) if root.exists() else None
        return {"job": dict(job.status) if job else None, "kinds": ["tables", "images", "video", "audio", "documents", "archives"],
                "proxies": len(self.proxies.good()), "folder": str(root),
                "last_folder": str(last) if last else None, "files": self._scrape_files(last)}

    @staticmethod
    def _scrape_files(folder: Path | None, n: int = 40) -> list[dict]:
        """The newest files a scrape saved (name relative to its folder, size), for the Tools tab."""
        if not folder or not folder.is_dir():
            return []
        files = sorted((f for f in folder.rglob("*") if f.is_file()), key=lambda f: f.stat().st_mtime, reverse=True)
        return [{"name": str(f.relative_to(folder)), "bytes": f.stat().st_size} for f in files[:n]]

    def scrape_open(self, which: str = "last") -> dict:
        """Open the scrape folder (the last job's, or all of them) in this computer's file manager."""
        root = (app_dir() / "scrapes").resolve()
        st = self.scrape_state()
        target = Path(st["last_folder"] if which == "last" and st["last_folder"] else root).resolve()
        if target != root and root not in target.parents:
            raise ConfigError("Only the app's scrape folder can be opened.")
        target.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            import os
            try:
                os.startfile(str(target))                    # noqa: S606 - a folder of ours, opened in Explorer
            except OSError as exc:
                raise ConfigError(f"Could not open a file manager ({exc}). The folder is {target}") from None
            return {"ok": True, "folder": str(target)}
        return {"ok": True, "folder": str(target), "with": open_folder(target)}

    def scrape_start(self, body: dict) -> dict:
        """Start one polite crawl of a site the user named. Tables become CSV; images, video, audio, documents and archives are
        saved. It follows robots.txt, waits a random few seconds, and can mix in visits to unrelated popular sites."""
        from .scrape import ALL_KINDS, USER_AGENT, ScrapeJob
        job = getattr(self, "_scrape", None)
        if job and job.status["running"]:
            raise ConfigError("A scrape is already running. Stop it first.")
        url = str(body.get("url", "")).strip()
        kinds = [k for k in (body.get("kinds") or ALL_KINDS) if k in ALL_KINDS]
        proxy, next_proxy = None, None
        if body.get("use_proxy"):
            if not self.proxies.good():
                raise ConfigError("No tested proxies yet. Fetch and test some on this tab first, or turn the proxy off.")
            proxy = self.proxies.pick_checked()               # re-tested now: the list may be hours old
            if proxy is None:
                raise ConfigError("None of the tested proxies works any more (free proxies die quickly). Test proxies "
                                  "again on this tab, or turn the proxy off.")
            used = {proxy}

            def next_proxy(bad: str) -> str | None:
                self.proxies.drop(bad)
                self.log.info("tools", f"Scrape: proxy {bad.split('//')[-1]} stopped working; trying another tested one.")
                nxt = self.proxies.pick_checked(exclude=used)
                if nxt:
                    used.add(nxt)
                return nxt
        host = re.sub(r"[^a-z0-9.-]+", "-", (url.split("//", 1)[-1].split("/", 1)[0] or "site").lower())[:40]
        out = app_dir() / "scrapes" / f"{time.strftime('%Y%m%d-%H%M%S')}-{host}"
        pool = list(self.feeds.items("tranco")[:400]) or ["wikipedia.org", "bbc.com", "nytimes.com"]

        def noise() -> None:
            import requests
            from .transports import proxy_map
            site = random.choice(pool)
            p = self._scrape.proxy if getattr(self, "_scrape", None) is not None and proxy else proxy   # the one in use now
            requests.get(f"https://{site}/", timeout=10, headers={"User-Agent": USER_AGENT},
                         proxies=proxy_map(p)).close()
        try:
            self._scrape = ScrapeJob(
                url, out, kinds=kinds, depth=int(body.get("depth", 1)), max_pages=int(body.get("max_pages", 20)),
                delay=float(body.get("delay", 2.0)), max_mb=float(body.get("max_mb", 200)),
                same_site=body.get("same_site", True) is not False, respect_robots=body.get("respect_robots", True) is not False,
                mix_noise=body.get("mix_noise", True) is not False, proxy=proxy, noise_fn=noise, next_proxy=next_proxy,
                skip_ui=body.get("skip_ui", True) is not False, min_kb=float(body.get("min_kb", 8) or 0),
                max_kb=float(body.get("max_kb", 0) or 0), min_px=int(body.get("min_px", 100) or 0),
                max_px=int(body.get("max_px", 0) or 0))
        except (ValueError, TypeError) as exc:
            raise ConfigError(str(exc)) from None
        threading.Thread(target=self._scrape.run, daemon=True, name="scrape").start()
        self.log.info("tools", f"Scraping {url} into {out}" + (" through a tested proxy." if proxy else "."))
        return self.scrape_state()

    # ── load testing (Tools) ────────────────────────────────────────────────
    def loadtest_state(self) -> dict:
        from .loadtest import MAX_CONN, MAX_RPS, MAX_SECONDS
        job = getattr(self, "_loadtest", None)
        return {"job": job.snapshot() if job else None,
                "caps": {"rps": MAX_RPS, "concurrency": MAX_CONN, "seconds": MAX_SECONDS}}

    def loadtest_start(self, body: dict) -> dict:
        """Start one capped load run against a target you confirm you control. One machine, one job. See loadtest.py."""
        from .loadtest import LoadTest, LoadTestError
        job = getattr(self, "_loadtest", None)
        if job and job.status["running"]:
            raise ConfigError("A load test is already running. Stop it first.")
        try:
            lt = LoadTest(target=str(body.get("target", "")), mode=str(body.get("mode", "http")),
                          rps=int(body.get("rps", 50)), concurrency=int(body.get("concurrency", 10)),
                          duration=float(body.get("duration", 30)), method=str(body.get("method", "GET")),
                          body=str(body.get("post_body", "")), authorized=body.get("authorized") is True)
        except (LoadTestError, ValueError, TypeError) as exc:
            raise ConfigError(str(exc)) from None
        self._loadtest = lt
        threading.Thread(target=lt.run, daemon=True, name="loadtest").start()
        self.log.warn("tools", f"Load test started against {lt.target} ({lt.mode.upper()}, {lt.rps}/s x {lt.concurrency} "
                               f"for {lt.duration:g}s) — you confirmed this target is yours or authorised.")
        return self.loadtest_state()

    def loadtest_stop(self) -> dict:
        job = getattr(self, "_loadtest", None)
        if job:
            job.stop.set()
            self.log.info("tools", "Load test stopped.")
        return self.loadtest_state()

    def scrape_stop(self) -> dict:
        job = getattr(self, "_scrape", None)
        if job:
            job.stop.set()
        return self.scrape_state()

    def proxy_state(self) -> dict:
        return self.proxies.state()

    def proxy_clear(self) -> dict:
        n = self.proxies.clear()
        self.log.info("tools", f"Cleared {n} tested proxy(ies).")
        return self.proxies.state()

    def proxy_refresh(self) -> dict:
        """Fetch the proxy lists and test candidates in the background; poll proxy_state for progress."""
        if not self.proxies.progress["running"]:
            threading.Thread(target=self.proxies.refresh, daemon=True, name="proxy-refresh").start()
            self.log.info("tools", "Testing free proxies from the lists (slow and dead ones are thrown out).")
        return self.proxies.state()

    def proxy_source(self, action: str, url: str) -> dict:
        try:
            if action == "add":
                self.proxies.add_source(str(url).strip())
            elif action == "remove":
                self.proxies.remove_source(str(url))
            else:
                raise ConfigError("action must be add or remove")
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        return self.proxies.state()

    def mylist_from_recording(self) -> dict:
        """Your habits from the browser recording you imported: the sites you load most, safety-filtered, in the same
        shape as a history scan (so the same 'pick the ones to add' screen works). Counts are requests, which include
        a page's own files, so sites that are only helper hosts (CDNs, trackers) are left out by the list filter."""
        from .safety import safe_domain
        har = self.har.load()
        if not har or not har.get("top_hosts"):
            raise ConfigError("No browser recording has been imported yet. Import one in the Proof tab first.")
        deny = self.feeds.denylist()
        seen: dict[str, int] = {}
        for host, n in har["top_hosts"]:
            site = host.removeprefix("www.")
            if safe_domain(site, deny):
                seen[site] = seen.get(site, 0) + int(n)
        sites = sorted(seen.items(), key=lambda kv: -kv[1])[:200]
        self.log.info("mylist", f"Read your imported recording: {len(sites)} sites found.")
        return {"sites": [list(x) for x in sites], "browsers": ["imported recording"], "errors": [],
                "filtered": len(har["top_hosts"]) - len(sites)}

    def mylist_watch(self, action: str, hours: float | None = None) -> dict:
        from .history import top_sites
        ml = self.profile.mylist
        if action == "start":
            try:
                length = float(hours or ml.watch_hours)
            except (TypeError, ValueError):
                raise ConfigError("hours must be a number") from None
            self.apply_config({"mylist": {"watch_started": time.time(), "watch_hours": length}})
            self.log.info("mylist", f"Recording your sites for {self.profile.mylist.watch_hours:g} hours.")
            return self.mylist_state()
        if action == "cancel":
            self.apply_config({"mylist": {"watch_started": 0}})
            return self.mylist_state()
        if action == "collect":
            if not ml.watch_started:
                raise ConfigError("Not recording.")
            end = min(time.time(), ml.watch_started + ml.watch_hours * 3600)    # cut off at the window end
            res = top_sites(ml.watch_started, end, denylist=self.feeds.denylist())
            self.apply_config({"mylist": {"watch_started": 0}})
            self.log.info("mylist", f"Recording collected: {len(res['sites'])} sites.")
            return res
        raise ConfigError(f"unknown action {action}")

    def mylist_bookmarks(self, urls: list | None = None) -> dict:
        """Bookmarks from your browsers, or the links from a bookmarks export file (the page
        extracts just the links and sends those, never titles)."""
        from .history import bookmark_sites, sites_from_urls
        if urls is not None:
            if not isinstance(urls, list):
                raise ConfigError("urls must be a list of addresses")
            res = sites_from_urls([str(u) for u in urls[:50_000]], self.feeds.denylist())
        else:
            res = bookmark_sites(self.feeds.denylist())
        self.log.info("mylist", f"Imported addresses: {len(res['sites'])} sites found.")
        return res

    def mylist_save(self, body: dict) -> dict:
        keep = {k: body[k] for k in ("enabled", "sites", "weights", "random_share") if k in body}
        self.apply_config({"mylist": keep})
        return self.mylist_state()

    # ── user agents (Settings) ─────────────────────────────────────────────
    def ua_version_note(self) -> str:
        """Show the version new identities will use. Recheck once a day or when the selection changes."""
        from datetime import date
        from .ua_refresh import version_for
        from .useragents import library

        ident = self.profile.identity
        if ident.ua_mode == "rotate" or (ident.ua_mode == "mix" and not ident.ua_own_share):
            return "Random library choices keep their original versions."
        today = date.today()
        key = (today, ident.ua_mode, ident.ua_pin, ident.own_ua, ident.ua_refresh, ident.ua_delay_days)
        cached = getattr(self, "_ua_note", None)
        if cached and cached[0] == key:
            return cached[1]
        if ident.ua_mode == "pin" and ident.ua_pin != "own":
            ua = next((row["ua"] for row in library() if row["id"] == ident.ua_pin), "")
            note = "This pin is no longer in the library. Choose another entry; until then, identities rotate."
        else:
            ua = ident.own_ua.strip()
            note = "Paste or detect a user agent to check its version."
        if ua:
            _, note = version_for(ua, ident.ua_refresh, ident.ua_delay_days, today)
        self._ua_note = key, note
        return note

    def ua_state(self) -> dict:
        from .useragents import library
        ident = self.profile.identity
        rows = [{"id": e["id"], "ua": e["ua"], "group": e["group"], "platform": e["platform"],
                 "release": e["release"], "share": e["share"]} for e in library()]
        return {"mode": ident.ua_mode, "rotate_every": ident.rotate_every, "pin": ident.ua_pin,
                "own_ua": ident.own_ua, "own_share": round(float(ident.ua_own_share) * 100),
                "ua_refresh": ident.ua_refresh, "ua_delay_days": ident.ua_delay_days, "ua_note": self.ua_version_note(),
                "library": rows, "running": self.running,
                "applies_to": "Every ordinary web visit, with or without a browser. The onion lane always uses "
                              "Tor Browser's fixed one."}

    def ua_save(self, body: dict) -> dict:
        allowed = {k: str(body[k]) for k in ("ua_mode", "rotate_every", "ua_pin", "own_ua") if k in body}
        for key in ("ua_refresh", "ua_delay_days"):
            if key in body:
                allowed[key] = body[key]
        if "own_share" in body:                        # percent of identities that use your own browser's UA
            try:
                pct = float(body["own_share"])
            except (TypeError, ValueError):
                raise ConfigError("The share must be a number from 0 to 100.") from None
            if not 0 <= pct <= 100:
                raise ConfigError("The share must be a number from 0 to 100.")
            allowed["ua_own_share"] = pct / 100.0
        cur = self.profile.identity
        mode = allowed.get("ua_mode", cur.ua_mode)
        pin = allowed.get("ua_pin", cur.ua_pin)
        own = allowed.get("own_ua", cur.own_ua).strip()
        if mode == "pin" and not pin:
            raise ConfigError("Choose what to pin to first.")
        if mode == "mix" and not own:
            raise ConfigError("Paste or detect your browser's user agent first (the mix needs your real one).")
        if mode == "pin" and pin == "own" and not own:
            raise ConfigError("Paste or detect your browser's user agent first.")
        self.apply_config({"identity": allowed})
        return self.ua_state()

    def _learn_own_ua(self) -> None:
        """Default is your own browser's user agent. If it isn't known yet, read it once from the
        installed browser; if that isn't possible, say so (noise rotates until it's pasted)."""
        ident = self.profile.identity
        wants_own = ident.ua_mode == "mix" or (ident.ua_mode == "pin" and ident.ua_pin == "own")
        if not wants_own:
            return
        if ident.own_ua.strip():
            if ident.ua_refresh != "installed":        # Never let a local update bypass a delay or a fixed version.
                return
            from .useragents import refreshed_ua
            exe = self._own_firefox() if "Firefox/" in ident.own_ua else self.browser_info().get("detail", "")
            fresh = refreshed_ua(ident.own_ua, exe) if exe and Path(exe).is_file() else ident.own_ua
            if fresh != ident.own_ua:
                self.apply_config({"identity": {"own_ua": fresh}})
                self.log.info("app", "Your browser was updated, so the noise now says the new version too.")
            return
        res = self.ua_detect() if self._own_firefox() or self.browser_info()["available"] \
            else {"error": "no browser to read it from"}
        if res.get("ua"):
            self.apply_config({"identity": {"own_ua": res["ua"]}})
            self.log.info("app", "Learned your browser's user agent; noise now looks like your browser.")
        else:
            self.log.warn("app", "Couldn't read your browser's user agent (" + res.get("error", "?") + "). "
                                 "Noise rotates browsers until you paste it in Settings → User agent.")

    def learn_screen(self, body: dict) -> dict:
        """The dashboard, opened in your Firefox, says what screen it is on. A hidden noise browser then says the same.
        Kept on this computer with the other settings; used from the next start of the noise browser."""
        from .screeninfo import from_page
        seen = from_page(body)
        if seen and seen != self.app.get("own_screen"):
            self.app["own_screen"] = seen
            self.__dict__.pop("_screen", None)
            self._save()
        return {"ok": bool(seen)}

    def your_screen(self) -> dict:
        from . import screeninfo
        if "_screen" not in self.__dict__:
            self._screen = screeninfo.yours(self.app.get("own_screen"))
        return self._screen

    def _own_firefox(self) -> str:
        """Your Firefox's program when the noise is set to browse with it and it can be; else ""."""
        cfg = self.profile.transports["clearnet"]
        if cfg.browser_engine not in ("mine", "plugin"):
            return ""
        from .realfirefox import support
        ok, exe = support(cfg.firefox_path)
        return exe if ok else ""

    def ua_detect(self) -> dict:
        from .useragents import detect_own_ua, firefox_ua
        exe = self._own_firefox()
        if exe:                                        # the noise browses with your Firefox, so that is the browser to mirror
            res = firefox_ua(exe)
            if res.get("ua"):
                return res
        return detect_own_ua()

    def speed_status(self) -> dict:
        return getattr(self, "_speed", None) or {"state": "idle"}

    def tor_action(self, action: str) -> dict:
        tm = self.tor_manager()
        if action in ("start", "restart"):
            self.tor_user_stopped = False
        if action == "start":
            tm.start()
        elif action == "stop":
            self.tor_user_stopped = True          # your Stop Tor: the watchdog leaves Tor off until you start it again
            tm.stop()
        elif action == "restart":
            tm.restart()
        elif action == "newnym":
            self.new_identity(spare_browser=False)           # you asked for it: sent even with Tor Browser open
        elif action == "install":
            if self.sidecar:
                raise ConfigError("Update Tor in the VPN service, not on the dashboard computer.")
            tm.install()
        else:
            raise ConfigError(f"unknown tor action '{action}'")
        return self.tor_state()

    def tor_state(self) -> dict:
        tm = self.tor_manager()
        d = tm.snapshot()
        d["enabled"] = self._tor_cfg().enabled
        d["vpn_note"] = self.vpn_note()
        d["circuits"] = tm.circuits()
        d["version_status"], d["alert"] = tm.version_status, tm.alert
        d["selftest"] = getattr(self, "tor_test", None)
        d["dns_test"] = getattr(self, "_dns_test", None)
        d["recovery"] = self._tor_fast.snapshot()
        d["proof"] = self._keepalive.proof()      # when an onion page last loaded: "ready" alone does not prove Tor works
        return d

    def vpn_note(self) -> str:
        """Report configured networks and their probes, not a claim to have verified the public IP."""
        if not self.sidecar and not self.vpn:
            return ""
        normal = (self.vpn.name + (" ready" if self.vpn_ready else " not ready; noise paused")
                  if self.vpn else "dashboard network")
        note = f"Web requests and DNS: {normal}."
        if self.sidecar:
            note += " Tor client and relay: " + (self.sidecar.problem or f"{self.sidecar.status.get('vpn')} service ready.")
        return note

    # ── Tor DNS (optional) ──────────────────────────────────────────────────
    def tor_dns_addresses(self) -> dict:
        """This computer's private addresses, for the 'share on my network' picker (nothing is sent)."""
        from . import tordns
        return {"addresses": tordns.local_private_addresses()}

    def tor_dns_test(self) -> dict:
        """User-initiated: one real A query through Tor's DNSPort for a neutral name."""
        from . import tordns
        info = self.tor_manager().dns_info()
        if not info["on"]:
            res = {"ok": False, "error": "Tor DNS is off. Switch it on and restart Tor first."}
        elif not info["managed"]:
            res = {"ok": False, "error": "Tor DNS works only with the Tor that legalPrivacy manages."}
        elif not info["ready"]:
            res = {"ok": False, "error": "Tor isn't ready yet. Start Tor and wait for 100%, then try again."}
        else:
            res = tordns.probe(info["address"], info["port"])
        res["ts"] = time.time()
        self._dns_test = res
        self.log.add("info" if res["ok"] else "warn", "tor",
                     "Tor DNS test: " + (f"{res['name']} -> {', '.join(res['answers'])} in {res['ms']} ms"
                                         if res["ok"] else res["error"]))
        return res

    # ── is this copy out of date? ────────────────────────────────────────────
    def update_state(self) -> dict:
        from . import selfupdate
        return {"enabled": bool(self.app.get("update_check", True)) and not packaged(), "version": __version__,
                "can_install": selfupdate.can_self_update(),
                **(getattr(self, "_update", None) or {"status": "unchecked"})}

    def update_install(self) -> dict:
        """Install the newest release now and restart on it (the dashboard's button)."""
        from . import selfupdate
        try:
            return selfupdate.install_now(self, __version__)
        except RuntimeError as exc:
            raise ConfigError(str(exc)) from None

    def update_check(self, fn=None) -> dict:
        from . import updatecheck
        try:
            self._update = (fn or updatecheck.check)(__version__)
            if self._update["status"] == "behind":
                n = self._update.get("behind_by")
                self.log.add("warn", "app", "A newer legalPrivacy is available"
                             + (f" ({n} update{'s' if n != 1 else ''} behind)" if n else "") + ". "
                             f"Update with: {self._update['how']}" if self._update.get("how") else
                             "A newer legalPrivacy is available. Download it from GitHub.")
        except Exception as exc:                                # offline is fine, but say so (once per kind of problem)
            msg = f"Couldn't check GitHub for a newer version: {exc}"
            if (getattr(self, "_update", None) or {}).get("error") != msg:
                self.log.warn("app", msg)
            self._update = {"status": "unchecked", "error": msg, "at": time.time()}
        return self.update_state()

    def update_watch(self) -> None:
        """Ask GitHub soon after start-up and then about every six hours."""
        def loop():
            from . import selfupdate
            time.sleep(about(30))                              # the banner needs an answer soon after start-up
            if self.app.get("update_check", True) and not packaged():
                self.update_check()
            time.sleep(about(570))                            # automatic installs wait a while longer: not while starting
            while True:
                if self.app.get("update_check", True) and not packaged():
                    self.update_check()
                try:
                    selfupdate.run_once(self, __version__)    # the downloaded program keeps itself on the newest release
                except Exception as exc:
                    self.log.info("app", f"Self-update check failed: {exc!r}")
                try:
                    self.tor_manager().refresh_if_newer()     # and so does the Tor the app runs
                except Exception as exc:
                    self.log.info("tor", f"Tor update check failed: {exc!r}")
                time.sleep(about(21600))
        threading.Thread(target=loop, daemon=True, name="update-watch").start()

    # ── Tor Browser (for your own private browsing) ──────────────────────────
    def torbrowser_state(self) -> dict:
        return {**self.torbrowser.snapshot(), "onion_visits": self._onion_browser_status()}

    def _onion_browser_status(self) -> str:
        """In one line, what "Use the real Tor Browser for onion visits" is doing ("" when it is off)."""
        cfg = self._tor_cfg()
        if not cfg.onion_browser:
            return ""
        if not (cfg.enabled and cfg.onion):
            return "Waiting: Tor and onion sites are switched off."
        from . import torlane
        ok, why = torlane.usable()
        if ok:
            lane = next((ln for r in self._people() for ln in getattr(r, "lanes", []) if ln.name == "tor"), None)
            failed = getattr(lane.transport, "_failed", None) if lane is not None else None
            return (f"Not used: it could not be started ({failed}). Onion visits carry on without a browser."
                    if failed else "Ready: Tor Browser is installed and is used for onion visits.")
        if self.torbrowser.state == "installing":
            return "Tor Browser is being installed. Onion visits carry on without a browser until it is ready."
        return f"Not used: {why}. Onion visits carry on without a browser."

    def _install_for_onion_visits(self) -> bool:
        """The option needs Tor Browser: install it when it is missing and this computer allows it."""
        cfg = self._tor_cfg()
        from . import torlane
        if not (cfg.enabled and cfg.onion and cfg.onion_browser and torlane.missing_only()):
            return False
        self.torbrowser.install_async()
        return True

    def _shared_tor_env(self):
        """Settings that point Tor Browser at this app's Tor, or None when sharing is off."""
        if not self._tor_cfg().share_browser:
            return None
        from .torbrowser import TorBrowserError, shared_env
        tm = self.tor_manager()
        if tm.state != "ready":                      # sharing is on by default: bring the app's Tor up so the click just works
            self.log.info("app", "Tor Browser is set to share this app's Tor, which isn't connected yet: starting it first.")
            self.torbrowser.note("Waiting for this app's Tor to connect, up to 45 seconds. (If it can't, Tor Browser opens "
                                 "with its own Tor.)")
            tm.start()
            deadline = time.time() + 45
            while time.time() < deadline and tm.state in ("installing", "starting", "bootstrapping"):
                time.sleep(1.0)
        if tm.state != "ready" or not tm.user_socks_port:
            raise TorBrowserError("Tor Browser is set to share this app's Tor, but it isn't connected (" +
                                  (tm.error or tm.state) + "). Look at the Tor tab, wait for Connected, then try again.")
        from .torbrowser import socks_answers
        why = socks_answers("127.0.0.1", tm.user_socks_port)
        if why:                                      # better to say so than to open a browser that cannot load anything
            raise TorBrowserError("Tor Browser's door into this app's Tor isn't answering: " + why +
                                  ". Restart Tor on the Tor tab, wait for Connected, then try again.")
        return shared_env(f"127.0.0.1:{tm.user_socks_port}", tm.control_addr, tm.cookie_path)

    def _seed_bookmarks(self) -> list[tuple[str, str]]:
        from .onion import site_label
        seeds = list(self._tor_cfg().onion_seeds or [])
        return [(site_label(u), u) for u in seeds]

    def torbrowser_open(self) -> dict:
        if self.sidecar:
            raise ConfigError("A separate Tor Browser could use your home connection. Use the VPN service for onion noise.")
        from . import torbrowser
        from .torbrowser import TorBrowserError
        torbrowser.extra_bookmarks_fn = self._seed_bookmarks
        self.torbrowser.shared_fn = self._shared_tor_env
        try:
            return self.torbrowser.open_async()
        except TorBrowserError as exc:
            raise ConfigError(str(exc)) from exc

    def torbrowser_check(self) -> dict:
        self.torbrowser.check()
        return self.torbrowser.snapshot()

    def torbrowser_watch(self) -> None:
        """Look for a newer Tor Browser now and then (never installs by itself while you are not using it)."""
        def loop():
            while True:
                self.torbrowser.auto_update()       # installs a newer release (signature checked) when it isn't open
                time.sleep(about(21600))
        threading.Thread(target=loop, daemon=True, name="torbrowser-watch").start()

    # ── Relay (a separate Tor process; starts with the app as a public middle relay by default) ──
    RELAY_CHECKLIST = ("address", "always_on", "bandwidth", "not_exit", "public_ip")

    def _relay_rate(self, body: dict) -> str:
        """Old API clients send numeric Tor MBytes. New clients send the complete rate."""
        from .relay import RelayConfigError, bandwidth_bytes
        rate = body.get("bandwidth_rate", self.profile.relay.bandwidth_rate)
        if "bandwidth_mb" in body and "bandwidth_rate" not in body:
            mb = body["bandwidth_mb"]
            if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?|\.[0-9]+", str(mb)) or not 0.1 <= float(mb) <= 1000:
                raise ConfigError("bandwidth cap must be between 0.1 and 1000 MBytes per second")
            rate = f"{mb} MBytes"
        try:
            bandwidth_bytes(rate)
        except RelayConfigError as exc:
            raise ConfigError(str(exc)) from exc
        return rate

    def relay_preview(self, body: dict) -> dict:
        """The torrc these (unsaved) settings would produce, or the plain reason they are not valid. Saves nothing."""
        from .config import RelayConfig
        from .relay import bandwidth_bytes, generate_torrc
        from .relayrun import relay_estimate_text
        cur = self.profile.relay
        try:
            rate = self._relay_rate(body)
            rc = RelayConfig(mode=str(body.get("mode", cur.mode)), nickname=str(body.get("nickname", cur.nickname)),
                             contact=None, bandwidth_rate=rate,
                             or_port=cur.or_port if self.sidecar else int(body.get("or_port", cur.or_port)),
                             dir_port=0,
                             private=body.get("private", cur.private) is True)
            rc.validate()
            if self.sidecar:
                port = self.sidecar.status.get("port")
                if not port:
                    return {"torrc": "", "error": None, "estimate_text": relay_estimate_text(bandwidth_bytes(rate))}
                rc.or_port = port
            return {"torrc": generate_torrc(rc.spec(), data_dir="(the relay's own data folder)"),
                    "estimate_text": relay_estimate_text(bandwidth_bytes(rate)), "error": None}
        except (ConfigError, TypeError, ValueError) as exc:
            return {"torrc": "", "error": str(exc)}

    def _bridge_line(self) -> str | None:
        """What to paste into the Tor tab of the computer that should use this bridge. The address is left for
        you to fill in: the app does not look up its own public address."""
        st = self.relay.snapshot()
        if st.get("mode") != "bridge" or not st.get("fingerprint") or (self.sidecar and not self.relay.running):
            return None
        return f"{{YOUR-SERVER-IP}}:{st['or_port']} {st['fingerprint']}"

    def relay_state(self) -> dict:
        from .relay import bandwidth_bytes, generate_torrc
        from .relayrun import monthly_estimate, relay_estimate_text
        rc = self.profile.relay
        speed = bandwidth_bytes(rc.bandwidth_rate)
        spec = rc.spec()
        spec.dir_port = 0
        port = self.sidecar.status.get("port") if self.sidecar else rc.or_port
        if port:
            spec.or_port = port
        torrc = self.relay.torrc if self.relay.running else (
            generate_torrc(spec, data_dir="(the relay's own data folder)") if port else "")
        status = self.relay.snapshot()
        if not rc.enabled and status["state"] == "stopped":
            status["hint"] = "Relay disabled. To enable it, complete the checklist and start the relay."
        return {
            "settings": {"mode": rc.mode, "nickname": rc.nickname, "contact": rc.contact or "",
                         "bandwidth_rate": rc.bandwidth_rate, "bandwidth_mb": speed / 1024**2, "or_port": rc.or_port,
                         "enabled": rc.enabled, "autostart": rc.autostart,
                         "acknowledged": rc.acknowledged, "private": rc.private},
            "startup_blocked": self.relay_startup_blocked(),
            "via_vpn": bool(self.sidecar), "forwarded_port": port if self.sidecar else None,
            "vpn_problem": self.sidecar.relay.problem if self.sidecar else "",
            "status": status, "torrc": torrc, "bridge_line": self._bridge_line(),
            "tor_found": bool(self.sidecar.status.get("installed")) if self.sidecar else bool(find_tor_binary()),
            "estimate": monthly_estimate(speed / 1_000_000),
            "estimate_text": relay_estimate_text(speed),
            "checklist": list(self.RELAY_CHECKLIST), "platform": sys.platform,
        }

    def relay_start(self, body: dict) -> dict:
        """Save the relay settings and start the relay. A public relay needs every checklist item ticked."""
        from .relay import RelayConfigError
        aos = self.anon_os()
        if aos:
            raise ConfigError(f"A relay can't run on {aos['name']}: all its traffic goes through Tor, so other relays could "
                              "never reach it. Run the relay on an ordinary computer.")
        cur = self.profile.relay
        rate = self._relay_rate(body)
        try:
            # The assigned VPN port is ephemeral and must not overwrite the normal ORPort.
            or_port = cur.or_port if self.sidecar else int(body.get("or_port", cur.or_port))
        except (TypeError, ValueError):
            raise ConfigError("The relay port must be a whole number.") from None
        ticked = {str(k) for k, v in (body.get("checklist") or {}).items() if v is True} \
            if isinstance(body.get("checklist"), dict) else set()
        if not set(self.RELAY_CHECKLIST) <= ticked:
            raise ConfigError("Tick every item on the checklist before starting the relay.")
        raw = {"mode": str(body.get("mode", cur.mode)), "nickname": str(body.get("nickname", cur.nickname)),
               "contact": None,
               "bandwidth_rate": rate, "or_port": or_port, "dir_port": 0,
               "private": body.get("private", cur.private) is True,
               "acknowledged": True}
        if "autostart" in body:
            raw["autostart"] = body["autostart"] is True
        # A failed manual start must not enable the relay for the next launch.
        raw["enabled"] = True
        with self._save_lock:
            previous = self.profile
            new = apply_overrides(copy.deepcopy(previous), {"contribute": {"relay": raw}})
            try:
                self.relay.start(new.relay.spec())
            except RelayConfigError as exc:
                raise ConfigError(str(exc)) from exc
            self.profile = new
            try:
                self._save()
            except Exception:
                self.profile = previous
                self.relay.stop()    # never leave a public relay running after reporting a failed start
                raise
        return self.relay_state()

    def relay_stop(self) -> dict:
        self.relay.stop()
        return self.relay_state()

    # ── remote machines (noise from other computers you own, over SSH) ───────
    def _remote_pools(self, rng, os_name: str = "Linux") -> dict:
        """What one remote machine draws from: a fresh random slice of sites, searches and browser identities."""
        from .domains import DomainPool, looks_browsable
        from .queries import QueryConfig, QuerySource
        from .useragents import build_pool
        sites = [d for d in DomainPool(rng, self.feeds)._ranked()[:6000] if looks_browsable(d)]
        rng.shuffle(sites)
        qs = QuerySource(rng, self.feeds, QueryConfig())
        queries: list[str] = []
        for _ in range(400):
            try:
                q = qs.next()[0]
            except Exception:
                break
            if q not in queries:
                queries.append(q)
        plat = {"Darwin": "macOS", "Windows": "Windows"}.get(os_name, "Linux")
        uas = [e["ua"] for key in ("desktop-firefox", "desktop-chrome") for e in build_pool().get(key, [])
               if e["platform"] == plat]
        return {"domains": sites[:600], "queries": queries, "user_agents": uas}

    def remote_state(self) -> dict:
        return self.remote.snapshot()

    def remote_add(self, body: dict) -> dict:
        return self.remote.add(
            target=str(body.get("target") or ""), auth=str(body.get("auth") or "password"),
            password=body.get("password") or None, key_path=body.get("key_path") or None,
            passphrase=body.get("passphrase") or None, label=str(body.get("label") or ""),
            authorised=bool(body.get("authorised")), settings=body.get("settings"))

    def remote_test(self, body: dict) -> dict:
        return self.remote.test(str(body.get("id") or ""), body.get("password") or None, body.get("passphrase") or None)

    def remote_trust(self, body: dict) -> dict:
        return self.remote.trust(str(body.get("id") or ""), str(body.get("fingerprint") or ""))

    def remote_forget_key(self, body: dict) -> dict:
        return self.remote.forget_key(str(body.get("id") or ""))

    def remote_configure(self, body: dict) -> dict:
        return self.remote.configure(str(body.get("id") or ""), body.get("settings") or {})

    def remote_start(self, body: dict) -> dict:
        return self.remote.start(str(body.get("id") or ""), body.get("password") or None,
                                 body.get("passphrase") or None, body.get("fingerprint") or None)

    def remote_stop(self, body: dict) -> dict:
        return self.remote.stop(str(body.get("id") or ""))

    def remote_remove(self, body: dict) -> dict:
        return self.remote.remove(str(body.get("id") or ""), bool(body.get("wipe", True)),
                                  body.get("password") or None, body.get("passphrase") or None)

    @staticmethod
    def relay_startup_blocked() -> bool:
        """The environment can veto automatic starts but cannot grant consent."""
        default = "0" if ("LEGALPRIVACY_TOR_SIDECAR" in os.environ or "LEGALPRIVACY_VPN_HEALTH" in os.environ) else "1"
        value = os.environ.get("LEGALPRIVACY_RELAY_AUTOSTART", default)
        return value.strip().lower() not in {"1", "true", "yes", "on"}

    def relay_autostart(self) -> None:
        """Called once when the app opens. Starts the relay if 'start with the app' is on (the default): a public
        NON-exit relay (it carries other people's Tor traffic, never exits anything). Switch it off on the Tor tab."""
        if self.relay_startup_blocked():
            self.log.info("relay", "Automatic relay starts are off. Set LEGALPRIVACY_RELAY_AUTOSTART=1 to allow "
                                   "the saved startup preference.")
            return
        rc = self.profile.relay
        if rc.enabled and rc.autostart and rc.acknowledged:
            aos = self.anon_os()
            if aos:
                self.log.info("relay", f"Relay not started: this is {aos['name']}, whose traffic all goes through Tor, so it "
                                       "cannot be reached as a relay. Run a relay on an ordinary computer instead.")
                return
            if self.sidecar:
                self.relay.start(rc.spec(), automatic=True)
                return
            if not self.relay._find_binary():            # default-on: stay quiet until Tor has been installed once
                self.log.info("relay", "Relay not started: Tor is not installed yet (it installs the first time you start Tor).")
                return
            self.log.info("relay", "Starting the Tor relay: it lists this computer's address in Tor's public relay list and "
                                   "carries other people's encrypted Tor traffic (never an exit). Turn it off on the Tor tab.")
            try:
                self.relay.start(rc.spec())
            except Exception as exc:
                self.log.warn("relay", f"The relay did not start with the app: {exc}")

    # ── realism helpers ─────────────────────────────────────────────────────
    def browser_info(self) -> dict:
        from .browser import browser_support
        cfg = self.profile.transports["clearnet"]
        ok, detail = browser_support()
        if not ok:
            from . import systembrowser
            if systembrowser.usable():             # no Playwright: Chromium through its own ChromeDriver
                ok, detail = systembrowser.support()
        active = cfg.browser == "on" or (cfg.browser == "auto" and ok)
        info = {"setting": cfg.browser, "available": ok, "detail": detail,
                "active": bool(active and ok), "visible": cfg.browser_visible, "vpn": bool(self.vpn)}
        tr = getattr(self, "_browser_tr", None) if self.running else None
        if tr is not None:                     # what is really running, not just the first browser found on disk
            from .browser import browser_summary, describe_transport
            now = describe_transport(tr)
            if getattr(self, "_mine_skipped", "") and not now.get("note"):
                now["note"] = f"your Firefox isn't used: {self._mine_skipped}"
            info["now"] = now
            info["summary"] = browser_summary(now)
            info["active"] = bool(now["engines"])
        return info

    def _tor_lane_transport(self, stop: threading.Event):
        """The Tor lane's browser: the real Tor Browser through this app's Tor, or None (the plain lane is used)."""
        cfg = self._tor_cfg()
        if not (cfg.enabled and cfg.onion and cfg.onion_browser):
            return None
        from . import torlane
        ok, why = torlane.support()
        if not ok and self._install_for_onion_visits():
            self.log.info("browser", "Tor Browser is being installed for onion visits. The plain lane is used until it is ready.")
        elif not ok:
            self.log.info("browser", f"Onion sites will be visited with the plain lane: {why}.")
            return None
        import os as _os
        headless = not (self.profile.transports["clearnet"].browser_visible or
                        sys.platform in ("win32", "darwin") or bool(_os.environ.get("DISPLAY")))
        return torlane.TorBrowserTransport(
            socks=cfg.socks, control=cfg.control, identities_per_circuit=cfg.identities_per_circuit,
            control_password=cfg.control_password, share_browser=bool(cfg.share_browser), headless=headless,
            stop_event=stop, scale=lambda: self.profile.realtime_scale,
            on_event=lambda lvl, msg: self.log.add(lvl, "browser", msg))

    def _clearnet_transport(self, stop: threading.Event):
        """The clearnet lane's browser. With browser_engine "plugin", visits go through the Firefox
        plugin (your real Firefox) and the usual browser is only the fallback for a visit the plugin
        does not answer; anything else returns the usual browser directly."""
        cfg = self.profile.transports["clearnet"]
        inner = self._browser_transport_inner(stop)
        if cfg.browser_engine != "plugin" or inner is None or self.vpn:
            return inner
        from .plugin_transport import PluginTransport
        self.log.info("browser", "Browser visits go through the Firefox plugin (your real Firefox); "
                                 "Playwright is the fallback when the plugin is not connected.")
        return PluginTransport(self, fallback=inner, stop_event=stop,
                               on_event=lambda lvl, msg: self.log.add(lvl, "browser", msg))

    def _browser_transport_inner(self, stop: threading.Event):
        cfg = self.profile.transports["clearnet"]
        self._mine_skipped = ""
        if cfg.browser == "off":
            return None
        if self.vpn and cfg.browser_engine == "plugin":
            self._mine_skipped = "the paired browser runs outside the VPN"
            self.log.info("browser", "The paired browser runs outside the VPN. Using the built-in browser instead.")
            return self._own_browsers_transport(stop)
        if cfg.browser_engine in ("mine", "plugin"):      # your own Firefox, on a copy of your settings and add-ons
            # ("plugin" lands here too: the plugin is the visit path, and this — your Firefox, else the
            # app's own browsers — is the fallback for a visit the plugin does not answer.)
            from . import realfirefox as RF
            ok, why = RF.support(cfg.firefox_path)
            if ok:
                from . import useragents as _ua
                _ua.set_firefox_engine(None)
                self.log.info("browser", "Browsing with your own Firefox, on a private copy of your settings, add-ons and "
                                         "bookmarks (no logins, cookies or history).")
                try:
                    deny = self.feeds.malware_hosts() or None
                except Exception:
                    deny = None
                rf = RF.RealFirefoxTransport(
                    firefox=why, profile=RF.default_profile(), proxy=cfg.proxy, headless=cfg.browser_window == "hidden",
                    offscreen=cfg.browser_window == "offscreen", deny_hosts=deny, screen=self.your_screen,
                    stop_event=stop, scale=lambda: self.profile.realtime_scale, cookie_hours=cfg.cookie_hours,
                    on_event=lambda lvl, msg: self.log.add(lvl, "browser", msg),
                    alt_factory=lambda: self._own_browsers_transport(stop))
                rf.silent = bool(self.profile.extras.adult or self.profile.extras.act_watching)
                return rf
            self._mine_skipped = why
            self.log.info("browser", f"Using the app's own browsers instead of your Firefox: {why}.")
            if why.startswith("the 'selenium' package") and not getattr(sys, "frozen", False):
                self.installer.ensure("selenium", self._after_install)       # then your own Firefox can be used
        return self._own_browsers_transport(stop)

    def _own_browsers_transport(self, stop: threading.Event, *, member_id="", profile=None):
        """Use a fresh browser per named person. Only the primary can use a personal Firefox or plugin."""
        profile = profile or self.profile
        cfg = profile.transports["clearnet"]
        info = self.browser_info()
        from .browser import BrowserTransport, MixedBrowserTransport, find_playwright_firefox, playwright_problem
        no_playwright = playwright_problem()
        if no_playwright and info["active"]:
            return self._system_browser_transport(stop, no_playwright, profile=profile, member_id=member_id)
        ff_only = (not info["active"] and info["detail"].startswith("No Chrome, Edge") and cfg.browser != "off"
                   and bool(find_playwright_firefox()))
        if not info["active"] and not ff_only:
            if info["detail"].startswith("No Chrome, Edge"):
                self.installer.ensure("chromium", self._after_install)       # no browser at all: fetch Playwright's
            if cfg.browser == "on":
                self.log.warn("browser", f"Real-browser mode is on but unavailable: {info['detail']}. "
                                         "Fetching pages without a browser (still HTTPS) instead until a browser is installed.")
            return None
        mix = cfg.browser_engine in ("mix", "mine", "plugin") and not ff_only
        engine = "chromium" if mix else self._browser_engine(profile)
        import os as _os
        wayland = bool(_os.environ.get("WAYLAND_DISPLAY")) or _os.environ.get("XDG_SESSION_TYPE") == "wayland"
        has_display = sys.platform in ("win32", "darwin") or bool(_os.environ.get("DISPLAY"))
        offscreen = cfg.browser_window == "offscreen" and has_display and not wayland
        if cfg.browser_window == "offscreen" and not offscreen:     # Wayland won't let a window sit off-screen
            self.log.info("browser", "An off-screen window isn't possible on this system, so the noise browser "
                                     "runs hidden instead.")
        try:
            deny = self.feeds.malware_hosts() or None   # hosts spreading malware: refused inside the noise browser
        except Exception:
            deny = None

        def make(eng: str):
            bt = BrowserTransport(proxy=cfg.proxy, headless=not (cfg.browser_visible or offscreen),
                                  engine=eng, cookie_hours=cfg.cookie_hours, cookie_vary=cfg.cookie_vary,
                                  offscreen=offscreen and not cfg.browser_visible,
                                  executable=None if ff_only else info["detail"],
                                  low_data=profile.extras.low_data,
                                  stop_event=stop, scale=lambda: profile.realtime_scale,
                                  on_event=lambda lvl, msg: self.log.add(lvl, "browser", msg))
            bt.deny_hosts = deny
            bt.silent = bool(profile.extras.adult or profile.extras.act_watching)
            bt.member_id = member_id
            return bt
        if ff_only:                                   # no Chromium-family browser here, but the app's Firefox is
            from . import useragents as _ua1
            if not member_id:
                _ua1.set_firefox_engine(True)
            self.log.info("browser", "No Chrome, Edge or Chromium here: the noise browser is the app's own Firefox.")
            return make("firefox")
        if not mix:
            from . import useragents as _ua0
            if not member_id:
                _ua0.set_firefox_engine(None)
            return make(engine)
        ff = make("firefox") if find_playwright_firefox() else None
        from . import useragents as _ua
        if not member_id:
            _ua.set_firefox_engine(ff is not None)          # only the primary sets the shared engine availability
        if ff is None:
            self.installer.ensure("firefox", self._after_install)            # the mix wants a second browser: fetch it
        from .browser import chromium_name
        self.log.info("browser", "Mixing the app's own browsers: Firefox and " + chromium_name(info["detail"]) + "." if ff else
                      "The app's own browsers: " + chromium_name(info["detail"]) + " only for now (Firefox for the noise "
                      "browser is being installed; it joins the mix when it is ready).")
        # Which browser an identity gets follows its user agent (see MixedBrowserTransport):
        # your own browser leads the mix because most identities draw your own user agent
        # (useragents.UaChooser, 60–85% of them, re-drawn every run).
        return MixedBrowserTransport(make("chromium"), ff)

    def _system_browser_transport(self, stop: threading.Event, why: str, *, profile=None, member_id=""):
        """Chromium through its ChromeDriver, where Playwright can't be used (a copy installed from a distribution)."""
        from . import useragents as _ua
        from .systembrowser import SystemBrowserTransport, support
        profile = profile or self.profile
        cfg = profile.transports["clearnet"]
        if not member_id:
            _ua.set_firefox_engine(False)                   # nobody claims to be Firefox: this browser is Chromium
        try:
            deny = self.feeds.malware_hosts() or None
        except Exception:
            deny = None
        t = SystemBrowserTransport(
            support()[1], deny_hosts=deny, low_data=profile.extras.low_data, proxy=cfg.proxy,
            headless=not cfg.browser_visible, stop_event=stop, scale=lambda: self.profile.realtime_scale,
            cookie_hours=cfg.cookie_hours, on_event=lambda lvl, msg: self.log.add(lvl, "browser", msg))
        t.silent = bool(profile.extras.adult or profile.extras.act_watching)
        self.log.info("browser", f"Browsing with {t.label} through ChromeDriver. {why}.")
        return t

    def _plain_transport(self, proxy=None):
        """The plain lane: curl_cffi when it is installed, so the visit's TLS handshake and
        HTTP/2 settings are a real browser's instead of Python's. When curl_cffi is not
        installed there is no plain lane at all — page visits go through the browser lane
        only, instead of going out with a handshake that gives them away. (Install it with
        `pip install curl-cffi` and the plain lane comes back on the next start.)
        `proxy` overrides the clearnet proxy — the packet shaper passes its local proxy URL
        here when shaping is on, so the plain lane is shaped and still shakes hands like a
        real browser; without it the profile's clearnet proxy is used."""
        from .transports import curl_cffi_available
        if not curl_cffi_available():
            self.log.warn("browser", "The plain lane is off: it needs the 'curl-cffi' package to look like a "
                                    "real browser, and it is not installed. Page visits go through the browser "
                                    "lane only until it is installed (`pip install curl-cffi`).")
            return None
        from .transports import CurlCffiTransport
        return CurlCffiTransport(proxy=proxy if proxy is not None else self.profile.transports["clearnet"].proxy)

    def _interest_share(self, profile=None) -> float:
        ex = (profile or self.profile).extras
        return ex.persona_share if ex.persona else ex.interest_share

    def _interests(self, profile=None):
        ex = (profile or self.profile).extras
        if ex.persona:                            # a persona takes priority over rotating interests
            import random as _r
            from .interests import Persona
            return Persona(_r.Random(), ex.persona)
        if not ex.interests:
            return None
        import random as _r
        from .interests import Interests
        return Interests(_r.Random(), ex.interest_list, ex.interest_active, ex.interest_rotate_days, ex.interest_salt,
                         custom=ex.custom_interests)

    def _browser_engine(self, profile=None) -> str:
        """auto = match your own browser: Firefox if your user agent is Firefox and Playwright's
        Firefox is installed; otherwise Chromium."""
        from .browser import find_playwright_firefox
        profile = profile or self.profile
        want = profile.transports["clearnet"].browser_engine
        if want == "auto":
            want = "firefox" if "Firefox/" in profile.identity.own_ua else "chromium"
        if want == "firefox" and not find_playwright_firefox():
            self.installer.ensure("firefox", self._after_install)
            self.log.warn("browser", "Firefox engine wanted, but Playwright's Firefox isn't installed: installing it now. "
                                     "Using Chromium until then.")
            return "chromium"
        return want

    def _query_source(self, words, profile=None):
        import random as _r
        profile = profile or self.profile
        q = profile.queries
        qs = QuerySource(_r.Random(), self.feeds, QueryConfig(q.live, q.dataset, q.builtin, q.words), words)
        qs.interests, qs.interest_share = self._interests(profile), self._interest_share(profile)
        ex = profile.extras
        if ex.cover_topics:
            from .cover import CoverTopics
            from .interests import real_queries
            pools = [x for k, v in qs._pools().items() if k != "words" for x in v]
            pools += [x for t in ("Data science",) for x in real_queries(t)]
            cover = CoverTopics(_r.Random(), ex.cover_topics, pools)
            if cover.skipped:
                self.log.warn("settings", "Cover topics skipped (the noise never searches words like these): "
                                          + ", ".join(cover.skipped))
            if cover:
                qs.cover, qs.cover_share = cover, ex.cover_share
        return qs

    def _start_feed_timer(self) -> None:
        """Only if the user opted in: re-fetch sources when they are ~3 months old."""
        with self._lock:
            if self._feed_timer_started or not self.app.get("auto_refresh_sources"):
                return
            self._feed_timer_started = True

        def loop():
            while self.app.get("auto_refresh_sources"):     # switching it off in Settings ends the timer
                self.feeds.refresh_async()
                time.sleep(about(1800))
            self._feed_timer_started = False
        threading.Thread(target=loop, daemon=True, name="feed-timer").start()

    def refresh_feeds(self) -> None:
        self.feeds.refresh_async(force=True)

    def refresh_feed(self, name: str) -> dict:
        """Download one list now and wait for it (the button beside it in Health). Raises when it did not work."""
        if name not in self.feeds.fetchers:
            raise ConfigError(f"there is no source called {name!r}")
        if self.feeds.refreshing:
            raise ConfigError("The sources are already being refreshed. Try again in a moment.")
        self.feeds.refresh(force=True, only=[name])
        if name in self.feeds.errors:
            raise ConfigError(f"The list could not be downloaded: {self.feeds.errors[name]}")
        return next(s for s in self.feeds.status() if s["name"] == name)

    # ── run control ─────────────────────────────────────────────────────────
    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, reason: str = "you pressed Start") -> None:
        if self.vpn and not self._check_vpn():
            raise ConfigError("The VPN is not ready. Check the VPN service and its firewall.")
        old = self._thread
        if old is not None and old.is_alive() and self._stop.is_set():
            # Wait outside the lock: stopping needs it to set the event, and the dashboard reads state through it
            # too — holding it here would stall both for the whole wait.
            old.join(timeout=15)             # a run that is still shutting down: let it finish first
            if old.is_alive():
                raise ConfigError("The previous run is still shutting down; try again in a moment.")
        with self._lock:
            if self.running:
                return
            self._stop = threading.Event()
            self._learn_own_ua()
            prof = self.profile
            active = next((e.wordlist for e in prof.engines.values() if e.enabled and e.wordlist), None)
            words = load_wordlist(active)
            tm = None
            if self._tor_cfg().enabled:
                tm = self.tor_manager()
                if not (self.sidecar and getattr(self, "tor_user_stopped", False)):
                    tm.start()  # reconnecting the VPN must not undo an explicit Stop Tor
            self._start_feed_timer()
            from . import browser as _bw
            _bw.MULTI_TAB = bool(getattr(prof.extras, "multi_tab", True))
            people = {m["id"]: members.member_profile(prof, m) for m in prof.members if m["enabled"]}
            shaped = None
            if people and any(p.traffic.plain > 0 for p in (prof, *people.values())):
                shaped = self._start_packet_shaper(prof)
            prev = self.runner
            runner = None
            try:
                runner = self._make_runner(prof, words, tm, shaped=shaped, shared=bool(people))
                for key, person in people.items():
                    child = self._make_runner(person, words, tm, key, shaped, shared=True)
                    runner.members[key] = child
                    child.primary = runner
            except Exception:
                for r in members.runners(runner):
                    r.close()
                self._stop_packet_shaper()
                raise
            keep_s = float(self.app.get("log_keep_days", 7) or 0) * 86400
            clearing = self.app.get("clear_logs_on_restart", True)     # Settings → General (on by default)
            if clearing and not keep_s:
                self.log.clear()
                self.log_epoch = getattr(self, "log_epoch", 0) + 1
            elif clearing:
                self.log.clear_older(keep_s)                     # only what is older than the days kept
            if prev is not None:                  # same day, same session, same Tor: see Runner.carry_over
                runner.carry_over(prev)
                if not clearing:
                    runner.hit_log.extend(prev.hit_log)
                elif keep_s:
                    cut = time.time() - keep_s
                    runner.hit_log.extend(h for h in prev.hit_log if h.get("ts", 0) >= cut)
            self.runner = runner
            self._thread = threading.Thread(target=self._run_loop, args=(runner,), daemon=True,
                                            name="legalprivacy-runner")
            self._thread.start()
            self.wanted_running = True
            self.accounts.start()                 # idle unless an account is signed in AND switched on
            self._note_start(reason)
            self._running_dict = profile_to_dict(prof)
            self._applied_at = time.time()
            self.log.info("app", f"Started ({reason}): lanes = " + ", ".join(
                f"{l.name}[{'/'.join(l.engines)}]" for l in runner.lanes))

    def _make_runner(self, prof, words, tm, key="", shaped=None, shared=False) -> Runner:
        """One person's planner, identities, sessions, domains and search mix. No extra app or relay."""
        stop = self._stop

        def gate() -> bool:
            if not tm.ready:
                return False
            lane = next((l for l in lanes if l.name == "tor"), None)
            if lane is not None and (lane.transport.socks_host != tm.socks_host or lane.transport.socks_port != tm.socks_port or
                                     lane.transport.control != tm.control_addr):
                lane.transport.set_endpoint(tm.socks_addr, tm.control_addr, tm.cookie_path)
            return True

        cfg = prof.transports["clearnet"]
        if key:
            browser = None
            if cfg.enabled and cfg.browser != "off":
                browser = self._own_browsers_transport(stop, member_id=key, profile=prof)
            # Apply the installed-version policy to this runtime copy, not another person's saved identity.
            ident = prof.identity
            if ident.own_ua and ident.ua_refresh == "installed":
                from .useragents import refreshed_ua
                exe = self._own_firefox() if "Firefox/" in ident.own_ua else self.browser_info().get("detail", "")
                if exe and Path(exe).is_file():
                    ident.own_ua = refreshed_ua(ident.own_ua, exe)
        else:
            browser = self._browser_tr = self._clearnet_transport(stop)
            if browser is not None:
                from .browser import browser_summary, describe_transport
                self.log.info("browser", "Noise browser: " + browser_summary(describe_transport(browser)))
        plain = None
        if browser is not None and prof.traffic.plain > 0:
            if not shared:
                shaped = self._start_packet_shaper(prof)
            plain = self._plain_transport(proxy=shaped or cfg.proxy)
        lanes = build_lanes(prof, words, tor_gate=gate if tm else None, clearnet_transport=browser,
                            plain_transport=plain, tor_transport=self._tor_lane_transport(stop))
        if self.sidecar and tm:
            for lane in lanes:
                if lane.name == "tor":
                    lane.transport.set_endpoint(tm.socks_addr, None)
        if not lanes:
            raise ConfigError("Nothing to run: enable clearnet noise or Tor/onion noise in Settings.")
        runner = Runner(profile=prof, lanes=lanes, wordlist=words, log=self.log,
                        stop_event=stop, sleep_fn=stop.wait,
                        queries=self._query_source(words, prof), domains=self._domain_pool(random, prof),
                        rate=self._planner(prof), dns_plan=self._fresh_dns_plan(), guard=self._oracle_guard(),
                        mix=True, side_streams=("dns",) if key else ("dns", "packages", "files"))
        try:
            runner.deny_hosts = self.feeds.malware_hosts() or set()
        except Exception:
            pass
        if not key:  # One Tor client: one recovery ladder. All members report successful visits to keep-alive.
            runner.on_tor_trouble = self._tor_trouble
            runner.searches_elsewhere = self.extension_handles_searches
            runner.mix_hold_until = float(self.app.get("mix_hold_until", 0) or 0)
        return runner

    # ── is what runs what you saved? ───────────────────────────────────────
    @staticmethod
    def _fingerprint(prof) -> str:
        flat = {k: v for k, v in Controller._flat(profile_to_dict(prof)).items()
                if not k.endswith(".own_ua")}          # learned from your browser at start, not a setting you chose
        return hashlib.sha256(json.dumps(flat, sort_keys=True, default=str).encode()).hexdigest()[:8]

    @staticmethod
    def _flat(d, pre="") -> dict:
        out = {}
        for k, v in (d or {}).items():
            key = f"{pre}{k}"
            if isinstance(v, dict):
                out.update(Controller._flat(v, key + "."))
            else:
                out[key] = v
        return out

    _PRIVATE = ("password", "bridge", "token", "seed", "sites", "weights", "account", "custom", "pin", "members")

    def _settings_diff(self, old: dict | None, new: dict) -> list[str]:
        a, b = self._flat(old or {}), self._flat(new)
        out = []
        for k in sorted(set(a) | set(b)):
            if k.endswith(".own_ua"):
                continue
            if a.get(k) != b.get(k):
                if any(w in k.lower() for w in self._PRIVATE):
                    out.append(f"{k} changed")
                else:
                    out.append(f"{k}: {a.get(k)} → {b.get(k)}")
        return out

    def settings_status(self) -> dict:
        """Whether the running noise uses exactly the settings that are saved."""
        r = self.runner
        run_fp = self._fingerprint(r.profile) if r is not None and self.running else None
        saved_fp = self._fingerprint(self.profile)
        return {"running": bool(run_fp), "in_effect": run_fp == saved_fp if run_fp else None,
                "saved": saved_fp, "running_fp": run_fp, "applied_at": getattr(self, "_applied_at", None)}

    def _note_start(self, reason: str) -> None:
        """Keep the last minute of starts; say so in the log when noise keeps being (re)started."""
        now = time.time()
        recent = [(t, r) for t, r in getattr(self, "_starts", []) if now - t < 60] + [(now, reason)]
        self._starts = recent
        if len(recent) >= 5:
            why = ", ".join(sorted({r for _, r in recent}))
            self.log.warn("app", f"Noise was started {len(recent)} times in the last minute (reasons: {why}). "
                                 "If you did not expect this, note which reason it is.")

    def reapply(self) -> None:
        """Make the running noise pick up settings that were just saved: rebuild it in place.
        Tor stays connected, the log is kept, and a paused noise stays paused."""
        lock = self.__dict__.setdefault("_apply_lock", threading.Lock())
        with lock:
            if not self.running:
                return
            paused = self.runner is not None and self.runner.paused is True
            before = getattr(self, "_running_dict", None)
            keep = self.app.get("clear_logs_on_restart", True)
            self.app["clear_logs_on_restart"] = False
            try:
                self.stop()
                self.start(reason="settings applied")
                if paused:
                    self.pause(True)
            finally:
                self.app["clear_logs_on_restart"] = keep
            changes = self._settings_diff(before, getattr(self, "_running_dict", {}))
            st = self.settings_status()
            if st["in_effect"]:
                shown = "; ".join(changes[:8]) + (f"; and {len(changes) - 8} more" if len(changes) > 8 else "")
                self.log.info("app", f"Applied live and verified (settings fingerprint {st['saved']}): "
                                     f"{shown or 'no setting had changed'}.")
            else:
                self.log.warn("app", "Applied, but the running settings do not match the saved ones "
                                     f"(running {st['running_fp']}, saved {st['saved']}). Press Stop: it starts again on them 3 seconds later.")

    # ── Panic: stop now, and (optionally) leave nothing behind ───────────────
    def panic(self, level: str = "soft") -> dict:
        """soft: stop the noise. medium: + clear the log and noise-browser cookies.
        hard: + stop Tor and delete everything legalPrivacy recorded (Proof data, cookies, logs).
        Your settings (profile) are never deleted."""
        import shutil
        from .paths import app_dir
        if level not in ("soft", "medium", "hard"):
            raise ConfigError("panic level must be soft, medium or hard")
        done = []
        from .keepalive import PAUSE_SECONDS
        self.resume_at = time.time() + PAUSE_SECONDS + 5      # the wiping below can take a few seconds
        if self.running:
            self.stop()
            done.append("noise stopped")
        else:
            done.append("noise was already stopped")
        if self.relay.running or (self.sidecar and self.relay.spec):
            self.relay.stop()
            done.append("relay stopped")
        if any(m.running for m in self.remote.machines.values()):
            self.remote.stop_all()
            done.append("remote machines stopped")
        if level in ("medium", "hard"):
            self.log.clear()
            done.append("log cleared")
            self.history.clear()
            done.append("graph history cleared")
            for runner in self._people():
                runner.forget_history()  # a late visit must not recreate the file or the activity counters
            try:
                self.traffic.delete()
                done.append("saved traffic history deleted")
            except OSError as exc:
                done.append(f"saved traffic history could NOT be deleted ({exc}): delete {self.traffic.path} yourself")
            shutil.rmtree(app_dir() / "browser", ignore_errors=True)
            (app_dir() / "fingerprint.json").unlink(missing_ok=True)
            done.append("noise-browser cookies and fingerprint seed deleted")
            self.accounts.forget_all()
            done.append("signed-in account sessions deleted (you will need to sign in again)")
        if level == "hard":
            if self.tor and self.tor.state not in ("stopped",):
                self.tor.stop()
                done.append("Tor stopped")
            try:
                self.observer.stop()
            except Exception:
                pass
            try:
                gone = self.av.wipe()
                if gone:
                    done.append("antivirus results and quarantine deleted (signature files and your own files stay)")
            except Exception:
                pass
            for name in ("observe.json", "har.json"):
                try:
                    (app_dir() / name).unlink()
                except OSError:
                    pass
            try:
                wipe_old_log_files()
            except Exception:
                pass
            done.append("Proof data and log files deleted")
            if self.relay.wipe_data():            # only after the relay is stopped (above)
                done.append("relay data deleted (a new relay would get a new identity)")
            else:
                done.append("relay data kept because the relay would not stop")
        self.resume_at = time.time() + PAUSE_SECONDS
        self._resume_later()
        done.append(f"the noise starts again in {PAUSE_SECONDS} seconds (only quitting the app ends it)")
        self.log.info("app", f"Panic ({level}): " + ", ".join(done) + ".")
        return {"level": level, "done": done}

    # ── optional signed-in accounts ─────────────────────────────────────────
    def accounts_action(self, action: str, provider: str) -> dict:
        from .accounts import AccountError
        try:
            if action == "signin":
                return self.accounts.begin_signin(provider)
            if action == "forget":
                self.accounts.forget(provider)
            elif action == "resume":
                self.accounts.resume(provider)
            else:
                raise ConfigError("unknown accounts action")
        except AccountError as exc:
            raise ConfigError(str(exc)) from exc
        return {"ok": True}

    # ── optional antivirus (ClamAV), offline-first: see av.py ────────────────
    def av_state(self, redetect: bool = False) -> dict:
        return self.av.state(redetect)

    def av_action(self, action: str, body: dict) -> dict:
        from .av import AvError
        av = self.av
        try:
            if action == "scan":
                av.start_scan(body.get("paths"))
            elif action == "stop":
                av.stop()
            elif action == "update":
                av.start_update(confirmed=body.get("confirmed") is True)
            elif action == "import":
                av.start_import(body.get("paths"))
            elif action == "selftest":
                av.start_selftest()
            elif action == "quarantine":
                av.quarantine(str(body.get("path", "")))
            elif action == "restore":
                av.restore(str(body.get("id", "")))
            elif action == "delete":
                av.delete_quarantined(str(body.get("id", "")))
            elif action == "detect":
                pass
            elif action == "probe":
                from .av import get_isolation
                get_isolation(force=True)
            else:
                raise ConfigError("unknown antivirus action")
        except AvError as exc:
            raise ConfigError(str(exc)) from exc
        return av.state(redetect=action in ("detect", "probe"))

    def leak_runner(self):
        from .leakcheck import LeakRunner
        if not hasattr(self, "_leak"):
            self._leak = LeakRunner(self)
        return self._leak

    def _run_loop(self, primary: Runner) -> None:
        def run(runner):
            try:
                runner.run_forever()
            except Exception as exc:
                self.log.error("scheduler", f"Runner crashed ({runner.profile.name}): {exc!r}")
                runner.close()
            finally:
                # If any supervisor fails, drain all its siblings before the watchdog restarts the group.
                primary.stop_event.set()

        threads = []
        try:
            for child in primary.members.values():
                thread = threading.Thread(target=run, args=(child,), daemon=True, name="household-member")
                thread.start()
                threads.append(thread)
            run(primary)
        finally:
            primary.stop_event.set()
            for thread in threads:
                thread.join()
            for key in primary.members.keys() - {m["id"] for m in self.profile.members}:
                self._clear_member_cookies(key)

    def _spray_active(self) -> bool:
        """One stream for the whole household. Check local time even if the hourly plan hasn't rolled over yet."""
        if not self.running:
            return False
        hour = time.localtime().tm_hour
        return any(not r._stopped() and not r.paused and r._active_hour(hour) and not r._data_capped()
                   for r in self._people())

    def _spray_resolvers(self) -> list[str]:
        """Where Spray and Pray sends: this computer's own resolvers in "your normal DNS" mode, otherwise the secure resolvers
        (the ones that can do DNS over TLS when encryption is on)."""
        from . import dnsplan
        from .engines import DNS_OPTIONS, DOT_HOSTS
        dns = self.profile.dns
        if dns.mode == "system":
            return dnsplan.system_resolvers()
        ips = [r["ip"] for r in dns.resolvers if r.get("enabled", True) and r.get("ip")] or ["9.9.9.9"]
        if self.profile.extras.geoban:
            from . import geoban
            ips = [i for i in ips if not geoban.shared().contains(i)] or ["9.9.9.9"]
        if DNS_OPTIONS["encrypted"]:
            ips = [i for i in ips if i in DOT_HOSTS] or list(DOT_HOSTS)
        return ips

    def _after_install(self, ok: bool) -> None:
        """A browser or package was just installed: restart the noise once so it is used."""
        if ok and self.running and self.wanted_running:
            try:
                self.restart_for_keepalive()
            except Exception as exc:
                self.log.warn("browser", f"Could not restart after the install: {exc}")

    def _check_vpn(self) -> bool:
        """Check the local VPN health endpoint. The namespace firewall covers in-flight visits and other tools."""
        if not self.vpn:
            return True
        ready = self.vpn.ready()
        if ready != self.vpn_ready:
            self.vpn_ready = ready
            if ready:
                self.log.info("app", "VPN reconnected. The noise can resume.")
            else:
                self.log.warn("app", "VPN unavailable. Stopping the noise until it reconnects.")
        if not ready and self.running:
            self.stop()
        return ready

    def start_keepalive(self) -> None:
        """Run the watchdog (keepalive.py) for as long as the app is open. Front ends call this once, via start_services."""
        if self._keepalive_thread is not None and self._keepalive_thread.is_alive():
            return
        from .keepalive import TICK_SECONDS

        def _loop() -> None:
            while True:
                time.sleep(TICK_SECONDS)
                try:
                    if self._check_vpn():
                        self._keepalive.tick()
                except Exception as exc:
                    self.log.warn("app", f"Keep-alive check failed: {exc!r}")
        self._keepalive_thread = threading.Thread(target=_loop, daemon=True, name="keep-alive")
        self._keepalive_thread.start()
        if self._tor_fast_thread is None or not self._tor_fast_thread.is_alive():
            from . import torfast
            gate = threading.Event()
            self._tor_fast_thread = threading.Thread(
                target=torfast.run, name="tor-fast", daemon=True,
                args=(self._tor_fast, lambda: False, lambda secs: gate.wait(secs), self._tor_fast_check, self._tor_fast_act))
            self._tor_fast_thread.start()

    def _resume_later(self) -> None:
        """End the 3-second Stop or Pause you asked for (the watchdog does the same if this timer is missed)."""
        from .keepalive import PAUSE_SECONDS
        until = self.resume_at

        def _go() -> None:
            if self.resume_at != until or not self.wanted_running:
                return                            # another Stop or Pause came in, or the app is quitting
            self.resume_at = 0.0
            try:
                if not self.running:
                    self.start(reason="your Stop is over (only quitting the app ends the noise)")
                elif self.runner and self.runner.paused is True:
                    self.runner.paused = False
                    self.log.info("app", "Pause over: carrying on (only quitting the app ends the noise).")
            except Exception as exc:
                self.log.warn("app", f"Could not start the noise again: {exc}. The watchdog keeps trying.")
        t = threading.Timer(PAUSE_SECONDS, _go)
        t.daemon = True
        t.start()

    def user_stop(self) -> dict:
        """The Stop button: a short break. The noise stops, then starts again by itself 3 seconds later.
        Only quitting the app ends it."""
        from .keepalive import PAUSE_SECONDS
        self.wanted_running = True
        self.resume_at = time.time() + PAUSE_SECONDS
        self.stop()
        self.log.info("app", f"Stopped for {PAUSE_SECONDS} seconds; it starts again by itself. "
                             "Only quitting the app ends the noise.")
        self._resume_later()
        return {"note": f"Stopped for {PAUSE_SECONDS} seconds; it starts again by itself. Quit the app to end it."}

    def user_pause(self, paused: bool = True) -> dict:
        """The Pause button: 3 seconds, then it carries on by itself. Resume ends it at once."""
        from .keepalive import PAUSE_SECONDS
        if not paused:
            self.resume_at = 0.0
            self.pause(False)
            return {"note": "Carrying on."}
        self.resume_at = time.time() + PAUSE_SECONDS
        self.pause(True)
        self._resume_later()
        return {"note": f"Paused for {PAUSE_SECONDS} seconds; it carries on by itself. Quit the app to end the noise."}

    def keep_running(self) -> None:
        """At launch: the noise is always wanted (Start is always pressed). If it cannot start yet, the watchdog keeps trying."""
        self.wanted_running = True
        try:
            self.start(reason="the app opened")
        except Exception as exc:
            self.log.warn("app", f"Could not start the noise yet: {exc}. Trying again by itself.")

    def restart_for_keepalive(self) -> None:
        """Stop and start the noise again (the keep-alive watchdog's way of freeing a stuck run), staying 'wanted'."""
        self.stop()
        self.start(reason="it looked stuck (keep-alive)")

    def tor_probe(self, ready_wait: float = 120.0, why: str = "automatic keep-alive check") -> bool:
        """Load one onion page through Tor right now (the keep-alive ladder's check; it ignores the pacing and the
        budgets). The page is drawn at random from the built-in onion sites (plain-http ones, none that is resting), so
        the check makes no pattern of its own; if that site does not answer, one other is tried, so a single site that
        is down is not taken for Tor being down. It goes out with Tor Browser's headers and its own login (own
        circuit), is listed in Requests, and the log says it was an automatic check. True if a page answered;
        onion-to-onion redirects are followed, anything that leaves the onion network is refused, as in the lane."""
        tm = self.tor
        if tm is None:
            return False
        end = time.time() + ready_wait
        while not tm.ready and time.time() < end:        # a restart is under way: wait for Tor
            time.sleep(2)
        if not tm.ready:
            return False
        sites = self._probe_sites()
        for name, url in sites[:2]:
            ok, status, ms, err = self._probe_one(tm, url)
            self._list_check(url, ok, status, ms, err, "keep-alive check" if why.startswith("automatic") else why)
            if ok:
                self.log.info("tor", f"Tor check ({why}): {name} loaded through Tor ({status}, {ms / 1000:.1f} s).")
                return True
            self.log.info("tor", f"Tor check ({why}): {name} did not load ({err or status}).")
        return False

    # famously reliable onion sites, asked first by a check (DuckDuckGo over plain http, like the rest of the check)
    _PROBE_FIRST = ("DuckDuckGo", "Tor Project", "Tor Project Support", "Tor Project Community")

    def _probe_sites(self) -> list[tuple[str, str]]:
        """Built-in onion sites for a check: DuckDuckGo and the Tor Project (the most reliable) first in random order,
        then the other plain-http ones (none that the noise is resting because it kept failing)."""
        r = getattr(self, "runner", None)
        try:
            dead = r._dead_sites() if r is not None else {}
        except Exception:
            dead = {}
        now = time.time()
        import urllib.parse as up
        out = [(n, u) for n, u in BUILTIN_ONION_SEEDS
               if u.startswith("http://") and dead.get(up.urlparse(u).hostname or "", (0, 0.0))[1] <= now
               and n not in self._PROBE_FIRST]
        random.shuffle(out)
        # The sites with the best uptime go first, so a check that fails means Tor, not a small site being down.
        first = [(n, "http://" + u.split("://", 1)[1]) for n, u in BUILTIN_ONION_SEEDS if n in self._PROBE_FIRST]
        random.shuffle(first)
        out = first + out
        return out or [("Tor Project", "http://2gzyxa5ihm7nsggfxnu52rck2vv4rvmdlkiu3zzui5du4xyclen53wid.onion/")]

    def _probe_one(self, tm, url: str) -> tuple[bool, int | None, int, str | None]:
        """One onion page through Tor, the way Tor Browser asks for it: (ok, status, milliseconds, error)."""
        import urllib.parse as up

        import requests

        from .onion import is_banned_onion, is_onion_url
        from .transports import tor_request_kwargs
        kw = tor_request_kwargs(tm.socks_addr)                                     # its own circuit, Tor Browser's headers
        t0 = time.time()
        try:
            for _hop in range(4):
                r = requests.get(url, timeout=45, allow_redirects=False, **kw)
                if 300 <= r.status_code < 400 and r.headers.get("Location"):
                    url = up.urljoin(url, r.headers["Location"])
                    if not is_onion_url(url) or is_banned_onion(url):
                        return False, r.status_code, int((time.time() - t0) * 1000), "it led off the onion network"
                    continue
                return r.status_code < 400, r.status_code, int((time.time() - t0) * 1000), None
            return False, None, int((time.time() - t0) * 1000), "too many redirects"
        except Exception as exc:
            return False, None, int((time.time() - t0) * 1000), str(exc)[:120]

    def _list_check(self, url: str, ok: bool, status, ms, err, note: str) -> None:
        """Put a check made outside the noise (keep-alive check, Test Tor) in Requests, so everything sent is listed."""
        r = getattr(self, "runner", None)
        if r is None:
            return
        try:
            r.adopt_hits([{"ts": time.time(), "lane": "tor", "engine": "check", "url": url, "status": status,
                           "ok": bool(ok), "error": err, "latency_ms": ms, "identity": None, "note": note,
                           "role": None, "detail": "Tor check", "on_page_s": 0}])
        except Exception:
            pass

    # ── fast recovery of a Tor whose SOCKS door fails right after it starts (torfast.py) ──
    def _tor_fast_check(self) -> tuple[bool, bool, str]:
        """(Tor is ready, it is healthy, why not): does the SOCKS door answer, does Tor have circuits, and are the noise's own
        onion visits failing on the door itself? Quick (a couple of seconds at most); never raises."""
        t = self.tor
        if t is None or not self._tor_cfg().enabled or getattr(self, "tor_user_stopped", False) or t.state != "ready":
            return False, True, ""
        from .torbrowser import socks_answers
        host, _, port = (t.socks_addr or "").rpartition(":")
        try:
            why = socks_answers(host or "127.0.0.1", int(port), timeout=self._tor_fast.greet_timeout)
        except (TypeError, ValueError):
            return True, True, ""
        if why:
            return True, False, why
        if not self.sidecar:  # only the VPN service has the real control socket
            try:
                from .torcontrol import TorControl
                with TorControl(t.control_host, t.control_port, t.control_password, t.cookie_path) as c:
                    if str(c.getinfo("status/circuit-established")).strip() == "0":
                        return True, False, "Tor has no working circuits"
            except Exception:
                pass                                     # cannot ask: do not blame Tor for that
        r = getattr(self, "runner", None)
        now = time.time()
        faults = [x for x in (getattr(r, "door_faults", None) or []) if now - x < self._tor_fast.door_window]
        if len(faults) >= self._tor_fast.door_need:
            return True, False, "the noise's onion visits cannot use Tor's SOCKS door"
        return True, True, ""

    def _tor_fast_act(self, step: str, why: str) -> None:
        """One step of the fast recovery: new circuits first, then (and again every ~45 s while it keeps failing) a different
        way of connecting. Said in the Tor log and kept for the Tor pill."""
        t, w, now = self.tor, self._tor_fast, time.time()
        if t is None:
            return
        managed = getattr(t, "mode", "") == "managed"
        if step == "rotate" and managed and not t.browser_open():
            before = t.bridge_mode
            way = t.change_bridge_type()
            names = lambda m: "a direct connection" if m == "off" else f"its {'saved' if m == 'custom' else m} bridges"   # noqa: E731
            text = (f"Tor's SOCKS door is still failing ({why}): stopping Tor, switching from {names(before)} to "
                    f"{names(way)} and starting it again.") if way != before else \
                   f"Tor's SOCKS door is still failing ({why}) and there is no other way to connect to try; starting Tor again."
            self.log.warn("tor", text)
            w.note_action(now, text)
            if way == before:
                t.restart()                              # only one way to connect: at least start Tor afresh
            self._reset_tor_lanes()
            return
        text = f"Tor's SOCKS door is failing right after it started ({why}): asking for new circuits now."
        self.log.warn("tor", text)
        w.note_action(now, text)
        self.new_identity(spare_browser=False)

    def _reset_tor_lanes(self) -> None:
        """Every Tor fix also gives the noise's Tor lane a fresh start: its hidden browser is closed (the next onion
        visit opens a new one) and its connections get a new login. A lane stuck on a hung browser or dead connections
        kept failing while Tor itself was fine; a test visit, which builds its own lane, worked at once."""
        people = members.runners(getattr(self, "runner", None))
        for ln in (lane for r in people for lane in getattr(r, "lanes", [])):
            if ln.name != "tor":
                continue
            try:
                fn = getattr(ln.transport, "reconnect", None)
                if fn is not None:
                    fn()
                    self.log.info("tor", "The Tor lane was given a fresh start (new browser, new connections).")
            except Exception as exc:
                self.log.warn("tor", f"Could not give the Tor lane a fresh start: {exc}")

    def _tor_trouble(self, level: int) -> None:
        """Many onion visits failed in a row. Level 1: ask Tor for fresh circuits. Level 2: restart Tor, if this app runs it.
        The noise itself carries on either way (a dead onion site is no reason to stop).

        Every call here IS a troubleshooting step (deliberate per-visit identity rotation, e.g. torlane's own "new
        identity" walk, never calls this) — so this is the one place that counts how often Tor actually needed help,
        for the health picture and to decide whether bridges should be turned on."""
        t = self.tor
        if t is None or getattr(self, "tor_user_stopped", False):
            return
        self._reset_tor_lanes()
        now = time.time()
        last_err = ""
        r = getattr(self, "runner", None)
        if r is not None:
            lane = next((ln for ln in getattr(r, "lanes", []) if ln.name == "tor"), None)
            last_err = (getattr(lane, "last_error", None) or "") if lane else ""
        managed_tor = getattr(t, "mode", "") == "managed"
        h = core.tor_health(getattr(self, "_tor_fix_times", []), now, last_err, managed_tor,
                            getattr(t, "bridge_mode", "off") == "off", getattr(t, "state", "ready") == "ready", level)
        self._tor_fix_times, level = h["fixes"], h["level"]
        if h["unhealthy"]:
            self.log.warn("tor", "Tor's health looks bad: it has needed fixing "
                                 f"{sum(1 for ts in h['fixes'] if now - ts < 600)} times in the last 10 "
                                 "minutes (not counting any identity rotation done on purpose).")
        if h["bridges"]:
            self.log.warn("tor", "Switching on built-in bridges: direct connections keep failing"
                                 + (" (can't reach introduction points)." if "introduction point" in last_err.lower() else "."))
            # This run only: what you chose (configured_bridge_mode) stays as it is. Changing it too made the next
            # tor_manager() call (Test Tor, any restart of the noise) see different settings, stop this Tor and start
            # one again without the bridges, so a Tor that needed bridges kept losing them.
            t.bridge_mode = "obfs4"
        tb_open = bool(getattr(t, "browser_open", lambda: False)())
        managed = getattr(t, "mode", "") == "managed"
        if level >= 2 and managed and tb_open:
            self.log.warn("tor", "Tor needs a restart to get the noise going again. A Tor Browser window is open on this "
                                 "Tor: its pages pause for a moment and carry on once Tor is back.")
        if level >= 2 and getattr(t, "mode", "") == "sidecar":
            # The service owns bridge recovery and Tor's data, not the dashboard.
            self.log.warn("tor", "Onion visits keep failing: restarting Tor inside the VPN service.")
            t.restart()
        elif level >= 3 and managed:
            way = t.switch_way()
            self.log.warn("tor", "Nothing else worked: Tor's saved state was deleted and it is starting again "
                                 + ("connecting directly." if way == "off" else f"through its {way} bridges."))
        elif level >= 2 and managed:
            self.log.warn("tor", "Onion visits keep failing: restarting Tor.")
            t.restart()
        else:
            self.log.warn("tor", "Many onion visits failed in a row: asking Tor for fresh circuits.")
            self.new_identity(reset_lanes=False)            # the lane was given its fresh start above

    def tor_change_bridge_type(self) -> str | None:
        """The hands-on fix, automatic: stop Tor, switch to a different type of bridges, start it again. Used just before
        the Tor alarm would go off. Only for a Tor this app runs. Returns the way chosen, or None if nothing was done."""
        t = self.tor
        if t is None or getattr(t, "mode", "") != "managed" or getattr(self, "tor_user_stopped", False):
            return None
        before = t.bridge_mode
        way = t.change_bridge_type()
        if way == before:
            return None
        names = lambda m: "a direct connection" if m == "off" else f"its {'saved' if m == 'custom' else m} bridges"   # noqa: E731
        self.log.warn("tor", f"Still no onion page: stopping Tor, switching from {names(before)} to {names(way)}, and "
                             "starting it again, as you would by hand.")
        self._reset_tor_lanes()
        return way

    def new_identity(self, spare_browser: bool = True, reset_lanes: bool = True) -> bool:
        """A new identity for the noise, always. Tor's NEWNYM signal is sent unless a Tor Browser window someone is
        using is open on this Tor (spare_browser); either way the noise's Tor lane gets new logins (so new circuits,
        Tor keeps different logins apart) and a new hidden browser with no cookies or history, so the noise never
        waits on anyone. Returns whether the NEWNYM signal itself went out."""
        t = self.tor
        sent = bool(t is not None and t.new_identity(spare_browser=spare_browser))
        if reset_lanes:
            self._reset_tor_lanes()
        if not sent and t is not None and spare_browser and getattr(t, "browser_open", lambda: False)():
            self.log.info("tor", "New identity for the noise: new logins and a new hidden browser, so its next "
                                 "connections use fresh circuits. A Tor Browser window is open on this Tor, so its "
                                 "tabs keep their own circuits.")
        return sent

    def export_troubleshooting_log(self, dest_dir: str | Path | None = None) -> Path:
        """Write the in-memory app log (never stored on disk otherwise) to one timestamped text file, for sharing when
        troubleshooting. Returns the exact path written. Delete it yourself when done (or call
        delete_troubleshooting_log), since it holds a record of this session's activity."""
        out_dir = Path(dest_dir) if dest_dir else (app_dir() / "troubleshooting")
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"legalprivacy-log-{time.strftime('%Y%m%d-%H%M%S')}.txt"
        lines = []
        for e in self.log.since(0, min_level="debug", limit=100000):
            ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["ts"]))
            lines.append(f"{ts} [{e['level']}] {e['source']}: {e['message']}")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.log.info("app", f"Troubleshooting log written to {path}. Delete it yourself when you're done with it "
                             "(or ask to delete it).")
        return path

    def delete_troubleshooting_log(self, path: str | Path) -> bool:
        """Remove a file written by export_troubleshooting_log. Returns whether a file was actually removed."""
        p = Path(path)
        try:
            p.unlink()
            self.log.info("app", f"Deleted {p}.")
            return True
        except FileNotFoundError:
            return False

    def _start_packet_shaper(self, prof) -> str | None:
        """Start the local shaping proxy when packet shaping is on, and return its URL for the
        plain transport to use. Returns None when shaping is off or the proxy could not start —
        a proxy that fails to start never stops the noise; the run continues unshaped and the
        log says so (never fail silently). The mode and block size come from settings; the
        gaps and pad randomness are drawn fresh for each run."""
        cfg = prof.transports["clearnet"]
        if not cfg.packet_shaping:
            return None
        self._stop_packet_shaper()  # never leave an earlier run's proxy behind
        import random as _r
        from .packetshaper import ShapingProfile, ShapingProxy
        profile = ShapingProfile.for_session(_r.Random(), mode=cfg.packet_shaping_mode)
        profile.block_bytes = cfg.packet_block_bytes
        proxy = ShapingProxy(profile, upstream_proxy=cfg.proxy, port=cfg.packet_shaping_port,
                             on_event=lambda lvl, msg: self.log.add(lvl, "app", msg))
        try:
            url = proxy.start()
        except OSError as exc:
            self.log.warn("app", "Packet shaping is on but the local shaping proxy could not start "
                                 f"({exc}); the plain lane runs unshaped.")
            return None
        self._shaping_proxy = proxy
        return url

    def _stop_packet_shaper(self) -> None:
        """Stop the shaping proxy, if one is running. Safe to call when none is."""
        proxy = getattr(self, "_shaping_proxy", None)
        self._shaping_proxy = None
        if proxy is not None:
            proxy.stop()

    def stop(self, stop_tor: bool = False, quitting: bool = False) -> None:
        """Stop the noise. Unless `quitting` (the app is closing), it stays wanted: the watchdog starts it again, so a
        restart whose start half fails is never mistaken for an end."""
        if quitting:
            self.wanted_running = False
            self.resume_at = 0.0
        self.accounts.stop()
        with self._lock:
            self._stop.set()
            t = self._thread
        if t:
            # Stopping waits for the visits in progress: the lanes together get 15 seconds to finish, then the
            # transports close. Eight seconds gave up while the runner was still winding down, so the next start
            # either waited again or failed as "still shutting down".
            t.join(timeout=20)
            if t.is_alive():
                self.log.warn("app", "The noise is taking a while to wind down; it will stop on its own.")
        self._stop_packet_shaper()  # the plain lane's shaping proxy ends with the run
        for lane in (ln for r in self._people() for ln in r.lanes):
            forget = getattr(lane.transport, "forget_cookies", None)
            if forget:
                forget()                          # the made-up people's cookies end with the run, too
        self.log.info("app", "Stopped.")
        if stop_tor and self.tor:
            self.tor.stop()
        if stop_tor:
            self.relay.stop()                     # quitting the app also stops the relay
            self.remote.stop_all()                # ...and the noise on remote machines
        if quitting and self.sidecar:
            self.sidecar.close()
        wipe_old_log_files()                      # the log itself lives in memory and ends with the app

    def pause(self, paused: bool) -> None:
        if self.runner:
            self.runner.paused = paused
            self.log.info("app", "Paused." if paused else "Resumed.")

    def test_once(self, lane: str = "clearnet") -> dict:
        """One immediate visit (no pacing delay), for the "Send a test visit" buttons. Returns at once with
        state "running"; test_state() then says what was visited and whether it worked (and, if not, why).
        `lane` is "clearnet" or "tor": the visit uses only that lane, so each button tests the route it names
        and never falls back to the other one."""
        if lane not in ("clearnet", "tor"):
            raise ConfigError(f"a test visit can only test clearnet or Tor, not {lane!r}")
        if self.vpn and not self._check_vpn():
            raise ConfigError("The VPN is not ready. Wait for it to reconnect before testing.")
        lock = self.__dict__.setdefault("_test_lock", threading.Lock())
        with lock:
            cur = getattr(self, "_test", None) or {}
            if cur.get("state") == "running" and time.time() - cur.get("started", 0) < TEST_VISIT_MAX_S:
                word = {"tor": "Tor", "clearnet": "clearnet"}.get(cur.get("lane") or "", "")
                note = (f"A {word} test visit is already on its way." if word else
                        "A test visit is already on its way.")
                return dict(cur, note=note)
            self._test = {"state": "running", "id": int(cur.get("id", 0)) + 1, "started": time.time(),
                          "lane": lane}
            run_id = self._test["id"]

        def finish(**out):
            out = {"state": "done", "id": run_id, "started": self._test.get("started"), "at": time.time(), **out}
            if not out.get("ok") and not out.get("why"):
                out["why"] = "it did not work, and no reason was given"
            self._test = out
            what = out.get("url") or "nothing"
            self.log.add("info" if out.get("ok") else "warn", "app",
                         f"Test visit: {what} → " + ("worked" if out.get("ok") else f"failed ({out['why']})"))

        def _go():
            rep: dict = {}
            r = None
            try:
                # A test visit always runs in its own throwaway runner with its own fresh browser, never on
                # the noise runner's transports: a browser driver belongs to the thread that started it, and
                # using the live lane's browser from this thread did not just fail the test visit — it broke
                # the browser for the noise too, until the next start ("browser unavailable" everywhere).
                prof = self.profile
                words = load_wordlist(next((e.wordlist for e in prof.engines.values() if e.enabled and e.wordlist),
                                           None))
                browser_tr = None
                if self.running and getattr(self, "_browser_tr", None) is not None:
                    browser_tr = self._clearnet_transport(threading.Event())
                lanes = [l for l in build_lanes(prof, words, clearnet_transport=browser_tr)
                         if l.name == lane]
                if lane == "tor" and lanes:
                    # The throwaway lane is built from the settings (SOCKS 9050); a managed Tor listens where it
                    # chose to at launch, so point the lane at the real address, and say so if Tor is not up yet.
                    tm = self.tor_manager()
                    if not tm.ready:
                        finish(ok=False, why="Tor is still starting (state: " + tm.state + "); try again once it "
                                             "says connected.")
                        return
                    lanes[0].transport.set_endpoint(tm.socks_addr, tm.control_addr, tm.cookie_path)
                if not lanes:
                    # No fallback to the other lane: a button that says clearnet must never test Tor, and
                    # a button that says Tor must never test clearnet. Say which switch is off instead.
                    if lane == "tor":
                        tor = prof.transports.get("tor")
                        why = ("Tor is off, so there is no Tor visit to send. Turn it on in the Tor tab."
                               if not (tor and tor.enabled) else
                               "Onion sites are off in the noise, so there is no Tor visit to send. Turn on "
                               "“Include .onion sites in the noise” in the Tor tab.")
                    else:
                        why = ("Clearnet noise is off, so there is no clearnet visit to send. "
                               "Turn it on in Settings.")
                    finish(ok=False, why=why)
                    return
                import random as _r
                r = Runner(profile=prof, lanes=lanes, wordlist=words, log=self.log, sleep_fn=lambda s: None,
                           local_hour_fn=lambda: 12.0, queries=self._query_source(words),
                           domains=self._domain_pool(_r), dns_plan=self._fresh_dns_plan(),
                           guard=self._oracle_guard())
                r.run_once(wait=False, report=rep)
            except MaxFailuresExceeded as exc:
                self.log.error("scheduler", str(exc))
                if not rep:
                    finish(ok=False, why=f"nothing was sent: {exc}")
                    return
            except Exception as exc:                          # say what went wrong instead of failing silently
                finish(ok=False, why=f"nothing was sent: {exc}" if not rep else str(exc),
                       **{k: rep[k] for k in TEST_VISIT_FIELDS if k in rep})
                return
            finally:
                if r is not None:
                    live = getattr(self, "runner", None)
                    if live is not None and live is not r:      # Requests lists the test visit too, as it promises
                        try:
                            live.adopt_hits([dict(h, note=h.get("note") or "test visit") for h in r.hit_log])
                        except Exception:
                            pass
                    try:
                        r.close()
                    except Exception:
                        pass        # a close that fails must not leave the visit stuck on "running"
            if not rep:
                finish(ok=False, why="nothing was sent: every kind of noise has used today's allowance, is outside "
                                     "your active hours or is resting for a while. Try again later.")
                return
            finish(ok=bool(rep.get("ok")), why=None if rep.get("ok") else failure_reason(rep),
                   **{k: rep.get(k) for k in TEST_VISIT_FIELDS})
        threading.Thread(target=_go, daemon=True, name="legalprivacy-once").start()
        return self.test_state()

    def test_state(self) -> dict:
        """The latest test visit: {state: idle | running | done, ok, url, lane, engine, status, why, latency_ms, at}."""
        t = dict(getattr(self, "_test", None) or {"state": "idle"})
        if t.get("state") == "running" and time.time() - t.get("started", 0) >= TEST_VISIT_MAX_S:
            t.update(state="done", ok=False, why="no answer after 3 minutes; it may still show up in Requests")
        return t

    # ── Max traffic: one press for the most noise the settings allow, a second to go back ─────────────────
    def max_traffic_status(self) -> dict:
        mt = self.app.get("max_traffic") or {}
        return {"on": bool(mt), "since": mt.get("since"), "was": mt.get("was")}

    def set_max_traffic(self, on: bool | None = None) -> dict:
        """Max traffic, like a car's Max A/C: the amount goes to the top of the slider (10), steady every hour, with
        "Adjust to my rhythm" and "Your own activity" not holding it back. A second press puts back exactly what was
        set before. The safety rails stay: daily budgets, the data cap, active hours, low-data mode, polite pacing and
        the per-engine search limits all still apply, so it is the most noise the settings allow, not unlimited."""
        cur = self.max_traffic_status()
        on = (not cur["on"]) if on is None else bool(on)
        if on == cur["on"]:
            return dict(cur, note="Max traffic is already " + ("on." if on else "off."))
        if on:
            r, ex = self.profile.rate, self.profile.extras
            was = {"rate": {"mode": r.mode, "level": float(r.level), "auto_correct": bool(r.auto_correct)},
                   "extras": {"activity": ex.activity}}
            self.app["max_traffic"] = {"since": time.time(), "was": was}
            self.apply_config({"rate": dict(MAX_TRAFFIC_RATE), "extras": {"activity": "off"}})
            self.log.info("app", "Max traffic on: the most noise your settings allow, steady, until you press it again.")
        else:
            was = (self.app.get("max_traffic") or {}).get("was") or {}
            self.app.pop("max_traffic", None)
            self.apply_config({"rate": dict(was.get("rate") or {}), "extras": dict(was.get("extras") or {})})
            self.log.info("app", "Max traffic off: your own amount of noise is back.")
        if self.running:
            self.reapply()
        out = self.max_traffic_status()
        if on:
            notes = []
            if self.profile.extras.daily_data_mb:
                notes.append(f"Your daily data cap ({self.profile.extras.daily_data_mb:g} MB) still applies.")
            if self.profile.extras.active_hours:
                notes.append("Your active hours still apply: outside them there is no noise.")
            if getattr(self.profile.extras, "low_data", False):
                notes.append("Low-data mode is on, so pages still skip images and video.")
            if not self.running:
                notes.append("The noise isn't running right now: it starts at this level when it does.")
            if notes:
                out["note"] = " ".join(notes)
        return out

    # ── nudging the traffic mix ─────────────────────────────────────────────
    def mix_status(self) -> dict:
        """The traffic mix as percentages, for the nudge buttons. Onion only counts while Tor is on."""
        from .mixnudge import KINDS, shares
        tor = self.profile.transports.get("tor")
        tor_on = bool(tor and tor.enabled)
        tc = self.profile.traffic
        kinds = KINDS if tor_on else ("browser", "plain")
        sh = shares({"browser": tc.browser, "plain": tc.plain, "onion": tc.onion}, kinds)
        sh.setdefault("onion", 0.0)
        return {"shares": {k: round(v, 1) for k, v in sh.items()}, "phones": round(tc.mobile_share * 100, 1),
                "tor": tor_on, "browser_label": self._browser_words()[0], **self._mix_actual(sh)}

    def _browser_words(self) -> tuple[str, dict]:
        """What "a real browser" is right now, for the Nudge row and the line under it: your Firefox, the app's own
        browsers, both, or none; and a name for each (see HitResult.via)."""
        from .browser import describe_transport
        tr = getattr(self, "_browser_tr", None) if self.running else None
        now = describe_transport(tr)
        where = "hidden" if now["hidden"] else "off the screen" if now.get("offscreen") else "visible"
        names = {"own": f"your Firefox ({where})", "app": "the app's browsers", "plugin": "your Firefox through the plugin",
                 "": "no browser"}
        info = self.browser_info()
        if not info["active"]:
            return "A real browser (none here)", names
        own = "your own Firefox" in now["engines"] if tr is not None else \
            self.profile.transports["clearnet"].browser_engine == "mine" and bool(self._own_firefox())
        others = len(now["engines"]) > 1 if tr is not None else self.profile.identity.ua_mode == "mix"
        if tr is None:
            return ("Your Firefox" + (" and the app's browsers" if others else "") if own else "The app's browsers"), names
        if not own:
            return "The app's browsers" + (" (hidden)" if now["hidden"] else ""), names
        return f"Your Firefox ({where})" + (" and the app's browsers" if others else ""), names

    def _mix_actual(self, want: dict) -> dict:
        """What the mix really was: the pages that loaded in the last hour (not lookups, installs or files), as
        percentages, and in plain words why it differs from what is set. "actual" is None until there are enough."""
        from .mixturn import ENOUGH
        r = self.runner
        if r is None or not self.running:
            return {"actual": None, "pages": 0, "why": "", "phones_actual": None, "served": ""}
        now = r.clock()
        got = r.turns.counts(now)
        main = next((ln for ln in r.lanes if ln.name == "clearnet"), None)
        web = "browser" if main is not None and getattr(main.transport, "is_browser", False) else "plain"
        n = {"browser": 0, "plain": got.get("clearnet-plain", 0), "onion": got.get("tor", 0)}
        n[web] += got.get("clearnet", 0)
        total = sum(n.values())
        actual = {k: round(100.0 * v / total, 1) for k, v in n.items()} if total >= ENOUGH else None
        tor = next((ln for ln in r.lanes if ln.name == "tor"), None)
        why = ""
        if tor is not None and want.get("onion"):
            if not tor.open:
                why = "Tor is not connected right now, so only the other kinds run until it is."
            elif "tor" in r.turns.left_out(now):
                why = "No onion page has loaded for a while, so the other kinds carry on without waiting for Tor."
        if not why and actual and web == "plain" and want.get("browser"):
            why = "No real browser is running here, so web pages are fetched without one."
        if not why and actual and any(abs(actual[k] - want.get(k, 0.0)) > 12 for k in actual):
            why = {"drift": "Your pattern lets the mix wander from hour to hour (Settings, Traffic mix).",
                   "alternate": "Your pattern runs one kind at a time, so it evens out over a day, not an hour."
                   }.get(self.profile.traffic.pattern, "") if time.time() >= r.mix_hold_until else ""
            why = why or "It is still evening out: the next visits lean towards the kind that is behind."
        by, phones = r.turns.served(now)
        web_n, served, seen = sum(by.values()), "", None
        if web_n >= ENOUGH:
            names = self._browser_words()[1]
            served = "Web pages: " + ", ".join(f"{100 * by[k] / web_n:.0f}% {names[k]}" for k in names if by.get(k)) + "."
            seen = round(100.0 * phones / web_n, 1)
        if not why and seen is not None and self.profile.identity.ua_mode == "mix" and self.profile.traffic.mobile_share \
                and float(self.profile.identity.ua_own_share) >= 1:
            why = "No phones: your browser identity is set to 100% your own (Settings, Identity)."
        return {"actual": actual, "pages": total, "why": why or r.plan_note, "phones_actual": seen, "served": served}

    def nudge_mix(self, what: str, direction: int) -> dict:
        """One button press: move browser / plain / onion / phones up or down a step, save it, and apply it live.
        Presses may come faster than they are handled: each one counts, in order."""
        with self.__dict__.setdefault("_nudge_lock", threading.Lock()):
            return self._nudge_mix(what, direction)

    def _steer(self) -> None:
        """Hand the saved traffic mix to the running noise. A press used to stop and restart everything, which cut off the
        page being read and kept the buttons locked for up to 20 seconds. Only a kind of visit that isn't running yet still
        needs that, and it happens in the background."""
        r, tc = self.runner, copy.deepcopy(self.profile.traffic)
        if r is None:
            return
        lanes = {ln.name: ln for ln in r.lanes}
        real = getattr(getattr(lanes.get("clearnet"), "transport", None), "is_browser", False)
        r.steer(tc, self.app["mix_hold_until"])
        if isinstance(getattr(self, "_running_dict", None), dict):
            self._running_dict["traffic"] = profile_to_dict(r.profile)["traffic"]
        self._applied_at = time.time()
        if (tc.plain > 0 and real and "clearnet-plain" not in lanes) or \
                (tc.onion > 0 and "tor" not in lanes and self.profile.transports["tor"].enabled):
            if not getattr(self, "_lane_coming", False):
                self._lane_coming = True

                def add_lane():
                    time.sleep(1.5)                          # several presses in a row make one restart
                    self._lane_coming = False
                    self.reapply()
                threading.Thread(target=add_lane, daemon=True, name="nudge-lane").start()

    def _nudge_mix(self, what: str, direction: int) -> dict:
        from .mixnudge import KINDS, nudge_phones, nudge_shares
        d = 1 if int(direction) > 0 else -1
        tc = self.profile.traffic
        mix = self.mix_status()
        if what == "phones":
            raw = {"traffic": {"mobile_share": nudge_phones(tc.mobile_share, d)}}
        elif what in KINDS:
            if what == "onion" and not mix["tor"]:
                raise ConfigError("Tor is off, so there are no .onion sites to nudge. Turn Tor on first.")
            kinds = KINDS if mix["tor"] else ("browser", "plain")
            before_shares = {"browser": tc.browser, "plain": tc.plain, "onion": tc.onion}
            new = nudge_shares(before_shares, what, d, kinds)
            raw = {"traffic": new}
        else:
            raise ConfigError(f"traffic mix: unknown part '{what}'")
        before = dict(mix["shares"], phones=mix["phones"])
        # The hourly pattern (drift, alternate) used to swamp a 10-point step, so a nudge often seemed to do nothing.
        # Now the mix is held exactly as set for the next two hours, then the pattern carries on from it.
        self.app["mix_hold_until"] = time.time() + MIX_HOLD_S
        self.apply_config(raw)                       # saves the app settings too
        if self.running:
            self._steer()
        after = self.mix_status()
        now = dict(after["shares"], phones=after["phones"])
        label = {"browser": after["browser_label"][0].lower() + after["browser_label"][1:], "plain": "web pages without a browser (still HTTPS)",
                 "onion": ".onion sites", "phones": "phones"}[what]
        notes = []
        if all(abs(now.get(k, 0) - before.get(k, 0)) < 0.05 for k in now):
            notes.append(f"It is already at its {'top' if d > 0 else 'bottom'}, so nothing changed.")
        if what in ("browser", "plain") and not self.browser_info()["active"]:
            notes.append("No real browser is running here, so every web page is fetched without a browser (still over HTTPS) whatever this split "
                         "says: it is saved and takes effect once a browser is available (Settings → Browser).")
        if not self.running:
            notes.append("Saved. It takes effect when you press Start.")
        elif not notes:
            notes.append("Applied now and held for two hours, then your traffic pattern carries on from it.")
        after["note"] = " ".join(notes)
        msg = (f"Traffic mix nudged {'up' if d > 0 else 'down'}: {label}. Now "
               + ", ".join(f"{k} {v:g}%" for k, v in after["shares"].items() if v or k == "browser")
               + f"; phones {after['phones']:g}%. {after['note']}")
        (self.log.warn if len(notes) > 1 or "nothing changed" in after["note"] or "without a browser" in after["note"]
         else self.log.info)("app", msg)
        return after

    # ── state / diagnostics ─────────────────────────────────────────────────
    def _people(self) -> list:
        return members.runners(getattr(self, "runner", None))

    def health_status(self) -> str:
        """Read existing signals only. No test traffic, profile dump or assumption that a visit is due."""
        if not getattr(self, "vpn_ready", True):
            return "degraded"
        if self._keepalive.alarm() or (self.profile.relay.enabled and self.relay.state == "error"):
            return "degraded"
        if self.resume_at > time.time():  # A short stop or pause requested by the user.
            return "idle"
        runner = self.runner
        if not self.running or runner is None:
            return "degraded" if self.wanted_running else "idle"  # Setup and update prompts wait for the user.
        if (self.tor is not None and self.tor.state == "error" and not getattr(self, "tor_user_stopped", False)
                and any(lane.name == "tor" for r in self._people() for lane in r.lanes)):
            return "degraded"
        if getattr(runner, "members", None) and runner._data_capped():
            return "idle"
        if not any(not r.paused and r.hour_target for r in self._people()):
            return "idle"
        return "running"

    def state(self) -> dict:
        r = self.runner
        stats = r.stats() if r else {"lanes": [], "paused": False, "uptime": 0}
        people = []
        if self.profile.members:
            people = members.dashboard(self.profile, r if self.running else None, stats)
        if not self.running:
            stats["paused"] = False
        return {
            "household": people,
            "spray": self.spray.state(),
            "version": __version__, "first_run": self.first_run, "running": self.running,
            "alarm": self._keepalive.alarm() if self.app.get("alarm", True) is not False else None,
            "restarting": bool(self._keepalive.alarm()), "resume_in": max(0.0, self.resume_at - time.time()) if self.resume_at else 0,
            "upgrade": self.upgrade_pending,
            "settings_version": self.app.get("settings_version", ""),   # the build that last saved these settings
            "paused": stats.get("paused", False), "uptime": stats.get("uptime", 0) if self.running else 0,
            "current": stats.get("current") if self.running else None,
            "current_all": stats.get("current_all", []) if self.running else [],
            "log_epoch": getattr(self, "log_epoch", 0), "boot": BOOT_ID,
            "lanes": stats["lanes"], "app": self.app,
            "bytes_today": stats.get("bytes_today", 0) if self.running else 0,
            "data_cap_mb": self.profile.extras.daily_data_mb,
            "ua_note": self.ua_version_note(),
            "engine_names": self.profile.extras.engine_names,
            "engine_defaults": dict(zip(ENGINE_NAMES, SEARCH_WEIGHTS)),
            "engine_persona_defaults": dict(PERSONA_SEARCH),
            "profile": profile_to_dict(self.profile)["profile"],
            "tor": self.tor_state(), "log_last_id": self.log.last_id(),
            "builtin_onion_seeds": [{"name": n, "url": u} for n, u in BUILTIN_ONION_SEEDS],
            "config_path": self.profile_path,
            "presets": PRESETS, "tor_dns_ack": TOR_DNS_ACK, "browser": self.browser_info(), "feeds": self.feeds.status(),
            "feeds_refreshing": self.feeds.refreshing,
            "rate_info": [describe_rate(lv, self._search_share()) for lv in range(1, 11)],
            "hour_target": round(sum(p.hour_target for p in self._people())) if r and self.running else None,
            "opennic": [x.split("|") for x in self.feeds.items("opennic")],
            "dns": self.dns_report(),
            "settings": self.settings_status(),
            "accounts": self.accounts.status(),
            "mix": self.mix_status(),
            "activities": self.runner.activities_now() if self.running and self.runner else [],
            "update": self.update_state(),
            "max_traffic": self.max_traffic_status(),
        }

    def _search_share(self) -> float:
        """Searches as a part of everything the noise does in an hour (pages of every kind in the mix, plus the lookups,
        installs and files that run alongside the web pages): the same sums as the scheduler's hourly plan."""
        from .scheduler import SIDE_KINDS
        amount = {n: float(c.budget_per_day) for n, c in self.profile.engines.items() if c.enabled and n != "onion"}
        pages = sum(v for n, v in amount.items() if n not in SIDE_KINDS)
        if not pages or not amount.get("search"):
            return 0.3
        tc = self.profile.traffic
        web, tor = tc.browser + tc.plain, (tc.onion if self._tor_cfg().enabled else 0.0)
        web_part = web / (web + tor) if web + tor else 1.0
        everything = 1.0 + web_part * (sum(amount.values()) - pages) / pages      # per page
        return web_part * amount["search"] / pages / everything or 0.3

    def history_series(self, hours: float = 24) -> dict:
        """Counts of hits per bucket for the dashboard graphs (see history.py): only numbers, no addresses."""
        return self.history.series(hours)

    def history_clear(self) -> dict:
        self.history.clear()
        self.log.info("app", "Graph history cleared.")
        return {"ok": True}

    # ── saved traffic history (opt-in, trafficlog.py) ──
    def traffic_state(self) -> dict:
        return self.traffic.status()

    def traffic_set(self, enabled: bool | None = None, keep_days=None, delete: bool = False) -> dict:
        """Turn saving on or off and set the age limit. delete: also remove what is saved (only when turning off)."""
        with self._save_lock:
            try:
                if keep_days is not None:
                    self.traffic.set_keep_days(keep_days)
                    self.app["traffic_keep_days"] = self.traffic.keep_days
                if enabled is True:
                    self.traffic.enable()
                    self.log.info("app", f"Saving traffic history to {self.traffic.path}.")
                elif enabled is False:
                    self.traffic.disable()
                    self.log.info("app", "Traffic history is no longer being saved.")
            except Exception as exc:
                raise ConfigError(f"Traffic history could not be changed: {exc}") from exc
            self.app["keep_traffic_history"] = self.traffic.enabled
            self._save()
        if enabled is False and delete:
            self.traffic_delete()
        return self.traffic_state()

    def traffic_delete(self) -> dict:
        try:
            self.traffic.delete()
        except OSError as exc:
            raise ConfigError(f"The saved history could not be deleted: {exc}") from exc
        self.log.info("app", "Saved traffic history deleted.")
        return self.traffic_state()

    def traffic_export(self, fmt: str) -> str:
        if fmt not in ("csv", "json"):
            raise ConfigError("export format must be csv or json")
        try:
            return self.traffic.export(fmt)
        except Exception as exc:
            raise ConfigError(f"The saved history could not be read: {exc}") from exc

    def hits(self, after: int = 0) -> list[dict]:
        runner = self.runner
        if not runner:
            return []
        with runner._rec_lock:
            return [h for h in runner.hit_log if h["seq"] > after]

    # ── browser plugin (Firefox first) ───────────────────────────────────────
    def extension_enqueue(self, visit: dict) -> dict:
        """Queue one visit for the browser plugin: {"url", "dwell_s", "actions"}.
        The plugin polls /api/extension/next; the scheduler fills this queue in
        place of driving Playwright when the plugin is connected (Phase 2)."""
        if self.vpn:
            raise ConfigError("The paired browser runs outside the VPN. Use the built-in browser instead.")
        url = str(visit.get("url") or "")
        if not re.match(r"^https?://[^/]+", url):
            raise ConfigError("a plugin visit needs a full http(s) address")
        try:
            dwell = float(visit.get("dwell_s") or 30)
        except (TypeError, ValueError):
            raise ConfigError("dwell_s must be a number of seconds") from None
        dwell = min(max(dwell, 1.0), 600.0)
        item = {"id": f"ext-{time.time_ns()}", "url": url, "dwell_s": dwell,
                "actions": [a for a in (visit.get("actions") or ["scroll"]) if isinstance(a, str)][:8]}
        self._extension_queue.put(item)
        return {"ok": True, "id": item["id"], "queued": self._extension_queue.qsize()}

    def extension_next(self) -> dict:
        """The next visit waiting for the plugin, or {"visit": None} when the queue is empty.
        Every poll — visit or not — proves the plugin is alive and listening."""
        if self.vpn:
            return {"visit": None}  # a browser on the host is outside the VPN namespace
        self._extension_last_poll = time.monotonic()
        try:
            return {"visit": self._extension_queue.get_nowait()}
        except queue.Empty:
            return {"visit": None}

    EXTENSION_SEARCH_LEASE_S = 180.0

    def extension_hello(self, body: dict) -> dict:
        """The browser extension, paired with this app, checks in (every minute or so) and gets the persona to follow.

        With `searching: true` the extension is making the decoy searches in your browser, so for the next few minutes
        the app holds its own searches back (see Runner.searches_elsewhere): one made-up person, searching from one
        place. The lease runs out by itself if the extension goes quiet (browser closed), and the app's own searches
        come back. Nothing here leaves this computer."""
        from .engines import ENGINE_NAMES, engine_defaults
        body = body if isinstance(body, dict) else {}
        if self.vpn:
            raise ConfigError("The paired browser is outside the VPN. Turn off its searches and use the built-in browser.")
        searching = bool(body.get("searching"))
        now = time.monotonic()
        was = self.extension_handles_searches()
        self._extension_search_until = now + self.EXTENSION_SEARCH_LEASE_S if searching else 0.0
        self._extension_last_poll = now
        self._extension_hello = {"browser": str(body.get("browser") or "")[:40],
                                 "version": str(body.get("version") or "")[:20], "searching": searching}
        if searching != was:
            self.log.info("extension", "The browser extension is making the searches now; the app holds its own back."
                          if searching else "The browser extension stopped searching; the app makes the searches again.")
        ex = self.profile.extras
        engines = {n: float(w) for n, w in (ex.search_engines or engine_defaults(ex.persona)).items() if n in ENGINE_NAMES}
        return {"ok": True, "app": "legalPrivacy", "running": bool(self.running), "persona": ex.persona,
                "persona_share": ex.persona_share, "engines": engines, "typos": bool(ex.typos),
                "cover_topics": list(ex.cover_topics), "cover_share": ex.cover_share,
                "level": float(self.profile.rate.level), "active_hours": bool(ex.active_hours),
                "active_from": int(ex.active_from), "active_to": int(ex.active_to),
                "lease_s": self.EXTENSION_SEARCH_LEASE_S if searching else 0}

    def extension_handles_searches(self) -> bool:
        """True while the paired extension's search lease is current (see extension_hello)."""
        return time.monotonic() < self._extension_search_until

    def extension_connected(self, within_s: float = 15.0) -> bool:
        """Has the plugin polled lately? It polls every few seconds, so silence means it is not there."""
        return self._extension_last_poll is not None and time.monotonic() - self._extension_last_poll <= within_s

    def extension_wait_report(self, visit_id: str, timeout_s: float) -> dict | None:
        """Wait for the plugin's report on one visit; None when it never comes (the visit is then
        handed to the fallback browser instead of being lost)."""
        with self._extension_report_cond:
            if not self._extension_report_cond.wait_for(
                    lambda: visit_id in self._extension_reports_by_id, timeout=timeout_s):
                return None
            return self._extension_reports_by_id[visit_id]

    def extension_report(self, report: dict) -> dict:
        """What the plugin says after a visit: {"id", "ok", "loaded_ms", "final_url", "error",
        "status", "bytes"} — status and bytes come from the page's own navigation timing."""
        if not isinstance(report.get("id"), str) or not report["id"]:
            raise ConfigError("a plugin report needs the visit id")
        try:
            status = int(report.get("status") or 0)
        except (TypeError, ValueError):
            status = 0
        entry = {"id": report["id"], "ok": bool(report.get("ok")),
                 "loaded_ms": int(report.get("loaded_ms") or 0),
                 "final_url": str(report.get("final_url") or ""),
                 "error": str(report.get("error") or "")[:300],
                 "status": status if 100 <= status <= 599 else None,
                 "bytes": max(0, int(report.get("bytes") or 0))}
        self._extension_reports.append(entry)
        del self._extension_reports[:-200]
        with self._extension_report_cond:
            self._extension_reports_by_id[entry["id"]] = entry
            self._extension_report_cond.notify_all()
        self.log.info("extension", f"plugin visit {entry['id']}: "
                      + ("loaded" if entry["ok"] else f"failed ({entry['error'] or 'no reason given'})"))
        return {"ok": True, "reports": len(self._extension_reports)}

    def extension_state(self) -> dict:
        """What the plugin queue holds and what it reported back lately."""
        return {"queued": self._extension_queue.qsize(), "connected": self.extension_connected(),
                "searching": self.extension_handles_searches(), "hello": dict(self._extension_hello),
                "reports": self._extension_reports[-10:][::-1]}

    def browser_trace(self) -> dict:
        """Every address the noise browser's tabs showed recently, and what made each one change."""
        bt = next((l.transport for l in (self.runner.lanes if self.runner else [])
                   if getattr(l.transport, "is_browser", False)), None)
        if bt is None:
            return {"running": False, "blocked": 0, "items": []}
        items = list(getattr(bt, "nav_log", []))[-200:]
        return {"running": True, "blocked": getattr(bt, "blocked_navs", 0), "items": items[::-1]}

    def doctor(self) -> list[dict]:
        """Self-checks with plain-language results: status ∈ ok | warn | fail | info."""
        checks: list[dict] = []

        def add(name, status, detail, fix=None):
            c = {"name": name, "status": status, "detail": detail}
            if fix:                                   # a one-click change the Health tab offers: {"label", "config"}
                c["fix"] = fix
            checks.append(c)

        for lib in ("requests", "yaml", "socks"):
            try:
                __import__(lib)
                add(f"Python library: {lib}", "ok", "installed")
            except ImportError:
                add(f"Python library: {lib}", "fail", "missing — reinstall legalPrivacy")
        try:                                  # the recommended human-like behaviour switches, each on by default
            rec = {"extras": {"long_sessions": True, "multi_tab": True, "dns_bursts": True,
                              "browser_dns": True},
                   "transports": {"clearnet": {"cookie_hours": 24.0, "cookie_vary": True}},
                   "identity": {"ua_mode": "mix"}}
            diff: dict = {}
            for sect, vals in rec.items():
                obj = getattr(self.profile, sect)
                for key, val in vals.items():
                    if isinstance(val, dict):                      # transports.<name>.<field>
                        for k2, v2 in val.items():
                            if getattr(obj[key], k2, v2) != v2:
                                diff.setdefault(sect, {}).setdefault(key, {})[k2] = v2
                    elif getattr(obj, key, val) != val:
                        diff.setdefault(sect, {})[key] = val
            names = [k for v in diff.values() for k in v]
            if diff:
                add("Recommended settings", "warn", "These differ from the recommended human-like defaults: " +
                    ", ".join(names) + ". Your other choices (sites, personas, limits) are left alone.",
                    fix={"label": "Use the recommended ones", "config": diff})
            else:
                add("Recommended settings", "ok", "The human-like behaviour switches (long sessions, second tab, DNS "
                    "bursts, cookie lifetime, user agent mix) are all on the recommended values.")
        except Exception as exc:
            add("Recommended settings", "info", f"not checked ({exc})")
        try:
            import random as _r
            from . import fingerprint as _fp
            from .fingerprint_audit import audit_identity, audit_window
            from .identity import make_identity
            rng, bad = _r.Random(0), []
            for k in range(300):
                ident = make_identity(rng, k, [])
                bad += audit_identity(ident)
                if not ident.mobile:                # the window this identity would open, outer size
                    w, h = _fp.window_size(_fp.seed_for(ident.id))
                    bad += audit_window(ident, w, h)
            add("Identity consistency", "ok" if not bad else "warn",
                "300 sample identities checked: user agent, platform, client hints, language and window size "
                "all agree" if not bad
                else f"{len(bad)} contradictions in 300 sample identities, for example: {bad[0]}")
        except Exception as exc:
            add("Identity consistency", "info", f"not checked ({exc})")
        wl = next((e.wordlist for e in self.profile.engines.values() if e.enabled and e.wordlist), None)
        if wl:
            path = resolve_resource(wl)
            if Path(path).exists():
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    n = sum(1 for ln in fh if ln.strip())
                add("Word list", "ok", f"{path} ({n:,} words)")
            else:
                add("Word list", "warn", f"{wl} not found — built-in topics will be used")
        try:
            socket.create_connection(("1.1.1.1", 443), timeout=4).close()
            add("Internet (clearnet)", "ok", "reachable")
        except OSError as exc:
            add("Internet (clearnet)", "warn", f"cannot reach 1.1.1.1:443 ({exc})")
        cfg = self._tor_cfg()
        if not cfg.enabled:
            add("Tor", "info", "Tor is turned off. Bridges, Tor DNS, onion sites and Tor Browser sharing all need it, so "
                               "it is recommended: switch it on here, or on the Tor tab.",
                {"label": "Turn on the app's private Tor", "config": {"transports": {"tor": {"enabled": True}}}})
        else:
            if self.sidecar:
                add("Tor service", "warn" if self.sidecar.problem else "ok", self.vpn_note())
            else:
                binp = find_tor_binary()
                add("Tor program", "ok" if binp else "warn",
                    binp or "not installed — it will be downloaded automatically on start")
            tm = self.tor_manager()
            add("Tor status", "ok" if tm.ready else "warn",
                f"{tm.state} ({tm.bootstrap_pct}%)" + (f" — {tm.error}" if tm.error else ""))
            seeds_ok, bad = clean_seed_list(cfg.onion_seeds or [u for _, u in BUILTIN_ONION_SEEDS])
            add("Onion seeds", "ok" if not bad else "fail",
                f"{len(seeds_ok)} valid v3 addresses" + (f"; {len(bad)} invalid" if bad else ""))
            if cfg.bridge_mode == "off":
                add("Tor bridges", "warn",
                    "Not using bridges. Strongly recommended: a bridge hides from your internet provider that you use Tor, "
                    "and the built-in obfs4 bridges look like ordinary encrypted traffic. (With automatic fallback on, "
                    "bridges are otherwise used only if Tor cannot connect directly.)",
                    {"label": "Use the built-in bridges (obfs4)", "config": {"transports": {"tor": {"bridge_mode": "obfs4"}}}})
            else:
                add("Tor bridges", "ok", f"in use: {cfg.bridge_mode}" + (" (your own)" if cfg.bridge_mode == "custom" else " (built in)"))
            if self.sidecar or not cfg.dns_port:
                add("Tor DNS (ordinary sites)", "ok",
                    "Off, as it should be. To keep your own lookups from your internet provider, use encrypted DNS "
                    "(DNS over HTTPS or over TLS) to a resolver you trust, in your browser or system settings. Tor DNS would "
                    "hand them to Tor exit relays instead, slower and with strangers seeing every name.")
            else:
                add("Tor DNS (ordinary sites)", "warn",
                    f"On (local port {cfg.dns_port}): any program pointed at it has its ordinary website names looked up by "
                    "Tor exit relays, which see every name. Not recommended; encrypted DNS to a resolver you trust is better.",
                    {"label": "Turn Tor DNS off", "config": {"transports": {"tor": {"dns_port": 0, "dns_lan": False}}}})
            if port_open("127.0.0.1", 9150) or port_open("127.0.0.1", 9050):
                add("Other Tor on this PC", "info",
                    "A system Tor/Tor Browser is running. legalPrivacy's own Tor uses different ports and won't touch it.")
        if self.profile.dns.mode == "system":
            add("DNS noise", "warn",
                "All DNS noise uses your normal resolver — the same one that sees your real browsing — so it cannot "
                "show how your lookups look to a second provider, and the noise tells that resolver what you are "
                "interested in. Secure (the default) uses only the secure resolvers.",
                {"label": "Use Secure", "config": {"dns": {"mode": "secure"}}})
        add("Your own DNS", "info",
            "legalPrivacy cannot change how this computer looks names up. To keep your own lookups private from your internet "
            "provider, turn on encrypted DNS (DNS over HTTPS or TLS) in your browser's privacy settings or in your system's "
            "network settings, or use Tor DNS above.")
        bi = self.browser_info()
        add("Real browser", "ok" if bi["active"] else ("warn" if bi["setting"] != "off" else "info"),
            (f"in use: {bi['detail']}" if bi["active"] else
             "turned off in Settings" if bi["setting"] == "off" else
             f"not available — {bi['detail']}. Pages are fetched without a browser (still HTTPS), which looks far less human."))
        for f in self.feeds.status():
            st = "ok" if f["count"] and not f["stale"] else ("warn" if f["error"] or not f["count"] else "info")
            add(f"Source: {f['name']}", st, f"{f['count']:,} items" + (" (stale)" if f["stale"] and f["count"] else "")
                + (f" — {f['error']}" if f["error"] else ""),
                None if st == "ok" else {"label": f"Download it now from {SITES.get(f['name'], 'its source')}", "refresh": f["name"]})
        aos = self.anon_os()
        if aos:
            add("Whonix / Qubes", "ok", f"{aos['name']}: the gateway's Tor is used ({aos['socks']}); no second Tor is started. "
                                        "Relays to avoid and bridges are set on the gateway.")
        if self.profile.relay.enabled:
            add("Relay contribution", "info", f"{self.profile.relay.mode} relay '{self.profile.relay.nickname}' (never a general exit)")
        try:
            import psutil  # noqa: F401
            add("Connection watching (Proof tab)", "ok", "available")
        except ImportError:
            add("Connection watching (Proof tab)", "warn",
                "the psutil package is missing, so the Proof tab's map and timeline stay empty. "
                "Close legalPrivacy and start it again with the start script (it now installs what's "
                "missing), or run: pip install psutil")
        from pathlib import Path as _P
        nm = _P(__file__).parent / "web" / "netmap.js"
        add("Network map", "ok" if nm.exists() else "warn",
            "ready" if nm.exists() else "the map's file (netmap.js) is missing from this install; reinstall legalPrivacy")
        add("Data folder", "ok", str(app_dir()))
        return checks

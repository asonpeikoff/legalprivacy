"""Engines: search-query noise, crawl noise, DNS noise.

Every engine consumes an identity + transport and yields Targets; it does
not know which transport will carry them.
"""

from __future__ import annotations

import ipaddress
import math
import random
import re
import socket
import struct
import threading
import urllib.parse
from collections import deque
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TYPE_CHECKING

from .transports import Target

if TYPE_CHECKING:
    from .config import ExtrasConfig

# Search engine mix: DuckDuckGo and Google, with a trace (1%) of Bing. The others are there to choose, but off (0) unless
# someone turns them on in Settings -> Search engines.
SEARCH_ENGINE_TIERS: list[tuple[str, float]] = [
    ("https://www.google.com/search?q=", 14.0),
    ("https://duckduckgo.com/?q=", 85.0),
    ("https://www.bing.com/search?q=", 1.0),
    ("https://search.brave.com/search?q=", 0.0),
    ("https://www.startpage.com/sp/search?query=", 0.0),
    ("https://www.ecosia.org/search?q=", 0.0),
    ("https://www.mojeek.com/search?q=", 0.0),
    ("https://www.qwant.com/?q=", 0.0),
    ("https://lite.duckduckgo.com/lite/?q=", 0.0),
]
SEARCH_ENDPOINTS = [url for url, _ in SEARCH_ENGINE_TIERS]
SEARCH_WEIGHTS = [w for _, w in SEARCH_ENGINE_TIERS]
ENGINE_NAMES = ["Google", "DuckDuckGo", "Bing", "Brave", "Startpage", "Ecosia", "Mojeek", "Qwant", "DuckDuckGo Lite"]
_DDG = "https://duckduckgo.com/?q="
_DDG_HTML = "https://html.duckduckgo.com/html/?q="
_SEARCH_NAMES = {urllib.parse.urlsplit(ep).hostname: name for name, ep in zip(ENGINE_NAMES, SEARCH_ENDPOINTS)}
_SEARCH_NAMES["html.duckduckgo.com"] = "DuckDuckGo"


def search_name(url: str, extras: ExtrasConfig | None) -> str:
    """Only configured labels go into statistics, never a hostname or search string."""
    host = urllib.parse.urlsplit(url).hostname
    if extras:
        for name, template in extras.custom_search_engines.items():
            if host == urllib.parse.urlsplit(template).hostname:
                return name
    return _SEARCH_NAMES.get(host, "Other")


# Per-persona search mixes: only Google, DuckDuckGo and 1% Bing, whoever the persona is; the persona decides how the first
# two are split (most people use Google; privacy-minded and technical people use DuckDuckGo more). Anything chosen in
# Settings -> Search engines wins over these. "Nobody in particular" uses the tiers above. Google stays at or below 60%
# because it shows robot checks sooner than the others (the hourly cap and cool-downs below catch the rest).
_MOSTLY_GOOGLE = {"Google": 60.0, "DuckDuckGo": 39.0, "Bing": 1.0}
PERSONA_SEARCH: dict[str, dict[str, float]] = {
    "Default": dict(_MOSTLY_GOOGLE),
    # privacy-minded, DuckDuckGo first (the same as the tiers above)
    "Renaissance Man": {n: w for n, w in zip(ENGINE_NAMES, SEARCH_WEIGHTS) if w},
    "Data scientist": dict(_MOSTLY_GOOGLE),
    "Developer": {"Google": 55.0, "DuckDuckGo": 44.0, "Bing": 1.0},
    "Sports fan": dict(_MOSTLY_GOOGLE),
    "Student": dict(_MOSTLY_GOOGLE),
    "Home cook and gardener": dict(_MOSTLY_GOOGLE),
    "Traveller": dict(_MOSTLY_GOOGLE),
    "Crypto enthusiast": {"Google": 50.0, "DuckDuckGo": 49.0, "Bing": 1.0},
    "Job seeker": dict(_MOSTLY_GOOGLE),
    "Gamer": dict(_MOSTLY_GOOGLE),
    "Everyday adult": dict(_MOSTLY_GOOGLE),
}

# A person mostly uses one engine. Each identity gets a home engine, drawn once from the mix, and uses it for most of its
# searches; a run of related searches always stays on it. Re-drawing the engine for every search was a tell: nobody
# bounces between five engines inside one sitting.
HOME_ENGINE_SHARE = 0.85
# Now and then a person who did not find it re-runs the same search on another engine (DuckDuckGo's "!g" habit).
RECHECK_CHANCE = 0.05
_HOME: dict[int, str] = {}


# DNS over TLS: resolver address -> the name on its certificate (all of these also validate DNSSEC).
DOT_HOSTS = {"80.152.203.134": "d.kekew.info", "80.153.146.105": "d.kekew.info", "217.91.179.72": "d.kekew.info",
             "15.204.135.28": "dns.sorcerousmachine.com",               # OpenNIC (see config.RECOMMENDED_RESOLVERS)
             "9.9.9.9": "dns.quad9.net", "149.112.112.112": "dns.quad9.net",
             "1.1.1.1": "one.one.one.one", "1.0.0.1": "one.one.one.one"}
DNS_OPTIONS: dict = {"encrypted": True}


def configure_dns(encrypted: bool = True) -> None:
    DNS_OPTIONS["encrypted"] = bool(encrypted)


def dot_query(ip: str, packet: bytes, timeout: float = 3.0, context=None):
    """One DNS query over TLS (RFC 7858): the length-prefixed query to port 853 with the certificate checked against the
    resolver's name. Returns the answer bytes, or None (never falls back to plain text)."""
    import ssl
    host = DOT_HOSTS.get(ip)
    if host is None:
        return None
    ctx = context or ssl.create_default_context()
    try:
        with socket.create_connection((ip, 853), timeout=timeout) as raw, ctx.wrap_socket(raw, server_hostname=host) as tls:
            tls.settimeout(timeout)
            tls.sendall(len(packet).to_bytes(2, "big") + packet)
            head = b""
            while len(head) < 2:
                chunk = tls.recv(2 - len(head))
                if not chunk:
                    return None
                head += chunk
            want, data = int.from_bytes(head, "big"), b""
            while len(data) < want:
                chunk = tls.recv(want - len(data))
                if not chunk:
                    return None
                data += chunk
            return data if len(data) >= 12 else None
    except (OSError, ssl.SSLError):
        return None


def engine_defaults(persona: str | None) -> dict[str, float]:
    """The engine mix a persona uses when Settings leaves the engines alone (both UIs show it)."""
    return dict(PERSONA_SEARCH.get(persona or "", dict(zip(ENGINE_NAMES, SEARCH_WEIGHTS))))


def _default_weights() -> dict[str, float]:
    return {ep: w for ep, w in SEARCH_ENGINE_TIERS if w > 0}


@dataclass
class SearchMix:
    """One runner's engine choices and home engines. Never register user templates in the built-in lists."""
    weights: dict[str, float]  # endpoint -> positive weight
    typos: bool = False
    homes: dict[int, str] = field(default_factory=dict)
    custom_hosts: set[str] = field(default_factory=set)

    @classmethod
    def from_extras(cls, extras: ExtrasConfig | None) -> SearchMix:
        if extras is None:
            return cls(_default_weights())
        weights = extras.search_engines or engine_defaults(extras.persona)
        endpoints = dict(zip(ENGINE_NAMES, SEARCH_ENDPOINTS)) | extras.custom_search_engines
        enabled = {ep: weights[n] for n, ep in endpoints.items() if weights.get(n, 0) > 0}
        hosts = {urllib.parse.urlsplit(ep).hostname for ep in enabled if "{query}" in ep}
        return cls(enabled, extras.typos, custom_hosts=hosts)


# Standalone factories also work without a profile. A running app supplies its own mix.
_default_mix = SearchMix(_default_weights(), homes=_HOME)


def configure_search(weights: dict | None = None, typos: bool = False, persona: str | None = None) -> None:
    """Set the built-in engine mix for standalone factories."""
    from .config import ExtrasConfig

    mix = SearchMix.from_extras(ExtrasConfig(search_engines=weights or {}, persona=persona or "", typos=typos))
    with _ENGINE_LOCK:
        _default_mix.weights = mix.weights
        _default_mix.typos = mix.typos
        _HOME.clear()


def _current_weights() -> list[float]:
    return [_default_mix.weights.get(ep, 0.0) for ep in SEARCH_ENDPOINTS]


def add_typo(rng, query: str) -> str:
    """One small, human slip in one word: swapped, doubled or dropped letter."""
    words = query.split(" ")
    idx = [i for i, w in enumerate(words) if len(w) >= 5 and w.isalpha()]
    if not idx:
        return query
    i = rng.choice(idx)
    w = words[i]
    j = rng.randint(1, len(w) - 2)
    kind = rng.random()
    if kind < 0.45 and w[j] != w[j + 1]:
        w = w[:j] + w[j + 1] + w[j] + w[j + 2:]          # swap two letters
    elif kind < 0.75:
        w = w[:j] + w[j] + w[j:]                         # double a letter
    else:
        w = w[:j] + w[j + 1:]                            # drop a letter
    words[i] = w
    return " ".join(words)

# No search engine gets more than this many searches from us in any hour, whatever the level. A busy person can
# do this many on one engine; much more from one address starts to draw CAPTCHAs.
MAX_SEARCHES_PER_ENGINE_PER_HOUR = 20
# An engine with a trace share (under 5%) gets only a trace of the searches, even while the main engines rest: without
# this, a full hour on Google and DuckDuckGo would send up to 20 searches to a Bing set to 1%.
TRACE_SHARE = 0.05


def hourly_cap(weight: float, total: float) -> int:
    """How many searches an hour an engine may get, from its share of the mix."""
    share = weight / total if total > 0 else 0.0
    if share >= TRACE_SHARE:
        return MAX_SEARCHES_PER_ENGINE_PER_HOUR
    return max(1, math.ceil(share * 2 * MAX_SEARCHES_PER_ENGINE_PER_HOUR))


_ENGINE_HITS: dict[str, list[float]] = {}
_ENGINE_LOCK = __import__("threading").Lock()


_ENGINE_COOLDOWN: dict[str, float] = {}     # endpoint -> time it may be used again


def search_host_problem(host: str) -> str | None:
    """Check every address the system resolver returns before visiting a user-supplied engine."""
    from . import geoban
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        for info in addresses:
            ip = ipaddress.ip_address(info[4][0])
            ip = getattr(ip, "ipv4_mapped", None) or ip
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                return "the address is not public"
            if geoban.shared().reason(str(ip)):
                return "the address is in a government range"
        if addresses:
            return None
    except (OSError, ValueError):
        pass
    return "could not check the address"


def _limit_key(endpoint: str) -> str:
    # Count custom engines by host, not by URL: a template change must not reset its limit.
    return urllib.parse.urlsplit(endpoint).hostname if "{query}" in endpoint else endpoint


def cool_down_engine(url: str, seconds: float, now: float | None = None, mix: SearchMix | None = None) -> str | None:
    """A search engine showed its robot check: leave it alone for a while (as a person would)."""
    import time as _t
    now = _t.time() if now is None else now
    host = urllib.parse.urlsplit(url).hostname
    for ep in (mix.weights if mix else SEARCH_ENDPOINTS):
        if host == urllib.parse.urlsplit(ep).hostname or (ep == _DDG and host == "html.duckduckgo.com"):
            with _ENGINE_LOCK:
                _ENGINE_COOLDOWN[_limit_key(ep)] = now + seconds
            return host
    return None


def pick_search_endpoint(rng, now: float | None = None, home_for: int | None = None, stick: float | None = None,
                         avoid: str | None = None, mix: SearchMix | None = None) -> str | None:
    """Weighted engine choice that skips any engine already at its hourly cap or cooling down.

    With `home_for` (an identity's id) the identity's home engine is used most of the time (`stick`, by default
    HOME_ENGINE_SHARE; 1.0 for a follow-up search), drawn once from the mix the first time. `avoid` leaves one engine
    out (a re-check of a search on another engine). None when every selected engine is resting: that search is skipped."""
    import time as _t
    now = _t.time() if now is None else now
    with _ENGINE_LOCK:
        for hits in _ENGINE_HITS.values():
            hits[:] = [t for t in hits if now - t < 3600]
        mix = mix or _default_mix
        total = sum(mix.weights.values())
        positive = [(ep, w) for ep, w in mix.weights.items() if ep != avoid]
        allowed = [(ep, w) for ep, w in positive
                   if len(_ENGINE_HITS.get(_limit_key(ep), [])) < hourly_cap(w, total)
                   and now >= _ENGINE_COOLDOWN.get(_limit_key(ep), 0)]
        if not allowed:
            return None  # wait rather than overrun an engine or send its query to an unselected one
        ep = None
        if home_for is not None and avoid is None:
            home = mix.homes.get(home_for)
            if home is None or home not in {p for p, _ in positive}:
                home = rng.choices([p for p, _ in positive], weights=[w for _, w in positive])[0]
                mix.homes[home_for] = home
                while len(mix.homes) > 500:
                    mix.homes.pop(next(iter(mix.homes)))
            share = HOME_ENGINE_SHARE if stick is None else stick
            if home in {p for p, _ in allowed} and rng.random() < share:
                ep = home                          # at its cap or cooling down: this one search goes elsewhere
        if ep is None:
            ep = rng.choices([p for p, _ in allowed], weights=[w for _, w in allowed])[0]
        _ENGINE_HITS.setdefault(_limit_key(ep), []).append(now)
        return ep


def home_engine(identity_id: int) -> str | None:
    """The identity's home engine, once it has searched (for the log and tests)."""
    return _HOME.get(identity_id)

# Curated thematic pools of real internet search topics:
REAL_INTERNET_THEMES: dict[str, list[str]] = {
    "tech": [
        "python", "linux", "docker", "kubernetes", "rust language", "git commands",
        "sqlite database", "bash scripting", "ssh keys setup", "arch linux",
        "raspberry pi projects", "home assistant", "nginx reverse proxy", "rest api",
        "tailwind css", "react components", "typescript tutorial", "dns record types",
    ],
    "cooking": [
        "sourdough bread recipe", "cast iron seasoning", "pasta carbonara authentic",
        "easy weeknight dinner", "air fryer chicken breast", "chocolate chip cookies chewy",
        "thai green curry paste", "vegetarian chili slow cooker", "meal prep containers",
        "french press ratio", "roasted root vegetables", "homemade pizza dough cold ferment",
    ],
    "travel": [
        "flight tracker live", "national park annual pass", "hiking boots lightweight",
        "camping checklist essentials", "carry on bag dimensions", "scenic train routes",
        "hotel booking discounts", "travel insurance comparison", "mountain trail conditions",
        "road trip map offline", "campsite reservation tips", "passport renewal expedited",
    ],
    "entertainment": [
        "movie showtimes today", "sci fi novels recommendations", "indie video games 2026",
        "soundtrack vinyl record", "streaming series release dates", "audio drama podcasts",
        "fantasy book series", "director commentary analysis", "concert tour dates",
        "tabletop board games strategy",
    ],
    "health_fitness": [
        "5k running schedule beginner", "morning mobility routine 10 min", "core strength exercises",
        "whey protein isolate reviews", "stretching for lower back", "healthy meal prep ideas",
        "kettlebell workout full body", "sleep tracking accuracy", "electrolyte hydration drinks",
    ],
    "science_nature": [
        "james webb space telescope images", "solar eclipse path map", "bird migration tracker",
        "mycelium network biology", "quantum computing fundamentals", "deep sea exploration discoveries",
        "renewable energy grid battery", "fossil discovery news", "night sky constellation guide",
    ],
    "home_daily": [
        "indoor plants low light tolerant", "compost tumbler bin", "drip irrigation raised bed",
        "soil ph test kit garden", "hand woodworking tools beginner", "post office hours tracking",
        "local public transit schedule", "recycling guidelines city", "lawn aeration schedule",
    ],
}

QUERY_PATTERNS = [
    "{topic}",
    "{topic} tutorial",
    "how to use {topic}",
    "best {topic} guide",
    "{topic} tips",
    "{topic} review",
    "how to fix {topic} issue",
    "what is {topic}",
    "{topic} vs {alt}",
    "{topic} beginner guide",
]

COMMON_TOPICS = [topic for topics in REAL_INTERNET_THEMES.values() for topic in topics]

def load_wordlist(path: str, fallback: list[str] | None = None) -> list[str]:
    from .paths import resolve_resource
    try:
        with open(resolve_resource(path), encoding="utf-8", errors="ignore") as fh:
            words = [w.strip() for w in fh if w.strip()]
        return words if words else (fallback or COMMON_TOPICS)
    except OSError:
        return fallback or COMMON_TOPICS


_SEARCH_HOSTS = ("google.", "duckduckgo.", "bing.", "brave.", "startpage.", "ecosia.", "mojeek.", "qwant.",
                 "yahoo.", "yandex.", "baidu.")


def _unwrap_redirect(href: str, base: str) -> str:
    """Resolve search-engine redirect links (DDG /l/?uddg=, Google /url?q=, Bing ck/a?u=a1<b64>)."""
    import base64
    absu = urllib.parse.urljoin(base, href)
    p = urllib.parse.urlparse(absu)
    qs = urllib.parse.parse_qs(p.query)
    for key in ("uddg", "q", "url"):
        if key in qs and qs[key][0].startswith("http"):
            return qs[key][0]
    if "u" in qs and qs["u"][0].startswith("a1"):
        try:
            raw = qs["u"][0][2:]
            return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
        except Exception:
            pass
    return absu


_ENGINE_BRANDS = ("google", "duckduckgo", "bing", "brave", "startpage", "ecosia", "mojeek", "qwant", "microsoft")


def extract_result_links(html: str, search_url: str, limit: int = 12) -> list[str]:
    """Organic result URLs from a SERP's HTML, in page order, one per site."""
    from .safety import safe_domain
    parser = _LinkExtractor()
    try:
        parser.feed(html)
    except Exception:
        pass
    seen_hosts = {urllib.parse.urlsplit(search_url).hostname}  # a provider's own controls are not results
    out: list[str] = []
    for href, text in zip(parser.links, parser.texts):
        u = _unwrap_redirect(href, search_url)
        p = urllib.parse.urlparse(u)
        host = (p.hostname or "").lower()
        if p.scheme not in ("http", "https") or not host or any(h in host for h in _SEARCH_HOSTS):
            continue
        if any(b in u.lower() for b in _ENGINE_BRANDS):        # the engine's own social profiles, apps…
            continue
        if len(" ".join(text.split())) < 12:                    # organic results have real titles
            continue
        if host in seen_hosts or not safe_domain(host):
            continue
        seen_hosts.add(host)
        out.append(u)
        if len(out) >= limit:
            break
    return out


@dataclass
class SearchTargetFactory:
    """Search noise: realistic queries from live/real sources, weighted engine choice,
    and click-through to a result (position-biased, like real users)."""
    rng: random.Random
    words: list[str]
    queries: object | None = None      # QuerySource; falls back to built-in topics
    html_mode: bool = True             # True for requests-based transport (needs server-rendered SERPs)
    mix: SearchMix = field(default_factory=lambda: _default_mix)

    def __post_init__(self) -> None:
        if self.queries is None:
            from .queries import QuerySource
            self.queries = QuerySource(self.rng, None, words=self.words)
        self._recheck: dict = {}            # identity id -> (query, first engine, source theme)

    def _url(self, endpoint: str, query: str) -> str:
        if self.html_mode and endpoint == _DDG:
            endpoint = _DDG_HTML
        encoded = urllib.parse.quote_plus(query)
        return endpoint.replace("{query}", encoded) if "{query}" in endpoint else endpoint + encoded

    def make(self, identity) -> Target | None:
        ident = getattr(identity, "id", None)
        again = self._recheck.pop(ident, None) if ident is not None else None
        if again is not None:                # the same search on another engine, as a person who did not find it does
            query, first, theme = again
            endpoint = pick_search_endpoint(self.rng, avoid=first, mix=self.mix)
            if endpoint:
                return Target(url=self._url(endpoint, query), note="same search, another engine",
                              role="search", theme=theme)
        if hasattr(self.queries, "next_with_theme"):
            query, origin, theme = self.queries.next_with_theme(identity)
        else:
            query, origin = self.queries.next(identity)
            theme = None
        follow = bool(getattr(self.queries, "last_follow", False))
        endpoint = pick_search_endpoint(self.rng, home_for=ident, stick=1.0 if follow else None, mix=self.mix)
        if not endpoint:
            return None
        if self.mix.typos and self.rng.random() < 0.08:
            query = add_typo(self.rng, query)
        if ident is not None and not follow and len(self.mix.weights) > 1 \
                and self.rng.random() < RECHECK_CHANCE:
            self._recheck[ident] = (query, endpoint, theme)
            while len(self._recheck) > 200:
                self._recheck.pop(next(iter(self._recheck)))
        return Target(url=self._url(endpoint, query), note=origin, role="search", theme=theme)

    def for_query(self, query: str, note: str | None = None, identity=None) -> Target | None:
        """A search for exactly this query, on the identity's home engine (or a weighted-random one without one)."""
        endpoint = pick_search_endpoint(self.rng, home_for=getattr(identity, "id", None), mix=self.mix)
        if not endpoint:
            return None
        return Target(url=self._url(endpoint, query), note=note, role="search")

    def result_target(self, html: str, search_url: str, prefer_host: str | None = None) -> Target | None:
        links = extract_result_links(html, search_url)
        if not links:
            return None
        # the top result about half the time, the rest falling off with position
        weights = [1.0] + [1.0 / (i + 1) ** 1.2 for i in range(1, len(links))]
        rest = sum(weights[1:])
        if rest:
            weights = [rest] + weights[1:]
        if prefer_host:                                   # looking for a particular site: it is the one clicked
            bare = prefer_host.lower().removeprefix("www.").split("/")[0]
            weights = [w * (50.0 if bare in (urllib.parse.urlparse(u).hostname or "").lower() else 1.0)
                       for w, u in zip(weights, links)]
        return Target(url=self.rng.choices(links, weights=weights)[0], referer=search_url, role="result")


class _LinkExtractor(HTMLParser):
    """Collects hrefs (self.links) and, in parallel, each link's visible text (self.texts)."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []
        self.texts: list[str] = []
        self._open: int | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            for k, v in attrs:
                if k.lower() == "href" and v:
                    self.links.append(v)
                    self.texts.append("")
                    self._open = len(self.links) - 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a":
            self._open = None

    def handle_data(self, data: str) -> None:
        if self._open is not None:
            self.texts[self._open] += data


@dataclass
class CrawlTargetFactory:
    """Random-walk link crawler with same-site containment."""
    rng: random.Random
    seeds: list[str]
    max_depth: int = 4
    same_site_only: bool = True
    domains: object | None = None     # DomainPool: real popular sites as start points
    domain_mix: float = 0.65          # share of walks that start at a ranked domain, not a configured seed

    def make(self, identity) -> Target:
        if self.domains is not None and (not self.seeds or self.rng.random() < self.domain_mix):
            if hasattr(self.domains, "visit_with_theme"):
                site, theme = self.domains.visit_with_theme()
            else:
                site, theme = self.domains.visit_host(), None
            return Target(url=f"https://{site}" + ("" if "/" in site else "/"), note="popular site", theme=theme)
        seeds = self.seeds or ["https://en.wikipedia.org/wiki/Special:Random"]
        return Target(url=self.rng.choice(seeds))

    def next_from(self, html: str, current_url: str) -> Target | None:
        parser = _LinkExtractor()
        try:
            parser.feed(html)
        except Exception:
            pass
        base = urllib.parse.urlparse(current_url)
        here = urllib.parse.urldefrag(current_url)[0]
        links: list[str] = []
        for href in parser.links:
            absu = urllib.parse.urldefrag(urllib.parse.urljoin(current_url, href))[0]
            p = urllib.parse.urlparse(absu)
            if p.scheme not in ("http", "https") or absu == here or not _looks_like_page(p):
                continue
            if self.same_site_only and p.netloc.lower() != base.netloc.lower():
                continue
            links.append(absu)
        if not links:
            return None
        return Target(url=self.rng.choice(links), referer=current_url)


_SKIP_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".css", ".js", ".json", ".xml",
             ".pdf", ".zip", ".mp4", ".mp3", ".woff", ".woff2", ".rss", ".atom")
_SKIP_PATH = ("login", "signin", "sign-in", "signup", "register", "logout", "account", "cart", "checkout",
              "action=edit", "action=history", "special:", "/edit", "oldid=", "printable=", "share", "mailto")
# Path parts that start a money step (crypto exchanges, banks, payment apps): the noise only reads public pages and
# never follows a link into buying, selling, sending, a wallet or identity checks. Whole path parts only, so pages
# like "/buying-guide" or "/sendgrid" stay readable.
_MONEY_STEPS = {"buy", "sell", "send", "swap", "trade", "wallet", "wallets", "deposit", "withdraw", "transfer",
                "pay", "payment", "payments", "onboarding", "kyc", "verify", "connect", "connect-wallet", "open-account",
                "apply", "enroll", "invest", "stake", "staking"}


def _looks_like_page(p) -> bool:
    """A link a reader would plausibly click: an HTML page, not an asset, form, account action or money step."""
    path = (p.path or "/").lower()
    tail = (path + "?" + p.query).lower()
    if path.endswith(_SKIP_EXT) or any(x in tail for x in _SKIP_PATH):
        return False
    return not any(part in _MONEY_STEPS for part in path.split("/"))


# --- raw crafted DNS packets (clearnet DNS engine, stdlib only) ---



QTYPE = {"A": 1, "AAAA": 28, "HTTPS": 65}


def build_dns_query(domain: str, qid: int, qtype: str = "A") -> bytes:
    """One DNS question (A by default; AAAA or HTTPS too), header + punctuated labels."""
    header = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    q = b"".join(bytes([len(part)]) + part.encode("ascii", "ignore")
                 for part in domain.split(".") if part) + b"\x00"
    return header + q + struct.pack(">HH", QTYPE[qtype], 1)


def parse_dns_names(answer: bytes) -> list[str]:
    """Minimal parser: names in the answer section only (no compression walk)."""
    names = []
    try:
        qd, an = struct.unpack(">HH", answer[4:8])
        i = 12
        for _ in range(qd):
            while answer[i]:
                i += answer[i] + 1
            i += 5
        for _ in range(an):
            i += 2
            if answer[i] & 0xC0 == 0xC0:
                i += 2
            else:
                while answer[i]:
                    i += answer[i] + 1
                i += 1
            rtype, _, _, rdlen = struct.unpack(">HHIH", answer[i:i + 10])
            i += 10 + rdlen
            # names: header + labels we can recover from the question echo
        _ = names
    except (IndexError, struct.error):
        return []
    return names


# Names a page load really asks for next: shared fonts, script and tag hosts that almost every site uses. Real
# names only: inventing hosts would produce NXDOMAINs, which is itself a tell.
PAGE_ASSET_HOSTS = [
    ("fonts.googleapis.com", 6), ("fonts.gstatic.com", 6), ("www.googletagmanager.com", 5), ("www.google-analytics.com", 4),
    ("ajax.googleapis.com", 3), ("cdnjs.cloudflare.com", 3), ("cdn.jsdelivr.net", 3), ("code.jquery.com", 2),
    ("www.gstatic.com", 4), ("www.google.com", 3), ("i.ytimg.com", 1), ("unpkg.com", 1),
]


class RelatedNames:
    """Names found on the pages the noise really opened: the sites they link to and load things from. Lookups drawn from
    them belong together, the way a browser's do, instead of each being a popular site picked on its own. Kept in memory
    only, for the last pages, and gone when the noise stops."""

    _HOST = re.compile(r"""(?:src|href)\s*=\s*["']?(?:https?:)?//([a-z0-9][a-z0-9.-]{2,80}\.[a-z]{2,18})(?=[/"'?#:\s>])""", re.I)

    def __init__(self, rng: random.Random, pages: int = 60):
        self.rng = rng
        self._pages: deque[tuple[str, list[str]]] = deque(maxlen=pages)
        self._lock = threading.Lock()

    def learn(self, url: str, html: str, deny=None) -> None:
        from .browser import host_listed
        site = (urllib.parse.urlparse(url).hostname or "").lower().removeprefix("www.")
        names: dict[str, None] = {}
        for h in self._HOST.findall(html[:400_000]):
            h = h.lower()
            if h.removeprefix("www.") != site and ".." not in h and not h.endswith((".onion", ".local", ".internal", ".test")) \
                    and not host_listed(h, deny):
                names[h] = None
        if site and names:
            with self._lock:
                self._pages.append((site, list(names)[:80]))

    def pick(self) -> tuple[str, str] | None:
        """(a name, the site it was found on), or None when no page has been opened yet."""
        with self._lock:
            if not self._pages:
                return None
            site, names = self.rng.choice(self._pages)
        return self.rng.choice(names), site

    def near(self, host: str) -> list[str]:
        """The names on the page that `host` is, or is named on."""
        h = host.lower().removeprefix("www.")
        with self._lock:
            return next((names for site, names in reversed(self._pages) if site == h or host in names), [])


def burst_hosts(rng: random.Random, pool=None, first: str = "", near: list[str] | None = None) -> list[str]:
    """The names a page load asks for right after the site's own: about 2 to 14 (usually 3 or 4), mostly shared
    asset hosts and the rest other popular sites (embeds, links). Never the site itself, never repeated."""
    k = max(2, min(14, round(rng.lognormvariate(1.3, 0.55))))
    out: list[str] = []
    hosts, weights = zip(*PAGE_ASSET_HOSTS, strict=True)
    for _ in range(k * 3):
        if len(out) >= k:
            break
        if near and rng.random() < 0.6:
            h = rng.choice(near)                        # from the very page that named this site
        elif pool is not None and rng.random() < 0.35:
            h = (pool.hostname() or "").removeprefix("www.")
        else:
            h = rng.choices(hosts, weights=weights)[0]
        if h and h != first and h not in out:
            out.append(h)
    return out


class DnsNoise:
    """Lookups of REAL, popular domains (Tranco ranking) to public resolvers, packets crafted by hand.

    Clearnet engine only: the Tor lane visits .onion sites and makes no DNS noise. Invented domains are
    never generated: a stream of NXDOMAINs is itself a tell.
    """

    def __init__(self, rng: random.Random, words: list[str] | None = None, domains=None, plan=None):
        from .domains import DomainPool
        self.rng = rng
        self.domains = domains or DomainPool(rng)
        self.plan = plan                     # DnsPlan; None = your normal (system) resolver

    def make_query(self) -> tuple[bytes, str, str]:
        """(packet, domain, server). server "system" = the OS resolver; else a resolver IP."""
        domain = self.domains.hostname()
        packet = build_dns_query(domain, qid=self.rng.randint(0, 0xFFFF))
        server = self.plan.pick()[0] if self.plan is not None else "system"
        if DNS_OPTIONS["encrypted"] and server != "system" and server not in DOT_HOSTS:
            server = self.rng.choice(list(DOT_HOSTS))      # a resolver that cannot do DNS over TLS: use one that can
        return packet, domain, server

    @staticmethod
    def resolve_system(domain: str, timeout: float = 4.0) -> bool:
        """Look the name up exactly as any app would: through the OS resolver (router/ISP/VPN DNS)."""
        import concurrent.futures
        ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            res = ex.submit(socket.getaddrinfo, domain, 443, 0, socket.SOCK_STREAM).result(timeout=timeout)
            from .observe import note
            for info in res[:4]:
                note(info[4][0], domain)
            return bool(res)
        except Exception:
            return False
        finally:
            ex.shutdown(wait=False)

    def fire(self, packet: bytes, server: str, timeout: float = 3.0) -> bool:
        """Send one query; return True if a parseable answer came back. To a secure resolver it goes over TLS (DNS over
        TLS, port 853, the certificate checked against the resolver's name) unless that was switched off."""
        if DNS_OPTIONS["encrypted"] and server in DOT_HOSTS:
            return dot_query(server, packet, timeout) is not None
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(timeout)
            sock.sendto(packet, (server, 53))
            data, _ = sock.recvfrom(512)
            return len(data) >= 12
        except OSError:
            return False
        finally:
            sock.close()

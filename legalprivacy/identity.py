"""Per-identity consistent fingerprints.

An identity is a pinned tuple (user agent, client hints, accept-language,
timing persona, query taste). Identities stay consistent for their lifetime
so traffic looks like distinct people instead of one rotating bot.

The UA pool mirrors *real, frequency-weighted* browser populations (several
Chrome majors circulate at once in real traffic — not just the newest).
Client hints are emitted ONLY for Chromium personas: Firefox and Safari do
not send them, and hinting on their UAs would be the giveaway. DNT is dead
(removed from Firefox in v135); Sec-GPC is opt-in and rare, so identities
send it with low probability, pinned per identity.
"""

from __future__ import annotations

import os
import random
import re
from dataclasses import dataclass

from .useragents import PERSONAS, build_pool, sample_entry

# The pool of user agents (browsers from the last two years, plus a few non-browser
# clients). Built in useragents.py from ua_catalog.py. See that module for why.
UA_POOL: dict[str, list[dict]] = build_pool()

LANGUAGE_POOL = [
    "en-US,en;q=0.9",
    "en-GB,en;q=0.8",
    "es-ES,es;q=0.9,en;q=0.6",
    "fr-FR,fr;q=0.9,en;q=0.5",
    "de-DE,de;q=0.9,en;q=0.5",
]

PERSONA_CLASSES = list(PERSONAS)

# fast / normal / slow pacing multipliers per persona
PACE_MULTIPLIERS = {"fast": 0.6, "normal": 1.0, "slow": 1.8}

# GREASE brand-lists observed in the wild (low-entropy client hints).
_CH_ANTIBRANDS = [
    '"Not_A Brand";v="8"',
    '"Not/A)Brand";v="99"',
    '"Not?A_Brand";v="24"',
    '"Not A(Brand";v="99"',
]

_SEC_FETCH_NAV = {
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
}


@dataclass
class Identity:
    id: int
    persona: str
    user_agent: str
    accept_language: str
    pace: str                 # fast | normal | slow
    query_taste: list[str]    # seed words this identity prefers
    chromium: bool = False    # Chromium personas carry client hints; others never
    mobile: bool = False
    platform: str = "Windows"
    gpc: bool = False         # Sec-GPC opt-in, pinned low-rate like real users
    device: str = ""          # phone model to emulate (mobile identities), e.g. "iPhone 13"
    own: bool = False         # this is your own browser, not someone else's from the library

    @property
    def pace_multiplier(self) -> float:
        return PACE_MULTIPLIERS[self.pace]


def _client_hints(identity: Identity) -> dict[str, str]:
    """Low-entropy client hints, brand list matched to the UA string.

    Only valid for Chromium personas. Firefox sends none, and a Sec-CH-UA on a
    Firefox UA is an instant non-human tell. Non-browser tools send none either.
    """
    if not identity.chromium:
        return {}
    major = re.search(r"Chrome/(\d+)", identity.user_agent)
    if major is None:                      # defensive: non-chromium UA string
        return {}
    v = major.group(1)
    notbrand = _CH_ANTIBRANDS[identity.id % len(_CH_ANTIBRANDS)]
    if "Chromium/" in identity.user_agent:  # Chromium-branded build
        brand_list = f'"Chromium";v="{v}", {notbrand}'
    else:                                   # Google Chrome
        brand_list = f'{notbrand}, "Chromium";v="{v}", "Google Chrome";v="{v}"'
    return {
        "Sec-CH-UA": brand_list,
        "Sec-CH-UA-Mobile": "?1" if identity.mobile else "?0",
        "Sec-CH-UA-Platform": f'"{identity.platform}"',
    }


def _query_taste(rng: random.Random, wordlist: list[str], size: int = 12) -> list[str]:
    from .engines import REAL_INTERNET_THEMES
    if not wordlist:
        themes = rng.sample(list(REAL_INTERNET_THEMES.values()), k=min(2, len(REAL_INTERNET_THEMES)))
        combined = [t for sub in themes for t in sub]
        return rng.sample(combined, min(size, len(combined)))
    # Sample from wordlist, filtering archaic noise when large dictionary files are used
    clean_pool = [w for w in wordlist if len(w) >= 3 and not w.startswith("'")] if len(wordlist) > 100 else wordlist
    pool = clean_pool or wordlist
    return rng.sample(pool, min(size, len(pool)))


def own_language() -> str:
    """The Accept-Language this computer's browser most likely sends, from the system's language."""
    import locale
    try:
        name = (locale.getlocale()[0] or "") if locale.getlocale()[0] else (os.environ.get("LANG") or "").split(".")[0]
    except ValueError:
        name = ""
    m = re.fullmatch(r"([a-z]{2,3})_([A-Z]{2})", name)
    if not m or m.group(1) == "en":
        return f"en-{m.group(2) if m else 'US'},en;q=0.9"
    lang, region = m.groups()
    return f"{lang}-{region},{lang};q=0.9,en-US;q=0.8,en;q=0.7"


def make_identity(rng: random.Random, ident_id: int, wordlist: list[str],
                  entry: dict | None = None) -> Identity:
    """Build one pinned identity from the shared RNG.

    `entry` is the user agent chosen by the UaChooser (rotation or pin). Without it, a
    user agent is drawn from the library the same way the chooser does.
    """
    if entry is None:
        entry = sample_entry(rng)
    persona = entry.get("persona", "own")
    language = rng.choice(LANGUAGE_POOL)
    if entry.get("own"):              # your own browser speaks your language: a German one with your user agent is not you
        language = own_language()
    return Identity(
        id=ident_id,
        persona=persona,
        user_agent=entry["ua"],
        accept_language=language,
        pace=rng.choice(["fast", "normal", "normal", "slow"]),
        query_taste=_query_taste(rng, wordlist),
        chromium=entry["chromium"],
        mobile=entry["mobile"],
        platform=entry["platform"],
        gpc=rng.random() < 0.06,
        device=entry.get("device", ""),
        own=bool(entry.get("own")),
    )


# What a real Chromium (measured against Chromium 153 on Linux, over HTTP/1.1) sends for a page navigation, in its order.
# `requests` would otherwise put its own User-Agent, Accept-Encoding, Accept and Connection first and use a shorter Accept.
CHROMIUM_ACCEPT = ("text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,"
                   "application/signed-exchange;v=b3;q=0.7")


def accept_encoding() -> str:
    """The content encodings this program can really decode, written the way Chrome writes them. A browser of this
    age says "gzip, deflate, br, zstd"; with the optional brotli and zstandard packages installed (the `parity`
    extra) so do we, otherwise we only claim what we can read, since a reply we cannot decode is worse than a tell."""
    try:
        from urllib3.util.request import ACCEPT_ENCODING
        have = [e.strip() for e in ACCEPT_ENCODING.split(",") if e.strip()]
    except Exception:
        have = ["gzip", "deflate"]
    return ", ".join(have or ["identity"])


# What each browser really sends, for a client that can decode all of it (curl_cffi can: br and zstd are built in). The
# plain `requests` lane still says only what it can decode (accept_encoding above).
_BROWSER_ENCODINGS = {"chromium": "gzip, deflate, br, zstd", "firefox": "gzip, deflate, br, zstd",
                      "safari": "gzip, deflate, br"}


def browser_family(identity: Identity) -> str:
    ua = identity.user_agent or ""
    if "Firefox/" in ua:
        return "firefox"
    if "Chrome/" in ua or "Chromium/" in ua:
        return "chromium"
    if "Safari/" in ua and "Version/" in ua:
        return "safari"
    return "other"


def browser_accept_encoding(identity: Identity) -> str:
    """The Accept-Encoding the identity's browser sends (for transports that decode everything)."""
    return _BROWSER_ENCODINGS.get(browser_family(identity), "gzip, deflate, br")


def firefox_accept_language(lang: str) -> str:
    """An Accept-Language rewritten the way Firefox writes it. Firefox spaces the weights evenly by the number of
    languages, with one decimal ("en-US,en;q=0.5" for two), where Chrome writes "en-US,en;q=0.9". A Firefox user
    agent with Chrome's weights is a tell, so plain-lane Firefox identities use Firefox's."""
    tags = [t.split(";")[0].strip() for t in (lang or "").split(",") if t.split(";")[0].strip()]
    if not tags:
        return "en-US,en;q=0.5"
    n = len(tags)
    out = [tags[0]]
    for i, t in enumerate(tags[1:], start=1):
        q = round((1 - i / n) * 10) / 10
        out.append(f"{t};q={q:g}" if q < 1 else t)
    return ",".join(out)


def _site_relation(url: str, referer: str) -> str:
    """Sec-Fetch-Site for a click from `referer` to `url`: same-origin, same-site or cross-site (as Chromium sends it)."""
    import urllib.parse as up
    a, b = up.urlsplit(referer), up.urlsplit(url)
    if (a.scheme, a.hostname, a.port or {"http": 80, "https": 443}.get(a.scheme)) == \
            (b.scheme, b.hostname, b.port or {"http": 80, "https": 443}.get(b.scheme)):
        return "same-origin"

    def site(h: str) -> str:
        parts = (h or "").lower().split(".")
        if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "net", "gov", "ac", "edu"):
            return ".".join(parts[-3:])
        return ".".join(parts[-2:])
    return "same-site" if site(a.hostname) == site(b.hostname) else "cross-site"


def referer_value(url: str, referer: str) -> str:
    """What Chromium puts in Referer by default (strict-origin-when-cross-origin): the whole address to the same site,
    only the origin to another one, nothing when going from https to http."""
    import urllib.parse as up
    a, b = up.urlsplit(referer), up.urlsplit(url)
    if a.scheme == "https" and b.scheme == "http":
        return ""
    if _site_relation(url, referer) == "same-origin":
        return up.urlunsplit((a.scheme, a.netloc, a.path or "/", a.query, ""))
    return f"{a.scheme}://{a.netloc}/"


def navigation_headers(identity: Identity, url: str = "", referer: str | None = None,
                       full_encodings: bool = False) -> dict[str, str]:
    """The request headers of a page visit, in the order and with the values a real browser uses. Chromium identities
    get the measured Chromium layout (same order, the full Accept string, Sec-Fetch-User, fetch-metadata that follows
    whether you arrived by click, and Referer where Chromium puts it). Firefox identities get Firefox's layout: its
    Accept-Language weights, Sec-Fetch-User and its "Priority: u=0, i". Others keep the general set.

    `full_encodings`: the transport decodes every encoding (curl_cffi), so say exactly what the browser says, not only
    what Python's own libraries can read; a Chrome that never offers zstd is a tell."""
    enc = browser_accept_encoding(identity) if full_encodings else accept_encoding()
    ref = referer_value(url, referer) if (referer and url) else ""
    if browser_family(identity) == "firefox":
        out: dict[str, str] = {"User-Agent": identity.user_agent,
                               "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                               "Accept-Language": firefox_accept_language(identity.accept_language),
                               "Accept-Encoding": enc}
        if ref:
            out["Referer"] = ref
        out["Connection"] = "keep-alive"
        out["Upgrade-Insecure-Requests"] = "1"
        out["Sec-Fetch-Dest"] = "document"
        out["Sec-Fetch-Mode"] = "navigate"
        out["Sec-Fetch-Site"] = _site_relation(url, referer) if (referer and url) else "none"
        out["Sec-Fetch-User"] = "?1"
        if identity.gpc:
            out["Sec-GPC"] = "1"
        out["Priority"] = "u=0, i"
        return out
    if not (identity.chromium and re.search(r"Chrome/(\d+)", identity.user_agent)):
        h = headers_for(identity)
        if ref:
            h["Referer"] = ref
        h["Accept-Encoding"] = enc
        return h
    ch = _client_hints(identity)
    out: dict[str, str] = {"Connection": "keep-alive"}
    out["sec-ch-ua"], out["sec-ch-ua-mobile"], out["sec-ch-ua-platform"] = (
        ch["Sec-CH-UA"], ch["Sec-CH-UA-Mobile"], ch["Sec-CH-UA-Platform"])
    out["Upgrade-Insecure-Requests"] = "1"
    out["User-Agent"] = identity.user_agent
    out["Accept-Language"] = identity.accept_language
    out["Accept"] = CHROMIUM_ACCEPT
    out["Sec-Fetch-Site"] = _site_relation(url, referer) if (referer and url) else "none"
    out["Sec-Fetch-Mode"] = "navigate"
    out["Sec-Fetch-User"] = "?1"
    out["Sec-Fetch-Dest"] = "document"
    if identity.gpc:
        out["Sec-GPC"] = "1"
    if ref:
        out["Referer"] = ref
    out["Accept-Encoding"] = enc
    return out


# What a browser sends for a subresource, by file type — measured against Chromium 159 and the app's own
# browser lane (Dec 4 2026, local test page). The navigation's Accept and Sec-Fetch-Dest: document are only
# for the page itself; a stylesheet, script or image carries its own type here, and the page as Referer.
SUBRESOURCE_ACCEPT = {
    "style": "text/css,*/*;q=0.1",
    "script": "*/*",
    "image": "image/jxl,image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    "font": "*/*",
    "video": "*/*",
    "audio": "*/*",
    "track": "text/vtt",
    "other": "*/*",
}

_SUBRESOURCE_DEST = ("style", "script", "image", "font", "video", "audio", "track")


def subresource_headers(identity: Identity, url: str, referer: str, kind: str,
                        full_encodings: bool = False) -> dict[str, str]:
    """Headers for one subresource fetch from `referer`, the way a browser sends it: the file type's own
    Accept and Sec-Fetch-Dest, no-cors, the site relation to the page, and the page as Referer. Never the
    navigation's headers — a browser never fetches an image as if it were a new page, and neither do we
    (the surveiller's-view harness caught the old code doing exactly that, Dec 4 2026). Navigation-only
    headers (Upgrade-Insecure-Requests, Sec-Fetch-User) are left out on purpose."""
    out: dict[str, str] = {"Connection": "keep-alive"}
    out.update(_client_hints(identity))
    out["User-Agent"] = identity.user_agent
    out["Accept-Language"] = (firefox_accept_language(identity.accept_language)
                              if browser_family(identity) == "firefox" else identity.accept_language)
    out["Accept"] = SUBRESOURCE_ACCEPT.get(kind, "*/*")
    out["Sec-Fetch-Site"] = _site_relation(url, referer)
    out["Sec-Fetch-Mode"] = "no-cors"
    out["Sec-Fetch-Dest"] = kind if kind in _SUBRESOURCE_DEST else "empty"
    if identity.gpc:
        out["Sec-GPC"] = "1"
    ref = referer_value(url, referer) if referer else ""
    if ref:
        out["Referer"] = ref
    out["Accept-Encoding"] = browser_accept_encoding(identity) if full_encodings else accept_encoding()
    return out


def headers_for(identity: Identity) -> dict[str, str]:
    """Headers pinned to this identity (no per-request rotation — that is the point)."""
    headers = {
        "User-Agent": identity.user_agent,
        "Accept-Language": identity.accept_language,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        # navigations carry fetch-metadata on every modern engine; it always
        # looks like a fresh top-level visit.
        "Upgrade-Insecure-Requests": "1",
        **_SEC_FETCH_NAV,
    }
    headers.update(_client_hints(identity))
    if identity.gpc:
        headers["Sec-GPC"] = "1"
    return headers

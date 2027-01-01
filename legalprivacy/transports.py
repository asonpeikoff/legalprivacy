"""Transports: neutral targets dispatched over clearnet or Tor.

Engines emit Target objects; transports own connection handling, IP
diversity, and failure semantics. Tor and clearnet do NOT share code paths
beyond this interface — isolation semantics differ too much.
"""

from __future__ import annotations

import asyncio
import binascii
import os
import random
import re
import socket
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any

try:
    import requests
except ImportError as exc:  # pragma: no cover
    raise ImportError("legalPrivacy v2 needs the 'requests' package (pip install requests)") from exc

from .identity import Identity
from .paths import getenv


@dataclass
class Target:
    url: str
    kind: str = "html"            # html | doh | dns | pkg | download | upload
    timeout: float = 25.0
    referer: str | None = None    # set on click-through / link-follow hits
    note: str | None = None       # e.g. query origin ("trends", "dataset"…), shown in the log
    role: str = "page"            # search | result | page
    dwell: float | None = None    # seconds a person would spend on this page (sessions)
    script: list[str] | None = None   # role 'chat': the messages to send, one after another
    size: int = 0                 # download: stop after this many bytes; upload: how many random bytes to send
    images: bool = False          # role 'chat': now and then attach a made-up picture through the page's file button
    watch: bool = False           # a video page: start the video (silent) and stay on it for `dwell` seconds
    accept_terms: bool = False    # role 'chat': the user switched chat noise on, which accepts the site's terms
    theme: str | None = None      # theme that led to this visit, not a guess based on the URL
    activity: bool = False        # a step of an activity (activities.py): the activity decides what comes after it

    @property
    def host(self) -> str:
        return urllib.parse.urlparse(self.url).netloc


class HitResult:
    def __init__(self, status: int | None, html: str = "", error: str | None = None):
        self.status = status
        self.html = html
        self.error = error
        self.latency_ms: float | None = None
        self.detail: str | None = None       # e.g. "click, 4 scrolls, 38% depth" from the browser
        self.bytes: int = 0                  # approximate data moved (0 = use len(html))
        self.via = ""                        # which browser opened it: own | app | plugin ("" = none, or not known)
        self.burst_answers = 0               # extra DNS names answered as part of this one hit

    @property
    def ok(self) -> bool:
        return self.status is not None and self.status < 400

    @property
    def dim_transport(self) -> bool:
        """429 or network error dims the lane (proxy dead / circuit burned)."""
        return self.status in (403, 429) or self.error is not None


class WrongThreadError(RuntimeError):
    """A browser driver used from a thread other than the one that started it. A driver is bound to its
    thread (Playwright's sync API runs its driver there), and another thread using it does not just fail —
    it breaks the driver for its own thread too — so transports raise this before making any driver call."""


class Transport:
    """Common interface: scheduler dispatches Targets; transports answer hits."""

    dimmed: bool = False


# --- The front of a page load -------------------------------------------------
# Website-fingerprinting research (WTF-PAD, Juarez et al. 2016; FRONT, Gong et al.,
# USENIX Security 2020) finds the first seconds of a page load carry most of the
# signal: a real browser's load is a burst — the page, then its images, stylesheets
# and scripts arriving together. A single bare GET has no burst at all, so a plain
# fetch stands out from a browser visit at a glance. The plain lanes therefore fetch
# a few of the page's own same-site subresources right after the page, in parallel
# with a small random stagger, so the visit's front looks like a browser's. Same-site only: no request
# ever goes to a third party the page happened to mention, so no tracker, font or ad
# host is ever touched; and a failed subresource never changes the visit's result —
# the page already loaded.
class _SubresourceParser(HTMLParser):
    """The files a browser fetches to show a page: image and media sources, stylesheet links, scripts.
    Each entry is (url, kind) — the kind is what the browser puts in Sec-Fetch-Dest for that fetch."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.urls: list[tuple[str, str]] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("img", "source") and a.get("src"):
            self.urls.append((a["src"], "image"))
        if tag in ("img", "source") and a.get("srcset"):
            self.urls.extend((p.strip().split()[0], "image") for p in a["srcset"].split(",") if p.strip())
        if tag == "video" and a.get("poster"):
            self.urls.append((a["poster"], "image"))
        if tag == "video" and a.get("src"):
            self.urls.append((a["src"], "video"))
        if tag == "audio" and a.get("src"):
            self.urls.append((a["src"], "audio"))
        if tag == "embed" and a.get("src"):
            self.urls.append((a["src"], "other"))
        if tag == "track" and a.get("src"):
            self.urls.append((a["src"], "track"))
        if tag == "link" and "stylesheet" in (a.get("rel") or "").lower() and a.get("href"):
            self.urls.append((a["href"], "style"))
        if tag == "script" and a.get("src"):
            self.urls.append((a["src"], "script"))


def _same_host(url: str, host: str) -> bool:
    return (urllib.parse.urlparse(url).hostname or "").lower().removeprefix("www.") == host


def subresource_urls(html: str, base_url: str, max_n: int, rng: random.Random) -> list[tuple[str, str]]:
    """Up to max_n same-site subresources from a page, as (url, kind) pairs, in random order
    (FRONT's randomized count)."""
    host = (urllib.parse.urlparse(base_url).hostname or "").lower().removeprefix("www.")
    p = _SubresourceParser()
    try:
        p.feed(html or "")
        p.close()
    except Exception:
        return []
    seen: list[tuple[str, str]] = []
    for u, kind in p.urls:
        u = (u or "").strip()
        if not u or u.startswith(("javascript:", "mailto:", "tel:", "data:", "#")):
            continue
        full = urllib.parse.urljoin(base_url, u).split("#")[0]
        if not full.startswith(("http://", "https://")) or not _same_host(full, host):
            continue
        if full not in [s[0] for s in seen]:
            seen.append((full, kind))
    rng.shuffle(seen)
    return seen[:max_n]


def fetch_subresources(fetch: Callable[[str, str], None], urls: list[tuple[str, str]], rng: random.Random,
                       sleep_fn: Callable[[float], None], max_parallel: int = 4,
                       stagger_max: float = 0.1) -> None:
    """Fetch each (url, kind) pair, ignoring every failure: the page already loaded, so a missing image
    or stylesheet changes nothing about the visit.

    Measured against a real browser (Dec 4 2026, local test page): a browser starts its subresources
    almost together — median gap 0.001s over a 0.077s span — while fetching one after another with
    0.05–0.4s gaps took 0.805s and was still easy to tell apart by timing alone. So the fetches run
    in parallel (up to `max_parallel` at once, the way a browser opens several connections to one host), each
    starting after only a small random stagger of 0–`stagger_max` seconds. Both numbers come from the
    session's shaping profile, so the burst's shape changes every session.
    `fetch` is called as fetch(url, kind) and must be safe to call from several threads at once: give it a
    thread-local session, never a shared one."""
    if not urls:
        return
    if len(urls) == 1:
        sleep_fn(rng.uniform(0.0, stagger_max))
        try:
            fetch(urls[0][0], urls[0][1])
        except Exception:
            pass
        return
    from concurrent.futures import ThreadPoolExecutor

    def _one(pair: tuple[str, str]) -> None:
        sleep_fn(rng.uniform(0.0, stagger_max))
        try:
            fetch(pair[0], pair[1])
        except Exception:
            pass

    with ThreadPoolExecutor(max_workers=min(max_parallel, len(urls))) as pool:
        list(pool.map(_one, urls))


async def fetch_subresources_async(fetch: Callable[[str, str], Any], urls: list[tuple[str, str]],
                                   rng: random.Random, max_parallel: int = 4,
                                   stagger_max: float = 0.1) -> None:
    """Fetch each (url, kind) pair, ignoring every failure: the page already loaded, so a missing image
    or stylesheet changes nothing about the visit.

    The async twin of fetch_subresources: the same parallel burst — up to `max_parallel` fetches at
    once, each starting after only a small random stagger of 0–`stagger_max` seconds — but every fetch
    runs as a task on the caller's single async session, so concurrent fetches to one host share that
    session's connection. That is the difference a surveiller can see: a browser multiplexes a page's
    subresources on one HTTP/2 connection, while one session per fetch opens a new connection per file.
    `fetch` is an async callable fetch(url, kind); the stagger uses asyncio.sleep.
    """
    if not urls:
        return
    sem = asyncio.Semaphore(max(1, max_parallel))

    async def _one(pair: tuple[str, str]) -> None:
        async with sem:
            await asyncio.sleep(rng.uniform(0.0, stagger_max))
            try:
                await fetch(pair[0], pair[1])
            except Exception:
                pass

    await asyncio.gather(*(_one(pair) for pair in urls))


# --- Fetching a page in pieces -------------------------------------------------
# Securitas (NSDI 2026, in-network) cuts attack accuracy by fragmenting packets; a
# client cannot fragment packets, but it can fragment *requests*: a big page fetched
# as several HTTP Range requests looks like a browser resuming pieces, not one long
# download. Only when the server says it does ranges (a 206 answer proves it) and
# only for pages big enough that pieces are plausible; anything else falls back to
# one plain GET, so a server that does not do ranges never notices. The 95.89%
# Securitas number is an in-network number and is NOT claimed for this client
# analogue — the test only proves the pieces arrive and the page still loads.
_FRAGMENT_MIN_BYTES = 32_768


def _total_from_content_range(value: str) -> int | None:
    """The full size from a `Content-Range: bytes 0-32767/123456` header, or None."""
    try:
        total = value.rsplit("/", 1)[1]
        return int(total)
    except (IndexError, ValueError):
        return None


def _range_chunks(total: int, n: int, rng: random.Random) -> list[tuple[int, int]]:
    """Split `total` bytes into `n` ranges with jittered boundaries — pieces of uneven
    size, the way a resuming browser's ranges land, never equal slices."""
    if n <= 1 or total <= 1:
        return [(0, total - 1)]
    step = total / n
    cuts = set()
    for i in range(1, n):
        lo = max(1, int(step * i - step * 0.25))
        hi = min(total - 1, int(step * i + step * 0.25))
        cuts.add(rng.randint(lo, hi))
    bounds = [0] + sorted(cuts) + [total]
    return [(bounds[i], bounds[i + 1] - 1) for i in range(len(bounds) - 1)]


def _fragmented_get(sess, url: str, headers: dict, proxies, timeout: float, chunks: int,
                    rng: random.Random, sleep_fn: Callable[[float], None]):
    """Fetch a page as Range-request pieces. Returns (status, text, detail) or None when
    the server does not do ranges, the page is small, or any piece fails — the caller
    then does one plain GET instead, so fragmentation never breaks a visit."""
    first_end = 32_767
    try:
        first = sess.get(url, headers={**headers, "Range": f"bytes=0-{first_end}"},
                         timeout=timeout, allow_redirects=True, proxies=proxies)
    except Exception:
        return None
    if first.status_code != 206:
        return None
    total = _total_from_content_range(first.headers.get("Content-Range", ""))
    if total is None:
        return None
    encoding = getattr(first, "encoding", None) or "utf-8"
    if total <= first_end + 1:
        return 200, first.content.decode(encoding, "replace"), "one piece: the page fit in the first range"
    # The rest of the page, split from where the first piece ended — never from zero,
    # or the pieces would overlap and the page would come back with bytes twice.
    rest = _range_chunks(total - first_end - 1, chunks - 1, rng)
    ranges = [(lo + first_end + 1, hi + first_end + 1) for lo, hi in rest]
    parts = [first.content]
    try:
        for lo, hi in ranges:
            sleep_fn(rng.uniform(0.02, 0.15))          # a short pause between pieces, like a resuming fetch
            resp = sess.get(url, headers={**headers, "Range": f"bytes={lo}-{hi}"},
                            timeout=timeout, allow_redirects=True, proxies=proxies)
            if resp.status_code != 206:
                return None
            parts.append(resp.content)
    except Exception:
        return None
    text = b"".join(parts).decode(encoding, "replace")
    return 200, text, f"fetched in {len(ranges) + 1} range requests"

    def hit(self, identity, target: Target) -> HitResult:
        raise NotImplementedError


def proxy_map(proxy: str | None) -> dict | None:
    """The proxy as requests and curl want it. With a plain socks5:// they look every name up on this computer first, so your
    normal DNS sees each site you meant to reach through the proxy; the "h" leaves the lookup to the proxy."""
    if not proxy:
        return None
    p = re.sub(r"^socks5://", "socks5h://", proxy.strip(), flags=re.I)
    p = re.sub(r"^socks4://", "socks4a://", p, flags=re.I)
    return {"http": p, "https": p}


def test_proxy(proxy_url: str, test_url: str = "http://1.1.1.1", timeout: float = 2.5) -> float | None:
    """Test a proxy for connectivity and latency in milliseconds; returns None if bad/slow."""
    try:
        t0 = time.time()
        proxies = proxy_map(proxy_url)
        resp = requests.head(test_url, proxies=proxies, timeout=timeout, allow_redirects=False)
        latency = (time.time() - t0) * 1000.0
        return latency if resp.status_code < 500 else None
    except Exception:
        return None


class ClearnetTransport(Transport):
    """Direct or proxied clearnet. Proxies are strictly optional and tested for health."""

    def __init__(self, proxy: str | None = None, proxy_pool: list[str] | None = None,
                 test_proxies: bool = False, max_latency: float = 3.0,
                 subresources: bool = True, max_subresources: int = 6,
                 rng: random.Random | None = None, sleep_fn: Callable[[float], None] | None = None):
        self.proxy = proxy
        self.proxy_pool = list(proxy_pool) if proxy_pool else ([proxy] if proxy else [])
        self.max_latency = max_latency
        self.dimmed = False
        self.subresources = subresources
        self.max_subresources = max_subresources
        self.rng = rng or random.Random()
        self.sleep_fn = sleep_fn or time.sleep
        self.fragment = False                 # big pages in Range-request pieces (from the session's profile)
        self.fragment_chunks = 3
        self.burst_stagger_max = 0.1
        self.burst_parallel = 4
        if test_proxies and self.proxy_pool:
            self.filter_healthy_proxies()

    def apply_shaping(self, profile) -> None:
        """Take a freshly drawn shaping profile: the burst's size, stagger and parallelism
        change with it, big pages may be fetched in pieces this session, and the
        transport's randomness is re-seeded so the burst order differs every session."""
        self.rng = random.Random(profile.seed)
        self.max_subresources = profile.burst_max
        self.burst_stagger_max = profile.burst_stagger_max
        self.burst_parallel = profile.burst_parallel
        self.fragment = profile.fragment
        self.fragment_chunks = profile.fragment_chunks

    def filter_healthy_proxies(self) -> list[str]:
        """Test and retain only fast, responsive proxies; discard slow or dead ones."""
        healthy = []
        for p in self.proxy_pool:
            lat = test_proxy(p, timeout=self.max_latency)
            if lat is not None:
                healthy.append(p)
        self.proxy_pool = healthy
        self.proxy = healthy[0] if healthy else None
        return healthy

    def hit(self, identity: Identity, target: Target) -> HitResult:
        from .identity import navigation_headers, subresource_headers
        proxies = proxy_map(self.proxy)
        if target.kind in ("download", "upload"):
            from .files import file_headers, transfer
            return transfer(target, proxies, file_headers(identity))
        headers = navigation_headers(identity, target.url, target.referer)
        try:
            # A fresh session with none of requests' own default headers, so the request carries exactly the
            # browser-ordered set above (and no cookies from an earlier visit) instead of requests' signature order.
            with requests.Session() as sess:
                sess.headers.clear()
                detail = None
                text = None
                if self.fragment and target.kind == "html":
                    frag = _fragmented_get(sess, target.url, headers, proxies, target.timeout,
                                           self.fragment_chunks, self.rng, self.sleep_fn)
                    if frag is not None:
                        status, text, detail = frag
                if text is None:
                    resp = sess.get(
                        target.url,
                        timeout=target.timeout,
                        allow_redirects=True,
                        proxies=proxies,
                        headers=headers,
                    )
                    status = resp.status_code
                    text = resp.text
                    content_type = resp.headers.get("Content-Type", "")
                else:
                    content_type = "text/html"
            if status == 202 and "duckduckgo.com" in target.url:
                status = 429                       # DuckDuckGo's bot check: back off, don't count a visit
            if self.subresources and status == 200 and "text/html" in content_type:
                # One session per worker thread, so connections get reused the way a browser reuses
                # them, without sharing a session across threads (requests sessions are not thread-safe).
                # Each fetch carries its own file type's headers, not the navigation's: a browser
                # fetches a stylesheet as a stylesheet, with the page as Referer.
                local = threading.local()
                sessions: list[requests.Session] = []

                def _session() -> requests.Session:
                    sess = getattr(local, "sess", None)
                    if sess is None:
                        sess = requests.Session()
                        sess.headers.clear()
                        local.sess = sess
                        sessions.append(sess)
                    return sess

                def _fetch(u: str, kind: str) -> None:
                    _session().get(u, timeout=min(target.timeout, 5.0), allow_redirects=True,
                                   proxies=proxies,
                                   headers=subresource_headers(identity, u, target.url, kind))

                fetch_subresources(_fetch, subresource_urls(text, target.url, self.max_subresources, self.rng),
                                   self.rng, self.sleep_fn, max_parallel=self.burst_parallel,
                                   stagger_max=self.burst_stagger_max)
                for sess in sessions:
                    sess.close()
            result = HitResult(status, text[:2_000_000])
            result.detail = detail
            return result
        except requests.RequestException as exc:
            return HitResult(None, error=str(exc))


def curl_cffi_available() -> bool:
    """Is the curl_cffi package installed? The plain lane needs it to look like a real browser."""
    try:
        import curl_cffi  # noqa: F401
        return True
    except ImportError:
        return False


# curl_cffi's impersonation targets, by browser family and version. The list is read from the installed curl_cffi, so a
# newer curl_cffi brings newer browsers with it (a Chrome 150 user agent used to get a Chrome 133 handshake, because this
# list was fixed at 133). The fixed list below is only used if curl_cffi cannot be asked.
_FALLBACK_TARGETS = ("chrome99", "chrome100", "chrome101", "chrome104", "chrome107", "chrome110", "chrome116", "chrome119",
                     "chrome120", "chrome123", "chrome124", "chrome131", "chrome133a", "chrome99_android",
                     "chrome131_android", "firefox133", "firefox135", "safari15_3", "safari15_5", "safari17_0",
                     "safari17_2_ios", "safari18_0", "safari18_0_ios")
_TARGETS_CACHE: dict[str, list] = {}


def _parse_target(name: str) -> tuple[str, tuple[int, ...], str] | None:
    """('chrome', (131,), '') for chrome131; ('safari', (18, 4), 'ios') for safari184_ios; None for others."""
    import re
    m = re.fullmatch(r"(chrome|firefox|safari)(\d+)(?:_(\d+))?a?(?:_(android|ios|macos))?", name)
    if not m:
        return None
    fam, digits, minor, variant = m.group(1), m.group(2), m.group(3), m.group(4) or ""
    if fam == "safari":
        if minor is not None:
            ver = (int(digits), int(minor))
        else:                                    # safari153 = 15.3, safari2601 = 26.0.1
            ver = tuple(int(x) for x in (digits[:2],) + tuple(digits[2:]))
    else:
        ver = (int(digits),)
    return fam, ver, variant


def impersonation_targets() -> list[tuple[str, tuple[int, ...], str, str]]:
    """(family, version, variant, target name) for every browser the installed curl_cffi can impersonate."""
    if "all" not in _TARGETS_CACHE:
        try:
            from curl_cffi.requests import BrowserType
            names = [b.value for b in BrowserType]
        except Exception:
            names = list(_FALLBACK_TARGETS)
        out = []
        for n in names:
            p = _parse_target(n)
            if p:
                out.append((p[0], p[1], p[2], n))
        _TARGETS_CACHE["all"] = sorted(out, key=lambda t: (t[0], t[2], t[1], t[3].endswith("a")))
    return _TARGETS_CACHE["all"]


def impersonate_for(user_agent: str) -> str:
    """The curl_cffi impersonation target matching a user agent: the browser it claims to be.

    Plain language: this is what makes the plain lane's handshake look like that browser's
    instead of Python's. A wrong target here is worse than none — a Chrome handshake on a
    Firefox user agent is an instant tell — so the mapping follows the user agent exactly:
    the same browser, on the same kind of device (phone or Mac where curl_cffi has one), at the
    newest version curl_cffi has that is not newer than the claimed one (or the oldest it has).
    """
    import re
    ua = user_agent or ""
    fam, ver, variant = "chrome", (131,), ""
    m = re.search(r"Firefox/(\d+)", ua)
    if m:
        fam, ver = "firefox", (int(m.group(1)),)
    else:
        m = re.search(r"Version/(\d+)(?:\.(\d+))?.*Safari/", ua)
        if m and "Chrome/" not in ua:
            fam, ver = "safari", (int(m.group(1)), int(m.group(2) or 0))
            variant = "ios" if re.search(r"iPhone|iPad|iPod", ua) else ""
        else:
            m = re.search(r"Chrome/(\d+)", ua)
            if m:
                ver = (int(m.group(1)),)
                variant = "android" if "Android" in ua else "macos" if "Macintosh" in ua else ""
            elif not re.search(r"Firefox|Safari|Chrome", ua):
                return "chrome131" if any(t[3] == "chrome131" for t in impersonation_targets()) else \
                    next((t[3] for t in reversed(impersonation_targets()) if t[0] == "chrome" and not t[2]), "chrome")
    cands = [t for t in impersonation_targets() if t[0] == fam and t[2] == variant]
    if not cands and variant:                    # no phone or Mac build of this one: the desktop build
        cands = [t for t in impersonation_targets() if t[0] == fam and t[2] == ""]
    if not cands:
        return "chrome131"
    below = [t for t in cands if t[1] <= ver]
    return (below[-1] if below else cands[0])[3]


class CurlCffiTransport(Transport):
    """The plain lane through curl_cffi: the same fetches as ClearnetTransport, but the
    TLS handshake and HTTP/2 settings are a real browser's (impersonation), so the
    visit is not trivially distinguishable by JA4 from any real browser — the plain
    `requests` lane is. Needs the `curl-cffi` package; when it is not installed the
    controller does not use this transport at all (see controller._plain_transport).
    Subresources use the same burst as the plain lane; big pages are not fragmented
    here — fragmentation lives on the `requests` lane (spec S-26).
    """

    def __init__(self, proxy: str | None = None, proxy_pool: list[str] | None = None,
                 subresources: bool = True, max_subresources: int = 6,
                 rng: random.Random | None = None, sleep_fn: Callable[[float], None] | None = None):
        try:
            import curl_cffi  # noqa: F401
        except ImportError as exc:
            raise ImportError("the plain lane needs the 'curl-cffi' package to look like a real "
                              "browser (pip install curl-cffi)") from exc
        self.proxy = proxy
        self.proxy_pool = list(proxy_pool) if proxy_pool else ([proxy] if proxy else [])
        self.dimmed = False
        self.subresources = subresources
        self.max_subresources = max_subresources
        self.rng = rng or random.Random()
        self.sleep_fn = sleep_fn or time.sleep
        self.burst_stagger_max = 0.1
        self.burst_parallel = 4
        # Cookies the sites set, kept per made-up person for as long as the app runs (in memory only, never on disk, and
        # never shared between identities). A person who comes back to a site brings its cookies; a client that never
        # has any, visit after visit from the same address, does not look like a person.
        self.keep_cookies = True
        self._jars: dict = {}

    def _restore_cookies(self, sess, identity: Identity) -> None:
        if not self.keep_cookies:
            return
        for c in self._jars.get(getattr(identity, "id", None), ()):
            try:
                sess.cookies.jar.set_cookie(c)
            except Exception:
                pass

    def _keep_cookies(self, sess, identity: Identity) -> None:
        ident = getattr(identity, "id", None)
        if not self.keep_cookies or ident is None:
            return
        try:
            self._jars[ident] = [c for c in sess.cookies.jar][:200]
        except Exception:
            return
        while len(self._jars) > 64:             # identities come and go: forget the oldest
            self._jars.pop(next(iter(self._jars)))

    def forget_cookies(self) -> None:
        self._jars.clear()

    def apply_shaping(self, profile) -> None:
        """Take a freshly drawn shaping profile: the burst's size, stagger and parallelism
        change with it, and the transport's randomness is re-seeded so the burst order
        differs every session."""
        self.rng = random.Random(profile.seed)
        self.max_subresources = profile.burst_max
        self.burst_stagger_max = profile.burst_stagger_max
        self.burst_parallel = profile.burst_parallel

    def hit(self, identity: Identity, target: Target) -> HitResult:
        proxies = proxy_map(self.proxy)
        if target.kind in ("download", "upload"):
            from .files import file_headers, transfer
            return transfer(target, proxies, file_headers(identity))
        # Check before creating the coroutine: asyncio.run cannot take it inside another loop.
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._hit_async(identity, target, proxies))
        return self._hit_sync(identity, target, proxies)

    async def _hit_async(self, identity: Identity, target: Target, proxies) -> HitResult:
        from curl_cffi import requests as crequests
        from .identity import navigation_headers, subresource_headers
        headers = navigation_headers(identity, target.url, target.referer, full_encodings=True)
        try:
            # One session for the whole visit — page and subresources together —
            # impersonating the identity's own browser: it starts with this identity's own
            # cookies (see _jars), and the handshake matches the claimed browser. One session also
            # means one connection: the subresource burst multiplexes on it the way a
            # browser's does, instead of each fetch opening its own connection (the old
            # per-fetch sessions were that tell, measured Dec 5 2026 on a local HTTP/2
            # server: six sessions, stream id 1 every time, where a real browser uses one).
            async with crequests.AsyncSession(impersonate=impersonate_for(identity.user_agent)) as sess:
                self._restore_cookies(sess, identity)
                resp = await sess.get(target.url, timeout=target.timeout, allow_redirects=True,
                                      proxies=proxies, headers=headers)
                status = resp.status_code
                if status == 202 and "duckduckgo.com" in target.url:
                    status = 429                       # DuckDuckGo's bot check: back off, don't count a visit
                text = resp.text
                if self.subresources and status == 200 and "text/html" in resp.headers.get("Content-Type", ""):
                    async def _fetch(u: str, kind: str) -> None:
                        await sess.get(u, timeout=min(target.timeout, 5.0), allow_redirects=True,
                                       proxies=proxies,
                                       headers=subresource_headers(identity, u, target.url, kind, full_encodings=True))
                    await fetch_subresources_async(
                        _fetch, subresource_urls(text, target.url, self.max_subresources, self.rng),
                        self.rng, max_parallel=self.burst_parallel, stagger_max=self.burst_stagger_max)
                self._keep_cookies(sess, identity)
                return HitResult(status, text[:2_000_000])
        except Exception as exc:
            return HitResult(None, error=str(exc))

    def _hit_sync(self, identity: Identity, target: Target, proxies) -> HitResult:
        from curl_cffi import requests as crequests
        from .identity import navigation_headers, subresource_headers
        headers = navigation_headers(identity, target.url, target.referer, full_encodings=True)
        try:
            # One session per visit, impersonating the identity's own browser, starting with
            # this identity's own cookies; the handshake matches the claimed browser.
            sess = crequests.Session(impersonate=impersonate_for(identity.user_agent))
            self._restore_cookies(sess, identity)
            resp = sess.get(target.url, timeout=target.timeout, allow_redirects=True,
                            proxies=proxies, headers=headers)
            status = resp.status_code
            if status == 202 and "duckduckgo.com" in target.url:
                status = 429                       # DuckDuckGo's bot check: back off, don't count a visit
            text = resp.text
            if self.subresources and status == 200 and "text/html" in resp.headers.get("Content-Type", ""):
                def _fetch(u: str, kind: str) -> None:
                    crequests.get(u, impersonate=impersonate_for(identity.user_agent),
                                  timeout=min(target.timeout, 5.0), allow_redirects=True,
                                  proxies=proxies,
                                  headers=subresource_headers(identity, u, target.url, kind, full_encodings=True))
                fetch_subresources(_fetch, subresource_urls(text, target.url, self.max_subresources, self.rng),
                                   self.rng, self.sleep_fn, max_parallel=self.burst_parallel,
                                   stagger_max=self.burst_stagger_max)
            self._keep_cookies(sess, identity)
            return HitResult(status, text[:2_000_000])
        except Exception as exc:
            return HitResult(None, error=str(exc))


class TorTransport(Transport):
    """Tor via a local SOCKS daemon.

    Circuit isolation: each identity gets a distinct SOCKS5 user:pass
    (user 'ident-<id>'), which the tor daemon maps to a distinct circuit.
    Local DNS resolution never happens — hostnames go to the circuit.
    """

    def __init__(self, socks: str = "127.0.0.1:9050", control: str | None = None,
                 identities_per_circuit: int = 8, control_password: str | None = None, share_browser: bool = False,
                 subresources: bool = True, max_subresources: int = 6,
                 rng: random.Random | None = None, sleep_fn: Callable[[float], None] | None = None):
        host, _, port = socks.partition(":")
        self.share_browser = share_browser       # Tor Browser uses this Tor too: never signal NEWNYM under it
        self.socks_host = host or "127.0.0.1"
        self.socks_port = int(port) if port else 9050
        self.control = control
        self.identities_per_circuit = identities_per_circuit
        self.control_password = control_password or getenv("TOR_CONTROL_PW")
        self.circuit_seed = binascii.hexlify(os.urandom(8)).decode()
        self.cookie_path: str | None = None    # set when a managed Tor owns the control port
        self.dimmed = False
        self.subresources = subresources
        self.max_subresources = max_subresources
        self.rng = rng or random.Random()
        self.sleep_fn = sleep_fn or time.sleep
        self.burst_stagger_max = 0.1
        self.burst_parallel = 4

    def apply_shaping(self, profile) -> None:
        """Take a freshly drawn shaping profile: the burst's size, stagger and parallelism
        change with it, and the transport's randomness is re-seeded so the burst order
        differs every session."""
        self.rng = random.Random(profile.seed)
        self.max_subresources = profile.burst_max
        self.burst_stagger_max = profile.burst_stagger_max
        self.burst_parallel = profile.burst_parallel

    def set_endpoint(self, socks: str, control: str | None, cookie_path: str | None = None) -> None:
        """Re-point at a (managed) Tor whose ports were chosen at launch time."""
        host, _, port = socks.partition(":")
        self.socks_host, self.socks_port = host or "127.0.0.1", int(port) if port else 9050
        self.control, self.cookie_path = control, cookie_path

    def _socks_proxies(self, identity: Identity) -> dict[str, str]:
        user = f"ident-{identity.id}-{self.circuit_seed}"
        uri = f"socks5h://{user}:{user}@{self.socks_host}:{self.socks_port}"
        return {"http": uri, "https": uri}

    def hit(self, identity: Identity, target: Target) -> HitResult:
        # Hard rule: nothing ordinary (clearnet) ever leaves through a Tor exit relay from the noise. Only .onion.
        if not is_onion_host(target.url):
            return HitResult(None, error=ONION_ONLY_REFUSAL)
        if target.kind in ("download", "upload"):
            if target.kind == "upload":
                return HitResult(None, error="refused: no uploads over Tor")
            from .files import transfer
            return transfer(target, self._socks_proxies(identity), dict(TOR_BROWSER_HEADERS), 120.0)
        headers = dict(TOR_BROWSER_HEADERS)
        url = target.url
        try:
            for _ in range(6):                    # follow redirects by hand, and only to other .onion addresses
                resp = requests.get(url, timeout=max(target.timeout, 60.0), allow_redirects=False,
                                    proxies=self._socks_proxies(identity), headers=headers)
                loc = resp.headers.get("Location") if resp.is_redirect else None
                if not loc:
                    text = resp.text
                    if self.subresources and resp.status_code == 200 and "text/html" in resp.headers.get("Content-Type", ""):
                        def _fetch(u: str, kind: str, page_url: str = url) -> None:
                            requests.get(u, timeout=60.0, allow_redirects=False,
                                         proxies=self._socks_proxies(identity),
                                         headers=_tor_subresource_headers(page_url, u, kind))
                        fetch_subresources(_fetch, subresource_urls(text, url, self.max_subresources, self.rng),
                                           self.rng, self.sleep_fn, max_parallel=self.burst_parallel,
                                           stagger_max=self.burst_stagger_max)
                    return HitResult(resp.status_code, text[:2_000_000])
                nxt = urllib.parse.urljoin(url, loc)
                if not is_onion_host(nxt):
                    return HitResult(None, error="the onion site redirected to an ordinary website; "
                                     "not followed (the Tor lane only visits .onion sites)")
                url = nxt
            return HitResult(None, error="too many redirects")
        except requests.RequestException as exc:
            return HitResult(None, error=explain_tor_error(str(exc), f"{self.socks_host}:{self.socks_port}"))

    def renew_circuits(self) -> bool:
        """NEWNYM via the Tor control port, if configured. Best-effort. Skipped while Tor Browser is open on this Tor:
        a NEWNYM would turn over the circuits under the pages you have open there; each identity already has its own
        circuit through its own SOCKS login, so the noise does not need it."""
        if not self.control:
            return False
        if self.share_browser:
            from . import torbrowser
            if torbrowser.running(for_people_only=True):
                return False
        from .torcontrol import TorControl, TorControlError, split_hostport
        host, port = split_hostport(self.control, 9051)
        try:
            with TorControl(host, port, self.control_password, self.cookie_path, timeout=5) as c:
                c.newnym()
            return True
        except (TorControlError, OSError):
            return False

    def check_status(self) -> dict[str, Any]:
        """Inspect Tor daemon reachability and bootstrap state."""
        from .torcontrol import TorControl, TorControlError, split_hostport
        res: dict[str, Any] = {
            "socks_host": self.socks_host, "socks_port": self.socks_port,
            "socks_ok": False, "control_ok": False,
            "bootstrap": None, "version": None, "error": None,
        }
        try:
            with socket.create_connection((self.socks_host, self.socks_port), timeout=2):
                res["socks_ok"] = True
        except OSError as exc:
            res["error"] = f"SOCKS port unreachable: {exc}"
        if self.control:
            host, port = split_hostport(self.control, 9051)
            try:
                with TorControl(host, port, self.control_password, self.cookie_path, timeout=2) as c:
                    res["control_ok"] = True
                    res["version"] = c.getinfo("version")
                    res["bootstrap"] = c.getinfo("status/bootstrap-phase")
            except (TorControlError, OSError):
                pass
        return res

    def reconnect(self) -> bool:
        """Reset circuit seed and request fresh circuits via NEWNYM."""
        self.circuit_seed = binascii.hexlify(os.urandom(8)).decode()
        self.dimmed = False
        return self.renew_circuits()


# Tor Browser (Firefox ESR based) presents one uniform fingerprint to everyone so users blend
# into a single large anonymity set. Onion traffic that wears a random Chrome UA would stand
# out, so the onion lane mimics Tor Browser's uniform headers instead of per-identity ones.
from .useragents import latest_firefox_esr  # noqa: E402

TOR_BROWSER_HEADERS = {
    "User-Agent": f"Mozilla/5.0 (Windows NT 10.0; rv:{latest_firefox_esr()}.0) "
                  f"Gecko/20100101 Firefox/{latest_firefox_esr()}.0",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Accept-Encoding": "gzip, deflate, br",
    "Upgrade-Insecure-Requests": "1",
}


def tor_request_kwargs(socks_addr: str) -> dict:
    """proxies + headers for a request the app makes through Tor itself (a check, not the noise): a fresh random
    SOCKS login, so it gets a circuit of its own (never a fixed login like "test:test" that ties every check together),
    and Tor Browser's headers instead of "python-requests", which would mark the request as this app's."""
    import secrets
    login = f"{secrets.token_hex(6)}:{secrets.token_hex(6)}"
    px = f"socks5h://{login}@{socks_addr}"
    return {"proxies": {"http": px, "https": px}, "headers": dict(TOR_BROWSER_HEADERS)}

def _tor_subresource_headers(page_url: str, url: str, kind: str) -> dict[str, str]:
    """Tor Browser's headers for one subresource of an onion page: the lane's fixed Tor Browser base,
    with the file type's own Accept and fetch metadata, and the page as Referer — never the navigation's
    document headers. The navigation-only Upgrade-Insecure-Requests is left out, as a browser leaves it out."""
    from .identity import SUBRESOURCE_ACCEPT, _SUBRESOURCE_DEST, _site_relation, referer_value
    h = dict(TOR_BROWSER_HEADERS)
    h["Accept"] = SUBRESOURCE_ACCEPT.get(kind, "*/*")
    h["Sec-Fetch-Site"] = _site_relation(url, page_url)
    h["Sec-Fetch-Mode"] = "no-cors"
    h["Sec-Fetch-Dest"] = kind if kind in _SUBRESOURCE_DEST else "empty"
    ref = referer_value(url, page_url)
    if ref:
        h["Referer"] = ref
    h.pop("Upgrade-Insecure-Requests", None)
    return h


_TOR_ERRORS = [   # SOCKS5 reply codes from Tor, in plain English
    ("0xf0", "onion address not found (no hidden-service directory had it) — the site is offline or moved, or Tor could not reach a directory"),
    ("0xf1", "onion address is invalid"), ("0xf2", "onion site didn't respond (introduction failed)"),
    ("0xf3", "onion site didn't respond (rendezvous failed)"), ("0xf4", "onion site requires client authorization"),
    ("0xf5", "onion address is malformed"), ("0xf6", "onion connection timed out — onion sites are often slow"),
    ("0x01", "Tor couldn't reach the site (it may be offline)"), ("0x02", "Tor's rules refused this connection"),
    ("0x03", "the network is unreachable through Tor"), ("0x04", "the site is unreachable through Tor"),
    ("0x05", "the site refused the connection"), ("0x06", "timed out inside Tor"),
]


def explain_tor_error(msg: str, socks: str) -> str:
    low = msg.lower()
    for code, text in _TOR_ERRORS:
        if code in low:
            return text
    if "connection refused" in low or "error connecting to socks" in low:
        return f"Tor isn't accepting connections on {socks} (is it still starting?)"
    if "timed out" in low:
        return "timed out — onion sites are often slow; will try again later"
    return msg.splitlines()[0][:160]


ONION_ONLY_REFUSAL = "refused: the Tor lane only visits .onion sites, never ordinary websites"


def is_onion_host(url: str) -> bool:
    try:
        return (urllib.parse.urlparse(url).hostname or "").endswith(".onion")
    except ValueError:
        return False


def _identity_headers(identity: Identity) -> dict[str, str]:
    from .identity import headers_for
    return headers_for(identity)

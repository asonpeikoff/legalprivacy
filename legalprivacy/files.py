"""File transfers as noise: downloads of images, video, archives, documents and audio, and uploads of random size.

People move files: a photo here, a video there, a zip now and then. A connection that only ever loads small pages looks
unlike that, so now and then the noise fetches a real file and throws the bytes away, and sometimes sends a random-sized
block of random bytes to a public speed-test endpoint (never anything of yours).

Where the files come from: the Internet Archive's public collections, found through its search API: Flickr Commons photos
(images), the Prelinger Archives films (video), Project Gutenberg books (zip archives and documents) and open-source audio.
All of it is public and free to download. Each download is capped (default 20 MB, and it stops reading at the cap), the
chosen size varies a lot (small photos most of the time, an occasional big one), and the mix leans the way real use does:
mostly images, some video and archives, a few documents and tracks.
"""
from __future__ import annotations

import math
import os
import random
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

from .transports import HitResult, Target

IA_SEARCH = "https://archive.org/advancedsearch.php"
IA_META = "https://archive.org/metadata/{id}"
IA_ITEM = "https://archive.org/details/{id}"
IA_FILE = "https://archive.org/download/{id}/{name}"
UP_URL = "https://speed.cloudflare.com/__up"


def file_headers(identity=None) -> dict:
    """What a file transfer says it is: the browser of the made-up person doing it. (It used to say "legalPrivacy file noise",
    with the project's address: noise that introduces itself as noise.)"""
    if identity is None or not getattr(identity, "user_agent", ""):
        from .useragents import _this_os, build_pool
        ua = next(e["ua"] for e in build_pool()["desktop-firefox"] if e["platform"] == _this_os())
        return {"User-Agent": ua, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.5"}
    return {"User-Agent": identity.user_agent, "Accept": "*/*", "Accept-Language": identity.accept_language}

# kind -> (collection, formats we take, relative weight)
KINDS: dict[str, tuple[str, tuple[str, ...], int]] = {
    "image": ("flickrcommons", ("JPEG",), 55),
    "video": ("prelinger", ("512Kb MPEG4", "h.264", "Ogg Video"), 14),
    "archive": ("gutenberg", ("ZIP",), 14),
    "document": ("gutenberg", ("PDF", "EPUB", "Text"), 9),
    "audio": ("opensource_audio", ("VBR MP3",), 8),
}
DEFAULT_CAP = 20_000_000
UPLOAD_SHARE = 0.14


@dataclass
class Pick:
    url: str
    kind: str
    size: int
    name: str


def _get_json(url: str, params: dict | None = None, timeout: float = 20.0, headers: dict | None = None,
              proxies: dict | None = None) -> dict:
    import requests
    r = requests.get(url, params=params, timeout=timeout, headers=headers or file_headers(), proxies=proxies)
    r.raise_for_status()
    return r.json()


def wanted_size(rng: random.Random, cap: int) -> int:
    """A size a person might move: mostly small, sometimes large (log-normal, median about 1.5 MB), never over `cap`."""
    return int(min(cap, max(30_000, rng.lognormvariate(math.log(1_500_000), 1.3))))


class FileCatalog:
    def __init__(self, rng: random.Random | None = None, get_json: Callable[..., dict] | None = None):
        self.rng = rng or random.Random()
        self.headers: dict | None = None          # the made-up person looking for a file, and the way out: set before pick()
        self.proxies: dict | None = None
        self.get_json = get_json or (lambda url, params=None, timeout=20.0:
                                     _get_json(url, params, timeout, self.headers, self.proxies))
        self.pools: dict[str, list[str]] = {}

    def _refill(self, kind: str) -> None:
        coll, formats, _w = KINDS[kind]
        fmt = " OR ".join(f'format:"{f}"' for f in formats)
        data = self.get_json(IA_SEARCH, {"q": f"collection:{coll} AND ({fmt})", "fl[]": "identifier", "rows": 40,
                                         "output": "json", "sort[]": "random"})
        self.pools[kind] = [d["identifier"] for d in data.get("response", {}).get("docs", []) if d.get("identifier")]

    def pick(self, cap: int = DEFAULT_CAP, kind: str | None = None) -> Pick | None:
        """One file to download: a kind chosen by weight, an item of that kind, and the file of it closest to a size drawn at
        random (within `cap`). None when nothing fit after a few tries (the caller does something else)."""
        kinds = list(KINDS)
        kind = kind or self.rng.choices(kinds, weights=[KINDS[k][2] for k in kinds])[0]
        want = wanted_size(self.rng, cap)
        for _ in range(4):
            try:
                if not self.pools.get(kind):
                    self._refill(kind)
                ident = (self.pools.get(kind) or [None]).pop()
                if ident is None:
                    return None
                meta = self.get_json(IA_META.format(id=urllib.parse.quote(ident)))
            except Exception:
                return None
            formats = KINDS[kind][1]
            files = [f for f in meta.get("files", []) if f.get("format") in formats and "/" not in f.get("name", "/")
                     and str(f.get("size", "")).isdigit() and 5_000 <= int(f["size"]) <= cap]
            if not files:
                continue
            f = min(files, key=lambda x: abs(math.log(int(x["size"])) - math.log(want)) + self.rng.random() * 0.3)
            return self._picked(ident, kind, f)
        return None

    @staticmethod
    def _picked(ident: str, kind: str, f: dict) -> Pick:
        return Pick(IA_FILE.format(id=urllib.parse.quote(ident), name=urllib.parse.quote(f["name"])), kind, int(f["size"]), f["name"])

    def item(self, cap: int = DEFAULT_CAP, n: int = 1) -> dict | None:
        """An item with up to `n` of its files, and the pages a person passes on the way: the collection, then the item."""
        kinds = list(KINDS)
        kind = self.rng.choices(kinds, weights=[KINDS[k][2] for k in kinds])[0]
        coll, formats, _w = KINDS[kind]
        for _ in range(4):
            try:
                if not self.pools.get(kind):
                    self._refill(kind)
                if not self.pools.get(kind):
                    return None
                ident = self.pools[kind].pop()
                meta = self.get_json(IA_META.format(id=urllib.parse.quote(ident)))
            except Exception:
                return None
            files = [f for f in meta.get("files", []) if f.get("format") in formats and "/" not in f.get("name", "/")
                     and str(f.get("size", "")).isdigit() and 5_000 <= int(f["size"]) <= cap]
            if not files:
                continue
            self.rng.shuffle(files)
            title = (meta.get("metadata") or {}).get("title")
            return {"about": ("audio" if kind == "audio" else f"{kind}s") + " from the Internet Archive", "title": str(title or ident),
                    "pages": [IA_ITEM.format(id=coll), IA_ITEM.format(id=urllib.parse.quote(ident))],
                    "files": [self._picked(ident, kind, f) for f in files[:max(1, n)]]}
        return None


def human(n: float) -> str:
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB"


def upload_size(rng: random.Random, cap: int = 3_000_000) -> int:
    return int(min(cap, max(10_000, rng.lognormvariate(math.log(150_000), 1.2))))


def transfer(target: Target, proxies: dict | None, headers: dict | None, timeout: float | None = None) -> HitResult:
    """Do one download (read it all, keep nothing) or one upload (random bytes). The result counts the bytes moved."""
    import requests
    t0 = time.time()
    try:
        if target.kind == "download":
            cap = target.size or DEFAULT_CAP
            got = 0
            with requests.get(target.url, stream=True, timeout=timeout or max(target.timeout, 30.0), proxies=proxies,
                              headers=headers or file_headers(), allow_redirects=True) as r:
                for chunk in r.iter_content(65536):
                    got += len(chunk)
                    if got >= cap:
                        break
                status = r.status_code
            res = HitResult(status, "")
            res.bytes = got
            res.detail = f"downloaded {human(got)} in {time.time() - t0:.1f} s"
        else:
            n = target.size or 100_000

            r = requests.post(target.url, data=os.urandom(n), timeout=timeout or max(target.timeout, 30.0), proxies=proxies,
                              headers={**(headers or file_headers()), "Content-Type": "application/octet-stream"})
            res = HitResult(r.status_code, "")
            res.bytes = n
            res.detail = f"uploaded {human(n)} in {time.time() - t0:.1f} s"
        return res
    except requests.RequestException as exc:
        return HitResult(None, error=str(exc).splitlines()[0][:160])

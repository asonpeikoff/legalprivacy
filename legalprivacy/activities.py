"""Noise that looks like common tasks instead of page after page: shopping, reading up on something, watching videos,
getting files, and the same kinds of sitting on .onion sites.

Each activity has a beginning, a middle and an end. `next_step()` gives its next page (or file), `seen()` takes what came back,
and the page after that is one a person could have clicked there. The scheduler runs them (`Runner._activity_due`), mixed with
ordinary visits; several lanes can each be in the middle of one. Some are picked up again hours later.

Always: no cart, no checkout, no sign-in, nothing bought (`engines._looks_like_page`), no sound, nothing saved. On Tor only
.onion pages and files from the app's own list, never an upload. Everything here is in memory only.

The shops and video sites are ones that were tried with a real Firefox: their search works and their pages open.
"""
from __future__ import annotations

import random
import re
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field

from .transports import HitResult, Target

# host -> (search address, what a product's address looks like, departments, weight)
SHOPS: dict[str, tuple[str, str, frozenset[str], float]] = {
    "www.amazon.com": ("https://www.amazon.com/s?k={q}", r"/dp/[A-Z0-9]{10}",
                       frozenset(("kitchen", "home", "tools", "clothes", "books", "tech", "outdoor", "garden", "sport")), 5),
    "www.homedepot.com": ("https://www.homedepot.com/s/{q}", r"/p/[^/]+/\d{6,}", frozenset(("home", "tools", "garden", "kitchen")), 3),
    "www.ikea.com": ("https://www.ikea.com/us/en/search/?q={q}", r"/p/[a-z0-9-]+-s?\d{8}", frozenset(("home", "kitchen")), 3),
    "www.webstaurantstore.com": ("https://www.webstaurantstore.com/search/{q-}.html", r"^/[a-z0-9-]+/[0-9A-Z]{6,}\.html$",
                                 frozenset(("kitchen",)), 1.5),
    "www.thriftbooks.com": ("https://www.thriftbooks.com/browse/?b.search={q}", r"/w/[^/]+/\d+", frozenset(("books",)), 4),
    "www.zappos.com": ("https://www.zappos.com/{q-}", r"/p/[^/]+/product/\d+", frozenset(("clothes", "sport")), 3),
    "www.llbean.com": ("https://www.llbean.com/llb/search/?freeText={q}", r"/llb/shop/\d+", frozenset(("clothes", "outdoor")), 2.5),
}
GOODS: dict[str, tuple[str, ...]] = {
    "kitchen": ("cast iron skillet", "chef knife", "dutch oven", "cutting board", "stand mixer", "coffee grinder", "sheet pan",
                "electric kettle", "food storage containers", "pepper mill", "baking dish", "measuring cups"),
    "home": ("desk lamp", "bookshelf", "area rug", "shower curtain", "throw pillows", "nightstand", "wall mirror", "storage bins",
             "blackout curtains", "floor lamp", "picture frames", "laundry basket"),
    "tools": ("cordless drill", "tape measure", "step ladder", "socket set", "work gloves", "stud finder", "extension cord",
              "paint roller", "wood glue", "circular saw", "tool box"),
    "clothes": ("rain jacket", "wool socks", "slippers", "winter boots", "running shoes", "flannel shirt", "leather belt",
                "fleece pullover", "walking shoes", "winter gloves", "sandals"),
    "books": ("gardening", "world history", "mystery novels", "cookbooks", "astronomy", "biography", "woodworking",
              "children picture books", "science fiction", "drawing", "philosophy", "travel guides"),
    "tech": ("wireless mouse", "mechanical keyboard", "usb c hub", "phone charger", "bluetooth speaker", "webcam", "hdmi cable",
             "external hard drive", "noise cancelling headphones", "laptop stand", "wifi router"),
    "outdoor": ("camping chair", "tent", "sleeping bag", "cooler", "headlamp", "day pack", "water bottle", "duffel bag"),
    "garden": ("raised garden bed", "garden hose", "pruning shears", "potting soil", "bird feeder", "plant pots", "leaf rake",
               "seed starting tray", "watering can"),
    "sport": ("yoga mat", "dumbbells", "resistance bands", "basketball", "foam roller", "bike helmet", "jump rope", "tennis balls"),
}
THEME_GOODS: dict[str, tuple[str, ...]] = {          # what a persona's themes make someone shop for
    "Cooking": ("kitchen",), "Home & DIY": ("tools", "home"), "Gardening": ("garden",), "Fitness": ("sport", "clothes"),
    "Sports": ("sport", "clothes"), "Books": ("books",), "Authors and readers": ("books",), "Technology": ("tech",),
    "Gaming": ("tech",), "Data science": ("tech", "books"), "Travel": ("outdoor", "clothes"), "Science": ("books",),
    "Objectivism": ("books",), "Streaming & video": ("tech", "home")}
VIDEO_SITES: dict[str, tuple[str, str, float]] = {
    "www.youtube.com": ("https://www.youtube.com/results?search_query={q}", r"/watch\?v=[\w-]{11}", 5),
    "www.ted.com": ("https://www.ted.com/talks?q={q}", r"/talks/[a-z0-9]+_[a-z0-9_]{6,}$", 1),
}


@dataclass
class World:
    """What an activity may ask the app for. Every function here exists so that this module touches no network or settings."""
    rng: random.Random
    topic: Callable[[], str]                                  # a subject, from the same sources as the searches
    search: Callable[[str], Target | None]                    # a web search for it on one of the chosen engines
    blocked: Callable[[str], bool] = lambda host: False       # a site you really visit, or one that is resting
    themes: dict[str, float] = field(default_factory=dict)    # the persona's themes
    results: Callable[[str, str], list[str]] = lambda html, url: []     # the links of a page of search results
    files: Callable[[int], dict | None] = lambda n: None      # a public item with up to n files: {"pages": [...], "files": [Pick]}
    onion_site: Callable[[], str | None] = lambda: None       # one of the listed .onion sites that answered lately
    onion_links: Callable[[str, str], list[str]] = lambda html, url: []
    onion_files: Callable[[str], list[str]] = lambda host: []           # files pages of that site offered (each given once)


def _bare(host: str | None) -> str:
    return (host or "").lower().removeprefix("www.")


def _fill(template: str, words: str) -> str:
    return template.replace("{q-}", urllib.parse.quote(words.replace(" ", "-"))).replace("{q}", urllib.parse.quote_plus(words))


def site_links(html: str, page_url: str, host: str, pattern: str, limit: int = 40) -> list[str]:
    """The pages of one kind (products, videos) a page links to, in order, each once: same site, nothing to do with money."""
    from .engines import _LinkExtractor, _looks_like_page
    parser = _LinkExtractor()
    try:
        parser.feed(html or "")
    except Exception:
        pass
    want, out, seen = re.compile(pattern), [], set()
    for href in [*parser.links, *re.findall(r'"url":"(/watch\?v=[\w-]{11})', html or "")]:       # (YouTube builds its list from data)
        try:
            p = urllib.parse.urlparse(urllib.parse.urljoin(page_url, href))
        except ValueError:
            continue
        if p.scheme != "https" or _bare(p.hostname) != _bare(host):
            continue
        path = p.path + ("?" + p.query if "\\?" in pattern else "")
        m = want.search(path)
        if m is None or m.group(0) in seen or not _looks_like_page(p._replace(query="")):
            continue
        seen.add(m.group(0))
        # The address as far as the thing itself: the rest is where the click came from, or a place in the video.
        out.append(f"https://{p.hostname}{path[:m.end()]}")
    return out[:limit]


class Activity:
    """One task. Subclasses write `steps()`: it yields each page to open and gets what came back."""
    kind = ""

    def __init__(self, world: World):
        self.w, self.rng = world, world.rng
        self.about, self.fails, self.links, self.last_url = "", 0, [], None
        self.pending: Target | None = None
        self._result: HitResult | None = None
        self._run = self.steps()
        self._begun = False

    @property
    def label(self) -> str:
        return f"{self.kind}: {self.about}" if self.about else self.kind

    def steps(self):
        raise NotImplementedError

    def page(self, url: str, doing: str, dwell: float, **kw) -> Target:
        return Target(url=url, note=f"{self.kind}: {doing}", dwell=dwell, **{"timeout": 40.0, "referer": self.last_url, **kw})

    def next_step(self) -> Target | None:
        """What to open now, or None when it is over. The same answer until `seen` or `skipped` is called."""
        if self.pending is None and self.fails < 2:
            try:
                self.pending = self._run.send(self._result) if self._begun else next(self._run)
                self._begun, self._result = True, None
            except StopIteration:
                return None
            self.pending.activity = True
        return self.pending if self.fails < 2 else None

    def seen(self, target: Target, result: HitResult) -> None:
        self.pending = None
        if result.ok and not getattr(result, "login_wall", False):
            self.fails = 0
            self._result = result
            if target.kind == "html":
                self.last_url = getattr(result, "final_url", "") or target.url
        else:
            self.fails += 1                                    # two in a row, and the person gives up
            self._result = None

    def skipped(self) -> None:
        """The step could not be taken (a site you really visit, or one that is resting)."""
        self.pending, self._result = None, None
        self.fails += 1

    def later(self) -> bool:
        """True when it is picked up again hours after it ended."""
        return False

    def _search_first(self, words: str, doing: str):
        t = self.w.search(words)
        if t is not None:
            t.note, t.dwell = f"{self.kind}: {doing}", None
        return t

    def _from_top(self, links: list[str]) -> str:
        return links.pop(min(int(self.rng.expovariate(0.35)), len(links) - 1))


class Shopping(Activity):
    """Search (often for advice first), open a few products, compare, leave. About a third come back to the ones they liked."""
    kind = "shopping"

    def __init__(self, world: World, again: "Shopping | None" = None):
        self.again, self.liked, self.host = again, [], ""
        super().__init__(world)
        if again is not None:
            self.about, self.host = again.about, again.host

    def _want(self) -> tuple[str, str]:
        rng = self.rng
        themed = [(t, w) for t, w in self.w.themes.items() if t in THEME_GOODS]
        if themed and rng.random() < 0.7:
            dept = rng.choice(THEME_GOODS[rng.choices([t for t, _ in themed], weights=[w for _, w in themed])[0]])
        else:
            dept = rng.choice(list(GOODS))
        return dept, rng.choice(GOODS[dept])

    def steps(self):
        rng = self.rng
        if self.again is not None:                             # hours later: another look at the ones that were liked
            for url in self.again.liked[:rng.randint(1, 2)]:
                self.liked.append(url)
                yield self.page(url, f"another look ({self.about})", rng.uniform(20, 120), referer=None)
            if rng.random() < 0.5:
                return
        else:
            self.dept, self.about = self._want()
            if self.dept != "books" and rng.random() < 0.45:
                yield from self._advice()
            shops = [h for h, s in SHOPS.items() if self.dept in s[2] and not self.w.blocked(h)]
            if not shops:
                return
            self.host = rng.choices(shops, weights=[SHOPS[h][3] for h in shops])[0]
        template, pattern = SHOPS[self.host][:2]
        for words in (self.about, rng.choice(("best ", "small ", "large ", "")) + self.about)[:1 if rng.random() < 0.7 else 2]:
            r = yield self.page(_fill(template, words), f"looking for {words}", rng.uniform(12, 60), referer=None)
            listing = self.last_url
            found = site_links(r.html, self.last_url, self.host, pattern) if r is not None else []
            viewed: list[str] = []
            for n in range(min(len(found), rng.randint(3, 8) if words == self.about else 2)):
                url = self._from_top(found)
                r = yield self.page(url, "looking at one" if n == 0 else "comparing with another one",
                                    min(240.0, rng.lognormvariate(3.5, 0.7)), role="result", referer=listing)
                if r is not None:
                    viewed.append(url)
            if viewed:
                best = rng.choice(viewed)
                self.liked.append(best)
                if len(viewed) > 2 and rng.random() < 0.5:     # back to the one that was best
                    yield self.page(best, "back to the one that was best", rng.uniform(15, 90))

    def _advice(self):
        t = self._search_first(self.rng.choice(("best {}", "{} reviews", "{} buying guide")).format(self.about),
                               f"asking about the best {self.about}")
        if t is None:
            return
        r = yield t
        for url in (self.w.results(r.html, t.url) if r is not None else [])[:self.rng.randint(1, 2)]:
            yield self.page(url, f"reading about {self.about} choices", self.rng.uniform(25, 180), referer=None)

    def later(self):
        return self.again is None and bool(self.liked) and self.rng.random() < 0.35


class ReadingUp(Activity):
    """Search, open several results, ask again in other words, and go back to the best one for a proper read."""
    kind = "reading up"

    def steps(self):
        rng = self.rng
        self.about = self.w.topic()
        asked, good = self.about, []
        for turn in range(1 if rng.random() < 0.55 else 2):
            t = self._search_first(asked, f"searching {asked}")
            if t is None:
                break
            r = yield t
            listing = self.last_url
            found = [u for u in self.w.results(r.html, t.url) if u.startswith("https://")] if r is not None else []
            for n in range(min(len(found), rng.randint(3, 6) if turn == 0 else 2)):
                url = self._from_top(found)
                if self.w.blocked(urllib.parse.urlparse(url).hostname or ""):
                    continue
                r = yield self.page(url, "opening a result" if n == 0 else "opening another result",
                                    min(400.0, rng.lognormvariate(3.8, 0.9)), role="result", referer=listing)
                if r is not None:
                    good.append(url)
            asked = f"{self.about} {rng.choice(('explained', 'examples', 'history', 'guide', 'reviews', 'facts'))}"
        if len(good) > 1:
            yield self.page(rng.choice(good), "back to the best one", rng.uniform(90, 480))


class Watching(Activity):
    """Look for something, play a video, muted, for a moment or for a long while, then perhaps another."""
    kind = "watching"

    def steps(self):
        rng = self.rng
        self.about = self.w.topic()
        sites = [h for h in VIDEO_SITES if not self.w.blocked(h)]
        if not sites:
            return
        host = rng.choices(sites, weights=[VIDEO_SITES[h][2] for h in sites])[0]
        template, pattern, _ = VIDEO_SITES[host]
        r = yield self.page(_fill(template, self.about), f"looking for videos on {self.about}", rng.uniform(8, 40), referer=None)
        listing = self.last_url
        found, left = site_links(r.html, self.last_url, host, pattern) if r is not None else [], rng.uniform(10, 90) * 60
        for _ in range(rng.choice((1, 1, 2, 2, 3, 5))):
            if not found or left < 60:
                return
            # Some are left after a moment; most of the rest are watched for 3 to 45 minutes.
            stay = rng.uniform(15, 90) if rng.random() < 0.3 else min(2700.0, left, max(180.0, rng.lognormvariate(6.3, 0.7)))
            left -= stay
            r = yield self.page(self._from_top(found), "playing a video", stay, watch=True, role="result", referer=listing)
            if r is not None and rng.random() < 0.5:           # one of the videos suggested beside it
                found = [u for u in site_links(r.html, self.last_url, host, pattern) if u != self.last_url] or found
                listing = self.last_url


class GettingFiles(Activity):
    """Browse the Internet Archive's free collections, read an item's page, and download one of its files, or several in a row."""
    kind = "getting files"

    def steps(self):
        rng = self.rng
        item = self.w.files(rng.choice((1, 1, 2, 3, 5)))
        if not item:
            return
        self.about = item["about"]
        for i, url in enumerate(item["pages"]):
            yield self.page(url, "looking through a collection" if i == 0 else "reading about an item", rng.uniform(10, 90))
        for f in item["files"]:
            yield self.page(f.url, f"downloading {f.kind} ({f.size / 1e6:.1f} MB)", 0.0, kind="download", size=f.size, timeout=300.0)


class OnionSitting(Activity):
    """One .onion site, page after page, with its files fetched at the end. Modest: volunteers carry this traffic."""
    kind = "reading"

    def steps(self):
        rng = self.rng
        url = self.w.onion_site()
        if not url:
            return
        host, got = _bare(urllib.parse.urlparse(url).hostname), {url}
        self.about = "an onion site"
        for _ in range(rng.randint(4, 12)):
            r = yield self.page(url, "a page on the same onion site", min(600.0, rng.lognormvariate(4.1, 0.9)), timeout=60.0)
            links = [u for u in (self.w.onion_links(r.html, self.last_url) if r is not None else [])
                     if u not in got and _bare(urllib.parse.urlparse(u).hostname) == host]
            if not links:
                break
            url = rng.choice(links[:25])
            got.add(url)
        files = self.w.onion_files(host)
        for f in files[:rng.choice((0, 1, 1, 2, 4))]:
            yield self.page(f, "downloading from the onion site", 0.0, kind="download", size=6_000_000, timeout=180.0)


KINDS: dict[str, tuple[type[Activity], float]] = {      # switch in extras -> (class, how often)
    "act_reading": (ReadingUp, 0.40), "act_shopping": (Shopping, 0.30), "act_watching": (Watching, 0.16),
    "act_files": (GettingFiles, 0.14)}
SWITCHES = (*KINDS, "act_onion")
DATA_PER_DAY = 10_000_000_000          # past this much in a day, no more videos and files are started (your own limit still applies)


def draw(world: World, on: set[str], hour: float = 12.0) -> Activity | None:
    """A new activity of one of the kinds that are switched on and possible now. Videos are mostly an evening thing."""
    kinds = {k: w * (2.0 if k == "act_watching" and not 8 <= hour < 18 else 1.0) for k, (_, w) in KINDS.items() if k in on}
    if not kinds:
        return None
    return KINDS[world.rng.choices(list(kinds), weights=list(kinds.values()))[0]][0](world)

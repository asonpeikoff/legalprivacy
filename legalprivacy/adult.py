"""Adult sites in the noise: only for people who tick "Adult" (extras.adult, off by default).

The ordinary noise never searches for or opens adult sites (safety.py), and nothing here changes that: with the box off this
module is not used, and with it on only the sessions below go to these sites, from the fixed list here.

A session is one sitting, about once a day and mostly in the evening. Two kinds, as such sites come:
  * "tube" (Web 2.0): search on the site, open a video and stay on it, search again, and so on; or a few live rooms;
  * "classic" (Web 1.0): link lists, galleries and stories, read page after page.

Always: well-known public sites only, no account, no payment, nothing saved, never through Tor, never in your own Firefox
through the plugin. The search words are a short list of ordinary ones, and a link whose address hints at minors, force or
hidden filming is never followed (`clean_link`).
"""
from __future__ import annotations

import random
import re
import urllib.parse
from dataclasses import dataclass, field

# host -> (kind, how popular, its own search address). The big names of the public traffic rankings (Similarweb, Semrush).
SITES: dict[str, tuple[str, float, str | None]] = {
    "www.pornhub.com": ("tube", 12, "https://www.pornhub.com/video/search?search={q}"),
    "www.xvideos.com": ("tube", 10, "https://www.xvideos.com/?k={q}"),
    "xhamster.com": ("tube", 9, "https://xhamster.com/search/{q}"),
    "www.xnxx.com": ("tube", 8, "https://www.xnxx.com/search/{q}"),
    "www.eporner.com": ("tube", 5, "https://www.eporner.com/search/{q}/"),
    "spankbang.com": ("tube", 5, "https://spankbang.com/s/{q}/"),
    "www.redtube.com": ("tube", 3, "https://www.redtube.com/?search={q}"),
    "www.youporn.com": ("tube", 3, "https://www.youporn.com/search/?query={q}"),
    "www.tnaflix.com": ("tube", 3, "https://www.tnaflix.com/search?what={q}"),
    "www.tube8.com": ("tube", 2, "https://www.tube8.com/searches.html?q={q}"),
    "hqporner.com": ("tube", 2, "https://hqporner.com/?q={q}"),
    "www.drtuber.com": ("tube", 1, "https://www.drtuber.com/search/videos/{q}"),
    "www.youjizz.com": ("tube", 1, "https://www.youjizz.com/search/{q}-1.html"),
    "chaturbate.com": ("live", 5, None),
    "stripchat.com": ("live", 5, None),
    "bongacams.com": ("live", 2, None),
    "www.livejasmin.com": ("live", 2, None),
    "www.literotica.com": ("classic", 3, None),
    "www.freeones.com": ("classic", 2, None),
    "www.thehun.net": ("classic", 1, None),
}
PHRASES = ("amateur", "amateur couple", "homemade", "real couple", "milf", "massage", "blonde", "brunette", "redhead",
           "lesbian", "threesome", "pov", "romantic", "passionate", "cosplay", "vintage", "yoga", "lingerie", "big tits",
           "curvy", "office", "hotel", "shower", "outdoor", "compilation")
_REFINE = ("hd", "full video", "couple", "popular", "long")

# Never followed, whatever the site: addresses that hint at minors, force, relatives, or people filmed without knowing.
_NEVER = re.compile(
    r"teen|young|school|child|kid(?!man)|minor|under-?age|preteen|jailbait|lolita|barely|tiny|petite|daughter|\bson\b|brother|"
    r"sister|sibling|step|incest|family|rape|forc(e|ing)|abus|drunk|drug|sleep|passed-?out|unconscious|hidden|spy|voyeur|leak|"
    r"revenge|blackmail|animal|\bzoo|beast|1\d[- ]?(yo|year)", re.I)
# Pages about the site rather than on it, and anything that starts an account or a payment.
_SKIP = re.compile(r"premium|join|upgrade|token|credit|gift|upload|advertis|dmca|2257|privacy|terms|support|help|contact|"
                   r"/tag|/categor|/search|language|/user|/member|model-?program|affiliate|webmaster", re.I)
_VIDEO = re.compile(r"view_video|/video[s]?[-./]?[^/?]*\d|/watch/|/porn-video/|/hdporn/|/[a-z0-9]{5,8}/video/|/\d{5,}/?$|"
                    r"/videos/[^/]+-[^/]+", re.I)


def _bare(host: str | None) -> str:
    return (host or "").lower().removeprefix("www.")


def is_adult_host(host: str | None) -> bool:
    """One of the sites above, or a part of one (de.pornhub.com)."""
    h = _bare(host)
    return any(h == _bare(s) or h.endswith("." + _bare(s)) for s in SITES)


def clean_link(url: str, host: str) -> bool:
    """May a session on `host` open this link? The same site only, a page to look at, and nothing in _NEVER."""
    from .engines import _looks_like_page
    p = urllib.parse.urlparse(url)
    h = _bare(p.hostname)
    if p.scheme != "https" or not (h == _bare(host) or h.endswith("." + _bare(host))):
        return False
    tail = urllib.parse.unquote(p.path + "?" + p.query)
    return len(p.path) > 1 and not _NEVER.search(tail) and not _SKIP.search(tail) and _looks_like_page(p)


def pick_links(html: str, page_url: str, host: str, kind: str, limit: int = 40) -> list[str]:
    """Pages a person would open next from this one: videos on a tube site, any page of the site elsewhere. A link is
    judged by its text as well as its address."""
    from .engines import _LinkExtractor
    parser = _LinkExtractor()
    try:
        parser.feed(html or "")
    except Exception:
        pass
    here, out = urllib.parse.urldefrag(page_url)[0], []
    refused: set[str] = set()
    for href, text in zip(parser.links, parser.texts):
        try:
            url = urllib.parse.urldefrag(urllib.parse.urljoin(page_url, href))[0]
            ok = clean_link(url, host)
        except ValueError:                                     # a broken address on the page
            continue
        if _NEVER.search(text):                                # a picture link and a title link to the same page: both go
            refused.add(url)
        elif ok and url != here and url not in out and (kind != "tube" or _VIDEO.search(url)):
            out.append(url)
    return [u for u in out if u not in refused][:limit]


@dataclass
class Session:
    """One sitting on one site. `next_step()` gives the next page, `seen()` takes what came back."""
    rng: random.Random
    host: str
    until: float
    rounds: int = 1                                            # searches still to make (tube), or pages still to open
    phrase: str = ""
    lookup: str | None = None                                  # a web search for the site's name that comes first
    links: list[str] = field(default_factory=list)
    opens: int = 0                                             # videos still to open from the present results
    last_url: str | None = None
    started: bool = False

    @property
    def kind(self) -> str:
        return SITES[self.host][0]

    @classmethod
    def draw(cls, rng: random.Random, now: float, scale: float = 1.0, blocked=lambda host: False) -> "Session | None":
        hosts = [h for h in SITES if not blocked(h)]
        if not hosts:
            return None
        host = rng.choices(hosts, weights=[SITES[h][1] for h in hosts])[0]
        rounds = rng.randint(2, 5) if SITES[host][0] == "tube" else rng.randint(3, 8)
        return cls(rng=rng, host=host, until=now + rng.uniform(15, 75) * 60 * scale, rounds=rounds)

    def _search(self) -> str:
        """A new subject, or the last one narrowed."""
        if self.phrase and len(self.phrase.split()) < 3 and self.rng.random() < 0.35:
            word = self.rng.choice([w for w in _REFINE if w not in self.phrase])
            self.phrase = f"{self.phrase} {word}"
        else:
            self.phrase = self.rng.choice([p for p in PHRASES if p != self.phrase])
        return self.phrase

    def next_step(self, now: float):
        """The next page as a Target, or None when the sitting is over. Seconds on a page are before the speed setting."""
        from .transports import Target
        if now >= self.until:
            return None
        rng, template = self.rng, SITES[self.host][2]
        if self.lookup:
            url, self.lookup = self.lookup, None
            return Target(url=url, role="adult", note="adult: looking up the site", dwell=rng.uniform(4, 15))
        if not self.started:
            self.started = True
            return Target(url=f"https://{self.host}/", referer=self.last_url, role="adult", note="adult: the start page",
                          dwell=rng.uniform(8, 45), timeout=40.0)
        if self.links and self.opens > 0:
            self.opens -= 1
            url = self.links.pop(min(int(rng.expovariate(0.25)), len(self.links) - 1))      # mostly from near the top
            if self.kind == "classic":
                return Target(url=url, referer=self.last_url, role="adult", note="adult: reading", timeout=40.0,
                              dwell=rng.uniform(20, 240))
            # Many are left after a moment; some are watched for a good while.
            stay = rng.uniform(15, 90) if rng.random() < 0.35 else min(900.0, max(90.0, rng.lognormvariate(5.6, 0.6)))
            return Target(url=url, referer=self.last_url, role="adult", watch=True, dwell=stay, timeout=40.0,
                          note="adult: watching" + (" live" if self.kind == "live" else ""))
        if self.rounds <= 0:
            return None
        self.rounds -= 1
        self.links = []
        if template:
            q = self._search()
            sep = "+" if "?" in template else "-"
            return Target(url=template.format(q=q.replace(" ", sep)), referer=self.last_url, role="adult",
                          note=f"adult: searching {q}", dwell=rng.uniform(10, 60), timeout=40.0)
        return Target(url=f"https://{self.host}/", referer=self.last_url, role="adult", note="adult: back to the list",
                      dwell=rng.uniform(8, 40), timeout=40.0)

    def seen(self, target, result) -> None:
        """Keep the links of the page just read, so the next page is one a person could have clicked."""
        url = getattr(result, "final_url", "") or target.url
        if not is_adult_host(urllib.parse.urlparse(url).hostname):
            self.last_url = target.url
            return
        self.last_url = url
        if target.watch:
            return                                             # the present results are still there to go back to
        found = pick_links(result.html, url, self.host, self.kind)
        if found:
            self.links = found
            self.opens = self.rng.choice((1, 1, 2, 2, 3))

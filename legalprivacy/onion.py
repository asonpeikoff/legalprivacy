"""Onion (darknet) noise: v3 .onion address validation, seeds, and target factory.

Seeds are public, well-known sites that run official onion mirrors. Every
address is checked offline with the v3 checksum (sha3-256) so a mistyped or
corrupted address can never be dispatched. Users can add their own seeds.
"""
from __future__ import annotations

import base64
import hashlib
import random
import re
import urllib.parse
from dataclasses import dataclass, field

from .engines import _LinkExtractor
from .transports import Target

# (label, url) — official onion mirrors of lawful, public sites.
# Sources: the curated lists at dark.fail and tor.taxi. A seed is accepted only if
# two independent sources agree on the address (the other directory, or the
# project's own site), which guards against phishing clones; it must also pass
# the offline v3 checksum. Deliberately EXCLUDED: markets, drug/leak/exploit
# forums, adult sites, piracy sites, anonymous imageboards and government/
# law-enforcement sites — noise should
# never touch illicit or unmoderated content.
BUILTIN_ONION_SEEDS: list[tuple[str, str]] = [
    ("DuckDuckGo", "https://duckduckgogg42xjoc72x3sjasowoarfbgcmvfimaftt6twagswzczad.onion/"),
    ("Tor Project", "http://2gzyxa5ihm7nsggfxnu52rck2vv4rvmdlkiu3zzui5du4xyclen53wid.onion/"),
    ("The New York Times", "https://nytimesn7cgmftshazwhfgzm37qxb44r64ytbb2dj3x62d2lljsciiyd.onion/"),
    ("BBC", "https://www.bbcnewsd73hkzno2ini43t4gblxvycyac5aw4gnv7t2rccijh7745uqd.onion/"),
    ("ProPublica", "http://p53lf57qovyuvwsc6xnrppyply3vtqm7l6pcobkmyqsiofyeznfu5uqd.onion/"),
    ("Debian", "http://2s4yqjx5ul6okpp3f2gaunr2syex5jgbfpfvhxxbbjwnrsvbk5v3qbid.onion/"),
    ("Proton", "https://protonmailrmez3lotccipshtkleegetolb73fuirgj7r4o4vfu7ozyd.onion/"),
    ("Qubes OS", "http://qubesosfasa4zl44o4tws22di6kepyzfeqv3tg4e3ztknltfxqrymdad.onion/"),
    ("Riseup", "http://vww6ybal4bd7szmgncyruucpgfkqahzddi37ktceo3ah7ngmcopnpyyd.onion/"),
    ("Tech Learning Collective", "http://lpiyu33yusoalp5kh3f4hak2so2sjjvjw5ykyvu2dulzosgvuffq6sad.onion/"),
    ("Blockchair", "http://blkchairbknpn73cfjhevhla7rkp4ed5gg2knctvv7it4lioy22defid.onion/"),
    ("Mullvad VPN", "http://o54hon2e2vj6c7m3aqqu6uyece65by3vgoxxhlqlsvkmacw6a7m7kiad.onion/"),
    ("Njalla", "http://njallalafimoej5i4eg7vlnqjvmb6zhdh27qxcatdn647jtwwwui3nad.onion/"),
    ("keys.openpgp.org", "http://zkaan2xfbuxia2wpf7ofnkbz6r5zdbbvxbunvp5g2iebopbfc4iqmbad.onion/"),
    # Every address below was checked against the real site itself, not just a directory: a certificate-checked
    # `Onion-Location` header (tools/verify_onion_seeds.py), or the owner's own page naming the address
    # (Cryptostorm, ProPublica, BBC, Debian, DuckDuckGo via the Tor Project's support page). Directories
    # (dark.fail, tor.taxi, daunt.link) were used to find candidates, never as proof. The New York Times
    # address is announced by the Times itself but its page could not be read here, so it matches three
    # directories only. Markets, drug, hacking, adult, piracy and law-enforcement entries are never listed.
    ("Whonix", "http://dds6qkxpwdeubwucdiaord2xgbbeyds25rbsgr73tbfpqpt4a6vjwsyd.onion/"),
    ("OnionShare", "http://lldan5gahapx5k7iafb3s4ikijc4ni7gx5iywdflkba5y2ezyg6sjgyd.onion/"),
    ("Cryptostorm VPN", "http://stormwayszuh4juycoy4kwoww5gvcu2c4tdtpkup667pdwe4qenzwayd.onion/"),
    ("XMPP.is", "http://6voaf7iamjpufgwoulypzwwecsm2nu7j5jpgadav2rfqixmpl4d65kid.onion/"),
    # The Tor Project's own published list (onion.torproject.org): its public, human-facing pages.
    # Infrastructure hosts (monitoring, mail, staging, donor systems) are left out.
    ("Tor Project Blog", "http://pzhdfe7jraknpj2qgu5cz2u3i4deuyfwmonvzu5i3nyw4t4bmg7o5pad.onion/"),
    ("Tor Project Community", "http://xmrhfasfg5suueegrnc4gsgyi2tyclcy5oz7f5drnrodmdtob6t2ioyd.onion/"),
    ("Tor Project Support", "http://rzuwtpc4wb3xdzrj3yeajsvm3fkq4vbeubm2tdxaqruzzzgs5dwemlad.onion/"),
    ("Tor Project Forum", "http://v236xhqtyullodhf26szyjepvkbv6iitrhjgrqj4avaoukebkk6n6syd.onion/"),
    ("Tor Browser Manual", "http://dsbqrprgkqqifztta6h3w7i2htjhnq7d3qkh3c7gvc35e66rrcv66did.onion/"),
    ("Tor Specifications", "http://i3xi5qxvbrngh3g6o7czwjfxwjzigook7zxzjmgwg5b7xnjcn5hzciad.onion/"),
    ("Tor Research Portal", "http://xhqthou6scpfnwjyzc3ekdgcbvj76ccgyjyxp6cgypxjlcuhnxiktnqd.onion/"),
    ("Tor Metrics", "http://hctxrvjzfpvmzh2jllqhgvvkoepxb4kfzdjm6h7egcwlumggtktiftid.onion/"),
    ("Tor Project Newsletter", "http://a4ygisnerpgtc5ayerl22pll6cls3oyj54qgpm7qrmb66xrxts6y3lyd.onion/"),
    ("Tor Onion Services Guide", "http://ttevhjjsjxz6uqqcjkbig5cycd7n7xv7cmd6f5fcvrqaaa7f3bj36wad.onion/"),
    ("Snowflake", "http://oljlphash3bpqtrvqpr5gwzrhroziw4mddidi5d2qa4qjejcbrmoypqd.onion/"),
    ("Arti (Tor in Rust)", "http://hjirlp6fu47kox4cnede4zlvaeq672bibss3oxgmsnsc5mdxygqshbqd.onion/"),
    ("Stem (Tor library)", "http://mf34jlghauz5pxjcmdymdqbe5pva4v24logeys446tdrgd5lpsrocmqd.onion/"),
    ("Nyx (Tor monitor)", "http://3ewfgrt4gzfccp6bnquhqb266r3zepiqpnsk3falwygkegtluwuyevid.onion/"),
    ("Tor Style Guide", "http://7khzpw47s35pwo3lvtctwf2szvnq3kgglvzc22elx7of2awdzpovqmqd.onion/"),
    ("Tor Project GitLab", "http://eweiibe6tdjsdprb4px6rqrzzcsi22m4koia44kc5pcjr7nec2rlxyad.onion/"),
    ("Tails", "http://tzoz3bensgxyzs7da7lpgsn3a74h7hlbm4wa6ytq2tg6ktd57w22vqqd.onion/"),
    ("The Onion Router (history)", "http://tttyx2vwp7ihml3vkhywwcizv6nbwrikpgeciy3qrow7l7muak2pnhad.onion/"),
    # Added after ExoneraTor was removed. These three pass the v3 checksum, but NOT yet the Onion-Location check above
    # (that needs a Tor connection): run tools/verify_onion_seeds.py before trusting them.
    ("Kicksecure", "http://w5j6stm77zs6652pgsij4awcjeel3eco7kvipheu6mtr623eyyehj4yd.onion/"),
    ("Brave", "https://brave4u7jddbv7cyviptqjc7jusxh72uik7zt6adtckl5f4nwy2v72qd.onion/"),
    ("SecureDrop directory", "http://sdolvtfhatvsysc6l34d65ymdwxcujausv7k5jk4cy5ttzhjoi6fzvyd.onion/"),
    # Landing pages of news organisations' SecureDrop instances, from the official directory (securedrop.org/api/v1/directory/,
    # run by Freedom of the Press Foundation). Plain page visits only: the noise never submits anything. They are picked
    # rarely (see LOW_WEIGHT_NAME_PREFIX). Individuals and leak or whistleblower services in that directory are left out.
    ("SecureDrop: The Globe and Mail", "http://a4zum5ydurvljrohxqp2rjjal5kro4ge2q2qizuonf2jubkhcr627gad.onion/"),
    ("SecureDrop: CBC", "http://gppg43zz5d2yfuom3yfmxnnokn3zj4mekt55onlng3zs653ty4fio6qd.onion/"),
    ("SecureDrop: Der Spiegel", "http://q6vdlj2ukulrqk37piqgxucpcwtxzdjhvjzqrfbevuhrzimsgjltmpqd.onion/"),
    ("SecureDrop: The Economist", "http://mxmddqsh4jnr4gjan37ayin3fu5ecnejxge4wjhj4i45qq5djbxdjtad.onion/"),
    ("SecureDrop: News24", "http://uhmj4j5pnwbpmkebfze3qgjmkum465fvok376nxtpku5yvyv5takz6qd.onion/"),
    ("SecureDrop: Aftenposten AS", "http://tiykfvhb562gheutfnedysnhrxpxoztyszkqyroloyepwzxmxien77id.onion/"),
    ("SecureDrop: Bloomberg News", "http://ogdwaroarq4p6rnfn2hl4crvldyruyc2g24435qtxmd3twhevg7dsqid.onion/"),
    ("SecureDrop: Forbidden Stories", "http://fg25fqpu2dnxp24xs3jlcley4hp2inshpzek44q3czkhq3zffoqk26id.onion/"),
    ("SecureDrop: New York Times", "http://ej3kv4ebuugcmuwxctx5ic7zxh73rnxt42soi3tdneu2c2em55thufqd.onion/"),
    ("SecureDrop: The Guardian", "http://xp44cagis447k3lpb4wwhcqukix6cgqokbuys24vmxmbzmaq2gjvc2yd.onion/"),
    ("SecureDrop: Aftonbladet", "http://xm33ge4kupk5o66eqxcd2r4fqcplpqb2sbdduf5z2nw4g2jrxe57luid.onion/"),
    ("SecureDrop: NRK", "http://537ztcntpbmspja4mkpxldpsoc46mqlssnsaklqnfw3gnlpj5glcjgid.onion/"),
    ("SecureDrop: ProPublica", "http://33xu4yhum2eiisxm6fntaslayop76fvaqgt3ak5dakdm3t7cub25cead.onion/"),
    ("SecureDrop: The Washington Post", "http://vfnmxpa6fo4jdpyq3yneqhglluweax2uclvxkytfpmpkp5rsl75ir5qd.onion/"),
    ("SecureDrop: Dagbladet", "http://ydbpz5knb6ji3bdtahhm3wo7sed6lsy5vqnwfpnhpez4bquvoexbz7qd.onion/"),
    ("SecureDrop: Süddeutsche Zeitung", "http://udhauo3m3fh7v6yfiuornjzxn3fh6vlp4ooo3wogvghcnv5xik6mnayd.onion/"),
    ("SecureDrop: FT", "http://nqu6crmtnzs2hs5abo2uqni53yqsnnwqnerdxuzyz5yxairxlzjzt6yd.onion/"),
    ("SecureDrop: Forbes", "http://6zonlfhh7aqtfwoyvdlad3nxn6ljecx2k6tyyy3spt43nn54q6lvncid.onion/"),
    ("SecureDrop: Bloomberg Industry Group", "http://3qqupamfznjrai6p4td7epa6pvidpumas2xjsihat73z23f37l2y52id.onion/"),
]

LOW_WEIGHT_NAME_PREFIX = "SecureDrop: "     # these sites are picked about a quarter as often as the others
LOW_WEIGHT = 0.25

# Addresses that must never be visited, whatever a saved config, a user list or a link on a page says.
# ExoneraTor (the Tor Project's "was this IP a relay?" service) answered with a redirect to an ordinary clearnet
# site, which the lane correctly refuses to follow; it stays out for good.
BANNED_ONION_HOSTS: frozenset[str] = frozenset({
    "pm46i5h2lfewyx6l7pnicbxhts2sxzacvsbmqiemqaspredf2gm3dpad.onion",
})

def _host(url: str) -> str:
    return (urllib.parse.urlparse(url).hostname or "").lower()


def builtin_site_name(url: str) -> str | None:
    """The name of a built-in site, e.g. 'BBC', for any address on that site."""
    h = _host(url)
    for name, u in BUILTIN_ONION_SEEDS:
        if _host(u) == h:
            return name
    return None


def _names_file():
    from .paths import app_dir
    return app_dir() / "onion_names.json"


def learned_names() -> dict[str, str]:
    """Names the noise read off onion pages it visited (their <title>), by host, for sites that have no built-in name."""
    try:
        import json
        data = json.loads(_names_file().read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def learn_title(url: str, html: str) -> None:
    """Remember a page's <title> as the name of its site, once (never overwrites; short, plain text only)."""
    h = _host(url)
    if not h.endswith(".onion") or builtin_site_name(url) or not html:
        return
    m = _TITLE_RE.search(html[:20000])
    if not m:
        return
    import html as _html
    import json
    title = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", "", m.group(1)))).strip()
    title = re.split(r"\s[|\u2013\u2014-]\s", title)[0].strip()[:40]
    if len(title) < 3 or not any(c.isalpha() for c in title):
        return
    names = learned_names()
    if h in names:
        return
    names[h] = title
    try:
        f = _names_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(names, indent=1), encoding="utf-8")
    except OSError:
        pass


def site_label(url: str) -> str:
    """The best name we have for an onion address: built in, learned from its page, or a short form of the address."""
    n = builtin_site_name(url) or learned_names().get(_host(url))
    if n:
        return n
    h = _host(url).removesuffix(".onion")
    return f"Onion site {h[:6]}\u2026{h[-4:]}" if len(h) > 12 else f"Onion site {h}"


_ONION_RE = re.compile(r"^[a-z2-7]{56}$")


def is_valid_v3_onion(host: str) -> bool:
    """True iff `host` is a well-formed v3 onion address with a correct checksum."""
    h = host.strip().lower().rstrip(".")
    if h.endswith(".onion"):
        h = h[: -len(".onion")]
    h = h.rsplit(".", 1)[-1]          # ignore subdomains
    if not _ONION_RE.match(h):
        return False
    try:
        raw = base64.b32decode(h.upper())
    except Exception:
        return False
    pubkey, checksum, version = raw[:32], raw[32:34], raw[34:]
    if version != b"\x03":
        return False
    return hashlib.sha3_256(b".onion checksum" + pubkey + version).digest()[:2] == checksum


def is_onion_url(url: str) -> bool:
    try:
        host = urllib.parse.urlparse(url).hostname or ""
    except ValueError:
        return False
    return host.endswith(".onion") and is_valid_v3_onion(host)


def is_banned_onion(url_or_host: str) -> bool:
    """True for an address on BANNED_ONION_HOSTS (a URL or a bare host, any subdomain)."""
    h = (_host(url_or_host) if "://" in url_or_host else url_or_host.strip().lower()).rstrip(".")
    return any(h == b or h.endswith("." + b) for b in BANNED_ONION_HOSTS)


def clean_seed_list(urls: list[str]) -> tuple[list[str], list[str]]:
    """Split user-supplied seeds into (valid, rejected). Banned addresses are always rejected."""
    good, bad = [], []
    for raw in urls:
        u = raw.strip()
        if not u or u.startswith("#"):
            continue
        if "://" not in u:
            u = "http://" + u
        (good if is_onion_url(u) and not is_banned_onion(u) else bad).append(u)
    return good, bad


@dataclass
class OnionTargetFactory:
    """Random walk over onion sites: start at a seed, follow links, restart often.

    The walk stays on the current site, or hops to another site that is on the list (`follow_offsite`).
    It never follows a link to an onion address that is not on the list, so it can't wander into
    anything nobody vetted, and non-onion links are always ignored so it can never leak a clearnet request.
    """
    rng: random.Random
    seeds: list[str] = field(default_factory=lambda: [u for _, u in BUILTIN_ONION_SEEDS])
    max_depth: int = 3
    follow_offsite: bool = True
    timeout: float = 60.0

    def __post_init__(self) -> None:
        good, _ = clean_seed_list(self.seeds)
        self.seeds = good or [u for _, u in BUILTIN_ONION_SEEDS]
        # The walk only ever stays on a site from the list or hops to another site ON the list. It never
        # follows a link to an address nobody vetted, however a page links to it.
        self.allowed_hosts = {_host(u) for u in self.seeds}

    def _dwell(self) -> float:
        """How long a visit stays: mostly a quick look, sometimes a proper read, now and then a long one."""
        r = self.rng.random()
        if r < 0.55:
            return self.rng.uniform(8, 30)
        if r < 0.85:
            return self.rng.uniform(40, 120)
        return self.rng.uniform(150, 360)

    def _pick_seed(self) -> str:
        pool = [u for u in self.seeds if not is_banned_onion(u)] or self.seeds
        low = {_host(u) for n, u in BUILTIN_ONION_SEEDS if n.startswith(LOW_WEIGHT_NAME_PREFIX)}
        return self.rng.choices(pool, weights=[LOW_WEIGHT if _host(u) in low else 1.0 for u in pool])[0]

    def make(self, identity=None) -> Target:
        return Target(url=self._pick_seed(), timeout=self.timeout, dwell=self._dwell())

    def next_from(self, html: str, current_url: str) -> Target | None:
        links = self.links_from(html, current_url)
        return Target(url=self.rng.choice(links), timeout=self.timeout, dwell=self._dwell()) if links else None

    def links_from(self, html: str, current_url: str) -> list[str]:
        """The onion pages this one links to: on the same site, or on another site of the list (`follow_offsite`)."""
        parser = _LinkExtractor()
        try:
            parser.feed(html)
        except Exception:
            pass
        base_host = (urllib.parse.urlparse(current_url).hostname or "").lower()
        links = []
        for href in parser.links:
            absu = urllib.parse.urljoin(current_url, href)
            p = urllib.parse.urlparse(absu)
            if p.scheme not in ("http", "https") or not is_onion_url(absu) or is_banned_onion(absu):
                continue
            host = (p.hostname or "").lower()
            if host != base_host and not (self.follow_offsite and host in self.allowed_hosts):
                continue
            links.append(absu)
        return links

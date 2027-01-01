"""Activities: whole tasks (shopping, reading up, watching, getting files, sittings on .onion sites) instead of page after page."""
import random
import urllib.parse
from types import SimpleNamespace as NS

import pytest

from legalprivacy import activities as A
from legalprivacy import files as F
from legalprivacy.browser import link_path, video_note, watch_video
from legalprivacy.config import Profile, apply_overrides
from legalprivacy.members import member_profile
from legalprivacy.onion import OnionTargetFactory
from legalprivacy.scheduler import Budget, Lane, Runner
from legalprivacy.transports import HitResult, Target

ONION = "http://2gzyxa5ihm7nsggfxnu52rck2vv4rvmdlkiu3zzui5du4xyclen53wid.onion"
SEARCH = "https://duckduckgo.com/html/?q="
PRODUCTS = {"www.amazon.com": "/Thing-{n}/dp/B0000000{n:02d}/ref=sr_1_{n}?qid=5", "www.homedepot.com": "/p/Thing/1000{n:04d}",
            "www.ikea.com": "/us/en/p/thing-{n}-304498{n:02d}/", "www.webstaurantstore.com": "/thing/12345{n:02d}A.html",
            "www.thriftbooks.com": "/w/thing_a-b/25{n:03d}/", "www.zappos.com": "/p/thing/product/1004{n:03d}/color/3",
            "www.llbean.com": "/llb/shop/1246{n:02d}?page=thing&bc=4", "www.youtube.com": "/watch?v=abcdefgh{n:03d}&t=77s",
            "www.ted.com": "/talks/some_speaker_talk_number_{n}"}


def page(url: str) -> str:
    """A stand-in for what the site answers: its links, among the ones nobody may follow."""
    host = urllib.parse.urlparse(url).hostname
    links = ["/cart", "/gp/cart/view.html", "/checkout/buy", "/signin?next=/dp/B000000099", "https://elsewhere.example/dp/B000000001"]
    if host in PRODUCTS:
        links += [PRODUCTS[host].format(n=n) for n in range(1, 30)]
    if host.endswith(".onion"):
        links = [f"/page{n}" for n in range(20)] + ["https://www.example.com/clearnet", "/files/report.pdf"]
    return "".join(f'<a href="{u}">x</a>' for u in links)


def world(seed=1, **kw):
    rng = random.Random(seed)
    base = {"topic": lambda: "roman roads", "search": lambda q: Target(url=SEARCH + urllib.parse.quote_plus(q), role="search"),
            "results": lambda html, url: [f"https://site{n}.example/story" for n in range(10)],
            "files": lambda n: {"about": "images", "pages": ["https://archive.org/details/a", "https://archive.org/details/b"],
                                "files": [F.Pick(f"https://archive.org/download/b/{i}.jpg", "image", 90_000, "x") for i in range(n)]},
            "onion_site": lambda: ONION + "/", "onion_files": lambda host: [f"http://{host}/f{i}.pdf" for i in range(3)],
            "onion_links": OnionTargetFactory(rng=rng).links_from}
    return A.World(rng=rng, **{**base, **kw})


def play(act, answer=lambda t: HitResult(200, page(t.url)), limit=80):
    out = []
    while len(out) < limit and (t := act.next_step()) is not None:
        assert act.next_step() is t                                # the same step until it has been taken
        out.append(t)
        act.seen(t, answer(t))
    return out


@pytest.mark.parametrize("kind", [k for k, _ in A.KINDS.values()])
def test_every_activity_ends_and_only_opens_pages_a_reader_would(kind):
    for seed in range(150):
        steps = play(kind(world(seed)))
        assert 1 <= len(steps) < 40
        for t in steps:
            tail = urllib.parse.urlparse(t.url).path.lower()
            assert t.activity and t.url.startswith("https://") and t.kind in ("html", "download")
            assert not any(x in tail for x in ("cart", "checkout", "signin", "buy")) and "elsewhere" not in t.url


def test_shopping_looks_at_several_products_from_the_list_it_searched():
    compared = back = 0
    for seed in range(200):
        act = A.Shopping(world(seed, themes={"Cooking": 1.0}))
        steps = play(act)
        seen = [t for t in steps if t.role == "result"]
        assert len({t.url for t in seen}) >= 3
        assert all(urllib.parse.urlparse(t.referer).hostname == act.host and "ref=" not in t.url for t in seen)
        compared += len(seen) >= 4
        back += "back to the one" in steps[-1].note
    assert compared > 100 and back > 40


def test_a_shopper_sometimes_comes_back_to_what_was_liked():
    w = world(3)
    act = next(a for a in (A.Shopping(world(s)) for s in range(50)) if play(a) and a.later())
    again = A.Shopping(w, again=act)
    first = again.next_step()
    assert first.url == act.liked[0] and "another look" in first.note
    play(again)
    assert not again.later()                                       # once is enough


def test_reading_up_opens_several_results_and_returns_to_one():
    steps = [play(A.ReadingUp(world(s))) for s in range(60)]
    assert all(s[0].role == "search" and len([t for t in s if t.role == "result"]) >= 3 for s in steps)
    assert all(s[-1].note.endswith("back to the best one") and s[-1].url in {t.url for t in s[:-1]} for s in steps)


def test_videos_are_watched_for_a_moment_or_for_long_never_over_45_minutes():
    stays = [t.dwell for s in range(300) for t in play(A.Watching(world(s))) if t.watch]
    assert min(stays) < 60 and max(stays) > 1500 and max(stays) <= 2700
    assert 0.2 < sum(s < 100 for s in stays) / len(stays) < 0.45


def test_files_come_after_the_pages_that_lead_to_them():
    counts = set()
    for s in range(40):
        kinds = [t.kind for t in play(A.GettingFiles(world(s)))]
        assert kinds[:2] == ["html", "html"] and set(kinds[2:]) == {"download"}
        counts.add(len(kinds) - 2)
    assert {1, 2, 3, 5} == counts


def test_onion_sittings_stay_on_one_onion_site():
    host = urllib.parse.urlparse(ONION).hostname
    runs = [play(A.OnionSitting(world(s))) for s in range(80)]
    assert all(urllib.parse.urlparse(t.url).hostname == host and t.kind in ("html", "download") for r in runs for t in r)
    assert any(t.kind == "download" for r in runs for t in r) and max(len(r) for r in runs) > 8


def test_it_gives_up_after_two_dead_pages_in_a_row():
    assert all(len(play(A.Shopping(world(s)), lambda t: HitResult(503))) <= 2 for s in range(40))
    wall = HitResult(200, "x")
    wall.login_wall = True
    assert len(play(A.ReadingUp(world(1)), lambda t: HitResult(200, page(t.url)) if t.role == "search" else wall)) == 3
    act = A.Shopping(world(1))
    for _ in range(2):
        act.next_step()
        act.skipped()
    assert act.next_step() is None


def test_what_is_switched_off_is_never_drawn():
    w = world(1)
    assert {type(A.draw(w, {"act_reading", "act_files"})) for _ in range(60)} == {A.ReadingUp, A.GettingFiles}
    assert A.draw(w, set()) is None
    assert {type(A.draw(w, set(A.SWITCHES))) for _ in range(200)} == {k for k, _ in A.KINDS.values()}


# ── in the scheduler ──────────────────────────────────────────────────────────
def runner(monkeypatch, lanes=("clearnet",), extras=None, browser=True, seed=5, answer=None):
    p = Profile(name="t")
    p.extras.geoban = False
    apply_overrides(p, {"extras": {"long_sessions": False, "duck_chat": False, **(extras or {})}})
    clock = [1_000_000.0]
    sent = []

    def hit(identity, t):
        sent.append(t)
        clock[0] += 20
        return answer(t) if answer else HitResult(200, page(t.url) + "words " * 50)
    made = [Lane(name=n, transport=NS(is_browser=browser, can_watch=browser, hit=hit, dimmed=False),
                 engines=["onion"] if n == "tor" else ["search", "crawl"],
                 budgets={e: Budget(per_day=10 ** 6) for e in (["onion"] if n == "tor" else ["search", "crawl"])}) for n in lanes]
    r = Runner(p, made, wordlist=["word"], sleep_fn=lambda s: clock.__setitem__(0, clock[0] + s), clock=lambda: clock[0])
    r.rng.seed(seed)
    r.rate = r.rate or NS()
    r.local_hour_fn = lambda: 12.0
    monkeypatch.setattr(r, "_file_item", lambda lane, n: world().files(n))
    monkeypatch.setattr("legalprivacy.engines.pick_search_endpoint", lambda *a, **k: "https://duckduckgo.com/html/?q={q}")
    return r, sent


def drive(r, n=400):
    for _ in range(n):
        for lane in r.lanes:
            r.run_once_lane(lane, wait=False)


def test_activities_are_mixed_with_ordinary_visits(monkeypatch):
    r, sent = runner(monkeypatch)
    drive(r)
    steps = [t.activity for t in sent]
    assert 0.2 < sum(steps) / len(steps) < 0.75
    notes = {t.note.split(":")[0] for t in sent if t.activity}
    assert notes == {"shopping", "reading up", "watching", "getting files"}


def test_switches_low_data_and_a_plain_lane_are_obeyed(monkeypatch):
    def kinds(**kw):
        r, sent = runner(monkeypatch, **kw)
        drive(r, 500)
        return {t.note.split(":")[0] for t in sent if t.activity}
    assert kinds(extras=dict.fromkeys(A.SWITCHES, False)) == set()
    assert kinds(extras={"low_data": True}) == {"shopping", "reading up"}
    assert kinds(extras={"file_transfers": False, "act_reading": False}) == {"shopping", "watching"}
    assert kinds(browser=False) == {"reading up", "getting files"}


def test_no_more_videos_or_files_after_a_day_of_plenty(monkeypatch):
    r, sent = runner(monkeypatch)
    r.bytes_today = A.DATA_PER_DAY
    drive(r)
    assert {t.note.split(":")[0] for t in sent if t.activity} == {"shopping", "reading up"}


def test_the_sites_you_really_visit_are_left_alone(monkeypatch):
    r, sent = runner(monkeypatch)
    shops = set(A.SHOPS) | {"www.youtube.com"}
    r.guard = NS(blocks=lambda h: h in shops)
    drive(r, 500)
    assert not shops & {urllib.parse.urlparse(t.url).hostname for t in sent}


def test_tor_only_ever_opens_onion_addresses(monkeypatch):
    r, sent = runner(monkeypatch, lanes=("tor",))
    drive(r, 500)
    assert any(t.activity for t in sent)
    assert all((urllib.parse.urlparse(t.url).hostname or "").endswith(".onion") and t.kind != "upload" for t in sent)


def test_the_dashboard_says_what_it_is_in_the_middle_of(monkeypatch):
    from legalprivacy.gui_logic import activity_lines
    r, _sent = runner(monkeypatch)
    assert r.activities_now() == [] and activity_lines([]) == ""
    lane = r.lanes[0]
    lane.activity = A.Shopping(world(1))
    lane.activity.next_step()
    now = r.activities_now()
    assert now == [{"lane": "clearnet", "what": lane.activity.label}] and now[0]["what"].startswith("shopping: ")
    assert activity_lines([*now, {"lane": "tor", "what": "reading: an onion site"}]).endswith("reading: an onion site (Tor)")


def test_it_comes_back_hours_later(monkeypatch):
    r, sent = runner(monkeypatch, extras={"act_reading": False, "act_watching": False, "act_files": False})
    drive(r, 500)
    assert r.__dict__["_activity_later"]
    for i, (_due, act) in enumerate(r._activity_later):
        r._activity_later[i] = (0, act)
    sent.clear()
    drive(r, 300)
    assert any("another look" in (t.note or "") for t in sent)


def test_the_switches_hold_for_everyone_in_the_household():
    owner = Profile(name="t")
    owner.extras.act_watching = False
    p = member_profile(owner, {"name": "Sam"})
    assert p.extras.act_watching is False and p.extras.act_shopping is True


# ── videos in the browser ─────────────────────────────────────────────────────
def driver(rng=None):
    return NS(rng=rng or random.Random(1), act=NS(stopped=lambda: False, sleep=lambda s: None),
              watch=lambda s: {"seconds": s}, browse=lambda dwell=None: {"seconds": dwell})


def test_a_long_video_goes_on_by_itself_and_stops_itself():
    ran = []

    def run(js):
        ran.append(js)
        return True
    stats, left = watch_video(driver(), run, 1200)
    assert stats["playing"] and stats["seconds"] <= 110 and stats["seconds"] + left == 1200
    assert "1200000" in ran[-1] and "pause()" in ran[-1]
    assert "min" in video_note(left, stats)
    assert watch_video(driver(), lambda js: True, 40)[1] == 0.0


def test_no_video_means_a_short_look_not_45_minutes():
    stats, left = watch_video(driver(), lambda js: False, 2700)
    assert not stats["playing"] and left == 0 and stats["seconds"] <= 20 and video_note(left, stats) == "no video played"


def test_a_link_is_known_by_its_path():
    assert link_path("https://a.example/p/x?id=2") == "/p/x?id=2" and link_path("https://a.example/") == ""


def test_the_catalogue_gives_an_item_with_its_pages():
    meta = {"files": [{"name": f"{i}.jpg", "format": "JPEG", "size": "90000"} for i in range(4)]
            + [{"name": "big.jpg", "format": "JPEG", "size": "99000000"}]}
    cat = F.FileCatalog(random.Random(1), lambda u, p=None, timeout=20: {"response": {"docs": [{"identifier": "it"}]}} if p else meta)
    F_item = next(x for x in (cat.item(n=3) for _ in range(40)) if x and x["files"][0].kind == "image")
    assert len(F_item["files"]) == 3 and all(f.size < F.DEFAULT_CAP for f in F_item["files"])
    assert F_item["pages"][1] == "https://archive.org/details/it"

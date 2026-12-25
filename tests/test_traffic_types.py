"""The extra kinds of noise: crypto, banking, health, jobs, streaming, developer docs, local and gaming themes, the
personas built on them, and the rule that link-following never steps into buying, selling, sending or a wallet."""
import random
import urllib.parse
from collections import Counter

from legalprivacy import safety
from legalprivacy.engines import PERSONA_SEARCH, _looks_like_page
from legalprivacy.interests import CATEGORIES, PERSONA_RHYTHM, PERSONAS, Persona, query_for_site

NEW_THEMES = ("Cryptocurrency", "Banking & payments", "Health info", "Jobs & careers", "Streaming & video",
              "Developer docs", "Maps & local", "Gaming")
NEW_PERSONAS = ("Crypto enthusiast", "Job seeker", "Gamer", "Everyday adult")


def _host(site: str) -> str:
    return urllib.parse.urlparse("https://" + site).hostname or ""


def test_the_new_themes_exist_with_sites_searches_and_topics():
    for name in NEW_THEMES:
        cat = CATEGORIES[name]
        assert len(cat["sites"]) >= 10 and len(cat["queries"]) >= 5 and len(cat["topics"]) >= 10, name


def test_every_new_theme_site_passes_the_safety_rules_and_none_is_a_sign_in_or_money_step():
    for name in NEW_THEMES:
        for site in CATEGORIES[name]["sites"]:
            assert safety.safe_domain(_host(site)), site
            assert _looks_like_page(urllib.parse.urlparse("https://" + site)), site


def test_every_search_the_new_themes_can_make_is_a_safe_query():
    for name in NEW_THEMES:
        cat = CATEGORIES[name]
        for pattern in cat["queries"]:
            for topic in cat["topics"]:
                q = pattern.format(t=topic)
                assert safety.safe_query(q), (name, q)


def test_the_crypto_theme_is_public_reading_only():
    sites = CATEGORIES["Cryptocurrency"]["sites"]
    hosts = {_host(s) for s in sites}
    assert {"coinmarketcap.com", "www.coingecko.com", "mempool.space", "etherscan.io"} <= hosts
    for s in sites:
        low = s.lower()
        assert not any(w in low for w in ("login", "signin", "signup", "wallet", "api.", "/api", "trade", "buy", "sell")), s


def test_a_crypto_site_leads_to_a_crypto_search():
    q = query_for_site(random.Random(1), "coinmarketcap.com")
    assert q and safety.safe_query(q)


def test_link_following_never_steps_into_buying_selling_sending_or_a_wallet():
    def ok(url):
        return _looks_like_page(urllib.parse.urlparse(url))
    for url in ("https://www.coinbase.com/buy/bitcoin", "https://www.kraken.com/en-us/sell",
                "https://example.com/wallet", "https://example.com/send", "https://exchange.example/trade/BTC-USD",
                "https://bank.example/open-account", "https://pay.example/payments/new", "https://x.example/kyc/start",
                "https://x.example/staking", "https://x.example/connect-wallet"):
        assert not ok(url), url
    for url in ("https://www.coinbase.com/price/bitcoin", "https://example.com/buying-guide",
                "https://docs.sendgrid.com/intro", "https://mempool.space/block/abc", "https://example.com/news/trade-talks"):
        assert ok(url), url


def test_the_new_personas_are_complete_and_sum_to_one():
    for name in NEW_PERSONAS:
        mix = PERSONAS[name]
        assert abs(sum(mix.values()) - 1) < 1e-9 and set(mix) <= set(CATEGORIES), name
        assert name in PERSONA_RHYTHM and name in PERSONA_SEARCH, name
        assert all(w >= 0 for w in PERSONA_SEARCH[name].values()) and PERSONA_SEARCH[name]["Google"] <= 60


def test_the_crypto_persona_mostly_reads_crypto_sites():
    p = Persona(random.Random(5), "Crypto enthusiast")
    crypto = set(CATEGORIES["Cryptocurrency"]["sites"])
    picks = [p.site() for _ in range(3000)]
    share = sum(s in crypto for s in picks) / len(picks)
    assert 0.45 < share < 0.65


def test_renaissance_man_includes_a_little_crypto_streaming_and_local_browsing():
    mix = PERSONAS["Renaissance Man"]
    assert abs(sum(mix.values()) - 1) < 1e-9
    assert 0.03 <= mix["Cryptocurrency"] <= 0.08 and mix["Streaming & video"] > 0 and mix["Maps & local"] > 0
    assert abs(mix["Objectivism"] - 0.22) < 1e-9                       # the main parts are unchanged
    assert abs(mix["Data science"] + mix["AI tools"] + mix["Technology"] - 0.30) < 1e-9
    p = Persona(random.Random(9), "Renaissance Man")
    c = Counter(p.site() for _ in range(4000))
    assert sum(n for s, n in c.items() if s in CATEGORIES["Cryptocurrency"]["sites"]) > 0

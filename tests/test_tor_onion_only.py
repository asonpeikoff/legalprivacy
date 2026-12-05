"""The Tor lane visits .onion sites only: nothing ordinary ever leaves through a Tor exit relay from the noise."""
from legalprivacy.config import Profile, apply_overrides
from legalprivacy.identity import Identity
from legalprivacy.transports import Target, TorTransport


def _ident():
    return Identity.__new__(Identity)


def test_the_tor_transport_refuses_ordinary_websites_and_downloads(monkeypatch):
    import requests
    calls = []
    monkeypatch.setattr(requests, "get", lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("sent")))
    t = TorTransport()
    for tgt in (Target(url="https://archive.org/"), Target(url="https://example.com/a.jpg", kind="download", size=10),
                Target(url="http://example.onion.evil.com/")):
        r = t.hit(_ident(), tgt)
        assert r.status is None and "only visits .onion" in r.error
    assert not calls


def test_an_onion_redirect_to_an_ordinary_website_is_not_followed(monkeypatch):
    import requests

    class R:
        is_redirect, status_code, text = True, 302, ""
        headers = {"Location": "https://example.com/"}
    seen = []
    monkeypatch.setattr(requests, "get", lambda url, **k: seen.append(url) or R())
    t = TorTransport()
    t._socks_proxies = lambda ident: {}
    onion = "http://" + "a" * 56 + ".onion/"
    r = t.hit(_ident(), Target(url=onion))
    assert not r.ok and "redirected to an ordinary website" in r.error
    assert seen == [onion]


def test_tor_lane_engines_are_onion_only_whatever_else_is_on():
    p = Profile(name="t")
    apply_overrides(p, {"transports": {"tor": {"enabled": True, "onion": True}},
                        "extras": {"file_transfers": True, "packages": "on"}})
    assert p.active_engines("tor") == ["onion"]

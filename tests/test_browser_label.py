"""The dashboard's browser line names the browsers really running, not the first one found on disk."""
from legalprivacy.browser import (BrowserTransport, MixedBrowserTransport, browser_summary, chromium_name,
                                  describe_transport)
from legalprivacy.realfirefox import RealFirefoxTransport


def test_chromium_family_names():
    assert chromium_name("/usr/bin/chromium-browser") == "Chromium"
    assert chromium_name("/usr/bin/google-chrome-stable") == "Chrome"
    assert chromium_name("/home/a/.cache/ms-playwright/chromium-1/chrome-linux/chrome") == "Chromium"
    assert chromium_name(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe") == "Edge"


def test_your_firefox_is_named_and_headless_is_said(tmp_path):
    rf = RealFirefoxTransport(firefox="/usr/bin/firefox", profile=tmp_path, headless=True)
    d = describe_transport(rf)
    assert d["engines"] == ["your own Firefox"] and d["hidden"] is True
    assert "your own Firefox" in browser_summary(d) and "headless" in browser_summary(d)


def test_the_mix_names_firefox_first_and_says_when_it_is_missing():
    ch = BrowserTransport(engine="chromium", executable="/usr/bin/chromium-browser", headless=True)
    ff = BrowserTransport(engine="firefox", headless=False)
    both = describe_transport(MixedBrowserTransport(ch, ff))
    assert both["engines"] == ["the app's own Firefox", "the app's own Chromium"] and both["hidden"] is False
    only = describe_transport(MixedBrowserTransport(ch, None))
    assert only["engines"] == ["the app's own Chromium"] and "being installed" in only["note"]


def test_a_failed_firefox_says_why_and_names_the_fallback(tmp_path):
    rf = RealFirefoxTransport(firefox="/usr/bin/firefox", profile=tmp_path, headless=True)
    rf._alt = BrowserTransport(engine="chromium", executable="/usr/bin/chromium", headless=True)
    rf.start_error = "geckodriver not found"
    d = describe_transport(rf)
    assert d["engines"] == ["the app's own Chromium"] and "geckodriver" in d["note"]

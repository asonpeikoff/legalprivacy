# legalPrivacy: every feature and how it decides

A running reference for the README, the docs and an infographic. Every change that adds or changes a feature updates
this file in the same pull request. Defaults are given in **bold**. Code pointers are in `code` so the logic can be
checked against the source.

## 1. What it makes

| Kind of noise | Engine | Route | Default |
|---|---|---|---|
| Web searches on real engines (DuckDuckGo ~70%, Google 12%, Bing, Brave, Startpage, Ecosia, Mojeek, Qwant) | `search` | clearnet | **on** |
| Visits to websites, following links like a reader | `crawl` | clearnet | **on** |
| DNS lookups, with the burst of lookups a page load makes | `dns` | clearnet (own resolvers) | **on** |
| Package installs (pip, npm), removed again | `packages` | clearnet | **auto** (techy personas) |
| Downloads of real public files (and uploads of random bytes), thrown away | `files` | clearnet only | **on** |
| Visits to `.onion` sites from the vetted list, and files those pages link to (thrown away) | `onion` | Tor only | **on** when Tor is on |
| Made-up chats on duck.ai, sometimes with a made-up picture | part of long sessions | clearnet | **on** |
| Spray and Pray: slow lookups for dozens of domains a minute (about one a second at medium) | side stream | DNS | off |

Lanes (`scheduler.build_lanes`): **clearnet** (real browser), **clearnet-plain** (no browser, direct HTTPS fetches; 0% by
default), **tor** (onion engine only). Each lane runs on its own thread, alongside the DNS, packages and files side
streams, so a long session on one lane never blocks the others — several rule sets act at the same time, the way a
person has several things going on at once.

- **A plain visit loads the page's subresources.** After a page loads on the no-browser lane or the Tor lane, the
  visit fetches up to 6 of the page's own same-site images, stylesheets and scripts, in parallel with a small random
  stagger, so the front of the visit looks like a browser's burst instead of one bare request (website-fingerprinting
  research — WTF-PAD, FRONT — finds the front of a page load carries most of the signal). Same-site only: no third
  party the page mentioned is ever fetched. A failed subresource never changes the visit's result, and a non-HTML
  answer loads nothing extra. Measured against real Chromium on a local test page: burst and browser both make 6
  requests moving 75,009 bytes, spanning 0.068s and 0.066s.

## 2. Hard safety rules (never configurable)

- **The Tor lane visits `.onion` addresses only.** `config.active_engines("tor")` is `["onion"]`; `TorTransport.hit`
  and the Tor Browser lane refuse any non-.onion address; redirects are followed only to other `.onion` addresses; if
  the Tor Browser is led to an ordinary website it goes back. Ordinary web noise, DNS, package installs and file
  downloads never leave through a Tor exit.
- **No exit relay, ever.** The relay is a middle relay or bridge (`RelayConfig.mode`), never an exit.
- **Government address ranges are always avoided** (US DoD blocks; Virginia for Tor relays), and Tor avoids US relays. No switch: it is always on. The DoD and Virginia lists are the same relays {us} already covers, so while {us} stays they add nothing — they are a fallback if it is removed, or for relays Tor's GeoIP cannot place.
  (`exclude_nodes: {us}`) (`geoban.py`).
- **The scraper follows robots.txt and never logs in.** Signed-in accounts are a separate opt-in feature.
- **Nothing is kept after the noise stops**: logs live in memory; your Firefox copy, downloads and cookie jars are
  deleted; no telemetry.

## 3. The browser

Order of choice (`controller._clearnet_transport`):

1. **Your own Firefox** (`browser_engine: mine`, default): your installed Firefox on a private copy of your profile:
   settings, add-ons and bookmarks; never cookies, logins, history or sessions (`realfirefox.py`). Driven with Selenium.
   With `browser_engine: plugin`, the same Firefox is driven from inside it by the legalPrivacy add-on instead
   (section 3b); the browsers below are only the fallback for a visit the plugin does not answer.
2. If your Firefox can't be used (no Selenium, Snap/Flatpak build, no profile, it fails to start), **the app's own
   browsers**: Playwright's Firefox and a Chromium-family browser (Chrome, Edge, Brave, Chromium) mixed, one engine per
   identity (`MixedBrowserTransport`); Firefox leads when installed and is installed by itself when missing. With no
   Chromium-family browser, the app's Firefox alone.
3. With no browser at all: direct HTTPS fetches without a browser (`ClearnetTransport`).

With user agent **Mix**, identities that don't use your own browser's user agent, and phones, browse in the app's own
browsers, so the noise also looks like other machines. The window is **hidden (headless)**; it is never maximised and
never your real screen size. The dashboard names the browsers in use and whether the window is hidden
(`browser.describe_transport`, `browser_summary`).

## 3b. The browser plugin (Firefox first)

`browser-extension/firefox/` is a Manifest V3 add-on that lets the desktop app drive your
real Firefox instead of a separate Playwright or Selenium browser. It polls
`GET /api/extension/next` on the dashboard (same token auth as the rest of the
dashboard), opens each visit in a tab inside a dedicated "legalPrivacy" container,
acts human for the dwell time (scroll, mouse moves, a little text selection — the
content script is a port of `humanize.HumanDriver`), wipes the visit from history
with `history.deleteUrl`, closes the tab, and reports back with
`POST /api/extension/report` (including the page's own status and byte count, from its
navigation timing). Pick it with Browser engine `plugin` (Settings, both UIs): the
scheduler's clearnet lane then hands its page visits to the plugin (`PluginTransport`)
instead of Playwright, and a visit the plugin does not answer — not installed, not
connected, tab failed — falls back to the usual browser for that one visit, so a missing
plugin never stops the noise. Downloads, uploads, DNS and chats always use the fallback.
What the plugin does not do yet: no click-through from a search-results page (it opens
the result address directly), and it sends no page HTML back, so a plugin visit cannot
feed the lane's link-following from that page. A standalone mode — the plugin making its
own noise with no desktop app — is planned after that. The plugin never touches tabs it
did not open and never reads your cookies, logins, or other tabs. Chrome (same protocol,
service worker background) comes later.

## 4. Behaving like a person

- **Reading a page** (`humanize.HumanDriver`): scrolls in bursts, pauses to read, scrolls back up, moves the mouse,
  selects text, sometimes clicks a link or a search result. Every visit in Requests says what it did ("12 scrolls, 64%
  depth, 48s on page, 1 scroll-back"); click a row to read all of it.
- **Search pages** are read one of three ways: a quick glance, half a screen and a pause, or one smooth skim.
- **Searches lead to visits**: a result is clicked right after the search, not at random later.
- **Second tabs** (`multi_tab`, **on**): now and then a link opens in a new tab, the first page is read, then the new
  one is glanced at.
- **Browsing habits** (clearnet): each lane takes a habit for 5 to 25 minutes, then picks again:
  **wander** (half the time; mostly new sites, about one visit in eight goes back to a site from earlier),
  **multitask** (a quarter; 2 or 3 sites open, switching between them about 45% of the time) and
  **focused** (a quarter; staying on one site, about half the visits). `scheduler._habit_due`.
- **Long sessions** (`long_sessions`, **on**): about one visit in ten turns into coming back to the same page for
  ~15 minutes to 2 hours alongside everything else; rarely a page is left open for 0.5 to 2 hours and returned to.
  For the default persona, many are duck.ai chats. On Tor, about one onion visit in seven becomes a 20 to 30 minute
  session (searching on DuckDuckGo's onion, or reading page after page).
- **Identities** last 35 minutes to 2 hours, then a new browser fingerprint (and on Tor a new circuit). Each
  identity has its own fingerprint — canvas, WebGL, fonts, window size and screen — so two identities
  never present as the same person. The browser's client hints, WebGL card, screen size and canvas all agree with
  the identity's claimed browser and platform (a Windows identity reports a Windows graphics card and a Windows
  platform version; an iPhone identity reports Safari, with no Chromium traces at all). The fingerprint seed
  rotates every 8 to 24 hours. The fingerprint lives on the tab, not the window: identities are tabs in one
  window, and tabs share cookies, like a real person's.
- **Cookies** are kept about a day (each jar 60 to 140% of that), so sites see returning visitors.
- **Typos** in searches (off), **interest personas** (off), **a virtual household** (off).

## 5. How much, and when

- **Amount**: a 1 to 10 level, with **random** variation by the hour (or steady) (`rate.py`).
- **Daily rhythm**: busier by day, quieter at night; **Adjust to my rhythm** (Proof tab) corrects the hourly plan
  toward your own activity.
- **Active hours** (off), a **daily data cap** (off), **low-data mode** (off: images, video and fonts skipped).
- **Polite** (off): at least a minute between visits to the same site.
- **Nudge the mix** (Dashboard): move one part of the mix up or down 10 points, live.
- **Send a test visit** (Dashboard): one noise request right away (no pacing wait). The answer shows under the button
  (web and desktop app): what was visited, through which route and how long it took, or, when it failed, why in plain
  words (blocked, not found, too many visits, the site's own problem, no answer, or nothing sent because every kind of
  noise has used today's allowance). It is listed in Requests and the App log too. It runs in its own browser, apart
  from the noise: a browser driver belongs to the thread that started it, so sharing the live lane's browser broke
  both the test visit and the noise.
- **Max traffic** (Dashboard, off): like a car's Max A/C. One press sets the amount to the top of the slider (10),
  steady every hour, with "Adjust to my rhythm" and "Your own activity" (keep total traffic steady) no longer holding
  it back; a second press puts back exactly what was set before (it remembers across restarts). The daily budgets,
  data cap, active hours, low-data mode, polite pacing and per-engine search limits still apply, so it is the most
  noise the settings allow, not unlimited. While it is on, the button reads "Max traffic: ON" and a notice says so.

## 6. DNS

- **Mix** (default): your normal DNS most of the time (85%), switching in 10 to 60 minute blocks to the secure resolvers
  (OpenNIC, no logs, DNSSEC).
- **Encryption follows the resolver, with no switch**: on your normal DNS a lookup goes exactly as your computer sends it
  (encrypted only if you set your system up that way), so it looks like your own; every lookup to any other resolver
  goes over **DNS over TLS** (port 853, certificate checked), never in plain text. The old "Encrypt the DNS lookups"
  checkbox is gone.
- Lookups look like a browser's: A, AAAA and HTTPS records, and the burst that follows a page load.
- **Tor DNS** (answering other programs' ordinary lookups through Tor exit relays) is **off**, never recommended, and
  turning it on needs a typed acknowledgement; while it is on, a red banner shows at the top of every page. For your
  own lookups, the Health tab recommends encrypted DNS to a resolver you trust.

## 7. Tor

- The app runs its own private Tor (installs the official bundle by itself), with **obfs4 bridges** by default and an
  automatic fallback to bridges.
- **Use a real Tor browser** (off): onion visits run in the real Tor Browser through the app's Tor (scrolling and
  reading like a person; opens a window). Off: onion pages are fetched over Tor with Tor Browser's headers.
- **Relay** (on): a public middle relay that starts with the app; never an exit.
- **Onion list**: 37 vetted built-in sites (`onion.BUILTIN_ONION_SEEDS`) plus your own; the walk never follows links to
  sites that are not on the list.
- **Test Tor is onion-only; the exit check is opt-in.** "Test Tor" loads an onion site through Tor — that alone
  proves Tor works for this app, because the noise never uses a Tor exit. It never sends a clearnet request through
  Tor, and neither do the leak checks or the 10-minute real-IP watch, unless **"Check the Tor exit"** is switched
  on in Settings (off by default). An exit relay sees the destination of such a request (check.torproject.org),
  so the check is opt-in only. **"Show Tor exit IP"** (Tor tab, web and desktop app) runs that one request once,
  at your request, and does not switch the check on. A successful Test Tor also clears the Tor alarm, like a
  normal onion visit does.

## 8. Proof, ML and checks

- **Proof**: your traffic against the noise, minute by minute; a "looks like you" score with p-values; off vs on.
- **ML**: can a classifier tell your traffic from the noise?
- **Health**: what is installed and working, with one-click fixes.
- **Privacy score** (Kodachi-style), **who really answers your DNS** (external IP, owner, government or ISP flag), **your public IP**, **IPv6 privacy addresses**, and a **real IP alarm** if Tor ever shows your own address (only while the Tor exit check is switched on, since that check is what can see it)
- **Tools**: privacy check, DNS leak check, speed test, data estimate, MAC address, ClamAV, scraper, load tester,
  proxy tester.

## 9. Running it

- **Dashboard**: `http://127.0.0.1:8765/?t=<token>` (local only, token-protected). Order: the "Protection is on" banner
  beside the browser line; today's counts; Quick controls; Nudge the mix; hits per minute; each route.
  The token is per-install and kept between launches, so a bookmarked link keeps working; a link the server
  rejects is a stale one, and the rejection page says where the current link is (`systemctl status legalprivacy`,
  or `./start-legalprivacy.sh --url`). The update script prints a link only after the server answers it with
  that link's token, and re-reads the link on every attempt, so a restart handover cannot leave a stale link
  printed as the dashboard.
- **Background** (`./start-legalprivacy.sh`): detached, always exactly one copy.
- **System service** (`./start-legalprivacy.sh --service`): `/etc/systemd/system/legalprivacy.service`, runs as you
  (not root), starts at boot, controllable from any local account with `systemctl start|stop|restart|status
  legalprivacy` (polkit rule). The dashboard link is on the `systemctl status` line and in `journalctl -u legalprivacy`.
  The service starts through the script (via `/usr/bin/bash`, which Fedora's SELinux allows), so changed requirements
  are installed before every start. Any run of the script with the service installed rewrites the service file if it
  is out of date (sudo only then), restarts it, and prints the link only once the dashboard answers.
- **Downloads**: the AppImage (any Linux, own Python inside, updates itself), the plain one-file program, and .rpm /
  .deb packages (own Python inside; /opt/legalprivacy, `legalprivacy` command, menu entry, `legalprivacy@<user>` service
  that runs as that user; updated through the package).
- **Updating**: `./start-legalprivacy.sh --update` (git pull, requirements, service file, restart, link). The
  downloaded Linux program updates itself (checksum checked).
- **Checking for updates** (on): when the app opens and every six hours it asks GitHub's public API (HTTPS, no
  account, no Git credentials, nothing about you sent) whether a newer version is out, and shows a notice on the
  Dashboard when one is. **Check for updates** on the Dashboard and **Check for updates now** in Settings > General ask
  right away and say the result on the spot (web and desktop app). It only checks; installing stays a separate step.
- **After an update** (a new version, or a git pull that changed the code) the app asks once: keep your settings, or
  start from the new defaults. **With no answer in 3 minutes, the defaults are used**; old settings go to a backup file;
  history, My List, sign-ins and the relay's identity are always kept. "Keep my settings when legalPrivacy updates"
  (off) skips the question. **Reset all settings to defaults** is in Settings > General.
- **Keep-alive**: the noise never stops while the app is open; a watchdog restarts a stopped or stuck run.
- **Alarm**: while the noise is down when it should run (15 s or more), the page flashes red and whines. "Silence
  sound" mutes it once; "Turn the alarm off" (or Settings > General, "Alarm when the noise stops", on) switches it off.
- **Setup**: three quick questions on first run; **Settings > Go through every setting** walks through each setting
  on the Settings and Tor tabs one at a time (what it does, its default), using the real controls, and resumes where
  you stopped.
- **The start script** prints the commit and branch it runs and warns when a pull could not have updated it. Run with
  sudo, it hands the files back to you and runs as you. If systemd still can't see the service after writing it, it
  prints `ls -Z` and `systemd-analyze verify` output instead of a bare "not found".
- **Remote machines** (Settings group): SSH keys in `~/.ssh` fill in the key path (usual names first); only each file's
  first line is read to recognise a key.

## 10. Wording

"Without a browser" pages are fetched over HTTPS (almost every site has it). The app says HTTP only where it means
unencrypted HTTP.

## 11. Packet shaping (experimental, off by default)

Every byte of noise travels as packets, and a packet-level observer sees packet sizes, timing and order even when the
traffic is encrypted. The request layer (which sites, how often, in what order) is shaped by the scheduler and pacer;
the packet layer is shaped by a small proxy that runs on this computer only (`packetshaper.py`, design in
`docs/packet-layer-design.md`).

- **Packet shaping** (off): when on, plain-lane visits go through the local shaping proxy (`127.0.0.1`, a port the app
  picks). Three modes: **block** (default — bytes are held and released in blocks with small gaps between them, the
  deliberate-delay defence with the strongest evidence behind it), **pad** (plain-HTTP response bodies padded with
  random bytes up to a multiple of the block size) and **fragment** (plain-HTTP bodies sent as several chunks of random
  size with small gaps). **Block size** (1024 bytes) and **local port** (0 = pick a free one) are set alongside it.
- **What it does not do yet**: encrypted traffic can only be shaped for timing and chunking — the proxy cannot pad
  inside TLS without breaking certificate checks, so it does not try. It adds no cover requests of its own, does not
  shape uploads, does not cover the browser lane or the Tor lane (Tor ships no padding defence of its own today), and
  bodies over 2 MB are relayed in blocks but never padded. If the proxy fails to start, the run continues unshaped and
  the log says so.
- **Cost, measured locally** (50 KB test page, 20 fetches): the proxy itself adds about a millisecond; `pad` adds
  about 176 bytes (+0.35%); `fragment` adds about 198 ms; `block` adds about 429 ms — the gaps dominate, as expected.
  The cost is delay, not bytes. No defence claim is made: nothing here has been evaluated against a
  website-fingerprinting classifier yet.
- **Setting it**: in the settings file for now (`transports` → `clearnet` → `packet_shaping`); there is no dashboard or
  desktop-app toggle yet.

# legalPrivacy: every feature and how it decides

A running reference for the README, the docs and an infographic. Every change that adds or changes a feature updates
this file in the same pull request. Defaults are given in **bold**. Code pointers are in `code` so the logic can be
checked against the source.

## 1. What it makes

| Kind of noise | Engine | Route | Default |
|---|---|---|---|
| Web searches on real engines, chosen by the persona (Google, DuckDuckGo and 1% Bing; the others are off until you turn them on) | `search` | clearnet | **on** |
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
  visit fetches a few of the page's own same-site images, stylesheets and scripts, in parallel with a small random
  stagger, so the front of the visit looks like a browser's burst instead of one bare request (website-fingerprinting
- **A plain visit loads the page's subresources.** After a page loads on the no-browser lane or the Tor lane, the
  visit fetches up to 6 of the page's own same-site images, stylesheets and scripts, in parallel with a small random
  stagger, so the front of the visit looks like a browser's burst instead of one bare request (website-fingerprinting
  research — WTF-PAD, FRONT — finds the front of a page load carries most of the signal). How many, how staggered
  and how many at once come from the session's shaping profile (below), so the burst's shape changes every session —
  including the order the extras are fetched in. Each fetch carries its own file type's `Accept` and `Sec-Fetch-Dest`,
  `Mode: no-cors`, the site relation to the page, and the page as `Referer` — never the navigation's document headers —
  and the fetches reuse a connection per worker thread instead of opening a fresh one per file. On the
  no-browser lane the whole visit — page and burst together — now shares one connection, so concurrent
  subresource fetches multiplex on it the way a browser's do on HTTP/2 instead of each opening its own
  connection. That lane normally runs its burst as concurrent tasks on one async session. If the caller
  already runs an event loop, it uses the synchronous visit directly. Same-site only: no third party
  the page mentioned is ever fetched.
  A failed subresource never changes the visit's result, and a non-HTML answer loads nothing extra. Measured against
  real Chromium on a local test page: burst and browser both make 6 requests moving 75,009 bytes, spanning 0.068s
  and 0.066s.
- **Every session draws a fresh shaping profile.** When a lane starts a new identity it also draws a fresh
  `pacing.ShapingProfile`: its own wait range, smallest gap, sitting size, busy-evening hour and strength, burst
  size/stagger/parallelism, and whether big pages arrive in pieces — every value drawn from a range, never copied
  from the settings or from another lane (`scheduler._identity_pacer_for`). The hour's plan only centres the draw.
  Two sessions never share a shaping machine, on any lane. Each fresh profile is written to a short in-memory
  history (last 200, gone when the app stops) so a developer troubleshooting can see what past sessions used.
- **Big pages sometimes arrive in pieces.** When the session's profile says so, a page over 32 KB is fetched as
  several HTTP Range requests with jittered boundaries and short pauses between pieces, the way a resuming browser
  fetches (`transports._fragmented_get`). Only when the server answers 206 (which proves it does ranges); a server
  that ignores ranges, or a small page, gets one plain GET instead, so fragmentation never breaks a visit.
- **Lanes start their sittings together.** Sittings used to start whenever each lane happened to go quiet, so each
  lane kept its own separate rhythm. Now new sittings start on shared windows a few minutes apart
  (`scheduler._next_shared_window`), so the lanes' traffic lands in one mixed timeline instead of one clean stream
  per lane. Only a sitting start waits for a window; gaps inside a sitting are never held back, and a sitting is
  never held past what the hour has left. Noise and your own browsing share one timeline only through the Firefox
  plugin (section 3b), which runs noise visits in your live Firefox: the app cannot see traffic it does not send,
  so it cannot interleave with it any other way.

## 2. Hard safety rules (never configurable)

- **The Tor lane visits `.onion` addresses only.** `config.active_engines("tor")` is `["onion"]`; `TorTransport.hit`
  and the Tor Browser lane refuse any non-.onion address; redirects are followed only to other `.onion` addresses; if
  the Tor Browser is led to an ordinary website it goes back. Ordinary web noise, DNS, package installs and file
  downloads never leave through a Tor exit.
- **No exit relay, ever.** The relay is a middle relay or bridge (`RelayConfig.mode`), never an exit.
- **Government address ranges are always avoided** (US DoD blocks; Virginia for Tor relays), and Tor avoids US relays. No switch: it is always on. The DoD and Virginia lists are the same relays {us} already covers, so while {us} stays they add nothing — they are a fallback if it is removed, or for relays Tor's GeoIP cannot place.
  (`exclude_nodes: {us}`) (`geoban.py`).
- **The scraper follows robots.txt and never logs in.** Signed-in accounts are a separate opt-in feature.
- **Nothing about you is kept after the noise stops**: logs live in memory; your Firefox copy, downloads and cookie jars
  are deleted; no telemetry. The one opt-in exception is saved traffic history (off by default): the noise's requests and
  per-minute totals in `traffic_history.sqlite3` in the app folder (owner only, WAL, versioned schema, age limit, CSV and
  JSON export, Delete, wiped by Panic medium and hard, untouched by updates and "Reset all settings"). Anyone with access
  to the computer could use it to tell noise from real traffic.

## 3. The browser

Order of choice (`controller._clearnet_transport`):

1. **Your own Firefox** (`browser_engine: mine`, default): your installed Firefox on a private copy of your profile:
   settings, add-ons and bookmarks; never cookies, logins, history or sessions (`realfirefox.py`). Driven with Selenium.
   With `browser_engine: plugin`, the same Firefox is driven from inside it by the legalPrivacy add-on instead
   (section 3b); the browsers below are only the fallback for a visit the plugin does not answer.
2. If your Firefox can't be used (no Selenium, Snap/Flatpak build, no profile, it fails to start), **the app's own
   browsers**: Playwright's Firefox and a Chromium-family browser (Chrome, Edge, Brave, Chromium) mixed, one engine per
   identity (`MixedBrowserTransport`). The mix is drawn where user agents are drawn (`useragents.UaChooser`, mix mode):
   each identity uses your own browser's user agent with the share the setting says (85% by default) — each identity
   draws its own browser against that share, and the phone share is counted out of all identities in the same draw — so which browser any one identity gets is never fixed — and a random
   library entry otherwise (Firefox leads the library when installed). The engine then follows the identity's user
   agent: Firefox user agents go to Firefox, the rest to
   Chromium — so a visit never claims one browser while running in another, which would contradict its own
   fingerprint. An identity always stays in the engine its user agent says, so its fingerprint never flips. Firefox
   is installed by itself when missing. With no Chromium-family browser, the app's Firefox alone.
3. With no browser at all: direct HTTPS fetches without a browser — through `CurlCffiTransport`, which shakes hands
   like the identity's own browser (TLS and HTTP/2 impersonation, picked from the user agent: Chrome version, Firefox
   version or Safari version), so the visit is not trivially distinguishable by its JA4 fingerprint the way plain
   Python `requests` is. If the `curl-cffi` package is not installed there is no plain lane at all: page visits go
   through the browser lane only, and the log says so in plain words. The browser's own non-page fetches (DoH and
   anything non-page) use the same impersonating transport.

With user agent **Mix**, identities that don't use your own browser's user agent, and phones, browse in the app's own
browsers, so the noise also looks like other machines. The window is **hidden (headless)** and never maximised.
The app's own browsers never have your real screen size. Your own Firefox does, because it is meant to be yours: hidden, it
gets your screen's size and scaling, dark mode, highlight colour and menu font (`screeninfo.py`). The dashboard learns those when
you open it in Firefox, they stay on this computer, and until then the system is asked. `navigator.webdriver` is
false without anything on the page being altered: the browser's own flags for it are switched off (`RealFirefoxTransport._leave_no_trace`). **If it crashes or is closed it
is started again**; after 3 times in a row without a page, the app's own browsers take over. A page counts as opened once it can be
read, even if an advert on it never finishes. If a window was asked for and there is no screen for it (a background service), or it
can't be kept off the screen, it runs hidden and the Dashboard says so. **Geckodriver**, which drives it, is used as installed;
only when there is none is it fetched once from GitHub, through your proxy, without statistics (`drivers.py`). **Hosts spreading malware are refused inside the noise browser** (`feeds.malware_hosts`, abuse.ch URLhaus data from malware-filter,
shipped with the app and refreshed weekly if you let the sources refresh themselves; `BrowserTransport._guard_tab`): a page, frame or script from one never loads, which is how
malicious ads usually arrive (Chromium engine and your own Firefox). Ordinary ad and tracker hosts are left alone on purpose, so the noise is
still seen by the trackers it is meant for. The app's Firefox keeps Firefox's own cryptominer, fingerprinter and pop-up
blocking; your own Firefox keeps your add-ons. Downloads are read into memory and thrown away, never saved or opened.
- **The plain lane looks more like its browser** (`transports.impersonate_for`): the handshake is the newest one the
  installed curl_cffi has that is not newer than the claimed browser (no longer capped at Chrome 133), a phone or Mac
  version where there is one; it offers the encodings that browser offers (`gzip, deflate, br, zstd`), Firefox
  identities send Firefox's header order, `Sec-Fetch-User`, `Priority` and Firefox's language weights, and each
  made-up person keeps the cookies sites set (`CurlCffiTransport._jars`, in memory, never shared, gone when the noise
  stops), so returning visits are not cookieless. The dashboard names the browsers in use and whether the window is hidden
(`browser.describe_transport`, `browser_summary`).

### Browser version for new identities

In **Settings → User agent**, choose **Browser version**. This affects your saved user agent (including
its share of Mix) or one pinned library entry. It does not change random draws, Tor Browser, a real
browser installation or an identity already in use.

- **Follow installed browser** (default): at startup, update your saved desktop version only if the local
  browser family and operating system match. A library pin stays fixed.
- **Auto-update from catalog**: each new identity uses the newest eligible version in the app's bundled
  catalog, never below the saved version. This works across operating systems, including in Docker.
  **Catalog delay (days)** accepts 0 to 365 whole days. The default is 5. Zero means release day.
  For a release dated March 10, a delay of 5 makes it eligible on March 15, local time.
- **Keep fixed**: use the saved string or library entry, without checking the installed version.

Catalog mode does not overwrite your saved string or pin. Changing the delay or switching to fixed can
therefore return to an earlier version. If a pin leaves the library, select a new entry. The app rotates
until you do. Settings compares the version for new identities to releases in the catalog. **Current**
means at most one release behind, **Aging** means two or three, and **Outdated** means four or more.

The catalog ships with the app. There is no online lookup. Chrome (including Android) and Chromium use
the catalog's Chrome dates. Desktop Firefox uses stable releases, not the ESR schedule. For iPhone Safari
the catalog gives only the month, so the delay starts on the last day of that month. Unknown formats
and other browser families do not get catalog updates. The reported version can differ from the
installed browser. For a fixed match, paste its user agent and choose **Keep fixed**.

Equivalent settings under the existing `profile.identity` section in `config.yaml`:

```yaml
ua_refresh: catalog  # installed, catalog or fixed
ua_delay_days: 5
```

## 3b. The browser plugin (Firefox first)

`browser-extension/legalprivacy/` (formerly `browser-extension/firefox/`) is a Manifest V3 add-on that lets the desktop app drive your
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

- **Paired with the browser extension, the extension makes the searches.** While the extension (section 3c) says it
  is searching (`POST /api/extension/hello` with `searching: true`, about every minute), the app holds its own searches
  back, search-led visits included, for a 3-minute lease (`Controller.extension_hello`, `Runner.searches_elsewhere`),
  so one made-up person never searches from two places at once. The lease ends by itself when the browser closes, and
  the app's searches come back. The hello answers with the persona, its engine mix, cover topics and level, so both
  follow the same person.

## 3c. The browser extension (Firefox and Chromium, alone or paired)

`browser-extension/legalprivacy/` is one Manifest V3 extension that loads in Firefox (140+) and Chrome, Edge or Brave
(121+). **Alone**, it makes decoy searches from inside your browser for people who will not install the app, following a
persona (the same personas, engines, hours and cover topics as the app; data built by `tools/build_extension_data.py`).
It fetches the results page in the background and never shows or runs it (no page script and no ad ever runs), or, in
"tab" mode, opens it in a background tab and closes it, deleting it from history. Your cookies go with the searches
only if you choose "Count them as mine" (the TrackMeNot way: it blurs the engine's profile of your signed-in self);
the default is "Keep them apart" (no cookies sent). **Paired** with the app (the dashboard address and token in its
options), it takes the app's persona and the app holds its own searches back (section 3b). The old desktop-driven
visits (section 3b) are part of the same extension.

## 4. Behaving like a person

- **Reading a page** (`humanize.HumanDriver`): scrolls in bursts, pauses to read, scrolls back up, moves the mouse,
  selects text, sometimes clicks a link or a search result. Every visit in Requests says what it did ("12 scrolls, 64%
  depth, 48s on page, 1 scroll-back"); click a row to read all of it and
  see the full address (`.onion` names are shortened until then). An opened row stays open as new requests arrive.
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
- **Everyday activities** (`activities.py`, `scheduler._activity_due`; each has its own switch, all **on**): whole tasks with a
  beginning and an end, mixed in with the other visits. About three in ten ordinary page visits are followed by the start of
  one, and while it lasts about three in four visits belong to it, so the traffic amount sets how often. Each lane can be in
  the middle of its own. The persona's themes decide what it shops for; subjects come from the same sources as the searches. The Dashboard says what it
  is in the middle of.
  - **Shopping** (`act_shopping`): often asks a search engine first, then searches one of 7 shops, opens 3 to 8 products from the
    list, and may go back to the best one. About a third are picked up again 2 to 40 hours later (remembered in memory only, and
    forgotten when the app closes). Never a cart, a checkout or a sign-in.
  - **Reading up** (`act_reading`): a search, 3 to 6 results, perhaps a second search, then back to the best one.
  - **Watching videos** (`act_watching`): YouTube or TED, without sound. Three in ten are left within 90 seconds; most others last 3
    to 45 minutes. A long one plays on in its own tab while other pages are opened in the next, so it does not hold up the
    mix, and stops by itself. Needs a real browser; off in low-data mode.
  - **Getting files** (`act_files`): an Internet Archive collection, an item's page, then 1 to 5 of its files (20 MB each at most,
    thrown away). Needs File transfers.
  - **On .onion sites** (`act_onion`): 4 to 12 pages of one listed site, then up to 4 files that its pages offered. Over Tor it only
    ever opens `.onion` addresses and never uploads.
  - After 10 GB in a day no new video or download activity starts. Your own daily limit still applies to everything.
  - In a real browser each step is a click on the link in the list, as a person gets there: some shops show an almost empty page when a
    product's address is opened directly. A step on a site you really visit is skipped, and two failed pages in a row end it.
- **Adult** (`extras.adult`, **off**; `adult.py`, `scheduler._adult_due`): only when ticked. The first sitting comes 0.5 to 3
  hours after the noise starts, then one every 12 to 36 hours; one that falls between 6:00 and 19:00 is usually put off. A
  sitting is 15 to 75 minutes on one of 20 sites (13 video sites, 4 live, 3 older-style link lists, galleries and stories),
  popular ones more often; about 40% begin with a web search for the site's name. Video sites: 2 to 5 searches from a short
  list of ordinary words, 1 to 3 videos from each, a third left within 90 seconds and the rest watched for 1.5 to 15 minutes.
  The browser answers a plain "I am 18 or older" button; a page that wants an account ends the sitting. Links are followed on
  the same site only, and never when the address or title hints at minors, force, relatives or hidden filming. No sound, no
  saved files, web lanes only (never Tor, never your own Firefox through the plugin). The safety filter (`safety.py`) for
  everything else is unchanged.
- **Identities** last 35 minutes to 2 hours, then a new browser fingerprint (and on Tor a new circuit). Each
  identity has its own fingerprint — canvas, WebGL, fonts, window size and screen — so two identities
  never present as the same person. The browser's client hints, WebGL card, screen size and canvas all agree with
  the identity's claimed browser and platform (a Windows identity reports a Windows graphics card and a Windows
  platform version; an iPhone identity reports Safari, with no Chromium traces at all). The fingerprint seed
  rotates every 8 to 24 hours. The fingerprint lives on the tab, not the window: identities are tabs in one
  window, and tabs share cookies, like a real person's.
- **Cookies** are kept about a day (each jar 60 to 140% of that), so sites see returning visitors.
- **Typos** in searches (off), **interest personas** (off), **a virtual household** (off).
- **Rotating interests** work when interests are on and the persona is blank. A fixed persona takes priority.
  When more themes are allowed than active, Settings shows the next selection in the viewer's local time.
  The schedule uses fixed intervals, not the time you saved the settings. A theme can be picked again.
  An empty `interest_list` allows all themes. If a name occurs more than once, only the first entry counts.
  The app log and `check-config` show one warning per repeated name. A repeat does not give a theme more weight.
  If you keep your settings on update, the app keeps your selected themes.
- **Themes** (`interests.CATEGORIES`) are the kinds of browsing personas and interests draw from. Besides data
  science, Objectivism, news, shopping, travel and the others, there are **Cryptocurrency** (coin price trackers, block
  explorers such as mempool.space and Etherscan, exchanges' public price pages, crypto news and forums), **Banking &
  payments** (banks' and payment apps' public pages), **Health info**, **Jobs & careers**, **Streaming & video**,
  **Developer docs**, **Maps & local** and **Gaming**. All of it is reading public pages: no wallets, sign-ins, orders
  or keyed APIs. Link-following (`engines._looks_like_page`, also used for the second-tab glance) skips any page whose
  path has a money step in it (buy, sell, send, swap, trade, wallet, deposit, withdraw, transfer, pay, KYC, verify,
  connect, apply, invest, stake), as well as sign-in, account, cart and checkout pages.
- **Personas** (`interests.PERSONAS`): **Default** (an ordinary person: everyday sites, shopping, news, streaming,
  cooking, films, local search, sport and so on), **Renaissance Man** (the default until Dec 2026: data science 30%,
  Objectivism 22%, a regular person's web 48%), Data scientist, Developer, Sports fan,
  Student, Home cook and gardener, Traveller, **Crypto enthusiast** (about 55% crypto, plus finance, tech and news;
  online late, with a flatter day since markets never close), **Job seeker** (job boards, local search, banking;
  daytime), **Gamer** (games, streaming; late evenings) and **Everyday adult** (errands, local search, banking, health
  info, streaming, shopping, news, cooking).
- **The persona picks the search engines** (`engines.PERSONA_SEARCH`): only Google, DuckDuckGo and
  **1% Bing** are on by default. Renaissance Man is DuckDuckGo-first (85%, Google 14%); most others are Google 60%,
  DuckDuckGo 39% (Google at most 60%, since it shows robot checks soonest); Developer is 55/44 and Crypto 50/49.
  Brave, Startpage, Ecosia, Mojeek, Qwant and DuckDuckGo Lite are choices at 0%. An engine under 5% also gets a small
  hourly limit (1 for Bing at 1%), so it never takes over while the main ones rest. With every selected engine at its
  limit of 20 an hour or cooling down, the search is skipped. Settings -> Search engines still wins; both UIs show the persona's mix as the default.
- **Each made-up person keeps a home engine** (`engines.pick_search_endpoint`, `HOME_ENGINE_SHARE` **85%**): drawn
  once from the mix; a run of follow-up or narrowed searches always stays on it; an engine at its hourly cap or cooling
  down sends that one search elsewhere. About **5%** of searches are tried again on another engine right after
  (`RECHECK_CHANCE`, "same search, another engine"), the way a DuckDuckGo user types `!g`.
- **Cover topics** (`extras.cover_topics`, none by default; `cover.py`): topics you really search for and would rather
  not stand out. About **15%** of searches (`cover_share`, 0 to 50%) go to them and their neighbours: real people's
  searches that share a word with the topic (from the bundled datasets), the topic written the way people write it, or
  one step on from it; they start runs of follow-ups like any search. Topics that trip the safety rules are skipped and
  the log says so. Kept only in the settings file. Both UIs: Settings -> Persona.

### Named household

This mode is off by default. Your usual settings control the first person. In **Settings**, find **Named
household** in the **Household** section. Use **Add person** for a new person or **Import person** for
an existing `config.yaml`. To change the first person instead, use **Import first person**. Review the
name and preferences before you select **Save person**. Use nicknames: names appear in the dashboard,
Requests and the app log. Clear **Run this person** to keep a person's settings without running them.
You can still use the random household if all the additional people are off.

- The first person and up to four additional people run at the same time. Each has a separate hourly
  plan, activity level, active hours, search mix, browser identity, phone model and set of interests.
  Each rotation uses its own saved seed and interval. A theme can repeat. People can share a theme.
- The dashboard shows each person's status and hits, and combines the request list, counts and data use.
  The usual mix controls and estimates apply to the first person. Pause and Stop affect everyone and
  still expire after three seconds. Quit the app to stop it. The first person's daily data cap applies to
  the household. Each additional person can also have a lower cap. Visits in progress can finish.
- One installation controls the browser software, cookie lifetime, DNS, proxy, network protections,
  Tor client and public relay. Search rate limits per engine still apply across the app. Additional people
  do not use your personal Firefox, browser plugin, accounts, My List, package manager or file transfers.
  Playwright uses separate cookie files for each person. A name change keeps these files. Removing
  the person clears their cookie files.
- Import reads one profile, not its other members. It copies browsing preferences, search engines and
  custom themes. The library is shared. If two themes have the same name but different definitions,
  rename one before import. Removing a person does not remove shared themes.
- Use a trusted YAML file without aliases, at most 750,000 bytes. The web form sends the entire file to
  the dashboard for preview. Remove secrets first. Preview does not save the file. Import does not copy
  app settings, relay settings, executable paths, account settings, personal site lists, cookies or history.
- The configuration stores additional people in `profile.members`. Use the web or desktop dashboard to
  run them. The single-person `run` command reports an error if an additional person is on.

#### Activity by person

On the web or desktop **Dashboard**, open **Activity by person**. Each person has a separate count.
A request from another person can appear in the same **Requests** list, but does not count twice.

- **Pages loaded** shows successful page loads in a browser, without a browser (Plain), or on Tor.
  **Web identities** compares desktop and mobile identities on non-Tor pages. **Search engines**
  counts successful web searches by engine. A click on a result is a page load, not another search.
- **Active themes** shows the current selection and how often the person tries to use a theme for a
  new choice. **Web pages by theme** shows what loaded, as a share of all non-Tor pages. Searches and
  visits keep the theme that led to them, including clicks on results and links they follow. A theme
  can still appear here after a rotation. **No theme** means no theme led directly to the visit.
  The app does not try to identify a theme from the site name or search text.
- **Data and DNS** shows estimated data use and the number of DNS names that got an answer. Extra
  names in a page-load burst count here, but the burst is one hit. The shared Spray and Pray stream
  does not belong to any person. **Hits by hour** counts all successful actions by local time on the
  computer that runs legalPrivacy. All charts use the same scale.
- The counters do not keep addresses or searches. They stay in memory when you apply settings to
  a running person. They reset at local midnight or when you quit. Disabling or removing a person
  clears their breakdown, but does not give back their share of the household data cap.

### Check a profile offline

Run `legalprivacy check-config --profile config.yaml` with the path to the file you edited.
The command checks YAML and applies the normal profile rules in memory. It accepts a dashboard
file with a `profile` section or a standalone profile. Invalid themes fail the check instead of
being skipped. It does not check individual dashboard preferences in `app` or flag every unknown
key. It does not start services, test connections, migrate settings or save changes.
The exit code is 0 on success and 2 on a configuration error. Use `doctor` for connection tests.

### Custom search engines

Stop legalPrivacy before you edit `config.yaml` (in Docker, `/data/config.yaml` in the settings volume).
Keep a backup. Add the settings below to the existing `profile.extras` section. Do not repeat a key.
Replace the example address with a public search page that you trust and that permits automated searches.

```yaml
profile:
  extras:
    custom_search_engines:
      Example: "https://search.example.org/results?q={query}&lang=en"
```

- Give each engine a different name and host. Do not reuse a built-in name or host.
- Use HTTPS. Put `{query}` in the address once, as the full value of a search parameter. The app encodes the
  search words, so a word such as `A&B` cannot add a parameter. Other parameters, such as `lang=en`, stay fixed.
- Do not include a login, access key, port or fragment. The address is part of the saved profile.
  The engine receives the search words, which can include cover topics. Before a search, the app checks the
  host with the system resolver. It skips the search if the lookup fails or returns a private or blocked address.

Restart legalPrivacy. In either dashboard, use **Settings → Search engines** to set the share.
A new engine starts at **0%**. To set the mix in the file instead, use relative weights. For example,
`search_engines: {DuckDuckGo: 3, Example: 1}` selects only those two engines. An empty mix (`{}`) uses
the built-in defaults for the persona. Resetting the mix keeps the custom addresses.

The app uses the mix for browser and plain HTTPS searches. Each custom host has a limit of 20 searches per hour
per running app. If the mix includes an active custom engine and all selected engines need a rest, the app skips
that search. The separate browser extension can make its own searches only with built-in engines. If it has no
selected built-in engine, it uses its defaults.

At startup, the dashboard keeps a copy of the file and logs a warning for invalid definitions or weights.
It keeps the valid entries. If no selected engine has a valid positive weight, it turns off searches.
Correct the mix before you turn searches back on. The command line and settings editor reject invalid entries.

### Custom rotating interests

Stop legalPrivacy before you edit `config.yaml` (in Docker, `/data/config.yaml` in the settings volume).
Keep a backup. Add these settings to the existing `profile.extras` section. Do not repeat the `profile` or
`extras` key. This example rotates between a custom theme and a built-in theme:

```yaml
profile:
  extras:
    persona: ""
    interests: true
    custom_interests:
      Bird watching:
        sites: [ebird.org, allaboutbirds.org]
        queries: ["spring bird migration", "how to identify a sparrow"]
    interest_list: ["Bird watching", "Books"]
    interest_active: 1
    interest_rotate_days: 10
    interest_share: 0.3
```

Use a unique name for each theme. Do not reuse a built-in name, even with different capitalization.
Each theme needs two non-empty lists. Use public domain names only (no URLs, paths, ports, IP addresses or
`.onion` names). Use plain search phrases of 3 to 90 characters, not links or templates. The usual site and
search safety checks apply. These lists are saved in your settings. The app can visit the sites and send the
phrases to search engines, so do not include private information.

Restart the app. In **Settings**, set **Persona** to **Nobody in particular** and enable **Follow a few themes
at a time**. A fixed persona takes priority over rotating interests. Both dashboards show the new names under
**Allowed themes**. Select only the themes you want. An empty `interest_list` allows all themes, including
custom ones. By default the app picks up to three allowed themes every 10 days and uses them for a 30% share of
visits and searches. A theme can be picked again. Remove a name from `interest_list` if you delete its definition.

When a visit starts with a search, the app can use a phrase from an active custom theme that lists the site.
For example, it can search for “spring bird migration” before opening `ebird.org`. The site name must match
exactly, with or without `www.`. If you set the interest share to zero, these searches do not use custom phrases.

At startup, the dashboard skips a theme with an invalid site or search phrase. It also skips unknown names
in `interest_list`. The other themes and settings still load. If no selected names remain, rotation stops
instead of allowing all themes. Check the app log for the error and the path to the original settings
(`config.unreadable-….yaml`). Stop the app before you correct the file. After a save, restore the missing
entries from the copy. Select the themes you want before you turn rotation back on.

## 5. How much, and when

- **Amount**: a 1 to 10 level, with **random** variation by the hour (or steady) (`rate.py`).
- **Daily rhythm**: busier by day, quieter at night; **Adjust to my rhythm** (Proof tab) corrects the hourly plan
  toward your own activity.
- **The persona decides when, too** (`interests.PERSONA_RHYTHM`): each new session draws its busy hour, how strong the
  day/night swing is and how long a sitting is from the persona's own ranges (Home cook: busiest 5 to 8:30 PM; Student:
  9 PM to 1:30 AM; Data scientist and Developer: afternoons into the evening, a flatter day, longer sittings; Default
  mix: 8 to 11:30 PM). No persona: the general ranges (6 to 11 PM). The hourly amount is unchanged.
- **Active hours** (off), a **daily data cap** (off), **low-data mode** (off: images, video and fonts skipped).
- **Polite** (off): at least a minute between visits to the same site.
- **Nudge the mix** (Dashboard): move one part of the mix up or down 10 points (5 below 10%), live: nothing is restarted
  and no visit is cut short (`Runner.steer`), and every press counts however fast they come. Only a kind of visit that was not
  running yet restarts the noise, in the background. The first row names the browser in use (your Firefox, the app's browsers, or
  none), and the line below says how much each opened. Next to each percentage is what it
  really was: its share of the pages that loaded in the last hour (`Controller._mix_actual`), with the reason when it differs.
- **How the mix is kept** (`mixturn.MixTurn`): the mix is the odds for what kind of page visit comes **next**. The kind
  drawn is owed a visit and starts as soon as its lane is free; the others go on alongside until a slow lane owes 3, then
  wait for it. A failed visit is still owed. While Tor owes 2 or more, up to 2 extra onion visits run alongside
  (`scheduler._helper_loop`; not with the real Tor Browser). A lane that gets nothing done for 4 to 7 minutes is left out
  until it works again. The odds lean (at most half or double) towards a kind that got less than its share in the last
  hour. DNS lookups, installs and files are not part of the mix: they run alongside, in proportion to the web pages.
- **Lookups on their own** (`engines.RelatedNames`): about one per web page by default (it was three). A third to two thirds
  of them, drawn per run, are names found on the pages the noise just opened, and the burst after one comes from the same page.
  Those names are kept in memory only, for the last 60 pages; Tor pages, adult pages and hosts on the malware list are left out.
- **Hourly amount**: drawn every hour around your level (day/night, busy and quiet spells). At most 60 onion visits are
  planned an hour; past that the whole amount is held down so the mix still holds.
- **Test clearnet / Test Tor** (Dashboard): two buttons, one for clearnet and one for Tor. Each sends one noise request
  right away (no pacing wait) through only the route it names, and never falls back to the other route. The answer
  shows under the buttons (web and desktop app): what was visited, through which route and how long it took, or,
  when it failed, why in plain words (blocked, not found, too many visits, the site's own problem, no answer, or
  nothing sent because every kind of noise has used today's allowance). If the route itself is off — clearnet noise
  off, Tor off, onion sites off — the answer says so and which switch to turn on, instead of quietly testing the
  other route. It is listed in Requests and the App log too. It runs in its own browser, apart from the noise: a
  browser driver belongs to the thread that started it, so sharing the live lane's browser broke both the test visit
  and the noise.
- **Max traffic** (Dashboard, off): like a car's Max A/C. One press sets the amount to the top of the slider (10),
  steady every hour, with "Adjust to my rhythm" and "Your own activity" (keep total traffic steady) no longer holding
  it back; a second press puts back exactly what was set before (it remembers across restarts). The daily budgets,
  data cap, active hours, low-data mode, polite pacing and per-engine search limits still apply, so it is the most
  noise the settings allow, not unlimited. While it is on, the button reads "Max traffic: ON" and a notice says so.

## 6. DNS

- **Source lists ship with the app**, all ten of them, so nothing has to be downloaded. Health shows the size and age of
  each. One that is empty, stale or failed gets a button that downloads only that list (`controller.refresh_feed`).
- **Spray and Pray** is off by default. It adds DNS lookups without loading pages. The household
  shares one stream, even when active hours overlap. It waits if nobody is within their active hours,
  everyone is paused or at their data cap, or the noise has stopped. It does not make up missed lookups.
  After at least 10 lookups, it checks the replies. Below 30% answered, it reduces the rate to 60% of
  the current rate, down to 5% of the selected speed. Above 80% answered, it increases the rate by 25%,
  up to the selected speed. It changes the delay between bursts, even for single lookups.
  Over TLS, it keeps one connection per resolver, but replaces it before use once it has sat unused longer than
  a random 4 to 9 seconds, drawn for each connection, because resolvers close idle connections. If a reused
  connection turns out to be closed or dead, the lookups are sent once more on a new connection; a new connection
  that fails is not retried, so only a resolver that really stopped answering slows it down.
- **Secure resolvers only** (default): noise DNS goes only to the secure resolvers (OpenNIC, no logs, DNSSEC), never
  to your normal DNS — your normal DNS is the one that sees your real browsing, so the noise never asks it anything.
  Installs that still had the old Mix default are moved to Secure once, automatically (`migrated_dns_secure`), and the
  log says how to put Mix back. **Mix**: your normal DNS most of the time (85%), switching in 10 to 60 minute blocks
  to the secure resolvers. **Your normal DNS**: every noise lookup goes where your real lookups go.
- **A lookup is refused rather than falling back.** In Secure mode, if no secure resolver is answering, the plan falls
  back to your normal DNS — and the noise refuses the lookup instead (`scheduler._dns_probe`): the log says the lookup
  was not sent to your normal DNS. Noise never leaks onto the resolver that sees your real browsing.
- **The oracle guard.** Noise never looks up or visits a site you really visited, unless you seeded it
  (`legalprivacy/oracle_guard.py`, `RealVisitGuard`). Real hosts come from your saved real browsing (a HAR file) and
  your browser history (re-read at most every 10 minutes as it loads); seeded hosts are My List and the public
  top-site lists (Tranco, Crux), which stay allowed because the noise could have learned them anywhere. The scheduler
  checks every noise visit and DNS lookup at the last step before it goes out (`scheduler._run_once_lane`), re-makes
  the target up to five times when it is blocked, and skips the round if all five are blocked; DNS bursts are filtered
  the same way. The onion lane is exempt: `.onion` names never leave this computer as DNS, and its list is vetted.
  Blocked visits and lookups are logged in plain words, and the guard counts them.
- **Chromium without Playwright (Linux).** Where Playwright is missing or its parts don't match, the noise drives the
  computer's own Chromium through ChromeDriver and Selenium, with a blank profile deleted afterwards. It never says it is
  headless or driven, sends no WebRTC around a proxy, and refuses hosts on the malware list. Every identity is that one browser:
  no phones and no Firefox (`systembrowser.py`).
- **A copy from a distribution's repository** (`LEGALPRIVACY_PACKAGED=1`) uses the system's Tor and browser, and leaves updates
  to the package manager.
- **No prefetching in the noise browser.** The Playwright browsers and the copy of your real Firefox get prefetching
  switched off (DNS prefetch, link prefetch, speculative connects — `realfirefox.NOISE_PREFS`), so loading a noise page
  never looks up a host the noise did not choose to visit. Your real Firefox profile is never touched: the prefs go
  into the copy's user.js only. Chromium has no verified switch for this, so that part stays a documented residual: a
  fresh profile has no real history or bookmarks to prefetch from.
- **Encryption follows the resolver, with no switch**: on your normal DNS a lookup goes exactly as your computer sends it
  (encrypted only if you set your system up that way), so it looks like your own; every lookup to any other resolver
  goes over **DNS over TLS** (port 853, certificate checked), never in plain text. The old "Encrypt the DNS lookups"
  checkbox is gone.
- Lookups look like a browser's: A, AAAA and HTTPS records, and the burst that follows a page load.
- **Tor DNS** (answering other programs' ordinary lookups through Tor exit relays) is **off**, never recommended, and
  turning it on needs a typed acknowledgement; while it is on, a red banner shows at the top of every page. For your
  own lookups, the Health tab recommends encrypted DNS to a resolver you trust.

## 7. Tor

- **VPN routing** (optional, [Docker guide](DOCKER.md#vpn-routing)): the Tor client and optional relay
  run alongside Gluetun or another VPN. Ordinary visits and DNS stay on the dashboard's network unless
  the dashboard also joins the VPN. Ordinary noise still never goes through Tor. A VPN firewall is required;
  the health check is not a kill switch. The Tor tab shows both routes and the health reported by the VPN.
- **Tor service**: the dashboard renews a private Unix socket connection every two seconds. A disconnect or
  ten seconds waiting for a renewal stops both Tor processes. If the VPN fails its local health check they
  stop until it recovers. No fallback to saved Tor addresses or a local process. The service uses the saved
  bridge and relay exclusions. Automatic bridge tests, Tor DNS and opening a separate Tor Browser are unavailable.
- **VPN relay**: automatic startup is blocked by default, even with an existing profile. Only a dedicated
  forwarded TCP port can be used, from Gluetun's read-only API, a port file or a fixed assignment. A missing
  or ambiguous assignment stops just the relay. A new port restarts it without overwriting the saved ORPort.
  Stop cancels retries and reconnects for that process. The relay is never an exit.
- **All local traffic over VPN**: the dashboard checks VPN health before starting noise or a test visit and
  on each watchdog check. It stops the noise on failure and retries when healthy if noise is still wanted.
  Paired browser visits are disabled because the host browser is outside the container. Remote machines and
  other devices have their own network routes.

- The app runs its own private Tor (installs the official bundle by itself), with **obfs4 bridges** by default and an
  automatic fallback to bridges. Bridges switched on automatically last for that run; your saved choice never changes.
- **Country exclusions**: Docker includes Tor's IPv4 and IPv6 country databases. With Debian's Tor package,
  the app uses `/usr/share/tor` for these files. The Tor bundle uses its own files.
- **Dead bridges are dropped and replaced.** Where bridges come from: the built-in ones ship in the official Tor bundle
  (kept current by its daily update); "Get bridges that work here" asks bridges.torproject.org. Every bridge the
  service offers is **tested before it is saved** (obfs4 and plain bridges must accept a connection; a webtunnel
  bridge must pass the same certificate check its helper program makes; Snowflake and meek are tested by Tor), and
  where and when they came from is recorded and shown on the Tor tab ("Bridges from"). While Tor runs, its log is
  read for a bridge that fails: a certificate that does not check out (for example one that expired) marks it dead at
  once, a bridge Tor cannot reach three times in ten minutes too. A dead bridge is said once, in plain words, its
  repeats are kept out of the log, and it is left out of every later start (7 days for a certificate, a day for an
  unreachable bridge); the Tor tab lists them ("Bridges left out"). Tor's own line for each failed try at a bridge
  ("Proxy Client: unable to connect … general SOCKS server failure") is kept at the Debug level: it is one try at
  one bridge, and Tor goes on to the others. What matters shows as a warning: a bridge named as stopped working, and
  "Every one of the … bridges has stopped working" (the app then tries the next way of connecting). Bridges from the service are fetched again after
  7 days (at the next start, never by restarting a Tor that works) and at once when every saved bridge is dead; ones
  you typed yourself are kept. Needs "If Tor gets stuck, try other ways by itself" (on by default).
- **Use a real Tor browser** (off): onion visits run in the real Tor Browser through the app's Tor (scrolling and
  reading like a person; opens a window). If Tor Browser is missing, it is installed when you switch this on, and a line
  under the option says how far it is. Off, or until it is ready: onion pages are fetched over Tor with Tor Browser's headers.
- **Relay** (on): a public middle relay that starts with the app; never an exit.
  Set `contribute.relay.enabled` to `false` to prevent startup even if `autostart` is on.
  To enable it again, complete the checklist and start the relay. This keeps your separate startup preference.
  A reset after an update keeps the relay's enabled setting, startup preference and checklist decision.
  The supplied Docker Compose file does not publish the relay port. See [Tor relay in Docker](DOCKER.md#public-tor-relay).
  Set `LEGALPRIVACY_RELAY_AUTOSTART=0` to prevent automatic starts without changing the saved
  preference. `1`, `true`, `yes` or `on` permits the usual startup checks. An unset variable also permits them
  unless the VPN service or dashboard VPN health check is configured.
  Other values, including an empty value, prevent automatic starts. Manual starts are not affected.
- **Relay speed limit** applies in each direction. Use the same units in the Tor tab, the profile
  (`contribute.relay.bandwidth_rate`) and `legalprivacy relay gen --bandwidth`. Check the preview
  before restarting. It shows the limit in bytes per second and decimal megabits per second.
  - For an internet plan, use `25 Mbps` or `25 Mb/s`. A small **b** means bits and a capital **B**
    means bytes with `ps` or `/s`. For example, `3 MB/s` means 3,000,000 bytes per second.
  - Use `KiB`, `MiB` or `GiB` for binary bytes and `Kib`, `Mib` or `Gib` for binary bits.
    An optional `/s` does not change these units.
  - Without a time suffix, Tor's existing units keep their meaning. For example, `5Mbit` means
    655,360 bytes per second. Bare `mb` and `MB` both mean 1,048,576 bytes, as in Tor.
    A number alone means bytes per second. The app rounds down to a whole byte per second.
  - The range is 75 KiB/s to 2,147,483,647 bytes/s. If a saved speed is invalid, the app keeps a
    backup and switches off automatic relay startup. Set the speed before turning startup back on.
- **Onion list**: 58 built-in sites (`onion.BUILTIN_ONION_SEEDS`) plus your own; the walk never follows links to
  sites that are not on the list.
- **Test Tor is onion-only; the exit check is opt-in.** "Test Tor" loads an onion site through Tor — that alone
  proves Tor works for this app, because the noise never uses a Tor exit. It never sends a clearnet request through
  Tor, and neither do the leak checks or the 10-minute real-IP watch, unless **"Check the Tor exit"** is switched
  on in Settings (off by default). An exit relay sees the destination of such a request (check.torproject.org),
  so the check is opt-in only. **"Show Tor exit IP"** (Tor tab, web and desktop app) runs that one request once,
  at your request, and does not switch the check on. Test Tor loads a random built-in onion site each time (no page
  of its own that marks the app), or one you pick from the list next to it, with Tor Browser's headers and a fresh
  login of its own; it is listed in Requests. An onion page that loads proves Tor is usable, so it ends a Tor alarm
  at once (so does the automatic check, and the exit check when it shows a Tor exit). When it works while the noise's onion visits fail, the Tor lane gets a fresh start.
- **Tor just connected**: unless a page loaded in the last minute, one test page follows 10 to 40 seconds later, however
  Tor came to connect. If it does not load, the ladder's fixes start at once and follow one after the other, each with its
  own check: new identity, restart, then the next way of connecting (at least about 2 minutes after the restart). A check that
  hangs for 4 minutes counts as failed.
- **Tor ladder** (keep-alive): Tor up but no onion page loads → an automatic check with one random onion page (from
  about 5 min). **If it loads, Tor works and the episode ends there**: a working Tor is never given a new identity,
  restarted, wiped or switched to other bridges, and no alarm is shown, however long the noise's own onion visits
  are not due (only its Tor lane gets a fresh start if its own visits were failing). If the check fails: a new
  identity (~8), a Tor restart (~11), deleting Tor's state and the next way of connecting (~13), the alarm (~15),
  then round again; every time is drawn per episode. The checks go on after the hour's onion
  visits are used up; only an hour with nothing planned at all is left alone. **The Tor pill is green only when an onion
  page loaded in the last 10 minutes** (it says how long ago); after that it is amber, "not confirmed". Tor restarting is a wait, never the end of an episode, and a
  restart of the noise (settings, Max traffic) keeps the ladder's clock: any onion page that loads through Tor (the
  noise's, the check's, or Test Tor's) ends the alarm. Every fix also gives the Tor lane a fresh start (new hidden browser, new logins). A new
  identity is never skipped: with a Tor Browser window open on the app's Tor, the noise gets new logins and a new
  hidden browser instead of Tor's NEWNYM signal, and that window's tabs keep their circuits.

## 8. Proof, ML and checks

- **Proof**: your traffic against the noise, minute by minute; a "looks like you" score with p-values; off vs on.
- **ML**: can a classifier tell your traffic from the noise? The strong-attacker self-test (`selftest.strong_attack`,
  forward split) now also reports the true positive rate and the **accuracy** at a false positive rate of 1 in
  100,000 (`selftest.accuracy_at_fpr`) — the share of all visits, real and noise, the attacker gets right, in plain
  percent. With fewer than 100,000 of your visits recorded, those numbers rest on your single highest-scoring visit,
  and the Proof tab says so in plain words.
- **Health**: what is installed and working, with one-click fixes.
- **Privacy score** (Kodachi-style), **who really answers your DNS** (external IP, owner, government or ISP flag), **your public IP**, **IPv6 privacy addresses**, and a **real IP alarm** if Tor ever shows your own address (only while the Tor exit check is switched on, since that check is what can see it)
- **Tools**: privacy check, DNS leak check, speed test, data estimate, MAC address, ClamAV, scraper, load tester,
  proxy tester.
  The DNS checks name the resolvers of NordVPN, Proton VPN, Mullvad, Surfshark, Private Internet Access, IVPN and
  Windscribe (from each provider's documentation), and the privacy and leak checks say whether they fit the VPN you
  have on. Private in-tunnel addresses count only while a VPN is seen.

## 9. Running it

- **Dashboard**: `http://127.0.0.1:8765/?t=<token>` (local only, token-protected). Order: the "Protection is on" banner
  beside the browser line; today's counts; Quick controls; Nudge the mix; hits per minute (web pages, Tor pages, and lookups in their own colour, with failed pages and failed lookups apart); each route.
  The token is per-install and kept between launches, so a bookmarked link keeps working; a link the server
  rejects is a stale one, and the rejection page says where the current link is (`systemctl status legalprivacy`,
  or `./start-legalprivacy.sh --url`). The update script prints a link only after the server answers it with
  that link's token, and re-reads the link on every attempt, so a restart handover cannot leave a stale link
  printed as the dashboard.
- **Docker images**: use `ghcr.io/asonpeikoff/legalprivacy:latest` for the latest published stable image or
  replace `latest` with a release tag such as `v2.32.0`. Docker selects Linux amd64 or arm64. You can still
  build from source. See [Running in Docker](DOCKER.md).
- **Docker health check**: the token-protected `GET /api/health` returns only the service name and status,
  for example `{"legalprivacy": "idle"}`. The status is `running` or `idle` (HTTP 200), or `degraded` (HTTP 503).
  The check reads existing app state. It does not send test traffic or confirm relay port reachability.
  See [Container health](DOCKER.md#container-health).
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
- **Forced update**: `./start-legalprivacy.sh --update --force` moves a stuck checkout (edits, half-done merge,
  other branch, root-owned files) to the newest `master`; edits go to `git stash`, commits to a `backup-*` branch.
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
- **Keep-alive**: the noise never stops while the app is open; a watchdog restarts a stopped or stuck run. A restart
  of the noise (keep-alive, settings applied, Max traffic) keeps today's counts ("Hits today", data), this hour's
  spending, "Running for" and Tor's health, so it is never a way round the daily limits.
- **Relay reachability**: the dashboard waits for Tor's own port test. It reads the result with or without
  the relay's IPv4 or IPv6 address. A running relay alone does not prove that other relays can reach it.
- **Relay keeps going**: a relay that stops by itself is started again after a random 20–90 s (at most 3 times an
  hour); the log says in plain words why it stopped (exit code 0 means it was told to stop) and quotes its last line.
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

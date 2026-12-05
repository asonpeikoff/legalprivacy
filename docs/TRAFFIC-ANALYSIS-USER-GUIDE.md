# Traffic Analysis Defence — User Guide

> Plain-language guide to what legalPrivacy's traffic defence does, how to turn it
> on, what each setting does, and how to tell whether it is working. Every technical
> term in this guide is defined in
> [TRAFFIC-ANALYSIS-GLOSSARY.md](TRAFFIC-ANALYSIS-GLOSSARY.md) on first use, and
> collected there in full. The ideas behind it are in
> [TRAFFIC-ANALYSIS-CONCEPTS.md](TRAFFIC-ANALYSIS-CONCEPTS.md).

## What it is

When you browse, somebody watching the network can learn a lot without ever seeing
the contents of your pages: which sites you visit, when, how long you stay, in what
order, and what your traffic looks like packet by packet. That is **traffic
analysis**. legalPrivacy defends against it by generating **cover traffic** —
believable background traffic (web pages in a real browser, plain web fetches,
searches, DNS lookups, package installs, optional Tor onion-site visits) — so that
bulk analysis of your traffic says less about you. Your real browsing hides in a
crowd of ordinary-looking browsing.

The defence works at two layers, and you need both (see the Concepts page for why):

- **Request layer** — *what* is fetched, *when*, *in what order*, with *what
  headers*. This is what the app shapes today: which sites, how often, how long
  the gaps are, which persona (a made-up browsing identity with its own tastes,
  user agent, and habits) is doing it.
- **Packet layer** — the *sizes, timing, and order of the individual packets* that
  carry each request. Every request your computer makes is packets on the wire, so
  the noise has a packet layer too, and it has to be shaped, not ignored. Packet
  shaping (fresh shaping profiles per session, matching burst shapes, permuting
  order, making the plain lane's TLS fingerprint look like a real browser) is the
  work now under way — see "What it does not do yet" below.

## Turning it on

**From the dashboard (easiest).** Start the app and open the dashboard:

```
legalprivacy ui
```

The dashboard opens at `http://127.0.0.1:8765` by default. Press **Start** (or the
equivalent in the desktop app, `legalprivacy-gui`). The noise runs until you press
**Stop**. Nothing you do is stored after the noise stops, and there is no telemetry.

**From the command line.**

```
legalprivacy run
```

That runs the noise schedule until you stop it (Ctrl+C). See
[TRAFFIC-ANALYSIS-USAGE-GUIDE.md](TRAFFIC-ANALYSIS-USAGE-GUIDE.md) for every
command, including `--once` (one round, then stop) and `--dry-run` (show what
would happen without sending anything).

**First run checklist.**

1. Run `legalprivacy doctor` — it validates your profile and probes whether each
   transport (plain web, Tor) is healthy.
2. Open the dashboard and press **Send a test visit** — one noise request right
   away, no pacing wait. It shows what was visited, through which route, and how
   long it took — or, if it failed, why, in plain words.
3. Look at the **Proof** tab (below) before you rely on the defence.

## The lanes

The noise is organised into **lanes** — separate streams of traffic, each on its
own thread, so a long session on one lane never blocks the others:

| Lane | What it does | Default |
| --- | --- | --- |
| **clearnet** | Visits pages in a real browser (Playwright), scrolling, dwelling, and clicking the way a person does | On |
| **clearnet-plain** | Direct web fetches with no browser (fast, cheap — impersonates a real browser's TLS, see the TLS fix below) | 0% by default — off unless you turn it up |
| **tor** | Visits `.onion` sites through Tor only | On if Tor is enabled |
| **DNS** (side stream) | DNS lookups, including decoy lookups — guarded, so never a site you really visited | On |
| **packages / files** (side streams) | Package installs and file activity, so the machine looks lived-in | On |

Several rule sets act at the same time, the way a person has several things going
on at once. Budgets, hourly planning, and the Tor keep-alive are shared across
lanes.

**Tor lane rules you should know.**

- The Tor lane visits `.onion` addresses only. It never sends ordinary web traffic
  through a Tor exit by default — an exit relay would see the destination, and the
  noise does not need it.
- **Test Tor** is onion-only: it loads an onion site through Tor, which alone
  proves Tor works. A success clears the Tor alarm like a normal onion visit.
- **Show Tor exit IP** (Tor tab) runs one check through a Tor exit, once, when you
  press it, and does not switch anything on.
- The setting **Check the Tor exit** (Settings > General, off by default) brings
  back the old behaviour for people who want it: Test Tor, the leak checks, and
  the 10-minute real-IP watch then use the exit check.

## How the noise paces itself

The noise paces itself like a person, not like a machine. The **pacer** draws the
gap before each hit from a human-shaped distribution:

- About 20% of gaps are rapid follow-ups (1.5–3 seconds) — clicking a search
  result or a related link.
- About 65% are ordinary gaps, drawn at random between 3 and 25 seconds.
- About 15% are reading pauses, 25–55 seconds — looking through an article.

On top of that, a **diurnal curve** (a daily rhythm) makes the noise busier in the
evening (peaking 19:00–22:00) and quieter at night (trough 04:00–05:00), and a
**sitting** pattern groups hits the way people browse: a few searches close
together (about 3–4 hits per sitting, gaps around 9 seconds), then a long idle gap,
then another sitting. The result is irregular — never a steady drip. A steady drip
is itself a fingerprint.

**No two sessions shape the same way.** Each lane draws a fresh **shaping
profile** at the start of every session — and draws again whenever its identity
rotates: its own gap range, sitting size, diurnal peak and strength, and burst
parameters, each drawn from a range, and the parameters themselves are jittered,
not just the draws from them. Two sessions on the same lane, let alone on
different lanes, never share the same shaping machine. That is the deployable
lesson of the December 2026 research (the DAITA lesson): per-connection
randomness is what holds up against an attacker that retrains on the defence.

**Bursts, not averages.** Real browser traffic is bursty — a page load pulls the
page and a handful of subresources in a fraction of a second, then silence — so
the noise is shaped to match the burst, not the average rate. A plain-lane visit
loads the page's own subresources in a burst (up to 6 requests, staggered by up
to a tenth of a second, in shuffled order), and big pages are fetched in 2–4
**Range** pieces (only where the server advertises it; otherwise one fetch, and
the log says so). The measured baseline to beat: 6 requests, 75,009 bytes in
0.068 seconds against a real browser's 0.066 seconds.

**Interleaving: real and noise in one timeline.** The noise does not run as a
clean parallel stream next to your real browsing, where an observer could
separate the two by timing alone. Lanes start their sittings together in shared
windows (every 2–5 minutes, drawn at random), so the fragments of real and noise
traffic are mixed together in one timeline. One honest limit: the app can only
interleave traffic it sends itself — your own browsing joins the same timeline
only through the Firefox plugin, which hands your real visits to the scheduler.
Without the plugin, the noise is interleaved across its own lanes, not with your
browsing.

Each lane also takes a **browsing habit** for 5 to 25 minutes, then picks again, and
a **daily budget** caps how much each engine does per day, so the noise cannot run
away with your bandwidth. A failing transport is **dimmed**: it is tried about one
pass in ten while it keeps failing, and goes back to full pace as soon as a visit
succeeds. The Tor lane is never dimmed.

## The settings that matter most

These live in Settings (web dashboard and desktop app keep the same settings) and
in `config.yaml` under the app folder (set `LEGALPRIVACY_HOME` to move it).

- **Active hours** — the hours the noise is allowed to run. Outside them, it is
  quiet. Match them roughly to when you are actually at the machine.
- **Daily rhythm / Adjust to my rhythm** (Proof tab) — corrects the hourly plan
  from your real activity, so the noise follows your day instead of a generic one.
- **Data cap and low-data mode** — hard limits on how much traffic the noise may
  make. If you are on a metered connection, set these first.
- **Engines** — which search engines and sources the noise uses, and their shares
  of the hourly mix. Spreading across engines matters: one engine doing everything
  is a pattern.
- **Transports** — which lanes are on (clearnet browser, clearnet-plain, Tor) and
  their shares. Remember clearnet-plain is 0% by default for a reason (see below).
- **DNS** — DNS lookups go over **DNS over TLS** (port 853, certificate checked),
  never in plain text. The noise also makes decoy DNS lookups, and the **Spray**
  tool has its own rates: low is about one lookup every 3–4 seconds, medium about
  one a second, high about three a second, with the gap between bursts drawn at
  random every time.
- **Identities / personas** — how many made-up browsing identities the noise
  rotates through. Each has its own tastes (search words), user agent, and pace,
  so the noise does not look like one person doing everything.

**The TLS fix (plain lane).** The browser lane is a real browser, so its
network fingerprint looks like a real browser's. The plain lane used to be plain
Python web requests, and its **TLS fingerprint** (the JA4 fingerprint — the
tell-tale shape of its encrypted handshake) looked like Python, not like Chrome
or Firefox, so a classifier could label plain-lane noise as noise. That is fixed:
the plain lane now fetches through **curl_cffi**, a transport that impersonates a
real browser's TLS handshake and HTTP/2 settings — it picks the impersonation
target from the identity's own user agent (Chrome, Firefox, or Safari, nearest
known version at or below the one the identity claims), so the handshake, the
HTTP/2 settings, and the user agent all agree with each other. And the browser
lane now uses **your own browser most of the time** — the browser you actually
use, not a blank copy launched under a different account — mixing in the other
browsers at random (your browser leads 85% of identities by default — the share
in Settings, honoured as it stands, with each identity drawing its own browser
against it, so the choice is never fixed). The plain lane's old Python transport is gone from the
app: if curl_cffi is not installed, there is no plain lane at all — the app says
so in the log in plain words, and the browser lane carries the noise instead.

*How to verify it:* run `legalprivacy doctor` — it reports whether the
browser-impersonating transport is available. In the dashboard log, a plain-lane
visit says which browser it impersonated. If you capture your own traffic, the
plain lane's handshake (JA4) now matches a real Chrome, Firefox, or Safari of the
same version instead of Python's.

*How it stays current as browsers change:* the impersonation targets are a table
in the code (`transports.py`, `_CHROME_TARGETS`, Chrome 99–133, plus Firefox 133
/ 135 and Safari 17 / 18) and a test (`tests/test_session_randomness.py`) pins the
mapping from user agent to target. When browsers move on, the table is extended
with the new versions and the test is updated to match — a target that no longer
matches a real browser fails the test, so a stale impersonation cannot ship
silently. The plain lane's share stays at 0% by default, so you still choose how
much of your cover rides on it.

**The DNS oracle guard.** An "oracle" is anything that can answer "did this
person visit X?" — a DNS resolver keeping logs, a certificate-status responder, an
ad exchange. The noise is safe from them only while its targets come from
somewhere else than your real browsing. The guard works like this: the app builds
a list of hosts you really visited — from your saved real browsing (a HAR file)
and your browser history — and checks every noise visit and every noise DNS
lookup against it before anything leaves this computer. If a noise target, a
search result, or a link on a noise page leads to a site you really visited, the
noise skips it (up to five other tries, then that round is skipped) and says so in
the log in plain words. Sites you seeded yourself — My List, and the public
top-site lists — stay allowed: you told the app about those, and a lookup for a
site millions of people visit says nothing about you. The guard protects the
sensitive tail (your bank, a niche site, a personal domain) while popular sites
stay available to the noise.

Two things changed with it. First, **noise DNS now uses the secure resolvers
only, by default** — the old default sent noise DNS through your normal resolver
85% of the time, which is the same resolver that sees your real browsing. Existing
installs are moved to Secure once, automatically, and the log tells you how to
put Mix back in Settings if you want the old mix. Second, if no secure resolver
is answering, a noise lookup is **refused rather than falling back** to your
normal DNS — the log says the lookup was not sent. And the noise browser never
prefetches: DNS prefetch, link prefetch, and speculative connects are switched
off in the Playwright browsers and in the copy of your real Firefox, so loading a
noise page never looks up a host the noise did not choose to visit. (Chromium has
no verified switch for this, so that part is documented as a residual: a fresh
profile has no real history or bookmarks to prefetch from, and prefetch there is
page-driven only.)

*How to verify it:* the log shows skipped hosts ("Skipped example.com: you
really visit it, so the noise leaves it alone"), and the guard's counts are in
the dashboard. To test it yourself, add a site you visit to a HAR file (or visit
it in the browser the app reads history from), start the noise, and watch that
host never appear in the noise's visits or lookups.

*How it stays current:* the guard re-reads your history as it loads (at most
every 10 minutes), so a site you start visiting becomes protected without you
doing anything. The seeded lists (My List, Tranco, Crux) are the only exemption,
and they are lists you can see and edit.

## Reading the Proof tab (self-test)

The **Proof** tab answers one question: *is the noise distinguishable from you?*
It shows your traffic against the noise, minute by minute, plus a "looks like you"
score with p-values, and an off-vs-on comparison.

How to read it:

- **The two lines should overlap.** Your traffic and the noise, plotted minute by
  minute, should rise and fall together — busy when you are busy, quiet when you
  are quiet. If the noise is flat while you are spiky (or the other way round),
  adjust the daily rhythm or the active hours.
- **The "looks like you" score should be near chance.** The self-test trains an
  attacker (a website-fingerprinting classifier — software that tries to guess
  which site a traffic trace belongs to) on the noise and tests it against your
  real traffic, using a **forward split** (trained on earlier traffic, tested on
  later traffic, the way a real attacker would have to work). It reports the
  **true positive rate (TPR)** — how often the attacker is right — at a **false
  positive rate (FPR)** of 1% and 0.1%, and now also at **1 in 100,000** false
  alarms, with the **accuracy** at that rate — the share of all visits, real and
  noise, the attacker gets right, in plain percent. Lower is better: a TPR near
  the FPR means the attacker is guessing. A high TPR means the noise is telling
  you apart. Accuracy is the number to quote: it is what a person can read, not
  leakage in bits. One honest note the Proof tab carries: with fewer than 100,000
  of your visits recorded, the 1-in-100,000 numbers rest on your single
  highest-scoring visit, so they really allow 1 false alarm in however many
  visits you have — treat them as how the strongest few visits compare, not a
  measured rate, until you have the visits to back them.
- **Off vs on.** Run the comparison with the noise off, then on. The score should
  drop when the noise is on. If it does not, the noise is not covering what the
  attacker is seeing — check the lanes and the TLS fix above.
- **Adjust to my rhythm** uses your real activity to correct the hourly plan. Use
  it after a few days of real use, not on day one.

What the numbers mean, in one line: the self-test reports how often a trained
attacker can still pick your real traffic out of the noise. Near chance is good.
Anything far above chance is a to-do list, not a failure of the idea — it tells you
exactly which layer to fix.

## What it does not do yet (honest list)

- **No packet-level padding machine yet.** The research is clear that padding
  alone is weak against a strong adaptive attacker (see Concepts), and that the
  defences that work — fresh shaping per session, burst matching, order
  permutation, TLS impersonation — need a packet layer to live in. The first four
  of those are now in the app (fresh shaping profiles per session, burst matching,
  TLS impersonation, interleaving, plus the DNS oracle guard and accuracy
  measurement at 1 in 100,000 false alarms), but they live at the request layer
  and in the transports, not in a packet-shaping machine — that machine, a local
  shaping proxy the traffic passes through, is the next work, not a finished
  feature. Do not assume packet shaping is happening because the noise is running.
- **No QUIC cover.** There is no QUIC client in the app, so QUIC-specific
  defences are deferred.
- **No email noise yet.** Multiple encrypted email accounts sending generated mail
  between themselves is a planned future feature, kept in its own low-priority
  thread. It is not in the app.
- **No DDoS-method porting, ever.** Methods from denial-of-service toolkits are
  attack methods. They are not cover traffic and they will not be adapted.

## If something looks wrong

- **A lane is quiet:** check `legalprivacy doctor` and the lane's log. A dimmed
  transport is tried one pass in ten — wait, or check the failure reason in the log.
- **Tor alarm will not clear:** press **Test Tor** (onion-only). A success clears
  it at once. If it keeps failing, the Tor tab shows whether Tor itself is up.
- **The Proof score is high:** check the TLS fix (plain lane share), the daily
  rhythm (does the noise follow your day?), and whether the browser lane is
  actually running — the browser lane is the cover that passes as human.
- **Nothing is stored after you stop.** If you stop the noise and start it again,
  it starts fresh. That is by design.

# Activities: noise that looks like common tasks

**Status: DRAFT. Not approved, not scheduled, not for production.** No code exists. Lower priority than the browser work.

## Why

The owner wants both the Tor and the ordinary web traffic to look like common tasks (shopping, browsing and downloading
files, watching things), not page after page. The pieces exist (file transfers, coming back to a page later) but do too little.

The noise does not have to match an average person's amount of traffic (owner's decision). Proposed consequence: each
activity must still look real by itself, because noise that is easy to recognise can be filtered out.

## Today

| Activity | Ordinary web | Tor |
|---|---|---|
| Shopping | Shop pages are visited; nothing is compared or returned to as a shopper would | None |
| Watching | Only the optional Adult sittings start a video and stay (`Target.watch`) | None |
| Files | Single files up to 20 MB, unrelated to the page being read (`files.py`) | Now and then one file, up to 8 MB, linked from an onion page |
| Coming back | One page for up to 2 hours (`Runner._maybe_linger`) | 20 to 30 minutes on one site |

`adult.Session` is the one scripted sitting: `next_step()` gives the next page, `seen()` takes what came back.

## Proposed activities

| Activity | Beginning, middle, end |
|---|---|
| Shopping | Search, open 3 to 8 products, compare, leave, come back hours or days later |
| Reading up | Search, open several results, go back to the best one |
| Watching | Pick a video, play it muted for 3 to 45 minutes; sometimes quit early or start another |
| Getting files | Browse a public library, read a page, download one file or several in a row |
| Tor | Long reading, following a news site, browsing then downloading several files from listed sites |

- The amount slider sets how often. The persona picks subjects. Several activities may run at once.
- Some are interrupted and resumed. Return visits are remembered in memory only, so "days later" needs the app to stay open.
- One switch per activity in both UIs; the Dashboard names the activities in progress.

## Rules that stay

- Never a cart, checkout, sign-in or any money step (`engines._looks_like_page`).
- The Tor lane visits `.onion` only and never uploads. The built-in list has no shops or video sites, so Tor copies the
  pattern of these tasks, not their content. Tor downloads stay modest: volunteers carry that traffic.
- The daily data cap, low-data mode, active hours and `oracle_guard.py` override every activity.
- Nothing is stored after the noise stops.

## Approaches

| | How | Trade-off |
|---|---|---|
| **A (recommended)** | One small `Activity` interface taken from `adult.Session`; each task is a class; the scheduler runs whichever is due | Reuses a tested pattern; needs a careful scheduler change |
| B | More options on the existing long sessions | Least code; cannot express search, compare, return |
| C | Recorded scripts replayed per site | Most exact; breaks whenever a site changes, and replays repeat |

## Order of work

1. Shopping and reading up. 2. Watching and files. 3. Tor.

## Open questions for the owner

1. Approach A, B or C?
2. Daily data for watching and files. 1 GB was called "kind of low"; 10 GB (about 300 GB a month) is a proposal, not agreed.
3. Should activities be on by default for existing installs?

## Not in this design

A later "philosophy" section, where one choice adjusts several settings (owner's idea, possible future feature). The
activity settings should be plain values it can set.

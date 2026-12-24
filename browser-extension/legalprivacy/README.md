# legalPrivacy browser extension (Firefox and Chromium)

Decoy searches for a made-up person, from inside your own browser, so your real searches are a few among many. It works
**alone**, for people who won't install the desktop app, or **paired** with the app, where it follows the app's persona
and takes over the searching (the app holds its own searches back, so one made-up person never searches from two places
at once). The desktop app stays the main product; this is an optional add-on.

## Load it (development)

**Firefox (140 or newer):** open `about:debugging#/runtime/this-firefox`, choose **Load Temporary Add-on…** and pick
`manifest.json` in this folder. It stays until Firefox closes. A permanent install needs Mozilla's signature
(addons.mozilla.org, listed or unlisted).

**Chrome, Edge or Brave (121 or newer):** open `chrome://extensions` (or `edge://extensions`, `brave://extensions`),
switch on **Developer mode**, choose **Load unpacked** and pick this folder. Chrome shows a warning that it ignores
`background.scripts` and `contextualIdentities`; those are for Firefox and do no harm.

Store packages: `python tools/build_extension_data.py --zip` writes `dist/legalprivacy-firefox.zip` and
`dist/legalprivacy-chromium.zip`, each with only its own browser's manifest keys. How to publish them: `docs/EXTENSION-STORES.md`.

## Settings

- **Persona** and **how closely it's followed**: the same personas as the app. A persona decides the topics, the search
  engines (each made-up person keeps a home engine for most searches) and the hours it is busiest.
- **How many**: 1 to 10, about 2 to 25 searches an hour at busy times, in sittings of a few related searches.
- **Quietly** (default): the results page is fetched in the background and never shown or run, so no ad or script on it
  can do anything. **In a background tab**: it loads like any page for a few seconds, then the tab closes and leaves
  your history.
- **Keep them apart from me** (default): no cookies go with the searches, so an engine can't file them under your
  account. **Count them as mine**: your cookies go with them, so they land in the profile an engine keeps of you (the
  TrackMeNot way); signed in, they may show in that account's history.
- **Cover topics**: topics you really search for and would rather not stand out; about 15% of the decoys go to them
  and their neighbours.
- **Pair with the app**: the dashboard address and token (the part after `?t=` in the dashboard link). In Firefox you
  can also let the app open its page visits here, in a separate container, wiped from history afterwards.

## What it never does

It never reads your own searches, tabs, history, passwords or cookies; never opens a search result or clicks anything;
never searches words to do with adult content, gambling, weapons, drugs, hacking or violence. Its list of recent decoys
lives in session storage and is gone when the browser closes.

## How it's built

- `data.js` is generated from the app (`python tools/build_extension_data.py`): personas, engine mixes, hours, themes,
  real people's searches, the safety word list. A test fails if it falls behind the app.
- `lib/engine.js`: what to search, where and when (no browser APIs; tested in Node).
- `background.js`: the sittings (`alarms`), the searches, pairing (`POST /api/extension/hello` about every minute),
  and the app's page visits (Firefox). `sw.js` loads the same scripts as a Chromium service worker.
- `popup/`, `options/`: status and recent decoys; settings.
- Tests: `node --test browser-extension/legalprivacy/test/engine.test.js` (also run by the Python suite).

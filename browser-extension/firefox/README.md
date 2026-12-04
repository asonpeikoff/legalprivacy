# legalPrivacy browser plugin — Firefox

Lets the legalPrivacy desktop app drive this browser for its background-noise
visits, instead of driving a separate Playwright or Selenium browser. The
plugin runs in your real Firefox, with your settings and extensions — so the
traffic looks like you — while the noise stays sealed off from your own
browsing.

## Install (development)

1. Open `about:debugging#/runtime/this-firefox` in Firefox.
2. "Load Temporary Add-on…" and pick `manifest.json` in this folder.
3. Open the add-on's Options and paste the dashboard token — the part after
   `?t=` in the dashboard link the app prints (or on
   `systemctl status legalprivacy`). Leave the dashboard address as it is
   unless you changed the port.
4. In the desktop app, visits flow to the plugin once the scheduler hands
   them over (Phase 2). For now you can try the round-trip by hand:
   `POST /api/extension/enqueue` with `{"url": "https://example.com"}`,
   then watch the plugin open it and `GET /api/extension/state`.

Release installs need Mozilla's signature (addons.mozilla.org, listed or
unlisted) — a temporary install is unsigned and goes away when Firefox
closes.

## How it works

- `background.js` polls `GET /api/extension/next` on the dashboard every 5 s
  (same token auth as the rest of the dashboard, `X-Token` header). When a
  visit is waiting, it opens the URL in a tab inside a dedicated
  "legalPrivacy" container, waits for the page to load, asks `content.js` to
  act human for the dwell time (scroll, mouse moves, a little text
  selection), wipes the visit from history with `history.deleteUrl`, closes
  the tab, and reports back with `POST /api/extension/report`.
- `content.js` only runs on pages the plugin opened, and only when asked. It
  reads nothing from the page and sends nothing back except "done".
- `options.html` / `options.js`: dashboard address, token, on/off.

## What it never does

- Never touches tabs it did not open, and never reads your cookies, logins,
  saved passwords, or other tabs.
- Never visits anything except what the desktop app queued (or, in the
  standalone mode coming later, what its own scheduler picks).
- Noise history is deleted after each visit; noise cookies live in the
  container, apart from yours.

## Chrome

Same protocol, same content script — but Manifest V3 on Chrome uses a
service-worker background (no persistent page), so the poll loop moves to
`chrome.alarms` + storage. That build comes after the Firefox plan is
reported and approved; see the scope note in the project files.

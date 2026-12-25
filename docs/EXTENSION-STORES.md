# Publishing the browser extension

One extension, two packages: `python tools/build_extension_data.py --zip` writes `dist/legalprivacy-firefox.zip` and
`dist/legalprivacy-chromium.zip`. Raise `version` in `browser-extension/legalprivacy/manifest.json` before every upload.

Only the owner can submit: each store needs a developer account in the owner's name, which accepts its agreement.

| Store | Reaches | Where | Upload |
|---|---|---|---|
| Firefox Add-ons | Firefox | <https://addons.mozilla.org/developers/> | `legalprivacy-firefox.zip` |
| Chrome Web Store | Chrome, Brave, and Edge if people allow other stores | <https://chrome.google.com/webstore/devconsole> (one-time fee) | `legalprivacy-chromium.zip` |
| Edge Add-ons (optional) | Edge | Microsoft Partner Center | `legalprivacy-chromium.zip` |

Start with Firefox. "Unlisted" there gives a signed file for the project's own download page, without a store listing.

**The main risk:** the extension sends automated searches, which search engines' terms may forbid, and the Chrome Web Store
is run by one of them. It may be refused or removed there. Nothing in the app depends on it being listed.

## Listing text

**Name:** legalPrivacy

**Short description (132 characters at most):** Decoy searches for a made-up person, so your real searches are a few among many.
Works alone or with the legalPrivacy app.

**Description:**

> Search engines keep a profile of what you search for. legalPrivacy adds decoy searches for a made-up person, on ordinary topics,
> in short sittings at human hours, so your own searches are a few among many.
>
> - Pick a persona, how many searches, and which topics you want covered.
> - By default decoys carry no cookies, so they are not filed under your account.
> - It never opens a result, never clicks an ad, and never searches adult, gambling, weapons, drugs or violent topics.
> - It never reads your searches, tabs, passwords or cookies.
> - Works alone. If you also run the free legalPrivacy desktop app, it follows the app's persona and does its searching.
>
> It makes a profile of you less certain. It does not make you anonymous.

**Single purpose (Chrome):** sends decoy web searches so that a search engine's profile of the user is less accurate.

**Remote code (Chrome):** none. Every script is in the package.

**Screenshot (1280x800):** `docs/screenshots/extension-options.png`

## Why each permission

| Permission | Why |
|---|---|
| `storage` | Your settings; the list of recent decoys, gone when the browser closes |
| `alarms` | When the next few searches happen |
| `tabs` | Opens a decoy in a background tab and closes it, if you choose tabs instead of quiet searches |
| `declarativeNetRequestWithHostAccess` | Gives the decoy searches the headers of an ordinary search page, so they can't be sorted out at a glance. Only this extension's own requests to the search engines; never your pages |
| `history` | Takes the decoy's own address out of your history. It never reads history |
| Search engine sites | Sends the decoy searches there |
| `127.0.0.1`, `localhost` | Pairs with the desktop app on the same computer, if you use it |
| `contextualIdentities` (Firefox) | Keeps decoys in a container of their own, away from your cookies |
| `scripting`, all sites (Firefox, asked for only when switched on) | Lets the desktop app open its page visits in this browser |

## Privacy policy

Both stores ask for one at a public address. This section can be linked.

> The legalPrivacy extension has no server and sends nothing to its makers: no account, no analytics, no ads.
>
> It sends made-up searches to the search engines you leave switched on. They see those searches and your internet address, as
> with any search. Topics you type under "Cover topics" are used to make some of them, so words close to those topics reach the
> search engines. Unless you choose "Count them as mine", no cookies go with them.
>
> Your settings stay in your browser. If you pair it with the legalPrivacy desktop app, it talks to that app on your own
> computer only: whether it is searching, which browser it is, its version, and how the visits the app asked for went.
>
> It does not read your searches, browsing history, passwords or cookies, and it sells or shares nothing.

## Before each upload

- `python -m pytest -q tests/test_extension_bundle.py tests/test_extension_api.py`
- `npx addons-linter dist/legalprivacy-firefox.zip` (0 errors; its one warning is about Firefox for Android, not a target)
- Load both packages by hand (see the extension's README) and let each make one search.
- `data_collection_permissions` says "none". That is the owner's statement to Mozilla: check it still holds.

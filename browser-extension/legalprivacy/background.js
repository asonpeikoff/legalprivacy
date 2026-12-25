/* legalPrivacy extension: background (Firefox event page and Chromium service worker alike).
 *
 * Alone: makes decoy searches for a made-up person (lib/engine.js decides what, where and when).
 * Paired with the desktop app: checks in with it every minute, follows the app's persona, and tells it that it is
 * making the searches, so the app holds its own back (one person, searching from one place). If the app goes away,
 * the extension carries on with its own settings and the app's lease runs out by itself.
 * Firefox only, if you allow it: also opens the page visits the app hands it (the earlier "plugin" job), in a separate
 * container, wiped from history afterwards.
 *
 * It never reads your own searches, tabs, history or cookies. Its log of decoys lives in session storage and is gone
 * when the browser closes.
 */
/* global LP_DATA, LPEngine */
"use strict";

const B = globalThis.browser;
const E = globalThis.LPEngine;
const D = globalThis.LP_DATA;
const VERSION = B.runtime.getManifest().version;
const CONTAINER_NAME = "legalPrivacy";
const SESSION = B.storage.session || B.storage.local;      // session storage: gone when the browser closes

const DEFAULTS = {
  enabled: true, persona: D.defaultPersona, personaShare: 0.8, level: 4, mode: "quiet", cookies: "apart",
  coverTopics: [], coverShare: 0.15, typos: false, activeHours: false, activeFrom: 8, activeTo: 23, pausedUntil: 0,
  pair: false, dashboardUrl: "http://127.0.0.1:8765", token: "", desktopVisits: false,
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const rng = E.makeRng((Date.now() ^ Math.floor(Math.random() * 2 ** 31)) >>> 0);
const hourNow = () => { const d = new Date(); return d.getHours() + d.getMinutes() / 60; };

async function settings() {
  const s = await B.storage.local.get(DEFAULTS);
  s.dashboardUrl = String(s.dashboardUrl || DEFAULTS.dashboardUrl).replace(/\/+$/, "");
  return s;
}

/* The settings the searching follows: yours, or the app's while paired and the app answered in the last 5 minutes. */
async function effective() {
  const s = await settings();
  const { lpPair } = await SESSION.get({ lpPair: null });
  if (s.pair && lpPair && lpPair.ok && Date.now() - lpPair.at < 5 * 60e3) {
    return Object.assign({}, s, {
      persona: lpPair.persona || s.persona, personaShare: lpPair.persona_share ?? s.personaShare,
      engines: lpPair.engines || null, coverTopics: lpPair.cover_topics || [], coverShare: lpPair.cover_share ?? 0.15,
      typos: !!lpPair.typos, level: lpPair.level || s.level, activeHours: !!lpPair.active_hours,
      activeFrom: lpPair.active_from ?? 8, activeTo: lpPair.active_to ?? 23, paired: true,
    });
  }
  return Object.assign({}, s, { engines: null, paired: false });
}

async function log(entry) {
  const { lpLog } = await SESSION.get({ lpLog: [] });
  lpLog.unshift(Object.assign({ t: Date.now() }, entry));
  await SESSION.set({ lpLog: lpLog.slice(0, 60) });
}

// ── the desktop app ─────────────────────────────────────────────────────────────────────────────────────────────
async function api(path, { method = "GET", body = null, timeout = 8000 } = {}) {
  const s = await settings();
  if (!s.token) return null;
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeout);
  try {
    const res = await fetch(`${s.dashboardUrl}${path}`, {
      method, signal: ctl.signal, credentials: "omit",
      headers: { "X-Token": s.token, "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : null,
    });
    return res.ok ? await res.json() : null;
  } catch (e) {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

async function searching(s) {
  return !!(s.enabled && Date.now() >= (s.pausedUntil || 0) && E.inActiveHours(s, hourNow()));
}

async function hello() {
  const s = await settings();
  if (!s.pair || !s.token) { await SESSION.set({ lpPair: null }); return null; }
  const eff = await effective();
  const out = await api("/api/extension/hello", {
    method: "POST",
    body: { searching: await searching(eff), browser: globalThis.LP_IS_FIREFOX ? "firefox" : "chromium", version: VERSION },
  });
  await SESSION.set({ lpPair: out ? Object.assign({ at: Date.now() }, out) : { ok: false, at: Date.now() } });
  return out;
}

// ── one decoy search ────────────────────────────────────────────────────────────────────────────────────────────
async function containerId() {
  if (!B.contextualIdentities) return null;
  const found = await B.contextualIdentities.query({ name: CONTAINER_NAME });
  if (found.length) return found[0].cookieStoreId;
  return (await B.contextualIdentities.create({ name: CONTAINER_NAME, color: "green", icon: "fingerprint" })).cookieStoreId;
}

function waitForLoad(tabId, ms) {
  return new Promise((resolve) => {
    const timer = setTimeout(() => { done(); resolve(false); }, ms);
    function onUpdated(id, info) { if (id === tabId && info.status === "complete") { done(); resolve(true); } }
    function done() { clearTimeout(timer); B.tabs.onUpdated.removeListener(onUpdated); }
    B.tabs.onUpdated.addListener(onUpdated);
  });
}

/* A quiet search is a background request, and browsers mark those: "Accept: any", "Sec-Fetch-Mode: cors". A search you type is
 * marked as opening a page, so an engine could sort the decoys out at a glance. This gives this extension's own requests to the
 * search engines (never a tab's) the marks of a page being opened. */
let dressed = null;
function dressQuietSearches() {
  return dressed ||= (async () => {
    const set = (header, value) => ({ header, operation: "set", value });
    const accept = globalThis.LP_IS_FIREFOX ? "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
      : "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7";
    const ua = globalThis.navigator && navigator.userAgentData;      // Chromium names itself on pages, but not in background requests
    const hints = ua ? [set("Sec-CH-UA", ua.brands.map((b) => `"${b.brand}";v="${b.version}"`).join(", ")),
      set("Sec-CH-UA-Mobile", ua.mobile ? "?1" : "?0"), set("Sec-CH-UA-Platform", `"${ua.platform}"`)] : [];
    await B.declarativeNetRequest.updateSessionRules({ removeRuleIds: [1], addRules: [{
      id: 1, priority: 1,
      action: { type: "modifyHeaders", requestHeaders: [set("Accept", accept), set("Upgrade-Insecure-Requests", "1"),
        set("Sec-Fetch-Site", "none"), set("Sec-Fetch-Mode", "navigate"), set("Sec-Fetch-User", "?1"), set("Sec-Fetch-Dest", "document"),
        ...hints] },
      condition: { tabIds: [-1], resourceTypes: ["xmlhttprequest"], requestDomains: B.runtime.getManifest().host_permissions
        .map((h) => new URL(h.replace("/*", "/")).hostname).filter((h) => h !== "127.0.0.1" && h !== "localhost") },
    }] });
  })().catch(() => { dressed = null; });
}

async function quietSearch(url, cfg) {
  await dressQuietSearches();
  // The results page is fetched and read to the end, but never shown and never run: no script and no ad on it can do
  // anything. "Count them as mine" sends your cookies with it (the engine files it under you); otherwise none go.
  const res = await fetch(url, { credentials: cfg.cookies === "mine" ? "include" : "omit", redirect: "follow",
    referrerPolicy: "no-referrer" });
  await res.text();
  return res.status === 202 && url.includes("duckduckgo") ? 429 : res.status;   // DuckDuckGo's robot check
}

async function tabSearch(url, cfg) {
  // A real results page in a background tab, closed after a short look and taken out of history. In Firefox with
  // "Keep them apart" it opens in a separate container; Chromium has no containers, so there it is always yours.
  const opts = { url, active: false };
  if (cfg.cookies !== "mine" && globalThis.LP_IS_FIREFOX) opts.cookieStoreId = await containerId();
  const tab = await B.tabs.create(opts);
  let finalUrl = url;
  try {
    await waitForLoad(tab.id, 30000);
    finalUrl = (await B.tabs.get(tab.id)).url || url;
    await sleep(4000 + rng() * 11000);
  } finally {
    try { await B.tabs.remove(tab.id); } catch (e) { /* already closed */ }
    for (const u of new Set([url, finalUrl])) { try { await B.history.deleteUrl({ url: u }); } catch (e) { /* none */ } }
  }
  return 200;
}

async function oneSearch(cfg) {
  const { lpState } = await SESSION.get({ lpState: null });
  const st = lpState || E.newState();
  const quiet = cfg.mode !== "tab" || (cfg.cookies !== "mine" && !globalThis.LP_IS_FIREFOX);
  const s = E.nextSearch(D, rng, cfg, st, Date.now(), quiet);
  let status = null, error = "";
  try {
    status = quiet ? await quietSearch(s.url, cfg) : await tabSearch(s.url, cfg);
    if (status === 429 || status === 403) E.coolDown(st, s.engine, Date.now(), (30 + rng() * 60) * 60e3);
  } catch (e) {
    error = String((e && e.message) || e).slice(0, 160);
  }
  await SESSION.set({ lpState: st });
  await log({ query: s.query, engine: s.engine, origin: s.origin, status, error, mode: quiet ? "quiet" : "tab" });
}

// ── when ────────────────────────────────────────────────────────────────────────────────────────────────────────
async function schedule(seconds) {
  await B.alarms.create("lp-search", { when: Date.now() + Math.max(30, seconds) * 1000 });
  await SESSION.set({ lpNext: Date.now() + Math.max(30, seconds) * 1000 });
}

let running = false;
async function sitting() {
  if (running) return;
  running = true;
  try {
    if ((await settings()).pair) await hello();
    const cfg = await effective();
    if (!cfg.enabled) return schedule(15 * 60);
    if (Date.now() < (cfg.pausedUntil || 0)) return schedule((cfg.pausedUntil - Date.now()) / 1000 + 5);
    if (!E.inActiveHours(cfg, hourNow())) return schedule(15 * 60);
    let { lpSession } = await SESSION.get({ lpSession: null });
    if (!lpSession || lpSession.persona !== cfg.persona || Date.now() - lpSession.at > 2 * 3600e3) {
      lpSession = Object.assign({ at: Date.now(), persona: cfg.persona }, E.drawSession(D, rng, cfg.persona));
      await SESSION.set({ lpSession, lpState: E.newState() });   // a new session is a new made-up person
    }
    const plan = E.planSitting(D, rng, cfg, lpSession);
    for (let i = 0; i < plan.count; i++) {
      await oneSearch(cfg);
      if (i < plan.inner.length) await sleep(plan.inner[i] * 1000);          // 4-25 s: the next search in the sitting
    }
    await schedule(E.gapToNextSitting(D, rng, cfg, lpSession, hourNow(), plan.count));
  } catch (e) {
    await log({ query: "", engine: "", origin: "error", status: null, error: String(e).slice(0, 160) });
    await schedule(10 * 60);
  } finally {
    running = false;
  }
}

// ── page visits handed over by the app (Firefox, if you allow it) ───────────────────────────────────────────────────
let visiting = false;
async function desktopVisits() {
  const s = await settings();
  if (visiting || !s.pair || !s.desktopVisits || !globalThis.LP_IS_FIREFOX) return;
  if (!(await B.permissions.contains({ origins: ["<all_urls>"] }))) return;
  visiting = true;
  try {
    const until = Date.now() + 25000;                      // poll every 5 s for this wake-up
    while (Date.now() < until) {
      const next = await api("/api/extension/next");
      if (next && next.visit) await doVisit(next.visit);
      else await sleep(5000);
    }
  } finally {
    visiting = false;
  }
}

async function doVisit(visit) {
  const started = Date.now();
  const report = { id: visit.id, ok: false, loaded_ms: 0, final_url: "", error: "", status: null, bytes: 0 };
  let tab = null;
  try {
    tab = await B.tabs.create({ url: visit.url, cookieStoreId: await containerId(), active: false });
    if (!(await waitForLoad(tab.id, 60000))) throw new Error("page did not finish loading");
    report.final_url = (await B.tabs.get(tab.id)).url || visit.url;
    report.loaded_ms = Date.now() - started;
    let human = null;
    try {
      await B.scripting.executeScript({ target: { tabId: tab.id }, files: ["lib/compat.js", "content.js"] });
      human = await B.tabs.sendMessage(tab.id, { type: "humanize", dwell_s: visit.dwell_s || 30 });
    } catch (e) {
      await sleep(Math.min(Math.max((visit.dwell_s || 30) * 1000, 1000), 600000));
    }
    if (human) { report.status = human.status || null; report.bytes = human.bytes || 0; }
    report.ok = true;
  } catch (e) {
    report.error = String((e && e.message) || e).slice(0, 300);
  } finally {
    if (tab) {
      try {
        await B.history.deleteUrl({ url: visit.url });
        if (report.final_url && report.final_url !== visit.url) await B.history.deleteUrl({ url: report.final_url });
        await B.tabs.remove(tab.id);
      } catch (e) { /* the tab is already gone */ }
    }
  }
  await api("/api/extension/report", { method: "POST", body: report });
}

// ── wiring ──────────────────────────────────────────────────────────────────────────────────────────────────────
async function setup() {
  await B.alarms.create("lp-hello", { periodInMinutes: 1 });
  await B.alarms.create("lp-desktop", { periodInMinutes: 0.5 });
  const a = await B.alarms.get("lp-search");
  if (!a) await schedule(20 + rng() * 70);
}

B.runtime.onInstalled.addListener((d) => {
  setup();
  if (d.reason === "install") B.runtime.openOptionsPage();
});
B.runtime.onStartup.addListener(setup);
B.alarms.onAlarm.addListener((a) => {
  if (a.name === "lp-search") return sitting();
  if (a.name === "lp-hello") return hello();
  if (a.name === "lp-desktop") return desktopVisits();
  return undefined;
});
B.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && (changes.pair || changes.token || changes.dashboardUrl || changes.enabled || changes.pausedUntil)) hello();
});
B.runtime.onMessage.addListener((msg) => {
  if (msg && msg.type === "search-now") return sitting().then(() => true);
  if (msg && msg.type === "hello-now") return hello();
  return undefined;
});
setup();

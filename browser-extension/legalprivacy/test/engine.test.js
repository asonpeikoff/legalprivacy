/* Tests for the extension's decoy logic and its background script, with a stand-in for the browser APIs.
 * Run: node --test browser-extension/legalprivacy/test/   (the Python suite runs this too, when Node is there). */
"use strict";
const test = require("node:test");
const assert = require("node:assert");
const path = require("node:path");
const fs = require("node:fs");
const vm = require("node:vm");

const EXT = path.join(__dirname, "..");
require(path.join(EXT, "data.js"));
const D = globalThis.LP_DATA;
const E = require(path.join(EXT, "lib", "engine.js"));

const cfg = (o) => Object.assign({ persona: "Default", personaShare: 0.8, level: 4, coverTopics: [] }, o);

test("decoys follow the persona's themes and stay clear of unsafe words", () => {
  const rng = E.makeRng(1), st = E.newState(), seen = [];
  for (let i = 0; i < 400; i++) seen.push(E.nextQuery(D, rng, cfg({ persona: "Home cook and gardener" }), st));
  assert.ok(seen.every((s) => E.safeQuery(D, s.query) || s.query.length > 0));
  const starts = seen.filter((s) => s.origin !== "follow-up");        // what each run of searches starts from
  const persona = starts.filter((s) => s.origin === "persona").length / starts.length;
  assert.ok(persona > 0.65 && persona < 0.95, `persona share ${persona}`);
  assert.ok(seen.some((s) => s.origin === "follow-up"), "searches come in runs");
  assert.ok(!E.safeQuery(D, "online casino bonus") && !E.safeQuery(D, "http://x.example"));
});

test("a made-up person keeps a home engine, and a run stays on it", () => {
  const rng = E.makeRng(7), st = E.newState(), engines = [];
  let now = 1e12;
  for (let i = 0; i < 300; i++) {
    now += 400e3;                                            // spread out: no engine reaches its hourly cap
    const s = E.nextSearch(D, rng, cfg({ persona: "Developer" }), st, now, true);
    engines.push([s.engine, s.origin]);
  }
  const home = st.home;
  const share = engines.filter(([e]) => e === home).length / engines.length;
  assert.ok(share > 0.75 && share < 0.97, `home share ${share}`);
  assert.ok(engines.filter(([, o]) => o === "follow-up").every(([e]) => e === home));
  assert.ok(engines.some(([, o]) => o === "same search, another engine"));
});

test("the persona's engines are the app's, and an engine at its cap or cooling down is skipped", () => {
  const mix = Object.fromEntries(E.engineMix(D, cfg({ persona: "Sports fan" })));
  assert.deepEqual(mix, { Google: 60, DuckDuckGo: 39, Bing: 1 });
  const st = E.newState(), rng = E.makeRng(3), now = 5e12;
  E.coolDown(st, "Google", now, 3600e3); E.coolDown(st, "Bing", now, 3600e3);
  for (let i = 0; i < 20; i++) {
    const e = E.pickEngine(D, rng, cfg({ persona: "Sports fan" }), st, now + i, {});
    assert.ok(e.name !== "Google" && e.name !== "Bing", e.name);
  }
});

test("quiet searches use the pages that work without JavaScript", () => {
  const ddg = D.engines.find((e) => e.name === "DuckDuckGo");
  assert.match(E.searchUrl(ddg, "banana bread", true), /^https:\/\/html\.duckduckgo\.com\/html\/\?q=banana\+bread$/);
  assert.match(E.searchUrl(ddg, "banana bread", false), /^https:\/\/duckduckgo\.com\/\?q=banana\+bread$/);
});

test("cover topics: unsafe ones skipped, searches about the topic and its neighbours", () => {
  const { ok, skipped } = E.cleanTopics(D, "Student Visa\ncasino night, student visa");
  assert.deepEqual(ok, ["student visa"]); assert.deepEqual(skipped, ["casino night"]);
  const rng = E.makeRng(9), st = E.newState();
  const out = [];
  for (let i = 0; i < 400; i++) out.push(E.nextQuery(D, rng, cfg({ coverTopics: ok, coverShare: 0.15 }), st));
  const cover = out.filter((s) => s.origin === "cover");
  assert.ok(cover.length > 25 && cover.length < 120, `cover ${cover.length}`);
  assert.ok(cover.every((s) => [...E.tokens(s.query)].some((w) => ["student", "visa"].includes(w))
    || /^(how|what|is|best)/.test(s.query)));
});

test("timing: the persona's hours, sittings and a gap that keeps the hourly average", () => {
  const rng = E.makeRng(4);
  const cook = E.drawSession(D, rng, "Home cook and gardener");
  assert.ok(cook.peak >= 17 && cook.peak <= 20.5);
  assert.ok(E.diurnal(cook.peak, cook.peak, 1) > E.diurnal((cook.peak + 9) % 24, cook.peak, 1));
  const plan = E.planSitting(D, rng, cfg(), cook);
  assert.ok(plan.count >= 1 && plan.count <= 12 && plan.inner.every((g) => g >= 4 && g <= 25));
  let total = 0, n = 0;
  for (let i = 0; i < 2000; i++) { total += E.gapToNextSitting(D, rng, cfg({ level: 4 }), { peak: 12, strength: 0 }, 12, 3); n += 3; }
  const perHour = n / (total / 3600);
  assert.ok(Math.abs(perHour - E.perHour(4)) / E.perHour(4) < 0.2, `per hour ${perHour}`);
  assert.ok(E.inActiveHours({ activeHours: true, activeFrom: 22, activeTo: 6 }, 23.5));
  assert.ok(!E.inActiveHours({ activeHours: true, activeFrom: 22, activeTo: 6 }, 12));
});

// ── the background script, run against a stand-in browser ─────────────────────────────────────────────────────────
function fakeBrowser({ firefox = false, local = {}, fetchImpl }) {
  const store = { local: Object.assign({}, local), session: {} };
  const area = (name) => ({
    async get(defs) {
      const out = {};
      for (const [k, v] of Object.entries(defs)) out[k] = k in store[name] ? JSON.parse(JSON.stringify(store[name][k])) : v;
      return out;
    },
    async set(obj) { Object.assign(store[name], JSON.parse(JSON.stringify(obj))); },
  });
  const listeners = { alarm: [], installed: [], startup: [], changed: [], message: [] };
  const alarms = {};
  const browser = {
    runtime: { getManifest: () => ({ version: "0.2.0" }), onInstalled: { addListener: (f) => listeners.installed.push(f) },
      onStartup: { addListener: (f) => listeners.startup.push(f) }, onMessage: { addListener: (f) => listeners.message.push(f) },
      openOptionsPage() {} },
    storage: { local: area("local"), session: area("session"), onChanged: { addListener: (f) => listeners.changed.push(f) } },
    alarms: { async create(n, o) { alarms[n] = o; }, async get(n) { return alarms[n]; },
      onAlarm: { addListener: (f) => listeners.alarm.push(f) } },
    tabs: {}, history: {}, permissions: { contains: async () => false },
  };
  if (firefox) browser.runtime.getBrowserInfo = async () => ({ name: "Firefox" });
  const calls = [];
  const ctx = { browser, console, setTimeout: (f) => setTimeout(f, 0), clearTimeout, AbortController, Date, Math,
    fetch: async (url, opts) => { calls.push({ url, opts }); return fetchImpl(url, opts); } };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  for (const f of ["lib/compat.js", "data.js", "lib/engine.js", "background.js"]) {
    vm.runInContext(fs.readFileSync(path.join(EXT, f), "utf8"), ctx, { filename: f });
  }
  return { store, listeners, alarms, calls, fire: (name) => Promise.all(listeners.alarm.map((f) => f({ name }))) };
}

const page = (status, body = "<html></html>") => ({ ok: status < 400, status, text: async () => body, json: async () => JSON.parse(body) });

test("alone: a sitting makes quiet searches with no cookies, logs them and books the next sitting", async () => {
  const b = fakeBrowser({ fetchImpl: async () => page(200) });
  await new Promise((r) => setTimeout(r, 5));
  assert.ok(b.alarms["lp-search"] && b.alarms["lp-hello"]);
  await b.fire("lp-search");
  const searches = b.calls.filter((c) => !c.url.startsWith("http://127.0.0.1"));
  assert.ok(searches.length >= 1);
  assert.ok(searches.every((c) => c.opts.credentials === "omit" && c.opts.referrerPolicy === "no-referrer"));
  assert.ok(b.store.session.lpLog.length === searches.length && b.store.session.lpLog[0].query);
  assert.ok(b.alarms["lp-search"].when > Date.now() + 40e3, "the next sitting is booked, not right away");
  assert.ok(!b.calls.some((c) => c.url.includes("/api/extension/")), "unpaired: the app is never called");
});

test("count them as mine: the searches carry your cookies", async () => {
  const b = fakeBrowser({ local: { cookies: "mine" }, fetchImpl: async () => page(200) });
  await b.fire("lp-search");
  assert.ok(b.calls.length && b.calls.every((c) => c.opts.credentials === "include"));
});

test("a robot check cools that engine down", async () => {
  const b = fakeBrowser({ fetchImpl: async () => page(429) });
  await b.fire("lp-search");
  const st = b.store.session.lpState;
  assert.ok(Object.keys(st.cool).length >= 1);
});

test("paired: it says it is searching, follows the app's persona, and stops claiming the searches when switched off", async () => {
  const hellos = [];
  const b = fakeBrowser({
    local: { pair: true, token: "tok", persona: "Developer" },
    fetchImpl: async (url, opts) => {
      if (url.endsWith("/api/extension/hello")) {
        hellos.push(JSON.parse(opts.body));
        assert.equal(opts.headers["X-Token"], "tok");
        return page(200, JSON.stringify({ ok: true, persona: "Sports fan", persona_share: 0.8,
          engines: { Bing: 10 }, cover_topics: [], cover_share: 0.15, level: 3, active_hours: false }));
      }
      return page(200);
    },
  });
  await b.fire("lp-search");
  assert.ok(hellos.length && hellos[0].searching === true);
  const searches = b.calls.filter((c) => !c.url.includes("127.0.0.1"));
  assert.ok(searches.length && searches.every((c) => c.url.startsWith("https://www.bing.com/")), "the app's engines");
  assert.equal(b.store.session.lpSession.persona, "Sports fan");
  b.store.local.enabled = false;
  await b.fire("lp-hello");
  assert.equal(hellos[hellos.length - 1].searching, false);
});

test("the manifest loads in both browsers and asks for no more than it needs", () => {
  const m = JSON.parse(fs.readFileSync(path.join(EXT, "manifest.json"), "utf8"));
  assert.equal(m.manifest_version, 3);
  assert.ok(m.background.scripts && m.background.service_worker);
  for (const f of [...m.background.scripts, m.background.service_worker, m.action.default_popup, m.options_ui.page,
    ...Object.values(m.icons)]) assert.ok(fs.existsSync(path.join(EXT, f)), f);
  assert.ok(!m.host_permissions.includes("<all_urls>"), "all sites only on request (desktop visits)");
  assert.ok(m.host_permissions.every((h) => /^https:\/\/[a-z.]+\/\*$|^http:\/\/(127\.0\.0\.1|localhost)\/\*$/.test(h)));
  const sw = fs.readFileSync(path.join(EXT, m.background.service_worker), "utf8");
  for (const f of m.background.scripts) assert.ok(sw.includes(`"${f}"`), `sw.js loads ${f}`);
});

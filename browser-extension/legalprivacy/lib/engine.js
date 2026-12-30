/* legalPrivacy extension: the decoy-search logic, with no browser APIs in it (so it is tested in Node).
 *
 * It follows the same made-up person as the desktop app (data.js is built from the app's own personas):
 *   - what: mostly searches on the persona's themes (real people's searches where the app has them), some general ones,
 *     and the cover topics; in runs of related searches, the way a person searches;
 *   - where: the persona's search engines, with one home engine the person mostly sticks to;
 *   - when: in sittings at the persona's busy hours, at the level chosen.
 * Nothing here reads your own searches or browsing: the decoys come from the persona, never from you.
 */
(function (root) {
  "use strict";

  function makeRng(seed) {                       // small seeded generator, so the logic can be tested exactly
    let s = (seed >>> 0) || 0x9e3779b9;
    return function () {
      s ^= s << 13; s >>>= 0; s ^= s >>> 17; s ^= s << 5; s >>>= 0;
      return s / 4294967296;
    };
  }

  const pick = (rng, arr) => arr[Math.floor(rng() * arr.length)];
  function weighted(rng, entries) {              // [[value, weight], ...]
    const total = entries.reduce((a, [, w]) => a + Math.max(0, w), 0);
    if (total <= 0) return entries.length ? entries[0][0] : null;
    let r = rng() * total;
    for (const [v, w] of entries) { r -= Math.max(0, w); if (r <= 0) return v; }
    return entries[entries.length - 1][0];
  }

  // ── safety: the same words the app never searches ──────────────────────────────────────────────────────────────
  let badRe = null;
  function safeQuery(D, q) {
    q = String(q || "").trim();
    if (q.length < 3 || q.length > 90 || /http|www\./i.test(q)) return false;
    if (!/^[A-Za-z0-9 '\-.,?&:/+()$%#!]+$/.test(q)) return false;
    if (!badRe) badRe = new RegExp("\\b(?:" + D.badWords.join("|") + ")\\b", "i");
    return !badRe.test(q);
  }

  const STOP = new Set(("a an the of to in on for and or but with as at by from is are was were be it its this that these " +
    "those how what which who why when where do does did can could should would my your best vs").split(" "));
  const tokens = (q) => new Set((String(q).toLowerCase().match(/[a-z0-9]+/g) || []).filter((w) => !STOP.has(w) && w.length > 1));
  const QUESTION = new Set("how what why when where who which is are can does do should will".split(" "));
  const shares = (a, b) => { for (const w of a) if (b.has(w)) return true; return false; };

  // ── cover topics ────────────────────────────────────────────────────────────────────────────────────────────────
  function cleanTopics(D, raw) {
    const list = Array.isArray(raw) ? raw : String(raw || "").split(/[\n,]+/);
    const ok = [], skipped = [];
    for (let t of list) {
      t = String(t).split(/\s+/).filter(Boolean).join(" ").toLowerCase().slice(0, 60);
      if (!t || ok.includes(t)) continue;
      (safeQuery(D, t) ? ok : skipped).push(t);
    }
    return { ok: ok.slice(0, 10), skipped };
  }

  function coverNeighbours(D, topic) {
    const tw = tokens(topic), out = [];
    const pools = [D.dataset].concat(Object.values(D.themes).map((t) => t.real));
    for (const pool of pools) for (const q of pool) {
      if (out.length >= 400) return out;
      if (q.split(" ").length <= 9 && shares(tw, tokens(q))) out.push(q);
    }
    return out;
  }

  // ── what to search ──────────────────────────────────────────────────────────────────────────────────────────────
  function themeQuery(D, rng, theme) {
    const t = D.themes[theme];
    if (!t) return null;
    if (t.real.length && rng() < 0.8) return pick(rng, t.real);
    return pick(rng, t.queries).replace("{t}", pick(rng, t.topics));
  }

  function followUps(D, rng, query, neighbours) {
    const base = String(query).trim().toLowerCase().replace(/\s+/g, " ");
    if (!base || base.split(" ").length > 6) return [];
    const n = weighted(rng, [[1, 4], [2, 4], [3, 2], [4, 1]]);
    const mine = tokens(base);
    const related = (neighbours || []).filter((x) => x.toLowerCase() !== base && shares(mine, tokens(x)) && x.split(" ").length <= 4);
    let kinds = ["suffix", "prefix", "year", related.length ? "compare" : "suffix", "suffix"];
    if (QUESTION.has(base.split(" ")[0])) kinds = ["ask", "ask", "ask", "ask"];   // a question is asked again elsewhere, not reworded
    for (let i = kinds.length - 1; i > 0; i--) { const j = Math.floor(rng() * (i + 1)); [kinds[i], kinds[j]] = [kinds[j], kinds[i]]; }
    const out = [];
    for (const kind of kinds) {
      if (out.length >= Math.min(n, 4)) break;
      let q;
      if (kind === "ask") q = `${base} ${pick(rng, D.askSuffixes)}`;
      else if (kind === "suffix") q = `${base} ${pick(rng, D.suffixes)}`;
      else if (kind === "prefix") { const pre = pick(rng, D.prefixes); q = pre.includes("{t}") ? pre.replace("{t}", base) : `${pre} ${base}`; }
      else if (kind === "year") q = `${base} ${new Date().getFullYear()}`;
      else q = `${base} vs ${pick(rng, related).toLowerCase()}`;
      q = q.replace(/\s+/g, " ").trim();
      if (!out.includes(q) && q !== base) out.push(q);
    }
    return out;
  }

  function typo(rng, q) {
    const words = q.split(" ");
    const idx = words.map((w, i) => (w.length >= 5 && /^[a-z]+$/i.test(w) ? i : -1)).filter((i) => i >= 0);
    if (!idx.length) return q;
    const i = pick(rng, idx), w = words[i], j = 1 + Math.floor(rng() * (w.length - 3));
    words[i] = w.slice(0, j) + w[j + 1] + w[j] + w.slice(j + 2);
    return words.join(" ");
  }

  /* One person's searching: keeps the run of related searches it is in, the recent ones (no repeats), its home engine,
   * the engine hits this hour and any engine cooling down after a robot check. `state` is plain JSON (stored between
   * wake-ups). */
  function newState() { return { recent: [], run: [], home: null, hits: {}, cool: {}, recheck: null }; }

  function nextQuery(D, rng, cfg, st) {
    // cfg: { persona, personaShare, coverTopics, coverShare, typos }
    while (st.run.length) {                                    // the run this person is in the middle of
      const q = st.run.shift();
      if (rng() < 0.88 && safeQuery(D, q) && !st.recent.includes(q)) return finish(D, rng, st, q, "follow-up", true);
    }
    const topics = cleanTopics(D, cfg.coverTopics || []).ok;
    if (topics.length && rng() < (cfg.coverShare ?? 0.15)) {
      for (let k = 0; k < 4; k++) {
        const t = pick(rng, topics), near = coverNeighbours(D, t), r = rng();
        const q = near.length && r < 0.45 ? pick(rng, near) : r < 0.85 ? pick(rng, D.coverPatterns).replace("{t}", t)
          : (followUps(D, rng, t)[0] || t);
        if (safeQuery(D, q) && !st.recent.slice(-80).includes(q)) return finish(D, rng, st, q, "cover", false);
      }
    }
    const mix = D.personas[cfg.persona] || null;
    if (mix && rng() < (cfg.personaShare ?? 0.8)) {
      for (let k = 0; k < 4; k++) {
        const q = themeQuery(D, rng, weighted(rng, Object.entries(mix)));
        // repeats only checked against the last 80: a theme with a few dozen made-up topics must not run dry, and
        // people do search the same thing again on another day
        if (q && safeQuery(D, q) && !st.recent.slice(-80).includes(q.toLowerCase())) return finish(D, rng, st, q, "persona", false);
      }
    }
    for (let k = 0; k < 8; k++) {                              // the rest: real people's searches, a few built-in ones
      const q = rng() < 0.85 ? pick(rng, D.dataset) : pick(rng, D.patterns).replace("{t}", pick(rng, D.builtinTopics));
      if (safeQuery(D, q) && !st.recent.includes(q.toLowerCase())) return finish(D, rng, st, q, "general", false);
    }
    return finish(D, rng, st, pick(rng, D.dataset), "general", false);
  }

  function finish(D, rng, st, q, origin, follow) {
    q = q.replace(/\s+/g, " ").trim();
    if (q.endsWith("?") && rng() < 0.7) q = q.slice(0, -1).trim();
    if (rng() < 0.85) q = q.toLowerCase();
    if (origin !== "general" && rng() < 0.03) q = typo(rng, q);
    st.recent.push(q.toLowerCase());
    if (st.recent.length > 300) st.recent.splice(0, st.recent.length - 300);
    if (!follow && rng() < 0.55) st.run = followUps(D, rng, q, st.recent.slice(-60));
    return { query: q, origin, follow };
  }

  // ── where to search ─────────────────────────────────────────────────────────────────────────────────────────────
  function engineMix(D, cfg) {
    const custom = cfg.engines && Object.keys(cfg.engines).length ? cfg.engines : null;
    const mix = custom || D.personaEngines[cfg.persona] || Object.fromEntries(D.engines.map((e) => [e.name, e.weight]));
    return D.engines.map((e) => [e.name, Number(mix[e.name] || 0)]).filter(([, w]) => w > 0);
  }

  function pickEngine(D, rng, cfg, st, now, opts) {
    // opts: { follow: bool, avoid: name }
    opts = opts || {};
    const hour = 3600e3;
    for (const k of Object.keys(st.hits)) st.hits[k] = st.hits[k].filter((t) => now - t < hour);
    const mix = engineMix(D, cfg), total = mix.reduce((s, [, w]) => s + w, 0);
    const cap = (w) => (w / total >= D.traceShare ? D.maxPerEnginePerHour : Math.max(1, Math.ceil((w / total) * 2 * D.maxPerEnginePerHour)));
    const positive = mix.filter(([n]) => n !== opts.avoid);
    const ok = positive.filter(([n, w]) => (st.hits[n] || []).length < cap(w) && now >= (st.cool[n] || 0));
    const pool = ok.length ? ok : positive.length ? positive : [["DuckDuckGo", 1]];
    let name = null;
    if (!opts.avoid) {
      if (!st.home || !positive.some(([n]) => n === st.home)) st.home = weighted(rng, positive.length ? positive : pool);
      const stick = opts.follow ? 1 : D.homeEngineShare;
      if (ok.some(([n]) => n === st.home) && rng() < stick) name = st.home;
    }
    if (!name) name = weighted(rng, pool);
    (st.hits[name] = st.hits[name] || []).push(now);
    return D.engines.find((e) => e.name === name) || D.engines[0];
  }

  function searchUrl(engine, query, quiet) {
    return (quiet ? engine.quiet : engine.url) + encodeURIComponent(query).replace(/%20/g, "+");
  }

  /* The next search: query, engine and address. Every so often the same words go to another engine next time. */
  function nextSearch(D, rng, cfg, st, now, quiet) {
    if (st.recheck) {
      const { query, engine } = st.recheck;
      st.recheck = null;
      const e = pickEngine(D, rng, cfg, st, now, { avoid: engine });
      return { query, origin: "same search, another engine", engine: e.name, url: searchUrl(e, query, quiet) };
    }
    const q = nextQuery(D, rng, cfg, st);
    if (cfg.typos && rng() < 0.08) q.query = typo(rng, q.query);
    const e = pickEngine(D, rng, cfg, st, now, { follow: q.follow });
    if (!q.follow && engineMix(D, cfg).length > 1 && rng() < D.recheckChance) st.recheck = { query: q.query, engine: e.name };
    return { query: q.query, origin: q.origin, engine: e.name, url: searchUrl(e, q.query, quiet) };
  }

  function coolDown(st, engine, now, ms) { st.cool[engine] = now + ms; }

  // ── when ────────────────────────────────────────────────────────────────────────────────────────────────────────
  // Level 1-10 -> searches an hour on average, the same scale as the app's search share at that level, kept modest:
  // a person searches a few times to a few dozen times an hour, never hundreds.
  const perHour = (level) => [0, 2, 3, 4, 6, 8, 10, 13, 16, 20, 25][Math.max(1, Math.min(10, Math.round(level || 4)))];

  function diurnal(hour, peak, strength) {         // the app's pacing.diurnal_factor, ported
    const h = ((hour % 24) + 24) % 24;
    const phase = 2 * Math.PI * (((h - 4.5) % 24 + 24) % 24) / 24;
    const wave = 0.5 - 0.5 * Math.cos(phase);
    const dEve = Math.min(((h - peak) % 24 + 24) % 24, ((peak - h) % 24 + 24) % 24);
    const eve = Math.exp(-0.5 * (dEve / 2.5) ** 2);
    const norm = Math.max(0, Math.min(1, (0.5 * wave + 0.5 * eve - 0.005) / 0.84));
    const full = 0.35 + 1.25 * norm;
    return 1 + (full - 1) * Math.max(0, Math.min(1, strength));
  }

  function drawSession(D, rng, persona) {          // this sitting's shape, from the persona's own ranges
    const r = D.rhythm[persona] || { peak: [18, 23], strength: [0.5, 1], sitting: [2, 6] };
    const u = ([a, b]) => a + rng() * (b - a);
    return { peak: u(r.peak) % 24, strength: u(r.strength), sitting: u(r.sitting) };
  }

  function inActiveHours(cfg, hour) {
    if (!cfg.activeHours) return true;
    const a = cfg.activeFrom ?? 8, b = cfg.activeTo ?? 23, h = Math.floor(hour);
    return a < b ? h >= a && h < b : a > b ? h >= a || h < b : true;
  }

  /* How many searches this sitting has, and the gaps: short ones inside it (a person typing the next search), then a
   * long one to the next sitting, sized so the hour's average comes out at the level. */
  function planSitting(D, rng, cfg, session) {
    const n = Math.max(1, Math.round(Math.exp(Math.log(session.sitting) + 0.6 * gauss(rng))));
    const inner = [];
    for (let i = 1; i < n; i++) inner.push(4 + rng() * 21);                     // 4-25 s between searches in a sitting
    return { count: Math.min(n, 12), inner };
  }

  function gapToNextSitting(D, rng, cfg, session, hour, count) {
    const rate = perHour(cfg.level) * diurnal(hour, session.peak, session.strength);
    const mean = (3600 / Math.max(0.5, rate)) * count;                          // seconds, so the hour averages out
    const g = mean * Math.exp(0.5 * gauss(rng) - 0.125);
    return Math.max(45, Math.min(4 * 3600, g));
  }

  function gauss(rng) { let u = 0, v = 0; while (!u) u = rng(); while (!v) v = rng(); return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v); }

  const api = { makeRng, safeQuery, cleanTopics, coverNeighbours, followUps, typo, newState, nextQuery, nextSearch,
    pickEngine, engineMix, searchUrl, coolDown, perHour, diurnal, drawSession, planSitting, gapToNextSitting,
    inActiveHours, tokens };
  root.LPEngine = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);

/* legalPrivacy browser plugin — background script (Firefox, Manifest V3).
 *
 * The desktop app is the boss: this script polls the dashboard for the next
 * visit, opens it in a dedicated container tab, lets the content script act
 * human for a while, wipes the visit from history, closes the tab, and
 * reports back. It never touches tabs it did not open, and never reads the
 * user's cookies, logins or other tabs.
 *
 * Standalone mode (its own scheduler, no desktop) is Phase 2 — see the
 * options page, which says so.
 */

const POLL_MS = 5000;
const CONTAINER_NAME = "legalPrivacy";

let busy = false;

async function settings() {
  const s = await browser.storage.local.get({
    dashboardUrl: "http://127.0.0.1:8765",
    token: "",
    enabled: true,
  });
  s.dashboardUrl = String(s.dashboardUrl || "").replace(/\/+$/, "");
  return s;
}

async function api(path, { method = "GET", body = null } = {}) {
  const s = await settings();
  if (!s.token) return null;
  const res = await fetch(`${s.dashboardUrl}${path}`, {
    method,
    headers: { "X-Token": s.token, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : null,
  });
  if (!res.ok) return null;
  return res.json();
}

async function containerId() {
  const existing = await browser.contextualIdentities.query({ name: CONTAINER_NAME });
  if (existing.length) return existing[0].cookieStoreId;
  const created = await browser.contextualIdentities.create({
    name: CONTAINER_NAME,
    color: "green",
    icon: "fingerprint",
  });
  return created.cookieStoreId;
}

function waitForLoad(tabId, timeoutMs = 60000) {
  return new Promise((resolve) => {
    const timer = setTimeout(() => { cleanup(); resolve(false); }, timeoutMs);
    function onUpdated(id, info) {
      if (id === tabId && info.status === "complete") { cleanup(); resolve(true); }
    }
    function cleanup() {
      clearTimeout(timer);
      browser.tabs.onUpdated.removeListener(onUpdated);
    }
    browser.tabs.onUpdated.addListener(onUpdated);
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function doVisit(visit) {
  const started = Date.now();
  const report = { id: visit.id, ok: false, loaded_ms: 0, final_url: "", error: "", status: null, bytes: 0 };
  let tab = null;
  try {
    const storeId = await containerId();
    tab = await browser.tabs.create({ url: visit.url, cookieStoreId: storeId, active: false });
    const loaded = await waitForLoad(tab.id);
    if (!loaded) throw new Error("page did not finish loading");
    const current = await browser.tabs.get(tab.id);
    report.final_url = current.url || visit.url;
    report.loaded_ms = Date.now() - started;
    // The content script's reply comes back when its dwell is done, so waiting for it IS the dwell.
    // (Phase 1 waited twice: once for the reply, once more here.) A page that refuses the content
    // script still counts as a visit; the dwell then happens here instead.
    let humanized = null;
    try {
      humanized = await browser.tabs.sendMessage(tab.id, { type: "humanize", dwell_s: visit.dwell_s || 30 });
    } catch (e) {
      await sleep(Math.min(Math.max((visit.dwell_s || 30) * 1000, 1000), 600000));
    }
    if (humanized) {
      report.status = humanized.status || null;
      report.bytes = humanized.bytes || 0;
    }
    report.ok = true;
  } catch (e) {
    report.error = String((e && e.message) || e).slice(0, 300);
  } finally {
    try {
      if (tab) {
        // The noise must not end up in the user's history.
        await browser.history.deleteUrl({ url: visit.url });
        if (report.final_url && report.final_url !== visit.url) {
          await browser.history.deleteUrl({ url: report.final_url });
        }
        await browser.tabs.remove(tab.id);
      }
    } catch (e) { /* the tab is already gone; nothing to do */ }
  }
  await api("/api/extension/report", { method: "POST", body: report });
}

async function tick() {
  if (busy) return;
  const s = await settings();
  if (!s.enabled || !s.token) return;
  let next;
  try {
    next = await api("/api/extension/next");
  } catch (e) {
    return; // the desktop is not there right now; try again next poll
  }
  if (!next || !next.visit) return;
  busy = true;
  try {
    await doVisit(next.visit);
  } finally {
    busy = false;
  }
}

setInterval(tick, POLL_MS);
tick();

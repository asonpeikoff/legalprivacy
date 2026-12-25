/* legalPrivacy extension: the toolbar popup (status, pause, recent decoys). */
"use strict";
const B = globalThis.browser;
const $ = (id) => document.getElementById(id);
const SESSION = B.storage.session || B.storage.local;
const ago = (t) => { const s = Math.round((Date.now() - t) / 1000); return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`; };

async function render() {
  const s = await B.storage.local.get({ enabled: true, pausedUntil: 0, persona: "", pair: false });
  const { lpLog, lpPair, lpNext } = await SESSION.get({ lpLog: [], lpPair: null, lpNext: 0 });
  const paused = Date.now() < s.pausedUntil;
  const on = s.enabled && !paused;
  $("state").textContent = !s.enabled ? "Off" : paused ? `Paused for ${Math.ceil((s.pausedUntil - Date.now()) / 60e3)} min` : "On";
  $("state").className = "state " + (on ? "on" : "off");
  const persona = s.pair && lpPair && lpPair.ok ? `${lpPair.persona || "nobody in particular"} (from the app)` : s.persona || LP_DATA.defaultPersona;
  $("who").textContent = `Persona: ${persona}.` + (on && lpNext > Date.now() ? ` Next searches in about ${Math.max(1, Math.round((lpNext - Date.now()) / 60e3))} min.` : "");
  $("toggle").textContent = !s.enabled ? "Turn on" : paused ? "Resume" : "Pause 1 hour";
  $("log").replaceChildren(...lpLog.slice(0, 25).map((e) => {
    const li = document.createElement("li");
    const q = document.createElement("div"); q.textContent = e.query || e.error || "";
    const m = document.createElement("div"); m.className = "meta";
    m.textContent = [e.engine, e.origin, e.status ? `answer ${e.status}` : e.error ? "failed" : "", ago(e.t)].filter(Boolean).join(" · ");
    li.append(q, m); return li;
  }));
}

$("toggle").addEventListener("click", async () => {
  const s = await B.storage.local.get({ enabled: true, pausedUntil: 0 });
  if (!s.enabled) await B.storage.local.set({ enabled: true, pausedUntil: 0 });
  else if (Date.now() < s.pausedUntil) await B.storage.local.set({ pausedUntil: 0 });
  else await B.storage.local.set({ pausedUntil: Date.now() + 3600e3 });
  render();
});
$("now").addEventListener("click", () => { B.runtime.sendMessage({ type: "search-now" }); setTimeout(render, 1500); });
$("settings").addEventListener("click", () => B.runtime.openOptionsPage());
render();
setInterval(render, 3000);

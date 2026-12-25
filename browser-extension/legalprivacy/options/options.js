/* legalPrivacy extension: settings page. */
/* global LP_DATA, LPEngine */
"use strict";
const B = globalThis.browser;
const $ = (id) => document.getElementById(id);
const DEFAULTS = {
  enabled: true, persona: LP_DATA.defaultPersona, personaShare: 0.8, level: 4, mode: "quiet", cookies: "apart",
  coverTopics: [], coverShare: 0.15, typos: false, activeHours: false, activeFrom: 8, activeTo: 23, pausedUntil: 0,
  pair: false, dashboardUrl: "http://127.0.0.1:8765", token: "", desktopVisits: false,
};

function showMix() {
  const p = $("persona").value, mix = LP_DATA.personas[p], eng = LP_DATA.personaEngines[p] || {};
  const top = Object.entries(eng).sort((a, b) => b[1] - a[1]).slice(0, 3).map(([n]) => n).join(", ");
  $("personaMix").textContent = mix ? "Mostly " + Object.entries(mix).sort((a, b) => b[1] - a[1]).slice(0, 4)
    .map(([k, v]) => `${k} ${Math.round(v * 100)}%`).join(" · ") + (top ? `. Searches mostly on ${top}.` : ".") : "";
}

function labels() {
  $("personaShareP").textContent = $("personaShare").value + "%";
  $("levelP").textContent = `${$("level").value} · about ${LPEngine.perHour(+$("level").value)} an hour at busy times`;
}

async function load() {
  const s = await B.storage.local.get(DEFAULTS);
  for (const name of Object.keys(LP_DATA.personas)) {
    const o = document.createElement("option");
    o.value = name; o.textContent = name + (name === LP_DATA.defaultPersona ? " (an ordinary person)" : "");
    $("persona").append(o);
  }
  $("persona").value = s.persona in LP_DATA.personas ? s.persona : LP_DATA.defaultPersona;
  $("enabled").checked = !!s.enabled;
  $("personaShare").value = Math.round(s.personaShare * 100);
  $("level").value = s.level;
  document.querySelector(`input[name=mode][value=${s.mode === "tab" ? "tab" : "quiet"}]`).checked = true;
  document.querySelector(`input[name=cookies][value=${s.cookies === "mine" ? "mine" : "apart"}]`).checked = true;
  $("coverTopics").value = (s.coverTopics || []).join("\n");
  $("activeHours").checked = !!s.activeHours; $("activeFrom").value = s.activeFrom; $("activeTo").value = s.activeTo;
  $("pair").checked = !!s.pair; $("dashboardUrl").value = s.dashboardUrl; $("token").value = s.token;
  $("desktopVisits").checked = !!s.desktopVisits;
  if (!globalThis.LP_IS_FIREFOX) { $("visitsRow").hidden = true; $("chromeTabNote").hidden = false; }
  showMix(); labels(); pairState();
}

async function pairState() {
  const { lpPair } = await (B.storage.session || B.storage.local).get({ lpPair: null });
  $("pairState").textContent = !$("pair").checked ? "" : !lpPair ? "Not checked yet."
    : lpPair.ok ? `Paired. Following the app's persona: ${lpPair.persona || "nobody in particular"}.`
      : "The app didn't answer. Is it running, and is the token right?";
}

async function save() {
  const want = $("desktopVisits").checked && globalThis.LP_IS_FIREFOX;
  if (want && !(await B.permissions.request({ origins: ["<all_urls>"] }))) $("desktopVisits").checked = false;
  const cover = LPEngine.cleanTopics(LP_DATA, $("coverTopics").value);
  await B.storage.local.set({
    enabled: $("enabled").checked, persona: $("persona").value, personaShare: +$("personaShare").value / 100,
    level: +$("level").value, mode: document.querySelector("input[name=mode]:checked").value,
    cookies: document.querySelector("input[name=cookies]:checked").value, coverTopics: cover.ok,
    activeHours: $("activeHours").checked, activeFrom: +$("activeFrom").value || 0, activeTo: +$("activeTo").value || 0,
    pair: $("pair").checked, token: $("token").value.trim(),
    dashboardUrl: $("dashboardUrl").value.trim().replace(/\/+$/, "") || DEFAULTS.dashboardUrl,
    desktopVisits: $("desktopVisits").checked,
  });
  $("coverTopics").value = cover.ok.join("\n");
  $("saved").textContent = cover.skipped.length ? `Saved. Skipped (never searched): ${cover.skipped.join(", ")}.` : "Saved.";
  $("saved").hidden = false;
  setTimeout(() => { $("saved").hidden = true; }, 4000);
}

$("persona").addEventListener("change", showMix);
$("personaShare").addEventListener("input", labels);
$("level").addEventListener("input", labels);
$("save").addEventListener("click", save);
$("test").addEventListener("click", async () => {
  await save();
  $("pairState").textContent = "Checking…";
  try { await B.runtime.sendMessage({ type: "hello-now" }); } catch (e) { /* Chromium: no reply comes back */ }
  await new Promise((r) => setTimeout(r, 1500));
  pairState();
});
load();

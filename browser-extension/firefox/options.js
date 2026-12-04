/* legalPrivacy browser plugin — options page. */

async function load() {
  const s = await browser.storage.local.get({
    dashboardUrl: "http://127.0.0.1:8765",
    token: "",
    enabled: true,
  });
  document.getElementById("dashboardUrl").value = s.dashboardUrl;
  document.getElementById("token").value = s.token;
  document.getElementById("enabled").checked = !!s.enabled;
}

document.getElementById("save").addEventListener("click", async () => {
  await browser.storage.local.set({
    dashboardUrl: document.getElementById("dashboardUrl").value.trim().replace(/\/+$/, "") || "http://127.0.0.1:8765",
    token: document.getElementById("token").value.trim(),
    enabled: document.getElementById("enabled").checked,
  });
  document.getElementById("saved").style.display = "inline";
  setTimeout(() => { document.getElementById("saved").style.display = "none"; }, 2000);
});

load();

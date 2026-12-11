/* legalPrivacy extension — content script for the page visits the desktop app hands over (Firefox).
 *
 * Injected only into tabs the extension opened for those visits, and only when the background script asks:
 * scroll like a reader, move the mouse, select a little text. It reads nothing
 * from the page and sends nothing back except "done".
 */

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

function rand(min, max) {
  return min + Math.random() * (max - min);
}

async function humanize(dwell_s) {
  const end = Date.now() + Math.min(Math.max(dwell_s * 1000, 1000), 600000);
  const height = Math.max(document.body ? document.body.scrollHeight : 0, window.innerHeight);
  while (Date.now() < end) {
    // Scroll a little, the way a reader does: down in steps, sometimes back up.
    const y = window.scrollY + (Math.random() < 0.2 ? -rand(100, 400) : rand(150, 600));
    window.scrollTo({ top: Math.max(0, Math.min(y, height)), behavior: "smooth" });
    // Move the mouse somewhere plausible on the page.
    const x = rand(0, window.innerWidth);
    const my = rand(0, window.innerHeight);
    document.dispatchEvent(new MouseEvent("mousemove", { clientX: x, clientY: my, bubbles: true }));
    // Now and then, select a line of text.
    if (Math.random() < 0.25) {
      const el = document.elementFromPoint(x, my);
      if (el && el.textContent && el.textContent.trim().length > 20) {
        const range = document.createRange();
        range.selectNodeContents(el);
        const sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
        await sleep(rand(400, 1200));
        sel.removeAllRanges();
      }
    }
    await sleep(rand(1200, 4200));
  }
  window.scrollTo({ top: 0, behavior: "smooth" });
  // What the page load itself looked like, for the desktop's hit record.
  const nav = performance.getEntriesByType("navigation")[0];
  return { done: true, status: (nav && nav.responseStatus) || null, bytes: (nav && nav.transferSize) || 0 };
}

browser.runtime.onMessage.addListener((msg) => {
  if (msg && msg.type === "humanize") {
    return humanize(msg.dwell_s || 30);
  }
  return undefined;
});

/* One API name for both browsers: Firefox has `browser` (promises), Chrome has `chrome` (promises in Manifest V3). */
if (typeof globalThis.browser === "undefined") globalThis.browser = globalThis.chrome;
globalThis.LP_IS_FIREFOX = typeof globalThis.browser.runtime.getBrowserInfo === "function";

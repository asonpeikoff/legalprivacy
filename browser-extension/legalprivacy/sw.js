/* Chromium starts the background as a service worker from this file; Firefox loads the same scripts directly
 * (manifest.json, background.scripts). */
importScripts("lib/compat.js", "data.js", "lib/engine.js", "background.js");

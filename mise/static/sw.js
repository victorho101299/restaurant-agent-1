/* 備膳智腦 PWA Service Worker — Static shell cache + network-first API */
const CACHE_NAME = "beishan-pwa-v13";
const STATIC_ASSETS = [
  "/static/styles.css",
  "/static/app.js",
  "/static/manifest.webmanifest",
  "/static/icon-192.png",
  "/static/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Never cache live API responses (auth, approvals, real-time POS/inventory)
  if (url.pathname.startsWith("/api/")) return;

  // Network-first for HTML & static assets so updates take effect immediately, with cache fallback
  event.respondWith(
    fetch(req)
      .then((resp) => {
        if (resp.ok && url.pathname.startsWith("/static/")) {
          const clone = resp.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(req, clone));
        }
        return resp;
      })
      .catch(() => caches.match(req))
  );
});

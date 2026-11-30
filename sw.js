// Bump the version whenever you change this file so old caches are removed.
const CACHE_NAME = "finance-tracker-v3";
const PRECACHE = ["/offline", "/static/icon-192.png", "/static/icon-512.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((c) => c.addAll(PRECACHE)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

// Network first. Personal pages are never stored in the cache (privacy on shared phones);
// if the network fails on a page visit we show a friendly offline screen instead.
self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  if (req.mode === "navigate") {
    event.respondWith(fetch(req).catch(() => caches.match("/offline")));
    return;
  }

  // Icons and other static files: use the cache if the network is down.
  if (new URL(req.url).pathname.startsWith("/static/")) {
    event.respondWith(fetch(req).catch(() => caches.match(req)));
  }
});

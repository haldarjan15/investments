// Minimal service worker: makes the dashboard installable as a PWA and
// speeds up repeat loads of static assets. Pages and API calls always go to
// the network first (prices/holdings must stay live) and only fall back to
// cache when offline.
const CACHE = "portfolio-static-v11";
const STATIC_ASSETS = [
  "/static/dashboard.css",
  "/static/dashboard.js",
  "/static/analyser.js",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(STATIC_ASSETS)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;

  const isStaticAsset = STATIC_ASSETS.some((path) => request.url.endsWith(path));
  if (isStaticAsset) {
    event.respondWith(
      caches.match(request).then((cached) => cached || fetch(request))
    );
    return;
  }

  event.respondWith(
    fetch(request).catch(() => caches.match(request))
  );
});

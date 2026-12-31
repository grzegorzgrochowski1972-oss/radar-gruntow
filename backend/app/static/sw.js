/* Radar Gruntów — service worker. Zakres: /. */
const ASSET_VERSION = "__ASSET_VERSION__";
const CACHE_VERSION = `radar-pwa-${ASSET_VERSION}`;
const SHELL_CACHE = `${CACHE_VERSION}-shell`;
const STATIC_CACHE = `${CACHE_VERSION}-static`;
const TILE_CACHE = `${CACHE_VERSION}-tiles`;
const TILE_LIMIT = 60;

const SHELL_URLS = [
  "/",
  "/offline.html",
  `/static/app.css?v=${ASSET_VERSION}`,
  `/static/app.js?v=${ASSET_VERSION}`,
  `/static/pwa.js?v=${ASSET_VERSION}`,
  `/static/ar-logo.svg?v=${ASSET_VERSION}`,
  `/static/icon-192.png?v=${ASSET_VERSION}`,
  `/static/icon-512.png?v=${ASSET_VERSION}`,
  `/favicon.ico?v=${ASSET_VERSION}`,
  "/manifest.webmanifest",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL_CACHE).then((cache) => cache.addAll(SHELL_URLS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => !key.startsWith(CACHE_VERSION)).map((key) => caches.delete(key)))
    ).then(() => self.clients.claim())
  );
});

function isApi(url) {
  return url.pathname.startsWith("/api/");
}

function isMapTile(url) {
  return url.pathname.startsWith("/api/map/tiles/");
}

function isStaticAsset(url) {
  return url.pathname.startsWith("/static/") || url.pathname === "/manifest.webmanifest" || url.pathname === "/favicon.ico";
}

function isStyleOrScript(url) {
  return url.pathname.endsWith(".css") || url.pathname.endsWith(".js");
}

async function trimCache(cacheName, limit) {
  const cache = await caches.open(cacheName);
  const keys = await cache.keys();
  if (keys.length <= limit) return;
  await Promise.all(keys.slice(0, keys.length - limit).map((request) => cache.delete(request)));
}

async function networkFirst(request) {
  try {
    const fresh = await fetch(request);
    if (fresh && fresh.ok && request.method === "GET") {
      const cache = await caches.open(SHELL_CACHE);
      cache.put(request, fresh.clone());
    }
    return fresh;
  } catch (error) {
    const cached = await caches.match(request);
    if (cached) return cached;
    const offline = await caches.match("/offline.html");
    if (offline) return offline;
    throw error;
  }
}

async function staleWhileRevalidate(request) {
  const cache = await caches.open(STATIC_CACHE);
  const cached = await cache.match(request);
  const fetching = fetch(request)
    .then((response) => {
      if (response && response.ok) cache.put(request, response.clone());
      return response;
    })
    .catch(() => cached);
  return cached || fetching;
}

async function tileResponse(request) {
  const cache = await caches.open(TILE_CACHE);
  const cached = await cache.match(request);
  const fetching = fetch(request)
    .then((response) => {
      if (response && response.ok) {
        cache.put(request, response.clone()).then(() => trimCache(TILE_CACHE, TILE_LIMIT));
      }
      return response;
    })
    .catch(() => cached);
  return cached || fetching;
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (isMapTile(url)) {
    event.respondWith(tileResponse(request));
    return;
  }
  if (isApi(url)) return;

  if (request.mode === "navigate" || (request.headers.get("accept") || "").includes("text/html")) {
    event.respondWith(networkFirst(request));
    return;
  }
  if (isStyleOrScript(url)) {
    event.respondWith(networkFirst(request));
    return;
  }
  if (isStaticAsset(url)) {
    event.respondWith(staleWhileRevalidate(request));
  }
});

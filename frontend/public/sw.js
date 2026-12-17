/* global self, caches */
const CACHE = "printstash-shell-v11";
const BOOTSTRAP = ["/theme-bootstrap.js", "/locale-shell.js", "/startup-preload.js"];
const PUBLIC_FILES = [
  "/logo.svg",
  "/logo-dark.svg",
  "/logo.png",
  "/images/printers/generic-fdm.png",
];
// Every localized manifest emitted by localization-assets.ts uses this root path.
const LOCALIZED_MANIFEST = /^\/manifest\.[a-zA-Z0-9-]+\.webmanifest$/;
// The API serves these documents itself (nginx.conf and vite.config.ts route the
// same paths). They are never app routes, and their pages must not replace "/".
const SERVER_DOCUMENT =
  /^\/(?:mcp(?:\/consent\/[A-Za-z0-9_-]+)?|\.well-known\/oauth-(?:protected-resource\/mcp|authorization-server)|authorize|register|token|revoke)$/;
const SHELL = [
  "/",
  "/offline.html",
  ...BOOTSTRAP,
  "/manifest.webmanifest",
  "/icon-light.svg",
  "/icon-dark.svg",
  "/icon-light.svg?v=6",
  "/icon-dark.svg?v=6",
  "/icon-maskable.svg",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(SHELL))
      .then(() => self.skipWaiting()),
  );
});
self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key.startsWith("printstash-shell-") && key !== CACHE)
            .map((key) => caches.delete(key)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});
self.addEventListener("message", (event) => {
  if (event.data?.type === "SKIP_WAITING") self.skipWaiting();
});

// Cache storage is best effort. An unavailable cache must not hide usable network bytes.
function cached(key) {
  return caches
    .open(CACHE)
    .then((cache) => cache.match(key))
    .catch(() => undefined);
}
function remember(key, response, immutable = false) {
  if (!response.ok) return Promise.resolve();
  const copy = response.clone();
  return caches.open(CACHE).then(async (cache) => {
    // Hashed build assets never change at this URL. Avoid rewriting the entire
    // JS graph on every warm navigation; persistence remains outside delivery.
    if (immutable && (await cache.match(key))) return;
    await cache.put(key, copy);
  });
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (
    request.method !== "GET" ||
    request.headers.has("Authorization") ||
    url.origin !== self.location.origin ||
    url.pathname.startsWith("/api/") ||
    SERVER_DOCUMENT.test(url.pathname)
  )
    return;

  const navigation = request.mode === "navigate";
  const immutable = url.pathname.startsWith("/assets/");
  if (
    !navigation &&
    !immutable &&
    !SHELL.includes(url.pathname) &&
    !PUBLIC_FILES.includes(url.pathname) &&
    !LOCALIZED_MANIFEST.test(url.pathname)
  )
    return;
  const key = navigation ? "/" : request;
  // Reload requests normally bypass HTTP cache. Content-hashed assets are
  // immutable, so reuse that exact URL without retransferring the JS graph.
  // Keep mutable documents/bootstrap on their original revalidation policy.
  const network = fetch(request, immutable ? { cache: "force-cache" } : undefined);
  event.waitUntil(
    network.then((response) => remember(key, response, immutable)).catch(() => undefined),
  );

  if (navigation) {
    // Any server answer is the document: a redirect arrives as an opaque
    // redirect (status 0), and an error page is what the server meant to show.
    // Only an unreachable network falls back to the shell.
    event.respondWith(
      network.catch(
        async () => (await cached(key)) || (await cached("/offline.html")) || Response.error(),
      ),
    );
    return;
  }
  if (immutable || BOOTSTRAP.includes(url.pathname)) {
    event.respondWith(
      network.then(
        async (response) => (response.ok ? response : (await cached(key)) || response),
        async () => (await cached(key)) || Response.error(),
      ),
    );
    return;
  }
  event.respondWith(cached(request).then((response) => response || network));
});

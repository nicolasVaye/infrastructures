/* NiceStack service worker: offline-friendly caching for the app shell.
   Static assets use stale-while-revalidate; navigations are network-first with an
   offline fallback. NiceGUI's realtime channels and API routes are never intercepted. */

// Bump CACHE on every shipped change touching precached assets: the activate
// handler below deletes any older cache name, so every client picks the new
// files on the FIRST load after the service worker refreshes (otherwise the
// stale-while-revalidate strategy below keeps serving the previous CSS/JS).
// v7.65.0: asset entries are now keyed by PATHNAME (see fetch handler) —
// before, cache.match(req, {ignoreSearch: true}) matched the first entry ever
// stored for a path, so the ?v=<mtime> buster on the CSS link was defeated and
// clients kept the very first CSS version forever (a hard reload bypassed
// the worker and showed the new CSS; the next normal load showed the stale
// one again).
const CACHE = 'nicestack-v7.65.0';
const PRECACHE = [
  '/assets/css/global-css.css',
  '/assets/css/icons.css',
  '/assets/images/logo.svg',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(PRECACHE)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Leave NiceGUI's websocket/SSE and API traffic untouched.
  if (url.pathname.startsWith('/_nicegui') ||
      url.pathname.startsWith('/socket.io') ||
      url.pathname.startsWith('/api')) {
    return;
  }

  // Static assets: serve from cache, refresh in the background.
  // Entries are keyed by PATHNAME (not the full URL with its ?v= query):
  // one entry per file, refreshed on every load — the mtime cache-buster in
  // the HTML then works as intended and a new deploy is picked up on the
  // SECOND normal load at the latest (first load: network + re-cache).
  if (url.pathname.startsWith('/assets/')) {
    event.respondWith(
      caches.open(CACHE).then((cache) =>
        cache.match(url.pathname).then((cached) => {
          const network = fetch(req).then((resp) => {
            if (resp && resp.status === 200) cache.put(url.pathname, resp.clone());
            return resp;
          }).catch(() => cached);
          return cached || network;
        })
      )
    );
    return;
  }

  // Page navigations: try the network first, fall back to cache, then an offline page.
  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req).catch(() =>
        caches.match(req, { ignoreSearch: true }).then((cached) =>
          cached || new Response(
            '<!doctype html><meta charset="utf-8"><title>Offline</title>' +
            '<body style="font-family:sans-serif;padding:2rem;color:#18181b">' +
            'You are offline. Reconnect and try again.</body>',
            { headers: { 'Content-Type': 'text/html' } }
          )
        )
      )
    );
  }
});

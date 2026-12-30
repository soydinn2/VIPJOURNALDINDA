// Selalu ambil versi terbaru dari server; cache hanya dipakai saat offline. API tidak pernah di-cache.
const CACHE = "dct-v11";
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(
  caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())
));
self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  e.respondWith(
    // no-cache: validasi ulang ke server, jangan pakai salinan lama dari cache browser
    fetch(e.request, { cache: "no-cache" }).then(res => {
      if (res.ok) { const copy = res.clone(); e.waitUntil(caches.open(CACHE).then(c => c.put(e.request, copy))); }
      return res;
    }).catch(async () =>
      (await caches.match(e.request)) ||
      (e.request.mode === "navigate" && (await caches.match("/"))) ||
      Response.error()
    )
  );
});

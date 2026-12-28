const CACHE_NAME = "dct-journal-shell-v6";
const SHELL_URLS = ["/", "/manifest.json"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_URLS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  // library & font dari CDN disimpan agar aplikasi tetap terbuka saat offline
  if (/^(cdn\.tailwindcss\.com|cdnjs\.cloudflare\.com|fonts\.(googleapis|gstatic)\.com)$/.test(url.hostname)) {
    event.respondWith(caches.open(CACHE_NAME).then(async (cache) => {
      const hit = await cache.match(req);
      const net = fetch(req).then((res) => { if (res.ok || res.type === "opaque") cache.put(req, res.clone()); return res; });
      if (hit) { event.waitUntil(net.catch(() => {})); return hit; }
      return net;
    }));
    return;
  }
  if (url.pathname.startsWith("/api/") || url.hostname.includes("firebaseio") || url.hostname.includes("tradingview")) {
    return;
  }
  // jaringan dulu; jika lebih dari 6 detik pakai salinan tersimpan
  const network = fetch(req).then((res) => {
    if (res.ok && url.origin === self.location.origin) {
      const copy = res.clone();
      caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
    }
    return res;
  });
  const saved = () => caches.match(req).then((c) => c || (req.mode === "navigate" ? caches.match("/") : undefined));
  const slow = new Promise((resolve) => setTimeout(resolve, 6000)).then(saved);
  event.waitUntil(network.catch(() => {}));
  event.respondWith(
    Promise.race([network, slow.then((c) => c || network)])
      .catch(() => saved().then((c) => c || Response.error()))
  );
});

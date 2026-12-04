/* FamilyParcel PWA Service Worker - 管理后台 */
/* 作用域限定在 /admin/，与前台 SW 互不干扰 */
const CACHE = 'familyparcel-admin-shell-v2';
const SHELL = '/admin/';

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE).then((c) => c.addAll([SHELL, '/admin/manifest.webmanifest', '/admin/icons/icon-192.png'])).catch(() => {}).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith('familyparcel-admin-shell-') && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // 只处理后台路径；API 一律走网络，保证数据实时
  if (!url.pathname.startsWith('/admin')) return;
  if (url.pathname.startsWith('/api/')) return;

  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req).then((res) => {
        if (res && res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(SHELL, copy));
        }
        return res;
      }).catch(() => caches.match(SHELL).then((hit) => hit || Response.error()))
    );
    return;
  }

  if (url.pathname.startsWith('/admin/assets/') || url.pathname.startsWith('/admin/icons/') || url.pathname.endsWith('.webmanifest')) {
    event.respondWith(
      caches.match(req).then((hit) => hit || fetch(req).then((res) => {
        if (res && res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(req, copy));
        }
        return res;
      }))
    );
  }
});

/* FamilyParcel PWA Service Worker - 前台 */
/* 缓存策略：静态资源 cache-first，API 只走网络，保证取件码实时性 */
const CACHE = 'familyparcel-shell-v2';
const SHELL = '/';

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE).then((c) => c.addAll([SHELL, '/manifest.webmanifest', '/icons/icon-192.png', '/icons/icon-512.png'])).catch(() => {}).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith('familyparcel-shell-') && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // API、后台页面一律不缓存，避免登录态/取件码过期
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/admin')) return;

  // 导航请求：网络优先，离线回退到缓存首页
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

  // 静态资源：缓存优先
  if (url.pathname.startsWith('/assets/') || url.pathname.startsWith('/icons/') || url.pathname.endsWith('.webmanifest')) {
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

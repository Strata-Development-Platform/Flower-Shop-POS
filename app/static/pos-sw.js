/* Push only. Do not cache signed-in pages, customer records or API responses. */
"use strict";
self.addEventListener("install", event => event.waitUntil(self.skipWaiting()));
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));
self.addEventListener("push", event => {
  let data = {};
  try { data = event.data?.json() || {}; } catch { /* Display a safe visible fallback. */ }
  event.waitUntil(self.registration.showNotification(data.title || "Flower Shop POS", {
    body: data.body || "Open the POS to check new orders.",
    icon: "/static/delivery-log/icon-192.png", badge: "/static/delivery-log/icon-192.png",
    tag: data.tag || "pos-order", data: {url: data.url || "/pos"},
  }));
});
self.addEventListener("notificationclick", event => {
  event.notification.close();
  const url = new URL(event.notification.data?.url || "/pos", self.location.origin);
  if (url.origin !== self.location.origin) return;
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({type: "window", includeUncontrolled: true});
    const existing = windows.find(client => ["/pos", "/pos/"].includes(new URL(client.url).pathname));
    if (existing) {
      await existing.navigate(url.href);
      return existing.focus();
    }
    return self.clients.openWindow(url.href);
  })());
});

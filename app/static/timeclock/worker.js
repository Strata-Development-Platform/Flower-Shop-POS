"use strict";

// Online punches only. Never retain a form, a response or a timecard offline.
self.addEventListener("fetch", event => {
  const request = event.request;
  if (request.method !== "GET" || request.mode !== "navigate" ||
      new URL(request.url).pathname !== "/timeclock") return;
  event.respondWith(fetch(request).catch(() => new Response(
    '<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">' +
    '<title>Timeclock offline</title><h1>Timeclock is offline</h1>' +
    '<p>Reconnect and check your last punch before trying again.</p><a href="/timeclock">Try again</a>',
    {headers: {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}}
  )));
});

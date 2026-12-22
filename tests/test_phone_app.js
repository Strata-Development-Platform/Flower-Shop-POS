const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const source = readFileSync("app/static/phone-app.js", "utf8");

function app({iphone = false, installed = false, permission = "default", subscribed = false, userAgent, platform, maxTouchPoints, userAgentData} = {}) {
  const nodes = new Map(), listeners = new Map(), calls = [];
  let existing = subscribed ? {toJSON: () => ({endpoint: "fixture"}), unsubscribe: async () => { existing = null; }} : null;
  const node = id => {
    if (!nodes.has(id)) nodes.set(id, {hidden: false, disabled: false, textContent: "", showModal() { this.open = true; }, close() { this.open = false; }});
    return nodes.get(id);
  };
  const registration = {pushManager: {
    getSubscription: async () => existing,
    subscribe: async options => {
      calls.push({subscribe: options});
      existing = {toJSON: () => ({endpoint: "fixture"}), unsubscribe: async () => { existing = null; }};
      return existing;
    },
  }};
  const notification = {permission, async requestPermission() { calls.push("permission"); return this.permission; }};
  const context = vm.createContext({
    document: {getElementById: node},
    navigator: {userAgent: userAgent ?? (iphone ? "iPhone" : "Android"), platform, maxTouchPoints, userAgentData, serviceWorker: {
      register: async (url, options) => { calls.push({register: url, options}); return registration; },
      ready: Promise.resolve(registration),
    }},
    window: {isSecureContext: true, PushManager: {}, Notification: notification,
      matchMedia: () => ({matches: installed}), addEventListener: (name, fn) => listeners.set(name, fn), location: {search: ""}},
    Notification: notification, URLSearchParams, atob: value => Buffer.from(value, "base64").toString("binary"),
    permissions: () => true, mayOpen: () => true,
    jget: async path => { calls.push({get: path}); return {public_key: "BGE", subscribed}; },
    jpost: async (path, body, method) => { calls.push({path, body, method}); return {ok: true}; },
  });
  vm.runInContext(source, context);
  return {start: () => vm.runInContext("phoneApp.start()", context), node, calls, listeners, notification, context};
}

test("Android install button uses deferred browser prompt and hides after installation", async () => {
  const page = app();
  await page.start();
  let prompted = false, prevented = false;
  page.listeners.get("beforeinstallprompt")({preventDefault() { prevented = true; },
    async prompt() { prompted = true; }, userChoice: Promise.resolve({outcome: "accepted"})});
  await page.node("install-pos").onclick();
  assert.equal(prevented, true);
  assert.equal(prompted, true);
  page.listeners.get("appinstalled")();
  assert.equal(page.node("install-pos").hidden, true);
});

test("iPhone browser offers Home Screen instructions before notification setup", async () => {
  const page = app({iphone: true});
  await page.start();
  assert.equal(page.node("phone-enable-notifications").disabled, true);
  assert.match(page.node("phone-notification-status").textContent, /Home Screen/);
  await page.node("install-pos").onclick();
  assert.match(page.node("phone-install-instructions").textContent, /Safari.*Share.*Add to Home Screen/);
  assert.equal(page.node("phone-install-dialog").open, true);
  assert.equal(page.calls.includes("permission"), false);
  const installed = app({iphone: true, installed: true});
  await installed.start();
  assert.equal(installed.node("install-pos").hidden, true);
  assert.equal(installed.node("phone-enable-notifications").disabled, false);
});

test("permission is opt-in and blocked permission never subscribes", async () => {
  const page = app({permission: "denied"});
  await page.start();
  assert.equal(page.calls.includes("permission"), false);
  await page.node("phone-enable-notifications").onclick();
  assert.match(page.node("phone-notification-status").textContent, /blocked/);
  assert.equal(page.calls.some(call => call.subscribe), false);
});

test("enable, test and disable use the authenticated subscription endpoints", async () => {
  const page = app({permission: "granted"});
  await page.start();
  await page.node("phone-enable-notifications").onclick();
  assert.equal(page.calls.some(call => call.subscribe?.userVisibleOnly), true);
  assert.equal(page.calls.some(call => call.path === "/api/phone-notifications" && call.body.subscription), true);
  assert.equal(page.node("phone-enable-notifications").hidden, true);
  await page.node("phone-test-notification").onclick({currentTarget: page.node("phone-test-notification")});
  assert.match(page.node("phone-notification-status").textContent, /queued/);
  await page.node("phone-disable-notifications").onclick();
  assert.equal(page.calls.some(call => call.method === "DELETE"), true);
  assert.equal(page.node("phone-enable-notifications").hidden, false);
});

test("service worker displays push and opens only same-origin notification links", async () => {
  const handlers = new Map(), shown = [], opened = [], windows = [];
  const context = vm.createContext({URL, self: {
    addEventListener: (name, callback) => handlers.set(name, callback),
    registration: {showNotification: async (title, options) => shown.push({title, options})},
    location: {origin: "https://pos.example.test"},
    clients: {matchAll: async () => windows, openWindow: async url => opened.push(url)},
  }});
  vm.runInContext(readFileSync("app/static/pos-sw.js", "utf8"), context);
  let work;
  handlers.get("push")({data: {json: () => ({title: "New FSN order", url: "/?notification=fsn"})}, waitUntil: promise => { work = promise; }});
  await work;
  assert.equal(shown[0].title, "New FSN order");
  const click = url => handlers.get("notificationclick")({notification: {close() {}, data: {url}}, waitUntil: promise => { work = promise; }});
  click("/?notification=fsn");
  await work;
  assert.equal(opened[0], "https://pos.example.test/?notification=fsn");
  click("https://evil.example/");
  assert.equal(opened.length, 1);
  windows.push({url:"https://pos.example.test/", navigate() { throw new Error("Do not replace the storefront"); }});
  click("/pos?notification=fsn");
  await work;
  assert.equal(opened[1], "https://pos.example.test/pos?notification=fsn");
});


test("phone notifications stay hidden on desktop browsers including touch laptops and installed desktops", async () => {
  for (const browser of [
    {userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130 Safari/537.36", maxTouchPoints: 10},
    {userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605", platform: "MacIntel", maxTouchPoints: 0},
    {userAgent: "Mozilla/5.0 (X11; Linux x86_64) Firefox/130"},
    {userAgent: "Desktop Chrome", userAgentData: {mobile: false}, installed: true},
  ]) {
    const page = app(browser);
    await page.start();
    assert.equal(page.node("phone-notifications").hidden, true);
    assert.equal(page.calls.some(call => call.get === "/api/phone-notifications"), false);
    assert.equal(page.calls.includes("permission"), false);
    assert.equal(typeof page.node("install-pos").onclick, "function");
  }
});

test("phone notification controls appear on Android iPhone and iPad mobile browsers", async () => {
  for (const browser of [
    {userAgent: "Mozilla/5.0 (Linux; Android 16) Chrome/130 Mobile Safari/537.36"},
    {iphone: true},
    {userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605", platform: "MacIntel", maxTouchPoints: 5},
    {userAgent: "Reduced browser agent", userAgentData: {mobile: true}},
  ]) {
    const page = app(browser);
    await page.start();
    assert.equal(page.node("phone-notifications").hidden, false);
    assert.equal(page.calls.includes("permission"), false);
  }
});

test("the storefront confirmation opens Web Orders only when the staff member has access", async () => {
  for (const [demo, allowed] of [[true, true], [true, false], [false, true]]) {
    const page = app({userAgent: "Desktop"});
    page.context.document.getElementById = id => id === "live-demo-notice" && !demo ? null : page.node(id);
    const opened = [];
    page.context.window.location.search = "?notification=web-orders";
    page.context.mayOpen = tab => tab === "web-orders" && allowed;
    page.context.show = tab => opened.push(tab);
    await page.start();
    assert.deepEqual(opened, demo && allowed ? ["web-orders"] : []);
  }
});

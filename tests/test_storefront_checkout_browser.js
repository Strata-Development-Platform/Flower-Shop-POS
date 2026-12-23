/* Optional real checkout tests, with no payment gateway connection.
 * Set POS_TEST_CHROMIUM and install Playwright and Python with Jinja2.
 * POS_TEST_PYTHON selects Python; POS_TEST_SCREENSHOTS optionally saves review images.
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const {execFileSync} = require("node:child_process");
const {readFileSync, mkdirSync} = require("node:fs");
const path = require("node:path");
const executablePath = process.env.POS_TEST_CHROMIUM;
const options = {skip: !executablePath && "Set POS_TEST_CHROMIUM to run browser tests."};

const root = path.resolve(__dirname, "..");
const origin = "https://checkout.example.test";
const rosePhoto = "a".repeat(32) + ".png";
const balloonPhoto = "b".repeat(32) + ".png";
const brokenPhoto = "d".repeat(32) + ".png";
const pixel = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jfRoAAAAASUVORK5CYII=", "base64");
const legacyCart = [{product: "roses", name: "Seasonal roses", size: -1, variant: "", unit_cents: 6500, quantity: 2}];
let browser, rendered;

function renderCheckout() {
  const code = `
import json
from app import demo, storefront_pages, storefront_themes
from src.validate_storefront_theme import sample

data = sample()
data["shop"].update(heritage_layout="bloom", newsletter_mode="off")
data["checkout_addons_version"] = 1
data["collections"] = [
    dict(id="flowers", name="Flowers", slug="flowers", description="", parent_id=""),
    dict(id="extras", name="Website Add-ons", slug="website-add-ons", description="", parent_id=""),
    dict(id="balloons", name="Balloons", slug="balloons", description="", parent_id="extras"),
    dict(id="chocolates", name="Chocolates", slug="chocolates", description="", parent_id="extras"),
    dict(id="animals", name="Stuffed animals", slug="stuffed-animals", description="", parent_id="extras"),
]
rose = data["products"][0]
rose.update(photo="a" * 32 + ".png", photo_alt="Roses in a glass vase", category_ids=["flowers"], checkout_addon=False)
data["products"] += [dict(rose, slug="arrangement-" + str(n), title="Seasonal arrangement " + str(n),
                         sku="FLOWER-" + str(n)) for n in range(2, 16)]
data["products"] += [
    dict(rose, slug="balloons", title="Celebration balloons", sku="BALLOONS", category_ids=["balloons"],
         photo="b" * 32 + ".png", photo_alt="A bunch of colorful balloons", price_cents=500,
         sizes=[dict(name="Trio", price="12.00")], checkout_addon=True),
    dict(rose, slug="chocolates", title="Chocolate box", sku="CHOCOLATES", category_ids=[],
         photo="", photo_alt="", price_cents=1000, checkout_addon=True),
    dict(rose, slug="teddy", title="Soft teddy bear", sku="TEDDY", category_ids=["animals"],
         photo="d" * 32 + ".png", photo_alt="A soft teddy bear", price_cents=1500, checkout_addon=True),
    dict(rose, slug="unchecked-extra", title="Unchecked extra", sku="UNCHECKED", category_ids=["extras"],
         checkout_addon=False),
]
data["checkout_addon_products"] = ["unchecked-extra"]
rose["addon_products"] = ["unchecked-extra"]
def demo_page(key, path):
    bar = demo.theme_bar(storefront_themes.DEMO_THEMES, key, "", "", "fixture")[1]
    return storefront_pages.render(data, path, design=key, demo_bar=bar)[0]

holiday = dict(store="", name="Christmas Eve and Christmas Day", status="Closed", hours="",
               first="2026-12-24", last="2026-12-25", message="Order online for another available date.")
print(json.dumps({
    "holiday": storefront_pages.render(dict(data, _notices=[holiday]), "/checkout/", design="virginia-heritage")[0],
    "designs": {key: {"checkout": demo_page(key, "/checkout/"), "css": demo_page(key, "/assets/theme.css")}
                for key, label in storefront_themes.DEMO_THEMES},
    "demo": storefront_pages.render(data, "/checkout/", design="garden", builtin_only=True,
        demo_bar='<div class="shop-demo" data-demo-generation="fixture"></div>')[0],
    "garden": storefront_pages.render(data, "/checkout/", design="garden", builtin_only=True)[0],
    "virginia-heritage": storefront_pages.render(data, "/checkout/", design="virginia-heritage")[0],
    "css": storefront_pages.render(data, "/assets/site.css", design="garden", builtin_only=True)[0],
    "theme_css": storefront_pages.render(data, "/assets/theme.css", design="virginia-heritage")[0],
}))
`;
  return JSON.parse(execFileSync(process.env.POS_TEST_PYTHON || "python3", ["-c", code], {
    cwd: root, encoding: "utf8", env: {...process.env, POS_STOREFRONT_THEME_DIR: path.join(root, "themes")},
  }));
}

test.before(async () => {
  if (!executablePath) return;
  const {chromium} = require("playwright");
  rendered = renderCheckout();
  browser = await chromium.launch({executablePath, args: ["--no-sandbox"]});
});
test.after(async () => { if (browser) await browser.close(); });

function quoteFor(input) {
  const subtotal_cents = input.items.reduce((sum, item) => sum + item.quantity * item.unit_cents, 0);
  const delivery_cents = input.fulfillment === "delivery" ? 800 : 0;
  const tax_cents = Math.round((subtotal_cents + delivery_cents) * .06);
  const fee_cents = Math.round((subtotal_cents + delivery_cents + tax_cents) * .03);
  return {subtotal_cents, delivery_cents, tax_cents, fee_cents,
    amount_cents: subtotal_cents + delivery_cents + tax_cents + fee_cents,
    ...(delivery_cents ? {delivery_route_quote: "fixture-delivery-route"} : {})};
}

async function fixture(t, {design = "garden", demoTheme, cart = legacyCart, pending = false, schedules,
  viewport = {width: 1440, height: 900}} = {}) {
  const context = await browser.newContext({viewport});
  t.after(() => context.close());
  const estimates = [], unexpected = [], errors = [], submitted = [];
  let holdNext;
  await context.addInitScript(({cart, pending, design, schedules}) => {
    // Seed the demo once so the real cart and saved form survive theme navigation.
    if (design === "demo" && sessionStorage.getItem("demo-generation") === "fixture") return;
    sessionStorage.setItem("flower-shop-cart", JSON.stringify(cart));
    if (design === "demo") {
      sessionStorage.setItem("demo-generation", "fixture");
      return;
    }
    const state = window.checkoutTest = {pending, payments: [], recoveries: 0, holdPayment: false};
    window.POSStorefrontPayment = Object.freeze({
      context: async () => ({enabled: true, sandbox: true, site: "fixture-uat", schedules, locations: [{id: 42, name: "Test shop"}]}),
      getPending: () => state.pending ? {request_key: "fixture-payment"} : null,
      recover: async () => { state.recoveries++; state.pending = false; return {released: true}; },
      pay: async body => {
        state.payments.push(body);
        if (state.holdPayment) return new Promise(resolve => { state.releasePayment = () => resolve({cancelled: true}); });
        return {cancelled: true};
      },
    });
  }, {cart, pending, design, schedules});
  await context.route("**/*", async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.origin !== origin) {
      unexpected.push(request.url());
      return route.abort();
    }
    const send = (contentType, body, status = 200) => route.fulfill({status, contentType, body});
    if (design === "demo") {
      if (demoTheme && url.pathname === "/checkout/" && request.method() === "GET") {
        const key = url.searchParams.get("theme") || demoTheme;
        return send("text/html", rendered.designs[key].checkout);
      }
      if (demoTheme && url.pathname === "/assets/theme.css") {
        return send("text/css", rendered.designs[url.searchParams.get("theme")].css);
      }
      if (url.pathname === "/static/live-demo-checkout.js" || url.pathname === "/static/live-demo.css") {
        return send(url.pathname.endsWith(".css") ? "text/css" : "text/javascript",
          readFileSync(path.join(root, "app", url.pathname), "utf8"));
      }
      if (url.pathname === "/checkout/payment/context") return send("application/json", JSON.stringify({
        enabled: true, demo: true, generation: "fixture", locations: [{id: 1}], today: "2026-11-30",
        messages: ["Happy birthday!"], sample: {name: "Jules Parker", email: "sender@example.invalid",
          phone: "803-555-0102", billing_street: "1 Example Street", billing_city: "Bellflower",
          billing_state: "SC", billing_postal: "00000", instructions: "Fictional order."},
      }));
      if (url.pathname === "/checkout/" && request.method() === "POST") {
        const order = request.postDataJSON();
        submitted.push(order);
        return send("application/json", JSON.stringify({status: "awaiting_acceptance", demo: true, reference: "DEMO",
          receipt: {...quoteFor(order), shop: "Bellflower", ordered: "2026-11-30T12:00:00", items: []}}));
      }
      if (["/assets/storefront-payment.js", "/assets/cardpointe-tokenizer.js"].includes(url.pathname)) {
        unexpected.push(request.url());
        return route.abort();
      }
    }
    if (url.pathname === "/checkout/") return send("text/html", rendered[design]);
    if (url.pathname === "/assets/site.css") return send("text/css", rendered.css);
    if (url.pathname === "/assets/theme.css") return send("text/css", rendered.theme_css);
    if (url.pathname === "/assets/cart.js") return send("text/javascript", readFileSync(path.join(root, "app/static/storefront-cart.js"), "utf8"));
    if (["/assets/storefront-payment.js", "/assets/cardpointe-tokenizer.js"].includes(url.pathname)) {
      return send("text/javascript", "/* Isolated payment double is installed before page scripts. */");
    }
    if (url.pathname === "/checkout/estimate") {
      const input = request.postDataJSON();
      estimates.push(input);
      const reply = () => send("application/json", JSON.stringify(quoteFor(input)));
      if (holdNext) {
        const resolve = holdNext;
        holdNext = null;
        resolve({input, reply});
        return;
      }
      return reply();
    }
    if (url.pathname === "/assets/" + brokenPhoto) return send("text/plain", "No image", 404);
    if (url.pathname === "/assets/" + rosePhoto || url.pathname === "/assets/" + balloonPhoto ||
        /^\/assets\/flower-shop-pos-\d+\.png$/.test(url.pathname)) return send("image/png", pixel);
    unexpected.push(request.url());
    return route.abort();
  });
  const page = await context.newPage();
  page.on("pageerror", error => errors.push(error.message));
  await page.goto(origin + "/checkout/");
  if (schedules) {
    await page.locator(".flower-days button").first().waitFor();
  } else if (pending) {
    await page.waitForFunction(() => document.querySelector('[data-storefront-checkout] button[type="submit"]')?.textContent === "Check original payment");
  } else {
    await page.waitForFunction(() => !document.querySelector('[data-storefront-checkout] button[type="submit"]')?.disabled);
  }
  return {page, estimates, submitted, pauseNextEstimate: () => new Promise(resolve => { holdNext = resolve; }),
    assertClean() { assert.deepEqual(errors, []); assert.deepEqual(unexpected, []); }};
}

async function cartOf(page) {
  return page.evaluate(() => JSON.parse(sessionStorage.getItem("flower-shop-cart")));
}

async function waitForTotal(page, cents) {
  await page.waitForFunction(cents => document.querySelector("[data-estimate-total]")?.textContent ===
    new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"}).format(cents / 100), cents);
}

async function screenshot(page, name, {viewport, fullPage = false} = {}) {
  const directory = process.env.POS_TEST_SCREENSHOTS;
  if (!directory) return;
  mkdirSync(directory, {recursive: true});
  if (viewport) await page.setViewportSize(viewport);
  await page.screenshot({path: path.resolve(directory, name), fullPage, animations: "disabled"});
}

test("desktop checkout keeps its left summary and totals visible while the details scroll", options, async t => {
  for (const design of ["garden", "virginia-heritage"]) {
    await t.test(design, async t => {
      const f = await fixture(t, {design}), {page} = f;
      const summary = page.locator(".checkout-summary"), details = page.locator(".checkout-details");
      const start = await summary.boundingBox(), right = await details.boundingBox();
      assert.ok(start.x + start.width <= right.x, "The summary is the left column.");
      assert.equal(await summary.getAttribute("aria-labelledby"), "checkout-summary-heading");
      await page.evaluate(y => window.scrollTo(0, y), start.y + 240);
      const pinned = await summary.boundingBox();
      const top = await summary.evaluate(el => parseFloat(getComputedStyle(el).top));
      assert.ok(Math.abs(pinned.y - top) <= 2, "The summary stays at its sticky offset.");
      assert.ok(pinned.y >= 0 && pinned.y + pinned.height <= 900, "The entire short summary remains visible.");
      const totals = await page.locator(".checkout-summary-totals").boundingBox();
      assert.ok(totals.y >= pinned.y && totals.y + totals.height <= 900);
      assert.ok((await details.boundingBox()).y < right.y - 200, "The order details scroll independently past the summary.");
      await screenshot(page, "checkout-" + design + "-desktop.png", {viewport: {width: 1280, height: 560}});
      f.assertClean();
    });
  }
});

test("a long cart on a short desktop screen scrolls its items while keeping totals reachable", options, async t => {
  const cart = Array.from({length: 15}, (_, i) => ({...legacyCart[0], quantity: 1,
    product: i ? "arrangement-" + (i + 1) : "roses", name: i ? "Seasonal arrangement " + (i + 1) : "Seasonal roses"}));
  const f = await fixture(t, {cart, viewport: {width: 1280, height: 560}}), {page} = f;
  const summary = page.locator(".checkout-summary"), lines = page.locator("[data-cart-lines]");
  await page.evaluate(y => window.scrollTo(0, y), (await summary.boundingBox()).y + 100);
  const card = await summary.boundingBox(), totals = await page.locator(".checkout-summary-totals").boundingBox();
  assert.ok(card.y >= 0 && card.y + card.height <= 560, "The summary fits the short viewport.");
  assert.ok(totals.y >= card.y && totals.y + totals.height <= 560, "Totals remain visible below the scrollable items.");
  const metrics = await lines.evaluate(el => ({scroll: el.scrollHeight, visible: el.clientHeight, overflow: getComputedStyle(el).overflowY}));
  assert.ok(metrics.scroll > metrics.visible);
  assert.match(metrics.overflow, /auto|scroll/);
  await lines.evaluate(el => { el.scrollTop = el.scrollHeight; });
  const last = await page.locator(".cart-line-remove").last().boundingBox(), region = await lines.boundingBox();
  assert.ok(last.y >= region.y && last.y + last.height <= region.y + region.height + 1, "The last removal control can be brought into view.");
  await screenshot(page, "checkout-long-cart-desktop.png");
  f.assertClean();
});

test("mobile checkout flows normally and uses safe thumbnails for legacy and missing-image cart lines", options, async t => {
  const cart = [...legacyCart,
    {product: "chocolates", name: "Chocolate box", size: -1, variant: "", unit_cents: 1000, quantity: 1,
      photo: "https://untrusted.example.test/tracking.png"},
    {product: "teddy", name: "Soft teddy bear", size: -1, variant: "", unit_cents: 1500, quantity: 1}];
  const f = await fixture(t, {design: "virginia-heritage", cart, viewport: {width: 390, height: 844}}), {page} = f;
  const rose = page.locator(".cart-line").filter({hasText: "Seasonal roses"});
  const image = rose.locator("img.cart-line-photo");
  assert.equal(await image.getAttribute("src"), "/assets/" + rosePhoto);
  assert.equal(await image.getAttribute("alt"), "Roses in a glass vase");
  await image.evaluate(el => el.decode());
  assert.ok(await image.evaluate(el => el.naturalWidth > 0), "A saved cart without photo metadata gets its current published thumbnail.");
  const missing = page.locator(".cart-line").filter({hasText: "Chocolate box"});
  assert.equal(await missing.locator("img:visible").count(), 0);
  assert.equal(await missing.getByRole("button", {name: /Remove/}).isVisible(), true);
  await page.waitForFunction(() => [...document.querySelectorAll(".cart-line")].find(el => el.textContent.includes("Soft teddy bear"))
    ?.querySelector("img")?.hidden !== false);
  const broken = page.locator(".cart-line").filter({hasText: "Soft teddy bear"});
  assert.equal(await broken.locator("img:visible").count(), 0, "A failed image is replaced without obscuring the line.");
  const brokenAddon = page.locator(".checkout-addon-card").filter({hasText: "Soft teddy bear"});
  await brokenAddon.scrollIntoViewIfNeeded();
  await brokenAddon.locator(".checkout-addon-photo-placeholder").waitFor({state: "visible"});
  assert.equal(await brokenAddon.locator("img:visible").count(), 0, "A failed add-on thumbnail also uses its safe placeholder.");
  await page.evaluate(() => window.scrollTo(0, 0));
  const summary = page.locator(".checkout-summary"), details = page.locator(".checkout-details");
  const top = await summary.boundingBox(), lower = await details.boundingBox();
  assert.notEqual(await summary.evaluate(el => getComputedStyle(el).position), "sticky");
  assert.ok(lower.y >= top.y + top.height, "The details follow the summary on mobile.");
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  await screenshot(page, "checkout-mobile.png");
  await screenshot(page, "checkout-mobile-full.png", {fullPage: true});
  await page.evaluate(y => window.scrollTo(0, y), lower.y);
  assert.ok((await summary.boundingBox()).y + top.height <= 1, "The summary scrolls out of the way on mobile.");
  f.assertClean();
});

test("checkout add-ons keep their chosen size and quantity through repricing, payment review and removal", options, async t => {
  const f = await fixture(t, {design: "virginia-heritage"}), {page} = f;
  assert.equal(await page.locator('[data-checkout-addon]').count(), 3);
  assert.equal(await page.locator('[data-checkout-addon][data-product="unchecked-extra"]').count(), 0,
    "An unchecked product stays excluded despite category, suggested-extra and stale metadata assignments.");
  assert.equal(await page.locator('[data-checkout-addon][data-product="chocolates"]').count(), 1,
    "A checked product is offered without an add-on category or group.");
  const checkout = page.locator("[data-storefront-checkout]"), submit = checkout.locator('button[type="submit"]');
  const values = {name: "Test buyer", email: "buyer@example.test", phone: "8045550101", billing_street: "14 Flower Lane",
    billing_city: "Sample", billing_state: "VA", billing_postal: "23181", time: "12:00",
    date: new Date(Date.now() + 86400000).toISOString().slice(0, 10)};
  for (const [name, value] of Object.entries(values)) await checkout.locator('[name="' + name + '"]').fill(value);
  await checkout.locator('[name="fulfillment"]').selectOption("delivery");
  for (const [name, value] of Object.entries({recipient: "Test recipient", recipient_phone: "8045550102",
    recipient_street: "18 Garden Road", recipient_city: "Sample", recipient_state: "VA", recipient_postal: "23181"})) {
    await checkout.locator('[name="' + name + '"]').fill(value);
  }
  await waitForTotal(page, 15067);
  const addon = page.locator('[data-checkout-addon][data-product="balloons"]');
  await addon.locator('[name="size"]').selectOption("0");
  await addon.locator('[name="quantity"]').fill("3");
  const nextQuote = f.pauseNextEstimate();
  await addon.locator('button[type="submit"]').click();
  const held = await nextQuote;
  const expectedItems = [{product: "roses", size: -1, variant: "", unit_cents: 6500, quantity: 2},
    {product: "balloons", size: 0, variant: "Trio", unit_cents: 1200, quantity: 3}];
  assert.deepEqual(held.input.items, expectedItems);
  assert.equal(held.input.location_id, "42");
  assert.equal(held.input.fulfillment, "delivery");
  assert.match(await page.locator("[data-cart-total]").textContent(), /\$166\.00/);
  assert.equal(await submit.isDisabled(), true, "A changed cart cannot use the previous quote.");
  const stored = await cartOf(page);
  assert.deepEqual(stored.map(({product, size, variant, unit_cents, quantity}) => ({product, size, variant, unit_cents, quantity})), expectedItems);
  await held.reply();
  await waitForTotal(page, 18997);
  assert.equal(await page.locator("[data-estimate-tax]").textContent(), "$10.44");
  assert.equal(await page.locator("[data-estimate-fee]").textContent(), "$5.53");
  assert.equal(await page.locator("[data-estimate-delivery]").textContent(), "$8.00");
  assert.equal(await page.locator("[data-bloom-count]").textContent(), "5");
  await page.evaluate(() => { window.checkoutTest.holdPayment = true; });
  await submit.click();
  await page.waitForFunction(() => window.checkoutTest.payments.length === 1);
  const payment = await page.evaluate(() => window.checkoutTest.payments[0]);
  assert.deepEqual(payment.items, expectedItems, "Only the normal priced item fields reach payment review.");
  assert.equal(payment.delivery_route_quote, "fixture-delivery-route");
  assert.equal(payment.billing_address, "14 Flower Lane\nSample, VA 23181");
  assert.equal("size" in payment, false, "The separate add-on form does not leak its fields into the order form.");
  assert.equal(await addon.locator('[name="size"]').isDisabled(), true);
  assert.equal(await addon.locator('[name="quantity"]').isDisabled(), true);
  assert.equal(await addon.locator('button[type="submit"]').isDisabled(), true);
  assert.equal(await page.locator(".cart-line-remove").first().isDisabled(), true);
  await addon.evaluate(form => form.dispatchEvent(new Event("submit", {bubbles: true, cancelable: true})));
  assert.deepEqual(await cartOf(page), stored, "Even a dispatched add-on submit cannot mutate a payment in progress.");
  await page.evaluate(() => window.checkoutTest.releasePayment());
  await page.waitForFunction(() => !document.querySelector('[data-checkout-addon] button[type="submit"]')?.disabled);
  await page.locator(".cart-line").filter({hasText: "Celebration balloons"}).getByRole("button", {name: /Remove/}).click();
  await waitForTotal(page, 15067);
  assert.deepEqual(f.estimates.at(-1).items, [expectedItems[0]]);
  assert.match(await page.locator("[data-cart-total]").textContent(), /\$130\.00/);
  assert.equal(await page.locator("[data-bloom-count]").textContent(), "2");
  f.assertClean();
});

test("an unresolved payment locks checkout add-ons until the original reference is released", options, async t => {
  const f = await fixture(t, {pending: true}), {page} = f;
  const addon = page.locator('[data-checkout-addon][data-product="balloons"]');
  for (const selector of ['[name="size"]', '[name="quantity"]', 'button[type="submit"]']) {
    assert.equal(await addon.locator(selector).isDisabled(), true);
  }
  assert.equal(await page.locator(".cart-line-remove").first().isDisabled(), true);
  const before = await cartOf(page);
  await addon.evaluate(form => form.dispatchEvent(new Event("submit", {bubbles: true, cancelable: true})));
  assert.deepEqual(await cartOf(page), before);
  assert.deepEqual(f.estimates, [], "Recovery does not issue a replacement cart quote.");
  await page.getByRole("button", {name: "Check original payment"}).click();
  await waitForTotal(page, 14193);
  assert.equal(await addon.locator('button[type="submit"]').isDisabled(), false);
  assert.equal(await page.evaluate(() => window.checkoutTest.recoveries), 1);
  assert.deepEqual(await page.evaluate(() => window.checkoutTest.payments), []);
  f.assertClean();
});


test("a demo checkout submits a fictional cart without loading a payment gateway", options, async t => {
  const {page, submitted, assertClean} = await fixture(t, {design: "demo"});
  assert.equal(await page.locator('[name="email"]').inputValue(), "sender@example.invalid");
  assert.equal(await page.locator('[name="email"]').isEditable(), false);
  await page.locator('select[name="message"]').selectOption("Happy birthday!");
  await page.getByRole("button", {name: "Place demo order"}).click();
  await page.getByRole("link", {name: "Review in the demo POS"}).waitFor();
  assert.equal(submitted.length, 1);
  assert.equal(submitted[0].message, "Happy birthday!");
  assert.equal(submitted[0].generation, "fixture");
  assert.equal(submitted[0].amount_cents, quoteFor(submitted[0]).amount_cents);
  assert.equal(submitted[0].email, undefined);
  assert.equal(await page.locator("[data-email-receipt]").isVisible(), false);
  assert.equal(await cartOf(page), null);
  assertClean();
});

test("cycling demo designs keeps the cart, chosen add-on and card message", options, async t => {
  const keys = Object.keys(rendered.designs);
  const {page, assertClean, submitted} = await fixture(t, {design: "demo", demoTheme: keys[0]});
  const addon = page.locator('[data-checkout-addon][data-product="balloons"]');
  await addon.locator('[name="size"]').selectOption("0");
  await addon.locator('button[type="submit"]').click();
  await page.locator('select[name="message"]').selectOption("Happy birthday!");
  const items = await cartOf(page);
  assert.equal(items[1].variant, "Trio");
  for (const key of [...keys.slice(1), keys[0]]) {
    await page.getByRole("link", {name: "Next theme"}).click();
    await page.locator(`body[data-storefront-design="${key}"]`).waitFor();
    await page.locator('select[name="message"]').waitFor();
    assert.equal(await page.locator('select[name="message"]').inputValue(), "Happy birthday!");
    assert.deepEqual(await cartOf(page), items);
    assert.equal(await page.getByRole("link", {name: "Shopping cart, 3 items"}).isVisible(), true);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  }
  assert.equal(submitted.length, 0);
  assertClean();
});

test("each demo design keeps the menu, cart and fictional checkout usable on phones", options, async t => {
  for (const demoTheme of Object.keys(rendered.designs)) {
    await t.test(demoTheme, async t => {
      const {page, submitted, assertClean} = await fixture(t, {
        design: "demo", demoTheme, viewport: {width: 390, height: 844},
      });
      assert.equal(await page.locator("body").getAttribute("data-storefront-design"), demoTheme);
      assert.equal(await page.getByRole("link", {name: "Shopping cart, 2 items"}).isVisible(), true);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
      await page.getByRole("button", {name: "Menu", exact: true}).click();
      await page.getByRole("navigation", {name: "Shop by occasion"}).waitFor();
      await page.keyboard.press("Escape");
      await page.getByRole("button", {name: "Search", exact: true}).click();
      await page.getByRole("searchbox", {name: "Search the shop"}).waitFor();
      await page.keyboard.press("Escape");
      await page.getByRole("button", {name: "Place demo order"}).click();
      await page.getByRole("link", {name: "Review in the demo POS"}).waitFor();
      assert.equal(submitted.length, 1);
      assert.equal(submitted[0].generation, "fixture");
      assert.equal(await cartOf(page), null);
      assertClean();
    });
  }
});

test("holiday banner separates the status, dates and ordering message on desktop and phones", options, async t => {
  const {page, assertClean} = await fixture(t, {design: "holiday"});
  const banner = page.getByRole("note").filter({hasText: "Christmas Eve and Christmas Day"});
  assert.equal(await banner.locator(".flower-notice-status").innerText(), "CLOSED");
  assert.deepEqual(await banner.locator("time").allTextContents(), ["Thu, Dec 24", "Fri, Dec 25"]);
  for (const width of [1280, 390, 320]) {
    await page.setViewportSize({width, height: 844});
    const dates = await banner.locator(".flower-notice-dates").boundingBox();
    const message = await banner.getByText("Order online for another available date.").boundingBox();
    assert.ok(width > 900 ? message.x >= dates.x + dates.width : message.y >= dates.y + dates.height);
    assert.ok(await banner.evaluate(el => el.scrollWidth <= el.clientWidth));
    await screenshot(page, `holiday-${width}.png`);
  }
  assertClean();
});

test("holiday dates, shop countdown and separate required policies on mobile", options, async t => {
  const cutoff = Date.parse("2026-12-24T14:00:00-05:00") / 1000;
  const hours = ["both","09:00","17:00"];
  const schedules = {42:{today:"2026-12-24", now:cutoff-7200, zone:"America/New_York",
    calendar:{"2026-12-24":hours,"2026-12-28":hours}, cutoff, delivery_until:cutoff,
    pickup_until:cutoff+3600, lead:60, timer:true, affected:["roses"], substitution_text:"Substitutions may apply.",
    same_text:"We will try today.", fallback:"Monday, December 28"}};
  const f = await fixture(t, {schedules, viewport:{width:390,height:830}, design:"virginia-heritage"});
  const {page}=f, checkout=page.locator("[data-storefront-checkout]");
  const day = value => checkout.locator(".flower-days button").filter({hasText:new RegExp("^"+value+"$")});
  assert.ok(await day(25).isDisabled());
  await day(24).click();
  await checkout.locator("[name=fulfillment]").selectOption("delivery");
  for (const [name,value] of Object.entries({name:"Test Buyer",phone:"8045550101",email:"buyer@example.test",
    billing_street:"14 Flower Lane",billing_city:"Sample",billing_state:"VA",billing_postal:"23181",
    recipient:"Test Person",recipient_phone:"8045550102",recipient_street:"18 Garden Road",
    recipient_city:"Sample",recipient_state:"VA",recipient_postal:"23181"})){
    await checkout.locator('[name="'+name+'"]').fill(value);
  }
  await waitForTotal(page,15067);
  assert.match(await checkout.locator("[data-schedule-message]").innerText(),/2:00 PM/);
  const boxes=checkout.locator("[data-order-ack] input"),submit=checkout.locator('button[type="submit"]');
  assert.equal(await boxes.count(),2);
  await boxes.first().check();
  assert.ok(await submit.isDisabled());
  await boxes.last().check();
  await submit.click();
  const body=await page.evaluate(()=>checkoutTest.payments[0]);
  assert.equal(body.acknowledgments.substitution.checked,true);
  assert.match(body.acknowledgments.same_day.text,/Monday, December 28/);
  await day(28).click();
  assert.equal(await boxes.count(),1);
  assert.ok(!(await boxes.first().isChecked()));
  assert.ok(await submit.isDisabled());
  f.assertClean();
});

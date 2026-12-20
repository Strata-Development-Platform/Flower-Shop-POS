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
from app import storefront_pages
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
print(json.dumps({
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

async function fixture(t, {design = "garden", cart = legacyCart, pending = false,
  viewport = {width: 1440, height: 900}} = {}) {
  const context = await browser.newContext({viewport});
  t.after(() => context.close());
  const estimates = [], unexpected = [], errors = [];
  let holdNext;
  await context.addInitScript(({cart, pending}) => {
    sessionStorage.setItem("flower-shop-cart", JSON.stringify(cart));
    const state = window.checkoutTest = {pending, payments: [], recoveries: 0, holdPayment: false};
    window.POSStorefrontPayment = Object.freeze({
      context: async () => ({enabled: true, sandbox: true, site: "fixture-uat", locations: [{id: 42, name: "Test shop"}]}),
      getPending: () => state.pending ? {request_key: "fixture-payment"} : null,
      recover: async () => { state.recoveries++; state.pending = false; return {released: true}; },
      pay: async body => {
        state.payments.push(body);
        if (state.holdPayment) return new Promise(resolve => { state.releasePayment = () => resolve({cancelled: true}); });
        return {cancelled: true};
      },
    });
  }, {cart, pending});
  await context.route("**/*", async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.origin !== origin) {
      unexpected.push(request.url());
      return route.abort();
    }
    const send = (contentType, body, status = 200) => route.fulfill({status, contentType, body});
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
  if (pending) {
    await page.waitForFunction(() => document.querySelector('[data-storefront-checkout] button[type="submit"]')?.textContent === "Check original payment");
  } else {
    await page.waitForFunction(() => !document.querySelector('[data-storefront-checkout] button[type="submit"]')?.disabled);
  }
  return {page, estimates, pauseNextEstimate: () => new Promise(resolve => { holdNext = resolve; }),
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

// The browser job uses Jinja2 only. Test the sample database and staff queue in test_demo_storefront.py.
function renderDemoPages() {
  const code = `
import json
from pathlib import Path
from jinja2 import Environment, StrictUndefined
from app import storefront_pages as shop

template = Environment(autoescape=True, undefined=StrictUndefined).from_string(
    Path("app/templates/demo-storefront.html").read_text(encoding="utf-8"))
names = dict(roses="Garden Roses", bouquet="Seasonal Bouquet", plant="Green Plant", sympathy="Peaceful Whites",
             centerpiece="Wedding Centerpiece", ribbon="Satin Ribbon")
products = {slug:dict(slug=slug, title=name, description=name, availability="available", sizes=[], order_url="",
                     price_cents=1000 if slug == "ribbon" else 6000, addon_products=["ribbon"])
            for slug, name in names.items()}
pages = {}
for url, section in [("/", "home"), ("/catalog/", "catalog"), ("/products/bouquet/", "bouquet"), ("/checkout/", "checkout")]:
    item = products.get(section)
    action = shop.shop_action(dict(order_url="", phone="", email=""), item, False, products.values()) if item else ""
    pages[url] = template.render(section=section, products=products, item=item, action=action, price=shop.price,
        today="2026-12-20", last_day="2027-12-20", contacts=dict(name="Demo", recipient="Sample", address="Example"),
        occasions=["Birthday"], messages=["Happy birthday!"])
print(json.dumps(pages))
`;
  return JSON.parse(execFileSync(process.env.POS_TEST_PYTHON || "python3", ["-c", code], {cwd:root, encoding:"utf8"}));
}

test("demo themes wrap, persist through shopping and preserve the cart and checkout", options, async t => {
  const origin = "https://demo-shop.stratadevplatform.com";
  const page = await browser.newPage();
  t.after(() => page.close());
  const pages = renderDemoPages(), orders = [], errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", route => {
    const request = route.request(), url = new URL(request.url()), key = url.pathname;
    if (url.origin === origin) {
      if (pages[key]) return route.fulfill({body:pages[key], contentType:"text/html"});
      if (key.startsWith("/static/")) return route.fulfill({path:path.join(root, "app", key)});
      if (key === "/checkout/demo/estimate") {
        const data = request.postDataJSON();
        const subtotal = data.items.reduce((n, row) => n + row.quantity * row.unit_cents, 0);
        const tax = Math.round(subtotal * .07), delivery = data.fulfillment === "delivery" ? 800 : 0;
        return route.fulfill({json:{subtotal_cents:subtotal, delivery_cents:delivery, tax_cents:tax, amount_cents:subtotal+tax+delivery}});
      }
      if (key === "/checkout/demo/order") {
        orders.push(request.postDataJSON());
        return route.fulfill({json:{reference:"123456ABCDEF", amount_cents:7220}});
      }
    }
    errors.push(request.url());
    return route.abort();
  });

  const button = name => page.getByRole("button", {name});
  const theme = () => page.locator("#theme").innerText();
  const checkWidth = async label => {
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    assert.equal(overflow, 0, label + " overflows by " + overflow + "px");
    await screenshot(page, "demo-" + label + ".png", {fullPage:true});
  };
  await page.goto(origin + "/");
  assert.equal(await theme(), "Garden Light");
  await button("Previous theme").click();
  assert.equal(await theme(), "Main Street");
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({width, height:820});
    for (const name of ["Garden Light", "Petal Pop", "Velvet", "The Flower Counter", "Main Street"]) {
      await button("Next theme").click();
      assert.equal(await theme(), name);
      assert.equal(await page.locator("h1:visible").count(), 1);
      assert.ok(await page.locator("[data-home]:visible image").first().getAttribute("href"));
      await checkWidth(width + "-" + name.replaceAll(" ", "-"));
    }
  }
  await page.setViewportSize({width:360, height:760});
  await page.getByRole("link", {name:"Search flowers"}).click();
  await page.getByRole("searchbox").fill("seasonal");
  assert.equal(await page.locator("#products .tile:visible").count(), 1);
  await page.getByRole("link", {name:/Seasonal Bouquet/}).click();
  assert.equal(await theme(), "Main Street");
  await page.getByLabel(/Satin Ribbon/).check();
  await button("Add to cart").click();
  await button("Next theme").click();
  assert.ok(await page.getByRole("link", {name:"Shopping cart, 2 items"}).isVisible());
  await checkWidth("product");
  await page.getByRole("link", {name:"View cart"}).click();
  assert.equal(await theme(), "Garden Light");
  await page.getByText("$74.90", {exact:true}).waitFor();
  await button("Remove Satin Ribbon").click();
  await page.getByText("$64.20", {exact:true}).waitFor();
  await page.getByLabel("Method").selectOption("delivery");
  await page.getByText("$72.20", {exact:true}).waitFor();
  await button("Next theme").click();
  assert.equal(await page.getByLabel("Method").inputValue(), "delivery");
  assert.equal(await page.locator('input[type="email"],input[type="tel"],iframe').count(), 0);
  await checkWidth("checkout");
  await button("Send demo order to POS").click();
  await page.getByText(/123456ABCDEF/).waitFor();
  assert.equal(await page.getByRole("link", {name:"Review in POS"}).getAttribute("href"), "/pos?notification=web-orders");
  assert.equal(orders.length, 1);
  assert.match(orders[0].request_key, /^[a-f0-9]{32}$/);
  assert.equal(orders[0].amount_cents, 7220);
  assert.equal(orders[0].items[0].product, "bouquet");
  await page.reload();
  assert.ok(await page.getByText("Your cart is empty.").isVisible());
  assert.deepEqual(errors, []);
});

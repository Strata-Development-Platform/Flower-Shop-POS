const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync("app/static/storefront-cart.js", "utf8");

class Element {
  constructor() {
    this.children = [];
    this.disabled = false;
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  after(element) { this.next = element; }
}

test("selected add-ons are added with the arrangement and its quantity", () => {
  const storage = new Map();
  const sessionStorage = {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value)};
  const message = new Element();
  const form = {dataset: {product: "roses", name: "Roses"},
    elements: {size: {selectedOptions: [{value: "-1", dataset: {variant: "", cents: "5000"}}]}, quantity: {value: "2"}},
    querySelector: () => message,
    querySelectorAll: () => [{dataset: {product: "balloon", name: "Balloon", cents: "500"}}]};
  vm.runInNewContext(source, {sessionStorage, document: {querySelector: () => null,
    querySelectorAll: () => [form], createElement: () => new Element()}});
  form.onsubmit({preventDefault() {}});
  const cart = JSON.parse(storage.get("flower-shop-cart"));
  assert.equal(cart.length, 2);
  assert.equal(cart[1].product, "balloon");
  assert.equal(cart[1].quantity, 2);
  assert.equal(cart[1].unit_cents, 500);
});

test("adding a product saves its quantity and links to checkout", async () => {
  const storage = new Map();
  const sessionStorage = {
    getItem: key => storage.get(key),
    setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key),
  };
  const message = new Element();
  const product = {
    dataset: {product:"garden-vase", name:"Garden vase"},
    elements: {size:{selectedOptions:[{value:"0", dataset:{variant:"Deluxe", cents:"6500"}}]},
      quantity:{value:"2"}},
    querySelector: () => message,
  };
  const event = {preventDefault() {}};
  vm.runInNewContext(source, {sessionStorage, document: {
    querySelector: () => null, querySelectorAll: () => [product], createElement: () => new Element(),
  }});
  product.onsubmit(event);
  assert.equal(message.textContent, "Added to your cart.");
  assert.equal(JSON.parse(storage.get("flower-shop-cart"))[0].quantity, 2);

  assert.equal(message.children.at(-1).href, "/checkout/");
});

test("catalog combines SKU, parent collection, size price and availability, then resets", () => {
  const controls = {
    "input[type=search]": {value:"", focus() {}}, select:{value:""}, "[data-min]":{value:""},
    "[data-max]":{value:""}, "input[type=checkbox]":{checked:false}, button:{}, "[role=status]":{},
  };
  let update;
  const filter = {hidden:true, querySelector:s => controls[s], addEventListener:(_, fn) => { update = fn; }};
  const cards = ["available", "sold-out"].map(status => ({
    dataset:{words:"Garden roses KW-10", groups:'["parent","child"]', prices:"[5000,7500]", status},
  }));
  vm.runInNewContext(source, {URLSearchParams, window:{location:{search:"?q=No+match"}}, document:{
    querySelector:s => s === "[data-catalog-filter]" ? filter : null,
    querySelectorAll:s => s === ".product-grid .product-card" ? cards : [],
  }});
  assert.equal(filter.hidden, false);
  assert.equal(controls["input[type=search]"].value, "No match");
  assert.deepEqual(cards.map(c => c.hidden), [true, true]);
  controls["input[type=search]"].value = "kw-10 ROSES";
  controls.select.value = "parent";
  controls["[data-min]"].value = "75";
  controls["[data-max]"].value = "75";
  controls["input[type=checkbox]"].checked = true;
  update();
  assert.deepEqual(cards.map(c => c.hidden), [false, true]);
  controls["[data-min]"].value = "76";
  update();
  assert.match(controls["[role=status]"].textContent, /exceeds/);
  controls.button.onclick();
  assert.deepEqual(cards.map(c => c.hidden), [false, false]);
});

test("contact and newsletter forms submit independently on the same page", async () => {
  const sent = [];
  function form(kind) {
    const status = {}, button = {}, fieldset = {};
    return {dataset:{visitor:kind}, action:"/website-visitor/"+kind, elements:{}, status,
      closest:()=>({querySelector:()=>status}), querySelector:s=>s==="button"?button:fieldset,
      reset(){}, values:[["email","reader@example.test"],["consent","subscribe"]]};
  }
  const contact = form("contact"), newsletter = form("newsletter");
  vm.runInNewContext(source, {
    document:{querySelector:()=>null,querySelectorAll:s=>s==="form[data-visitor]"?[contact,newsletter]:[]},
    FormData:class {constructor(f){return f.values;}},
    fetch:async (target,options)=>{
      sent.push([target,JSON.parse(options.body)]);
      return {ok:true,json:async()=>({message:"Received",reference:"ABC"})};
    }
  });
  await newsletter.onsubmit({preventDefault(){}});
  assert.equal(sent[0][0],"/website-visitor/newsletter");
  assert.equal(sent[0][1].consent,"subscribe");
  assert.equal(newsletter.hidden,true);
  assert.equal(contact.hidden,undefined);
  assert.match(newsletter.status.textContent,/Received/);
  await contact.onsubmit({preventDefault(){}});
  assert.equal(sent[1][0],"/website-visitor/contact");
});

function checkoutFixture({enabled = true, pending = false, locations = [{id: 2}], addons = false, storageFails = false} = {}) {
  const cart = [{product: "rose", name: "Rose", size: -1, variant: "", unit_cents: 1000, quantity: 2}];
  const storage = new Map([["flower-shop-cart", JSON.stringify(cart)]]);
  const sessionStorage = {getItem: key => storage.get(key), removeItem: key => storage.delete(key),
    setItem(key, value) { if (storageFails) throw new Error("Storage unavailable"); storage.set(key, value); }};
  const button = new Element(), status = new Element(), address = new Element();
  const cartLines = new Element(), cartTotal = new Element(), addonMessage = new Element();
  const addonSize = {selectedOptions: [{value: "1", dataset: {variant: "Trio", cents: "1500"}}]};
  const addonQuantity = {value: "1"}, addonButton = new Element();
  const addon = {dataset: {product: "balloon", name: "Balloons", checkoutAddon: ""},
    elements: Object.assign([addonSize, addonQuantity, addonButton], {size: addonSize, quantity: addonQuantity}),
    querySelector: () => addonMessage, querySelectorAll: () => []};
  const estimateFields = Object.fromEntries(["calculate-total", "estimate-delivery", "estimate-tax",
    "estimate-total", "estimate-status", "estimate-card-fee", "estimate-fee"]
    .map(name => ["[data-" + name + "]", new Element()]));
  const estimate = {querySelector: selector => estimateFields[selector]};
  estimateFields["[data-estimate-card-fee]"].querySelector = estimate.querySelector;
  const elements = {fulfillment: {value: "delivery"}, recipient: {}, recipient_phone: {}, time: {},
    location_id: {value: "", disabled: true, options: [], add(option) { this.options.push(option); },
      addEventListener(name, fn) { this[name] = fn; }}};
  const locationLabel = {hidden: true, querySelector: () => elements.location_id};
  for (const prefix of ["billing", "recipient"]) {
    for (const [key, value] of Object.entries({street: prefix + " street", unit: "", city: "Town", state: "VA", postal: "23181", country: ""})) {
      elements[prefix + "_" + key] = {value};
    }
  }
  address.addEventListener = (name, fn) => { address[name] = fn; };
  const form = {elements, reportValidity: () => true,
    querySelector: selector => ({"[data-checkout-status]": status, 'button[type="submit"]': button, "[data-web-location]": locationLabel,
      '[data-checkout-address="recipient"]': address, "[data-pickup]": new Element(), "[data-delivery]": new Element()})[selector],
    querySelectorAll: () => []};
  const calls = [], payments = [];
  let scheduled, answer;
  const payment = {getPending: () => pending, context: async () => ({enabled, locations}),
    recover: async () => { pending = false; return {reference:"ABC", confirmation:{order_number:"100-Web", amount_cents:1000}}; },
    pay: async raw => { payments.push(raw); return null; }};
  vm.runInNewContext(source, {sessionStorage, window: {POSStorefrontPayment: payment}, FormData: class extends Map { constructor() { super(); } },
    Option: class { constructor(name, value) { this.name = name; this.value = value; } },
    clearTimeout: () => { scheduled = null; }, setTimeout: fn => { scheduled = fn; return 1; }, document: {
      querySelector: selector => ({"[data-storefront-checkout]": form, "[data-cart-lines]": cartLines,
        "[data-cart-total]": cartTotal, "[data-checkout-estimate]": estimate})[selector],
      querySelectorAll: selector => addons && ["[data-storefront-add]", "[data-checkout-addon]"].includes(selector) ? [addon] : [],
      createElement: () => new Element(),
    }, fetch: (path, options) => {
      calls.push([path, JSON.parse(options.body)]);
      return new Promise(resolve => { answer = (data, ok) => resolve({ok, json: async () => data}); });
    }});
  return {elements, address, button, status, estimateFields, calls, payments, storage, locationLabel,
    addon, addonMessage, addonButton, cartLines, cartTotal,
    add: () => addon.onsubmit({preventDefault() {}}),
    tick: () => scheduled(), reply: (data, ok = true) => answer(data, ok),
    submit: () => form.onsubmit({preventDefault() {}})};
}

test("checkout add-ons invalidate the quote, merge quantities, and reach payment as normal items", async () => {
  const f = checkoutFixture({addons: true});
  await new Promise(setImmediate);
  const original = f.tick();
  f.reply({amount_cents: 2000, delivery_cents: 0, tax_cents: 0});
  await original;
  assert.equal(f.button.disabled, false);
  f.addon.elements.quantity.value = "2";
  f.add();
  assert.equal(f.button.disabled, true);
  assert.match(f.cartTotal.textContent, /\$50\.00/);
  assert.equal(f.estimateFields["[data-estimate-total]"].textContent, "—");
  f.addon.elements.quantity.value = "1";
  f.add();
  const saved = JSON.parse(f.storage.get("flower-shop-cart"));
  assert.equal(saved.length, 2);
  assert.equal(saved[0].quantity, 2);
  assert.deepEqual(saved[1], {product: "balloon", name: "Balloons", size: 1, variant: "Trio", unit_cents: 1500, quantity: 3});
  const quote = f.tick();
  assert.equal(f.calls[1][1].items[1].quantity, 3);
  assert.deepEqual(Object.keys(f.calls[1][1].items[1]), ["product", "size", "variant", "unit_cents", "quantity"]);
  f.reply({amount_cents: 7150, delivery_cents: 0, tax_cents: 650});
  await quote;
  await f.submit();
  assert.deepEqual(JSON.parse(JSON.stringify(f.payments[0].items)), f.calls[1][1].items);
  f.cartLines.children[1].children.at(-1).onclick();
  assert.equal(JSON.parse(f.storage.get("flower-shop-cart")).length, 1);
  assert.equal(f.button.disabled, true);
});

test("checkout add-ons stay locked during payment recovery and reject invalid quantities", async () => {
  const pending = checkoutFixture({addons: true, pending: true});
  await new Promise(setImmediate);
  assert.equal(pending.addonButton.disabled, true);
  pending.add();
  assert.equal(JSON.parse(pending.storage.get("flower-shop-cart")).length, 1);
  assert.deepEqual(pending.calls, []);
  const editable = checkoutFixture({addons: true});
  await new Promise(setImmediate);
  for (const quantity of ["0", "26", "1.5", "-1", "NaN"]) {
    editable.addon.elements.quantity.value = quantity;
    editable.add();
    assert.equal(JSON.parse(editable.storage.get("flower-shop-cart")).length, 1);
    assert.match(editable.addonMessage.textContent, /quantity from 1 to 25/);
  }
  editable.addon.elements.quantity.value = "25";
  editable.add();
  editable.addon.elements.quantity.value = "1";
  editable.add();
  assert.equal(JSON.parse(editable.storage.get("flower-shop-cart"))[1].quantity, 25);
  assert.match(editable.addonMessage.textContent, /25 of each selection/);
});

test("an add-on storage failure leaves the displayed and quoted cart unchanged", async () => {
  const f = checkoutFixture({addons: true, storageFails: true});
  await new Promise(setImmediate);
  f.add();
  assert.match(f.addonMessage.textContent, /could not save the cart/);
  assert.match(f.cartTotal.textContent, /\$20\.00/);
  const quote = f.tick();
  assert.equal(f.calls[0][1].items.length, 1);
  f.reply({amount_cents: 2000, delivery_cents: 0, tax_cents: 0});
  await quote;
});

test("a sole checkout store stays hidden and supplies the same ID for pricing and payment", async () => {
  const f = checkoutFixture({locations: [{id: 42, name: "East"}]});
  await new Promise(setImmediate);
  assert.equal(f.locationLabel.hidden, true);
  assert.equal(f.elements.location_id.disabled, true);
  assert.equal(f.elements.location_id.options.length, 0);
  const quote = f.tick();
  assert.equal(f.calls[0][1].location_id, "42");
  f.reply({amount_cents: 2000, delivery_cents: 0, tax_cents: 0});
  await quote;
  await f.submit();
  assert.equal(f.payments[0].location_id, "42");
});

test("no store blocks checkout and multiple stores require a choice before quoting", async () => {
  const closed = checkoutFixture({locations: []});
  const f = checkoutFixture({locations: [{id: 5, name: "East"}, {id: 9, name: "West"}]});
  await new Promise(setImmediate);
  assert.equal(closed.locationLabel.hidden, true);
  assert.equal(closed.button.disabled, true);
  assert.match(closed.status.textContent, /call the shop/);
  const select = f.elements.location_id;
  assert.equal(f.locationLabel.hidden, false);
  assert.equal(select.required, true);
  assert.equal(select.disabled, false);
  assert.deepEqual(select.options.map(row => row.value), ["", "5", "9"]);
  assert.match(f.estimateFields["[data-estimate-status]"].textContent, /Choose a store/);
  assert.equal(f.button.disabled, true);
  select.value = "9";
  select.change();
  const quote = f.tick();
  assert.equal(f.calls[0][1].location_id, "9");
  f.reply({amount_cents: 2000, delivery_cents: 0, tax_cents: 0});
  await quote;
  assert.equal(f.button.disabled, false);
  select.value = "5";
  select.change();
  assert.equal(f.button.disabled, true);
});

test("a recipient address change automatically requotes delivery and checkout uses the latest address", async () => {
  const f = checkoutFixture();
  await new Promise(setImmediate);
  const first = f.tick();
  assert.equal(f.button.disabled, true);
  f.elements.recipient_unit.value = "Unit 5";
  f.address.input();
  f.reply({delivery_cents: 0, amount_cents: 1});
  await first;
  assert.equal(f.estimateFields["[data-estimate-total]"].textContent, "—");
  const second = f.tick();
  f.reply({delivery_cents: 800, tax_cents: 175, fee_cents: 75, amount_cents: 3050, delivery_route_quote: "signed"});
  await second;
  assert.equal(f.calls[1][0], "/checkout/estimate");
  assert.equal(f.calls[1][1].address, "recipient street\nUnit 5\nTown, VA 23181");
  for (const [key, value] of Object.entries({delivery:"$8.00", tax:"$1.75", fee:"$0.75", total:"$30.50"})) {
    assert.equal(f.estimateFields["[data-estimate-" + key + "]"].textContent, value);
  }
  assert.equal(f.button.disabled, false);
  await f.submit();
  assert.equal(f.payments[0].address, f.calls[1][1].address);
  assert.equal(f.payments[0].billing_address, "billing street\nTown, VA 23181");
  assert.equal(f.payments[0].delivery_route_quote, "signed");
  f.elements.recipient_postal.value = "90210";
  f.address.change();
  const denied = f.tick();
  f.reply({error:"Please call the shop."}, false);
  await denied;
  assert.equal(f.button.disabled, true);
  assert.match(f.estimateFields["[data-estimate-status]"].textContent, /call the shop/);
  await f.submit();
  assert.equal(f.payments.length, 1);
});

test("unavailable payments show contact guidance and recovering a payment needs no new quote", async () => {
  const closed = checkoutFixture({enabled: false});
  await new Promise(setImmediate);
  await closed.submit();
  assert.equal(closed.button.disabled, true);
  assert.match(closed.status.textContent, /call the shop/);
  assert.deepEqual(closed.calls, []);
  const original = checkoutFixture({pending: true});
  await new Promise(setImmediate);
  assert.equal(original.button.textContent, "Check original payment");
  await original.submit();
  assert.match(original.status.textContent, /Payment recorded: \$10\.00\. Order 100-Web/);
  assert.equal(original.storage.has("flower-shop-cart"), false);
});

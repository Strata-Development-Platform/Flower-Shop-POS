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

test("the cart moves from the product page to checkout and retries the same request", async () => {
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

  const total = new Element(), lines = new Element(), status = new Element(), button = new Element();
  const delivery = new Element(), pickup = new Element(), fieldset = new Element();
  const form = {
    elements: {fulfillment:{value:"delivery"}, recipient:{}, recipient_phone:{}, address:{}, time:{}},
    querySelector: selector => ({
      "[data-checkout-status]":status, 'button[type="submit"]':button, "[data-pickup]":pickup, "[data-delivery]":delivery,
    })[selector],
    querySelectorAll: () => [fieldset],
  };
  const outgoing = [];
  vm.runInNewContext(source, {sessionStorage, Intl,
    document: {
      querySelector: selector => ({
        "[data-storefront-checkout]":form, "[data-cart-lines]":lines, "[data-cart-total]":total,
      })[selector],
      querySelectorAll: () => [], createElement: () => new Element(),
    },
    FormData: class { *[Symbol.iterator]() { yield ["name", "Sample Buyer"]; } },
    crypto: {randomUUID: () => "00000000-0000-4000-8000-000000000000"},
    fetch: async (path, options) => {
      outgoing.push([path, options.body]);
      if (outgoing.length === 1) throw new Error("Lost connection");
      return {ok:true,status:200,json:async () => ({reference:"000000000000"})};
    },
  });
  assert.equal(total.textContent, "Product subtotal $130.00");
  assert.equal(pickup.hidden, true);
  assert.equal(form.elements.address.required, true);
  await form.onsubmit(event);
  assert.equal(fieldset.disabled, true);
  assert.equal(button.textContent, "Retry order request");
  await form.onsubmit(event);
  assert.equal(outgoing[0][0], "/checkout/");
  assert.deepEqual(outgoing[1], outgoing[0]);
  assert.deepEqual(JSON.parse(outgoing[0][1]).items, [
    {product:"garden-vase", size:0, variant:"Deluxe", unit_cents:6500, quantity:2},
  ]);
  assert.match(status.textContent, /received request 000000000000/);
  assert.equal(button.disabled, true);
});

test("a recovered payment displays the recorded order number and amount",async()=>{
  const storage=new Map([["flower-shop-cart",JSON.stringify([{product:"rose",name:"Roses",size:0,unit_cents:1000,quantity:1}])]]);
  const sessionStorage={getItem:key=>storage.get(key),setItem:(key,value)=>storage.set(key,value),removeItem:key=>storage.delete(key)};
  const total=new Element(),lines=new Element(),status=new Element(),button=new Element(),delivery=new Element(),pickup=new Element();
  let pending=true;
  const payment={getPending:()=>pending?{}:null,context:async()=>({enabled:true}),
    recover:async()=>{pending=false;return {reference:"ABC123",confirmation:{order_number:"100-Web",amount_cents:1000}};}};
  const form={elements:{fulfillment:{value:"pickup"},recipient:{},recipient_phone:{},address:{},time:{}},
    querySelector:selector=>({"[data-checkout-status]":status,'button[type="submit"]':button,"[data-pickup]":pickup,"[data-delivery]":delivery})[selector],
    querySelectorAll:()=>[new Element()]};
  vm.runInNewContext(source,{window:{POSStorefrontPayment:payment},sessionStorage,Intl,Number,
    document:{querySelector:selector=>({"[data-storefront-checkout]":form,"[data-cart-lines]":lines,"[data-cart-total]":total})[selector],
      querySelectorAll:()=>[],createElement:()=>new Element()}});
  await button.next.onclick();
  assert.match(status.textContent,/Payment recorded: \$10\.00\. Order 100-Web/);
  assert.equal(storage.has("flower-shop-cart"),false);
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

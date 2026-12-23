"use strict";

(() => {
  for (const visitor of document.querySelectorAll("form[data-visitor]")) {
    if (!visitor.dataset?.visitor) continue;
    const region = visitor.closest(".visitor");
    const status = region.querySelector("[role=status]");
    const results = region.querySelector("[data-history]");
    const button = visitor.querySelector("button");
    const code = visitor.elements.code;
    const history = visitor.dataset.visitor === "code";
    let generation = 0;
    const clear = () => {
      generation++;
      visitor.querySelector("fieldset").disabled = false;
      button.disabled = false;
      results.replaceChildren();
      status.textContent = "";
      visitor.reset();
      visitor.hidden = false;
      if (history) {
        code.required = false;
        code.parentElement.hidden = true;
        visitor.elements.email.readOnly = false;
        button.textContent = "Email me a code";
        region.querySelector("[data-restart]")?.remove();
      }
    };
    if (history) window.addEventListener("pagehide", clear);
    visitor.onsubmit = async event => {
      event.preventDefault();
      if (button.disabled) return;
      button.disabled = true;
      status.textContent = "Please wait…";
      const current = generation;
      const verify = history && code.required;
      const target = verify ? new URL("verify", visitor.action) : visitor.action;
      const values = Object.fromEntries(new FormData(visitor));
      visitor.querySelector("fieldset").disabled = true;
      try {
        const reply = await fetch(target, {method:"POST", credentials:"omit", cache:"no-store",
          headers:{"Content-Type":"application/json"}, body:JSON.stringify(values)});
        const data = await reply.json();
        if (current !== generation) return;
        if (!reply.ok) throw new Error(data.error || "Check your details and try again.");
        status.textContent = data.message || "";
        if (!history) {
          visitor.reset();
          visitor.hidden = true;
          status.textContent += " Reference " + data.reference;
        } else if (!verify) {
          visitor.elements.email.readOnly = true;
          code.parentElement.hidden = false;
          code.required = true;
          button.textContent = "View my orders";
          const restart = document.createElement("button");
          restart.type = "button";
          restart.dataset.restart = "";
          restart.textContent = "Start over";
          restart.onclick = clear;
          region.append(restart);
        } else {
          visitor.reset();
          visitor.hidden = true;
          region.querySelector("[data-restart]").textContent = "Close order history";
          status.textContent = data.rows.length ? "Recent orders" : "No online order summaries found. Contact the shop for older orders.";
          for (const row of data.rows) {
            const entry = document.createElement("p");
            entry.textContent = row.ordered + " · " + row.reference + " · " + row.summary;
            results.append(entry);
          }
        }
      } catch (error) {
        if (current === generation) status.textContent = error.message || "Please try again or contact the shop.";
      } finally {
        if (current === generation) {
          visitor.querySelector("fieldset").disabled = false;
          button.disabled = false;
          if (history && code.required && !visitor.hidden) code.focus();
        }
      }
    };
  }

  const filter = document.querySelector("[data-catalog-filter]");
  if (filter) {
    const input = filter.querySelector("input[type=search]");
    const group = filter.querySelector("select");
    const minimum = filter.querySelector("[data-min]");
    const maximum = filter.querySelector("[data-max]");
    const available = filter.querySelector("input[type=checkbox]");
    const cards = Array.from(document.querySelectorAll(".product-grid .product-card"), card => ({
      card, words:card.dataset.words.toLowerCase(), groups:JSON.parse(card.dataset.groups),
      prices:JSON.parse(card.dataset.prices), sold:card.dataset.status === "sold-out",
    }));
    const update = () => {
      const terms = input.value.toLowerCase().trim().split(/\s+/);
      const low = minimum.value === "" ? 0 : Math.round(Number(minimum.value)*100);
      const high = maximum.value === "" ? Infinity : Math.round(Number(maximum.value)*100);
      let count = 0;
      for (const item of cards) {
        item.card.hidden = !terms.every(term => item.words.includes(term)) ||
          !!(group.value && !item.groups.includes(group.value)) || (available.checked && item.sold) ||
          !!((minimum.value || maximum.value) && !item.prices.some(price => price >= low && price <= high));
        if (!item.card.hidden) count++;
      }
      filter.querySelector("[role=status]").textContent = low > high ? "Minimum price exceeds maximum price." :
        count + (count === 1 ? " arrangement" : " arrangements");
    };
    filter.querySelector("button").onclick = () => {
      input.value = group.value = minimum.value = maximum.value = "";
      available.checked = false;
      if (typeof window !== "undefined" && window.location && window.history) {
        const url = new URL(window.location.href);
        url.searchParams.delete("q");
        window.history.replaceState(null, "", url);
      }
      update();
      input.focus();
    };
    if (typeof window !== "undefined" && window.location) {
      const query = new URLSearchParams(window.location.search).get("q");
      if (query !== null) input.value = query;
    }
    filter.hidden = false;
    filter.addEventListener("input", update);
    update();
  }

  async function checkoutLookup(path, payload, signal) {
    const response = await fetch(path, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload), signal,
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Checkout details are unavailable.");
    return result;
  }

  function installAddressSuggestions(group) {
    const inputs = group.querySelectorAll("[data-part]");
    const input = group.querySelector('[data-part="street"]');
    const options = group.querySelector("[data-address-options]");
    let session, timer, request, revision = 0;
    function clear() {
      revision++;
      clearTimeout(timer);
      request?.abort();
      options.hidden = true;
      options.replaceChildren();
    }

    async function choose(id, token) {
      input.focus();
      clear();
      const current = revision;
      session = null;
      request = new AbortController();
      try {
        const result = await checkoutLookup("/checkout/address/resolve", {id, session: token}, request.signal);
        if (current !== revision || input.disabled) return;
        for (const field of inputs) {
          const part = field.dataset.part;
          if (part === "unit" && !result.unit) continue;
          field.value = result[part] || "";
        }
        input.dispatchEvent(new Event("change", {bubbles: true}));
      } catch {
        // The original text stays editable if the lookup fails.
      }
    }

    group.addEventListener("input", event => {
      if (event.target !== input) { clear(); return; }
      clear();
      const value = input.value.trim();
      if (value.length < 3 || value.length > 200 || value.includes("\n") || !globalThis.crypto?.randomUUID) return;
      const current = revision;
      const token = session ||= crypto.randomUUID();
      timer = setTimeout(async () => {
        request = new AbortController();
        try {
          const rows = await checkoutLookup("/checkout/address/suggest", {input: value, session: token}, request.signal);
          if (current !== revision || input.disabled || !Array.isArray(rows) || !rows.length) return;
          for (const {id, label} of rows) {
            const button = document.createElement("button");
            button.type = "button";
            button.textContent = label;
            button.onclick = () => choose(id, token);
            options.append(button);
          }
          const attribution = document.createElement("small");
          attribution.translate = false;
          attribution.textContent = "Google Maps";
          options.append(attribution);
          options.hidden = false;
        } catch {
          // Manual entry remains available.
        }
      }, 300);
    });
    group.addEventListener("focusout", event => {
      if (group.contains(event.relatedTarget)) return;
      clear();
      session = null;
    });
    group.addEventListener("keydown", event => {
      if (options.hidden) return;
      if (event.key === "Escape") {
        event.preventDefault();
        input.focus();
        clear();
      } else if (event.key === "ArrowDown" && event.target === input) {
        event.preventDefault();
        options.querySelector("button")?.focus();
      }
    });
  }

  // Keep a short-lived source in this tab only. No referrer URLs or click identifiers.
  const campaignKey = "flower-shop-source";
  function campaignTags() {
    try {
      if (document.body?.dataset?.campaignTracking !== "on") return null;
      const query = new URLSearchParams(location.search);
      let source = query.get("utm_source"), medium = query.get("utm_medium");
      if (query.has("gclid")) { source = "google"; medium = "cpc"; }
      if (!source && document.referrer) {
        const host = new URL(document.referrer).hostname;
        if (host !== location.hostname && /^(www\.)?(google|bing)\.com$/.test(host)) {
          source = host.includes("google") ? "google" : "bing";
          medium = "organic";
        }
      }
      if (["google/cpc","google/maps","google/organic","bing/organic","partner/referral",
           "instagram/social","facebook/social"].includes(source + "/" + medium)) {
        const tag = query.get("utm_campaign") || "";
        const campaign = /^(brand|[a-z0-9-]{1,120}-(local|maps|delivery|partner))$/.test(tag) ? tag : "";
        sessionStorage.setItem(campaignKey, JSON.stringify({source,medium,campaign,at:Date.now()}));
      }
      const saved = JSON.parse(sessionStorage.getItem(campaignKey) || "null");
      if (saved && Date.now() - saved.at < 1800000)
        return {source:saved.source, medium:saved.medium, campaign:saved.campaign};
    } catch (_) { /* Storage is optional. */ }
    return null;
  }
  const tags = campaignTags();
  const storageKey = "flower-shop-cart";
  const checkout = document.querySelector("[data-storefront-checkout]");
  const generation = document.querySelector("[data-demo-generation]")?.dataset?.demoGeneration;
  let cart;
  try {
    if (generation && sessionStorage.getItem("demo-generation") !== generation) {
      sessionStorage.removeItem(storageKey);
      sessionStorage.removeItem("demo-web-order");
      sessionStorage.setItem("demo-generation", generation);
    }
    cart = JSON.parse(sessionStorage.getItem(storageKey) || "[]");
    if (!Array.isArray(cart)) cart = [];
  } catch {
    cart = [];
  }
  let sending = false, finished = false;
  const dollars = cents => new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"}).format(cents / 100);
  const lineKey = item => item.product + ":" + item.size;
  const badge = document.querySelector("[data-bloom-count]");
  function showCount(items) {
    if (!badge) return;
    const count = items.reduce((sum, item) => sum + (Number(item?.quantity) || 0), 0);
    badge.hidden = !count;
    badge.textContent = String(count);
    badge.parentElement.setAttribute("aria-label", "Shopping cart, " + count + (count === 1 ? " item" : " items"));
  }
  showCount(cart);
  if (badge) window.addEventListener("pageshow", event => {
    if (event.persisted) window.location.reload();
  });
  const save = (next = cart) => {
    sessionStorage.setItem(storageKey, JSON.stringify(next));
    cart = next;
    showCount(cart);
  };

  for (const form of document.querySelectorAll("[data-storefront-add]")) {
    const selectedPrice = form.querySelector("[data-selected-price]");
    if (selectedPrice && form.elements.size.addEventListener) {
      const displayPrice = () => {
        selectedPrice.textContent = form.elements.size.selectedOptions[0]?.textContent || "";
      };
      form.elements.size.addEventListener("change", displayPrice);
      window.addEventListener("pageshow", displayPrice);
      displayPrice();
    }
    form.onsubmit = event => {
      event.preventDefault();
      const message = form.querySelector("[data-cart-message]");
      if (checkout && (finished || sending || hasPayment())) return;
      const choice = form.elements.size.selectedOptions[0];
      const quantity = Number(form.elements.quantity.value);
      if (!choice || !Number.isSafeInteger(quantity) || quantity < 1 || quantity > 25) {
        message.textContent = "Choose a size and a quantity from 1 to 25.";
        return;
      }
      const item = {
        product: form.dataset.product, name: form.dataset.name, size: Number(choice.value),
        variant: choice.dataset.variant, unit_cents: Number(choice.dataset.cents),
        quantity,
      };
      const extras = [...(form.querySelectorAll?.('[data-storefront-addon]:checked') || [])].map(input => ({
        product: input.dataset.product, name: input.dataset.name, size: -1, variant: "",
        unit_cents: Number(input.dataset.cents), quantity: item.quantity,
      }));
      const next = cart.map(line => ({...line}));
      for (const addition of [item, ...extras]) {
        const same = next.find(line => lineKey(line) === lineKey(addition));
        if (same && (same.variant !== addition.variant || same.unit_cents !== addition.unit_cents)) {
          message.textContent = "This item has changed. Remove the old item from your cart before adding it again.";
          return;
        }
        if ((same?.quantity || 0) + addition.quantity > 25 || !same && next.length >= 15) {
          message.textContent = "Your cart can hold up to 15 selections and 25 of each selection.";
          return;
        }
        if (same) same.quantity += addition.quantity;
        else next.push(addition);
      }
      try {
        save(next);
        if (checkout) resetEstimate();
        message.textContent = "Added to your cart.";
        if (!checkout) {
          const link = document.createElement("a");
          link.href = "/checkout/";
          link.textContent = "View cart";
          message.append(" ", link);
        }
      } catch {
        message.textContent = "Your browser could not save the cart. Contact the shop to place this order.";
      }
    };
  }

  if (!checkout) return;
  const lines = document.querySelector("[data-cart-lines]");
  const total = document.querySelector("[data-cart-total]");
  const status = checkout.querySelector("[data-checkout-status]");
  const submit = checkout.querySelector('button[type="submit"]');
  const fields = checkout.querySelectorAll("fieldset");
  const estimate = document.querySelector("[data-checkout-estimate]");
  const estimateButton = estimate?.querySelector("[data-calculate-total]");
  const estimateStatus = estimate?.querySelector("[data-estimate-status]");
  const payment = window.POSStorefrontPayment;
  const addonForms = [...document.querySelectorAll("[data-checkout-addon]")];
  for (const photo of document.querySelectorAll(".checkout-addon-photo img")) {
    const unavailable = () => {
      photo.hidden = true;
      const placeholder = photo.parentElement.querySelector(".checkout-addon-photo-placeholder");
      if (placeholder) placeholder.hidden = false;
    };
    photo.addEventListener("error", unavailable, {once: true});
    if (photo.complete && !photo.naturalWidth) unavailable();
  }
  let productImages = {};
  try {
    const saved = JSON.parse(document.querySelector("[data-checkout-product-images]")?.textContent || "{}");
    if (saved && typeof saved === "object" && !Array.isArray(saved)) productImages = saved;
  } catch {
    // Cart details remain usable when a product image is unavailable.
  }
  let online = null, estimateRevision = 0, estimateTimer, estimating = false;
  let lastEstimateInput, quoted = false, deliveryRouteQuote = null, estimateCents;

  function addressFields(prefix) {
    return Object.fromEntries(["street", "unit", "city", "state", "postal", "country"].map(part =>
      [part, checkout.elements[prefix + "_" + part].value.trim()]));
  }

  function formatAddress(fields) {
    const locality = [[fields.city, fields.state].filter(Boolean).join(", "), fields.postal].filter(Boolean).join(" ");
    return [fields.street, fields.unit, locality, fields.country].filter(Boolean).join("\n");
  }

  function checkoutLocation() {
    const shops = online?.locations;
    if (!shops?.length) return "";
    return shops.length === 1 ? String(shops[0].id) : checkout.elements.location_id.value;
  }

  function estimateInput() {
    const {fulfillment} = checkout.elements;
    const location = checkoutLocation();
    if (!location || !cart.length || finished || hasPayment()) return null;
    const input = {fulfillment: fulfillment.value, location_id: location, items: cartItems(), address: ""};
    if (fulfillment.value === "delivery") {
      const fields = addressFields("recipient");
      if (!fields.street || !fields.city || !fields.state || !fields.postal) return null;
      input.address = formatAddress(fields);
      input.recipient_fields = fields;
    }
    return input;
  }

  const cartItems = () => cart.map(({product, size, variant, unit_cents, quantity}) =>
    ({product, size, variant, unit_cents, quantity}));

  function showEstimate(quote, message = "") {
    if (!estimate) return;
    const wireFee = estimate.querySelector("[data-estimate-wire-fee]");
    if (wireFee) {
      wireFee.hidden = !quote?.wire_out;
      if (!wireFee.hidden) wireFee.querySelector("[data-estimate-wire]").textContent = dollars(quote.wire_fee_cents || 0);
    }
    const cardFee = estimate.querySelector("[data-estimate-card-fee]");
    cardFee.hidden = !(quote?.fee_cents > 0);
    if (!cardFee.hidden) cardFee.querySelector("[data-estimate-fee]").textContent = dollars(quote.fee_cents);
    for (const [field, cents] of [["delivery", quote?.delivery_cents], ["tax", quote?.tax_cents],
                                  ["total", quote?.amount_cents]]) {
      estimate.querySelector("[data-estimate-" + field + "]").textContent =
        Number.isSafeInteger(cents) ? dollars(cents) : "—";
    }
    estimateStatus.textContent = message || (quote?.wire_out ? "Delivery will be arranged through a partner florist, subject to shop acceptance." : "");
  }

  function resetEstimate() {
    const ready = estimateInput();
    const key = JSON.stringify(ready);
    if (ready && key === lastEstimateInput) { render(); return; }
    lastEstimateInput = key;
    clearTimeout(estimateTimer);
    estimateRevision++;
    quoted = false;
    estimating = false;
    deliveryRouteQuote = null;
    let message = "";
    if (online?.locations?.length && !ready && cart.length && !hasPayment()) {
      message = checkoutLocation() ? "Enter the recipient’s street, city, state and ZIP code for delivery pricing."
        : "Choose a store to calculate your total.";
    }
    showEstimate(null, ready ? "Updating total…" : message);
    render();
    if (ready) estimateTimer = setTimeout(calculate, 500);
  }

  async function calculate() {
    clearTimeout(estimateTimer);
    const input = estimateInput();
    if (!input) return;
    const revision = ++estimateRevision;
    quoted = false;
    estimating = true;
    deliveryRouteQuote = null;
    render();
    showEstimate(null, "Calculating…");
    try {
      const result = await checkoutLookup("/checkout/estimate", input);
      if (revision !== estimateRevision) return;
      deliveryRouteQuote = result.delivery_route_quote || null;
      estimateCents = result.amount_cents;
      quoted = true;
      showEstimate(result);
    } catch (error) {
      if (revision === estimateRevision) showEstimate(null, error.message);
    } finally {
      if (revision === estimateRevision) { estimating = false; render(); }
    }
  }

  if (estimateButton) estimateButton.onclick = calculate;
  const recipientAddress = checkout.querySelector('[data-checkout-address="recipient"]');
  recipientAddress.addEventListener("input", resetEstimate);
  recipientAddress.addEventListener("change", resetEstimate);
  checkout.elements.location_id.addEventListener("change", resetEstimate);
  function hasPayment(){try{return Boolean(payment?.getPending());}catch(_){return true;}}
  function showConfirmation(result, message) {
    const panel = document.querySelector("[data-order-confirmation]");
    const entry = document.querySelector("[data-checkout-entry]");
    if (!panel || !entry) return;
    const heading = document.querySelector("#order-confirmation-heading");
    if (!heading) return;
    const description = panel.querySelector("[data-confirmation-message]");
    const details = panel.querySelector("[data-confirmation-details]");
    const print = panel.querySelector("[data-print-receipt]");
    const email = panel.querySelector("[data-email-receipt]");
    const notice = panel.querySelector("[data-receipt-status]");
    entry.hidden = true;
    // Remove the abandoned customer inputs from the visible checkout and DOM.
    checkout.reset();
    panel.hidden = false;
    heading.textContent = result.status === "refund_review" || result.status === "rejected"
      ? "Order status" : "Thank you for your order!";
    description.textContent = message;
    heading.focus();
    if (!["awaiting_acceptance", "posted"].includes(result.status) || !payment?.receipt) return;
    function add(parent, tag, text, cls) {
      const el = document.createElement(tag);
      if (text !== undefined) el.textContent = text;
      if (cls) el.className = cls;
      parent.append(el);
      return el;
    }
    notice.textContent = "Loading your receipt…";
    payment.receipt(result).then(receipt => {
      const article = add(details, "article", undefined, "customer-receipt");
      add(article, "h2", receipt.shop);
      if (result.demo) {
        add(article, "p", "Fictional order · No payment collected");
        add(details, "a", "Review in the demo POS", "button").href = "/pos?notification=web-orders";
      } else {
        add(article, "p", receipt.sandbox ? "SANDBOX TEST — no real payment collected." : "Website order receipt");
        add(article, "p", receipt.status === "awaiting_acceptance"
          ? "Payment approved — awaiting shop acceptance. The shop will reverse your payment if it declines your order."
          : "Original payment recorded. Subsequent adjustments are not reflected here.");
      }
      const info = add(article, "dl", undefined, "receipt-information");
      function field(parent, label, value) {
        if (!value) return;
        add(parent, "dt", label); add(parent, "dd", value);
      }
      field(info, "Order reference", receipt.reference);
      field(info, "POS order number", receipt.order_number);
      if (receipt.card_label) field(info, "Payment", receipt.card_label);
      field(info, "Order placed", receipt.ordered.replace("T", " "));
      field(info, "Store", receipt.location);
      field(info, "Customer", receipt.name);
      field(info, "Email", receipt.email);
      field(info, "Phone", receipt.phone);
      field(info, "Fulfillment", receipt.wire_out ? "Delivery through a partner florist" : receipt.fulfillment === "delivery" ? "Delivery" : "Pickup");
      field(info, "Requested date", receipt.date);
      if(receipt.acknowledgments){
        for(const text of Object.values(receipt.acknowledgments.policies))field(info,"Accepted policy",text);
      }
      field(info, "Requested pickup time", receipt.time);
      if (receipt.fulfillment === "delivery") {
        field(info, "Recipient", receipt.recipient);
        field(info, "Recipient phone", receipt.recipient_phone);
        field(info, "Delivery address", receipt.address);
      } else field(info, "Pickup address", receipt.shop_address);
      field(info, "Occasion", receipt.occasion);
      field(info, "Card message", receipt.message);
      field(info, "Instructions", receipt.instructions);
      add(article, "h3", "Order items");
      const table = add(article, "table", undefined, "receipt-lines");
      const head = add(add(table, "thead"), "tr");
      for (const label of ["Item / option", "Qty", "Unit price", "Amount"]) {
        const cell = add(head, "th", label); cell.scope = "col";
      }
      const body = add(table, "tbody");
      for (const item of receipt.items) {
        const row = add(body, "tr");
        add(row, "td", item.name + (item.variant ? " — " + item.variant : ""));
        add(row, "td", String(item.quantity));
        add(row, "td", dollars(item.unit_cents));
        add(row, "td", dollars(item.total_cents));
      }
      const totals = add(article, "dl", undefined, "receipt-totals");
      for (const [label, key] of [["Subtotal","subtotal_cents"],["Delivery","delivery_cents"],
        ...(receipt.wire_out ? [["Wire-Out service fee","wire_fee_cents"]] : []),
        ["Card fee","fee_cents"],["Tax","tax_cents"],[result.demo ? "Order total" : "Original card payment","amount_cents"]]) {
        field(totals, label, dollars(receipt[key] ?? 0));
      }
      add(article, "p", "Questions about your order? " + (receipt.shop_phone || "Contact the shop."));
      notice.textContent = "";
      print.disabled = false;
      print.onclick = () => {
        const copy = article.cloneNode(true);
        copy.classList.add("receipt-print-copy");
        document.body.append(copy);
        document.body.classList.add("printing-customer-receipt");
        const cleanup = () => {
          copy.remove();
          document.body.classList.remove("printing-customer-receipt");
        };
        window.addEventListener("afterprint", cleanup, {once:true});
        try { window.print(); } catch (_) { cleanup(); }
      };
      if (result.demo || !email) return;
      email.disabled = false;
      email.onclick = async () => {
        email.disabled = true;
        notice.textContent = "Sending receipt…";
        try {
          await payment.receipt(result, true);
          notice.textContent = "Receipt sent to " + receipt.email + ".";
        } catch (error) {
          notice.textContent = error.message || "Email unavailable. Print your receipt or contact the shop.";
          email.disabled = false;
        }
      };
    }).catch(error => {
      notice.textContent = (error.message || "Receipt unavailable.") + " Keep your order reference and contact the shop.";
    });
  }
  function completePayment(result){
    finished=true;cart=[];
    showCount([]);
    try{sessionStorage.removeItem(storageKey); sessionStorage.removeItem(campaignKey);}catch(_){}
    if(result.demo){
      status.textContent = "Demo order " + result.reference + " is waiting for review in Web Orders. No payment was taken.";
      showConfirmation(result, status.textContent);
      return;
    }
    if(["awaiting_acceptance","refund_review","rejected"].includes(result.status)){
      const message={
        awaiting_acceptance:"Payment approved. Your order is waiting for shop acceptance.",
        refund_review:"The shop is checking your payment return. Please contact the shop.",
        rejected:"The shop declined this order and verified the payment reversal."
      }[result.status];
      status.textContent=(result.sandbox?"Sandbox test only. No money collected. ":"")+message+
        " "+dollars(result.amount_cents)+" · Reference "+result.reference;
      showConfirmation(result, status.textContent);
      return;
    }
    const confirmation=result.confirmation;
    status.textContent=confirmation && Number.isSafeInteger(confirmation.amount_cents) && typeof confirmation.order_number==="string"
      ? (result.sandbox?"Sandbox order saved. No money collected. Test amount: ":"Payment recorded: ")+dollars(confirmation.amount_cents)+". Order "+confirmation.order_number+". Payment reference "+result.reference+"."
      : "Payment confirmed. Your order reference is "+result.reference+".";
    showConfirmation(result, status.textContent);
  }

  // The server supplies dates in shop time. Never use the shopper's local day for availability.
  const calendar = checkout.querySelector("[data-schedule-calendar]");
  const message = checkout.querySelector("[data-schedule-message]");
  const policies = checkout.querySelector("[data-order-ack]");
  let receivedAt, calendarKey, policyKey, visibleMonth, scheduleTick, requiredChecks = [];
  const ymd = day => day.toISOString().slice(0,10);
  const asDay = value => new Date(value+"T12:00:00Z");
  const dayText = (day, options) => day.toLocaleDateString("en-US",{timeZone:"UTC",...options});
  function drawCalendar(plan, selected, available) {
    const start = plan.today.slice(0,7);
    const lastDay = asDay(plan.today);
    lastDay.setUTCDate(lastDay.getUTCDate()+365);
    const end = ymd(lastDay).slice(0,7);
    if (!visibleMonth || visibleMonth<start || visibleMonth>end) visibleMonth=selected.value.slice(0,7) || start;
    const cursor = asDay(visibleMonth+"-01");
    const month = cursor.getUTCMonth();
    calendar.replaceChildren();
    const header=document.createElement("div");
    header.className="flower-month";
    for (const direction of [-1,0,1]) {
      if (!direction) {
        const heading=document.createElement("strong");
        heading.textContent=dayText(cursor,{month:"long",year:"numeric"});
        header.append(heading);
        continue;
      }
      const arrow=document.createElement("button");
      arrow.type="button";
      arrow.textContent=direction<0?"‹":"›";
      arrow.setAttribute("aria-label",direction<0?"Previous month":"Next month");
      arrow.disabled=direction<0?visibleMonth<=start:visibleMonth>=end;
      arrow.onclick=()=>{
        const next=asDay(visibleMonth+"-01");
        next.setUTCMonth(next.getUTCMonth()+direction);
        visibleMonth=ymd(next).slice(0,7);
        calendarKey=null; render();
      };
      header.append(arrow);
    }
    const grid=document.createElement("div");
    grid.className="flower-days";
    for (const name of ["Su","Mo","Tu","We","Th","Fr","Sa"]) {
      const label=document.createElement("span");label.textContent=name;grid.append(label);
    }
    for(let i=0;i<cursor.getUTCDay();i++)grid.append(document.createElement("span"));
    while(cursor.getUTCMonth()===month){
      const day=ymd(cursor);
      const button=document.createElement("button");
      button.type="button";
      button.textContent=String(cursor.getUTCDate());
      button.disabled=!available(day);
      button.setAttribute("aria-label",dayText(cursor,{dateStyle:"full"}));
      button.setAttribute("aria-pressed",String(day===selected.value));
      button.onclick=()=>{ selected.value=day; render(); };
      grid.append(button);
      cursor.setUTCDate(cursor.getUTCDate()+1);
    }
    calendar.append(header,grid);
  }

  function scheduleReady(){
    if(!policies || !calendar || !online?.schedules)return true;
    const location=checkoutLocation(), plan=online.schedules[location];
    const {date:day,time,fulfillment:method}=checkout.elements;
    const delivery=method.value==="delivery";
    const now=plan?.now+Math.floor((Date.now()-receivedAt)/1000);
    const active=Boolean(plan?.calendar);
    calendar.hidden=!active;
    checkout.querySelector("[data-date-label]").hidden=active;
    day.type=active?"hidden":"date";
    time.removeAttribute("min");time.removeAttribute("max");
    const expected=[];
    const identity=[location,method.value,cart.map(i=>[i.product,i.quantity,i.size])];
    let valid=true, note="";
    if(active){
      const today=plan.today;
      const deadline=delivery?plan.delivery_until:plan.pickup_until;
      const localMinutes=new Intl.DateTimeFormat("en-GB",{hour:"2-digit",minute:"2-digit",hourCycle:"h23",timeZone:plan.zone});
      const earliest=new Date(Math.ceil((now+60*plan.lead)/60)*60000);
      const earliestDate=new Intl.DateTimeFormat("sv-SE",{timeZone:plan.zone}).format(earliest);
      const minTime=d=>d===earliestDate?localMinutes.format(earliest):"00:00";
      const available=d=>{
        const slot=plan.calendar[d];
        return slot && (slot[0]==="both" || slot[0]===method.value) && (d!==today || now<deadline) &&
          (delivery || (d>=earliestDate && minTime(d)<slot[2]));
      };
      if(day.value && !available(day.value))day.value="";
      const key=JSON.stringify([...identity,day.value,plan.today,now>=deadline,earliestDate,localMinutes.format(earliest)]);
      if(key!==calendarKey){
        calendarKey=key;
        drawCalendar(plan,day,available);
      }
      valid=Boolean(day.value);
      note=valid?"Requested "+method.value+" · "+dayText(asDay(day.value),{dateStyle:"full"}):"Choose a "+method.value+" date. Unavailable days are crossed out.";
      if(!delivery && valid){
        const [,start,end]=plan.calendar[day.value];
        time.min=start>minTime(day.value)?start:minTime(day.value);
        const close=asDay(day.value);
        close.setUTCHours(Number(end.slice(0,2)),Number(end.slice(3))-1);
        time.max=close.toISOString().slice(11,16);
        note+=" · Pickup from "+time.min+" until "+end+" (shop time)";
      }
      if(delivery && (!day.value || day.value===today)){
        if(available(today)){
          if(plan.timer && now<plan.cutoff){
            const seconds=plan.cutoff-now;
            const remaining=[Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60]
              .map(n=>String(n).padStart(2,"0")).join(":");
            note+=" · "+remaining+" left to request same-day delivery before "+
              new Date(plan.cutoff*1000).toLocaleTimeString("en-US",{hour:"numeric",minute:"2-digit",timeZone:plan.zone,timeZoneName:"short"})+".";
          }else if(now>=plan.cutoff)note+=" · Past cutoff. Same-day requests are best effort only.";
          if(day.value===today && plan.same_text){
            if(!plan.fallback){valid=false;note="Contact the shop to check delivery availability.";}
            else expected.push(["same_day","Same-day delivery",plan.same_text+" Next available delivery day: "+plan.fallback+"."]);
          }
        }else if(plan.fallback)note+=" · Next delivery available "+plan.fallback+".";
      }
    }else{calendarKey=null;visibleMonth=null;}
    message.hidden=!note;
    message.textContent=note;
    if(plan?.substitution_text && cart.some(item=>plan.affected.includes(item.product)))
      expected.push(["substitution","Floral substitution",plan.substitution_text]);
    const key=JSON.stringify([...identity,day.value,expected]);
    if(key!==policyKey){
      policyKey=key;
      policies.hidden=!expected.length;
      policies.replaceChildren();
      const legend=document.createElement("legend");
      legend.textContent="Order acknowledgments · required";
      policies.append(legend);
      requiredChecks=expected.map(([key,title,text])=>{
        const label=document.createElement("label"), input=document.createElement("input");
        input.type="checkbox";input.required=true;input.autocomplete="off";input.checked=false;
        input.onchange=render;
        const copy=document.createElement("span"), heading=document.createElement("strong");
        heading.textContent="I accept the "+title.toLowerCase()+" policy";
        copy.append(heading,document.createElement("br"),text);
        label.append(input,copy);policies.append(label);
        return {key,text,input};
      });
    }
    return valid && requiredChecks.every(row=>row.input.checked);
  }
  function installSchedule(){
    if(!calendar || !online?.schedules)return;
    receivedAt=Date.now();
    visibleMonth=calendarKey=policyKey=null;
    checkout.elements.date.onchange=render;
    clearInterval(scheduleTick);
    scheduleTick=setInterval(()=>{
      if(finished){clearInterval(scheduleTick);return;}
      if(sending || hasPayment())return;
      const ready=scheduleReady();
      submit.disabled=!cart.length || !online?.enabled || !quoted || !ready;
    },1000);
  }

  function render() {
    lines.replaceChildren();
    if (!cart.length) {
      const empty = document.createElement("p");
      empty.textContent = finished ? "Checkout complete." : "Your cart is empty.";
      lines.append(empty);
    }
    for (const item of cart) {
      const row = document.createElement("div");
      row.className = "cart-line";
      const productImage = Object.hasOwn(productImages, item.product) ? productImages[item.product] : null;
      const validPhoto = typeof productImage?.photo === "string" && /^[a-f0-9]{32}\.(?:jpg|png|webp)$/.test(productImage.photo);
      const photo = document.createElement(validPhoto ? "img" : "span");
      photo.className = "cart-line-photo" + (validPhoto ? "" : " cart-line-photo-placeholder");
      if (validPhoto) {
        photo.src = "/assets/" + productImage.photo;
        photo.alt = productImage.photo_alt || item.name;
        photo.width = photo.height = 80;
        photo.loading = "lazy";
        photo.decoding = "async";
        photo.onerror = () => {
          const placeholder = document.createElement("span");
          placeholder.className = "cart-line-photo cart-line-photo-placeholder";
          placeholder.textContent = "No photo";
          photo.replaceWith(placeholder);
        };
      } else {
        photo.textContent = "No photo";
      }
      const label = document.createElement("span");
      label.className = "cart-line-details";
      label.textContent = `${item.quantity} × ${item.name}${item.variant ? " · " + item.variant : ""} · ${dollars(item.quantity * item.unit_cents)}`;
      const remove = document.createElement("button");
      remove.className = "cart-line-remove";
      remove.type = "button";
      remove.textContent = "Remove";
      remove.ariaLabel = "Remove " + item.name + (item.variant ? " · " + item.variant : "");
      remove.disabled = finished || sending || hasPayment();
      remove.onclick = () => {
        if (finished || sending || hasPayment()) return;
        try {
          save(cart.filter(line => lineKey(line) !== lineKey(item)));
          resetEstimate();
        } catch {
          status.textContent = "Your browser could not update the cart. Please try again.";
        }
      };
      row.append(photo, label, remove);
      lines.append(row);
    }
    total.textContent = cart.length ? "Product subtotal " + dollars(cart.reduce(
      (sum, item) => sum + item.quantity * item.unit_cents, 0)) : "";
    for (const field of fields) field.disabled = finished || sending || hasPayment();
    for (const form of addonForms) {
      for (const control of form.elements) control.disabled = finished || sending || hasPayment();
    }
    const recovering = hasPayment();
    submit.formNoValidate = recovering;
    const ready = recovering || finished || scheduleReady();
    submit.disabled = sending || finished || (!recovering && (!cart.length || !online?.enabled || !quoted || !ready));
    submit.textContent = recovering ? "Check original payment" : online?.demo ? "Place demo order" : online?.sandbox ? "Checkout (sandbox test)" : "Checkout";
    if (estimate) {
      estimate.hidden = !cart.length || finished || recovering;
      estimateButton.disabled = !estimateInput() || estimating || sending;
    }
  }

  function fulfillment() {
    const delivery = checkout.elements.fulfillment.value === "delivery";
    for (const key of ["recipient", "recipient_phone", "recipient_street", "recipient_city", "recipient_state", "recipient_postal"]) checkout.elements[key].required = delivery;
    checkout.elements.time.required = !delivery;
    checkout.querySelector("[data-delivery]").hidden = !delivery;
    checkout.querySelector("[data-pickup]").hidden = delivery;
    resetEstimate();
  }

  checkout.elements.fulfillment.onchange = fulfillment;
  checkout.onsubmit = async event => {
    event.preventDefault();
    if (sending || finished) return;
    const recovering = hasPayment();
    if (!recovering && (!online?.enabled || !quoted || !scheduleReady() || !checkout.reportValidity())) return;
    const input = recovering ? null : estimateInput();
    if (!recovering && (!input || JSON.stringify(input) !== lastEstimateInput)) { resetEstimate(); return; }
    const raw = recovering ? null : {...Object.fromEntries(new FormData(checkout)), ...input,
      billing_address: formatAddress(addressFields("billing")), delivery_route_quote: deliveryRouteQuote};
    sending=true;render();
    try{
      if(recovering){
        const result=await payment.recover();
        if(result?.reference)completePayment(result);
        else { status.textContent="Previous quote released. Review a new payment."; resetEstimate(); }
      }else{
        if (requiredChecks.length) raw.acknowledgments = Object.fromEntries(requiredChecks.map(
          ({key,text,input}) => [key,{checked:input.checked,text}]));
        if (tags) raw.campaign_tags = tags;
        const result = generation ? await payment.pay(raw, online, estimateCents) : await payment.pay(raw, online);
        if(result?.reference)completePayment(result);
        else status.textContent="Payment cancelled; no charge submitted.";
      }
    }catch(error){
      status.textContent=error.message;
      if(error.scheduleChanged && !hasPayment()){
        try {
          const fresh=await payment.context();
          online={...online,schedules:fresh.schedules||{}};
          installSchedule();
        } catch { status.textContent+=" Refresh checkout to review availability."; }
      }
    }
    finally{sending=false;render();}
  };
  fulfillment();
  if(payment)payment.context().then(value=>{
    online=value;
    installSchedule();
    if (value.address_suggestions) {
      for (const group of checkout.querySelectorAll("[data-checkout-address]")) installAddressSuggestions(group);
    }
    const label=checkout.querySelector("[data-web-location]");
    if (!hasPayment() && !finished && (!value.enabled || !value.locations?.length)) {
      status.textContent = "Online checkout is unavailable. Please call the shop.";
    }
    if(label && value.locations?.length > 1){
      const select=label.querySelector("select");
      select.add(new Option("Choose a store",""));
      for(const shop of value.locations)select.add(new Option(shop.name,String(shop.id)));
      select.required=true;select.disabled=false;label.hidden=false;
    }
    resetEstimate();
  }).catch(() => { if (!hasPayment()) status.textContent = "Checkout could not load. Refresh the page or call the shop."; });
  else status.textContent = "Online checkout is unavailable. Please call the shop.";
})();

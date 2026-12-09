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

  const storageKey = "flower-shop-cart";
  const checkout = document.querySelector("[data-storefront-checkout]");
  let cart;
  try {
    cart = JSON.parse(sessionStorage.getItem(storageKey) || "[]");
    if (!Array.isArray(cart)) cart = [];
  } catch {
    cart = [];
  }
  let pending = null, sending = false, finished = false;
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
  const save = () => {
    sessionStorage.setItem(storageKey, JSON.stringify(cart));
    showCount(cart);
  };

  for (const form of document.querySelectorAll("[data-storefront-add]")) {
    form.onsubmit = event => {
      event.preventDefault();
      const message = form.querySelector("[data-cart-message]");
      const choice = form.elements.size.selectedOptions[0];
      const item = {
        product: form.dataset.product, name: form.dataset.name, size: Number(choice.value),
        variant: choice.dataset.variant, unit_cents: Number(choice.dataset.cents),
        quantity: Number(form.elements.quantity.value),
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
      cart = next;
      try {
        save();
        message.textContent = "Added to your cart.";
        const link = document.createElement("a");
        link.href = "/checkout/";
        link.textContent = "View cart";
        message.append(" ", link);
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
  const payment=typeof window!=="undefined"?window.POSStorefrontPayment:null;
  let online=null,payButton=null;
  if(payment){
    payButton=document.createElement("button");
    payButton.type="button";payButton.hidden=true;payButton.textContent="Review and pay online";
    payButton.className="button";
    submit.after(payButton);
  }
  function hasPayment(){try{return Boolean(payment?.getPending());}catch(_){return true;}}
  function completePayment(result){
    finished=true;pending=null;cart=[];
    showCount([]);
    try{sessionStorage.removeItem(storageKey);}catch(_){}
    if(["awaiting_acceptance","refund_review","rejected"].includes(result.status)){
      const message={
        awaiting_acceptance:"Payment approved. Your order is waiting for shop acceptance.",
        refund_review:"The shop is checking your payment return. Please contact the shop.",
        rejected:"The shop declined this order and verified the payment reversal."
      }[result.status];
      status.textContent=(result.sandbox?"Sandbox test only. No money collected. ":"")+message+
        " "+dollars(result.amount_cents)+" · Reference "+result.reference;
      return;
    }
    const confirmation=result.confirmation;
    status.textContent=confirmation && Number.isSafeInteger(confirmation.amount_cents) && typeof confirmation.order_number==="string"
      ? (result.sandbox?"Sandbox order saved. No money collected. Test amount: ":"Payment recorded: ")+dollars(confirmation.amount_cents)+". Order "+confirmation.order_number+". Payment reference "+result.reference+"."
      : "Payment confirmed. Your order reference is "+result.reference+".";
  }

  function render() {
    lines.replaceChildren();
    if (!cart.length) {
      const empty = document.createElement("p");
      empty.textContent = finished ? "Order request sent." : "Your cart is empty.";
      lines.append(empty);
    }
    for (const item of cart) {
      const row = document.createElement("div");
      const label = document.createElement("span");
      label.textContent = `${item.quantity} × ${item.name}${item.variant ? " · " + item.variant : ""} · ${dollars(item.quantity * item.unit_cents)}`;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "Remove";
      remove.disabled = Boolean(pending) || finished || sending || hasPayment();
      remove.onclick = () => {
        cart = cart.filter(line => lineKey(line) !== lineKey(item));
        save();
        render();
      };
      row.append(label, remove);
      lines.append(row);
    }
    total.textContent = cart.length ? "Product subtotal " + dollars(cart.reduce(
      (sum, item) => sum + item.quantity * item.unit_cents, 0)) : "";
    for (const field of fields) field.disabled = Boolean(pending) || finished || sending || hasPayment();
    submit.disabled = !cart.length || sending || finished || hasPayment();
    if(payButton){
      payButton.hidden=!hasPayment()&&!(online?.enabled);
      payButton.disabled=sending||finished||(!hasPayment()&&(!cart.length||Boolean(pending)));
      payButton.textContent=hasPayment()?"Check original payment":online?.sandbox?"Test payment (sandbox only)":"Review and pay online";
    }
    submit.textContent = sending ? "Sending…" : pending ? "Retry order request" : "Send order request";
  }

  function fulfillment() {
    const delivery = checkout.elements.fulfillment.value === "delivery";
    for (const key of ["recipient", "recipient_phone", "address"]) checkout.elements[key].required = delivery;
    checkout.elements.time.required = !delivery;
    checkout.querySelector("[data-delivery]").hidden = !delivery;
    checkout.querySelector("[data-pickup]").hidden = delivery;
    if(payButton)render();
  }

  checkout.elements.fulfillment.onchange = fulfillment;
  checkout.onsubmit = async event => {
    event.preventDefault();
    if (sending || finished || !cart.length || hasPayment()) return;
    if (!pending) {
      const contacts = Object.fromEntries(new FormData(checkout));
      pending = {...contacts, request_key: crypto.randomUUID().replaceAll("-", ""),
        items: cart.map(({product, size, variant, unit_cents, quantity}) => ({product, size, variant, unit_cents, quantity}))};
    }
    sending = true;
    render();
    try {
      const response = await fetch("/checkout/", {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(pending),
      });
      const result = await response.json();
      if (!response.ok) {
        if (response.status < 500) pending = null;
        status.textContent = typeof result.error === "string" ? result.error : "Review your details and try again.";
      } else if (result.reference) {
        finished = true;
        pending = null;
        cart = [];
        showCount(cart);
        try { sessionStorage.removeItem(storageKey); } catch { /* The shop already has the request. */ }
        status.textContent = `The shop received request ${result.reference}. They’ll contact you to confirm your order and arrange payment.`;
      } else {
        throw new Error("Missing order reference");
      }
    } catch {
      status.textContent = "The result could not be confirmed. Retry the same request.";
    } finally {
      sending = false;
      render();
    }
  };
  if(payButton)payButton.onclick=async()=>{
    if(sending||finished)return;
    const recovering=hasPayment();
    if(!recovering&&(!online?.enabled||!checkout.reportValidity()))return;
    const raw=recovering?null:{...Object.fromEntries(new FormData(checkout)),
      items:cart.map(({product,size,variant,unit_cents,quantity})=>({product,size,variant,unit_cents,quantity}))};
    sending=true;render();
    try{
      if(recovering){
        const result=await payment.recover();
        if(result?.reference)completePayment(result);
        else status.textContent="Previous quote released. Review a new payment.";
      }else{
        const result=await payment.pay(raw,online);
        if(result?.reference)completePayment(result);
        else status.textContent="Payment cancelled; no charge submitted.";
      }
    }catch(error){status.textContent=error.message;}
    finally{sending=false;render();}
  };
  fulfillment();
  render();
  if(payment)payment.context().then(value=>{
    online=value;
    const label=checkout.querySelector("[data-web-location]");
    if(label && value.locations?.length){
      const select=label.querySelector("select");
      if(value.locations.length>1)select.add(new Option("Choose a store",""));
      for(const shop of value.locations)select.add(new Option(shop.name,String(shop.id)));
      select.required=true;select.disabled=false;label.hidden=false;
    }
    render();
  }).catch(()=>render());
})();

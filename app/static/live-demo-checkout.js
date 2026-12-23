/* The normal cart calls this adapter in disposable demo shops only. No payment SDK. */
"use strict";
window.POSStorefrontPayment = (() => {
  const form = document.querySelector("[data-storefront-checkout]");
  const fields = ["fulfillment", "date", "time", "occasion", "message"];
  const storageKey = "demo-web-order";
  let generation, requestKey, recipientId;

  async function context() {
    let previous;
    try { previous = JSON.parse(sessionStorage.getItem(storageKey)); } catch {}
    const current = document.querySelector("[data-demo-generation]")?.dataset.demoGeneration;
    const query = previous?.generation === current && Number.isInteger(previous?.recipientId)
      ? "?demo_recipient=" + previous.recipientId : "";
    const response = await fetch("/checkout/payment/context" + query, {cache:"no-store"});
    const data = await response.json();
    if (!response.ok || !data.demo) throw new Error("Demo checkout is unavailable.");
    generation = data.generation;
    recipientId = data.recipient_id;
    const controls = form.elements;
    for (const [key, value] of Object.entries(data.sample)) {
      const field = controls.namedItem(key);
      if (!field) continue;
      field.readOnly = true;
      field.autocomplete = "off";
      field.value = value;
    }
    const messages = document.createElement("select");
    messages.name = "message";
    messages.add(new Option("No message", ""));
    for (const message of data.messages) messages.add(new Option(message, message));
    controls.namedItem("message").replaceWith(messages);
    controls.date.min = controls.date.value = data.today;
    controls.time.value = "14:30";
    try {
      if (previous?.generation === generation) {
        requestKey = previous.requestKey;
        for (const name of fields) controls.namedItem(name).value = previous[name];
      } else {
        sessionStorage.removeItem(storageKey);
      }
    } catch { /* Form defaults also work without saved preferences. */ }
    controls.fulfillment.dispatchEvent(new Event("change"));
    return data;
  }

  function save() {
    if (!generation) return;
    const state = {generation, requestKey, recipientId};
    for (const name of fields) state[name] = form.elements.namedItem(name).value;
    try { sessionStorage.setItem(storageKey, JSON.stringify(state)); } catch {}
  }
  form.addEventListener("change", save);
  for (const link of document.querySelectorAll(".shop-demo .demo-arrow")) link.addEventListener("click", save);

  async function pay(order, config, amount) {
    if (!config.demo || !generation) throw new Error("Reload demo checkout.");
    requestKey ||= crypto.randomUUID().replaceAll("-", "");
    save();
    const data = {request_key:requestKey, generation, recipient_id:recipientId,
      acknowledgments:order.acknowledgments, items:order.items, location_id:order.location_id, amount_cents:amount};
    for (const field of fields) data[field] = order[field];
    const response = await fetch("/checkout/", {method:"POST", credentials:"omit",
      headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)});
    const result = await response.json();
    if (!response.ok || !result.demo || !result.reference) throw new Error(result.error || "Check Web Orders before retrying.");
    generation = null;
    try { sessionStorage.removeItem(storageKey); } catch {}
    return result;
  }

  return {context, pay, receipt:async result => result.receipt, getPending:() => null};
})();

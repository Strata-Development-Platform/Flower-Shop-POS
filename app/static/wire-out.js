/* Checkout and review controls for outbound wire orders. */
"use strict";

let wireOutIntake = null;

function wireRouteMarkup(providers, draft = null) {
  const selected = draft?.provider ?? (providers.length === 1 ? providers[0].id : "");
  return `<div class="bar">
    <label>Wire service <select data-wire-provider-select>
      ${draft ? "" : '<option value="">Record only</option>'}
      ${providers.map(p => `<option value="${esc(p.id)}" ${p.id === selected ? "selected" : ""}>
        ${esc(p.name)}${p.environment === "development" ? " · Development" : ""}</option>`).join("")}
    </select></label>
    <label data-wire-route-label>Routing method <select data-wire-route>
      <option value="">Choose routing</option>
      <option value="auto" ${draft?.routing === "auto" ? "selected" : ""}>Auto-route through provider</option>
      <option value="florist" ${draft?.routing === "florist" ? "selected" : ""}>Choose a florist</option>
    </select></label>
    <button type="button" class="secondary" data-wire-search hidden>Find florists</button></div>
    <div data-wire-florists hidden><label>Filling florist <select data-wire-florist-list></select></label></div>
    <p class="sub" data-wire-route-status role="status"></p>`;
}

function bindWireRouting(panel, address, phone, amount, changed, draft = null) {
  const provider = panel.querySelector("[data-wire-provider-select]");
  const route = panel.querySelector("[data-wire-route]");
  const search = panel.querySelector("[data-wire-search]");
  const list = panel.querySelector("[data-wire-florist-list]");
  const row = panel.querySelector("[data-wire-florists]");
  const status = panel.querySelector("[data-wire-route-status]");
  let lastAmount = 0;
  const keyFor = () => {
    const current = amount();
    if (current > 0) lastAmount = current.toFixed(2);
    return JSON.stringify([provider.value, route.value, address(), lastAmount]);
  };
  let choices = [], resultsKey = null, revision = 0;
  if (draft?.florist_id) {
    choices = [{id: draft.florist_id, name: draft.florist_name || "FSN #" + draft.florist_id}];
    // A saved selection still needs a fresh eligibility search.
    list.replaceChildren(new Option("Search to recheck " + choices[0].name, ""));
  }
  function update() {
    const manual = Boolean(provider.value) && route.value === "florist";
    panel.querySelector("[data-wire-route-label]").hidden = !provider.value;
    search.hidden = !manual;
    row.hidden = !manual || !choices.length;
  }
  function refresh() {
    if (resultsKey && resultsKey !== keyFor()) {
      ++revision;
      choices = [];
      resultsKey = null;
      list.replaceChildren();
      status.textContent = "";
      search.disabled = false;
    }
    update();
  }
  function changedAddress() { refresh(); changed(); }
  provider.onchange = route.onchange = changedAddress;
  list.onchange = changed;
  search.onclick = async () => {
    const destination = address();
    const key = keyFor(), request = ++revision;
    search.disabled = true;
    choices = [];
    resultsKey = key;
    list.replaceChildren();
    update();
    changed();
    status.textContent = "Searching FSN for the recipient delivery area…";
    try {
      const value = amount();
      if (!(value > 0)) throw new Error("Wait for a positive order total before finding florists.");
      const data = await jpost("/api/fsn/florists/search", {city: destination.city, state: destination.state,
        postal: destination.postal, amount: value > 0 ? value.toFixed(2) : ""});
      if (!panel.isConnected || request !== revision || key !== keyFor()) return;
      choices = data.rows.filter(florist => !florist.blocked);
      list.replaceChildren(new Option("Choose a florist", ""), ...choices.map(florist =>
        new Option([florist.name || "FSN #" + florist.id, florist.city, florist.state,
          florist.preferred ? "Preferred" : "", florist.phoneNumber].filter(Boolean).join(" · "), florist.id)));
      const blocked = data.rows.length - choices.length;
      status.textContent = (choices.length
        ? `${choices.length} eligible ${choices.length === 1 ? "florist" : "florists"} returned by FSN for this delivery area and order amount. Choose a florist.`
        : "No eligible florists returned by FSN for this delivery area and order amount.")
        + (blocked ? ` ${blocked} blocked ${blocked === 1 ? "florist was" : "florists were"} excluded.` : "")
        + " Final delivery availability is confirmed by FSN.";
    } catch (error) {
      if (panel.isConnected && request === revision) status.textContent = error.message;
    } finally {
      if (request === revision) {
        search.disabled = false;
        update();
        changed();
      }
    }
  };
  update();
  return {
    changedAddress,
    refresh,
    hasProvider: () => Boolean(provider.value),
    issue() {
      if (!provider.value) return "";
      if (!(amount() > 0)) return "Wait for a positive order total before routing the wire order.";
      const digits = phone().replace(/[^0-9]/g, "").replace(/^1(?=[0-9]{10}$)/, "");
      if (digits.length !== 10) return "Enter the recipient’s 10-digit phone number for Wire Out.";
      if (!route.value) return "Choose how to route the wire order.";
      if (route.value === "florist" && (resultsKey !== keyFor() || !list.value)) return "Choose a florist for the recipient.";
      const destination = address();
      if (!destination.street || !destination.city || !destination.state || !destination.postal) {
        return "Complete the recipient address for Wire Out.";
      }
      return "";
    },
    value() {
      const florist = resultsKey === keyFor() ? choices.find(item => item.id === list.value) : null;
      return {provider: provider.value, routing: route.value, address: address(), phone: phone(),
        ...(florist ? {florist_id: florist.id, florist_name: florist.name} : {})};
    }
  };
}

function wireOutSuggestion(route, unavailable = false) {
  const box = $("#wire-out-suggestion");
  if (!box || !wireOutIntake) return;
  box.hidden = !isLocalDelivery() || !(route?.out_of_area || unavailable);
  if (box.hidden) return;
  $("#wire-out-message").textContent = route?.out_of_area
    ? `This address is ${route.one_way_miles} miles from the shop. The service area is ${route.cutoff_miles} one-way miles.`
    : "Driving distance is unavailable. You can retry mileage or choose Wire Out.";
}

function wireOutOrderPanel(order) {
  const draft = order.wire_out;
  if (!draft) return "";
  const canOperate = permissions("sell") && !order.removed;
  const labels = {ready: "Ready to review", sending: "Sending to FSN", uncertain: "Needs verification", sent: "Sent"};
  return `<section class="panel" id="order-wire-out">
    <h3>Wire Out · ${esc(draft.label)}</h3>
    <p><strong>${labels[draft.state]}</strong>${draft.environment === "development" ? " · Development" : ""}
      ${draft.remote_id ? " · FSN #" + esc(draft.remote_id) : ""}${draft.remote_status ? " · " + esc(draft.remote_status) : ""}
      ${draft.completed_on ? " · FSN completion " + esc(draft.completed_on) : ""}</p>
    <p>${draft.routing === "auto" ? "Provider selects the florist" : esc(draft.florist_name || "Florist #" + draft.florist_id)}
      ${draft.charge_cents != null ? " · Provider charge " + esc(wireMoney(draft.charge_cents, draft.currency)) : ""}</p>
    ${draft.last_error ? `<p class="err">${esc(draft.last_error)}</p>` : ""}
    ${canOperate && draft.state === "ready" ? `
      ${draft.send_enabled ? "" : '<p class="sub">Live Wire-Out can be enabled in Wire Service settings after Development testing.</p>'}
      <div class="bar"><button type="button" data-wire-review>Review relay</button></div>
      <details><summary>Edit Wire-Out routing</summary>
        <p class="sub">Recipient address on the POS ticket</p><p class="fsn-multiline">${esc(order.shipping_addr_raw || "")}</p>
        <form data-wire-edit>
          <div class="intake-fields">${[["company","Company or attention"],["street","Street address"],["unit","Unit"],
            ["city","City"],["state","State or province"],["postal","ZIP or postal code"],["country","Country"]]
            .map(([key, label]) => `<label>${label}<input name="${key}" maxlength="200" value="${esc(draft.address[key])}"></label>`).join("")}
            <label>Recipient phone <input name="phone" type="tel" maxlength="80" value="${esc(draft.phone)}"></label></div>
          <div data-wire-edit-routing>${wireRouteMarkup([{id: draft.provider, name: draft.label, environment: draft.environment}], draft)}</div>
          <button type="submit">Save routing</button></form>
      </details>
      <div data-wire-preview></div>` : ""}
    ${canOperate && draft.state === "sent" ? '<button type="button" class="secondary" data-wire-refresh>Check FSN status</button>' : ""}
    ${permissions("approvals") && !order.removed && draft.state === "uncertain" ? `
      <form class="bar" data-wire-attach><label>Verified FSN order number <input name="reference" inputmode="numeric"
          maxlength="24" pattern="[0-9]+" required></label><button>Link verified order</button></form>
      <details><summary>FSN verified that the order was never sent</summary>
        <form class="bar" data-wire-recover><label>Verification notes <input name="reason" maxlength="500" required></label>
        <button>Allow a new send</button></form></details>` : ""}
    <p role="status" data-wire-order-status></p></section>`;
}

function bindWireOutOrder(order, reload) {
  const panel = $("#order-wire-out");
  if (!panel) return;
  const endpoint = "/api/order/" + order.entity_id + "/wire-out";
  const status = panel.querySelector("[data-wire-order-status]");
  const act = async (button, operation) => {
    button.disabled = true;
    status.textContent = "";
    try { await operation(); }
    catch (error) { status.textContent = error.message; }
    finally { button.disabled = false; }
  };
  const edit = panel.querySelector("[data-wire-edit]");
  if (edit) {
    const parts = ["company", "street", "unit", "city", "state", "postal", "country"];
    const address = () => Object.fromEntries(parts.map(key => [key, edit.elements[key].value.trim()]));
    const controller = bindWireRouting(edit.querySelector("[data-wire-edit-routing]"), address,
      () => edit.elements.phone.value.trim(), () => Number(order.subtotal || 0) + Number(order.pos_discount || 0)
        + Number(order.delivery_charge || 0) + Number(order.tax || 0), () => {}, order.wire_out);
    for (const key of parts) edit.elements[key].oninput = controller.changedAddress;
    edit.onsubmit = event => {
      event.preventDefault();
      void act(edit.querySelector('[type="submit"]'), async () => {
        if (controller.issue()) throw new Error(controller.issue());
        await jpost(endpoint, controller.value());
        await reload();
      });
    };
  }
  const review = panel.querySelector("[data-wire-review]");
  if (review) review.onclick = () => act(review, async () => {
    const preview = await jpost(endpoint + "/review", {});
    const target = panel.querySelector("[data-wire-preview]");
    const moneyValue = cents => esc(wireMoney(cents, preview.currency));
    target.innerHTML = `<section class="panel"><h4>Review relay before sending</h4>
      <p>${esc(preview.recipient)} · ${esc(preview.phone)} · ${esc(preview.delivery_date)}</p>
      <p class="fsn-multiline">${esc(preview.address)}</p>
      <p>Routing · ${preview.routing === "auto" ? "Provider auto-routing" : esc(preview.florist_name || "FSN #" + preview.florist_id)}</p>
      <ul>${preview.products.map(item => `<li>${esc(item.description)} · ${moneyValue(item.price_cents)}</li>`).join("")}</ul>
      ${preview.card_message ? `<p class="fsn-multiline"><strong>Card message</strong><br>${esc(preview.card_message)}</p>` : ""}
      ${preview.instructions ? `<p class="fsn-multiline"><strong>Delivery instructions</strong><br>${esc(preview.instructions)}</p>` : ""}
      <p>Product total ${moneyValue(preview.merchandise_cents)} + Delivery ${moneyValue(preview.delivery_cents)}
        + Tax ${moneyValue(preview.tax_cents)} = <strong>Amount sent to FSN ${moneyValue(preview.fill_cents)}</strong></p>
      <p>Wire service fee ${moneyValue(preview.wire_fee_cents)} · Customer total ${moneyValue(preview.customer_cents)}</p>
      <p class="sub">The provider charge appears after FSN confirms the relay.</p>
      <button type="button" data-wire-send ${order.wire_out.send_enabled ? "" : "disabled"}>
        ${preview.environment === "development" ? "Send test relay" : "Send via Flower Shop Network"}</button></section>`;
    const send = target.querySelector("[data-wire-send]");
    send.onclick = () => act(send, async () => {
      try {
        const result = await jpost(endpoint + "/send", {digest: preview.digest});
        toast("Sent to FSN · " + result.remote_id);
      } catch (error) {
        toast(error.message, false);
      }
      await reload();
    });
  });
  const refresh = panel.querySelector("[data-wire-refresh]");
  if (refresh) refresh.onclick = () => act(refresh, async () => { await jpost(endpoint + "/refresh", {}); await reload(); });
  for (const [selector, data] of [
    ["[data-wire-attach]", form => ({remote_id: form.elements.reference.value.trim()})],
    ["[data-wire-recover]", form => ({not_sent: true, reason: form.elements.reason.value.trim()})]
  ]) {
    const form = panel.querySelector(selector);
    if (form) form.onsubmit = event => {
      event.preventDefault();
      void act(form.querySelector("button"), async () => { await jpost(endpoint + "/verify", data(form)); await reload(); });
    };
  }
}

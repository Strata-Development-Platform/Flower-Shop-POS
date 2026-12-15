/* Checkout and review controls for outbound wire orders. */
"use strict";

let wireOutIntake = null;

function confirmHouseWireSend(accountName, cents) {
  if (!confirm(`Charge ${money(cents / 100)} to ${accountName}’s House Account and send this order through the selected wire service now? The account remains due until payment is collected. This does not charge a card.`)) return null;
  return {confirmed:true,account_name:accountName,cents};
}

function showWireAddressError(error, target, edit = null) {
  const details = error.details;
  if (details?.code !== "wire_out_address_mismatch" || !details.address_comparison) return false;
  const comparison = details.address_comparison;
  const fields = (comparison.fields || []).filter(field => field && ["company","street","unit","city","state","postal","country"].includes(field.key));
  target.innerHTML = `<strong>Check the recipient address before sending this Wire-Out.</strong>
    ${fields.length ? `<p>Fields to check: ${fields.map(field => esc(field.label)).join(", ")}.</p>` : ""}
    <div class="wire-address-comparison"><div><strong>Recipient address on the order</strong><p class="contact-lines">${esc(comparison.order_address || "Not recorded")}</p></div>
      <div><strong>Wire-Out address</strong><p class="contact-lines">${esc(comparison.wire_address || "Not recorded")}</p></div></div>
    <p>Both addresses must describe the same destination. Correct the Wire-Out fields, or correct the recipient address on the order first.</p>
    <button type="button" class="secondary" data-wire-address-correct>Review address fields</button>`;
  const elements = (fields.length ? fields : [{key:"street"}]).map(field => edit?.elements[field.key] || $("#f-address-" + field.key)).filter(Boolean);
  for (const element of elements) {element.classList.add("checkout-required-missing");element.setAttribute("aria-invalid","true");}
  target.querySelector('[data-wire-address-correct]').onclick = () => {
    const field = elements[0];
    if (!field) return;
    if (typeof revealRetailWorkflowField === "function") revealRetailWorkflowField(field);
    for (let parent=field.parentElement;parent;parent=parent.parentElement) if(parent.tagName==="DETAILS")parent.open=true;
    field.scrollIntoView({behavior:"smooth",block:"center"});field.focus({preventScroll:true});
  };
  return true;
}

function copyWireRecipientAddress(orderAddress, edit, controller, status) {
  const parts = savedIntakeAddress(orderAddress);
  const normalize = value => String(value || "").trim().toLowerCase().split(/[,\s]+/).filter(Boolean).join(" ");
  if (!["street","city","state","postal"].every(key=>parts[key])
      || normalize(formattedIntakeAddress(parts)) !== normalize(orderAddress)) {
    status.textContent = "The order address could not be split into fields safely. Compare the displayed recipient address and enter the Wire-Out fields manually.";
    return false;
  }
  for (const key of ["company","street","unit","city","state","postal","country"]) {
    edit.elements[key].value = parts[key] || "";
    edit.elements[key].classList.remove("checkout-required-missing");edit.elements[key].removeAttribute("aria-invalid");
  }
  controller.changedAddress();
  status.textContent = "Recipient address copied. Recheck the filling florist if prompted, then save routing.";
  return true;
}

function wireRouteMarkup(providers, draft = null) {
  const selected = draft?.provider ?? (providers.length === 1 ? providers[0].id : "");
  return `<div class="bar">
    <label>Wire service <select data-wire-provider-select>
      ${draft ? "" : '<option value="">Record only</option>'}
      ${providers.map(p => `<option value="${esc(p.id)}" data-send-enabled="${p.send_enabled === false ? "0" : "1"}" ${p.id === selected ? "selected" : ""}>
        ${esc(p.name)}${p.environment === "development" ? " · Development" : ""}</option>`).join("")}
    </select></label>
    <label data-wire-route-label>Routing method <select data-wire-route>
      <option value="auto" ${draft?.routing !== "florist" ? "selected" : ""}>Auto-route through provider</option>
      <option value="florist" ${draft?.routing === "florist" ? "selected" : ""}>Choose a florist</option>
    </select></label>
    <button type="button" class="secondary" data-wire-search hidden>Find florists</button></div>
    <div data-wire-florists hidden><p data-wire-selected>Choose a filling florist.</p><select data-wire-florist-list hidden aria-hidden="true" tabindex="-1"></select></div>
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
  let choices = [], resultsKey = null, revision = 0, picker = null, searching = false;
  let selectionNeedsRecheck = Boolean(draft?.florist_id);
  function openPicker() {
    picker?.close();
    picker = openWireFloristPicker(choices, list.value, florist => {
      if (!(amount() > 0) || resultsKey !== keyFor() || !choices.some(item => item.id === florist.id)) return;
      list.value = florist.id;
      selectedSummary(); changed();
    }, () => {picker = null;}, () => {resultsKey = null; void search.onclick();});
  }
  function selectedSummary() {
    const selected = choices.find(item => item.id === list.value);
    const summary = panel.querySelector('[data-wire-selected]');
    if (summary) summary.textContent = selected ? 'Filling florist: ' + wireFloristLabel(selected) : 'Choose a filling florist.';
  }
  if (draft?.florist_id) {
    choices = [{id: draft.florist_id, name: draft.florist_name || "FSN #" + draft.florist_id}];
    // A saved selection still needs a fresh eligibility search.
    list.replaceChildren(new Option("Search to recheck " + choices[0].name, ""));
  }
  function update() {
    selectedSummary();
    search.textContent = choices.length ? "Choose florist" : "Find florists";
    const manual = Boolean(provider.value) && route.value === "florist";
    panel.querySelector("[data-wire-route-label]").hidden = !provider.value;
    search.hidden = !manual;
    search.disabled = searching || !(amount() > 0);
    row.hidden = !manual || !choices.length;
  }
  function refresh() {
    if (!(amount() > 0)) picker?.close();
    if (resultsKey && (resultsKey !== keyFor() || searching && !(amount() > 0))) {
      selectionNeedsRecheck ||= Boolean(list.value);
      ++revision;
      picker?.close();
      choices = [];
      resultsKey = null;
      list.replaceChildren();
      status.textContent = "";
      searching = false;
    }
    selectedSummary(); update();
  }
  function changedAddress() { refresh(); changed(); }
  provider.onchange = changedAddress;
  route.onchange = () => { if (route.value === "auto") selectionNeedsRecheck = false; changedAddress(); };
  list.onchange = () => {selectedSummary();changed();};
  search.onclick = async () => {
    const value = amount();
    if (!(value > 0)) {
      status.textContent = "Wait for a positive product total and current ticket totals before finding florists.";
      update();
      return;
    }
    if (searching) return;
    const destination = address();
    const key = keyFor();
    if (resultsKey === key && choices.length) {openPicker();return;}
    const request = ++revision;
    searching = true;
    choices = [];
    resultsKey = key;
    list.replaceChildren();
    update();
    changed();
    status.textContent = "Searching FSN for the recipient delivery area…";
    openPicker();
    picker?.setStatus(status.textContent);
    try {
      const data = await jpost("/api/fsn/florists/search", {city: destination.city, state: destination.state,
        postal: destination.postal, amount: value > 0 ? value.toFixed(2) : ""});
      if (!panel.isConnected || request !== revision || !(amount() > 0) || key !== keyFor()) return;
      choices = data.rows.filter(florist => !florist.blocked);
      list.replaceChildren(new Option("Choose a florist", ""), ...choices.map(florist =>
        new Option(wireFloristLabel(florist), florist.id)));
      const blocked = data.rows.length - choices.length;
      status.textContent = (choices.length
        ? `${choices.length} eligible ${choices.length === 1 ? "florist" : "florists"} returned by FSN for this delivery area and order amount. Choose a florist.`
        : "No eligible florists returned by FSN for this delivery area and order amount.")
        + (blocked ? ` ${blocked} blocked ${blocked === 1 ? "florist was" : "florists were"} excluded.` : "")
        + " Final delivery availability is confirmed by FSN.";
      picker?.setChoices(choices);
      picker?.setStatus(status.textContent);
    } catch (error) {
      if (panel.isConnected && request === revision) {
        status.textContent = error.message; picker?.setStatus(error.message);
      }
    } finally {
      if (request === revision) {
        searching = false;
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
    missingFields() {
      const issues = [];
      if (!provider.value) return issues;
      if (provider.selectedOptions?.[0]?.dataset.sendEnabled === "0") issues.push({element: provider, message: "Enable live Wire-Out in Wire Service settings before payment"});
      if (selectionNeedsRecheck && route.value === "florist" && (resultsKey !== keyFor() || !list.value)) {
        issues.push({element: search, message: "Find and select an eligible filling florist"});
      }
      return issues;
    },
    issue() {
      if (!provider.value) return "";
      if (provider.selectedOptions?.[0]?.dataset.sendEnabled === "0") return "Enable live Wire-Out in Wire Service settings before payment.";
      if (!(amount() > 0)) return "Wait for a positive order total before routing the wire order.";
      const digits = phone().replace(/[^0-9]/g, "").replace(/^1(?=[0-9]{10}$)/, "");
      if (digits.length !== 10) return "Enter the recipient’s 10-digit phone number for Wire Out.";
      if (selectionNeedsRecheck && route.value === "florist" && (resultsKey !== keyFor() || !list.value)) return "Choose a florist for the recipient or select auto-routing.";
      const destination = address();
      if (!destination.street || !destination.city || !destination.state || !destination.postal) {
        return "Complete the recipient address for Wire Out.";
      }
      return "";
    },
    value() {
      const florist = route.value === "florist" && resultsKey === keyFor() ? choices.find(item => item.id === list.value) : null;
      return {provider: provider.value, routing: florist ? "florist" : "auto", address: address(), phone: phone(),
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
  const held = Boolean(draft.recovery_hold);
  const house = typeof draft.house_account === "boolean" ? draft.house_account : Boolean(draft.house_send_approved || order.payment_method === "house_account" || order.financial?.house_account_due_date || order.payment_method_print === "House Account");
  const webRelay = order.order_type === "Website / Wire Out";
  const freshWebRelay = webRelay && held && !draft.last_error;
  const ready = held ? (freshWebRelay ? "Awaiting reviewed relay" : "Paused for correction") : house ? (draft.house_send_approved ? "House Account charge confirmed · queued to send" : "House Account send confirmation required")
    : draft.auto_send ? (draft.fully_paid ? "Payment received · sending automatically" : "Waiting for full payment · sends automatically") : "Not sent";
  const labels = {ready, sending: "Sending to FSN", uncertain: "Needs verification", sent: "Sent"};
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
      ${freshWebRelay ? '<p class="notice">This paid storefront order requires a reviewed Wire-Out send. Confirm the recipient and filling florist before sending. It will not send automatically.</p>' : held ? '<p class="notice">FSN was checked and the earlier send was marked not received. This order is paused and will not send automatically. If you sent a replacement, use Delete order on this original ticket. To use this ticket instead, correct the routing and review the relay before sending.</p>' : house ? `<p class="notice">${draft.house_send_approved ? 'The House Account charge and Wire-Out send were confirmed. This order is queued to send through FSN; no further send action is required. The customer’s account remains due.' : 'This House Account Wire-Out has not been confirmed for sending. Use the ticket’s payment action to confirm the account charge and send, or return to editing. No customer payment is required.'}</p>` : draft.auto_send ? '<p class="notice">This order sends to FSN automatically after full payment.</p>' : ""}
      ${held && (house ? !draft.house_send_approved : !draft.fully_paid) ? `<p class="sub">${house ? "Confirm the House Account charge before reviewing the send." : "Record the full payment before reviewing the send."}</p>` : ""}
      ${(held ? (house ? draft.house_send_approved : draft.fully_paid) : !house && !draft.auto_send && draft.fully_paid) ? '<div class="bar"><button type="button" data-wire-review>Review relay</button></div>' : ""}
      ${!house || held ? `<details ${held ? "open" : ""}><summary>Edit Wire-Out routing</summary>
        <p class="sub">Recipient address on the POS ticket</p><p class="fsn-multiline">${esc(order.shipping_addr_raw || "")}</p>
        <form data-wire-edit>
          <div class="intake-fields">${[["company","Company or attention"],["street","Street address"],["unit","Unit"],
            ["city","City"],["state","State or province"],["postal","ZIP or postal code"],["country","Country"]]
            .map(([key, label]) => `<label>${label}<input name="${key}" maxlength="200" value="${esc(draft.address[key])}"></label>`).join("")}
            <label>Recipient phone <input name="phone" type="tel" maxlength="80" value="${esc(draft.phone)}"></label></div>
          <div data-wire-edit-routing>${wireRouteMarkup([{id: draft.provider, name: draft.label, environment: draft.environment}], draft)}</div>
          <button type="button" class="secondary" data-wire-copy-recipient>Use recipient address from order</button>
          <button type="submit">Save routing</button></form>
      </details>` : ""}
      ${held && permissions("approvals") ? `<details><summary>Found the original order in FSN?</summary>
        <p>Link the verified FSN number to the original submission instead of sending again.</p>
        <form class="bar" data-wire-attach><label>Verified FSN order number <input name="reference" inputmode="numeric"
          maxlength="24" pattern="[0-9]+" required></label><button>Link verified order</button></form></details>` : ""}
      <div data-wire-preview></div>` : ""}
    ${canOperate && draft.state === "sent" ? '<button type="button" class="secondary" data-wire-refresh>Check FSN status</button>' : ""}
    ${draft.cancellation_verified && draft.remote_status !== "Cancelled" ? '<p class="notice">Cancellation documented by an administrator. FSN API status is shown separately above. Review refunds using Delete order.</p>' : ""}
    ${permissions("admin") && !order.removed && !order.removal_pending && draft.state === "sent" && draft.remote_id && draft.remote_status !== "Complete" && !draft.cancellation_verified ? `
      <details><summary>FSN confirmed cancellation by phone or outside the POS</summary>
        <p>Use only after FSN confirms cancellation of this exact order and you have reviewed any provider charges. This records your verification; it does not cancel or refund anything at FSN.</p>
        <form data-wire-cancel-verify class="bar">
          <label>FSN contact or confirmation reference <input name="reference" maxlength="200" required></label>
          <label>Verification notes <input name="reason" maxlength="500" required></label>
          <label><input type="checkbox" name="confirmed" required> FSN confirmed cancellation of this order</label>
          <button type="submit">Record cancellation verification</button>
        </form></details>` : ""}
    ${permissions("approvals") && !order.removed && draft.state === "uncertain" ? `
      <form class="bar" data-wire-attach><label>Verified FSN order number <input name="reference" inputmode="numeric"
          maxlength="24" pattern="[0-9]+" required></label><button>Link verified order</button></form>
      <details><summary>FSN verified that the order was never sent</summary>
        <p>Use this only after FSN confirms it did not receive the original. The original will not send automatically after it is paused. If you sent a replacement, you can then delete this ticket.</p>
        <form class="bar" data-wire-recover><label>Verification notes <input name="reason" maxlength="500" required></label>
        <button>Pause and correct routing</button></form></details>` : ""}
    <div role="status" data-wire-order-status></div></section>`;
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
    catch (error) { if (!showWireAddressError(error, status, panel.querySelector("[data-wire-edit]"))) status.textContent = error.message; }
    finally { button.disabled = false; }
  };
  const edit = panel.querySelector("[data-wire-edit]");
  if (edit) {
    const parts = ["company", "street", "unit", "city", "state", "postal", "country"];
    const address = () => Object.fromEntries(parts.map(key => [key, edit.elements[key].value.trim()]));
    const controller = bindWireRouting(edit.querySelector("[data-wire-edit-routing]"), address,
      () => edit.elements.phone.value.trim(), () => Number(order.subtotal || 0) + Number(order.pos_discount || 0)
        + Number(order.delivery_charge || 0) + Number(order.tax || 0), () => {}, order.wire_out);
    edit.querySelector('[data-wire-copy-recipient]').onclick = () => copyWireRecipientAddress(order.shipping_addr_raw, edit, controller, status);
    for (const key of parts) edit.elements[key].oninput = () => {
      edit.elements[key].classList.remove("checkout-required-missing");edit.elements[key].removeAttribute("aria-invalid");
      controller.changedAddress();
    };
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
  const cancellation = panel.querySelector("[data-wire-cancel-verify]");
  if (cancellation) cancellation.onsubmit = event => {
    event.preventDefault();
    void act(cancellation.querySelector("button"), async () => {
      await jpost(endpoint + "/verify-cancellation", {
        remote_id: order.wire_out.remote_id, environment: order.wire_out.environment,
        reference: cancellation.elements.reference.value.trim(), reason: cancellation.elements.reason.value.trim(),
        confirmed: cancellation.elements.confirmed.checked
      });
      await reload();
    });
  };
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

function checkoutRequirements() {
  const result = [];
  const add = (id, message, invalid) => { if (invalid) result.push({element: document.getElementById(id), message}); };
  const sender = intakeSenderContact(), address = senderAddressValues();
  add("f-sender", "Sender name", !sender.name);
  add("f-sender-address-street", "Sender street address", !address.street);
  add("f-sender-phone", "Sender phone", !sender.phone);
  const mode = $("#f-fulfillment").value, wire = mode === "Wire Out" && wireOutIntake?.hasProvider();
  if (!["Taken", "Pickup"].includes(mode)) {
    add("f-recipient", wire ? "Recipient first and last name" : "Recipient name",
      !$("#f-recipient").value.trim() || wire && $("#f-recipient").value.trim().split(/\s+/).length < 2);
    add("f-address-street", "Recipient street address", !$("#f-address-street").value.trim());
    const digits = $("#f-recipient-phone").value.replace(/[^0-9]/g, "").replace(/^1(?=[0-9]{10}$)/, "");
    add("f-recipient-phone", wire ? "Recipient 10-digit phone" : "Recipient phone",
      !$("#f-recipient-phone").value.trim() || wire && digits.length !== 10);
  }
  {
    const day = $("#f-ddate").value;
    add("f-ddate", wire ? "Delivery date (today or later)" : mode === "Pickup" ? "Pickup date" : "Fulfillment date",
      !day || !$("#f-ddate").validity.valid || wire && day < businessDay());
    if (mode === "Pickup") add("f-pickup-time", "Pickup time", !$("#f-pickup-time").validity.valid);
  }
  if (wire) {
    const target = intakeAddressValues("f-address");
    add("f-address-city", "Recipient city", !target.city);
    const domestic = !target.country || /^(?:us|usa|united states(?: of america)?|ca|can|canada)$/i.test(target.country);
    add("f-address-state", "Recipient state/province", !target.state || domestic && !/^[a-z]{2}$/i.test(target.state));
    add("f-address-postal", "Recipient ZIP/postal code", !target.postal || domestic && !/^(?:\d{5}(?:-\d{4})?|[a-z]\d[a-z] ?\d[a-z]\d)$/i.test(target.postal));
    result.push(...wireOutIntake.missingFields());
  }
  add("p-method", "Payment type", !$("#p-method").value);
  const employee = $("#intake-employee");
  if (employee) add("intake-employee", "Order-taking employee", !employee.value && !employee.disabled);
  return result.filter(item => item.element);
}

function highlightCheckoutRequirements() {
  const box = $("#checkout-required-fields");
  if (!box) return [];
  for (const field of document.querySelectorAll(".checkout-required-missing")) {
    field.classList.remove("checkout-required-missing");
    field.removeAttribute("aria-invalid");
  }
  const issues = checkoutRequirements();
  const wire = $("#f-fulfillment").value === "Wire Out" && wireOutIntake?.hasProvider();
  $("#wire-auto-send-help").hidden = !wire;
  box.hidden = !issues.length;
  box.replaceChildren();
  if (!issues.length) return [];
  const title = document.createElement("strong");
  title.textContent = "Complete before recording payment";
  const list = document.createElement("ul");
  for (const {element, message} of issues) {
    element.classList.add("checkout-required-missing");
    element.setAttribute("aria-invalid", "true");
    const item = document.createElement("li"), button = document.createElement("button");
    button.type = "button";
    button.className = "text-button";
    button.textContent = message;
    button.onclick = () => {
      if (typeof revealRetailWorkflowField === "function") revealRetailWorkflowField(element);
      for (let parent = element.parentElement; parent; parent = parent.parentElement) if (parent.tagName === "DETAILS") parent.open = true;
      element.scrollIntoView({behavior: "smooth", block: "center"});
      element.focus({preventScroll: true});
    };
    item.append(button); list.append(item);
  }
  box.append(title, list);
  return issues;
}

let wireUpdateRunning = false;
async function pollWireOutUpdates() {
  if (wireUpdateRunning) return;
  wireUpdateRunning = true;
  try {
    const cells = [...document.querySelectorAll("[data-wire-status]")];
    const ids = cells.map(cell => cell.dataset.wireStatus).filter(value => /^\d+$/.test(value)).slice(0, 250);
    const data = await jget("/api/wire-out/updates?ids=" + ids.join(","));
    for (const cell of cells) {
      const status = data.statuses[cell.dataset.wireStatus];
      if (cell.isConnected && status) cell.innerHTML = wireOrderStatus({wire_out_status: status});
    }
    showWireDeliveries(data.deliveries);
  } catch {
    // A temporary connection failure must not clear an unread delivery notice.
  } finally { wireUpdateRunning = false; }
}

function showWireDeliveries(events) {
  let panel = $("#wire-delivery-notices");
  if (!events.length) { panel?.remove(); return; }
  if (!panel) {
    panel = document.createElement("aside");
    panel.id = "wire-delivery-notices";
    panel.className = "wire-delivery-notices";
    panel.setAttribute("aria-label", "FSN delivery notifications");
    panel.setAttribute("aria-live", "polite");
    document.body.append(panel);
  }
  // Preserve focused controls and avoid repeating announcements every poll.
  const key = events.map(event => event.id).join(",");
  if (panel.dataset.events === key) return;
  panel.dataset.events = key;
  panel.innerHTML = events.map(event => `<section><strong>${event.environment === "development" ? "Test FSN delivery" : "FSN order delivered"}</strong>
    <p>Ticket ${esc(event.reference)} · FSN #${esc(event.remote_id)}</p>
    <div class="bar"><button type="button" data-wire-open="${event.entity_id}" data-wire-event="${event.id}">Open ticket</button>
      <button type="button" class="secondary" data-wire-dismiss="${event.id}">Dismiss</button></div></section>`).join("");
  const dismiss = async id => {
    await jpost("/api/wire-out/updates/acknowledge", {ids: [Number(id)]});
    await pollWireOutUpdates();
  };
  for (const button of panel.querySelectorAll("[data-wire-dismiss]")) button.onclick = () => dismiss(button.dataset.wireDismiss).catch(error => toast(error.message, false));
  for (const button of panel.querySelectorAll("[data-wire-open]")) button.onclick = async () => {
    try { await dismiss(button.dataset.wireEvent); await openOrder(button.dataset.wireOpen); }
    catch (error) { toast(error.message, false); }
  };
}

function startWireOutUpdates() {
  if (!mayOpen("orders")) return;
  void pollWireOutUpdates();
  setInterval(pollWireOutUpdates, 30000);
}


function wireFloristLabel(florist) {
  return [florist.name || "FSN #" + florist.id, florist.city, florist.state,
    florist.preferred ? "Preferred" : "", florist.phoneNumber].filter(Boolean).join(" · ");
}

function openWireFloristPicker(initial, selected, choose, onClose, refresh) {
  const dialog = document.createElement("dialog");
  dialog.className = "wire-florist-picker";
  dialog.setAttribute("aria-label", "Choose receiving florist");
  dialog.innerHTML = `<div class="bar"><h2>Choose receiving florist</h2><button type="button" data-close>Close</button></div>
    <label>Filter florists<input type="search" data-filter placeholder="Name, city, state or phone" autocomplete="off" autofocus></label>
    <p data-status class="sub" role="status"></p><div data-choices class="wire-florist-choices"></div>
    <button type="button" data-refresh class="secondary">Refresh FSN results</button>`;
  const filter = dialog.querySelector('[data-filter]'), results = dialog.querySelector('[data-choices]');
  let choices = initial, closed = false;
  function draw() {
    results.replaceChildren();
    const term = filter.value.trim().toLocaleLowerCase();
    const shown = choices.filter(florist => wireFloristLabel(florist).toLocaleLowerCase().includes(term));
    for (const florist of shown) {
      const button = document.createElement('button');
      button.type = 'button'; button.textContent = wireFloristLabel(florist);
      button.setAttribute('aria-pressed', String(florist.id === selected));
      button.onclick = () => {choose(florist); dialog.close();};
      results.append(button);
    }
    if (choices.length && !shown.length) results.textContent = 'No matching florists. Clear the filter to see all results.';
  }
  dialog.addEventListener('close', () => {if (!closed) {closed = true;dialog.remove();onClose();}});
  // Native dialog cancellation handles Escape and leaves the chosen florist intact.
  dialog.querySelector('[data-close]').onclick = () => dialog.close();
  dialog.querySelector('[data-refresh]').onclick = () => {dialog.close();refresh();};
  filter.oninput = draw;
  document.body.append(dialog); draw(); dialog.showModal();
  return {close: () => dialog.close(), setChoices(value) {choices = value;draw();},
    setStatus(value) {dialog.querySelector('[data-status]').textContent = value;}};
}

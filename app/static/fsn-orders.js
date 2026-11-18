/* Incoming wire orders and provider settlement accounting. */
"use strict";

let fsnAlertState = null;
let fsnAudio = null;
let fsnPollRunning = false;

function wireMoney(cents, currency) {
  if (cents == null) return "—";
  return currency ? new Intl.NumberFormat("en-US", {style: "currency", currency}).format(cents / 100)
    : (cents / 100).toFixed(2);
}

function playFsnAlert() {
  if (!fsnAlertState?.alerts.length || fsnAudio?.state !== "running") return;
  const start = fsnAudio.currentTime;
  for (const [index, frequency] of [660, 880].entries()) {
    const time = start + index * 0.19;
    const tone = fsnAudio.createOscillator();
    const volume = fsnAudio.createGain();
    tone.frequency.value = frequency;
    volume.gain.setValueAtTime(.001, time);
    volume.gain.exponentialRampToValueAtTime(.11, time + .02);
    volume.gain.exponentialRampToValueAtTime(.001, time + .16);
    tone.connect(volume).connect(fsnAudio.destination);
    tone.start(time);
    tone.stop(time + .17);
  }
}

async function enableFsnSound() {
  try {
    fsnAudio ||= new AudioContext();
    await fsnAudio.resume();
    if (fsnAudio.state === "running") {
      $("#fsn-enable-sound").hidden = true;
      const inboxButton = $("#fsn-inbox-sound");
      if (inboxButton) inboxButton.hidden = true;
    }
  } catch {
    toast("The browser could not enable the FSN alert sound.", false);
  }
}

function displayFsnAlerts(data) {
  const previous = new Set((fsnAlertState && fsnAlertState.environment === data.environment ? fsnAlertState.alerts : [])
    .map(row => row.order_id + ":" + row.revision));
  fsnAlertState = data;
  const banner = $("#fsn-order-alert");
  $("#fsn-order-nav").hidden = !data.enabled;
  banner.hidden = !data.alerts.length;
  const count = data.alerts.length;
  const message = count === 1 ? "1 FSN order is waiting for approval"
    : (count === 100 ? "100+" : count) + " FSN orders are waiting for approval";
  const heading = $("#fsn-order-alert-message");
  const label = data.environment === "development" ? "Test inbox · " + message : message;
  if (!banner.hidden && heading.textContent !== label) heading.textContent = label;
  if (!banner.hidden && data.alerts.some(row => !previous.has(row.order_id + ":" + row.revision))) playFsnAlert();
}

async function pollFsnAlerts() {
  if (fsnPollRunning) return;
  fsnPollRunning = true;
  try {
    const inbox = state.tab === "fsn-orders" ? $("#fsn-inbox-body") : null;
    const updateDetails = inbox && !inbox.contains(document.activeElement) && !inbox.dataset.busy;
    const data = await jget("/api/fsn/inbox" + (updateDetails ? "" : "?alerts=1"));
    displayFsnAlerts(data);
    if (updateDetails && state.tab === "fsn-orders" && inbox.isConnected
        && !inbox.contains(document.activeElement) && !inbox.dataset.busy) showFsnRows(inbox, data);
  } catch {
    // Keep an outstanding alert visible until the server confirms acknowledgment.
  } finally {
    fsnPollRunning = false;
  }
}

function startFsnOrderAlerts() {
  if (!mayOpen("fsn-orders")) return;
  $("#fsn-enable-sound").onclick = async () => { await enableFsnSound(); playFsnAlert(); };
  $("#fsn-acknowledge").onclick = async event => {
    const button = event.currentTarget;
    if (!fsnAlertState?.alerts.length) return;
    const {environment, alerts} = fsnAlertState;
    button.disabled = true;
    try {
      await jpost("/api/fsn/acknowledge", {environment, alerts});
      displayFsnAlerts(await jget("/api/fsn/inbox?alerts=1"));
    } catch (error) {
      toast(error.message, false);
    } finally {
      button.disabled = false;
    }
  };
  void pollFsnAlerts();
  setInterval(pollFsnAlerts, 5000);
  setInterval(playFsnAlert, 12000);
}

const FSN_ORDER_STATES = {
  pending: "Waiting for approval", accepting: "Accepting in FSN", rejecting: "Rejecting in FSN",
  accepted: "Accepted", rejected: "Rejected", unavailable: "Removed from FSN inbox", review: "Check in FSN",
};

function fsnContact(person) {
  return [person.name, person.attention, person.address, [person.city, person.state, person.zip].filter(Boolean).join(" "),
    person.phone].filter(Boolean).map(esc).join("<br>");
}

function showFsnRows(target, data) {
  const {rows, enabled, environment, error, last_check: lastCheck} = data;
  const contentKey = JSON.stringify([rows, enabled, environment, error]);
  const check = $("#fsn-inbox-check");
  check.textContent = lastCheck ? "Last checked " + new Date(lastCheck).toLocaleString() : "";
  if (target.fsnContent === contentKey) return;
  target.fsnContent = contentKey;
  const open = new Set([...target.querySelectorAll("details[open]")].map(entry => entry.dataset.fsnOrder));
  const location = activeStaff.locations.find(loc => loc.id === activeStaff.location);
  target.innerHTML = `
    ${enabled ? (environment === "development" ? '<p class="sub">Development test orders</p>' : "")
      : '<p>Enable Flower Shop Network in Administration → Wire Services.</p>'}
    ${error ? `<p class="notice" role="alert">${esc(error)}</p>` : ""}
    ${enabled && !rows.length ? "<p>No FSN orders in this inbox.</p>" : ""}
    ${rows.map(row => {
      const order = row.details;
      const summary = [FSN_ORDER_STATES[row.state], row.confirmed_at ? "Delivery confirmed in FSN" :
        row.delivered_day ? "Delivery confirmation pending" : null].filter(Boolean).join(" · ");
      const locationName = location?.name || "";
      const acceptBlocked = row.accept_blocked || (!locationName ? "Select a location to accept this order." : "");
      return `<details class="panel fsn-incoming-order" data-fsn-order="${esc(row.order_id)}"
          ${open.has(row.order_id) || (rows.length === 1 && row.state === "pending") ? "open" : ""}>
        <summary><strong>FSN #${esc(row.order_id)}</strong> · ${esc(order.recipient.name || order.sender.name)}
          · ${esc(order.delivery_date || "Date unavailable")} · ${esc(summary)}</summary>
        <div class="fsn-order-parties"><p><strong>Sender</strong><br>${fsnContact(order.sender)}</p>
          <p><strong>Recipient</strong><br>${fsnContact(order.recipient)}</p></div>
        <ul>${order.items.map(item => `<li><strong>${esc(item.name || item.description)}</strong>
          ${item.name && item.description ? `<div class="fsn-multiline">${esc(item.description)}</div>` : ""}
          ${item.price_cents == null ? "" : `<span class="sub">${esc(wireMoney(item.price_cents, order.currency))}</span>`}</li>`).join("")}</ul>
        <p>Fill value ${esc(wireMoney(order.fill_cents, order.currency))} · Expected payout ${esc(wireMoney(order.payout_cents, order.currency))}</p>
        ${[["Occasion", order.occasion], ["Card message", order.card], ["Instructions", order.instructions],
            ["FSN resend", order.resend], ["FSN contact", order.contact_message]].filter(([, value]) => value)
          .map(([label, value]) => `<p><strong>${label}</strong><br><span class="fsn-multiline">${esc(value)}</span></p>`).join("")}
        ${row.error ? `<p class="notice">${esc(row.error)}</p>` : ""}
        ${row.state === "pending" ? `
          ${acceptBlocked ? `<p class="notice">${esc(acceptBlocked)}</p>` : ""}
          <div class="bar"><button type="button" data-fsn-accept ${acceptBlocked ? "disabled" : ""}>
            ${locationName ? "Accept at " + esc(locationName) : "Accept"}</button>
            <button type="button" class="secondary" data-fsn-show-reject>Reject</button></div>
          <form class="fsn-rejection" hidden><label>Reason for rejection
            <textarea name="reason" maxlength="500" required></textarea></label>
            <button type="submit" class="danger">Send rejection to FSN</button></form>` : ""}
        ${row.reference ? `<button type="button" class="secondary" data-fsn-local="${row.entity_id}">Open POS order ${esc(row.reference)}</button>` : ""}
      </details>`;
    }).join("")}`;
  for (const section of target.querySelectorAll("[data-fsn-order]")) {
    const row = rows.find(item => item.order_id === section.dataset.fsnOrder);
    const link = section.querySelector("[data-fsn-local]");
    if (link) link.onclick = () => openOrder(row.entity_id);
    if (row.state !== "pending") continue;
    const accept = section.querySelector("[data-fsn-accept]");
    const reveal = section.querySelector("[data-fsn-show-reject]");
    const form = section.querySelector("form");
    const submit = form.querySelector("button");
    reveal.onclick = () => { form.hidden = !form.hidden; if (!form.hidden) form.elements.reason.focus(); };
    const decide = async (action, reason) => {
      if (target.dataset.busy) return;
      target.dataset.busy = "1";
      accept.disabled = reveal.disabled = submit.disabled = true;
      try {
        await jpost("/api/fsn/inbox/" + encodeURIComponent(row.order_id) + "/decision",
          {environment, revision: row.revision, action, reason});
        await renderFsnOrders();
      } catch (error) {
        toast(error.message, false);
      } finally {
        delete target.dataset.busy;
        accept.disabled = Boolean(row.accept_blocked || !location);
        reveal.disabled = submit.disabled = false;
      }
    };
    accept.onclick = () => decide("accept");
    form.onsubmit = event => { event.preventDefault(); if (form.reportValidity()) void decide("reject", form.elements.reason.value); };
  }
}

async function renderFsnOrders() {
  const data = await jget("/api/fsn/inbox");
  if (state.tab !== "fsn-orders") return;
  displayFsnAlerts(data);
  $("#view").innerHTML = `${pageHeading("FSN orders")}
    <div class="bar"><button class="secondary" id="fsn-inbox-refresh">Refresh inbox</button>
      <button class="secondary" id="fsn-inbox-sound" ${fsnAudio?.state === "running" ? "hidden" : ""}>Enable alert sound</button>
      <span class="sub" id="fsn-inbox-check"></span></div><div id="fsn-inbox-body"></div>`;
  $("#fsn-inbox-refresh").onclick = () => renderFsnOrders().catch(error => toast(error.message, false));
  $("#fsn-inbox-sound").onclick = async () => { await enableFsnSound(); playFsnAlert(); };
  showFsnRows($("#fsn-inbox-body"), data);
}

async function renderWireLedger(environment = "production", page = 1) {
  const data = await jget("/api/accounting/wire-ledger?" + new URLSearchParams({provider: "fsn", environment, page}));
  if (state.tab !== "wire-ledger") return;
  const displays = (row, field) => esc(wireMoney(row[field], row.currency));
  const totalPages = Math.max(1, Math.ceil(data.total / data.page_size));
  $("#view").innerHTML = `${pageHeading("Wire Service ledger")}
    <section class="panel"><h2>${esc(data.label)}</h2>
      <div class="bar"><label>Environment <select id="wire-ledger-environment">
        <option value="production">Production</option><option value="development">Development</option>
      </select></label></div>
      ${data.balances.map(row => `<p><strong>${esc(row.currency || "Currency unavailable")}</strong>
        · Expected ${displays(row, "payout_cents")} · Received ${displays(row, "received_cents")}
        · Known outstanding ${displays(row, "remaining_known_cents")}
        ${row.unknown_payouts ? "· Payout unavailable on " + row.unknown_payouts + " order(s)" : ""}</p>`).join("")}
      <div class="table-scroll"><table class="grid">
        <thead><tr><th>FSN order</th><th>POS order</th><th>Fill value</th><th>Expected payout</th>
          <th>Received</th><th>Remaining</th><th>Settlements</th></tr></thead>
        <tbody>${data.rows.map(row => `<tr><td>${esc(row.order_id)}</td><td>${row.reference && mayOpen("orders")
              ? `<button type="button" class="text-button" data-wire-order="${row.entity_id}">${esc(row.reference)}</button>`
              : esc(row.reference || "—")}</td>
            <td>${displays(row, "fill_cents")}</td><td>${displays(row, "payout_cents")}</td>
            <td>${displays(row, "received_cents")}</td><td>${displays(row, "remaining_cents")}</td>
            <td><details><summary>${row.payments.length} recorded</summary>
              ${row.payments.length ? `<ul>${row.payments.map(payment =>
                `<li>${esc(payment.received_on)} · ${esc(wireMoney(payment.cents, row.currency))} · ${esc(payment.reference)}</li>`).join("")}</ul>` : ""}
              ${activeStaff.admin && row.currency ? `<form class="wire-settlement-form" data-wire-settlement="${esc(row.order_id)}">
                <label>Amount received (${esc(row.currency)}) <input name="amount" type="number" step=".01" min=".01" required></label>
                <label>Date received <input name="received_on" type="date" required></label>
                <label>Deposit reference <input name="reference" maxlength="150" required></label>
                <button type="submit">Record settlement</button>
              </form>` : ""}
            </details></td></tr>`).join("") || '<tr><td colspan="7">No accepted orders for this environment.</td></tr>'}</tbody></table></div>
      <div class="bar"><button id="wire-ledger-prev" ${page <= 1 ? "disabled" : ""}>Previous</button>
        <span>Page ${page} of ${totalPages}</span><button id="wire-ledger-next" ${page >= totalPages ? "disabled" : ""}>Next</button></div>
    </section>`;
  const refresh = (env, next) => renderWireLedger(env, next).catch(error => toast(error.message, false));
  $("#wire-ledger-environment").value = environment;
  $("#wire-ledger-environment").onchange = event => refresh(event.target.value, 1);
  $("#wire-ledger-prev").onclick = () => refresh(environment, page - 1);
  $("#wire-ledger-next").onclick = () => refresh(environment, page + 1);
  for (const link of $$("[data-wire-order]")) link.onclick = () => openOrder(Number(link.dataset.wireOrder));
  for (const form of $$("[data-wire-settlement]")) {
    const key = [...crypto.getRandomValues(new Uint8Array(16))].map(byte => byte.toString(16).padStart(2, "0")).join("");
    form.onsubmit = async event => {
      event.preventDefault();
      const button = form.querySelector("button");
      if (button.disabled || !form.reportValidity()) return;
      const values = Object.fromEntries(new FormData(form));
      button.disabled = true;
      try {
        await jpost("/api/accounting/wire-ledger/settlement", {...values, provider: "fsn", environment,
          order_id: form.dataset.wireSettlement, request_key: key});
        toast("Wire settlement recorded.");
        await renderWireLedger(environment, page);
      } catch (error) {
        toast(error.message, false);
      } finally {
        button.disabled = false;
      }
    };
  }
}

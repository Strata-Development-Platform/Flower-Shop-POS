/* Flower Shop POS — Phase 2/3 UI (vanilla JS, no build step). */
"use strict";
const $ = s => document.querySelector(s);
const $$ = s => document.querySelectorAll(s);
const esc = s => (s ?? "").toString().replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function moneyAmount(value) {
  if (typeof value === "string") {
    value = value.trim();
    if (value.startsWith("(") && value.endsWith(")")) value = "-" + value.slice(1, -1);
    value = value.replace(/[$,]/g, "").trim();
    if (!value) return null;
    value = Number(value);
  }
  return Number.isFinite(value) ? value : null;
}
function money(value) {
  const amount = moneyAmount(value);
  return amount === null ? "" : financeMoney(amount);
}
const state = { tab: "today", sort: "order", dir: "DESC", page: 1, pageSize: 50, q: "", filters: {} };
const SORT_LABELS = [["order","Order"],["customer","Customer"],["recipient","Recipient"],["status","Status"],["delivery","Fulfillment date"],
  ["created","Order date"],["type","Order type"],["total","Total"],["employee","Taken by"],["designer","Designer"]];
let orderDetailRequest = 0;
let orderWriteVersion = 0;
const STATUSES = ["Order Received","In Progress","Ready for Delivery","Out for Delivery","Taken/Delivered","Cancelled"];

/* ---------- helpers ---------- */
async function jget(url, signal) {
  const response = await fetch(url, {headers: staffLocationHeaders(), signal});
  if (response.redirected) throw new Error("Sign in again to continue.");
  const data = await response.json().catch(() => null);
  if (!response.ok || data === null) {
    const message = [data?.error, data?.detail].find(value => typeof value === "string" && value.trim());
    const error=new Error(message || "The POS could not load this data. Try again.");
    error.status=response.status;throw error;
  }
  return data;
}
async function jpost(url, body, method = "POST", signal) {
  orderWriteVersion++;
  const r = await fetch(url, {method, headers: {"Content-Type": "application/json", ...staffLocationHeaders()},
                              body: JSON.stringify(body), signal});
  if (r.redirected) throw new Error("Sign in again to continue.");
  const d = await r.json().catch(() => null);
  if (!r.ok || d === null) {
    const message = [d?.error, d?.detail].find(value => typeof value === "string" && value.trim());
    const error = new Error(message || "The POS could not save your changes. Try again.");
    error.details = d;
    error.status = r.status;
    throw error;
  }
  return d;
}
async function sendReceipt(url, kind) {
  const order = /^\/api\/order\/(-?\d+)\/receipt$/.exec(url);
  if (order && terminalPrint.hasReceipt()) {
    const result = await terminalPrint.orderReceipt(order[1], kind === "checkout");
    if (result) return result;
  }
  const result = await jpost(url, kind ? {kind} : {});
  if (!result.ok) throw new Error("Sign in again to use receipt printing.");
  return result.already_sent ? "Initial receipt was already sent." : "Receipt job submitted.";
}
function toast(msg, ok = true) {
  const t = document.createElement("div");
  t.className = "toast" + (ok ? "" : " bad");
  t.setAttribute("role", ok ? "status" : "alert");
  t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), ok ? 3200 : 6500);
}
function mapAddress(address) {
  return (address || "").split(/\r?\n/).map(line => line.trim()).filter(Boolean).join(", ");
}
function openDeliveryDirections(origin, destination) {
  if (!destination?.trim()) { toast("Enter a delivery address first.", false); return; }
  if (!origin) { toast("Set the shop address under Location settings.", false); return; }
  const url = new URL("https://www.google.com/maps/dir/");
  for (const [key, value] of Object.entries({api: "1", origin: mapAddress(origin), destination: mapAddress(destination), travelmode: "driving"})) {
    url.searchParams.set(key, value);
  }
  window.open(url.href, "_blank", "popup,width=1040,height=790,noopener,noreferrer");
}

/* ---------- navigation ---------- */
document.addEventListener("click", event => {
  const button = event.target.closest("button[data-tab]");
  if (button && WORKSPACES[button.dataset.tab]) show(button.dataset.tab);
});
$("#menu-toggle").onclick = () => setMenu($("#menu-toggle").getAttribute("aria-expanded") !== "true");
$("#menu-scrim").onclick = () => { setMenu(false); $("#menu-toggle").focus(); };

const WORKSPACE_RENDERERS = {
  today: () => renderToday(),
  orders: () => renderOrders(),
  "cod-orders": () => renderCODOrders(),
  "web-orders": () => renderWebOrders(),
  "fsn-orders": () => renderFsnOrders(),
  "fsn-florists": () => renderFsnFlorists(),
  "fsn-history": () => renderFsnHistory(),
  deliveries: () => renderDeliveries(),
  standing: () => renderStandingOrders(),
  new: () => renderNewOrder(),
  drafts: () => renderDraftOrders(),
  customers: () => renderCustomers(),
  search: () => renderGlobalSearch($("#q").value.trim()),
  billing: () => renderBilling(),
  catalog: () => renderCatalog(),
  reports: () => renderReports(),
  proposals: () => renderProposals(),
  pipeline: () => renderEventOverview(),
  "event-calendar": () => renderEventOverview(true),
  "event-galleries": () => renderWorkspacePanel("Event galleries", "gal-panel", renderGalleriesPanel),
  ledger: () => renderLedger(),
  "wire-ledger": () => renderWireLedger(),
  "ledger-tax": () => showLedgerReport("sales-tax"),
  "ledger-house": () => showLedgerReport("house-account-activity"),
  "ledger-house-invoices": () => showLedgerReport("house-account"),
  "ledger-aging": () => showLedgerReport("ar-aging"),
  "ledger-receivables": () => showLedgerReport("accounts-receivable"),
  "late-fees": () => renderLateFees(),
  "ledger-review": () => renderAccountingReview(),
  "ledger-gifts": () => renderWorkspacePanel("Gift cards", "gc-panel", renderGiftCardsPanel),
  "customer-duplicates": () => renderCustomerDuplicates(),
  settings: () => renderSettings(),
  "wire-services": () => renderWireServices(),
  "staff-admin": () => renderStaffAdmin(),
  "store-locations": () => renderStoreDirectory(),
  "branch-settings": () => renderBranchSettings(),
  production: () => renderProduction(),
  "driver-stops": () => renderDriverStops(),
  "delivery-log-admin": () => renderDeliveryLogAdmin(),
  "delivery-history": () => {
    if (typeof renderDeliveryHistory !== "function") {
      throw new Error("Delivery Log could not load. Refresh the POS to try again.");
    }
    return renderDeliveryHistory();
  },
  profile: () => renderStaffProfile(),
  collections: () => renderCollection(),
  "branch-closeout": () => renderBranchCloseout(),
  payroll: () => renderPayroll(),
  "timeclock-dashboard": () => renderTimeclockDashboard(),
  "timeclock-mine": () => renderMyTimeclock(),
};

async function show(tab) {
  if (tab === "collections" && typeof pendingCollection !== "undefined" && !pendingCollection &&
      (typeof retailWorkflowMode === "undefined" || !retailWorkflowMode) && mayOpen("ledger-receivables")) tab = "ledger-receivables";
  if (!mayOpen(tab)) return;
  if (activeIntakeDraft && !await leaveIntakeDraft()) return;
  if (state.tab === "settings" && settingsPanel === "notifications") stopOrderPreview();
  orderDetailRequest++;
  state.tab = tab;
  if (typeof refreshStandingAlerts === "function") refreshStandingAlerts();
  setWorkspace(tab);
  setMenu(false);
  const view = $("#view");
  view.innerHTML = "";
  view.focus();
  try {
    await WORKSPACE_RENDERERS[tab]?.();
  } catch (error) {
    if (state.tab === tab) {
      view.innerHTML = `<p class="err" role="alert">${esc(error.message)} <button type="button" data-tab="${esc(tab)}">Retry</button></p>`;
    }
  }
}

function showLedgerReport(type) {
  Object.assign(reportState, {type, page: 1});
  if (type === "accounts-receivable") reportState.receivableView = "open";
  return renderReports();
}

/* ---------- proposals ---------- */
const propState = {status: "", type: "", q: ""};
function proposalTermsFields(id, values = {}) {
  const fee = values.cancellation_fee_cents == null ? "" : (values.cancellation_fee_cents / 100).toFixed(2);
  return `<label class="proposal-field">Contract terms
      <textarea id="${id}-terms" rows="4" maxlength="8000">${esc(values.terms)}</textarea></label>
    <div class="proposal-form-grid"><label>Late cancellation fee ($) <input id="${id}-fee" type="number" min="0.01" step="0.01" value="${fee}"></label>
      <label>Days before event <input id="${id}-days" type="number" min="1" max="3660" value="${esc(values.cancellation_notice_days)}"></label></div>`;
}
function proposalTermsValues(id) {
  return {terms: $(`#${id}-terms`).value, cancellation_fee: $(`#${id}-fee`).value || null,
    cancellation_notice_days: $(`#${id}-days`).value || null};
}
function proposalDepositFields(id, deposit) {
  return `<fieldset class="proposal-deposit-fields"><legend>Retainer or deposit</legend>
    <div class="proposal-form-grid"><label>Type <select id="${id}-deposit-kind">
      <option value="">None</option><option value="retainer" ${deposit?.kind === "retainer" ? "selected" : ""}>Retainer</option>
      <option value="deposit" ${deposit?.kind === "deposit" ? "selected" : ""}>Deposit</option></select></label></div>
    <div id="${id}-deposit-fields" ${deposit ? "" : "hidden"}>
      <div class="proposal-form-grid"><label>Requested amount ($) <input id="${id}-deposit-amount" type="number" min="0.01" step="0.01"
        value="${deposit ? (deposit.amount_cents / 100).toFixed(2) : ""}"></label>
        <label>Due date <input id="${id}-deposit-date" type="date" value="${esc(deposit?.due_date)}"></label></div>
      <div class="bar"><label><input id="${id}-deposit-apply" type="checkbox" ${deposit?.apply_to_total ? "checked" : ""}>
        Apply toward the proposal total when paid</label></div>
      ${deposit ? '<p class="sub">Changes to this option apply to payments recorded from now on.</p>' : ""}
      <label class="proposal-field" for="${id}-deposit-conditions">Conditions for the customer
        <textarea id="${id}-deposit-conditions" rows="3" maxlength="8000" style="flex:1"
          placeholder="When payment is due, what it reserves, or refund conditions">${esc(deposit?.conditions)}</textarea></label>
    </div></fieldset>`;
}
function bindProposalDeposit(id) {
  const kind = $(`#${id}-deposit-kind`);
  kind.onchange = () => { $(`#${id}-deposit-fields`).hidden = !kind.value; };
}
function proposalDepositValue(id) {
  const kind = $(`#${id}-deposit-kind`).value;
  return kind ? {kind, amount: $(`#${id}-deposit-amount`).value,
    due_date: $(`#${id}-deposit-date`).value, conditions: $(`#${id}-deposit-conditions`).value,
    apply_to_total: $(`#${id}-deposit-apply`).checked} : null;
}
function proposalTemplateOptions(templates, selected) {
  return Object.entries(templates).map(([key, value]) => `<option value="${esc(key)}" ${selected === key ? "selected" : ""}>${esc(value.name)}</option>`).join("");
}

async function renderProposals() {
  $("#view").innerHTML = `
    ${pageHeading("Proposals", "", actionButton("+ New proposal", 'id="p-new"', "primary"))}
    <div class="bar">
      <select id="p-status"><option value="">status: all</option></select>
      <select id="p-type"><option value="">type: all</option></select>
      <input id="p-q" placeholder="search title / person / location…" value="${esc(propState.q)}" style="flex:1">
      <span id="p-meta" class="sub"></span>
      <button type="button" class="secondary" id="p-manage-components">Flowers/Supplies</button>
    </div>
    <div id="p-body"><section class="sub">loading…</section></div>`;
  $("#p-status").onchange = () => { propState.status = $("#p-status").value; drawProposals(); };
  $("#p-type").onchange = () => { propState.type = $("#p-type").value; drawProposals(); };
  $("#p-q").oninput = debounce(e => { propState.q = e.target.value; drawProposals(); }, 300);
  $("#p-new").onclick = renderNewProposal;
  $("#p-manage-components").onclick = () => window.ProposalComponents.manage();
  await drawProposals();
}
async function drawProposals() {
  const p = new URLSearchParams();
  if (propState.status) p.set("status", propState.status);
  if (propState.type) p.set("type", propState.type);
  if (propState.q) p.set("q", propState.q);
  const d = await jget("/api/proposals?" + p.toString());
  if (!$("#p-body")) return;
  const names = d.status_names || {};
  const typeNames = {...d.type_names};
  for (const proposal of d.rows) if (proposal.type) typeNames[proposal.type] ||= proposal.type;
  if (propState.type) typeNames[propState.type] ||= propState.type;
  $("#p-status").innerHTML = `<option value="">status: all</option>` +
    Object.entries(names).map(([key, label]) => `<option value="${esc(key)}" ${key === propState.status ? "selected" : ""}>${esc(label)}</option>`).join("");
  $("#p-type").innerHTML = `<option value="">type: all</option>` + Object.entries(typeNames)
    .map(([key, label]) => `<option value="${esc(key)}" ${key === propState.type ? "selected" : ""}>${esc(label)}</option>`).join("");
  $("#p-meta").textContent = `${d.total} proposal(s)`;
  if (!d.total) { $("#p-body").innerHTML = `<section class="sub">no proposals match.</section>`; return; }
  $("#p-body").innerHTML = `
    <section><div class="table-scroll">
    <table class="grid"><thead><tr><th>Proposal</th><th>type</th><th>status</th><th>person</th><th>event date</th>
      <th>location</th><th>subtotal</th><th>tax</th><th>total</th><th>paid</th></tr></thead>
    <tbody>${d.rows.map(r => `<tr data-pid="${r.entity_id}">
      <td><button type="button" class="text-button">${esc(r.title)}</button></td><td>${esc(typeNames[r.type] || r.type)}</td>
      <td><span class="pill">${esc(r.status_name)}</span></td>
      <td>${esc([r.person_firstname, r.person_lastname].filter(Boolean).join(" "))}</td>
      <td>${esc(dateLabel(r.event_date, "short"))}</td>
      <td>${esc(r.location_name || "")}</td>
      <td class="num">${money(r.subtotal)}</td>
      <td class="num">${money(r.tax_amount)}</td>
      <td class="num">${money(r.grand_total)}</td>
      <td class="num">${money(r.total_paid_amount)}</td></tr>`).join("")}</tbody></table></div></section>`;
  $("#p-body").querySelectorAll("tr[data-pid]").forEach(tr => tr.onclick = () => openProposal(tr.dataset.pid));
}
async function renderNewProposal() {
  const {templates} = await jget("/api/proposal-templates");
  const fields = [["name", "Customer name"], ["company", "Company"], ["email", "Email"], ["phone", "Phone"],
    ["street", "Street address"], ["address2", "Address 2"], ["city", "City"], ["state", "State"], ["zip", "ZIP"], ["country", "Country"], ["notes", "Customer notes"]];
  const venueFields = [["address1", "Address 1"], ["address2", "Address 2"], ["city", "City"], ["state", "State"], ["zip", "ZIP"], ["phone", "Phone"]];
  let customer = null, proposalType = "event";
  $("#view").innerHTML = `<div class="bar"><button id="pn-back">‹ Proposals</button><h2>New proposal</h2></div>
    <section class="proposal-form-panel" data-pn-step="type"><h3>What kind of proposal?</h3><div class="proposal-type-choices">
      <button type="button" data-pn-type="event">General Event</button><button type="button" data-pn-type="wedding">Wedding</button></div></section>
    <section class="proposal-form-panel" data-pn-step="customer" hidden><h3>Customer information</h3>
      <p class="sub">Start typing a name or phone number and choose a matching customer, or enter a new customer's details.</p>
      <label class="proposal-field">Customer name <input id="pn-customer-name" autocomplete="off" aria-describedby="pn-customer-selection"></label>
      <div id="pn-results" aria-label="Matching customers"></div><p id="pn-customer-selection" class="sub" role="status"></p>
      <div class="proposal-form-grid">${fields.filter(([key]) => key !== "name").map(([key, label]) => `<label>${label} <input id="pn-customer-${key}"></label>`).join("")}</div>
      <label class="proposal-field" id="pn-role-wrap" hidden>Wedding role <select id="pn-role"><option value="">Not specified</option><option>Bride</option><option>Groom</option><option>Other</option></select></label>
      <div class="proposal-actions"><button type="button" data-pn-go="type" class="secondary">Back</button><button type="button" id="pn-customer-next">Next: Venue</button></div></section>
    <section class="proposal-form-panel" data-pn-step="venue" hidden><h3>Venue information</h3><div class="proposal-form-grid"><label>Proposal title <input id="pn-title" maxlength="160"></label>
      <label>Venue name <input id="pn-venue" maxlength="240"></label><label>Event date and time <input type="datetime-local" id="pn-date"></label></div>
      <div class="proposal-form-grid">${venueFields.map(([key,label]) => `<label>${label} <input id="pn-venue-${key}"></label>`).join("")}</div>
      <label class="proposal-field">Venue notes <textarea id="pn-venue-notes" rows="3" maxlength="4000"></textarea></label>
      <details><summary>Contract terms and deposit</summary><div id="pn-terms-fields"></div>${proposalDepositFields("pn")}</details>
      <div class="proposal-actions"><button type="button" data-pn-go="customer" class="secondary">Back</button><button type="button" id="pn-save">Create proposal</button></div></section>`;
  const step = name => { document.querySelectorAll("[data-pn-step]").forEach(el => {el.hidden = el.dataset.pnStep !== name;}); };
  $("#pn-back").onclick = renderProposals;
  document.querySelectorAll("[data-pn-go]").forEach(b => b.onclick = () => step(b.dataset.pnGo));
  document.querySelectorAll("[data-pn-type]").forEach(b => b.onclick = () => { proposalType = b.dataset.pnType;
    $("#pn-terms-fields").innerHTML = proposalTermsFields("pn", templates[proposalType]); $("#pn-role-wrap").hidden = proposalType !== "wedding"; step("customer"); });
  bindProposalDeposit("pn");
  const nameInput = $("#pn-customer-name"), selection = $("#pn-customer-selection");
  const selectCustomer = profile => {
    customer = profile;
    fields.forEach(([key]) => { $(`#pn-customer-${key}`).value = profile[key] || ""; });
    const streetLines = String(profile.street || "").split(/\r?\n/);
    $("#pn-customer-street").value = streetLines.shift() || "";
    $("#pn-customer-address2").value = streetLines.join(" ");
    selection.textContent = `Using existing customer #${profile.customer_id}. Contact changes here apply to this proposal only.`;
    $("#pn-results").replaceChildren();
  };
  bindProposalCustomerLookup(nameInput, $("#pn-customer-phone"), $("#pn-results"), selectCustomer, () => {
    if (customer && nameInput.value !== (customer.name || "")) {
      customer = null;
      selection.textContent = "The name changed. Select a match or continue as a new customer.";
    }
  });
  $("#pn-customer-next").onclick = () => {
    if (!nameInput.value.trim()) {toast("Enter the customer name.", false); return;}
    step("venue");
  };
  $("#pn-save").onclick = async event => {
    const button = event.currentTarget;
    const details = Object.fromEntries(fields.map(([key]) => [key, $(`#pn-customer-${key}`).value]));
    const customerFields = customer ? {customer_id: customer.customer_id, customer_details: details} : {new_customer: details};
    const venue = Object.fromEntries(venueFields.map(([key]) => [key, $(`#pn-venue-${key}`).value])); venue.notes = $("#pn-venue-notes").value;
    button.disabled = true;
    try {
      const result = await jpost("/api/proposals", {title: $("#pn-title").value, type: proposalType,
        location_name: $("#pn-venue").value, event_date: $("#pn-date").value, venue,
        customer_role: proposalType === "wedding" ? $("#pn-role").value : "", empty_sections: true,
        ...customerFields, ...proposalTermsValues("pn"), deposit: proposalDepositValue("pn")});
      if (!result.ok) throw new Error("Sign in again to create a proposal.");
      toast("Proposal created"); if (button.isConnected) await openProposal(result.entity_id);
    } catch (err) { toast(err.message, false); }
    finally { button.disabled = false; }
  };
}
function bindProposalCustomerLookup(name, phone, results, select, nameChanged) {
  let revision = 0, pending;
  const refresh = debounce(async (input, query, current) => {
    if (query.length < 2 || current !== revision || !results.isConnected) return;
    pending = new AbortController();
    const candidates = await jget("/api/customers/search?" + new URLSearchParams({q: query}), pending.signal).catch(() => null);
    if (current !== revision || input.value.trim() !== query || !results.isConnected) return;
    results.replaceChildren();
    if (!Array.isArray(candidates)) {results.textContent = "Customer search is unavailable. You can still enter a new customer."; return;}
    for (const profile of candidates) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = [profile.name, profile.company, profile.phone, profile.email].filter(Boolean).join(" · ");
      button.onclick = () => {revision++; pending?.abort(); results.replaceChildren(); select(profile);};
      results.append(button);
    }
    if (!candidates.length) results.textContent = "No matching customers. Continue entering the new customer.";
  }, 150);
  for (const input of [name, phone]) input.oninput = () => {
    if (input === name) nameChanged();
    pending?.abort(); results.replaceChildren();
    refresh(input, input.value.trim(), ++revision);
  };
}
function documentEmailRequest(url, body) {
  return body === undefined ? jget(url) : jpost(url, body);
}

function trackEmailBatch(result, key, isOpen, display) {
  POSCommon.trackEmailBatch(result, key, isOpen, display, documentEmailRequest);
}

function bindDocumentEmail(prefix, endpoint, label) {
  $("#" + prefix).onclick = POSCommon.documentEmailHandler(prefix, endpoint, label, documentEmailRequest, uniquePaymentKey);
}

function bindProposalEmail(pid) {
  bindDocumentEmail("p-email", `/api/proposal/${pid}/email`, "proposal");
}

function bindProposalStatus(pid, p) {
  $("#p-quick-status").onchange = async event => {
    const control = event.currentTarget, before = String(p.status), chosen = control.value;
    control.disabled = true;
    try {
      await jpost(`/api/proposal/${pid}`, {status: chosen}, "PUT");
      p.status = Number(chosen); p.status_name = p.status_names[chosen];
      $("#pe-status").value = chosen;
      $("#p-status-badge").innerHTML = statusBadge(p.status_name);
      $("#p-quick-status-result").textContent = "Status saved.";
    } catch (error) {
      control.value = before; $("#p-quick-status-result").textContent = error.message;
    } finally {control.disabled = false;}
  };
}

function editedProposalFees(editor, rows) {
  const charges = rows.map(({label, amount}) => {
    const raw = amount.trim();
    if (!/^(?:\d{1,6}(?:\.\d{1,2})?|\.\d{1,2})$/.test(raw)) throw new Error("Enter a dollar amount with up to two decimal places.");
    const [dollars, cents=""] = raw.split(".");
    const amount_cents = Number(dollars)*100 + Number(cents.padEnd(2,"0"));
    if (!label.trim() || amount_cents<=0) throw new Error("Each fee needs a name and a positive amount.");
    return {label:label.trim(), amount_cents};
  });
  const total = charges.reduce((sum,fee)=>sum+fee.amount_cents,editor.fixed_cents);
  if (total < editor.paid_cents) throw new Error("The new total would be below payments already applied.");
  if (total > 99999999) throw new Error("The proposal total cannot exceed $999,999.99.");
  return {body:{fee_revision:editor.revision,service_fees:charges}, total, balance:total-editor.paid_cents};
}

function editProposalFees(button,pid,p) {
  const editor=p.fee_editor;
  const dialog=document.createElement("dialog");
  dialog.className="proposal-email-dialog proposal-pricing";
  dialog.setAttribute("aria-labelledby","fee-title");
  dialog.innerHTML=`<form><h2 id="fee-title">Edit service fees</h2>
    <p>${esc(p.title)}</p>
    <p>Separate fees are non-taxable. For a charge already listed under Design, edit the original item there to avoid charging twice.</p>
    <div data-fees></div>
    <div class="bar">
      <button type="button" class="secondary" data-fee="Delivery and Setup">+ Delivery and Setup</button>
      <button type="button" class="secondary" data-fee="Repurposing">+ Repurposing</button>
      <button type="button" class="secondary" data-fee="">+ Other fee</button>
    </div>
    <p>Items, labor and tax ${money(editor.fixed_cents/100)} · Payments applied ${money(editor.paid_cents/100)}</p>
    <p role="status"></p><p role="alert" class="err"></p>
    <div class="proposal-actions"><button type="submit">Save fees</button>
      <button type="button" class="secondary" data-cancel>Cancel</button></div></form>`;
  const form=dialog.querySelector("form"), list=form.querySelector("[data-fees]");
  const buttons=[...form.querySelectorAll("[data-fee]")], save=form.querySelector('[type="submit"]');
  const preview=form.querySelector('[role="status"]'), warning=form.querySelector('[role="alert"]');
  let saving=false;
  function refresh(){
    warning.textContent=preview.textContent="";
    for(const add of buttons)add.disabled=list.children.length>=20;
    try{
      const rows=[...list.children].map(row=>({label:row.querySelector("[name=label]").value,amount:row.querySelector("[name=amount]").value}));
      const result=editedProposalFees(editor,rows);
      preview.textContent="Proposal total "+money(result.total/100)+" · Balance due "+money(result.balance/100);
      save.disabled=false;
      return result;
    }catch(error){warning.textContent=error.message;save.disabled=true;}
  }
  function addFee(label,amount=""){
    const row=document.createElement("div");
    row.className="proposal-charge";
    row.innerHTML=`<label class="proposal-field">Fee name<input name="label" maxlength="120" required></label>
      <label class="proposal-field">Amount ($)<input name="amount" inputmode="decimal" required></label>
      <button type="button" class="secondary">Remove</button>`;
    row.querySelector("[name=label]").value=label;
    row.querySelector("[name=amount]").value=amount;
    row.querySelector("button").onclick=()=>{row.remove();refresh();};
    list.append(row);
    return row;
  }
  for(const fee of editor.charges)addFee(fee.label,(fee.amount_cents/100).toFixed(2));
  for(const add of buttons)add.onclick=()=>{
    const row=addFee(add.dataset.fee);
    row.querySelector(add.dataset.fee?"[name=amount]":"[name=label]").focus();
    refresh();
  };
  form.oninput=refresh;
  form.querySelector("[data-cancel]").onclick=()=>dialog.close();
  dialog.oncancel=e=>{if(saving)e.preventDefault();};
  dialog.onclose=()=>dialog.remove();
  form.onsubmit=async e=>{
    e.preventDefault();
    if(saving)return;
    const result=refresh();
    if(!result)return;
    saving=true;
    for(const input of form.elements)input.disabled=true;
    try{
      await jpost("/api/proposal/"+pid,result.body,"PUT");
    }catch(error){
      saving=false;
      for(const input of form.elements)input.disabled=false;
      refresh();
      warning.textContent=error.message;
      return;
    }
    dialog.close();
    toast("Proposal fees saved");
    if(button.isConnected)await openProposal(pid);
  };
  refresh();
  document.body.append(dialog);
  dialog.showModal();
}

function proposalChargeRows(charges) {
  return charges.map(charge => `<tr><td>${esc(charge.label)}</td><td class="num">${money(charge.amount_cents / 100)}</td></tr>`).join("");
}

function proposalPricingRequest(p, rows, tax, total) {
  const {revision, subtotal_cents} = p.pricing_review;
  function cents(raw, field) {
    const value = raw.trim();
    if (!/^\$?(?:(?:\d{1,6}|\d{1,3},\d{3})(?:\.\d{1,2})?|\.\d{1,2})$/.test(value))
      throw new Error(`Enter ${field} in dollars and cents, up to $999,999.99.`);
    const [dollars, fraction = ""] = value.replace(/[$,]/g, "").split(".");
    return Number(dollars) * 100 + Number(fraction.padEnd(2, "0"));
  }
  const charges = rows.map(({label, amount}) => {
    const amount_cents = cents(amount, "each charge");
    if (!label.trim() || !amount_cents) throw new Error("Enter a name and a positive amount for each charge.");
    return {label: label.trim(), amount_cents};
  });
  const tax_cents = cents(tax, "the tax"), total_cents = cents(total, "the original total");
  if (tax_cents > subtotal_cents) throw new Error("Tax cannot exceed the item subtotal.");
  const sum = charges.reduce((acc, charge) => acc + charge.amount_cents, subtotal_cents + tax_cents);
  if (sum !== total_cents) throw new Error(`Items, charges and tax add up to ${money(sum / 100)}. Check the original proposal before continuing.`);
  if (total_cents < Math.round(Number(p.total_paid_amount || 0) * 100))
    throw new Error("The new total is below the payments already applied. Review the payment history first.");
  return {revision, charges, tax_cents, total_cents};
}

function reviewProposalPricing(button, pid, p) {
  const {item_count, subtotal_cents} = p.pricing_review;
  const dialog = document.createElement("dialog");
  dialog.className = "proposal-email-dialog proposal-pricing";
  dialog.setAttribute("aria-labelledby", "p-pricing-title");
  dialog.innerHTML = `<h2 id="p-pricing-title">Review pricing</h2>
    <p>${esc(p.title)}</p>
    <form id="p-pricing-form">
      <p>Saved items (${esc(item_count)}) <strong>${money(subtotal_cents / 100)}</strong></p>
      <p class="sub">Enter each non-taxable charge separately. Copy the exact tax and total from the original proposal.</p>
      <div data-charges></div>
      <button type="button" class="secondary" data-add>+ Add charge</button>
      <div class="proposal-form-grid">
        <label>Tax amount ($)<input name="tax" inputmode="decimal" required></label>
        <label>Original total ($)<input name="total" inputmode="decimal" required></label>
      </div>
    </form>
    <div data-review hidden>
      <table class="totals" tabindex="-1" aria-label="Review proposed changes"></table>
      <p>Saving updates this proposal and its documents. Payments and status stay the same.</p>
    </div>
    <p role="alert" class="err"></p>
    <div class="proposal-actions">
      <button type="submit" form="p-pricing-form" data-compare>Compare totals</button>
      <button type="button" data-save hidden>Save reviewed pricing</button>
      <button type="button" class="secondary" data-back hidden>Back</button>
      <button type="button" class="secondary" data-cancel>Cancel</button>
    </div>`;
  const find = selector => dialog.querySelector(selector);
  const form = find("form"), list = find("[data-charges]"), add = find("[data-add]");
  const review = find("[data-review]"), table = find("table"), error = find('[role="alert"]');
  const compare = find("[data-compare]"), save = find("[data-save]"), back = find("[data-back]"), cancel = find("[data-cancel]");
  function addCharge(charge) {
    const row = document.createElement("div");
    row.className = "proposal-charge";
    row.innerHTML = `<label class="proposal-field">Charge name<input name="label" maxlength="120" required></label>
      <label class="proposal-field">Amount ($)<input name="amount" inputmode="decimal" required></label>
      <button type="button" class="secondary">Remove</button>`;
    row.querySelector("button").onclick = () => { row.remove(); add.disabled = false; add.focus(); };
    list.append(row);
    add.disabled = list.children.length >= 20;
    if (charge) {
      row.querySelector("[name=label]").value = charge.label;
      row.querySelector("[name=amount]").value = (charge.amount_cents / 100).toFixed(2);
    } else row.querySelector("[name=label]").focus();
  }
  for (const charge of p.contract?.reviewed_pricing?.charges || p.contract?.service_fees || []) addCharge(charge);
  add.onclick = () => addCharge();
  cancel.onclick = () => dialog.close();
  dialog.oncancel = event => { if (cancel.disabled) event.preventDefault(); };
  dialog.onclose = () => dialog.remove();
  let request;
  form.onsubmit = event => {
    event.preventDefault();
    if (form.hidden) return;
    error.textContent = "";
    const rows = Array.from(list.children, row => ({
      label: row.querySelector("[name=label]").value, amount: row.querySelector("[name=amount]").value
    }));
    try {
      request = proposalPricingRequest(p, rows, form.elements.tax.value, form.elements.total.value);
    } catch (err) { error.textContent = err.message; return; }
    table.innerHTML = `<tr><td>Current total</td><td class="num">${money(p.grand_total) || "—"}</td></tr>
      <tr><td>Saved items</td><td class="num">${money(subtotal_cents / 100)}</td></tr>
      ${proposalChargeRows(request.charges)}
      <tr><td>Tax</td><td class="num">${money(request.tax_cents / 100)}</td></tr>
      <tr class="grand"><td>New total</td><td class="num">${money(request.total_cents / 100)}</td></tr>`;
    form.hidden = compare.hidden = true;
    review.hidden = save.hidden = back.hidden = false;
    table.focus();
  };
  back.onclick = () => {
    request = null;
    error.textContent = "";
    review.hidden = save.hidden = back.hidden = true;
    form.hidden = compare.hidden = false;
    form.elements.tax.focus();
  };
  save.onclick = async () => {
    if (!request || save.disabled) return;
    save.disabled = back.disabled = cancel.disabled = true;
    error.textContent = "";
    try {
      const result = await jpost(`/api/proposal/${pid}/pricing`, request);
      if (!result.ok) throw new Error("Sign in again to save pricing.");
    } catch (err) {
      error.textContent = err.message;
      save.disabled = back.disabled = err.status === 409;
      cancel.disabled = false;
      return;
    }
    dialog.close();
    if (!button.isConnected) return;
    toast("Proposal pricing saved");
    try { await openProposal(pid, $('[data-proposal-panel][aria-pressed="true"]')?.dataset.proposalPanel); }
    catch { toast("Pricing saved. Refresh to see the updated totals.", false); }
  };
  button.closest(".event-totals").append(dialog);
  dialog.showModal();
}

async function openProposal(pid, initialPanel = "design") {
  const tab = state.tab;
  const p = await jget("/api/proposal/" + pid);
  if (tab !== state.tab) return;
  $("#page-name").textContent = "Proposal";
  if (p.error) { $("#view").innerHTML = `<p class="err">${esc(p.error)}</p>`; return; }
  const contract = p.contract || {};
  const customer = contract.customer || {};
  const venue = contract.venue || {};
  const local = p.source === "clone";
  const reviewed = contract.reviewed_pricing;
  const showLabor = !reviewed && p.source !== "floranext";
  const canReview = p.pricing_review && activeStaff?.admin && permissions("events");
  $("#view").innerHTML = `
    <div class="bar"><button id="p-back" class="secondary">‹ Proposals</button></div>
    <div class="event-hero">
      <div class="event-hero-copy">
        <h1>${esc(p.title)}</h1>
        <p class="sub">${esc([contract.name || p.type, p.event_date && dateLabel(p.event_date, "short"), p.location_name].filter(Boolean).join(" · "))}</p>
        <div id="p-status-badge">${statusBadge(p.status_name)}</div>
        <label>Proposal status <select id="p-quick-status">${Object.entries(p.status_names || {}).map(([k, v]) => `<option value="${esc(k)}" ${String(p.status) === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>
        <span id="p-quick-status-result" role="status"></span>
        <div class="heading-actions"><button id="p-edit" class="secondary">Edit proposal</button>
          <button type="button" id="p-email" class="secondary">Email proposal</button>
          <details class="order-action-menu"><summary>Proposal documents</summary><div class="order-menu-panel"><a class="btn" target="_blank" rel="noopener" href="/print/proposal/${pid}/contract">Print contract / PDF</a>
          <a class="btn secondary" target="_blank" rel="noopener" href="/print/proposal/${pid}/itemized">Itemized list</a>
          <a class="btn secondary" target="_blank" rel="noopener" href="/print/proposal/${pid}/worksheet">Worksheet</a>
          <a class="btn secondary" target="_blank" rel="noopener" href="/print/proposal/${pid}/shopping-list">Shopping list</a></div></details></div>
      </div><img src="/static/flowers/events.webp" alt="" width="876" height="306">
    </div>
    <section id="p-editform" class="proposal-form-panel" style="display:none"><h3>Edit proposal</h3>
      <div class="proposal-form-grid"><label>title <input id="pe-title" value="${esc(p.title || "")}" style="flex:1"></label></div>
      <div class="proposal-form-grid"><label>status <select id="pe-status">${Object.entries(p.status_names || {1: "Send Estimate"}).map(([k, v]) => `<option value="${k}" ${String(p.status) === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>
        <label>payment status <select id="pe-paystatus"><option value="0" ${!p.payment_status ? "selected" : ""}>Unpaid</option><option value="1" ${p.payment_status ? "selected" : ""}>Paid</option></select></label></div>
      <div class="proposal-form-grid"><label>event date <input id="pe-eventdate" type="datetime-local" value="${esc((p.event_date || "").replace(" ", "T").slice(0, 16))}"></label>
        <label>location <input id="pe-location" value="${esc(p.location_name || "")}" style="flex:1"></label></div>
      <div class="proposal-form-grid">${local ? "" : `<label>first name <input id="pe-fname" value="${esc(p.person_firstname || "")}"></label>
        <label>last name <input id="pe-lname" value="${esc(p.person_lastname || "")}"></label>
        `}${reviewed ? "" : `<label>tax % <input id="pe-taxpct" type="number" step="0.01" value="${esc(p.tax_percentage)}"></label>`}</div>
      <div class="proposal-form-grid">${showLabor ? `<label>labor <input id="pe-labor" type="number" step="0.01" value="${esc(p.labor)}"></label>` : ""}
        ${local ? "" : `<label>floral markup <input id="pe-fmarkup" type="number" step="0.01" value="${esc(p.floral_markup)}"></label>
        <label>supply markup <input id="pe-smarkup" type="number" step="0.01" value="${esc(p.supply_markup)}"></label>`}</div>
      <div class="proposal-form-grid">${[["address1","Venue address 1"],["address2","Venue address 2"],["city","Venue city"],["state","Venue state"],["zip","Venue ZIP"],["phone","Venue phone"]].map(([key,label]) => `<label>${label} <input id="pe-venue-${key}" value="${esc(venue[key] || "")}"></label>`).join("")}</div>
      <label class="proposal-field">Venue notes <textarea id="pe-venue-notes" maxlength="4000">${esc(venue.notes || "")}</textarea></label>
      <div class="proposal-form-grid"><label>notes <textarea id="pe-notes" style="flex:1">${esc(p.notes || "")}</textarea></label></div>
      <div class="proposal-form-grid"><label>Additional shopping list (recipe quantities are included automatically)
        <textarea id="pe-shopping-list" maxlength="8000" rows="4">${esc(contract.shopping_list || "")}</textarea></label></div>
      <div class="proposal-form-grid"><label>${local ? "Event details on contract" : "Instructions"} <textarea id="pe-instructions" style="flex:1">${esc(p.instructions || "")}</textarea></label></div>
      ${proposalTermsFields("pe", contract)}
      ${proposalDepositFields("pe", contract.deposit)}
      <div class="proposal-actions"><button id="pe-save" class="big">SAVE</button><span class="sub">audit-logged</span></div></section>
    <section class="panel proposal-overview"><div class="proposal-summary-grid"><div><h3>Customer information</h3>
      <pre>${esc([customer.name, customer.role, customer.company, customer.phone, customer.email, customer.address, customer.notes].filter(Boolean).join("\n") || "—")}</pre></div>
      <div><h3>Location &amp; date</h3><pre>${esc([p.location_name, venue.address1, venue.address2,
        [venue.city, venue.state, venue.zip].filter(Boolean).join(" "), venue.phone,
        p.event_date ? dateTimeLabel(p.event_date) : ""].filter(Boolean).join("\n") || "—")}</pre></div></div>
      <div class="proposal-form-grid"><label>Notes <textarea id="p-overview-notes" rows="3" maxlength="4000">${esc(p.notes || "")}</textarea></label>
      <label>Special instructions <textarea id="p-overview-instructions" rows="3" maxlength="4000">${esc(p.instructions || "")}</textarea></label></div>
      <button type="button" id="p-overview-save">Save notes and instructions</button></section>
    <div class="event-detail-tabs" aria-label="Proposal details">${[["design", "Design"], ["images", "Images"], ["payments", "Payments"], ["schedule", "Schedule"], ["notes", "Client notes"]]
      .map(([id, label]) => `<button type="button" class="secondary" data-proposal-panel="${id}" aria-pressed="false">${label}</button>`).join("")}</div>
    <div class="event-layout"><div>
      <section data-proposal-content="design" id="p-sections"><h3>Sections and items</h3><p class="sub">Loading…</p></section>
      <section data-proposal-content="images" id="p-images" hidden><h3>Reference images</h3></section>
      <section data-proposal-content="payments" id="p-payments"><h3>Payments</h3><p class="sub">Loading…</p></section>
      <section data-proposal-content="schedule"><h3>Event schedule</h3>
        <p>${esc(p.event_date ? dateTimeLabel(p.event_date) : "Unscheduled")}</p>
        ${p.location_name ? `<p class="sub">${esc(p.location_name)}</p>` : ""}</section>
      <section data-proposal-content="notes"><h3>Customer</h3>
        <pre>${esc([customer.name, customer.company !== customer.name ? customer.company : null, customer.address, customer.email, customer.phone].filter(Boolean).join("\n") || "—")}</pre>
        ${p.notes ? `<h3>Notes</h3><pre>${esc(p.notes)}</pre>` : ""}
        ${p.instructions ? `<h3>Instructions</h3><pre>${esc(p.instructions)}</pre>` : ""}</section>
    </div>
    <section class="event-totals"><h2>Proposal totals</h2><table class="totals">
      <tr><td>Subtotal</td><td class="num">${money(p.subtotal)}</td></tr>
      ${showLabor ? `<tr><td>Labor</td><td class="num">${money(p.labor)}</td></tr>` : ""}
      ${reviewed ? proposalChargeRows(reviewed.charges) : local ? proposalChargeRows(contract.service_fees || []) :
        `<tr><td>Floral markup</td><td class="num">×${esc(p.floral_markup)}</td></tr>
         <tr><td>Supply markup</td><td class="num">×${esc(p.supply_markup)}</td></tr>`}
      <tr><td>Tax${reviewed ? "" : ` (${esc(p.tax_percentage)}%)`}</td><td class="num">${money(p.tax_amount)}</td></tr>
      <tr><td>Proposal total</td><td class="num">${money(p.grand_total)}</td></tr>
      ${contract.deposit ? `<tr><td>${contract.deposit.kind === "retainer" ? "Retainer" : "Deposit"} requested</td>
        <td class="num">${money(contract.deposit.amount_cents / 100)}</td></tr>` : ""}
      <tr><td>Payments applied</td><td class="num">${money(p.total_paid_amount) || "—"}</td></tr>
      <tr class="grand"><td>Balance due</td><td class="num">${p.grand_total == null || p.total_paid_amount == null ? "—" :
        money((Math.round(Number(p.grand_total) * 100) - Math.round(Number(p.total_paid_amount) * 100)) / 100)}</td></tr>
      </table><div class="heading-actions"><button type="button" class="primary" id="p-view-payments">Record payment</button>
        ${p.fee_editor ? '<button type="button" class="secondary" id="p-fees">Edit service fees</button>' : ""}
        ${canReview ? '<button type="button" class="secondary" id="p-pricing">Review pricing</button>' : ""}</div>
    </section></div>
    <dialog class="proposal-email-dialog" id="p-email-dialog" aria-labelledby="p-email-title">
      <h2 id="p-email-title">Email proposal</h2>
      <p data-pdf-note>The proposal will be attached as a PDF.</p>
      <label class="proposal-field">To <input id="p-email-address" type="email" maxlength="254" value="${esc(customer.email || "")}" required></label>
      <p><a target="_blank" rel="noopener" href="/print/proposal/${pid}/contract?format=pdf">Download proposal PDF</a></p>
      <p id="p-email-status" role="status"></p>
      <div class="proposal-actions">
        <button type="button" id="p-email-send" disabled>Send proposal</button>
        <button type="button" id="p-email-close" class="secondary">Cancel</button></div>
    </dialog>`;
  bindProposalEmail(pid);
  bindProposalStatus(pid, p);
  if (p.fee_editor) $("#p-fees").onclick = event => editProposalFees(event.currentTarget, pid, p);
  if (canReview) $("#p-pricing").onclick = event => reviewProposalPricing(event.currentTarget, pid, p);
  const selectPanel = id => {
    $$("[data-proposal-panel]").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.proposalPanel === id)));
    $$("[data-proposal-content]").forEach(panel => { panel.hidden = panel.dataset.proposalContent !== id; });
  };
  $$("[data-proposal-panel]").forEach(button => button.onclick = () => selectPanel(button.dataset.proposalPanel));
  $("#p-view-payments").onclick = () => { selectPanel("payments"); $("#pp-amount")?.focus(); };
  selectPanel(initialPanel);
  renderProposalImages($("#p-images"), pid, p.images || []);
  bindProposalDeposit("pe");
  $("#p-back").textContent = "‹ " + (["pipeline","event-calendar"].includes(tab) ? WORKSPACES[tab][2] : "Proposals");
  $("#p-back").onclick = () => show(["pipeline","event-calendar"].includes(tab) ? tab : "proposals");
  $("#p-overview-save").onclick = async event => {
    event.currentTarget.disabled = true;
    try {
      const notes = $("#p-overview-notes").value, instructions = $("#p-overview-instructions").value;
      await jpost(`/api/proposal/${pid}`, {notes, instructions}, "PUT");
      $("#pe-notes").value = notes; $("#pe-instructions").value = instructions; toast("Notes saved");
    }
    catch (err) {toast(err.message, false);} finally {event.currentTarget.disabled = false;}
  };
  $("#p-edit").onclick = () => {
    const f = $("#p-editform");
    f.style.display = f.style.display === "none" ? "block" : "none";
  };
  $("#pe-save").onclick = async () => {
    const body = {title: $("#pe-title").value, status: $("#pe-status").value,
                  payment_status: $("#pe-paystatus").value === "1" ? 1 : 0,
                  event_date: $("#pe-eventdate").value, location_name: $("#pe-location").value,
                  person_firstname: $("#pe-fname")?.value, person_lastname: $("#pe-lname")?.value,
                  tax_percentage: $("#pe-taxpct")?.value, labor: $("#pe-labor")?.value,
                  floral_markup: $("#pe-fmarkup")?.value, supply_markup: $("#pe-smarkup")?.value,
                  notes: $("#pe-notes").value, instructions: $("#pe-instructions").value,
                  venue: Object.fromEntries(["address1", "address2", "city", "state", "zip", "phone", "notes"].map(key => [key, $(`#pe-venue-${key}`).value])),
                  shopping_list: $("#pe-shopping-list").value, ...proposalTermsValues("pe"), deposit: proposalDepositValue("pe")};
    try { const r = await jpost("/api/proposal/" + pid, body, "PUT");
      if (!r.ok) throw new Error("Sign in again to save the proposal.");
      toast("saved" + (r.updated && r.updated.length ? " (" + r.updated.join(", ") + ")" : " (no changes)"));
      openProposal(pid);
    } catch (err) { toast(err.message, false); }
  };
  const [proposalPaymentRows] = await Promise.all([renderProposalPayments(pid, p.grand_total, p.total_paid_amount, contract.deposit), renderProposalSections(pid, local, p.type, reviewed)]);
  const paymentButton = $("#p-pay-add");
  if (!paymentButton) return;
  bindCheckNumber($("#pp-method"), $("#pp-check-number"));
  bindCashTender($("#pp-method"), $("#pp-cash"), () => $("#pp-amount").value, $("#pp-amount"));
  let pendingPayment;
  $("#pp-split").onclick = async () => {
    const kind=$("#pp-kind")?.value || "payment";
    const deposit=contract.deposit;
    const applied=kind==="payment" || deposit?.apply_to_total;
    const due=applied ? Math.round(Number(p.grand_total)*100)-Math.round(Number(p.total_paid_amount)*100)
      : deposit.amount_cents-proposalPaymentRows.filter(r=>r.kind===kind).reduce((n,r)=>n+Math.round(r.amount*100),0);
    if (!(due>0)) return toast("No remaining proposal balance.",false);
    try {
      await SplitPayments.proposal({post:jpost},pid,due,{kind,paid_on:$("#pp-date").value,
        notes:$("#pp-notes").value,expected_credit:kind==="payment"?null:Boolean(applied)});
      await openProposal(pid,"payments");
    } catch(error){ toast(error.message,false); }
  };
  paymentButton.onclick = async () => {
    const kind = $("#pp-kind")?.value || "payment";
    const body = {amount: $("#pp-amount").value, method: $("#pp-method").value,
                  check_number: $("#pp-method").value === "check" ? $("#pp-check-number").value.trim() : null,
                  paid_on: $("#pp-date").value, notes: $("#pp-notes").value, kind,
                  expected_credit: kind === "payment" ? null : Boolean(contract.deposit?.apply_to_total)};
    try {Object.assign(body, cashPaymentData(body.method, $("#pp-cash"), body.amount));}
    catch (err) {toast(err.message, false); return;}
    let due = null;
    const applies = kind === "payment" || Boolean(contract.deposit?.apply_to_total);
    if (applies && Number(p.grand_total) > 0) due = Math.max(Math.round(Number(p.grand_total)*100) - Math.round(Number(p.total_paid_amount || 0)*100),0);
    else if (kind !== "payment" && !applies && contract.deposit) due = Math.max(contract.deposit.amount_cents - (proposalPaymentRows || []).filter(row => row.kind === kind).reduce((sum,row) => sum + Math.round(Number(row.amount)*100),0),0);
    const creditApproval = storeCreditConfirmation(due === null ? 0 : Math.max(Math.round(Number(body.amount)*100)-due,0), p.customer_name || "this customer");
    if (creditApproval === null) return;
    Object.assign(body, creditApproval);
    const key = JSON.stringify(body);
    if (pendingPayment?.key !== key) {
      const values = crypto.getRandomValues(new Uint32Array(4));
      pendingPayment = {key, id: Array.from(values, value => value.toString(16).padStart(8, "0")).join("")};
    }
    paymentButton.disabled = true;
    let recorded = false;
    try {
      const result = await jpost(`/api/proposal/${pid}/payments`, {...body, request_id: pendingPayment.id});
      if (!result.ok) throw new Error("Sign in again to record a payment.");
      recorded = true;
      toast("Payment recorded" + cashChangeText(result));
      if (paymentButton.isConnected) await openProposal(pid, "payments");
    } catch (err) { toast(err.message, false); }
    finally { if (!recorded) paymentButton.disabled = false; }
  };
}
function proposalImageFields(image = {}) {
  return `<label>Title <input name="title" maxlength="160" value="${esc(image.title)}" required></label>
    <label>Caption <textarea name="caption" rows="2" maxlength="1000">${esc(image.caption)}</textarea></label>
    <label class="proposal-image-visibility"><input type="checkbox" name="include" ${image.include_in_contract ? "checked" : ""}> Include in client PDF</label>`;
}

function proposalImageData(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",", 2)[1]);
    reader.onerror = () => reject(new Error("Could not read the selected image."));
    reader.readAsDataURL(file);
  });
}

function renderProposalImages(section, pid, images) {
  const endpoint = `/api/proposal/${pid}/images`;
  section.innerHTML = `<h3>Reference images</h3>
    <form class="proposal-image-form" data-image-upload>
      <label>Image file <input name="image" type="file" accept="image/jpeg,image/png,image/webp" required></label>
      <p class="sub">Up to 20 JPEG, PNG or WebP images, 5 MB each. Every image appears on the staff worksheet.</p>
      ${proposalImageFields()}
      <div><button type="submit">Add image</button></div>
    </form>
    <div class="proposal-images-grid">${images.map(image => `<article class="proposal-image-card">
      <a href="${endpoint}/${image.id}" target="_blank" rel="noopener" aria-label="Open ${esc(image.title)} full size">
        <img src="${endpoint}/${image.id}" alt="${esc(image.title)}" loading="lazy"></a>
      <h4>${esc(image.title)}</h4>
      ${image.caption ? `<p class="contact-lines">${esc(image.caption)}</p>` : ""}
      <p class="sub">${image.include_in_contract ? "Included in client PDF" : "Staff only"}</p>
      <details><summary>Edit image details</summary>
        <form class="proposal-image-form" data-image-id="${image.id}">${proposalImageFields(image)}
          <div class="bar"><button type="submit">Save details</button>
          <button type="button" class="secondary" data-remove-image>Remove image</button></div>
        </form>
      </details></article>`).join("")}</div>`;
  const upload = section.querySelector("[data-image-upload]");
  upload.elements.image.onchange = () => {
    const file = upload.elements.image.files[0];
    if (file && !upload.elements.title.value.trim()) {
      upload.elements.title.value = file.name.replace(/\.[^.]+$/, "").slice(0, 160);
    }
  };
  let saving = false;
  const change = async (form, method) => {
    if (saving) return;
    saving = true;
    const id = form.dataset.imageId;
    const fields = form.elements;
    const buttons = [...section.querySelectorAll("button")];
    buttons.forEach(button => button.disabled = true);
    try {
      const body = method === "DELETE" ? {} : {
        title: fields.title.value, caption: fields.caption.value, include_in_contract: fields.include.checked,
      };
      if (method === "POST") {
        const file = fields.image.files[0];
        if (!file || file.size > 5 * 1024 * 1024) throw new Error("Choose an image up to 5 MB.");
        body.image = await proposalImageData(file);
      }
      await jpost(id ? `${endpoint}/${id}` : endpoint, body, method);
      toast({POST: "Image added", PUT: "Image details saved", DELETE: "Image removed"}[method]);
      if (section.isConnected) {
        if (method === "POST") form.reset();
        const proposal = await jget(`/api/proposal/${pid}`);
        if (section.isConnected) renderProposalImages(section, pid, proposal.images || []);
      }
    } catch (err) { toast(err.message, false); }
    finally {
      saving = false;
      buttons.forEach(button => button.disabled = false);
    }
  };
  section.querySelectorAll("form").forEach(form => {
    form.onsubmit = event => {
      event.preventDefault();
      change(form, form.dataset.imageId ? "PUT" : "POST");
    };
    const remove = form.querySelector("[data-remove-image]");
    if (remove) remove.onclick = () => {
      if (confirm("Remove this reference image from the proposal?")) change(form, "DELETE");
    };
  });
}

async function renderProposalPayments(pid, grand, recordedTotal, deposit) {
  const [d, types] = await Promise.all([
    jget(`/api/proposal/${pid}/payments`).catch(() => ({rows: []})), jget("/api/payment-types"),
  ]);
  const paidInEntries = (d.rows || []).reduce((s, r) => s + (r.applied_to_total === 0 ? 0 : Math.round((Number(r.amount) || 0) * 100)), 0);
  const paid = recordedTotal == null ? paidInEntries : Math.round(Number(recordedTotal) * 100);
  const openingPaid = paid - paidInEntries;
  if (!$("#p-payments")) return;
  $("#p-payments").innerHTML = `
    ${deposit ? `<h3>${deposit.kind === "retainer" ? "Retainer" : "Deposit"} requested</h3>
      <p><strong>${money(deposit.amount_cents / 100)}</strong>${deposit.due_date ? ` · Due ${esc(dateLabel(deposit.due_date, "short"))}` : ""}</p>
      <p>${deposit.apply_to_total ? "Applied toward the proposal total when paid." : "Payable separately from the proposal total."}</p>
      ${deposit.conditions ? `<pre class="sub">${esc(deposit.conditions)}</pre>` : ""}` : ""}
    <h3>Payment history</h3>
    <table class="grid"><thead><tr><th>Date</th><th>Type</th><th>Method</th><th>Amount</th><th>Applied to total</th><th>Notes</th></tr></thead>
    <tbody>${(d.rows || []).map(r => `<tr><td>${esc(dateLabel(r.paid_on, "short"))}</td>
      <td>${r.kind === "retainer" ? "Retainer" : r.kind === "deposit" ? "Deposit" : "Proposal payment"}</td><td>${esc(r.method_label || r.method || "")}${r.check_number ? `<br>Check # ${esc(r.check_number)}` : ""}</td>
      <td class="num">${money(r.amount)}${cashTenderSummary(r)}</td><td>${r.applied_to_total === 0 ? "Separate" : "Yes"}</td><td class="sub">${esc(r.notes || "")}</td></tr>`).join("") || "<tr><td colspan=6>No payments recorded.</td></tr>"}</tbody></table>
    <div class="proposal-payment-entry">${deposit ? `<label>Type <select id="pp-kind"><option value="payment">Proposal payment</option>
      <option value="${esc(deposit.kind)}">${deposit.kind === "retainer" ? "Retainer" : "Deposit"}</option></select></label>` : ""}
      <label>Payment date <input id="pp-date" type="date"></label><label>Payment type <select id="pp-method">${paymentOptions(types)}</select></label>${checkNumberField("pp-check-number")}
      <label>Amount ($) <input id="pp-amount" type="number" step="0.01" placeholder="Amount *"></label>
      ${cashTenderFields("pp-cash")}
      <label>Notes <input id="pp-notes" placeholder="Optional notes"></label><button id="p-pay-add">Record payment</button>
      <button type="button" class="secondary" id="pp-split">Split Payment</button></div>
    ${types.credit_mode === "offline" ? '<p class="sub">Run Credit payments on your terminal before recording them.</p>' : ""}
    ${openingPaid > 0 ? `<p class="sub">Previously recorded payments ${money(openingPaid / 100)}</p>` : ""}
    ${openingPaid < 0 ? '<p class="finance-note">Payment entries exceed the stored proposal payment total.</p>' : ""}
    <div class="sub">Payments applied ${money(paid / 100)} · Balance ${grand == null ? "Unknown" : money((Math.round(Number(grand) * 100) - paid) / 100)}</div>`;
  return d.rows || [];
}
async function renderProposalSections(pid, local, proposalType, reviewed) {
  const d = await jget(`/api/proposal/${pid}/sections`).catch(() => ({sections: [], items: []}));
  const sections = d.sections || [];
  const items = d.items || [];
  const bySec = {};
  for (const it of items) {
    const k = it.section_id || 0;
    (bySec[k] = bySec[k] || []).push(it);
  }
  const weddingChoices = {"Bridal Flowers": ["Bouquet", "Headpiece", "Bouquet to Throw", "Other"],
    "Bridal Party": ["Bridesmaids", "Flower Girl", "Headpieces", "Bride's Bouquet", "Maid of Honor Bouquet", "Other"],
    "Boutonnieres": ["Groom", "Best Man", "Groomsmen", "Fathers", "Grandfathers", "Other"],
    "Corsages": ["Mother of the Bride", "Mother of the Groom", "Grandmothers", "Other"],
    "Ceremony": ["Main Altar", "Aisle Runner", "Other", "Rental"],
    "Reception": ["Centerpieces", "Cake - Top", "Cake - Middle", "Cake - Base", "Other", "Cake Flowers", "Toss Bouquet"],
    "Other": ["Other"], "Delivery/Setup": ["Delivery", "Setup", "Delivery and Setup", "Repurposing", "Other"]};
  let html = "";
  for (const s of sections) {
    const list = bySec[s.id] || [];
    html += `<div class="note"><b>${esc(s.name)}</b>
      <table class="grid"><thead><tr><th>item</th><th>qty</th><th>price</th><th>total</th><th></th></tr></thead>
      <tbody>${list.map(it => `<tr>
        <td>${esc(it.name)}${it.description ? `<div class="sub">${esc(it.description)}</div>` : ""}</td><td class="num">${it.qty}</td><td class="num">${money(it.price)}</td><td class="num">${money(it.row_total)}</td>
        <td class="act"><button class="mini pi-edit" data-iid="${it.id}">Edit</button>
        <button class="mini secondary pi-build" data-iid="${it.id}">Flowers/Supplies${it.recipe?.lines?.length ? " ("+it.recipe.lines.length+")" : ""}</button> <button class="mini pi-del" data-iid="${it.id}">✕</button></td></tr>`).join("")}</tbody></table>
      <div class="proposal-item-entry"><label class="proposal-item-name">Item <input class="pi-name" data-sec="${s.id}" list="proposal-choices-${s.id}" placeholder="Item name *"></label>
        <datalist id="proposal-choices-${s.id}">${(proposalType === "wedding" ? (weddingChoices[s.name] || []) : []).map(choice => `<option value="${esc(choice)}"></option>`).join("")}</datalist>
        <label class="proposal-item-description">Description <input class="pi-description" data-sec="${s.id}" placeholder="Description or design notes" maxlength="4000"></label>
        <label>Qty <input class="pi-qty" data-sec="${s.id}" type="number" step="1" placeholder="Qty"></label>
        <label>Price ($) <input class="pi-price" data-sec="${s.id}" type="number" step="0.01" placeholder="Price"></label>
        <button class="mini pi-add" data-pid="${pid}" data-sec="${s.id}">add item</button>
        <button type="button" class="mini secondary pi-build" data-sec="${s.id}">+ Flowers/Supplies</button></div></div>`;
  }
  const noSec = items.filter(it => !sections.find(s => String(s.id) === String(it.section_id)));
  if (noSec.length) {
    html += `<div class="note"><b>(no section)</b>
      <table class="grid"><tbody>${noSec.map(it => `<tr><td>${esc(it.name)}</td><td class="num">${it.qty}</td><td class="num">${money(it.price)}</td><td class="num">${money(it.row_total)}</td>
        <td><button class="mini pi-edit" data-iid="${it.id}">Edit</button>
        <button class="mini secondary pi-build" data-iid="${it.id}">Flowers/Supplies</button></td></tr>`).join("")}</tbody></table></div>`;
  }
  if (!$("#p-sections")) return;
  $("#p-sections").innerHTML = `<h3>Sections and items</h3>
    ${reviewed ? '<p class="sub">Changing the item subtotal recalculates tax at the saved rate. Separate charges stay the same.</p>' :
      local ? '<p class="sub">Use the quoted unit price for each item.</p>' : '<p class="sub">The imported total is separate from the item list. An administrator must review the original pricing before editing separate fees.</p>'}
    <div class="proposal-section-entry"><label>Section name <input id="p-section-name" maxlength="80"></label><button id="p-section-add">Add section</button></div>` + html;
  $("#p-section-add").onclick = async () => {
    try { await jpost(`/api/proposal/${pid}/sections`, {name: $("#p-section-name").value}); await renderProposalSections(pid, local, proposalType, reviewed); }
    catch (err) { toast(err.message, false); }
  };
  $("#p-sections").querySelectorAll(".pi-edit, .pi-build").forEach(button => button.onclick = () => {
    const sec = button.dataset.sec;
    const entry = button.closest(".proposal-item-entry");
    const item = entry ? {section_id: sec, name: entry.querySelector(".pi-name").value,
      description: entry.querySelector(".pi-description").value,
      qty: entry.querySelector(".pi-qty").value || 1, price: entry.querySelector(".pi-price").value} :
      items.find(row => String(row.id) === button.dataset.iid);
    const dialog = document.createElement("dialog");
    dialog.className = "proposal-email-dialog pc-dialog";
    dialog.setAttribute("aria-labelledby", "edit-item-title");
    dialog.innerHTML = `<form>
      <h2 id="edit-item-title">${entry ? "Add" : "Edit"} event item</h2>
      <label class="proposal-field">Item <input name="item" required autofocus list="proposal-choices-${item.section_id}"></label>
      <label class="proposal-field">Description <textarea name="description" rows="4" maxlength="4000"></textarea></label>
      <div class="proposal-form-grid">
        <label>Quantity <input name="qty" type="number" step="any" required></label>
        <label>Unit price ($) <input name="price" type="number" step="0.01" required></label>
      </div>
      <p role="alert" class="err"></p>
      <div class="proposal-actions"><button type="submit">Save item</button>
        <button type="button" class="secondary">Cancel</button></div>
    </form>`;
    const form = dialog.querySelector("form"), fields = form.elements;
    fields.namedItem("item").value = item.name;
    fields.description.value = item.description || "";
    fields.qty.value = item.qty;
    fields.price.value = item.price;
    const save = form.querySelector('[type="submit"]'), cancel = form.querySelector('[type="button"]');
    const recipe = window.ProposalComponents.bindRecipe(form, item.recipe, button.classList.contains("pi-build"));
    cancel.onclick = () => dialog.close();
    dialog.oncancel = event => { if (save.disabled) event.preventDefault(); };
    dialog.onclose = () => dialog.remove();
    form.onsubmit = async event => {
      event.preventDefault();
      if (save.disabled) return;
      save.disabled = cancel.disabled = true;
      const error = form.querySelector('[role="alert"]');
      error.textContent = "";
      try {
        const changed = entry || fields.namedItem("item").value !== item.name ||
          fields.description.value !== (item.description || "") || Number(fields.qty.value) !== Number(item.qty) ||
          Number(fields.price.value) !== Number(item.price);
        const result = await jpost(`/api/proposal/${pid}/items${entry ? "" : "/" + item.id}`, {
          recipe: recipe(), previous_recipe: item.recipe || null,
          ...(changed ? {section_id: Number(item.section_id) || null, name: fields.namedItem("item").value.trim(),
            description: fields.description.value, qty: fields.qty.value, price: fields.price.value} : {})
        });
        if (entry) {
          item.id = result.id;
          entry.querySelectorAll("input").forEach(input=>input.value="");
        }
      } catch (err) {
        error.textContent = err.message;
        save.disabled = cancel.disabled = false;
        return;
      }
      if (!button.isConnected) return;
      dialog.close();
      const top = button.getBoundingClientRect().top;
      const drafts = Array.from(document.querySelectorAll("#p-sections #p-section-name, #p-sections .proposal-item-entry input"), input => [
        input.id ? "#" + input.id : `.${input.className}[data-sec="${input.dataset.sec}"]`, input.value
      ]);
      toast("Item saved");
      try {
        await openProposal(pid);
        const edited = $(`.pi-edit[data-iid="${item.id}"]`);
        if (edited) {
          for (const [selector, value] of drafts) {
            const input = $("#p-sections").querySelector(selector);
            if (input) input.value = value;
          }
          edited.focus({preventScroll: true});
          window.scrollBy(0, edited.getBoundingClientRect().top - top);
        }
      } catch (err) { toast("Item saved. Refresh the proposal to see the update.", false); }
    };
    $("#p-sections").append(dialog);
    dialog.showModal();
  });
  $("#p-sections").querySelectorAll(".pi-add").forEach(b => b.onclick = async () => {
    const sec = b.dataset.sec;
    const body = {section_id: sec === "0" ? null : Number(sec),
                  name: document.querySelector(`.pi-name[data-sec="${sec}"]`).value.trim(),
                  description: document.querySelector(`.pi-description[data-sec="${sec}"]`).value,
                  qty: document.querySelector(`.pi-qty[data-sec="${sec}"]`).value,
                  price: document.querySelector(`.pi-price[data-sec="${sec}"]`).value};
    b.disabled = true;
    try {
      await jpost(`/api/proposal/${pid}/items`, body);
      toast("Item saved");
      if (b.isConnected) await openProposal(pid);
    }
    catch (err) { toast(err.message, false); }
    finally { b.disabled = false; }
  });
  $("#p-sections").querySelectorAll(".pi-del").forEach(b => b.onclick = async () => {
    if (!confirm("Delete this item?")) return;
    try { await jpost(`/api/proposal/${pid}/items/${b.dataset.iid}/delete`, {}); toast("item deleted"); if (b.isConnected) await openProposal(pid); }
    catch (err) { toast(err.message, false); }
  });
}

/* ---------- deliveries ---------- */
const delState = {date: businessDay(), view: "master"};
function delMonth() { return delState.date.slice(0, 7); }  // YYYY-MM

async function renderDeliveries() {
  const day = delState.date;
  const [year, month] = delMonth().split("-").map(Number);
  const modes = [["master", "Master Delivery List"], ["board", "Day board"], ["calendar", "Calendar"], ["sheet", "Route sheets"]];
  $("#view").innerHTML = `${pageHeading(delState.view === "master" ? "Master Delivery List" : "Delivery board", dateLabel(day), actionButton("Print route sheet", 'id="print-route" disabled'))}
    <div class="dispatch-toolbar">
      <label>View <select id="delivery-view">${modes.map(([id,label]) =>
        `<option value="${id}" ${id===delState.view?"selected":""}>${label}</option>`).join("")}</select></label>
      ${delState.view === "calendar" ? `<button id="d-prev-month" class="secondary" aria-label="Previous month">‹</button>
        <strong>${new Date(year, month - 1, 1).toLocaleString("en-US", {month: "long", year: "numeric"})}</strong>
        <button id="d-next-month" class="secondary" aria-label="Next month">›</button>` : ""}
      <label for="d-date">Delivery date</label><input id="d-date" type="date" value="${day}">
      <span id="d-day-total" class="sub" role="status"></span>
    </div>
    <div id="d-master" ${delState.view !== "master" ? "hidden" : ""}></div>
    <div id="d-cal" ${delState.view !== "calendar" ? "hidden" : ""}></div>
    <div id="d-board" ${delState.view !== "board" ? "hidden" : ""}></div>
    <div id="d-sheet" ${delState.view !== "sheet" ? "hidden" : ""}></div>`;
  $("#delivery-view").onchange = event => {
    delState.view = event.target.value;
    renderDeliveries();
  };
  if (delState.view === "calendar") {
    $("#d-prev-month").onclick = () => shiftMonth(-1);
    $("#d-next-month").onclick = () => shiftMonth(1);
  }
  $("#print-route").onclick = () => terminalPrint.report($("#view"), "Delivery route sheet");
  $("#d-date").onchange = event => {
    delState.date = event.target.value || delState.date;
    renderDeliveries();
  };
  if (delState.view === "master") {
    $("#print-route").hidden = true;
    const target = $("#d-master");
    try { await renderDispatch(target, day); }
    catch (error) { target.textContent = error.message; }
    return;
  }
  await Promise.all([delState.view === "calendar" && drawDeliveryCalendar(), drawRouteSheet()]);
}
function shiftMonth(delta) {
  const [y, m] = delMonth().split("-").map(Number);
  const d = new Date(y, m - 1 + delta, 1);
  delState.date = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-01`;
  renderDeliveries();
}
async function drawDeliveryCalendar() {
  const calendar = $("#d-cal");
  const [y, m] = delMonth().split("-").map(Number);
  const s = await jget(`/api/deliveries/summary?year=${y}&month=${m}`);
  if (!calendar.isConnected) return;
  const byDay = {};
  s.days.forEach(d => { byDay[d.d] = d; });
  const first = new Date(y, m - 1, 1);
  const daysIn = new Date(y, m, 0).getDate();
  const startDow = first.getDay();  // 0=Sun
  let cells = "";
  for (let i = 0; i < startDow; i++) cells += "<span class='cal-cell empty'></span>";
  for (let d = 1; d <= daysIn; d++) {
    const iso = `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
    const rec = byDay[iso];
    cells += `<button class="cal-cell ${iso === delState.date ? "today" : ""} ${rec ? "has" : ""}"
      data-d="${iso}">${d}${rec ? `<span class="cal-n">${rec.n}</span>` : ""}</button>`;
  }
  calendar.innerHTML = `<div class="cal-head">${["S","M","T","W","T","F","S"].map(d => `<span>${d}</span>`).join("")}</div>
    <div class="cal-grid">${cells}</div>`;
  calendar.querySelectorAll("button[data-d]").forEach(b => b.onclick = () => {
    delState.date = b.dataset.d;
    delState.view = "board";
    renderDeliveries();
  });
}
async function drawRouteSheet() {
  const sheet = $("#d-sheet");
  const date = delState.date;
  const d = await jget("/api/deliveries?date=" + date).catch(error => ({error: error.message}));
  if (!sheet.isConnected) return;
  if (!Array.isArray(d.rows)) {
    $("#d-day-total").textContent = d.error || "Delivery stops could not be loaded.";
    return;
  }
  const stops = d.rows.filter(row => !row.is_draft && !/cancel|void/i.test(row.detail_status || ""));
  const count = stops.length;
  $("#d-day-total").textContent = `${count} ${count === 1 ? "delivery stop" : "delivery stops"}`;
  if (delState.view === "board") renderDispatchBoard({...d, rows: stops});
  $("#print-route").disabled = !count;
  if (!count) { sheet.innerHTML = `<section class="sub">No deliveries scheduled for ${esc(dateLabel(date, "short"))}.</section>`; return; }
  sheet.innerHTML = `
    <section><h3>Route sheet · ${esc(dateLabel(date, "short"))}</h3>
    <div class="table-scroll"><table class="grid"><thead><tr><th>Order</th><th>Recipient</th><th>Address</th><th>Phone</th>
      <th>Instructions</th><th>Status</th><th>Taken by</th><th>Order type</th><th>Total</th><th>Directions</th></tr></thead>
    <tbody>${stops.map((r, index) => `<tr data-eid="${r.entity_id}">
      <td class="num">${esc(r.increment_id)}</td>
      <td class="contact-lines">${esc(r.recipient_name || r.shipping_name || "Recipient unavailable")}</td>
      <td class="contact-lines">${esc(r.display_address || r.directions_destination || "Address needed")}</td>
      <td>${esc(r.phone || "")}</td>
      <td class="contact-lines">${esc(r.delivery_instructions || "—")}</td>
      <td><span class="pill" data-s="${esc(r.detail_status)}">${esc(r.detail_status)}</span></td>
      <td>${esc(r.employee || "")}</td>
      <td class="sub">${esc(r.order_type || "")}</td>
      <td class="num">${money(r.grand_total)}</td>
      <td>${r.directions_destination ? `<button type="button" class="mini" data-directions="${index}">Directions ↗</button>` : ""}</td></tr>`).join("")}</tbody></table></div></section>`;
  sheet.querySelectorAll("tr[data-eid]").forEach(tr => tr.onclick = () => openOrder(tr.dataset.eid, () => show("deliveries")));
  sheet.querySelectorAll("[data-directions]").forEach(button => button.onclick = event => {
    event.stopPropagation();
    const stop = stops[button.dataset.directions];
    openDeliveryDirections(stop.directions_origin || d.directions_origin, stop.directions_destination);
  });
}

/* ---------- orders workspace ---------- */
let orderFiltersOpen = false;
const ORDER_FILTERS = {
  status: ["Status", "All statuses", "statuses"],
  type: ["Order type", "All types", "types"],
  channel: ["Channel", "All channels", "channels"],
  employee: ["Taken by", "All employees", "employees"],
  designer: ["Designer", "All designers", "designers"],
  payment_review: ["Payment review"],
  date_from: ["Order date from"],
  date_to: ["Order date through"],
};

function createOrderSelection() {
  const items = new Map();
  return {
    get size() { return items.size; },
    has(id) { return items.has(Number(id)); },
    clear() { items.clear(); },
    select(row, checked) {
      if (checked) items.set(Number(row.entity_id), {entity_id: Number(row.entity_id), status_revision: row.status_revision});
      else items.delete(Number(row.entity_id));
    },
    page(rows, checked) { rows.forEach(row => this.select(row, checked)); },
    replace(rows) { this.clear(); this.page(rows, true); },
    payload() { return [...items.values()].map(item => ({...item})); },
  };
}

function orderStatusOptions(current = null, canComplete = true) {
  const placeholder = current === null ? '<option value="">Choose status</option>'
    : STATUSES.includes(current) ? "" : `<option value="" selected disabled>${esc(current || "Unassigned")}</option>`;
  return placeholder + STATUSES.map(status => {
    const disabled = status === "Cancelled" && !permissions("approvals") || status === "Taken/Delivered" && !canComplete;
    return `<option${status === current ? " selected" : ""}${disabled ? " disabled" : ""}>${status}</option>`;
  }).join("");
}

async function renderOrders(returnTo) {
  const view = $("#view");
  const select = key => {
    const [label, placeholder] = ORDER_FILTERS[key], saved = state.filters[key];
    return `<div class="order-field"><label for="order-filter-${key}">${label}</label>
      <select id="order-filter-${key}" name="${key}" data-filter-options><option value="">${placeholder}</option>
      ${saved ? `<option value="${esc(saved)}" selected>${esc(saved)}</option>` : ""}</select></div>`;
  };
  view.innerHTML = `${pageHeading("Orders")}
    <details id="order-search-panel" class="panel order-filters"${orderFiltersOpen ? " open" : ""}>
      <summary>Find orders and filters</summary>
    <form id="order-filters" aria-label="Filter orders">
      <div class="order-filter-fields">
        <label class="order-search-field">Find orders <input type="search" name="q" maxlength="200" value="${esc(state.q)}"
          placeholder="Order number, customer, recipient or card message">
          ${canSearchCards() ? '<span class="sub">Enter the last 4 digits of a card, or use <strong>card:1234</strong> for card matches only.</span>' : ""}</label>
        ${select("status")}${select("type")}
        <label>Order date from <input type="date" name="date_from" value="${esc(state.filters.date_from)}"></label>
        <label>Order date through <input type="date" name="date_to" value="${esc(state.filters.date_to)}"></label>
      </div>
      <details class="order-filters-more"${state.filters.channel || state.filters.employee || state.filters.designer || state.filters.payment_review ? " open" : ""}>
        <summary>More filters</summary><div class="order-filter-fields">
          ${select("channel")}${select("employee")}${select("designer")}
          <label>Payment review <select name="payment_review">
            <option value="">All orders</option>
            <option value="missing"${state.filters.payment_review === "missing" ? " selected" : ""}>No payment recorded</option>
          </select></label>
        </div>
      </details>
      <p id="order-filter-feedback" class="err" role="alert" hidden></p>
      <div class="heading-actions">
        <button type="submit">Apply filters</button>
        <button type="button" class="secondary" id="order-clear-filters">Clear filters</button>
      </div>
    </form>
    </details>
    <section class="panel order-results" aria-labelledby="order-results-title">
      <div class="panel-heading">
        <div><h2 id="order-results-title" tabindex="-1">Order results</h2><p id="order-result-count" class="sub" role="status"></p></div>
        <div class="bar order-sort-controls">
          <div class="order-field"><label for="order-sort">Sort by</label><select id="order-sort">${SORT_LABELS.map(([key, label]) =>
            `<option value="${key}"${key === state.sort ? " selected" : ""}>${label}</option>`).join("")}</select></div>
          <div class="order-field"><label for="order-direction">Direction</label><select id="order-direction">
            <option value="DESC"${state.dir === "DESC" ? " selected" : ""}>Descending</option>
            <option value="ASC"${state.dir === "ASC" ? " selected" : ""}>Ascending</option>
          </select></div>
        </div>
      </div>
      <div id="order-column-settings"></div>
      <div id="order-active-filters" class="order-active-filters" role="group" aria-label="Active filters"></div>
      <section id="order-bulk-actions" class="order-bulk-actions" aria-label="Update selected order statuses">
        <div class="bar"><strong id="order-selection-count" role="status">0 selected</strong>
          <button type="button" class="secondary" id="order-select-all" disabled>Select all matching orders</button>
          <button type="button" class="secondary" id="order-clear-selection" disabled>Clear selection</button>
          <button type="button" class="secondary" id="order-refresh-selection" disabled>Refresh selection</button></div>
        <form id="order-bulk-status-form" class="bar">
          <label>New status <select id="order-bulk-status">${orderStatusOptions()}</select></label>
          <button type="submit" id="order-apply-status" disabled>Update selected orders</button>
        </form>
        <p class="sub">Select orders on this page, or all matching orders across pages. Changing filters clears the selection.</p>
        <p id="order-bulk-feedback" role="status" hidden></p>
      </section>
      <div id="order-result-table"></div>
    </section>`;
  const form = $("#order-filters"), fields = form.elements, feedback = $("#order-filter-feedback");
  const searchPanel = $("#order-search-panel");
  searchPanel.ontoggle = () => {
    orderFiltersOpen = searchPanel.open;
    if (searchPanel.open) loadOptions();
  };
  const heading = $("#order-results-title"), count = $("#order-result-count"), results = $("#order-result-table");
  const activeFilters = $("#order-active-filters"), clear = $("#order-clear-filters");
  const sort = $("#order-sort"), direction = $("#order-direction");
  let request = 0, columnPreferences = null, columnSignature = "";
  const selection = createOrderSelection();
  const bulkForm = $("#order-bulk-status-form"), bulkStatus = $("#order-bulk-status");
  const selectAll = $("#order-select-all"), clearSelection = $("#order-clear-selection");
  const refreshSelection = $("#order-refresh-selection"), applyStatus = $("#order-apply-status");
  const selectionCount = $("#order-selection-count"), bulkFeedback = $("#order-bulk-feedback");
  let pageRows = [], matchingTotal = 0, selectionScope = "", bulkBusy = false, loadingOrders = false;
  function updateSelectionControls() {
    selectionCount.textContent = `${formatCount(selection.size)} selected${selection.size ? " across pages" : ""}`;
    selectAll.textContent = `Select all ${formatCount(matchingTotal)} matching orders`;
    selectAll.disabled = bulkBusy || loadingOrders || !matchingTotal;
    clearSelection.disabled = refreshSelection.disabled = bulkBusy || !selection.size;
    bulkStatus.disabled = bulkBusy || loadingOrders;
    applyStatus.disabled = bulkBusy || loadingOrders || !selection.size || !bulkStatus.value;
    applyStatus.textContent = bulkBusy ? "Working…" : `Update ${formatCount(selection.size)} selected orders`;
    const selectedHere = pageRows.filter(row => selection.has(row.entity_id)).length;
    const header = results.querySelector("[data-select-order-page]");
    if (header) {
      header.checked = pageRows.length > 0 && selectedHere === pageRows.length;
      header.indeterminate = selectedHere > 0 && selectedHere < pageRows.length;
      header.disabled = bulkBusy || loadingOrders;
    }
    for (const checkbox of results.querySelectorAll("[data-select-order]")) {
      checkbox.checked = selection.has(checkbox.dataset.selectOrder);
      checkbox.disabled = bulkBusy || loadingOrders;
      checkbox.closest("tr").classList.toggle("order-selected", checkbox.checked);
    }
  }
  function bulkMessage(message, error = false) {
    bulkFeedback.textContent = message;
    bulkFeedback.hidden = !message;
    bulkFeedback.className = error ? "err" : "";
    bulkFeedback.setAttribute("role", error ? "alert" : "status");
  }
  clearSelection.onclick = () => { selection.clear(); updateSelectionControls(); bulkMessage(""); };
  bulkStatus.onchange = updateSelectionControls;
  selectAll.onclick = async () => {
    if (bulkBusy || loadingOrders) return;
    bulkBusy = true;
    const current = request;
    updateSelectionControls();
    bulkMessage("Selecting all matching orders…");
    try {
      const data = await jget("/api/orders/status-selection?" + filterParams());
      if (!results.isConnected || current !== request) return;
      selection.replace(data.rows);
      matchingTotal = data.total;
      bulkMessage(`All ${formatCount(data.total)} matching orders selected, including other pages.`);
    } catch (error) {
      if (results.isConnected && current === request) bulkMessage(error.message, true);
    } finally { bulkBusy = false; if (results.isConnected) updateSelectionControls(); }
  };
  refreshSelection.onclick = () => { selection.clear(); bulkMessage("Selection cleared. Select the refreshed orders again."); return loadOrders(); };
  bulkForm.onsubmit = async event => {
    event.preventDefault();
    if (bulkBusy || loadingOrders || !selection.size || !bulkStatus.value) return;
    const status = bulkStatus.value, orders = selection.payload();
    if (!confirm(`Update ${formatCount(orders.length)} selected orders to “${status}”? This includes selected orders on other pages. No orders will change if any selected order fails validation.`)) return;
    bulkBusy = true;
    updateSelectionControls();
    bulkMessage("Updating selected orders…");
    try {
      const data = await jpost("/api/orders/bulk-status", {orders, status});
      if (!results.isConnected) return;
      selection.clear();
      bulkStatus.value = "";
      bulkMessage(`${formatCount(data.updated)} orders updated to ${data.status}. ${formatCount(data.unchanged)} already had that status.`);
      await loadOrders();
    } catch (error) {
      if (results.isConnected) bulkMessage(error.message + " If the connection was lost, refresh and check the current statuses before retrying.", true);
    } finally { bulkBusy = false; if (results.isConnected) updateSelectionControls(); }
  };
  const columnSettings = $("#order-column-settings");
  function showColumnSettings(preferences) {
    columnPreferences = preferences;
    const signature = JSON.stringify(preferences);
    if (signature === columnSignature || columnSettings.dataset.saving) return;
    columnSignature = signature;
    bindOrderColumnChooser(columnSettings, preferences, saved => {
      columnSignature = "";
      showColumnSettings(saved);
      loadOrders();
    });
  }

  function applyFilters() {
    const filters = Object.fromEntries(Object.keys(ORDER_FILTERS).map(key => [key, fields[key].value]));
    const invalidDates = filters.date_from && filters.date_to && filters.date_from > filters.date_to;
    fields.date_to.setCustomValidity(invalidDates ? "The through date must be on or after the from date." : "");
    if (!form.reportValidity()) return;
    Object.assign(state, {q: fields.q.value.trim(), filters, page: 1});
    loadOrders();
  }

  form.onsubmit = event => { event.preventDefault(); applyFilters(); };
  fields.date_from.oninput = fields.date_to.oninput = () => fields.date_to.setCustomValidity("");
  clear.onclick = () => {
    for (const key of ["q", ...Object.keys(ORDER_FILTERS)]) fields[key].value = "";
    fields.date_to.setCustomValidity("");
    Object.assign(state, {q: "", filters: {}, page: 1});
    fields.q.focus();
    loadOrders();
  };
  for (const control of [sort, direction]) control.onchange = () => {
    Object.assign(state, {sort: sort.value, dir: direction.value, page: 1});
    loadOrders();
  };
  function updateClearButton() {
    clear.disabled = !state.q && !Object.values(state.filters).some(Boolean) &&
      !["q", ...Object.keys(ORDER_FILTERS)].some(key => fields[key].value);
  }
  form.oninput = updateClearButton;

  let options;
  function loadOptions() {
    if (options) return options;
    options = jget("/api/filters").then(data => {
      if (!form.isConnected) return;
      feedback.hidden = true;
      for (const field of form.querySelectorAll("[data-filter-options]")) {
        const value = field.value, [, placeholder, key] = ORDER_FILTERS[field.name];
        const choices = new Set((data[key] || []).filter(Boolean));
        if (value) choices.add(value);
        field.replaceChildren(new Option(placeholder, ""), ...[...choices].map(label => new Option(label, label)));
        field.value = value;
      }
    }).catch(error => {
      if (!form.isConnected) return;
      options = null;
      feedback.textContent = error.message;
      feedback.hidden = false;
    });
    return options;
  }

  async function loadOrders(restore) {
    const current = ++request;
    const scope = JSON.stringify([state.q, state.filters]);
    if (scope !== selectionScope) { selection.clear(); selectionScope = scope; bulkMessage(""); }
    loadingOrders = true;
    pageRows = [];
    updateSelectionControls();
    orderDetailRequest++;
    const active = [["q", state.q], ...Object.entries(state.filters)].filter(([, value]) => value);
    updateClearButton();
    activeFilters.hidden = !active.length;
    activeFilters.innerHTML = active.map(([key, value]) => {
      const label = key === "q" ? "Search" : ORDER_FILTERS[key][0];
      const display = key === "payment_review" ? "No payment recorded"
        : fields[key].type === "date" ? dateLabel(value, "short") : value;
      return `<button type="button" class="secondary" data-remove-order-filter="${key}"
        aria-label="Remove ${label} filter ${esc(display)}">${label} · ${esc(display)} <span aria-hidden="true">×</span></button>`;
    }).join("") + cardSearchToggle(state.q) + (state.filters.payment_review === "missing"
      ? '<p class="notice">Verify each payment against a terminal receipt or shop record. Use Record payment / Mark paid only if you can confirm the full balance was received. Payments post to the current register today and may send an automatic receipt.</p>' : "");
    for (const button of activeFilters.querySelectorAll("button")) button.onclick = () => {
      if (button.dataset.cardQuery) {
        fields.q.value = state.q = button.dataset.cardQuery;
        state.page = 1;
        return loadOrders();
      }
      const key = button.dataset.removeOrderFilter;
      fields[key].value = "";
      if (key === "q") state.q = "";
      else delete state.filters[key];
      state.page = 1;
      fields.date_to.setCustomValidity("");
      for (let panel = fields[key].closest("details"); panel; panel = panel.parentElement.closest("details")) {
        panel.open = true;
      }
      fields[key].focus();
      loadOrders();
    };
    count.textContent = "Loading orders…";
    results.replaceChildren();
    try {
      const query = filterParams();
      // Paint the page held by this ticket's Back callback, then refresh it.
      // Never carry a preview through a local write or into another session.
      const preview = restore?.snapshot;
      const reuse = preview && preview.query === String(query) && preview.staff === activeStaff &&
        preview.version === orderWriteVersion && Date.now() - preview.time < 60000;
      if (reuse) {
        paint(preview.data, restore, preview.time);
        count.textContent += " · Refreshing…";
        updateSelectionControls();
      }
      const r = await jget("/api/orders?" + query);
      if (!results.isConnected || current !== request) return;
      if (reuse && JSON.stringify(r) === JSON.stringify(preview.data)) {
        count.textContent = count.textContent.replace(" · Refreshing…", "");
        return;
      }
      return paint(r, restore, Date.now());
    } catch (error) {
      if (!results.isConnected || current !== request) return;
      matchingTotal = 0;
      pageRows = [];
      count.textContent = "Orders could not load.";
      results.innerHTML = `<p class="err">${esc(error.message)}</p><button type="button" class="secondary">Retry</button>`;
      results.querySelector("button").onclick = () => loadOrders();
    } finally {
      if (results.isConnected && current === request) { loadingOrders = false; updateSelectionControls(); }
    }

    function paint(r, restore, time) {
      pageRows = r.rows;
      matchingTotal = r.total;
      showColumnSettings(r.column_preferences);
      const pages = Math.max(1, Math.ceil(r.total / r.pageSize));
      if (r.page > pages) {
        state.page = pages;
        return loadOrders(restore);
      }
      const from = (r.page - 1) * r.pageSize + 1;
      const to = Math.min(r.total, r.page * r.pageSize);
      const label = r.total === 1 ? "order" : "orders";
      count.textContent = r.total ? `Showing ${formatCount(from)}–${formatCount(to)} of ${formatCount(r.total)} ${label}` : "0 orders";
      results.innerHTML = r.rows.length ? orderResultTable(r.rows, columnPreferences, selection) + `<div class="pager order-pager">
        <button type="button" class="secondary" data-order-page="${r.page - 1}"${r.page <= 1 ? " disabled" : ""}>Previous</button>
        <span>Page ${formatCount(r.page)} of ${formatCount(pages)}</span>
        <button type="button" class="secondary" data-order-page="${r.page + 1}"${r.page >= pages ? " disabled" : ""}>Next</button>
      </div>` : '<p class="empty-state">No orders match these filters.</p>';

      const pageCheckbox = results.querySelector("[data-select-order-page]");
      if (pageCheckbox) pageCheckbox.onchange = () => { selection.page(pageRows, pageCheckbox.checked); updateSelectionControls(); };
      for (const checkbox of results.querySelectorAll("[data-select-order]")) {
        checkbox.onclick = event => event.stopPropagation();
        checkbox.onchange = () => {
          const row = pageRows.find(row => String(row.entity_id) === checkbox.dataset.selectOrder);
          selection.select(row, checkbox.checked);
          updateSelectionControls();
        };
      }

      for (const button of results.querySelectorAll("[data-sort]")) button.onclick = () => {
        const key = button.dataset.sort;
        state.dir = state.sort === key && state.dir === "DESC" ? "ASC" : "DESC";
        state.sort = sort.value = key;
        direction.value = state.dir;
        state.page = 1;
        loadOrders({sort: key});
      };
      for (const button of results.querySelectorAll("[data-order-page]")) button.onclick = () => {
        state.page = Number(button.dataset.orderPage);
        loadOrders({page: true});
      };
      const table = results.querySelector(".order-table-scroll");
      const snapshot = {data: r, query: String(filterParams()), staff: activeStaff, version: orderWriteVersion, time};
      let opening = false;
      for (const row of results.querySelectorAll("tr[data-eid]")) row.onclick = async () => {
        if (opening) return;
        opening = true;
        const position = {id: row.dataset.eid, top: window.scrollY, left: table.scrollLeft, snapshot};
        const choices = {page: state.page, sort: state.sort, dir: state.dir, q: state.q, filters: {...state.filters}};
        try {
          await openOrder(position.id, () => {
            Object.assign(state, choices);
            setWorkspace("orders");
            return renderOrders(position);
          });
        } catch (error) {
          if (results.isConnected) toast(error.message, false);
        } finally {
          opening = false;
        }
      };
      bindSearchCustomerReferences(results, () => {
        setWorkspace("orders");
        return renderOrders();
      });
      if (restore?.id) {
        const order = [...results.querySelectorAll("[data-open-order]")].find(button => button.dataset.openOrder === restore.id);
        if (!order) count.textContent += ". The order you opened is no longer on this page.";
        (order || heading).focus({preventScroll: true});
        window.scrollTo(0, restore.top);
        const rect = (order || heading).getBoundingClientRect();
        if (rect.top < 0 || rect.bottom > innerHeight) (order || heading).scrollIntoView({block: "nearest"});
        if (table) table.scrollLeft = restore.left;
      } else if (restore?.sort) {
        results.querySelector(`[data-sort="${restore.sort}"]`)?.focus();
      } else if (restore?.page) {
        (results.querySelector("[data-open-order]") || heading).focus();
      }
    }
  }

  if (searchPanel.open) loadOptions();
  await loadOrders(returnTo);
}

function wireOrderStatus(row) {
  if (!row.wire_out_status) return statusBadge(row.detail_status);
  const wire = row.wire_out_status;
  return `<span class="pill wire-status" data-wire-state="${esc(wire.state)}">${esc(wire.label)}</span>`
    + (wire.error ? `<div class="err">${esc(wire.error)}</div>` : "");
}

const ORDER_COLUMN_LABELS = {
  order: "Order", customer: "Customer", recipient: "Recipient", status: "Status", delivery: "Fulfillment date",
  created: "Order date", type: "Order type", total: "Total", employee: "Taken by", designer: "Designer",
  ticket: "Ticket printed", prints: "Archived prints",
};
const DEFAULT_ORDER_LIST_COLUMNS = Object.keys(ORDER_COLUMN_LABELS).filter(key => !["employee", "designer"].includes(key));

function visibleOrderColumns(preferences) {
  const selected = Array.isArray(preferences?.columns) && preferences.columns.length ? preferences.columns : DEFAULT_ORDER_LIST_COLUMNS;
  return Object.keys(ORDER_COLUMN_LABELS).filter(key => key === "order" || selected.includes(key));
}

function bindOrderColumnChooser(container, preferences, onSaved) {
  if (!preferences) return;
  const wasOpen = Boolean(container.querySelector("details")?.open);
  const columns = new Set(visibleOrderColumns(preferences));
  container.innerHTML = `<details class="order-column-chooser"><summary>Choose columns</summary>
    <p class="sub">Saved to your login profile. Order stays visible so you can open tickets.</p>
    <form aria-label="Choose order list columns"><div class="order-column-options">${preferences.available
      .filter(column => column.key in ORDER_COLUMN_LABELS).map(column => `<label><input type="checkbox" data-order-column="${esc(column.key)}"
        ${columns.has(column.key) ? "checked" : ""} ${column.required ? "disabled" : ""}> ${esc(column.label)}</label>`).join("")}</div>
      <div class="bar"><button type="submit">Apply columns</button>
        <button type="button" class="secondary" data-reset-columns>Reset to default</button></div>
      <p role="status" data-column-feedback></p></form></details>`;
  container.querySelector("details").open = wasOpen;
  const form = container.querySelector("form"), reset = form.querySelector("[data-reset-columns]");
  let saving = false;
  async function save(useDefault) {
    if (saving) return;
    saving = true;
    container.dataset.saving = "1";
    const controls = [...form.querySelectorAll("button,input")];
    const disabled = controls.map(control => control.disabled);
    const selected = [...form.querySelectorAll("[data-order-column]:checked")].map(input => input.dataset.orderColumn);
    controls.forEach(control => { control.disabled = true; });
    const status = form.querySelector("[data-column-feedback]");
    status.textContent = "Saving column preferences…";
    try {
      const result = await jpost("/api/staff/order-columns", useDefault ? {reset: true} : {columns: selected});
      delete container.dataset.saving;
      if (!container.isConnected) return;
      onSaved(result);
      container.querySelector("details").open = true;
      container.querySelector("[data-column-feedback]").textContent = useDefault ? "Default columns restored for your login." : "Columns saved to your login profile.";
      container.querySelector(useDefault ? "[data-reset-columns]" : '[type="submit"]').focus();
    } catch (error) {
      if (container.isConnected) status.textContent = error.message;
    } finally {
      delete container.dataset.saving;
      saving = false;
      controls.forEach((control, index) => { control.disabled = disabled[index]; });
    }
  }
  form.onsubmit = event => { event.preventDefault(); return save(false); };
  reset.onclick = () => save(true);
}

function searchCustomerReference(row) {
  const name = row.customer_name || row.customer_account_name || "—";
  return row.customer_account_key && mayOpen("customers")
    ? `<button type="button" class="text-button" data-record-customer="${esc(row.customer_account_key)}">${esc(name)}</button>`
    : esc(name);
}

function bindSearchCustomerReferences(container, goBack) {
  for (const button of container.querySelectorAll("[data-record-customer]")) button.onclick = event => {
    event.stopPropagation();
    return renderCustomerDetail(button.dataset.recordCustomer, 1, goBack);
  };
}

function canSearchCards() {
  return typeof activeStaff !== "undefined" && activeStaff?.admin;
}

function cardSearchToggle(query) {
  if (!canSearchCards()) return "";
  const match = /^(card:\s*)?([0-9]{4})$/i.exec((query || "").trim());
  if (!match) return "";
  const next = match[1] ? match[2] : "card:" + match[2];
  return `<button type="button" class="secondary" data-card-query="${next}">${match[1] ? "Include text matches" : "Card matches only"}</button>`;
}

function cardMatchBadge(order) {
  return order.card_match ? ' <span class="pill" data-tone="active">Card match</span>' : "";
}

function orderResultTable(rows, preferences, selection) {
  const columns = visibleOrderColumns(preferences);
  const headings = columns.map(key => {
    const label = ORDER_COLUMN_LABELS[key];
    if (!SORT_LABELS.some(([sort]) => sort === key)) return `<th scope="col">${label}</th>`;
    const active = state.sort === key;
    return `<th scope="col"${active ? ` aria-sort="${state.dir === "DESC" ? "descending" : "ascending"}" class="active"` : ""}>
      <button type="button" class="text-button" data-sort="${key}">${label}${active ? ` <span aria-hidden="true">${state.dir === "DESC" ? "▼" : "▲"}</span>` : ""}</button></th>`;
  }).join("");
  const body = rows.map(row => {
    const prints = Object.entries({invoice: "Invoice", workorder: "Work order", ticket: "Ticket"})
      .filter(([key]) => row["has_" + key]).map(([, label]) => `<span class="print">${label}</span>`).join("");
    const reference = row.increment_id || row.entity_id;
    const cells = {
      order: `<button type="button" class="text-button" data-open-order="${row.entity_id}" aria-label="Open order ${esc(reference)}">${esc(reference)}</button>${cardMatchBadge(row)}`
        + (state.filters.payment_review === "missing" ? `<div class="sub">${esc(row.payment_method_print || "—")}</div>` : ""),
      customer: searchCustomerReference(row) + (row.customer_email ? `<div class="sub">${esc(row.customer_email)}</div>` : ""),
      recipient: esc(row.recipient_name || "—"), status: wireOrderStatus(row),
      delivery: esc(dateLabel(row.delivery_date, "short")),
      created: esc(dateTimeLabel(row.created_at, row.source === "clone", row.selling_location_id ?? 1)),
      type: esc(row.order_type || "—"), total: money(row.grand_total) || "—",
      employee: esc(row.employee || "—"), designer: esc(row.designer || "—"), ticket: ticketPrintBadge(row), prints: prints || "—",
    };
    const checkbox = selection ? `<td class="order-select-cell"><input type="checkbox" data-select-order="${row.entity_id}"
      aria-label="Select order ${esc(reference)}"${selection.has(row.entity_id) ? " checked" : ""}></td>` : "";
    return `<tr data-eid="${row.entity_id}">` + checkbox + columns.map(key => `<td${key === "total" ? ' class="num"' : ""}${key === "status" ? ` data-wire-status="${row.entity_id}" data-local-status="${esc(row.detail_status || "")}"` : ""}>${cells[key]}</td>`).join("") + "</tr>";
  }).join("");
  return `<div class="table-scroll order-table-scroll" style="--order-table-min-width:${Math.max(18, columns.length * 5)}rem" tabindex="0" role="region" aria-label="Orders table">
    <table class="grid"><thead><tr>${selection ? '<th scope="col" class="order-select-cell"><input type="checkbox" data-select-order-page aria-label="Select all orders on this page"></th>' : ""}${headings}</tr></thead><tbody>${body}</tbody></table></div>`;
}

function filterParams() {
  const params = new URLSearchParams({sort: state.sort, dir: state.dir, page: state.page, pageSize: state.pageSize});
  if (state.q) params.set("q", state.q);
  for (const [key, value] of Object.entries(state.filters)) if (value) params.set(key, value);
  return params;
}

/* report join is authoritative (detail-page totals.Tax unreliable 2022-2024) */
function bestTax(o) {
  if (o.financial) return o.financial.tax;
  return moneyAmount(o.tax_reported) ?? moneyAmount(o.tax);
}
function bestGrand(o) {
  if (o.financial) return o.financial.invoice_total;
  return moneyAmount(o.grand_total_reported) ?? moneyAmount(o.grand_total);
}

function wireOrderPaymentSummary(financial) {
  return `<section><h3>Order total</h3><div class="bar"><span>FSN order value <b>${money(financial.invoice_total) || "Not supplied by FSN"}</b></span></div>
    <p class="sub">Payment handled by Flower Shop Network. Provider settlements are recorded in the Wire Service ledger.</p></section>`;
}

/* ---------- order detail ---------- */
function orderText(value, field, fallback) {
  const labels = {sender_text: "Edit sender", recipient_text: "Edit recipient",
    delivery_instructions: "Edit instructions", occasion: "Edit occasion"};
  return `<div class="order-text"><pre data-order-text="${field}">${esc(value || fallback)}</pre>
    ${permissions("approvals") ? `<button type="button" class="text-button" data-edit-order-text="${field}">${labels[field]}</button>` : ""}
    </div>`;
}
function issueOrderRefund(order, onRecorded) {
  const payments = [
    ...(order.checkout_refundable || []).map(row => ({...row, kind:"checkout"})),
    ...(order.refund_collections || []).map(row => ({...row, kind:"collection"})),
  ];
  const dialog = document.createElement("dialog");
  dialog.className = "timeclock-entry";
  dialog.setAttribute("aria-labelledby", "issue-refund-title");
  dialog.innerHTML = `<h2 id="issue-refund-title">Issue refund · ${esc(order.increment_id)}</h2>
    ${payments.length ? `<form class="timeclock-fields" autocomplete="off">
      <label>Payment <select name="payment">${payments.map((row, index) => `<option value="${index}">
        ${esc(row.label)} · ${money(row.remaining_cents / 100)} available${row.kind === "collection" ? " · House account" : ""}
      </option>`).join("")}</select></label>
      ${order.payment_method==="split" && payments.length>1 && payments.every(p=>p.kind==="checkout" && !p.clover)
          ? '<button type="button" class="secondary" data-refund-all>Refund all · review each payment</button><p data-refund-step></p>' : ""}
      <label>Refund amount <input name="amount" type="number" min="0.01" step="0.01" required></label>
      <p data-refund-total></p>
      <label>Reason <textarea name="reason" maxlength="500" required></textarea></label>
      ${activeStaff.admin || activeStaff.permissions?.includes("approve_refunds") ? "" : `<fieldset><legend>Refund approval</legend>
        <p>Ask an administrator or someone authorized to approve refunds at this store to sign in.</p>
        <label>Approver username or email <input name="admin_username" autocomplete="off" autocapitalize="none" maxlength="254" required></label>
        <label>Approver password <input name="admin_password" type="password" autocomplete="off" maxlength="256" required></label>
      </fieldset>`}
      <label><input name="returned" type="checkbox" required> <span data-refund-confirm>Confirm the refund has been returned to the customer.</span></label>
      <p class="sub" data-refund-guidance>For card payments, issue the refund through your card processor before confirming.</p>
      <p role="alert" data-refund-error></p>
      <div class="bar"><button type="submit">Record refund</button><button type="button" data-full-account-void hidden>Review full account payment void</button>
        <button type="button" class="secondary" data-close-refund>Cancel</button></div></form>`
     : `<p>${order.removed ? "This order was removed after the refund." :
       (activeStaff.register == null ? "Select the order’s selling location and an active register." :
         "There is no refundable payment at this register. Review payments from other locations or imported payments in Accounting.")}</p>
       <button type="button" data-close-refund>Close</button>`}`;
  document.body.append(dialog);
  dialog.addEventListener("close", () => dialog.remove(), {once:true});
  dialog.querySelector("[data-close-refund]").onclick = () => dialog.close();
  dialog.addEventListener("cancel",event=>{
    if(dialog.dataset.posting)event.preventDefault();
  });
  const form = dialog.querySelector("form");
  if (!form) { dialog.showModal(); return; }

  const fields = form.elements;
  const selected = () => payments[Number(fields.payment.value)];
  const amount = () => Math.round(Number(fields.amount.value) * 100);
  const total = (payment, cents) => {
    if (payment.kind !== "collection") return cents;
    const refunded = BigInt(payment.cents - payment.remaining_cents + cents);
    const fee = Number(refunded * BigInt(payment.fee_cents) / BigInt(payment.cents)) - payment.refunded_fee_cents;
    const tax = Number(refunded * BigInt(payment.fee_tax_cents) / BigInt(payment.cents)) - payment.refunded_tax_cents;
    return cents + fee + tax;
  };
  const preview = () => {
    const payment = selected(), cents = amount();
    fields.returned.checked = false;
    dialog.querySelector("[data-refund-confirm]").textContent=payment.gateway_linked?"Authorize CardPointe to return this amount to the original card.":"Confirm the refund has been returned to the customer.";
    dialog.querySelector("[data-refund-guidance]").textContent=payment.gateway_linked?(payment.kind==="collection"?"The POS will refund principal, proportional card fee and tax to the original card. Partial reversals require settlement.":"The POS will verify the processor reversal before recording it. Do not refund it separately."):"For card payments, issue the refund through your card processor before confirming.";
    const action=form.querySelector('[type="submit"]');
    form.querySelector('[data-full-account-void]').hidden=!(activeStaff.admin && payment.gateway_linked && payment.kind==='collection');
    action.textContent=payment.gateway_linked?"Issue CardPointe refund":"Record refund";
    action.disabled=Boolean(payment.clover);
    if(payment.clover){
      dialog.querySelector("[data-refund-guidance]").textContent="Clover refunds require processor review. This screen cannot reverse Clover payments.";
      dialog.querySelector("[data-refund-confirm]").textContent="Review with the Clover processor.";
      action.textContent="Clover refund unavailable";
    }
    dialog.querySelector("[data-refund-total]").textContent = Number.isSafeInteger(cents) && cents > 0 && cents <= payment.remaining_cents
      ? `Total to return ${money(total(payment, cents) / 100)}` : "";
  };
  const selectPayment = () => {
    const value = (selected().remaining_cents / 100).toFixed(2);
    fields.amount.max = fields.amount.value = value;
    preview();
  };
  fields.payment.onchange = selectPayment;
  fields.amount.oninput = preview;
  selectPayment();
  let lastRequest;
  let fullVoidRequest,fullVoidBusy=false;
  let allIndex=null;
  dialog.addEventListener("close",()=>{
    if(allIndex>0 && allIndex<payments.length)void onRecorded();
  });
  const all=form.querySelector("[data-refund-all]");
  function nextRefund() {
    fields.payment.value=String(allIndex);
    fields.payment.disabled=fields.amount.readOnly=true;
    selectPayment();
    form.querySelector("[data-refund-step]").textContent=
      `Refund ${allIndex+1} of ${payments.length}. Confirm this return before continuing. Completed refunds are saved immediately.`;
  }
  if(all)all.onclick=()=>{
    if(lastRequest?.uncertain || form.querySelector('[type="submit"]').disabled)return;
    allIndex=0;
    all.hidden=true;
    nextRefund();
  };
  form.querySelector('[data-full-account-void]').onclick=async()=>{
    if(fullVoidBusy)return;
    const payment=selected(),feedback=dialog.querySelector('[data-refund-error]');
    const reason=fields.reason.value.trim();
    if(!reason){feedback.textContent='Enter a reason before reviewing the full void.';return;}
    if(lastRequest?.uncertain){feedback.textContent='Resolve the original refund request first.';return;}
    if(fullVoidRequest && (fullVoidRequest.collection_id!==payment.id || fullVoidRequest.reason!==reason)){
      feedback.textContent='Resolve the original full void reference before changing the payment or reason.';return;
    }
    const button=form.querySelector('[data-full-account-void]'),normal=form.querySelector('[type="submit"]');
    fullVoidBusy=true;button.disabled=true;normal.disabled=true;
    try{
      if(!fullVoidRequest){
        const plan=await jpost('/api/settings/cardpointe/production/account-void/preview',{collection_id:payment.id});
        const lines=plan.allocations.map(item=>'Invoice '+item.entity_id+': '+money(item.amount_cents/100)).join('\n');
        if(!confirm('Void the entire card payment '+money(plan.amount_cents/100)+'? This reverses every listed invoice allocation:\n'+lines))return;
        fullVoidRequest={collection_id:payment.id,expected:plan.amount_cents,reason,review_hash:plan.review_hash,
          request_key:crypto.randomUUID?crypto.randomUUID():Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('')};
      }
      await jpost('/api/settings/cardpointe/production/account-void/submit',fullVoidRequest);
      fullVoidRequest=null;dialog.close();toast('Full account payment void recorded.');await onRecorded();
    }catch(error){feedback.textContent=error.message+(fullVoidRequest?' Keep the reference '+fullVoidRequest.request_key+'.':'');}
    finally{fullVoidBusy=false;button.disabled=false;normal.disabled=false;}
  };
  form.onsubmit = async event => {
    event.preventDefault();
    const payment = selected(), cents = amount();
    const feedback = dialog.querySelector("[data-refund-error]");
    if(fullVoidBusy || fullVoidRequest){feedback.textContent="Resolve the original full void reference first.";return;}
    if (!Number.isSafeInteger(cents) || cents <= 0 || cents > payment.remaining_cents || !fields.returned.checked) return;
    const payload = {kind:payment.kind, payment_id:payment.id, cents, reason:fields.reason.value.trim(),
      expected_refund_cents:total(payment, cents),...(payment.gateway_linked?{gateway_refund:true}:{})};
    const fingerprint = JSON.stringify(payload);
    if(lastRequest?.uncertain&&lastRequest.fingerprint!==fingerprint){
      feedback.textContent="Resolve the original refund request before changing its amount or payment.";return;
    }
    if (lastRequest?.fingerprint !== fingerprint) {
      lastRequest = {fingerprint, key:crypto.randomUUID ? crypto.randomUUID() :
        Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, "0")).join("")};
    }
    const button = event.submitter || form.querySelector('[type="submit"]');
    button.disabled = true;
    const fullVoidButton=form.querySelector('[data-full-account-void]');fullVoidButton.disabled=true;
    dialog.dataset.posting="1";
    dialog.querySelector("[data-close-refund]").disabled=true;
    fields.payment.disabled=true;
    try {
      if (fields.admin_password) {
        payload.admin = {username:fields.admin_username.value.trim(), password:fields.admin_password.value};
        fields.admin_password.value = "";
      }
      await jpost(`/api/order/${order.entity_id}/refund`, {...payload, request_key:lastRequest.key});
      if(allIndex!==null && ++allIndex<payments.length){
        lastRequest=null;
        feedback.textContent="Refund recorded.";
        nextRefund();
        return;
      }
      dialog.close();
      toast("Refund recorded.");
      await onRecorded();
    } catch (error) {
      const notSent=payment.gateway_linked && error.status===409 && error.details?.refund_status==="not_sent" && error.details?.request_key===lastRequest.key;
      if(payment.gateway_linked)lastRequest.uncertain=!notSent;
      feedback.textContent = error.message+(payment.gateway_linked&&!notSent?" Keep the reference "+lastRequest.key+".":"");
      fields.admin_password?.focus();
    } finally {
      if (payload.admin) payload.admin.password = "";
      button.disabled = false;
      fullVoidButton.disabled=false;
      delete dialog.dataset.posting;
      dialog.querySelector("[data-close-refund]").disabled=false;
      fields.payment.disabled=allIndex!==null;
    }
  };
  dialog.showModal();
}

function renderInternalCards(panel, rows) {
  if (!panel) return;
  const cards = rows.filter(row => /^xxxx-xxxx-xxxx-[0-9]{4}$/.test(row.card?.number));
  panel.hidden = !cards.length;
  panel.innerHTML = cards.map(({card, row_id}) => {
    const source = card.source === "Floranext" ? "Floranext order" : "Payment #" + row_id;
    return '<div class="internal-card"><div class="internal-card-heading"><h3>Credit Card</h3>' +
      `<span class="sub">${esc(source)}</span></div><dl>` +
      `<div><dt>Card Type</dt><dd>${esc(card.type || "Unavailable")}</dd></div>` +
      `<div><dt>Credit Card Number</dt><dd>${esc(card.number)}</dd></div>` +
      `<div><dt>Expiration Date</dt><dd>${esc(card.expiration || "Unavailable")}</dd></div></dl></div>`;
  }).join("");
}

// Printing preferences and archived documents can arrive after the ticket.
// Bind the response to its original panel, even during a receipt retry.
async function loadOrderPrints(o, eid, goBack, receiptFeedback, canPrintReceipt, panel, notice) {
  panel.textContent = "Checking receipts and original documents…";
  let pi;
  try {
    pi = await jget(`/api/order/${eid}/prints`);
  } catch {
    if (!panel.isConnected) return;
    panel.innerHTML = 'Print options unavailable. <button class="secondary" type="button">Retry</button>';
    panel.querySelector("button").onclick = () =>
      loadOrderPrints(o, eid, goBack, receiptFeedback, canPrintReceipt, panel, notice);
    return;
  }
  if (!panel.isConnected) return;
  const originalPrints = [["invoice", "Original invoice"], ["workorder", "Original work order"], ["ticket", "Original ticket"]]
    .filter(([view]) => pi[view] && (view === "invoice" || !o.fulfillment_location_id || o.fulfillment_location_id === 1))
    .map(([view, label]) => `<a class="btn secondary" target="_blank" rel="noopener" href="/print/${eid}/${view}?format=original">${label}</a>`).join(" ");
  const receiptBtns = canPrintReceipt && (pi.receipt_enabled || terminalPrint.hasReceipt()) ? `
    ${pi.receipt_status === "pending" ? '<button data-receipt-kind="checkout">Send initial receipt</button>' : ""}
    <button data-receipt-kind="copy">${terminalPrint.hasReceipt() ? "Print receipt copy" : "Print thermal receipt copy"}</button>` : "";
  const receiptStatus = receiptFeedback?.text || (["sending", "uncertain"].includes(pi.receipt_status)
    ? "Initial receipt status is unconfirmed. Check the printer before printing a copy." : "");
  panel.innerHTML = receiptBtns + originalPrints;
  panel.hidden = !panel.innerHTML;
  notice.textContent = receiptStatus;
  notice.hidden = !receiptStatus;
  const receiptControls = [...panel.querySelectorAll("[data-receipt-kind]")];
  for (const button of receiptControls) {
    button.onclick = async () => {
      receiptControls.forEach(control => control.disabled = true);
      let feedback;
      try {
        feedback = {text: await sendReceipt(`/api/order/${eid}/receipt`, button.dataset.receiptKind), ok: true};
      } catch (err) {
        feedback = {text: err.message, ok: false};
      } finally {
        receiptControls.forEach(control => control.disabled = false);
      }
      if (button.isConnected) await openOrder(eid, goBack, feedback);
    };
  }
}

async function openOrder(eid, goBack = () => show("orders"), receiptFeedback = null, {previewTicket = false, emailReceipt = false} = {}) {
  if (activeIntakeDraft && !await leaveIntakeDraft()) return;
  const tab = state.tab, page = document.body.dataset.page, request = ++orderDetailRequest;
  const o = await jget("/api/order/" + eid);
  if (request !== orderDetailRequest || tab !== state.tab || page !== document.body.dataset.page) return;
  const entering = document.body.dataset.page !== "order-detail";
  setWorkspace(tab, "order-detail");
  $("#page-name").textContent = o.increment_id ? `Order ${o.increment_id}` : "Order";
  if (o.error) { $("#view").innerHTML = `<p class="err">${esc(o.error)}</p>`; return; }
  const items = (o.items || []).map(i => `<tr class="${i.voided ? "voided" : ""}">
      <td>${esc(i.name)}${i.voided ? " <s>(voided)</s>" : ""}${i.variant ? ` <span class="sub">${esc(i.variant)}</span>` : ""}${i.recipe ? `<div class="fsn-reference-text"><strong>Recipe</strong><br>${esc(i.recipe)}</div>` : ""}</td>
      <td>${esc(i.category || "")}</td><td class="num">${i.qty ?? ""}</td>
      <td class="num">${money(i.price)}</td><td class="num">${money(i.discount)}</td>
      <td class="num">${money(i.row_total)}</td>
      <td class="act">${!o.removed && !o.removal_pending && !i.voided && permissions("approvals") ? `<button class="mini" data-edit-item="${i.line_no}">Edit</button>` : ""}</td></tr>`).join("");
  const totalsRows = [["Subtotal", o.subtotal], ["Delivery Charge", o.delivery_charge],
    ["Credit Card Fee", o.cc_fee], ["Wire Out Fee", o.wire_out_fee], ["Tax", bestTax(o)], ["Tips", o.tips],
    ["POS Discount", o.pos_discount], ["Grand Total", bestGrand(o)]]
    .filter(([, v]) => o.financial?.kind !== "Cancelled" && moneyAmount(v) !== null).map(([k, v]) =>
      `<tr class="${k === "Grand Total" ? "grand" : ""}"><td>${k}</td><td class="num">${money(v)}</td></tr>`).join("");
  const notes = (o.notes || []).map(n => `<div class="note"><span class="who">${esc(n.kind)} · ${esc(dateTimeLabel(n.ts, (n.source ?? o.source) === "clone", o.selling_location_id ?? 1))}${n.actor && n.actor !== "archive" ? ` · ${esc(n.actor)}` : ""}</span> ${esc(n.text)}</div>`).join("");
  const pays = (o.payments || []).map(p => `<div class="note contact-lines">${esc(p.method_label || p.method || "Method unavailable")}${moneyAmount(p.amount) !== null ? ` · <b>${money(p.amount)}</b>` : ""}${p.business_date ? `<div>Paid on ${esc(dateLabel(p.business_date, "short"))}</div>` : ""}${p.check_number ? `<div>Check # ${esc(p.check_number)}</div>` : ""}${cashTenderSummary(p)}${p.detail_source ? `<div class="sub">${esc(p.detail_source)}</div>` : ""}${p.raw ? `<div class="sub">Original payment note: ${esc(p.raw)}</div>` : ""}</div>`).join("");
  const financial = o.financial;
  const cancelled = financial?.kind === "Cancelled" || o.removed;
  const resolvedFlags = financial?.resolved_flags || [];
  const orderFlags = (financial?.flags || []).filter(flag => !resolvedFlags.includes(flag));
  const accountingReview = !cancelled && mayOpen("ledger") && (orderFlags.length || resolvedFlags.length);
  const paymentSummary = o.removal_receipt ? '<section><h3>Reversed order</h3><p>The original sale and its dated reversal remain in Accounting. This ticket has no amount due.</p></section>' : cancelled ? `<section><h3>Canceled ticket</h3>
    <p class="sub">Retained in order history. Excluded from financial totals.</p></section>` : financial?.kind === "Wire service order" ? wireOrderPaymentSummary(financial) : financial?.kind === "Shop write-off" ?
      `<section><h3>Shop write-off</h3><p>Internal arrangement valued at <strong>${money(financial.invoice_total-financial.tax)}</strong> before estimated tax. No payment received and no amount due.</p></section>` : financial ? `<section><h3>Billing and payments</h3>
    <div class="bar"><span>${esc(financial.record_type || financial.kind)}</span>${!o.removed && financial.invoice_total > 0 && financial.due === 0 && !financial.refund && !financial.written_off ? "<strong>Paid</strong>" : ""}<span>Invoiced <b>${money(financial.invoice_total) || "—"}</b></span>
      <span>Recorded paid <b>${money(financial.paid) || "Unknown"}</b></span>
      <span>Refunds <b>${money(financial.refund) || "—"}</b></span>
      ${financial.collections ? `<span>Account collections <b>${money(financial.collections)}</b></span>` : ""}
      <span>${financial.balance_verified ? "Verified amount due" : "Amount due"} <b>${money(financial.due) || "—"}</b></span></div>
    ${financial.house_account_due_date ? `<p>House account · ${o.order_type === "House Account / Late Fee" ? "Late fee" : "Net 30"} · Due ${esc(dateLabel(financial.house_account_due_date, "short"))}</p>` : ""}
    </section>` : "";
  const accountLink = o.can_link_customer && activeStaff.admin ? `<section><details><summary>Link order to a customer account</summary>
    ${o.linked_customer ? `<p class="sub">Linked buyer ${esc(o.linked_customer.name)}</p>` : ""}
    <div class="bar"><label for="order-customer-search">Find the customer profile</label>
      <input id="order-customer-search" type="search"></div><div id="order-customer-results"></div>
    </details></section>` : "";
  const printBtns = (cancelled ? [] : o.payment_method==="write_off" ? [["workorder","Print work order"]] : [["invoice", "Print invoice"], ["workorder", "Print work order"]])
    .map(([view, label]) =>
      `<a class="btn secondary" target="_blank" rel="noopener" data-print-feedback="order-print-feedback" href="/print/${eid}/${view}">${label}</a>`).join(" ");
  const canPrintReceipt = financial?.included && ["Invoice", "Credit", "Account payment"].includes(financial.kind);
  const canEmailReceipt = canPrintReceipt && !cancelled && !o.is_draft && !o.removal_pending && permissions("sell");
  const browserReceipt = canPrintReceipt
    ? `<a class="btn secondary" target="_blank" rel="noopener" data-print-feedback="order-print-feedback" href="/print/${eid}/receipt">Receipt / PDF</a>` : "";
  const statusOpts = STATUSES.map(s =>
    `<option ${s === o.detail_status ? "selected" : ""}>${s}</option>`).join("");
  const orderTitle = o.increment_id ? `Order ${esc(o.increment_id)}` : "Order";
  const schedule = o.pickup_schedule || dateLabel(o.delivery_date, "short", "Unscheduled");
  const due = cancelled ? "" : money(financial?.due);
  const canEditDesign = !o.removed && permissions("production") &&
    (o.fulfillment_location_id === activeStaff.location || activeStaff.admin);
  const completion = o.delivery_completion;
  const proof = POSCommon.proofLinks(completion, kind=>`/api/order/${encodeURIComponent(eid)}/delivery-proof/${kind}`, "btn secondary", {photo:"Delivery photo",signature:"Signature"});
  $("#view").innerHTML = `
    <div class="order-detail-header">
      <button id="back" type="button" class="text-button">‹ Back</button>
      <div class="page-heading">
        <div>
          <h1 id="order-detail-title" tabindex="-1">${orderTitle}</h1>
          <p>${esc(o.pickup_schedule ? "In-Store Pickup" : o.order_type || "Fulfillment")} · ${esc(schedule)}</p>
          ${o.website_acknowledgments ? `<details><summary>Website policies accepted · ${esc(o.website_acknowledgments.accepted_at)}</summary>
            ${Object.values(o.website_acknowledgments.policies).map(text=>`<p>${esc(text)}</p>`).join("")}</details>` : ""}
          <div class="bar order-detail-status">
            ${statusBadge(o.detail_status)}
            ${ticketPrintBadge(o)}
            ${due ? `<span>${financial.balance_verified ? "Verified amount due" : "Amount due"} <strong>${due}</strong></span>` : ""}
          </div>
        </div>
        <div class="heading-actions order-detail-actions">
          <a class="btn primary" target="_blank" rel="noopener" data-print-feedback="order-print-feedback"
            data-print-options-target="order-ticket-printer-options" href="/print/${eid}/ticket?format=current">Print ticket</a>
          ${completion ? `<a class="btn secondary" target="_blank" rel="noopener" href="/api/delivery-history/report/order/${encodeURIComponent(eid)}">View delivery report</a>` : ""}
          ${canEmailReceipt ? '<button id="btn-email-rcpt" type="button" class="secondary">Email receipt</button>' : ""}
          ${!o.pickup_schedule && o.directions_destination ? '<button id="order-directions" class="secondary" type="button">Directions ↗</button>' : ""}
          <details class="order-action-menu" name="order-actions">
            <summary>Documents &amp; email</summary>
            <div class="order-menu-panel">
              <div id="order-ticket-printer-options" hidden></div>
              <a class="btn secondary" target="_blank" rel="noopener" data-browser-print href="/print/${eid}/ticket?format=current">Open ticket preview</a>
              ${printBtns} ${browserReceipt}
              <div id="order-print-options" role="status"></div>
              ${!cancelled && !o.removed && o.payment_method!=="write_off" ? '<button id="invoice-email" type="button" class="secondary">Email invoice</button>' : ""}
            </div>
          </details>
          ${!o.removed ? `<details class="order-action-menu" name="order-actions">
            <summary>More actions</summary>
            <div class="order-menu-panel">
              ${mayOpen("standing") && activeStaff.location!=null && !cancelled ? '<button id="make-standing" class="secondary">Create standing order</button>' : ""}
              <button id="btn-validate" class="secondary" title="Check the order’s postal address fields">Validate address${o.address_validated ? " ✓" : ""}</button>
              <button id="btn-draft" class="secondary">${o.is_draft ? "Publish draft" : "Mark as draft"}</button>
              ${o.can_request_removal ? `<button id="btn-delete-order" type="button" class="secondary">${o.removal_pending ? 'Resume removal…' : 'Delete order…'}</button>` : ""}
            </div>
          </details>` : ""}
        </div>
      </div>
      <p class="order-print-feedback sub" id="order-print-feedback" role="status"></p>
      <p id="order-receipt-status" class="${receiptFeedback?.ok ? "sub" : "err"}" role="status"
        ${receiptFeedback?.text ? "" : "hidden"}>${esc(receiptFeedback?.text)}</p>
      ${o.removed ? (o.removal_receipt ? removalReceiptMarkup(o.removal_receipt) : '<p><strong>Removed after refund · retained in Accounting</strong></p>') : ""}
      ${o.removal_pending ? '<p class="notice"><strong>Removal pending.</strong> Resume removal from More actions. Completed refunds are saved; payment and order changes are locked until this is completed or canceled.</p>' : ''}
    </div>
    ${previewTicket ? `<details open class="order-ticket-preview">
      <summary>Ticket preview</summary>
      <iframe title="Printable ticket" src="/print/${eid}/ticket?format=current"
        style="width:100%;height:72vh;border:0"></iframe>
    </details>` : ""}
    <section class="bar actions" id="order-controls" aria-label="Order information">
      <label>Status <select id="set-status">${statusOpts}</select></label>
      <span class="sub">Taken by ${esc(o.employee || "—")} · Designer ${esc(o.designer || "—")} ${o.fsn_number ? `· FSN ${esc(o.fsn_number)}` : ""}
        ${o.fsn_delivery_status ? `· ${esc(o.fsn_delivery_status)}` : ""}</span>
      <div><span class="sub">Occasion</span>${orderText(o.occasion, "occasion", "Not specified")}</div>
      ${o.credit_memo_note ? `<span class="sub">Credit memo · ${esc(o.credit_memo_note)}</span>` : ""}
    </section>
    ${o.wire_out ? wireOutOrderPanel(o) : ""}
    ${o.fsn_reference ? fsnReferencePanel(o) : ""}
    <div class="cols">
      <section><h3>Sender</h3>${orderText(o.contact_display?.sender ?? o.sender_text, "sender_text", "Sender details unavailable")}</section>
      ${`<section><h3>Recipient${o.pickup_schedule ? " (optional)" : ""}</h3>${orderText(o.contact_display?.recipient ?? o.recipient_text, "recipient_text", o.pickup_schedule ? "No recipient recorded" : "Recipient details unavailable")}
        ${o.shipping_information ? `<p class="sub">${esc(o.shipping_information)}</p>` : ""}</section>`}
      <section><h3>${o.pickup_schedule ? "In-Store Pickup" : "Fulfillment"}</h3>
        <div class="big">${esc(schedule)}</div>
        ${o.pickup_schedule && permissions("approvals") ? `<form id="reschedule-pickup" class="bar">
          <label>Pickup date <input type="date" name="date" value="${esc((o.delivery_date || "").slice(0,10))}" required></label>
          <label>Pickup time <input type="time" name="time" value="${esc(o.pickup_time || "")}" required></label>
          <button>Save pickup schedule</button>
        </form>` : ""}
        ${!o.pickup_schedule && !o.removed && permissions("approvals") ? `<form id="correct-fulfillment-date" class="bar">
          <label>Fulfillment date <input type="date" name="date" value="${esc(o.fulfillment_date || "")}" required></label>
          <button>Save fulfillment date</button>
        </form>` : ""}
        ${orderText(o.delivery_instructions, "delivery_instructions", "No instructions recorded")}</section>
    </div>
    ${completion ? `<section aria-labelledby="order-delivery-proof-title">
      <h3 id="order-delivery-proof-title">Delivery completion</h3>
      <p><strong>${esc(completion.driver)}</strong> · ${esc(completion.delivered_local)}</p>
      ${completion.ticket_reference ? `<p>Paper ticket ${esc(completion.ticket_reference)}</p>` : ""}
      ${completion.recipient ? `<p>Received by ${esc(completion.recipient)}</p>` : ""}
      ${completion.actual_miles != null ? `<p>${esc(completion.actual_miles)} mi reported</p>` : ""}
      ${completion.note ? `<p class="contact-lines">${esc(completion.note)}</p>` : ""}
      ${proof ? `<div class="bar">${proof}</div>` : '<p class="sub">No photo or signature attached.</p>'}
    </section>` : ""}
    <section><h3>Order ticket cards</h3>
      <div class="cols">
        <div><label for="edit-ack">Center · Sympathy acknowledgment</label>
          <textarea id="edit-ack" rows="3" maxlength="1200" aria-describedby="edit-ack-help">${esc(o.sympathy_acknowledgment)}</textarea>
          <p id="edit-ack-help" class="sub">Clear and save to use sender details for Sympathy or Funeral orders.</p>
          <button data-card-field="sympathy_acknowledgment" data-input="edit-ack">Save acknowledgment</button></div>
        <div><label for="edit-message">Right · Customer card message</label>
          <textarea id="edit-message" rows="3">${esc(o.card_message)}</textarea>
          <button data-card-field="card_message" data-input="edit-message">Save card message</button></div>
      </div></section>
    <section><div class="bar"><h3>Items (${(o.items || []).length})</h3>
      ${permissions("approvals") && !cancelled && !o.removed ? '<button type="button" class="secondary" id="edit-order-items">Edit items and pricing</button>' : ""}</div>
      <div class="table-scroll"><table class="grid"><thead><tr><th>Product</th><th>Category</th><th>Qty</th><th>Unit price</th><th>Discount</th><th>Line total</th><th aria-label="Actions"></th></tr></thead>
      <tbody>${items || "<tr><td colspan=7>No items recorded.</td></tr>"}</tbody></table></div>
      <table class="totals">${totalsRows}</table>
      ${o.tax_exempt_id ? `<p>Tax exemption ID <strong>${esc(o.tax_exempt_id)}</strong></p>` : ""}
      ${canEditDesign ? `<form id="order-design-notes">
        <label for="order-design-text">Design notes</label>
        <textarea id="order-design-text" rows="3">${esc(o.design_notes)}</textarea>
        <div class="bar"><button type="submit" class="secondary">Save design notes</button><p class="sub" role="status"></p></div>
      </form>` : o.design_notes ? `<div><h3>Design notes</h3><pre>${esc(o.design_notes)}</pre></div>` : ""}
    </section>
    ${paymentSummary}
    ${!o.removed && !o.removal_pending ? `<section class="panel" aria-labelledby="ticket-financial-actions"><h3 id="ticket-financial-actions">Payment and correction actions</h3><p class="sub">Record payment, refund money, or correct evidence using the named action. Status changes do not record a refund.</p><div class="bar"><button id="btn-issue-refund" type="button" class="secondary">Issue refund…</button><button id="btn-credit-memo" class="secondary" title="Reference note; does not issue a cash refund">Record credit memo note</button></div></section>` : ""}
    ${permissions("sell") && !cancelled && !o.removed && !o.removal_pending ? `<section id="ticket-payment-type"><div class="bar">
      <span>Payment type: <strong>${esc(financial?.house_account_due_date ? "House Account" : !o.payment_method || o.payment_method === "recorded" ? "Not selected" : o.payment_method_print || o.payment_method)}</strong></span>
      ${permissions("sell") && !cancelled && o.source==="clone" && !financial?.house &&
          (o.payment_method==="split" || (financial?.due>0 && ["cash","check","credit_card","cod",null].includes(o.payment_method)))
        ? '<button type="button" id="order-split">'+(financial?.due>0?'Split Payment':'Payment receipts')+'</button>' : ""}
      ${["cod","write_off","split"].includes(o.payment_method)?"":'<button id="correct-payment-type" type="button" class="secondary">Correct payment type</button>'}
      ${o.source === "clone" && o.payment_method !== "split" && !o.is_draft && !financial?.house && financial?.due > 0 && !financial?.flags?.length ?
        '<button id="record-ticket-payment" type="button">Record payment / Mark paid</button>' : ""}
      ${financial?.house && financial?.due > 0 && o.billing_account_key && permissions("collect") ?
        '<button id="collect-ticket-payment" type="button">Apply account payment</button>' : ""}
      </div>${o.payment_method==="cod"?`<p class="sub">${financial?.due>0?"COD payment pending · "+money(financial.due):"COD paid"}</p>`:o.payment_method==="write_off"?'<p class="sub">Shop write-off — no payment received.</p>':""}${financial?.house ? `<p class="sub">Billed to ${esc(o.billing_account_name || "customer account")}
        ${o.billing_review_reason ? ` · ${esc(o.billing_review_reason)}` : ` · Statement balance for this ticket: ${money(financial.due)}`}</p>` : ""}</section>` : ""}
    ${permissions("balance_review") && financial?.house && financial.included && financial.kind === "Invoice" && financial.invoice_total > 0
      ? '<section><details id="receivable-review"><summary>Verify accounts receivable balance</summary><div id="receivable-review-body"></div></details></section>' : ""}
    ${accountLink}
    ${pays ? `<section><h3>Payment history</h3>${pays}${o.store_credit_issued ? `<p><strong>Store credit issued ${money(o.store_credit_issued)}</strong></p>` : ""}</section>` : ""}
    <section id="internal-cards" aria-label="Internal card details" hidden></section>
    <section><h3>Add note</h3>
      <div class="bar"><input id="new-note" placeholder="Internal note…" aria-label="Internal note" style="flex:1">
      <button id="save-note">Save note</button></div>
      ${notes ? "<h4>Notes (" + (o.notes || []).length + ")</h4>" + notes : ""}</section>
    <section><h3>Corrections and audit</h3>
      <details><summary>Record and billing sources</summary>
        <p>${o.source === "clone" ? "Entered in POS" : "Imported order"}</p>
        ${financial?.invoice_source ? `<p>Invoice · ${esc(financial.invoice_source)}</p>` : ""}
        ${financial?.payment_source ? `<p>Payments · ${esc(financial.payment_source)}</p>` : ""}
        ${financial?.tax != null ? `<p>Tax · ${esc(financial.tax_source)}</p>` : ""}
        ${accountingReview ? '<button type="button" class="text-button" data-reconciliation>Open reconciliation in Accounting</button>' : ""}
      </details>
      <div id="audit" class="sub">Loading audit history…</div></section>
    <section class="sub">Created ${esc(dateTimeLabel(o.created_at, o.source === "clone", o.selling_location_id ?? 1))}</section>
    <dialog class="invoice-email-dialog" id="invoice-email-dialog" aria-labelledby="invoice-email-title">
      <h2 id="invoice-email-title">Email invoice</h2>
      <p>The invoice will be attached as a PDF.</p>
      <label class="proposal-field">To <input id="invoice-email-address" type="email" maxlength="254" value="${esc(o.receipt_email || "")}" required></label>
      <p><a target="_blank" rel="noopener" href="/print/${eid}/invoice">Preview invoice</a></p>
      <p id="invoice-email-status" role="status"></p>
      <div class="proposal-actions">
        <button type="button" id="invoice-email-send" disabled>Send invoice</button>
        <button type="button" id="invoice-email-close" class="secondary">Cancel</button></div>
    </dialog>`;
  $("#back").onclick = goBack;
  loadOrderPrints(o, eid, goBack, receiptFeedback, canPrintReceipt && !o.removed,
    $("#order-print-options"), $("#order-receipt-status"));
  for (const menu of $$(".order-action-menu")) {
    menu.addEventListener("keydown", event => {
      if (event.key !== "Escape" || !menu.open) return;
      menu.open = false;
      menu.querySelector("summary").focus();
    });
  }
  if (entering) $("#order-detail-title").focus();
  if (o.removed) {
    for (const control of $("#view").querySelectorAll("button:not(#back), input, select, textarea")) {
      control.disabled = true;
    }
    return;
  }
  if ($("[data-reconciliation]")) $("[data-reconciliation]").onclick = () => {
    reportState.type = "reconciliation";
    reportState.page = 1;
    reportState.from = reportState.to = financial.business_date || "";
    reportState.issueStatus = orderFlags.length ? "pending" : "resolved";
    reportState.issueQuery = o.increment_id || "";
    show("reports");
  };
  if (!permissions("approvals")) {
    for (const button of $$(".void, #btn-credit-memo, #btn-validate, #btn-draft, [data-card-field]")) button.hidden = true;
    for (const option of $("#set-status").options) if (/cancel|void/i.test(option.value)) option.disabled = true;
  }
  if ($("#order-split")) $("#order-split").onclick = async () => {
    const controls = [$("#order-split"), $("#btn-issue-refund"), $("#correct-payment-type"),
      $("#record-ticket-payment")].filter(Boolean);
    for (const button of controls) button.disabled = true;
    try {
      await SplitPayments.order(eid, {get:jget, post:jpost});
      await openOrder(eid, goBack);
    } catch (error) {
      toast(error.message, false);
    } finally {
      for (const button of controls) button.disabled = false;
    }
  };
  if ($("#correct-payment-type")) $("#correct-payment-type").onclick = () => openPaymentTypeCorrection(eid, () => openOrder(eid, goBack));
  if ($("#record-ticket-payment")) $("#record-ticket-payment").onclick = () => openPaymentTypeCorrection(eid, () => openOrder(eid, goBack), true);
  if ($("#collect-ticket-payment")) $("#collect-ticket-payment").onclick = () => openAccountCollection(o.billing_account_key,
    () => openOrder(eid, goBack), "Back to ticket");
  if (o.wire_out) bindWireOutOrder(o, () => openOrder(eid, goBack));
  if (o.fsn_reference) bindFsnReference(o);
  bindFulfillmentTransfer($("#order-controls"), o, () => openOrder(eid, goBack));
  const receivable = $("#receivable-review");
  if (receivable) receivable.ontoggle = () => {
    if (receivable.open && !receivable.dataset.loaded) loadReceivableReview(eid, receivable);
  };
  if ($("#order-directions")) {
    $("#order-directions").onclick = () => openDeliveryDirections(o.directions_origin, o.directions_destination);
  }
  $$("[data-card-field]").forEach(button => button.onclick = async () => {
    const input = document.getElementById(button.dataset.input);
    const value = input.value;
    button.disabled = true;
    try {
      await jpost(`/api/order/${eid}/correct`, {field: button.dataset.cardField, value});
      toast("Card saved");
      const preview = input.isConnected && document.querySelector(".order-ticket-preview iframe");
      if (preview) preview.contentWindow.location.reload();
      if (input.id === "edit-ack" && !value.trim() && input.isConnected) await openOrder(eid, goBack);
    } catch (err) { toast(err.message, false); }
    finally { button.disabled = false; }
  });
  if (o.can_link_customer) bindAccountLookup($("#order-customer-search"), $("#order-customer-results"), async profile => {
    if (!confirm(`Link order ${o.increment_id} to ${profile.name} (#${profile.customer_id})?`)) return;
    try {
      await jpost(`/api/order/${eid}/link-customer`, {customer_id: profile.customer_id});
      await openOrder(eid, goBack);
    } catch (err) { toast(err.message, false); }
  });
  if ($("#make-standing")) $("#make-standing").onclick=()=>standingEditor(standingFromTicket(o));
  const editItems = $("#edit-order-items");
  if (editItems) editItems.onclick = () => editOrderItems(eid, () => openOrder(eid, goBack));
  for (const button of $$("[data-edit-item]")) button.onclick = () => editOrderItems(eid, () => openOrder(eid, goBack), Number(button.dataset.editItem));
  const pickupForm = $("#reschedule-pickup");
  if (pickupForm) pickupForm.onsubmit = async event => {
    event.preventDefault();
    try {
      await jpost(`/api/order/${eid}/correct`, {field: "pickup_schedule",
        value: Object.fromEntries(new FormData(pickupForm))});
      await openOrder(eid, goBack);
    } catch (error) { toast(error.message, false); }
  };
  const fulfillmentForm = $("#correct-fulfillment-date");
  if (fulfillmentForm) fulfillmentForm.onsubmit = async event => {
    event.preventDefault();
    if (!fulfillmentForm.reportValidity()) return;
    const button = fulfillmentForm.querySelector("button");
    button.disabled = true;
    try {
      await jpost(`/api/order/${eid}/correct`, {field: "delivery_date", value: fulfillmentForm.elements.date.value});
      await openOrder(eid, goBack);
      toast("Fulfillment date saved");
    } catch (error) { toast(error.message, false); }
    finally { if (button.isConnected) button.disabled = false; }
  };
  $("#btn-issue-refund")?.addEventListener("click", () => issueOrderRefund(o, () => openOrder(eid, goBack)));
  const deleteOrder = $("#btn-delete-order");
  if (deleteOrder) deleteOrder.onclick = () => openOrderRemoval(o, () => activeStaff.admin ? openOrder(eid,goBack) : show('orders'));
  $("#set-status").onchange = async e => {
    try { await jpost(`/api/order/${eid}/status`, {status: e.target.value}); toast("status saved"); }
    catch (err) { toast(err.message, false); }
    openOrder(eid, goBack);
  };
  $("#save-note").onclick = async () => {
    const t = $("#new-note").value.trim();
    if (!t) return;
    try { await jpost(`/api/order/${eid}/note`, {text: t}); toast("note saved"); openOrder(eid, goBack); }
    catch (err) { toast(err.message, false); }
  };
  if ($("#invoice-email")) bindDocumentEmail("invoice-email", `/api/order/${eid}/email-invoice`, "invoice");
  if (canEmailReceipt) {
    $("#btn-email-rcpt").onclick = () => POSCommon.openReceiptEmail(eid, documentEmailRequest);
    if (emailReceipt) $("#btn-email-rcpt").click();
  }
  if ($("#btn-credit-memo")) $("#btn-credit-memo").onclick = async () => {
    const note = prompt("credit memo note (apply manually if needed):");
    if (!note) return;
    try { await jpost(`/api/order/${eid}/credit-memo`, {note}); toast("credit memo recorded"); openOrder(eid, goBack); }
    catch (err) { toast(err.message, false); }
  };
  const designForm = $("#order-design-notes");
  if (designForm) designForm.onsubmit = async event => {
    event.preventDefault();
    const input = $("#order-design-text");
    const button = designForm.querySelector("button");
    const message = designForm.querySelector("[role=status]");
    button.disabled = input.disabled = true;
    message.textContent = "Saving notes…";
    message.classList.remove("err");
    try {
      await jpost(`/api/order/${eid}/design-notes`, {notes: input.value});
      message.textContent = "Design notes saved.";
    } catch (error) {
      message.textContent = error.message;
      message.classList.add("err");
    } finally {
      button.disabled = input.disabled = false;
    }
  };
  $("#btn-validate").onclick = async event => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const r = await jpost(`/api/order/${eid}/validate-address`, {});
      button.textContent = r.validated ? "Validate address ✓" : "Validate address";
      toast(r.message, r.validated);
    } catch (err) { toast(err.message, false); }
    finally { button.disabled = false; }
  };
  $("#btn-draft").onclick = async () => {
    try {
      await jpost(`/api/order/${eid}/draft`, {is_draft: !o.is_draft});
      toast(o.is_draft ? "order published" : "marked as draft");
      openOrder(eid, goBack);
    } catch (err) { toast(err.message, false); }
  };
  $("#view").querySelectorAll("[data-edit-order-text]").forEach(button => {
    const field = button.dataset.editOrderText;
    const role = field.replace(/_text$/, "");
    const value = o.contact_display?.[role] ?? o[field] ?? "";
    button.onclick = () => editOrderText(button, eid, field, value, () => openOrder(eid, goBack));
  });
  $("#view").querySelectorAll(".void").forEach(b => b.onclick = async e => {
    e.stopPropagation();
    if (!confirm("Void this line? (kept, struck through)")) return;
    try { await jpost(`/api/order/${eid}/void_item`, {line_no: Number(b.dataset.line)}); openOrder(eid, goBack); }
    catch (err) { toast(err.message, false); }
  });
  const auditPanel = $("#audit");
  const cardPanel = $("#internal-cards");
  jget(`/api/order/${eid}/audit`).then(d => {
    if (!auditPanel.isConnected) return;
    renderInternalCards(cardPanel, d.audit || []);
    auditPanel.innerHTML = (d.audit || []).map(a =>
      `<div class="note${a.card ? " internal-card-audit" : ""}"><span class="who">${esc(dateTimeLabel(a.at, true, o.selling_location_id ?? 1))} · ${esc(a.actor)} · ${esc(a.tbl)}</span>` +
      `${esc(a.field)}: ${esc((a.old ?? "—").toString().slice(0, 40))} → ${esc((a.new ?? "").toString().slice(0, 60))}</div>`).join("")
      || "No changes recorded.";
  }).catch(() => {
    if (auditPanel.isConnected) auditPanel.textContent = "Audit history could not be loaded.";
  });
}
async function loadReceivableReview(eid, panel) {
  const target = panel.querySelector("#receivable-review-body");
  target.textContent = "Loading balance…";
  try {
    const invoice = await jget(`/api/receivables/${eid}`);
    if (!target.isConnected) return;
    if (invoice.error) throw new Error(invoice.error);
    panel.dataset.loaded = "true";
    target.innerHTML = `<p>${esc(invoice.review_reason || `Current balance ${financeMoney(invoice.open_balance)}`)}</p>
      ${invoice.verified_at ? `<p class="sub">Verified ${esc(dateTimeLabel(invoice.verified_at, true))} · ${esc(invoice.verification_note)}</p>` : ""}
      ${invoice.account_key ? `<form class="bar">
        <label>Verified amount due <input name="balance" type="number" min="0" max="${esc(invoice.invoice_total)}"
          step="0.01" required value="${esc(invoice.open_balance)}"></label>
        <label>Verification source <input name="note" maxlength="300" required placeholder="Statement or payment reference"></label>
        <button type="submit">Save verified balance</button>
      </form><p class="sub">Use the current account statement or payment record. Enter zero for a settled invoice.</p>` : ""}`;
    const form = target.querySelector("form");
    if (!form) return;
    form.onsubmit = async event => {
      event.preventDefault();
      const button = form.querySelector("button");
      button.disabled = true;
      try {
        const result = await jpost(`/api/receivables/${eid}`, {open_balance: form.elements.balance.value,
          note: form.elements.note.value, revision: invoice.revision, evidence: invoice.evidence});
        if (!result.ok) throw new Error("Sign in again to verify this balance.");
        toast("Verified balance saved");
        if (target.isConnected) await loadReceivableReview(eid, panel);
      } catch (error) { toast(error.message, false); }
      finally { button.disabled = false; }
    };
  } catch (error) {
    if (target.isConnected) target.textContent = error.message;
  }
}

function editOrderText(button, eid, field, value, refresh) {
  const container = button.closest(".order-text");
  const isOccasion = field === "occasion";
  const form = document.createElement("form");
  const input = isOccasion
    ? '<input aria-label="Occasion" list="order-occasion-options" autocomplete="off"><datalist id="order-occasion-options"></datalist>'
    : `<textarea rows="4" aria-label="${esc(button.textContent)}"></textarea>`;
  form.innerHTML = `${input}
    <div class="bar"><button type="submit">Save</button><button type="button" class="secondary">Cancel</button></div>`;
  const editor = form.querySelector("input, textarea");
  editor.value = value;
  if (isOccasion) {
    const options = form.querySelector("datalist");
    jget("/api/shortcuts").then(({occasions = []}) => {
      if (form.isConnected) for (const name of occasions) options.append(new Option(name));
    }).catch(() => {});
  }
  const save = form.querySelector('[type="submit"]');
  const cancel = form.querySelector('[type="button"]');
  const close = () => {
    form.remove();
    container.querySelector("pre").hidden = false;
    button.hidden = false;
    button.focus();
  };
  button.hidden = true;
  container.querySelector("pre").hidden = true;
  container.append(form);
  editor.focus();
  cancel.onclick = close;
  form.onsubmit = async event => {
    event.preventDefault();
    const nextValue = isOccasion ? editor.value.trim() : editor.value;
    if (nextValue === value) { close(); return; }
    save.disabled = cancel.disabled = editor.readOnly = true;
    try {
      await jpost(`/api/order/${eid}/correct`, {field, value: isOccasion && !nextValue ? null : nextValue});
    } catch (error) {
      toast(error.message, false);
      save.disabled = cancel.disabled = editor.readOnly = false;
      return;
    }
    toast("Order details saved.");
    if (form.isConnected) {
      const display = container.querySelector("pre");
      if (isOccasion) display.textContent = nextValue || "Not specified";
      else if (nextValue.trim()) display.textContent = nextValue;
      close();
      await refresh().catch(error => toast(error.message, false));
    }
  };
}

async function renderCODOrders() {
  $("#view").innerHTML=`${pageHeading("Outstanding COD orders","Collect unpaid pickup and delivery orders without a house account.")}
    <section class="panel" id="cod-list"><p>Loading COD orders…</p></section>`;
  const target=$("#cod-list"),data=await jget("/api/cod-orders");
  if(!target.isConnected)return;
  target.innerHTML=`<h2>Outstanding balance: ${money(data.total_cents/100)}</h2>`+
    (data.rows.length?`<div class="table-scroll"><table class="grid"><thead><tr><th>Order</th><th>Sender</th><th>Fulfillment date</th><th>Balance</th><th>Action</th></tr></thead><tbody>
    ${data.rows.map(row=>`<tr><td>${esc(row.increment_id)}</td><td>${esc(row.customer_name||"—")}</td>
    <td>${esc(dateLabel(row.delivery_date))}</td><td>${row.due_cents==null?"Review":money(row.due_cents/100)}</td>
    <td><button type="button" data-cod-order="${esc(row.entity_id)}">${row.review?"Review ticket":"View / collect"}</button></td></tr>`).join("")}</tbody></table></div>`:
    '<p class="empty-state">No outstanding COD orders at this store.</p>');
  for(const button of target.querySelectorAll("[data-cod-order]"))
    button.onclick=()=>openOrder(button.dataset.codOrder,()=>show("cod-orders"));
}

function paymentOptions(types, includeHouse = false, orderMode = "") {
  return types.rows.filter(row => includeHouse || row.code !== "house_account").map(({code, name}) => {
    if (code === "credit_card" && orderMode && types.order_card_allow_external) {
      const label = orderMode === "sandbox" ? "Credit (CardPointe sandbox)" : "Credit (CardPointe)";
      return `<option value="credit_card">${esc(label)}</option><option value="credit_card_offline">Credit (Offline / Terminal)</option>`;
    }
    const label = code === "credit_card" && orderMode
      ? 'Credit (' + (orderMode === "sandbox" ? 'CardPointe sandbox' : 'CardPointe')
        + ')'
      : code === "credit_card" && types.credit_mode === "offline" ? "Credit (Offline / Terminal)"
      : code === "house_account" ? "House Account (Net 30)" : name;
    return `<option value="${esc(code)}">${esc(label)}</option>`;
  }).join("")+(includeHouse && types.cod_order?'<option value="cod">Cash on Delivery (COD)</option>':"");
}

async function openPaymentTypeCorrection(eid, onSaved, receivePayment = false) {
  if (document.getElementById("payment-type-dialog")) return;
  const dialog = document.createElement("dialog");
  dialog.id = "payment-type-dialog";
  dialog.setAttribute("aria-labelledby", "payment-type-title");
  dialog.innerHTML = `<h2 id="payment-type-title">Correct payment type</h2><p role="status">Loading payment details…</p>
    <button type="button" data-close class="secondary">Close</button>`;
  document.body.append(dialog);
  let saving = false;
  dialog.addEventListener("close", () => dialog.remove());
  dialog.addEventListener("cancel", event => { if (saving) event.preventDefault(); });
  dialog.querySelector("[data-close]").onclick = () => dialog.close();
  dialog.showModal();
  try {
    const data = await jget(`/api/order/${eid}/payment-type`);
    if (!dialog.isConnected) return;
    if (data.card_pending) {
      const prior = data.card_pending;
      const status = dialog.querySelector('[role="status"]');
      status.textContent = "Original card payment needs review. Reference: " + prior.reference;
      if (prior.blocked || !prior.can_resume || !data.card_processor) return;
      const resume = document.createElement("button");
      resume.type = "button";
      resume.textContent = prior.status === "pending" ? "Resume original card entry" : "Check original card payment";
      dialog.append(resume);
      resume.onclick = async () => {
        if (saving) return;
        saving = true; resume.disabled = true;
        try {
          const body = {request_key:prior.reference,digest:prior.digest,reason:prior.reason,...(data.cod?{received_cents:prior.amount_cents}:{})};
          const result = prior.status === "pending"
            ? await existingTicketCardEntry(eid,data.card_processor,prior.amount_cents,body)
            : await jpost(`/api/order/${eid}/payment-type/card`,{...body,token:null,expiry:null});
          if (!result) return;
          dialog.close(); toast("Original card payment verified and recorded."); await onSaved();
        } catch (error) { status.textContent = error.message; }
        finally { saving = false; resume.disabled = false; }
      };
      return;
    }
    if (data.blocked) {
      dialog.querySelector('[role="status"]').textContent = data.blocked;
      return;
    }
    dialog.innerHTML = `<h2 id="payment-type-title">${data.cod?"Collect COD payment":"Correct payment type"}</h2>
      <form><label>Payment type <select name="method" required><option value="">Select payment type</option>
        ${paymentOptions({...data.types,order_card_allow_external:true}, true, data.card_processor ? (data.card_processor.mode==="uat"?"sandbox":"production") : "")}</select></label>
        ${checkNumberField("ticket-check-number")}
        <p class="sub">Recorded amounts, tax, fees and payment dates are preserved.</p>
        ${data.has_payment ? "" : '<p class="notice">No payment has been recorded. Selecting a type does not mark this ticket paid.</p>'}
        ${data.can_mark_paid ? `<label data-payment-received><input type="checkbox" name="mark_paid" ${receivePayment && !data.wire_issue ? "checked" : ""} ${data.wire_issue ? "disabled" : ""}>
          Payment received (${money(data.due_cents / 100)} remaining)</label>
          ${data.cod?`<label>Amount received <input name="cod_amount" type="number" min="0.01" max="${data.due_cents/100}" step="0.01" required value="${(data.due_cents/100).toFixed(2)}"></label>`:""}
          <p class="sub" data-payment-help>Records the selected amount as received at this register now. Confirm that payment was received; this does not charge a card.</p>` : ""}
        <p class="sub" data-house-help hidden>Bill ${money(data.due_cents / 100)} to ${esc(data.buyer_name || "the linked customer")}’s House Account, due 30 days from the ticket date. This remains unpaid until an account payment is collected.</p>
        ${data.wire_issue ? `<p class="checkout-requirements" role="alert"><strong>Complete Wire-Out details before recording payment</strong><br>${esc(data.wire_issue)}</p>` : ""}
        ${data.can_mark_paid ? cashTenderFields("ticket-cash") : ""}
        <label>${data.cod?"Payment note":"Correction reason"} <textarea name="reason" maxlength="500" required>${data.cod?"COD payment received":""}</textarea></label>
        <p role="status" class="err"></p><div class="bar"><button type="submit">Save payment type</button>
          <button type="button" data-close class="secondary">Cancel</button></div></form>`;
    const form = dialog.querySelector("form"), picker = form.elements.method;
    picker.value = data.card_processor && data.method === "credit_card" ? "credit_card_offline" : data.types.rows.some(row => row.code === data.method) ? data.method : "";
    form.elements.check_number.value = data.check_number || "";
    bindCheckNumber(picker, form.elements.check_number);
    const cashInput = form.elements.cash_received;
    const paymentAmount=()=>data.cod?Number(form.elements.cod_amount.value):data.due_cents/100;
    if(data.cod && form.elements.mark_paid) {form.elements.mark_paid.checked=true;form.elements.mark_paid.closest("label").hidden=true;}
    const refreshCash = cashInput ? bindCashTender(picker, cashInput, paymentAmount) : null;
    form.elements.cod_amount?.addEventListener("input",()=>refreshCash?.());
    const refreshPaymentCash = () => {
      refreshCash?.();
      if (cashInput && !form.elements.mark_paid?.checked) {cashInput.closest('label').hidden = true;cashInput.disabled = true;cashInput.setCustomValidity('');}
    };
    form.elements.mark_paid?.addEventListener('change', refreshPaymentCash);
    picker.addEventListener('change', refreshPaymentCash);
    refreshPaymentCash();
    picker.onchange = () => {
      const house = picker.value === "house_account";
      dialog.querySelector("[data-house-help]").hidden = !house;
      for (const element of dialog.querySelectorAll("[data-payment-received],[data-payment-help]")) element.hidden = house || (data.cod && element.matches("[data-payment-received]"));
      if (house && form.elements.mark_paid) form.elements.mark_paid.checked = false;
      if (data.card_processor) {
        const integrated = picker.value === "credit_card";
        if (integrated && form.elements.mark_paid) form.elements.mark_paid.checked = true;
        const help = dialog.querySelector("[data-payment-help]");
        if (help) help.textContent = integrated ? "Charge the selected amount securely with CardPointe. No previous payment is charged again." :
          "Confirm payment has already been received. This does not charge a card.";
        const submit = form.querySelector('button[type="submit"]');
        if (submit) submit.textContent = integrated ? "Charge with CardPointe" : "Save payment type";
      }
    };
    picker.onchange();
    dialog.querySelector("[data-close]").onclick = () => dialog.close();
    form.onsubmit = async event => {
      event.preventDefault();
      if (saving || !form.reportValidity()) return;
      let wireHouseConfirmation;
      if(picker.value==='house_account' && data.wire_house_send_confirmation_required) {
        wireHouseConfirmation=confirmHouseWireSend(data.buyer_name,data.total_cents);
        if(!wireHouseConfirmation)return;
      }
      saving = true;
      const controls = [...form.querySelectorAll("button,input,select,textarea")];
      controls.forEach(control => { control.disabled = true; });
      const status = form.querySelector('[role="status"]');
      status.textContent = "Saving payment type…";
      try {
        const amountCents=Math.round(paymentAmount()*100);
        const cashData = form.elements.mark_paid?.checked ? cashPaymentData(picker.value, cashInput, paymentAmount()) : {};
        const integrated = Boolean(data.card_processor && picker.value === "credit_card");
        const method = picker.value === "credit_card_offline" ? "credit_card" : picker.value;
        const markPaid = Boolean(form.elements.mark_paid?.checked);
        let result;
        if (integrated) {
          if (!markPaid) throw new Error("Select payment received to charge the reviewed balance.");
          result = await existingTicketCardEntry(eid,data.card_processor,amountCents,
            {request_key:uniquePaymentKey(),digest:data.digest,reason:form.elements.reason.value.trim(),...(data.cod?{received_cents:amountCents}:{})});
          if (!result) return;
        } else {
          const external = method === "credit_card" && markPaid;
          if (external && !confirm(`Confirm that ${money(amountCents / 100)} was already received on your external terminal. No new charge will be made.`)) return;
          result = await jpost(`/api/order/${eid}/payment-type`, {...cashData, method,
            check_number: picker.value === "check" ? form.elements.check_number.value.trim() : null,
            reason: form.elements.reason.value, digest: data.digest, mark_paid: markPaid,
            ...(data.cod?{received_cents:amountCents}:{}),
            ...(external ? {external_card_confirmed:true} : {}),
            ...(wireHouseConfirmation ? {wire_house_confirmation:wireHouseConfirmation} : {})});
        }
        dialog.close();
        toast(data.cod && result.payment_recorded && !result.marked_paid ? "COD payment recorded · "+money(result.remaining_cents/100)+" remaining" : result.wire_out_queued ? `Charged to ${result.buyer_name}’s House Account · Wire-Out queued to send` : result.marked_paid ? "Payment recorded · ticket paid" + cashChangeText(result) : result.house_charged ?
          `Charged to ${result.buyer_name}’s House Account statement` : "Payment type corrected");
        await onSaved();
      } catch (error) {
        if (dialog.isConnected) status.textContent = error.message;
        else toast(error.message, false);
      } finally {
        saving = false;
        controls.forEach(control => { control.disabled = false; });
      }
    };
    picker.focus();
  } catch (error) {
    if (dialog.isConnected) dialog.querySelector('[role="status"]').textContent = error.message;
  }
}

async function existingTicketCardEntry(eid, processor, cents, review) {
  if (!window.POSCardPointeTokenizer || !Number.isSafeInteger(cents) || cents <= 0)
    throw new Error("Secure card entry is unavailable. Reload the ticket.");
  return new Promise((resolve,reject) => {
    const modal = document.createElement("dialog");
    modal.innerHTML = '<h2>CardPointe card payment</h2><p data-amount></p><p data-reference></p><div data-card-frame></div><p role="status"></p><div class="bar"><button type="button" data-charge disabled>Charge card</button><button type="button" data-close>Cancel</button></div>';
    const charge = modal.querySelector("[data-charge]"), close = modal.querySelector("[data-close]");
    const status = modal.querySelector('[role="status"]');
    modal.querySelector("[data-amount]").textContent = (processor.mode === "uat" ? "SANDBOX TEST ONLY · " : "") + "Amount to charge: " + money(cents/100);
    modal.querySelector("[data-reference]").textContent = "Payment reference: " + review.request_key;
    let token, destroy, busy = false, finished = false;
    function finish(error, value) {
      if (finished) return;
      finished = true;
      destroy?.();
      if (token) { token.token=""; token.expiry=""; token=null; }
      modal.close(); modal.remove();
      if (error) reject(error); else resolve(value);
    }
    close.onclick = () => { if (!busy) finish(null,null); };
    modal.addEventListener("cancel", event => { event.preventDefault(); if (!busy) finish(null,null); });
    charge.onclick = async () => {
      if (!token || busy || finished) return;
      busy=true; charge.disabled=close.disabled=true;
      const card=token; token=null;
      destroy?.(); destroy=null;
      status.textContent="Processing. Do not submit again.";
      try {
        const result = await jpost(`/api/order/${eid}/payment-type/card`,{...review,token:card.token,expiry:card.expiry});
        finish(null,result);
      } catch (error) {
        finish(new Error(error.message + " Reload this ticket before retrying."));
      } finally { card.token=""; card.expiry=""; busy=false; }
    };
    try {
      document.body.append(modal);modal.showModal();
      destroy=window.POSCardPointeTokenizer.mount(modal.querySelector("[data-card-frame]"),processor.site,
        value=>{if(!finished&&!busy){token=value;charge.disabled=false;status.textContent="Card ready. Confirm the displayed amount.";}},
        ()=>{status.textContent="Card entry could not be verified.";},{requireCvv:true});
    } catch (error) { finish(error); }
  });
}

/* ---------- new order ---------- */
const formItems = [];
let shopSettings = {};
let orderQuote = null;
let orderCardFeeEnabled = null;
let quoteTimer;
let quoteRevision = 0;
let savingOrder = false;
let pendingCheckout = null;
let deliveryRoute = null;
let deliveryFeeOverride = false;
let deliveryRevision = 0;
let deliveryTimer;
let deliveryPending = false;
const intakeAddressFields = ["company", "street", "unit", "city", "state", "postal", "country"];
const usIntakeCountry = /^(?:U\.?S\.?A?\.?|United States(?: of America)?)$/i;
function designerOptions({designers}, selected, emptyLabel) {
  return `<option value="">${emptyLabel}</option>${designers.map(({id, name}) =>
    `<option value="${id}" ${id === selected ? "selected" : ""}>${esc(name)}</option>`).join("")}`;
}

function intakeAddressInputs(prefix, party) {
  const field = (key, label, size, wide = false) => `<label${wide ? ' class="intake-wide"' : ""}>${key === "street" ? `<span id="${prefix}-street-label">${label} (required)</span>` : label}
    <input id="${prefix}-${key}" maxlength="${size}" autocomplete="off"${key === "street" ? " required" : ""}></label>`;
  return `<div class="intake-fields" role="group" aria-label="${party} address">
    ${field("company", party === "Recipient" ? "Company or venue" : "Company", 120, true)}
    <div class="intake-wide">${field("street", "Street address", 160, true)}
      <div id="${prefix}-suggestions" class="intake-results address-suggestions" hidden></div>
      <p id="${prefix}-address-status" class="sub" role="status" hidden></p></div>
    ${field("unit", "Apartment, suite or room", 80, true)}
    ${field("city", "City", 80)}${field("state", "State or province", 60)}${field("postal", "ZIP or postal code", 24)}
    ${field("country", "Country", 60)}</div>`;
}
// Never store payment amounts, card/check details, authorization or approval tokens.
const intakeDraftFields = ["f-request","f-fulfillment","f-ddate","f-pickup-time","f-fsn","f-suffix",
  "intake-designer","intake-employee","f-sender","f-sender-phone","f-sender-attention","f-sender-email",
  "f-phone-home","f-phone-cell","f-recipient","f-recipient-phone","f-recipient-email",
  "f-address-type","f-occasion","f-instructions","f-card","f-ack","f-delivery","f-wireoutfee",
  "f-tip","f-tax-exempt-id","f-order-discount","f-order-discount-mode","write-off-category","write-off-reason",
  ...["f-address","f-sender-address"].flatMap(prefix => intakeAddressFields.map(key => prefix+"-"+key))];
const intakeDraftItemFields = ["name","qty","price","discount","sku","product_id","category","variant","recipe"];
let activeIntakeDraft = null, resumeIntakeDraft = null;

function intakeDraftSnapshot() {
  const fields = Object.fromEntries(intakeDraftFields.map(id => [id, String($("#"+id)?.value ?? "")]));
  return {fields, items:formItems.map(item=>Object.fromEntries(intakeDraftItemFields
      .filter(key=>item[key]!==undefined).map(key=>[key,item[key]]))),
    customer_id:Number(cust?.customer_id)||null,
    tax_exempt:Boolean($("#f-tax-exempt")?.checked), tax_edited:Boolean($("#f-tax-exempt")?.dataset?.edited),
    ack_edited:Boolean($("#f-ack")?.dataset?.edited), delivery_fee_override:deliveryFeeOverride};
}

function attachIntakeDraft(root, saved = null) {
  const status = $("#intake-draft-status");
  const control = {root,key:saved?.draft_id||uniquePaymentKey(),revision:saved?.revision||0,
    saved:JSON.stringify(intakeDraftSnapshot()), pending:null, stopped:false};
  activeIntakeDraft = control;
  const dirty = () => JSON.stringify(intakeDraftSnapshot())!==control.saved;
  const display = message => {if(root.isConnected) status.textContent=message;};
  control.flush = async (force=false) => {
    if(control.stopped || !root.isConnected) return true;
    if(control.pending) {
      if(!await control.pending) return false;
      return control.flush(force);
    }
    const payload = intakeDraftSnapshot(), encoded = JSON.stringify(payload);
    if(control.saved===encoded && !force) return true;
    display("Saving draft…");
    const work = async () => {
      try {
        const result = await jpost("/api/order-drafts/"+control.key,{revision:control.revision,payload},"PUT");
        control.key=result.draft_id; control.revision=result.revision; control.saved=encoded;
        display("Draft saved"); return true;
      } catch(error) {
        display("Draft not saved: "+error.message); return false;
      }
    };
    control.pending=work();
    try {return await control.pending;} finally {control.pending=null;}
  };
  control.tick=setInterval(()=>{if(!root.isConnected) stopIntakeDraft(control);else if(!savingOrder && dirty()) void control.flush();},500);
  control.unload=event=>{if(!control.stopped && root.isConnected && (dirty()||control.pending||savingOrder)){
    event.preventDefault();event.returnValue="";
  }};
  window.addEventListener("beforeunload",control.unload);
  display(saved?"Draft restored. Review payment and delivery routing before completing.":"Unfinished orders save automatically.");
}

function stopIntakeDraft(control=activeIntakeDraft) {
  if(!control)return;
  control.stopped=true;clearInterval(control.tick);
  window.removeEventListener("beforeunload",control.unload);
  if(activeIntakeDraft===control)activeIntakeDraft=null;
}

async function leaveIntakeDraft() {
  const control=activeIntakeDraft;
  if(!control)return true;
  if(savingOrder){toast("Wait for checkout to finish before leaving this order.",false);return false;}
  do {
    if(!await control.flush()){toast("The draft could not be saved. Stay on this order and retry.",false);return false;}
  } while(control.root.isConnected && control.saved!==JSON.stringify(intakeDraftSnapshot()));
  stopIntakeDraft(control);
  return true;
}

async function renderDraftOrders() {
  $("#view").innerHTML=`${pageHeading("Draft Orders","Unfinished orders saved for you at this store.",
     actionButton("Start a new order",'data-tab="new"',"primary"))}<section class="panel" id="draft-order-list">Loading drafts…</section>`;
  const target=$("#draft-order-list");
  const data=await jget("/api/order-drafts");
  if(!target.isConnected)return;
  const rows=data.rows||[];
  target.innerHTML=rows.length?`<div class="table-scroll"><table class="grid"><thead><tr><th>Sender</th><th>Fulfillment</th>
    <th>Items</th><th>Employee / store</th><th>Last saved</th><th>Actions</th></tr></thead><tbody>
    ${rows.map(row=>`<tr><td>${esc(row.customer_name||"Unfinished order")}</td><td>${esc(row.fulfillment)}<div class="sub">${esc(row.fulfillment_date)}</div></td>
      <td>${esc(row.item_count)}</td><td>${esc(row.employee_name)}<div class="sub">${esc(row.location_name)}</div></td>
      <td>${esc(dateTimeLabel(row.updated_at))}</td><td>${row.payment_pending?
      '<span class="pill" data-tone="alert">Recover previous card checkout</span>':
      `<button type="button" data-resume-draft="${esc(row.draft_id)}">Resume</button> <button type="button" class="secondary" data-delete-draft="${esc(row.draft_id)}">Delete</button>`}</td></tr>`).join("")}
    </tbody></table></div>`:'<p class="empty-state">No unfinished orders at this store.</p>';
  for(const button of target.querySelectorAll("[data-resume-draft]")) button.onclick=async()=>{
    button.disabled=true;
    try {const result=await jget("/api/order-drafts/"+button.dataset.resumeDraft);
      if(!target.isConnected)return;
      resumeIntakeDraft=result;await show("new");
    }catch(error){toast(error.message,false);}finally{button.disabled=false;}
  };
  for(const button of target.querySelectorAll("[data-delete-draft]")) button.onclick=async()=>{
    if(!confirm("Delete this unfinished order? No completed tickets or payments will be changed."))return;
    button.disabled=true;
    const row=rows.find(row=>row.draft_id===button.dataset.deleteDraft);
    try {await jpost("/api/order-drafts/"+row.draft_id+"/delete",{revision:row.revision});if(target.isConnected)await renderDraftOrders();}
    catch(error){toast(error.message,false);}finally{button.disabled=false;}
  };
}

async function orderTakerOptions() {
  // This is order attribution, not a preference shared with other tickets or terminals.
  const current = activeStaff.staff_id;
  const self = `<option value="${current}" selected>${esc(activeStaff.name)}</option>`;
  try {
    const {employees} = await jget("/api/order-taker", globalThis.AbortSignal?.timeout?.(4000));
    return self + employees.filter(({id}) => id !== current).map(({id, name}) =>
      `<option value="${id}">${esc(name)}</option>`).join("");
  } catch {
    return self;
  }
}

function orderTakerFields() {
  const id = Number($("#intake-employee")?.value);
  return Number.isSafeInteger(id) && id > 0 && id !== activeStaff.staff_id ? {employee_id: id} : {};
}

async function renderNewOrder() {
  await terminalPrint.refresh();
  if (state.tab !== "new") return;
  const [settings, designers, takers, types, wireServices] = await Promise.all([
    jget("/api/settings?view=location").catch(() => []),
    jget("/api/order-designers"),
    orderTakerOptions(),
    jget("/api/payment-types"),
    jget("/api/wire-out/providers").catch(() => ({rows: []})),
  ]);
  if (state.tab !== "new") return;
  const restored = resumeIntakeDraft;
  resumeIntakeDraft=null;
  formItems.length=0; cust=null; pendingCheckout=null;
  if(restored?.payload.customer_id) {
    cust=await jget("/api/customer/"+restored.payload.customer_id+"/profile");
    if(state.tab!=="new")return;
  }
  shopSettings = Object.fromEntries(settings.map(setting => [setting.key, setting.value]));
  orderCardFeeEnabled = null;
  deliveryRoute = null;
  deliveryFeeOverride = false;
  deliveryPending = false;
  wireOutIntake = null;
  deliveryRevision++;
  clearTimeout(deliveryTimer);
  $("#view").innerHTML = `
    ${pageHeading("Take Order","",actionButton("Draft Orders",'data-tab="drafts"'))}
    <p id="intake-draft-status" class="sub" role="status"></p>
    <div class="counter-intake">
    <div class="counter-fields">
    <section class="panel" aria-labelledby="intake-fulfillment-title">
      <h2 id="intake-fulfillment-title">Fulfillment</h2>
      <div class="intake-fields">
        <label>Order source <select id="f-request"><option value="Phone">Phone</option><option value="Walk-In">Walk-in</option></select></label>
        <label>Fulfillment method <select id="f-fulfillment"><option selected>Delivery</option><option value="Pickup">In-Store Pickup</option><option value="Taken">Taken (in store)</option><option>Wire Out</option></select></label>
        <label id="intake-date"><span id="intake-date-label">Fulfillment date</span><input id="f-ddate" type="date" value="${esc(businessDay(appTimeZone(activeStaff?.location)))}" required></label>
        <label id="intake-pickup-time" hidden>Pickup time <input id="f-pickup-time" type="time" disabled></label>
        <label id="intake-wire" hidden>Wire service reference <input id="f-fsn"></label>
        <label>Order taken by <select id="intake-employee" autocomplete="off">${takers}</select></label>
      </div>
      <details><summary>Order reference options</summary>
        <label>Reference suffix <select id="f-suffix"><option value="">None</option><option>PU</option><option>HA</option><option>FSN-Web</option><option>FSN-In</option><option>Wire Out</option><option>Wire Out-HA</option><option>Web-HA</option><option>PU-HA</option></select></label>
      </details>
    </section>
    <section class="panel" id="counter-customer"><h2>Sender</h2>
      <div class="bar"><label for="cust-search">Find buyer account</label>
        <input id="cust-search" type="search" placeholder="Name, email or phone" autocomplete="off"></div>
      <div id="cust-results"></div>
      <div id="cust-picked" class="sub"></div>
      <p class="sub">Enter the sender details below to find an existing account or create one with this order.</p>
      <div id="sender-matches" class="intake-results" aria-live="polite"></div>
      <details id="intake-sender" open><summary>Sender contact for this order</summary>
        <div class="intake-fields"><label>Sender name (required) <input id="f-sender" autocomplete="off" required></label>
          <label>Sender phone (required) <input id="f-sender-phone" type="tel" required></label>
          <label>Attn <input id="f-sender-attention" maxlength="254" placeholder="Person or department"></label>
          <label>Sender email <input id="f-sender-email" type="email"></label>
          ${shopSettings.review_channels ? `<label>Buyer consent for one review request
            <select id="f-review-consent"><option value="">No request</option>
              ${shopSettings.review_channels.includes("email") ? '<option value="email">Buyer requested email</option>' : ""}
              ${shopSettings.review_channels.includes("sms") ? '<option value="sms">Buyer requested text to sender phone</option>' : ""}
            </select></label>` : ""}
          <label>Add another phone number<select id="f-add-phone"><option value="">Choose phone type…</option><option value="home">Home</option><option value="cell">Cell</option></select></label>
          <label id="f-phone-home-label" hidden>Home phone<input id="f-phone-home" type="tel" maxlength="100"></label>
          <label id="f-phone-cell-label" hidden>Cell phone<input id="f-phone-cell" type="tel" maxlength="100"></label></div>
          <p id="customer-edit-notice" class="sub" role="status"></p>
        ${intakeAddressInputs("f-sender-address", "Sender")}
      </details>
    </section>
    <section class="panel" id="counter-recipient"><h2 id="recipient-section-title">Recipient</h2>
      <label>Previous recipients <select id="previous-recipient" disabled aria-describedby="previous-recipient-status"><option value="">Select a customer first</option></select></label>
      <p id="previous-recipient-status" class="muted" role="status">Choose the sender's customer account to see previous recipients.</p>
      <div class="intake-fields"><label><span id="recipient-name-label">Recipient name (required)</span> <input id="f-recipient" autocomplete="off" required></label>
        <label><span id="recipient-phone-label">Recipient phone (required)</span> <input id="f-recipient-phone" type="tel" autocomplete="off" required></label>
        <label>Recipient email <input id="f-recipient-email" type="email"></label></div>
      <div class="bar"><label>Find recipient customer <input id="recipient-search" type="search" placeholder="Name, email or phone" autocomplete="off"></label></div>
      <div id="recipient-results" class="intake-results" aria-live="polite"></div>
      <div id="intake-destination">
      <div class="bar"><label>Find venue address <input id="venue-search" type="search" placeholder="Hospital or funeral home" autocomplete="off"></label></div>
      <div id="venue-results" class="intake-results" aria-live="polite"></div>
      <div class="bar">
        <button type="button" id="use-sender-address" class="text-button">Use sender address</button>
        <button type="button" id="new-order-directions" class="secondary">Delivery directions ↗</button></div>
      ${intakeAddressInputs("f-address", "Recipient")}
      <div class="bar"><label>Address type <select id="f-address-type"><option value="">Select address type</option>
          <option>House</option><option>Apartment</option><option>Business</option><option>School</option><option>Hospital</option>
          <option>Church</option><option>Funeral Home</option><option>Hotel</option><option>Nursing Home</option></select></label></div>
      <div id="delivery-route">
        <div class="bar"><button type="button" id="calculate-delivery" class="secondary" hidden>Retry mileage</button>
          <output id="delivery-route-output" aria-live="polite"></output>
          <a id="delivery-route-map" target="_blank" rel="noopener noreferrer" hidden>View route on Google Maps</a></div>
        <p id="delivery-route-warning" class="err" role="status" hidden></p>
        <div id="delivery-route-confirm" hidden><label><input type="checkbox" id="delivery-route-override"> Approve delivery override</label></div>
        <div id="wire-out-suggestion" class="notice" hidden><p id="wire-out-message" role="status"></p>
          <button type="button" id="switch-wire-out">Switch to Wire Out</button></div>
      </div>
      </div>
    </section>
    <section class="panel" id="counter-items" aria-labelledby="intake-items-title">
      <div class="panel-heading"><h2 id="intake-items-title">Order items</h2><span class="pill" id="counter-count">0 items</span></div>
      <div class="bar intake-item-entry">
        <button id="add-line" class="secondary" type="button">Add custom arrangement</button>
        <label>Find a product <input id="item-search" type="search" placeholder="Product name or SKU" autocomplete="off"></label>
        <button type="button" id="open-order-catalog" class="text-button" aria-haspopup="dialog">Open catalog</button>
      </div>
      <div id="item-results" class="bar" aria-live="polite" hidden></div>
      <div id="common-items" hidden>
        <div class="bar"><label>Commonly ordered <select id="common-item"><option value="">Choose an item</option></select></label>
          <button type="button" id="add-common-item" disabled>Add to order</button></div>
        <p class="sub" id="common-item-price" aria-live="polite"></p>
      </div>
      <p class="sub" id="common-item-status" aria-live="polite"></p>
      <p id="counter-empty" class="empty-state">Add an item to start the order.</p>
      <div class="table-scroll" id="counter-lines" role="region" aria-label="Order items" tabindex="0"><table class="grid" id="item-table">
        <thead><tr><th>Item or description</th><th>Qty</th><th>Price</th><th>Discount</th><th>Total</th><th aria-label="Remove"></th></tr></thead>
        <tbody id="item-rows"></tbody></table></div>
    </section>
    <section class="panel" id="wire-out-intake" aria-labelledby="intake-routing-title" hidden>
      <h2 id="intake-routing-title">Wire-Out routing</h2>
      <p id="wire-out-readiness" class="sub" role="status">Add a priced product to the ticket before choosing Wire-Out routing.</p>
      <fieldset id="wire-out-controls" class="wire-route-controls" aria-label="Wire-Out routing choices" aria-describedby="wire-out-readiness" disabled>
        ${wireServices.rows.length ? wireRouteMarkup(wireServices.rows) : ""}
      </fieldset>
    </section>
    <section class="panel" id="counter-message"><h2>Card message and instructions</h2>
      <div class="intake-fields">
        <label>Occasion <input id="f-occasion" list="intake-occasions" autocomplete="off"></label>
        <datalist id="intake-occasions"></datalist>
        <label>Designer <select id="intake-designer">${designerOptions(designers, designers.default_id, "Unassigned")}</select></label>
        <label class="intake-wide" id="intake-instructions"><span id="intake-instructions-label">Delivery instructions</span><input id="f-instructions"></label>
        <div class="intake-wide"><label>Previous card messages <select id="previous-card-message" disabled aria-describedby="previous-card-message-status"><option value="">Select a customer first</option></select></label>
          <p id="previous-card-message-status" class="muted" role="status">Choose the sender's customer account to see previous card messages.</p></div>
        <label class="intake-wide" for="f-card">Customer card message<textarea id="f-card" rows="3"></textarea></label>
      </div>
      <details id="intake-acknowledgment"><summary>Sympathy acknowledgment</summary>
        <label for="f-ack">Acknowledgment text</label>
        <textarea id="f-ack" rows="4" maxlength="1200" aria-describedby="f-ack-help"></textarea>
        <p id="f-ack-help" class="sub">Sympathy and funeral tickets use the sender’s details unless you enter your own wording.</p>
        <button id="f-ack-reset" type="button" class="secondary" hidden>Use sender details</button>
      </details>
    </section>
    </div>
    <section id="counter-checkout" class="panel counter-checkout" aria-labelledby="intake-summary-title">
      <h2 id="intake-summary-title">Order summary</h2>
      <div class="intake-fields">
        <label id="intake-delivery-charge"><span id="delivery-charge-label">Delivery charge</span>
          <input id="f-delivery" type="number" min="0" step="0.01"></label>
        <label id="intake-wire-charge" class="intake-wide" hidden>Wire service fee
          <input id="f-wireoutfee" type="number" min="0" step="0.01"></label>
        <label><span><input id="f-tax-exempt" type="checkbox"> Tax exempt</span></label>
        <label>Tax exemption ID <input id="f-tax-exempt-id" maxlength="254" disabled></label>
        <div class="intake-wide"><label for="f-order-discount">Discount</label>
          <div class="bar"><input id="f-order-discount" type="number" min="0" step="0.01" placeholder="0.00" aria-label="Order discount">
          <select id="f-order-discount-mode" aria-label="Discount type"><option value="amount">Dollar ($)</option><option value="percent">Percentage (%)</option></select></div>
          <small class="sub">Applied to merchandise after item discounts, before tax.</small></div>
      </div>
      <p id="delivery-fee-status" class="sub" role="status" hidden></p>
      <button id="delivery-fee-reset" type="button" class="text-button" hidden>Use calculated delivery fee</button>
      <p id="wire-charge-help" class="sub" hidden>FSN receives Product total + Delivery + Tax. The wire service fee is a separate customer charge.</p>
      <div class="intake-fields"><label>Tip <input id="f-tip" type="number" step="0.01"></label></div>
      <dl class="counter-amounts" id="counter-amounts"></dl>
      <div class="counter-total" aria-live="polite"><span id="counter-total-label">Total</span><strong id="counter-total">—</strong></div>
      <output id="tax-preview" class="sub counter-status" aria-live="polite"></output>
      <div class="counter-payment">
        <h3>Payment</h3>
        <div id="checkout-required-fields" class="checkout-requirements" role="status" hidden></div>
        <p id="wire-auto-send-help" class="notice" hidden>After full payment, or confirmation of a House Account charge and send, this order queues for FSN automatically. Complete all highlighted routing fields first. This does not charge a card.</p>
        <label>Payment type <select id="p-method" data-card-mode="${esc(types.order_card_mode || "")}" required><option value="" selected disabled>Select payment type</option>${paymentOptions({...types,cod_order:true}, true, types.order_card_mode)}<option value="split">Split Payment</option>${permissions("write_off")?'<option value="write_off">Write Off</option>':""}</select></label>
        ${checkNumberField("p-check-number")}
        <div id="p-waive-fee-field">
          <label><input id="p-waive-fee" type="checkbox" autocomplete="off" aria-describedby="p-waive-fee-help" disabled> Do not charge credit card fee</label>
          <small id="p-waive-fee-help" class="sub"></small>
        </div>
        <label id="p-amount-field"><span id="p-amount-label">Payment amount</span>
          <input id="p-amount" type="number" min="0" step="0.01" placeholder="0.00"></label>
        ${cashTenderFields("p-cash")}
        <button id="use-full-balance" class="text-button" type="button" disabled>Use full balance</button>
        <p id="credit-offline-help" class="sub" hidden></p>
        <p id="cod-payment-help" class="notice" hidden>Save this order unpaid. Collect payment directly from its ticket or Outstanding COD Orders.</p>
        <div id="write-off-fields" hidden>
          <p class="notice">Record a shop-funded arrangement without collecting money or charging a customer account.</p>
          <label>Write-off category <select id="write-off-category"><option value="">Choose category</option>
            <option value="complimentary">Complimentary arrangement</option><option value="promotion">Promotion</option>
            <option value="donation">Donation</option><option value="internal">Internal use</option><option value="other">Other</option>
          </select></label><label>Reason <input id="write-off-reason" maxlength="500" placeholder="Why the shop is funding this arrangement"></label>
        </div>
        <p id="house-charge-help" class="sub" hidden>The full total goes on the buyer’s house account and is due in 30 days.</p>
      </div>
      <div class="counter-actions">
        <p id="checkout-blocker" class="sub" role="status" hidden></p>
        <button id="save-order" class="primary" type="button" aria-describedby="checkout-blocker" disabled>Complete order</button>
        <button id="save-email-receipt" class="secondary" type="button" disabled>Complete &amp; email receipt</button>
        <button id="recover-order" class="secondary" type="button">Recover previous card checkout</button>
        <p id="recovery-order-notice" class="notice" role="status" hidden></p>
        ${(["network", "cups"].includes(shopSettings.receipt_mode) || terminalPrint.hasReceipt()) ? '<button id="save-print-receipt" class="secondary" type="button" disabled>Complete &amp; print receipt</button>' : ""}
        <div id="save-msg" class="sub" role="status"></div>
      </div>
    </section>
    <div class="counter-mobile-bar"><span><span id="counter-mobile-label">Total</span> <strong id="counter-mobile-total">—</strong></span>
      <button id="jump-to-payment" class="primary" type="button">Checkout</button></div>
    </div>`;
  $("#f-delivery").value = shopSettings.delivery_default || "";
  $("#f-wireoutfee").value = "";
  $("#jump-to-payment").onclick = () => {
    $("#p-method").focus();
  };
  const fulfillment = $("#f-fulfillment");
  const suffix = $("#f-suffix");
  const wirePanel = $("#wire-out-intake");
  if (wireServices.rows.length) {
    wireOutIntake = bindWireRouting(wirePanel, () => intakeAddressValues("f-address"),
      () => $("#f-recipient-phone").value.trim(),
      () => wireOutRelayAmount(),
      () => {
        $("#intake-wire").hidden = fulfillment.value === "Wire Out"
          ? Boolean(wireOutIntake?.hasProvider()) : !suffix.value.startsWith("FSN-");
        setOrderSaveDisabled(!orderQuote || savingOrder);
      });
  }
  $("#switch-wire-out").onclick = () => {
    fulfillment.value = "Wire Out";
    fulfillment.dispatchEvent(new Event("change"));
    const target = $(wireOutRelayAmount() > 0 ? "#wire-out-intake" : "#counter-items");
    if (typeof revealRetailWorkflowField === "function") revealRetailWorkflowField(target);
    target.scrollIntoView({behavior: "smooth", block: "start"});
    target.querySelector(wireOutRelayAmount() > 0 ? "[data-wire-route]" : "#add-line")?.focus();
  };
  const syncFulfillment = () => {
    const mode = fulfillment.value;
    const taken = mode === "Taken";
    const pickup = mode === "Pickup";
    const wire = mode === "Wire Out";
    $("#counter-recipient").hidden = taken;
    $("#recipient-section-title").textContent = pickup ? "Recipient (optional)" : "Recipient";
    $("#recipient-name-label").textContent = pickup ? "Recipient name (optional)" : "Recipient name (required)";
    $("#recipient-phone-label").textContent = pickup ? "Recipient phone (optional)" : "Recipient phone (required)";
    $("#f-address-street-label").textContent = pickup ? "Street address (optional)" : "Street address (required)";
    $("#new-order-directions").hidden = wire || pickup;
    $("#delivery-route").hidden = pickup;
    for (const id of ["#f-recipient", "#f-recipient-phone", "#f-address-street"]) $(id).required = !taken && !pickup;
    $("#intake-date").hidden = false;
    $("#intake-instructions").hidden = taken;
    $("#intake-date-label").textContent = pickup ? "Pickup date" : "Fulfillment date";
    $("#f-ddate").required = true;
    $("#intake-pickup-time").hidden = $("#f-pickup-time").disabled = !pickup;
    $("#f-pickup-time").required = pickup;
    $("#intake-instructions-label").textContent = pickup ? "Pickup instructions" : "Delivery instructions";
    $("#intake-wire").hidden = wire ? Boolean(wireOutIntake?.hasProvider()) : !suffix.value.startsWith("FSN-");
    wirePanel.hidden = !wire || !wireOutIntake;
    syncFulfillmentCharges(mode);
  };
  fulfillment.onchange = () => {
    const billingSuffix = suffix.value.endsWith("HA") ? "HA" : "";
    if (fulfillment.value === "Pickup") suffix.value = billingSuffix ? "PU-HA" : "PU";
    else if (fulfillment.value === "Wire Out") suffix.value = billingSuffix ? "Wire Out-HA" : "Wire Out";
    else if (/^(PU|Wire Out)(-|$)/.test(suffix.value)) suffix.value = billingSuffix;
    deliveryFeeOverride = false;
    $("#f-delivery").value = fulfillment.value === "Delivery" ? shopSettings.delivery_default || "" : "0";
    suffix.dispatchEvent(new Event("change"));
  };
  suffix.addEventListener("change", () => {
    if (/^PU(-|$)/.test(suffix.value)) fulfillment.value = "Pickup";
    else if (/^Wire Out(-|$)/.test(suffix.value)) fulfillment.value = "Wire Out";
    else if (fulfillment.value === "Wire Out") suffix.value = suffix.value.endsWith("HA") ? "Wire Out-HA" : "Wire Out";
    if (!isLocalDelivery()) $("#f-delivery").value = "0";
    syncFulfillment();
  });
  syncFulfillment();
  for (const field of [$("#f-ddate"), $("#f-pickup-time")]) {
    field.addEventListener("input", () => setOrderSaveDisabled(!orderQuote || savingOrder));
  }
  {
    const fee = $("#f-delivery");
    let automaticFee = false;
    const clearAutomaticFee = () => {
      if (!automaticFee) return;
      fee.value = isLocalDelivery() ? shopSettings.delivery_default || "" : "0";
      automaticFee = false;
      taxPreview();
    };
    fee.addEventListener("input", () => {
      automaticFee = false; ++feeRevision;
      deliveryFeeOverride = isLocalDelivery();
      syncDeliveryFeeOverride();
    });
    $("#delivery-fee-reset").onclick = () => {
      deliveryFeeOverride = false; automaticFee = false; ++feeRevision;
      fee.value = deliveryRoute?.charge != null ? deliveryRoute.charge.toFixed(2) : shopSettings.delivery_default || "";
      syncDeliveryFeeOverride(); taxPreview();
      if (!routeRequired()) refreshFee();
    };
    let feeRevision = 0;
    const lookupFee = debounce(async (revision, field) => {
      if (revision !== feeRevision || !field.isConnected || routeRequired() || deliveryFeeOverride || !isLocalDelivery()) return;
      const {postal, country} = intakeAddressValues("f-address");
      const zip = postal.match(/^(\d{5})(?:-\d{4})?$/)?.[1];
      if (!zip || country && !usIntakeCountry.test(country)) return;
      const oldFee = fee.value;
      const result = await jget("/api/delivery-charges/lookup?zip=" + zip).catch(() => null);
      if (result?.found && field.isConnected && revision === feeRevision && oldFee === fee.value && !deliveryFeeOverride && isLocalDelivery()) {
        fee.value = result.price;
        automaticFee = true;
        taxPreview();
      }
    }, 200);
    const refreshFee = () => {
      clearAutomaticFee();
      lookupFee(++feeRevision, $("#f-address-postal"));
    };
    $("#intake-destination").addEventListener("input", event => {
      if (event.target.id === "f-address-postal" || event.target.id === "f-address-country") refreshFee();
    });
    suffix.addEventListener("change", refreshFee);
  }
  $("#new-order-directions").onclick = () => {
    const origin = [shopSettings.shop_addr1, shopSettings.shop_addr2].map(value => (value || "").trim());
    openDeliveryDirections(origin.every(Boolean) ? origin.join(", ") : null, formattedRoutingAddress(intakeAddressValues("f-address")));
  };
  $("#use-sender-address").onclick = () => {
    const fields = senderAddressValues();
    if (!fields.street) {
      $("#intake-sender").open = true;
      $("#f-sender-address-street").focus();
      toast("Enter the sender address or select a buyer with a saved address.", false);
      return;
    }
    fillIntakeAddress("f-address", fields);
    $("#f-address-postal").dispatchEvent(new Event("input", {bubbles: true}));
  };
  ["#f-delivery", "#f-wireoutfee", "#f-tip", "#p-amount", "#f-order-discount"].forEach(id => $(id).addEventListener("input", taxPreview));
  const exempt = $("#f-tax-exempt"), exemptionId = $("#f-tax-exempt-id");
  exempt.onchange = () => {
    exempt.dataset.edited = "1";
    exemptionId.disabled = !exempt.checked;
    exemptionId.required = exempt.checked;
    if (exempt.checked) exemptionId.focus();
    taxPreview();
  };
  exemptionId.oninput = () => {
    exempt.dataset.edited = "1";
    taxPreview();
  };
  $("#f-order-discount-mode").addEventListener("change", () => {
    $("#f-order-discount").max = $("#f-order-discount-mode").value === "percent" ? "100" : "";
    taxPreview();
  });
  bindCheckNumber($("#p-method"), $("#p-check-number"));
  bindCashTender($("#p-method"), $("#p-cash"), () => orderQuote?.payment_total);
  $("#f-add-phone").onchange = event => {
    const type = event.target.value;
    if (!type) return;
    $("#f-phone-" + type + "-label").hidden = false;
    $("#f-phone-" + type).focus();
    event.target.value = "";
  };
  $("#p-waive-fee").addEventListener("change", taxPreview);
  $("#p-method").addEventListener("change", () => {
    $("#p-waive-fee").checked = false;
    const charge = chargingHouseAccount();
    const split=$("#p-method").value==="split";
    const cod=$("#p-method").value==="cod";
    const writeOff=$("#p-method").value==="write_off";
    $("#write-off-fields").hidden=!writeOff;
    $("#p-amount-field").hidden = charge||cod||writeOff||split;
    $("#use-full-balance").hidden = charge||cod||writeOff||split;
    $("#cod-payment-help").hidden=!cod;
    if(cod||writeOff||split)$("#p-amount").value="";
    $("#house-charge-help").hidden = !charge;
    const method = $("#p-method").value;
    const integrated = method === "credit_card" && types.order_card_mode;
    const card = isOrderCardPayment(method);
    const required = requiresPaymentAmount(method);
    $("#credit-offline-help").textContent = integrated
      ? "Enter the card securely through CardPointe at checkout."
      : "Run the card on your terminal first. Confirm the approved total, including any fees, when you complete the order.";
    $("#credit-offline-help").hidden = !card;
    $("#p-amount").required = required;
    $("#p-amount").min = required ? "0.01" : "0";
    $("#p-amount").placeholder = required ? "Enter or confirm total" : "0.00";
    $("#save-order").textContent = split ? "Save & split payment" : charge ? "Charge to house account" : cod ? "Save COD order" : writeOff ? "Record write-off" : "Complete order";
    $("#save-email-receipt").textContent = charge ? "Charge account & email summary" : "Complete & email receipt";
    const printReceipt = $("#save-print-receipt");
    $("#save-email-receipt").hidden=cod||writeOff||split;
    if(printReceipt)printReceipt.hidden=cod||writeOff||split;
    if (printReceipt) printReceipt.textContent = charge ? "Charge account & print summary" : "Complete & print receipt";
    $("#p-amount-label").textContent = (card ? "Credit payment before fee" : "Payment amount")
      + (required ? " (required)" : "");
    taxPreview();
  });
  $("#write-off-category").addEventListener("change", taxPreview);
  $("#write-off-reason").addEventListener("input", taxPreview);
  $("#use-full-balance").onclick = () => {
    if (!orderQuote) return;
    $("#p-amount").value = orderQuote.before_credit_fee.toFixed(2);
    taxPreview();
  };
  suffix.addEventListener("change", taxPreview);
  $("#intake-destination").addEventListener("input", event => {
    if (intakeAddressFields.some(key => event.target.id === "f-address-" + key)) queueDeliveryMileage();
  });
  suffix.addEventListener("change", queueDeliveryMileage);
  $("#calculate-delivery").onclick = refreshDeliveryRoute;
  $("#delivery-route-override").onchange = () => setOrderSaveDisabled(!orderQuote || savingOrder);
  queueDeliveryMileage();
  if (shopSettings.address_suggestions_configured === "1") {
    bindIntakeAddressSuggestions("f-sender-address");
    bindIntakeAddressSuggestions("f-address");
  }
  bindAccountLookup($("#cust-search"), $("#cust-results"), profile => {
    cust = profile;
    fillSenderFromBuyer();
    showSelectedCustomer();
  }, null, true);
  bindSenderCustomerMatches();
  let selectedVenue = null;
  let deliveryVenues = [];
  $("#previous-recipient").addEventListener("change", () => { selectedVenue = null; });
  bindAccountLookup($("#recipient-search"), $("#recipient-results"), profile => {
    selectedVenue = null;
    $("#f-recipient").value = profile.name || "";
    $("#f-recipient-phone").value = profile.phone || "";
    $("#f-recipient-email").value = profile.email || "";
    const address = profile.delivery_address || "";
    const normalized = value => (value || "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
    const match = deliveryVenues.find(venue => {
      const street = normalized(venue.street), city = normalized(venue.city), raw = normalized(address);
      return street && city && raw.startsWith(street + " ") && raw.includes(" " + city + " ");
    });
    const possibleCities = [profile.city, ...deliveryVenues.map(venue => venue.city)]
      .filter(city => city && normalized(address).includes(" " + normalized(city) + " "))
      .sort((a, b) => b.length - a.length);
    const hints = match ? {street: match.street, city: match.city, state: match.region, postal: match.postcode}
      : profile.delivery_address === profile.billing_address ? profileAddressFields(profile)
      : {city: possibleCities[0] || ""};
    fillDeliveryLocation(address, {...hints, company: profile.company});
    if (!profile.delivery_address) toast("This customer has no saved delivery address.", false);
  }, null, true);
  bindOrderProductSearch(item => {
    formItems.push({name: item.name, price: moneyAmount(item.price) ?? "", sku: item.sku,
      product_id: item.fn_id, category: item.category, qty: 1});
    drawItems();
  });
  $("#add-line").onclick = () => {
    formItems.push({name: "", qty: 1, price: ""});
    drawItems();
    $(`[data-i="${formItems.length - 1}"][data-k="name"]`).focus();
  };
  for (const id of ["f-occasion", "f-sender", ...intakeAddressFields.map(key => "f-sender-address-" + key), "f-sender-phone"]) {
    document.getElementById(id).addEventListener("input", () => {
      syncIntakeAcknowledgment();
      setOrderSaveDisabled(!orderQuote || savingOrder);
    });
  }
  for (const id of ["f-recipient", "f-recipient-phone", ...intakeAddressFields.map(key => "f-address-" + key)]) {
    document.getElementById(id).addEventListener("input", () => setOrderSaveDisabled(!orderQuote || savingOrder));
  }
  bindIntakeAcknowledgment();
  $("#f-occasion").addEventListener("change", syncIntakeAcknowledgment);
  for (const id of ["f-sender-email", "f-sender-phone", "f-sender"]) {
    $("#"+id).addEventListener("input", () => {
      if ($("#f-review-consent")) $("#f-review-consent").value = "";
    });
  }
  if (cust) fillSenderFromBuyer();
  $("#save-order").onclick = () => saveOrder(false);
  $("#save-email-receipt").onclick = () => saveOrder(false, false, true);
  if(window.POSCardPointeProduction?.recoveryNotice){
    const notice=$("#recovery-order-notice");
    POSCardPointeProduction.recoveryNotice({get:jget},"order").then(message=>{
      if(notice.isConnected && message){notice.textContent=message;notice.hidden=false;}
    }).catch(()=>{});
  }
  $("#recover-order").onclick = async () => {
    if (savingOrder || !window.POSCardPointeProduction) return;
    if(activeIntakeDraft && !await activeIntakeDraft.flush()) return;
    const button = $("#recover-order"), status = $("#save-msg");
    savingOrder = true; button.disabled = true; setOrderSaveDisabled(true);
    status.classList.remove("err"); status.textContent = "Checking previous checkout…";
    try {
      const payment = await POSCardPointeProduction.restoreOrder({get:jget,post:jpost});
      if (payment.cancelled) { status.textContent = "Recovery cancelled."; return; }
      if (!payment.result?.ok) throw new Error("The saved checkout could not be completed. Ask an administrator to review it.");
      toast(`Recovered order ${payment.result.increment_id}`);
      stopIntakeDraft();
      formItems.length = 0; cust = null; pendingCheckout = null;
      await show("orders");
      if (state.tab === "orders") await openOrder(payment.result.entity_id);
    } catch (err) {
      if (status.isConnected) { status.textContent = err.message; status.classList.add("err"); }
      else toast(err.message, false);
    } finally {
      savingOrder = false;
      if (button.isConnected) { button.disabled = false; taxPreview(); }
    }
  };
  if (activeStaff.admin && window.POSCardPointeSandbox) {
    jget("/api/settings/cardpointe/sandbox?scope=order").then(config => {
      if (!config.submit_enabled || config.ledger_enabled || state.tab !== "new" || !$("#save-order")) return;
      const test = document.createElement("button");
      test.type = "button"; test.className = "secondary"; test.textContent = "Test card payment (UAT)";
      test.onclick = () => saveOrder(false, true);
      $("#save-order").after(test);
    }).catch(() => {});
  }
  if (activeStaff.admin && window.POSStripeSandbox) {
    jget('/api/settings/stripe/test').then(config=>{
      if (state.tab !== 'new' || !$('#save-order')) return;
      if(config.managed_uat){
        const hosted=document.createElement('button');
        hosted.type='button';hosted.className='secondary';hosted.textContent='Test with Stripe Checkout';
        hosted.onclick=()=>saveOrder(false,'stripe-hosted');
        $('#save-order').after(hosted);
        return;
      }
      if(!config.uat_enabled||!config.configured)return;
      const test=document.createElement('button');
      test.type='button';test.className='secondary';test.textContent='Test Stripe card payment (UAT)';
      test.onclick=()=>saveOrder(false,'stripe');
      $('#save-order').after(test);
    }).catch(()=>{});
  }
  const printReceipt = $("#save-print-receipt");
  if (printReceipt) printReceipt.onclick = () => saveOrder(true);
  showSelectedCustomer();
  if(restored){
    const {fields,items,tax_exempt,tax_edited,ack_edited,delivery_fee_override}=restored.payload;
    for(const [id,value] of Object.entries(fields)){
      const input=$("#"+id);
      if (id === "intake-employee" && ![...input.options].some(option => option.value === value)) continue;
      if(input)input.value=value;
    }
    syncFulfillment();
    // Sync resets non-local charges; restore draft prices after the UI updates.
    for(const id of ["f-delivery","f-wireoutfee"])if(id in fields)$("#"+id).value=fields[id];
    $("#f-tax-exempt").checked=tax_exempt;
    $("#f-tax-exempt-id").disabled=!tax_exempt;
    $("#f-tax-exempt-id").required=tax_exempt;
    if(tax_edited)$("#f-tax-exempt").dataset.edited="1";
    if(ack_edited)$("#f-ack").dataset.edited="1";
    for(const type of ["home","cell"])$("#f-phone-"+type+"-label").hidden=!$("#f-phone-"+type).value;
    deliveryFeeOverride=delivery_fee_override;syncDeliveryFeeOverride();
    formItems.push(...items);
    if(fulfillment.value==="Wire Out" && wireOutIntake){
      wirePanel.querySelector("[data-wire-provider-select]").value="";
      wireOutIntake.changedAddress();
    }
    syncIntakeAcknowledgment();senderMatchController()?.refresh();queueDeliveryMileage();
  }
  drawItems();
  attachIntakeDraft($(".counter-intake"),restored);
  const card = $("#f-card");
  const shortcuts = await jget("/api/shortcuts").catch(() => ({messages: []}));
  if (!card.isConnected) return;
  deliveryVenues = shortcuts.addresses || [];
  bindVenueShortcuts(deliveryVenues, venue => {
    const recipient = $("#f-recipient");
    const phone = $("#f-recipient-phone");
    if (!recipient.value.trim() || recipient.value === selectedVenue?.company) {
      recipient.value = venue.company || "";
      phone.value = venue.telephone || "";
    } else if (!phone.value.trim() || phone.value === selectedVenue?.telephone) {
      phone.value = venue.telephone || "";
    }
    selectedVenue = venue;
    fillDeliveryLocation(venue.full_address || "", {company: venue.company, street: venue.street,
      city: venue.city, state: venue.region, postal: venue.postcode});
  });
  for (const name of shortcuts.occasions || []) $("#intake-occasions").append(new Option(name));
  const messages = (shortcuts.messages || []).map(m => `<option>${esc(m.message)}</option>`).join("");
  if (messages) {
    card.parentElement.insertAdjacentHTML("beforeend",
      `<select id="f-cardmsg" aria-label="Card message shortcut"><option value="">Card message shortcuts</option>${messages}</select>`);
    $("#f-cardmsg").onchange = event => { if (event.target.value) card.value = event.target.value; };
  }
}

function intakeSenderContact() {
  const text = id => document.getElementById(id).value.trim();
  return {name: text("f-sender"), address: formattedIntakeAddress(senderAddressValues()), phone: text("f-sender-phone")};
}

function senderCustomerProfile() {
  const address = senderAddressValues();
  return {attention: $("#f-sender-attention")?.value?.trim() || "", phone_home: $("#f-phone-home")?.value.trim() || "", phone_cell: $("#f-phone-cell")?.value.trim() || "", name: $("#f-sender").value.trim(), email: $("#f-sender-email").value.trim(), phone: $("#f-sender-phone").value.trim(),
    street: [address.street, address.unit].filter(Boolean).join("\n"), city: address.city, state: address.state,
    zip: address.postal, country: address.country, company: address.company};
}

function senderMatchController() {
  return $("#intake-sender")?.customerMatches;
}

function bindSenderCustomerMatches() {
  const section = $("#intake-sender"), results = $("#sender-matches");
  let revision = 0, timer, pending, checking = false, failure = false, review = null, accepted = null;
  const fingerprint = () => JSON.stringify(senderCustomerProfile());
  const update = () => setOrderSaveDisabled(!orderQuote || savingOrder);
  const controller = {
    issue() {
      if (cust) return "";
      if (checking) return "Checking sender customer matches…";
      if (failure) return "Retry the sender customer match check before completing the order.";
      if (review?.total && accepted !== fingerprint()) return "Review the possible sender matches: select an account or continue creating a new account.";
      return "";
    },
    token() { return accepted === fingerprint() ? review?.review_token : null; },
    reset() { ++revision; clearTimeout(timer); pending?.abort(); checking = failure = false; review = accepted = null; results.replaceChildren(); update(); },
    refresh() {
      controller.reset();
      if (cust || !Object.values(senderCustomerProfile()).some(Boolean)) { update(); return; }
      checking = true;
      results.textContent = "Checking for possible customer matches…";
      update();
      const current = revision, snapshot = fingerprint();
      timer = setTimeout(async () => {
        pending = new AbortController();
        try {
          const data = await jget("/api/customers/matches?" + new URLSearchParams(senderCustomerProfile()), pending.signal);
          if (!section.isConnected || current !== revision || snapshot !== fingerprint() || cust) return;
          review = data; checking = false;
          results.replaceChildren();
          if (data.total) {
            const heading = document.createElement("p");
            heading.textContent = `Possible existing customers (${data.total}). Choose an account, or continue creating a new account.`;
            results.append(heading);
            for (const profile of data.rows) {
              const button = document.createElement("button");
              button.type = "button";
              button.textContent = [profile.name, profile.phone, profile.email, profile.street, profile.city,
                profile.match_reasons.join(", ")].filter(Boolean).join(" · ");
              button.onclick = () => {
                if (current !== revision || snapshot !== fingerprint()) return;
                cust = profile; fillSenderFromBuyer(); showSelectedCustomer(); update();
              };
              results.append(button);
            }
            const create = document.createElement("button");
            create.type = "button"; create.className = "text-button";
            create.textContent = "Continue creating a new account";
            create.onclick = () => {
              if (current !== revision || snapshot !== fingerprint()) return;
              accepted = snapshot;
              results.textContent = "A new customer account will be created from these sender details when the order is saved.";
              update();
            };
            results.append(create);
          } else results.textContent = "No matching customers found. A new account will be created when the order is saved.";
        } catch {
          if (!section.isConnected || current !== revision || snapshot !== fingerprint()) return;
          checking = false; failure = true;
          results.textContent = "Could not check for customer matches. ";
          const retry = document.createElement("button"); retry.type = "button"; retry.textContent = "Retry customer check";
          retry.onclick = controller.refresh; results.append(retry);
        }
        update();
      }, 220);
    },
  };
  section.customerMatches = controller;
  section.addEventListener("input", () => {
    if (cust) {
      const notice = $("#customer-edit-notice");
      if (notice) notice.textContent = Object.keys(customerProfileChanges()).length
        ? "Customer details changed. At checkout, choose whether to update the saved customer or use these details for this order only." : "";
      setOrderSaveDisabled(!orderQuote || savingOrder);
      if (chargingHouseAccount()) taxPreview();
      return;
    }
    controller.refresh();
    if (chargingHouseAccount()) taxPreview();
  });
  controller.refresh();
}

function bindIntakeAcknowledgment() {
  const ack = $("#f-ack");
  ack.oninput = () => {
    ack.dataset.edited = "1";
    syncIntakeAcknowledgment();
  };
  $("#f-ack-reset").onclick = () => {
    delete ack.dataset.edited;
    syncIntakeAcknowledgment();
    ack.focus();
  };
}

function syncIntakeAcknowledgment() {
  const ack = $("#f-ack");
  const sympathy = /\b(sympathy|funeral)\b/i.test($("#f-occasion").value);
  $("#f-ack-reset").hidden = !sympathy || !ack.dataset.edited;
  if (sympathy) $("#intake-acknowledgment").open = true;
  if (!ack.dataset.edited) {
    ack.value = sympathy ? Object.values(intakeSenderContact()).filter(Boolean).join("\n") : "";
  }
}

function fillSenderFromBuyer() {
  $("#f-sender").value = cust?.name || "";
  const attention = $("#f-sender-attention");
  if (attention) attention.value = cust?.attention || "";
  fillIntakeAddress("f-sender-address", savedIntakeAddress(cust?.billing_address,
    {company: cust?.company, ...(cust?.billing_custom ? {} : profileAddressFields(cust))}));
  $("#f-sender-phone").value = cust?.phone || "";
  $("#f-sender-email").value = cust?.email || "";
  if ($("#f-review-consent")) $("#f-review-consent").value = "";
  for (const type of ["home", "cell"]) {
    const input = $("#f-phone-" + type);
    if (input) {input.value = cust?.["phone_" + type] || ""; $("#f-phone-" + type + "-label").hidden = !input.value;}
  }
  if (cust) cust.intakeBaseline = senderCustomerProfile();
  if ($("#customer-edit-notice")) $("#customer-edit-notice").textContent = "";
  syncIntakeAcknowledgment();
}

function showSelectedCustomer() {
  const selected = $("#cust-picked");
  selected.replaceChildren();
  const exempt = $("#f-tax-exempt"), exemptionId = $("#f-tax-exempt-id");
  delete exempt.dataset.edited;
  exempt.checked = Boolean(cust?.tax_exempt);
  exemptionId.value = "";
  exemptionId.placeholder = exempt.checked ? "Saved customer ID" : "";
  exemptionId.disabled = !exempt.checked;
  exemptionId.required = exempt.checked;
  loadPreviousCardMessages(cust);
  loadPreviousRecipients(cust);
  loadCommonItems(cust);
  taxPreview();
  if (!cust) return;
  senderMatchController()?.reset();
  selected.append(document.createTextNode(`Selected buyer ${cust.name}${cust.tax_exempt ? " · Tax exempt" : ""} `));
  const clear = document.createElement("button");
  clear.type = "button";
  clear.className = "mini";
  clear.textContent = "Clear buyer";
  clear.onclick = () => {
    cust = null;
    fillSenderFromBuyer();
    showSelectedCustomer();
    senderMatchController()?.refresh();
  };
  selected.append(clear);
}

async function loadPreviousCardMessages(buyer) {
  const select = $("#previous-card-message"), status = $("#previous-card-message-status");
  if (!select || !status) return;
  const revision = (select.messageRevision || 0) + 1;
  select.messageRevision = revision;
  select.disabled = true;
  select.onchange = null;
  select.replaceChildren(new Option(buyer ? "Loading previous card messages…" : "Select a customer first", ""));
  status.textContent = buyer ? "Checking this customer's card messages…" : "Choose the sender's customer account to see previous card messages.";
  if (!buyer) return;
  const data = await jget(`/api/customers/${encodeURIComponent(buyer.customer_id)}/previous-card-messages`).catch(() => null);
  if (!select.isConnected || cust !== buyer || select.messageRevision !== revision) return;
  select.replaceChildren(new Option("Choose a previous card message", ""));
  if (!Array.isArray(data?.rows)) {
    status.textContent = "Previous card messages are unavailable. You can still write a message below.";
    return;
  }
  const messages = data.rows;
  status.textContent = messages.length ? "Most recent first. Choose a message, then check or edit it below."
    : "No previous card messages on this account. Write a message below.";
  messages.forEach((entry, index) => {
    const preview = entry.message.replace(/\s+/g, " ").trim();
    select.add(new Option(`${preview.slice(0, 120)}${preview.length > 120 ? "…" : ""} · Order ${entry.last_order} · ${entry.order_count} ${entry.order_count === 1 ? "use" : "uses"}`, String(index)));
  });
  select.disabled = !messages.length;
  select.onchange = () => {
    const entry = select.value === "" ? null : messages[Number(select.value)];
    if (!entry) return;
    const card = $("#f-card");
    card.value = entry.message;
    card.dispatchEvent(new Event("input", {bubbles: true}));
    status.textContent = `Copied from order ${entry.last_order}. You can edit the message for this order.`;
    card.focus();
  };
}

async function loadPreviousRecipients(buyer) {
  const select = $("#previous-recipient"), status = $("#previous-recipient-status");
  if (!select || !status) return;
  const revision = (select.recipientRevision || 0) + 1;
  select.recipientRevision = revision;
  select.disabled = true;
  select.onchange = null;
  select.replaceChildren(new Option(buyer ? "Loading previous recipients…" : "Select a customer first", ""));
  status.textContent = buyer ? "Checking this customer's order history…" : "Choose the sender's customer account to see previous recipients.";
  if (!buyer) return;
  const data = await jget(`/api/customers/${encodeURIComponent(buyer.customer_id)}/previous-recipients`).catch(() => null);
  if (!select.isConnected || cust !== buyer || select.recipientRevision !== revision) return;
  select.replaceChildren(new Option("Choose a previous recipient", ""));
  if (!Array.isArray(data?.rows)) {
    status.textContent = "Previous recipients are unavailable. You can still enter a recipient below.";
    return;
  }
  const recipients = data.rows;
  status.textContent = recipients.length ? "Most recent first. Choose a recipient, then check or edit their details below."
    : "No previous delivery recipients on this account. Enter a recipient below.";
  recipients.forEach((recipient, index) => {
    const address = recipient.address.replace(/\s*\n\s*/g, ", ");
    select.add(new Option(`${recipient.name} · ${address}${recipient.phone ? " · " + recipient.phone : ""}`, String(index)));
  });
  select.disabled = !recipients.length;
  select.onchange = () => {
    const recipient = select.value === "" ? null : recipients[Number(select.value)];
    if (!recipient) return;
    $("#f-recipient").value = recipient.name || "";
    $("#f-recipient-phone").value = recipient.phone || "";
    $("#f-recipient-email").value = recipient.email || "";
    fillDeliveryLocation(recipient.address);
    $("#recipient-search").value = "";
    $("#recipient-results").replaceChildren();
    $("#venue-search").value = "";
    $("#venue-results").replaceChildren();
    setOrderSaveDisabled(!orderQuote || savingOrder);
    status.textContent = `Copied from order ${recipient.last_order}. Check the recipient details before saving.`;
    $("#f-recipient").focus();
  };
}

async function loadCommonItems(buyer) {
  const panel = $("#common-items"), select = $("#common-item"), add = $("#add-common-item");
  const status = $("#common-item-status"), price = $("#common-item-price");
  panel.hidden = true;
  select.replaceChildren(new Option("Choose an item", ""));
  add.disabled = true;
  status.textContent = buyer ? "Checking for repeat purchases…" : "";
  price.textContent = "";
  if (!buyer) return;
  const data = await jget(`/api/customers/${encodeURIComponent(buyer.customer_id)}/commonly-ordered`).catch(() => null);
  if (!panel.isConnected || cust !== buyer) return;
  if (!Array.isArray(data?.rows)) {
    status.textContent = "Commonly ordered items are unavailable.";
    return;
  }
  const items = data.rows;
  status.textContent = items.length ? "" : "No repeat purchases on this account.";
  if (!items.length) return;
  items.forEach((item, index) => {
    const name = [item.name, item.variant].filter(Boolean).join(" · ");
    select.add(new Option(`${name} · ${item.order_count} orders`, String(index)));
  });
  const selected = () => select.value === "" ? null : items[Number(select.value)];
  select.onchange = () => {
    const item = selected();
    add.disabled = !item;
    price.textContent = !item ? "" : item.price === null ? "Enter a price before checkout."
      : `${item.price_source} ${financeMoney(item.price)}`;
  };
  add.onclick = () => {
    const item = selected();
    if (!item) return;
    const {name, variant, sku, product_id, category} = item;
    formItems.push({name, variant, sku, product_id, category, price: item.price ?? "", qty: 1});
    select.value = "";
    select.onchange();
    drawItems();
    if (item.price === null) $(`[data-i="${formItems.length - 1}"][data-k="price"]`).focus();
  };
  panel.hidden = false;
}
function intakeAddressValues(prefix) {
  return Object.fromEntries(intakeAddressFields.map(key => [key, $("#" + prefix + "-" + key)?.value.trim() || ""]));
}
function profileAddressFields(profile) {
  const {street, city, state, zip: postal, country} = profile || {};
  return {street, city, state, postal, country};
}
function senderAddressValues() {
  return intakeAddressValues("f-sender-address");
}

function formattedIntakeAddress({company, street, unit, city, state, postal, country}) {
  return POSCommon.postalAddress({company,street,unit,city,state,postal,country});
}
function formattedRoutingAddress(fields) {
  return formattedIntakeAddress({...fields, company: "", unit: ""});
}
function savedIntakeAddress(address, hints = {}) {
  const raw = (address || "").replace(/<br\s*\/?>/gi, "\n");
  const parts = raw.split(/[\r\n,]+/).map(part => part.trim()).filter(Boolean);
  const fields = {};
  const states = ["Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut", "Delaware",
    "Florida", "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas", "Kentucky", "Louisiana",
    "Maine", "Maryland", "Massachusetts", "Michigan", "Minnesota", "Mississippi", "Missouri", "Montana",
    "Nebraska", "Nevada", "New Hampshire", "New Jersey", "New Mexico", "New York", "North Carolina", "North Dakota",
    "Ohio", "Oklahoma", "Oregon", "Pennsylvania", "Rhode Island", "South Carolina", "South Dakota", "Tennessee",
    "Texas", "Utah", "Vermont", "Virginia", "Washington", "West Virginia", "Wisconsin", "Wyoming"];
  if (parts.length === 1) {
    const statePattern = states.join("|");
    const match = parts[0].match(new RegExp(`^(.+?)\\s+(${statePattern}|[A-Z]{2})\\s+(\\d{5}(?:-\\d{4})?)$`, "i"));
    if (match) {
      let before = match[1].trim();
      const city = String(hints.city || "").trim();
      if (city && before.toLowerCase().endsWith(" " + city.toLowerCase())) {
        fields.city = city;
        before = before.slice(0, -city.length).trim();
      }
      fields.street = before;
      fields.state = match[2];
      fields.postal = match[3];
      for (const key of intakeAddressFields) if (hints[key] && String(hints[key]).trim()) fields[key] = hints[key];
      return fields;
    }
  }
  const postalPattern = /(?:^|\s)(\d{5}(?:-\d{4})?|[A-Z]\d[A-Z] ?\d[A-Z]\d)$/i;
  if (parts.length > 1 && (usIntakeCountry.test(parts.at(-1)) || /^Canada$/i.test(parts.at(-1))
      || parts.length > 2 && postalPattern.test(parts.at(-2)) && /^[A-Za-z][A-Za-z .'-]+$/.test(parts.at(-1))
      || hints.country && parts.at(-1).toLowerCase() === hints.country.toLowerCase())) {
    fields.country = parts.pop();
  }
  const postal = parts.at(-1)?.match(postalPattern);
  if (postal && (parts.length > 1 || postal.index === 0 && hints.street)) {
    fields.postal = postal[1];
    const tail = parts.pop().slice(0, postal.index).trim();
    if (tail) parts.push(tail);
  }
  const candidate = parts.at(-1) || "";
  const state = candidate.match(/^(?:(.+)\s+)?([A-Z]{2})$/);
  if (state && (parts.length > 1 || hints.city)) {
    fields.state = state[2].toUpperCase();
    parts.pop();
    if (state[1]) fields.city = state[1];
  }
  if (!fields.state && fields.postal && parts.length > 2 && /^[A-Za-z][A-Za-z ]{2,59}$/.test(candidate)
      && !/^\s*(?:apt|suite|room|unit|floor)\b/i.test(parts.at(-2))) {
    fields.state = parts.pop();
  }
  if (!fields.city && (fields.postal || fields.state) && (parts.length > 1 || hints.street)) fields.city = parts.pop();
  if (parts[0] && hints.company && parts[0].toLowerCase() === hints.company.toLowerCase()) parts.shift();
  if (parts.length > 1 && !/^\d/.test(parts[0]) && /^\d/.test(parts[1])) fields.company = parts.shift();
  const street = parts.shift() || "";
  if (street) fields.street = street;
  if (parts.length) fields.unit = parts.join(", ");
  for (const key of intakeAddressFields) {
    if (hints[key] && String(hints[key]).trim()) fields[key] = hints[key];
  }
  return fields;
}
function fillIntakeAddress(prefix, fields) {
  for (const key of intakeAddressFields) $("#" + prefix + "-" + key).value = fields[key] || "";
  $("#" + prefix + "-street").dispatchEvent(new Event("address-filled"));
}
function fillDeliveryLocation(address, hints = {}) {
  fillIntakeAddress("f-address", savedIntakeAddress(address, hints));
  $("#f-address-type").value = "";
  $("#f-address-postal").dispatchEvent(new Event("input", {bubbles: true}));
}
function bindIntakeAddressSuggestions(prefix) {
  const input = $("#" + prefix + "-street"), list = $("#" + prefix + "-suggestions");
  const status = $("#" + prefix + "-address-status");
  const group = input.closest('[role="group"]');
  let session, pending, revision = 0;
  function invalidate() {
    pending?.abort();
    return ++revision;
  }
  function clear() {
    list.replaceChildren();
    list.hidden = true;
    status.hidden = true;
  }
  function showStatus(text) {
    status.textContent = text;
    status.hidden = false;
  }
  const refresh = debounce(async (search, current, token) => {
    if (!input.isConnected || current !== revision) return;
    pending = new AbortController();
    try {
      const rows = await jpost("/api/order-address/suggest", {input: search, session: token}, "POST", pending.signal);
      if (!input.isConnected || current !== revision) return;
      if (!Array.isArray(rows) || !rows.length) return;
      const buttons = rows.map(({id, label}) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "mini";
        button.textContent = label;
        button.onclick = async () => {
          clear();
          const selected = invalidate();
          session = null;
          input.focus();
          showStatus("Looking up the selected address…");
          pending = new AbortController();
          try {
            const address = await jpost("/api/order-address/resolve", {id, session: token}, "POST", pending.signal);
            if (!input.isConnected || selected !== revision) return;
            const before = intakeAddressValues(prefix);
            fillIntakeAddress(prefix, {...address, company: before.company, unit: address.unit || before.unit});
            if (prefix === "f-address") $("#f-address-postal").dispatchEvent(new Event("input", {bubbles: true}));
            else { syncIntakeAcknowledgment(); senderMatchController()?.refresh(); }
            showStatus("Address filled from ");
            const attribution = document.createElement("span");
            attribution.translate = false;
            attribution.textContent = "Google Maps";
            status.append(attribution);
            for (const item of address.attributions || []) {
              status.append(" · ");
              if (/^https?:\/\//i.test(item.url)) {
                const link = document.createElement("a");
                link.href = item.url;
                link.textContent = item.provider;
                link.target = "_blank";
                link.rel = "noopener noreferrer";
                status.append(link);
              } else status.append(item.provider);
            }
          } catch (error) {
            if (input.isConnected && selected === revision) showStatus(error.message);
          }
        };
        return button;
      });
      const attribution = document.createElement("small");
      attribution.translate = false;
      attribution.textContent = "Google Maps";
      list.replaceChildren(...buttons, attribution);
      list.hidden = false;
    } catch (error) {
      if (input.isConnected && current === revision) showStatus(error.message);
    }
  }, 200);
  group.addEventListener("focusout", event => {
    if (group.contains(event.relatedTarget)) return;
    invalidate();
    session = null;
    clear();
  });
  group.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      invalidate();
      session = null;
      clear();
      input.focus();
    } else if (event.key === "ArrowDown" && event.target === input && !list.hidden) {
      event.preventDefault();
      list.querySelector("button")?.focus();
    }
  });
  input.addEventListener("address-filled", () => {
    invalidate();
    session = null;
    clear();
  });
  group.addEventListener("input", event => {
    const current = invalidate();
    clear();
    if (event.target !== input) return;
    const {street, city, state} = intakeAddressValues(prefix);
    if (street.length < 3) return;
    session ||= uniquePaymentKey().slice(0, 36);
    refresh([street, city, state].filter(Boolean).join(", ").slice(0, 200), current, session);
  });
}
function bindVenueShortcuts(addresses, selectVenue) {
  const input = $("#venue-search");
  const results = $("#venue-results");
  const venues = addresses.filter(venue => venue.street?.trim() && venue.city?.trim());
  input.addEventListener("input", () => {
    const query = input.value.trim().toLowerCase();
    results.replaceChildren();
    if (query.length < 2) return;
    const matches = venues.filter(venue => [venue.company, venue.street, venue.city, venue.postcode]
      .some(value => String(value || "").toLowerCase().includes(query))).slice(0, 12);
    for (const venue of matches) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "mini";
      button.textContent = [venue.company, venue.street, venue.city].filter(Boolean).join(" · ");
      button.onclick = () => {
        selectVenue(venue);
        input.value = "";
        results.replaceChildren();
      };
      results.append(button);
    }
    if (!matches.length) results.textContent = "No matching venue shortcuts.";
  });
}
function syncFulfillmentCharges(mode) {
  const wire = mode === "Wire Out";
  $("#intake-wire-charge").hidden = !wire;
  if (wire && $("#f-wireoutfee").value === "") {
    $("#f-wireoutfee").value = shopSettings.wire_service_fee || "0.00";
  }
  $("#intake-delivery-charge").hidden = mode !== "Delivery" && !wire;
  $("#intake-delivery-charge").classList.toggle("intake-wide", wire);
  $("#delivery-charge-label").textContent = wire ? "Wire-Out delivery charge" : "Delivery charge";
  $("#wire-charge-help").hidden = !wire;
  $("#f-delivery").readOnly = false;
  if (mode !== "Delivery") deliveryFeeOverride = false;
  syncDeliveryFeeOverride();
  if (!wire && mode !== "Delivery") $("#f-delivery").value = "0";
}
function wireOutRelayAmount() {
  if (!orderQuote || !(orderQuote.subtotal - orderQuote.discount > 0)) return 0;
  return orderQuote.subtotal - orderQuote.discount + Number($("#f-delivery").value || 0) + orderQuote.tax;
}
function syncWireOutReadiness() {
  const controls = $("#wire-out-controls"), status = $("#wire-out-readiness");
  if (!controls || !status) return;
  const amount = wireOutRelayAmount();
  controls.disabled = !(amount > 0);
  if (amount > 0) status.textContent = `Amount sent to FSN: ${money(amount)} (products after discounts + delivery + tax). Choose routing below. Wire service fees, tips and card fees are separate.`;
  else if (!formItems.some(item => item.name.trim() && Number(item.price) > 0)) status.textContent = "Add a priced product to the ticket before choosing Wire-Out routing.";
  else if (formItems.some(item => item.name.trim() && item.price === "")) status.textContent = "Enter a price for each product before choosing Wire-Out routing.";
  else status.textContent = orderQuote ? "Products must have a positive total after discounts before choosing Wire-Out routing." : "Waiting for current ticket totals. Routing becomes available when a positive product total is ready.";
}
function isLocalDelivery() {
  return $("#f-fulfillment").value === "Delivery";
}
function routeRequired() {
  return (shopSettings.delivery_distance_enabled === "1" || shopSettings.delivery_zip_enabled === "1") && isLocalDelivery();
}
function deliveryApproved() {
  return !deliveryPending && (!routeRequired() || (deliveryRoute && (!deliveryRoute.requires_override || $("#delivery-route-override").checked)));
}
function queueDeliveryMileage() {
  clearTimeout(deliveryTimer);
  deliveryRoute = null;
  deliveryPending = false;
  const revision = ++deliveryRevision;
  const panel = $("#delivery-route"), output = $("#delivery-route-output");
  wireOutIntake?.changedAddress();
  wireOutSuggestion(null);
  panel.hidden = !isLocalDelivery();
  $("#calculate-delivery").hidden = true;
  const map = $("#delivery-route-map");
  map.hidden = true;
  map.removeAttribute("href");
  $("#delivery-route-warning").hidden = $("#delivery-route-confirm").hidden = true;
  $("#delivery-route-override").checked = false;
  $("#f-delivery").readOnly = false;
  if (routeRequired() && !deliveryFeeOverride) {
    $("#f-delivery").value = shopSettings.delivery_default || "";
    taxPreview();
  }
  syncDeliveryFeeOverride();
  setOrderSaveDisabled(!orderQuote || savingOrder);
  if (panel.hidden) return;
  if (!routeRequired() && shopSettings.delivery_routing_configured !== "1") {
    output.textContent = "Driving mileage is unavailable until Google Routes is configured.";
    if (completeDeliveryAddress()) wireOutSuggestion(null, true);
    return;
  }
  if (!completeDeliveryAddress()) {
    output.textContent = "Enter the street, city, state and ZIP for estimated mileage.";
    return;
  }
  deliveryPending = true;
  setOrderSaveDisabled(true);
  output.textContent = "Calculating estimated driving mileage…";
  deliveryTimer = setTimeout(() => {
    if (panel.isConnected && revision === deliveryRevision) refreshDeliveryRoute();
  }, 500);
}
function completeDeliveryAddress() {
  const {street, city, state, postal, country} = intakeAddressValues("f-address");
  const isUS = usIntakeCountry.test(country);
  const zip = /^\d{5}(?:-\d{4})?$/.test(postal);
  const canada = /^[A-Z]\d[A-Z] ?\d[A-Z]\d$/i.test(postal);
  return street && city && state && (isUS ? zip : country ? postal : zip || canada);
}
async function refreshDeliveryRoute() {
  if (!isLocalDelivery() || !completeDeliveryAddress()) return;
  clearTimeout(deliveryTimer);
  const button = $("#calculate-delivery");
  const revision = ++deliveryRevision;
  const output = $("#delivery-route-output");
  const fields = intakeAddressValues("f-address");
  const address = formattedIntakeAddress(fields);
  deliveryRoute = null;
  deliveryPending = true;
  $("#delivery-route-override").checked = false;
  setOrderSaveDisabled(true);
  button.hidden = true;
  output.textContent = "Calculating estimated driving mileage…";
  try {
    const route = await jpost("/api/delivery/quote", {address, address_fields: fields});
    if (!button.isConnected || revision !== deliveryRevision) return;
    if (routeRequired() && !route.token) throw new Error("Reload the POS to calculate the delivery route.");
    deliveryRoute = route.token ? route : null;
    wireOutSuggestion(route, route.one_way_miles == null);
    const fee = route.charge == null ? "" :
      ` · ${money(route.charge)} delivery (${route.price_zip ? "ZIP " + route.price_zip : route.mileage_basis === "round_trip" ? "round trip" : "one way"})`;
    output.textContent = route.round_trip_miles == null
      ? route.price_zip ? "Driving mileage unavailable" + fee : (routeRequired() ? "Driving mileage unavailable. Enter a delivery charge." : "Driving mileage unavailable.")
      : `Estimated mileage · ${route.one_way_miles} mi one way · ${route.round_trip_miles} mi round trip${fee}`;
    const map = $("#delivery-route-map");
    if (route.directions_url) {
      map.href = route.directions_url;
      map.hidden = false;
    }
    button.hidden = route.round_trip_miles != null;
    const warning = $("#delivery-route-warning");
    warning.textContent = (route.warning || "") + (route.requires_override && !permissions("approvals") ? " Ask a manager to approve this delivery." : "");
    warning.hidden = !route.warning;
    $("#delivery-route-confirm").hidden = !route.requires_override || !permissions("approvals");
    if (route.charge != null && !deliveryFeeOverride) $("#f-delivery").value = route.charge.toFixed(2);
    $("#f-delivery").readOnly = false;
    syncDeliveryFeeOverride();
    if (routeRequired()) taxPreview();
  } catch (err) {
    if (button.isConnected && revision === deliveryRevision) {
      output.textContent = err.message;
      wireOutSuggestion(null, true);
      button.hidden = false;
    }
  } finally {
    if (button.isConnected && revision === deliveryRevision) {
      deliveryPending = false;
      setOrderSaveDisabled(!orderQuote || savingOrder);
    }
  }
}
function chargingHouseAccount() {
  return $("#p-method").value === "house_account";
}

function houseChargeNeedsBuyer() {
  return chargingHouseAccount() && !cust && !$("#f-sender").value.trim();
}

function orderPriceInputs() {
  const charge = chargingHouseAccount();
  const amount = $("#p-amount").value;
  const method = $("#p-method").value === "credit_card_offline" ? "credit_card" : $("#p-method").value;
  return {
    items: formItems,
    ...(cust?.customer_id ? {customer_id:cust.customer_id} : {}),
    ...($("#f-tax-exempt")?.dataset?.edited ? {order_tax_exemption: $("#f-tax-exempt").checked
      ? $("#f-tax-exempt-id").value.trim() : null} : {}),
    ...($("#f-order-discount")?.value ? {sale_discount:{mode:$("#f-order-discount-mode").value,value:$("#f-order-discount").value}} : {}),
    channel_suffix: $("#f-suffix").value,
    delivery_charge: $("#f-delivery").value,
    delivery_fee_override: deliveryFeeOverride && isLocalDelivery(),
    wire_out_fee: $("#f-fulfillment").value === "Wire Out" ? $("#f-wireoutfee").value : "0",
    tips: $("#f-tip").value,
    payment_method: method,
    ...(method === "credit_card" && $("#p-waive-fee")?.checked ? {waive_credit_card_fee:true} : {}),
    ...(method === "write_off" ? {write_off_category: $("#write-off-category").value,write_off_reason: $("#write-off-reason").value.trim()} : {}),
    check_number: method === "check" ? $("#p-check-number").value.trim() : null,
    payment: !charge && !["cod","write_off","split"].includes(method) && amount ? {method, amount} : null,
    ...(charge ? {charge_to_house_account: true} : {}),
  };
}
function requiredContactIssue() {
  const sender = {...intakeSenderContact(), address: senderAddressValues().street};
  for (const [key, label] of [["name", "name"], ["address", "street address"], ["phone", "phone"]]) {
    if (!sender[key]) return `Enter the sender ${label} before completing the order.`;
  }
  const mode = $("#f-fulfillment").value;
  if (mode !== "Taken" && mode !== "Pickup") {
    for (const [id, label] of [["f-recipient", "name"], ["f-address-street", "street address"], ["f-recipient-phone", "phone"]]) {
      if (!document.getElementById(id).value.trim()) return `Enter the recipient ${label} before completing the order.`;
    }
    if (mode === "Wire Out" && wireOutIntake?.hasProvider() && $("#f-recipient").value.trim().split(/\s+/).length < 2) {
      return "Enter the recipient first and last name for Wire Out.";
    }
  }
  return "";
}
function isOrderCardPayment(method) {
  return method === "credit_card" || method === "credit_card_offline";
}

function syncOrderFeeWaiver() {
  const method = $("#p-method").value;
  const card = isOrderCardPayment(method);
  const waiver = $("#p-waive-fee");
  $("#p-waive-fee-field").hidden = Boolean(method) && !card;
  if (!card || orderCardFeeEnabled === false) waiver.checked = false;
  waiver.disabled = savingOrder || !card || orderCardFeeEnabled === false;
  $("#p-waive-fee-help").textContent = orderCardFeeEnabled === false
    ? "This location does not charge a credit card fee."
    : !method ? "Select Credit to use this option." : "";
}

function setOrderSaveDisabled(disabled) {
  syncOrderFeeWaiver();
  syncWireOutReadiness();
  wireOutIntake?.refresh();
  const missingFields = highlightCheckoutRequirements();
  const pickupIncomplete = $("#f-fulfillment").value === "Pickup" &&
    (!$("#f-ddate").validity.valid || !$("#f-pickup-time").validity.valid);
  let message = "";
  if (!savingOrder) {
    if (!$("#f-ddate").value || !$("#f-ddate").validity.valid) message = "Enter a valid fulfillment date.";
    else if (pickupIncomplete) message = "Enter both a pickup date and a pickup time.";
    else if (!$("#p-method").value) message = "Select a payment type before completing the order.";
    else if (requiresPaymentAmount($("#p-method").value) &&
             !(Number($("#p-amount").value || orderQuote?.before_credit_fee) > 0))
      message = "Enter a payment amount greater than zero or choose Use full balance.";
    else if ($("#p-method").value==="write_off" && (!$("#write-off-category").value || !$("#write-off-reason").value.trim())) message = "Choose a write-off category and enter the reason.";
    else if ($("#p-method").value==="write_off" && $("#f-fulfillment").value==="Wire Out") message = "Shop write-offs are available only for local arrangements.";
    else if (houseChargeNeedsBuyer()) message = "Select a buyer account or enter the sender’s name.";
    else if (senderMatchController()?.issue()) message = senderMatchController().issue();
    else if (missingFields.length) message = "Complete the highlighted fields before recording payment.";
    else if (requiredContactIssue()) message = requiredContactIssue();
    else if ($("#f-fulfillment").value === "Wire Out" && wireOutIntake?.issue()) message = wireOutIntake.issue();
    else if (!deliveryApproved()) {
      message = deliveryPending ? "Calculating delivery mileage…"
        : deliveryRoute?.requires_override ? "Approve the delivery override to continue."
        : "Complete the delivery address and check the mileage.";
    }
  }
  const blocker = $("#checkout-blocker");
  if (blocker.textContent !== message) blocker.textContent = message;
  blocker.hidden = !message;
  const blocked = disabled || Boolean(message);
  $("#save-order").disabled = blocked;
  $("#save-email-receipt").disabled = blocked;
  const printReceipt = $("#save-print-receipt");
  if (printReceipt) printReceipt.disabled = blocked;
}

function showCounterTotal(total, label = "Total") {
  $("#counter-total-label").textContent = label;
  $("#counter-mobile-label").textContent = label;
  $("#counter-total").textContent = total;
  $("#counter-mobile-total").textContent = total;
}

function requiresPaymentAmount(method) {
  return Boolean(method) && !["house_account", "cod", "write_off", "split"].includes(method);
}

function orderCardMode(picker) {
  return picker.value === "credit_card" ? picker.dataset.cardMode : "";
}

async function quoteFullPayment(inputs, balance, post) {
  if (!(balance > 0)) throw new Error("Enter a payment amount greater than zero.");
  const payment = {method: inputs.payment_method, amount: balance.toFixed(2)};
  const full = await post("/api/orders/quote", {...inputs, payment});
  if (full.before_credit_fee !== balance || !(full.payment_total > 0) || full.payment_total !== full.grand_total)
    throw new Error("The order total changed. Review the amount before paying.");
  return {full, payment};
}

function taxPreview() {
  const el = $("#tax-preview");
  if (!el) return;
  clearTimeout(quoteTimer);
  const revision = ++quoteRevision;
  orderQuote = null;
  $("#p-cash")?.refreshCash?.();
  showCounterTotal("—");
  $("#counter-amounts").replaceChildren();
  setOrderSaveDisabled(true);
  $("#use-full-balance").disabled = true;
  if (!formItems.some(item => item.name.trim())) {
    el.textContent = "Add an item to see the total.";
    return;
  }
  if (formItems.some(item => item.name.trim() && item.price === "")) {
    el.textContent = "Enter a price for each item before checkout.";
    return;
  }
  // Keep quoting the order while a required amount is empty so Use full balance works.
  const amount = $("#p-amount");
  if (!$("#p-amount-field").hidden && (amount.validity.badInput || amount.validity.stepMismatch || Number(amount.value) < 0)) {
    el.textContent = "Enter a valid payment amount with up to two decimal places.";
    return;
  }
  el.textContent = "Updating totals…";
  quoteTimer = setTimeout(async () => {
    if (!el.isConnected || revision !== quoteRevision) return;
    const inputs = orderPriceInputs();
    try {
      const q = await jpost("/api/orders/quote", inputs);
      if (!el.isConnected || revision !== quoteRevision) return;
      displayOrderQuote(q, inputs, el);
    } catch (err) {
      if (el.isConnected && revision === quoteRevision) el.textContent = err.message;
    }
  }, 140);
}

function displayOrderQuote(q, inputs, el) {
  if (typeof q.grand_total !== "number") throw new Error("Reload the POS to update totals.");
  if (!$("#f-tax-exempt").dataset.edited) {
    $("#f-tax-exempt").checked = Boolean(q.tax_exempt);
    const id = $("#f-tax-exempt-id");
    id.value = q.tax_exempt_id || "";
    id.disabled = !q.tax_exempt;
    id.required = Boolean(q.tax_exempt);
  }
  // Keep the location's last known fee policy while editing an incomplete order.
  orderCardFeeEnabled = q.can_waive_card_fee;
  orderQuote = q;
  $("#p-cash")?.refreshCash?.();
  const breakdown = [["Subtotal", q.subtotal], ["Discount", q.discount ? -q.discount : 0],
    ["Delivery", Number(inputs.delivery_charge)], ["Wire service fee", Number(inputs.wire_out_fee)],
    ["Tip", Number(inputs.tips)], ["Tax", q.tax], ["Credit-card fee", q.credit_card_fee]];
  if (q.payment_total > 0) {
    // The fee and its tax are already included in both quoted amounts.
    const total = Math.round(q.grand_total * 100);
    const applied = Math.min(total, Math.round(q.payment_total * 100));
    breakdown.push(["Order total", q.grand_total], ["Payment applied", -applied / 100]);
    showCounterTotal(money((total - applied) / 100), "Due after payment");
  } else {
    showCounterTotal(money(q.grand_total));
  }
  $("#counter-amounts").innerHTML = breakdown.filter(([label, amount]) => label === "Subtotal" || label === "Tax" || amount)
    .map(([label, amount]) => `<div><dt>${label === "Tax" ? (inputs.payment_method === "write_off" ? "Estimated tax (reference only)" : q.tax_exempt ? "Tax (exempt)" : `Tax (${esc(q.tax_rate)}%)`) : label}</dt><dd>${money(amount)}</dd></div>`).join("");
  const parts = [];
  if (inputs.payment_method === "write_off") parts.push(`Shop write-off value before estimated tax ${money(q.grand_total-q.tax)} · No money due or received`);
  if (q.store_credit_cents) parts.push(`Overpayment ${money(q.store_credit_cents / 100)} — confirmation required to keep as store credit`);
  if (q.tax_exempt) parts.push("Tax-exempt order");
  if (q.delivery_tax) parts.push(`Delivery tax ${money(q.delivery_tax)} included`);
  if (inputs.waive_credit_card_fee && q.can_waive_card_fee) parts.push("Card fee waived");
  if (q.credit_card_fee) parts.push(`Credit-card fee (${q.credit_card_fee_rate}%) ${money(q.credit_card_fee)}`);
  if (inputs.charge_to_house_account) {
    if (!houseChargeNeedsBuyer()) parts.push(`House account charge ${money(q.house_account_charge)}`);
  }
  if (inputs.payment_method === "credit_card" && q.payment_total > 0) {
    const cardMode = orderCardMode($("#p-method"));
    const action = cardMode === "sandbox" ? "Test card only" : cardMode ? "Pay by card" : "Collect on terminal";
    parts.push(`${action} ${money(q.payment_total)}`);
  }
  el.textContent = parts.join(" · ");
  $("#item-rows").querySelectorAll("[data-line-total]").forEach(cell => {
    cell.textContent = money(q.line_totals[cell.dataset.lineTotal]) || "—";
  });
  setOrderSaveDisabled(savingOrder);
  $("#use-full-balance").disabled = savingOrder || Boolean(inputs.charge_to_house_account);
}

function drawItems() {
  const count = formItems.length;
  $("#counter-count").textContent = `${count} ${count === 1 ? "item" : "items"}`;
  $("#counter-empty").hidden = Boolean(count);
  $("#counter-lines").hidden = !count;
  $("#item-rows").innerHTML = formItems.map((it, i) => `
    <tr><td><input data-i="${i}" data-k="name" aria-label="Item ${i + 1} description" value="${esc(it.name)}" style="width:100%" placeholder="Arrangement description">
    ${it.variant ? `<div class="sub">${esc(it.variant)}</div>` : ""}</td>
    <td><input data-i="${i}" data-k="qty" aria-label="Item ${i + 1} quantity" type="number" step="any" value="${esc(it.qty ?? 1)}" size="4" class="num"></td>
    <td><input data-i="${i}" data-k="price" aria-label="Item ${i + 1} price" type="number" step="0.01" value="${esc(it.price ?? "")}" size="7" class="num"></td>
    <td><input data-i="${i}" data-k="discount" aria-label="Item ${i + 1} discount" type="number" step="0.01" value="${esc(it.discount ?? "")}" size="6" class="num"></td>
    <td class="num" data-line-total="${i + 1}">—</td>
    <td><button class="mini" type="button" data-del="${i}" aria-label="Remove item ${i + 1}">✕</button></td></tr>`).join("");
  $("#item-rows").querySelectorAll("input").forEach(inp => inp.oninput = () => {
    const it = formItems[+inp.dataset.i];
    it[inp.dataset.k] = inp.value;
    taxPreview();
  });
  $("#item-rows").querySelectorAll("button[data-del]").forEach(b => b.onclick = () => {
    formItems.splice(+b.dataset.del, 1); drawItems();
  });
  taxPreview();
}

async function offerFullPayment(status, picker, amount) {
  const original = orderQuote, inputs = orderPriceInputs();
  const method = picker.value;
  let feedback = "";
  savingOrder = true;
  setOrderSaveDisabled(true);
  $("#use-full-balance").disabled = true;
  status.textContent = "Checking the full balance…";
  try {
    const {full, payment} = await quoteFullPayment(inputs, original.before_credit_fee, jpost);
    if (orderQuote !== original || picker.value !== method || amount.value || picker !== $("#p-method")) return false;
    const name = picker.selectedOptions[0].textContent;
    const detail = full.credit_card_fee > 0
      ? `\n\nIncludes the balance of ${money(full.before_credit_fee)} plus the card fee and applicable tax.` : "";
    if (!confirm(`Use the full balance of ${money(full.payment_total)} for ${name}?${detail}\n\nChoose Cancel to enter a different amount.`)) {
      amount.focus();
      return false;
    }
    amount.value = payment.amount;
    displayOrderQuote(full, {...inputs, payment}, $("#tax-preview"));
    return true;
  } catch (error) {
    if (orderQuote === original) {
      feedback = error.message;
      taxPreview();
    }
    return false;
  } finally {
    savingOrder = false;
    status.textContent = feedback;
    if (picker === $("#p-method")) {
      setOrderSaveDisabled(!orderQuote);
      $("#use-full-balance").disabled = !orderQuote || chargingHouseAccount();
    }
  }
}

async function saveOrder(printReceipt, sandbox = false, emailReceipt = false) {
  setOrderSaveDisabled(!orderQuote || savingOrder);
  if (!orderQuote || savingOrder || $("#save-order").disabled) return;
  const status = $("#save-msg");
  const picker = $("#p-method"), amount = $("#p-amount");
  if (requiresPaymentAmount(picker.value) && amount.value === "") {
    if (!await offerFullPayment(status, picker, amount) || $("#save-order").disabled) return;
  }
  const quoteSnapshot = orderQuote;
  const customerUpdate = await reviewCustomerUpdate();
  if (customerUpdate === null || orderQuote !== quoteSnapshot || savingOrder) return;
  let cashData;
  try {cashData = cashPaymentData($("#p-method").value, $("#p-cash"), orderQuote.payment_total);}
  catch (err) {status.textContent = err.message; return;}
  const mode = $("#f-fulfillment").value;
  const taken = mode === "Taken";
  const pickup = mode === "Pickup";
  const needsRecipient = !taken;
  const recipient = needsRecipient ? $("#f-recipient").value.trim() : "";
  const wireDraft = mode === "Wire Out" && wireOutIntake?.hasProvider() ? wireOutIntake.value() : null;
  const address = needsRecipient
    ? formattedIntakeAddress(wireDraft?.address || intakeAddressValues("f-address")) : "";
  const sender = intakeSenderContact();
  const {company: senderCompany, ...senderAddress} = senderAddressValues();
  const senderProfile = senderCustomerProfile();
  const creditApproval = storeCreditConfirmation(orderQuote.store_credit_cents, cust?.name || sender.name || "this customer");
  if (creditApproval === null) return;
  const body = {
    ...creditApproval,
    ...cashData,
    ...customerUpdate,
    ...orderPriceInputs(),
    expected_total: orderQuote.grand_total,
    expected_payment_total: orderQuote.payment_total ?? 0,
    amount_paid: orderQuote.payment_total,
    customer_id: cust?.customer_id || null,
    new_customer: cust ? null : senderProfile,
    match_sender_customer: true,
    customer_match_review: cust ? null : senderMatchController()?.token() || null,
    customer_name: sender.name,
    customer_email: $("#f-sender-email").value.trim() || null,
    ...orderTakerFields(),
    order_type: `${$("#f-request").value} / ${mode}`,
    delivery_date: $("#f-ddate").value || null,
    ...(pickup ? {pickup_time: $("#f-pickup-time").value} : {}),
    sender_name: sender.name,
    sender_address: [senderProfile.attention && "Attn: " + senderProfile.attention,
      formattedIntakeAddress(senderAddress)].filter(Boolean).join("\n"),
    sender_company: senderCompany || null,
    sender_phone: sender.phone,
    sender_phone_home: $("#f-phone-home").value.trim(),
    sender_phone_cell: $("#f-phone-cell").value.trim(),
    sender_email: $("#f-sender-email").value.trim() || null,
    ...($("#f-review-consent")?.value ? {pos_review_consent:$("#f-review-consent").value} : {}),
    recipient_name: recipient || null,
    recipient_phone: needsRecipient ? $("#f-recipient-phone").value.trim() : null,
    shipping_address: address || null,
    shipping_information: address ? $("#f-address-type").value || null : null,
    delivery_route_quote: deliveryRoute?.token || null,
    delivery_route_override: $("#delivery-route-override")?.checked || false,
    recipient_text: needsRecipient ? [recipient, address, $("#f-recipient-phone").value.trim()].filter(Boolean).join("\n") || null : null,
    recipient_email: needsRecipient ? $("#f-recipient-email").value.trim() || null : null,
    delivery_instructions: taken ? null : $("#f-instructions").value || null,
    card_message: $("#f-card").value || null,
    sympathy_acknowledgment: $("#f-ack").value || null,
    designer_id: Number($("#intake-designer").value) || null,
    occasion: $("#f-occasion").value || null,
    ...(wireDraft ? {wire_out: wireDraft} : {
      fsn_number: mode === "Wire Out" || $("#f-suffix").value.startsWith("FSN-") ? $("#f-fsn").value.trim() || null : null,
    }),
    print_receipt: printReceipt,
  };
  if(wireDraft && body.charge_to_house_account) {
    const confirmation=confirmHouseWireSend(body.customer_update?.fields?.name || cust?.name || sender.name,Math.round(orderQuote.grand_total*100));
    if(!confirmation)return;
    body.wire_house_confirmation=confirmation;
  }
  const offlineCard = body.payment?.method === "credit_card" && !orderCardMode(picker);
  const draft=activeIntakeDraft;
  if(draft) {
    savingOrder=true;setOrderSaveDisabled(true);
    try {
      const before=JSON.stringify(intakeDraftSnapshot());
      if(!await draft.flush(true))throw new Error("Save the draft before completing checkout.");
      if(JSON.stringify(intakeDraftSnapshot())!==before || orderQuote!==quoteSnapshot)
        throw new Error("The order changed while saving the draft. Review it and try again.");
      if(!sandbox)body.order_draft_revision=draft.revision;
    }catch(error){status.textContent=error.message;savingOrder=false;taxPreview();return;}
    savingOrder=false;
  }
  const confirmedFingerprint=JSON.stringify({...body, offlineCard});
  if (pendingCheckout?.fingerprint !== confirmedFingerprint || (!sandbox && draft?.key && draft.key !== pendingCheckout?.key))
    pendingCheckout = {fingerprint:confirmedFingerprint, key: (!sandbox && draft?.key) || uniquePaymentKey()};
  body.request_key = pendingCheckout.key;
  savingOrder = true;
  status.textContent = "Saving order…";
  status.classList.remove("err");
  setOrderSaveDisabled(true);
  $("#use-full-balance").disabled = true;
  try {
    const expectedMode = $("#p-method").dataset.cardMode;
    if (offlineCard && !sandbox) {
      if (!pendingCheckout.externalConfirmed && !confirm(
          `Confirm that ${money(body.expected_payment_total)} was approved on your external terminal. This records the payment without charging the card.`)) {
        status.textContent = "Offline credit recording cancelled.";
        return;
      }
      pendingCheckout.externalConfirmed = true;
    }
    if (!sandbox && !pendingCheckout.externalConfirmed && body.payment?.method === "credit_card") {
      const config = window.POSCardPointeSandbox
        ? await jget("/api/settings/cardpointe/sandbox?scope=order").catch(() => null) : null;
      if (expectedMode === "sandbox" && !config?.ledger_enabled)
        throw new Error("Sandbox checkout unavailable. Reload before paying.");
      if (config?.ledger_enabled) sandbox = true;
      if (expectedMode === "production" && (sandbox || !window.POSCardPointeProduction))
        throw new Error("Card processing changed. Reload before paying.");
    }
    if (sandbox === 'stripe-hosted') {
      const tab=window.open('about:blank','_blank');
      if(!tab)throw new Error('Allow a new tab for Stripe Checkout.');
      tab.opener=null;
      try{
        const result=await jpost('/api/settings/stripe/qualification',{channel:'pos',source:body});
        tab.location.replace(result.url);
        status.textContent='Sandbox checkout opened. Verify in Stripe settings. No order saved.';
      }catch(err){tab.close();throw err;}
      return;
    }
    if (sandbox === 'stripe') {
      await POSStripeSandbox.checkout(body);
      status.textContent = 'Stripe test opened. No order saved.';
      return;
    }
    let externalSandboxPayment = false;
    if (sandbox) {
      const result = await POSCardPointeSandbox.checkout(body, {get:jget,post:jpost}, {processorOnly:true});
      if (result?.external) externalSandboxPayment = true;
      else if (result?.order_saved && result.order?.ok) {
        toast(`Sandbox test order ${result.order.increment_id} saved`);
        stopIntakeDraft();
        formItems.length = 0; cust = null; pendingCheckout = null;
        await show("orders");
        if (state.tab === "orders") await openOrder(result.order.entity_id);
      } else status.textContent = "Sandbox session closed. No order saved.";
      if (!externalSandboxPayment) return;
    }
    let r;
    if (externalSandboxPayment || pendingCheckout.externalConfirmed) {
      pendingCheckout.externalConfirmed = true;
      r = await jpost('/api/orders', {...body,external_card_confirmed:true});
    }
    else if(body.payment?.method==="credit_card" && window.POSCardPointeProduction){
      const payment=await POSCardPointeProduction.checkout(body,{get:jget,post:jpost},{
        preflight:"/api/orders/cardpointe/production/preflight",submit:"/api/orders/cardpointe/production/submit",processorOnly:Boolean(expectedMode)});
      if(payment.cancelled){status.textContent="Card payment cancelled. No charge submitted.";return;}
      if (expectedMode === "production" && payment.offline) throw new Error("Card processing changed. Reload before paying.");
      if (payment.offline || payment.external) {
        pendingCheckout.externalConfirmed = true;
        r = await jpost('/api/orders', {...body,external_card_confirmed:true});
      } else r = payment.result;
    }else r=await jpost("/api/orders",body);
    if (!r.ok) throw new Error("Sign in again to save orders.");
    if (typeof retailWireOutSaved === "function") retailWireOutSaved(r);
    toast(r.wire_out_queued ? `${body.charge_to_house_account ? 'Charged to House Account' : 'Paid'} · Order ${r.increment_id} queued to send through FSN`
      : body.charge_to_house_account ? `Charged to House Account · Order ${r.increment_id}` : `Saved as ${r.increment_id}${cashChangeText(r)}`);
    stopIntakeDraft();
    formItems.length = 0; cust = null; pendingCheckout = null;
    let receiptFeedback = null;
    if (body.payment_method === "split") {
      try { await SplitPayments.order(r.entity_id,{get:jget,post:jpost}); }
      catch (error) { toast("Order saved. Open Split Payment on the ticket. "+error.message,false); }
    }
    if (printReceipt) {
      status.textContent = "Order saved. Sending receipt…";
      try {
        receiptFeedback = {text: await sendReceipt(`/api/order/${r.entity_id}/receipt`, "checkout"), ok: true};
      } catch (err) {
        receiptFeedback = {text: `Order saved. ${err.message}`, ok: false};
      }
    }
    if (status.isConnected) {
      state.page = 1;
      await show("orders");
      if (state.tab === "orders") await openOrder(r.entity_id, undefined, receiptFeedback, {emailReceipt});
    }
  } catch (err) {
    if(err.declined || err.notSent)pendingCheckout=null;
    if (status.isConnected) {
      if (!showWireAddressError(err, status)) status.textContent = err.message;
      status.classList.add("err");
      if (err.message.includes("Possible customer matches found")) senderMatchController()?.refresh();
      if (err.message === "Calculate the delivery route again before saving this order.") refreshDeliveryRoute();
      taxPreview();
    } else {
      toast(err.message, false);
    }
  } finally {
    savingOrder = false;
    if (status.isConnected) taxPreview();
  }
}
let cust = null;

/* ---------- customer accounts ---------- */
let custPage = 1;
let custQuery = "";

function storeCreditConfirmation(cents, customer = "this customer") {
  if (!cents) return {};
  if (!confirm(`This payment exceeds the amount due by ${money(cents / 100)}. Keep ${money(cents / 100)} as store credit for ${customer}? Cancel to correct the payment amount.`)) return null;
  return {allow_store_credit:true, store_credit_cents:cents};
}

function checkNumberField(id) {
  return `<label hidden>Check # (optional)<input id="${id}" name="check_number" type="text" maxlength="40" autocomplete="off" disabled></label>`;
}

function bindCheckNumber(method, input) {
  const update = () => {
    const enabled = method.value === "check";
    input.closest("label").hidden = !enabled;
    input.disabled = !enabled;
  };
  method.addEventListener("change", update);
  update();
}

function financeMoney(value, currency = "USD") {
  const amount = moneyAmount(value);
  if (amount === null) return "—";
  if (!/^[A-Z]{3}$/.test(currency)) return String(amount);
  return new Intl.NumberFormat("en-US", {style: "currency", currency}).format(amount);
}

const integerFormat = new Intl.NumberFormat("en-US");
const formatCount = value => integerFormat.format(value);
const mileageFormat = new Intl.NumberFormat("en-US", {maximumFractionDigits: 2});

function financeTable(rows, columns, label) {
  if (!rows.length) return '<p class="sub finance-empty">No matching records.</p>';
  const heading = columns.map(([, label]) => `<th scope="col">${esc(label)}</th>`).join("");
  const body = rows.map(row => `<tr>${columns.map(([key, , kind]) => {
    const value = key === "kind" ? row.record_type || row.kind : row[key];
    let content = esc(value === "" || value == null ? "—" : value);
    if (kind === "num" && typeof value === "number") content = esc(formatCount(value));
    if (kind === "miles" && typeof value === "number") content = esc(mileageFormat.format(value));
    if (kind === "date" || kind === "invoice-date") content = esc(dateLabel(value, "short"));
    if (kind === "timestamp") content = esc(dateTimeLabel(value, true, row.location_id ?? row.selling_location_id));
    if (kind === "money") content = esc(financeMoney(value, row.currency || "USD"));
    if (kind === "house-due") content = value === null ? '<span class="pill" data-tone="alert">Unverified</span>' : esc(financeMoney(value));
    if (kind === "customer-balance") {
      content = `<strong>${esc(financeMoney(value))}</strong>${row.unverified_house_invoices
        ? `<div class="sub">${formatCount(row.unverified_house_invoices)} unverified</div>` : ""}`;
    }
    if (kind === "customer-contact") {
      content = [row.phone, row.email].filter(Boolean).map(text => `<div>${esc(text)}</div>`).join("") || "—";
    }
    if ((kind === "order" || (kind === "customer-order" && canOpenHistoryInvoice(row))) && row.entity_id != null) {
      content = `<button class="mini" data-finance-order="${esc(row.entity_id)}">${esc(value || row.entity_id)}</button>`;
    }
    if (kind === "account" && row.account_key) {
      content = `<button class="mini" data-finance-account="${esc(row.account_key)}">${esc(value || "Open account")}</button>`;
    }
    if (kind === "payment-review-selection") {
      content = `<input type="checkbox" data-payment-review-key="${esc(value)}"
        aria-label="Select review flag for ${esc(row.source_reference || row.kind)}">`;
    }
    if (kind === "paid-invoice-email") {
      content = value ? `<button type="button" class="secondary" data-email-paid-invoice="${esc(row.entity_id)}"
        aria-label="Email paid invoice ${esc(value.invoice_reference)}">Email paid invoice</button>
        <a class="btn secondary" target="_blank" rel="noopener" data-paid-invoice-pdf="${esc(row.entity_id)}">Save PDF</a>
        <div class="sub">${value.paid_on ? "Paid on " + esc(dateLabel(value.paid_on, "short")) : "Paid · date unavailable"}</div>` : "—";
    }
    if (kind === "statement-selection") {
      content = row.statement_email_issue ? '<span aria-hidden="true">—</span>' :
        `<input type="checkbox" data-email-select="${esc(row.account_key)}"
        aria-label="Select ${esc(row.name)} for statement email">`;
    }
    if (kind === "receivable-payment" && row.account_key) {
      content = row.open_invoices > 0
        ? `<button type="button" class="secondary" data-pay-account="${esc(row.account_key)}">Apply payment</button>`
        : '<span class="sub">No payable invoices</span>';
    }
    if (kind === "receivable-statement") {
      content = `<div class="statement-row-actions">
        <a class="btn secondary" href="/print/accounts/${encodeURIComponent(row.account_key)}/receivables" target="_blank"
          rel="noopener" aria-label="Print statement for ${esc(row.name)}">Print</a>
        ${row.statement_email_available
          ? `<button type="button" class="secondary" data-email-account="${esc(row.account_key)}"
            aria-label="Email statement for ${esc(row.name)}">Email</button>` : ""}
        </div>${row.statement_email_issue ? `<span class="sub">${esc(row.statement_email_issue)}</span>` : ""}`;
    }
    if (kind === "invoice-date" && /^\d{4}-\d{2}-\d{2}$/.test(value || "")) {
      content = `<button class="mini" data-invoice-date="${esc(value)}">${content}</button>`;
    }
    if (kind === "flags") content = esc((value || []).join(" · ") || "—");
    if (kind === "review-issue") content = `<button type="button" class="mini" data-review-issue="${esc(value)}">Review issue</button>`;
    if (kind === "payment-record" && value) {
      content = `<a href="${esc(value)}" target="_blank" rel="noopener">Print payment record</a>`;
    }
    return `<td class="${["money", "num", "house-due", "customer-balance", "miles"].includes(kind) ? "num" : ""}">${content}</td>`;
  }).join("")}</tr>`).join("");
  return `<div class="finance-table"${label ? ` tabindex="0" role="region" aria-label="${esc(label)}"` : ""}>
    <table class="grid"><thead><tr>${heading}</tr></thead><tbody>${body}</tbody></table></div>`;
}

function financePager(result) {
  const pages = Math.max(1, Math.ceil(result.total / result.pageSize));
  if (pages === 1) return `<p class="sub">${formatCount(result.total)} ${result.total === 1 ? "record" : "records"}</p>`;
  return `<div class="pager">
    <button data-finance-page="${result.page - 1}" ${result.page <= 1 ? "disabled" : ""}>Previous</button>
    <span>Page ${result.page} of ${pages} · ${formatCount(result.total)} ${result.total === 1 ? "record" : "records"}</span>
    <button data-finance-page="${result.page + 1}" ${result.page >= pages ? "disabled" : ""}>Next</button>
  </div>`;
}

function canOpenHistoryInvoice(row) {
  return row.entity_id != null && permissions("orders") &&
    (activeStaff.location == null ? activeStaff.admin : activeStaff.location === row.selling_location_id);
}

function bindInvoiceHistoryRows(container, selector = "[data-finance-order]") {
  for (const button of container.querySelectorAll(selector)) {
    const row = button.closest("tr");
    if (!row) continue;
    row.classList.add("invoice-history-row");
    row.onclick = event => {
      if (event.target.closest("button,a,input,select,textarea,summary,label,[role=button]") || document.getSelection?.()?.toString()) return;
      button.click();
    };
  }
}

function bindFinance(container, {goBack, changePage} = {}) {
  container.querySelectorAll("[data-finance-order]").forEach(button => {
    button.onclick = () => openOrder(button.dataset.financeOrder, goBack).catch(error => toast(error.message, false));
  });
  container.querySelectorAll("[data-finance-account]").forEach(button => {
    button.onclick = () => renderCustomerDetail(button.dataset.financeAccount, 1, goBack);
  });
  if (changePage) container.querySelectorAll("[data-finance-page]").forEach(button => {
    button.onclick = () => changePage(Number(button.dataset.financePage));
  });
  bindInvoiceHistoryRows(container);
}

const INVOICE_COLUMNS = [
  ["increment_id", "Order / invoice", "order"], ["business_date", "Order date", "date"],
  ["kind", "Record type"], ["invoice_total", "Invoice amount", "money"], ["paid", "Recorded paid", "money"],
  ["refund", "Recorded refund", "money"], ["due", "Known due", "money"], ["payment_source", "Payment source"],
];

function financeSummary(totals, dueLabel = "Known invoice balances") {
  const cards = [
    ["billed", "Invoiced"], ["credits", "Credit invoices"], ["payments", "Recorded payments"],
    ["refunds", "Recorded refunds"], ["known_due", dueLabel],
  ];
  return `<div class="finance-summary">${cards.map(([key, label]) => `<div class="finance-stat">
    <span>${label}</span><strong>${financeMoney(totals[key])}</strong></div>`).join("")}</div>
    <p class="sub">${totals.invoices} invoices · ${totals.missing_payment} with payments to verify</p>`;
}

let customerDetailRequest = 0;

function customerPosition(button, key) {
  return {key, top: window.scrollY, left: button.closest(".finance-table,.table-scroll")?.scrollLeft ?? 0};
}

function restoreCustomerPosition(button, fallback, position) {
  const target = button || fallback;
  target.focus({preventScroll: true});
  if (position) window.scrollTo(0, position.top);
  const rect = target.getBoundingClientRect();
  if (!position || rect.top < 0 || rect.bottom > innerHeight) target.scrollIntoView({block: "nearest"});
  const table = button?.closest(".finance-table,.table-scroll");
  if (table && position) table.scrollLeft = position.left;
}

async function renderCustomers(restore) {
  $("#view").innerHTML = `${pageHeading("Customers")}
    <section class="panel customer-list" aria-labelledby="customer-result-title">
      <form id="customer-search" class="bar customer-search">
        <label for="csearch">Find a customer</label>
        <input id="csearch" type="search" maxlength="200" placeholder="Name, company, phone or email" value="${esc(custQuery)}">
        <button type="submit" class="secondary">Search</button>
        <button type="button" class="text-button" id="customer-clear">Clear search</button>
      </form>
      <div class="panel-heading"><h2 id="customer-result-title" tabindex="-1">Customer accounts</h2>
        <p id="customer-result-count" class="sub" role="status"></p></div>
      <div id="customer-results"></div>
    </section>`;
  const target = $("#customer-results"), count = $("#customer-result-count"), heading = $("#customer-result-title");
  const search = $("#csearch"), clear = $("#customer-clear");
  let revision = 0, timer;
  async function load(position, focusPage = false) {
    const current = ++revision;
    customerDetailRequest++;
    clear.hidden = !search.value;
    target.replaceChildren();
    count.textContent = "Loading accounts…";
    const query = new URLSearchParams({page: custPage, pageSize: 50, q: custQuery});
    try {
      const r = await jget("/api/customers?" + query);
      if (!target.isConnected || current !== revision) return;
      const pages = Math.max(1, Math.ceil(r.total / r.pageSize));
      if (r.page > pages) {
        custPage = pages;
        return load(position, focusPage);
      }
      const from = (r.page - 1) * r.pageSize + 1, to = Math.min(r.total, r.page * r.pageSize);
      const label = r.total === 1 ? "account" : "accounts";
      count.textContent = r.total ? `Showing ${formatCount(from)}–${formatCount(to)} of ${formatCount(r.total)} ${label}` : "0 accounts";
      target.innerHTML = r.rows.length ? financeTable(r.rows, [
        ["name", "Account", "account"], ["contact", "Contact", "customer-contact"], ["city", "City"],
        ["last_order_at", "Last order", "date"], ["order_count", "Invoices", "num"], ["known_due", "Known house due", "customer-balance"],
      ], "Customer accounts table") + financePager(r) : '<p class="empty-state">No customer accounts match this search.</p>';

      const buttons = [...target.querySelectorAll("[data-finance-account]")];
      const savedQuery = custQuery, savedPage = r.page;
      for (const button of buttons) button.onclick = () => {
        const position = customerPosition(button, button.dataset.financeAccount);
        return renderCustomerDetail(position.key, 1, () => {
          custQuery = savedQuery;
          custPage = savedPage;
          setWorkspace("customers");
          return renderCustomers(position);
        });
      };
      for (const button of target.querySelectorAll("[data-finance-page]")) button.onclick = () => {
        custPage = Number(button.dataset.financePage);
        load(null, true);
      };
      if (position) restoreCustomerPosition(buttons.find(b => b.dataset.financeAccount === position.key), heading, position);
      else if (focusPage) restoreCustomerPosition(buttons[0], heading);
    } catch (error) {
      if (!target.isConnected || current !== revision) return;
      count.textContent = "Accounts could not load.";
      target.innerHTML = `<p class="err">${esc(error.message)}</p><button type="button" class="secondary">Retry</button>`;
      target.querySelector("button").onclick = () => load(position, focusPage);
    }
  }

  function searchAccounts(debounceMs = 0) {
    clearTimeout(timer);
    custQuery = search.value.trim();
    custPage = 1;
    if (!debounceMs) return load();
    ++revision;
    customerDetailRequest++;
    clear.hidden = !search.value;
    target.replaceChildren();
    count.textContent = "Loading accounts…";
    timer = setTimeout(() => { if (target.isConnected) load(); }, debounceMs);
  }

  $("#customer-search").onsubmit = event => { event.preventDefault(); searchAccounts(); };
  search.oninput = () => searchAccounts(150);
  clear.onclick = () => { search.value = ""; search.focus(); searchAccounts(); };
  await load(restore);
}

async function renderCustomerDetail(id, page = 1, goBack = () => show("customers"), restoreHistory = null) {
  const key = String(id).includes(":") ? String(id) : "customer:" + id;
  const view = $("#view"), previousView = view.firstElementChild, tab = state.tab;
  const request = ++customerDetailRequest;
  const current = () => request === customerDetailRequest && state.tab === tab && view.firstElementChild === previousView;
  let c;
  try {
    c = await jget("/api/customer-account?" + new URLSearchParams({key, page, pageSize: 100}));
  } catch (error) {
    if (current()) toast(error.message, false);
    return;
  }
  if (!current()) return;
  const pages = Math.max(1, Math.ceil(c.history.total / c.history.pageSize));
  if (page > pages) return renderCustomerDetail(c.account_key, pages, goBack, restoreHistory);
  const name = c.name || "Customer account";
  const billing = c.history.rows.map(row => ({...row,
    record_type: (row.record_type || row.kind) + (row.included ? "" : " · Review")}));
  const creditHistory = c.store_credit_history || [];
  const sellingByOrder = new Map(billing.map(row => [row.entity_id, row.selling_location_id]));
  const house = c.house_account;
  const columns = INVOICE_COLUMNS.map(column => {
    if (column[0] === "due") return ["due", "Order ledger due", "money"];
    if (column[0] === "increment_id") return ["increment_id", "Order / invoice", "customer-order"];
    return column;
  });
  if (billing.some(row => "house_account_due" in row)) columns.push(["house_account_due", "House account due", "house-due"]);
  if (billing.some(row => row.house_account_due_date)) columns.push(["house_account_due_date", "House account due date", "date"]);
  const address = c.mailing_address || [c.street, [[c.city, c.state].filter(Boolean).join(", "), c.zip].filter(Boolean).join(" ")]
    .filter(Boolean).join("\n") || c.billing_raw || "Address unavailable";
  const canEditProfile = c.customer_id != null && (permissions("sell") || activeStaff.company_reports);
  const canPay = house?.open_invoices > 0 && permissions("collect") && mayOpen("collections");
  const canEmail = c.statement_email_available && !c.ambiguous_email;
  const canEmailLedger = c.account_email_available && !c.ambiguous_email;
  if (canEmailLedger && billing.some(row => row.paid_invoice)) {
    columns.push(["paid_invoice", "Paid invoice copy", "paid-invoice-email"]);
  }

  setWorkspace(tab, "customer-detail");
  $("#page-name").textContent = name;
  view.innerHTML = `
    ${pageHeading(esc(name), c.company && c.company !== c.name ? esc(c.company) : "",
      actionButton("‹ Back", 'id="back"', "text-button") +
      (canEditProfile ? actionButton("Edit profile", 'id="customer-edit-profile"', "primary") : ""))}
    <div class="customer-overview">
      <section class="panel" aria-labelledby="customer-contact-title"><h2 id="customer-contact-title">Contact details</h2>
        <dl class="account-contact">
          <div><dt>Primary phone</dt><dd>${esc(c.phone || "—")}</dd></div>
          ${c.phone_home ? `<div><dt>Home phone</dt><dd>${esc(c.phone_home)}</dd></div>` : ""}
          ${c.phone_cell ? `<div><dt>Cell phone</dt><dd>${esc(c.phone_cell)}</dd></div>` : ""}
          <div><dt>Email</dt><dd>${esc(c.email || "—")}</dd></div>
          ${c.fax ? `<div><dt>Fax</dt><dd>${esc(c.fax)}</dd></div>` : ""}
          ${c.shipping_raw ? `<div><dt>Saved delivery address</dt><dd class="contact-lines">${esc(c.shipping_raw)}</dd></div>` : ""}
          <div><dt>Mailing address</dt><dd class="contact-lines">${esc(address)}</dd></div>
        </dl>
        ${c.ambiguous_email ? '<p class="finance-note">This email belongs to multiple profiles. Review the buyer before linking the records.</p>' : ""}
        ${c.linked_profiles > 1 ? `<p class="sub">${formatCount(c.linked_profiles)} linked profiles</p>
          <details><summary>Retained contact profiles</summary>${(c.members || []).map(member => `<div class="panel"><strong>${esc(member.name)} (#${member.customer_id})</strong><p class="contact-lines">${esc([member.email, member.phone, member.phone_home && 'Home: '+member.phone_home, member.phone_cell && 'Cell: '+member.phone_cell, member.company, member.street, member.city, member.state, member.zip, member.billing_raw, member.shipping_raw].filter(Boolean).join('\n'))}</p></div>`).join('')}</details>` : ""}
        ${c.customer_id != null && activeStaff.admin ? `<details><summary>Review a duplicate profile</summary>
          <div class="bar"><label for="duplicate-search">Find the other customer profile</label>
            <input id="duplicate-search" type="search"></div><div id="duplicate-results"></div>
        </details>` : ""}
      </section>
      ${creditHistory.length ? `<section class="panel"><h2>Store credit history</h2>${financeTable(creditHistory,
        [["posted_at","Recorded at","timestamp"],["reference","Reference"],["method","Payment type"],["check_number","Check #"],["amount","Credit change","money"]], "Store credit history")}</section>` : ""}
      ${house ? `<section class="panel customer-balance-panel" aria-labelledby="customer-balance-title">
        <h2 id="customer-balance-title">Known house-account balance</h2>
        <p class="customer-balance-value">${financeMoney(house.open_balance)}</p>
        ${c.store_credit_balance ? `<p><strong>Store credit available ${financeMoney(c.store_credit_balance)}</strong></p><p class="sub">Choose Apply payment to apply credit to house-account invoices.</p>` : ""}
        <p class="sub">${formatCount(house.open_invoices)} open ${house.open_invoices === 1 ? "invoice" : "invoices"}
          ${house.late_fees ? ` · Includes ${financeMoney(house.late_fees)} in late fees` : ""}</p>
        ${house.current_review_count || house.archive_review_count ? `<div class="finance-note">
          ${house.current_review_count ? `<p>${formatCount(house.current_review_count)} current billing ${house.current_review_count === 1 ? "exception needs" : "exceptions need"} review.</p>` : ""}
          ${house.archive_review_count ? `<p>${formatCount(house.archive_review_count)} archived ${house.archive_review_count === 1 ? "invoice needs" : "invoices need"} balance verification.</p>` : ""}
        </div>` : ""}
        ${house.open_balance > 0 || canEmailLedger || c.account_key ? `<div class="heading-actions">
          ${mayOpen("late-fees") ? '<button type="button" id="customer-late-fees" class="secondary">Manage late fees</button>' : ''}
          ${canPay ? actionButton("Apply payment", 'id="customer-apply-payment"', "primary") : ""}
          <details class="account-document-menu"><summary>Statements, invoices &amp; ledger</summary><div class="bar">
          ${house.open_balance !== 0 ? `<a class="btn secondary" target="_blank" rel="noopener"
            href="/print/accounts/${encodeURIComponent(c.account_key)}/receivables">Print statement</a>
            <a class="btn secondary" href="/print/accounts/${encodeURIComponent(c.account_key)}/receivables?format=pdf">Save statement PDF</a>` : ""}
          ${canEmail ? actionButton("Email statement", 'id="customer-email-statement"') : ""}
          ${c.account_key ? `<a class="btn secondary" target="_blank" rel="noopener" href="/print/accounts/${encodeURIComponent(c.account_key)}/document?kind=ledger">Print ledger</a>
            <a class="btn secondary" href="/print/accounts/${encodeURIComponent(c.account_key)}/document?kind=ledger&format=pdf">Save ledger PDF</a>` : ""}
          ${canEmailLedger ? actionButton("Email account ledger", 'id="customer-email-ledger"') : ""}
          </div></details>
        </div>` : ""}
        ${c.statement_email_issue ? `<p class="sub">${esc(c.statement_email_issue)}</p>` : ""}
      </section>` : ""}
    </div>
    <section class="panel customer-history" aria-labelledby="customer-history-title"><h2 id="customer-history-title" tabindex="-1">Order history</h2>
      ${financeTable(billing, columns, "Customer order history")}${financePager(c.history)}
      <details><summary>Billing totals</summary>${financeSummary(c, "Order ledger due")}</details>
    </section>
    ${c.collections?.rows.length ? `<section class="panel customer-history"><h2>House-account collections</h2>
      ${financeTable(c.collections.rows.map(row => ({...row, branch: activeStaff.locations.find(loc => loc.id === row.location_id)?.name || row.location_id})),
        [["collected_at", "Recorded at", "timestamp"], ["increment_id", "Invoice", "customer-order"], ["branch", "Collecting location"],
         ["method", "Method"], ["check_number", "Check #"], ["paid", "Amount", "money"]], "House-account collections")}</section>` : ""}
    ${c.imported_activity?.length ? `<section class="panel customer-history"><h2>Imported payment activity</h2>
      ${financeTable(c.imported_activity.map(row => ({...row, selling_location_id: sellingByOrder.get(row.entity_id)})),
        [["business_date", "Posted date", "date"], ["kind", "Activity"], ["increment_id", "Invoice", "customer-order"],
         ["method", "Method"], ["check_number", "Check #"], ["amount", "Amount", "money"], ["review", "Review"],
         ["payment_record_url", "Print", "payment-record"]], "Imported payment activity")}</section>` : ""}
    ${canEmail || canEmailLedger ? statementReviewDialog() : ""}`;
  $("#back").onclick = goBack;
  if (canEditProfile) $("#customer-edit-profile").onclick = event => openCustomerProfileEditor(c.customer_id, async () => {
    await renderCustomerDetail(c.account_key, page, goBack);
    $("#customer-edit-profile")?.focus();
  }, event.currentTarget);
  const title = view.querySelector("h1"), historyTitle = $("#customer-history-title");
  title.tabIndex = -1;
  if ($("#customer-late-fees")) $("#customer-late-fees").onclick = () => {lateFeeAccountFilter = c.account_key; void show("late-fees");};
  if (canPay) $("#customer-apply-payment").onclick = () => openAccountCollection(c.account_key, async () => {
    state.tab = tab;
    await renderCustomerDetail(c.account_key, page, goBack);
    $("#customer-apply-payment")?.focus();
  }, "Back to customer account");
  if (canEmail || canEmailLedger) {
    const review = bindStatementReview($("#statement-email-dialog"));
    if (canEmail) $("#customer-email-statement").onclick = () => review("Statement for " + name, {account_keys: [c.account_key]});
    if (canEmailLedger) {
      $("#customer-email-ledger").onclick = () => review("Account ledger for " + name,
        {document: "ledger", account_key: c.account_key});
      for (const link of view.querySelectorAll("[data-paid-invoice-pdf]")) {
        link.href = `/print/accounts/${encodeURIComponent(c.account_key)}/document?kind=paid_invoice&invoice_id=${link.dataset.paidInvoicePdf}&format=pdf`;
      }
      for (const button of view.querySelectorAll("[data-email-paid-invoice]")) {
        const invoice_id = Number(button.dataset.emailPaidInvoice);
        const invoice = billing.find(row => row.entity_id === invoice_id).paid_invoice;
        button.onclick = () => review("Paid invoice #" + invoice.invoice_reference,
          {document: "paid_invoice", account_key: c.account_key, invoice_id});
      }
    }
  }
  const orderButtons = [...view.querySelectorAll("[data-finance-order]")];
  for (const button of orderButtons) button.onclick = () => {
    const position = customerPosition(button, button.dataset.financeOrder);
    openOrder(position.key, () => renderCustomerDetail(c.account_key, page, goBack, position)).catch(error => toast(error.message, false));
  };
  bindInvoiceHistoryRows(view);
  for (const button of view.querySelectorAll("[data-finance-page]")) button.onclick = () => {
    renderCustomerDetail(c.account_key, Number(button.dataset.financePage), goBack, true);
  };
  if (restoreHistory === true) restoreCustomerPosition(null, historyTitle);
  else if (restoreHistory) restoreCustomerPosition(orderButtons.find(b => b.dataset.financeOrder === restoreHistory.key), historyTitle, restoreHistory);
  else title.focus();
  if (c.customer_id != null && activeStaff.admin) bindDuplicateProfiles(c, goBack);
}

const CUSTOMER_PROFILE_FIELDS = [
  ["name", "Customer name", "text"], ["company", "Company", "text"],
  ["attention", "Attn (person or department)", "text"], ["email", "Email", "email"],
  ["phone", "Primary phone", "tel"], ["phone_home", "Home phone", "tel"], ["phone_cell", "Cell phone", "tel"],
  ["fax", "Fax", "tel"], ["street", "Street / mailing address", "textarea"], ["city", "City", "text"], ["state", "State / province", "text"],
  ["zip", "ZIP / postal code", "text"], ["country", "Country", "text"],
  ["billing_raw", "Saved billing address", "textarea"],
  ["shipping_raw", "Other saved delivery address", "textarea"],
  ["grp", "Customer group", "text"],
  ["since", "Customer since", "text"], ["dob", "Date of birth", "text"],
  ["gender", "Gender", "text"], ["vat", "VAT / tax ID", "text"],
  ["confirmed", "Imported confirmation status", "text"], ["account_lock", "Imported account lock status", "text"],
];

function customerProfileEditorMarkup(profile) {
  const field = ([key, label, type]) => {
    const attrs = `name="${key}" maxlength="${type === "textarea" ? (key === "street" ? 2000 : 4000) : 254}"${key === "name" ? " required" : ""}`;
    const help = key === "billing_raw" ? `<small>${profile.billing_custom ? "Custom billing address in use. " : ""}Edit this block to override the street and city on billing documents. Clear it to use the address fields. Enter Attn separately above.</small>` : "";
    return `<label${type === "textarea" ? ' class="profile-wide"' : ""}>${label}${type === "textarea"
      ? `<textarea ${attrs} rows="3">${esc(profile[key] || "")}</textarea>`
      : `<input ${attrs} type="${type}" value="${esc(profile[key] || "")}">`}${help}</label>`;
  };
  const extra = CUSTOMER_PROFILE_FIELDS.findIndex(([key]) => key === "grp");
  return `<form><h2 id="customer-profile-editor-title">Edit customer profile</h2>
    <p>Changes apply to future orders and account documents. Existing tickets keep their original details.</p>
    <div class="customer-profile-fields">${CUSTOMER_PROFILE_FIELDS.slice(0, extra).map(field).join("")}</div>
    <fieldset><legend>Tax exemption</legend>
      <label><input type="checkbox" name="tax_exempt" ${profile.tax_exempt ? "checked" : ""}> Tax Exempt Status</label>
      <label>Tax Exempt ID <input type="text" name="tax_exempt_id" maxlength="254" value="${esc(profile.tax_exempt_id || "")}" ${profile.tax_exempt ? "required" : "disabled"}></label>
      <small>Applies to future orders placed for this customer account.</small>
    </fieldset>
    <details><summary>Additional customer information</summary>
      <p class="sub">Imported confirmation and lock values are for reference and do not control POS access.</p>
      <div class="customer-profile-fields">${CUSTOMER_PROFILE_FIELDS.slice(extra).map(field).join("")}</div>
    </details>
    <p class="err" role="alert" data-profile-error></p>
    <div class="bar"><button type="submit" class="primary">Save profile</button><button type="button" data-profile-cancel>Cancel</button></div>
  </form>`;
}

async function openCustomerProfileEditor(id, onSaved, opener) {
  let profile;
  if (opener) opener.disabled = true;
  try {
    profile = await jget(`/api/customer/${encodeURIComponent(id)}/profile`);
  } catch (error) {
    toast(error.message, false); return;
  } finally {
    if (opener) opener.disabled = false;
  }
  if (opener && !opener.isConnected) return;
  const dialog = document.createElement("dialog");
  dialog.className = "customer-update-dialog customer-profile-editor";
  dialog.setAttribute("aria-labelledby", "customer-profile-editor-title");
  dialog.innerHTML = customerProfileEditorMarkup(profile);
  document.body.append(dialog);
  const form = dialog.querySelector("form"), error = dialog.querySelector("[data-profile-error]");
  const taxToggle = form.elements.tax_exempt, exemptionId = form.elements.tax_exempt_id;
  if (taxToggle && exemptionId) {
    const updateTax = () => {
      exemptionId.required = taxToggle.checked;
      exemptionId.disabled = !taxToggle.checked;
    };
    taxToggle.onchange = updateTax;
    updateTax();
  }
  let saving = false;
  const close = () => {dialog.close();dialog.remove();opener?.focus();};
  dialog.addEventListener("cancel", event => {event.preventDefault();if (!saving) close();});
  dialog.querySelector("[data-profile-cancel]").onclick = () => {if (!saving) close();};
  form.onsubmit = async event => {
    event.preventDefault();
    if (saving || !form.reportValidity()) return;
    const fields = Object.fromEntries(CUSTOMER_PROFILE_FIELDS.map(([key]) => [key, form.elements[key].value.trim()])
      .filter(([key, value]) => value !== (profile[key] || "")));
    if (taxToggle && exemptionId) {
      const enabled = taxToggle.checked, id = enabled ? exemptionId.value.trim() : "";
      if (enabled && !id) {error.textContent = "Tax Exempt ID is required.";exemptionId.focus();return;}
      if (enabled !== Boolean(profile.tax_exempt)) fields.tax_exempt = enabled;
      if (id !== (profile.tax_exempt_id || "")) fields.tax_exempt_id = id;
    }
    if (!Object.keys(fields).length) {close();return;}
    saving = true;error.textContent = "";
    const controls = [...form.querySelectorAll("input,textarea,button")];
    controls.forEach(control => control.disabled = true);
    let saved;
    try {
      saved = await jpost(`/api/customer/${profile.customer_id}/profile`, {expected_revision:profile.record_revision, fields});
    } catch (failure) {
      error.textContent = failure.message;
    } finally {
      saving = false;
      controls.forEach(control => control.disabled = false);
      if (exemptionId && taxToggle) exemptionId.disabled = !taxToggle.checked;
    }
    if (saved) {
      close();toast("Customer profile saved");
      try {await onSaved?.(saved);} catch (failure) {toast("Profile saved. " + failure.message, false);}
    }
  };
  dialog.showModal();
  form.elements.name.focus();
}

function bindDuplicateProfiles(account, goBack) {
  bindAccountLookup($("#duplicate-search"), $("#duplicate-results"), async profile => {
    await show('customer-duplicates');
    if (state.tab === 'customer-duplicates') await openCustomerMerge(account.customer_id, profile.customer_id);
  }, account.customer_id);
}

function bindAccountLookup(search, results, select, excludeId = null, clearOnSelect = false,
                           lookup = (q, signal) => jget("/api/customers/search?" + new URLSearchParams({q}), signal)) {
  let pending, revision = 0;
  const refresh = debounce(async (current, q) => {
    if (!results.isConnected || current !== revision || q.length < 2) return;
    pending = new AbortController();
    const candidates = await lookup(q, pending.signal).catch(() => null);
    if (!results.isConnected || current !== revision || q !== search.value.trim()) return;
    results.replaceChildren();
    if (!Array.isArray(candidates)) { results.textContent = "Customer search is unavailable. Try again."; return; }
    for (const profile of candidates.filter(profile => profile.customer_id !== excludeId)) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = [profile.name, profile.company, profile.email, profile.phone, "#" + profile.customer_id]
        .filter(Boolean).join(" · ");
      button.onclick = () => {
        if (clearOnSelect) { search.value = ""; results.replaceChildren(); }
        select(profile);
      };
      results.append(button);
    }
    if (!results.childElementCount) results.textContent = "No matching customer profiles.";
  }, 150);
  search.oninput = () => {
    pending?.abort();
    results.replaceChildren();
    refresh(++revision, search.value.trim());
  };
}

/* ---------- vendor billing ---------- */
async function renderBilling() {
  return renderVendorBilling();
}

/* ---------- catalog ---------- */
async function renderCatalog() {
  const canManage = activeStaff.admin;
  $("#view").innerHTML = `${pageHeading("Catalog", "", canManage ? actionButton("Add product", 'id="cat-add"', "primary") : "")}
    <section class="panel catalog-workspace" aria-labelledby="catalog-results-title">
      <form class="bar catalog-search" id="catalog-search">
        <label for="cat-bucket">Products</label><select id="cat-bucket"><option value="active">Active products</option><option value="disabled">Disabled products</option></select>
        <label for="catsearch">Find a product</label>
        <input id="catsearch" type="search" maxlength="200" placeholder="Name, SKU or category">
        <label for="cat-filter">Category</label>
        <select id="cat-filter"><option value="">All categories</option></select>
        <button type="submit" class="secondary">Search</button>
        <button type="button" id="cat-clear-filters" class="text-button" hidden>Clear filters</button>
      </form>
      <div class="panel-heading"><h2 id="catalog-results-title" tabindex="-1">Products</h2>
        <p id="catalog-result-count" class="sub" role="status"></p></div>
      ${canManage ? `<div class="bar catalog-selection">
        <span id="cat-selection" class="sub" role="status">0 selected</span>
        <button type="button" id="cat-status" class="secondary" disabled>Disable selected</button>
        <button type="button" id="cat-delete" class="secondary" disabled>Review selected for deletion</button>
        <button type="button" id="cat-clear" class="text-button" disabled>Clear selection</button>
      </div>` : ""}
      <div id="cat-body"></div>
    </section>
    <dialog id="cat-photo-view" class="catalog-photo-view" aria-label="Product photo"><button type="button" id="cat-photo-close" class="secondary">Close</button><img alt=""></dialog>
    ${canManage ? `<dialog id="cat-product-details" aria-label="Manage product">
      <div class="bar"><button type="button" id="cat-product-details-close" class="secondary">Close product</button></div>
      <div id="cat-product-details-content"></div>
    </dialog>
    <dialog id="cat-editor" aria-labelledby="cat-editor-title">
      <form id="cat-product-form">
        <h2 id="cat-editor-title"></h2>
        <p id="cat-error" class="err" role="alert"></p>
        <div class="catalog-editor-fields">
          <label>Product name <input name="name" maxlength="240" required autofocus></label>
          <div class="catalog-sku-field">
            <label>SKU <input name="sku" maxlength="120" aria-describedby="cat-sku-status" required></label>
            <button type="button" id="cat-scan-barcode" class="secondary" aria-haspopup="dialog">Scan barcode</button>
            <p id="cat-sku-status" class="sub" role="status"></p>
          </div>
          <label>Category <input name="category" maxlength="120" list="cat-category-list"></label>
          <datalist id="cat-category-list"></datalist>
          <label>Price ($) <input name="price" type="number" min="0" step="0.01" required></label>
          <label>Cost ($) <input name="cost" type="number" min="0" step="0.01"></label>
          <label>Stock status <select name="stock_status"><option value="untracked">Not tracked</option><option value="in-stock">In stock</option><option value="out-of-stock">Out of stock</option></select></label>
          <label>On-hand quantity <input name="stock_quantity" type="number" min="-1" step="1" max="9999999" aria-describedby="stock-count-help"></label><p id="stock-count-help" class="sub">Enter -1 for unlimited stock, or a whole number to track inventory. Leave blank for unlimited. Stock status can still mark an item out of stock.</p>
        </div>
        <div class="bar"><button type="submit" class="primary">Save product</button>
          <button type="button" id="cat-cancel" class="secondary">Cancel</button></div>
      </form></dialog>
      <dialog id="cat-barcode-scanner" aria-labelledby="cat-scan-title" aria-describedby="cat-scan-status">
        <h2 id="cat-scan-title">Scan a barcode</h2>
        <video autoplay muted playsinline hidden aria-hidden="true"></video>
        <p id="cat-scan-status" role="status"></p>
        <button type="button" id="cat-scan-close" class="secondary" autofocus>Cancel</button>
      </dialog>
      <dialog id="cat-delete-review" aria-labelledby="cat-delete-title">
        <h2 id="cat-delete-title" tabindex="-1" autofocus></h2>
        <p id="cat-delete-scope"></p>
        <div id="cat-delete-list"></div>
        <p id="cat-delete-error" class="err" role="alert"></p>
        <div class="bar"><button type="button" id="cat-delete-confirm" class="secondary"></button>
          <button type="button" id="cat-delete-cancel" class="secondary">Cancel</button></div>
      </dialog>` : ""}`;
  const search = $("#catsearch"), filter = $("#cat-filter"), bucket = $("#cat-bucket"), target = $("#cat-body");
  const heading = $("#catalog-results-title"), count = $("#catalog-result-count"), clearFilters = $("#cat-clear-filters");
  const selected = new Map();
  let page = 1, requestId = 0, categoryRevision = 0, searchTimer;
  let rows = null;
  const reloadCategories = async () => {
    const revision = ++categoryRevision;
    const {rows: categories} = await jget("/api/categories");
    if (!filter.isConnected || revision !== categoryRevision) return;
    const current = filter.value;
    const options = categories.map(category => new Option(`${category.category} (${category.products})`, category.category));
    if (current && !categories.some(category => category.category === current)) options.push(new Option(current + " (0)", current));
    filter.replaceChildren(new Option("All categories", ""), ...options);
    filter.value = current;
    if (canManage) $("#cat-category-list").replaceChildren(...categories.filter(category => category.category !== "(none)")
      .map(category => new Option(category.category)));
  };
  const updateSelection = () => {
    if (!canManage || !target.isConnected) return;
    const visible = rows?.filter(product => selected.has(product.id)).length;
    $("#cat-selection").textContent = selected.size
      ? `${formatCount(selected.size)} selected${rows ? ` · ${formatCount(visible)} on this page · ${formatCount(selected.size - visible)} off this page` : ""}`
      : "0 selected";
    $("#cat-delete").disabled = !selected.size || !rows;
    $("#cat-status").disabled = !selected.size || !rows;
    $("#cat-status").textContent = bucket.value === "disabled" ? "Enable selected" : "Disable selected";
    $("#cat-clear").disabled = !selected.size;
    const all = target.querySelector("#cat-page-select");
    if (all) {
      all.checked = visible === rows.length;
      all.indeterminate = visible > 0 && !all.checked;
      target.querySelectorAll("[data-cat-select]").forEach(box => { box.checked = selected.has(Number(box.dataset.catSelect)); });
    }
  };

  function startLoad() {
    target.replaceChildren();
    count.textContent = "Loading products…";
    clearFilters.hidden = !search.value && !filter.value;
    rows = null;
    updateSelection();
  }

  const refresh = async (next = 1, restore = null) => {
    clearTimeout(searchTimer);
    const id = ++requestId;
    startLoad();
    try {
      const result = await jget("/api/catalog?" + new URLSearchParams({q: search.value.trim(), category: filter.value, bucket:bucket.value, page: next}));
      if (id !== requestId || !target.isConnected) return;
      page = result.page;
      rows = result.rows;
      const from = (page - 1) * result.pageSize + 1, to = Math.min(result.total, page * result.pageSize);
      count.textContent = result.total
        ? `Showing ${formatCount(from)}–${formatCount(to)} of ${formatCount(result.total)} ${result.total === 1 ? "product" : "products"}`
        : "0 products";
      target.innerHTML = rows.length ? `<div class="table-scroll catalog-table" tabindex="0" role="region" aria-label="Catalog products">
        <table class="grid"><thead><tr>
        ${canManage ? '<th scope="col"><input type="checkbox" id="cat-page-select" aria-label="Select all products on this page"></th>' : ""}
        <th scope="col">Product</th><th scope="col">SKU</th><th scope="col">Category</th><th scope="col">Price</th><th scope="col">Stock</th>
        ${canManage ? '<th scope="col">Cost</th><th scope="col">Actions</th>' : ""}</tr></thead><tbody>
        ${rows.map(product => {
          const name = esc(product.name || product.sku || "product");
          return `<tr>${canManage ? `<td><input type="checkbox" data-cat-select="${product.id}" aria-label="Select ${name}"></td>` : ""}
            <td>${name}${product.details ? `<div class="sub">${product.details.listed ? "Shown on website" : "Hidden from website"}${product.details.checkout_addon === true ? " · Checkout add-on" : ""}${product.details.sizes?.length ? ` · ${product.details.sizes.length} size options` : ""}${product.details.categories?.length ? ` · ${esc(product.details.categories.join(", "))}` : ""}</div>${canManage && product.details.photo ? `<button type="button" class="catalog-photo-button" data-cat-photo="${encodeURIComponent(product.details.photo)}" aria-label="View photo of ${name}"><img class="catalog-photo-thumb" src="/api/admin/storefront/photos/${encodeURIComponent(product.details.photo)}" alt=""></button>` : ""}${product.details.description ? `<div class="sub">${esc(product.details.description)}</div>` : ""}` : ""}</td><td>${esc(product.sku || "—")}</td><td>${esc(product.category || "—")}</td>
            <td class="num">${money(product.price) || "—"}</td><td>${esc(({"in-stock":"In stock", "out-of-stock":"Out of stock"})[product.stock_status] || "Not tracked")}${product.stock_quantity == null || product.stock_quantity === -1 ? " · Unlimited" : ` · ${esc(product.stock_quantity)} on hand`}</td>
            ${canManage ? `<td class="num">${money(product.cost) || "—"}</td><td><div class="catalog-row-actions">
              <button type="button" class="secondary" data-cat-manage="${product.id}" aria-label="Manage ${name}">Manage</button>
              <button type="button" class="secondary" data-cat-edit="${product.id}" aria-label="Quick edit ${name}">Quick edit</button>
              <button type="button" class="text-button" data-cat-delete="${product.id}" aria-label="Delete ${name}">Delete</button></div></td>` : ""}</tr>`;
        }).join("")}</tbody></table></div>${financePager(result)}` : '<p class="empty-state">No products match these filters.</p>';
      bindFinance(target, {changePage: nextPage => refresh(nextPage, {page: true})});
      for (const button of target.querySelectorAll("[data-cat-photo]")) button.onclick = () => {
        const dialog = $("#cat-photo-view"), image = dialog.querySelector("img");
        image.src = "/api/admin/storefront/photos/" + button.dataset.catPhoto;
        image.alt = button.getAttribute("aria-label").replace(/^View photo of /, "");
        dialog.showModal();
      };
      if (canManage) {
        const byId = new Map(rows.map(product => [product.id, product]));
        const select = (product, checked) => checked ? selected.set(product.id, product) : selected.delete(product.id);
        const all = target.querySelector("#cat-page-select");
        if (all) all.onchange = () => { rows.forEach(product => select(product, all.checked)); updateSelection(); };
        for (const box of target.querySelectorAll("[data-cat-select]")) box.onchange = () => {
          select(byId.get(Number(box.dataset.catSelect)), box.checked);
          updateSelection();
        };
        for (const button of target.querySelectorAll("[data-cat-edit]")) button.onclick = () =>
          edit(byId.get(Number(button.dataset.catEdit)), button);
        for (const button of target.querySelectorAll("[data-cat-manage]")) button.onclick = async () => {
          const product = byId.get(Number(button.dataset.catManage));
          const dialog = $("#cat-product-details"), content = $("#cat-product-details-content");
          let editor = null;
          const close = async () => {
            if (!editor || editor.isBusy()) return;
            if (editor.hasUnsaved() && !confirm("Discard unsaved product details?")) return;
            dialog.close();
            await refreshAfterChange({focus:button});
          };
          dialog.oncancel = event => { event.preventDefault(); close(); };
          $("#cat-product-details-close").onclick = close;
          content.textContent = "Loading product details…";
          dialog.showModal();
          editor = await bindStorefrontSettings(content, product);
        };
        for (const button of target.querySelectorAll("[data-cat-delete]")) button.onclick = () =>
          reviewDelete([byId.get(Number(button.dataset.catDelete))]);
        updateSelection();
      }
      if (restore?.page) (target.querySelector("[data-cat-select]") || heading).focus();
      if (restore?.edited != null) {
        const button = target.querySelector(`[data-cat-edit="${restore.edited}"]`);
        (button || heading).focus({preventScroll: true});
        window.scrollTo(0, restore.top);
        const rect = (button || heading).getBoundingClientRect();
        if (rect.top < 0 || rect.bottom > innerHeight) (button || heading).scrollIntoView({block: "nearest"});
        const table = target.querySelector(".catalog-table");
        if (table && button) table.scrollLeft = restore.left;
      }
      if (restore?.focus) (restore.focus.isConnected && !restore.focus.disabled ? restore.focus : heading).focus();
    } catch (error) {
      if (id !== requestId || !target.isConnected) return;
      count.textContent = "Products could not load.";
      target.innerHTML = `<p class="err">${esc(error.message)}</p><button type="button" class="secondary">Retry</button>`;
      target.querySelector("button").onclick = () => refresh(next, restore);
      updateSelection();
    }
  };
  const refreshAfterChange = async restore => {
    if (!target.isConnected) return;
    const categories = reloadCategories().catch(error => toast(error.message, false));
    await Promise.all([categories, refresh(page, restore)]);
  };
  const reviewDelete = products => {
    if (!rows || !products.length) return;
    const dialog = $("#cat-delete-review"), confirm = $("#cat-delete-confirm"), cancel = $("#cat-delete-cancel");
    const error = $("#cat-delete-error");
    const visibleIds = new Set(rows.map(product => product.id));
    const visible = products.filter(product => visibleIds.has(product.id)).length;
    const label = products.length === 1 ? "product" : "products";
    const amount = formatCount(products.length);
    $("#cat-delete-title").textContent = `Delete ${amount} ${label}?`;
    $("#cat-delete-scope").textContent = `${formatCount(visible)} on this page · ${formatCount(products.length - visible)} off this page`;
    $("#cat-delete-list").innerHTML = financeTable(products, [["name", "Product"], ["sku", "SKU"], ["category", "Category"]], "Products to delete");
    confirm.textContent = `Delete ${amount} ${label}`;
    error.textContent = "";
    cancel.onclick = () => dialog.close();
    dialog.oncancel = event => { if (confirm.disabled) event.preventDefault(); };
    confirm.onclick = async () => {
      if (confirm.disabled) return;
      confirm.disabled = cancel.disabled = true;
      error.textContent = "";
      try {
        const result = await jpost("/api/catalog/delete", {products: products.map(({id, sku, fn_id}) => ({id, sku, fn_id}))});
        if (!result.ok) throw new Error("Sign in again to delete products.");
        if (!dialog.isConnected) return;
        products.forEach(product => selected.delete(product.id));
        dialog.close();
        toast(`${result.deleted} ${result.deleted === 1 ? "product" : "products"} deleted`);
        await refreshAfterChange({focus: heading});
      } catch (failure) {
        if (dialog.isConnected) error.textContent = failure.message;
      } finally { confirm.disabled = cancel.disabled = false; }
    };
    dialog.showModal();
  };
  const edit = (product, button) => {
    const dialog = $("#cat-editor"), form = $("#cat-product-form"), error = $("#cat-error");
    const submit = form.querySelector('[type="submit"]'), cancel = $("#cat-cancel");
    const scanButton = $("#cat-scan-barcode");
    const restore = product ? {edited: product.id, top: window.scrollY, left: button.closest(".table-scroll").scrollLeft} : {focus: button};
    $("#cat-editor-title").textContent = product ? "Edit product" : "Add product";
    error.textContent = "";
    $("#cat-sku-status").textContent = "";
    for (const field of ["name", "sku", "category", "price", "cost", "stock_status", "stock_quantity"]) form.elements.namedItem(field).value = product?.[field] ?? (field === "stock_status" ? "untracked" : field === "stock_quantity" ? "-1" : "");
    dialog.oncancel = event => { if (submit.disabled) event.preventDefault(); };
    form.onsubmit = async event => {
      event.preventDefault();
      if (submit.disabled) return;
      const values = Object.fromEntries(new FormData(form));
      if (product) Object.assign(values, {original_sku: product.sku, original_fn_id: product.fn_id});
      submit.disabled = cancel.disabled = scanButton.disabled = true;
      error.textContent = "";
      try {
        const result = await jpost(product ? `/api/catalog/products/${product.id}` : "/api/catalog", values, product ? "PUT" : "POST");
        if (!result.ok) throw new Error("Sign in again to save the product.");
        if (!dialog.isConnected) return;
        if (product && selected.has(product.id)) selected.set(product.id, {...result.product, id: product.id});
        dialog.close();
        toast(product ? "Product updated" : "Product added");
        await refreshAfterChange(restore);
      } catch (failure) {
        if (dialog.isConnected) error.textContent = failure.message;
      } finally { submit.disabled = cancel.disabled = scanButton.disabled = false; }
    };
    dialog.showModal();
  };
  if (canManage) {
    bindCatalogBarcodeScanner($("#view"), $("#cat-editor"), $("#cat-barcode-scanner"));
    $("#cat-add").onclick = event => edit(null, event.currentTarget);
    $("#cat-cancel").onclick = () => $("#cat-editor").close();
    $("#cat-delete").onclick = () => reviewDelete([...selected.values()]);
    $("#cat-status").onclick = async () => {
      if (!rows || !selected.size) return;
      const disabled = bucket.value !== "disabled", products = [...selected.values()];
      const action = disabled ? "Disable" : "Enable";
      if (!confirm(`${action} ${products.length} selected product(s)?${disabled ? " Disabled products are removed from catalog searches and cannot be ordered on the website." : ""}`)) return;
      const button = $("#cat-status"); button.disabled = true;
      try {
        const result = await jpost("/api/catalog/status", {disabled, products:products.map(({id,sku,fn_id}) => ({id,sku,fn_id}))});
        selected.clear(); toast(`${result.updated} product(s) ${disabled ? "disabled" : "enabled"}`);
        await refreshAfterChange({focus:heading});
      } catch (error) { toast(error.message, false); updateSelection(); }
    };
    $("#cat-clear").onclick = () => { selected.clear(); updateSelection(); heading.focus(); };
  }
  $("#catalog-search").onsubmit = event => { event.preventDefault(); refresh(); };
  search.oninput = () => {
    clearTimeout(searchTimer);
    ++requestId;
    startLoad();
    searchTimer = setTimeout(() => { if (target.isConnected) refresh(); }, 250);
  };
  filter.onchange = () => refresh();
  bucket.onchange = () => { selected.clear(); refresh(); };
  $("#cat-photo-close").onclick = () => $("#cat-photo-view").close();
  clearFilters.onclick = () => {
    search.value = filter.value = "";
    search.focus();
    refresh();
  };
  await Promise.all([reloadCategories().catch(error => toast(error.message, false)), refresh()]);
}

/* ---------- reports ---------- */
const REPORT_TYPES = [
  ["pos-summary", "POS sales summary"], ["refunds-voids", "Refunds & cancellations"], ["ar-aging", "Receivables aging"],
  ["summary", "Historical invoice summary"], ["daily-sales", "Daily sales"], ["invoices", "Invoices"],
  ["payment-types", "Payment types"], ["payments", "Payments by invoice"], ["imported-payments", "Imported payment activity"], ["sales-tax", "Sales tax"],
  ["by-product", "Products"], ["by-category", "Categories"], ["by-item", "Line items"], ["by-employee", "Employees"],
  ["accounts-receivable", "House accounts due"], ["flagged-for-review", "Flagged for Review"],
  ["house-account", "House invoices"], ["house-account-activity", "House-account activity"],
  ["wire-out", "Wire-out"], ["shop-write-offs", "Shop write-offs"], ["cancelled-tickets", "Canceled tickets"], ["reconciliation", "Reconciliation"],
  ["occasion-reminders", "Occasion reminders"], ["mileage", "Mileage"],
];
const selectedStatements = new Set();
const reportState = {type: "pos-summary", from: "", to: "", page: 1, receivableView: "open", arAccountQuery: "", arQuery: "", arFrom: "", arTo: "",
  issueStatus: "pending", issueQuery: "", paymentReview: "pending", arSort: "open_balance", arDir: "DESC", writeOffCategory: ""};
const COMPANY_REPORTS = new Set(["accounts-receivable", "flagged-for-review", "imported-payments"]);

const TOTAL_COLUMNS = [
  ["invoices", "Invoices", "num"], ["billed", "Invoiced", "money"], ["credits", "Credit invoices", "money"],
  ["net_invoiced", "Invoiced less credits", "money"], ["tax", "Recorded tax", "money"],
  ["payments", "Recorded payments", "money"], ["refunds", "Recorded refunds", "money"],
  ["known_due", "Known due", "money"], ["missing_payment", "Payment to verify", "num"],
];
const PRODUCT_COLUMNS = [
  ["invoices", "Invoices", "num"], ["items", "Line items", "num"], ["merchandise", "Merchandise after discount", "money"],
  ["discount", "Discounts", "money"], ["tax", "Recorded item tax", "money"], ["missing_tax", "Tax unknown", "num"],
  ["missing_merchandise", "Price unknown", "num"],
];
const REPORT_COLUMNS = {
  "daily-sales": [["business_date", "Order date", "invoice-date"], ...TOTAL_COLUMNS],
  "invoices": [["customer_name", "Customer"], ...INVOICE_COLUMNS],
  "sales-tax": [["business_date", "Order date", "date"], ["invoices", "Invoices", "num"],
    ["tax", "Recorded tax", "money"], ["collection_fee_tax", "Tax on account payment fees", "money"], ["missing_tax", "Tax unknown", "num"]],
  "payments": INVOICE_COLUMNS,
  "cancelled-tickets": [["increment_id", "Ticket", "order"], ["business_date", "Order date", "date"],
    ["customer_name", "Customer"], ["order_type", "Order type"], ["kind", "Record type"]],
  "by-product": [["name", "Product"], ["sku", "SKU"], ...PRODUCT_COLUMNS],
  "by-category": [["category", "Category"], ...PRODUCT_COLUMNS],
  "by-item": [["increment_id", "Order", "order"], ["business_date", "Order date", "date"], ["name", "Item"],
    ["category", "Category"], ["qty", "Quantity", "num"], ["merchandise", "Merchandise", "money"],
    ["discount", "Discount", "money"], ["tax", "Item tax", "money"], ["line_total", "Line total", "money"]],
  "by-employee": [["employee", "Employee"], ...TOTAL_COLUMNS],
  "wire-out": [["customer_name", "Customer"], ...INVOICE_COLUMNS, ["wire_out_fee", "Wire-out fee", "money"]],
  "house-account": [["customer_name", "Customer"], ...INVOICE_COLUMNS],
  "house-account-activity": [["customer_name", "Customer"], ...INVOICE_COLUMNS],
  "occasion-reminders": [["delivery_date", "Delivery date", "date"], ["increment_id", "Order", "order"],
    ["customer_name", "Customer"], ["occasion_name", "Occasion"], ["detail_status", "Status"]],
  mileage: [["delivery_date", "Delivery date", "date"], ["increment_id", "Order"],
    ["estimated_round_trip_miles", "Estimated round-trip miles", "miles"],
    ["actual_miles", "Actual miles", "miles"], ["reported_by", "Reported by"]],
};

function reportDateRange(period, today) {
  const date = new Date(today + "T12:00:00Z");
  const iso = day => day.toISOString().slice(0, 10);
  let from = today, to = today;
  if (period === "yesterday") { date.setUTCDate(date.getUTCDate() - 1); from = to = iso(date); }
  if (period === "week") { date.setUTCDate(date.getUTCDate() - ((date.getUTCDay() + 6) % 7)); from = iso(date); }
  if (period === "month") from = today.slice(0, 8) + "01";
  if (period === "year") from = today.slice(0, 4) + "-01-01";
  return {from, to};
}

function refreshVisibleHouseAccounts() {
  if (document.hidden || state.tab !== "ledger-receivables" || $("dialog[open]")) return;
  const filter = $("#ar-accounts-filter");
  if (!filter || filter.elements.query.value.trim() !== reportState.arAccountQuery) return;
  if ($("#report-body")?.dataset.printShop !== undefined) return renderReports();
}

document.addEventListener("visibilitychange", refreshVisibleHouseAccounts);

async function renderReports() {
  const houseAccounts = state.tab === "ledger-receivables";
  const reviewing = state.tab === "ledger-review";
  const emailScope = $("#report-body #email-scope")?.value;
  $("#view").innerHTML = `${pageHeading(WORKSPACES[state.tab]?.[2] || "Reports", "", actionButton("Print current report page", 'id="print-current-report"') + (reviewing ? actionButton("‹ Review queues", 'id="back-review-queues"', "secondary") : ""))}
    <p class="${reportState.type === "accounts-receivable" ? "sub" : "finance-note"}">${esc(reportDescription(reportState.type, reportState.receivableView,
      activeStaff.company_reports && ["flagged-for-review","imported-payments"].includes(reportState.type) ? "Company" : activeStaff.location == null ? "All authorized locations" : activeStaff.locations.find(loc => loc.id === activeStaff.location)?.name || "Active location"))}</p>
    <section class="finance-controls">
      ${houseAccounts || reviewing ? "" : `<nav class="bar" aria-label="Report sections">${[["Sales & operations", ["pos-summary", "daily-sales", "invoices", "by-product", "by-category", "by-item", "by-employee", "sales-tax", "wire-out", "occasion-reminders", "mileage"]],
        ["Payments & balances", ["payment-types", "shop-write-offs", "refunds-voids", "ar-aging", "accounts-receivable", "house-account", "house-account-activity"]],
        ["Historical records & review", ["summary", "payments", "imported-payments", "cancelled-tickets", "flagged-for-review", "reconciliation"]]].map(([group, keys]) =>
          `<div class="report-group"><h3>${group}</h3><div class="bar">${REPORT_TYPES.filter(([key]) => keys.includes(key) && (!COMPANY_REPORTS.has(key) || activeStaff.company_reports)).map(([key, label]) =>
            `<button class="tab ${reportState.type === key ? "active" : ""}" data-rt="${key}" aria-pressed="${reportState.type === key}">${label}</button>`).join("")}</div></div>`).join("")}</nav>`}
      ${!houseAccounts && mayOpen("branch-closeout") ? '<p><button type="button" class="secondary" data-tab="branch-closeout">Register collections / closeout</button></p>' : ""}
      ${reportState.type === "accounts-receivable" ? `<nav class="bar receivable-views" aria-label="Receivable views">
        ${[["open", "Open balances"], ["current", "Current billing exceptions"], ["archive", "Archive review"],
          ["archive_resolved", "Resolved archive review"]].map(([id, label]) =>
          `<button type="button" class="tab${reportState.receivableView === id ? " active" : ""}" data-ar-view="${id}"
            aria-current="${reportState.receivableView === id ? "page" : "false"}">${label}</button>`).join("")}
      </nav>${reportState.receivableView === "open" ? `<form class="bar" id="ar-accounts-filter">
        <label>Find an open account <input type="search" name="query" maxlength="120"
          placeholder="Name, email or phone" value="${esc(reportState.arAccountQuery)}"></label>
        <button type="submit" class="secondary">Search accounts</button>
        <label>Sort by <select id="ar-account-sort" name="sort">
          ${[["name:ASC", "Name (A–Z)"], ["name:DESC", "Name (Z–A)"], ["open_balance:DESC", "Amount due (highest first)"],
            ["open_balance:ASC", "Amount due (lowest first)"]].map(([value, label]) =>
            `<option value="${value}"${value === reportState.arSort + ":" + reportState.arDir ? " selected" : ""}>${label}</option>`).join("")}
        </select></label>
        ${reportState.arAccountQuery ? '<button type="button" class="text-button" id="ar-clear-search">Clear search</button>' : ""}</form>`
        : `<form class="bar" id="ar-filters">
        <label>Search account, ticket, or reason <input type="search" name="query" maxlength="120" value="${esc(reportState.arQuery)}"></label>
        <label>From <input name="from" type="date" value="${esc(reportState.arFrom)}"></label>
        <label>Through <input name="to" type="date" value="${esc(reportState.arTo)}"></label>
        <button type="submit">Apply filters</button></form>`}` : reportState.type === "payment-types" ? "" : `<form class="bar" id="report-dates">
        <label>From <input id="report-from" type="date" value="${esc(reportState.from)}"></label>
        <label>Through <input id="report-to" type="date" value="${esc(reportState.to)}"></label>
        <button type="submit">Apply dates</button><button type="button" id="clear-report-dates">All dates</button>
        <div class="bar" aria-label="Quick report dates">${[["today", "Today"], ["yesterday", "Yesterday"], ["week", "This week"], ["month", "This month"], ["year", "This year"]].map(([key,label]) => `<button type="button" class="secondary" data-report-period="${key}">${label}</button>`).join("")}</div>
      </form>`}
      ${reportState.type === "shop-write-offs" ? `<div class="bar">
        <label>Write-off category <select id="write-off-report-category">${[["","All categories"],["complimentary","Complimentary arrangement"],["promotion","Promotion"],["donation","Donation"],["internal","Internal use"],["other","Other"]].map(([value,label])=>`<option value="${value}" ${reportState.writeOffCategory===value?"selected":""}>${label}</option>`).join("")}</select></label>
        <button type="button" id="export-write-offs" class="secondary">Export CSV</button></div>` : ""}
      ${reportState.type === "flagged-for-review" ? `<nav class="bar" aria-label="Payment review status">
        ${[["pending", "Pending review"], ["resolved", "Resolved review"]].map(([id, label]) =>
          `<button class="tab" data-payment-review="${id}" aria-pressed="${reportState.paymentReview === id}">${label}</button>`).join("")}
      </nav>` : ""}
    </section><div id="report-body" aria-live="polite"><section class="sub">Loading report…</section></div>`;
  if (reviewing) $("#back-review-queues").onclick = renderAccountingReview;
  $("#print-current-report").onclick = () => terminalPrint.report($("#report-body"), REPORT_TYPES.find(([key]) => key === reportState.type)?.[1] || "Report");
  $$("[data-report-period]").forEach(button => button.onclick = () => {
    const {from, to} = reportDateRange(button.dataset.reportPeriod, businessDay());
    Object.assign(reportState, {from, to, page: 1});
    renderReports();
  });
  $("#view").querySelectorAll("[data-rt]").forEach(button => {
    button.onclick = () => {
      const destination={"accounts-receivable":"ledger-receivables","sales-tax":"ledger-tax","house-account-activity":"ledger-house","house-account":"ledger-house-invoices","ar-aging":"ledger-aging"}[button.dataset.rt];
      if(destination && mayOpen(destination))return show(destination);
      if(button.dataset.rt === "flagged-for-review" && mayOpen("ledger-review"))return show("ledger-review");
      reportState.type = button.dataset.rt; reportState.page = 1; renderReports();
    };
  });
  $$("[data-ar-view]").forEach(button => button.onclick = () => {
    reportState.receivableView = button.dataset.arView; reportState.page = 1; renderReports();
  });
  $$("[data-payment-review]").forEach(button => button.onclick = () => {
    reportState.paymentReview = button.dataset.paymentReview; reportState.page = 1; renderReports();
  });
  if ($("#ar-accounts-filter")) {
    const search = query => {
      Object.assign(reportState, {arAccountQuery: query.trim(), page: 1});
      return renderReports().then(() => $("#ar-accounts-filter input")?.focus());
    };
    $("#ar-accounts-filter").onsubmit = event => { event.preventDefault(); search(event.currentTarget.elements.query.value); };
    $("#ar-account-sort").onchange = event => {
      [reportState.arSort, reportState.arDir] = event.target.value.split(":");
      Object.assign(reportState, {arAccountQuery: $("#ar-accounts-filter").elements.query.value.trim(), page: 1});
      renderReports().then(() => $("#ar-account-sort")?.focus());
    };
    if ($("#ar-clear-search")) $("#ar-clear-search").onclick = () => search("");
  }
  if ($("#ar-filters")) $("#ar-filters").onsubmit = event => {
    event.preventDefault();
    const fields = event.currentTarget.elements;
    Object.assign(reportState, {arQuery: fields.query.value, arFrom: fields.from.value, arTo: fields.to.value, page: 1});
    renderReports();
  };
  if ($("#report-dates")) $("#report-dates").onsubmit = event => {
    event.preventDefault();
    reportState.from = $("#report-from").value;
    reportState.to = $("#report-to").value;
    reportState.page = 1;
    renderReports();
  };
  if ($("#clear-report-dates")) $("#clear-report-dates").onclick = () => {
    reportState.from = reportState.to = ""; reportState.page = 1; renderReports();
  };
  const target = $("#report-body");
  const type = reportState.type;
  if (type === "payment-types") return renderPaymentTypeReport(target);
  const openBalances = type === "accounts-receivable" && reportState.receivableView === "open";
  const query = new URLSearchParams(openBalances ? {} : {page: reportState.page, pageSize: 100});
  if (type === "accounts-receivable") {
    query.set("view", reportState.receivableView);
    if (openBalances) {
      query.set("q", reportState.arAccountQuery);
      query.set("sort", reportState.arSort);
      query.set("dir", reportState.arDir);
    } else {
      query.set("q", reportState.arQuery);
      query.set("from", reportState.arFrom);
      query.set("to", reportState.arTo);
    }
  }
  else { query.set("from", reportState.from); query.set("to", reportState.to); }
  if(type==="shop-write-offs") {
    query.set("category", reportState.writeOffCategory);
    $("#write-off-report-category").onchange = event => {
      reportState.writeOffCategory=event.target.value;reportState.page=1;renderReports();
    };
    $("#export-write-offs").onclick = async event => {
      const button=event.currentTarget;button.disabled=true;
      try {
        const exportQuery=new URLSearchParams(query);exportQuery.set("export","csv");
        const response=await fetch("/api/reports/shop-write-offs?"+exportQuery,{headers:staffLocationHeaders()});
        if(!response.ok || !response.headers.get("content-type")?.includes("text/csv"))throw Error("Write-off export unavailable.");
        const url=URL.createObjectURL(await response.blob());
        const link=document.createElement("a");link.href=url;link.download="shop-write-offs.csv";link.click();
        setTimeout(()=>URL.revokeObjectURL(url),1000);
      } catch(error) {toast(error.message,false);}
      finally {button.disabled=false;}
    };
  }
  if (type === "flagged-for-review") query.set("review_status", reportState.paymentReview);
  if (type === "reconciliation") {
    query.set("issue_status", reportState.issueStatus);
    query.set("q", reportState.issueQuery);
  }
  try {
    const data = await jget(`/api/reports/${type}?${query}`);
    if (!target.isConnected) return;
    if (data.error) { target.innerHTML = `<section>${esc(data.error)}</section>`; return; }
    if ((openBalances || type === "flagged-for-review") && data.page > 1 && !data.rows.length) {
      reportState.page = Math.max(1, Math.ceil(data.total / data.pageSize));
      return renderReports();
    }
    target.innerHTML = reportBody(type, data);
    target.dataset.printShop = JSON.stringify(data.print_shop || {});
    target.dataset.printContext = `${reportState.from || "All dates"}${reportState.to ? " through " + reportState.to : ""} · Page ${data.page || reportState.page} · ${data.total ?? ""} matching records. This printout contains the displayed page.`;
    if (openBalances) target.dataset.printContext = `All ${data.total} displayed accounts with open balances.`;
    if (type === "reconciliation") bindReconciliation(target, data);
    if (type === "flagged-for-review") bindPaymentReview(target, data, {from: query.get("from"), to: query.get("to")});
    target.querySelectorAll("[data-ar-jump]").forEach(button => button.onclick = () => {
      Object.assign(reportState, {receivableView: button.dataset.arJump, page: 1, arQuery: "", arFrom: "", arTo: ""});
      renderReports();
    });
    if (openBalances) {
      bindStatementEmail(target, data, emailScope);
      target.querySelectorAll("[data-pay-account]").forEach(button => button.onclick = () => {
        const origin = state.tab, key = button.dataset.payAccount;
        return openAccountCollection(key, async () => {
          state.tab = origin;
          setWorkspace(origin);
          await renderReports();
          const rowAction = [...$("#view").querySelectorAll("[data-pay-account]")].find(item => item.dataset.payAccount === key);
          (rowAction || $("#ar-accounts-filter input"))?.focus();
        }, "Back to House accounts due");
      });
    }
    bindFinance(target, {goBack: () => { setWorkspace(state.tab); return renderReports(); },
      changePage: page => { reportState.page = page; renderReports(); }});
    target.querySelectorAll("[data-invoice-date]").forEach(button => {
      button.onclick = () => {
        reportState.from = reportState.to = button.dataset.invoiceDate;
        reportState.type = "invoices"; reportState.page = 1; renderReports();
      };
    });
  } catch (err) {
    if (target.isConnected) target.textContent = err.message;
  }
}

function statementReviewDialog() {
  return statementEmailPanel(false);
}

function statementEmailPanel(inline) {
  const prefix = inline ? "batch-email" : "statement-email";
  const tag = inline ? "section" : "dialog";
  return `<${tag} id="${prefix}-dialog" aria-labelledby="${prefix}-title"${inline ? " hidden" : ""}>
  <h2 id="${prefix}-title" tabindex="-1"${inline ? " hidden" : " autofocus"}>Email statements</h2>
  <p id="${prefix}-reviewed-scope"></p>
  <p class="sub" data-pdf-note>Each email includes the formatted document and its matching PDF attachment.</p>
  <div id="${prefix}-invoice-option" hidden>
    <label><input id="${prefix}-include-unpaid" type="checkbox"> Include unpaid invoices</label>
    <p class="sub">Attach invoice PDFs for the verified unpaid and partially paid invoices on each customer's statement.</p>
  </div>
  <div id="${prefix}-recipient" hidden>
    <label>To <input id="${prefix}-address" type="email" maxlength="254" required aria-describedby="${prefix}-account-address"></label>
    <p id="${prefix}-account-address" class="sub"></p>
  </div>
  <div id="${prefix}-preview"></div>
  <p id="${prefix}-status" role="status"></p>
  <div class="bar"><button id="${prefix}-send" type="button" disabled>Send statements</button>
    <button id="${prefix}-close" type="button" class="secondary">Cancel</button></div>
</${tag}>`;
}

function bindStatementReview(dialog, onSent, endpoint = "/api/receivables/email", inline = false) {
  const prefix = inline ? "batch-email" : "statement-email";
  const field = name => dialog.querySelector("#" + prefix + "-" + name);
  const isOpen = () => inline ? !dialog.hidden && dialog.isConnected : dialog.open;
  const title = field("title");
  const preview = field("preview");
  const scopeLabel = field("reviewed-scope");
  const status = field("status");
  const send = field("send");
  const close = field("close");
  const recipient = field("recipient");
  const address = field("address");
  const accountAddress = field("account-address");
  const invoiceOption = field("invoice-option");
  const includeUnpaid = field("include-unpaid");
  let sending = false, revision = 0, previewTimer;

  async function review(label, scope) {
    if (sending) return;
    if (inline && !scope) {
      revision++;
      clearTimeout(previewTimer);
      dialog.hidden = true;
      send.disabled = true;
      return;
    }
    if (inline) clearTimeout(previewTimer);
    const documentLabel = scope.notice === "late_fee" ? "late-fee notice" : {ledger: "account ledger", paid_invoice: "paid invoice", paid_invoices: "paid invoices"}[scope.document];
    const single = Boolean(scope.document) || scope.account_keys?.length === 1;
    const heading = documentLabel ? "Email " + documentLabel : "Email statements";
    const columns = [["name", "Account"], ["email", "Email"]];
    if (scope.notice === "late_fee") columns.push(["late_fees", "Late fees", "money"]);
    if (["paid_invoice", "paid_invoices"].includes(scope.document)) {
      columns.push(["invoice_reference", "Invoice"], ["paid_on", "Paid on", "date"]);
    } else {
      columns.push(["open_balance", "Balance due", "money"]);
    }
    title.textContent = heading;
    scopeLabel.textContent = label;
    preview.replaceChildren();
    recipient.hidden = true;
    address.disabled = true;
    address.value = "";
    status.textContent = documentLabel ? "Preparing email…" : "Preparing statement emails…";
    send.disabled = true;
    send.textContent = documentLabel ? "Send " + documentLabel : "Send statements";
    close.textContent = inline ? "Clear batch" : "Cancel";
    send.onclick = null;
    if (globalThis.POSPaymentRequests) {
      dialog.querySelector(".request-controls")?.remove();
      const note = dialog.querySelector("[data-pdf-note]");
      if(note?.dataset.initial)note.textContent=note.dataset.initial;
    }
    const linkControls = !documentLabel && globalThis.POSPaymentRequests?.controls(dialog, preview,
      false, single, () => includeUnpaid.onchange());
    invoiceOption.hidden = Boolean(scope.document);
    includeUnpaid.checked = scope.include_unpaid_invoices === true;
    includeUnpaid.disabled = false;
    if (inline) dialog.hidden = false;
    else if (!dialog.open) dialog.showModal();
    includeUnpaid.onchange = () => {
      const current = ++revision;
      clearTimeout(previewTimer);
      send.disabled = true;
      send.onclick = null;
      if (!address.disabled && !address.validity.valid) {
        status.textContent = "Enter a valid recipient email address.";
        return;
      }
      status.textContent = "Updating invoice attachments…";
      void refresh(current, address.disabled ? undefined : address.value.trim());
    };
    address.oninput = () => {
      const current = ++revision;
      clearTimeout(previewTimer);
      send.disabled = true;
      send.onclick = null;
      if (!address.validity.valid) {
        status.textContent = "Enter a valid recipient email address.";
        return;
      }
      status.textContent = "Checking recipient…";
      previewTimer = setTimeout(() => refresh(current, address.value.trim()), 300);
    };
    const current = ++revision;
    if (inline) {
      previewTimer = setTimeout(() => refresh(current), 250);
      return;
    }
    return refresh(current);

    async function refresh(current, override) {
      if (!isOpen() || current !== revision) return;
      const reviewedScope = {...scope, ...(override === undefined ? {} : {recipient_email: override})};
      delete reviewedScope.include_unpaid_invoices;
      if (!scope.document && includeUnpaid.checked) reviewedScope.include_unpaid_invoices = true;
      const previewColumns = [...columns, ...(reviewedScope.include_unpaid_invoices
        ? [["unpaid_invoice_count", "Unpaid invoices attached", "num"]] : [])];
      try {
        if (linkControls) Object.assign(reviewedScope,linkControls.read());
        if (reviewedScope.payment_request) previewColumns.push(["payment_summary","Payment request"]);
        const {rows, digest} = await jpost(endpoint + "/preview", reviewedScope);
        if (!isOpen() || current !== revision) return;
        if (single && rows[0]) {
          const row = rows[0];
          recipient.hidden = !row.recipient_editable;
          address.disabled = !row.recipient_editable;
          if (override === undefined) address.value = row.account_email || "";
          accountAddress.textContent = row.account_email
            ? "Account email: " + row.account_email : "No email address on the account.";
        }
        const ready = rows.filter(row => !row.reason).length;
        preview.innerHTML = financeTable(rows.map(row => ({...row, email_status: row.reason || "Ready to send"})),
          [...previewColumns, ["email_status", "Status"]], "Email recipients");
        status.textContent = `${formatCount(ready)} ready to send · ${formatCount(rows.length - ready)} skipped`;
        const missing = (scope.account_keys?.length ?? rows.length) - rows.length;
        if (missing > 0) status.textContent += ` · ${formatCount(missing)} ${scope.notice === "late_fee" ? "have no outstanding late fees" : "no longer have an open balance"}`;
        send.disabled = ready === 0;
        if (ready && !documentLabel) send.textContent = `Send ${formatCount(ready)} ${ready === 1 ? "statement" : "statements"}`;
        const request_key = uniquePaymentKey();
        send.onclick = async () => {
          if (sending || send.disabled || !isOpen() || current !== revision) return;
          sending = true;
          if (inline) dialog.closest(".panel").inert = true;
          if (linkControls) linkControls.panel.disabled = true;
          includeUnpaid.disabled = true;
          address.disabled = true;
          send.disabled = close.disabled = true;
          status.textContent = documentLabel ? "Sending email…" : "Sending statements…";
          try {
            const result = await jpost(endpoint + "/send", {...reviewedScope, digest, request_key});
            if (!documentLabel) for (const key of [...result.sent, ...(result.queued || []), ...(result.held || [])]) selectedStatements.delete(key);
            onSent?.();
            close.textContent = inline ? "Clear batch" : "Done";
            trackEmailBatch(result, request_key, () => isOpen() && current === revision, batch => {
              const queued = batch.queued || [];
              const held = batch.held || [];
              send.textContent = queued.length ? "Sending automatically" : held.length ? "Review needed" : documentLabel ? "Email processed" : "Batch complete";
              status.textContent = `${batch.sent.length} accepted by relay · ${queued.length} queued · ${batch.failed.length} failed · ${batch.skipped.length} skipped · ${batch.uncertain.length} unconfirmed`;
              if (held.length) status.textContent += ` · ${held.length} held after restore`;
              if (queued.length) status.textContent += ". The POS will continue sending after you close this window.";
              if (batch.issue) status.textContent += ` ${batch.issue}`;
              const outcomes = Object.fromEntries([
                ...batch.sent.map(key => [key, "Accepted by relay"]),
                ...batch.failed.map(key => [key, "Failed"]),
                ...batch.uncertain.map(key => [key, "Send outcome unconfirmed"]),
                ...batch.not_attempted.map(key => [key, "Not attempted"]),
                ...held.map(key => [key, "Held after restore"]),
                ...queued.map(key => [key, "Queued to send"]),
              ]);
              preview.innerHTML = financeTable(rows.map(row => ({...row, email_status: outcomes[row.account_key] || row.reason})),
                [...previewColumns, ["email_status", "Outcome"]], "Email outcomes");
            });
          } catch (error) {
            status.textContent = error.message;
            send.textContent = documentLabel ? "Retry this email" : "Retry this batch";
            send.disabled = false;
          } finally {
            if (inline) dialog.closest(".panel").inert = false;
            sending = false;
            close.disabled = false;
          }
        };
      } catch (error) {
        if (isOpen() && current === revision) status.textContent = error.message;
      }
    }
  }

  if (!inline) close.onclick = () => dialog.close();
  dialog.addEventListener("close", () => { clearTimeout(previewTimer); revision++; });
  dialog.addEventListener("cancel", event => { if (sending) event.preventDefault(); });
  return review;
}

function bindStatementEmail(target, data, initialScope) {
  const dialog = target.querySelector("#statement-email-dialog");
  if (!dialog) return;
  const scopePicker = target.querySelector("#email-scope");
  if (initialScope) scopePicker.value = initialScope;
  const scopeHint = target.querySelector("#email-scope-hint");
  const batch = target.querySelector("#batch-email-dialog");
  const page = target.querySelector("#email-select-page");
  const clear = target.querySelector("#email-clear");
  const boxes = [...target.querySelectorAll("[data-email-select]")];
  const visibleSelected = () => boxes.filter(box => selectedStatements.has(box.dataset.emailSelect)).length;
  const pageKeys = data.rows.map(row => row.account_key);
  const prepareBatch = bindStatementReview(batch, updateSelection, "/api/receivables/email", true);
  const review = bindStatementReview(dialog, () => { updateSelection(); refreshBatch(); });

  function updateSelection() {
    for (const box of boxes) box.checked = selectedStatements.has(box.dataset.emailSelect);
    page.checked = boxes.length > 0 && boxes.every(box => box.checked);
    page.indeterminate = !page.checked && boxes.some(box => box.checked);
    page.disabled = !boxes.length;
    clear.disabled = selectedStatements.size === 0;
    scopePicker.options[0].textContent = `Selected accounts (${formatCount(selectedStatements.size)})`;
    const hints = {
      selected: selectedStatements.size
        ? `${formatCount(visibleSelected())} of ${formatCount(selectedStatements.size)} selected in this list.`
        : "Select account rows to build a batch.",
      page: `Includes the ${formatCount(pageKeys.length)} displayed accounts.`,
      all: "Includes every open house account, across all searches.",
    };
    scopeHint.textContent = hints[scopePicker.value];
  }

  function refreshBatch() {
    const include_unpaid_invoices = !batch.hidden && batch.querySelector("#batch-email-include-unpaid").checked;
    if (scopePicker.value === "all") return prepareBatch("All open house accounts", {all_open: true, include_unpaid_invoices});
    const pageOnly = scopePicker.value === "page";
    const keys = pageOnly ? pageKeys : [...selectedStatements];
    if (!keys.length) return prepareBatch();
    return prepareBatch(pageOnly ? "Displayed accounts" : "Selected accounts", {account_keys: keys, include_unpaid_invoices});
  }

  function selectionChanged() {
    updateSelection();
    return refreshBatch();
  }
  for (const box of boxes) box.onchange = () => {
    if (box.checked) selectedStatements.add(box.dataset.emailSelect);
    else selectedStatements.delete(box.dataset.emailSelect);
    return selectionChanged();
  };
  page.onchange = () => {
    for (const box of boxes) {
      if (page.checked) selectedStatements.add(box.dataset.emailSelect);
      else selectedStatements.delete(box.dataset.emailSelect);
    }
    return selectionChanged();
  };
  clear.onclick = () => { selectedStatements.clear(); return selectionChanged(); };
  scopePicker.onchange = selectionChanged;
  batch.querySelector("#batch-email-close").onclick = () => {
    scopePicker.value = "selected";
    selectedStatements.clear();
    selectionChanged();
  };
  for (const button of target.querySelectorAll("[data-email-account]")) {
    button.onclick = () => review(button.getAttribute("aria-label"), {account_keys: [button.dataset.emailAccount]});
  }
  selectionChanged();
}

async function renderPaymentTypeReport(target) {
  const today = reportState.from && reportState.from === reportState.to ? reportState.from : businessDay();
  target.innerHTML = `<section><h3>Payment types</h3>
    <form class="bar" id="payment-type-filters">
      <label>Period <select name="period"><option value="daily">Daily</option><option value="weekly">Weekly</option>
        <option value="monthly">Monthly</option><option value="yearly">Yearly</option><option value="custom">Custom</option></select></label>
      <label data-anchor-date>Report date <input name="date" type="date" value="${today}" required></label>
      <label data-custom-date hidden>From <input name="from" type="date" value="${today}" disabled required></label>
      <label data-custom-date hidden>Through <input name="to" type="date" value="${today}" disabled required></label>
      <label>Payment type <select name="payment_type"><option value="">All payment types</option></select></label>
      <button type="submit">Run report</button>
    </form>
    <div id="payment-type-results" aria-live="polite"></div></section>`;
  const form = target.querySelector("form"), results = target.querySelector("#payment-type-results");
  const {period, payment_type: picker} = form.elements;
  let revision = 0;

  async function load(page = 1) {
    const request = ++revision;
    const filters = new URLSearchParams(new FormData(form));
    filters.set("page", String(page));
    results.textContent = "Loading payment activity…";
    try {
      const data = await jget(`/api/reports/payment-types?${filters}`);
      if (!results.isConnected || request !== revision) return;
      target.dataset.printShop = JSON.stringify(data.print_shop || {});
      target.dataset.printContext = `${data.from} through ${data.to} · Page ${data.page} · ${data.total} matching records. This printout contains the displayed page.`;
      const selected = filters.get("payment_type");
      picker.innerHTML = '<option value="">All payment types</option>' + data.payment_types.map(({code, name}) =>
        `<option value="${esc(code)}">${esc(name)}</option>`).join("");
      picker.value = selected;
      results.innerHTML = `<h4>${esc(dateLabel(data.from, "short"))}${data.from !== data.to ? ` – ${esc(dateLabel(data.to, "short"))}` : ""}</h4>
        <p class="sub">House-account charges and archived adjustments have separate totals. Collections use the payment date.</p>
        ${financeTable(data.summary, [["name", "Payment type"], ["received", "Received", "money"],
          ["refunded", "Refunds", "money"], ["net_received", "Net received", "money"], ["store_credit_used", "Store credit applied", "money"],
          ["house_billed", "Billed to house account", "money"], ["archive_adjustments", "Archived adjustments", "money"]])}
        <h4>Transactions</h4>${financeTable(data.rows, [["business_date", "Date", "date"], ["reference", "Reference"],
          ["type_label", "Payment type"], ["check_number", "Check #"], ["activity", "Activity"], ["amount", "Amount", "money"]])}${financePager(data)}`;
      bindFinance(results, {changePage: next => load(next)});
    } catch (error) {
      if (results.isConnected && request === revision) results.textContent = error.message;
    }
  }
  period.onchange = () => {
    const custom = period.value === "custom";
    form.querySelector("[data-anchor-date]").hidden = form.elements.date.disabled = custom;
    form.querySelectorAll("[data-custom-date]").forEach(label => {
      label.hidden = label.querySelector("input").disabled = !custom;
    });
  };
  form.onsubmit = event => { event.preventDefault(); load(); };
  await load();
}

function reportBody(type, data) {
  if (data.standard_pos) {
    return `<section><h2>${esc(data.title)}</h2><p class="finance-note">${esc(data.basis)}</p>
      <div class="finance-summary">${data.metrics.map(metric => `<div class="finance-stat"><span>${esc(metric.label)}</span>
        <strong>${metric.kind === "num" ? formatCount(metric.value) : financeMoney(metric.value)}</strong></div>`).join("")}</div>
      ${financeTable(data.rows, data.columns, data.title)}${financePager(data)}</section>`;
  }
  if (type === "accounts-receivable") {
    const review = reportState.receivableView !== "open";
    const archiveResolved = reportState.receivableView === "archive_resolved";
    const archive = archiveResolved || reportState.receivableView === "archive";
    const heading = {
      open: "Accounts with open balances",
      current: "Current billing exceptions",
      archive: "Archive review",
      archive_resolved: "Resolved archive review",
    }[reportState.receivableView];
    const reviewDescription = {
      current: "Check these tickets or recent payment records against the account evidence before billing.",
      archive: "Archived tickets in this view lack a verified remaining balance and are excluded from statements and collections.",
      archive_resolved: "These archive reviews were closed administratively. The original reasons and resolution notes are shown below.",
    }[reportState.receivableView];
    const columns = review ? [["name", "Account", "account"], ["increment_id", "Invoice", "order"],
      ["business_date", "Date", "date"], ["invoice_total", "Invoice amount", "money"],
      ...(!archive ? [["review_kind", "Activity"], ["review_amount", "Activity amount", "money"]] : []),
      ["review_reason", archiveResolved ? "Original flag" : "What to verify"],
      ...(archiveResolved ? [["resolution_note", "Resolution"]] : [])]
      : [...(data.statement_email_available ? [["select", "Select", "statement-selection"]] : []),
        ["name", "Account", "account"], ["contact", "Contact", "customer-contact"], ["open_invoices", "Open invoices", "num"],
        ["late_fees", "Late fees included", "money"], ["open_balance", "Open balance", "money"],
        ...(permissions("collect") && activeStaff.location != null ? [["payment", "Payment", "receivable-payment"]] : []),
        ["statement", "Statement", "receivable-statement"]];
    const totals = review ? "" : `<div class="metric-grid receivable-metrics" aria-label="All open house accounts">
      ${metric("Total due", financeMoney(data.open_balance))}
      ${metric("Open accounts", formatCount(data.open_accounts))}
      ${metric("Open invoices", formatCount(data.open_invoices))}
    </div>`;
    return `${totals}<section class="panel" aria-labelledby="ar-result-heading">
      <div class="panel-heading"><h2 id="ar-result-heading">${heading}</h2></div>
      ${review ? `<p class="sub">${reviewDescription}</p>` : `
        ${data.current_review_count || data.archive_review_count ? `<div class="bar receivable-exceptions">
          ${data.current_review_count ? `<button type="button" class="text-button" data-ar-jump="current">${formatCount(data.current_review_count)} current billing exceptions</button>` : ""}
          ${data.archive_review_count ? `<button type="button" class="text-button" data-ar-jump="archive">${formatCount(data.archive_review_count)} tickets in archive review</button>` : ""}
        </div>` : ""}
        ${data.late_fees && data.late_fee_as_of ? `<p class="sub">Includes ${financeMoney(data.late_fees)} in late fees imported as of ${esc(dateLabel(data.late_fee_as_of, "short"))}.</p>` : ""}`}
      ${data.archived_balances_missing ? '<p class="finance-note">Verified balances for archived house accounts are missing. Import the verified account statements before using this list for billing.</p>' : ""}
      ${!review && data.open_accounts && data.statement_email_available ? `<div class="statement-batch" aria-labelledby="statement-batch-title">
        <h3 id="statement-batch-title">Email statements</h3>
        <div class="bar">
          <label>Recipients <select id="email-scope" aria-describedby="email-scope-hint">
            <option value="selected">Selected accounts</option>
            <option value="page">Displayed accounts (${formatCount(data.rows.length)})</option>
            <option value="all">All open accounts (${formatCount(data.open_accounts)})</option>
          </select></label>
        </div>
        <p class="sub" id="email-scope-hint" role="status"></p>
        <div class="bar statement-selection-actions">
          <label><input id="email-select-page" type="checkbox"> Select all eligible accounts in this list</label>
          <button type="button" id="email-clear" class="text-button">Clear selected accounts</button>
        </div>
        ${statementEmailPanel(true)}
      </div>
      ${statementReviewDialog()}` : !review && data.open_accounts && !data.statement_email_available
        ? '<p class="sub">To email statements, configure SMTP in Settings → Network &amp; email.</p>' : ""}
      ${!review ? `<p class="sub">Showing all ${formatCount(data.total)} matching accounts.</p>` : ""}
      ${financeTable(data.rows, columns, heading)}${review ? financePager(data) : ""}</section>`;
  }
  if (type === "summary") {
    return `<section><h3>Order invoices and recorded payments</h3>${financeSummary(data.totals)}
      <p class="sub">Invoice amounts include recorded tax. Payments are grouped by order date. Credit invoices and recorded refunds are shown separately.</p>
      <h3>By year</h3>${financeTable(data.yearly, [["year", "Year"], ...TOTAL_COLUMNS])}
      <h3>By order type</h3>${financeTable(data.by_type, [["order_type", "Order type"], ...TOTAL_COLUMNS])}
      <h3>Order statuses</h3>${financeTable(data.statuses, [["status", "Status"], ["orders", "Orders", "num"]])}</section>`;
  }
  if (type === "flagged-for-review") {
    if (data.note) return `<section><p class="sub">${esc(data.note)}</p></section>`;
    const rows = data.rows.map(row => ({...row, linked_order: row.entity_id ? row.increment_id : null}));
    const resolved = reportState.paymentReview === "resolved";
    const heading = resolved ? "Resolved historical payments and credits" : "Historical imported payments and credits";
    const canResolve = !resolved && rows.length && data.review_digest;
    return `<section><h3>${heading}</h3>
      ${resolved ? '<p class="sub">Each entry shows the original flag and the reason the review was closed.</p>' : `
        <p class="sub">Review these entries against the original receipts or account statements. Use
          <button type="button" class="text-button" data-tab="ledger-receivables">House accounts due</button> for verified open balances.</p>`}
      ${canResolve ? `<div class="bar" role="group" aria-label="Bulk resolutions">
        <label><input type="checkbox" id="review-select-page"> Select this page</label>
        <button type="button" id="resolve-selected-reviews" disabled>Resolve selected</button>
        <button type="button" class="secondary" id="resolve-all-reviews">Resolve all pending in date range</button>
      </div>
      <dialog id="resolve-payment-reviews" aria-labelledby="resolve-payment-reviews-title">
        <h2 id="resolve-payment-reviews-title">Resolve review flags</h2>
        <p data-review-confirmation></p>
        <form>
          <label>Resolution reason <textarea name="reason" rows="3" maxlength="500" required></textarea></label>
          <p class="sub" role="status"></p>
          <div class="bar">
            <button type="submit">Confirm resolution</button>
            <button type="button" class="secondary" data-review-close>Cancel</button>
            <button type="button" class="secondary" data-review-refresh hidden>Refresh report</button>
          </div>
        </form>
      </dialog>` : ""}
      ${rows.length ? financeTable(rows, [
        ...(canResolve ? [["review_key", "Select", "payment-review-selection"]] : []),
        ["business_date", "Posted date", "date"], ["sender", "Source customer"], ["kind", "Activity"],
        ["source_reference", "Source reference"], ["linked_order", "Linked invoice", "order"],
        ["method", "Method"], ["amount", "Amount", "money"], ["review_flags", "Original flag", "flags"],
        ...(resolved ? [["resolution_note", "Resolution"], ["reviewed_by", "Resolved by"],
          ["reviewed_at", "Resolved at", "timestamp"]] : []),
      ]) + financePager(data) : `<p class="sub finance-empty">No ${resolved ? "resolved" : "pending"} entries in this date range.</p>`}</section>`;
  }
  if (type === "imported-payments") {
    if (data.note) return `<section><p>${esc(data.note)}</p></section>`;
    const rows = data.rows.map(row => ({...row, kind: row.activity_label || row.kind, linked_order: row.entity_id ? row.increment_id : ""}));
    return `<section><h3>Imported payment activity</h3>
      <p class="sub">Export coverage ${esc(dateLabel(data.coverage.from_day, "short"))} through ${esc(dateLabel(data.coverage.through_day, "short"))}.
        Net imported activity excluding canceled tickets totals ${financeMoney(data.net_activity)}. This includes billing reversals and is not a cash-refund total.
        Review status and source references appear beside each entry.</p>
      ${financeTable(rows, [["business_date", "Posted date", "date"], ["kind", "Activity"], ["linked_order", "Order", "order"],
        ["increment_id", "Source reference"], ["method", "Method"], ["check_number", "Check #"], ["amount", "Amount", "money"],
        ["review", "Review"], ["payment_record_url", "Print", "payment-record"]])}${financePager(data)}</section>`;
  }
  if (type === "reconciliation") return renderReconciliation(data);
  const heading = REPORT_TYPES.find(([key]) => key === type)?.[1];
  const context = {
    "cancelled-tickets": "Canceled tickets are retained here for reference and excluded from invoices, payments, refunds, and balances.",
    payments: "Recorded amounts are grouped by order date. Use the payment source to trace each amount.",
    "sales-tax": "Recorded order tax, including signed credit invoices. Review invoices with unknown tax.",
    "by-product": "Invoice line items after discounts. Order-level delivery, credits and tax are shown in Summary.",
    "by-category": "Invoice line items after discounts. Order-level delivery, credits and tax are shown in Summary.",
    "house-account-activity": "Known balances are calculated per invoice. Unknown payments and credit invoices appear separately.",
    mileage: "Estimates come from saved driving routes. Actual miles are entered by drivers when they mark a stop delivered. A dash means mileage wasn’t recorded.",
  }[type];
  const accounts = data.accounts ? `<h3>Balances by account</h3>${financeTable(data.accounts, [
    ["name", "Account", "account"], ...TOTAL_COLUMNS,
  ])}<h3>House invoices and activity</h3>` : "";
  const table = data.note ? `<p class="sub">${esc(data.note)}</p>` : financeTable(data.rows, REPORT_COLUMNS[type]);
  return `<section><h3>${esc(heading)}</h3>
    ${context ? `<p class="sub">${esc(context)}</p>` : ""}
    ${data.totals ? financeSummary(data.totals) : ""}${accounts}${table}
    ${data.pageSize ? financePager(data) : ""}</section>`;
}

function bindPaymentReview(target, data, range) {
  const dialog = target.querySelector("#resolve-payment-reviews");
  if (!dialog) return;
  const form = dialog.querySelector("form"), reason = form.elements.reason;
  const notice = dialog.querySelector("[data-review-confirmation]"), status = dialog.querySelector("[role=status]");
  const confirm = dialog.querySelector("[type=submit]"), close = dialog.querySelector("[data-review-close]");
  const refresh = dialog.querySelector("[data-review-refresh]");
  const checkboxes = [...target.querySelectorAll("[data-payment-review-key]")];
  const selectPage = target.querySelector("#review-select-page");
  const resolveSelected = target.querySelector("#resolve-selected-reviews");
  const resolveAll = target.querySelector("#resolve-all-reviews");
  const rowCounts = new Map(data.rows.map(row => [row.review_key, row.review_row_count]));
  const selected = new Set();
  let scope, busy = false;

  function updateSelection() {
    for (const input of checkboxes) input.checked = selected.has(input.dataset.paymentReviewKey);
    const count = [...selected].reduce((total, key) => total + rowCounts.get(key), 0);
    selectPage.checked = checkboxes.every(input => input.checked);
    selectPage.indeterminate = count > 0 && !selectPage.checked;
    resolveSelected.disabled = count === 0;
    resolveSelected.textContent = count ? `Resolve selected (${formatCount(count)})` : "Resolve selected";
    return count;
  }

  for (const input of checkboxes) {
    input.onchange = () => {
      const key = input.dataset.paymentReviewKey;
      if (input.checked) selected.add(key);
      else selected.delete(key);
      updateSelection();
    };
  }
  selectPage.onchange = () => {
    selected.clear();
    if (selectPage.checked) for (const key of rowCounts.keys()) selected.add(key);
    updateSelection();
  };

  function prepare(selection, description) {
    scope = selection;
    notice.textContent = description;
    reason.value = "";
    status.textContent = "";
    refresh.hidden = true;
    confirm.disabled = false;
    dialog.showModal();
    reason.focus();
  }
  resolveSelected.onclick = () => {
    const count = updateSelection();
    const rows = count === 1 ? "flag" : "flags";
    prepare({review_keys: [...selected]}, `Resolve ${formatCount(count)} selected ${rows}. Identical rows from the same import are resolved together.`);
  };
  resolveAll.onclick = () => prepare({review_digest: data.review_digest},
    `Resolve all ${formatCount(data.total)} pending flags in this date range, including results on other pages.`);
  close.onclick = () => dialog.close();
  refresh.onclick = () => { dialog.close(); return renderReports(); };
  dialog.addEventListener("cancel", event => { if (busy) event.preventDefault(); });
  form.onsubmit = async event => {
    event.preventDefault();
    if (busy || !reason.value.trim()) {
      if (!busy) status.textContent = "Enter a resolution reason.";
      return;
    }
    busy = true;
    confirm.disabled = close.disabled = refresh.disabled = true;
    status.textContent = "Saving resolutions…";
    try {
      const result = await jpost("/api/reports/flagged-for-review/resolve", {...range, ...scope, reason: reason.value});
      if (!target.isConnected) return;
      dialog.close();
      toast(`${formatCount(result.resolved)} ${result.resolved === 1 ? "flag" : "flags"} moved to Resolved review.`);
      reportState.page = 1;
      await renderReports();
      $("[data-payment-review='pending']")?.focus();
    } catch (err) {
      status.textContent = err.message;
      refresh.hidden = false;
    } finally {
      busy = false;
      confirm.disabled = close.disabled = refresh.disabled = false;
    }
  };
}

function renderReconciliation(data) {
  const exports = data.exports.map(row => ({...row, export: {
    report_daily_sales: "Daily sales", report_sales: "Sales", report_sales_tax: "Sales tax",
  }[row.export]}));
  const issues = Object.entries(data.issues).map(([name, count]) => ({name, count}));
  const excluded = Object.entries(data.excluded).map(([name, count]) => ({name, count}));
  const states = [["pending", "Open and needs evidence"], ["open", "Open"], ["needs_evidence", "Needs evidence"],
    ["resolved", "Resolved"], ["all", "All issues"]];
  return `<section><h3>Reconciliation</h3>
    <form class="bar" id="reconciliation-filter">
      <label>Find ticket, customer, or issue <input type="search" name="query" value="${esc(reportState.issueQuery)}"></label>
      <label>Issue status <select name="issue_status">${states.map(([key, label]) =>
        `<option value="${key}" ${key === reportState.issueStatus ? "selected" : ""}>${label}</option>`).join("")}</select></label>
      <button type="submit">Filter issues</button></form>
    <p class="sub">${formatCount(data.issue_counts.open)} open · ${formatCount(data.issue_counts.needs_evidence)} need evidence · ${formatCount(data.issue_counts.resolved)} resolved</p>
    ${financeTable(data.rows.map((row, index) => ({...row, issue_label: RECONCILIATION_OUTCOMES[row.outcome], review_index: index})), [
      ["increment_id", "Ticket"], ["business_date", "Order date", "date"], ["customer_name", "Customer"],
      ["flag", "Issue"], ["issue_label", "Status"], ["review_index", "Action", "review-issue"],
    ])}${financePager(data)}
    <dialog id="reconciliation-issue" aria-labelledby="reconciliation-issue-title"></dialog>
  </section><details><summary>Financial totals and archive comparisons</summary><section>${financeSummary(data.totals)}
    <p class="sub">Archive exports are compared to invoice records. Canceled tickets are excluded from the comparison.</p>
    ${financeTable(exports, [["export", "Archive export"], ["rows", "Rows", "num"], ["duplicate_rows", "Repeated references", "num"],
      ["matched_rows", "Matched rows", "num"], ["unmatched_rows", "Unmatched rows", "num"],
      ["rows_without_reference", "Without order reference", "num"], ["different_totals", "Different totals", "num"],
      ["matched_export_total", "Matched export amount", "money"], ["distinct_invoice_total", "Distinct invoice amount", "money"],
      ["export_difference", "Difference", "money"]])}
    <div class="cols"><div><h3>Checks to review</h3>${financeTable(issues, [["name", "Check"], ["count", "Issues", "num"]])}</div>
      <div><h3>Orders outside sales</h3>${financeTable(excluded, [["name", "Record type"], ["count", "Orders", "num"]])}</div></div>
    </section></details>`;
}

const RECONCILIATION_OUTCOMES = {open: "Open", needs_evidence: "Needs evidence", resolved: "Resolved"};
const REFUND_CLASSIFICATIONS = {account_adjustment: "House-account adjustment", payment_reversal: "Payment or credit reversal",
  money_returned: "Money returned with supporting evidence"};

function bindReconciliation(target, data) {
  const filter = target.querySelector("#reconciliation-filter");
  filter.onsubmit = event => {
    event.preventDefault();
    Object.assign(reportState, {issueQuery: filter.elements.query.value, issueStatus: filter.elements.issue_status.value, page: 1});
    renderReports();
  };
  const dialog = target.querySelector("#reconciliation-issue");
  target.querySelectorAll("[data-review-issue]").forEach(button => button.onclick = () => {
    const issue = data.rows[Number(button.dataset.reviewIssue)];
    const buyerIssue = ["Invoice buyer is unassigned", "Shared email needs buyer review"].includes(issue.flag);
    const refundIssue = issue.events?.length > 0;
    const reviewedDate = issue.reviewed_at?.length === 10
      ? dateLabel(issue.reviewed_at, "short") : dateTimeLabel(issue.reviewed_at, true);
    const options = Object.entries(RECONCILIATION_OUTCOMES).filter(([value]) => value !== issue.outcome
      && !(buyerIssue && value === "resolved"));
    const amountFields = [["invoice_total", "Invoice"], ["captured_total", "Captured invoice"], ["joined_report_total", "Imported report"],
      ["header_paid", "Order paid"], ["tender_paid", "Tender evidence"], ["refund", "Archived refund"], ["tax", "Tax"]];
    dialog.innerHTML = `<h2 id="reconciliation-issue-title">${esc(issue.flag)}</h2>
      <p>Ticket ${esc(issue.increment_id || issue.entity_id)} · ${esc(dateLabel(issue.business_date, "short"))}</p>
      <dl class="account-contact">${amountFields.filter(([key]) => issue[key] != null).map(([key, label]) =>
        `<div><dt>${label}</dt><dd>${financeMoney(issue[key])}</dd></div>`).join("")}</dl>
      ${(issue.events || []).map(event => `<p>Imported house-account activity · ${esc(dateLabel(event.date, "short"))} · ${financeMoney(event.amount)}</p>`).join("")}
      ${issue.note ? `<p>Last decision · ${esc(RECONCILIATION_OUTCOMES[issue.previous_outcome])} · ${esc(issue.reviewed_by)} · ${esc(reviewedDate)}</p>
        ${issue.refund_classification ? `<p>${esc(REFUND_CLASSIFICATIONS[issue.refund_classification])}</p>` : ""}
        <p class="contact-lines">${esc(issue.note)}</p>` : ""}
      <div class="bar">
        ${data.actions.open_order ? '<button type="button" class="secondary" data-issue-order>Open ticket</button>' : ""}
        ${buyerIssue && data.actions.link_buyer ? '<button type="button" class="secondary" data-issue-buyer>Link buyer</button>' : ""}
        ${issue.house && issue.included && issue.kind === "Invoice" && issue.invoice_total > 0 && data.actions.verify_balance
          ? '<button type="button" class="secondary" data-issue-balance>Verify balance</button>' : ""}
        <button type="button" class="secondary" data-issue-close>Close</button></div>
      ${data.can_decide && options.length ? `<form id="reconciliation-decision">
        <label>Outcome <select name="outcome" required><option value="">Choose an outcome</option>${options.map(([value, label]) =>
          `<option value="${value}">${value === "open" ? "Reopen" : value === "resolved" ? "Mark resolved" : label}</option>`).join("")}</select></label>
        ${refundIssue ? `<label data-refund-classification hidden>Refund classification <select name="classification" disabled>
          <option value="">Choose a classification</option>${Object.entries(REFUND_CLASSIFICATIONS).map(([value, label]) =>
            `<option value="${value}">${label}</option>`).join("")}</select></label>` : ""}
        <label>Evidence or reason <textarea name="note" maxlength="500" rows="3" required></textarea></label>
        <p class="sub">A decision updates the review status. Use the ticket’s accounting controls for balance corrections.</p>
        <button type="submit">Save decision</button></form>` : ""}`;
    dialog.querySelector("[data-issue-close]").onclick = () => dialog.close();
    for (const [selector, detail] of [["[data-issue-order]", null], ["[data-issue-buyer]", "#order-customer-search"],
                                      ["[data-issue-balance]", "#receivable-review"]]) {
      const action = dialog.querySelector(selector);
      if (action) action.onclick = async () => {
        dialog.close();
        try {
          await openOrder(issue.entity_id, renderReports);
          const field = detail && $(detail);
          if (field) {
            const panel = field.closest("details");
            if (panel) panel.open = true;
            field.scrollIntoView({block: "center"});
            field.focus();
          }
        } catch (error) { toast(error.message, false); }
      };
    }
    const form = dialog.querySelector("form");
    if (form && refundIssue) form.elements.outcome.onchange = () => {
      const visible = form.elements.outcome.value === "resolved";
      dialog.querySelector("[data-refund-classification]").hidden = !visible;
      form.elements.classification.required = visible;
      form.elements.classification.disabled = !visible;
    };
    if (form) form.onsubmit = async event => {
      event.preventDefault();
      const save = form.querySelector("button");
      save.disabled = true;
      try {
        await jpost(`/api/reconciliation/${issue.entity_id}/decision`, {flag: issue.flag, evidence: issue.evidence,
          revision: issue.revision, outcome: form.elements.outcome.value, note: form.elements.note.value,
          refund_classification: form.elements.classification?.disabled === false ? form.elements.classification.value : null});
        dialog.close();
        toast("Reconciliation decision saved.");
        reportState.page = 1;
        await renderReports();
      } catch (error) { toast(error.message, false); }
      finally { save.disabled = false; }
    };
    dialog.showModal();
  });
}

/* ---------- settings ---------- */
const checkoutSettingKeys = ["tax_rate", "tax_delivery", "credit_card_fee_enabled", "credit_card_fee_rate", "tax_credit_card_fee", "wire_service_fee"];
const receiptSettingKeys = ["receipt_mode", "receipt_address", "receipt_queue", "receipt_width", "receipt_drawer", "receipt_cut"];
const ticketSettingKeys = ["ticket_offset_x_mm", "ticket_offset_y_mm", "ticket_logo_height_mm", "ticket_shop_font", "ticket_shop_size",
  "ticket_driver_size"];
const ticketCardSettingKeys = ["ticket_ack_font", "ticket_ack_size", "ticket_message_font", "ticket_message_size", "ticket_message_weight"];
const brandingSettingKeys = ["shop_name", "shop_addr1", "shop_addr2", "shop_phone", "shop_email", "shop_website"];
const smtpSettingKeys = ["smtp_enabled", "smtp_host", "smtp_port", "smtp_security", "smtp_username", "smtp_from_address",
  "smtp_from_name", "smtp_reply_to", "smtp_limit_per_minute", "smtp_limit_per_day"];
const deliverySettingKeys = ["delivery_zip_enabled", "delivery_zip_prices", "delivery_distance_enabled", "delivery_mileage_basis", "delivery_default", "delivery_local_miles",
  "delivery_extra_mile_fee", "delivery_cutoff_miles"];
const storefrontWireSettingKeys = ["storefront_wire_enabled", "storefront_wire_max_miles", "storefront_wire_delivery_fee", "storefront_wire_service_fee"];
const settingChoices = {
  delivery_mileage_basis: [["one_way", "One way (outbound)"], ["round_trip", "Round trip (outbound and return)"]],
  receipt_mode: [["disabled", "Disabled"], ["network", "Network ESC/POS (port 9100)"], ["cups", "CUPS queue on POS host"]],
  receipt_width: [["58", "58 mm"], ["80", "80 mm"]],
  receipt_drawer: [["off", "Off"], ["pin2", "Pin 2"], ["pin5", "Pin 5"]],
};
function settingOptions(choices, current) {
  return choices.map(([value, label]) => `<option value="${esc(value)}" ${current === value ? "selected" : ""}>${esc(label)}</option>`).join("");
}

function ticketCardSettings(byKey) {
  if (!ticketCardSettingKeys.every(key => byKey[key])) return "";
  const select = (label, row) => `<label>${label}<select data-key="${esc(row.key)}">${settingOptions(row.options, row.value)}</select></label>`;
  const card = (part, label, sample) => {
    const size = byKey[`ticket_${part}_size`];
    return `<fieldset data-ticket-card="${part}">
      <legend>${label}</legend>
      <div class="ticket-card-preview" data-card-preview>${sample}</div>
      <div class="ticket-card-controls">
        ${select("Font", byKey[`ticket_${part}_font`])}
        <label>Size (pt)<input type="number" required min="${size.min}" max="${size.max}" step="1"
          data-key="${size.key}" value="${esc(size.value)}"></label>
        ${part === "message" ? select("Weight", byKey.ticket_message_weight) : ""}
      </div>
    </fieldset>`;
  };
  return `<div id="ticket-card-settings">
    <div class="panel-heading"><h4>Card lettering</h4>
      <button type="button" class="secondary" data-script-preset>Use Great Vibes at 18 pt on both cards</button>
    </div>
    <div class="ticket-card-grid">
      ${card("ack", "Acknowledgment card", "The Morgan Family<br>24 Magnolia Lane")}
      ${card("message", "Message card (enclosure)", "Thinking of you today.<br>With love, Sam &amp; Jo")}
    </div>
    <p class="sub">Choose each card’s font and size separately. Long text shrinks to fit. Shop details and the rest of the ticket keep their usual lettering.</p>
  </div>`;
}

function bindTicketCards(byKey) {
  const editor = $("#ticket-card-settings");
  if (!editor) return;
  const field = key => editor.querySelector(`[data-key="${key}"]`);
  function preview() {
    for (const card of editor.querySelectorAll("[data-ticket-card]")) {
      const part = card.dataset.ticketCard;
      const fontKey = `ticket_${part}_font`;
      const font = field(fontKey).value;
      const size = field(`ticket_${part}_size`);
      const sample = card.querySelector("[data-card-preview]");
      sample.style.fontFamily = byKey[fontKey].families[font];
      if (size.validity.valid) sample.style.fontSize = size.value + "pt";
      sample.style.fontWeight = part === "message" ? field("ticket_message_weight").value
        : font === "great_vibes" ? "normal" : "bold";
    }
  }
  editor.addEventListener("input", preview);
  editor.querySelector("[data-script-preset]").onclick = () => {
    field("ticket_ack_font").value = field("ticket_message_font").value = "great_vibes";
    field("ticket_ack_size").value = field("ticket_message_size").value = "18";
    field("ticket_message_weight").value = "normal";
    preview();
  };
  preview();
}

function zipPriceEditor(value, branch = false) {
  return `<fieldset data-zip-editor><legend>ZIP delivery prices</legend>
    <p class="sub">With ZIP pricing on, listed ZIP codes use a flat fee. Enter 0 for free delivery.
    ZIP+4 uses the first five digits. All other addresses use the mileage settings, even if distance pricing is off.
    The delivery area limit still applies.</p>
    <textarea hidden style="display:none" ${branch ? "name" : "data-key"}="delivery_zip_prices">${esc(value)}</textarea>
    <div data-rates></div><button type="button" data-add-rate>Add ZIP code</button></fieldset>`;
}

function bindZipPrices(root) {
  for (const editor of root.querySelectorAll("[data-zip-editor]")) {
    const value = editor.querySelector("textarea"), rows = editor.querySelector("[data-rates]");
    function sync() {
      value.value = Array.from(rows.children, row => {
        const [zip, price] = row.querySelectorAll("input");
        const code = zip.value.trim(), amount = price.value.trim();
        if (!code && !amount) return "";
        return /^[0-9]{5}$/.test(code) && amount ? code + " " + amount : "Incomplete row";
      }).join("\n");
    }
    function add(zip = "", price = "") {
      const row = document.createElement("div");
      row.className = "bar";
      row.innerHTML = '<label>ZIP code <input inputmode="numeric" size="8" placeholder="23181"></label>' +
        '<label>Delivery price ($) <input inputmode="decimal" size="10" placeholder="12.50"></label>' +
        '<button type="button" class="secondary">Remove</button>';
      const inputs = row.querySelectorAll("input");
      inputs[0].value = zip;
      inputs[1].value = price;
      row.oninput = sync;
      row.querySelector("button").onclick = () => { row.remove(); sync(); };
      rows.append(row);
      return inputs[0];
    }
    for (const line of value.value.split("\n").filter(Boolean)) add(...line.split(" "));
    editor.querySelector("[data-add-rate]").onclick = () => add().focus();
  }
}

function settingField(s) {
  if (s.key === "delivery_zip_prices") return zipPriceEditor(s.value);
  if (s.kind === "bool") {
    const checked = ["1", "on", "true", "yes"].includes(s.value.trim().toLowerCase()) ? "checked" : "";
    return `<div class="bar"><label><input type="checkbox" data-key="${esc(s.key)}" data-kind="bool" ${checked}> ${esc(s.label)}</label></div>`;
  }
  const choices = s.options || settingChoices[s.key];
  if (choices) {
    const options = settingOptions(choices, s.value);
    return `<div class="bar"><label><span style="min-width:240px">${esc(s.label)}</span>
      <select data-key="${esc(s.key)}">${options}</select></label></div>`;
  }
  const limits = s.key === "credit_card_fee_rate" ? 'type="number" min="0" max="3" step="0.01"'
    : s.key === "tax_rate" ? 'type="number" min="0" max="100" step="any"'
    : s.key === "wire_service_fee" || deliverySettingKeys.includes(s.key) ? 'type="number" min="0" step="0.01"'
    : s.min != null ? `type="number" min="${esc(s.min)}" max="${esc(s.max)}" step="1"` : "";
  return `<div class="bar"><label><span style="min-width:240px">${esc(s.label)}</span>
    <input ${limits} data-key="${esc(s.key)}" data-kind="${esc(s.kind)}" value="${esc(s.value)}"></label></div>`;
}
async function renderProposalTemplateSettings(selected = "event") {
  const manage = $("#proposal-component-settings");
  if (manage) manage.onclick = () => window.ProposalComponents.manage();
  const section = $("#proposal-template-settings");
  if (!section) return;
  try {
    const {templates, layouts} = await jget("/api/proposal-templates");
    if (!section.isConnected) return;
    section.innerHTML = `<h3>Event contract templates</h3><label class="proposal-field">Event type
      <select id="pt-type">${proposalTemplateOptions(templates, selected)}<option value="">Add an event type</option></select></label>
      <div id="pt-editor"></div><div class="proposal-actions"><button id="pt-save">Save event template</button></div>`;
    const type = $("#pt-type");
    const renderEditor = () => {
      const template = templates[type.value] || {layout: "event"};
      $("#pt-editor").innerHTML = `<div class="proposal-form-grid"><label>Event type name <input id="pt-name" maxlength="80" value="${esc(template.name)}"></label>
        <label>Print layout <select id="pt-layout">${Object.entries(layouts).map(([key, label]) =>
          `<option value="${esc(key)}" ${key === template.layout ? "selected" : ""}>${esc(label)}</option>`).join("")}</select></label></div>
        <div class="proposal-form-grid"><label>Contract heading <input id="pt-heading" maxlength="100" value="${esc(template.heading)}"></label>
        <label>First section name <input id="pt-section" maxlength="80" value="${esc(template.section)}"></label></div>
        <label class="proposal-field" for="pt-intro">Contract introduction<textarea id="pt-intro" rows="3" maxlength="1500">${esc(template.introduction)}</textarea></label>
        ${proposalTermsFields("pt", template)}`;
    };
    type.onchange = renderEditor;
    renderEditor();
    $("#pt-save").onclick = async event => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const result = await jpost("/api/proposal-templates", {type: type.value || null, name: $("#pt-name").value,
          layout: $("#pt-layout").value, heading: $("#pt-heading").value, section: $("#pt-section").value,
          introduction: $("#pt-intro").value, ...proposalTermsValues("pt")});
        if (!result.ok) throw new Error("Sign in again to save the template.");
        toast("Event template saved");
        if (section.isConnected) await renderProposalTemplateSettings(result.type);
      } catch (err) { toast(err.message, false); }
      finally { button.disabled = false; }
    };
  } catch (err) {
    section.textContent = "Could not load event contract templates.";
  }
}
const loginThemeSettingKeys = ["login_theme", "login_theme_hemisphere", "login_theme_holidays"];
const SETTINGS_PANELS = [
  ["shop", "Shop"], ["schedule", "Schedule"], ["notifications", "Notifications"], ["login", "Login screen"], ["designers", "Designers"], ["checkout", "Checkout"], ["payment-types", "Payment types"], ["payment-processing", "Payment processing"], ["printing", "Printing"], ["delivery", "Delivery"],
  ["proposals", "Proposals"], ["connections", "Network & email"], ["reference", "Reference data"],
  ["backup", "Backup & restore"],
  ["website", "Website"],
  ["payment-repairs", "Payment repairs"],
];
let settingsPanel = "shop";

function bindCardPointeSettlement(panel, environment = null) {
  const environmentField = environment ? `<input type="hidden" name="environment" value="${esc(environment)}">`
    : '<label>Environment <select name="environment"><option value="uat">Sandbox / UAT</option><option value="production">Production</option></select></label>';
  panel.innerHTML='<h3>Settlement reconciliation</h3><p>Read-only batch comparison. Settlement does not prove bank funding.</p><form class="bar">'+environmentField+'<label>Processor batch ID <input name="batch_id" inputmode="numeric" pattern="[0-9]{1,12}" maxlength="12" required></label><button>Check batch</button></form><p role="status"></p><div data-results></div>';
  const form=panel.querySelector("form"), status=panel.querySelector('[role="status"]'), results=panel.querySelector("[data-results]");
  form.onsubmit=async e=>{
    e.preventDefault();
    const body=Object.fromEntries(new FormData(form)),button=form.querySelector("button");
    if (environment) body.environment = environment;
    button.disabled=true;results.replaceChildren();status.textContent="Checking settlement batch…";
    try{
      const report=await jpost("/api/settings/cardpointe-settlement/report",body);
      status.textContent=report.transaction_count ? report.matched_count+" matched · "+report.review_count+" require review · Net "+money(report.net_cents/100) : "No transactions returned for this batch.";
      const table=document.createElement("table");
      table.innerHTML="<thead><tr><th>Processor reference</th><th>Amount</th><th>Processor status</th><th>Local record</th><th>Reconciliation</th></tr></thead>";
      const tbody=document.createElement("tbody");
      for(const row of report.rows){
        const tr=document.createElement("tr");
        for(const value of [row.retref,money(row.amount_cents/100),row.processor_status,row.ledger_key||row.local_id||"—",row.match.replaceAll("_"," ")]){
          const td=document.createElement("td");td.textContent=value;tr.append(td);
        }
        tbody.append(tr);
      }
      table.append(tbody);results.append(table);
    }catch(e){status.textContent=e.message;}
    finally{button.disabled=false;}
  };
}

function bindCardPointeFunding(panel, environment = null) {
  const environmentField = environment ? `<input type="hidden" name="environment" value="${esc(environment)}">`
    : '<label>Environment <select name="environment"><option value="uat">Sandbox / UAT</option><option value="production">Production</option></select></label>';
  panel.innerHTML='<h3>Processor funding reconciliation</h3><p>Compare processor-reported funding with a bank deposit total you have independently observed. This report does not connect to your bank.</p><form class="bar">'+environmentField+'<label>Funding date <input name="funding_date" type="date" required></label><label>Observed bank total (optional) <input name="bank" type="number" step="0.01"></label><label>Transaction page <input name="page" type="number" min="1" max="1000" value="1" required></label><button>Check funding</button></form><p role="status"></p><div data-funding-results></div>';
  const form=panel.querySelector("form"), status=panel.querySelector('[role="status"]'), results=panel.querySelector("[data-funding-results]");
  form.onsubmit=async e=>{
    e.preventDefault();
    const fields=Object.fromEntries(new FormData(form)),button=form.querySelector("button");
    const bank=fields.bank===""?null:Math.round(Number(fields.bank)*100);
    button.disabled=true;results.replaceChildren();status.textContent="Checking processor funding…";
    try {
      const report=await jpost("/api/settings/cardpointe-funding/report",{
        environment:environment || fields.environment,funding_date:fields.funding_date,page:Number(fields.page),bank_cents:bank});
      const summary=document.createElement("dl");
      for(const [key,label] of [["netsales_cents","Net sales"],["fee_cents","Fees"],["interchangefee_cents","Interchange"],["servicecharge_cents","Service charges"],["reversal_cents","Reversals"],["adjustment_cents","Adjustments"],["thirdparty_cents","Third-party adjustments"],["otheradjustment_cents","Other adjustments"],["totalfunding_cents","Processor-reported funding"]]){
        const dt=document.createElement("dt"),dd=document.createElement("dd");
        dt.textContent=label;dd.textContent=money(report.summary[key]/100);summary.append(dt,dd);
      }
      if(report.bank_difference_cents!==null){
        const dt=document.createElement("dt"),dd=document.createElement("dd");
        dt.textContent="Observed bank total minus processor total";dd.textContent=money(report.bank_difference_cents/100);summary.append(dt,dd);
      }
      results.append(summary);
      const table=document.createElement("table");
      table.innerHTML="<thead><tr><th>Reference</th><th>Type</th><th>Amount</th><th>Local record</th><th>Match</th></tr></thead>";
      const body=document.createElement("tbody");
      for(const row of report.rows){
        const tr=document.createElement("tr");
        for(const value of [row.retref,row.kind,money(row.amount_cents/100),row.ledger_key||row.local_id||"—",row.match.replaceAll("_"," ")]){
          const td=document.createElement("td");td.textContent=value;tr.append(td);
        }
        body.append(tr);
      }
      table.append(body);results.append(table);
      status.textContent="Transaction page "+report.page+" · "+report.page_size+" rows"+(report.may_have_more?" · Additional pages may exist.":"")+". No ledger changes.";
    }catch(e){status.textContent=e.message;}finally{button.disabled=false;}
  };
}

async function bindCardPointeReview(panel) {
  const endpoint="/api/settings/cardpointe/production/review";
  panel.innerHTML='<h3>Production payment review</h3><p>Review interrupted or approved-but-unposted payments. Inquiry never sends another charge.</p><button type="button" data-reload>Refresh review</button><p role="status"></p><div data-rows></div><h4>Recently recorded payments</h4><p>Check these before collecting again if a payment response was lost.</p><div data-posted></div><h4>Saved checkout retention</h4><p>Review old completed or declined checkout copies for cleanup. Unfinished payments and payment records are kept.</p><label>Keep checkout copies for at least <input type="number" data-retention-days min="90" max="3650" step="1" value="90"> days</label> <button type="button" data-retention-review>Review cleanup</button><p data-retention-status role="status"></p>';
  const status=panel.querySelector('[role="status"]'),target=panel.querySelector("[data-rows]");
  async function refresh(){
    const result=await jget(endpoint);
    target.replaceChildren();
    for(const row of result.attempts){
      const line=document.createElement("div");line.className="bar";
      const label=document.createElement("span");
      label.textContent=row.checkout_key+" · "+row.channel+" · "+money(row.amount_cents/100)+" · "+row.status;
      line.append(label);
      if(["sending","uncertain","review"].includes(row.status)){
        const button=document.createElement("button");button.type="button";button.textContent="Verify original payment";
        button.onclick=async()=>{button.disabled=true;try{
          const checked=await jpost(endpoint+"/"+encodeURIComponent(row.id)+"/inquire",{});
          await refresh();reloadRegister();status.textContent="Verified status: "+checked.status+". No additional charge sent.";
        }catch(error){status.textContent=error.message;}finally{button.disabled=false;}};
        line.append(button);
      }
      target.append(line);
    }
    for(const row of result.refunds){
      const line=document.createElement("p");
      line.textContent="Refund "+row.request_key+" · "+row.channel+" · "+money(row.amount_cents/100)+" · "+row.status;
      if(row.channel==='account-void'){
        const button=document.createElement('button');button.type='button';button.textContent='Verify full account void';
        button.onclick=async()=>{button.disabled=true;try{
          await jpost('/api/settings/cardpointe/production/account-void/recover',{request_key:row.request_key});
          await refresh();status.textContent='Full account void verified and recorded.';
        }catch(error){status.textContent=error.message;}finally{button.disabled=false;}};
        line.append(' ',button);
      }
      target.append(line);
    }
    if(!result.attempts.length&&!result.refunds.length)target.textContent="No unresolved production payment or refund records.";
    const posted=panel.querySelector('[data-posted]');posted.replaceChildren();
    for(const row of result.recent_posted || []){
      const line=document.createElement('p');
      line.textContent=row.checkout_key+' · '+money(row.amount_cents/100)+' · '+row.updated_at+' · '+row.ledger_key;
      if(Number.isSafeInteger(row.entity_id) && row.entity_id>0){
        const link=document.createElement('button');link.type='button';link.textContent='Open order';
        link.onclick=()=>openOrder(row.entity_id);line.append(' ',link);
      }
      for(const invoice of row.invoices || []){
        if(!Number.isSafeInteger(invoice.entity_id) || invoice.entity_id<=0)continue;
        const link=document.createElement('button');link.type='button';
        link.textContent='Open invoice '+(invoice.increment_id || invoice.entity_id);
        link.onclick=()=>openOrder(invoice.entity_id);line.append(' ',link);
      }
      posted.append(line);
    }
    if(!(result.recent_posted || []).length)posted.textContent='No recent recorded CardPointe payments.';
  }
  const reloadRegister=bindTransactionRegister(panel,()=>refresh().catch(e=>status.textContent=e.message));
  panel.querySelector("[data-reload]").onclick=()=>{reloadRegister();refresh().catch(e=>status.textContent=e.message);};
  const retention=panel.querySelector("[data-retention-review]"),retentionStatus=panel.querySelector("[data-retention-status]");
  retention.onclick=async()=>{
    const days=Number(panel.querySelector("[data-retention-days]").value);
    if(!Number.isSafeInteger(days)||days<90||days>3650){retentionStatus.textContent="Choose a period from 90 to 3650 days.";return;}
    retention.disabled=true;retentionStatus.textContent="Reviewing saved checkout copies…";
    try{
      const plan=await jpost("/api/settings/cardpointe/production/recovery-retention/preview",{days});
      if(!plan.count){retentionStatus.textContent="No checkout copies are eligible for cleanup.";return;}
      if(!confirm(`Delete ${plan.count} saved checkout copies older than ${plan.cutoff}? Payment records and unfinished payments will be kept. These copies cannot be used to restore the checkout afterward.`)){
        retentionStatus.textContent="Cleanup cancelled.";return;
      }
      const result=await jpost("/api/settings/cardpointe/production/recovery-retention/apply",{days,review_hash:plan.review_hash});
      retentionStatus.textContent=`Deleted ${result.count} saved checkout copies. Payment records were kept.`;
    }catch(error){retentionStatus.textContent=error.message;}finally{retention.disabled=false;}
  };
  try{await refresh();}catch(e){status.textContent=e.message;}
}

function bindTransactionRegister(panel, refreshReview) {
  const box=document.createElement("details");
  box.className="panel";
  box.innerHTML=`<summary><strong>CardPointe transaction register</strong></summary>
    <p class="sub">Production activity recorded by this POS, including declined payments, refunds and voids. Check CardPointe if a payment is missing. A quote alone does not confirm the outcome. To find a saved draft from an older warning, search with only the full checkout reference and amount.</p>
    <form class="bar" autocomplete="off">
      <label>Reference or order <input type="search" name="reference" maxlength="128" placeholder="Checkout, processor or order"></label>
      <label>Amount ($) <input type="number" name="amount" min="0" max="9999999.99" step="0.01" placeholder="0.00"></label>
      <label>Business date <input type="date" name="day"></label>
      <label>Employee <input type="search" name="employee" maxlength="128" placeholder="Name or ID"></label>
      <label>Outcome <select name="status">
        <option value="">All activity</option><option value="attention">Needs attention</option>
        <option value="interrupted">Interrupted, including recovered</option>
        <option value="posted">Posted</option><option value="approved">Approved, awaiting posting</option>
        <option value="declined">Declined</option><option value="not_sent">Stopped before authorization</option>
        <option value="not_processed">Not processed · admin confirmed</option>
        <option value="quoted">Quote only</option><option value="pending">Reserved</option>
        <option value="sending">Sending</option><option value="uncertain">Uncertain</option>
        <option value="review">Review</option><option value="verified">Reversal verified</option>
      </select></label>
      <button type="submit">Search register</button><button type="reset">Clear filters</button>
    </form>
    <p role="status"></p><div class="table-scroll"></div>
    <div class="bar"><button type="button" data-back disabled>Previous</button>
      <span data-page></span><button type="button" data-next disabled>Next</button></div>`;
  panel.querySelector("h3").after(box);
  const form=box.querySelector("form"), output=box.querySelector(".table-scroll"), message=box.querySelector('[role="status"]');
  const back=box.querySelector("[data-back]"), next=box.querySelector("[data-next]"), label=box.querySelector("[data-page]");
  const outcomes={approved:"Approved · recover checkout",posted:"Posted",sending:"Sending",uncertain:"Uncertain",
    pending:"Reserved",review:"Needs review",declined:"Declined",verified:"Verified · not posted",
    not_processed:"Not processed · admin confirmed",not_sent:"Stopped before authorization",quoted:"Quote only · no attempt recorded"};
  let page=1, filters="", sequence=0;
  function resolutionButton(row){
    const button=document.createElement("button");
    button.type="button";
    button.textContent="Resolve as Not Processed";
    button.onclick=()=>{
      const dialog=document.createElement("dialog");
      dialog.setAttribute("aria-label","Resolve as Not Processed");
      dialog.style.maxWidth="min(32rem, 95vw)";
      dialog.innerHTML=`<form autocomplete="off">
        <h3>Resolve as Not Processed</h3>
        <p data-checkout></p><p data-info class="sub"></p>
        <p>This permanently closes the original payment reference and releases any stock hold. The order stays unpaid. No charge, refund or void will be sent.</p>
        <p><label>Verification source <select name="verified_by" required>
          <option value="">Choose verification</option><option>CardPointe support</option>
          <option>Merchant support</option><option>Processor transaction report</option>
        </select></label></p>
        <p><label>Reason <select name="reason" required>
          <option value="">Choose reason</option><option>Interrupted checkout</option>
          <option>Authorization never received</option><option>Terminal communication failure</option>
        </select></label></p>
        <label><input type="checkbox" required name="confirmed"> I verified with the processor that this payment has no approval, pending authorization or charge.</label>
        <p role="alert"></p>
        <div class="bar"><button type="button">Cancel</button><button type="submit">Confirm resolution</button></div>
      </form>`;
      dialog.querySelector("[data-checkout]").textContent=money(row.amount_cents/100)+" · "+row.time+" · "+row.checkout_key;
      dialog.querySelector("[data-info]").textContent=row.status==="draft"
        ?"Saved draft only. The amount was entered by you. The time is the last draft update."
        :[outcomes[row.status],row.employee,row.location,row.register_name,row.attempt_id].filter(Boolean).join(" · ");
      const review=dialog.querySelector("form"), cancel=review.querySelector('[type="button"]');
      const submit=review.querySelector('[type="submit"]'), warning=review.querySelector('[role="alert"]');
      cancel.onclick=()=>dialog.close();
      dialog.oncancel=event=>{if(submit.disabled)event.preventDefault();};
      dialog.onclose=()=>dialog.remove();
      review.onsubmit=async event=>{
        event.preventDefault();
        if(submit.disabled || !review.reportValidity())return;
        const body={checkout_key:row.checkout_key,attempt_id:row.attempt_id,status:row.status,
          updated_at:row.updated_at,amount_cents:row.amount_cents,verified_by:review.elements.verified_by.value,
          reason:review.elements.reason.value,confirmed:review.elements.confirmed.checked};
        for(const control of review.elements)control.disabled=true;
        warning.textContent="Checking the original reference…";
        try{
          const result=await jpost("/api/settings/cardpointe/production/resolve-not-processed",body);
          if(result?.status!=="not_processed" || result.checkout_key!==row.checkout_key)
            throw new Error("Resolution could not be confirmed. Refresh the register before continuing.");
          dialog.close();
          await load(page,"Resolved "+row.checkout_key+" as not processed. Review the balance before starting a fresh payment. ");
          await refreshReview();
        }catch(error){
          warning.textContent=error.message;
          for(const control of review.elements)control.disabled=false;
          review.elements.confirmed.checked=false;
        }
      };
      document.body.append(dialog);
      dialog.showModal();
    };
    return button;
  }
  function render(row,tbody){
    const tr=tbody.insertRow();
    const cell=value=>{const td=tr.insertCell();td.textContent=value;return td;};
    const channel={order:"Take Order",register:"Retail Register",collection:"House account"}[row.channel] || row.channel;
    cell(row.time);
    cell(channel+" · "+row.operation);
    cell(money(row.amount_cents/100));
    const outcome=cell(outcomes[row.status] || row.status);
    if(row.interrupted_at && ["posted","declined","approved"].includes(row.status))
      outcome.append(document.createElement("br"),"Previously interrupted");
    cell([row.employee || "ID "+row.actor,row.location,row.register_name].filter(Boolean).join(" · "));
    const refs=cell(row.reference);
    refs.style.overflowWrap="anywhere";
    const details=document.createElement("details");
    details.innerHTML="<summary>Processor details</summary>";
    for(const [name,value] of [["Original checkout",row.reference!==row.checkout_key && row.checkout_key],
      ["Original processor order ID",row.attempt_id],["Refund order ID",row.operation==="refund" && row.id],
      ["Retrieval reference",row.retrieval_ref],
      ["Original ledger",row.ledger_key],["Updated",row.updated],["Previous status",row.original_status],
      ["Resolved by",row.admin_name],["Resolution time",row.resolved],["Verification",row.verified_by],
      ["Reason",row.reason],["Amount source",row.original_status==="draft" && "Entered by administrator"]]){
      if(!value)continue;
      const line=document.createElement("div");line.textContent=name+" · "+value;details.append(line);
    }
    refs.append(details);
    const actions=cell("");
    if(row.entity_id && row.order_number){
      const open=document.createElement("button");open.type="button";open.textContent="Order #"+row.order_number;
      open.onclick=()=>openOrder(row.entity_id);actions.append(open);
    }
    if(row.operation==="payment" && ["sending","uncertain","review"].includes(row.status)){
      const verify=document.createElement("button");verify.type="button";verify.textContent="Verify original payment";
      verify.onclick=async()=>{
        const current=sequence;
        verify.disabled=true;
        message.textContent="Checking the original payment without sending a charge…";
        try{
          const result=await jpost("/api/settings/cardpointe/production/review/"+encodeURIComponent(row.id)+"/inquire",{});
          if(current===sequence)await load(page,"Inquiry for "+row.reference+" · "+(outcomes[result.status]||result.status)+". No new charge sent. ");
          await refreshReview();
        }catch(error){if(current===sequence)message.textContent=error.message;}
        finally{verify.disabled=false;}
      };
      actions.append(verify);
    }
    if(row.can_resolve)actions.append(resolutionButton(row));
  }
  async function load(number, notice=""){
    const current=++sequence;
    back.disabled=next.disabled=true;
    output.replaceChildren();label.textContent="";message.textContent=notice+"Loading activity…";
    try{
      const report=await jget("/api/settings/cardpointe/production/register?page="+number+"&"+filters);
      if(current!==sequence)return;
      page=report.page;
      message.textContent=notice+(report.rows.length?"Activity shown in "+report.zone+".":"No matching POS records. Confirm missing payments with CardPointe before collecting again.");
      if(report.draft){
        message.textContent=notice+"Saved draft found for "+report.draft.checkout_key+". No processor attempt recorded. Verify the amount independently.";
        output.append(resolutionButton(report.draft));
      }
      if(report.rows.length){
        const table=document.createElement("table");table.className="grid";table.style.minWidth="62rem";
        table.innerHTML="<thead><tr><th>Time</th><th>Source</th><th>Amount</th><th>Outcome</th><th>Employee / register</th><th>Reference</th><th>Review</th></tr></thead>";
        const tbody=table.createTBody();
        report.rows.forEach(row=>render(row,tbody));
        output.append(table);
      }
      label.textContent="Page "+page;back.disabled=page<=1;next.disabled=!report.more;
    }catch(error){if(current===sequence)message.textContent=notice+error.message;}
  }
  form.onsubmit=event=>{event.preventDefault();filters=new URLSearchParams(new FormData(form)).toString();load(1);};
  form.onreset=()=>{filters="";load(1);};
  back.onclick=()=>load(page-1);next.onclick=()=>load(page+1);
  box.ontoggle=()=>{if(box.open)load(page);};
  return ()=>{if(box.open)load(page);};
}

async function bindCardPointeTerminal(panel,environment="uat") {
  const endpoint="/api/settings/cardpointe-terminal", query="?environment="+environment;
  const label = environment === 'uat' ? 'Sandbox / UAT' : 'Production';
  panel.innerHTML='<h3>Integrated payment terminals ('+label+')</h3><p role="status">Loading terminal configuration…</p><div data-terminals></div>';
  const status=panel.querySelector('[role="status"]'), target=panel.querySelector('[data-terminals]');
  async function refresh() {
    const config=await jget(endpoint+query);
    panel.querySelector("h3").textContent="Integrated payment terminals ("+label+")";
    target.innerHTML=`<p>Configuration and connectivity tests do not charge cards.</p>
      <form autocomplete="off"><label>Terminal merchant ID <input name="merchant_id" required maxlength="32" value="${esc(config.merchant_id)}"></label>
      <label>Terminal API key <input name="api_key" type="password" autocomplete="new-password" maxlength="1024" ${config.configured?"":"required"}></label>
      <p class="sub">Leave the key blank to keep the saved key for the same merchant.</p>
      <div data-registers></div><button type="submit">Save terminal settings</button>
      <button type="button" data-discover ${config.configured?"":"disabled"}>Discover terminals</button><p data-devices></p></form>`;
    const form=target.querySelector("form"), rows=form.querySelector("[data-registers]");
    for (const reg of config.available_registers) {
      const row=document.createElement("div");row.className="bar";
      const label=document.createElement("label");label.textContent=reg.name+" (location "+reg.location_id+") ";
      const input=document.createElement("input");input.name="register-"+reg.id;input.maxLength=40;
      input.placeholder="Terminal HSN";input.value=config.registers[String(reg.id)]||"";
      label.append(input);row.append(label);
      const test=document.createElement("button");test.type="button";test.textContent="Test saved terminal";
      test.disabled=!config.registers[String(reg.id)];
      test.onclick=()=>perform(async()=>{await jpost(endpoint+"/"+reg.id+"/test"+query,{});status.textContent="Terminal session verified and released. No payment charged.";});
      row.append(test);rows.append(row);
    }
    async function perform(action) {
      const controls=[...form.elements], original=controls.map(el=>el.disabled);
      controls.forEach(el=>el.disabled=true);
      try {await action();}catch(e){status.textContent=e.message;}
      finally {controls.forEach((el,i)=>el.disabled=original[i]);}
    }
    form.onsubmit=e=>{
      e.preventDefault();
      const values=Object.fromEntries(new FormData(form)), registers={};
      for(const reg of config.available_registers) {
        const value=values["register-"+reg.id]?.trim();if(value)registers[String(reg.id)]=value;
      }
      const body={merchant_id:values.merchant_id.trim(),api_key:values.api_key,registers};
      perform(async()=>{try{await jpost(endpoint+query,body,"PUT");await refresh();status.textContent="Terminal settings saved.";}finally{body.api_key="";form.elements.api_key.value="";}});
    };
    form.querySelector("[data-discover]").onclick=()=>perform(async()=>{
      const result=await jpost(endpoint+"/discover"+query,{});
      form.querySelector("[data-devices]").textContent=result.terminals.length?"Merchant devices: "+result.terminals.join(", "):"No devices returned.";
      status.textContent="Discovery completed.";
    });
    status.textContent="";
  }
  try{await refresh();}catch(e){status.textContent=e.message;}
}

async function bindCardPointeSettings(panel) {
  const endpoint = "/api/settings/cardpointe";
  const status = panel.querySelector('[role="status"]');
  const target = panel.querySelector("[data-cardpointe-config]");
  const environmentName = environment => environment === "uat" ? "Sandbox" : "Production";
  function report(local, message) {
    local.textContent = message;
    const view = local.closest('[data-cardpointe-environment]');
    if (!view || !view.hidden) status.textContent = message;
  }
  try {
    let config = await jget(endpoint), modeBusy = false, modeVersion = 0, activationBusy = false, activationVersion = 0,
      posBusy = false, posVersion = 0;
    target.innerHTML = `<section><h3>CardPointe environment</h3><label>Environment <select data-cardpointe-mode><option value="uat" ${config.environment === 'uat' ? 'selected' : ''}>Sandbox</option><option value="production" ${config.environment === 'production' ? 'selected' : ''}>Production</option></select></label><p data-current-mode></p><p data-view-mode hidden></p><p class="sub">Choose an environment to view its settings. Saving or testing credentials does not change checkout.</p><button type="button" data-save-mode></button><p class="sub" data-mode-requirements hidden></p><p role="status" data-mode-status></p></section>` + ["uat", "production"].map(env => {
      const data = config.environments[env];
      return `<div data-cardpointe-environment="${env}" hidden><section><h3>Gateway credentials</h3><form data-env="${env}" autocomplete="off"><h4 data-credential-heading></h4>
        <div class="bar"><label>API server URL or gateway site <input name="site" required maxlength="256" placeholder="${env === "uat" ? "fts-uat" : "fts"}.cardconnect.com" value="${esc(data.site)}"></label>
        <label>Merchant ID <input name="merchant_id" required maxlength="32" value="${esc(data.merchant_id)}"></label>
        <label>API username <input name="username" required maxlength="1024" value="${esc(data.username)}"></label>
        <label>API password <input name="password" type="password" autocomplete="new-password" maxlength="1024"></label></div>
        <p class="sub">Enter your assigned site, hostname or HTTPS API URL. Connection tests use the saved credentials for this environment and do not charge a card.</p>
        <p class="sub" data-password-help></p><div class="bar">
        <button type="submit">Save credentials</button><button type="button" data-test>Test saved credentials</button><button type="button" data-remove class="secondary">Remove credentials</button></div>
        <p role="status" data-credential-status></p></form></section><div data-environment-tools></div></div>`;
    }).join("");
    const modeSelect = target.querySelector('[data-cardpointe-mode]');
    const modeButton = target.querySelector('[data-save-mode]');
    const modeStatus = target.querySelector('[data-mode-status]');
    const views = new Map([...target.querySelectorAll('[data-cardpointe-environment]')].map(element => [
      element.dataset.cardpointeEnvironment, {element, tools:element.querySelector('[data-environment-tools]'), loaded:false, sandboxStale:false}
    ]));
    function updateMode() {
      const selected = modeSelect.value, name = environmentName(selected), active = environmentName(config.environment);
      const pending = selected !== config.environment, notice = target.querySelector('[data-view-mode]');
      target.querySelector('[data-current-mode]').textContent = 'Active checkout environment: ' + active + '.';
      notice.textContent = pending ? 'Showing ' + name + ' settings. ' + active + ' is still active for checkout.' : '';
      notice.hidden = !pending;
      modeSelect.disabled = modeBusy || activationBusy || posBusy;
      modeButton.textContent = 'Use ' + name + ' for checkout';
      modeButton.disabled = modeBusy || activationBusy || posBusy || !pending || (selected === 'uat' && !config.sandbox_ledger_available);
      const requirements = target.querySelector('[data-mode-requirements]');
      requirements.textContent = selected === 'uat' && !config.sandbox_ledger_available
        ? 'Sandbox checkout is not available on this deployment. You can still save and test its credentials.'
        : !pending ? '' : selected === 'production' ? 'Refund and remove sandbox orders before switching to Production.'
        : 'Save Sandbox credentials before using Sandbox for checkout.';
      requirements.hidden = !requirements.textContent;
      const sandbox = views.get('uat');
      updateActivation();
      updatePosCheckout();
      if (sandbox.testForm) {
        sandbox.testForm.querySelector('button').disabled = config.environment !== 'uat' || sandbox.creatingTestAccount;
        sandbox.testAccountNotice.hidden = config.environment === 'uat';
      }
    }
    function updateActivation() {
      const view = views.get('production');
      if (!view.activation) return;
      const state = config.storefront_activation, credentials = config.environments.production;
      const identity = credentials.merchant_id + ':' + credentials.site;
      const approval = view.activation.querySelector('[data-website-merchant-approved]');
      if (view.activationIdentity !== identity) {
        approval.checked = false;
        view.activationIdentity = identity;
        view.activation.querySelector('[data-website-activation-status]').textContent = '';
      }
      const active = Boolean(state?.enabled), production = config.environment === 'production';
      view.activation.querySelector('[data-website-activation-summary]').textContent = active
        ? production ? 'Live website payments are enabled.' : 'Website activation is saved. Checkout currently uses Sandbox.'
        : !state ? 'Website activation status is unavailable. Reload Settings before activating.'
        : !production ? 'Use Production for checkout before enabling live website payments.'
        : state.reason || 'Live website payments are disabled.';
      view.activation.querySelector('[data-website-activation-identity]').textContent = credentials.configured
        ? 'Merchant ' + credentials.merchant_id + ' · ' + credentials.site + '.cardconnect.com'
        : 'Save the production gateway credentials first.';
      const busy = activationBusy || posBusy || modeBusy || view.credentialsBusy;
      view.activation.querySelector('[data-website-approval]').hidden = active;
      approval.disabled = busy || !production || !state?.activation_available;
      const enable = view.activation.querySelector('[data-enable-website-payments]');
      enable.hidden = active;
      enable.disabled = busy || !production || !state?.activation_available || !approval.checked;
      const disable = view.activation.querySelector('[data-disable-website-payments]');
      disable.hidden = !active;
      disable.disabled = busy;
    }
    async function changeWebsiteActivation(enabled) {
      const view = views.get('production'), localStatus = view.activation.querySelector('[data-website-activation-status]');
      if (activationBusy || posBusy || modeBusy || view.credentialsBusy) return;
      const approved = view.activation.querySelector('[data-website-merchant-approved]').checked;
      if (enabled && (!approved || config.environment !== 'production' || !config.storefront_activation?.activation_available)) return;
      const credentials = config.environments.production;
      const body = {enabled, merchant_approved:enabled && approved, merchant_id:credentials.merchant_id,
        site:credentials.site, confirmation:enabled ? 'ACTIVATE WEBSITE' : ''};
      activationBusy = true;
      view.refreshCredentialControls?.();
      updateMode();
      report(localStatus, enabled ? 'Verifying saved production credentials and enabling website payments…' : 'Disabling new website payments…');
      try {
        const result = await jpost('/api/settings/cardpointe-storefront-activation', body, 'PUT');
        config.storefront_activation = result;
        activationVersion++;
        view.activation.querySelector('[data-website-merchant-approved]').checked = false;
        report(localStatus, enabled ? 'Live website payments enabled. No payment was charged by activation.'
          : 'New website payments disabled. Existing payments remain available for review and refunds.');
      } catch (error) {
        report(localStatus, error.message);
      } finally {
        activationBusy = false;
        view.refreshCredentialControls?.();
        updateMode();
      }
    }
    function updatePosCheckout() {
      for (const [environment, view] of views) {
        if (!view.posCheckout) continue;
        const section = view.posCheckout, credentials = config.environments[environment];
        const state = config.pos_checkout?.environment === environment ? config.pos_checkout : null;
        const active = config.environment === environment;
        const choice = section.querySelector('[data-pos-checkout-enabled]');
        const approval = section.querySelector('[data-pos-merchant-approved]');
        const identity = credentials.merchant_id + ':' + credentials.site;
        if (view.posIdentity !== identity || view.posSavedState !== state) {
          choice.checked = Boolean(state?.stored_enabled ?? state?.enabled);
          approval.checked = false;
          view.posIdentity = identity;
          view.posSavedState = state;
        }
        const stored = Boolean(state?.stored_enabled ?? state?.enabled);
        const busy = posBusy || activationBusy || modeBusy || view.credentialsBusy;
        choice.disabled = busy || !active || !state || (!state.activation_available && !stored);
        section.querySelector('[data-pos-checkout-summary]').textContent = !active
          ? 'Use ' + environmentName(environment) + ' for checkout to manage this option.'
          : !state ? 'POS checkout status is unavailable. Reload Settings before changing this option.'
          : state.enabled ? 'CardPointe is available in Take Order and Register. Staff can also record a payment from an existing terminal.'
          : stored ? state.reason || 'CardPointe is selected, but is currently unavailable for POS checkout.'
          : 'CardPointe is not offered at POS checkout. Staff can record payments taken on an existing terminal.';
        section.querySelector('[data-pos-checkout-identity]').textContent = credentials.configured
          ? 'Merchant ' + credentials.merchant_id + ' · ' + credentials.site + '.cardconnect.com'
          : 'Save the ' + environmentName(environment) + ' gateway credentials first.';
        const needsApproval = environment === 'production' && choice.checked && !state?.merchant_approved;
        section.querySelector('[data-pos-approval]').hidden = !needsApproval;
        approval.disabled = busy || !active || !state?.activation_available;
        section.querySelector('[data-save-pos-checkout]').disabled = busy || !active || !state
          || choice.checked === stored || (choice.checked && (!state.activation_available || (needsApproval && !approval.checked)));
      }
    }
    async function changePosCheckout(environment) {
      const view = views.get(environment), section = view.posCheckout;
      const state = config.pos_checkout, enabled = section.querySelector('[data-pos-checkout-enabled]').checked;
      const approved = Boolean(state?.merchant_approved || section.querySelector('[data-pos-merchant-approved]').checked);
      if (posBusy || activationBusy || modeBusy || view.credentialsBusy || config.environment !== environment
          || state?.environment !== environment || enabled === Boolean(state.stored_enabled ?? state.enabled)
          || (enabled && (!state.activation_available || (environment === 'production' && !approved)))) return;
      const credentials = config.environments[environment], localStatus = section.querySelector('[data-pos-checkout-status]');
      const body = {environment,enabled,merchant_approved:enabled && environment === 'production' && approved,
        merchant_id:credentials.merchant_id,site:credentials.site,confirmation:enabled && environment === 'production' ? 'ACTIVATE POS' : ''};
      posBusy = true;
      view.refreshCredentialControls?.();
      updateMode();
      report(localStatus, enabled && environment === 'production' ? 'Verifying saved production credentials and enabling CardPointe at POS checkout…' : 'Saving the POS checkout option…');
      try {
        config.pos_checkout = await jpost('/api/settings/cardpointe-pos-checkout', body, 'PUT');
        posVersion++;
        if (environment === 'uat') {view.sandboxStale = true;refreshVisibleSandbox();}
        report(localStatus, enabled ? 'CardPointe is now offered during POS checkout. Existing terminal payments remain available. No payment was charged.'
          : 'CardPointe removed from new POS checkouts. Existing payments remain available for review and refunds.');
      } catch (error) {
        report(localStatus, error.message);
      } finally {
        posBusy = false;
        view.refreshCredentialControls?.();
        updateMode();
      }
    }
    function toolSection(view, name) {
      const section = document.createElement('section');
      section.dataset.cardpointeTool = name;
      view.tools.append(section);
      return section;
    }
    function refreshVisibleSandbox() {
      const view = views.get('uat');
      if (view.loaded && view.sandboxStale && !view.element.hidden) {
        view.sandboxStale = false;
        POSCardPointeSandbox.bind(view.sandbox, {get:jget,post:jpost});
      }
    }
    function loadTools(environment) {
      const view = views.get(environment);
      if (view.loaded) { refreshVisibleSandbox(); return; }
      view.loaded = true;
      if (environment === 'uat') {
        view.sandbox = toolSection(view, 'sandbox');
        POSCardPointeSandbox.bind(view.sandbox, {get:jget,post:jpost});
        view.sandboxStale = false;
        const accounts = toolSection(view, 'test-accounts');
        accounts.innerHTML = '<h3>Sandbox test accounts</h3><p>Create a new synthetic account for house-account payment tests. Existing customers cannot be designated as test accounts.</p><p class="sub" data-test-account-mode>Use Sandbox for checkout to create test accounts.</p><form><label>Test account name <input name="label" required maxlength="60"></label><button type="submit">Create test account</button></form><p role="status"></p><ul></ul>';
        const form = view.testForm = accounts.querySelector('form'), localStatus = accounts.querySelector('[role="status"]');
        view.testAccountNotice = accounts.querySelector('[data-test-account-mode]');
        async function loadAccounts() {
          const result = await jget(endpoint + '/test-accounts'), list = accounts.querySelector('ul');
          list.replaceChildren();
          for (const account of result.accounts) {const item=document.createElement('li');item.textContent=account.name;list.append(item);}
        }
        form.onsubmit = async event => {
          event.preventDefault();view.creatingTestAccount = true;updateMode();
          try {await jpost(endpoint+'/test-accounts',{label:form.elements.label.value});form.reset();await loadAccounts();report(localStatus,'Sandbox test account created.');}
          catch (error) {report(localStatus,error.message);}
          finally {view.creatingTestAccount = false;updateMode();}
        };
        loadAccounts().catch(()=>{localStatus.textContent='Could not load sandbox test accounts.';});
      } else {
        view.activation = toolSection(view, 'activation');
        view.activation.innerHTML = `<h3>Production activation</h3><p data-website-activation-summary></p>
          <p class="sub" data-website-activation-identity></p>
          <p>Enable live card payments for website checkout. Activation verifies the saved gateway credentials without charging a card.</p>
          <label data-website-approval><input type="checkbox" data-website-merchant-approved> I confirm Fiserv has approved this merchant for live online Gateway API payments.</label>
          <div class="bar"><button type="button" data-enable-website-payments disabled>Enable live website payments</button>
            <button type="button" data-disable-website-payments hidden>Disable new website payments</button></div>
          <p class="sub">Store POS checkout has its own option below. Disabling website payments keeps existing payments available for review and refunds.</p>
          <p role="status" data-website-activation-status></p>`;
        view.activation.querySelector('[data-website-merchant-approved]').onchange = updateActivation;
        view.activation.querySelector('[data-enable-website-payments]').onclick = () => changeWebsiteActivation(true);
        view.activation.querySelector('[data-disable-website-payments]').onclick = () => changeWebsiteActivation(false);
      }
      view.posCheckout = toolSection(view, 'pos-checkout');
      view.posCheckout.innerHTML = `<h3>Store POS checkout</h3>
        <label><input type="checkbox" data-pos-checkout-enabled> Offer CardPointe during POS checkout</label>
        <p data-pos-checkout-summary></p><p class="sub" data-pos-checkout-identity></p>
        <p class="sub">When selected, Take Order and Register offer CardPointe secure card entry alongside payments taken on your existing terminal. Website checkout is controlled separately. ${environment === 'uat' ? 'CardPointe uses test cards in Sandbox.' : 'Enabling this option verifies the saved credentials without charging a card.'}</p>
        <label data-pos-approval hidden><input type="checkbox" data-pos-merchant-approved> I confirm Fiserv has approved this merchant for staff-entered Gateway API card payments.</label>
        <button type="button" data-save-pos-checkout disabled>Save POS checkout option</button><p role="status" data-pos-checkout-status></p>`;
      view.posCheckout.querySelector('[data-pos-checkout-enabled]').onchange = updatePosCheckout;
      view.posCheckout.querySelector('[data-pos-merchant-approved]').onchange = updatePosCheckout;
      view.posCheckout.querySelector('[data-save-pos-checkout]').onclick = () => changePosCheckout(environment);
      bindCardPointeTerminal(toolSection(view, 'terminal'), environment);
      bindCardPointeSettlement(toolSection(view, 'settlement'), environment);
      bindCardPointeFunding(toolSection(view, 'funding'), environment);
      if (environment === 'production') bindCardPointeReview(toolSection(view, 'review'));
    }
    function showEnvironment() {
      for (const [environment, view] of views) view.element.hidden = environment !== modeSelect.value;
      loadTools(modeSelect.value);
      updateMode();
    }
    target.querySelectorAll("form[data-env]").forEach(form => {
      const env = form.dataset.env, label = environmentName(env);
      const localStatus = form.querySelector('[data-credential-status]');
      let saved = config.environments[env], busy = false;
      function showSaved(data, replaceFields = false) {
        saved = data;
        form.querySelector('[data-credential-heading]').textContent = label + ' — ' + (saved.configured ? 'Configured' : 'Not configured');
        form.elements.password.required = !saved.configured;
        form.querySelector('[data-password-help]').textContent = saved.configured
          ? 'Leave the password blank to keep the saved password for the same server, merchant ID and API username.'
          : 'Enter the API password supplied for this environment.';
        if (replaceFields) for (const field of ['site', 'merchant_id', 'username']) form.elements[field].value = saved[field] || '';
      }
      function setBusy(value) {
        busy = value;
        views.get(env).credentialsBusy = value;
        const locked = value || (env === 'production' && activationBusy) || (posBusy && config.environment === env);
        for (const control of form.elements) control.disabled = locked;
        if (!locked) {
          form.querySelector('[data-test]').disabled = !saved.configured;
          form.querySelector('[data-remove]').disabled = !saved.configured;
        }
        updateActivation();
        updatePosCheckout();
      }
      views.get(env).refreshCredentialControls = () => setBusy(busy);
      showSaved(saved);
      setBusy(false);
      async function action(method, body) {
        if (busy || (env === 'production' && activationBusy) || (posBusy && config.environment === env)) return;
        setBusy(true);
        report(localStatus, (method === 'DELETE' ? 'Removing ' : 'Saving ') + label + ' credentials…');
        try {
          await jpost(endpoint + "/" + env, body, method);
          showSaved(method === 'DELETE' ? {configured:false,site:'',merchant_id:'',username:''}
            : {configured:true,site:body.site,merchant_id:body.merchant_id,username:body.username}, method === 'DELETE');
          let refreshed = true;
          try {
            const version = modeVersion, approvalVersion = activationVersion, posApprovalVersion = posVersion, latest = await jget(endpoint);
            if (version !== modeVersion) latest.environment = config.environment;
            for (const other of ['uat', 'production']) {
              if (other !== env) latest.environments[other] = config.environments[other];
            }
            if (env !== 'production' || approvalVersion !== activationVersion) latest.storefront_activation = config.storefront_activation;
            if (env !== config.environment || version !== modeVersion || posApprovalVersion !== posVersion) latest.pos_checkout = config.pos_checkout;
            config = latest;
            // Update only the saved form; switching views keeps independent drafts and tool state.
            showSaved(config.environments[env], true);
            updateMode();
          } catch (_) {
            refreshed = false;
            if (env === 'production') config.storefront_activation = undefined;
            if (env === config.environment) config.pos_checkout = undefined;
          }
          if (env === 'uat') {views.get('uat').sandboxStale = true;refreshVisibleSandbox();}
          report(localStatus, label + (method === 'DELETE' ? ' credentials removed.' : ' credentials saved. No payment was sent.')
            + (refreshed ? '' : ' Reload settings to confirm the saved details.'));
        } catch (err) { report(localStatus, err.message); }
        finally {
          if (Object.hasOwn(body, 'password')) body.password = '';
          form.elements.password.value = '';
          setBusy(false);
        }
      }
      form.onsubmit = event => {event.preventDefault();return action("PUT", Object.fromEntries(new FormData(form)));};
      form.querySelector("[data-test]").onclick = async () => {
        if (busy || (env === 'production' && activationBusy) || (posBusy && config.environment === env)) return;
        setBusy(true);
        report(localStatus, 'Testing saved ' + label + ' credentials…');
        try {
          await jpost(endpoint + "/" + env + "/test", {});
          report(localStatus, label + ' connection verified using saved credentials. No payment charged.');
        } catch (err) { report(localStatus, err.message); }
        finally { setBusy(false); }
      };
      form.querySelector("[data-remove]").onclick = () => {
        if (confirm("Remove these saved " + label + " gateway credentials?")) return action("DELETE", {});
      };
    });
    modeSelect.onchange = () => {modeStatus.textContent=status.textContent='';showEnvironment();};
    modeButton.onclick = async () => {
      if (modeBusy || activationBusy || posBusy) return;
      const environment = modeSelect.value;
      modeBusy = true;updateMode();report(modeStatus,'Changing checkout environment…');
      try {
        const result = await jpost('/api/settings/cardpointe-mode',{environment},'PUT');
        config.environment = result.environment;
        config.pos_checkout = result.pos_checkout;
        posVersion++;
        modeVersion++;
        views.get('uat').sandboxStale = true;
        refreshVisibleSandbox();
        report(modeStatus,'Checkout environment changed to '+environmentName(config.environment)+'.');
      } catch (error) { report(modeStatus,error.message); }
      finally {modeBusy = false;updateMode();}
    };
    showEnvironment();
    status.textContent = "";
  } catch (err) { status.textContent = err.message; }
}

function bindPaymentProcessingSettings(panel) {
  const select = panel.querySelector("[data-payment-provider]"), status = panel.querySelector("[data-provider-status]");
  const views = [...panel.querySelectorAll("[data-provider-panel]")];
  let saved = select.value, cardpointeLoaded = false, stripeLoaded = false;
  function show(provider) {
    for (const view of views) view.hidden = view.dataset.providerPanel !== provider;
    if (provider === "cardpointe" && !cardpointeLoaded) {
      cardpointeLoaded = true;
      bindCardPointeSettings(panel.querySelector('[data-provider-panel="cardpointe"]'));
    }
    if (provider === "stripe" && !stripeLoaded) {
      stripeLoaded = true;
      bindStripeTestSettings(panel.querySelector('[data-provider-panel="stripe"]'));
    }
  }
  show(saved);
  select.onchange = async () => {
    const next = select.value;
    select.disabled = true;
    status.textContent = "Saving…";
    try {
      const result = await jpost("/api/settings", {payment_settings_provider: next});
      if (!result.ok) throw new Error("Sign in again to save settings.");
      saved = next;
      show(saved);
      status.textContent = "Payment processor saved.";
    } catch (err) {
      select.value = saved;
      status.textContent = err.message || "Could not save provider settings.";
    } finally { select.disabled = false; }
  };
}

async function bindStripeTestSettings(panel) {
  const form=panel.querySelector('form'),status=panel.querySelector('[role="status"]');
  const test=form.querySelector('[data-test]');
  const attemptsPanel=panel.querySelector('[data-stripe-attempts]');
  const sandboxLink=panel.querySelector('[data-stripe-uat-link]');
  const readersPanel=panel.querySelector('[data-stripe-readers]');
  const setup=panel.querySelector('[data-stripe-connect]');
  const start=setup.querySelector('[data-connect-start]'),check=setup.querySelector('[data-connect-check]');
  const shop=setup.querySelector('[data-connect-shop]'),dashboard=setup.querySelector('[data-connect-dashboard]');
  const connect=action=>jpost('/api/settings/stripe/test/connect',{action});
  let readersLoaded=false,account=null;
  async function refreshAttempts(){
    const list=attemptsPanel.querySelector('[data-attempt-list]'),note=attemptsPanel.querySelector('[role="status"]');
    const data=await jget('/api/settings/stripe/test/attempts');
    list.replaceChildren();
    for(const row of data.attempts){
      const line=document.createElement('div'),label=document.createElement('span');
      label.textContent=row.checkout_key+' · '+money(row.amount_cents/100)+' · '+row.status;
      line.append(label);
      if(['review','uncertain'].includes(row.status)){
        const check=document.createElement('button');check.type='button';check.textContent='Check Stripe';
        check.onclick=async()=>{
          check.disabled=true;
          try{
            const result=await jpost('/api/settings/stripe/test/attempt/'+encodeURIComponent(row.id)+'/reconcile',{});
            await refreshAttempts();note.textContent='Verified test status: '+result.status+'. No order was saved.';
          }catch(err){note.textContent=err.message||'Could not verify the test payment.';}
          finally{check.disabled=false;}
        };
        line.append(check);
      }
      list.append(line);
    }
    note.textContent=data.attempts.length?'':'No Stripe test attempts.';
  }
  attemptsPanel.querySelector('[data-refresh-attempts]').onclick=()=>refreshAttempts().catch(()=>{
    attemptsPanel.querySelector('[role="status"]').textContent='Could not load Stripe test attempts.';
  });
  async function refresh() {
    const config=await jget('/api/settings/stripe/test');
    const pending=panel.querySelector('[data-connect-pending]');
    if(pending)pending.hidden=true;
    if(config.onboarding_mode){
      form.hidden=setup.hidden=attemptsPanel.hidden=readersPanel.hidden=sandboxLink.hidden=true;
      return bindStripeOnboarding(panel,config,status);
    }
    const sandboxNote=panel.querySelector('[data-sandbox-note]');
    if(sandboxNote)sandboxNote.hidden=false;
    setup.hidden=!config.connect;
    form.hidden=!!config.connect;
    if(pending&&!config.connect&&!config.configured&&!config.uat_enabled&&!config.terminal_enabled){
      pending.hidden=false;
      form.hidden=sandboxNote.hidden=true;
      pending.querySelector('button').onclick=()=>{
        pending.hidden=true;
        form.hidden=sandboxNote.hidden=false;
        status.textContent='No Stripe test keys saved.';
      };
      status.textContent='Live payments are off.';
      return;
    }
    account=config.connected_account;
    if(config.connect){
      shop.textContent=account?'Florist account '+account:'No test florist connected.';
      start.textContent=account?'Continue setup':'Set up test florist';
      start.hidden=!config.uat_enabled||config.setup_pending;
      check.hidden=!config.uat_enabled||!account;
      dashboard.hidden=!account;
    }
    form.elements.publishable_key.value=config.publishable_key||'';
    form.elements.secret_key.value='';
    test.disabled=!config.configured;
    sandboxLink.hidden=config.connect||!(config.uat_enabled&&config.configured);
    readersPanel.hidden=!(config.terminal_enabled&&config.configured);
    if(!readersPanel.hidden&&!readersLoaded){readersLoaded=true;bindStripeTestReaders(readersPanel);}
    attemptsPanel.hidden=!config.uat_enabled;
    if(config.uat_enabled)await refreshAttempts();
    if(config.connect){
      status.textContent=config.setup_pending?'Account creation is unverified. Ask the operator to find the original setup in Stripe.':
        !config.uat_enabled?'Sandbox testing requires selling permission and an enabled local test shop.':
        account?'Check status after returning from Stripe.':'Set up one fictional US florist in the Stripe sandbox.';
    }else status.textContent=config.configured?'Test keys saved. Live payments are unavailable.':'No Stripe test keys saved.';
  }
  start.onclick=async()=>{
    const tab=window.open('about:blank','_blank');
    if(!tab){status.textContent='Allow a new tab to open Stripe setup.';return;}
    tab.opener=null;
    start.disabled=check.disabled=true;
    status.textContent='Opening Stripe setup…';
    try{
      const result=await connect(account?'resume':'create');
      tab.location.replace(result.url);
      await refresh();
    }catch(err){
      tab.close();
      try{await refresh();}catch{start.hidden=true;}
      status.textContent=err.message||'Refresh settings to check the original setup.';
    }finally{start.disabled=check.disabled=false;}
  };
  check.onclick=async()=>{
    start.disabled=check.disabled=true;
    sandboxLink.hidden=true;
    status.textContent='Checking the florist account with Stripe…';
    try{
      const info=await connect('status');
      if(info.account!==account)throw new Error('The florist account changed. Refresh settings.');
      status.textContent=[info.submitted?'Details submitted':'Setup incomplete',
        info.cards?'Test cards enabled':'Test cards unavailable',info.payouts?'Test payouts enabled':'Test payouts unavailable'].join(' · ');
      sandboxLink.hidden=!info.cards;
      start.hidden=info.cards&&info.payouts&&info.submitted;
    }catch(err){status.textContent=err.message||'Could not verify the florist account.';}
    finally{start.disabled=check.disabled=false;}
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    const buttons=[...form.querySelectorAll('button')],wasTestDisabled=test.disabled;
    let saved=false;buttons.forEach(button=>button.disabled=true);
    try {
      await jpost('/api/settings/stripe/test',Object.fromEntries(new FormData(form)),'PUT');
      await refresh();
      saved=true;
    } catch(err) { status.textContent=err.message||'Could not save Stripe test keys.'; }
    finally { form.elements.secret_key.value=''; buttons[0].disabled=false;if(!saved)test.disabled=wasTestDisabled; }
  };
  test.onclick=async()=>{
    test.disabled=true;
    try {await jpost('/api/settings/stripe/test/connection',{});status.textContent='Stripe test secret key verified. No payment sent.';}
    catch(err){status.textContent=err.message||'Could not verify Stripe test credentials.';}
    finally{test.disabled=false;}
  };
  try{await refresh()}catch(err){status.textContent=err.message||'Could not load Stripe test settings.';}
}

async function bindStripeOnboarding(panel,config,status){
  const section=panel.querySelector('[data-onboarding]');
  const info=section.querySelector('[data-stripe-info]');
  const dashboard=section.querySelector('a');
  const details=section.querySelector('dl');
  const controls=section.querySelector('[data-channel-controls]');
  const choices=Array.from(controls.querySelectorAll('input'));
  const list=controls.querySelector('select');
  const record=controls.querySelector('[data-qualification]');
  const source=record.querySelector('input');
  function choose(){
    record.hidden=!config.managed_uat||list.hidden||list.value==='pos';
    source.value='';
    record.querySelector('span').textContent=({website:'Published pickup item SKU',invoice:'Invoice order ID',
      proposal:'Proposal ID',house:'House account customer ID'})[list.value]||'';
  }
  list.onchange=choose;
  const last=controls.querySelector('[data-evidence]');
  const buttons=Array.from(section.querySelectorAll('button'));
  const test=config.onboarding_mode==='test',owner=config.owner!==false;
  section.hidden=false;
  section.querySelector('h4').textContent=test?'Connect with Stripe · Sandbox':'Accept payments with Stripe';
  section.querySelector('[data-stripe-purpose]').textContent=test
    ?'Use a test business and test cards only. Live payments are off.'
    :'Use your florist account to receive funds directly. Strata bills separately for software. Live checkout remains off.';
  const label={pos:'POS payments',website:'Website payments',invoice:'Invoice payment links',
    proposal:'Proposal payment links',house:'House account payments'};
  let working=false,current=null;
  function show(actions){
    for(const button of buttons){
      const action=button.dataset.action;
      button.hidden=!actions.includes(action)||(!owner&&action!=='status');
    }
  }
  function render(data){
    current=data;
    const connected=data.stage==='connected';
    const ready=connected&&data.cards&&data.payouts&&data.submitted;
    const actions=['status'];
    dashboard.hidden=!data.account||data.stage==='disconnected';
    details.hidden=!connected;
    controls.hidden=true;
    info.textContent=data.account?'Florist account '+data.account:'';
    section.querySelector('[data-action="authorize"]').textContent=data.account?'Reconnect same account':'Connect with Stripe';
    if(connected){
      const values=[data.submitted?'Submitted':'Incomplete',data.cards?'Enabled':'Unavailable',data.payouts?'Enabled':'Unavailable'];
      details.querySelectorAll('dd').forEach((el,i)=>el.textContent=values[i]);
      if(!ready&&data.created)actions.push('resume');
      status.textContent=ready?'Connected. Stripe has enabled card payments and payouts. Live checkout remains off.':
        'Connected. Finish verification in Stripe, then refresh your status.';
      const pending=['open','review'].includes(data.sandbox?.last?.status);
      if(!pending)actions.push('disconnect');
      if(test&&data.sandbox&&owner){
        controls.hidden=false;
        for(const choice of choices){
          choice.checked=data.sandbox.channels.includes(choice.value);
          choice.disabled=!ready||pending;
        }
        list.replaceChildren(...data.sandbox.channels.map(key=>new Option(label[key],key)));
        list.hidden=!ready||pending||!list.options.length;
        if(ready&&!pending)actions.push('channels');
        if(!list.hidden)actions.push('checkout','record');
        choose();
        const payment=data.sandbox.last;
        last.textContent=payment?label[payment.channel]+' · $'+(payment.cents/100).toFixed(2)+' · '+
          ({open:'Awaiting payment',paid:'Verified test payment',expired:'Expired',review:'Verification pending'})[payment.status]+
          ' · Reference '+payment.reference:'';
        if(ready&&payment?.status==='open')actions.push('continue_checkout');
        if(pending)status.textContent='A test checkout is pending. Refresh to check the original payment before starting another.';
      }
    }else if(data.stage==='available'){
      actions.push('authorize','create');
      if(config.discovery)actions.splice(actions.indexOf('status'),1);
      status.textContent='Sign in with Stripe to link your existing business, or create a new US account.';
    }else if(data.stage==='authorizing'){
      actions.push('authorize');
      status.textContent='Finish signing in to Stripe. Starting again invalidates the previous link.';
    }else if(data.stage==='disconnected'||data.stage==='unverified'){
      actions.push('authorize');
      status.textContent=data.stage==='disconnected'?'Disconnected. You can reconnect the same business.':
        'Unable to verify this business. Refresh status before reconnecting the same account.';
    }else{
      status.textContent='Account creation needs review. Check the original request with Strata before continuing.';
    }
    if(!owner)status.textContent+=' Only the shop owner can change this connection.';
    show(actions);
  }
  async function run(action){
    if(working)return;
    const body={action};
    if(action==='disconnect'){
      if(!current?.account||!window.confirm('Disconnect '+current.account+' from Flower Shop POS? This revokes access for this shop. Your Stripe account stays open.'))return;
      body.account=current.account;
    }
    if(action==='record'){
      body.channel=list.value;
      body.source=source.value.trim();
      if(!body.source){source.focus();return;}
      delete body.action;
    }
    if(action==='channels')body.channels=choices.filter(c=>c.checked).map(c=>c.value);
    if(action==='checkout'){
      body.channel=list.value;
      body.reference=Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
    }
    working=true;
    buttons.forEach(b=>b.disabled=true);
    let tab=null;
    try{
      if(['authorize','create','resume','checkout','continue_checkout','record'].includes(action)){
        tab=window.open('about:blank','_blank');
        if(!tab)throw new Error('Allow a new tab to open Stripe.');
        tab.opener=null;
      }
      status.textContent=tab?'Opening Stripe…':'Checking Stripe…';
      const data=await jpost(action==='record'?'/api/settings/stripe/qualification':'/api/settings/stripe/onboarding',body);
      if(!tab)render(data);
      else{
        if(!data.url)throw new Error('Refresh the connection before continuing.');
        tab.location.replace(data.url);
        show(['status']);controls.hidden=true;
        status.textContent='Complete the steps in Stripe, then return here to check status.';
        window.addEventListener('focus',()=>{
          if(section.isConnected&&!panel.hidden)run('status');
        },{once:true});
      }
    }catch(err){
      if(tab)tab.close();
      details.hidden=controls.hidden=true;
      show(['status']);
      status.textContent=err.message||'Check the original connection before continuing.';
    }finally{
      working=false;
      buttons.forEach(b=>b.disabled=false);
    }
  }
  buttons.forEach(button=>button.onclick=()=>run(button.dataset.action));
  if(config.discovery)render({stage:'available'});
  else await run('status');
}

async function bindStripeTestReaders(panel) {
  const endpoint='/api/settings/stripe/test/readers',status=panel.querySelector('[role="status"]');
  const list=panel.querySelector('[data-reader-list]'),discover=panel.querySelector('[data-discover]'),save=panel.querySelector('[data-save-readers]');
  let config,account='',available=[];
  function render(){
    list.replaceChildren();
    for(const register of config.registers){
      const label=document.createElement('label'),select=document.createElement('select');
      label.textContent=register.name+' · Location '+register.location_id+' ';
      select.dataset.register=String(register.id);
      function option(value,text){const item=document.createElement('option');item.value=value;item.textContent=text;select.append(item);}
      option('','Not assigned');
      const saved=config.assignments[String(register.id)];
      if(saved&&!available.some(reader=>reader.id===saved&&reader.supported))option(saved,'Previously assigned — discover or change');
      for(const reader of available.filter(reader=>reader.supported))option(reader.id,reader.label+' · '+reader.type+' · '+reader.status);
      select.value=saved||'';label.append(select);list.append(label);
    }
  }
  try{config=await jget(endpoint);render();status.textContent='Discover Stripe test readers before saving assignments.';}
  catch(err){status.textContent=err.message||'Could not load test reader settings.';return;}
  discover.onclick=async()=>{
    discover.disabled=save.disabled=true;
    try{
      const result=await jpost(endpoint+'/discover',{});
      account=result.account_id;available=result.readers;render();save.disabled=false;
      status.textContent=result.has_more?'Showing the first 100 readers. Only shown compatible readers can be assigned.':'Select a compatible test reader for each register.';
    }catch(err){status.textContent=err.message||'Could not discover test readers.';}
    finally{discover.disabled=false;}
  };
  save.onclick=async()=>{
    const assignments={};
    for(const select of list.querySelectorAll('select')){
      if(select.value){
        if(!available.some(reader=>reader.id===select.value&&reader.supported)){
          status.textContent='Change or remove an unavailable reader before saving.';return;
        }
        assignments[select.dataset.register]=select.value;
      }
    }
    save.disabled=discover.disabled=true;
    try{
      await jpost(endpoint,{account_id:account,registers:assignments},'PUT');
      config=await jget(endpoint);render();status.textContent='Stripe test reader assignments saved. No payment was sent.';
    }catch(err){status.textContent=err.message||'Could not save test reader assignments.';}
    finally{save.disabled=discover.disabled=false;}
  };
}

async function bindPaymentTypeSettings(panel) {
  const endpoint = "/api/settings/payment-types";
  const form = panel.querySelector("form"), status = panel.querySelector('[role="status"]');
  const list = panel.querySelector("[data-custom-types]"), suggestions = panel.querySelector("datalist");
  const submit = form.querySelector("button");

  function render({rows, suggested}) {
    suggestions.innerHTML = suggested.map(name => `<option value="${esc(name)}"></option>`).join("");
    list.innerHTML = rows.filter(row => row.custom).map(({name, code, active}) => `<div class="bar">
      <span>${esc(name)}</span><button type="button" class="secondary" data-code="${esc(code)}"
      data-active="${Number(active)}" aria-label="${active ? "Disable" : "Enable"} ${esc(name)}">${active ? "Disable" : "Enable"}</button>
      <span class="sub">${active ? "Available at checkout" : "Available in reports"}</span></div>`).join("");
    list.querySelectorAll("[data-code]").forEach(button => button.onclick = async () => {
      button.disabled = true;
      try {
        render(await jpost(`${endpoint}/${encodeURIComponent(button.dataset.code)}`, {active: button.dataset.active === "0"}, "PUT"));
        status.textContent = "Availability updated.";
      } catch (error) {
        status.textContent = error.message;
        button.disabled = false;
      }
    });
  }
  form.onsubmit = async event => {
    event.preventDefault();
    submit.disabled = true;
    try {
      render(await jpost(endpoint, {name: form.elements.name.value}));
      form.reset();
      status.textContent = "Payment type added.";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      submit.disabled = false;
    }
  };
  try {
    render(await jget(endpoint));
    status.textContent = "";
    submit.disabled = false;
  } catch (error) {
    status.textContent = error.message;
  }
}

async function bindOrderDesigners(panel) {
  const editor = panel.querySelector("#order-designer-editor");
  const defaults = panel.querySelector("#order-designer-default-form");
  const status = panel.querySelector('[role="status"]');
  const {designer, name} = editor.elements;
  const defaultDesigner = defaults.elements.default_designer;
  const save = editor.querySelector('[type="submit"]');
  const remove = editor.querySelector("[data-remove-designer]");
  const controls = [designer, name, save, remove, defaultDesigner, defaults.querySelector('[type="submit"]')];
  const endpoint = "/api/settings/order-designers";
  let choices;
  try {
    choices = await jget("/api/order-designers");
  } catch (error) {
    status.textContent = error.message;
    return;
  }
  if (!panel.isConnected) return;

  function selectDesigner() {
    const id = Number(designer.value);
    name.value = choices.designers.find(item => item.id === id)?.name || "";
    save.textContent = id ? "Save designer name" : "Add designer";
    remove.disabled = !id;
  }
  function render(selected = Number(designer.value)) {
    designer.innerHTML = designerOptions(choices, selected, "Add a designer");
    defaultDesigner.innerHTML = designerOptions(choices, choices.default_id, "No default");
    selectDesigner();
  }
  async function change(path, method, body, message, selected) {
    for (const control of controls) control.disabled = true;
    try {
      choices = await jpost(endpoint + path, body, method);
      render(selected);
      status.textContent = message;
    } catch (error) {
      status.textContent = error.message;
    } finally {
      for (const control of controls) control.disabled = false;
      remove.disabled = !designer.value;
    }
  }
  designer.onchange = selectDesigner;
  editor.onsubmit = event => {
    event.preventDefault();
    const id = Number(designer.value);
    change(id ? `/${id}` : "", id ? "PUT" : "POST", {name: name.value},
      id ? "Designer name saved." : "Designer added.", id);
  };
  remove.onclick = () => {
    const id = Number(designer.value);
    if (id) change(`/${id}`, "DELETE", {}, "Designer removed.", 0);
  };
  defaults.onsubmit = event => {
    event.preventDefault();
    change("/default", "PUT", {designer_id: Number(defaultDesigner.value) || null},
      "Default designer saved.");
  };
  render();
  editor.hidden = defaults.hidden = false;
  status.textContent = "";
}

async function bindGoogleKeys(panel) {
  const endpoint = "/api/settings/google-keys";
  const labels = {saved: "Key saved", environment: "Using server configuration", missing: "No key configured"};
  let sources;
  try { sources = await jget(endpoint); }
  catch (error) {
    for (const status of panel.querySelectorAll('[role="status"]')) status.textContent = error.message;
    return;
  }
  if (!panel.isConnected) return;
  for (const form of panel.querySelectorAll("[data-google-key]")) {
    const service = form.dataset.googleKey;
    const input = form.elements.api_key, save = form.querySelector('[type="submit"]');
    const remove = form.querySelector("[data-remove-key]"), status = form.querySelector('[role="status"]');
    let source = sources[service];
    function render() {
      status.textContent = labels[source] || labels.missing;
      save.disabled = false;
      remove.disabled = source !== "saved";
    }
    async function change(method, body) {
      save.disabled = remove.disabled = true;
      try {
        const result = await jpost(`${endpoint}/${service}`, body, method);
        source = result.source;
        render();
      } catch (error) {
        render();
        status.textContent = error.message;
      }
    }
    form.onsubmit = event => {
      event.preventDefault();
      const key = input.value.trim();
      input.value = "";
      change("PUT", {key});
    };
    remove.onclick = () => change("DELETE", {});
    render();
  }
}

function bindSmtpPresets(section, presets, standardPorts) {
  const provider = section.querySelector("#smtp-provider");
  const hint = section.querySelector("#smtp-provider-help");
  const host = section.querySelector('[data-key="smtp_host"]');
  const port = section.querySelector('[data-key="smtp_port"]');
  const security = section.querySelector('[data-key="smtp_security"]');
  let lastSecurity = security.value;

  function updateHelp() {
    hint.textContent = presets[provider.value]?.help || "Enter the server and encryption settings supplied by your email provider.";
  }

  host.oninput = () => {
    const current = host.value.trim().toLowerCase().replace(/\.$/, "");
    provider.value = Object.keys(presets).find(key => presets[key].host === current) || "";
    updateHelp();
  };

  provider.onchange = () => {
    const preset = presets[provider.value];
    if (preset) {
      host.value = preset.host;
      port.value = standardPorts[preset.security];
      security.value = lastSecurity = preset.security;
    }
    updateHelp();
  };

  security.onchange = () => {
    const standard = standardPorts[security.value];
    if (standard && (!port.value || port.value === standardPorts[lastSecurity])) port.value = standard;
    lastSecurity = security.value;
  };

  host.oninput();
}

const notificationSettingKeys = ["fsn_alert_enabled", "order_alert_web", "order_alert_wire", "fsn_alert_sound", "fsn_alert_volume"];

function notificationSettings(byKey) {
  const sound = byKey.fsn_alert_sound, volume = byKey.fsn_alert_volume;
  if (!sound?.options || volume?.percent == null) return '<p role="alert">Reload settings to manage order notifications.</p>';
  return `<section aria-labelledby="notification-heading">
    <h2 id="notification-heading">Order notifications</h2>
    <p class="sub">These sounds apply across the POS and touch registers. Muted orders still appear in the banner until acknowledged.</p>
    ${settingField(byKey.fsn_alert_enabled)}
    <div class="notification-controls">
      <fieldset><legend>Play a sound for</legend>
        ${settingField(byKey.order_alert_web)}
        ${settingField(byKey.order_alert_wire)}
      </fieldset>
      <div class="notification-audio">
        <label for="notification-sound">Notification sound</label>
        <select id="notification-sound" data-key="fsn_alert_sound">${settingOptions(sound.options, sound.value)}</select>
        <div class="notification-level">
          <label for="notification-volume">Notification volume</label>
          <output for="notification-volume" id="notification-level"></output>
        </div>
        <input type="range" id="notification-volume" data-key="fsn_alert_volume" min="0" max="100" step="1" value="${esc(volume.percent)}">
        <div class="bar">
          <button type="button" class="secondary" id="notification-preview">Play preview</button>
          <button type="button" class="secondary" id="notification-stop">Stop preview</button>
        </div>
      </div>
    </div>
    <p class="sub" id="notification-summary" role="status"></p>
    <div class="bar"><button type="button" data-save-settings>Save notifications</button></div>
    <p class="sub">Click or press a key in each POS tab to allow sound. To use the shop’s sound on this browser, choose <strong>Shop default</strong> under <strong>Order notification sound</strong>.</p>
  </section>`;
}

function bindNotificationSettings(panel) {
  const sound = panel.querySelector("#notification-sound");
  if (!sound) return;
  const volume = panel.querySelector("#notification-volume"), level = panel.querySelector("#notification-level");
  const enabled = panel.querySelector('[data-key="fsn_alert_enabled"]');
  const web = panel.querySelector('[data-key="order_alert_web"]'), wire = panel.querySelector('[data-key="order_alert_wire"]');
  const preview = panel.querySelector("#notification-preview"), summary = panel.querySelector("#notification-summary");
  function refresh() {
    const muted = sound.value === "silent" || volume.value === "0";
    level.textContent = volume.value === "0" ? "Muted (0%)" : volume.value + "%";
    preview.disabled = muted;
    web.disabled = wire.disabled = !enabled.checked;
    summary.textContent = !enabled.checked || muted || (!web.checked && !wire.checked)
      ? "Order sounds are off for both sources."
      : web.checked && wire.checked ? "Website and wire service orders will play the same sound."
      : web.checked ? "Only website orders will play a sound." : "Only wire service orders will play a sound.";
  }
  panel.oninput = () => { stopOrderPreview(); refresh(); };
  preview.onclick = () => previewFsnSound(sound.value, volume.value);
  panel.querySelector("#notification-stop").onclick = stopOrderPreview;
  refresh();
}

async function bindWebsiteSchedule(panel) {
  const url = "/api/admin/storefront/schedule";
  const days = ["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"];
  const modes = {both:"Pickup & delivery", pickup:"Pickup only", delivery:"Delivery only", closed:"Closed / fully booked"};
  const policies = {strict:"Stop at cutoff", best:"Accept best effort until closing", advance:"Future dates only"};
  const scopes = {all:"All arrangements", designer:"Designer’s Choice", selected:"Selected products"};
  const options = (values, selected) => Object.entries(values).map(([key,label]) =>
    `<option value="${esc(key)}" ${String(selected)===key?"selected":""}>${esc(label)}</option>`).join("");
  const check = (key,label,on) => `<label><input type="checkbox" name="${key}" ${on?"checked":""}> ${label}</label>`;
  panel.textContent = "Loading schedules…";
  let data;
  try { data = await jget(url); }
  catch (error) { panel.textContent = error.message; return; }
  let store = data.stores.find(s => s.id === activeStaff.location) || data.stores[0];
  if (!store) { panel.textContent = "No active locations."; return; }
  const hours = (row, title) => `<tr><th scope="row">${esc(title)}</th>
    <td><select aria-label="${esc(title)} services" name="mode">${options(modes,row.mode)}</select></td>
    ${["start","end","delivery","pickup"].map((key,i) => `<td><input type="time" required name="${key}"
      aria-label="${esc(title)} ${["opens","closes","delivery cutoff","pickup cutoff"][i]}" value="${esc(row[key])}"></td>`).join("")}</tr>`;
  const table = rows => `<div class="table-scroll"><table class="grid"><thead><tr><th>Day</th><th>Available</th>
    <th>Opens</th><th>Closes</th><th>Delivery cutoff</th><th>Pickup cutoff</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  function draw(feedback="") {
    const cfg = store.schedule;
    panel.innerHTML = `<section><h3>Website schedule</h3>
      <div class="bar"><label>Location <select data-store>${options(Object.fromEntries(data.stores.map(s=>[s.id,s.name])),store.id)}</select></label>
      <span class="sub">All times in ${esc(store.zone)} · Online ordering stays open for future dates.</span></div>
      <form autocomplete="off">
        <h4>Weekly hours</h4>
        ${check("enabled","Use this schedule on the website",cfg.enabled)}
        <p class="sub">Check the example hours before enabling. New website orders follow these rules. Existing orders and staff entry stay unchanged.</p>
        <div data-week>${table(cfg.week.map((row,i)=>hours(row,days[i])).join(""))}</div>
        <button type="button" class="secondary" data-copy>Copy Monday to Tuesday–Friday</button>
        <h4>Same-day orders</h4>
        <div class="bar"><label>Delivery <select name="policy">${options(policies,cfg.policy)}</select></label>
          ${check("timer","Show delivery countdown",cfg.timer)}
          ${check("today_pickup","Allow same-day pickup",cfg.today_pickup)}
          <label>Pickup preparation (minutes) <input type="number" required name="lead" min="0" max="1440" value="${cfg.lead}"></label></div>
        <h4>Holidays and special dates</h4>
        <p class="sub">Override weekly hours for a single date or range. Closed dates are unavailable for both methods. Use pickup only to stop deliveries.</p>
        <div data-exceptions></div>
        <div class="bar"><button type="button" data-add>Add special schedule</button>
          <button type="button" data-close class="secondary">Close today</button>
          <button type="button" data-stop class="secondary">Stop deliveries today</button></div>
        <h4>Required checkout acknowledgments</h4>
        <p class="sub">Customers must check each applicable policy before payment. The countdown and best-effort delivery require the same-day policy.</p>
        ${check("same_day","Same-day delivery disclaimer",cfg.same_day)}
        <label>Same-day wording<textarea name="same_text" rows="3" required maxlength="800">${esc(cfg.same_text)}</textarea></label>
        ${check("substitutions","Designer’s Choice and substitution disclaimer",cfg.substitutions)}
        <label>Applies to <select name="scope">${options(scopes,cfg.scope)}</select></label>
        <div data-products><label>Products (hold Ctrl or Command to select several)
          <select multiple size="7" name="products">${data.products.map(p=>`<option value="${esc(p.sku)}" ${cfg.products.includes(p.sku)?"selected":""}>${esc(p.sku)} · ${esc(p.title)}</option>`).join("")}</select></label></div>
        <p class="sub" data-match>Matches Designer’s Choice in the product title or category. Choose Selected products to specify exact SKUs.</p>
        <label>Substitution wording<textarea name="substitution_text" rows="3" required maxlength="800">${esc(cfg.substitution_text)}</textarea></label>
        <div class="bar"><button type="submit">Save schedule</button>
          ${data.stores.length>1?check("all","Apply these hours, dates and policies to all active locations",false):""}</div>
        <p role="status"></p>
      </form></section>`;
    const get = s => panel.querySelector(s), form = get("form"), f = form.elements;
    const status = get("[role=status]");
    status.textContent = feedback;
    let dirty = false;
    get("[data-store]").onchange = event => {
      if (dirty && !confirm("Discard unsaved schedule changes?")) { event.target.value=store.id; return; }
      store = data.stores.find(s => String(s.id)===event.target.value);
      draw();
    };
    function update() {
      const forced = f.timer.checked || f.policy.value==="best";
      if (forced) f.same_day.checked=true;
      f.same_day.disabled=forced;
      get("[data-products]").hidden = f.scope.value!=="selected";
      get("[data-match]").hidden = f.scope.value!=="designer";
      for (const row of form.querySelectorAll("tbody tr")) {
        const mode=row.querySelector("select").value;
        for (const input of row.querySelectorAll("input")) {
          input.disabled=mode==="closed" || (input.name==="delivery" && mode==="pickup") || (input.name==="pickup" && mode==="delivery");
        }
      }
    }
    function add(row) {
      const box=document.createElement("fieldset");
      box.innerHTML=`<legend>Special schedule</legend>
        <div class="bar"><label>Holiday or event <input required maxlength="80" name="name" value="${esc(row.name)}"></label>
        <label>From <input type="date" name="first" required value="${esc(row.first)}"></label>
        <label>Through <input type="date" name="last" required value="${esc(row.last)}"></label>
        ${check("annual","Repeat annually",row.annual)}</div>
        ${table(hours(row,"Special"))}
        <label>Banner message (optional)<input name="notice" maxlength="400" value="${esc(row.notice)}"></label>
        <div class="bar"><label>Show days in advance <input name="announce" type="number" min="0" max="90" required value="${row.announce}"></label>
        <button class="secondary" type="button">Remove special schedule</button></div>`;
      box.querySelector("button").onclick=()=>{box.remove();dirty=true;};
      box.querySelector("[name=first]").onchange=e=>{
        const end=box.querySelector("[name=last]");
        if (end.value<e.target.value) end.value=e.target.value;
      };
      get("[data-exceptions]").append(box);
    }
    cfg.exceptions.forEach(add);
    const values = root => Object.fromEntries([...root.querySelectorAll("input,select")].map(input=>
      [input.name,input.type==="checkbox"?input.checked:input.type==="number"?input.valueAsNumber:input.value]));
    const weekdays = () => [...form.querySelectorAll("[data-week] tbody tr")];
    get("[data-copy]").onclick=()=>{
      const monday=values(weekdays()[0]);
      for(const row of weekdays().slice(1,5))for(const input of row.querySelectorAll("input,select"))input.value=monday[input.name];
      update();dirty=true;
    };
    for (const [button,title] of [["add",""],["close","Closed today"],["stop","Deliveries full"]]) {
      get("[data-"+button+"]").onclick=()=>{
        const weekday=(new Date(store.today+"T12:00:00Z").getUTCDay()+6)%7;
        const regular=values(weekdays()[weekday]);
        add({...regular,mode:button==="stop" && ["both","pickup"].includes(regular.mode)?"pickup":"closed",
          first:store.today,last:store.today,name:title,notice:"",annual:false,announce:0});
        f.enabled.checked=true;
        dirty=true;update();
        get("[data-exceptions]").lastChild.querySelector("input").focus();
      };
    }
    update();
    form.oninput=()=>{dirty=true;status.textContent="Unsaved changes";};
    form.onchange=update;
    form.onsubmit=async event=>{
      event.preventDefault();
      const targets=f.all?.checked?data.stores:[store];
      if (targets.length>1 && !confirm("Replace the schedules and policies at all active locations?")) return;
      const schedule={week:weekdays().map(values), exceptions:[...get("[data-exceptions]").children].map(values),
        products:[...f.products.selectedOptions].map(option=>option.value),lead:f.lead.valueAsNumber};
      for(const key of ["enabled","today_pickup","timer","same_day","substitutions"])schedule[key]=f[key].checked;
      for(const key of ["policy","scope","same_text","substitution_text"])schedule[key]=f[key].value;
      const selected=store.id;
      const controls=[...panel.querySelectorAll("button,input,textarea,select")].filter(input=>!input.disabled);
      controls.forEach(input=>input.disabled=true);
      status.textContent="Saving…";
      try {
        const change={schedule,targets:Object.fromEntries(targets.map(s=>[s.id,s.revision]))};
        let result=await jpost(url,change,"PUT");
        while(result.conflicts){
          const count=result.conflicts.length;
          const sample=result.conflicts.slice(0,12).join("\n")+(count>12?"\n…":"");
          if(!confirm(count+" existing ticket(s) fall outside these hours. They will keep their original dates.\n\n"+sample+"\n\nSave this website schedule?")){
            controls.forEach(input=>input.disabled=false);
            status.textContent="Schedule unchanged. Review these tickets before saving. "+result.conflicts.join(" • ");
            return;
          }
          result=await jpost(url,{...change,reviewed:result.review},"PUT");
        }
        data=result;
        store=data.stores.find(s=>s.id===selected);
        draw("Schedule saved. Website checkout uses the updated settings.");
      } catch(error) {
        controls.forEach(input=>input.disabled=false);
        status.textContent=error.message;
      }
    };
  }
  draw();
}

async function renderSettings() {
  const rows = await jget("/api/settings");
  if (state.tab !== "settings") return;
  const connectorDownload = '<p><a class="btn" href="/api/terminal-print/installer" download>Download Windows connector for Clover USB and printing</a></p>';
  const byKey = Object.fromEntries(rows.map(row => [row.key, row]));
  const fields = keys => keys.map(key => byKey[key]).filter(Boolean).map(settingField).join("");
  const sectionKeys = new Set([...loginThemeSettingKeys, ...checkoutSettingKeys, ...receiptSettingKeys, ...ticketSettingKeys, ...ticketCardSettingKeys, ...brandingSettingKeys,
    ...smtpSettingKeys, "auto_email_receipts", ...deliverySettingKeys, ...storefrontWireSettingKeys, "access_mode", "card_fee_default", "payment_settings_provider", "clover_register_mode", "fsn_enabled", "fsn_environment",
    ...notificationSettingKeys, "fsn_live_wire_out"]);
  const shopRows = rows.filter(s => s.kind !== "status" && !s.key.startsWith("live_") && !sectionKeys.has(s.key));
  const hasLogo = byKey.shop_logo_configured?.value === "1";
  const hasSmtpPassword = byKey.smtp_password_configured?.value === "1";
  const smtpPresets = byKey.smtp_host?.presets || {};
  const invoiceLinksAllowed = byKey.invoice_payment_links_allowed?.value === "1";
  $("#view").innerHTML = `${pageHeading("Settings")}
    <p class="sub">Shop defaults apply unless a location or register overrides them. Review effective values and use inherited defaults in Location settings.</p>
    <p class="sub">Running build <code>${esc(byKey.build_revision?.value || "Unavailable")}</code></p>
    <nav class="bar settings-nav" aria-label="Settings panels">${SETTINGS_PANELS.map(([key, label]) =>
      `<button type="button" class="tab" data-settings-tab="${key}" aria-controls="settings-${key}">${esc(label)}</button>`).join("")}</nav>
    <div id="settings-schedule" data-settings-panel="schedule" hidden></div>
    <div id="settings-notifications" data-settings-panel="notifications" hidden>${notificationSettings(byKey)}</div>
    <div id="settings-designers" data-settings-panel="designers" hidden>
    <section id="order-designer-settings"><h3>Order designers</h3>
      <form id="order-designer-editor" class="bar" hidden>
        <label>Designer to edit <select name="designer"></select></label>
        <label>Designer name <input name="name" maxlength="100" required></label>
        <button type="submit">Add designer</button>
        <button type="button" class="secondary" data-remove-designer disabled>Remove designer</button>
      </form>
      <form id="order-designer-default-form" class="bar" hidden>
        <label>Default designer <select name="default_designer"></select></label>
        <button type="submit">Save default</button>
      </form>
      <p class="sub" role="status">Loading designers…</p>
    </section></div>
    <div id="settings-checkout" data-settings-panel="checkout" hidden>
    <section><h3>Sales tax, credit-card fees and wire service fees</h3>
    ${fields(checkoutSettingKeys)}
    <p class="sub">The wire service fee fills in on new POS Wire-Out orders. You can change it per order or enter $0 to waive it. Website orders use the Storefront Wire-Out policy.</p>
    <p class="sub">Use your processor-approved fee rate, up to 3%. Select Credit card after verifying the card type on the terminal. Turn off “Apply sales tax to credit-card fees” to keep the fee without tax on that fee. Changes apply to new payments; recorded transactions keep their original amounts.</p>
    <div class="bar"><button data-save-settings>Save checkout settings</button></div></section></div>
    <div id="settings-payment-types" data-settings-panel="payment-types" hidden>
    <section><h3>Payment types</h3><p class="sub">Cash, Credit, Check and House Account are built in. Custom types appear in checkout, collections and reports.</p>
      <form class="bar"><label>New payment type <input name="name" list="historical-payment-types" maxlength="100" required></label>
        <datalist id="historical-payment-types"></datalist><button type="submit" disabled>Add payment type</button></form>
      <div data-custom-types></div><p class="sub" role="status">Loading payment types…</p></section></div>
    <div id="settings-payment-processing" data-settings-panel="payment-processing" hidden><section><h3>Payment processing</h3>
      <label>Payment processor <select data-payment-provider>${settingOptions([["cardpointe", "CardPointe / Fiserv"], ["stripe", "Stripe"], ["clover", "Clover terminal"], ["external", "External terminal"]], byKey.payment_settings_provider?.value || "cardpointe")}</select></label>
      <p class="sub">Select Clover to route touch-register card sales to the assigned terminal. Other gateways use their configured checkout modes.</p><p role="status" data-provider-status></p>
      <div data-provider-panel="cardpointe" hidden><h3>CardPointe / Fiserv</h3><p class="sub">Choose an environment to manage its credentials and payment tools.</p><p role="status">Loading configuration…</p><div data-cardpointe-config></div></div>
      <div data-provider-panel="stripe" hidden><h3>Stripe</h3>
      <section data-onboarding hidden>
        <h4>Connect your Stripe account</h4>
        <p data-stripe-purpose></p>
        <p data-stripe-info></p>
        <dl hidden class="stripe-connection-details">
          <div><dt>Business details</dt><dd></dd></div>
          <div><dt>Card payments</dt><dd></dd></div>
          <div><dt>Payouts</dt><dd></dd></div>
        </dl>
        <div class="bar">
          <button type="button" data-action="authorize" hidden>Connect with Stripe</button>
          <button type="button" data-action="create" class="secondary" hidden>Create new Stripe account</button>
          <button type="button" data-action="resume" hidden>Continue setup</button>
          <button type="button" data-action="status" class="secondary" hidden>Refresh status</button>
          <button type="button" data-action="disconnect" class="secondary" hidden>Disconnect account</button>
          <a href="https://dashboard.stripe.com/" target="_blank" rel="noopener noreferrer" hidden>Open Stripe Dashboard</a>
        </div>
        <section data-channel-controls hidden>
          <h4>Sandbox payment channels</h4>
          <p>Choose which channels to test with a fictional $1 payment. Tests do not change customer balances, create orders or send email.</p>
          <fieldset>
            <legend>Enable for testing</legend>
            <label><input type="checkbox" value="pos"> POS payments</label>
            <label><input type="checkbox" value="website"> Website payments</label>
            <label><input type="checkbox" value="invoice"> Invoice payment links</label>
            <label><input type="checkbox" value="proposal"> Proposal payment links</label>
            <label><input type="checkbox" value="house"> House account payments</label>
          </fieldset>
          <div class="bar">
            <button type="button" data-action="channels" hidden>Save sandbox settings</button>
            <select aria-label="Test payment channel" hidden></select>
            <button type="button" data-action="checkout" hidden>Open $1 test checkout</button>
            <button type="button" data-action="continue_checkout" hidden>Resume test checkout</button>
          </div>
          <div data-qualification hidden>
            <label><span></span><input maxlength="100" autocomplete="off"></label>
            <button type="button" data-action="record" hidden>Test checkout for this record</button>
          </div>
          <p data-evidence></p>
        </section>
      </section>
      <section data-connect-pending hidden>
        <h4>Stripe Connect setup</h4>
        <p>Ask your POS administrator to enable Stripe Connect for this shop’s web address. Once enabled, you can sign in to Stripe or create an account here.</p>
        <button type="button" class="secondary">Advanced sandbox settings</button>
      </section>
      <p data-sandbox-note hidden>Sandbox only. Use fictional orders and Stripe test cards. Live payments are off.</p>
      <section data-stripe-connect hidden>
        <h4>Connect a test florist</h4>
        <p>The florist receives each test payment directly. Strata bills separately for software.</p>
        <p data-connect-shop></p>
        <button type="button" data-connect-start hidden>Set up test florist</button>
        <button type="button" data-connect-check hidden>Check status</button>
        <a href="https://dashboard.stripe.com/" target="_blank" rel="noopener noreferrer" hidden data-connect-dashboard>Open Stripe Dashboard</a>
      </section>
      <form autocomplete="off" hidden><label>Test publishable key <input name="publishable_key" required></label><label>Test secret or restricted key <input name="secret_key" type="password" autocomplete="new-password" required></label><button>Save test keys</button><button type="button" data-test disabled>Test saved secret key</button></form><p role="status">Loading Stripe test settings…</p><p><a href="/stripe-uat" data-stripe-uat-link hidden>Open Stripe sandbox payment</a></p><section data-stripe-readers hidden><h4>Stripe test readers</h4><p>Discovery supports compatible server-driven test readers. Reader payments are not enabled.</p><button type="button" data-discover>Discover test readers</button><div data-reader-list></div><button type="button" data-save-readers disabled>Save test reader assignments</button><p role="status"></p></section><section data-stripe-attempts hidden><h4>Stripe test attempts</h4><button type="button" data-refresh-attempts>Refresh attempts</button><div data-attempt-list></div><p role="status"></p></section></div>
      <div data-provider-panel="clover" hidden><h3>Clover terminal</h3>${connectorDownload}<p>Assign the register and terminal in the server’s Clover configuration. Use Cloud Pay Display, local HTTPS, or pair the Windows connector under Printing for a USB Mini. Reopen the touch register after changing processors.</p><p>Storefront payments use the shop’s online checkout configuration.</p></div>
      <div data-provider-panel="external" hidden><h3>External terminal</h3><p>Process cards on your separate terminal and record the payment in the POS.</p></div>
    </section></div>
    <div id="settings-printing" data-settings-panel="printing" hidden>
    <section aria-label="Windows connector download"><h3>Windows connector</h3>
      ${connectorDownload}</section>
    ${terminalPrint.editor()}
    <section><h3>Receipt printer</h3>${fields(receiptSettingKeys)}
      <p class="sub">Enter the printer's LAN address or a raw CUPS queue. If your cash drawer plugs into the printer, select the pin specified for your model.</p>
      <div class="bar"><button data-save-settings>Save receipt settings</button><button id="test-receipt">Print test receipt</button></div>
      <p class="sub">The test uses saved settings.</p></section>
    <section><h3>Order tickets</h3>${fields(ticketSettingKeys)}
      ${ticketCardSettings(byKey)}
      <p class="sub">Save before testing. Print the alignment test on plain Legal paper at 100% before using ticket stock. Positive shifts move the print right or down.</p>
      <div class="bar"><button data-save-settings>Save ticket settings</button>
        <a class="btn" href="/print/ticket-test" target="_blank" rel="noopener">Open alignment test</a></div></section></div>
    <div id="settings-delivery" data-settings-panel="delivery" hidden>
    <section><h3>Delivery pricing</h3>${fields(deliverySettingKeys)}
      <p class="sub">The service area uses one-way driving miles from this shop. Outside the limit, Take Order offers Wire Out when a provider is enabled. Use Location settings for a branch override.</p>
      <div class="bar"><button data-save-settings>Save delivery settings</button></div></section>
    <section><h3>Storefront Wire-Out policy</h3>${fields(storefrontWireSettingKeys)}
      <p class="sub">Website orders only. Use one-way driving distance from the selected store. Above the maximum, charge these fixed delivery and wire service fees instead of local delivery pricing. Paid orders await staff acceptance and a reviewed Wire-Out send. Requires Google Routes and a configured wire service for sending. Does not affect POS, phone or manually entered Wire-Out orders.</p>
      <div class="bar"><button data-save-settings>Save storefront Wire-Out policy</button></div></section>
    <section id="google-key-settings"><h3>Google Maps API keys</h3>
      <p class="sub">Use a Places API (New) key for address suggestions and a Routes API key for driving mileage.</p>
      ${[["places", "Google Places API key"], ["routes", "Google Routes API key"]].map(([service, label]) => `
        <form class="bar" data-google-key="${service}">
          <label>${label} <input name="api_key" type="password" maxlength="128" autocomplete="new-password" required></label>
          <button type="submit" disabled>Save key</button>
          <button type="button" class="secondary" data-remove-key disabled>Remove saved key</button>
          <span class="sub" role="status">Checking configuration…</span>
        </form>`).join("")}
    </section>
    <section id="address-shortcut-settings"><h3>Address shortcuts</h3>
      <form id="address-shortcut-form">
        <div class="bar">
          <label>Shortcut name <input name="company" maxlength="120" placeholder="Hospital or funeral home" required></label>
          <label>Street address <input name="street" maxlength="200" required></label>
          <label>City <input name="city" maxlength="100" required></label>
          <label>State or province <input name="region" maxlength="100"></label>
          <label>ZIP or postal code <input name="postcode" maxlength="24"></label>
          <label>Country <input name="country" maxlength="100"></label>
          <label>Phone <input name="telephone" type="tel" maxlength="40"></label>
          <button type="submit">Add shortcut</button>
          <button type="button" class="secondary" id="cancel-shortcut-edit" hidden>Cancel edit</button>
        </div>
      </form>
      <p class="sub" id="address-shortcut-status" role="status"></p>
      <div id="address-shortcut-list"><p class="sub">Loading shortcuts…</p></div>
    </section>
    <section><details><summary>Imported delivery rates</summary><div id="settings-delivery-rates"><p class="sub">Loading rates…</p></div></details></section></div>
    <div id="settings-shop" data-settings-panel="shop" hidden>
    <section><h3>Shop branding</h3>
      <p>These are shared defaults. Manage individual addresses and contact details in
        <button type="button" class="text-button" data-tab="store-locations">Store locations</button>.</p>${fields(brandingSettingKeys)}
      <div class="bar"><button data-save-settings>Save shop branding</button></div>
      <div class="bar"><img id="shop-logo-preview" class="settings-logo" ${hasLogo ? 'src="/api/settings/shop-logo"' : "hidden"} alt="Shop logo">
        <label>Shop logo <input id="shop-logo-file" type="file" accept="image/png,image/jpeg,image/webp"></label>
        <button id="shop-logo-upload">Upload logo</button><button id="shop-logo-remove" ${hasLogo ? "" : "disabled"}>Remove logo</button></div>
      <p class="sub">PNG, JPEG, or WebP up to 512 KB.</p></section>
    <section><h3>Shop settings</h3>${shopRows.map(settingField).join("")}
      <div class="bar"><button data-save-settings>Save shop settings</button></div></section></div>
    <div id="settings-login" data-settings-panel="login" hidden>
    <section><h3>Login screen appearance</h3>${fields(loginThemeSettingKeys)}
      <p class="sub">Automatic rotation uses the main shop's local date. Holiday themes take priority over the season. Choose a fixed theme to keep it throughout the year, or Seasons only to skip US holidays.</p>
      <p class="sub">Valentine's Day: February 1–14. Mother's Day: the two weeks before the second Sunday in May, through that Sunday. Thanksgiving: November 1 through the fourth Thursday. Christmas: the following day through December 31.</p>
      <div class="bar"><button data-save-settings>Save login appearance</button></div>
      <h4>Preview the themes</h4><p class="sub">Previews open separately and do not change your saved theme.</p>
      <div class="login-theme-previews">${(byKey.login_theme?.options || []).filter(([key]) => key !== "auto").map(([key,label]) =>
        `<a href="/login?theme=${encodeURIComponent(key)}" target="_blank" rel="noopener"><img loading="lazy" alt="" src="${key === "workshop" ? "/static/warm-florist-workshop.webp" : "/static/login-themes/" + encodeURIComponent(key) + ".webp"}"><span>${esc(label)}</span></a>`).join("")}</div>
    </section></div>
    <div id="settings-connections" data-settings-panel="connections" hidden>
    <section><h3>Network access</h3>${fields(["access_mode"])}
      <p class="sub" id="invoice-links-policy">Future invoice payment links ${invoiceLinksAllowed ? "require this HTTPS mode" : "are blocked in local-network mode"}.</p>
      <p class="sub">Use local network mode for a private LAN installation. To switch back, sign in over HTTPS first.</p>
      <div class="bar"><button data-save-settings id="save-access-mode">Save network access</button></div></section>
    <section id="smtp-relay"><h3>SMTP email relay</h3>
      <div class="bar"><label>Email provider <select id="smtp-provider">
        ${settingOptions([["", "Custom SMTP"], ...Object.entries(smtpPresets).map(([id, preset]) => [id, preset.label])], "")}
      </select></label></div>
      <p class="sub" id="smtp-provider-help" aria-live="polite"></p>
      ${fields(smtpSettingKeys)}
      <p class="sub">Automatic sending limits apply to POS email only. AOL, Yahoo and other unrecognized relays default to 3 messages per minute. Email sent outside the POS can still count toward your provider’s quota.</p>
      <p class="sub">TLS (STARTTLS) typically uses port 587. Implicit SSL/TLS typically uses port 465.</p>
      <div class="bar"><button id="smtp-save-settings" data-save-settings>Save SMTP settings</button>
        <button id="smtp-test">Test connection</button></div>
      <div class="bar"><label>SMTP password or app password <input id="smtp-password" type="password" autocomplete="new-password"></label>
        <button id="smtp-password-save">Save password</button><button id="smtp-password-remove" ${hasSmtpPassword ? "" : "disabled"}>Remove password</button>
        <span class="sub" id="smtp-password-status" role="status">${hasSmtpPassword ? "Password saved for this account" : "No password saved for this account"}</span></div>
      <p class="sub">Save the SMTP settings and password, then test the connection. The test checks sign-in without sending mail.</p></section>
    <section id="payment-receipts"><h3>Payment receipts</h3>
      ${fields(["auto_email_receipts"])}
      <p class="sub">Send one receipt to the paying customer for each new payment, including partial payments and payments covering several invoices. Requires an enabled SMTP relay and a valid customer email address.</p>
      <div class="bar"><button data-save-settings>Save email receipt settings</button></div></section></div>
    <div id="settings-proposals" data-settings-panel="proposals" hidden>
      <section><h3>Flowers/Supplies</h3><p class="sub">Manage varieties, costs and guideline pricing for event items.</p>
        <button type="button" id="proposal-component-settings">Manage flowers and supplies</button></section>
      <section id="proposal-template-settings"><h3>Event contract templates</h3></section></div>
    <div id="settings-backup" data-settings-panel="backup" hidden><section><p role="status">Loading backup options…</p></section></div>
    <div id="settings-website" data-settings-panel="website" hidden><section><p role="status">Loading your website…</p></section></div>
    <div id="settings-payment-repairs" data-settings-panel="payment-repairs" hidden></div>
    <div id="settings-reference" data-settings-panel="reference" hidden>
      <section id="ref-data"><h3>Reference data</h3><p class="sub">Loading reference data…</p></section></div>`;
  const tabs = [...$("#view").querySelectorAll("[data-settings-tab]")];
  const panels = [...$("#view").querySelectorAll("[data-settings-panel]")];
  const loadPanel = {
    schedule: () => bindWebsiteSchedule($("#settings-schedule")),
    notifications: () => bindNotificationSettings($("#settings-notifications")),
    designers: () => bindOrderDesigners($("#order-designer-settings")),
    printing: () => {
      bindTicketCards(byKey);
      terminalPrint.bind($("#terminal-printer-settings"));
    },
    "payment-types": () => bindPaymentTypeSettings($("#settings-payment-types")),
    "payment-processing": () => bindPaymentProcessingSettings($("#settings-payment-processing")),
    delivery: () => {
      bindGoogleKeys($("#google-key-settings"));
      bindAddressShortcutSettings($("#address-shortcut-settings"));
      renderImportedDeliveryRates($("#settings-delivery-rates"));
    },
    proposals: renderProposalTemplateSettings,
    backup: () => bindBackupSettings($("#settings-backup")),
    website: () => bindStorefrontSettings($("#settings-website")),
    "payment-repairs": () => bindPaymentRepairSettings($("#settings-payment-repairs")),
    reference: () => renderSettingsReference($("#ref-data"), rows.filter(row => row.key.startsWith("live_"))),
  };
  const visited = new Set();
  function selectPanel(key) {
    if (settingsPanel === "notifications" && key !== settingsPanel) stopOrderPreview();
    settingsPanel = key;
    for (const button of tabs) {
      const active = button.dataset.settingsTab === key;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", String(active));
    }
    for (const panel of panels) panel.hidden = panel.dataset.settingsPanel !== key;
    if (!visited.has(key)) {
      visited.add(key);
      loadPanel[key]?.();
    }
  }
  for (const button of tabs) button.onclick = () => selectPanel(button.dataset.settingsTab);
  bindZipPrices($("#view"));
  selectPanel(settingsPanel);
  panels.forEach(panel => {
    panel.onclick = async event => {
      const button = event.target.closest("[data-save-settings]");
      if (!button || button.disabled) return;
      const body = {};
      button.closest("section").querySelectorAll("[data-key]").forEach(el => {
        body[el.dataset.key] = el.dataset.kind === "bool" ? (el.checked ? "1" : "0") : el.value;
      });
      button.disabled = true;
      try {
        const result = await jpost("/api/settings", body);
        if (!result.ok) throw new Error("Sign in again to save settings.");
        if (result.notifications) {
          stopOrderPreview();
          orderNotifications.applySettings(result.notifications);
        }
        toast("settings saved");
        if ("shop_name" in body) loadWorkspaceBrand();
        if (["save-access-mode", "smtp-save-settings"].includes(button.id)) await renderSettings();
      }
      catch (err) { toast(err.message, false); }
      finally { button.disabled = false; }
    };
  });
  const testReceipt = $("#test-receipt");
  testReceipt.onclick = async () => {
    testReceipt.disabled = true;
    try { toast(await sendReceipt("/api/receipt/test")); }
    catch (err) { toast(err.message, false); }
    finally { testReceipt.disabled = false; }
  };
  const logo = $("#shop-logo-preview"), logoFile = $("#shop-logo-file");
  const logoUpload = $("#shop-logo-upload"), logoRemove = $("#shop-logo-remove");
  for (const [button, method] of [[logoUpload, "POST"], [logoRemove, "DELETE"]]) {
    button.onclick = async () => {
      const file = logoFile.files[0];
      if (method === "POST" && !file) { toast("Choose a logo file.", false); return; }
      logoUpload.disabled = logoRemove.disabled = true;
      try {
        const response = await fetch("/api/settings/shop-logo", {method, body: method === "POST" ? file : undefined});
        const result = await response.json().catch(() => ({}));
        if (!response.ok || !result.ok) throw new Error(result.error || "Could not update the shop logo.");
        logo.hidden = method === "DELETE";
        if (method === "POST") logo.src = `/api/settings/shop-logo?v=${Date.now()}`;
        else logo.removeAttribute("src");
        logoFile.value = "";
        loadWorkspaceBrand();
        toast(method === "POST" ? "Logo uploaded" : "Logo removed");
      } catch (err) { toast(err.message, false); }
      finally { logoUpload.disabled = false; logoRemove.disabled = logo.hidden; }
    };
  }
  const smtpSection = $("#smtp-relay");
  if (byKey.smtp_host) bindSmtpPresets(smtpSection, smtpPresets, byKey.smtp_security.standard_ports);
  const value = key => smtpSection.querySelector(`[data-key="${key}"]`).value.trim();
  const smtpAccountMatches = () => ["smtp_host", "smtp_username"].every(key => value(key) === byKey[key].value.trim());
  const smtpSaved = () => smtpAccountMatches() &&
    ["smtp_port", "smtp_security", "smtp_from_address"].every(key => value(key) === byKey[key].value.trim());
  const smtpPassword = $("#smtp-password"), passwordStatus = $("#smtp-password-status");
  const passwordSave = $("#smtp-password-save"), passwordRemove = $("#smtp-password-remove");
  let passwordConfigured = hasSmtpPassword;
  for (const [button, method] of [[passwordSave, "POST"], [passwordRemove, "DELETE"]]) {
    button.onclick = async () => {
      if (!smtpAccountMatches()) return toast("Save the SMTP settings for this account first.", false);
      passwordSave.disabled = passwordRemove.disabled = true;
      try {
        const identity = [value("smtp_host").toLowerCase().replace(/\.$/, ""), value("smtp_username")];
        const body = method === "POST" ? {password: smtpPassword.value, identity} : {};
        const result = await jpost("/api/settings/smtp-password", body, method);
        if (!result.ok) throw new Error("Sign in again to update the SMTP password.");
        smtpPassword.value = "";
        passwordConfigured = method === "POST";
        passwordStatus.textContent = passwordConfigured ? "Password saved for this account" : "No password saved for this account";
      } catch (err) { toast(err.message, false); }
      finally { passwordSave.disabled = false; passwordRemove.disabled = !passwordConfigured; }
    };
  }
  $("#smtp-test").onclick = async event => {
    if (!smtpSaved()) return toast("Save the SMTP settings before testing the connection.", false);
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const result = await jpost("/api/settings/smtp-test", {});
      if (!result.ok) throw new Error("Sign in again to test SMTP.");
      toast("SMTP connection succeeded");
    } catch (err) { toast(err.message, false); }
    finally { button.disabled = false; }
  };
}

async function renderWireServices() {
  $("#view").innerHTML = `${pageHeading("Wire Service settings")}
  <section id="fsn-connection"><details open>
    <summary>FSN</summary>
    <form id="fsn-settings">
      <div class="bar">
        <label><input id="fsn-enabled" type="checkbox" disabled> Enable Flower Shop Network</label>
        <label>Environment <select id="fsn-environment" disabled>
          <option value="development">Development</option>
          <option value="production">Production</option>
        </select></label>
        <label><input id="fsn-live-wire-out" type="checkbox" disabled> Enable live Wire-Out after Development testing</label>
        <button id="fsn-save" type="submit" disabled>Save FSN settings</button>
        <button id="fsn-test" type="button" disabled>Test FSN connection</button>
      </div>
      <p class="sub">Manage website and wire service sounds in <button type="button" class="text-button" id="fsn-notifications-link">Shop settings → Notifications</button>.</p>
      <p id="fsn-status" class="sub" role="status">Checking configuration…</p>
    </form>
    <form id="fsn-token-form" autocomplete="off">
      <h3>Get API token</h3>
      <p class="sub">Enable FSN and save the environment before entering the credentials FSN provided.</p>
      <div class="bar">
        <label>FSN username <input id="fsn-username" maxlength="254" required disabled></label>
        <label>FSN password <input id="fsn-password" type="password" autocomplete="new-password" maxlength="1024" required disabled></label>
        <button id="fsn-get-token" type="submit" disabled>Get and save token</button>
      </div>
    </form>
    <div id="fsn-inbox" hidden>
      <h3>Development test orders</h3>
      <p class="sub">After the Development connection succeeds, ask FSN to send a test order. Check here for its order number.</p>
      <button id="fsn-check-inbox" type="button" disabled>Check test inbox</button>
      <div id="fsn-orders" aria-live="polite"></div>
    </div>
  </details></section>`;
  await bindFsnConnection();
}

async function bindFsnConnection() {
  const form = $("#fsn-settings"), enabled = $("#fsn-enabled"), environment = $("#fsn-environment");
  $("#fsn-notifications-link").onclick = () => { settingsPanel = "notifications"; return show("settings"); };
  const liveWireOut = $("#fsn-live-wire-out");
  const save = $("#fsn-save"), status = $("#fsn-status"), test = $("#fsn-test");
  const tokenForm = $("#fsn-token-form"), username = $("#fsn-username"), password = $("#fsn-password");
  const getToken = $("#fsn-get-token"), inbox = $("#fsn-inbox"), check = $("#fsn-check-inbox"), orders = $("#fsn-orders");
  const names = {development: "Development", production: "Production"};
  let settings, busy = false;

  function updateControls() {
    const unchanged = enabled.checked === settings.enabled && environment.value === settings.environment;
    const ready = settings.enabled && unchanged && !!settings.environment;
    enabled.disabled = environment.disabled = liveWireOut.disabled = save.disabled = busy;
    username.disabled = password.disabled = getToken.disabled = busy || !ready;
    test.disabled = busy || !ready || !settings.configured;
    inbox.hidden = settings.environment !== "development";
    check.disabled = test.disabled || inbox.hidden;
  }

  function displaySettings() {
    enabled.checked = settings.enabled;
    environment.value = settings.environment || "development";
    liveWireOut.checked = Boolean(settings.live_wire_out);
    username.value = settings.username || "";
    const connection = settings.configured ? `FSN ${names[settings.environment]} token configured.` : settings.message;
    status.textContent = settings.enabled ? connection : `Flower Shop Network is off. ${connection}`;
    updateControls();
  }

  async function run(label, operation) {
    if (busy) return;
    busy = true;
    updateControls();
    status.textContent = label;
    try { await operation(); }
    catch (err) { status.textContent = err.message; }
    finally {
      busy = false;
      updateControls();
    }
  }

  try {
    settings = await jget("/api/settings/fsn");
    if (!form.isConnected) return;
    displaySettings();
  } catch (err) {
    status.textContent = err.message;
    return;
  }

  enabled.onchange = environment.onchange = () => {
    orders.replaceChildren();
    updateControls();
  };
  form.onsubmit = event => {
    event.preventDefault();
    return run("Saving FSN settings…", async () => {
      const changes = {fsn_enabled: enabled.checked ? "1" : "0", fsn_environment: environment.value,
        fsn_live_wire_out: liveWireOut.checked};
      await jpost("/api/settings", changes);
      orders.replaceChildren();
      settings = await jget("/api/settings/fsn");
      displaySettings();
      if (typeof pollFsnAlerts === "function" && mayOpen("fsn-orders")) void pollFsnAlerts();
    });
  };
  tokenForm.onsubmit = event => {
    event.preventDefault();
    if (getToken.disabled) return;
    const credentials = {environment: settings.environment, username: username.value, password: password.value};
    password.value = "";
    return run("Requesting and verifying the FSN token…", async () => {
      const result = await jpost("/api/settings/fsn/token", credentials);
      username.value = "";
      settings.configured = true;
      status.textContent = result.environment === "development"
        ? "Development token verified and saved. You’re ready to ask FSN to send a test order."
        : "Production token verified and saved.";
    });
  };
  test.onclick = () => run("Testing the FSN connection…", async () => {
    const result = await jpost("/api/settings/fsn/test", {});
    status.textContent = `FSN ${names[result.environment]} connection succeeded.`;
  });
  check.onclick = () => run("Checking the FSN Development inbox…", async () => {
    orders.replaceChildren();
    const result = await jpost("/api/settings/fsn/test-inbox", {});
    status.textContent = result.orders.length
      ? `${formatCount(result.orders.length)} ${result.orders.length === 1 ? "order" : "orders"} in the Development inbox.`
      : "The Development inbox is empty.";
    if (result.orders.length) {
      orders.innerHTML = financeTable(result.orders,
        [["id", "FSN order"], ["status", "Status"], ["delivery_date", "Delivery date", "date"]], "FSN test orders");
    }
  });
}

function bindAddressShortcutSettings(section) {
  const form = section.querySelector("form");
  const addButton = form.querySelector('button[type="submit"]');
  const cancel = section.querySelector("#cancel-shortcut-edit");
  const status = section.querySelector("#address-shortcut-status");
  const list = section.querySelector("#address-shortcut-list");
  let listRevision = 0;
  let editing = null;
  function edit(row) {
    editing = row?.entity_id ?? null;
    form.reset();
    addButton.textContent = row ? "Save changes" : "Add shortcut";
    cancel.hidden = !row;
    if (!row) return;
    const fields = savedIntakeAddress(row.full_address, {company: row.company, street: row.street,
      city: row.city, state: row.region, postal: row.postcode});
    for (const [name, value] of Object.entries({company: row.company, street: fields.street, city: fields.city,
      region: fields.state, postcode: fields.postal, country: fields.country, telephone: row.telephone})) {
      form.elements[name].value = value || "";
    }
    form.elements.company.focus();
  }

  async function refresh() {
    const revision = ++listRevision;
    const data = await jget("/api/shortcuts");
    if (!section.isConnected || revision !== listRevision) return;
    if (!Array.isArray(data.addresses)) throw new Error("Could not load address shortcuts.");
    list.innerHTML = data.addresses.length ? `<div class="table-scroll"><table class="grid">
      <thead><tr><th scope="col">Shortcut name</th><th scope="col">Address</th><th scope="col">Phone</th>
        <th scope="col">Actions</th></tr></thead>
      <tbody>${data.addresses.map(row => `<tr>
        <td>${esc(row.company || "Unnamed shortcut")}</td>
        <td>${esc(row.full_address || [row.street, row.city, row.postcode].filter(Boolean).join(", "))}</td>
        <td>${esc(row.telephone)}</td>
        <td><button class="mini" type="button" data-edit-shortcut="${esc(row.entity_id)}"
          aria-label="Edit ${esc(row.company || row.full_address || "address shortcut")}">Edit</button>
          <button class="mini" type="button" data-remove-shortcut="${esc(row.entity_id)}"
          aria-label="Remove ${esc(row.company || row.full_address || "address shortcut")}">Remove</button></td>
      </tr>`).join("")}</tbody></table></div>` : '<p class="sub">No address shortcuts yet.</p>';
    list.querySelectorAll("[data-remove-shortcut]").forEach(button => {
      button.onclick = () => change(`/api/settings/address-shortcuts/${button.dataset.removeShortcut}`, {}, "DELETE");
    });
    list.querySelectorAll("[data-edit-shortcut]").forEach(button => {
      button.onclick = () => edit(data.addresses.find(row => String(row.entity_id) === button.dataset.editShortcut));
    });
  }

  async function change(url, body, method) {
    const controls = [...form.elements, ...list.querySelectorAll("button")];
    controls.forEach(control => { control.disabled = true; });
    status.textContent = "";
    let saved = false;
    try {
      const result = await jpost(url, body, method);
      if (!result.ok) throw new Error("Sign in again to update address shortcuts.");
      saved = true;
      if (method !== "DELETE" || url.endsWith(`/${editing}`)) edit(null);
      status.textContent = {POST: "Address shortcut added.", PUT: "Address shortcut updated.",
        DELETE: "Address shortcut removed."}[method];
      await refresh();
    } catch (err) {
      status.textContent = saved ? "Change saved. Reopen Settings to refresh the list." : err.message;
    } finally {
      controls.forEach(control => { control.disabled = false; });
    }
  }

  form.onsubmit = event => {
    event.preventDefault();
    const endpoint = "/api/settings/address-shortcuts";
    change(editing === null ? endpoint : `${endpoint}/${editing}`, Object.fromEntries(new FormData(form)),
      editing === null ? "POST" : "PUT");
  };
  cancel.onclick = () => edit(null);
  refresh().catch(() => { if (listRevision === 1) list.textContent = "Could not load address shortcuts."; });
}

async function renderImportedDeliveryRates(target) {
  const data = await jget("/api/delivery-charges").catch(() => null);
  if (!target.isConnected) return;
  if (!Array.isArray(data?.zip)) {
    target.textContent = "Imported delivery rates are unavailable.";
    return;
  }
  target.innerHTML = `<div class="table-scroll"><table class="grid">
    <thead><tr><th>ZIP</th><th>Price</th><th>Cost</th><th>Tax rate</th></tr></thead>
    <tbody>${data.zip.map(row => `<tr><td>${esc(row.dest_zip)}</td><td>${money(row.price)}</td>
      <td>${money(row.cost)}</td><td>${esc(row.tax_rate)}</td></tr>`).join("")}</tbody></table></div>
    <p class="sub">${(data.distance || []).length} imported distance rates</p>`;
}

async function renderSettingsReference(refData, importedSettings) {
  const [pu, sc, ec] = await Promise.all([
    jget("/api/pos-users").catch(() => ({})),
    jget("/api/shortcuts").catch(() => ({})),
    jget("/api/email-campaigns").catch(() => ({})),
  ]);
  if (!refData.isConnected) return;
  refData.innerHTML = `
    <section><h3>POS users / drivers (${(pu.rows || []).length})</h3>
        <table class="grid"><thead><tr><th>name</th><th>email</th><th>phone</th><th>driver</th></tr></thead>
        <tbody>${(pu.rows || []).map(u => `<tr><td>${esc(u.name)}</td><td>${esc(u.email || "")}</td><td>${esc(u.telephone || "")}</td><td>${u.is_driver_only ? "driver" : ""}</td></tr>`).join("")}</tbody></table></section>
    <div class="cols">
      <section><h3>Card-message shortcuts (${(sc.messages || []).length})</h3>
        ${(sc.messages || []).map(m => `<div class="note">${esc(m.message)}</div>`).join("") || '<p class="sub">No matching records.</p>'}</section>
      <section><h3>Product shortcuts (${(sc.products || []).length})</h3>
        ${(sc.products || []).map(p => `<div class="note">${esc(p.description)}</div>`).join("") || '<p class="sub">No matching records.</p>'}</section>
    </div>
    <div class="cols">
      <section><h3>Email campaigns (${(ec.rows || []).length})</h3>
        ${(ec.rows || []).map(c => `<div class="note">${esc(c.name)} — ${esc(c.status)} — ${c.emails_sent} sent</div>`).join("") || '<p class="sub">No matching records.</p>'}
        <div class="sub">Imported campaign history is read-only</div></section>
      <section><h3>Gift cards</h3><p>View balances, issue and redeem gift cards in Accounting.</p><button type="button" data-tab="ledger-gifts">Open gift cards</button></section>
    </div>
    <div class="cols">
      <section><h3>Galleries</h3><p>Manage event gallery images in Events.</p><button type="button" data-tab="event-galleries">Open galleries</button></section>
      <section><h3>Customer feedback</h3><div id="fb-panel"><div class="sub">loading…</div></div></section>
    </div>
    ${importedSettings.length ? `<section><details><summary>Imported settings</summary>
      ${importedSettings.map(settingField).join("")}<div class="bar"><button type="button" data-save-settings>
        Save imported settings</button></div></details></section>` : ""}`;
  renderFeedbackPanel();
}

async function renderGiftCardsPanel() {
  const d = await jget("/api/gift-cards").catch(() => ({rows: []}));
  const gc = $("#gc-panel");
  if (!gc) return;
  gc.innerHTML = `
    <table class="grid"><thead><tr><th>code</th><th>amount</th><th>balance</th><th>recipient</th><th>status</th><th>redeem</th></tr></thead>
    <tbody>${(d.rows || []).map(r => `<tr>
      <td>${esc(r.code)}</td><td class="num">${money(r.amount)}</td><td class="num">${money(r.balance)}</td><td>${esc(r.recipient || "")}</td><td>${esc(r.status)}</td>
      <td><button class="mini gc-redeem" data-gid="${r.id}" data-balance="${r.balance}">redeem</button></td></tr>`).join("")}</tbody></table>
    <div class="bar"><input id="gc-code" placeholder="code (blank = auto)" style="flex:1">
      <input id="gc-amount" type="number" step="0.01" placeholder="amount *">
      <input id="gc-recipient" placeholder="recipient" style="flex:1">
      <button id="gc-issue">issue</button></div>`;
  gc.querySelectorAll(".gc-redeem").forEach(button => {
    const cardId = button.dataset.gid;
    const storageKey = `pos-gift-card-redemption:${cardId}`;
    let pending = JSON.parse(sessionStorage.getItem(storageKey) || "null");
    const showRetry = () => { button.textContent = `Retry ${money(pending.amount) || pending.amount} redemption`; };
    if (pending) showRetry();
    button.onclick = async () => {
      if (button.disabled) return;
      if (!pending) {
        const amount = prompt("redeem amount:", "");
        if (!amount) return;
        pending = {amount, request_key: uniquePaymentKey()};
      }
      button.disabled = true;
      showRetry();
      try {
        sessionStorage.setItem(storageKey, JSON.stringify(pending));
        const result = await jpost(`/api/gift-cards/${cardId}/redeem`, pending);
        sessionStorage.removeItem(storageKey);
        toast("redeemed — balance " + money(result.balance));
        await renderGiftCardsPanel();
      } catch (error) {
        if ([400, 404, 409].includes(error.status) && typeof error.details?.error === "string") {
          sessionStorage.removeItem(storageKey);
          pending = null;
          button.textContent = "redeem";
        }
        toast(error.message, false);
      } finally {
        button.disabled = false;
      }
    };
  });
  const issueButton = $("#gc-issue");
  const code = $("#gc-code"), amount = $("#gc-amount"), recipient = $("#gc-recipient");
  const issueStorageKey = "pos-gift-card-issue";
  let issue = JSON.parse(sessionStorage.getItem(issueStorageKey) || "null");
  function showPendingIssue() {
    code.disabled = amount.disabled = recipient.disabled = Boolean(issue);
    issueButton.textContent = issue ? "Retry gift card issue" : "issue";
    if (issue) {
      code.value = issue.code || "";
      amount.value = issue.amount;
      recipient.value = issue.recipient;
    }
  }
  showPendingIssue();
  issueButton.onclick = async () => {
    if (issueButton.disabled) return;
    issue ??= {code: code.value.trim() || null, amount: amount.value, recipient: recipient.value.trim(),
               request_key: uniquePaymentKey()};
    issueButton.disabled = true;
    showPendingIssue();
    try {
      sessionStorage.setItem(issueStorageKey, JSON.stringify(issue));
      const card = await jpost("/api/gift-cards", issue);
      sessionStorage.removeItem(issueStorageKey);
      toast(`Gift card ${card.code} issued.`);
      await renderGiftCardsPanel();
    } catch (error) {
      if ([400, 409].includes(error.status) && typeof error.details?.error === "string") {
        sessionStorage.removeItem(issueStorageKey);
        issue = null;
      }
      showPendingIssue();
      toast(error.message, false);
    } finally {
      issueButton.disabled = false;
    }
  };
}
async function renderGalleriesPanel() {
  const d = await jget("/api/galleries").catch(() => ({rows: []}));
  const gal = $("#gal-panel");
  if (!gal) return;
  const galleries = d.rows || [];
  gal.innerHTML = (galleries.map(g => `
    <div class="note"><b>${esc(g.name)}</b>${g.description ? " — " + esc(g.description) : ""}
      <div class="bar" id="gal-imgs-${g.id}"><span class="sub">loading images…</span></div>
      <div class="bar"><input type="file" id="gal-up-${g.id}" multiple accept="image/*" style="flex:1">
        <button class="mini gal-up-btn" data-gid="${g.id}">upload</button></div></div>`).join(""))
    + `<div class="bar"><input id="gal-name" placeholder="gallery name *" style="flex:1">
       <input id="gal-desc" placeholder="description" style="flex:1">
       <button id="gal-add">add</button></div>`;
  for (const g of galleries) {
    jget(`/api/galleries/${g.id}/images`).then(imgs => {
      const el = $(`#gal-imgs-${g.id}`);
      if (el) el.innerHTML = (imgs.rows || []).length
        ? (imgs.rows.map(im => `<img src="/api/gallery-image/${im.id}" style="max-height:80px;max-width:80px;margin:2px" alt="${esc(im.name)}">`).join(""))
        : '<span class="sub">no images</span>';
    }).catch(() => {});
    const btn = $(`#gal-up-${g.id}`);
    if (btn) btn.previousElementSibling && null;  // no-op guard
    const upBtn = document.querySelector(`.gal-up-btn[data-gid="${g.id}"]`);
    if (upBtn) upBtn.onclick = async () => {
      const inp = document.getElementById(`gal-up-${g.id}`);
      if (!inp.files.length) { toast("choose image(s) first", false); return; }
      const fd = new FormData();
      for (const f of inp.files) fd.append("file", f);
      const r = await fetch(`/api/galleries/${g.id}/images`, {method: "POST", body: fd, credentials: "same-origin"});
      if (r.ok) { toast("images uploaded"); renderGalleriesPanel(); }
      else toast("upload failed", false);
    };
    const addBtn = document.getElementById("gal-add");
    if (addBtn) addBtn.onclick = () => {};
  }
  $("#gal-add").onclick = async () => {
    const body = {name: $("#gal-name").value.trim(), description: $("#gal-desc").value.trim()};
    try { await jpost("/api/galleries", body); toast("gallery added"); renderGalleriesPanel(); }
    catch (err) { toast(err.message, false); }
  };
}
async function renderFeedbackPanel() {
  const d = await jget("/api/feedback").catch(() => ({rows: []}));
  const fb = $("#fb-panel");
  if (!fb) return;
  fb.innerHTML = `
    <table class="grid"><thead><tr><th>customer</th><th>message</th><th>status</th></tr></thead>
    <tbody>${(d.rows || []).map(r => `<tr><td>${esc(r.customer_name || "")}</td><td>${esc(r.message)}</td><td>${esc(r.status)}</td></tr>`).join("")}</tbody></table>
    <div class="bar"><input id="fb-name" placeholder="customer name" style="flex:1">
      <input id="fb-msg" placeholder="message *" style="flex:2">
      <button id="fb-add">add</button></div>`;
  $("#fb-add").onclick = async () => {
    const body = {customer_name: $("#fb-name").value.trim(), message: $("#fb-msg").value.trim()};
    try { await jpost("/api/feedback", body); toast("feedback added"); renderFeedbackPanel(); }
    catch (err) { toast(err.message, false); }
  };
}

/* ---------- misc wiring ---------- */
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
$("#global-search").addEventListener("submit", event => {
  event.preventDefault();
  const query = $("#q").value.trim();
  if (query.length >= 1) renderGlobalSearch(query);
});
async function renderGlobalSearch(q, returnTo, options = {}) {
  if (activeIntakeDraft && !await leaveIntakeDraft()) return;
  state.tab = "search";
  setWorkspace("search");
  setMenu(false);
  $("#view").innerHTML = '<p class="loading">Searching…</p>';
  const target = $("#view").firstElementChild;
  let d;
  try {
    const params = new URLSearchParams({q, orders_page: options.ordersPage || 1, customers_page: options.customersPage || 1});
    d = await jget("/api/search?" + params);
    if (!d.orders) throw new Error(d.error || "Search is unavailable.");
  } catch (error) {
    if (target.isConnected) target.textContent = error.message;
    return;
  }
  if (!target.isConnected) return;
  const orderRows = d.orders.map(o => `<tr data-eid="${o.entity_id}">
      <td class="num"><button type="button" class="text-button" aria-label="Open order ${esc(o.increment_id)}">${esc(o.increment_id)}</button>${cardMatchBadge(o)}</td><td>${esc(o.detail_status)}</td>
      <td>${esc(dateTimeLabel(o.created_at, o.source === "clone", o.selling_location_id ?? 1))}</td><td class="num">${financeMoney(o.grand_total)}</td>
      <td>${searchCustomerReference(o)}</td><td class="sub">${esc([o.snippet, o.items_summary].filter(Boolean).join(" · "))}</td></tr>`).join("");
  const canOpenCustomers = mayOpen("customers");
  const custRows = d.customers.map(c => `<tr${canOpenCustomers ? ` data-cid="${c.customer_id}"` : ""}>
      <td>${canOpenCustomers ? `<button type="button" class="text-button">${esc(c.name || "Customer account")}</button>` : esc(c.name)}</td>
      <td>${esc(c.company || "")}</td><td>${esc(c.email || "")}</td><td>${esc(c.phone || "")}</td>
      <td>${esc([c.street, c.city, c.state, c.zip].filter(Boolean).join(", "))}</td></tr>`).join("");
  const prodRows = d.products.map(p => `<tr>
      <td>${esc(p.name)}</td><td>${esc(p.sku || "")}</td><td>${esc(p.category || "")}</td>
      <td class="num">${money(p.price)}</td></tr>`).join("");
  const orderMeta = d.order_results || {total: d.orders.length, page: 1, page_size: 20};
  const customerMeta = d.customer_results || {total: d.customers.length, page: 1, page_size: 20};
  const currentOptions = {...options, ordersPage: orderMeta.page, customersPage: customerMeta.page};
  const scope = options.scope || (/^card:/i.test(q) ? "orders" : "all");
  $("#view").innerHTML = `
    ${pageHeading(`Search: “${esc(q)}”`)}
    <nav class="bar" aria-label="Search result types">${[["all", "All results"], ["customers", `Customers (${customerMeta.total})`], ["orders", `Orders (${orderMeta.total})`]].map(([kind,label]) =>
      `<button type="button" class="tab${scope === kind ? " active" : ""}" data-search-scope="${kind}" aria-pressed="${scope === kind}">${esc(label)}</button>`).join("")}${cardSearchToggle(q)}</nav>
    <section data-search-group="customers" ${scope === "orders" ? "hidden" : ""}><h3>Customers (${customerMeta.total})</h3>
      ${custRows ? searchTable(["Customer", "Company", "Email", "Phone", "Address"], custRows) : `<p class="sub">${d.can_search_customers === false ? "Customer search is not available for this role." : "No matching customers."}</p>`}
      ${searchResultPager("customers", customerMeta)}</section>
    <section data-search-group="orders" ${scope === "customers" ? "hidden" : ""}><h3>Orders (${orderMeta.total})</h3>
      ${orderRows ? searchTable(["Order", "Status", "Order date", "Total", "Customer", "Recipient / order details"], orderRows) : `<p class="sub">${d.can_search_orders === false ? "Order search is not available for this role." : "No matching orders."}</p>`}
      ${searchResultPager("orders", orderMeta)}</section>
    ${prodRows ? `<section data-search-group="catalog" ${scope !== "all" ? "hidden" : ""}><h3>Catalog matches</h3>${searchTable(["Product", "SKU", "Category", "Price"], prodRows)}</section>` : ""}`;
  $("#view").querySelectorAll("[data-card-query]").forEach(button => button.onclick = () => {
    $("#q").value = button.dataset.cardQuery;
    return renderGlobalSearch(button.dataset.cardQuery);
  });
  $("#view").querySelectorAll("[data-search-scope]").forEach(button => button.onclick = () => {
    currentOptions.scope = button.dataset.searchScope;
    $("#view").querySelectorAll("[data-search-group]").forEach(group => {
      group.hidden = currentOptions.scope !== "all" && group.dataset.searchGroup !== currentOptions.scope;
    });
    $("#view").querySelectorAll("[data-search-scope]").forEach(tab => {
      tab.classList.toggle("active", tab === button);
      tab.setAttribute("aria-pressed", String(tab === button));
    });
  });
  $("#view").querySelectorAll("[data-search-page]").forEach(button => button.onclick = () => {
    const next = {...currentOptions, [button.dataset.searchKind === "orders" ? "ordersPage" : "customersPage"]: Number(button.dataset.searchPage)};
    return renderGlobalSearch(q, null, next);
  });
  $("#view").querySelectorAll("tr[data-eid]").forEach(tr => tr.onclick = () => openOrder(tr.dataset.eid,
    () => renderGlobalSearch(q, null, currentOptions)));
  bindSearchCustomerReferences($("#view"), () => renderGlobalSearch(q, null, currentOptions));
  const customerRows = [...$("#view").querySelectorAll("tr[data-cid]")];
  for (const row of customerRows) row.onclick = () => {
    const position = customerPosition(row.querySelector("button"), row.dataset.cid);
    return renderCustomerDetail(position.key, 1, () => renderGlobalSearch(q, position, currentOptions));
  };
  if (returnTo) {
    const fallback = $("#view h1");
    fallback.tabIndex = -1;
    restoreCustomerPosition(customerRows.find(row => row.dataset.cid === returnTo.key)?.querySelector("button"), fallback, returnTo);
  }
}
function searchResultPager(kind, meta) {
  if (meta.total <= meta.page_size) return "";
  const pages = Math.ceil(meta.total / meta.page_size);
  return `<div class="pager" aria-label="${kind === "customers" ? "Customer" : "Order"} search result pages">
    <button type="button" data-search-kind="${kind}" data-search-page="${meta.page - 1}" ${meta.page <= 1 ? "disabled" : ""}>Previous</button>
    <span>Page ${meta.page} of ${pages} · ${meta.total} matches</span>
    <button type="button" data-search-kind="${kind}" data-search-page="${meta.page + 1}" ${meta.page >= pages ? "disabled" : ""}>Next</button></div>`;
}

function searchTable(columns, rows) {
  return `<div class="table-scroll"><table class="grid"><thead><tr>${columns.map(label =>
    `<th scope="col">${esc(label)}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>`;
}
document.addEventListener("keydown", e => {
  if ((e.metaKey || e.ctrlKey) && e.key === "k") { e.preventDefault(); $("#q").focus(); }
  if (e.key === "Escape" && $("#sidebar").classList.contains("is-open")) { setMenu(false); $("#menu-toggle").focus(); }
});
startStaffWorkspace().then(() => {
  if (typeof startWebOrderAlerts === "function") startWebOrderAlerts();
  if (typeof startFsnOrderAlerts === "function") startFsnOrderAlerts();
  if (typeof startWireOutUpdates === "function") startWireOutUpdates();
  if (typeof phoneApp !== "undefined") void phoneApp.start();
}).catch(error => {
  $("#view").textContent = error.message;
});

terminalPrint.start();

async function editOrderItems(eid, onSaved, focusLine = null) {
  if (document.getElementById("order-items-editor")) return;
  const dialog = document.createElement("dialog");
  dialog.id = "order-items-editor";
  dialog.className = "order-catalog-picker";
  dialog.innerHTML = '<h2>Edit order items and pricing</h2><p>Loading order…</p><button type="button" data-close>Close</button>';
  document.body.append(dialog); dialog.showModal();
  let controller = null, timer = null, revision = 0, saving = false;
  dialog.addEventListener("close", () => { clearTimeout(timer); controller?.abort(); dialog.remove(); });
  dialog.addEventListener("cancel", event => { if (saving) event.preventDefault(); });
  dialog.querySelector("[data-close]").onclick = () => dialog.close();
  try {
    const data = await jget(`/api/order/${eid}/edit`);
    if (!dialog.isConnected) return;
    if (data.blocked) throw new Error(data.blocked);
    const locked = Boolean(data.pricing_locked), items = data.items.map(item => ({...item}));
    dialog.innerHTML = `<h2>Edit order items and pricing</h2>
      <p class="notice">${esc(data.pricing_locked || "Pricing changes recalculate tax, the ticket total and the customer's House Account balance.")}</p>
      <form><div data-edit-lines></div>
        ${locked ? "" : `<button type="button" class="secondary" data-add-line>Add item</button> <button type="button" class="secondary" data-add-catalog>Add from catalog</button><div class="intake-fields">${[
          ["delivery_charge", "Delivery charge"], ["wire_out_fee", "Wire service fee"], ["tips", "Tips"], ["discount_total", "Order discount"], ["tax_rate", "Tax rate (%)"]]
          .map(([key, label]) => `<label>${label}<input type="number" min="0" step="any" data-edit-charge="${key}" value="${esc(data.charges[key])}" required></label>`).join("")}
          <label><input type="checkbox" data-tax-delivery ${data.charges.tax_delivery ? "checked" : ""}> Tax delivery charge</label></div>`}
        <p data-edit-quote role="status"></p>
        <label>Edit reason <textarea name="reason" required maxlength="500"></textarea></label>
        <p data-edit-error class="err" role="alert"></p>
        <div class="bar"><button type="submit"${locked ? "" : " disabled"}>Save order changes</button><button type="button" class="secondary" data-close>Cancel</button></div>
      </form>`;
    const form = dialog.querySelector("form"), container = form.querySelector("[data-edit-lines]"), save = form.querySelector('[type="submit"]');
    const error = form.querySelector("[data-edit-error]"), quote = form.querySelector("[data-edit-quote]");
    const payload = () => ({digest: data.digest, items: items.map(item => Object.fromEntries(
      ["line_no", "name", "variant", "category", "sku", ...(locked ? [] : ["qty", "price", "discount"])].map(key => [key, item[key] ?? (key === "line_no" ? null : "")]))),
      ...(locked ? {} : {charges: {...Object.fromEntries([...form.querySelectorAll("[data-edit-charge]")].map(input => [input.dataset.editCharge, input.value])),
        tax_delivery: form.querySelector("[data-tax-delivery]").checked}})});
    async function refreshQuote() {
      if (locked) return;
      save.disabled = true; const request = ++revision;
      clearTimeout(timer); controller?.abort();
      quote.textContent = "Recalculating order…";
      timer = setTimeout(async () => {
        controller = new AbortController();
        try {
          const result = await jpost(`/api/order/${eid}/edit/quote`, payload(), "POST", controller.signal);
          if (!dialog.isConnected || request !== revision) return;
          quote.textContent = `Updated subtotal ${money(result.subtotal)} · Discount ${money(result.discount)} · Tax ${money(result.tax)} · Total ${money(result.grand_total)}`;
          save.disabled = false; error.textContent = "";
        } catch (failure) {
          if (dialog.isConnected && request === revision && failure.name !== "AbortError") { error.textContent = failure.message; quote.textContent = ""; }
        }
      }, 200);
    }
    function draw() {
      container.innerHTML = items.map((item, index) => `<fieldset data-item-index="${index}"><legend>Item ${index + 1}</legend><div class="intake-fields">
        ${[["name", "Description"], ["variant", "Additional description"], ["category", "Category"], ["sku", "SKU"]].map(([key, label]) =>
          `<label>${label}<input data-item-field="${key}" value="${esc(item[key])}" ${key === "name" ? "required" : ""}></label>`).join("")}
        ${[["qty", "Quantity"], ["price", "Unit price"], ["discount", "Line discount"]].map(([key, label]) => `<label>${label}<input type="number" min="0" step="any"
          data-item-field="${key}" value="${esc(item[key])}" ${locked ? "disabled" : "required"}></label>`).join("")}</div>
        ${locked ? "" : `<button type="button" class="secondary" data-replace-product="${index}">Choose product</button> <button type="button" class="text-button" data-remove-item="${index}">Remove item</button>`}</fieldset>`).join("");
      for (const input of container.querySelectorAll("[data-item-field]")) input.oninput = () => {
        items[Number(input.closest("fieldset").dataset.itemIndex)][input.dataset.itemField] = input.value;
        void refreshQuote();
      };
      for (const button of container.querySelectorAll("[data-replace-product]")) button.onclick = () => {
        const index = Number(button.dataset.replaceProduct);
        openOrderCatalogPicker(product => {
          Object.assign(items[index], {name: product.name, variant: "", category: product.category || "", sku: product.sku || "",
            product_id: product.fn_id || "", price: moneyAmount(product.price) ?? "", discount: 0});
          $("#order-catalog-picker")?.close();
          draw(); void refreshQuote();
        }, button);
      };
      for (const button of container.querySelectorAll("[data-remove-item]")) button.onclick = () => { items.splice(Number(button.dataset.removeItem), 1); draw(); void refreshQuote(); };
    }
    draw();
    for (const input of form.querySelectorAll("[data-edit-charge],[data-tax-delivery]")) input.oninput = () => refreshQuote();
    if (!locked) form.querySelector("[data-add-catalog]").onclick = event => openOrderCatalogPicker(product => {
      items.push({line_no: null, name: product.name, category: product.category || "", sku: product.sku || "", product_id: product.fn_id || "",
        qty: 1, price: moneyAmount(product.price) ?? "", discount: 0}); draw(); void refreshQuote();
    }, event.currentTarget);
    if (!locked) form.querySelector("[data-add-line]").onclick = () => { items.push({line_no: null, name: "", qty: 1, price: "", discount: 0}); draw(); void refreshQuote(); };
    form.querySelector("[data-close]").onclick = () => { if (!saving) dialog.close(); };
    const index = Math.max(0, items.findIndex(item => item.line_no === focusLine));
    container.querySelector(`[data-item-index="${index}"] [data-item-field="name"]`)?.focus();
    void refreshQuote();
    form.onsubmit = async event => {
      event.preventDefault(); if (saving || save.disabled || !form.reportValidity()) return;
      saving = true; clearTimeout(timer); controller?.abort(); ++revision;
      const controls = [...form.querySelectorAll("input,textarea,button")], disabled = controls.map(control => control.disabled);
      controls.forEach(control => { control.disabled = true; });
      try {
        await jpost(`/api/order/${eid}/edit`, {...payload(), reason: form.elements.reason.value});
        dialog.close(); toast(locked ? "Order text updated; amounts preserved" : "Order and account balance updated"); await onSaved();
      } catch (failure) { error.textContent = failure.message; controls.forEach((control, index) => { control.disabled = disabled[index]; }); saving = false; }
    };
  } catch (failure) {
    if (dialog.isConnected) { dialog.querySelector("p").textContent = failure.message; }
  }
}

let lateFeeAccountFilter = "";
let lateFeeShowHistory = false;
async function renderLateFees(page = 1) {
  const params = new URLSearchParams({page, pageSize: 100, account_key: lateFeeAccountFilter, history: lateFeeShowHistory ? "1" : "0"});
  const data = await jget('/api/accounting/late-fees?' + params);
  if (state.tab !== 'late-fees') return;
  const policy = data.policy;
  $('#view').innerHTML = `${pageHeading('Late fees')}
    <section class="panel"><h2>Late-fee rules</h2>
      <form id="late-fee-policy"><fieldset ${activeStaff.admin ? '' : 'disabled'}><div class="intake-fields">
        <label><input name="enabled" type="checkbox" ${policy.enabled ? 'checked' : ''}> Automatically apply late fees</label>
        <label>Fee per overdue invoice <select name="kind"><option value="fixed" ${policy.kind === 'fixed' ? 'selected' : ''}>Fixed amount</option><option value="percentage" ${policy.kind === 'percentage' ? 'selected' : ''}>Percentage of unpaid invoice</option></select></label>
        <label>Amount / percentage <input name="value" type="number" min="0" step="any" value="${esc(policy.value)}" required></label>
        <label>First fee: days after invoice due date <input name="days_overdue" type="number" min="1" max="3650" value="${policy.days_overdue}" required></label>
        <label><input name="taxable" type="checkbox" ${policy.taxable ? 'checked' : ''}> Apply the location sales-tax rate to late fees</label>
        <label>Repeat every N days (0 = once per invoice) <input name="repeat_days" type="number" min="0" max="3650" value="${policy.repeat_days}" required></label>
      </div><button type="submit">Save late-fee rules</button></fieldset></form>
      <p class="sub">Fees apply to verified unpaid invoices after their due date. Account credits reduce the amount subject to fees. Late fees never earn more late fees. Saving enabled rules can assess fees on currently overdue invoices. Repeat intervals charge the current period only, without backdating missed periods. Removing a fee keeps its history and prevents it returning in the same cycle.</p>
      <p id="late-fee-policy-status" role="status"></p>
    </section>
    <section class="panel"><h2>Late-fee history and outstanding fees</h2>
      <label><input id="late-fee-history" type="checkbox" ${lateFeeShowHistory ? "checked" : ""}> Show removed and paid fees</label>
      <div class="bar"><label>Customer account <input id="late-fee-customer" type="search" placeholder="Find a customer"></label><div id="late-fee-customer-results"></div>
        <button id="late-fee-clear-account" type="button" class="secondary" ${lateFeeAccountFilter ? '' : 'hidden'}>Show all accounts</button>
        <button id="late-fee-assess" type="button" class="secondary">Assess due fees now</button></div>
      <p>${lateFeeAccountFilter ? 'Account ' + esc(lateFeeAccountFilter) + ' · ' : ''}${formatCount(data.outstanding_count)} outstanding fees · ${money(data.outstanding_amount)}</p>
      <div class="bar"><button id="late-fee-remove-selected" type="button" class="secondary">Remove selected fees</button>
        <button id="late-fee-remove-all" type="button" class="secondary" ${data.outstanding_count ? '' : 'disabled'}>Remove all outstanding fees in this scope</button>
        <button id="late-fee-notify-selected" type="button" class="secondary">Send notices for selected accounts</button>
        <button id="late-fee-notify-all" type="button" class="secondary" ${data.account_keys?.length ? '' : 'disabled'}>Send all late-fee notices in this scope</button></div>
      <div class="table-scroll"><table class="grid"><thead><tr><th><input id="late-fee-select-all" type="checkbox" aria-label="Select all fees on this page"></th><th>Customer</th><th>Date</th><th>Source</th><th>Fee</th><th>Outstanding</th><th>Status / removal reason</th><th>Actions</th></tr></thead><tbody>
        ${data.rows.map(row => `<tr><td><input type="checkbox" data-late-fee="${esc(row.id)}" ${row.remaining_cents > 0 ? "" : "disabled"} aria-label="Select fee for ${esc(row.name)}"></td><td>${esc(row.name)}</td><td>${esc(dateLabel(row.date, 'short'))}</td><td>${esc(row.source)}${row.invoice_reference ? " · #" + esc(row.invoice_reference) : ""}</td>
          <td class="num">${money(row.amount_cents / 100)}</td><td class="num">${money(row.remaining_cents / 100)}</td><td>${esc(row.status)}${row.reason ? " · " + esc(row.reason) : ""}${row.removed_by ? " · " + esc(row.removed_by) : ""}</td><td>
          ${row.fee_invoice_id ? `<button type="button" class="mini" data-late-invoice="${row.fee_invoice_id}">View fee invoice</button>` : ''}
          <button type="button" class="mini" data-late-remove="${esc(row.id)}" ${row.remaining_cents > 0 ? "" : "disabled"}>Remove fee</button>
          <button type="button" class="mini" data-late-notify="${esc(row.account_key)}" ${row.remaining_cents > 0 ? "" : "disabled"}>Send notice</button></td></tr>`).join('') || '<tr><td colspan="8">No late fees in this scope.</td></tr>'}
      </tbody></table></div>
      <div class="bar"><button type="button" id="late-fee-prev" class="secondary" ${page <= 1 ? 'disabled' : ''}>Previous</button><span>Page ${page} · ${formatCount(data.total)} fees</span><button type="button" id="late-fee-next" class="secondary" ${page * data.pageSize >= data.total ? 'disabled' : ''}>Next</button></div>
      <p class="sub">New POS late fees can be paid from House accounts due using Apply payment. Imported fees remain part of their imported balance snapshot. Removed charges stay in the account ledger as adjustments.</p>
      <p id="late-fee-status" role="status"></p>
    </section>${statementReviewDialog()}
    <dialog id="late-fee-remove-dialog"><h2>Remove late fees</h2><p data-removal-summary></p><form><label>Reason <textarea name="reason" required maxlength="500"></textarea></label>
      <p data-removal-error role="alert"></p><div class="bar"><button type="submit">Remove fees</button><button type="button" data-cancel class="secondary">Cancel</button></div></form></dialog>`;
  const selectedIds = () => [...$$('[data-late-fee]:checked')].map(input => input.dataset.lateFee);
  const selectedRows = () => data.rows.filter(row => selectedIds().includes(row.id));
  const review = bindStatementReview($('#statement-email-dialog'));
  const notify = keys => keys.length ? review('Late-fee notice with updated account statement', {account_keys: [...new Set(keys)], notice: 'late_fee'}) : toast('Select at least one customer fee.', false);
  bindAccountLookup($('#late-fee-customer'), $('#late-fee-customer-results'), profile => { lateFeeAccountFilter = profile.account_key || 'customer:' + profile.customer_id; void renderLateFees(); }, null, true);
  $('#late-fee-clear-account').onclick = () => { lateFeeAccountFilter = ''; void renderLateFees(); };
  $('#late-fee-history').onchange = event => {lateFeeShowHistory = event.target.checked; void renderLateFees();};
  $('#late-fee-select-all').onchange = event => $$('[data-late-fee]:not(:disabled)').forEach(input => {input.checked = event.target.checked;});
  $('#late-fee-prev').onclick = () => renderLateFees(page - 1);
  $('#late-fee-next').onclick = () => renderLateFees(page + 1);
  $('#late-fee-assess').onclick = async event => {
    event.currentTarget.disabled = true;
    try { const result = await jpost('/api/accounting/late-fees/assess', {}); toast(`${result.assessed} late fees assessed`); await renderLateFees(); }
    catch (error) { $('#late-fee-status').textContent = error.message; event.target.disabled = false; }
  };
  $('#late-fee-policy').onsubmit = async event => {
    event.preventDefault();
    const form = event.currentTarget, button = form.querySelector('[type="submit"]'); button.disabled = true;
    try {
      const result = await jpost('/api/accounting/late-fees/policy', {enabled: form.elements.enabled.checked, taxable: form.elements.taxable.checked, kind: form.elements.kind.value, value: form.elements.value.value,
        days_overdue: Number(form.elements.days_overdue.value), repeat_days: Number(form.elements.repeat_days.value)});
      toast(`Late-fee rules saved · ${result.assessed} fees assessed`); await renderLateFees();
    } catch (error) { $('#late-fee-policy-status').textContent = error.message; button.disabled = false; }
  };
  async function removeFees(rows, all = false) {
    if (!rows.length && !all) { toast('Select at least one fee.', false); return; }
    const dialog = $('#late-fee-remove-dialog'), form = dialog.querySelector('form'), error = dialog.querySelector('[data-removal-error]');
    const count = all ? data.outstanding_count : rows.length;
    const amount = all ? data.outstanding_amount : rows.reduce((sum, row) => sum + row.remaining_cents, 0) / 100;
    dialog.querySelector('[data-removal-summary]').textContent = `Remove ${count} outstanding late fees totaling ${money(amount)}? Existing payments will stay recorded.`;
    form.reset(); error.textContent = ''; dialog.showModal(); form.elements.reason.focus();
    dialog.querySelector('[data-cancel]').onclick = () => dialog.close();
    form.onsubmit = async event => {
      event.preventDefault(); const buttons = [...form.querySelectorAll('button')]; buttons.forEach(button => {button.disabled = true;});
      try { await jpost('/api/accounting/late-fees/remove', {...(all ? {all_outstanding: true, digest: data.digest} : {ids: rows.map(row => row.id)}), account_key: lateFeeAccountFilter, reason: form.elements.reason.value});
        dialog.close(); toast('Late fees removed'); await renderLateFees(); }
      catch (failure) { error.textContent = failure.message; buttons.forEach(button => {button.disabled = false;}); }
    };
  }
  $('#late-fee-remove-selected').onclick = () => removeFees(selectedRows());
  $('#late-fee-remove-all').onclick = () => removeFees([], true);
  $('#late-fee-notify-selected').onclick = () => notify(selectedRows().map(row => row.account_key));
  $('#late-fee-notify-all').onclick = () => notify(data.account_keys || []);
  for (const button of $$('[data-late-remove]')) button.onclick = () => removeFees(data.rows.filter(row => row.id === button.dataset.lateRemove));
  for (const button of $$('[data-late-notify]')) button.onclick = () => notify([button.dataset.lateNotify]);
  for (const button of $$('[data-late-invoice]')) button.onclick = () => openOrder(Number(button.dataset.lateInvoice));
}



function customerProfileChanges() {
  if (!cust?.intakeBaseline) return {};
  return Object.fromEntries(Object.entries(senderCustomerProfile()).filter(([key, value]) => value !== cust.intakeBaseline[key]));
}

async function reviewCustomerUpdate() {
  const fields = customerProfileChanges();
  if (!Object.keys(fields).length) return {};
  const buyer = cust;
  const labels = {attention:"Attn", name:"Name", email:"Email", phone:"Primary phone", phone_home:"Home phone", phone_cell:"Cell phone",
    street:"Street", city:"City", state:"State", zip:"ZIP / postal code", country:"Country", company:"Company"};
  const dialog = document.createElement("dialog");
  dialog.className = "customer-update-dialog";
  dialog.setAttribute("aria-labelledby", "customer-update-title");
  dialog.innerHTML = `<h2 id="customer-update-title">Update the customer record?</h2>
    <p>You changed the contact details for ${esc(buyer.name)}. Choose whether to save them to this customer’s record.</p>
    <div class="table-scroll"><table class="grid"><thead><tr><th>Field</th><th>Saved details</th><th>New details</th></tr></thead>
    <tbody>${Object.entries(fields).map(([key, value]) => `<tr><th>${esc(labels[key] || key)}</th><td>${esc(buyer.intakeBaseline[key] || "—")}</td><td>${esc(value || "Cleared")}</td></tr>`).join("")}</tbody></table></div>
    <p class="bar"><button type="button" data-choice="update" class="primary">Update customer &amp; save order</button>
    <button type="button" data-choice="order">Use for this order only</button><button type="button" data-choice="cancel">Return to editing</button></p>`;
  document.body.append(dialog);
  return new Promise(resolve => {
    let finished = false;
    const finish = choice => {
      if (finished) return;
      finished = true; dialog.close(); dialog.remove();
      resolve(choice === "update" ? {customer_update:{expected_revision:buyer.record_revision, fields}}
        : choice === "order" ? {} : null);
    };
    dialog.addEventListener("cancel", event => {event.preventDefault();finish("cancel");});
    dialog.querySelectorAll("[data-choice]").forEach(button => button.onclick = () => finish(button.dataset.choice));
    dialog.showModal();
  });
}

function cashTenderFields(id) {
  return `<label hidden>Cash received<input id="${id}" name="cash_received" type="number" inputmode="decimal" min="0" step="0.01" placeholder="Exact payment amount" disabled>
    <output class="sub" data-cash-change aria-live="polite"></output></label>`;
}

function cashPaymentData(method, input, total) {
  if (method !== "cash") return {};
  const quote = POSCommon.cashQuote(total, input.value);
  return quote ? {cash_received:(quote.received_cents / 100).toFixed(2)} : {};
}

function bindCashTender(method, input, getTotal, amountInput = null) {
  const label = input.closest("label"), output = label.querySelector("[data-cash-change]");
  const update = () => {
    const cash = method.value === "cash";
    label.hidden = !cash; input.disabled = !cash;
    input.setCustomValidity(""); output.textContent = "";
    if (!cash) return;
    const total = getTotal();
    if (total === null || total === undefined || total === "") {output.textContent = "Enter a payment amount to calculate change.";return;}
    try {
      const data = cashPaymentData(method.value, input, total);
      output.textContent = "Change expected: " + money((Math.round(Number(data.cash_received)*100) - Math.round(Number(total)*100)) / 100);
    } catch (err) {output.textContent = err.message; input.setCustomValidity(err.message);}
  };
  input.refreshCash = update;
  method.addEventListener("change", update); input.addEventListener("input", update);
  amountInput?.addEventListener("input", update);
  update();
  return update;
}

function cashChangeText(result) {
  return result.cash_change_cents == null ? "" : " · Change " + money(result.cash_change_cents / 100);
}

function cashTenderSummary(result) {
  return result.cash_received_cents == null ? "" : `<p class="sub">Cash received ${money(result.cash_received_cents / 100)} · Change ${money(result.cash_change_cents / 100)}</p>`;
}


function syncDeliveryFeeOverride() {
  const status = $("#delivery-fee-status"), reset = $("#delivery-fee-reset");
  if (!status || !reset) return;
  status.hidden = reset.hidden = !deliveryFeeOverride;
  status.textContent = deliveryFeeOverride ? "Manual delivery fee" + (deliveryRoute?.charge != null ? " · Calculated fee " + money(deliveryRoute.charge) : "") : "";
}



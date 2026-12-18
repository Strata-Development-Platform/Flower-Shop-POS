/* Shared workspace shell and views backed by the existing POS APIs. */
"use strict";

const WORKSPACES = {
  today: ["garden", "Daily work", "Today"],
  "web-orders": ["garden", "Daily work", "Web Orders"],
  orders: ["garden", "Daily work", "Orders"],
  "cod-orders": ["counter", "Counter", "Outstanding COD"],
  "fsn-orders": ["wire", "Wire Services", "Flower Shop Network"],
  "fsn-florists": ["wire", "Wire Services", "Find florists"],
  "fsn-history": ["wire", "Wire Services", "Order history"],
  standing: ["garden", "Daily work", "Standing orders"],
  customers: ["garden", "Shop", "Customers"],
  catalog: ["garden", "Shop", "Catalog"],
  "customer-duplicates": ["garden", "Administration", "Merge duplicate customers"],
  settings: ["garden", "Settings", "Settings"],
  "wire-services": ["garden", "Settings", "Wire Service settings"],
  new: ["counter", "Counter", "Take Order"],
  drafts: ["counter", "Counter", "Draft Orders"],
  deliveries: ["dispatch", "Deliveries", "Master Delivery List"],
  pipeline: ["events", "Events", "Pipeline"],
  proposals: ["events", "Events", "Proposals"],
  "event-galleries": ["events", "Events", "Galleries"],
  "event-calendar": ["events", "Events", "Calendar"],
  ledger: ["ledger", "Accounting", "Daily review"],
  "late-fees": ["house", "House accounts", "Late fees"],
  "wire-ledger": ["ledger", "Accounting", "Wire Service ledger"],
  reports: ["ledger", "Accounting", "Reports"],
  "ledger-tax": ["ledger", "Accounting", "Sales tax"],
  "ledger-house": ["house", "House accounts", "Activity"],
  "ledger-house-invoices": ["house", "House accounts", "Invoices"],
  "ledger-aging": ["house", "House accounts", "Aging"],
  "ledger-receivables": ["house", "House accounts", "House accounts due"],
  "ledger-review": ["ledger", "Accounting", "Review"],
  "ledger-gifts": ["ledger", "Accounting", "Gift cards"],
  billing: ["ledger", "Accounting", "Vendor invoices"],
  search: ["garden", "Shop", "Search results"],
  "delivery-history": ["dispatch", "Deliveries", "Delivery History"],
  "delivery-log-admin": ["dispatch", "Administration", "Driver access & locations"],
  "staff-admin": ["people", "Employees", "Identity & access"],
  "store-locations": ["garden", "Settings", "Store locations"],
  "branch-settings": ["garden", "Settings", "Location settings"],
  profile: ["garden", "Staff", "My account"],
  production: ["dispatch", "Deliveries", "Production"],
  "driver-stops": ["dispatch", "Deliveries", "My delivery stops"],
  collections: ["house", "House accounts", "House accounts due"],
  "branch-closeout": ["ledger", "Accounting", "Branch collections"],
  payroll: ["timeclock", "Administration", "Payroll"],
  "timeclock-dashboard": ["timeclock", "Administration", "Timeclock Dashboard"],
  "timeclock-mine": ["timeclock", "Staff", "My Timeclock"],
};
const WORKSPACE_MENUS = {
  people: [["staff-admin","Employees & locations"],["timeclock-dashboard","Time review"],["payroll","Payroll"]],
  dispatch: [["deliveries","Master list"],["production","Production"],["delivery-history","History"],["driver-stops","My stops"],["delivery-log-admin","Driver access"]],
  house: [["ledger-receivables","House accounts due"],["collections","House accounts due"],["ledger-house","Activity"],["ledger-house-invoices","Invoices"],["ledger-aging","Aging"],["late-fees","Late fees"],["ledger-review","Review"]],
  wire: [["fsn-orders", "Inbox"], ["fsn-florists", "Find florists"], ["fsn-history", "Order history"]],
  counter: [["new", "Take Order"], ["drafts", "Draft Orders"], ["orders", "Orders"], ["customers", "Customers"]],
  events: [["proposals", "List"], ["pipeline", "Pipeline"], ["event-galleries", "Galleries"], ["event-calendar", "Calendar"]],
  ledger: [["ledger", "Daily review"], ["reports", "Reports"], ["ledger-tax", "Sales tax"],
    ["ledger-receivables", "House accounts due"], ["collections", "House accounts due"], ["branch-closeout", "Branch collections"],
    ["ledger-review", "Review"],
    ["wire-ledger", "Wire Service ledger"], ["ledger-gifts", "Gift cards"], ["billing", "Vendor invoices"]],
};

function setMenu(open) {
  $("#sidebar").classList.toggle("is-open", open);
  $("#menu-toggle").setAttribute("aria-expanded", String(open));
  $("#menu-scrim").hidden = !open;
  $(".workspace").inert = open;
  if (open) $("#shop-brand-home").focus();
}

function setAdminExpanded(open) {
  const toggle = $("#admin-toggle");
  toggle.setAttribute("aria-expanded", String(open));
  if (!open && toggle.classList.contains("active")) toggle.setAttribute("aria-current", "true");
  else toggle.removeAttribute("aria-current");
  $("#admin-options").hidden = !open;
}

function adminTab(tab) {
  return [...$$("#admin-options [data-tab]")].some(button => button.dataset.tab === tab);
}

function settingsTab(tab) {
  return ["settings", "store-locations", "branch-settings", "wire-services", "wire-ledger", "fsn-orders", "fsn-florists", "fsn-history"].includes(tab);
}

function syncSettingsNavigation() {
  const settings = $("#nav-settings"), wire = $("#nav-wire-services");
  if (!settings || !wire) return;
  wire.hidden = !wire.querySelector("[data-tab]:not([hidden])");
  if (wire.hidden) wire.open = false;
  settings.hidden = !settings.querySelector(":scope > [data-tab]:not([hidden])") && wire.hidden;
  if (settings.hidden) settings.open = false;
}

function bindAdminNavigation() {
  const options = $$("#admin-options [data-tab]:not([hidden])");
  $("#nav-admin").hidden = !options.length;
  window.addEventListener("hashchange", () => {
    const tab = location.hash.slice(1);
    if ((adminTab(tab) || settingsTab(tab)) && mayOpen(tab)) show(tab);
  });
  if (!options.length) return;
  const preference = `flower-pos:admin-expanded:${activeStaff.staff_id}`;
  const toggle = $("#admin-toggle");
  try { setAdminExpanded(localStorage.getItem(preference) === "true"); }
  catch { setAdminExpanded(false); }
  toggle.onclick = () => {
    const open = toggle.getAttribute("aria-expanded") !== "true";
    setAdminExpanded(open);
    try { localStorage.setItem(preference, String(open)); }
    catch { /* Navigation still works without browser storage. */ }
  };
}

function setWorkspace(tab, page = tab) {
  const [workspace, title, label] = WORKSPACES[tab];
  document.body.dataset.workspace = workspace;
  document.body.dataset.page = page;
  $("#workspace-name").textContent = title;
  $("#page-name").textContent = label;
  const sidebarButtons = [...$$("#tabs [data-tab]")];
  const sidebarTab = tab === "collections" && mayOpen("ledger-receivables") ? "ledger-receivables" :
    sidebarButtons.some(button => button.dataset.tab === tab) ? tab :
    workspace === "events" ? "proposals" : workspace === "house" ? (mayOpen("ledger-receivables") ? "ledger-receivables" : "collections") : workspace === "ledger" ? "ledger" :
      workspace === "wire" ? "fsn-orders" : tab;
  const wireMenu = $("#nav-wire-services");
  const settingsMenu = $("#nav-settings");
  const inSettings = settingsTab(tab);
  if (inSettings && settingsMenu) settingsMenu.open = true;
  if ((workspace === "wire" || tab === "wire-services" || tab === "wire-ledger") && wireMenu) wireMenu.open = true;
  for (const button of sidebarButtons) {
    const active = button.dataset.tab === sidebarTab;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  const inAdmin = adminTab(tab);
  $("#admin-toggle").classList.toggle("active", inAdmin);
  if (inAdmin) {
    setAdminExpanded(true);
  }
  if (inAdmin || inSettings) {
    if (location.hash !== `#${tab}`) history.replaceState(null, "", `#${tab}`);
  } else if (adminTab(location.hash.slice(1)) || settingsTab(location.hash.slice(1))) {
    history.replaceState(null, "", location.pathname + location.search);
  }
  if (!inAdmin) $("#admin-toggle").removeAttribute("aria-current");
  const menu = $("#workspace-tabs");
  const entries = (WORKSPACE_MENUS[workspace] || []).filter(([key]) => mayNavigate(key));
  menu.hidden = !entries.length;
  menu.innerHTML = entries.map(([key, name]) =>
    `<button type="button" class="tab${key === tab || tab === "collections" && key === "ledger-receivables" ? " active" : ""}" data-tab="${key}"${key === tab || tab === "collections" && key === "ledger-receivables" ? ' aria-current="page"' : ""}>${name}</button>`).join("");
}

async function loadWorkspaceBrand() {
  try {
    const rows = await jget("/api/settings?view=location");
    const name = rows.find(row => row.key === "shop_name")?.value;
    $("#brand-name").textContent = name || "Flower Shop";
    document.title = `${name || "Flower Shop"} · POS`;
    const logo = $("#brand-logo");
    if (rows.find(row => row.key === "shop_logo_configured")?.value === "1") {
      logo.onload = () => { logo.hidden = false; logo.previousElementSibling.hidden = true; };
      logo.src = `/api/settings/shop-logo?v=${Date.now()}`;
    } else {
      logo.hidden = true;
      logo.previousElementSibling.hidden = false;
      logo.removeAttribute("src");
    }
  } catch {
    // The initial brand remains visible while settings are unavailable.
  }
}

function businessDay(timeZone = "America/New_York") {
  const parts = new Intl.DateTimeFormat("en-US", {timeZone, year: "numeric", month: "2-digit", day: "2-digit"})
    .formatToParts(new Date());
  const values = Object.fromEntries(parts.map(({type, value}) => [type, value]));
  return `${values.year}-${values.month}-${values.day}`;
}

const displayDates = {
  short: new Intl.DateTimeFormat("en-US", {dateStyle: "medium", timeZone: "UTC"}),
  full: new Intl.DateTimeFormat("en-US", {dateStyle: "full", timeZone: "UTC"}),
  weekday: new Intl.DateTimeFormat("en-US", {weekday: "long", year: "numeric", month: "short", day: "numeric", timeZone: "UTC"}),
  localTime: new Intl.DateTimeFormat("en-US", {dateStyle: "medium", timeStyle: "short", timeZone: "UTC"}),
};
function dateLabel(value, style = "full", fallback = "—") {
  const raw = String(value ?? "").trim();
  const [day] = raw.split(/[T ]/);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return raw || fallback;
  const date = new Date(day + "T12:00:00Z");
  if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== day) return raw;
  const formatter = Object.hasOwn(displayDates, style) ? displayDates[style] : displayDates.full;
  return formatter.format(date);
}

function appTimeZone(location) {
  const session = typeof activeStaff === "undefined" ? null : activeStaff;
  return session?.locations?.find(row => row.id === location)?.time_zone || session?.time_zone || "America/New_York";
}

const timestampFormats = new Map();
function localTimestamp(instant, zone = appTimeZone(), locale = "en-US") {
  const key = JSON.stringify([locale, zone]);
  if (!timestampFormats.has(key)) {
    const options = {year:"numeric",month:"short",day:"numeric",hour:"numeric",minute:"2-digit",timeZoneName:"short",timeZone:zone};
    try { timestampFormats.set(key, new Intl.DateTimeFormat(locale, options)); }
    catch { timestampFormats.set(key, new Intl.DateTimeFormat("en-US", {...options,timeZone:appTimeZone()})); }
  }
  return timestampFormats.get(key).format(instant);
}

function dateTimeLabel(value, utc = false, location) {
  const raw = String(value ?? "").trim();
  if (!/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(raw)) return dateLabel(raw, "short");
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw);
  const stamp = new Date(raw.replace(" ", "T") + (hasZone ? "" : "Z"));
  if (!Number.isFinite(stamp.getTime())) return raw;
  return hasZone || utc ? localTimestamp(stamp, appTimeZone(location)) : displayDates.localTime.format(stamp);
}

function fulfillmentMode(order) {
  const type = String(order.order_type || "").trim();
  const suffix = String(order.channel_suffix || "").trim().replace(/-HA$/i, "");
  if (/^PU(?:-|$)/i.test(suffix) || /\bpick[\s-]*up\b/i.test(type)) return "Pickup";
  if (/^wire out$/i.test(suffix) || /\bwire out$/i.test(type)) return "Wire Out";
  if (/^taken$/i.test(suffix) || /\btaken$/i.test(type)) return "Taken";
  if (/delivery|standing order/i.test(type)) return "Delivery";
  return type || "Method not recorded";
}

function pickupStoreName(row) {
  return row.fulfillment_location_name ||
    (row.fulfillment_location_id ? `Store #${row.fulfillment_location_id}` : "Store not recorded");
}

function todayFulfillmentDestination(row) {
  if (fulfillmentMode(row) === "Pickup") return pickupStoreName(row);
  if (fulfillmentMode(row) === "Delivery")
    return row.display_address || row.directions_destination || "Address needed";
  return "—";
}

function pickupLocationOptions(rows) {
  const locations = new Map();
  for (const row of rows) {
    const key = String(row.fulfillment_location_id ?? "unknown");
    locations.set(key, pickupStoreName(row));
  }
  return [...locations].sort((a, b) => a[1].localeCompare(b[1]));
}

function statusTone(status) {
  if (/cancel|void/i.test(status)) return "alert";
  if (/ready|complete|delivered|confirmed/i.test(status) && !/out for/i.test(status)) return "good";
  if (/progress|out for|sent/i.test(status)) return "active";
  return "neutral";
}

function ticketPrintBadge(order) {
  const printed = order.ticket_is_printed;
  return `<span class="pill" data-ticket-printed="${esc(order.entity_id)}" data-tone="${printed ? "good" : "unprinted"}">
    ${printed ? "Ticket printed" : "Ticket not printed"}</span>`;
}

function statusBadge(status) {
  return `<span class="pill" data-tone="${statusTone(status || "")}">${esc(status || "Unassigned")}</span>`;
}

function actionButton(label, attributes, style = "secondary") {
  return `<button type="button" class="${style}" ${attributes}>${label}</button>`;
}

function pageHeading(title, subtitle = "", actions = "") {
  return `<div class="page-heading"><div><h1>${title}</h1>${subtitle ? `<p>${subtitle}</p>` : ""}</div>
    ${actions ? `<div class="heading-actions">${actions}</div>` : ""}</div>`;
}

function metric(label, value, tone = "", filter) {
  const content = `<span>${label}</span><strong>${value}</strong>`;
  const style = `workspace-metric${tone ? " " + tone : ""}`;
  return filter ? actionButton(content, `data-today-filter="${filter}"`, style) : `<article class="${style}">${content}</article>`;
}

function fulfillmentTime(order) {
  const pickupTime = fulfillmentMode(order) === "Pickup" && order.pickup_time;
  // Archived orders sometimes store a wall-clock time in the date field.
  // An archived midnight is also used for a date-only order.
  const archivedTime = order.scheduled_delivery?.match(/^\d{4}-\d{2}-\d{2}[T ](\d{2}:\d{2})/)?.[1];
  const clock = pickupTime || (archivedTime !== "00:00" && archivedTime);
  return String(clock || "").match(/^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/)?.[0].slice(0, 5) || "";
}

const fulfillmentClock = new Intl.DateTimeFormat("en-US", {timeStyle: "short", timeZone: "UTC"});
function fulfillmentTimeLabel(clock) {
  if (!clock) return "Time not set";
  const [hour, minute] = clock.split(":").map(Number);
  return fulfillmentClock.format(new Date(Date.UTC(2000, 0, 1, hour, minute)));
}

function todayOrderCompleted(row) {
  // Use the effective fulfillment status, including deliveries recorded on paper.
  const status = String(row.detail_status || "").trim();
  return /^(taken|delivered|taken\s*\/\s*delivered|delivered\s*\/\s*taken|completed?)$/i.test(status);
}

function todayOrderStatus(row) {
  if (row.cancelled) return statusBadge("Cancelled");
  if (!row.status_revision) return statusBadge(row.detail_status);
  const current = row.order_status ?? row.detail_status ?? "";
  const recorded = row.delivery_recorded ? '<div class="sub">Delivery logged</div>' : "";
  return `<div class="today-edit-status">
    <select data-today-order-status="${esc(row.entity_id)}" aria-label="Status for order ${esc(row.increment_id)}"
      data-tone="${statusTone(current)}">${orderStatusOptions(current, row.can_complete)}</select>
    ${statusBadge(current)}${recorded}</div>`;
}

function bindTodaySelection(list, rows, day, navigation, refresh) {
  const selection = createOrderSelection();
  const orders = new Map(rows.map(row => [String(row.entity_id), row]));
  const checks = [...list.querySelectorAll("[data-today-check]")];
  const editors = [...list.querySelectorAll("[data-today-order-status]")];
  const all = list.querySelector("[data-today-all]");
  const count = list.querySelector("[data-today-selected]");
  const status = list.querySelector("[data-today-status]");
  const complete = [...status.options].find(option => option.value === "Taken/Delivered");
  const apply = list.querySelector("[data-today-apply]");
  const deliver = list.querySelector("[data-today-deliver]");
  const canDeliver = row => row.can_mark_delivered && fulfillmentMode(row) === "Delivery";
  deliver.hidden = !rows.some(canDeliver);
  let busy = false;
  function sync() {
    all.checked = selection.size === rows.length;
    all.indeterminate = selection.size > 0 && !all.checked;
    all.disabled = busy;
    count.textContent = `${selection.size} of ${rows.length} selected`;
    complete.disabled = rows.some(row => selection.has(row.entity_id) && row.can_complete === false);
    if (complete.disabled && status.value === complete.value) status.value = "";
    status.disabled = busy;
    apply.disabled = busy || !selection.size || !status.value;
    deliver.disabled = busy || !selection.size || rows.some(row => selection.has(row.entity_id) && !canDeliver(row));
    for (const editor of editors) editor.disabled = busy;
    for (const check of checks) {
      check.checked = selection.has(check.dataset.todayCheck);
      check.disabled = busy;
      check.closest("tr").classList.toggle("order-selected", check.checked);
    }
  }
  for (const check of checks) check.onchange = () => {
    selection.select(orders.get(check.dataset.todayCheck), check.checked);
    sync();
  };
  for (const editor of editors) editor.onchange = () => {
    const row = orders.get(editor.dataset.todayOrderStatus);
    const next = editor.value;
    // Keep the saved status visible until confirmation and a successful reload.
    editor.selectedIndex = [...editor.options].findIndex(option => option.defaultSelected);
    return update(next, editor, row);
  };
  all.onchange = () => { selection.page(rows, all.checked); sync(); };
  status.onchange = sync;
  apply.onclick = () => update(status.value, apply);
  deliver.onclick = () => update("Taken/Delivered", deliver);
  async function update(next, button, row) {
    if (busy || button.disabled || !next || (!row && !selection.size)) return;
    const quick = button === deliver;
    const chosen = row ? [{entity_id: row.entity_id, status_revision: row.status_revision}] : selection.payload();
    const tickets = chosen.slice(0, 8).map(item => "#" + orders.get(String(item.entity_id)).increment_id);
    const more = chosen.length > tickets.length ? ` and ${chosen.length - tickets.length} more` : "";
    const quantity = `${chosen.length} ${chosen.length === 1 ? "order" : "orders"}`;
    const action = quick ? `Mark ${quantity} delivered?` : `Change ${quantity} to “${next}”?`;
    let warning = next === "Taken/Delivered"
      ? "This completes any assigned stops and queues applicable FSN confirmations."
      : "If any order has changed, no orders will be updated.";
    if (chosen.some(item => orders.get(String(item.entity_id)).delivery_recorded)) {
      warning += "\nSaved delivery records and proof will be kept.";
    }
    if (!confirm(`${action}\n${dateLabel(day)}\n\n${tickets.join(", ")}${more}\n\n${warning}`)) return;
    busy = true;
    for (const control of navigation) control.disabled = true;
    sync();
    if (!row) button.textContent = "Updating…";
    try {
      const result = await jpost("/api/orders/bulk-status", {
        orders: chosen, status: next, [quick ? "delivery_day" : "order_day"]: day,
      });
      const changed = `${result.updated} ${result.updated === 1 ? "order" : "orders"}`;
      toast(quick ? `${changed} marked delivered.` : `${changed} updated to ${next}.` +
        (result.unchanged ? ` ${result.unchanged} already had that status.` : ""));
    } catch (error) {
      toast(error.status ? error.message : "Check order statuses before retrying. The connection was interrupted.", false);
    }
    if (button.isConnected) await refresh();
  }
  sync();
}

async function renderToday(initial = "orders", returnTo = null, selectedDay = null, pickupLocation = "") {
  const today = businessDay(appTimeZone(activeStaff.location));
  const day = selectedDay || today;
  let currentGroup = initial;
  const actions = `<div class="today-date" role="group" aria-label="Fulfillment date">
      ${actionButton("←", 'id="today-prev" aria-label="Previous day" title="Previous day"')}
      <input type="date" id="today-date" aria-label="Fulfillment date" min="0001-01-01" max="9999-12-31" value="${esc(day)}" required>
      ${actionButton("→", 'id="today-next" aria-label="Next day" title="Next day"')}
    </div>
    ${actionButton("Today", 'id="today-reset"')}
    ${actionButton("Print work list", 'id="print-work-list" disabled')}`;
  $("#view").innerHTML = `${pageHeading(day === today ? "Today" : "Daily orders", dateLabel(day), actions)}
    <div id="today-content"><p class="loading" role="status">Loading orders…</p></div>`;
  const target = $("#today-content");
  const date = $("#today-date"), prev = $("#today-prev"), next = $("#today-next"), reset = $("#today-reset");
  function moveDay(offset) {
    date.value = day;
    date.stepUp(offset);
    return date.onchange();
  }
  date.onchange = () => {
    if (!date.validity.valid) date.value = day;
    if (date.value !== day) return renderToday(currentGroup, null, date.value, pickupLocation);
  };
  prev.onclick = () => moveDay(-1);
  next.onclick = () => moveDay(1);
  reset.onclick = () => renderToday(currentGroup, null, null, pickupLocation);
  $("#print-work-list").onclick = () => terminalPrint.report($("#view"), `Work list · ${dateLabel(day, "short")}`);
  try {
    const data = await jget(`/api/deliveries?date=${day}&all=1&scope=sales`);
    if (!target.isConnected) return;
    const orders = data.rows.filter(row => !row.is_draft && !/void/i.test(row.detail_status || ""))
      .map(row => ({...row, scheduledTime: fulfillmentTime(row), completed: todayOrderCompleted(row),
        cancelled: /^cancell?ed$/i.test(String(row.detail_status || "").trim())}))
      .sort((a, b) => Number(a.cancelled) - Number(b.cancelled) || Number(a.completed) - Number(b.completed) ||
        (a.scheduledTime || "24:00").localeCompare(b.scheduledTime || "24:00"));
    // Cancelled tickets remain visible for reference only in Orders due.
    const current = orders.filter(row => !row.cancelled);
    const deliveries = current.filter(row => fulfillmentMode(row) === "Delivery");
    const pickups = current.filter(row => fulfillmentMode(row) === "Pickup");
    const pickupLocations = pickupLocationOptions(pickups);
    if (!pickupLocations.some(([id]) => id === pickupLocation)) pickupLocation = "";
    const pending = current.filter(row => !row.completed);
    const needsAddress = row => fulfillmentMode(row) === "Delivery" && !row.directions_destination?.trim();
    const needsPickupTime = row => fulfillmentMode(row) === "Pickup" && !row.scheduledTime;
    const groups = {
      orders: ["Orders due", orders],
      deliveries: ["Deliveries", deliveries],
      pickups: ["Pickups", pickups],
      attention: ["Orders needing attention", pending.filter(row => needsAddress(row) || needsPickupTime(row))],
      addresses: ["Deliveries needing an address", pending.filter(needsAddress)],
      pickupTimes: ["Pickups needing a time", pending.filter(needsPickupTime)],
      ready: ["Deliveries ready for the driver", deliveries.filter(row => /ready/i.test(row.detail_status || ""))],
      enRoute: ["Orders out for delivery", deliveries.filter(row => /out for delivery/i.test(row.detail_status || ""))],
    };
    const countButton = (key, label) => actionButton(
      `<strong>${groups[key][1].length}</strong> ${label}`, `data-today-filter="${key}"`, "text-button"
    );
    target.innerHTML = `<div class="metric-grid today-metrics" role="group" aria-label="Filter orders for ${dateLabel(day)}">
      ${metric("Orders due", orders.length, "", "orders")}${metric("Deliveries", deliveries.length, "", "deliveries")}
      ${metric("Pickups", pickups.length, "", "pickups")}
      ${metric("Need attention", groups.attention[1].length, groups.attention[1].length ? "warn" : "", "attention")}
      </div>
      <div class="today-layout">
        <section id="today-work-list" class="panel" aria-labelledby="today-queue-title">
          <div class="panel-heading"><div><h2 id="today-queue-title" tabindex="-1"></h2><p class="today-queue-count sub" role="status"></p></div>
            ${actionButton("Order history", 'data-tab="orders"', "text-button")}</div>
          <label id="today-pickup-filter" hidden>Pickup store
            <select aria-label="Pickup store" id="today-pickup-location">
              <option value="">All pickup stores</option>
              ${pickupLocations.map(([id, name]) => `<option value="${esc(id)}">${esc(name)}</option>`).join("")}
            </select>
          </label>
          <div class="today-order-list"></div>
        </section>
        <div class="side-stack">
          <section class="panel delivery-summary"><h2>Delivery run</h2>
            <div class="bar">${countButton("ready", "ready")} ${countButton("enRoute", "out for delivery")}</div>
            ${mayOpen("deliveries") ? actionButton("Master Delivery List", 'id="today-master-list"', "text-button") : ""}
          </section>
          <section class="panel"><h2>Needs attention</h2>
            <ul class="attention-list"><li>${countButton("addresses", "missing an address")}</li>
              <li>${countButton("pickupTimes", "missing a pickup time")}</li></ul>
          </section>
        </div>
      </div>`;
    const master = target.querySelector("#today-master-list");
    if (master) master.onclick = () => { delState.date = day; delState.view = "master"; show("deliveries"); };
    const title = target.querySelector("#today-queue-title");
    const list = target.querySelector(".today-order-list");
    const filterButtons = target.querySelectorAll("[data-today-filter]");
    const pickupFilter = target.querySelector("#today-pickup-filter");
    const pickupSelect = target.querySelector("#today-pickup-location");
    pickupSelect.value = pickupLocation;
    pickupSelect.onchange = () => {
      pickupLocation = pickupSelect.value;
      showGroup("pickups");
    };
    function openItem(button, key) {
      const id = button.dataset.todayOrder;
      const position = {id, top: window.scrollY, left: list.querySelector(".table-scroll").scrollLeft};
      return openOrder(id, () => {
        setWorkspace("today");
        return renderToday(key, position, day, pickupLocation);
      }).catch(error => toast(error.message, false));
    }
    function showGroup(key, follow = false) {
      currentGroup = key;
      const [label, groupRows] = groups[key];
      pickupFilter.hidden = key !== "pickups";
      const rows = key === "pickups" && pickupLocation
        ? groupRows.filter(row => String(row.fulfillment_location_id ?? "unknown") === pickupLocation)
        : groupRows;
      const editable = row => !row.cancelled && row.status_revision;
      const eligible = rows.filter(editable);
      const check = row => editable(row)
        ? `<input type="checkbox" data-today-check="${esc(row.entity_id)}" aria-label="Select order ${esc(row.increment_id)}">` : "";
      const actions = eligible.length ? `<div class="today-delivery-actions" role="group" aria-label="Update selected orders">
        <label><input type="checkbox" data-today-all> Select all</label>
        <span data-today-selected role="status"></span>
        <button type="button" class="secondary" data-today-deliver disabled>Mark delivered</button>
        <div class="today-status">
          <select data-today-status aria-label="New status">${orderStatusOptions()}</select>
          <button type="button" data-today-apply disabled>Update selected</button>
        </div>
      </div>` : "";
      title.textContent = label;
      const completed = rows.filter(row => row.completed).length;
      const cancelled = rows.filter(row => row.cancelled).length;
      target.querySelector(".today-queue-count").textContent =
        `${rows.length} ${rows.length === 1 ? "order" : "orders"}` +
        (completed ? ` · ${completed} completed` : "") + (cancelled ? ` · ${cancelled} cancelled` : "");
      for (const button of filterButtons) {
        button.setAttribute("aria-pressed", String(button.dataset.todayFilter === key));
        button.setAttribute("aria-controls", "today-work-list");
      }
      list.innerHTML = rows.length ? `${actions}<div class="table-scroll" tabindex="0" role="region" aria-labelledby="today-queue-title"><table class="grid">
        <thead><tr><th scope="col">Order</th><th scope="col">Recipient / pickup name</th>
          <th scope="col">Method</th><th scope="col">Fulfillment date / time</th><th scope="col">Address / pickup store</th><th scope="col">Instructions</th><th scope="col">Status</th></tr></thead>
        <tbody>${rows.map(row => `<tr${row.completed || row.cancelled ? ' class="today-closed"' : ""}>
          <td><div class="today-ticket">${check(row)}${actionButton(esc(row.increment_id), `data-today-order="${esc(row.entity_id)}"`, "text-button")}</div>
          ${row.completed ? '<span class="pill" data-tone="good"><span aria-hidden="true">✓</span> Completed</span>' : ""}</td>
          <td>${esc(fulfillmentMode(row) === "Delivery" ? row.recipient_name || row.shipping_name || "—" : row.customer_name || "—")}</td>
          <td>${esc(fulfillmentMode(row))}</td><td class="today-time">${esc(dateLabel(row.delivery_date, "weekday", "Date not recorded"))}
            <div class="sub">${esc(fulfillmentTimeLabel(row.scheduledTime))}</div></td>
          <td class="contact-lines today-destination" data-label="${fulfillmentMode(row) === "Pickup" ? "Pickup store" : "Address"}">${esc(todayFulfillmentDestination(row))}</td>
          <td class="contact-lines today-instructions" data-label="Instructions">${esc(row.delivery_instructions || "—")}</td>
          <td>${todayOrderStatus(row)} ${ticketPrintBadge(row)}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="empty-state">No orders in this group for ${dateLabel(day, "short")}.</p>`;
      if (eligible.length) bindTodaySelection(list, eligible, day, [...filterButtons, prev, date, next, reset, pickupSelect],
        () => renderToday(key, null, day, pickupLocation));
      for (const button of list.querySelectorAll("[data-today-order]")) {
        button.onclick = () => openItem(button, key);
      }
      $("#print-work-list").disabled = !rows.length;
      if (follow) title.focus();
    }
    for (const button of filterButtons) {
      button.onclick = () => showGroup(button.dataset.todayFilter, true);
    }
    showGroup(initial);
    if (returnTo) {
      const orderButton = [...list.querySelectorAll("[data-today-order]")]
        .find(button => button.dataset.todayOrder === returnTo.id);
      (orderButton || title).focus({preventScroll: true});
      const scrollable = list.querySelector(".table-scroll");
      if (scrollable) scrollable.scrollLeft = returnTo.left;
      window.scrollTo(0, returnTo.top);
    }
  } catch {
    if (!target.isConnected) return;
    target.innerHTML = '<p class="err" role="alert">Orders could not be loaded. <button type="button">Retry</button></p>';
    target.querySelector("button").onclick = () => renderToday(currentGroup, null, day, pickupLocation);
  }
}

function renderDispatchBoard(data) {
  const target = $("#d-board");
  const orders = data.rows.filter(row => !/taken|delivered|complete/i.test(row.detail_status || ""));
  const lanes = [
    ["Preparing", row => !/ready|out for/i.test(row.detail_status || "")],
    ["Ready for driver", row => /ready/i.test(row.detail_status || "")],
    ["Out for delivery", row => /out for/i.test(row.detail_status || "")],
  ];
  target.innerHTML = `<div class="dispatch-lanes">${lanes.map(([title, select]) => {
    const rows = orders.filter(select);
    return `<section class="panel dispatch-lane"><div class="panel-heading"><h2>${title}</h2><span class="pill">${rows.length}</span></div>
      ${rows.length ? rows.map(row => `<button type="button" class="dispatch-card" data-stop="${esc(row.entity_id)}" aria-pressed="false">
        <span class="contact-lines">${esc(row.recipient_name || row.shipping_name || "Recipient unavailable")}</span>
        <small>${esc(row.increment_id)}${row.directions_destination ? "" : " · Address needed"}</small>
      </button>`).join("") : '<p class="sub">No stops</p>'}</section>`;
  }).join("")}</div><section id="dispatch-stop" class="panel dispatch-stop"></section>`;
  const stopPanel = target.querySelector("#dispatch-stop");
  const showStop = row => {
    for (const button of target.querySelectorAll("[data-stop]")) {
      button.setAttribute("aria-pressed", String(Boolean(row && String(row.entity_id) === button.dataset.stop)));
    }
    stopPanel.innerHTML = row ? `<h2>Stop details</h2>
      <p class="stop-name contact-lines">${esc(row.recipient_name || row.shipping_name || "Recipient unavailable")}</p>
      ${statusBadge(row.detail_status)}
      <address class="contact-lines">${esc(row.display_address || row.directions_destination || "Address needed")}</address>
      ${row.phone ? `<p>${esc(row.phone)}</p>` : ""}
      ${row.delivery_instructions ? `<p>${esc(row.delivery_instructions)}</p>` : ""}
      <div class="heading-actions">${row.directions_destination ? actionButton("Directions ↗", 'data-stop-directions') : ""}
        ${mayOpen("orders") && row.selling_location_id === activeStaff.location ? actionButton("Open order", 'data-stop-open', "primary") : ""}</div>` : '<h2>Stop details</h2><p class="sub">No active stops.</p>';
    if (!row) return;
    const directions = stopPanel.querySelector("[data-stop-directions]");
    if (directions) directions.onclick = () => openDeliveryDirections(row.directions_origin || data.directions_origin, row.directions_destination);
    stopPanel.dataset.orderId = String(row.entity_id);
    const open = stopPanel.querySelector("[data-stop-open]");
    if (open) open.onclick = () => openOrder(row.entity_id, () => show("deliveries"));
    bindFulfillmentTransfer(stopPanel, row, () => show("deliveries"));
    bindDriverAssignment(stopPanel, row);
  };
  target.querySelectorAll("[data-stop]").forEach(button => {
    button.onclick = () => showStop(orders.find(row => String(row.entity_id) === button.dataset.stop));
  });
  showStop(orders[0]);
}

async function renderEventOverview(calendar = false) {
  if (calendar) return renderEventCalendar();
  const heading = calendar ? "Event calendar" : "Event pipeline";
  $("#view").innerHTML = `${pageHeading(heading, "", actionButton("+ New proposal", 'id="studio-new"', "primary"))}
    <div id="event-overview"><p class="loading">Loading events…</p></div>`;
  $("#studio-new").onclick = newEventProposal;
  const target = $("#event-overview");
  try {
    const data = await jget("/api/proposals");
    if (!target.isConnected) return;
    const rows = [...data.rows].sort((a, b) => (a.event_date || "9999").localeCompare(b.event_date || "9999"));
    const statuses = Object.entries(data.status_names || {}).map(([id, label]) =>
      [id, label, rows.filter(row => String(row.status) === id).length]).filter(([, , count]) => count);
    const today = businessDay();
    const upcoming = rows.filter(row => row.event_date?.slice(0, 10) >= today && !/cancel/i.test(row.status_name || ""));
    target.innerHTML = `${!calendar ? `<div class="metric-grid pipeline-stats">${statuses.map(([id, label, count]) =>
      `<button type="button" class="workspace-metric" data-event-status="${esc(id)}"><span>${esc(label)}</span><strong>${count}</strong></button>`).join("")}</div>` : ""}
      <section class="panel"><div class="panel-heading"><h2>${calendar ? "Scheduled events" : "Upcoming events"}</h2>
        ${actionButton("All proposals ›", 'data-tab="proposals"', "text-button")}</div>
      ${upcoming.length ? `<div class="table-scroll"><table class="grid"><thead><tr><th>Event</th><th>Date</th><th>Venue</th><th>Status</th></tr></thead>
        <tbody>${upcoming.map(row => `<tr><td><button class="text-button" data-event-open="${esc(row.entity_id)}">${esc(row.title)}</button></td>
          <td>${esc(dateLabel(row.event_date, "short", "Unscheduled"))}</td><td>${esc(row.location_name || "—")}</td>
          <td>${statusBadge(row.status_name)}</td></tr>`).join("")}</tbody></table></div>` : '<p class="empty-state">No upcoming events are scheduled.</p>'}</section>`;
    target.querySelectorAll("[data-event-status]").forEach(button => button.onclick = () => {
      propState.status = button.dataset.eventStatus;
      show("proposals");
    });
    target.querySelectorAll("[data-event-open]").forEach(button => button.onclick = () => openProposal(button.dataset.eventOpen));
  } catch {
    if (target.isConnected) target.innerHTML = '<p class="err">Events could not be loaded.</p>';
  }
}

function renderWorkspacePanel(title, id, renderPanel) {
  $("#view").innerHTML = `${pageHeading(title)}<section class="panel" id="${id}"><p class="loading">Loading…</p></section>`;
  return renderPanel();
}

let ledgerDate = null;
let ledgerActivityPage = 1;
async function renderLedger() {
  const day = ledgerDate || businessDay();
  $("#view").innerHTML = `${pageHeading("Daily close review", dateLabel(day),
    actionButton("Download CSV", 'id="ledger-export" disabled'))}
    <form id="ledger-date-form" class="bar ledger-date"><label>Business date <input id="ledger-date" type="date" required value="${esc(day)}"></label>
      <button type="submit" class="secondary">View date</button></form>
    <div id="ledger-content" aria-live="polite"><p class="loading">Loading recorded activity…</p></div>`;
  $("#ledger-date-form").onsubmit = event => {
    event.preventDefault();
    ledgerDate = $("#ledger-date").value;
    ledgerActivityPage = 1;
    renderLedger();
  };
  const target = $("#ledger-content");
  const range = new URLSearchParams({from: day, to: day, pageSize: 8});
  try {
    const [data, activity] = await Promise.all([jget(`/api/reports/reconciliation?${range}`),
      jget("/api/reports/recorded-activity?" + new URLSearchParams({from: day, to: day, page: ledgerActivityPage, pageSize: 100}))]);
    if (!target.isConnected) return;
    if (!data.totals || !activity.totals) throw new Error(data.error || activity.error || "Daily activity is unavailable.");
    const totals = data.totals;
    const payments = activity.totals;
    target.innerHTML = `<div class="metric-grid">
      ${metric("Net payments received", financeMoney(payments.net_payments))}
      ${metric("Invoice sales tax", financeMoney(totals.tax))}
      ${metric("Orders to review", data.total, data.total ? "warn" : "")}</div>
      <div class="today-layout ledger-layout">
        <section class="panel"><div class="panel-heading"><h2>Recorded activity</h2>
          ${actionButton("Payment types ›", 'data-ledger-report="payment-types"', "text-button")}</div>
          <p class="sub">${esc(activity.basis)}</p>
          ${financeTable([
            {name: "Money received", amount: payments.payments}, {name: "Money returned", amount: payments.refunds},
            {name: "Store credit used (separate from new money)", amount: payments.store_credit_used}
          ], [["name", "Activity"], ["amount", "Amount", "money"]])}
          ${financeTable(activity.by_method, [["method_label", "Payment type"], ["payments", "Received", "money"],
            ["refunds", "Returned", "money"], ["net_payments", "Net", "money"], ["store_credit_used", "Store credit used", "money"]])}</section>
        <section class="panel"><div class="panel-heading"><h2>Exceptions</h2></div>
          ${Object.keys(data.issues).length ? `<ul class="attention-list">${Object.entries(data.issues).slice(0, 5)
            .map(([label, count]) => `<li>${esc(label)} <strong>${count}</strong></li>`).join("")}</ul>`
            : '<p class="sub">No reconciliation exceptions for this date.</p>'}
          ${actionButton("Review reconciliation ›", 'data-ledger-report="reconciliation"', "text-button")}
          <p class="sub">Invoice-date totals: ${financeMoney(totals.net_invoiced)} invoiced, ${financeMoney(totals.known_due)} known due.</p></section>
      </div><section class="panel"><h2>Payments and refunds · ${activity.total} records</h2>
        ${financeTable(activity.rows, [["business_date", "Date collected / returned", "date"], ["increment_id", "Invoice / reference", "order"],
          ["activity", "Activity"], ["method_label", "Payment type"], ["check_number", "Check #"], ["amount", "Amount", "money"]])}
        <div class="bar"><button id="ledger-payments-prev" class="secondary" ${activity.page <= 1 ? "disabled" : ""}>Previous</button>
        <span>Page ${activity.page}</span><button id="ledger-payments-next" class="secondary" ${activity.page * activity.pageSize >= activity.total ? "disabled" : ""}>Next</button></div></section>`;
    $("#ledger-payments-prev").onclick = () => {ledgerActivityPage--; return renderLedger();};
    $("#ledger-payments-next").onclick = () => {ledgerActivityPage++; return renderLedger();};
    bindFinance(target, {goBack: renderLedger});
    target.querySelectorAll("[data-ledger-report]").forEach(button => button.onclick = () => {
      Object.assign(reportState, {type: button.dataset.ledgerReport, from: day, to: day, page: 1});
      show("reports");
    });
    $("#ledger-export").disabled = false;
    $("#ledger-export").onclick = () => {
      const fields = [["Business date", day], ["Invoices dated this day", totals.invoices], ["Net invoices dated this day", totals.net_invoiced],
        ["Invoice sales tax", totals.tax], ["Money received on this day", payments.payments], ["Money returned on this day", payments.refunds],
        ["Net payments on this day", payments.net_payments], ["Store credit used", payments.store_credit_used],
        ["Known due on invoices dated this day", totals.known_due], ["Orders to review", data.total]];
      const url = URL.createObjectURL(new Blob(["Metric,Value\r\n" + fields.map(row => row.join(",")).join("\r\n")],
        {type: "text/csv;charset=utf-8"}));
      const link = document.createElement("a");
      link.href = url;
      link.download = `ledger-${day}.csv`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    };
  } catch (error) {
    if (target.isConnected) target.innerHTML = `<p class="err">${esc(error.message)}</p>`;
  }
}

function catalogProductChoices(row) {
  return [row, ...(row.details?.sizes || []).map(size => ({...row, name: `${row.name} · ${size.name}`, price: size.price}))];
}

function bindOrderProductSearch(addItem) {
  const search = $("#item-search");
  const result = $("#item-results");
  const catalog = $("#open-order-catalog");
  catalog.onclick = () => openOrderCatalogPicker(addItem, catalog, search.value.trim());
  let revision = 0;
  const refresh = debounce(async (query, request) => {
    if (!result.isConnected || request !== revision) return;
    result.hidden = false;
    result.textContent = "Searching products…";
    try {
      const rows = await jget("/api/catalog?" + new URLSearchParams({q: query}));
      if (!result.isConnected || request !== revision) return;
      if (!Array.isArray(rows)) throw new Error("Catalog unavailable");
      result.replaceChildren();
      for (const row of rows.slice(0, 8).flatMap(catalogProductChoices)) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "secondary";
        button.textContent = [row.name, row.sku, money(row.price) || "Set price"].filter(Boolean).join(" · ");
        button.onclick = () => {
          addItem(row);
          search.value = "";
          search.dispatchEvent(new Event("input"));
          search.focus();
        };
        result.append(button);
      }
      if (!rows.length) result.textContent = "No products found.";
    } catch {
      if (result.isConnected && request === revision) result.textContent = "Products could not be loaded.";
    }
  }, 200);
  search.addEventListener("input", () => {
    const query = search.value.trim();
    const request = ++revision;
    result.hidden = true;
    result.replaceChildren();
    if (query) refresh(query, request);
  });
}

function openOrderCatalogPicker(addItem, opener, query = "") {
  const existing = $("#order-catalog-picker");
  if (existing) { existing.querySelector('[name="q"]').focus(); return; }
  const dialog = document.createElement("dialog");
  dialog.id = "order-catalog-picker";
  dialog.className = "order-catalog-picker";
  dialog.setAttribute("aria-labelledby", "order-catalog-title");
  dialog.innerHTML = `<div class="panel-heading"><h2 id="order-catalog-title">Find a product</h2>
    <button type="button" class="secondary" data-catalog-close aria-label="Close product catalog">Close</button></div>
    <form class="bar" data-catalog-search><label>Search catalog <input name="q" type="search" maxlength="200"
      value="${esc(query)}" placeholder="Product name, SKU or category" autocomplete="off"></label>
      <label>Category <select name="category"><option value="">All categories</option></select></label>
      <button type="submit">Search</button></form>
    <p role="status" data-catalog-status></p><div data-catalog-results></div>
    <p role="status" data-catalog-added></p>`;
  document.body.append(dialog);
  const form = dialog.querySelector("form"), status = dialog.querySelector("[data-catalog-status]");
  const results = dialog.querySelector("[data-catalog-results]"), added = dialog.querySelector("[data-catalog-added]");
  let revision = 0, controller = null, timer = null;
  dialog.addEventListener("close", () => {
    ++revision; clearTimeout(timer); controller?.abort(); dialog.remove();
    if (opener?.isConnected) opener.focus();
  });
  dialog.querySelector("[data-catalog-close]").onclick = () => dialog.close();
  async function load(page = 1) {
    clearTimeout(timer); controller?.abort(); controller = new AbortController();
    const request = ++revision;
    status.textContent = "Searching the catalog…";
    results.replaceChildren();
    try {
      const data = await jget("/api/catalog?" + new URLSearchParams({q: form.elements.q.value.trim(),
        category: form.elements.category.value, page}), controller.signal);
      if (!dialog.isConnected || request !== revision) return;
      const pages = Math.max(1, Math.ceil(data.total / data.pageSize));
      const choices = data.rows.flatMap(catalogProductChoices);
      status.textContent = data.total ? `${data.total} products · Page ${data.page} of ${pages}` : "No products match your search.";
      results.innerHTML = data.rows.length ? `<div class="table-scroll"><table class="grid"><thead><tr><th>Product</th><th>SKU</th>
        <th>Category</th><th>Price</th><th>Add to order</th></tr></thead><tbody>${choices.map((row, index) =>
          `<tr><td>${esc(row.name)}</td><td>${esc(row.sku || "—")}</td><td>${esc(row.category || "—")}</td>
            <td>${esc(money(row.price) || "Set price")}</td><td><button type="button" data-catalog-add="${index}" aria-label="Add ${esc(row.name)} to order">Add</button></td></tr>`).join("")}
        </tbody></table></div><div class="pager"><button type="button" data-catalog-page="${data.page - 1}"${data.page <= 1 ? " disabled" : ""}>Previous</button>
          <span>Page ${data.page} of ${pages}</span><button type="button" data-catalog-page="${data.page + 1}"${data.page >= pages ? " disabled" : ""}>Next</button></div>` : "";
      for (const button of results.querySelectorAll("[data-catalog-add]")) button.onclick = () => {
        const product = choices[Number(button.dataset.catalogAdd)];
        if (product && opener?.isConnected) { addItem(product); added.textContent = `${product.name} added to the order.`; }
      };
      for (const button of results.querySelectorAll("[data-catalog-page]")) button.onclick = () => load(Number(button.dataset.catalogPage));
    } catch (error) {
      if (dialog.isConnected && request === revision && error.name !== "AbortError") status.textContent = error.message;
    }
  }
  form.onsubmit = event => { event.preventDefault(); return load(); };
  form.elements.q.oninput = () => {
    ++revision; controller?.abort(); clearTimeout(timer);
    results.replaceChildren(); status.textContent = "Searching the catalog…";
    timer = setTimeout(() => load(), 200);
  };
  form.elements.category.onchange = () => load();
  dialog.showModal();
  form.elements.q.focus();
  void jget("/api/categories").then(rows => {
    if (!dialog.isConnected) return;
    for (const row of rows) form.elements.category.append(new Option(row.category, row.category));
  }).catch(() => {});
  void load();
}

async function newEventProposal() {await show("proposals");if(state.tab === "proposals")return renderNewProposal();}

let eventCalendarMonth = "";
function eventMonthGrid(month) {
  if (!/^\d{4}-\d{2}$/.test(month)) throw new Error("Choose a valid calendar month.");
  const [year,number] = month.split("-").map(Number);
  if (year < 1000 || year > 9998 || number < 1 || number > 12) throw new Error("Choose a valid calendar month.");
  const first = new Date(Date.UTC(year,number-1,1));
  const start = new Date(first);start.setUTCDate(1-((first.getUTCDay()+6)%7));
  const days=Array.from({length:42},(_,i)=>{const day=new Date(start);day.setUTCDate(start.getUTCDate()+i);return day.toISOString().slice(0,10);});
  const adjacent=offset=>new Date(Date.UTC(year,number-1+offset,1)).toISOString().slice(0,7);
  return {days,previous:adjacent(-1),next:adjacent(1),title:first.toLocaleDateString("en-US",{month:"long",year:"numeric",timeZone:"UTC"})};
}
function eventCalendarMarkup(month, rows) {
  const grid=eventMonthGrid(month), byDay=new Map();
  for(const row of rows) {const day=String(row.event_date||"").slice(0,10);if(!byDay.has(day))byDay.set(day,[]);byDay.get(day).push(row);}
  const event=row=>`<button type="button" class="event-calendar-item" data-event-open="${esc(row.entity_id)}"><strong>${esc(row.title)}</strong><span>${esc(row.status_name||"Proposal")}</span>${row.location_name?`<small>${esc(row.location_name)}</small>`:""}</button>`;
  return `<div class="bar"><button type="button" data-event-month="${grid.previous}" class="secondary">‹ Previous month</button><h2>${esc(grid.title)}</h2><button type="button" data-event-month="${grid.next}" class="secondary">Next month ›</button><button type="button" data-event-month="${businessDay(appTimeZone()).slice(0,7)}">This month</button><label>Month <input type="month" min="1000-01" max="9998-12" data-event-month-input value="${esc(month)}"></label></div>
    <div class="table-scroll"><table class="event-calendar"><caption class="visually-hidden">Events for ${esc(grid.title)} · Monday–Sunday</caption><thead><tr>${["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"].map(d=>`<th scope="col">${d}</th>`).join("")}</tr></thead><tbody>${Array.from({length:6},(_,week)=>`<tr>${grid.days.slice(week*7,week*7+7).map(day=>`<td class="${day.startsWith(month)?"":"event-outside-month"}"><time datetime="${day}">${Number(day.slice(8))}</time>${(byDay.get(day)||[]).map(event).join("")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
    ${byDay.get("")?.length?`<section class="panel"><h2>Unscheduled proposals</h2>${byDay.get("").map(event).join("")}</section>`:""}`;
}
async function renderEventCalendar() {
  const month=eventCalendarMonth||businessDay(appTimeZone()).slice(0,7);
  $("#view").innerHTML=pageHeading("Event calendar","",actionButton("+ New proposal",'id="event-calendar-new"',"primary"))+'<section class="panel" id="event-month">Loading events…</section>';
  const target=$("#event-month"), data=await jget("/api/proposals");
  if(!target.isConnected || state.tab!=="event-calendar")return;
  target.innerHTML=eventCalendarMarkup(month,data.rows);
  $("#event-calendar-new").onclick=newEventProposal;
  for(const button of target.querySelectorAll("[data-event-month]"))button.onclick=()=>{eventCalendarMonth=button.dataset.eventMonth;return renderEventCalendar();};
  target.querySelector("[data-event-month-input]").onchange=event=>{if(!event.target.value)return;eventCalendarMonth=event.target.value;return renderEventCalendar();};
  for(const button of target.querySelectorAll("[data-event-open]"))button.onclick=()=>openProposal(button.dataset.eventOpen);
}

const ACCOUNTING_REVIEW_QUEUES = {
  current:["Current billing exceptions","accounts-receivable","current","Invoices that need verification before collection."],
  archive:["Archive review","accounts-receivable","archive","Imported invoices and historical balance evidence."],
  resolved:["Resolved archive review","accounts-receivable","archive_resolved","Previous decisions retained for reference."],
  payments:["Imported payment review","flagged-for-review",null,"Imported payment rows flagged for review."],
  reconcile:["Reconciliation","reconciliation",null,"Invoice and payment-source differences with recorded decisions."],
};
async function renderAccountingReview() {
  const queues=Object.entries(ACCOUNTING_REVIEW_QUEUES);
  $("#view").innerHTML=pageHeading("Accounting review")+`<p>Choose the evidence to review. Balance verification, payment-source repair and refunds remain separate recorded actions.</p><div class="metric-grid">${queues.map(([key,[title,,,description]])=>`<section class="panel"><h2>${esc(title)}</h2><p>${esc(description)}</p><button type="button" data-review-queue="${key}">Open ${esc(title.toLowerCase())}</button></section>`).join("")}${activeStaff.admin?'<section class="panel"><h2>Payment repairs</h2><p>Preview a repair file, create a safety backup, and review a reversal. These are administrator data tools.</p><button type="button" data-review-repairs>Open payment repairs</button></section>':""}</div>`;
  for(const button of $("#view").querySelectorAll("[data-review-queue]"))button.onclick=()=>openAccountingReviewQueue(button.dataset.reviewQueue);
  $("#view").querySelector("[data-review-repairs]")?.addEventListener("click",()=>{settingsPanel="payment-repairs";return show("settings");});
}
function openAccountingReviewQueue(key) {
  const queue=ACCOUNTING_REVIEW_QUEUES[key];if(!queue)return;
  Object.assign(reportState,{type:queue[1],page:1});
  if(queue[2])reportState.receivableView=queue[2];
  return renderReports();
}
function reportDescription(type, view, scope) {
  const description=reportBasisLabel(type,view);
  return type==="accounts-receivable" ? description : `${description} Scope: ${scope}.`;
}
function reportBasisLabel(type, view="open") {
  if(type==="accounts-receivable")return {open:"Customer accounts with an outstanding balance.",
    current:"Invoices that need review before payment can be collected.",
    archive:"Older invoices that need balance review.",
    archive_resolved:"Previous balance review decisions."}[view] || "Customer accounts with an outstanding balance.";
  const basis={"ar-aging":"Current verified balances aged by due date; not a historical balance reconstruction.",
    "payment-types":"Payment date and collecting location; imported payment evidence remains distinct from POS receipts.","payments":"Invoice-date payment totals attached to the listed invoices; use Branch collections for payment-date receipts.",
    "imported-payments":"Imported payment activity date and source evidence.","flagged-for-review":"Imported payment activity date and review status.","house-account-activity":"Recorded house-account activity; distinguish invoices from dated payments and adjustments.",
    "refunds-voids":"Refund date for returned money; cancellations and credit records remain separate.","pos-summary":"Invoice-date sales and payment-date receipts are reported separately.","reconciliation":"Invoice and payment-source evidence; use the selected review status."};
  return basis[type]||"Invoice date for sale and tax totals; these totals are not payment-date collections.";
}


/* Shared, read-only delivery history with management controls for administrators. */
"use strict";

const deliveryHistoryApi = "/api/delivery-history";
const deliveryManageApi = "/api/admin/delivery-history";

function deliveryHistoryDay(date, offset) {
  const value = new Date(date + "T00:00:00Z");
  value.setUTCDate(value.getUTCDate() + offset);
  return value.toISOString().slice(0, 10);
}

function deliveryHistoryMonth(day, offset) {
  const date = new Date(day.slice(0, 7) + "-01T00:00:00Z");
  date.setUTCMonth(date.getUTCMonth() + offset);
  return date.toISOString().slice(0, 10);
}

function historyCalendar(day, days) {
  const first = deliveryHistoryMonth(day, 0);
  const month = new Date(first + "T00:00:00Z");
  const title = month.toLocaleDateString(undefined, {month:"long", year:"numeric", timeZone:"UTC"});
  const length = Number(deliveryHistoryDay(deliveryHistoryMonth(day, 1), -1).slice(-2));
  const cells = ["Sun","Mon","Tue","Wed","Thu","Fri","Sat"].map(d => `<strong>${d}</strong>`);
  for (let i = 0; i < month.getUTCDay(); i++) cells.push("<span></span>");
  for (let i = 1; i <= length; i++) {
    const date = first.slice(0, 8) + String(i).padStart(2, "0");
    const count = days[date] || 0;
    cells.push(`<button type="button" data-history-date="${date}" aria-pressed="${date === day}"
      aria-label="${date}, ${count} deliveries">${i}${count ? `<b>${count}</b>` : ""}</button>`);
  }
  return `<div class="bar"><button type="button" data-month="-1" aria-label="Previous month">‹</button>
    <h3>${esc(title)}</h3><button type="button" data-month="1" aria-label="Next month">›</button></div>
    <div class="history-calendar-grid">${cells.join("")}</div>`;
}

window.addEventListener("message", event => {
  if (event.origin !== location.origin || event.data?.type !== "delivery-report-deleted" || state.tab !== "delivery-history") return;
  const form = $("#history-filters");
  if (form) renderDeliveryHistory({date:form.elements.date.value,scope:form.elements.scope.value,q:form.elements.q.value})
    .catch(error => toast(error.message, false));
});

function historyProofLinks(row) {
  const report = `<a class="btn secondary" href="${deliveryHistoryApi}/report/${row.source}/${row.record_id}" target="_blank" rel="noopener">Delivery report</a>`;
  const proof = POSCommon.proofLinks(row, kind=>`${deliveryHistoryApi}/proof/${row.source}/${row.record_id}/${kind}`);
  return report + (proof ? `<div class="sub">${proof}</div>` : "");
}

async function renderDeliveryHistory(restore = {}) {
  const admin = activeStaff.admin;
  $("#view").innerHTML = `
    ${pageHeading("Delivery History", "", admin ? '<button type="button" id="history-create">Log paper-ticket delivery</button>' :
      permissions("drive") ? '<a class="btn primary" href="/delivery-log">Open driver screen</a>' : "")}
    <section class="panel">
      <p class="sub">Combined delivery log for all drivers and shop locations. Open a delivery report for the collected details, delivery location, photo, signature, and linked ticket.</p>
      <section id="history-calendar" aria-label="Monthly delivery calendar"></section>
      <form class="bar" id="history-filters">
        <label>Delivered on <input type="date" name="date"></label>
        <button type="button" class="secondary" id="history-day-back" aria-label="Previous delivery day" title="Previous delivery day">
          <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M15 18l-6-6 6-6"/></svg></button>
        <button type="button" class="secondary" id="history-day-forward" aria-label="Next delivery day" title="Next delivery day">
          <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 6l6 6-6 6"/></svg></button>
        <label>Show <select name="scope"><option value="day">Deliveries on this date</option>
          <option value="unlinked">Unlinked paper tickets, all dates</option></select></label>
        <label>Search <input type="search" name="q" maxlength="120" placeholder="Ticket, recipient, driver or route"></label>
        <button type="submit">Search</button>
      </form>
      <div id="history-rows" aria-live="polite"><p class="loading">Loading deliveries…</p></div>
      <div class="bar" id="history-pages" hidden>
        <button type="button" class="secondary" id="history-previous">Previous page</button>
        <button type="button" class="secondary" id="history-next">Next page</button>
      </div>
    </section>${admin ? '<dialog id="delivery-history-dialog" aria-labelledby="delivery-history-title"></dialog>' : ""}`;
  const filters = $("#history-filters"), body = $("#history-rows");
  const previous = $("#history-previous"), next = $("#history-next");
  const pages = $("#history-pages");
  const dayBack = $("#history-day-back"), dayForward = $("#history-day-forward");
  let page = restore.page || 1, request = 0, today = "";
  filters.elements.date.value = restore.date || "";
  filters.elements.scope.value = restore.scope || "day";
  filters.elements.q.value = restore.q || "";
  filters.elements.date.disabled = filters.elements.scope.value === "unlinked";
  const calendar = $("#history-calendar");
  let rows = [];
  const load = async () => {
    const version = ++request;
    const params = new URLSearchParams({page, calendar:true, q: filters.elements.q.value});
    if (filters.elements.scope.value === "unlinked") params.set("unlinked", "true");
    if (filters.elements.date.value) params.set("date", filters.elements.date.value);
    body.setAttribute("aria-busy", "true");
    try {
      const data = await jget(deliveryHistoryApi + "?" + params);
      if (!body.isConnected || version !== request) return;
      today = data.today;
      filters.elements.date.value = data.date;
      calendar.hidden = filters.elements.scope.value === "unlinked";
      calendar.innerHTML = calendar.hidden ? "" : historyCalendar(data.date, data.days);
      rows = data.rows;
      body.innerHTML = !rows.length ? '<p class="empty-state">No deliveries match these filters.</p>' :
        `<div class="table-scroll"><table class="grid">
          <thead><tr><th>Delivery</th><th>Destination</th><th>Driver</th><th>Delivered</th><th>Proof</th>${admin ? "<th>Manage</th>" : ""}</tr></thead>
          <tbody>${rows.map((row, i) => {
            const order = row.increment_id ? "Order #" + row.increment_id : "";
            const ticket = row.source === "paper" ? "Paper ticket" + (row.ticket_reference ? " " + row.ticket_reference : "") : "";
            return `<tr>
              <td>${canOpenHistoryInvoice(row) ? `<button type="button" class="text-button" data-delivery-history-invoice="${row.entity_id}">${esc(order || "Open invoice")}</button>`
                : `<strong>${esc(order || ticket || "POS order")}</strong>`}
                ${ticket ? `<div class="sub">${esc(order ? ticket : "Unlinked")}</div>` : ""}
                <div class="sub">${esc(row.location_name)}</div></td>
              <td>${esc(row.destination || "—")}
                ${row.address ? `<div class="sub">${esc(row.address)}</div>` : ""}
                ${row.recipient ? `<div class="sub">Received by ${esc(row.recipient)}</div>` : ""}
                ${row.note ? `<div class="sub">${esc(row.note)}</div>` : ""}
                ${row.actual_miles != null ? `<div class="sub">${esc(row.actual_miles)} mi reported</div>` : ""}</td>
              <td>${esc(row.driver)}<div class="sub">${esc(row.route_name)}</div></td><td>${esc(row.delivered_local || "—")}</td>
              <td>${historyProofLinks(row) || "—"}</td>
              ${admin ? `<td><div class="heading-actions"><button type="button" class="secondary" data-edit="${i}">Edit</button>
                <button type="button" class="secondary" data-delete="${i}">Delete report</button>
                ${row.source === "paper" ? `<button type="button" class="secondary" data-match="${i}">${order ? "Manage link" : "Link order"}</button>` : ""}
              </div></td>` : ""}</tr>`;
          }).join("")}</tbody>
        </table></div>`;
      for (const button of body.querySelectorAll("[data-delivery-history-invoice]")) {
        button.onclick = () => openOrder(button.dataset.deliveryHistoryInvoice, () => {
          setWorkspace("delivery-history");
          return renderDeliveryHistory({page, date: filters.elements.date.value,
            scope: filters.elements.scope.value, q: filters.elements.q.value});
        })
          .catch(error => toast(error.message, false));
      }
      bindInvoiceHistoryRows(body, "[data-delivery-history-invoice]");
      previous.disabled = page <= 1;
      next.disabled = !data.has_more;
      dayBack.disabled = filters.elements.scope.value === "unlinked";
      dayForward.disabled = dayBack.disabled || filters.elements.date.value >= data.today;
      pages.hidden = previous.disabled && next.disabled;
    } catch (error) {
      if (body.isConnected && version === request) {
        body.innerHTML = `<p class="err">${esc(error.message)}</p>`;
        calendar.replaceChildren();
        pages.hidden = true;
      }
    } finally {
      if (version === request) body.removeAttribute("aria-busy");
    }
  };
  calendar.onclick = event => {
    const button = event.target.closest("button");
    if (!button) return;
    filters.elements.date.value = button.dataset.historyDate || deliveryHistoryMonth(filters.elements.date.value, Number(button.dataset.month));
    page = 1;
    load();
  };
  filters.onsubmit = event => { event.preventDefault(); page = 1; load(); };
  filters.elements.date.onchange = () => { page = 1; load(); };
  filters.elements.scope.onchange = () => {
    filters.elements.date.disabled = filters.elements.scope.value === "unlinked";
    page = 1;
    load();
  };
  previous.onclick = () => { page--; load(); };
  next.onclick = () => { page++; load(); };
  for (const [button,offset] of [[dayBack,-1],[dayForward,1]]) button.onclick = () => {
    filters.elements.date.value = deliveryHistoryDay(filters.elements.date.value || today, offset);
    page = 1;
    load();
  };
  if (admin) {
    const dialog = $("#delivery-history-dialog");
    $("#history-create").onclick = () => editDeliveryHistory(dialog, null, today || filters.elements.date.value, load);
    body.onclick = async event => {
      const button = event.target.closest("button");
      if (!button) return;
      if ("edit" in button.dataset) editDeliveryHistory(dialog, rows[button.dataset.edit], today, load);
      if ("match" in button.dataset) matchDeliveryOrder(dialog, rows[button.dataset.match], load);
      if ("delete" in button.dataset) {
        const row = rows[button.dataset.delete];
        if (!confirm("Delete this delivery report from history? The order, ticket, and completed-delivery status will be kept.")) return;
        button.disabled = true;
        try {
          await jpost(deliveryManageApi + "/" + row.source + "/" + row.record_id, {confirmed:true}, "DELETE");
          toast("Delivery report deleted.");
          await load();
        } catch (error) {
          if (button.isConnected) button.disabled = false;
          toast(error.message, false);
        }
      }
    };
  }
  await load();
}

function openHistoryDialog(dialog, heading, contents) {
  dialog.innerHTML = `<header class="panel-heading"><h2 id="delivery-history-title">${heading}</h2>
    <button type="button" class="secondary" data-close-history>Close</button></header>
    <div data-history-dialog-body>${contents}</div><p role="alert" class="err" data-history-error></p>`;
  dialog.querySelector("[data-close-history]").onclick = () => dialog.close();
  dialog.oncancel = event => { if (dialog.getAttribute("aria-busy") === "true") event.preventDefault(); };
  dialog.showModal();
  return dialog.querySelector("[data-history-dialog-body]");
}

async function saveHistoryDialog(dialog, action, reload) {
  const error = dialog.querySelector("[data-history-error]");
  const controls = [...dialog.querySelectorAll("button")].filter(button => !button.disabled);
  controls.forEach(button => { button.disabled = true; });
  dialog.setAttribute("aria-busy", "true");
  error.textContent = "";
  try {
    const notice = await action();
    dialog.close();
    toast(notice);
    await reload();
  } catch (failure) {
    error.textContent = failure.message;
  } finally {
    controls.forEach(button => { button.disabled = false; });
    dialog.removeAttribute("aria-busy");
  }
}

async function editDeliveryHistory(dialog, row, today, reload) {
  const paper = !row || row.source === "paper";
  const body = openHistoryDialog(dialog, row ? "Edit delivery" : "Log paper-ticket delivery", '<p class="loading">Loading options…</p>');
  const requestKey = row ? "" : deliveryRequestKey();
  try {
    const options = await jget(deliveryManageApi + "/options");
    if (!body.isConnected || !dialog.open) return;
    const date = row?.log_day || today;
    body.innerHTML = `<form class="delivery-history-fields">
      <label>Driver <select name="driver_id" required></select></label>
      ${paper ? '<label>Fulfillment location <select name="location_id" required></select></label>' : ""}
      <label>Delivery date <input type="date" name="date" required value="${esc(date)}"></label>
      <label>Delivery time ${paper ? "(optional)" : ""} <input type="time" name="time" ${paper ? "" : "required"}
        value="${esc(row?.log_clock || "")}"></label>
      ${paper ? `<label>Recipient or destination <input name="destination" maxlength="120" required value="${esc(row?.destination)}"></label>
        <label>Delivery address (optional) <textarea name="address" rows="2" maxlength="400">${esc(row?.address)}</textarea></label>
        <label>Paper ticket reference (optional) <input name="ticket_reference" maxlength="80" value="${esc(row?.ticket_reference)}"></label>` : ""}
      <label>Received by (optional) <input name="recipient" maxlength="120" value="${esc(row?.recipient)}"></label>
      <label>Delivery note (optional) <textarea name="note" rows="2" maxlength="500">${esc(row?.note)}</textarea></label>
      <label>Actual miles (optional) <input type="number" name="actual_miles" step="0.01" min="0" value="${esc(row?.actual_miles)}"></label>
      ${["photo", "signature"].map(kind => `
        <label>${row?.["has_" + kind] ? "Replace" : "Add"} ${kind} (optional) <input name="${kind}" type="file" accept="image/*"></label>
        ${row?.["has_" + kind] ? `<label class="delivery-history-check"><input type="checkbox" name="remove_${kind}"> Remove current ${kind}</label>` : ""}
      `).join("")}
      <div class="heading-actions"><button type="submit">Save delivery</button>
        ${row ? '<button type="button" class="secondary" data-remove-paper>Delete delivery report</button>' : ""}
      </div></form>`;
    const form = body.querySelector("form"), fields = form.elements;
    for (const worker of options.staff.filter(worker => worker.active || worker.id === row?.driver_id)) {
      fields.driver_id.add(new Option(worker.name, worker.id));
    }
    fields.driver_id.value = row?.driver_id ?? activeStaff.staff_id;
    if (paper) {
      for (const location of options.locations.filter(location => location.active || location.id === row?.location_id)) {
        fields.location_id.add(new Option(location.name, location.id));
      }
      fields.location_id.value = row?.location_id ?? activeStaff.location ?? fields.location_id.options[0]?.value;
      if (row?.entity_id != null) fields.location_id.disabled = true;
    }
    form.onsubmit = event => {
      event.preventDefault();
      saveHistoryDialog(dialog, async () => {
        const data = {driver_id: Number(fields.driver_id.value), recipient: fields.recipient.value, note: fields.note.value,
          actual_miles: fields.actual_miles.value};
        if (paper) {
          Object.assign(data, {location_id: Number(fields.location_id.value), date: fields.date.value, time: fields.time.value,
            destination: fields.destination.value, address: fields.address.value, ticket_reference: fields.ticket_reference.value});
        } else if (fields.date.value !== row.log_day || fields.time.value !== row.log_clock) {
          Object.assign(data, {date: fields.date.value, time: fields.time.value});
        }
        for (const kind of ["photo", "signature"]) {
          const file = fields[kind].files[0];
          if (file) data[kind] = await encodeDeliveryImage(file, kind === "signature");
          else if (fields["remove_" + kind]?.checked) data[kind] = null;
        }
        if (row) await jpost(deliveryManageApi + "/" + row.source + "/" + row.record_id, data, "PUT");
        else await jpost(deliveryManageApi + "/paper", {...data, request_key: requestKey});
        return "Delivery saved.";
      }, reload);
    };
    const remove = body.querySelector("[data-remove-paper]");
    if (remove) remove.onclick = () => {
      if (!confirm("Delete this delivery report from history? The order, ticket, and completed-delivery status will be kept.")) return;
      saveHistoryDialog(dialog, async () => {
        await jpost(deliveryManageApi + "/" + row.source + "/" + row.record_id, {confirmed:true}, "DELETE");
        return "Delivery report deleted.";
      }, reload);
    };
  } catch (error) {
    if (body.isConnected) body.textContent = error.message;
  }
}

async function matchDeliveryOrder(dialog, row, reload) {
  const endpoint = deliveryManageApi + "/paper/" + row.record_id;
  const body = openHistoryDialog(dialog, "Link paper delivery to an order", `
    <p>${esc(row.destination)} · ${esc(row.delivered_local)}${row.ticket_reference ? " · Paper ticket " + esc(row.ticket_reference) : ""}</p>
    ${row.entity_id != null ? `<p>Linked to order #${esc(row.increment_id)}.
      <button type="button" class="secondary" data-unlink>Unlink order</button></p>` : ""}
    <form class="bar"><label>Order number or recipient <input type="search" required name="q" maxlength="120"
      value="${esc(row.ticket_reference || row.destination)}"></label><button type="submit">Find orders</button></form>
    <div data-order-matches aria-live="polite"></div>`);
  const form = body.querySelector("form"), matches = body.querySelector("[data-order-matches]");
  const link = (eid, usePaperProof = false) => saveHistoryDialog(dialog, async () => {
    await jpost(endpoint + "/order", {entity_id: eid, use_paper_proof: usePaperProof}, "PUT");
    return eid == null ? "Order unlinked. The paper delivery and its proof are still in the log." : "Paper delivery linked to the order.";
  }, reload);
  const unlink = body.querySelector("[data-unlink]");
  if (unlink) unlink.onclick = () => link(null);
  let version = 0;
  const search = async () => {
    const request = ++version;
    matches.textContent = "Searching orders…";
    try {
      const data = await jget(endpoint + "/orders?" + new URLSearchParams({q: form.elements.q.value.trim()}));
      if (!body.isConnected || request !== version) return;
      matches.innerHTML = data.rows.length ? `<div class="table-scroll"><table class="grid">
        <thead><tr><th>Order</th><th>Recipient</th><th>Address</th><th>Scheduled</th><th>Link</th></tr></thead>
        <tbody>${data.rows.map(order => `<tr><td>#${esc(order.increment_id)}</td><td>${esc(order.shipping_name || "—")}</td>
          <td>${esc(order.shipping_addr_raw || "—")}</td><td>${esc(order.delivery_date || "—")}</td>
          <td><button type="button" class="secondary" data-order="${order.entity_id}"
            ${order.has_recorded_proof ? "data-existing-proof" : ""} ${row.entity_id === order.entity_id ? "disabled" : ""}>
            ${row.entity_id === order.entity_id ? "Linked" : "Link order"}</button></td></tr>`).join("")}</tbody>
        </table></div>` : '<p class="empty-state">No matching delivery orders at this location.</p>';
    } catch (error) {
      if (body.isConnected && request === version) matches.textContent = error.message;
    }
  };
  form.onsubmit = event => { event.preventDefault(); search(); };
  matches.onclick = event => {
    const button = event.target.closest("[data-order]");
    if (!button) return;
    const usePaperProof = button.hasAttribute("data-existing-proof");
    if (usePaperProof && !confirm("This order already has a delivery record. Show the paper-ticket proof on the order? Unlinking will restore the original proof.")) return;
    link(Number(button.dataset.order), usePaperProof);
  };
  await search();
}

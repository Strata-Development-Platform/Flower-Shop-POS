/* Vendor profiles, invoice entry and spending by invoice date. */
"use strict";
const vendorBillingState = {period: "monthly", date: null, vendor_id: "", q: "", include_voided: false, page: 1};

function vendorBillingParams() {
  const s = vendorBillingState;
  return new URLSearchParams({period: s.period, date: s.date || businessDay(), vendor_id: s.vendor_id,
    q: s.q, include_voided: s.include_voided ? "1" : "0", page: s.page, pageSize: 50});
}

function vendorBillingSummary(rows) {
  if (!rows.length) return '<p class="empty-state">No vendor invoices in this period. Add a vendor, then record its invoices.</p>';
  return `<div class="table-scroll"><table><thead><tr><th>Vendor</th><th>Invoices</th><th>Invoiced spend</th><th>Paid on invoices</th><th>Outstanding</th></tr></thead>
    <tbody>${rows.map(row => `<tr><td><button class="text-button" data-vendor-filter="${row.vendor_id}">${esc(row.vendor_name)}</button></td>
      <td>${row.invoice_count}</td><td>${money(row.total_cents / 100)}</td><td>${money(row.paid_cents / 100)}</td>
      <td>${money(row.outstanding_cents / 100)}</td></tr>`).join("")}</tbody></table></div>`;
}

async function renderVendorBilling() {
  const s = vendorBillingState, day = s.date || businessDay();
  $("#view").innerHTML = `${pageHeading("Vendor invoices", "Track vendor costs by invoice date.")}
    <section class="panel"><form id="vendor-filters" class="bar">
      <label>Period <select name="period">${["daily", "monthly", "quarterly", "yearly"].map(p => `<option value="${p}" ${s.period === p ? "selected" : ""}>${p[0].toUpperCase() + p.slice(1)}</option>`).join("")}</select></label>
      <label>Date in period <input name="date" type="date" required value="${esc(day)}"></label>
      <label>Vendor <select name="vendor_id" id="vendor-filter"><option value="">All vendors</option></select></label>
      <label>Find invoice <input name="q" type="search" maxlength="200" value="${esc(s.q)}" placeholder="Invoice number or description"></label>
      <label><input name="include_voided" type="checkbox" ${s.include_voided ? "checked" : ""}> Show voided invoices</label>
      <button type="submit">View spending</button></form>
      <div class="bar"><button id="vendor-add" type="button">Add vendor</button><button id="vendor-edit" class="secondary" type="button" disabled>Edit selected vendor</button>
        <button id="vendor-invoice-add" type="button" disabled>Add invoice</button><button id="vendor-export" class="secondary" type="button" disabled>Download invoices CSV</button></div>
      ${activeStaff.location == null ? '<p class="notice">Select a shop location before adding or editing invoices. This report currently covers all locations.</p>' : ""}</section>
    <div id="vendor-results" aria-live="polite"><p class="loading">Loading vendor spending…</p></div>`;
  const target = $("#vendor-results"), form = $("#vendor-filters");
  form.onsubmit = event => {
    event.preventDefault();
    for (const key of ["period", "date", "vendor_id", "q"]) s[key] = form.elements[key].value;
    s.include_voided = form.elements.include_voided.checked;
    s.page = 1;
    return renderVendorBilling();
  };
  try {
    const [vendors, data] = await Promise.all([jget("/api/vendor-billing/vendors"), jget("/api/vendor-billing/invoices?" + vendorBillingParams())]);
    if (!target.isConnected) return;
    const filter = $("#vendor-filter");
    filter.innerHTML = '<option value="">All vendors</option>' + vendors.map(v => `<option value="${v.id}">${esc(v.name)}</option>`).join("");
    filter.value = s.vendor_id;
    $("#vendor-add").onclick = () => openVendorEditor(null);
    $("#vendor-edit").disabled = !s.vendor_id;
    $("#vendor-edit").onclick = () => openVendorEditor(vendors.find(v => String(v.id) === String(s.vendor_id)));
    $("#vendor-invoice-add").disabled = !vendors.length || activeStaff.location == null;
    $("#vendor-invoice-add").onclick = () => openVendorInvoiceEditor(vendors);
    $("#vendor-export").disabled = false;
    $("#vendor-export").onclick = () => window.location.assign("/api/vendor-billing/export?" + vendorBillingParams());
    const totals = data.totals;
    target.innerHTML = `<div class="metric-grid">${metric("Invoiced spend", money(totals.total_cents / 100))}
      ${metric("Paid on these invoices", money(totals.paid_cents / 100))}${metric("Outstanding", money(totals.outstanding_cents / 100))}
      ${metric("Invoices", totals.invoice_count)}</div><section class="panel"><h2>Spending per vendor · ${esc(data.from)} to ${esc(data.to)}</h2>
      <p class="sub">${esc(data.basis)}</p>${vendorBillingSummary(data.by_vendor)}</section>
      <section class="panel"><h2>Vendor invoices</h2>${data.rows.length ? `<div class="table-scroll"><table><thead><tr>
        <th>Invoice</th><th>Vendor</th><th>Invoice date</th><th>Due</th><th>Location</th><th>Total</th><th>Paid</th><th>Outstanding</th><th>Status</th></tr></thead><tbody>
        ${data.rows.map(row => `<tr><td><button class="text-button" data-vendor-invoice="${row.id}">${esc(row.number)}</button></td>
          <td>${esc(row.vendor_name)}</td><td>${esc(dateLabel(row.invoice_date))}</td><td>${row.due_date ? esc(dateLabel(row.due_date)) : "—"}</td>
          <td>${esc(row.location_name)}</td><td>${money(row.total_amount)}</td><td>${money(row.paid_amount)}</td>
          <td>${row.voided_at ? "—" : money(row.outstanding_amount)}</td><td>${esc(row.status)}</td></tr>`).join("")}</tbody></table></div>` : '<p class="empty-state">No matching invoices.</p>'}
        <div class="bar"><button id="vendor-prev" class="secondary" ${data.page <= 1 ? "disabled" : ""}>Previous</button>
          <span>Page ${data.page} · ${data.total} invoices</span><button id="vendor-next" class="secondary" ${data.page * data.pageSize >= data.total ? "disabled" : ""}>Next</button></div></section>`;
    target.querySelectorAll("[data-vendor-filter]").forEach(b => b.onclick = () => {s.vendor_id = b.dataset.vendorFilter; s.page = 1; return renderVendorBilling();});
    target.querySelectorAll("[data-vendor-invoice]").forEach(b => b.onclick = async () => {
      try {
        const invoice = await jget("/api/vendor-billing/invoices/" + b.dataset.vendorInvoice);
        if (target.isConnected) openVendorInvoiceEditor(vendors, invoice);
      }
      catch (error) {toast(error.message, false);}
    });
    $("#vendor-prev").onclick = () => {s.page--; return renderVendorBilling();};
    $("#vendor-next").onclick = () => {s.page++; return renderVendorBilling();};
  } catch (error) {
    if (target.isConnected) target.innerHTML = `<p class="err" role="alert">${esc(error.message)}</p>`;
  }
}

function vendorDialog(title, content) {
  const dialog = document.createElement("dialog");
  dialog.className = "vendor-editor";
  dialog.setAttribute("aria-label", title);
  dialog.innerHTML = `<h2>${esc(title)}</h2>${content}`;
  document.body.append(dialog);
  dialog.addEventListener("close", () => dialog.remove(), {once: true});
  dialog.showModal();
  return dialog;
}

function openVendorEditor(vendor) {
  const dialog = vendorDialog(vendor ? "Edit vendor" : "Add vendor", `<form id="vendor-profile-form">
    ${[["name", "Vendor name", 160], ["contact", "Contact person", 160], ["phone", "Phone", 60], ["email", "Email", 254]].map(([key, label, max]) =>
      `<label>${label}<input name="${key}" maxlength="${max}" ${key === "name" ? "required autofocus" : ""} value="${esc(vendor?.[key] || "")}"></label>`).join("")}
    <label>Address<textarea name="address" maxlength="1000">${esc(vendor?.address || "")}</textarea></label>
    <label>Notes<textarea name="notes" maxlength="2000">${esc(vendor?.notes || "")}</textarea></label>
    <p class="err" role="alert"></p><div class="bar"><button type="submit">Save vendor</button><button type="button" data-close class="secondary">Cancel</button></div></form>`);
  const form = dialog.querySelector("form"), save = form.querySelector('[type="submit"]');
  dialog.querySelector("[data-close]").onclick = () => dialog.close();
  form.onsubmit = async event => {
    event.preventDefault();
    if (save.disabled) return;
    save.disabled = true;
    try {
      const fields = Object.fromEntries(["name", "contact", "phone", "email", "address", "notes"].map(k => [k, form.elements[k].value]));
      const result = await jpost("/api/vendor-billing/vendors" + (vendor ? "/" + vendor.id : ""), {...fields, ...(vendor ? {version: vendor.version} : {})}, vendor ? "PUT" : "POST");
      vendorBillingState.vendor_id = String(result.id);
      vendorBillingState.page = 1;
      dialog.close();
      await renderVendorBilling();
    } catch (error) {form.querySelector("[role=alert]").textContent = error.message;}
    finally {save.disabled = false;}
  };
}

function openVendorInvoiceEditor(vendors, invoice = null) {
  const editable = !invoice?.voided_at && activeStaff.location != null;
  const selectedVendor = invoice?.vendor_id || vendorBillingState.vendor_id || vendors[0]?.id;
  const dialog = vendorDialog(invoice ? "Vendor invoice " + invoice.number : "Add vendor invoice", `<form id="vendor-invoice-form"><fieldset ${editable ? "" : "disabled"}>
    <label>Vendor<select name="vendor_id" required>${vendors.map(v => `<option value="${v.id}" ${String(v.id) === String(selectedVendor) ? "selected" : ""}>${esc(v.name)}</option>`).join("")}</select></label>
    <label>Invoice number<input name="number" maxlength="120" required autofocus value="${esc(invoice?.number || "")}"></label>
    <label>Invoice date<input name="invoice_date" type="date" required value="${esc(invoice?.invoice_date || vendorBillingState.date || businessDay())}"></label>
    <label>Due date<input name="due_date" type="date" value="${esc(invoice?.due_date || "")}"></label>
    <label>Invoice total, including tax and shipping<input name="total_amount" type="number" min="0.01" max="999999999.99" step="0.01" required value="${invoice ? invoice.total_amount.toFixed(2) : ""}"></label>
    <label>Amount already paid<input name="paid_amount" type="number" min="0" max="999999999.99" step="0.01" required value="${invoice ? invoice.paid_amount.toFixed(2) : "0.00"}"></label>
    <label>Description / notes<textarea name="description" maxlength="2000">${esc(invoice?.description || "")}</textarea></label></fieldset>
    ${invoice?.voided_at ? `<p class="notice">Voided: ${esc(invoice.void_reason)}</p>` : ""}
    <p class="err" role="alert"></p><div class="bar">${editable ? '<button type="submit">Save invoice</button>' : ""}<button type="button" data-close class="secondary">Close</button></div></form>
    ${invoice && editable ? '<details><summary>Void this invoice</summary><p>Removes it from spending totals and keeps its history.</p><label>Reason<input data-void-reason maxlength="1000"></label><button type="button" data-void class="secondary">Void invoice</button></details>' : ""}`);
  const form = dialog.querySelector("form"), status = form.querySelector("[role=alert]"), save = form.querySelector('[type="submit"]');
  const requestKey = invoice ? null : crypto.randomUUID();
  dialog.querySelector("[data-close]").onclick = () => dialog.close();
  form.onsubmit = async event => {
    event.preventDefault();
    if (!editable || save.disabled) return;
    save.disabled = true;
    try {
      const fields = Object.fromEntries(["number", "invoice_date", "due_date", "total_amount", "paid_amount", "description"].map(k => [k, form.elements[k].value]));
      const result = await jpost("/api/vendor-billing/invoices" + (invoice ? "/" + invoice.id : ""), {
        ...fields, vendor_id: Number(form.elements.vendor_id.value), ...(invoice ? {version: invoice.version} : {request_key: requestKey}),
      }, invoice ? "PUT" : "POST");
      Object.assign(vendorBillingState, {date: result.invoice_date, vendor_id: String(result.vendor_id), page: 1, q: ""});
      dialog.close();
      await renderVendorBilling();
    } catch (error) {status.textContent = error.message;}
    finally {save.disabled = false;}
  };
  const voidButton = dialog.querySelector("[data-void]");
  if (voidButton) voidButton.onclick = async () => {
    const reason = dialog.querySelector("[data-void-reason]").value.trim();
    if (!reason) {status.textContent = "Enter a reason before voiding this invoice."; return;}
    if (!confirm("Void vendor invoice " + invoice.number + " and remove it from spending totals?")) return;
    if (save.disabled) return;
    save.disabled = voidButton.disabled = true;
    try {
      await jpost(`/api/vendor-billing/invoices/${invoice.id}/void`, {version: invoice.version, reason});
      dialog.close();
      await renderVendorBilling();
    } catch (error) {status.textContent = error.message;}
    finally {save.disabled = voidButton.disabled = false;}
  };
}

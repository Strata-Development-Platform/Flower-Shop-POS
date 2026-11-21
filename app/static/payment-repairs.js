"use strict";

function paymentRepairBackupLink(url) {
  return typeof url === "string" && /^\/api\/admin\/payment-repairs\/backups\/[a-f0-9]{32}$/.test(url)
    ? `<a href="${esc(url)}">Download safety backup</a>` : "";
}

function paymentRepairReview(result, reversing) {
  const original = result.original, verified = result.verified;
  const originalDate = original.paid_at ? dateTimeLabel(original.paid_at, true) : "Not recorded";
  const verifiedDate = dateLabel(verified.business_date, "short");
  const before = reversing ? [verifiedDate, verified.method, verified.check_number] :
    [originalDate, original.method_label || original.method, original.check_number];
  const after = reversing ? [originalDate, original.method_label || original.method, original.check_number] :
    [verifiedDate, verified.method, verified.check_number];
  return `<h3 id="payment-repair-review-title" tabindex="-1">${reversing ? "Review reversal" : "Review payment details"}</h3>
    <p><strong>Invoice ${esc(result.invoice)}</strong>${result.customer ? ` · ${esc(result.customer)}` : ""}</p>
    <p>Existing payment: <strong>${money(result.amount)}</strong>. Payment amounts and account balances will stay the same.</p>
    <div class="payment-repair-scroll"><table><thead><tr><th>Detail</th><th>${reversing ? "Added details" : "Current display"}</th><th>After ${reversing ? "reversal" : "repair"}</th></tr></thead>
      <tbody>${["Paid on", "Payment method", "Check #"].map((label,index) =>
        `<tr><th scope="row">${label}</th><td>${esc(before[index] || "Not recorded")}</td><td>${esc(after[index] || "Not recorded")}</td></tr>`).join("")}</tbody></table></div>
    ${reversing ? "<p>Only this repair’s added details will be reversed. Newer orders and payments are preserved.</p>" :
      `<details><summary>Source verification</summary><p>${esc(result.review_note)}</p></details>`}
    <p>A validated safety backup will be created before this change.</p>`;
}

async function bindPaymentRepairSettings(panel) {
  const endpoint = "/api/admin/payment-repairs";
  panel.innerHTML = `<section><h3>Historical payment details</h3>
    <p>Recover verified dates, payment methods and check numbers on existing imported payments. Original records and money received are preserved.</p>
    <p>Choose a reviewed payment repair file to see the exact change before applying it. Repair files are different from POS backup ZIPs.</p>
    <div class="bar"><label>Reviewed repair file <input type="file" accept=".json,application/json" data-repair-file></label>
      <button type="button" data-preview disabled>Preview repair</button></div>
    <p role="status" aria-live="polite" data-status></p>
    <p data-backup></p>
  </section>
  <section data-review hidden aria-labelledby="payment-repair-review-title">
    <div data-details></div>
    <div class="bar"><button type="button" data-commit disabled>Apply reviewed details</button>
      <button type="button" class="secondary" data-cancel>Cancel</button></div>
  </section>
  <section><h3>Recent payment detail repairs</h3>
    <p>Up to 100 recent repairs. Safety backups contain private shop data.</p>
    <div data-history><p>Loading repair history…</p></div>
  </section>`;

  const file = panel.querySelector("[data-repair-file]"), previewButton = panel.querySelector("[data-preview]");
  const review = panel.querySelector("[data-review]"), commit = panel.querySelector("[data-commit]");
  const status = panel.querySelector("[data-status]"), backup = panel.querySelector("[data-backup]");
  const history = panel.querySelector("[data-history]");
  let packet = null, pending = null, busy = false, generation = 0, maxBytes = 64 * 1024;

  function controls(value) {
    busy = value;
    for (const button of panel.querySelectorAll("button")) button.disabled = value;
    file.disabled = value;
    previewButton.disabled = value || !file.files?.length;
    commit.disabled = value || !pending;
  }

  function clearReview() {
    pending = null;
    review.hidden = true;
    commit.disabled = true;
  }

  async function loadHistory() {
    const data = await jget(endpoint);
    if (!panel.isConnected) return;
    maxBytes = data.max_file_bytes;
    history.innerHTML = data.rows.length ? `<div class="payment-repair-scroll"><table>
      <thead><tr><th>Invoice</th><th>Payment</th><th>Verified details</th><th>Status</th><th>Recorded by</th><th>Actions</th></tr></thead>
      <tbody>${data.rows.map(row => `<tr>
        <td><button type="button" class="secondary" data-invoice="${esc(row.entity_id)}">${esc(row.invoice)}</button></td>
        <td>${money(row.amount)}</td><td>${esc(dateLabel(row.business_date,"short"))}<br>${esc(row.method)}${row.check_number ? `<br>Check # ${esc(row.check_number)}` : ""}</td>
        <td>${esc(row.status)}</td><td>${esc(row.verified_by)}<br>${esc(dateTimeLabel(row.verified_at,true))}</td>
        <td>${row.status !== "Reversed" ? `<button type="button" class="secondary" data-reverse="${esc(row.repair_key)}">Review reversal</button>` : ""}
          ${paymentRepairBackupLink(row.backup_url)}</td></tr>`).join("")}</tbody></table></div>` :
      "<p>No payment detail repairs have been recorded.</p>";
    for (const button of history.querySelectorAll("[data-invoice]")) {
      button.onclick = () => openOrder(Number(button.dataset.invoice), () => show("settings"));
    }
    for (const button of history.querySelectorAll("[data-reverse]")) {
      button.onclick = () => previewReversal(button.dataset.reverse);
    }
    controls(busy);
  }

  function display(result, reversing) {
    pending = {result, reversing};
    panel.querySelector("[data-details]").innerHTML = paymentRepairReview(result,reversing);
    commit.textContent = reversing ? "Reverse these details" : "Apply reviewed details";
    review.hidden = false;
    panel.querySelector("#payment-repair-review-title").focus();
    status.textContent = "Review the displayed details, then choose whether to continue.";
  }

  file.onchange = () => {
    generation++;
    packet = null;
    clearReview();
    status.textContent = "";
    backup.textContent = "";
    controls(false);
  };
  panel.querySelector("[data-cancel]").onclick = () => { generation++; clearReview(); controls(false); };

  previewButton.onclick = async () => {
    if (busy || !file.files?.length) return;
    const sequence = ++generation;
    clearReview();
    controls(true);
    status.textContent = "Checking the reviewed file against current payment records…";
    backup.textContent = "";
    try {
      if (file.files[0].size > maxBytes) throw new Error("Choose a reviewed payment repair JSON file smaller than 64 KB.");
      try { packet = JSON.parse(await file.files[0].text()); }
      catch { throw new Error("Choose a valid reviewed payment repair JSON file."); }
      const result = await jpost(endpoint+"/preview",{packet});
      if (panel.isConnected && generation === sequence) {
        if (result.status) {
          clearReview();
          status.textContent=result.status === "already_applied" ? "These details are already applied. Review the repair history below." : "These details have already been reversed.";
          backup.innerHTML=paymentRepairBackupLink(result.backup_url);
          await loadHistory();
        } else display(result,false);
      }
    } catch (error) {
      if (panel.isConnected && generation === sequence) { packet=null; status.textContent=error.message; }
    } finally { if (panel.isConnected && generation === sequence) controls(false); }
  };

  async function previewReversal(key) {
    if (busy) return;
    const sequence = ++generation;
    clearReview();
    controls(true);
    status.textContent = "Preparing the reversal preview…";
    backup.textContent = "";
    try {
      const result = await jpost(endpoint+"/reverse/preview",{repair_key:key});
      if (panel.isConnected && generation === sequence) display(result,true);
    } catch (error) {
      if (panel.isConnected && generation === sequence) status.textContent=error.message;
    } finally { if (panel.isConnected && generation === sequence) controls(false); }
  }

  commit.onclick = async () => {
    if (busy || !pending) return;
    const selection = pending;
    controls(true);
    status.textContent = "Validating the safety backup and saving the reviewed change…";
    const body = selection.reversing ? {repair_key:selection.result.repair_key,state_sha256:selection.result.state_sha256} : {packet};
    body.preview_token=selection.result.preview_token;
    try {
      const result = await jpost(endpoint+(selection.reversing ? "/reverse" : "/apply"),body);
      if (!panel.isConnected) return;
      clearReview();
      packet=null;
      file.value="";
      status.textContent = ({applied:"Verified details applied. Payment amounts and balances were preserved.",
        reversed:"Verified details reversed. Newer orders and payments were preserved.",
        already_applied:"These details were already applied. No duplicate was created.",
        already_reversed:"These details have already been reversed."})[result.status] || "Repair history updated.";
      backup.innerHTML=paymentRepairBackupLink(result.backup_url);
      try { await loadHistory(); }
      catch { status.textContent+=" Repair history could not refresh; reopen this panel to check it."; }
    } catch (error) {
      if (panel.isConnected) { clearReview(); status.textContent=error.message; }
    } finally { if (panel.isConnected) controls(false); }
  };

  try { await loadHistory(); }
  catch (error) { status.textContent=error.message; history.textContent="Repair history is unavailable."; }
}

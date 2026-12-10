/* Administrator-approved order reversal and durable refund recording. */
"use strict";

function removalMoney(cents) { return money(cents / 100); }
function removalAmounts(view) {
  return `<dl class="removal-amounts"><div><dt>Order charge to reverse</dt><dd>${removalMoney(view.charge_cents)}</dd></div>
    <div><dt>Money to return (${view.returns.filter(row=>!row.restore_credit).length} payments)</dt><dd>${removalMoney(view.refund_cents)}</dd></div>
    <div><dt>Money still to record returned</dt><dd>${removalMoney(view.remaining_refund_cents)}</dd></div>
    <div><dt>House Account balance before → after</dt><dd>${removalMoney(view.account_before_cents)} → ${removalMoney(view.account_after_cents)}</dd></div>
    <div><dt>Store credit before → after</dt><dd>${removalMoney(view.credit_before_cents)} → ${removalMoney(view.credit_after_cents)}</dd></div></dl>`;
}

function removalReceiptMarkup(view) {
  if (!view || view.state !== "complete") return "";
  return `<section class="panel"><h3>Order removed · retained in Accounting</h3>
    <p>${esc(dateTimeLabel(view.removed_at, true))} · ${esc(view.reason)} · Reference ${esc(view.workflow_key || "")}</p>
    <p>Charge reversed: ${removalMoney(view.charge_cents)}. Amount due: ${removalMoney(0)}. Money returned: ${removalMoney(view.refund_cents)}.</p>
    <ul>${view.returns.map(row=>`<li>${row.restore_credit ? "Store credit restored" : "Refund · " + esc(row.label)}: ${removalMoney(row.cents)}${row.reference ? " · " + esc(row.reference) : ""}</li>`).join("")}</ul>
    <p>Account balance after: ${removalMoney(view.account_after_cents)} · Store credit after: ${removalMoney(view.credit_after_cents)}</p>
    <a class="btn secondary" href="/print/${Number(view.entity_id)}/ticket?format=current" target="_blank" rel="noopener">Open retained ticket</a></section>`;
}

async function openOrderRemoval(order, onSaved) {
  if (document.getElementById("order-removal-dialog")) return;
  const dialog = document.createElement("dialog"), opener = document.activeElement;
  dialog.id = "order-removal-dialog"; dialog.className = "order-removal-dialog";
  dialog.setAttribute("aria-labelledby", "order-removal-title");
  dialog.innerHTML = '<h2 id="order-removal-title">Delete order</h2><p role="status">Loading refund and balance preview…</p><button type="button" data-removal-close>Keep order</button>';
  document.body.append(dialog); dialog.showModal();
  let view, busy=false, startRequest=null, openWireOut=false;
  dialog.addEventListener("close", async () => {
    dialog.remove();
    if (!openWireOut) opener?.focus();
    if (view?.state === "pending") await onSaved();
    if (!openWireOut) return;
    const panel = document.getElementById("order-wire-out");
    const verification = panel?.querySelector("[data-wire-recover]")?.closest("details");
    if (verification) verification.open = true;
    const target = verification?.querySelector("summary") || panel?.querySelector("[data-wire-refresh]") || panel;
    if (target === panel && panel) panel.tabIndex = -1;
    (target || opener)?.focus();
  }, {once:true});
  const close = () => {dialog.querySelector('[data-removal-close]').onclick=()=>dialog.close();};
  close();
  const call = async body => {
    if (busy) return;
    busy=true;
    dialog.querySelectorAll('button').forEach(button=>button.disabled=true);
    const status=dialog.querySelector('[data-removal-status]');
    status.textContent="Recording…";
    try {
      view=await jpost(`/api/order/${order.entity_id}/removal`,body);
      if(view.state==="already_removed") {
        dialog.close();toast("This ticket was already removed and is retained in Accounting");await onSaved();return;
      }
      if(view.state==="complete") {
        dialog.close();toast("Order removed · records retained in Accounting");await onSaved();return;
      }
      if(view.state==="cancelled") {dialog.close();await onSaved();return;}
      if(dialog.isConnected)draw();
      else if(view.state==='pending')await onSaved();
    } catch(error) {
      if(dialog.isConnected)status.textContent=error.message + " Completed refunds remain recorded. Use Refresh status before returning any money again.";
    } finally {
      busy=false;
      if(dialog.isConnected)dialog.querySelectorAll('button').forEach(button=>button.disabled=false);
      if(body.admin)body.admin.password="";
    }
  };
  async function refresh() {
    view=await jpost(`/api/order/${order.entity_id}/removal/preview`,{});
    if(view.state==="already_removed") {
      dialog.close();toast("This ticket was already removed and is retained in Accounting");await onSaved();return;
    }
    if(view.state==="complete") {dialog.close();await onSaved();return;}
    if(dialog.isConnected)draw();
  }
  function draw() {
    const pending=view.state==="pending";
    dialog.innerHTML=`<h2 id="order-removal-title">${pending ? "Complete removal" : view.draft ? "Delete draft" : "Delete order and record refunds"} · ${esc(view.increment_id)}</h2>
      <p>${esc(view.customer_name || "Customer")} · The ticket, original payments and ledger entries stay in Accounting.</p>
      ${view.already_cancelled ? '<p>The ticket is already canceled. Removal clears it from active orders with no additional charge reversal.</p>' : ''}
      ${removalAmounts(view)}
      ${pending ? '<p class="notice">Removal pending. Record each completed refund below, then review the updated balances and complete removal. Completed returns are saved immediately; do not issue them again.</p>' : ''}
      ${pending && !view.draft && !view.restock_options?.length ? '<p>No tracked items are available for automatic restocking. For older orders or products that were removed, review reusable items and adjust the catalog manually.</p>' : ''}
      ${view.blockers.length ? `<div role="alert"><strong>Resolve before removal</strong><ul>${view.blockers.map(row=>`<li>${esc(row.message)}</li>`).join('')}</ul>${view.blockers.some(row=>row.action!=="wire_out") ? "<p>Use the ticket’s Accounting and payment history to review these items.</p>" : ""}${view.blockers.some(row=>row.action==="wire_out") ? '<button type="button" class="secondary" data-removal-wire>Open Wire Out</button>' : ''}</div>` : ''}
      ${!view.returns.length ? '<p>No payment received. No money refund will be recorded.</p>' : ''}
      <div class="removal-returns">${view.returns.map((row,index)=>`<section class="panel"><h3>${row.restore_credit ? "Restore store credit" : "Refund · " + esc(row.label)} · ${removalMoney(row.cents)}</h3>
        <p>Original payment ${esc(row.payment_id)} · Received ${removalMoney(row.received_cents)} · Previously refunded ${removalMoney(row.received_cents-row.cents)}${row.check_number ? " · Check # " + esc(row.check_number) : ""}</p>
        ${row.completed ? `<p><strong>Recorded — do not return again.</strong> ${esc(row.reference)}</p>` : pending && !view.blockers.length ? `<form data-removal-return="${index}">
          ${row.restore_credit ? '<p>This restores the original customer’s spent credit. No cash or card refund is issued.</p>' : `<p>${row.reference_required ? "Complete the return using the original processor, check or payment service, then record its reference here. This POS does not send money back automatically." : "Return the cash to the customer before confirming."}</p>
            <label><input type="checkbox" name="returned" required> I confirm ${removalMoney(row.cents)} has been returned using ${esc(row.label)}.</label>`}
          ${row.reference_required ? '<label>Refund / payment return reference <input name="reference" maxlength="200" required></label>' : ''}
          <button type="submit">${row.restore_credit ? "Restore credit" : "Record completed refund"}</button></form>` : ''}</section>`).join('')}</div>
      ${!pending && !view.blockers.length ? `<form data-removal-start><label>Reason for removal <textarea name="reason" required maxlength="500"></textarea></label>
        ${activeStaff.admin ? '' : '<fieldset><legend>Administrator approval</legend><label>Username or email <input name="username" autocomplete="off" required></label><label>Password <input name="password" type="password" autocomplete="off" required></label></fieldset>'}
        <button type="submit">${view.returns.length ? "Approve removal · continue to refunds" : "Review and approve removal"}</button></form>` : ''}
      ${pending && view.can_complete ? `${view.restock_options?.length ? `<fieldset><legend>Return reusable items to stock</legend><p>Only select items physically available to sell again. Leave unchecked if they were used or discarded.</p>${view.restock_options.map((row,index)=>`<label><input type="checkbox" data-restock="${index}"> ${esc(row.name || row.sku)} (${esc(row.sku)}) <input type="number" data-restock-quantity="${index}" min="1" max="${Number(row.quantity)}" value="${Number(row.quantity)}" aria-label="Quantity to return for ${esc(row.name || row.sku)}"> of ${Number(row.quantity)}</label>`).join('')}</fieldset>` : ''}<p>${view.already_cancelled ? 'Confirm removal of the canceled ticket from active orders.' : `Confirm the balances shown above. This will reverse ${removalMoney(view.charge_cents)}, clear this order’s amount due and remove it from active orders.`}</p><button type="button" data-removal-complete>${view.already_cancelled ? 'Remove canceled ticket' : view.draft ? 'Delete draft' : 'Reverse charge and delete order'}</button>` : ''}
      ${pending && !view.returns.some(row=>row.completed) ? '<button type="button" class="secondary" data-removal-cancel>Cancel removal · keep order</button>' : ''}
      <p role="status" data-removal-status></p><div class="bar"><button type="button" class="secondary" data-removal-refresh>Refresh status</button><button type="button" class="secondary" data-removal-close>${pending ? 'Close · resume later' : 'Keep order'}</button></div>`;
    close();
    const wire = dialog.querySelector("[data-removal-wire]");
    if (wire) wire.onclick = () => { openWireOut = true; dialog.close(); };
    dialog.querySelector('[data-removal-refresh]').onclick=()=>refresh().catch(error=>{dialog.querySelector('[data-removal-status]').textContent=error.message;});
    const start=dialog.querySelector('[data-removal-start]');
    if(start)start.onsubmit=event=>{
      event.preventDefault();if(!start.reportValidity()||busy)return;
      const payload={action:'start',digest:view.digest,reason:start.elements.reason.value.trim()};
      const fingerprint=JSON.stringify(payload);
      if(startRequest?.fingerprint!==fingerprint)startRequest={fingerprint,key:uniquePaymentKey()};
      if(!activeStaff.admin) {payload.admin={username:start.elements.username.value,password:start.elements.password.value};start.elements.password.value='';}
      void call({...payload,request_key:startRequest.key});
    };
    dialog.querySelectorAll('[data-removal-return]').forEach(form=>{form.onsubmit=event=>{
      event.preventDefault();if(!form.reportValidity()||busy)return;
      const row=view.returns[Number(form.dataset.removalReturn)];
      void call({action:'return',request_key:view.workflow_key,kind:row.kind,payment_id:row.payment_id,
        returned:Boolean(form.elements.returned?.checked),reference:form.elements.reference?.value.trim()||''});
    };});
    const complete=dialog.querySelector('[data-removal-complete]');
    if(complete)complete.onclick=()=>{
      const restock=[];
      for(const checkbox of dialog.querySelectorAll('[data-restock]:checked')) {
        const index=Number(checkbox.dataset.restock), row=view.restock_options[index];
        const input=dialog.querySelector(`[data-restock-quantity="${index}"]`);
        if(!input.reportValidity())return;
        restock.push({reference:row.reference,original_sku:row.original_sku,quantity:Number(input.value)});
      }
      return call({action:'complete',request_key:view.workflow_key,digest:view.digest,restock});
    };
    const cancel=dialog.querySelector('[data-removal-cancel]');
    if(cancel)cancel.onclick=()=>call({action:'cancel',request_key:view.workflow_key});
  }
  try {await refresh();}catch(error){if(dialog.isConnected)dialog.querySelector('[role="status"]').textContent=error.message;}
}

/* Reuse the standard wire-out and account-collection screens inside the register. */
"use strict";
let retailWorkflowMode = null;
async function startRetailEmbeddedWorkflow() {
  const params = new URLSearchParams(location.search);
  const ticket = params.get("register-ticket");
  if (ticket && /^\d+$/.test(ticket) && mayOpen("orders")) {
    await show("orders"); await openOrder(Number(ticket)); return true;
  }
  const mode = params.get("register-workflow");
  if (window.parent === window || !["wire-out","house-payment"].includes(mode)) return false;
  const tab = mode === "wire-out" ? "new" : "collections";
  if (!mayOpen(tab)) { $("#view").textContent = "You do not have permission to use this register action."; return true; }
  if (String(activeStaff.location) !== params.get("register-location") || String(activeStaff.register) !== params.get("register-terminal")) {
    $("#view").textContent = "The selling location or register changed. Close this screen and reopen the register."; return true;
  }
  retailWorkflowMode = mode; document.body.classList.add("register-workflow");
  await show(tab);
  if (mode === "wire-out") {
    $("#f-request").value="Walk-In";$("#f-request").dispatchEvent(new Event("change"));
    $("#f-fulfillment").value="Wire Out";$("#f-fulfillment").dispatchEvent(new Event("change"));
    const taker=$("#intake-employee");if(taker && [...taker.options].some(x=>x.value===String(activeStaff.staff_id)))taker.value=String(activeStaff.staff_id);
  }
  let filled=false;
  window.addEventListener("message",async event=>{
    if(event.origin!==location.origin || event.source!==window.parent || event.data?.type!=="retail-workflow-fill" || event.data.mode!==mode || filled)return;
    filled=true;const draft=event.data.draft;
    if(mode==="house-payment") {
      if(draft.customer?.customer_id){pendingCollection={account:draft.customer.customer_id};await show("collections");}
      return;
    }
    formItems.splice(0,formItems.length,...draft.items);drawItems();cust=draft.customer;
    if(cust){fillSenderFromBuyer();showSelectedCustomer();}
    {
      for(const key of ["name","phone","email"]){const input=$(key==="name"?"#f-sender":"#f-sender-"+key);if(input)input.value=draft.sender[key]||"";}
      fillIntakeAddress("f-sender-address",savedIntakeAddress(draft.sender.address));
    }
    for(const key of ["name","phone","email"]){const input=$(key==="name"?"#f-recipient":"#f-recipient-"+key);if(input)input.value=draft.recipient[key]||"";}
    fillDeliveryLocation(draft.recipient.address);$("#f-ddate").value=draft.delivery_date;
    if($("#f-instructions"))$("#f-instructions").value=draft.delivery_instructions||"";
    taxPreview();
  });
  window.parent.postMessage({type:"retail-workflow-ready",mode},location.origin);
  return true;
}
function retailWireOutSaved(result) {
  if(retailWorkflowMode==="wire-out" && result.ok) window.parent.postMessage({type:"retail-wire-out-saved",entity_id:result.entity_id,increment_id:result.increment_id},location.origin);
}

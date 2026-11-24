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
  window.POSTouchKeyboard?.enable(document);
  await show(tab);
  if (mode === "wire-out") compactRetailWireOut();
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

let retailWirePanels = [];
function revealRetailWorkflowField(input) {
  const section=retailWirePanels.find(panel=>panel.contains(input));
  if(section) section.retailShow?.();
  if(input.closest?.("#counter-checkout")) document.body.dataset.flowPane="payment";
}
function compactRetailWireOut() {
  const fields=document.querySelector(".counter-fields"), checkout=document.getElementById("counter-checkout");
  if(!fields || !checkout)return;
  retailWirePanels=[...fields.children].filter(child=>child.tagName==="SECTION");
  const labels=["Order","Customer","Recipient","Items","Routing","Message"];
  const tabs=document.createElement("nav");tabs.className="retail-wire-tabs";tabs.setAttribute("aria-label","Wire-out sections");
  const buttons=[];
  retailWirePanels.forEach((panel,index)=>{
    const button=document.createElement("button");button.type="button";button.textContent=labels[index] || "Details";
    button.hidden=panel.hidden;
    button.setAttribute("aria-pressed",String(index===0));buttons.push(button);
    panel.classList.toggle("retail-wire-active",index===0);
    panel.retailShow=()=>{window.POSTouchKeyboard?.close();retailWirePanels.forEach((other,i)=>{other.classList.toggle("retail-wire-active",other===panel);buttons[i]?.setAttribute("aria-pressed",String(other===panel));});document.body.dataset.flowPane="details";};
    button.onclick=panel.retailShow;tabs.append(button);
  });fields.prepend(tabs);
  const actions=checkout.querySelector(".counter-actions");
  const scroll=document.createElement("div");scroll.className="retail-checkout-scroll";
  for(const child of [...checkout.children])if(child!==actions)scroll.append(child);
  checkout.prepend(scroll);
  const modes=document.createElement("nav");modes.className="retail-flow-modes";modes.setAttribute("aria-label","Wire-out panels");
  for(const [key,label] of [["details","Order details"],["payment","Payment"]]){const button=document.createElement("button");button.type="button";button.textContent=label;button.onclick=()=>{window.POSTouchKeyboard?.close();document.body.dataset.flowPane=key;};modes.append(button);}
  document.getElementById("view").insertBefore(modes,document.querySelector(".counter-intake"));document.body.dataset.flowPane="details";
}

function createRetailAccountPicker(root, choose, {endpoint="/api/register/open-accounts"} = {}) {
  root.innerHTML='<h2>Accounts with open balances</h2><label>Find an open account<input type="search" autocomplete="off" maxlength="120" data-account-filter placeholder="Customer or company name"></label><div class="retail-account-tools"><label>Sort<select data-account-sort><option value="name">Name: A–Z</option><option value="name_desc">Name: Z–A</option><option value="amount">Balance: highest first</option><option value="amount_asc">Balance: lowest first</option></select></label><button type="button" data-account-refresh>Refresh</button></div><p class="sub" data-account-scope></p><p role="status" data-account-count>Loading balances…</p><div class="retail-account-list" data-account-list role="list"></div>';
  const filter=root.querySelector('[data-account-filter]'), sort=root.querySelector('[data-account-sort]'), list=root.querySelector('[data-account-list]'), status=root.querySelector('[data-account-count]');
  let rows=[],revision=0,selected=null;
  function draw() {
    const term=filter.value.trim().toLocaleLowerCase();
    const matches=rows.filter(row=>[row.name,row.company,row.email,row.phone].filter(Boolean).join(" ").toLocaleLowerCase().includes(term));
    matches.sort((a,b)=>sort.value==="amount"?b.balance_cents-a.balance_cents || a.name.localeCompare(b.name):sort.value==="amount_asc"?a.balance_cents-b.balance_cents || a.name.localeCompare(b.name):sort.value==="name_desc"?b.name.localeCompare(a.name):a.name.localeCompare(b.name));
    list.replaceChildren();status.textContent=`${matches.length} of ${rows.length} open accounts`;
    if(!matches.length){const empty=document.createElement("p");empty.textContent=rows.length?"No matching open accounts.":"No house accounts currently have an open balance.";list.append(empty);return;}
    for(const row of matches){
      const item=document.createElement("div");item.setAttribute("role","listitem");
      const button=document.createElement("button");button.type="button";button.className="retail-account-choice";button.setAttribute("aria-pressed",String((row.customer_id ?? row.account_key)===selected));
      const name=document.createElement("strong");name.textContent=row.name;
      const balance=document.createElement("strong");balance.textContent=money(row.balance_cents/100);balance.className="retail-account-balance";
      const detail=document.createElement("small");detail.textContent=`${row.open_invoices} open invoice${row.open_invoices===1?"":"s"}${row.company?" · "+row.company:""}`;
      button.append(name,balance,detail);button.onclick=()=>{if(choose(row.customer_id ?? row.account_key)!==false){selected=row.customer_id ?? row.account_key;draw();document.body.dataset.accountView="detail";}};item.append(button);list.append(item);
    }
  }
  async function refresh() {
    const current=++revision;status.textContent="Updating balances…";root.setAttribute("aria-busy","true");
    try{const data=await jget(endpoint);if(!root.isConnected || current!==revision)return;rows=data.rows;const scope=root.querySelector('[data-account-scope]');if(scope)scope.textContent=(data.scope==="location"?"Balances below include invoices sold at the active location. Payment review uses the account’s current eligible invoices.":"Balances include all locations and verified imported late fees.")+(data.review_count?` ${data.review_count} invoice(s) need review before collection.`:"");draw();}
    catch(error){if(root.isConnected && current===revision){list.replaceChildren();status.textContent="Balances could not be loaded. "+error.message+" Use Refresh to try again.";}}
    finally{if(root.isConnected && current===revision)root.setAttribute("aria-busy","false");}
  }
  filter.oninput=draw;sort.onchange=draw;root.querySelector('[data-account-refresh]').onclick=refresh;
  void refresh();return {refresh};
}

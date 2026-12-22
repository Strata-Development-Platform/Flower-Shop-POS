/* Full-viewport counter sales. All financial writes use the shared POS checkout. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const money = value => new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"}).format(Number(value || 0));
  let context, items = [], customer = null, quote = null, routeToken = null, deliveryFeeOverride = false;
  let automaticSchedule = true;
  let lastError = null, pendingScans = 0;
  let revision = 0, quoteTimer, frozen = null, busy = false, completed = false, workflow = null, catalogPage = 1, catalogQuery = "";
  const previous = [];
  function status(message, error = false) { $("register-status").textContent = message; $("register-status").classList.toggle("error", error); }
  async function api(url, body) {
    const headers = context ? {"X-POS-Location":String(context.location), "X-POS-Register":String(context.register)} : {};
    if (body !== undefined) headers["Content-Type"] = "application/json";
    let response;
    try { response = await fetch(url, {method:body === undefined ? "GET" : "POST", credentials:"same-origin", headers, body:body === undefined ? undefined : JSON.stringify(body)}); } catch (e) { e.uncertain = true; throw e; }
    let data;
    try { data = await response.json(); } catch { const e = new Error("The POS response could not be read. Check your connection and retry."); e.uncertain = true; throw e; }
    if (!response.ok || response.redirected) { const e = new Error(data.error || "Sign in again or check your register selection."); e.uncertain = response.status >= 500; e.status = response.status; e.details=data; throw e; }
    return data;
  }
  function contact(role) { return Object.fromEntries(["name","phone","address","email"].map(key => [key,$(`${role}-${key}`).value.trim()])); }
  function mode() { return document.querySelector('input[name="fulfillment"]:checked').value; }
  function refreshDefaultSchedule() {
    if (!automaticSchedule || !context.time_zone) return;
    const parts = new Intl.DateTimeFormat("en-CA", {timeZone:context.time_zone, year:"numeric",
      month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hourCycle:"h23"}).formatToParts(new Date());
    const {year, month, day, hour, minute} = Object.fromEntries(parts.map(part => [part.type, part.value]));
    $("fulfillment-date").value = `${year}-${month}-${day}`;
    $("pickup-time").value = `${hour}:${minute}`;
  }
  function editSchedule() { automaticSchedule = false; }
  const cardTender = () => ["credit_card","credit_card_offline"].includes($("payment-method").value);
  function draft() {
    refreshDefaultSchedule();
    return {...(cardTender() && $("waive-fee").checked ? {waive_credit_card_fee:true} : {}),
      items:items.map(x => ({...x})), customer_id:customer?.customer_id ?? null, sender:contact("sender"), recipient:contact("recipient"), fulfillment:mode(), delivery_date:$("fulfillment-date").value, pickup_time:$("pickup-time").value, delivery_charge:$("delivery-fee").value, delivery_fee_override:mode()==="delivery" && deliveryFeeOverride, delivery_route_quote:routeToken, delivery_instructions:$("delivery-instructions").value};
  }
  function locked() { return busy || frozen !== null || completed; }
  function lock() {
    const disabled = locked();
    $("register-contact-fields").disabled = disabled;
    $("register-entry").disabled = disabled; $("register-tender").disabled = disabled;
    for (const id of ["clear-sale","open-catalog","wire-out","house-payment"]) $(id).disabled = disabled || (id === "house-payment" && !context?.can_collect);
    document.querySelectorAll("#receipt-lines input,#receipt-lines button").forEach(el => el.disabled = disabled || (el.dataset.discount === "true" && !context.can_discount));
    $("complete-sale").disabled = busy || completed || pendingScans > 0 || (!frozen && (!quote || !items.length || quote.delivery_pending));
    $("complete-sale").textContent = frozen && !busy ? "Retry same sale" : busy ? "Saving sale…" : $("payment-method").value === "house_account" ? "Charge house account" : $("payment-method").value==="split" ? "Save & split payment" : "Complete sale";
  }
  function syncContactSummary() {
    $("customer-picked").textContent = customer?.name || $("sender-name").value.trim() || "Walk-in customer";
    $("recipient-picked").textContent = $("recipient-name").value.trim() || "No recipient selected";
  }
  function openContact(role) {
    if (locked()) return;
    window.POSTouchKeyboard?.close();
    $("sender-details").hidden = role !== "sender";
    $("recipient-details").hidden = role !== "recipient";
    $("delivery-note-section").hidden = role !== "delivery";
    $("contact-title").textContent = role === "sender" ? "Customer details" : role === "recipient" ? "Recipient details" : "Delivery instructions";
    if (role !== "delivery") $(role === "sender" ? "sender-details" : "recipient-details").open = true;
    $("contact-dialog").showModal();
  }
  function changed(keepError = false) {
    if (locked()) return;
    syncContactSummary();
    if (!keepError) lastError = null;
    revision++; quote = null; totals(null); lock(); clearTimeout(quoteTimer);
    if (!items.length) { totals(null); return; }
    const version = revision; quoteTimer = setTimeout(() => refreshQuote(version), 180);
  }
  async function refreshQuote(version) {
    try {
      const result = await api("/api/register/quote", draft());
      if (version !== revision || locked()) return;
      quote = result; totals(result); lock(); status(lastError || (result.delivery_pending ? "Calculate delivery before completing the sale." : "Ready for item entry or checkout."), Boolean(lastError));
    } catch (e) { if (version === revision) { totals(null); status(e.message,true); } }
  }
  function totals(value) {
    const q = value || {};
    cashChange(value);
    for (const [id,key] of [["subtotal","subtotal"],["discount","discount"],["tax","tax"],["delivery","delivery_charge"],["total","base_total"],["credit-total","credit_total"]]) $("receipt-"+id).textContent = value ? money(q[key]) : items.length ? "—" : "$0.00";
    $("receipt-discount-row").hidden = !Number(q.discount);
    $("receipt-delivery-row").hidden = mode() !== "delivery";
    if (value && !q.can_waive_card_fee) $("waive-fee").checked = false;
    $("waive-fee-field").hidden = !cardTender() || !q.can_waive_card_fee;
    $("card-fee-note").textContent = !value ? "" : cardTender() && $("waive-fee").checked ?
      "Card fee waived for this sale." : Number(q.credit_card_fee) ? `Card total includes ${money(q.credit_card_fee)} fee${Number(q.credit_tax) ? " and "+money(q.credit_tax)+" fee tax" : ""}.` : "Card payments are recorded after completion on your payment terminal.";
    document.querySelectorAll("[data-line-total]").forEach(el => el.textContent = value ? money(q.line_totals[Number(el.dataset.lineTotal)+1]) : "—");
  }
  function renderItems() {
    const area = $("receipt-lines"); area.replaceChildren();
    if (!items.length) { const p=document.createElement("p"); p.className="empty-cart"; p.textContent="Add an item to start a sale."; area.append(p); }
    items.forEach((item,index) => {
      const row=document.createElement("section"); row.className="receipt-line";
      const title=document.createElement("div"); title.className="line-title";
      const name=document.createElement("input"); name.value=item.name; name.maxLength=250; name.setAttribute("aria-label",`Item ${index+1} name`);
      name.onchange=()=>{item.name=name.value;changed();};
      const remove=document.createElement("button"); remove.type="button"; remove.className="remove-line"; remove.textContent="Remove"; remove.setAttribute("aria-label",`Remove ${item.name}`);
      remove.onclick=()=>{if(!locked()){items.splice(index,1);renderItems();changed();}}; title.append(name,remove); row.append(title);
      const edit=document.createElement("div"); edit.className="line-edit";
      for(const [key,label] of [["qty","Qty"],["price","Unit price"],["discount","Discount ($)"]]) {
        const wrap=document.createElement("label"); wrap.textContent=label;
        const input=document.createElement("input"); input.type="number"; input.inputMode="decimal"; input.min=key==="qty"?"0.01":"0"; input.step="0.01"; input.value=item[key] ?? ""; input.setAttribute("aria-label",`${label} for item ${index+1}`);
        if(key==="discount"){input.dataset.discount="true";input.disabled=!context.can_discount;}
        input.onchange=()=>{item[key]=input.value;changed();}; wrap.append(input);edit.append(wrap);
      }
      const total=document.createElement("p"); total.className="line-total"; total.dataset.lineTotal=String(index); total.textContent="—";
      row.append(edit,total); area.append(row);
    }); lock();
  }
  function addProduct(product) {
    if (locked()) return;
    const existing = items.find(x=>x.sku && x.sku===product.sku && x.product_id===product.fn_id && x.name===(product.name || product.sku) && Number(x.discount)===0 && String(x.price)===String(product.price));
    if(existing) existing.qty=String(Number(existing.qty)+1);
    else items.push({name:product.name || product.sku,qty:"1",price:product.price == null ? "" : String(product.price),discount:"0",sku:product.sku || "",product_id:product.fn_id ?? null,category:product.category || ""});
    renderItems();changed();status(product.price == null ? "Enter the product's unit price in the receipt before checkout." : `${product.name} added.`);
  }
  function fill(role,value) { for(const key of ["name","phone","address","email"]) $(`${role}-${key}`).value=value[key] || ""; $(role==="sender"?"sender-details":"recipient-details").open=true; routeToken=null; changed(); }
  function address(profile,recipient=false) {
    const postal = (recipient ? profile.delivery_address : profile.billing_address) || POSCommon.postalAddress(profile);
    return !recipient && profile.attention ? ["Attn: " + profile.attention, postal].filter(Boolean).join("\n") : postal;
  }
  async function selectCustomer(profile) {
    customer=profile;fill("sender",{...profile,address:address(profile)});$("customer-picked").textContent=profile.name;$("clear-customer").hidden=false;$("customer-results").replaceChildren();$("customer-lookup").value="";
    previous.length=0; $("previous-recipient-label").hidden=true;
    try {const result=await api(`/api/customers/${profile.customer_id}/previous-recipients`);if(customer!==profile)return;previous.push(...result.rows);$("previous-recipient").replaceChildren(new Option("Choose a previous recipient",""),...previous.map((p,i)=>new Option(p.name+(p.address?" · "+p.address:""),String(i))));$("previous-recipient-label").hidden=!previous.length;}catch(e){status(e.message,true);}
  }
  function bindLookup(role) {
    let timer, searchRevision=0;
    $(role+"-lookup").oninput=()=>{const version=++searchRevision;clearTimeout(timer);const term=$(role+"-lookup").value.trim();$(role+"-results").replaceChildren();if(term.length<2)return;
      timer=setTimeout(async()=>{try {const result=await api("/api/customers/search?q="+encodeURIComponent(term));if(version!==searchRevision)return;const area=$(role+"-results");area.replaceChildren();for(const profile of result){const button=document.createElement("button");button.type="button";button.textContent=profile.name;const details=document.createElement("small");details.textContent=[profile.phone,address(profile,role==="recipient")].filter(Boolean).join(" · ");button.append(details);button.onclick=()=>{if(locked())return;if(role==="customer")selectCustomer(profile);else{fill("recipient",{...profile,address:address(profile,true)});area.replaceChildren();$(role+"-lookup").value="";}};area.append(button);}if(!result.length)area.textContent="No matching customers.";}catch(e){if(version===searchRevision)status(e.message,true);}},250);
    };
  }
  async function catalog(reset=false) {
    if(reset){catalogPage=1;catalogQuery=$("catalog-search").value.trim();$("catalog-products").replaceChildren();}
    const page=catalogPage, query=catalogQuery;$("catalog-more").disabled=true;
    try {const data=await api(`/api/catalog?page=${page}&q=${encodeURIComponent(query)}`);if(query!==catalogQuery||page!==catalogPage)return;
      for(const product of data.rows){
        const choices=[product,...(product.details?.sizes||[]).map(size=>({...product,name:`${product.name} · ${size.name}`,price:size.price}))];
        for(const choice of choices){const button=document.createElement("button");button.type="button";const name=document.createElement("strong");name.textContent=choice.name;const sku=document.createElement("small");sku.textContent=choice.sku?"SKU "+choice.sku:choice.category||"";const price=document.createElement("span");price.className="catalog-price";price.textContent=choice.price==null?"Enter price":money(choice.price);button.append(name,sku,price);button.onclick=()=>addProduct(choice);$("catalog-products").append(button);}
      }
      if(!data.total)$("catalog-products").textContent="No products found.";$("catalog-more").hidden=page*data.pageSize>=data.total;
    }catch(e){status(e.message,true);}finally{$("catalog-more").disabled=false;}
  }
  function reset() {
    $("waive-fee").checked=false;
    items=[];customer=null;quote=null;routeToken=null;deliveryFeeOverride=false;frozen=null;completed=false;revision++;
    for(const role of ["sender","recipient"])for(const key of ["name","phone","address","email"])$(`${role}-${key}`).value="";
    $("customer-picked").textContent="Walk-in customer";$("clear-customer").hidden=true;$("previous-recipient-label").hidden=true;
    $("cash-given").value="";$("check-number").value="";$("card-confirmed").checked=false;$("sale-result").hidden=true;
    document.querySelector('input[name="fulfillment"][value="pickup"]').checked=true;$("delivery-instructions").value="";$("delivery-fee").value=context.delivery_default;$("payment-method").value="cash";
    automaticSchedule=true;
    refreshDefaultSchedule();
    fulfillment();tender();renderItems();totals(null);lock();status("Ready for a new sale.");$("register-sku").focus();
  }
  function fulfillment() {const delivery=mode()==="delivery";$("delivery-fee-label").hidden=!delivery;$("delivery-details").hidden=!delivery;$("pickup-time-label").hidden=delivery;$("calculate-delivery").hidden=!context.delivery_routing;if(delivery)$("recipient-details").open=true;changed();}
  function cashChange(value = quote) {
    const output = $("cash-change");
    if (!output) return;
    output.hidden = $("payment-method").value !== "cash";
    if (!value) {output.textContent="Waiting for total…";return;}
    try {output.textContent="Change expected: " + money(POSCommon.cashQuote(value.base_total,$("cash-given").value).change_cents/100);}
    catch (error) {output.textContent=error.message;}
  }
  $("cash-given").oninput = () => cashChange();
  function tender() {cashChange();const method=$("payment-method").value;$("cash-given-label").hidden=method!=="cash";$("check-number-label").hidden=method!=="check";$("card-confirmation").hidden=method!=="credit_card_offline" && (method!=="credit_card"||Boolean(context.clover_terminal)||Boolean(context.cardpointe_mode&&context.cardpointe_allow_external));$("house-charge-note").hidden=method!=="house_account";lock();}
  function showSale(result) {
    completed = true;
    frozen = null;
    $("recovery-sale-notice").hidden = true;
    const area = $("sale-result");
    area.hidden = false;
    const message = document.createElement("p");
    message.textContent = `Sale ${result.increment_id} saved.${result.remaining>0?" Balance due "+money(result.remaining/100)+". Open the ticket to resume.":""}${Number(result.change) > 0 ? " Change: " + money(result.change) : ""}`;
    const receipt = document.createElement("a");
    receipt.href = result.receipt_url;
    receipt.target = "_blank";
    receipt.rel = "noopener";
    receipt.textContent = "Print receipt";
    const email = document.createElement("button");
    email.type = "button";
    email.textContent = "Email receipt";
    email.onclick = () => POSCommon.openReceiptEmail(result.entity_id, api);
    const ticket = document.createElement("a");
    ticket.href = `/pos?register-ticket=${result.entity_id}`;
    ticket.textContent = "Open ticket";
    const next = document.createElement("button");
    next.type = "button";
    next.textContent = "New sale";
    next.onclick = reset;
    area.replaceChildren(message, receipt, email, ticket, next);
    status(message.textContent);
  }
  // Only a server-assigned network terminal can opt in. The USB connector handles its own display.
  let displaySession = 0;
  function restoreCloverDisplay() {
    if (!context?.clover_idle) return;
    const session = ++displaySession;
    const delays = [3000, 10000, 30000];
    async function show(attempt) {
      if (session !== displaySession || busy || frozen || workflow) return;
      try {
        const result = await api("/api/register/clover/idle", {});
        // Allow the customer to finish a native receipt or confirmation prompt.
        if (result.display === "busy" && session === displaySession && attempt < delays.length)
          setTimeout(() => show(attempt + 1), delays[attempt]);
      } catch {
        // A display failure must not change checkout or its recovery state.
      }
    }
    void show(0);
  }
  async function checkout() {
    if(busy||completed||pendingScans>0||(!quote&&!frozen))return;
    const offlineChoice=$("payment-method").value==="credit_card_offline";
    const method=offlineChoice?"credit_card":$("payment-method").value;
    if(!frozen){
      if(offlineChoice&&!$("card-confirmed").checked){status("Complete the card payment on the external terminal, then confirm it here.",true);return;}
      if(method==="house_account"&&!customer){status("Choose a registered customer before charging a house account.",true);return;}
      if(method==="credit_card"&&!context.clover_terminal&&!window.POSCardPointeProduction&&!$("card-confirmed").checked){status("Complete the card payment on the terminal, then confirm it here.",true);return;}
      frozen={...draft(),...(context.clover_terminal && method==="credit_card" && !offlineChoice ? {clover_terminal:true} : {}),...(offlineChoice?{external_card_confirmed:true}:{}),method,payment_amount:quote.base_total,cash_given:$("cash-given").value || quote.base_total,check_number:$("check-number").value,card_confirmed:$("card-confirmed").checked,expected_total:method==="credit_card"?quote.credit_total:quote.base_total,expected_payment_total:["house_account","split"].includes(method)?"0":method==="credit_card"?quote.credit_total:quote.base_total,request_key:crypto.randomUUID()};
    }
    const cloverSale = frozen.method==="credit_card" && !frozen.external_card_confirmed && (context.clover_terminal || frozen.clover_terminal);
    if (cloverSale) ++displaySession;
    window.POSTouchKeyboard?.close();busy=true;lock();status("Saving sale…");
    try {let result;
      if(cloverSale){
        status("Waiting for the Clover terminal…");
        const deadline=Date.now()+180000;
        let result=await api("/api/terminal-print/register/clover/sale",frozen);
        while(result.waiting_for_usb && Date.now()<deadline){
          status("Waiting for the USB-connected Clover Mini…");
          await new Promise(resolve=>setTimeout(resolve,2500));
          result=await api("/api/terminal-print/register/clover/sale",frozen);
        }
        if(result.waiting_for_usb){status("Check the Mini, then select Retry same sale.",true);return;}
        showSale(result);
        return;
      }
      if(frozen.method==='credit_card' && frozen.external_card_confirmed){
        showSale(await api('/api/register/checkout',frozen));
        return;
      }
      if(frozen.method==='credit_card' && window.POSCardPointeSandbox){
        const config=await api('/api/settings/cardpointe/sandbox?scope=register').catch(()=>null);
        if(context.cardpointe_mode==='sandbox'&&!config?.ledger_enabled)
          throw new Error('Sandbox checkout unavailable. Reload before paying.');
        if(context.cardpointe_mode==='production'&&config?.ledger_enabled)
          throw new Error('Card processing changed. Reload before paying.');
        if(config?.ledger_enabled){
          const test=await POSCardPointeSandbox.checkout(frozen,{get:api,post:api},{
            preflight:'/api/register/cardpointe/preflight',submit:'/api/register/cardpointe/uat-submit',processorOnly:true});
          if(test?.external){
            frozen={...frozen,external_card_confirmed:true,card_confirmed:true};
            showSale(await api('/api/register/checkout',frozen));
          }
          else if(test?.order_saved && test.order?.ok) showSale(test.order);
          else {frozen=null;status('Sandbox payment cancelled or not saved.');}
          return;
        }
      }
      if(frozen.method==="credit_card"&&window.POSCardPointeProduction){
        const integrated=await POSCardPointeProduction.checkout(frozen,{get:api,post:api},{
          preflight:"/api/register/cardpointe/production/preflight",submit:"/api/register/cardpointe/production/submit",processorOnly:Boolean(context.cardpointe_mode)});
        if(integrated.cancelled){frozen=null;status("Card payment cancelled. No charge submitted.");return;}
        if(context.cardpointe_mode==='production'&&integrated.offline)throw new Error('Card processing changed. Reload before paying.');
        if(integrated.offline&&!frozen.card_confirmed){frozen=null;status("Complete the card payment on the terminal, then confirm it here.",true);return;}
        if(integrated.offline||integrated.external){
          frozen={...frozen,external_card_confirmed:true,card_confirmed:true};
          result=await api('/api/register/checkout',frozen);
        }else result=integrated.result;
      }else result=await api("/api/register/checkout",frozen);
      showSale(result);
      if(method==="split"){
        try{
          const state=await SplitPayments.order(result.entity_id,{get:api,post:api},context);
          status(state.uncertain ? "Check the payment on the saved ticket before collecting more." :
            state.billed ? "Remaining balance billed to house account." :
            state.due ? "Ticket saved · "+money(state.due/100)+" still due. Open ticket to resume." : "Paid in full.");
        }catch(error){status("Sale saved. Open the ticket to resume payment. "+error.message,true);}
      }
    }catch(e){if(!e.uncertain){frozen=null;lastError=e.message;status(e.message,true);}else status("The save result is unknown. Retry the same sale to check it safely. "+e.message,true);}
    finally {
      busy=false;lock();
      if(!frozen&&!completed)changed(true);
      if(cloverSale && !frozen) restoreCloverDisplay();
    }
  }
  function openWorkflow(type) {if(locked())return;window.POSTouchKeyboard?.close();workflow=type;$("workflow-title").textContent=type==="wire-out"?"Wire out":"House account payment";$("workflow-frame").src="/pos?register-workflow="+type+"&register-location="+context.location+"&register-terminal="+context.register;$("workflow-dialog").showModal();}
  window.addEventListener("message",event=>{if(event.origin!==location.origin||event.source!==$("workflow-frame").contentWindow)return;const msg=event.data;
    if(msg?.type==="retail-workflow-ready"&&msg.mode===workflow)event.source.postMessage({type:"retail-workflow-fill",mode:workflow,draft:{...draft(),customer}},location.origin);
    if(msg?.type==="retail-wire-out-saved"&&workflow==="wire-out"){$("workflow-dialog").close();$("workflow-frame").src="about:blank";workflow=null;reset();status(`Wire out ${msg.increment_id} saved. Open Orders to review or print it.`);}
  });
  async function boot() {
    try {
      context=await api("/api/register/context");$("register-shop").textContent=context.shop_name;$("register-operator").textContent=`${context.staff} · ${context.register_name}`;
      if(window.self===window.top){
        const pollFsn=async()=>{const data=await api("/api/fsn/inbox?alerts=1");orderNotifications.fsn(data);return data;};
        $("fsn-acknowledge").onclick=async()=>{
          const button=$("fsn-acknowledge");button.disabled=true;
          try{const {environment,alerts}=lastFsn;await api("/api/fsn/acknowledge",{environment,alerts});lastFsn=await pollFsn();}
          catch(error){status(error.message,true);}finally{button.disabled=false;}
        };
        let lastFsn={alerts:[]};
        orderNotifications.start(context.staff_id,context.location,async wait=>{
          orderNotifications.web(await api("/api/web-orders?alerts=true"+(wait?"&wait=true":"")));
        },async()=>{lastFsn=await pollFsn();},context.order_sounds,context.demo_generation);
      }
      if(context.has_logo){$("register-logo").src="/api/settings/shop-logo";$("register-logo").hidden=false;}
      $("payment-method").replaceChildren(...context.payment_types.rows.flatMap(row=>{
        if (row.code!=="credit_card") return [new Option(row.name,row.code)];
        const missing=context.clover_required && !context.clover_terminal;
        const integrated=context.clover_terminal || context.cardpointe_mode;
        const label=missing ? "Credit (Clover — assign device)" : context.clover_terminal ? "Credit (Clover)" :
          context.cardpointe_mode==="sandbox" ? "Credit (CardPointe sandbox)" :
          context.cardpointe_mode ? "Credit (CardPointe)" : "Credit (Offline / Terminal)";
        const option=new Option(label,row.code);
        option.disabled=missing;
        return integrated && !context.clover_required && context.cardpointe_allow_external
          ? [option,new Option("Credit (Offline / Terminal)","credit_card_offline")] : [option];
      }));
      $("payment-method").add(new Option("Split Payment","split"));
      $("manual-item").elements.discount.disabled=!context.can_discount;$("discount-permission").hidden=context.can_discount;
      $("delivery-fee").readOnly=false;
      $("delivery-fee").oninput=()=>{deliveryFeeOverride=true;changed();};
      $("manual-item").onsubmit=e=>{e.preventDefault();if(locked())return;const f=e.currentTarget.elements;items.push({name:f.name.value.trim(),qty:f.qty.value,price:f.price.value,discount:f.discount.value||"0"});renderItems();changed();f.name.value="";f.price.value="";f.qty.value="1";f.discount.value="0";f.name.focus();};
      let scans=Promise.resolve();$("sku-form").onsubmit=e=>{e.preventDefault();if(locked())return;const sku=$("register-sku").value.trim();if(!sku)return;$("register-sku").value="";pendingScans++;lock();scans=scans.then(async()=>{try{const r=await api("/api/register/sku?sku="+encodeURIComponent(sku));addProduct(r.product);}catch(err){status(err.message,true);}finally{pendingScans--;lock();}});};
      for(const id of ["open-catalog","catalog-shortcut"])$(id).onclick=()=>{if(!locked()){window.POSTouchKeyboard?.close();$("catalog-dialog").showModal();catalog(true);}};
      $("show-keyboard").onclick=()=>window.POSTouchKeyboard?.toggle();
      document.querySelectorAll("[data-edit-contact]").forEach(button=>button.onclick=()=>openContact(button.dataset.editContact));
      $("close-contact").onclick=()=>{window.POSTouchKeyboard?.close();$("contact-dialog").close();syncContactSummary();};
      document.querySelectorAll(".register-panes [data-register-pane]").forEach(button=>button.onclick=()=>{window.POSTouchKeyboard?.close();document.body.dataset.registerPane=button.dataset.registerPane;document.querySelectorAll(".register-panes [data-register-pane]").forEach(tab=>tab.setAttribute("aria-pressed",String(tab===button)));});
      $("close-catalog").onclick=()=>$("catalog-dialog").close();$("catalog-search-form").onsubmit=e=>{e.preventDefault();catalog(true);};$("catalog-more").onclick=()=>{catalogPage++;catalog();};
      bindLookup("customer");bindLookup("recipient");
      $("clear-customer").onclick=()=>{customer=null;fill("sender",{});$("customer-picked").textContent="Walk-in customer";$("clear-customer").hidden=true;$("previous-recipient-label").hidden=true;};
      $("previous-recipient").onchange=()=>{const p=previous[$("previous-recipient").value];if(p)fill("recipient",p);};
      document.querySelectorAll('input[name="fulfillment"]').forEach(el=>el.onchange=fulfillment);
      for(const role of ["sender","recipient"])for(const key of ["name","phone","address","email"])$(`${role}-${key}`).oninput=()=>{if(role==="recipient"&&key==="address"){routeToken=null;$("delivery-status").textContent="Address changed. Calculate delivery again.";}changed();};
      for(const id of ["fulfillment-date","pickup-time","delivery-fee","delivery-instructions"])$(id).onchange=changed;
      for(const id of ["fulfillment-date","pickup-time"])$(id).oninput=editSchedule;
      $("calculate-delivery").onclick=async()=>{const destination=contact("recipient").address;deliveryFeeOverride=false;try{const result=await api("/api/delivery/quote",{address:destination});if(destination!==contact("recipient").address)return;routeToken=result.token;if(!deliveryFeeOverride && result.charge!=null)$("delivery-fee").value=result.charge;$("delivery-status").textContent=result.warning||`Delivery fee ${money(result.charge)}`;changed();}catch(e){routeToken=null;status(e.message,true);}};
      $("waive-fee").onchange=()=>{
        $("card-confirmed").checked=false;
        changed();
      };
      $("payment-method").onchange=()=>{
        $("card-confirmed").checked=false;
        if ($("waive-fee").checked) {
          $("waive-fee").checked=false;
          changed();
        }
        totals(quote);
        tender();
      };
      $("complete-sale").onclick=checkout;
      if(window.POSCardPointeProduction?.recoveryNotice){
        POSCardPointeProduction.recoveryNotice({get:api},"register").then(message=>{
          if(message&&!completed){$("recovery-sale-notice").textContent=message;$("recovery-sale-notice").hidden=false;}
        }).catch(()=>{});
      }
      $("recover-sale").onclick=async()=>{
        if(busy||completed||!window.POSCardPointeProduction)return;
        busy=true;$("recover-sale").disabled=true;lock();status("Checking previous card sale…");
        try {
          const payment=await POSCardPointeProduction.restoreRegister({get:api,post:api});
          if(payment.cancelled){status("Recovery cancelled.");return;}
          if(!payment.result?.ok)throw new Error("The saved sale could not be completed. Ask an administrator to review it.");
          $("recovery-sale-notice").hidden=true;
          showSale(payment.result);
        }catch(error){status(error.message,true);}
        finally{busy=false;$("recover-sale").disabled=false;lock();}
      };
      if (window.POSCardPointeSandbox) {
        api("/api/settings/cardpointe/sandbox?scope=register").then(config => {
          if (!config.submit_enabled || config.ledger_enabled) return;
          const test=document.createElement("button");
          test.type="button";test.textContent="Test card payment (UAT)";
          $("complete-sale").after(test);
          test.onclick=async()=>{
            if(locked()||!quote||!items.length||quote.delivery_pending||pendingScans) return;
            if($("payment-method").value!=="credit_card"){status("Select credit card before testing.",true);return;}
            const snapshot={...draft(),method:"credit_card",payment_amount:quote.base_total,
              expected_total:quote.credit_total,expected_payment_total:quote.credit_total,request_key:crypto.randomUUID()};
            busy=true;test.disabled=true;lock();
            try {
              const result=await POSCardPointeSandbox.checkout(snapshot,{get:api,post:api},{
                preflight:"/api/register/cardpointe/preflight",submit:"/api/register/cardpointe/uat-submit",terminal:"/api/register/cardpointe/uat-terminal"});
              if(result?.order_saved && result.order?.ok) showSale(result.order);
              else status("Sandbox session closed. No sale saved.");
            } catch(e){status(e.message,true);}
            finally {busy=false;test.disabled=false;lock();changed(true);}
          };
        }).catch(()=>{});
      }
      $("clear-sale").onclick=()=>{if(!locked()&&(!items.length||confirm("Clear this unsaved sale?")))reset();};
      $("wire-out").onclick=()=>openWorkflow("wire-out");$("house-payment").onclick=()=>openWorkflow("house-payment");
      $("close-workflow").onclick=()=>{window.POSTouchKeyboard?.close();if(confirm("Return to the register? Unsaved changes in this workflow will be discarded.")){$("workflow-dialog").close();$("workflow-frame").src="about:blank";workflow=null;}};
      $("workflow-dialog").addEventListener("cancel",e=>{e.preventDefault();$("close-workflow").click();});
      $("full-screen").onclick=async()=>{try{if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen();}catch{status("This browser uses the full-window register view.");}};
      window.addEventListener("beforeunload",e=>{if(items.length&&!completed){e.preventDefault();e.returnValue="";}});
      reset();
      if(context.clover_pending?.other_cashier){
        status("Another cashier has an unresolved Clover sale on this register.",true);
      }else if(context.clover_pending){
        frozen=context.clover_pending;
        $("payment-method").value="credit_card";
        tender();
        status("Recover the previous Clover sale for "+money(frozen.expected_payment_total ?? frozen.expected_total)+". Select Retry same sale.",true);
      }else{
        restoreCloverDisplay();
      }
    }catch(e){status(e.message+" Return to the POS to sign in and select a register.",true);}
  }
  boot();
})();



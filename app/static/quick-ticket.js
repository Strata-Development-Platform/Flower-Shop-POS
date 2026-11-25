/* Paper-ticket entry uses the same pricing, customer directory and checkout ledger. */
class QuickTicketBatch {
  constructor(key = () => crypto.randomUUID()) {this.key=key;this.busy=false;this.frozen=null;this.count=0;this.saved=[];}
  async save(post, draft) {
    if(this.busy)return null;
    if(!this.frozen)this.frozen=JSON.parse(JSON.stringify({...draft,request_key:this.key()}));
    this.busy=true;
    try {
      const result=await post(this.frozen);
      if(!result?.ok){const error=new Error("The save result could not be confirmed.");error.uncertain=true;throw error;}
      this.count++;this.saved.unshift(result);this.frozen=null;return result;
    } catch(error) {if(!error.uncertain)this.frozen=null;throw error;}
    finally {this.busy=false;}
  }
}

async function openQuickTicketEntry() {
  if(document.getElementById("quick-ticket-dialog") || !permissions("sell"))return;
  const prior=document.activeElement, batch=new QuickTicketBatch();
  const dialog=document.createElement("dialog");dialog.id="quick-ticket-dialog";dialog.className="quick-ticket-dialog";
  dialog.setAttribute("aria-labelledby","quick-ticket-title");
  let context={location:activeStaff.location,register:activeStaff.register},preparing=false,dirty=false,revision=0,timer,quote=null,route=null,feeOverride=false;
  const picked={sender:null,recipient:null};
  const fields=["name","street","city","state","zip","phone","email"];
  const escape=value=>String(value??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const money=value=>new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"}).format(Number(value||0));
  const contactMarkup=role=>`<div class="qt-contact" data-qt-contact="${role}">
    <div class="qt-contact-name"><label>Name <input name="${role}-name" type="text" maxlength="254" autocomplete="off" aria-autocomplete="list" aria-controls="qt-${role}-matches" aria-expanded="false"></label><div class="qt-suggestions" id="qt-${role}-matches" role="listbox" aria-label="${role==='recipient'?'Recipient':'Customer'} matches" hidden></div><span data-qt-picked="${role}"></span></div>
    <label class="qt-street">Address <textarea name="${role}-street" rows="1" maxlength="2000" autocomplete="off"></textarea></label>
    <label>City <input name="${role}-city" type="text" maxlength="254"></label><label>State <input name="${role}-state" type="text" maxlength="254"></label><label>ZIP <input name="${role}-zip" type="text" maxlength="254"></label>
    <label class="qt-phone">Phone # <input name="${role}-phone" type="tel" maxlength="254"></label><label class="qt-email">Email <input name="${role}-email" type="email" maxlength="254"></label></div>`;
  dialog.innerHTML=`<header class="qt-toolbar"><div><h2 id="quick-ticket-title">Quick Ticket Entry</h2><p data-qt-count>Loading ticket settings…</p></div><button type="button" class="secondary" data-qt-close>Finish</button></header>
    <form class="qt-form"><fieldset data-qt-fields disabled><div class="qt-paper"><h3>Customer Order</h3>
      <div class="qt-top"><label>Order date <input name="order_date" type="date" required></label><label>Pickup / Delivery date <input name="delivery_date" type="date" required></label><label>Time <input name="pickup_time" type="time"></label><fieldset class="qt-mode"><legend>Fulfillment</legend><label><input name="fulfillment" type="radio" value="delivery" checked> Delivery</label><label><input name="fulfillment" type="radio" value="pickup"> Pickup</label></fieldset><label>Charge / C.O.D. / Paid <select name="payment_state"><option value="unpaid">Unpaid / C.O.D.</option><option value="paid">Paid</option><option value="house">House Account</option></select></label></div>
      <section class="qt-section"><h4>SEND TO <span>Recipient</span></h4>${contactMarkup('recipient')}<div class="qt-delivery"><label>Delivery instructions <input name="delivery_instructions" type="text" maxlength="4000"></label><button data-qt-route type="button" class="secondary" hidden>Calculate delivery</button></div><p data-qt-route-status role="status"></p></section>
      <section class="qt-section"><h4>DESCRIPTION</h4><div class="qt-item-heading" aria-hidden="true"><span>Item / arrangement</span><span>Qty</span><span>Unit price</span><span>Discount $</span><span>Amount</span><span></span></div><div data-qt-items></div><button data-qt-add type="button" class="secondary">Add item</button>
        <div class="qt-totals"><label>Delivery charge <input name="delivery_charge" type="number" min="0" step=".01" inputmode="decimal"></label><div><p>Subtotal <strong data-qt-total="subtotal">—</strong></p><p>Discount <strong data-qt-total="discount">—</strong></p><p>Tax <strong data-qt-total="tax">—</strong></p><p>Card fee <strong data-qt-total="credit_fee">—</strong></p><p class="qt-grand">Total <strong data-qt-total="total">—</strong></p></div></div></section>
      <section class="qt-section qt-card"><h4>CARD</h4><label>Occasion <select name="occasion"><option value="">Choose occasion</option></select></label><label class="qt-message">Card message <textarea name="card_message" rows="3" maxlength="10000"></textarea></label></section>
      <section class="qt-section qt-charge"><h4>CHARGE TO <span>Customer / sender</span></h4>${contactMarkup('sender')}</section>
      <section class="qt-section qt-payment"><label>Payment type <select name="method"></select></label><label>Paper ticket / Code No. <input name="paper_number" type="text" maxlength="80" autocomplete="off"></label><label data-qt-paid hidden>Payment date <input name="payment_date" type="date"></label><label data-qt-cash hidden>Cash received <input name="cash_received" type="number" min="0" step=".01" inputmode="decimal"></label><label data-qt-check hidden>Check # <input name="check_number" type="text" maxlength="40"></label><p class="qt-change" data-qt-change hidden></p><label class="qt-confirm" data-qt-paid hidden><input name="payment_confirmed" type="checkbox"> Payment was received. Record it on this ticket; this does not charge a card or terminal.</label></section>
    </div></fieldset><footer class="qt-actions"><p data-qt-status role="status">Loading…</p><div><button type="submit" data-qt-next disabled>Save &amp; Next</button><button type="button" data-qt-save-finish class="secondary" disabled>Save &amp; Finish</button></div></footer></form><nav class="qt-recent" aria-label="Tickets saved this session" data-qt-recent hidden></nav>`;
  document.body.append(dialog);
  const form=dialog.querySelector("form"),el=name=>form.elements.namedItem(name),status=dialog.querySelector('[data-qt-status]'),items=dialog.querySelector('[data-qt-items]');
  const say=(message,error=false)=>{status.textContent=message;status.classList.toggle("err",error);};
  const locked=()=>preparing || batch.busy || Boolean(batch.frozen);
  function lock() {
    dialog.querySelector('[data-qt-fields]').disabled=locked();
    for(const selector of ['[data-qt-next]','[data-qt-save-finish]'])dialog.querySelector(selector).disabled=preparing||batch.busy||(!batch.frozen&&(!quote||quote.delivery_pending));
    dialog.querySelector('[data-qt-next]').textContent=batch.frozen?'Retry same ticket':preparing||batch.busy?'Saving…':'Save & Next';
  }
  async function api(url,body) {
    let response,data;
    const headers={"X-POS-Location":String(context.location),"X-POS-Register":String(context.register)};
    if(body!==undefined)headers['Content-Type']='application/json';
    try {response=await fetch(url,{method:body===undefined?'GET':'POST',credentials:'same-origin',headers,body:body===undefined?undefined:JSON.stringify(body)});}
    catch {const error=new Error('Connection lost.');error.uncertain=true;throw error;}
    try {data=await response.json();}catch {const error=new Error('The save response could not be read.');error.uncertain=true;throw error;}
    if(!response.ok||response.redirected){const error=new Error(data.error||'Sign in again or check the active register.');error.uncertain=response.status>=500;throw error;}
    return data;
  }
  function contact(role) {
    return {...Object.fromEntries(fields.map(key=>[key,el(role+'-'+key).value.trim()])),country:picked[role]?.country||'',company:picked[role]?.company||'',customer_id:picked[role]?.customer_id??null,record_revision:picked[role]?.record_revision};
  }
  function draft() {
    const rows=[...items.querySelectorAll('[data-qt-line]')].filter(row=>row.querySelector('[data-item-name]').value.trim()||row.querySelector('[data-item-price]').value!=='');
    return {sender:contact('sender'),recipient:contact('recipient'),items:rows.map(row=>({name:row.querySelector('[data-item-name]').value.trim(),qty:row.querySelector('[data-item-qty]').value,price:row.querySelector('[data-item-price]').value,discount:row.querySelector('[data-item-discount]').value,...row.product})),
      ...Object.fromEntries(['order_date','delivery_date','pickup_time','fulfillment','payment_state','method','occasion','card_message','paper_number','payment_date','cash_received','check_number','delivery_instructions','delivery_charge'].map(key=>[key,el(key).value])),
      payment_confirmed:el('payment_confirmed').checked,delivery_fee_override:el('fulfillment').value==='delivery'&&feeOverride,delivery_route_quote:route};
  }
  function totals(value) {
    for(const node of dialog.querySelectorAll('[data-qt-total]'))node.textContent=value?money(value[node.dataset.qtTotal]):'—';
    dialog.querySelector('.qt-grand').classList.toggle('qt-credit',el('method').value==='credit_card');
    [...items.children].forEach((row,index)=>row.querySelector('[data-item-total]').textContent=value?.line_totals[index+1]?money(value.line_totals[index+1]):'—');
    change();
  }
  function change() {
    const out=dialog.querySelector('[data-qt-change]');out.hidden=el('method').value!=='cash'||el('payment_state').value!=='paid';
    if(out.hidden)return;
    try {out.textContent=quote?'Change expected: '+money(POSCommon.cashQuote(quote.total,el('cash_received').value).change_cents/100):'Waiting for total…';}catch(error){out.textContent=error.message;}
  }
  function changed() {
    dirty=true;quote=null;revision++;totals(null);lock();clearTimeout(timer);
    if(!draft().items.length)return;
    const version=revision;
    timer=setTimeout(async()=>{try {const q=await api('/api/quick-ticket/quote',draft());if(version!==revision||locked()||!dialog.isConnected)return;quote=q;totals(q);lock();say(q.delivery_pending?'Calculate the delivery route before saving.':'Ready to save this ticket.');}catch(error){if(version===revision&&dialog.isConnected)say(error.message,true);}},200);
  }
  function suggestions(input,list,load,choose) {
    let ticket=0,timeout;
    const clear=()=>{list.replaceChildren();list.hidden=true;input.setAttribute('aria-expanded','false');};
    input.addEventListener('input',()=>{const version=++ticket;clearTimeout(timeout);clear();if(input.value.trim().length<2)return;
      timeout=setTimeout(async()=>{try {const options=await load(input.value.trim());if(version!==ticket||locked()||!dialog.isConnected)return;for(const value of options.slice(0,8)){const button=document.createElement('button');button.type='button';button.setAttribute('role','option');button.textContent=value.label;button.onclick=()=>{if(locked())return;ticket++;choose(value.record);clear();changed();};button.onkeydown=event=>{if(event.key==='Escape'){clear();input.focus();}else if(event.key==='ArrowDown'){event.preventDefault();button.nextElementSibling?.focus();}else if(event.key==='ArrowUp'){event.preventDefault();(button.previousElementSibling||input).focus();}};list.append(button);}list.hidden=!options.length;input.setAttribute('aria-expanded',String(Boolean(options.length)));}catch(error){if(version===ticket)say(error.message,true);}},220);
    });
    input.addEventListener('keydown',event=>{if(event.key==='ArrowDown'&&!list.hidden){event.preventDefault();list.firstElementChild?.focus();}if(event.key==='Escape')clear();});
    return ()=>{ticket++;clearTimeout(timeout);clear();};
  }
  const clearMatches=[];
  for(const role of ['recipient','sender']) {
    const name=el(role+'-name'),list=dialog.querySelector('#qt-'+role+'-matches');
    clearMatches.push(suggestions(name,list,async term=>(await api('/api/customers/search?q='+encodeURIComponent(term))).map(p=>({record:p,label:[p.name,p.phone,p.street||p.delivery_address||p.billing_address].filter(Boolean).join(' · ')})),p=>{
      picked[role]=p;
      for(const key of fields)el(role+'-'+key).value=p[key]||'';
      if(!p.street){el(role+'-street').value=(role==='recipient'?p.delivery_address:p.billing_address)||'';for(const key of ['city','state','zip'])el(role+'-'+key).value='';}
      dialog.querySelector('[data-qt-picked="'+role+'"]').textContent='Using existing contact';
      if(role==='recipient')route=null;
    }));
    name.addEventListener('input',()=>{if(picked[role]&&name.value!==picked[role].name){picked[role]=null;dialog.querySelector('[data-qt-picked="'+role+'"]').textContent='Create new contact when saved';}});
  }
  let lineNumber=0;
  function addLine(focus=false) {
    if(locked())return;
    const row=document.createElement('div');row.dataset.qtLine='';row.className='qt-item-row';row.product={};
    const id='qt-products-'+(++lineNumber);
    row.innerHTML=`<div class="qt-item-name"><input data-item-name type="text" maxlength="250" aria-label="Item description" autocomplete="off" aria-autocomplete="list" aria-controls="${id}" aria-expanded="false"><div class="qt-suggestions" id="${id}" role="listbox" aria-label="Catalog suggestions" hidden></div></div><input data-item-qty type="number" value="1" min=".01" step="any" aria-label="Quantity" inputmode="decimal"><input data-item-price type="number" min="0" step=".01" aria-label="Unit price" inputmode="decimal"><input data-item-discount type="number" value="0" min="0" step=".01" aria-label="Item discount" inputmode="decimal"><output data-item-total aria-label="Line amount">—</output><button type="button" data-item-remove class="secondary" aria-label="Remove item">×</button>`;
    items.append(row);
    row.querySelector('[data-item-discount]').disabled=!context.can_discount;
    const name=row.querySelector('[data-item-name]');
    suggestions(name,row.querySelector('.qt-suggestions'),async term=>(await api('/api/catalog?page=1&q='+encodeURIComponent(term))).rows.map(p=>({record:p,label:p.name+' · '+(p.price==null?'Enter price':money(p.price))})),p=>{
      name.value=p.name||p.sku;row.querySelector('[data-item-price]').value=p.price??'';row.product={sku:p.sku||'',product_id:p.fn_id??null,category:p.category||''};ensureNext(row);
    });
    name.addEventListener('input',()=>{row.product={};});
    for(const input of row.querySelectorAll('input'))input.addEventListener('input',()=>ensureNext(row));
    row.querySelector('[data-item-remove]').onclick=()=>{if(locked())return;row.remove();if(!items.children.length)addLine();changed();};
    if(focus)name.focus();
  }
  function ensureNext(row) {if(row===items.lastElementChild&&row.querySelector('[data-item-name]').value.trim()&&row.querySelector('[data-item-price]').value!=='')addLine();}
  function payment() {
    const house=el('method').value==='house_account';
    if(house)el('payment_state').value='house';
    else if(el('payment_state').value==='house')el('payment_state').value='unpaid';
    const paid=el('payment_state').value==='paid';
    for(const node of dialog.querySelectorAll('[data-qt-paid]'))node.hidden=!paid;
    dialog.querySelector('[data-qt-cash]').hidden=!paid||el('method').value!=='cash';
    dialog.querySelector('[data-qt-check]').hidden=el('method').value!=='check';change();
  }
  el('method').addEventListener('change',payment);
  el('payment_state').addEventListener('change',()=>{if(el('payment_state').value==='house')el('method').value='house_account';else if(el('method').value==='house_account')el('method').value='cash';payment();});
  el('order_date').addEventListener('change',()=>{if(!el('payment_date').dataset.edited)el('payment_date').value=el('order_date').value;});
  el('payment_date').addEventListener('change',()=>{el('payment_date').dataset.edited='true';});
  el('cash_received').addEventListener('input',change);
  el('delivery_charge').addEventListener('input',()=>{feeOverride=true;});
  for(const input of form.querySelectorAll('input[name=fulfillment]'))input.addEventListener('change',()=>{route=null;el('delivery_charge').value=el('fulfillment').value==='pickup'?'0':context.delivery_default;feeOverride=false;changed();});
  form.addEventListener('input',event=>{if(locked())return;if(event.target.name?.startsWith('recipient-'))route=null;changed();});
  form.addEventListener('change',event=>{if(!locked()&&event.target.tagName==='SELECT')changed();});
  dialog.querySelector('[data-qt-add]').onclick=()=>{addLine(true);dirty=true;};
  dialog.querySelector('[data-qt-route]').onclick=async()=>{
    if(locked())return;
    try {const p=contact('recipient'),address=POSCommon.postalAddress(p);const q=await api('/api/delivery/quote',{address,address_fields:{street:p.street,city:p.city,state:p.state,postal:p.zip,country:p.country}});route=q.token;if(!feeOverride&&q.charge!=null)el('delivery_charge').value=q.charge;dialog.querySelector('[data-qt-route-status]').textContent=q.warning||'Delivery route calculated.';if(q.requires_override)throw Error('This delivery needs a manager override in Take Order.');changed();}catch(error){route=null;say(error.message,true);}
  };
  async function save(finish=false) {
    if(preparing||batch.busy)return;
    let payload;
    preparing=true;lock();window.POSTouchKeyboard?.close();
    try {
      if(!batch.frozen) {
        // Disabled fieldsets do not participate in native validation.
        dialog.querySelector('[data-qt-fields]').disabled=false;
        if(!form.reportValidity())return;
        payload=draft();dialog.querySelector('[data-qt-fields]').disabled=true;
        const q=await api('/api/quick-ticket/quote',payload);
        if(q.delivery_pending)throw Error('Calculate the delivery route before saving.');
        for(const role of ['recipient','sender']) {
          const match=q.matches[role],update=q.updates[role];
          if(match?.total){if(!confirm(`Possible ${role} matches: ${match.rows.map(r=>r.name).join(', ')}. Create a separate new contact anyway?`))return;payload[role].match_token=match.review_token;}
          if(update&&confirm(`Update the saved contact details for ${payload[role].name}? Choose Cancel to use the changes on this ticket only.`))payload[role].update=update;
        }
        payload={...payload,expected_total:q.total,expected_payment_total:q.payment_total,payment_base:q.payment_base};
      }
      say('Saving ticket…');
      const result=await batch.save(body=>api('/api/quick-ticket/checkout',body),payload);
      if(!result)return;
      dialog.querySelector('[data-qt-count]').textContent=`${batch.count} ticket${batch.count===1?'':'s'} saved this session`;
      const recent=dialog.querySelector('[data-qt-recent]');recent.hidden=false;recent.replaceChildren();
      for(const saved of batch.saved.slice(0,5)){const link=document.createElement('a');link.href='/?register-ticket='+saved.entity_id;link.target='_blank';link.rel='noopener';link.textContent='Open ticket '+saved.increment_id+(saved.paper_number?' · paper '+saved.paper_number:'');recent.append(link);}
      const dates=Object.fromEntries(['order_date','delivery_date','pickup_time','fulfillment','method','payment_state'].map(k=>[k,el(k).value]));
      form.reset();for(const [key,value] of Object.entries(dates))el(key).value=value;
      el('payment_date').value=dates.order_date;delete el('payment_date').dataset.edited;
      el('delivery_charge').value=el('fulfillment').value==='pickup'?'0':context.delivery_default;
      picked.sender=picked.recipient=null;clearMatches.forEach(clear=>clear());
      dialog.querySelectorAll('[data-qt-picked]').forEach(node=>{node.textContent='';});
      route=null;feeOverride=false;quote=null;revision++;clearTimeout(timer);dirty=false;preparing=false;items.replaceChildren();addLine();payment();totals(null);
      say(`Ticket ${result.increment_id} saved${result.paper_number?' · Paper '+result.paper_number:''}. Ready for the next ticket.`);
      if(finish){dialog.close();return;}
      lock();el('recipient-name').focus();
    }catch(error){say(batch.frozen?'Save result unknown. Retry the same ticket; do not enter it again. '+error.message:error.message,true);}
    finally {preparing=false;if(dialog.isConnected)lock();}
  }
  form.onsubmit=event=>{event.preventDefault();void save();};
  dialog.querySelector('[data-qt-save-finish]').onclick=()=>void save(true);
  function close() {
    if(preparing||batch.busy)return;
    if((dirty||batch.frozen)&&!confirm(batch.frozen?'The save result is unknown. Close and check Orders before entering this ticket again?':'Leave this unsaved ticket? Saved tickets will remain in the POS.'))return;
    dialog.close();
  }
  dialog.querySelector('[data-qt-close]').onclick=close;
  dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
  const unload=event=>{if(dirty||batch.frozen){event.preventDefault();event.returnValue='';}};
  window.addEventListener('beforeunload',unload);
  dialog.addEventListener('close',()=>{clearTimeout(timer);clearMatches.forEach(clear=>clear());window.removeEventListener('beforeunload',unload);window.POSTouchKeyboard?.close();dialog.remove();prior?.focus();});
  dialog.showModal();
  try {
    const [settings,shortcuts]=await Promise.all([api('/api/register/context'),api('/api/shortcuts')]);context=settings;
    for(const choice of context.payment_types.rows.filter(p=>p.active))el('method').append(new Option(choice.name,choice.code));
    for(const occasion of shortcuts.occasions||[])el('occasion').append(new Option(occasion,occasion));
    el('order_date').value=el('delivery_date').value=el('payment_date').value=context.today;el('pickup_time').value=context.time;el('delivery_charge').value=context.delivery_default;el('method').value='cash';
    dialog.querySelector('[data-qt-route]').hidden=!context.delivery_routing;
    dialog.querySelector('[data-qt-fields]').disabled=false;addLine();payment();lock();
    dialog.querySelector('[data-qt-count]').textContent='0 tickets saved this session';say('Enter the paper ticket from top to bottom.');
    window.POSTouchKeyboard?.enable(document,{within:'.quick-ticket-dialog'});el('recipient-name').focus();
  }catch(error){say(error.message,true);}
}
document.getElementById('quick-ticket-entry')?.addEventListener('click',()=>void openQuickTicketEntry());

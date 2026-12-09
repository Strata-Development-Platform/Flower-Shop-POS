"use strict";

const standingURL = "/api/standing-orders";
const repeatNames = {weekly:"Weekly",biweekly:"Every two weeks",monthly:"Monthly by date",
  weekday:"Monthly by weekday",last:"Last weekday of the month",quarterly:"Quarterly",yearly:"Yearly"};
const repeatDays = ["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"];
const soOptions = (map,value) => Object.entries(map).map(([k,v]) =>
  `<option value="${esc(k)}" ${k===value?"selected":""}>${esc(v)}</option>`).join("");
const soButton = (action,label,id="",date="") =>
  `<button type="button" class="secondary" data-so="${action}" data-id="${id}" data-date="${esc(date)}">${esc(label)}</button>`;
const soDate = d => d ? dateLabel(d,"short") : "—";
function repeatLabel(r) {
  const d = new Date(r.next_date+"T12:00:00");
  const weekday = repeatDays[(d.getDay()+6)%7];
  const n = r.interval || 1;
  if (["weekday","last"].includes(r.frequency)) {
    const nth = r.frequency==="last" ? "Last" : ["First","Second","Third","Fourth"][Math.floor((d.getDate()-1)/7)];
    return nth+" "+weekday+(n===1?" each month":" every "+n+" months");
  }
  if (["weekly","biweekly"].includes(r.frequency)) {
    const weeks = n*(r.frequency==="biweekly"?2:1);
    return (weeks===1?"Weekly":"Every "+weeks+" weeks")+" · "+(r.weekdays?.length?r.weekdays.map(i=>repeatDays[i]).join(", "):weekday);
  }
  return n===1 ? repeatNames[r.frequency] || r.frequency : "Every "+n+" "+({monthly:"months",quarterly:"quarters",yearly:"years"}[r.frequency]);
}

let standingTimer, standingRequest=0;
async function refreshStandingAlerts() {
  const panel=$("#standing-alerts");
  if (!panel) return;
  clearTimeout(standingTimer);
  const seq=++standingRequest;
  panel.hidden=!mayOpen("standing");
  if (panel.hidden) {panel.replaceChildren();delete panel.dataset.last;return;}
  const loc=activeStaff.location;
  try {
    const data=await jget(standingURL+"/due");
    if(seq!==standingRequest || loc!==activeStaff?.location) return;
    const html=(data.alerts||[]).map(a=>`<div class="bar">
      <strong>Standing order · ${a.phase==="today"?"Today":"Tomorrow"}</strong>
      <span>${esc(soDate(a.date))} · ${esc(a.store)} · ${esc(a.customer_name)}${a.recipient_name?" → "+esc(a.recipient_name):""}
      ${a.order?" · Ticket already created":""}</span>
      ${soButton("review","Review")}${soButton(a.phase,"Acknowledge",a.id,a.date)}</div>`).join("");
    if(panel.dataset.last!==html){
      panel.innerHTML=html;
      panel.dataset.last=html;
    }
    panel.hidden=!html;
    const board=$("#standing-board");
    if(board && board.dataset.day!==businessDay(appTimeZone()) && !document.querySelector(".standing-editor")) {
      await renderStandingOrders();
    }
    panel.onclick=async event=>{
      const b=event.target.closest("[data-so]");
      if(!b)return;
      if(b.dataset.so==="review")return show("standing");
      b.disabled=true;
      try {
        await jpost(standingURL+"/"+b.dataset.id,{action:"acknowledge",date:b.dataset.date,phase:b.dataset.so});
        toast("Reminder acknowledged for this shop.");
        if($("#standing-board")) await renderStandingOrders();
        refreshStandingAlerts();
      } catch(e){toast(e.message,false);b.disabled=false;}
    };
  } catch(e) {
    if(seq===standingRequest){delete panel.dataset.last;panel.hidden=false;panel.textContent="Standing order reminders unavailable. Retrying shortly.";}
  } finally {
    if(seq===standingRequest) standingTimer=setTimeout(refreshStandingAlerts,60000);
  }
}

function standingFromTicket(o) {
  const phone=role=>o.contact_display?.[role]?.split("\n").find(x=>/(?:\d\D*){10}/.test(x)&&!x.includes("@")) || "";
  return {original:o.increment_id,customer_id:o.linked_customer?.customer_id || (o.can_link_customer?null:o.customer_id),
    customer_name:o.linked_customer?.name || o.customer_name || o.billing_name, sender_phone:phone("sender"),
    billing_address:o.billing_addr_raw,recipient_name:o.shipping_name,recipient_phone:phone("recipient"),
    shipping_address:o.shipping_addr_raw,delivery_instructions:o.delivery_instructions,occasion:o.occasion,
    card_message:o.card_message,fulfillment:o.pickup_schedule?"pickup":"delivery",pickup_time:o.pickup_time,
    delivery_charge:o.delivery_charge||0,items:o.items.filter(i=>!i.voided).map(i=>({
      name:[i.name,i.variant].filter(Boolean).join(" · "),qty:i.qty,price:i.price}))};
}

function standingEditor(r={},once=false,restart=null) {
  if(r.id && !r.items) {
    // The old editor stored both staff instructions and product text in one field.
    const original=(r.description||"").match(/#([0-9]+(?:-[a-z0-9]+)*)/i)?.[1]||"";
    r={...r,original,notes:r.notes||r.description};
  }
  const history=!restart && !once && r.display_status==="ended";
  if(history)r={...r,status:"ended"};
  if(restart)r={...r,status:"active",next_date:"",end_date:""};
  const dialog=document.createElement("dialog");
  dialog.className="standing-editor";
  const field=(key,label,type="text",attrs="")=>`<label>${label}<input name="${key}" type="${type}" value="${esc(r[key])}" ${attrs}></label>`;
  const area=(key,label)=>`<label>${label}<textarea name="${key}">${esc(r[key])}</textarea></label>`;
  const line=i=>`<div class="so-line"><label>Product or design<input name="product" required value="${esc(i.name)}"></label>
    <label>Qty<input name="qty" type="number" min=".01" step=".01" required value="${esc(i.qty??1)}"></label>
    <label>Unit price<input name="price" type="number" min="0" step=".01" required value="${esc(i.price)}"></label>
    <button type="button" class="secondary" data-remove>Remove</button></div>`;
  dialog.innerHTML=`<form><h2>${history?"Ended standing order":restart?"Restart standing order":once?"Process order · "+esc(soDate(r.next_date)):r.id?"Edit standing order":"New standing order"}</h2>
    ${restart?.kind==="ticket" ? `<p><strong>Original schedule notes</strong> · ${esc(r.reference)}</p>` : ""}
    <p>${history?"Saved schedule details. Administrators can restart from the schedule list.":restart?"Choose the first new date and check the repeat pattern, products, prices and delivery fee. Restart saves a new active schedule and keeps the original history. No ticket or charge is created now.":once?"Changes here apply only to this ticket. Creating the unpaid draft advances the schedule. Review it before publishing.":"Choose the first date that still needs a ticket. Each occurrence creates an unpaid draft for review."}</p>
    <fieldset ${once?"hidden disabled":""} class="so-rule"><legend>Schedule</legend><div class="so-fields">
    <label ${restart?"hidden":""}>Status<select name="status">${soOptions({active:"Active",paused:"Paused",ended:"Ended"},r.status||"active")}</select></label>
    ${field("next_date",restart?"First new date":history?"Next date on file":"Next occurrence","date",restart?`required min="${esc(r.today)}"`:"required")}${field("end_date","End date (optional, inclusive)","date")}
    <label>Repeat<select name="frequency" required>${restart?.kind==="ticket"?'<option value="" selected>Choose repeat pattern</option>':""}${soOptions(repeatNames,restart?.kind==="ticket"?"":r.frequency||"weekly")}</select></label>
    <label>Repeat every <span data-unit></span><input name="interval" type="number" min="1" max="99" required value="${r.interval||1}"></label></div>
    <div class="bar" data-days>${repeatDays.map((d,i)=>`<label><input type="checkbox" name="weekday" value="${i}" ${r.weekdays?.includes(i)?"checked":""}>${d}</label>`).join("")}</div>
    <p data-rule class="sub"></p></fieldset>
    <div class="bar" ${restart?.kind==="ticket"?"hidden":""}>${field("original","Original ticket number (optional)")}
      <button type="button" class="secondary" data-load>Load ticket details</button></div>
    <p data-loaded class="sub" role="status">${r.id&&!r.items?"Older schedule. Check fulfillment and move staff-only wording out of the product before printing. You can load an existing ticket above.":""}</p>
    <h3>Sender and fulfillment</h3>
    <div class="so-fields">${field("customer_name","Sender","text","required")}${field("sender_phone","Sender phone")}
    ${area("billing_address","Sender address")}</div><div data-matches></div>
    <div class="so-fields"><label>Fulfillment<select name="fulfillment">${soOptions({delivery:"Delivery",pickup:"Pickup"},r.fulfillment||"delivery")}</select></label>
    ${field("pickup_time","Pickup time","time")}${field("occasion","Occasion")}</div>
    <div class="so-fields" data-delivery>${field("recipient_name","Recipient")}${field("recipient_phone","Recipient phone")}
    ${area("shipping_address","Delivery address")}${field("delivery_charge","Delivery fee","number",'min="0" step=".01"')}</div>
    <div class="so-fields">${area("delivery_instructions","Instructions")}${area("card_message","Card message")}</div>
    <h3>Products</h3><div data-lines>${(r.items?.length?r.items:[{name:r.description,price:r.price}]).map(line).join("")}</div>
    <button type="button" class="secondary" data-add>Add product</button>
    <p class="sub">Check prices, delivery fees and card wording. Drafts use current shop tax settings. Payments and discounts are not copied.</p>
    ${area("notes","Internal notes")}
    <p role="alert" class="err"></p><div class="bar"><button type="submit">${restart?"Restart standing order":once?"Create unpaid draft":"Save schedule"}</button>
    <button type="button" class="secondary" data-cancel>Cancel</button></div></form>`;
  document.body.append(dialog);
  dialog.onclose=()=>dialog.remove();
  const form=dialog.querySelector("form"), el=form.elements, find=s=>form.querySelector(s);
  let customer=r.customer_id||null;
  bindProposalCustomerLookup(el.customer_name,el.sender_phone,find("[data-matches]"),c=>{
    customer=c.customer_id;el.customer_name.value=c.name||c.company||"";el.sender_phone.value=c.phone||"";
    const address=c.billing_address || [c.street,c.city,c.state,c.zip].filter(Boolean).join(", ");
    el.billing_address.value=[c.attention && "Attn: "+c.attention,address].filter(Boolean).join("\n");
  },()=>{customer=null;});
  const sync=()=>{
    const freq=el.frequency.value, weekly=["weekly","biweekly"].includes(freq),pickup=el.fulfillment.value==="pickup";
    find("[data-days]").hidden=!weekly;
    find("[data-unit]").textContent=({weekly:"(weeks)",biweekly:"(two-week cycles)",quarterly:"(quarters)",yearly:"(years)"})[freq]||"(months)";
    find("[data-delivery]").hidden=pickup;
    el.pickup_time.closest("label").hidden=!pickup;
    el.pickup_time.required=pickup && (once || el.status.value==="active");
    const weekdays=new FormData(form).getAll("weekday").map(Number);
    find("[data-rule]").textContent=(el.next_date.value && freq?repeatLabel({frequency:freq,next_date:el.next_date.value,interval:+el.interval.value,weekdays})+". ":"")+
      (weekly?"Leave weekdays unchecked to repeat on the selected date’s weekday. ":"")+"Ended schedules stay in the list without reminders.";
  };
  form.onchange=sync;sync();
  find("[data-load]").onclick=async()=>{
    const number=el.original.value.trim(), message=find("[data-loaded]");
    if(!number){message.textContent="Enter a ticket number, including its suffix if present.";return;}
    try {
      const matches=await jget("/api/search?"+new URLSearchParams({q:number}));
      const exact=matches.orders.filter(o=>String(o.increment_id).toLowerCase()===number.toLowerCase());
      if(exact.length!==1)throw new Error("Enter the complete ticket number as shown in Orders.");
      const o=await jget("/api/order/"+exact[0].entity_id);
      if(o.removed||o.removal_pending)throw new Error("This ticket is unavailable.");
      if(!confirm("Replace sender, fulfillment, message and products with details from #"+number+"? Schedule dates and internal notes will stay unchanged."))return;
      const template=standingFromTicket(o);
      customer=template.customer_id||null;
      for(const [key,value] of Object.entries(template)){
        const input=el.namedItem(key);
        if(input)input.value=value??"";
      }
      find("[data-lines]").innerHTML=template.items.map(line).join("");
      find("[data-matches]").replaceChildren();
      sync();
      message.textContent="Loaded #"+number+". Check the recipient, products, prices and message before saving.";
    }catch(error){message.textContent=error.message;}
  };
  find("[data-cancel]").onclick=()=>dialog.close();
  if(history){
    form.querySelectorAll("input,select,textarea").forEach(input=>input.disabled=true);
    form.querySelectorAll("button:not([data-cancel]),[data-loaded]").forEach(node=>node.hidden=true);
    find("[data-cancel]").textContent="Close";
    form.onsubmit=e=>e.preventDefault();
    dialog.showModal();
    return;
  }
  find("[data-add]").onclick=()=>find("[data-lines]").insertAdjacentHTML("beforeend",line({}));
  find("[data-lines]").onclick=e=>{if(e.target.matches("[data-remove]"))e.target.closest(".so-line").remove();};
  form.onsubmit=async e=>{
    e.preventDefault();
    const fd=new FormData(form),data=Object.fromEntries(fd);
    data.customer_id=customer;data.interval=Number(data.interval);data.weekdays=fd.getAll("weekday").map(Number);
    data.items=fd.getAll("product").map((name,i)=>({name,qty:fd.getAll("qty")[i],price:fd.getAll("price")[i]}));
    if(restart)data.restart=restart;
    else if(r.id){data.expected_date=r.next_date;data.revision=r.revision;}
    const b=find('[type="submit"]');b.disabled=true;
    try {
      if(once){
        const result=await jpost(standingURL+"/"+r.id+"/generate",{next_date:r.next_date,revision:r.revision,details:data});
        dialog.close();refreshStandingAlerts();
        toast("Unpaid draft created. Review before publishing.");
        await openOrder(result.order.entity_id,()=>show("standing"));
        return;
      }
      await jpost(standingURL+(r.id&&!restart?"/"+r.id:""),data);
      dialog.close();
      if(restart){
        $("#so-filter").value="active";
        $("#so-search").value="";
        refreshStandingAlerts();
      }
      toast(restart?"Standing order restarted.":"Standing order saved.");
      if(restart)return await renderStandingOrders();
      await show("standing");
    } catch(error){find('[role="alert"]').textContent=error.message;b.disabled=false;}
  };
  dialog.showModal();
}

async function renderStandingOrders() {
  const root=$("#view"), filter=root.querySelector("#so-filter")?.value||"all", search=root.querySelector("#so-search")?.value||"";
  const d=await jget(standingURL);
  if(state.tab!=="standing")return;
  const ticket=(id,label)=>mayOpen("orders")?soButton("ticket",label,id):esc(label);
  const selected=activeStaff.location!=null;
  const table=(heads,rows,empty)=>rows.length?`<div class="table-scroll"><table class="grid"><thead><tr>${heads.map(x=>`<th>${x}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`:`<p>${empty}</p>`;
  const actions=r=>selected && r.display_status==="active"?soButton("process","Process order",r.id,r.next_date)+soButton("skip","Skip date",r.id,r.next_date):"";
  const restartAction=(r,kind)=>{
    if(r.restarted_as)return `<span class="sub">Restarted as schedule #${esc(r.restarted_as)}</span>`;
    if(!activeStaff.admin)return "";
    if(!selected)return "Select a store to restart";
    return soButton(kind==="ticket"?"restart-ticket":"restart","Restart",r.entity_id??r.id);
  };
  const scheduleRows=d.rows.map(r=>{
    const history=Object.entries(r.activity||{}).reverse().map(([date,a])=>`<p>${esc(date)} · ${a.order?ticket(a.order,"Ticket "+a.ticket):esc(a.result||"Reminder")}
      ${a.tomorrow?" · Day before acknowledged by "+esc(a.tomorrow.by):""}${a.today?" · Day of acknowledged by "+esc(a.today.by):""}</p>`).join("");
    return `<tr data-status="${esc(r.display_status)}"><td><strong>${esc(r.customer_name)}</strong><div class="sub">Schedule #${r.id}</div><div>${esc(r.store)}</div></td>
      <td>${esc(r.recipient_name||"—")} · ${esc(r.fulfillment||"Review fulfillment")}</td>
      <td>${esc(r.description)}<div class="sub">${esc(r.notes)}</div>${r.original?"Original #"+esc(r.original):""}
      ${history?`<details><summary>History</summary>${history}</details>`:""}</td>
      <td>${esc(repeatLabel(r))}<div>${r.display_status==="active"?"Next "+esc(soDate(r.next_date)):""}</div>
      ${r.end_date?(r.display_status==="ended"?"End date ":"Ends ")+esc(soDate(r.end_date)):""}${r.inferred?" · Matched from description":""}</td>
      <td>${money(r.estimate)||"Review"}</td><td><strong>${esc(r.display_status)}</strong></td>
      <td>${r.display_status==="ended"?soButton("view","View",r.id)+restartAction(r,"schedule"):soButton("edit","Edit / prices",r.id)+soButton("end","End",r.id,r.next_date)}</td></tr>`;
  });
  for(const r of d.references) scheduleRows.push(`<tr data-status="ended"><td>${esc(r.customer_name)}<div>${esc(r.store)}</div></td>
    <td>${esc(r.shipping_name||"—")}</td><td>${esc(r.description)}</td><td>Ended ${esc(soDate(r.end_date))}</td>
    <td>${money(r.grand_total)||"See original"}</td><td><strong>ended</strong></td><td>${ticket(r.entity_id,"#"+r.increment_id)} ${restartAction(r,"ticket")}</td></tr>`);
  root.innerHTML=`<div id="standing-board" data-day="${businessDay(appTimeZone())}"><div class="bar"><h1>Standing orders</h1>${selected?soButton("new","Add schedule"):"Select a store to add or process orders."}${soButton("refresh","Refresh")}</div>
    <section class="panel"><h2>Upcoming orders</h2>
    <label>Filter upcoming orders <input type="search" id="so-upcoming-filter" placeholder="Date, sender, recipient or product"></label>
    <p class="sub">Estimates include delivery and current shop tax. Historical references show the original ticket total.</p>
    <p class="sub">Next 31 days and any earlier unprocessed date. Process each schedule in order. Reminders appear here and across the POS one day before and on the scheduled day.</p>
    ${table(["Date","Sender / recipient","Product","Est. total","Process order"],d.upcoming.map(a=>{
      const r=d.rows.find(row=>row.id===a.id);
      return `<tr><td>${esc(soDate(a.date))}<br>${a.date<r.today?"Overdue":esc(a.phase||"")}</td>
        <td>${esc(a.customer_name)}<br>${esc(a.recipient_name)}<div class="sub">${esc(a.store)}</div></td>
        <td>${esc(a.description)}</td><td>${money(a.order?a.total:r.estimate)||"Review"}</td><td>${a.order?ticket(a.order,"Open ticket"):a.actionable?actions(r):"Scheduled"}
        ${a.acknowledged?"<div>Acknowledged by "+esc(a.acknowledged.by)+"</div>":""}</td></tr>`;
    }),"No upcoming orders.")}</section>
    <section class="panel"><div class="bar"><h2>Schedules (${scheduleRows.length})</h2>
    <label>Show <select id="so-filter">${soOptions({all:"All, including ended",active:"Active",paused:"Paused",ended:"Ended"},filter)}</select></label>
    <label>Find <input type="search" id="so-search" value="${esc(search)}" placeholder="Sender, recipient or product"></label></div>
    ${table(["Sender","Recipient","Product and notes","Schedule","Est. total","Status","Actions"],scheduleRows,"No schedules yet.")}</section></div>`;
  const board=$("#standing-board");
  const upcomingFilter=board.querySelector("#so-upcoming-filter");
  upcomingFilter.oninput=()=>upcomingFilter.closest("section").querySelectorAll("tbody tr").forEach(row=>{
    row.hidden=!row.textContent.toLowerCase().includes(upcomingFilter.value.trim().toLowerCase());
  });
  const apply=()=>board.querySelectorAll("[data-status]").forEach(row=>{
    row.hidden=($("#so-filter").value!=="all" && row.dataset.status!==$("#so-filter").value) ||
      !row.textContent.toLowerCase().includes($("#so-search").value.trim().toLowerCase());
  });
  $("#so-filter").onchange=$("#so-search").oninput=apply;apply();
  board.onclick=async e=>{
    const b=e.target.closest("[data-so]");if(!b)return;
    const {so,id,date}=b.dataset,r=d.rows.find(row=>String(row.id)===id);
    b.disabled=true;
    try {
      if(so==="new")return standingEditor();
      if(so==="restart")return standingEditor(r,false,{kind:"schedule",id:r.id,revision:r.revision});
      if(so==="restart-ticket"){
        const ref=d.references.find(row=>String(row.entity_id)===id);
        const order=await jget("/api/order/"+id);
        return standingEditor({...standingFromTicket(order),today:ref.today,reference:ref.description},
          false,{kind:"ticket",id:ref.entity_id});
      }
      if(so==="edit"||so==="view")return standingEditor(r);
      if(so==="ticket")return await openOrder(Number(id),()=>show("standing"));
      if(so==="end"){
        if(!confirm("End this schedule and keep it for reference? Future reminders will stop."))return;
        await jpost(standingURL+"/"+id,{status:"ended",end_date:r.today,expected_date:date,revision:r.revision});
      }
      if(so==="process")return standingEditor(r,true);
      if(so==="skip"){
        if(!confirm("Skip "+date+" for "+r.customer_name+" without creating a ticket? The schedule will advance."))return;
        await jpost(standingURL+"/"+id+"/generate",{next_date:date,revision:r.revision,skip:true});
      }
      await show("standing");
    }catch(error){toast(error.message,false);}finally{b.disabled=false;}
  };
}

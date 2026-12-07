"use strict";

// The board revision covers both ticket changes and route ownership.
async function renderDispatch(target, day) {
  const endpoint = "/api/dispatch/routes";
  const read = () => jget(endpoint + "?date=" + encodeURIComponent(day));
  if (activeStaff.location == null) {
    target.textContent = "Choose a fulfillment location above to manage delivery routes.";
    return;
  }
  const [data, drivers] = await Promise.all([read(), jget("/api/dispatch/drivers")]);
  if (!target.isConnected) return;
  const find = selector => target.querySelector(selector);
  const all = selector => [...target.querySelectorAll(selector)];
  const rows = new Map(data.rows.map(row => [row.id,row]));
  const routes = new Map(data.routes.map(route => [route.id,route]));
  const drafts = data.routes.filter(r => r.state === "draft" && r.day === day);
  const request = body => jpost(endpoint,{day,revision:data.revision,...body});
  const ready = row => !row.done && !row.blocked && row.day === day && row.address &&
    row.status !== "out for delivery" && (!row.route || routes.get(row.route)?.state === "draft");
  const button = (label,action,id="",style="secondary") =>
    `<button type="button" class="${style}" data-do="${action}" data-id="${id}">${esc(label)}</button>`;
  const names = {draft:"Draft",available:"Available",claimed:"Claimed",started:"Out for delivery",closed:"Closed"};
  const label = row => row.done ? "Delivered" : row.blocked ? "Changed · check ticket" :
    !row.day ? "Date needed" : !row.address ? "Address needed" :
    row.route ? names[routes.get(row.route)?.state] || "Check original route date" :
    row.status === "out for delivery" ? "Out for delivery" : row.legacy_driver ? "Individually assigned" : "Unassigned";
  const timing = row => [row.earliest && "After "+row.earliest,row.time && "By "+row.time].filter(Boolean).join(" · ");
  const ticket = row => `<b>#${esc(row.ticket)}</b> ${esc(row.recipient)}
    <div>${esc(row.address)}</div><div class="sub">${esc(row.notes)}</div>`;
  const manifest = (r,controls) => `<ol class="route-manifest">${r.items.map((id,i)=>{
    const row=rows.get(id);
    return `<li>${ticket(row)}<div>${esc(timing(row))} · ${esc(label(row))}</div>
      ${controls && !row.done ? `<div class="bar">
        ${r.state==="draft" && i ? button("Move up","up",id) : ""}
        ${r.state==="draft" && i<r.items.length-1 ? button("Move down","down",id) : ""}
        ${button("Return to master list","return",id)}</div>` : ""}</li>`;
  }).join("")}</ol>`;
  const routeCard = r => {
    const count = r.items.filter(id=>!rows.get(id).done).length;
    const addresses = new Set(r.items.map(id=>rows.get(id)).filter(x=>!x.done && x.address).map(x=>x.address.trim().toLowerCase()));
    return `<section class="panel dispatch-route" data-route="${r.id}">
      <h3>${esc(r.name)} · ${names[r.state]}</h3>
      <p>${esc(r.driver_name || "No driver")} · ${esc(r.day)} · ${count} remaining · ${addresses.size} destinations</p>
      <div data-driver-position></div>
      <div class="bar">${button("Print list","print")}${button("Map route","map")}
      ${r.state==="draft" ? button("Make available","publish","","primary") : ""}
      ${r.state==="available" ? button("Withdraw for editing","withdraw") : ""}
      ${r.state==="claimed" ? button("Release driver","release") : ""}
      ${["draft","available","claimed"].includes(r.state) ? `<select aria-label="Choose driver for ${esc(r.name)}"><option value="">Choose driver</option>
        ${drivers.rows.map(x=>`<option value="${x.id}">${esc(x.name)}</option>`).join("")}</select>${button("Assign","assign")}` : ""}
      </div>${manifest(r,true)}</section>`;
  };
  const active=data.routes.filter(r=>r.state!=="closed");
  const pending=data.rows.filter(x=>!x.done);
  target.innerHTML=`<div class="bar">${button("Refresh","refresh")}
    ${activeStaff.admin ? button("Driver locations","locations") : ""}
    <span role="status" data-update></span></div>
    <div class="metric-grid">${metric("Unassigned",pending.filter(x=>label(x)==="Unassigned").length)}
      ${metric("Available routes",active.filter(r=>r.state==="available").length)}
      ${metric("Out for delivery",pending.filter(x=>x.status==="out for delivery").length)}
      ${metric("Delivered on list",data.rows.length-pending.length)}</div>
    ${data.notices.length ? `<section class="panel"><h3>Driver updates</h3>${data.notices.map(n=>`<p><strong>${esc(n.driver_name)} · ${n.acknowledged?"Acknowledged":"Waiting for acknowledgment"}</strong> · ${esc(n.message)}</p>`).join("")}</section>`:""}
    ${data.attempts.length ? `<section class="panel"><h3>Returned deliveries</h3>${data.attempts.map(a=>`<p>${esc(a.name)} · #${esc(rows.get(a.entity_id)?.ticket || a.entity_id)} · ${esc(a.reason)}</p>`).join("")}</section>`:""}
    <section class="panel"><h2>Master Delivery List</h2>
    <p>Choose ready tickets for this date. Select part of a draft to split it, or move tickets into another draft to merge lists. Withdraw available routes before editing.</p>
    <div class="bar"><label>Find <input type="search" data-filter placeholder="Ticket, area, route or driver"></label>
      ${button("Select visible unassigned","select")}${button("Clear","clear")}<strong data-count></strong></div>
    <div class="table-scroll"><table class="grid"><thead><tr><th>Include</th><th>Ticket and destination</th><th>Due</th><th>Route and driver</th><th>Status</th></tr></thead>
    <tbody>${data.rows.map(x=>{
      const r=routes.get(x.route);
      return `<tr data-ticket="${x.id}"><td>${ready(x)?`<input type="checkbox" aria-label="Include ticket ${esc(x.ticket)}" value="${x.id}">`:""}</td>
      <td>${ticket(x)} ${mayOpen("orders")?button("Open ticket","open",x.id):""}</td>
      <td>${x.day && x.day<day && !x.done?"Overdue · ":""}${x.day && x.day!==day ? button(x.day,"day",x.day) : esc(x.day)} ${esc(timing(x))}
        ${!x.route && !x.done && x.day===day ? button("Set timing","window",x.id) : ""}</td>
      <td>${esc(r?.name || (x.route_day ? "Route on "+x.route_day : "—"))} ${esc(r?.driver_name || drivers.rows.find(d=>d.id===x.legacy_driver)?.name)}</td>
      <td>${esc(label(x))}</td></tr>`;
    }).join("")}</tbody></table></div>
    ${data.rows.length?"":"<p>No ready deliveries for this date.</p>"}
    <div class="bar"><label>Move selected to <select data-target><option value="">New draft route</option>
      ${drafts.map(r=>`<option value="${r.id}">${esc(r.name)}</option>`).join("")}</select></label>
      <label>Route name <input maxlength="70" data-name value="Route ${data.routes.length+1}"></label>
      ${button("Save route","save","","primary")}</div>
    <details open><summary>Smart routing</summary>
      <p>Keeps matching addresses together and considers delivery times. With no selection, all eligible unassigned tickets are included. Check ticket notes before releasing routes.</p>
      <div class="bar"><label>Routes <input data-number type="number" min="1" max="30" value="1"></label>
      <label>Departure <input data-depart type="time" value="09:00"></label>
      <label>Warn above tickets per vehicle <input data-cap type="number" min="1" placeholder="Optional"></label>
      <label>Warn above minutes per run <input data-limit type="number" min="1" placeholder="Optional"></label>
      ${button("Group by area","area")}${button("Suggest driving routes","roads","","primary")}</div>
      <p class="sub">Driving suggestions send addresses to Google Routes using your shop key. Usage charges may apply. Select up to 24 destinations at a time. Area grouping works without a key.</p>
    </details></section>
    <h2 id="dispatch-lists">Delivery routes</h2><div class="dispatch-routes">${active.map(routeCard).join("") || "<p>No active routes.</p>"}</div>
    <details><summary>Closed routes</summary>${data.routes.filter(r=>r.state==="closed").map(routeCard).join("")}</details>
    ${activeStaff.admin ? `<section class="panel"><h3>Driver access at this location</h3>
      <p>${data.strict?"Drivers see their routes and existing individual assignments.":"Drivers can also complete unlisted tickets through the original shared log."} Tickets on a route always require its driver.</p>
      ${button(data.strict?"Allow shared unlisted deliveries":"Require routes for unassigned deliveries","strict")}</section>`:""}
    <dialog class="proposal-email-dialog" data-preview aria-label="Delivery planning"></dialog>`;
  const boxes=()=>all("[data-ticket] input");
  const selected=()=>boxes().filter(b=>b.checked).map(b=>Number(b.value));
  const count=()=>{find("[data-count]").textContent=selected().length+" selected";};
  count();
  target.onchange=count;
  find("[data-filter]").oninput=e=>{
    for(const tr of all("[data-ticket]")) tr.hidden=!tr.textContent.toLowerCase().includes(e.target.value.toLowerCase().trim());
  };
  find("[data-target]").onchange=e=>{
    find("[data-name]").value=routes.get(Number(e.target.value))?.name || "Route "+(data.routes.length+1);
  };
  const preview=find("[data-preview]");
  let plans=[],busy=false;
  async function save(groups){
    const replace_assignment=groups.some(g=>g.ids.some(id=>rows.get(id).legacy_driver));
    if(replace_assignment && !confirm("Replace existing individual driver assignments for these tickets?")) return false;
    await request({action:"save",plans:groups,replace_assignment});
    return true;
  }
  target.onclick=async event=>{
    const b=event.target.closest("button[data-do]");
    if(!b || busy) return;
    const action=b.dataset.do,id=Number(b.dataset.id),card=b.closest("[data-route]"),r=routes.get(Number(card?.dataset.route));
    const ids=selected();
    busy=true;b.disabled=true;
    try {
      if(action==="select" || action==="clear"){
        for(const box of boxes()){
          const row=rows.get(Number(box.value));
          if(action==="clear") box.checked=false;
          else if(!box.closest("tr").hidden && !row.route && !row.legacy_driver) box.checked=true;
        }
        return count();
      }
      if(action==="locations") return show("delivery-log-admin");
      if(action==="open") return openOrder(id,renderDeliveries);
      if(action==="day") delState.date=b.dataset.id;
      if(action==="print"){
        const sheet=document.createElement("section");
        sheet.dataset.printContext=[r.day,r.driver_name,names[r.state]].filter(Boolean).join(" · ");
        sheet.innerHTML=manifest(r,false);
        return terminalPrint.report(sheet,r.name);
      }
      if(action==="map"){
        const addresses=[...new Set(r.items.map(i=>rows.get(i)).filter(x=>!x.done && x.address).map(x=>mapAddress(x.address)))];
        if(!addresses.length) throw Error("No pending addresses.");
        if(addresses.length>10) throw Error("Open individual stops in the driver app for routes over ten destinations.");
        const params=new URLSearchParams({api:"1",travelmode:"driving",destination:addresses.pop()});
        if(addresses.length) params.set("waypoints",addresses.join("|"));
        window.open("https://www.google.com/maps/dir/?"+params,"_blank","noopener,noreferrer");
        return;
      }
      if(action==="cancel-preview") return preview.close();
      if(action==="window"){
        const row=rows.get(id);
        preview.innerHTML=`<h2>Delivery timing · #${esc(row.ticket)}</h2>
          <p>Use local shop time. These instructions apply to this delivery date. Allow extra time for setup.</p>
          <label class="proposal-field">Earliest arrival <input type="time" data-early value="${esc(row.earliest)}"></label>
          <label class="proposal-field">Arrive by <input type="time" data-late value="${esc(row.time)}"></label>
          <label class="proposal-field">Minutes at stop <input type="number" min="0" max="240" data-service value="${row.service}"></label>
          <div class="bar">${button("Save timing","save-window",id,"primary")}${button("Cancel","cancel-preview")}</div><p role="alert"></p>`;
        preview.showModal();
        return;
      }
      if(action==="roads" || action==="area"){
        const choices=ids.length ? ids : data.rows.filter(x=>ready(x) && !x.route && !x.legacy_driver).map(x=>x.id);
        if(!choices.length) throw Error("Select ready tickets with addresses for this date.");
        find("[data-update]").textContent="Preparing routes…";
        const result=await request({action:"suggest",ids:choices,count:Number(find("[data-number]").value),depart:find("[data-depart]").value,roads:action==="roads"});
        find("[data-update]").textContent="";
        plans=result.plans;
        preview.innerHTML=`<h2>Suggested routes</h2><p>${esc(result.note)}</p>`+plans.map((p,i)=>`
          <label>Route name <input maxlength="70" data-plan value="Route ${data.routes.length+i+1}"></label>
          <p>${p.stops} stops · ${p.ids.length} tickets ${p.minutes==null?"":"· "+p.minutes+" min · "+p.miles+" mi"}</p>
          ${Number(find("[data-cap]").value)>0 && p.ids.length>Number(find("[data-cap]").value)?'<p class="err">Over vehicle ticket limit. Split this route before release.</p>':""}
          ${Number(find("[data-limit]").value)>0 && p.minutes>Number(find("[data-limit]").value)?'<p class="err">Over the requested run time.</p>':""}
          ${p.late.length?`<p class="err">Possible late arrivals · ${esc(p.late.join(", "))}</p>`:""}
          <ol>${p.ids.map(i=>`<li>${ticket(rows.get(i))} ${esc(timing(rows.get(i)))} ${p.eta[i]?" · Estimated arrival "+esc(p.eta[i]):""}</li>`).join("")}</ol>`).join("")+
          button("Save draft routes","accept","","primary")+button("Cancel","cancel-preview")+'<p role="alert"></p>';
        if(target.isConnected) preview.showModal();
        return;
      }
      if(action==="save-window"){
        await request({action:"window",id,earliest:find("[data-early]").value,deadline:find("[data-late]").value,
          service:find("[data-service]").valueAsNumber});
        preview.close();
      } else if(action==="accept"){
        if(!await save(plans.map((p,i)=>({name:all("[data-plan]")[i].value,ids:p.ids})))) return;
        preview.close();
      } else if(action==="save"){
        if(!await save([{name:find("[data-name]").value,route:Number(find("[data-target]").value)||null,ids}])) return;
      } else if(action==="up" || action==="down"){
        const order=[...r.items],i=order.indexOf(id),j=i+(action==="up"?-1:1);
        [order[i],order[j]]=[order[j],order[i]];
        await save([{name:r.name,route:r.id,ids:order}]);
      } else if(action==="strict"){
        await request({action,value:!data.strict});
      } else if(r){
        if(action==="return" && r.state==="started" && !confirm("Confirm the driver has handed this ticket back to dispatch.")) return;
        await request({action,id,route:r.id,driver:Number(card.querySelector("select")?.value)});
      }
      if(target.isConnected) {
        await renderDeliveries();
        if(["accept","save","publish","assign","withdraw","release","up","down"].includes(action))
          document.querySelector("#dispatch-lists")?.scrollIntoView({block:"start"});
      }
    } catch(error){
      if(preview.open) preview.querySelector('[role="alert"]').textContent=error.message;
      else {find("[data-update]").textContent=error.message;toast(error.message,false);}
    } finally {busy=false;b.disabled=false;}
  };
  // Use the existing administrator-only sharing feed. Never include coordinates
  // in printable manifests or send them to a map provider until the owner clicks.
  async function positions(){
    if(!target.isConnected || !activeStaff.admin || !active.some(r=>r.driver)) return;
    try {
      const current=await jget("/api/admin/delivery-log");
      for(const card of all("[data-route]")){
        const route=routes.get(Number(card.dataset.route));
        const slot=card.querySelector("[data-driver-position]");
        const driver=current.drivers.find(d=>d.id===route.driver);
        slot.replaceChildren();
        if(!driver || route.state==="closed" || driver.latitude==null) continue;
        const link=document.createElement("a");
        link.href="https://www.google.com/maps/search/?api=1&query="+encodeURIComponent(driver.latitude+","+driver.longitude);
        link.target="_blank"; link.rel="noopener noreferrer";
        link.textContent=(driver.sharing?"Driver sharing now":"Last known driver location")+" · "+dateTimeLabel(driver.recorded_at,true);
        slot.append(link);
      }
    } catch { for(const slot of all("[data-driver-position]")) slot.replaceChildren(); }
    if(target.isConnected) setTimeout(positions,20000);
  }
  positions();
  async function poll(){
    if(!target.isConnected) return;
    try {
      if(!document.hidden && !busy && !preview.open && (await read()).revision!==data.revision && target.isConnected){
        find("[data-update]").textContent="Deliveries changed. Refresh for the latest list.";
        if(!selected().length && !target.matches(":focus-within") && !busy && !preview.open && !find("[data-filter]").value)
          return renderDeliveries();
      }
    } catch {if(target.isConnected) find("[data-update]").textContent="Updates paused. Refresh to reconnect.";}
    if(target.isConnected) setTimeout(poll,20000);
  }
  setTimeout(poll,20000);
}

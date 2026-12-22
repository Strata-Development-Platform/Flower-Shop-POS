"use strict";

// Each shop has its own plans, drivers, origin and refresh cycle.
async function renderDispatch(target, day) {
  const shops=activeStaff.locations.filter(s=>activeStaff.admin || s.id===activeStaff.location);
  target.innerHTML=(shops.length>1?`<label>Fulfillment store
    <select data-store-filter><option value="">All stores · separate master lists</option>
    ${shops.map(s=>`<option value="${s.id}">${esc(s.name)}</option>`).join("")}</select></label>`:"")+
    shops.map(s=>`<section class="dispatch-store" data-store="${s.id}"></section>`).join("");
  const filter=target.querySelector("[data-store-filter]");
  if(filter){
    document.querySelector(".dispatch-toolbar").append(filter.parentElement);
    filter.value=shops.some(s=>s.id===delState.store)?String(delState.store):"";
    filter.onchange=()=>{
      delState.store=Number(filter.value);
      for(const panel of target.querySelectorAll("[data-store]"))
        panel.hidden=Boolean(filter.value && panel.dataset.store!==filter.value);
    };
    filter.onchange();
  }
  await Promise.all(shops.map(shop=>renderStoreList(target.querySelector(`[data-store="${shop.id}"]`),day,shop)));
}

async function renderStoreList(panel,day,shop,previous={}) {
  const endpoint="/api/dispatch/routes";
  const read=()=>jget(endpoint+"?date="+encodeURIComponent(day)+"&location="+shop.id);
  const target=document.createElement("div");
  panel.replaceChildren(target);
  target.textContent="Loading "+shop.name+"…";
  let data;
  try {data=await read();}
  catch(error){target.textContent=shop.name+" · "+error.message;return;}
  if(!target.isConnected) return;
  const find = selector => target.querySelector(selector);
  const all = selector => [...target.querySelectorAll(selector)];
  const rows = new Map(data.rows.map(row => [row.id,row]));
  const paper = data.paper || [];
  const pendingPaper = paper.filter(stop=>stop.outcome!=="delivered").length;
  const paperLabel = stop => `<b>Paper ticket ${esc(stop.ticket_reference || "")}</b> ${esc(stop.recipient)}
    <div>${esc(stop.address || "")}</div>`;
  const paperStatus = stop => stop.outcome === "delivered" ? "Delivered" : "Pending delivery";
  const routes = new Map(data.routes.map(route => [route.id,route]));
  const sharedLists = data.routes.filter(r => r.state === "shared" && r.day === day);
  const drafts = data.routes.filter(r => r.state === "draft" && r.day === day);
  const request = body => jpost(endpoint,{day,location:shop.id,revision:data.revision,...body});
  const plannable = row => !row.done && !row.blocked && row.day === day && row.address &&
    row.status !== "out for delivery" && (!row.route || routes.get(row.route)?.state === "draft");
  const button = (label,action,id="",style="secondary") =>
    `<button type="button" class="${style}" data-do="${action}" data-id="${id}">${esc(label)}</button>`;
  const names = {shared:"Driver list",draft:"Draft",available:"Available",claimed:"Claimed",started:"Out for delivery",closed:"Closed"};
  const label = row => row.done ? "Delivered" : row.blocked ? "Changed · check ticket" :
    !row.day ? "Date needed" : !row.address ? "Address needed" :
    row.route ? names[routes.get(row.route)?.state] || "Check original route date" :
    row.status === "out for delivery" ? "Out for delivery" : row.legacy_driver ? "Individually assigned" : "Unassigned";
  const timing = row => [row.earliest && "After "+row.earliest,row.time && "By "+row.time].filter(Boolean).join(" · ");
  const readiness = row => {
    if(row.done) return '<span class="dispatch-mark">Delivered</span>';
    if(row.status==="out for delivery") return '<span class="dispatch-mark">Out for delivery</span>';
    if(row.ready==null) return '<span class="dispatch-mark">Check ticket</span>';
    return row.ready ? '<span class="dispatch-mark is-ready">● Ready to go</span>' :
      '<span class="dispatch-mark is-waiting">● Not ready</span>';
  };
  const canOpen = row => activeStaff.location==null || activeStaff.location===row.selling_store;
  const ticket = (row,link=false) => `${readiness(row)} ${link && mayOpen("orders") && canOpen(row) ?
    button("#"+row.ticket,"open",row.id,"text-button") : `<b>#${esc(row.ticket)}</b>`} ${esc(row.recipient)}
    <div>${esc(row.address)}</div><div class="sub">${esc(row.notes)}</div>
    ${link && activeStaff.admin && row.selling_store && !canOpen(row) ?
      '<small>Select All locations in the POS to open the full ticket.</small>' : ""}`;
  const directions = (row,route) => {
    const params=new URLSearchParams({api:"1",travelmode:"driving",destination:mapAddress(row.address)});
    if(data.origin && route.state!=="started") params.set("origin",data.origin);
    return "https://www.google.com/maps/dir/?"+params;
  };
  const manifest = (r,controls) => `<ol class="route-manifest">${r.items.map((id,i)=>{
    const row=rows.get(id);
    return `<li>${ticket(row)} ${controls && row.address ?
      `<a target="_blank" rel="noopener noreferrer" href="${esc(directions(row,r))}">Directions</a>` : ""}<div>${esc(timing(row))} · ${esc(label(row))}</div>
      ${controls && !row.done ? `<div class="bar">
        ${r.state==="draft" && i ? button("Move up","up",id) : ""}
        ${r.state==="draft" && i<r.items.length-1 ? button("Move down","down",id) : ""}
        ${button("Return to master list","return",id)}</div>` : ""}</li>`;
  }).join("")}</ol>`;
  const routeCard = r => {
    const count = r.items.filter(id=>!rows.get(id).done).length;
    const addresses = new Set(r.items.map(id=>rows.get(id)).filter(x=>!x.done && x.address).map(x=>x.address.trim().toLowerCase()));
    const waiting=r.items.filter(id=>!rows.get(id).done && (!rows.get(id).ready || rows.get(id).blocked)).length;
    const held=r.state!=="shared" && r.state!=="started" && r.state!=="closed" && waiting>0;
    return `<section class="panel dispatch-route" data-route="${r.id}">
      <h3>${esc(r.name)} · ${names[r.state]}</h3>
      <p>${esc(r.driver_name || "No driver")} · ${esc(r.day)} · ${count} remaining · ${addresses.size} destinations</p>
      ${held?`<p class="notice">${waiting} need attention. Finish or move these tickets before releasing this list.</p>`:""}
      <div data-driver-position></div>
      <div class="bar">${button("Print list","print")}${count?button("Map route","map"):""}
      ${r.state==="draft" && !held ? button("Make available","publish","","primary") : ""}
      ${r.state==="available" ? button("Withdraw for editing","withdraw") : ""}
      ${r.state==="claimed" ? button("Release driver","release") : ""}
      ${!held && ["draft","available","claimed"].includes(r.state) ? `<select aria-label="Choose driver for ${esc(r.name)}"><option value="">Choose driver</option>
        ${data.drivers.map(x=>`<option value="${x.id}">${esc(x.name)}</option>`).join("")}</select>${button("Assign","assign")}` : ""}
      </div>${manifest(r,true)}</section>`;
  };
  const active=data.routes.filter(r=>r.state!=="closed");
  const due=data.rows.filter(x=>x.ready!=null && x.day===day && !x.done && x.status!=="out for delivery");
  const readyCount=due.filter(x=>x.ready).length;
  const readyButton=row=>permissions("production") && row.ready===false && !row.done && !row.blocked &&
    row.day===day && row.status!=="out for delivery" ? button("Mark ready","ready",row.id) : "";
  target.innerHTML=`<div class="bar"><h2>${esc(shop.name)} · Master Delivery List</h2>${button("Refresh","refresh")}
    ${button("Print master list","master-print")}
    ${activeStaff.admin ? '<button type="button" class="secondary" data-tab="store-locations">Store addresses</button>' : ""}
    <span role="status" data-update></span></div>
    ${activeStaff.admin ? `<details data-driver-locations ${previous.locationsOpen !== false ? "open" : ""}><summary>Driver locations</summary>
      <div data-sharing-drivers>Loading driver locations…</div>
      <div data-driver-map hidden><p data-map-caption></p><iframe title="Driver location map" width="100%" height="280" referrerpolicy="no-referrer"></iframe></div>
      ${button("Manage driver access","locations")}</details>` : ""}
    ${data.origin ? `<p><strong>Routes start at</strong> ${esc(data.origin)}</p>` :
      '<p class="notice">Set this store’s street and city under Settings → Store locations. Until then, maps start at the device location and lists use area grouping.</p>'}
    <div class="bar dispatch-counts">
      <span class="dispatch-mark is-waiting">● ${due.length-readyCount} not ready</span>
      <span class="dispatch-mark is-ready">● ${readyCount} ready to go</span>
      <span>${data.rows.filter(x=>x.day===day && !x.done && x.status==="out for delivery").length} out for delivery</span>
      ${pendingPaper ? `<span>${pendingPaper} pending paper ticket${pendingPaper===1?"":"s"}</span>` : ""}
      <span>${data.rows.filter(x=>x.day===day && x.done).length + paper.length - pendingPaper} delivered</span>
    </div>
    ${data.notices.length ? `<section class="panel"><h3>Driver updates</h3>${data.notices.map(n=>`<p><strong>${esc(n.driver_name)} · ${n.acknowledged?"Acknowledged":"Waiting for acknowledgment"}</strong> · ${esc(n.message)}</p>`).join("")}</section>`:""}
    ${data.attempts.length ? `<section class="panel"><h3>Returned deliveries</h3>${data.attempts.map(a=>`<p>${esc(a.name)} · #${esc(rows.get(a.entity_id)?.ticket || a.entity_id)} · ${esc(a.reason)}</p>`).join("")}</section>`:""}
    <section class="panel">
    <div class="bar">
      <label>Driver list name <input maxlength="70" data-list-name placeholder="e.g. West side"></label>
      ${button("Create driver list","create_list","","primary")}
    </div>
    <div class="bar dispatch-plan">
      <label>Number of lists <input data-number type="number" min="1" max="30" value="1"></label>
      <label>Departure <input data-depart type="time" value="09:00"></label>
      <label>Routing <select data-method><option value="roads">Driving time</option><option value="area">ZIP and street</option></select></label>
      <label><input type="checkbox" data-only-ready> Ready only</label>
      ${drafts.length?'<label><input type="checkbox" data-drafts> Re-sort drafts</label>':""}
      ${button("Auto-sort deliveries","sort","","primary")}
    </div>
    <p class="sub">Sort selected tickets or leave unchecked for all unassigned stops with addresses. Driving time uses Google Routes and may incur charges.</p>
    <details><summary>Routing details and limits</summary>
      <p>Driving estimates start and finish at this store and support up to 24 destinations. Without road estimates, lists use ZIP and street. Matching addresses stay together.</p>
      <div class="bar"><label>Warn above tickets per vehicle <input data-cap type="number" min="1" placeholder="Optional"></label>
      <label>Warn above minutes per run <input data-limit type="number" min="1" placeholder="Optional"></label></div>
    </details>
    <div class="bar"><label>Find <input type="search" data-filter placeholder="Ticket, area, route or driver"></label>
      ${button("Select visible unassigned","select")}${button("Clear","clear")}<strong data-count></strong></div>
    ${due.some(x=>!x.address)?'<p class="notice">Tickets missing an address stay on the master list until an address is added.</p>':""}
    <div class="table-scroll"><table class="grid"><thead><tr><th>Include</th><th>Ticket and destination</th><th>Due</th><th>Route and driver</th><th>Status</th></tr></thead>
    <tbody>${data.rows.map(x=>{
      const r=routes.get(x.route);
      return `<tr data-ticket="${x.id}"><td>${plannable(x)?`<input type="checkbox" aria-label="Include ticket ${esc(x.ticket)}" value="${x.id}">`:""}</td>
      <td>${ticket(x,true)}</td>
      <td>${x.day && x.day<day && !x.done?"Overdue · ":""}${x.day && x.day!==day ? button(x.day,"day",x.day) : esc(x.day)} ${esc(timing(x))}
        ${!x.route && !x.done && x.day===day ? button("Set timing","window",x.id) : ""}</td>
      <td>${esc(r?.name || (x.route_day ? "Route on "+x.route_day : "—"))} ${esc(r?.driver_name || data.drivers.find(d=>d.id===x.legacy_driver)?.name)}
      ${sharedLists.length && !x.done && x.day===day && x.address && (!x.route || r?.state==="shared" && r.day===day) ?
        `<div class="bar"><select data-list-for="${x.id}" aria-label="Driver list for ticket ${esc(x.ticket)}">
        <option value="">Master list only</option>${sharedLists.map(list=>`<option value="${list.id}" ${list.id===x.route?"selected":""}>${esc(list.name)}</option>`).join("")}</select>
        ${button("Apply","move_to_list",x.id)}</div>` : ""}</td>
      <td>${esc(label(x))} ${readyButton(x)}</td></tr>`;
    }).join("")}${paper.map(x=>`<tr data-paper-stop><td></td><td>${paperLabel(x)}</td>
      <td>${esc(day)} ${esc(x.scheduled_time || "")}</td><td>${esc(x.delivered_by || "Master list")}</td>
      <td>${paperStatus(x)}</td></tr>`).join("")}</tbody></table></div>
    ${data.rows.length || paper.length?"":"<p>No deliveries for this date.</p>"}
    <details data-manual><summary>Build, split or combine lists manually</summary><div class="bar"><label>Move selected to <select data-target><option value="">New draft route</option>
      ${drafts.map(r=>`<option value="${r.id}">${esc(r.name)}</option>`).join("")}</select></label>
      <label>Route name <input maxlength="70" data-name value="Route ${data.routes.length+1}"></label>
      ${button("Save route","save","","primary")}</div>
    </details></section>
    <h2 data-lists>Delivery lists</h2><div class="dispatch-routes">${active.map(routeCard).join("") || "<p>No active routes.</p>"}</div>
    <details><summary>Closed routes</summary>${data.routes.filter(r=>r.state==="closed" && r.items.length).map(routeCard).join("")}</details>
    ${activeStaff.admin ? `<details><summary>Driver access at this location</summary>
      <p>${data.strict?"Drivers see their routes and existing individual assignments.":"Drivers can also complete unlisted tickets through the original shared log."} Named driver lists are shared with drivers at this store.</p>
      ${button(data.strict?"Allow shared unlisted deliveries":"Require routes for unassigned deliveries","strict")}</details>`:""}
    <dialog class="proposal-email-dialog" data-preview aria-label="Delivery planning"></dialog>`;
  const fields=["number","depart","cap","limit","method","filter"];
  for(const key of fields) if(previous[key]!=null) find("[data-"+key+"]").value=previous[key];
  find("[data-only-ready]").checked=Boolean(previous.onlyReady);
  find("[data-manual]").open=Boolean(previous.manual);
  const boxes=()=>all("[data-ticket] input");
  const selected=()=>boxes().filter(b=>b.checked).map(b=>Number(b.value));
  const count=()=>{find("[data-count]").textContent=selected().length+" selected";};
  target.onchange=count;
  find("[data-filter]").oninput=e=>{
    for(const tr of all("[data-ticket], [data-paper-stop]")) tr.hidden=!tr.textContent.toLowerCase().includes(e.target.value.toLowerCase().trim());
  };
  find("[data-filter]").dispatchEvent(new Event("input"));
  for(const box of boxes()) box.checked=previous.ids?.includes(Number(box.value)) || false;
  count();
  const refresh = async (keep=false,scroll=false) => {
    const settings=Object.fromEntries(fields.map(key=>[key,find("[data-"+key+"]").value]));
    await renderStoreList(panel,day,shop,{...settings,onlyReady:find("[data-only-ready]").checked,
      manual:find("[data-manual]").open,locationsOpen:find("[data-driver-locations]")?.open, mappedDriver,ids:keep?selected():[]});
    if(scroll) panel.querySelector("[data-lists]")?.scrollIntoView({block:"start"});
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
      if(action==="refresh") return await refresh(true);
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
      if(action==="day"){delState.date=b.dataset.id;return renderDeliveries();}
      if(action==="master-print"){
        const sheet=document.createElement("section");
        sheet.dataset.printContext=data.origin || "";
        sheet.innerHTML=data.rows.map(x=>`<section>${ticket(x)} ${esc(x.day)} ${esc(timing(x))} · ${esc(routes.get(x.route)?.name || label(x))}</section>`).join("");
        sheet.insertAdjacentHTML("beforeend",paper.map(x=>`<section>${paperLabel(x)} ${esc(x.scheduled_time || "")} · ${paperStatus(x)}</section>`).join(""));
        return terminalPrint.report(sheet,shop.name+" · Master Delivery List · "+day);
      }
      if(action==="print"){
        const sheet=document.createElement("section");
        sheet.dataset.printContext=[shop.name,data.origin,r.day,r.driver_name,names[r.state]].filter(Boolean).join(" · ");
        sheet.innerHTML=manifest(r,false);
        return terminalPrint.report(sheet,r.name);
      }
      if(action==="map"){
        await openRouteMap(()=>request({action:"map",route:r.id}),shop.name+" · "+r.name);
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
      if(action==="sort"){
        const onlyReady=find("[data-only-ready]").checked;
        const includeDrafts=find("[data-drafts]")?.checked;
        const choices=data.rows.filter(x=>plannable(x) && (!onlyReady || x.ready) &&
          (ids.length ? ids.includes(x.id) : (!x.route || includeDrafts) && !x.legacy_driver)).map(x=>x.id);
        if(!choices.length) throw Error("No matching deliveries to sort. Check the date, addresses and Ready only setting.");
        find("[data-update]").textContent="Preparing routes…";
        const result=await request({action:"suggest",ids:choices,count:Number(find("[data-number]").value),depart:find("[data-depart]").value,roads:find("[data-method]").value==="roads"});
        find("[data-update]").textContent="";
        plans=result.plans;
        preview.innerHTML=`<h2>${esc(shop.name)} · Suggested lists</h2><p>${esc(result.note)}</p>
          ${choices.some(id=>rows.get(id).route)?"<p>Saving moves the listed tickets out of their current drafts.</p>":""}
          ${choices.some(id=>!rows.get(id).ready)?"<p>Red tickets can stay in drafts. Mark them ready or move them before release.</p>":""}`+plans.map((p,i)=>`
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
      if(action==="create_list"){
        await request({action,name:find("[data-list-name]").value});
      } else if(action==="move_to_list"){
        await request({action,id,route:Number(find('[data-list-for="'+id+'"]').value)||null});
      } else if(action==="ready"){await request({action,id});}
      else if(action==="save-window"){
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
      if(target.isConnected) await refresh(["ready","refresh","save-window"].includes(action),
        ["accept","save","publish","assign","withdraw","release","up","down"].includes(action));
    } catch(error){
      if(preview.open) preview.querySelector('[role="alert"]').textContent=error.message;
      else {find("[data-update]").textContent=error.message;toast(error.message,false);}
    } finally {busy=false;b.disabled=false;}
  };
  // Use the existing administrator-only sharing feed. Never include coordinates
  // in printable manifests or send them to a map provider until the owner clicks.
  const locations = find("[data-driver-locations]");
  let positionTimer, loadingPositions = false, mappedDriver = previous.mappedDriver;
  function updateMap(driver) {
    const panel = find("[data-driver-map]");
    const frame = panel.querySelector("iframe");
    panel.hidden = driver?.latitude == null;
    if (panel.hidden) {
      frame.removeAttribute("src");
      return;
    }
    const coords = driver.latitude + "," + driver.longitude;
    const src = "https://www.google.com/maps?q=" + encodeURIComponent(coords) + "&z=19&output=embed";
    panel.querySelector("[data-map-caption]").textContent = driver.name + " · " +
      (driver.sharing ? "Live location" : "Last known location") + " · " + dateTimeLabel(driver.recorded_at,true);
    if (frame.getAttribute("src") !== src) frame.src = src;
  }
  function positionLink(driver) {
    const link = document.createElement("a");
    link.href = "https://www.google.com/maps?q=" + encodeURIComponent(driver.latitude + "," + driver.longitude) + "&z=19";
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = (driver.sharing ? "Driver sharing now" : "Last known driver location") + " · " + dateTimeLabel(driver.recorded_at,true);
    return link;
  }
  async function positions() {
    if (!target.isConnected || !locations || loadingPositions) return;
    clearTimeout(positionTimer);
    loadingPositions = true;
    try {
      if (document.hidden || panel.hidden || (!locations.open && !active.some(r=>r.driver))) return;
      const current = await jget("/api/admin/delivery-log");
      if (!target.isConnected) return;
      const drivers = new Map(current.drivers.map(driver=>[driver.id,driver]));
      if (locations.open) {
        const list = document.createElement("ul");
        for (const member of [...data.drivers].sort((a,b)=>Number(!!drivers.get(b.id)?.sharing)-Number(!!drivers.get(a.id)?.sharing))) {
          const driver = drivers.get(member.id);
          const item = document.createElement("li");
          item.append(member.name + " · ", driver?.latitude != null ? positionLink(driver) : "No location reported");
          if (driver?.latitude != null) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "secondary";
            button.textContent = "Show on map";
            button.setAttribute("aria-label", "Show " + member.name + " on map");
            button.onclick = () => { mappedDriver = driver.id; updateMap(driver); };
            item.append(" ", button);
          }
          list.append(item);
        }
        updateMap(data.drivers.some(member=>member.id===mappedDriver) ? drivers.get(mappedDriver) : null);
        find("[data-sharing-drivers]").replaceChildren(list.childElementCount ? list : "No drivers at this store.");
      }
      for (const card of all("[data-route]")) {
        const route = routes.get(Number(card.dataset.route));
        const slot = card.querySelector("[data-driver-position]");
        const driver = drivers.get(route.driver);
        slot.replaceChildren();
        if (route.state !== "closed" && driver?.latitude != null) slot.append(positionLink(driver));
      }
    } catch {
      updateMap(null);
      find("[data-sharing-drivers]").textContent = "Driver locations unavailable. Retrying…";
      for (const slot of all("[data-driver-position]")) slot.replaceChildren();
    } finally {
      loadingPositions = false;
      if (target.isConnected) positionTimer = setTimeout(positions,20000);
    }
  }
  if (locations) {
    locations.ontoggle = positions;
    positions();
  }
  async function poll(){
    if(!target.isConnected) return;
    try {
      if(!panel.hidden && !document.hidden && !busy && !preview.open && (await read()).revision!==data.revision && target.isConnected){
        find("[data-update]").textContent="Deliveries changed. Refresh for the latest list.";
        if(!target.matches(":focus-within") && !busy && !preview.open && !find("[data-manual]").open)
          return refresh(true);
      }
    } catch {if(target.isConnected) find("[data-update]").textContent="Updates paused. Refresh to reconnect.";}
    if(target.isConnected) setTimeout(poll,20000);
  }
  setTimeout(poll,20000);
}

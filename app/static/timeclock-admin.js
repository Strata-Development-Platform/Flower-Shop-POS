"use strict";

// Display hours and minutes. Calculations and exports keep the original seconds.
function clockDuration(seconds) {
  if (seconds == null) return "—";
  const pad = value => String(value).padStart(2,"0");
  return Math.floor(seconds / 3600) + ":" + pad(Math.floor(seconds / 60) % 60) +
    (seconds % 60 ? ":" + pad(seconds % 60) : "");
}

function weeklySheet(data) {
  const {rows,days} = data.week_grid;
  const cards = new Map(data.cards.map(card => [card.id,card]));
  const periods = new Map(data.week_totals.map(row => [row.worker,row.pay_periods]));
  const bounds = p => p.start_day + " – " + p.end_day;
  const ranges = new Set(data.week_totals.map(row => row.pay_periods.map(bounds).join(", ")));
  const common = ranges.size === 1 && data.week_totals[0].pay_periods.length === 1;
  const dayCell = (row,cell,index) => {
    const day = days[index], shifts = cell.shifts.map(s => cards.get(s.id));
    const corrected = shifts.some(s => s.corrected);
    const issues = [...new Set(shifts.flatMap(s => s.issues))];
    const pending = data.corrections.some(c => c.worker === row.worker && c.started < day.end && c.ended > day.start);
    if (pending && !issues.length) issues.push("Review");
    const locked = shifts.some(s => s.locked) || periods.get(row.worker).some(p =>
      p.locked && p.start_day <= day.date && day.date <= p.end_day);
    const value = shifts.length ? clockDuration(cell.paid) : "—";
    const note = issues.length ? issues.join(", ") : locked && shifts.length ? "Locked" : "";
    // For overnight shifts mark the day of each punch, not every day the shift spans.
    const punches = data.can_manage ? cell.shifts.flatMap((slice, i) => {
      const stamps = shifts[i].punch_locations;
      return [!slice.continued && stamps?.in, !slice.continues && stamps?.out].filter(Boolean)
        .map(stamp => ({id:slice.id, stamp}));
    }) : [];
    const offsite = punches.some(p => p.stamp.off_site_meters);
    const badge = punches.length ? clockLocationButton(punches.map(p=>p.id), offsite, row.name + " " + day.label) : "";
    const text = value + (corrected ? "*" : "") + (note ? '<small>'+esc(note)+'</small>' : "");
    const description = [row.name,day.label,value,corrected ? "Corrected" : "",note].join(" ");
    const editable = data.can_manage && !locked && day.date <= data.today;
    const attr = shifts.length === 1 ? `data-time-edit="${shifts[0].id}"` :
      `data-time-day="${day.date}" data-worker="${row.worker}"`;
    return `<td class="${corrected ? "clock-corrected" : ""} ${issues.length ? "clock-issue" : ""} ${badge ? "clock-mobile" : ""}">
      ${editable ? `<button type="button" class="clock-day" aria-label="${esc(description)}"
        ${shifts.length > 1 ? 'data-multiple="'+shifts.map(s=>s.id).join(",")+'"' : attr}>${text}</button>` : text}${badge}</td>`;
  };
  const sum = get => clockDuration(rows.reduce((total,row) => total + get(row),0));
  const current = data.from === data.current_week;
  return `<div class="bar week-navigation">
    ${timeRangeArrows({start_day:data.from, end_day:data.through, previous:data.previous_week, next:data.next_week})}
    <button type="button" class="secondary" data-time-week="${esc(data.current_week)}" ${current ? "disabled" : ""}>This week</button>
    ${common ? `<span class="sub">Pay period · ${esc([...ranges][0])}</span>` : ""}
    </div>
    ${rows.length ? `<div class="clock-scroll" tabindex="0" role="region" aria-label="Paid hours">
      <table class="clock-week"><thead><tr><th>Employee</th>${days.map(day =>
        `<th>${esc(day.label.slice(0,3))} ${Number(day.date.slice(-2))}</th>`).join("")}
        <th>Week</th><th>Pay period</th></tr></thead>
        <tbody>${rows.map(row=>`<tr><th scope="row">${esc(row.name)}</th>
          ${row.cells.map((cell,index)=>dayCell(row,cell,index)).join("")}
          <td>${clockDuration(row.paid)}</td><td>${periods.get(row.worker).map(p=>
          `<div>${common?"":`<small>${esc(bounds(p))}</small>`}${clockDuration(p.paid)}</div>`).join("") || "Not set"}</td></tr>`).join("")}
        </tbody>
        <tfoot><tr><th>Team total</th>${days.map((day,i)=>`<td>${sum(row=>row.cells[i].paid)}</td>`).join("")}
        <td>${sum(row=>row.paid)}</td><td>${common ? sum(row=>periods.get(row.worker)[0].paid) : "—"}</td></tr></tfoot>
      </table></div>` : '<p>No employees in this view. Check filters or add an employee.</p>'}
    <p class="sub">Paid hours and minutes · ${esc(data.zone)} · <strong class="clock-corrected">* Corrected</strong>
      ${data.can_manage ? " · Select a day to add or edit time." : ""}
      ${data.can_manage && data.cards.some(c=>c.punch_locations?.in || c.punch_locations?.out) ?
        " Select Mobile or Off-site to view the address and GPS." : ""}</p>`;
}

function timeclockEmployees(root, data, refresh) {
  const today = businessDay();
  const staff = new Map(data.staff.map(s => [s.id,s]));
  const profiles = new Map(data.profiles.map(p => [p.worker,p]));
  const defaultRate = id => data.rates.find(r => r.worker === id && r.unit === "hour" &&
    !r.job && !r.location && r.starts <= today && (!r.ends || r.ends >= today));
  const list = data.staff.filter(s => profiles.has(s.id));
  const editable = s => !data.reserved.includes(s.id) && (s.company_role !== "owner" && s.company_role !== "admin" ||
    activeStaff.owner || s.id === activeStaff.staff_id);
  const available = data.staff.filter(s=>s.active && !profiles.has(s.id) && editable(s));
  const rows = group => timeTable(["Employee","Login","Locations","Schedule","Rate","Actions"],group.map(s=>{
    const p = profiles.get(s.id), rate = defaultRate(s.id);
    const overrides = data.rates.some(r=>r.worker===s.id && (r.job || r.location));
    return [esc(s.name),esc(s.username),esc(s.clock_locations.map(l=>l.name).join(", ") || "—"),
      esc(data.schedules.find(v=>v.id===p.schedule)?.name || "—"),
      esc(p.basis !== "hourly" ? timeBasis[p.basis] : rate ? financeMoney(Number(rate.amount),rate.currency)+"/hr" :
        overrides ? "By job or location" : "Missing rate"),
      `<div class="bar">${editable(s) ? `<button class="secondary" data-edit-person="${s.id}">${p.enabled && s.active ? "Edit" : "Reactivate"}</button>
        ${p.enabled && s.active ? `<button class="secondary danger" data-remove-person="${s.id}">Delete</button>` : ""}` : "Protected"}
        <button class="secondary" data-pay-settings="${s.id}">Details</button></div>`];
  }),"No timeclock employees.");
  const enabled = s => s.active && profiles.get(s.id).enabled;
  const inactive = list.filter(s=>!enabled(s));
  root.innerHTML = timePanel("Employees", `<div class="bar">
    ${data.schedules.length ? `<button id="clock-add-person">Add employee</button>
      ${available.length ? `<select aria-label="Existing POS staff" id="clock-link-person">${timeOption("","Choose existing staff")}${timeOptions(available)}</select>
        <button class="secondary" id="clock-link">Link staff</button>` : ""}` :
      '<button id="clock-setup">Create a pay schedule first</button>'}
    </div>${rows(list.filter(enabled))}
    ${inactive.length ? `<details><summary>Inactive employees (${inactive.length})</summary>${rows(inactive)}</details>` : ""}`);
  root.querySelector("#clock-setup")?.addEventListener("click",()=>{ timeDashboardSection="settings"; refresh(); });
  const open = person => employeeEditor(data, person, profiles.get(person?.id), defaultRate(person?.id), refresh);
  root.querySelector("#clock-add-person")?.addEventListener("click",()=>open(null));
  root.querySelector("#clock-link")?.addEventListener("click",()=>{
    const s = staff.get(Number(root.querySelector("#clock-link-person").value));
    if (s) open(s); else toast("Choose existing staff first.",false);
  });
  for (const button of root.querySelectorAll("[data-edit-person]")) button.onclick=()=>open(staff.get(+button.dataset.editPerson));
  for (const button of root.querySelectorAll("[data-pay-settings]")) button.onclick=()=>{
    selectedTimeWorker = +button.dataset.paySettings;
    timeDashboardSection = "workers";
    refresh();
  };
  for (const button of root.querySelectorAll("[data-remove-person]")) button.onclick=async()=>{
    const person = staff.get(+button.dataset.removePerson);
    if (!confirm("Remove timeclock access for "+person.name+"? Unused timeclock-only logins will be deleted. Existing hours, payroll history and other POS access will be kept.")) return;
    button.disabled = true;
    try {
      const result = await timeApi("remove_employee",{worker:person.id});
      await refresh();
      toast(result.archived ? "Timeclock access removed. History retained." : "Timeclock user deleted.",true);
    } catch(error){ toast(error.message,false); }
    finally {button.disabled=false;}
  };
}

function employeeEditor(data, person, profile, rate, refresh) {
  const dedicated = !person || person.clock_only;
  const needsPassword = !person || !person.active || (data.reserved.length && !person.app_configured);
  const locations = data.locations.filter(l=>l.active);
  const hourly = !profile || profile.basis === "hourly";
  const dialog = document.createElement("dialog");
  dialog.className = "timeclock-entry";
  dialog.innerHTML = `<h2>${!person ? "Add employee" : profile ? "Edit employee" : "Link staff"}</h2>
    <form class="timeclock-fields">
    ${dedicated ? `<label>Employee name<input maxlength="100" name="name" value="${esc(person?.name || "")}" required></label>
      <label>Username<input name="username" value="${esc(person?.username || "")}" minlength="2" maxlength="100" required autocomplete="off"></label>` :
      `<p><strong>${esc(person.name)}</strong> · ${esc(person.username)}<br>Other POS roles and login stay the same.</p>`}
    <label>${needsPassword ? "Timeclock password" : "New timeclock password (optional)"}
      <input name="password" type="password" minlength="8" maxlength="256" autocomplete="new-password" ${needsPassword ? "required" : ""}></label>
    ${!dedicated && !needsPassword && !person.app_configured && !person.must_change_password ?
      '<small>Leave this field empty to use the existing POS password in the Timeclock app.</small>' : ""}
    <label>Pay schedule<select name="schedule" required>${timeOptions(data.schedules,profile?.schedule)}</select></label>
    <fieldset><legend>Clock locations</legend>${locations.map(l=>`<label><span>
      <input type="checkbox" name="locations" value="${l.id}" ${person?.clock_locations.some(row=>row.id===l.id) ||
        (!person?.clock_locations.length && (l.id===activeStaff.location || locations.length===1)) ? "checked" : ""}>
      ${esc(l.name)}</span></label>`).join("")}</fieldset>
    ${hourly ? `<label>Hourly rate<input name="amount" type="number" min="0" step="0.0001" value="${esc(rate?.amount || "")}"
      ${!profile ? "required" : ""}></label>
    <label>Rate effective date<input name="starts" type="date" value="${esc(businessDay())}" required></label>
    ${profile?.relationship !== "contractor" ? `<label>Overtime eligibility<select name="overtime_eligible" required>
      ${timeMapOptions({"-1":"Needs review",1:"Eligible",0:"Exempt or not applicable"},person?.overtime_eligible ?? -1)}</select></label>` : ""}` : ""}
    <p role="alert" class="clock-corrected"></p>
    <div class="bar"><button type="submit">Save employee</button><button type="button" class="secondary">Cancel</button></div></form>`;
  document.body.append(dialog);
  dialog.onclose=()=>dialog.remove();
  dialog.querySelector("[type=button]").onclick=()=>dialog.close();
  const form = dialog.querySelector("form");
  form.onsubmit=async event=>{
    event.preventDefault();
    const fields = new FormData(form);
    const values = {...Object.fromEntries(fields),worker:person?.id,locations:fields.getAll("locations").map(Number),
      schedule:Number(fields.get("schedule"))};
    if (fields.has("overtime_eligible")) values.overtime_eligible=Number(values.overtime_eligible);
    if (rate && Number(rate.amount)===Number(values.amount)) delete values.amount;
    const save = form.querySelector("[type=submit]");
    save.disabled=true;
    try {
      await timeApi("employee",values);
      dialog.close();
      await refresh();
      toast("Employee saved.", true);
    } catch(error) {form.querySelector("[role=alert]").textContent=error.message;}
    finally {save.disabled=false;}
  };
  dialog.showModal();
}

// A pin is optional and only supplies an address for a nearby GPS fix.
// It never permits an unlocated punch or restricts off-site work.
function timeclockPins(root, data, refresh) {
  if (data.reserved.length || !data.branches.length) return;
  root.insertAdjacentHTML("beforeend",timePanel("Mobile timeclock addresses",`
    <p>Save the GPS coordinates of each shop to recognize punches within 50 meters of it.
      Employees can still clock in and out away from the shop.</p>
    <p class="sub">${data.address_lookup ? "Geocodio is connected for other addresses." :
      "For other addresses, the POS host can enable Geocodio. Until then, off-site punches show a GPS reading."}</p>
    <form class="timeclock-form" id="clock-pin">
      <label>Shop<select name="location">${timeOptions(data.branches,activeStaff.location)}</select></label>
      <strong data-address></strong>
      <label>Latitude<input name="latitude" type="number" min="-90" max="90" step="any" required></label>
      <label>Longitude<input name="longitude" type="number" min="-180" max="180" step="any" required></label>
      <button type="button" class="secondary" data-locate>Use this device’s location</button>
      <button type="submit">Save shop coordinates</button>
      <button type="button" class="secondary" data-remove>Remove coordinates</button>
      <span role="status"></span>
    </form>`));
  const form = root.querySelector("#clock-pin"), fields=form.elements;
  const selected = () => data.branches.find(b=>b.id===Number(fields.location.value));
  const status=form.querySelector("[role=status]"), locate=form.querySelector("[data-locate]");
  const remove=form.querySelector("[data-remove]");
  fields.location.onchange=()=>{
    const {address,timeclock_pin:pin}=selected();
    form.querySelector("[data-address]").textContent=address || "Add an address in Staff & locations first.";
    const current = pin?.address===address;
    fields.latitude.value=current ? pin.latitude : "";
    fields.longitude.value=current ? pin.longitude : "";
    locate.disabled=form.querySelector("[type=submit]").disabled=!address;
    remove.hidden=!pin;
    status.textContent=pin && !current ? "Address changed. Save new coordinates." : "";
  };
  fields.location.onchange();
  locate.onclick=()=>{
    if (!navigator.geolocation) {status.textContent="Enter coordinates manually on this device."; return;}
    const shop=selected();
    status.textContent="Getting location…";
    navigator.geolocation.getCurrentPosition(({coords})=>{
      if (shop!==selected() || !form.isConnected) return;
      fields.latitude.value=coords.latitude.toFixed(7);
      fields.longitude.value=coords.longitude.toFixed(7);
      status.textContent="Accuracy ±"+Math.ceil(coords.accuracy)+" m. Verify the coordinates before saving.";
    },()=>{status.textContent="Unable to locate this device. Enter the coordinates manually.";},
    {enableHighAccuracy:true,timeout:15000,maximumAge:0});
  };
  async function save(clear) {
    const shop=selected();
    try {
      await timeApi("pin",{location:shop.id,address:shop.address,remove:clear,
        latitude:fields.latitude.valueAsNumber,longitude:fields.longitude.valueAsNumber});
      await refresh();
      toast(clear ? "Shop coordinates removed." : "Shop coordinates saved.",true);
    } catch(error) {status.textContent=error.message;}
  }
  remove.onclick=()=>{if(confirm("Remove the coordinates for "+selected().name+"?")) save(true);};
  form.onsubmit=event=>{event.preventDefault();save(false);};
}

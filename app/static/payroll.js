"use strict";

let payrollQuery = {due:1};
let payrollView = "overview";
let payrollLoad = 0;
const payrollStates = {open:"Open",ready:"Ready for approval",approved:"Approved",submitted:"Submitted",paid:"Paid",
  returned:"Returned for correction",rejected:"Rejected by provider",voided:"Voided",legacy:"Legacy hours export"};
const payrollDate = period => period ? `${dateLabel(period.start_day, "short")} – ${dateLabel(period.end_day, "short")}` : "";
const payrollAmount = (amount, currency) => amount == null ? "Incomplete estimate" : financeMoney(amount / 100,currency);
const payrollStatus = row => [...row.flags, ...row.warnings, ...row.cards.flatMap(card => card.flags)];
const payrollDetails = (worker, currency) => `
  ${timeTable(["Location","Start","End","Paid hours","Review"],worker.cards.map(card => [
    esc(card.location),esc(timeLocal(card.started,card.display_zone)),esc(timeLocal(card.ended,card.display_zone)),timeHours(card.paid),
    esc(card.flags.join(", ") || "Approved"),
  ]),"No timecards.")}
  ${worker.cards.map(card => card.segments.map(part => part.rate == null ? "" :
    `<p class="sub">${esc(timeLocal(part.start,card.display_zone))} · ${esc(financeMoney(Number(part.rate),currency))} · ${esc(part.unit)}</p>`).join("")).join("")}
  ${worker.lines.map(line => `<p>${esc(line.code)} · ${esc(timeHours(line.seconds))} ·
    ${esc(payrollAmount(line.cents,currency))} · ${esc(line.reason)}</p>`).join("")}`;

function payrollOverview(data) {
  const {captured,run,admin,can,period,schedule,payments,demo} = data;
  const {workers,totals} = captured;
  const status = run?.status || (period.closed ? "legacy" : "open");
  const editable = ["open","ready","returned"].includes(status);
  const ended = period.end_day < data.today;
  const manual = status === "approved" && admin && !run.hours_only && !run.adjustment_of;
  const due = workers.filter(w=>w.gross > 0 && !payments[w.worker]);
  const flags = workers.some(w=>w.flags.length || w.cards.some(c=>c.flags.length)) || captured.pending_corrections;
  const warnings = workers.some(w=>w.warnings.length);
  const money = cents => esc(payrollAmount(cents,schedule.currency));
  const table = (group,title,total) => {
    const entries = workers.filter(w=>w.relationship===group);
    if (!entries.length) return "";
    const sum = key => entries.some(w=>w[key]==null) ? "—" : clockDuration(entries.reduce((n,w)=>n+w[key],0));
    const rows = entries.map(w=>{
      const rates = [...new Set(w.cards.flatMap(card=>card.segments.filter(s=>s.unit==="hour").map(s=>Number(s.rate))))];
      if (!rates.length && w.hourly_rate != null) rates.push(Number(w.hourly_rate));
      const rate = rates.length ? rates.map(v=>esc(financeMoney(v,schedule.currency))).join(" / ") : "—";
      const date = payments[w.worker] || (status==="paid" ? run.paid_on : null);
      const statusText = date ? (w.gross===0 ? "No pay due" : "Paid · "+esc(dateLabel(date,"short"))) :
        status==="approved" && w.gross!==0 ? "Awaiting payment" : esc([...new Set(payrollStatus(w))].join(" · ") || payrollStates[status]);
      const gross = w.gross==null && w.known_cents ? money(w.known_cents)+" (partial)" : money(w.gross);
      return [`<details><summary>${esc(w.name)}</summary>${payrollDetails(w,schedule.currency)}</details>`,
        clockDuration(w.regular),clockDuration(w.overtime),`<strong>${clockDuration(w.paid)}</strong>`,rate,
        `<strong>${gross}</strong>`,`${statusText}
          ${editable && w.flags.includes("Confirm zero hours") && can.payroll_prepare ?
            `<button class="secondary" data-payroll-zero="${w.worker}">Confirm zero hours</button>` : ""}
          ${editable && mayOpen("timeclock-dashboard") && w.cards.some(c=>c.flags.length) ?
            `<button type="button" class="secondary" data-payroll-time="${w.worker}">Review shifts</button>` : ""}
          ${editable && w.warnings.length && admin ? `<button class="secondary" data-fix-pay="${w.worker}">Pay settings</button>` : ""}`];
    });
    rows.push(["Total",sum("regular"),sum("overtime"),sum("paid"),"",money(total),""]);
    return timePanel(title,timeTable([group==="employee" ? "Employee" : "Contractor","Regular","Overtime","Total hours","Rate / hr","Gross pay","Status"],rows,""));
  };
  const controls = [];
  if (!data.location && editable && !run?.adjustment_of) {
    if (!ended) controls.push("This period is still in progress. Review hours now and process payroll after it ends.");
    if (captured.pending_corrections) controls.push(`${captured.pending_corrections} pending corrections`);
    if (admin && workers.some(w=>w.cards.some(c=>c.flags.length===1 && c.flags[0]==="Timecard needs approval")))
      controls.push('<button id="approve-period-hours">Approve completed shifts</button>');
    if (warnings) controls.push("Review rates and overtime in pay settings. Partial amounts exclude unresolved items.");
    if (!flags && !warnings && ended && workers.length) {
      if (status==="ready" && !data.changed && can.payroll_approve) controls.push(payrollForm("approve","Approve payroll"));
      if (can.payroll_prepare && (status!=="ready" || data.changed))
        controls.push(payrollForm("prepare",status==="ready" ? "Refresh review" : "Prepare payroll"));
    }
  }
  if (mayOpen("timeclock-dashboard") && editable)
    controls.push('<button class="secondary" data-payroll-time>Review shifts</button>');
  if (manual) controls.push(payrollForm("mark_paid",demo ? "Record sample payment" : "Record payment",`
    <label>Paid to<select name="worker">${timeOption("",due.length ? "Everyone remaining" : "No pay due")}
       ${timeOptions(due,null,"worker")}</select></label>
    <label>Pay date<input type="date" name="paid_on" min="${period.end_day}" max="${data.today}" value="${data.today}" required></label>
    <label><span><input type="checkbox" name="confirmed" required> ${demo ? "Simulate payment" : due.length ? "I confirm payment was made" : "I confirm no payment is due"}</span></label>`));
  if (admin && !period.closed && status==="paid" && !run.adjustment_of)
    controls.push(payrollForm("close","Close pay period"));
  if (data.location) controls.push("Select all assigned locations to process payroll.");
  if (status==="legacy") controls.push("Historical time export. Payment was not recorded in Payroll.");
  if (run && can.payroll_export && ["approved","submitted","paid"].includes(status))
    controls.push(`<a class="btn secondary" href="/api/payroll?download=${run.id}&amp;kind=employees">Employee CSV</a>`);
  controls.push('<button class="secondary" id="print-payroll">Print summary</button>');
  return `<div class="payroll-summary">
    <p class="payroll-print-scope">${esc(schedule.name)} · ${esc(payrollDate(period))} ·
      ${esc(data.locations.find(l=>l.id===data.location)?.name || "All assigned locations")}</p>
    ${table("employee","Employees",totals.gross)}
    ${table("contractor","Contractors",totals.contractor)}
    ${!workers.length ? "<p>No employees in this period.</p>" : ""}
    <p class="sub">Hours and minutes · Gross amounts before deductions. Recording a payment does not transfer money.</p>
    <div class="bar payroll-actions">${controls.join("")}</div></div>`;
}

function payrollForm(action, label, fields = "") {
  return `<form class="timeclock-form" data-payroll-action="${action}">${fields}<button>${label}</button></form>`;
}

function payrollSettings(data) {
  if (!data.admin) return "";
  const workerOptions = data.workers.map(worker => timeOption(worker.worker,worker.name,employeeContext.worker)).join("");
  return `${employeeProfileTabs(employeeContext.worker,"payroll")}<details class="panel" ${employeeContext.worker ? "open" : ""}><summary>Payroll settings</summary><p class="sub">Employee IDs and overtime eligibility belong to Payroll. Pay basis, schedules, jobs and effective pay rates belong to Time &amp; pay.</p>
    ${payrollForm("configure","Save payroll policy",`
      <label>Employer ID <input name="employer_key" value="${esc(data.policy.employer_key)}" maxlength="80" required></label>
      <label>Overtime policy <select name="overtime">${timeMapOptions({provider:"Calculated by provider",
        standard:"Verified U.S. single-rate 40-hour workweek"},data.policy.overtime)}</select></label>
      <label><input type="checkbox" name="independent" ${data.policy.independent ? "checked" : ""}> Require a separate approver</label>
      <p class="sub">Use the same employer ID for schedules that share a workweek. Confirm these rules with the payroll provider.</p>`)}
    ${data.workers.length ? payrollForm("worker","Save staff payroll settings",`
      <label>Staff <select name="worker">${workerOptions}</select></label>
      <label>Payroll employee ID <input name="external_id" maxlength="80" placeholder="Use POS ID"></label>
      <label>Overtime eligibility <select name="overtime_eligible">${timeMapOptions({"-1":"Needs review",0:"Exempt or not applicable",1:"Eligible"},-1)}</select></label>`) : ""}
  </details>`;
}

function payrollProcess(data) {
  const {can,run,captured,period,schedule} = data;
  const status = run?.status || (period.closed ? "legacy" : "open");
  const note = label => `<label>${label} <textarea name="reason" maxlength="500" required></textarea></label>`;
  const ref = '<label>Provider reference <input name="provider_ref" maxlength="150" required></label>';
  const sources = captured.workers.length ? `<label>Staff <select name="worker">${captured.workers.map(
    worker => timeOption(worker.worker,worker.name)).join("")}</select></label>` : '<label>Staff ID <input name="worker" type="number" min="1" required></label>';
  const editable = ["open","ready","returned"].includes(status) && (!period.closed || run?.adjustment_of);
  const downloads = run && can.payroll_export && ["approved","submitted","paid","rejected","voided"].includes(status) ?
    `<div class="bar"><a class="btn secondary" href="/api/payroll?download=${run.id}&amp;kind=employees">Employee payroll CSV</a>
    <a class="btn secondary" href="/api/payroll?download=${run.id}&amp;kind=contractors">Contractor CSV</a></div>` : "";
  return `${timePanel("Processing",`<p><strong>${payrollStates[status]}</strong>
    ${run?.hours_only ? " · Hours-only handoff" : ""}${run?.provider_ref ? " · " + esc(run.provider_ref) : ""}
    ${run?.paid_on ? " · Paid " + esc(run.paid_on) : ""}</p>
    ${captured.pending_corrections ? `<p>${captured.pending_corrections} time correction requests awaiting review.</p>` : ""}
    ${mayOpen("timeclock-dashboard") ? '<button class="secondary" type="button" data-payroll-time>Review timecards</button>' : ""}
    ${data.discrepancies.length ? "<h3>Closed timecard discrepancies</h3>" + timeTable(["Worker","Start","Reason"], data.discrepancies.map(
      item => [esc(item.name),esc(timeLocal(item.started,item.display_zone)),esc(item.reason)])) : ""}
    ${editable && can.payroll_prepare ? `<details><summary>Add earnings or confirm zero hours</summary>
      ${payrollForm("line","Add entry",`${sources}
        <label>Pay code <input name="code" maxlength="60" list="payroll-codes" required></label>
        <datalist id="payroll-codes"><option value="PTO"><option value="Holiday"><option value="Bonus"><option value="Job fee"><option value="Zero hours"></datalist>
        <label>Hours <input name="hours" type="number" step="0.001"></label>
        <label>Amount <input name="amount" type="number" step="0.01"></label>${note("Reason")}`)}
      ${captured.workers.flatMap(w => w.lines.map(line =>
        `<p>${esc(w.name)} · ${esc(line.code)} · ${esc(payrollAmount(line.cents,schedule.currency))}
        <button type="button" class="secondary" data-payroll-remove="${line.id}">Remove</button></p>`)).join("")}</details>
      ${payrollForm("prepare", status === "ready" ? "Refresh review" : "Prepare for approval")}` : ""}
    ${status === "ready" && !data.changed && can.payroll_approve ? payrollForm("approve","Approve payroll",`
        ${data.demo ? "" : '<label><input type="checkbox" name="hours_only"> Approve an hours-only handoff</label>'}
        <label>Handoff reason <textarea name="reason" maxlength="500"></textarea></label>`) : ""}
    ${["ready","approved"].includes(status) && can.payroll_approve && !Object.keys(data.payments).length ? `<details><summary>Return for correction</summary>
      ${payrollForm("return","Return for correction",note("Reason"))}</details>` : ""}
    ${downloads}
    ${status === "approved" && can.payroll_reconcile && !data.demo && !Object.keys(data.payments).length ? payrollForm("submit","Record submission",ref) : ""}
    ${status === "submitted" && can.payroll_reconcile && !data.demo ? `${payrollForm("paid","Record confirmed payment",`
      <label>Actual payday <input type="date" name="paid_on" required></label>
      <label>Provider gross <input type="number" name="actual" step="0.01"></label>
      <label>Reconciliation note <textarea name="reason" maxlength="500"></textarea></label>
      <label><input type="checkbox" name="confirmed" required> Payment confirmed by provider</label>`)}
      <details><summary>Record provider rejection or void</summary>${payrollForm("reject","Record rejection",note("Provider note"))}
      ${payrollForm("void","Record void",note("Provider note"))}</details>` : ""}
    ${["paid","rejected","voided"].includes(status) && can.payroll_prepare && !data.demo && (period.closed || status!=="paid" || run?.adjustment_of) ? payrollForm("adjustment","Open linked adjustment") : ""}`)}
    ${payrollSettings(data)}`;
}

function payrollHistory(data) {
  const {schedule,run} = data;
  const events = data.events.map(e => {
    const detail = JSON.parse(e.details);
    return [esc(timeLocal(e.happened,data.display_zone)),esc(e.name),esc(e.action.replaceAll("_"," ")),
      esc([detail.reason,detail.kind,detail.paid_on,detail.workers?.map(id=>data.captured.workers.find(w=>w.worker===id)?.name).join(", "),detail.hours_only ? "Hours-only handoff" : ""].filter(Boolean).join(" · "))];
  });
  return timePanel("Payroll history", `<div class="bar"><label>Revision <select id="payroll-run">
    ${timeOption("", "Latest", run?.id ? "" : null)}
    ${data.versions.map(row => timeOption(row.id,`Revision ${row.revision} · ${payrollStates[row.status]}${row.adjustment_of ? " · Adjustment" : ""}`,
      payrollQuery.run)).join("")}</select></label></div>
    ${run?.adjustment_of ? `<p>Adjustment for payroll run ${run.adjustment_of}.</p>` : ""}
    ${run?.paid_on ? `<p>Paid ${esc(run.paid_on)} · ${run.provider_ref ? esc(run.provider_ref) : "Manual payment"}
      ${run.actual_cents == null ? "" : (run.provider_ref ? " · Provider-reported gross " : " · Employee gross ") +
        esc(payrollAmount(run.actual_cents,schedule.currency))}</p>` : ""}
    ${run?.status === "returned" && data.has_exports && data.can.payroll_export ? `<p>Superseded files for reference
      <a href="/api/payroll?download=${run.id}&amp;kind=employees">Employee CSV</a> ·
      <a href="/api/payroll?download=${run.id}&amp;kind=contractors">Contractor CSV</a></p>` : ""}
    ${timeTable(["When","User","Action","Details"],events,"No events in this revision.")}
    ${data.legacy.length ? "<h3>Legacy hours exports</h3>" + data.legacy.map(item =>
      `<p>${esc(item.kind)} · ${esc(timeLocal(item.generated,data.display_zone))}
      ${data.can.payroll_export ? `<a href="/api/payroll?legacy=${item.id}">Download CSV</a>` : ""}</p>`).join("") : ""}`);
}

async function renderPayroll() {
  const revision = ++payrollLoad;
  const data = await jget("/api/payroll?" + new URLSearchParams(payrollQuery));
  if (state.tab !== "payroll" || revision !== payrollLoad) return;
  const root = $("#view");
  if (!data.schedules.length) {
    root.innerHTML = pageHeading("Payroll") + `<p>${data.admin ? "Set up a pay schedule in Timeclock Dashboard." : "No pay schedules are assigned."}</p>`;
    return;
  }
  const {schedule,period,captured,run} = data;
  const titles = {overview:"Summary",process:"Advanced",history:"History"};
  const status = run?.status || (period?.closed ? "legacy" : "open");
  const selected = period?.start_day;
  const dates = data.dates || [];
  if (period && !dates.some(d=>d.start_day===selected)) dates.unshift(period);
  if (period) payrollQuery = {schedule:schedule.id,date:selected,...(run && payrollQuery.run ? {run:run.id} : {}),
    ...(data.location ? {location:data.location} : {})};
  root.innerHTML = pageHeading("Process payroll", data.demo ? "Demo only · Fictional pay and simulated payments" : "",
    mayOpen("timeclock-dashboard") ? '<button class="secondary" id="payroll-week">Weekly timesheet</button>' : "") +
    `<section class="panel payroll-period">
    <div class="bar">
      <label ${data.schedules.length===1?"hidden":""}>Schedule<select id="payroll-schedule">
        ${data.schedules.map(row=>timeOption(row.id,row.name,schedule.id)).join("")}</select></label>
      <label>Pay period<select id="payroll-dates">${!period?timeOption("","Select period"):""}
        ${dates.map(row=>timeOption(row.start_day,payrollDate(row)+(row.closed?" · Locked":""),selected)).join("")}</select></label>
      <label ${data.locations.length<=1 && !data.location?"hidden":""}>Location<select id="payroll-location">
        ${data.full ? timeOption("","All assigned locations",data.location || "") : ""}
        ${timeOptions(data.locations,data.location)}</select></label>
      <strong>${period?.closed && status==="paid" ? "Closed" : esc(payrollStates[status])}
        ${run?.paid_on ? " · Paid "+esc(dateLabel(run.paid_on,"short")) : ""}</strong>
      <details><summary>Find dates</summary><form class="bar" id="payroll-jump">
        <input aria-label="Date in pay period" type="date" name="date" max="${data.today}" value="${esc(selected || "")}" required>
        <button>Go</button></form></details>
    </div>
    ${period ? `<div class="bar payroll-tabs">${Object.entries(titles).map(([key,label])=>
       `<button class="secondary" type="button" data-payroll-view="${key}" aria-pressed="${payrollView===key}">${label}</button>`).join("")}</div>` : "<p>Choose or set up a pay period.</p>"}
    </section>` + (period ? (payrollView==="process" ? payrollProcess(data) :
      payrollView==="history" ? payrollHistory(data) : payrollOverview(data)) : payrollSettings(data));

  bindEmployeeProfileTabs(root);
  const workerForm=root.querySelector('[data-payroll-action="worker"]');
  if(workerForm){
    const fill=()=>{const worker=data.workers.find(row=>String(row.worker)===workerForm.elements.worker.value);workerForm.elements.external_id.value=worker?.external_id||"";workerForm.elements.overtime_eligible.value=String(worker?.overtime_eligible ?? -1);};
    workerForm.elements.worker.onchange=()=>{employeeContext={worker:Number(workerForm.elements.worker.value)};for(const tab of root.querySelectorAll("[data-employee-id]"))tab.dataset.employeeId=String(employeeContext.worker);fill();};fill();
  }
  const reload = () => renderPayroll().catch(error => toast(error.message,false));
  const jump = date => {
    const {run:_,date:ignored,due:ignoredDue,...rest} = payrollQuery;
    payrollQuery = date ? {...rest,date} : rest;
    reload();
  };
  $("#payroll-schedule").onchange = event => { payrollQuery = {schedule:event.target.value,due:1}; reload(); };
  $("#payroll-location").onchange = event => {
    payrollQuery = {schedule:schedule.id, ...(payrollQuery.date ? {date:payrollQuery.date} : {}),
      ...(event.target.value ? {location:event.target.value} : {})};
    reload();
  };
  root.querySelectorAll("[data-payroll-date]").forEach(button => button.onclick = () => jump(button.dataset.payrollDate));
  $("#payroll-jump").onsubmit = event => { event.preventDefault(); jump(event.target.elements.date.value); };
  $("#payroll-dates")?.addEventListener("change",event => jump(event.target.value));
  $("#payroll-run")?.addEventListener("change",event => {
    delete payrollQuery.run;
    if (event.target.value) payrollQuery.run = event.target.value;
    reload();
  });
  root.querySelectorAll("[data-payroll-view]").forEach(button => button.onclick = () => {
    payrollView = button.dataset.payrollView;
    reload();
  });
  for (const button of root.querySelectorAll("[data-payroll-time]")) button.onclick = () => {
    timeFilters = {schedule:schedule.id, from:period.start_day, through:period.end_day, location:data.location || "all"};
    if (button.dataset.payrollTime) timeFilters.worker=button.dataset.payrollTime;
    timeDashboardSection="review";
    show("timeclock-dashboard");
  };
  $("#payroll-week")?.addEventListener("click",()=>{
    timeFilters = {schedule:schedule.id,location:data.location || "all",week:period?.end_day < data.today ? period.end_day : data.today};
    timeDashboardSection="cards";
    show("timeclock-dashboard");
  });
  $("#print-payroll")?.addEventListener("click",()=>window.print());
  $("#approve-period-hours")?.addEventListener("click",async event=>{
    const cards = captured.workers.flatMap(w=>w.cards).filter(c=>c.flags.length===1 && c.flags[0]==="Timecard needs approval")
      .map(c=>({id:c.id,revision:c.revision}));
    if (!confirm("Approve "+cards.length+" complete shifts for "+payrollDate(period)+"? Review any exceptions separately.")) return;
    event.currentTarget.disabled=true;
    try {
      for (let i=0;i<cards.length;i+=200) {
        const result=await timeApi("approve",{cards:cards.slice(i,i+200)});
        if (result.skipped.length) {toast(result.skipped[0].reason,false); break;}
      }
    } catch(error) {toast(error.message,false);}
    finally {reload();}
  });
  for (const button of root.querySelectorAll("[data-fix-pay]")) button.onclick=()=>{
    selectedTimeWorker=Number(button.dataset.fixPay);
    timeDashboardSection="workers";
    show("timeclock-dashboard");
  };
  for (const button of root.querySelectorAll("[data-payroll-zero]")) button.onclick=()=>
    submit("line",{worker:Number(button.dataset.payrollZero),code:"Zero hours",reason:"Confirmed zero hours in payroll review"},button);
  const submit = async (action, fields, button) => {
    button.disabled = true;
    try {
      const saved = await jpost("/api/payroll",{action,schedule:schedule.id,
        ...(period ? {date:period.start_day} : {}),run:run?.id,digest:run?.digest,...fields});
      if (["submit","paid","approve"].includes(action)) payrollView="overview";
      if (action === "return" && !run?.adjustment_of) delete payrollQuery.run;
      else if (saved.run) payrollQuery.run = saved.run;
      await renderPayroll();
    } catch (error) { toast(error.message,false); }
    finally { button.disabled = false; }
  };
  root.querySelectorAll("[data-payroll-remove]").forEach(button => button.onclick = () =>
    submit("remove_line",{line:Number(button.dataset.payrollRemove)},button));
  for (const form of root.querySelectorAll("[data-payroll-action]")) {
    const action = form.dataset.payrollAction;
    if (action === "worker") {
      const fill = () => {
        const selected = data.workers.find(w => w.worker === Number(form.elements.worker.value));
        form.elements.external_id.value = selected?.external_id || "";
        form.elements.overtime_eligible.value = String(selected?.overtime_eligible ?? -1);
      };
      form.elements.worker.onchange = fill;
      fill();
    }
    form.onsubmit = event => {
      event.preventDefault();
      const fields = Object.fromEntries(new FormData(form));
      for (const name of ["worker","overtime_eligible"]) if (name in fields) fields[name] = Number(fields[name]);
      if (action === "configure") fields.independent = form.elements.independent.checked;
      if (action === "approve") {
        fields.hours_only = !!form.elements.hours_only?.checked;
        if (!confirm("Approve payroll and lock the reviewed hours for "+payrollDate(period)+"?")) return;
      }
      if (action === "mark_paid") {
        fields.confirmed = form.elements.confirmed.checked;
        if (!fields.worker) {delete fields.worker; fields.all=true;}
      }
      if (action === "close" && !confirm("Close "+payrollDate(period)+"? Future changes require an adjustment.")) return;
      if (action === "line") {
        fields.seconds = Math.round(Number(fields.hours) * 3600);
        fields.cents = Math.round(Number(fields.amount) * 100);
      }
      if (action === "paid") {
        fields.confirmed = form.elements.confirmed.checked;
        fields.actual_cents = fields.actual === "" ? null : Math.round(Number(fields.actual) * 100);
      }
      submit(action,fields,event.submitter || form.querySelector("button"));
    };
  }
}

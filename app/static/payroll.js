"use strict";

let payrollQuery = {};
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

function payrollTable(workers, schedule) {
  return timeTable(["Staff","Worked hours","Paid hours","Regular","Overtime","Gross","Needs review"], workers.map(worker => [
    `<details><summary>${esc(worker.name)}</summary>${payrollDetails(worker,schedule.currency)}</details>`,
    timeHours(worker.worked),timeHours(worker.paid),worker.regular == null ? "—" : timeHours(worker.regular),
    worker.overtime == null ? "—" : timeHours(worker.overtime),
    esc(payrollAmount(worker.gross,schedule.currency)),esc([...new Set(payrollStatus(worker))].join(" · ") || "—"),
  ]),"No staff or timecards in this period.");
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
    ${status === "ready" && can.payroll_approve ? payrollForm("approve","Approve payroll",`
        <label><input type="checkbox" name="hours_only"> Approve an hours-only handoff</label>
        <label>Handoff reason <textarea name="reason" maxlength="500"></textarea></label>`) : ""}
    ${["ready","approved"].includes(status) && can.payroll_approve ? `<details><summary>Return for correction</summary>
      ${payrollForm("return","Return for correction",note("Reason"))}</details>` : ""}
    ${downloads}
    ${status === "approved" && can.payroll_reconcile ? payrollForm("submit","Record submission",ref) : ""}
    ${status === "submitted" && can.payroll_reconcile ? `${payrollForm("paid","Record confirmed payment",`
      <label>Actual payday <input type="date" name="paid_on" required></label>
      <label>Provider gross <input type="number" name="actual" step="0.01"></label>
      <label>Reconciliation note <textarea name="reason" maxlength="500"></textarea></label>
      <label><input type="checkbox" name="confirmed" required> Payment confirmed by provider</label>`)}
      <details><summary>Record provider rejection or void</summary>${payrollForm("reject","Record rejection",note("Provider note"))}
      ${payrollForm("void","Record void",note("Provider note"))}</details>` : ""}
    ${["paid","rejected","voided"].includes(status) && can.payroll_prepare ? payrollForm("adjustment","Open linked adjustment") : ""}`)}
    ${payrollSettings(data)}`;
}

function payrollHistory(data) {
  const {schedule,run} = data;
  const events = data.events.map(e => {
    const detail = JSON.parse(e.details);
    return [esc(timeLocal(e.happened,data.display_zone)),esc(e.name),esc(e.action.replaceAll("_"," ")),
      esc([detail.reason,detail.kind,detail.hours_only ? "Hours-only handoff" : ""].filter(Boolean).join(" · "))];
  });
  return timePanel("Payroll history", `<div class="bar"><label>Revision <select id="payroll-run">
    ${timeOption("", "Latest", run?.id ? "" : null)}
    ${data.versions.map(row => timeOption(row.id,`Revision ${row.revision} · ${payrollStates[row.status]}${row.adjustment_of ? " · Adjustment" : ""}`,
      payrollQuery.run)).join("")}</select></label></div>
    ${run?.adjustment_of ? `<p>Adjustment for payroll run ${run.adjustment_of}.</p>` : ""}
    ${run?.paid_on ? `<p>Paid ${esc(run.paid_on)} · ${esc(run.provider_ref)}
      ${run.actual_cents == null ? "" : " · Provider-reported gross " + esc(payrollAmount(run.actual_cents,schedule.currency))}</p>` : ""}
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
  const titles = {overview:"Overview",process:"Review & process",history:"History"};
  const counts = captured?.workers.filter(row => payrollStatus(row).length).length ?? 0;
  const status = run?.status || (period?.closed ? "legacy" : "open");
  root.innerHTML = pageHeading("Payroll") + timePanel("Pay period", `
    <div class="bar"><label>Pay schedule <select id="payroll-schedule">
      ${data.schedules.map(row => timeOption(row.id,`${row.employer} · ${row.name}`,schedule.id)).join("")}</select></label>
    <label>Location <select id="payroll-location">
      ${data.full ? timeOption("", "All assigned locations", data.location || "") : ""}
      ${data.locations.map(row => timeOption(row.id,row.name,data.location)).join("")}</select></label>
    <button class="secondary" data-payroll-date="${data.previous || ""}" ${data.previous ? "" : "disabled"}>Previous</button>
    <strong>${esc(payrollDate(period))}</strong>
    <button class="secondary" data-payroll-date="${data.next || ""}" ${data.next ? "" : "disabled"}>Next</button>
    <button class="secondary" data-payroll-date="">Current</button>
    <form class="bar" id="payroll-jump"><label>Jump to date <input type="date" name="date" value="${esc(payrollQuery.date || period?.start_day || "")}" required></label>
      <button class="secondary">Go</button></form>
    ${data.dates?.length ? `<label>Saved periods <select id="payroll-dates">${timeOption("", "Choose period")}${
      data.dates.map(row => timeOption(row.start_day,payrollDate(row),period?.start_day)).join("")}</select></label>` : ""}</div>
    ${period ? `<p>${esc(payrollStates[status])} · Payday ${esc(period.pay_day || "not set")} · As of ${esc(timeLocal(data.now,data.display_zone))}</p>` :
      "<p>No pay period covers the selected date.</p>"}`) + (period ? `
    <div class="bar">${Object.entries(titles).map(([key,label]) =>
      `<button class="secondary" type="button" data-payroll-view="${key}" aria-pressed="${payrollView === key}">${esc(label)}</button>`).join("")}</div>
    ${payrollView === "process" ? payrollProcess(data) : payrollView === "history" ? payrollHistory(data) :
      `${timePanel("Period totals",`<div class="metric-grid">
        ${metric("Staff hours worked",timeHours(captured.totals.worked))}
        ${metric("Paid hours",timeHours(captured.totals.paid))}
        ${metric("Approved paid hours",timeHours(captured.totals.approved))}
        ${metric(run && !["open","ready","returned"].includes(status) && !run.hours_only ? "Approved gross" : "Estimated employee labor cost",
          esc(payrollAmount(captured.totals.gross,schedule.currency)))}
        ${metric("Contractor fees",esc(payrollAmount(captured.totals.contractor,schedule.currency)))}
        ${metric("Staff who need review",counts)}</div>
        ${captured.totals.gross == null ? `<p class="sub">Known employee subtotal ${esc(payrollAmount(captured.totals.known_cents,schedule.currency))}</p>` : ""}
        ${data.location ? "<p class=\"sub\">Location view. Process payroll using the full schedule.</p>" : ""}`)}
       ${timePanel("Employees",`<div class="bar"><label>Staff <select id="payroll-worker-filter">
         ${timeOption("","Everyone")}${captured.workers.filter(w => w.relationship === "employee").map(w=>timeOption(w.worker,w.name)).join("")}</select></label>
         <label>Sort by <select id="payroll-sort">${timeMapOptions({name:"Name",issues:"Needs review",hours:"Paid hours",gross:"Estimated wages"},"name")}</select></label></div>
         <div id="payroll-employee-table"></div>`)}
       ${timePanel("Contractors",payrollTable(captured.workers.filter(w => w.relationship === "contractor"),schedule))}`}`
      : payrollSettings(data));

  bindEmployeeProfileTabs(root);
  const workerForm=root.querySelector('[data-payroll-action="worker"]');
  if(workerForm){
    const fill=()=>{const worker=data.workers.find(row=>String(row.worker)===workerForm.elements.worker.value);workerForm.elements.external_id.value=worker?.external_id||"";workerForm.elements.overtime_eligible.value=String(worker?.overtime_eligible ?? -1);};
    workerForm.elements.worker.onchange=()=>{employeeContext={worker:Number(workerForm.elements.worker.value)};for(const tab of root.querySelectorAll("[data-employee-id]"))tab.dataset.employeeId=String(employeeContext.worker);fill();};fill();
  }
  const reload = () => renderPayroll().catch(error => toast(error.message,false));
  const jump = date => {
    const {run:_,date:ignored,...rest} = payrollQuery;
    payrollQuery = date ? {...rest,date} : rest;
    reload();
  };
  $("#payroll-schedule").onchange = event => { payrollQuery = {schedule:event.target.value}; reload(); };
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
  root.querySelector("[data-payroll-time]")?.addEventListener("click",() => {
    timeFilters = {schedule:schedule.id, from:period.start_day, through:period.end_day, location:data.location || "all"};
    timeDashboardSection="review";
    show("timeclock-dashboard");
  });
  const employeeTable = $("#payroll-employee-table");
  if (employeeTable) {
    const list = () => {
      const worker = Number($("#payroll-worker-filter").value);
      const order = $("#payroll-sort").value;
      const rows = captured.workers.filter(row => row.relationship === "employee" && (!worker || row.worker === worker));
      if (order !== "name") rows.sort((a,b) => order === "issues" ? payrollStatus(b).length - payrollStatus(a).length :
        order === "hours" ? b.paid - a.paid : (b.gross ?? -1) - (a.gross ?? -1));
      employeeTable.innerHTML = payrollTable(rows,schedule);
    };
    $("#payroll-worker-filter").onchange = $("#payroll-sort").onchange = list;
    list();
  }
  const submit = async (action, fields, button) => {
    button.disabled = true;
    try {
      const saved = await jpost("/api/payroll",{action,schedule:schedule.id,
        ...(period ? {date:period.start_day} : {}),run:run?.id,digest:run?.digest,...fields});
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
      if (action === "approve") fields.hours_only = form.elements.hours_only.checked;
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

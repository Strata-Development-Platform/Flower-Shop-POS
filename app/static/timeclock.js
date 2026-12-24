/* Timeclock actions use the verified worker while preserving the POS session. */
"use strict";

const timeActions = {in: "Clock in", out: "Clock out", break_paid: "Start paid break / lunch",
  break_unpaid: "Start unpaid break / lunch", break_end: "End break", transfer: "Transfer active shift", transfer_in: "Transfer in"};
const timeStatuses = {off: "Off the clock", working: "Clocked in", on_break: "On break"};
const timeTypes = {employee: "Employee", contractor: "Independent contractor"};
const timeBasis = {hourly: "Hourly", salary: "Salaried", flat: "Flat job fee"};
const timeFrequencies = {weekly: "Weekly", biweekly: "Every two weeks", semimonthly: "Twice monthly", monthly: "Monthly", custom: "Custom dates"};
const timeDays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const timeApi = (operation, body) => jpost("/api/timeclock/" + operation, body);
const timeRead = (operation, query = {}) => jget("/api/timeclock/" + operation + "?" + new URLSearchParams(query));
function timeLocal(seconds, zone, locale) {
  return seconds == null ? "—" : localTimestamp(seconds * 1000, zone || appTimeZone(), locale || "en-US");
}
const timeHours = seconds => new Intl.NumberFormat(undefined, {maximumFractionDigits:2}).format(seconds / 3600) + " h";
const timeOption = (value, label, selected) => `<option value="${esc(value)}"${String(value) === String(selected) ? " selected" : ""}>${esc(label)}</option>`;
const timeOptions = (rows, selected, value = "id", label = "name") => rows.map(row => timeOption(row[value], row[label], selected)).join("");
const timeMapOptions = (labels, selected) => Object.entries(labels).map(([value, label]) => timeOption(value, label, selected)).join("");
const timeNumber = value => value ? Number(value) : null;
const timeRequestKey = () => globalThis.crypto?.randomUUID?.() || Date.now() + "-" + Math.random().toString(36);
const timePanel = (title, content) => `<section class="panel"><h2>${esc(title)}</h2>${content}</section>`;

function timeRangeArrows(range, unit = "week", attribute = "data-time-week") {
  const arrow = (direction, date, icon) => {
    const label = direction + " " + unit;
    return `<button type="button" class="secondary" ${attribute}="${esc(date || "")}"
      aria-label="${label}" title="${label}" ${date ? "" : "disabled"}>${icon}</button>`;
  };
  return `<span class="time-range-arrows">
    ${arrow("Previous", range.previous, "←")}
    <strong aria-live="polite">${esc(dateLabel(range.start_day, "short"))} – ${esc(dateLabel(range.end_day, "short"))}</strong>
    ${arrow("Next", range.next, "→")}
  </span>`;
}

let openPersonalTimeclock;
function bindTimeclockTerminal() {
  const dialog = $("#timeclock-dialog"), form = $("#timeclock-credentials"), pane = $("#timeclock-actions");
  if (!dialog || !form || !pane) return;
  const feedback = $("#timeclock-feedback"), open = $("#open-timeclock");
  let auth, timer, submitting = false, generation = 0;
  function reset(cancel = false) {
    const previous = auth;
    generation++;
    clearTimeout(timer);
    auth = null;
    form.reset();
    form.hidden = false;
    pane.hidden = true;
    pane.replaceChildren();
    feedback.textContent = "";
    if (cancel && previous) timeApi("cancel", {nonce:previous.nonce}).catch(() => {});
  }
  open.hidden = false;
  open.onclick = () => {
    reset(true);
    dialog.showModal();
    form.elements.username.focus();
  };
  $("#close-timeclock").onclick = () => dialog.close();
  let manualInstall = false;
  $("#install-timeclock-app")?.addEventListener("click", async event => {
    if (location.protocol !== "https:") {
      event.preventDefault();
      feedback.textContent = "Open the shop’s HTTPS address to install the Timeclock app.";
      return;
    }
    // An installed Android POS may capture the /timeclock link itself.
    if (window.timeclockChrome?.appWindow) {
      event.preventDefault();
      reset(true);
      form.hidden = true;
      pane.replaceChildren(window.timeclockChrome.controls());
      pane.hidden = false;
      pane.querySelector("a").focus();
      return;
    }
    // The POS's own beforeinstallprompt belongs to the register, not Timeclock.
    if (manualInstall || typeof navigator.install !== "function") {
      dialog.close();
      return; // Follow the link to Timeclock's own install prompt or menu instructions.
    }
    event.preventDefault();
    reset(true);
    const current = generation;
    try {
      await navigator.install({
        manifest:new URL("/timeclock/manifest.webmanifest", location.origin).href,
        manifestId:new URL("/timeclock", location.origin).href
      });
      if (generation === current) feedback.textContent = "Timeclock is ready. Look for Timeclock in your apps.";
    } catch {
      if (generation !== current) return;
      manualInstall = true;
      feedback.textContent = "Installation didn’t finish. Select Install Timeclock App again for instructions on this device.";
    }
  });
  dialog.addEventListener("cancel", event => { if (submitting) event.preventDefault(); });
  dialog.addEventListener("close", () => reset(true));
  openPersonalTimeclock = () => {
    reset(true);
    form.hidden = true;
    dialog.showModal();
    verify({self:true});
  };
  form.onsubmit = event => {
    event.preventDefault();
    return verify(Object.fromEntries(new FormData(form)));
  };
  async function verify(request) {
    if (submitting) return;
    form.elements.password.value = "";
    const submit = form.querySelector("button"), currentGeneration = generation;
    submit.disabled = true;
    feedback.textContent = "";
    try {
      const verified = await timeApi("verify", request);
      if (generation !== currentGeneration || !dialog.open) {
        timeApi("cancel", {nonce:verified.nonce}).catch(() => {});
        return;
      }
      auth = verified;
      form.hidden = true;
      pane.hidden = false;
      pane.innerHTML = `<p><strong>${esc(auth.worker)}</strong> · ${esc(auth.location)} · ${esc(timeStatuses[auth.status])}</p>
        ${auth.last_punch ? `<p class="sub">Last punch ${esc(timeActions[auth.last_punch.action])} ·
          ${esc(timeLocal(auth.last_punch.at,auth.last_punch.display_zone,auth.locale))} · ${esc(auth.last_punch.location)}</p>` : ""}
        ${auth.actions.includes("in") && (auth.jobs.length || auth.relationship === "contractor") ? `<div class="timeclock-fields">
          ${auth.jobs.length ? `<label>Job or project <select data-time-job>${timeOption("", "No job selected")}
            ${timeOptions(auth.jobs, "", "name")}</select></label>` : ""}
          ${auth.relationship === "contractor" ? '<label>Invoice reference <input maxlength="120" data-time-invoice></label>' : ""}</div>` : ""}
        <div class="bar">${auth.actions.map(action => `<button type="button" data-time-action="${action}">${timeActions[action]}</button>`).join("")}</div>
        <section data-terminal-sheet></section>`;
      const sheet = pane.querySelector("[data-terminal-sheet]");
      function showWeek({week, weekly_grid}) {
        sheet.innerHTML = `<div class="bar week-navigation"><h3>My hours</h3>${timeRangeArrows(week)}
          <button type="button" class="secondary" data-time-week="${esc(week.current)}"
            ${week.start_day === week.current ? "disabled" : ""}>This week</button></div>${weekly_grid}`;
      }
      showWeek(auth);
      sheet.onclick = async event => {
        const week = event.target.closest("[data-time-week]")?.dataset.timeWeek;
        if (!week || !auth || submitting || sheet.ariaBusy === "true") return;
        sheet.ariaBusy = "true";
        try {
          const result = await timeApi("week", {nonce:auth.nonce, week});
          if (generation === currentGeneration && !submitting && auth) showWeek(result);
        } catch (error) {
          if (generation === currentGeneration && !submitting && auth) toast(error.message, false);
        } finally {
          sheet.ariaBusy = "false";
        }
      };
      if (!auth.actions.length) feedback.textContent = "This worker has an open shift at another location. Open My Timeclock to review it.";
      timer = setTimeout(() => {
        if (submitting) {
          pane.querySelector("[data-terminal-sheet]")?.remove();
          return;
        }
        if (dialog.open) {
          reset(true);
          if (request.self) dialog.close();
          else feedback.textContent = "Verification expired. Enter your credentials again.";
        }
      }, auth.expires_in * 1000);
      let pending;
      for (const button of pane.querySelectorAll("[data-time-action]")) button.onclick = async () => {
        if (submitting || !auth) return;
        const action = button.dataset.timeAction;
        const job = pane.querySelector("[data-time-job]")?.value || "";
        const invoice = pane.querySelector("[data-time-invoice]")?.value || "";
        const fingerprint = JSON.stringify({action, job, invoice});
        if (!pending || pending.fingerprint !== fingerprint) pending = {fingerprint, key:timeRequestKey()};
        submitting = true;
        $("#close-timeclock").disabled = true;
        const buttons = [...pane.querySelectorAll("button:enabled")];
        buttons.forEach(el => { el.disabled = true; });
        const {worker, display_zone, locale} = auth;
        try {
          const saved = await timeApi("punch", {nonce:auth.nonce, request_key:pending.key, action, job, invoice});
          auth = null;
          dialog.close();
          toast(`${worker} · ${timeActions[saved.action]} recorded at ${timeLocal(saved.at, display_zone, locale)}`);
          if (state.tab === "timeclock-dashboard") renderTimeclockDashboard().catch(error => toast(error.message, false));
          if (state.tab === "timeclock-mine") renderMyTimeclock().catch(error => toast(error.message, false));
        } catch (error) {
          feedback.textContent = error instanceof TypeError ? "No confirmation received. Retry the same action to check whether the punch was saved." : error.message;
          if (!pane.querySelector("[data-terminal-sheet]") || /verify|authorization expired/i.test(error.message)) {
            const message = feedback.textContent;
            reset(true);
            if (request.self) { dialog.close(); toast(message, false); }
            else feedback.textContent = message;
          }
        } finally {
          submitting = false;
          $("#close-timeclock").disabled = false;
          buttons.forEach(el => { el.disabled = false; });
        }
      };
      pane.querySelector("select,button")?.focus();
    } catch (error) {
      if (generation === currentGeneration) feedback.textContent = error.message;
    } finally {
      request.password = "";
      submit.disabled = false;
    }
  };
}

function timeTable(headings, rows, empty) {
  return rows.length ? `<div class="timeclock-table"><table class="grid">
    <thead><tr>${headings.map(label => `<th scope="col">${esc(label)}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(row => `<tr>${row.map(cell => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody>
    </table></div>` : `<p class="sub">${esc(empty)}</p>`;
}

function timeCardLabel(card) {
  const label = esc(timeCardState(card));
  return card.corrected ? `<strong class="sheet-corrected">Corrected</strong> · ${label}` : label;
}

function timeCardState(card) {
  return card.is_approved ? "Approved" : card.issues.length ? card.issues.join(", ") : "Awaiting approval";
}

function timeTotals(cards) {
  const daily = new Map(), weekly = new Map();
  for (const card of cards) {
    for (const entry of card.daily) {
        const worker = card.name || "";
      for (const [result, date] of [[daily, entry.day], [weekly, entry.week]]) {
        const key = JSON.stringify([card.worker, card.schedule, date]);
        const total = result.get(key) || {worker, date, worked:0, paid_break:0, unpaid_break:0};
        for (const field of ["worked","paid_break","unpaid_break"]) total[field] += entry[field];
        result.set(key, total);
      }
    }
  }
  return `<details><summary>Daily and weekly totals</summary>${[[daily, "Work date"], [weekly, "Workweek start"]].map(([map, heading]) =>
    timeTable(["Worker", heading, "Worked", "Paid breaks", "Unpaid breaks"], [...map.values()]
      .sort((a, b) => b.date.localeCompare(a.date) || a.worker.localeCompare(b.worker))
      .map(row => [esc(row.worker || "My hours"), esc(row.date), timeHours(row.worked), timeHours(row.paid_break), timeHours(row.unpaid_break)]),
    "No hours recorded.")).join("")}</details>`;
}

function timeEntryValue(seconds, zone) {
  if (seconds == null) return "";
  const parts = new Intl.DateTimeFormat("en-CA", {timeZone:zone,year:"numeric",month:"2-digit",day:"2-digit",
    hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"}).formatToParts(seconds * 1000);
  const fields = Object.fromEntries(parts.map(({type,value}) => [type,value]));
  return `${fields.year}-${fields.month}-${fields.day}T${fields.hour}:${fields.minute}:${fields.second}`;
}

function timeEntry({card, day = "", locations = [], location, workerOptions = "", jobs = [], management = false, payrollReview = false, onSave}) {
  const dialog = document.createElement("dialog");
  const zone = card?.display_zone || locations.find(row => row.id === location)?.display_zone || appTimeZone();
  const dateField = (label, name, seconds) => `<label>${label}
    <input type="datetime-local" step="1" name="${name}" value="${esc(timeEntryValue(seconds, zone))}"
      data-original="${seconds ?? ""}" required>
    <select data-occurrence aria-label="${label} occurrence" hidden><option value="">Repeated hour</option>
      <option value="first">First occurrence</option><option value="second">Second occurrence</option></select></label>`;
  const shiftField = (label, name, seconds) => {
    const [date, clock = ""] = timeEntryValue(seconds, zone).split("T");
    return `<label>${label} date <input type="date" name="${name}_day" value="${esc(date || day)}" required></label>
      <label>${label} time <input type="time" step="1" name="${name}" value="${esc(clock)}" data-original="${seconds ?? ""}" required>
      <select data-occurrence aria-label="${label} occurrence" hidden><option value="">Repeated hour</option>
        <option value="first">First occurrence</option><option value="second">Second occurrence</option></select></label>`;
  };
  const projects = jobs.length && !management ? `<select name="job">${timeOption("", "No job")}
    ${timeOptions(jobs, card?.job, "name")}</select>` : `<input name="job" maxlength="120" value="${esc(card?.job || "")}">`;
  dialog.className = "timeclock-entry";
  dialog.innerHTML = `<h2>${card?.locked ? "Flag for payroll review" : card ? "Correct a shift" : "Add missing time"}</h2><form class="timeclock-fields">
    ${workerOptions ? `<label>Worker <select name="worker" required>${workerOptions}</select></label>` : ""}
    ${!card ? `<label>Work location <select name="location" required>${locations.length > 1 && !locations.some(row => row.id === location) ? timeOption("", "Choose location", "") : ""}${timeOptions(locations, location)}</select></label>` : ""}
    <p class="sub">Work location time · <span data-entry-zone></span></p>
    ${card ? `<p class="sub"><strong>${esc(card.name || "")}</strong> · Recorded time · ${esc(timeLocal(card.started, zone))} to ${esc(timeLocal(card.ended, zone))}</p>` : ""}
    ${card?.punch_locations ? clockStamps(card.punch_locations, zone, true) : ""}
    ${shiftField("Start", "started", card?.started)}
    ${shiftField("End", "ended", card?.ended)}
    <label>Job or project ${projects}</label>
    <label>Invoice reference <input name="invoice" maxlength="120" value="${esc(card?.invoice || "")}"></label>
    <details data-break-editor><summary>Edit break times</summary><p class="sub">Open this section to replace the recorded breaks.</p>
      <div data-time-breaks></div><button type="button" data-add-break>Add break</button></details>
    <label>Reason <textarea name="reason" maxlength="500" required></textarea></label>
    <p role="status" data-time-notice></p>
    <div class="bar"><button type="submit">${management ? (card ? "Save correction" : "Save shift") : "Submit for review"}</button>
    <button type="button" class="secondary" data-close-entry>Cancel</button></div></form>`;
  document.body.append(dialog);
  dialog.addEventListener("close", () => dialog.remove(), {once:true});
  dialog.querySelector("[data-close-entry]").onclick = () => dialog.close();
  const form = dialog.querySelector("form");
  const branch = form.elements.namedItem("location");
  const currentZone = () => card?.display_zone || locations.find(row => row.id === Number(branch?.value))?.display_zone || zone;
  const showZone = () => { form.querySelector("[data-entry-zone]").textContent = currentZone(); };
  branch?.addEventListener("change", showZone);
  showZone();
  const readTime = input => {
    const original = input.dataset.original;
    const occurrence = input.nextElementSibling.value;
    const local = input.type === "time" ? form.elements[input.name + "_day"].value + "T" + input.value : input.value;
    const value = local.length === 16 ? local + ":00" : local;
    if (!occurrence && original && value === timeEntryValue(Number(original), currentZone())) {
      return [new Date(Number(original) * 1000).toISOString(), ""];
    }
    return [value, occurrence];
  };
  const editor = form.querySelector("[data-break-editor]"), breaks = editor.querySelector("[data-time-breaks]");
  const addBreak = (item = {}) => {
    const line = document.createElement("div");
    line.className = "timeclock-form";
    line.innerHTML = `<label>Type <select>${timeMapOptions({paid:"Paid break",unpaid:"Unpaid break"},item.kind)}</select></label>
      ${dateField("Break start", "break_started", item.started)}${dateField("Break end", "break_ended", item.ended)}
      <button type="button" class="secondary">Remove break</button>`;
    line.querySelector("button").onclick = () => line.remove();
    breaks.append(line);
  };
  (card?.breaks || []).forEach(addBreak);
  // Only validate break fields while the user has elected to edit them.
  const toggleBreakFields = () => {
    breaks.querySelectorAll("input").forEach(field => { field.disabled = !editor.open; });
  };
  toggleBreakFields();
  editor.addEventListener("toggle", toggleBreakFields);
  editor.querySelector("[data-add-break]").onclick = () => addBreak();
  form.addEventListener("invalid", event => {
    const label = event.target.labels?.[0]?.firstChild?.textContent?.trim() || "Field";
    dialog.querySelector("[data-time-notice]").textContent = label + ": " + event.target.validationMessage;
  }, true);
  form.onsubmit = async event => {
    event.preventDefault();
    const button = form.querySelector('[type="submit"]');
    if (button.disabled) return;
    button.disabled = true;
    const notice = dialog.querySelector("[data-time-notice]");
    notice.textContent = "Saving…";
    try {
      const data = Object.fromEntries(new FormData(form));
      delete data.break_started;
      delete data.break_ended;
      [data.started, data.started_occurrence] = readTime(form.elements.started);
      [data.ended, data.ended_occurrence] = readTime(form.elements.ended);
      if (editor.open) data.breaks = [...breaks.children].map(line => {
        const [start,end] = line.querySelectorAll("input");
        const [started, started_occurrence] = readTime(start);
        const [ended, ended_occurrence] = readTime(end);
        return {kind:line.querySelector("select").value,started,ended,started_occurrence,ended_occurrence};
      });
      const submitted = await timeApi(management ? "manual" : "request", {...data, card:card?.id,
        worker:card?.worker ?? timeNumber(data.worker), location:timeNumber(data.location), revision:card?.revision,
        display_zone:currentZone(), payroll_review:payrollReview});
      if (!Number.isInteger(management ? submitted?.card : submitted?.id)) {
        throw new Error("The POS could not confirm the entry. Check the timesheet before trying again.");
      }
      dialog.close();
      toast(management ? "Shift saved." : "Correction request submitted for review.");
      try { await onSave(data); }
      catch (error) { toast("Saved. Could not refresh the timesheet: " + error.message, false); }
    } catch (error) {
      dialog.querySelector("[data-time-notice]").textContent = error.message;
      if (error.message.includes(" occurs twice in ")) {
        for (const field of form.querySelectorAll("[data-occurrence]")) {
          const input = field.previousElementSibling;
          if (input.value && error.message.startsWith(readTime(input)[0] + " occurs twice in ")) field.hidden = false;
        }
      }
    } finally {
      button.disabled = false;
    }
  };
  dialog.showModal();
}

function clockLocationButton(ids, offsite, description) {
  const label = offsite ? "Off-site" : "Mobile";
  return `<button type="button" class="clock-location${offsite ? " off-site" : ""}"
    data-clock-locations="${[...new Set(ids)].join(",")}" aria-haspopup="dialog"
    aria-label="${label} · View address and GPS for ${esc(description)}" title="View address and GPS">
    <svg width="15" height="17" viewBox="0 0 20 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
      <path d="M18 9c0 6-8 13-8 13S2 15 2 9a8 8 0 1 1 16 0Z"/><circle cx="10" cy="9" r="2.75"/>
    </svg>${label}</button>`;
}

function clockPunchTime(card, action) {
  const value = esc(timeLocal(action === "in" ? card.started : card.ended, card.display_zone));
  const stamp = card.punch_locations?.[action];
  if (!stamp) return value;
  return `<strong class="clock-punch-time">${value}</strong>` +
    clockLocationButton([card.id], stamp.off_site_meters, card.name + " " + timeActions[action]);
}

function clockStamps(stamps, zone, detail=false) {
  if (!stamps) return "";
  return ["in","out"].map(action=>{
    const stamp = stamps[action];
    if (!stamp) return "";
    const source = stamp.off_site_meters ? "Off-site" :
      ({sample:"Demo GPS",shop:"Nearby shop",geocodio:"Nearest address"}[stamp.source] || "Mobile GPS");
    const address = esc(stamp.address || "Address pending");
    const accuracy = "±" + Math.ceil(stamp.accuracy) + " m";
    if (!detail) return `<div class="sub clock-stamp"><strong>${timeActions[action]} · ${source}</strong> · ${address} · ${accuracy}</div>`;
    const coords = stamp.latitude.toFixed(6) + ", " + stamp.longitude.toFixed(6);
    return `<div class="clock-fix${stamp.off_site_meters ? " off-site" : ""}">
      <strong>${timeActions[action]} · ${source}</strong>
      <div>${address}</div>
      <div class="sub">GPS ${coords} · ${accuracy}</div>
      ${stamp.off_site_meters ? `<div class="sub">${stamp.off_site_meters.toLocaleString()} m from the current shop pin</div>` : ""}
      <div class="sub">Captured ${esc(timeLocal(stamp.captured,zone))}</div>
      <div class="sub">Punched ${esc(timeLocal(stamp.recorded,zone))}</div>
      <a href="https://www.google.com/maps/search/?api=1&amp;query=${encodeURIComponent(coords)}"
        target="_blank" rel="noopener noreferrer">View ${timeActions[action].toLowerCase()} on Google Maps ↗</a>
    </div>`;
  }).join("");
}

function showClockLocations(cards) {
  const dialog = document.createElement("dialog");
  dialog.className = "clock-locations";
  dialog.setAttribute("aria-label", "Punch locations");
  dialog.innerHTML = `<div class="bar"><h2>Punch locations</h2><button class="secondary" type="button">Close</button></div>
    ${cards.map(card=>`<h3>${esc(card.name)} · ${esc(card.location_name)}</h3>
      ${clockStamps(card.punch_locations, card.display_zone, true)}`).join("")}`;
  document.body.append(dialog);
  dialog.onclose = () => dialog.remove();
  dialog.querySelector("button").onclick = () => dialog.close();
  dialog.showModal();
}

async function timeHistory(card) {
  const history = await timeRead("history", {card:card.id});
  const dialog = document.createElement("dialog");
  const stamps = Object.fromEntries(history.filter(h=>h.stamp).map(h=>[h.action,h.stamp]));
  dialog.innerHTML = `<h2>Timecard history</h2>${clockStamps(stamps, card.display_zone, true)}
    ${timeTable(["Date", "By", "Action", "Reason"],
    history.map(h => [esc(timeLocal(h.happened, card.display_zone)), esc(h.name), esc(h.action.replaceAll("_"," ")), esc(h.reason)]), "No history recorded.")}
    ${history.filter(h => h.action === "corrected").map(h => {
      const before = JSON.parse(h.before_data), after = JSON.parse(h.after_data);
      const range = value => value ? `${timeLocal(value.started, card.display_zone)} to ${timeLocal(value.ended, card.display_zone)}` : "No prior entry";
      return `<p><strong>Original</strong> ${esc(range(before))}<br><strong>Corrected</strong> ${esc(range(after))}</p>`;
    }).join("")}<button type="button" class="secondary">Close</button>`;
  document.body.append(dialog);
  dialog.addEventListener("close", () => dialog.remove(), {once:true});
  dialog.querySelector("button").onclick = () => dialog.close();
  dialog.showModal();
}

function employeeHours(seconds) {
  if (!Number.isFinite(seconds)) return "—";
  const minutes = Math.round(seconds / 60);
  const decimal = (Math.round(seconds / 36) / 100).toFixed(2);
  const duration = Math.floor(minutes / 60) + "h " + String(minutes % 60).padStart(2, "0") + "m";
  return `${decimal} h<br><small class="sub">(${duration})</small>`;
}

let myTimeRange = {};
let myTimeRevision = 0;
async function renderMyTimeclock() {
  const revision = ++myTimeRevision;
  const data = await timeRead("mine", myTimeRange);
  if (state.tab !== "timeclock-mine" || revision !== myTimeRevision) return;
  const root = $("#view");
  const {week, range:shown, view, pay_period:period} = data;
  const byPeriod = view === "period";
  const unit = byPeriod ? "pay period" : "week";
  const total = byPeriod ? timeHours : employeeHours;
  const clockAction = data.actions.includes("in") ? "Clock in" : "Shift actions";
  const range = selected => `${dateLabel(selected.start_day, "short")} – ${dateLabel(selected.end_day, "short")}`;
  const money = value => financeMoney(Number(value), period.currency);
  const rateUnits = {hour:"per hour",period:"per pay period",annual:"per year",job:"per job"};
  const rates = period?.rates.map(rate => `${financeMoney(Number(rate.amount), rate.currency)} ${rateUnits[rate.unit]}`).join(" · ");
  const printParams = new URLSearchParams({date:myTimeRange.date || shown.start_day, view});
  if (!byPeriod) printParams.set("week", week.start_day);
  const print = "/api/timeclock/print?" + printParams.toString();
  root.innerHTML = pageHeading("My Timeclock") +
    timePanel("Current shift", `<p><strong>${esc(data.worker)}</strong> · ${esc(timeStatuses[data.status])}
      ${data.started ? ` · Started ${esc(timeLocal(data.started, data.open_display_zone))} · ${timeHours(Math.max(0,data.now - data.started))} elapsed` : ""}</p>
      <div class="bar"><button id="my-clock">${clockAction}</button>
      <a class="btn secondary" href="/timeclock" target="_blank" rel="noopener">Open Timeclock app</a>
      ${data.started && data.locations.some(loc => loc.id !== data.open_location) && data.status !== "on_break" ?
        `<label>Transfer to <select id="my-time-location">${timeOptions(data.locations.filter(loc => loc.id !== data.open_location))}</select></label>
        <button id="my-time-transfer">Transfer active shift</button>` : ""}</div>`) +
    timePanel("My timecards · Monday–Sunday", `<div class="bar">
      <label>View <select id="my-time-mode">${timeMapOptions({week:"Week",period:"Pay period"},view)}</select></label>
      ${timeRangeArrows(shown, unit, "data-my-date")}
      <button type="button" class="secondary" id="my-time-current"
        ${!byPeriod && week.start_day === week.current ? "disabled" : ""}>${byPeriod ? "Current pay period" : "This week"}</button>
      <form class="bar" id="my-time-jump"><label>Jump to date <input type="date" name="date" value="${esc(myTimeRange.date || shown.start_day)}" required></label>
        <button class="secondary">Go</button></form>
      ${!byPeriod || period ? `<a class="btn secondary" href="${esc(print)}" target="_blank" rel="noopener">Print ${unit}</a>` : ""}
      <button id="my-missing-time" class="secondary">Request missing time</button></div>
      ${!byPeriod && week.cutoff ? `<p class="sub">Workweek ends ${esc(timeLocal(week.cutoff, data.display_zone, data.locale))}</p>` : ""}
      ${byPeriod && !period ? '<p class="sub">No pay period covers the selected date.</p>' : ""}
      <div class="metric-grid">${metric("Paid hours", total(shown.paid))}
        ${metric("Hours worked", total(shown.worked))}</div>` +
      data.weekly_grid +
      (byPeriod ? "" : `<details><summary>Worked hours and break totals</summary>${data.comparison_html}</details>`) +
      timeTable(["Location", "Start", "End", "Worked", "Paid breaks", "Unpaid breaks", "Paid hours", "Status", "Actions"], data.cards.map(card => [
        esc(card.location_name), esc(timeLocal(card.visible_start, card.display_zone)), esc(timeLocal(card.visible_end, card.display_zone)),
        employeeHours(card.worked), timeHours(card.paid_break), timeHours(card.unpaid_break), total(card.paid), timeCardLabel(card),
        `<button data-my-correction="${card.id}">${card.locked ? "Flag for payroll review" : "Request correction"}</button> <button data-time-history="${card.id}">History</button>`
      ]), "No timecards yet.")) +
    timePanel("Selected pay period estimate", period ? `<div class="bar">
      <strong>${esc(range(period))}</strong></div>
      <div class="metric-grid">${metric("Pay period paid hours", timeHours(period.paid))}
        ${metric("Pay rate", esc(rates || "Unavailable"))}
        ${metric("Estimated gross earnings", esc(period.earnings == null ? "Unavailable" : money(period.earnings)))}</div>
      <p class="sub">${esc(period.earnings_note || "Estimate before overtime, taxes, and deductions.")}</p>`
      : '<p class="sub">No pay period is set for this week.</p>') +
    timePanel("My correction requests", timeTable(["Start", "End", "Reason", "Status", "Review note"], data.corrections.map(item => [
      esc(timeLocal(item.started, item.display_zone)), esc(timeLocal(item.ended, item.display_zone)), esc(item.reason), esc(item.status.replaceAll("_"," ")), esc(item.review_note)]), "No correction requests in this range.") +
      `<div class="bar"><button data-corrections-page="${data.corrections_page - 1}" ${data.corrections_page > 1 ? "" : "disabled"}>Newer requests</button>
      <button data-corrections-page="${data.corrections_page + 1}" ${data.more_corrections ? "" : "disabled"}>Older requests</button></div>`);
  $("#my-clock").onclick = openPersonalTimeclock;
  function navigate(next) {
    myTimeRange = next;
    renderMyTimeclock().catch(error => toast(error.message, false));
  }
  for (const button of root.querySelectorAll("[data-my-date]")) button.onclick = () =>
    navigate({view, date:button.dataset.myDate});
  $("#my-time-current").onclick = () => navigate({view});
  $("#my-time-mode").onchange = event => navigate({view:event.target.value, ...(myTimeRange.date ? {date:myTimeRange.date} : {})});
  $("#my-time-jump").onsubmit = event => {
    event.preventDefault();
    navigate({view, date:event.target.elements.date.value});
  };
  for (const button of root.querySelectorAll("[data-corrections-page]")) button.onclick = () =>
    navigate({...myTimeRange, corrections_page:button.dataset.correctionsPage});
  $("#my-time-transfer")?.addEventListener("click", async event => {
    event.currentTarget.disabled = true;
    try {
      await timeApi("transfer", {location:Number($("#my-time-location").value)});
      await renderMyTimeclock();
    } catch (error) {
      toast(error.message, false);
      if ($("#my-time-transfer")) $("#my-time-transfer").disabled = false;
    }
  });
  const edit = card => timeEntry({card, day:myTimeRange.date || shown.start_day, jobs:data.jobs, payrollReview:true,
    locations:data.locations, location:data.active, onSave:values => { myTimeRange = {view,date:values.started_day}; return renderMyTimeclock(); }});
  $("#my-missing-time").onclick = () => edit();
  root.querySelectorAll("[data-my-correction]").forEach(button => {
    button.onclick = () => edit(data.cards.find(card => card.id === Number(button.dataset.myCorrection)));
  });
  bindTimeHistory(root, data.cards);
}

function bindTimeHistory(root, cards) {
  for (const button of root.querySelectorAll("[data-time-history]")) button.onclick = () =>
    timeHistory(cards.find(card => card.id === Number(button.dataset.timeHistory))).catch(error => toast(error.message, false));
}

let timeFilters = {};
let timeDashboardSection = "cards";
let timeDashboardRevision = 0;
let timeRefresh;

function timeWeeklyFilters(data) {
  return `<form id="time-filters" class="timeclock-form">
    <label>Week containing <input type="date" name="week" value="${esc(data.from)}" max="${esc(data.today)}" required></label>
    <label>Location <select name="location">${timeOption("all","All authorized locations",data.location ?? "all")}${timeOptions(data.locations,data.location)}</select></label>
    <label>Worker <select name="worker">${timeOption("","All workers",timeFilters.worker || "")}${timeOptions(data.workers,timeFilters.worker,"worker")}</select></label>
    <label>Worker type <select name="relationship">${timeOption("","All types",timeFilters.relationship || "")}${timeMapOptions(timeTypes,timeFilters.relationship)}</select></label>
    <label>Pay schedule <select name="schedule">${timeOption("","All schedules",data.schedule || "")}${timeOptions(data.schedules,data.schedule)}</select></label>
    <button type="submit">Review week</button></form>`;
}

function timeReviewWeek(filters, monday) {
  const next = {...filters, week:monday};
  for (const key of ["period", "from", "through", "review"]) delete next[key];
  return next;
}

function timeDashboardFilters(data) {
  return `<form id="time-filters" class="timeclock-form">
    <label>Location <select name="location">${timeOption("all","All authorized locations",data.location ?? "all")}${timeOptions(data.locations,data.location)}</select></label>
    <label>Worker <select name="worker">${timeOption("","All workers",timeFilters.worker || "")}${timeOptions(data.workers,timeFilters.worker,"worker")}</select></label>
    <label>Worker type <select name="relationship">${timeOption("","All types",timeFilters.relationship || "")}${timeMapOptions(timeTypes,timeFilters.relationship)}</select></label>
    <label>Pay schedule <select name="schedule">${timeOption("","All schedules",data.schedule || "")}${timeOptions(data.schedules,data.schedule)}</select></label>
    <label>Pay period <select name="period">${timeOption("","Current or custom range",data.period?.id || "")}
      ${data.periods.map(p => timeOption(p.id, p.start_day + " – " + p.end_day, data.period?.id)).join("")}</select></label>
    <label>From <input type="date" name="from" value="${esc(data.from)}"></label>
    <label>Through <input type="date" name="through" value="${esc(data.through)}"></label>
    <label>Review <select name="review">${timeMapOptions({"":"All timecards",pending:"Awaiting approval",approved:"Approved",issues:"With issues"},timeFilters.review)}</select></label>
    <button type="submit">Apply filters</button>
  </form>`;
}

function timeLive(data) {
  const count = key => data.live.filter(worker => worker.status === key).length;
  return `<div class="metric-grid">${metric("Clocked in", count("working"))}
    ${metric("On break", count("on_break"))}${metric("Off the clock", count("off"))}</div>` +
    timePanel("Current shifts", timeTable(["Worker","Status","Location","Last punch","Shift elapsed","Action"],data.live.map(worker => [
      esc(worker.name), esc(timeStatuses[worker.status] + (worker.active && worker.enabled ? "" : " · Access disabled")),
      esc(worker.location_name || "—"), esc(timeLocal(worker.last_punch,worker.display_zone)),
      worker.started ? timeHours(Math.max(0,data.now - worker.started)) : "—",
      `<button data-time-worker="${worker.worker}">Timecards</button>`
    ]),"No workers match these filters."));
}

function timeManagementCards(data) {
  const print = "/api/timeclock/weekly-print?" + new URLSearchParams(timeReviewWeek(timeFilters, data.from));
  const unapproved = data.cards.filter(c=>!c.is_approved && c.ended && !c.locked);
  const issues = data.cards.filter(c=>c.issues.length).length;
  return weeklySheet(data) + `<div class="bar">
    ${data.can_manage ? '<button class="secondary" id="time-add-entry">Add missing time</button>' : ""}
    ${unapproved.length ? `<button type="button" class="secondary" id="time-approve-week">Approve week (${unapproved.length})</button>` : ""}
    ${issues || data.corrections.length ? `<button data-time-section="review">Needs review · ${issues} shifts, ${data.corrections.length} requests</button>` : ""}
    <a class="btn secondary" href="${esc(print)}" target="_blank" rel="noopener">Print week</a>
    <span id="time-approval-result" role="status"></span></div>
    <details class="clock-details"><summary>Shifts and approvals (${data.cards.length})</summary>
    <div class="bar"><button id="time-approve-all" class="secondary">Approve selected</button></div>` +
    timeTable(["Select","Worker","Location","Start","End","Paid time","Status","Actions"], data.cards.map(card => [
      card.ended && !card.is_approved ? `<input type="checkbox" data-time-select="${card.id}" aria-label="Select timecard for ${esc(card.name)}">` : "",
      esc(card.name), esc(card.location_name)+clockStamps(card.punch_locations,card.display_zone),clockPunchTime(card,"in"),clockPunchTime(card,"out"),
      timeHours(card.paid),timeCardLabel(card),
      `${data.can_manage && !card.locked ? `<button data-time-edit="${card.id}">Correct</button>` : ""} <button data-time-history="${card.id}">History</button>
      ${card.ended && !card.is_approved ? `<button data-time-approve="${card.id}">Approve</button>` : ""}`
    ]),"No timecards match these filters.") + "</details>" +
    `<details class="clock-details"><summary>Worked hours and breaks</summary>${data.comparison_html}${timeTotals(data.cards)}</details>`;
}

function timeReviewList(data) {
  const issues = data.cards.filter(card => card.issues.length || (!card.is_approved && !card.locked));
  return timePanel("Shifts needing review", timeTable(["Worker","Location","Start","End","Issue","Action"],issues.map(card => [
    esc(card.name),esc(card.location_name)+clockStamps(card.punch_locations,card.display_zone),clockPunchTime(card,"in"),clockPunchTime(card,"out"),
    esc(card.issues.join(", ") || "Awaiting approval"),
    (data.can_manage && !card.locked ? `<button data-time-edit="${card.id}">Review timecard</button>` : "") +
      (card.ended && !card.is_approved && !card.locked && card.issues.every(issue=>issue==="Long shift") ?
        ` <button data-time-approve="${card.id}">${card.issues.length ? "Approve long shift" : "Approve"}</button>` : "")
  ]),"No shifts need review in this range.")) +
    timePanel("Correction requests", timeTable(["Worker","Location","Requested time","Reason","Action"],data.corrections.map(item => [
    esc(item.name),esc(item.location_name),esc(timeLocal(item.started,item.display_zone) + " – " + timeLocal(item.ended,item.display_zone)),
    esc(item.reason), !data.can_manage ? "Admin review" : `<button data-time-apply="${item.id}" data-closed="${item.status === "payroll_review"}">${item.status === "payroll_review" ? "Acknowledge payroll flag" : "Apply"}</button> <button data-time-return="${item.id}">Return</button>`
  ]),"No pending correction requests."));
}

async function renderTimeclockDashboard() {
  clearTimeout(timeRefresh);
  const revision = ++timeDashboardRevision;
  const data = await timeRead(timeDashboardSection === "cards" ? "weekly" : "dashboard", timeFilters);
  if (state.tab !== "timeclock-dashboard" || revision !== timeDashboardRevision) return;
  const root = $("#view");
  const sections = {overview:"Who is working", review:"Needs review", periods:"Pay periods", settings:"Settings"};
  const adminOnly = ["employees","workers","settings"];
  if (!data.can_manage && adminOnly.includes(timeDashboardSection)) timeDashboardSection = "overview";
  const current = timeDashboardSection;
  const actions = Object.entries(sections).filter(([id]) => !adminOnly.includes(id) || data.can_manage);
  const isWeek = current === "cards";
  const hasFilters = timeFilters.worker || timeFilters.relationship || timeFilters.schedule ||
    (timeFilters.location && timeFilters.location !== "all");
  root.innerHTML = `<div class="clock-heading">${pageHeading("Timeclock")}
    <nav class="bar" aria-label="Timeclock management">
      ${isWeek ? "" : '<button class="secondary" data-time-section="cards">Weekly timesheet</button>'}
      ${data.can_manage ? '<button class="secondary" data-time-section="employees">Employees</button>' : ""}
      ${mayOpen("payroll") ? '<button id="clock-process">Process payroll</button>' : ""}
      <details class="clock-more"><summary>More</summary><div>
        ${actions.map(([id,label])=>`<button class="secondary" data-time-section="${id}">${label}</button>`).join("")}
        <button class="secondary" id="time-refresh">Refresh</button></div></details>
    </nav></div>
    <div id="time-dashboard-content">${isWeek ? `<section class="panel clock-panel">
      <details class="clock-filters"><summary>${hasFilters ? "Filters active" : "Filters"}</summary>
        ${timeWeeklyFilters(data)}<button id="clock-clear" class="secondary">Clear filters</button></details>
      ${timeManagementCards(data)}</section>` : ""}</div>`;
  if (!adminOnly.includes(current) && !isWeek) {
    $("#time-dashboard-content").insertAdjacentHTML("beforebegin",
      timePanel(sections[current],timeDashboardFilters(data) + '<span id="time-updated" class="sub"></span>'));
    $("#time-dashboard-content").innerHTML = current==="overview" ? timeLive(data) : current==="review" ? timeReviewList(data) : "";
  }
  const refresh = () => renderTimeclockDashboard().catch(error => toast(error.message,false));
  for (const button of root.querySelectorAll("[data-time-section]")) button.onclick = () => {
    timeDashboardSection = button.dataset.timeSection;
    if (timeDashboardSection === "cards") timeFilters = timeReviewWeek(timeFilters,timeFilters.week || data.from);
    if (timeDashboardSection === "review" && isWeek) timeFilters = {...timeFilters,from:data.from,through:data.through};
    if (timeDashboardSection === "periods") timeFilters = {schedule:data.schedule || ""};
    refresh();
  };
  $("#time-refresh").onclick = refresh;
  $("#clock-clear")?.addEventListener("click",()=>{timeFilters={week:data.from};refresh();});
  $("#clock-process")?.addEventListener("click",()=>{
    employeeContext={worker:null};
    payrollQuery={due:1,...(data.schedule ? {schedule:data.schedule} : {})};
    payrollView="overview";
    show("payroll");
  });
  for (const button of root.querySelectorAll("[data-time-week]")) button.onclick = () => {
    timeFilters = timeReviewWeek(timeFilters, button.dataset.timeWeek);
    refresh();
  };
  const filters = $("#time-filters");
  if (filters) {
    if (current !== "cards") for (const key of ["schedule","period"]) filters.elements[key].onchange = () => {
      if (key === "schedule") filters.elements.period.value = "";
      filters.elements.from.value = filters.elements.through.value = "";
    };
    filters.onsubmit = event => {
      event.preventDefault();
      timeFilters = Object.fromEntries([...new FormData(filters)].filter(([,value]) => value !== ""));
      refresh();
    };
  }
  const content = $("#time-dashboard-content");
  if (current === "overview") {
    content.onclick = event => {
      const worker = event.target.closest("[data-time-worker]");
      if (!worker) return;
      timeFilters = timeReviewWeek({...timeFilters, worker:worker.dataset.timeWorker}, data.current_week);
      timeDashboardSection = "cards";
      refresh();
    };
    const updateLive = async () => {
      try {
        if (!content.isConnected || state.tab !== "timeclock-dashboard") return;
        const live = await timeRead("dashboard", timeFilters);
        if (!content.isConnected) return;
        content.innerHTML = timeLive(live);
        $("#time-updated").textContent = timeLocal(live.now,live.display_zone,live.locale);
      } catch (error) {
        if (content.isConnected) toast(error.message, false);
      }
      if (content.isConnected) timeRefresh = setTimeout(updateLive, 30000);
    };
    timeRefresh = setTimeout(updateLive, 30000);
  }
  if (current === "employees") {
    const settings = await timeRead("settings");
    if (revision !== timeDashboardRevision || !content.isConnected) return;
    timeclockEmployees(content, settings, refresh);
  }
  if (current === "workers") await renderTimeWorkers(content, refresh);
  if (current === "settings") await renderTimeSettings(content, refresh);
  if (current === "periods") {
    content.innerHTML = timePanel("Pay periods", "");
    await renderTimePeriods(content, data, refresh);
  }
  const edit = (card, worker = timeFilters.worker, day = data.today < data.through ? data.today : data.from) =>
    timeEntry({card, day, management:true, workerOptions:card ? "" : (worker ? "" : timeOption("", "Choose worker", "")) + timeOptions(data.workers,worker,"worker"),
      locations:data.locations, location:data.location, onSave:values => {
        timeDashboardSection = "cards";
        timeFilters = timeReviewWeek({...timeFilters}, values.started_day);
        if (timeFilters.worker) timeFilters.worker = String(card?.worker ?? values.worker);
        if (timeFilters.location && timeFilters.location !== "all") timeFilters.location = String(card?.location ?? values.location);
        return renderTimeclockDashboard();
      }});
  if (data.can_manage) {
    $("#time-add-entry")?.addEventListener("click", () => edit());
    for (const button of root.querySelectorAll("[data-clock-locations]")) button.onclick = () => {
      const ids = new Set(button.dataset.clockLocations.split(",").map(Number));
      showClockLocations(data.cards.filter(card => ids.has(card.id)));
    };
    for (const button of root.querySelectorAll("[data-time-day]")) button.onclick = () =>
      edit(null, button.dataset.worker, button.dataset.timeDay);
    for (const button of root.querySelectorAll("[data-time-edit]")) button.onclick = () =>
      edit(data.cards.find(card => card.id === Number(button.dataset.timeEdit)));
    for (const button of root.querySelectorAll("[data-multiple]")) button.onclick = () => {
      const shifts = button.dataset.multiple.split(",").map(id=>data.cards.find(c=>c.id===Number(id)));
      const dialog = document.createElement("dialog");
      dialog.innerHTML = `<h2>${esc(shifts[0].name)}</h2><div class="timeclock-fields">
        ${shifts.map(c=>`<button>${esc(timeLocal(c.started,c.display_zone))} – ${esc(timeLocal(c.ended,c.display_zone))}</button>`).join("")}
        <button class="secondary">Cancel</button></div>`;
      document.body.append(dialog);
      dialog.onclose=()=>dialog.remove();
      dialog.querySelectorAll("button").forEach((b,i)=>b.onclick=()=>{dialog.close(); if (shifts[i]) edit(shifts[i]);});
      dialog.showModal();
    }
  }
  bindTimeHistory(root, data.cards);
  async function approve(cards, reason = "") {
    if (!cards.length) { toast("Select one or more timecards.", false); return; }
    try {
      const result = {approved:[],skipped:[]};
      for (let i=0; i<cards.length; i+=200) {
        const batch = await timeApi("approve", {cards:cards.slice(i,i+200).map(card => ({id:card.id,revision:card.revision,reason}))});
        result.approved.push(...batch.approved);
        result.skipped.push(...batch.skipped);
      }
      await renderTimeclockDashboard();
      const notice = $("#time-approval-result");
      if (notice) notice.textContent = `${result.approved.length} approved.${result.skipped.map(item => ` Timecard ${item.id}: ${item.reason}`).join("")}`;
      else if (result.skipped.length) toast(result.skipped[0].reason,false);
    } catch (error) { toast(error.message,false); }
  }
  $("#time-approve-week")?.addEventListener("click",()=>{
    const cards = data.cards.filter(c=>!c.is_approved && c.ended && !c.locked);
    if (confirm("Approve "+cards.length+" completed shifts in this view? Shifts with unresolved issues will be skipped.")) approve(cards);
  });
  $("#time-approve-all")?.addEventListener("click", () => {
    const selected = [...root.querySelectorAll("[data-time-select]:checked")].map(input => Number(input.dataset.timeSelect));
    approve(data.cards.filter(card => selected.includes(card.id)));
  });
  for (const button of root.querySelectorAll("[data-time-approve]")) button.onclick = () => {
    const card = data.cards.find(item => item.id === Number(button.dataset.timeApprove));
    const reason = card.issues.includes("Long shift") ? window.prompt("Enter the reason you approved this long shift.") : "";
    if (reason !== null) approve([card],reason);
  };
  for (const button of root.querySelectorAll("[data-time-apply],[data-time-return]")) button.onclick = async () => {
    const apply = Boolean(button.dataset.timeApply);
    const note = apply && button.dataset.closed !== "true" ? "" : window.prompt(
      apply ? "Describe how payroll will address this discrepancy." : "Enter a reason for returning this request.");
    if (note === null) return;
    button.disabled = true;
    try {
      await timeApi("review",{id:Number(button.dataset.timeApply || button.dataset.timeReturn),approve:apply,note});
      refresh();
    } catch (error) { toast(error.message,false); }
    finally { button.disabled = false; }
  };
}

function timeForm(name, content, text) {
  return `<form class="timeclock-form" data-time-form="${name}">${content}<button type="submit">${esc(text)}</button></form>`;
}

function timeBindForms(root, transform, refresh) {
  for (const form of root.querySelectorAll("[data-time-form]")) form.onsubmit = async event => {
    event.preventDefault();
    const submit = event.submitter || form.querySelector('[type="submit"]');
    submit.disabled = true;
    try {
      const data = Object.fromEntries(new FormData(form));
      const operation = form.dataset.timeForm;
      await timeApi(operation,transform(operation,data,form));
      toast("Saved.");
      await refresh();
    } catch (error) { toast(error.message,false); }
    finally { submit.disabled = false; }
  };
}

let selectedTimeWorker = null;
async function renderTimeWorkers(root, refresh) {
  const data = await timeRead("settings");
  if (!root.isConnected || timeDashboardSection !== "workers") return;
  const worker = data.staff.find(item => item.id === selectedTimeWorker) ||
    data.staff.find(item => data.profiles.some(profile => profile.worker === item.id)) || data.staff[0];
  selectedTimeWorker = worker?.id ?? null;
  const person = data.profiles.find(item => item.worker === selectedTimeWorker);
  const jobs = data.jobs.filter(item => item.worker === selectedTimeWorker);
  const rates = data.rates.filter(item => item.worker === selectedTimeWorker);
  const terms = data.upcoming.filter(item => item.worker === selectedTimeWorker);
  const today = businessDay();
  root.innerHTML = timePanel("Timeclock workers", `<div class="bar">
    <label>Worker <select id="time-worker-select">${timeOptions(data.staff, selectedTimeWorker)}</select></label>
    </div>${employeeProfileTabs(selectedTimeWorker,"time")}
    ${worker ? `<p><strong>Timeclock locations</strong> · ${esc(worker.clock_locations.map(loc => loc.name).join(", ") || "None assigned")}
      ${worker.active ? "" : " · Staff account inactive"}</p>` : ""}
    <p class="sub">Assign Use Timeclock alongside shop permissions, or choose Timeclock Only for a dedicated account.</p>`);
  if (!worker) return;
  employeeContext={worker:selectedTimeWorker};
  bindEmployeeProfileTabs(root);
  $("#time-worker-select").onchange = event => {
    selectedTimeWorker = Number(event.target.value);
    renderTimeWorkers(root, refresh).catch(error => toast(error.message, false));
  };
  root.insertAdjacentHTML("beforeend", timePanel("Clock access and pay profile",
    timeForm("profile", `<label>Relationship <select name="relationship">${timeMapOptions(timeTypes,person?.relationship || "employee")}</select></label>
      <label>Pay basis <select name="basis">${timeMapOptions(timeBasis,person?.basis || "hourly")}</select></label>
      <label>Pay schedule <select name="schedule" required>${timeOptions(data.schedules,person?.schedule)}</select></label>
      <label>Apply new terms from <input type="date" name="effective_day"></label>
      <label><span>Clock access enabled</span><input type="checkbox" name="enabled" ${!person || person.enabled ? "checked" : ""}></label>`, "Save profile") +
    (terms.length ? timeTable(["Upcoming changes","Pay basis","Schedule","Effective"], terms.map(item => {
      const schedule = data.schedules.find(s => s.id === item.schedule);
      return [esc(timeTypes[item.relationship]),esc(timeBasis[item.basis]),esc(schedule?.name),esc(timeLocal(item.effective))];
    }),"No scheduled profile changes.") : "")));
  if (person) {
    root.insertAdjacentHTML("beforeend", timePanel("Timeclock app", `
      <p>${worker.app_configured ? "Timeclock password set." : worker.must_change_password ?
        "Set a Timeclock password in Edit employee or finish changing the temporary POS password." :
        "The app uses this employee’s POS password."}</p>
      <div class="bar"><a href="/timeclock" class="btn secondary" target="_blank" rel="noopener">Open Timeclock app</a>
      ${worker.app_configured ? '<button class="secondary" id="reset-clock-password">Clear Timeclock password</button>' : ""}</div>`));
    const reset = root.querySelector("#reset-clock-password");
    if (reset) reset.onclick = async () => {
      if (!confirm("Clear the Timeclock password for " + worker.name + "? " +
        (worker.must_change_password ? "First-time Timeclock setup will be available again." :
         "The app will use the existing POS password. To set a new password instead, use Edit employee."))) return;
      reset.disabled = true;
      try {
        await timeApi("reset_app_password", {worker: worker.id});
        await refresh();
      } catch (error) { toast(error.message, false); }
      finally { reset.disabled = false; }
    };
  }
  if (person) root.insertAdjacentHTML("beforeend", timePanel("Pay rates",
    timeForm("rate", `<label>Rate unit <select name="unit">${timeMapOptions({hour:"Hourly",annual:"Annual salary",period:"Salary per period",job:"Flat job fee"})}</select></label>
      <label>Amount <input name="amount" inputmode="decimal" maxlength="15" required></label>
      <label>Location override <select name="location"><option value="">All assigned locations</option>${timeOptions(data.locations.filter(loc => loc.active))}</select></label>
      <label>Job override <input name="job" maxlength="120"></label>
      <label>Effective from <input type="date" name="starts" value="${today}" required></label>
      <label>Effective through <input type="date" name="ends"></label>
      <label><span>End previous open-ended rate</span><input type="checkbox" name="supersede"></label>`, "Add rate") +
    timeTable(["Amount","Unit","Location","Job","From","Through"],rates.map(rate => [
      esc(rate.amount + " " + rate.currency),esc(rate.unit),
      esc(data.locations.find(location => location.id === rate.location)?.name || "All"),
      esc(rate.job || "Any"),esc(rate.starts),esc(rate.ends || "—")
    ]),"No rates entered.")) + timePanel("Optional jobs and projects",
    timeForm("job", `<label>Job name <input name="name" maxlength="120" required></label>
      <label><span>Active</span><input type="checkbox" name="active" checked></label>`, "Save job") +
    timeTable(["Job","Status","Action"], jobs.map(job => [esc(job.name),job.active ? "Active" : "Inactive",
      `<button type="button" data-time-job-edit="${job.id}">Edit</button>`]),"No jobs assigned.")));
  for (const button of root.querySelectorAll("[data-time-job-edit]")) button.onclick = () => {
    const job = jobs.find(item => item.id === Number(button.dataset.timeJobEdit));
    const form = root.querySelector('[data-time-form="job"]');
    form.elements.name.value = job.name;
    form.elements.active.checked = Boolean(job.active);
    form.elements.name.focus();
  };
  timeBindForms(root, (_, values) => ({
    ...values, worker:worker.id, schedule:timeNumber(values.schedule), location:timeNumber(values.location),
    enabled:values.enabled === "on", active:values.active === "on", supersede:values.supersede === "on",
  }), refresh);
}

async function renderTimeSettings(root, refresh) {
  const data = await timeRead("settings");
  if (!root.isConnected || timeDashboardSection !== "settings") return;
  const today = businessDay();
  root.innerHTML = timePanel("Pay schedules",
    timeTable(["Schedule","Employer","Frequency","Time zone","Currency"],data.schedules.map(item => [
      esc(item.name),esc(item.employer),esc(timeFrequencies[item.frequency]),esc(item.zone),esc(item.currency)]),"No schedules configured.") +
    timeForm("schedule",`<label>Schedule name <input name="name" maxlength="120" required></label>
      <label>Employer <input name="employer" maxlength="120" required></label>
      <label>Work jurisdiction <input name="jurisdiction" placeholder="Country, state or region" maxlength="120" required></label>
      <label>Time zone <input name="zone" value="${esc(Intl.DateTimeFormat().resolvedOptions().timeZone)}" required></label>
      <label>Display locale <input name="locale" value="${esc(navigator.language || "en-US")}" maxlength="40" required></label>
      <label>Currency code <input name="currency" value="USD" maxlength="3" required></label>
      <label>Frequency <select name="frequency">${timeMapOptions(timeFrequencies)}</select></label>
      <label>Cycle anchor <input type="date" name="anchor" value="${today}" required></label>
      <label>First twice-monthly cutoff <input type="number" name="semimonthly_day" min="1" max="27" value="15" required></label>
      <label>Days after period end for payday <input type="number" name="pay_lag" min="0" max="90"></label>
      <label>Workweek starts <select name="week_start">${timeDays.map((value,index) => timeOption(index,value)).join("")}</select></label>
      <label>Workweek start time <input type="time" name="week_time" value="00:00" required></label>
      <label>Workday start time <input type="time" name="day_time" value="00:00" required></label>
      <label>Flag shifts longer than (hours) <input type="number" name="long_shift_hours" min="1" max="168" value="16" required></label>
      <button type="button" class="secondary" id="time-preview">Preview periods</button>`,"Add schedule") +
      '<p id="time-preview-result" role="status"></p>') +
    timePanel("Break and lunch options",
      data.can_set_break_policy ? timeForm("break_policy", `<label><span>Allow paid breaks and lunch</span>
        <input type="checkbox" name="paid" ${data.break_policy.paid ? "checked" : ""}></label>
        <label><span>Allow unpaid breaks and lunch</span><input type="checkbox" name="unpaid" ${data.break_policy.unpaid ? "checked" : ""}></label>`,
        "Save break options") :
        `<p>Paid breaks: ${data.break_policy.paid ? "Enabled" : "Disabled"} · Unpaid breaks: ${data.break_policy.unpaid ? "Enabled" : "Disabled"}</p>`) +
    timePanel("Work locations",
      timeForm("branch",`<label>Location <select name="location" required>${timeOptions(data.locations.filter(loc => loc.active))}</select></label>
      <label>Time zone <input name="zone" required></label><label>Work jurisdiction <input name="jurisdiction" required></label>`,"Save location settings"));
  const scheduleFields = form => {
    const values = Object.fromEntries(new FormData(form));
    return {...values,currency:values.currency.toUpperCase(),semimonthly_day:Number(values.semimonthly_day),
      week_start:Number(values.week_start),pay_lag:timeNumber(values.pay_lag),long_shift_hours:Number(values.long_shift_hours)};
  };
  const scheduleForm = root.querySelector('[data-time-form="schedule"]');
  $("#time-preview").onclick = async () => {
    if (!scheduleForm.reportValidity()) return;
    try {
      const result = await timeApi("schedule_preview",scheduleFields(scheduleForm));
      $("#time-preview-result").textContent = result.length ? result.map(p =>
        `${p.start_day} through ${p.end_day}${p.pay_day ? " · Pay date " + p.pay_day : ""}`).join(" | ") : "Enter custom dates under Pay periods.";
    } catch (error) { toast(error.message,false); }
  };
  const branch = root.querySelector('[data-time-form="branch"]').elements;
  branch.location.onchange = () => {
    const value = data.branches.find(item => item.id === Number(branch.location.value));
    branch.zone.value = value?.timeclock_zone || "";
    branch.jurisdiction.value = value?.timeclock_jurisdiction || "";
  };
  branch.location.onchange();
  timeclockPins(root, data, refresh);
  timeBindForms(root, (operation, values, form) => {
    if (operation === "schedule") return scheduleFields(form);
    if (operation === "break_policy") return {paid:values.paid === "on",unpaid:values.unpaid === "on"};
    return {...values,location:timeNumber(values.location)};
  }, refresh);
}

async function renderTimePeriods(root, data, refresh) {
  const panel = root.querySelector("section.panel");
  if (!panel) return;
  if (data.can_manage) {
    panel.innerHTML += `<p>Set the pay frequency and first period start under Pay schedules. Assign the schedule under Employees.
      ${data.schedule ? "Use Add a pay period below to save exact dates." : "Select a pay schedule in Filters to enter period dates."}</p>
      <button class="secondary" type="button" data-schedule-setup>Set up pay schedules</button>`;
    panel.onclick = event => {
      if (event.target.closest("[data-schedule-setup]")) document.querySelector('[data-time-section="settings"]').click();
    };
  }
  panel.innerHTML += timeTable(["Start","Through","Pay date","Status","Action"], data.periods.map(period => [
    esc(period.start_day),esc(period.end_day),esc(period.pay_day || "—"),period.closed ? (period.has_payroll ? "Closed" : "Legacy export") : period.locked ? "Payroll locked" : "Open",
    `<button data-time-period="${period.id}">View period</button>`
  ]),"No published pay periods for this schedule.");
  const period = data.period;
  if (period) {
    const cards = data.cards;
    panel.innerHTML += `<p>${cards.filter(card => card.is_approved).length} approved · ${cards.filter(card => !card.is_approved).length} awaiting review in this view</p>`;
    const summary = data.period_status;
    if (summary) panel.innerHTML += `<h3>Whole pay period</h3>
      <p>Approved workers ${esc(summary.approved.join(", ") || "—")}<br>
      Workers awaiting review ${esc(summary.unresolved.join(", ") || "—")}<br>
      Pending corrections ${summary.pending_corrections}<br>Missing rates ${esc(summary.missing_rates.join(", ") || "—")}</p>
      ${summary.workweek_crosses_period ? '<p class="sub">This pay period ends during a workweek. Review both parts of the week during payroll processing.</p>' : ""}`;
    if (data.can_manage) panel.innerHTML += `
      ${!period.locked ? timeForm("period",`<input type="hidden" name="id" value="${period.id}"><input type="hidden" name="schedule" value="${period.schedule}">
         <input type="hidden" name="start_day" value="${esc(period.start_day)}"><input type="hidden" name="end_day" value="${esc(period.end_day)}">
         <label>Pay date <input type="date" name="pay_day" value="${esc(period.pay_day || "")}"></label>`,"Update pay date") : ""}
      ${period.closed && !period.has_payroll ? timeForm("reopen",`<input type="hidden" name="id" value="${period.id}">
        <label>Reason for reopening <input name="reason" maxlength="500" required></label>`,"Reopen legacy export") : ""}
      <div data-time-exports></div>`;
  }
  if (data.can_manage && data.schedule) {
    const suggested = data.previews[0];
    panel.innerHTML += "<h3>Add a pay period</h3>" + timeForm("period",`<input type="hidden" name="schedule" value="${data.schedule}">
      <label>Start <input type="date" name="start_day" value="${esc(suggested?.start_day || "")}" required></label>
      <label>Through <input type="date" name="end_day" value="${esc(suggested?.end_day || "")}" required></label>
      <label>Pay date <input type="date" name="pay_day" value="${esc(suggested?.pay_day || "")}"></label>`,"Add period");
    const entry = [...panel.querySelectorAll('[data-time-form="period"]')].at(-1);
    if (data.previews.length) {
      const suggestions = document.createElement("label");
      suggestions.innerHTML = `Preview dates <select>${data.previews.map((item,index) => timeOption(index,item.start_day + " – " + item.end_day)).join("")}</select>`;
      entry.prepend(suggestions);
      suggestions.querySelector("select").onchange = event => {
        const selected = data.previews[Number(event.currentTarget.value)];
        for (const key of ["start_day","end_day","pay_day"]) entry.elements[key].value = selected[key] || "";
      };
    }
  }
  for (const button of panel.querySelectorAll("[data-time-period]")) button.onclick = () => {
    delete timeFilters.from;
    delete timeFilters.through;
    timeFilters.period = button.dataset.timePeriod;
    refresh();
  };
  timeBindForms(panel,(_operation,values) => ({...values,id:timeNumber(values.id),schedule:timeNumber(values.schedule),
    confirm_missing_rates:values.confirm_missing_rates === "on"}),refresh);
  if (period && data.can_manage) {
    const exports = await timeRead("exports",{period:period.id});
    const links = panel.querySelector("[data-time-exports]");
    if (links?.isConnected) links.innerHTML = exports.length ? "<h3>Prepared exports</h3>" +
      exports.map(item => `<p><a href="/api/timeclock/download?export=${item.id}">${item.kind === "employees" ? "Employee hours" : "Contractor hours"} CSV</a>
        · ${esc(timeLocal(item.generated,data.display_zone))} · ${esc(item.generated_by)}</p>`).join("") : "";
  }
}

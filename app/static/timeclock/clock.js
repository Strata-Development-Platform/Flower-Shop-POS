"use strict";

const el = id => document.getElementById(id);
const labels = {in: "Clock in", out: "Clock out", break_paid: "Start paid break",
  break_unpaid: "Start unpaid break", break_end: "End break", transfer_in: "Transfer in"};
const states = {off: "Off the clock", working: "Clocked in", on_break: "On break"};
let auth, setup, pending, timer, deadline, busy = false, generation = 0;
const androidApp = window.timeclockChrome?.appWindow;
// Android's standalone display mode alone cannot tell which app opened this page.
let installed = !androidApp && (navigator.standalone === true || matchMedia("(display-mode: standalone)").matches);
let installPrompt, useInstallAPI = typeof navigator.install === "function";

function updateClock() {
  const now = new Date();
  el("now").textContent = now.toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
  el("today").textContent = now.toLocaleDateString([], {weekday: "long", month: "long", day: "numeric"});
}
updateClock();
setInterval(updateClock, 1000);

function timestamp(seconds, timeZone) {
  return new Date(seconds * 1000).toLocaleString([], {
    timeZone, month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short"
  });
}

function message(text = "", error = false) {
  const output = el("feedback");
  output.hidden = !text;
  output.textContent = text;
  output.classList.toggle("error", error);
  if (text) output.focus();
}

async function request(operation, data) {
  const response = await fetch("/timeclock/api/" + operation, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
    cache: "no-store", redirect: "error", signal: AbortSignal.timeout?.(15000)
  });
  const result = await response.json();
  if (!response.ok) throw Object.assign(new Error(result.error || "Could not complete the request."), {status: response.status});
  return result;
}

function showSetup(nonce) {
  setup = nonce;
  el("heading").textContent = setup ? "Create your password" : "Sign in";
  el("username").readOnly = Boolean(setup);
  el("current").hidden = el("hint").hidden = Boolean(setup);
  el("setup").disabled = el("setup").hidden = el("back").hidden = !setup;
  el("verify").textContent = setup ? "Create password" : "Verify credentials";
  if (setup) requestAnimationFrame(() => el("new-password").focus());
}

function reset() {
  generation++;
  clearTimeout(timer);
  auth = pending = deadline = null;
  el("login").reset();
  el("shift").hidden = true;
  el("login").hidden = false;
  el("installation").hidden = installed;
  el("install-guide").hidden = true;
  el("install").hidden = false;
  el("hours").open = false;
  el("week-controls").ariaBusy = "false";
  el("week-range").textContent = "";
  el("invoice").value = "";
  for (const id of ["worker", "state", "last", "days", "total", "actions", "location", "job","gps-notice"]) el(id).replaceChildren();
  showSetup(null);
  message();
  lock(false);
}

function signOut() {
  if (auth && !pending) request("cancel", {nonce: auth.nonce}).catch(() => {});
  reset();
}
el("exit").onclick = signOut;
el("back").onclick = reset;
window.addEventListener("pagehide", reset);
document.addEventListener("visibilitychange", () => {
  if (deadline && Date.now() >= deadline) expire();
});

function expire() {
  const uncertain = Boolean(pending);
  signOut();
  message(uncertain ? "Sign in and check your last punch before trying again." : "Session expired. Please sign in again.", true);
}

function lock(value) {
  busy = value;
  el("week-controls").disabled = busy || Boolean(pending) || el("week-controls").ariaBusy === "true";
  for (const id of ["verify", "back", "exit", "username", "password", "new-password", "confirm-password"]) el(id).disabled = busy;
  el("location").disabled = busy || Boolean(pending) || auth?.locations.length === 1;
  el("job").disabled = el("invoice").disabled = busy || Boolean(pending);
  for (const button of el("actions").children) {
    button.disabled = busy || Boolean(pending && pending.action !== button.value);
    button.textContent = pending?.action === button.value ? (busy ? "Saving…" : "Retry same punch") : labels[button.value];
  }
}

function hours(seconds, separator = " ") {
  if (!Number.isFinite(seconds)) return "—";
  const minutes = Math.round(seconds / 60);
  const decimal = (Math.round(seconds / 36) / 100).toFixed(2);
  const duration = Math.floor(minutes / 60) + "h " + String(minutes % 60).padStart(2, "0") + "m";
  return `${decimal} h${separator}(${duration})`;
}

function showShift(data) {
  auth = data;
  deadline = Date.now() + auth.expires_in * 1000;
  timer = setTimeout(expire, auth.expires_in * 1000);
  el("login").reset();
  el("login").hidden = el("installation").hidden = true;
  el("shift").hidden = false;
  el("worker").textContent = auth.worker;
  el("state").textContent = states[auth.status];
  const last = auth.last_punch;
  el("last").textContent = last ? "Last punch · " + labels[last.action] + " · " +
    timestamp(last.at, last.display_zone) + " · " + last.location : "No previous punches";
  if (auth.locations.length > 1) el("location").add(new Option("Choose a location", ""));
  for (const loc of auth.locations) el("location").add(new Option(loc.name, loc.id));
  el("job-label").hidden = !auth.actions.includes("in") || !auth.jobs.length;
  el("job").add(new Option("No job selected", ""));
  for (const job of auth.jobs) el("job").add(new Option(job, job));
  el("invoice-label").hidden = !auth.actions.includes("in") || auth.relationship !== "contractor";
  const notice = el("gps-notice");
  notice.hidden = !auth.actions.some(action=>action==="in" || action==="out");
  notice.textContent = auth.sample ? "Demo punches use the sample shop address. Your location stays private." :
    "Clocking in and out each require a fresh location. Your phone shares one reading with the shop per punch. " +
    "If enabled, Geocodio receives coordinates for address lookup and retries. " +
    "Timeclock does not track you during the shift.";
  for (const action of auth.actions) {
    const button = document.createElement("button");
    button.value = action;
    button.textContent = labels[action];
    if (action.startsWith("break_") && action !== "break_end") button.className = "secondary";
    el("actions").append(button);
  }
  showWeek(data.week);
  window.scrollTo(0, 0);
}

function showWeek(week) {
  auth.week = week;
  const format = new Intl.DateTimeFormat("en-US", {month:"short", day:"numeric", year:"numeric", timeZone:"UTC"});
  el("week-range").textContent = format.formatRange(new Date(week.start_day), new Date(week.end_day));
  for (const button of el("week-controls").querySelectorAll("button")) {
    button.disabled = !week[button.dataset.week];
    if (button.dataset.week === "current") button.disabled = week.current === week.start_day;
  }
  el("total").textContent = `Worked ${hours(week.worked)}\nPaid ${hours(week.paid)}`;
  el("days").replaceChildren();
  for (const day of week.days) {
    const row = el("days").insertRow();
    const label = document.createElement("th");
    label.scope = "row";
    label.textContent = day.label;
    row.append(label);
    row.insertCell().textContent = hours(day.worked, "\n");
    row.insertCell().textContent = hours(day.paid, "\n");
  }
}

el("week-controls").onclick = async event => {
  const controls = el("week-controls");
  const week = auth?.week[event.target.dataset.week];
  if (!week || controls.disabled) return;
  if (Date.now() >= deadline) return expire();
  const current = generation;
  controls.disabled = true;
  controls.ariaBusy = "true";
  message();
  try {
    const result = await request("week", {nonce:auth.nonce, week});
    if (generation !== current || busy || pending) return;
    if (Date.now() >= deadline) return expire();
    showWeek(result.week);
    el("hours").open = true;
  } catch (error) {
    if (generation !== current || busy || pending) return;
    if (error.status === 403) return expire();
    message("Could not load that week. Please try again.", true);
  } finally {
    if (generation === current) {
      controls.ariaBusy = "false";
      controls.disabled = busy || Boolean(pending);
    }
  }
};

el("login").onsubmit = async event => {
  event.preventDefault();
  if (busy || auth) return;
  const current = generation;
  const data = {username: el("username").value.trim(), password: el("password").value};
  if (setup) {
    data.nonce = setup;
    data.new_password = el("new-password").value;
    data.confirm_password = el("confirm-password").value;
    if (data.new_password !== data.confirm_password) return message("The two passwords must match.", true);
  }
  el("password").value = el("new-password").value = el("confirm-password").value = "";
  lock(true);
  message();
  try {
    const result = await request("verify", data);
    if (current !== generation) return;
    if (result.setup) {
      el("username").value = data.username;
      showSetup(result.nonce);
    } else {
      showShift(result);
      if (setup) message("Timeclock password created. Choose a shift action below.");
    }
  } catch (error) {
    if (current !== generation) return;
    if (setup && error.status !== 400) reset();
    message(error.status ? error.message : "Could not verify. Check your connection and sign in again.", true);
  } finally {
    if (current === generation) lock(false);
  }
};

function readPosition() {
  return new Promise((resolve,reject)=>{
    const fail = text=>reject(Object.assign(new Error(text), {status:400}));
    if (!navigator.geolocation) return fail("Location is unavailable on this device. Use the shared shop timeclock.");
    navigator.geolocation.getCurrentPosition(position=>{
      const {latitude,longitude,accuracy} = position.coords;
      resolve({latitude,longitude,accuracy,captured:Math.floor(position.timestamp/1000)});
    },error=>fail(error.code===1 ?
      "Location permission is required. Allow precise location for this site, then try again." :
      "Unable to get a fresh location. Check Location Services and try again or use the shared shop timeclock."),
      {enableHighAccuracy:true,maximumAge:0,timeout:15000});
  });
}

el("punch").onsubmit = async event => {
  event.preventDefault();
  if (busy || !auth || !event.submitter) return;
  if (Date.now() >= deadline) return expire();
  const current = generation;
  message();
  lock(true);
  try {
    if (!pending) {
      const action = event.submitter.value;
      const entry = {nonce:auth.nonce, request_key:crypto.randomUUID(), action,
        location:Number(el("location").value), job:el("job").value, invoice:el("invoice").value.trim()};
      if ((action==="in" || action==="out") && !auth.sample) {
        message(action==="in" ? "Getting your clock-in location…" : "Getting your clock-out location…");
        entry.gps = await readPosition();
        if (current !== generation) return;
        if (Date.now() >= deadline) return expire();
      }
      pending = entry;
    }
    const loc = auth.locations.find(item => item.id === pending.location);
    message("Saving punch…");
    const result = await request("punch", pending);
    if (current !== generation) return;
    if (result.action !== pending.action || !result.at) throw new Error();
    reset();
    const stamp = (result.action==="in" || result.action==="out") ? " · " + (result.address || "GPS saved, address pending") : "";
    const receipt = labels[result.action] + " saved · " + timestamp(result.at, loc.display_zone) + " · " + loc.name;
    message(receipt + stamp);
    if (stamp) setTimeout(()=>{
      if (el("feedback").textContent === receipt + stamp) el("feedback").textContent=receipt;
    },15000);
  } catch (error) {
    if (current !== generation) return;
    if (!pending || (error.status && error.status < 500)) {
      pending = null;
      if (error.status !== 400) reset();
      message(error.message, true);
    } else {
      message("No confirmation received. Check your connection and retry the same punch.", true);
    }
  } finally {
    if (current === generation) lock(false);
  }
};

const installation = el("installation"), guide = el("install-guide"), installNow = el("install-now");
const android = /Android/i.test(navigator.userAgent);
const apple = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
  (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
el("android-steps").hidden = !android;
el("apple-steps").hidden = !apple;
el("desktop-steps").hidden = android || apple;
if (androidApp) {
  el("install").textContent = "Missing the Timeclock icon?";
  el("install-steps").replaceChildren(window.timeclockChrome.controls());
} else if (window.timeclockChrome) {
  // Some embedded tabs report browser mode despite having no address bar.
  const help = document.createElement("details");
  help.innerHTML = "<summary>No Chrome menu?</summary>";
  help.append(window.timeclockChrome.controls());
  el("android-steps").before(help);
}

function updateInstallGuide(status) {
  if (androidApp) {
    installNow.hidden = true;
    el("install-status").textContent = "If Timeclock is in your app list, drag its icon to your home screen. Otherwise, open it in Chrome to install.";
    return;
  }
  installNow.hidden = !useInstallAPI && !installPrompt;
  el("install-status").textContent = status || (installNow.hidden ?
    "Use your browser menu to add the Timeclock icon." : "Tap Install Timeclock App and confirm in your browser.");
}

function openInstallGuide() {
  el("login").reset();
  showSetup(null);
  message();
  el("login").hidden = el("install").hidden = true;
  installation.hidden = guide.hidden = false;
  updateInstallGuide();
  el("install-title").focus();
}

function finishInstall() {
  installed = true;
  installPrompt = null;
  installation.hidden = true;
  if (!guide.hidden && !auth) {
    guide.hidden = true;
    el("login").hidden = false;
    message("Timeclock is ready. Look for Timeclock in your apps.");
  }
}

installation.hidden = installed;
if (location.hash === "#installation" || new URLSearchParams(location.search).get("install") === "1") {
  // A home-screen shortcut should return to sign-in, never to the installer.
  history.replaceState(null, "", location.pathname);
  openInstallGuide();
}
window.addEventListener("beforeinstallprompt", event => {
  event.preventDefault();
  installPrompt = event;
  if (!guide.hidden) updateInstallGuide();
});
window.addEventListener("appinstalled", finishInstall);
el("install-close").onclick = () => {
  reset();
  el("username").focus();
};
el("install").onclick = () => {
  if (busy || auth) return;
  openInstallGuide();
  if (!installNow.hidden) requestInstall();
};
installNow.onclick = requestInstall;
async function requestInstall() {
  if (installNow.disabled || guide.hidden) return;
  installNow.disabled = true;
  const prompt = installPrompt;
  try {
    if (useInstallAPI) {
      await navigator.install();
      finishInstall();
      return;
    }
    if (!prompt) return;
    installPrompt = null;
    const result = await prompt.prompt() || await prompt.userChoice;
    if (!guide.hidden) updateInstallGuide(result?.outcome === "accepted" ?
      "Installation requested. Look for Timeclock in your apps." : "Installation dismissed. You can use the steps below.");
  } catch {
    useInstallAPI = false;
    if (!guide.hidden) updateInstallGuide("Installation didn’t finish. Try the steps below.");
  } finally {
    installNow.disabled = false;
  }
}
if ("serviceWorker" in navigator && location.pathname === "/timeclock") {
  navigator.serviceWorker.register("/timeclock/worker.js", {scope: "/timeclock"})
    .catch(() => { /* Manual installation instructions remain available. */ });
}

/* Incoming wire orders and provider settlement accounting. */
"use strict";

let fsnAlertState = null;
let fsnAudio = null;
let fsnPollRunning = false;
let fsnReviewAfterAccept = null;
let fsnInboxRequest = 0;
let fsnConfirmationTimer;

function scheduleFsnConfirmation() {
  if (fsnConfirmationTimer) clearTimeout(fsnConfirmationTimer);
  fsnConfirmationTimer = fsnReviewAfterAccept ? setTimeout(() => pollFsnAlerts(true), 1000) : null;
}
const FSN_TONES = {chime: [660, 880], bell: [784, 523], urgent: [880, 1047, 880],
  "shop-bell": [1568, 2093, 1568, 2093, 1568, 2093],
  "shop-alarm": [740, 1480, 740, 1480, 740, 1480], silent: []};
const FSN_GAIN = {standard: .11, loud: .44, maximum: .8};
const FSN_BELLS = {
  "counter-bell": {notes:[[1047,0]],partials:[1,2.756,5.404,8.933],decay:2.6},
  "double-bell": {notes:[[1047,0],[1047,.38]],partials:[1,2.756,5.404,8.933],decay:2.1},
  "door-chime": {notes:[[659,0],[523,.48]],partials:[1,2,3.01,4.2],decay:1.9},
  "garden-chimes": {notes:[[784,0],[988,.23],[1175,.46],[1568,.69]],partials:[1,2.01,4.03,6.1],decay:1.5},
};
const FSN_SPOKEN = {"youve-got-order":"You've got a new order!", "order-received":"New order received. Please review your orders.",
  "attention-order":"Attention please. A new order is waiting."};
const fsnSoundSources = new Set();
let fsnSpeech = null;
let fsnSpeechTimer = null;
let fsnSoundGeneration = 0;
let fsnPlaybackPurpose = null;

function fsnVolumePercent(value) {
  if (value === "standard") return 14;
  if (value === "loud" || value == null) return 55;
  if (value === "maximum") return 100;
  const number = Number(value);
  return Number.isFinite(number) ? Math.max(0,Math.min(100,number)) : 55;
}

function stopFsnSound() {
  ++fsnSoundGeneration;
  fsnPlaybackPurpose=null;
  if (fsnSpeechTimer !== null) {clearTimeout(fsnSpeechTimer);fsnSpeechTimer=null;}
  if (fsnSpeech) {globalThis.speechSynthesis?.cancel();fsnSpeech=null;}
  for (const source of fsnSoundSources) {try {source.stop();} catch { /* Already ended. */ }}
  fsnSoundSources.clear();
}

function trackFsnSource(source, envelope) {
  fsnSoundSources.add(source);
  source.onended=()=>{fsnSoundSources.delete(source);source.disconnect?.();envelope?.disconnect?.();};
  return source;
}

function playFsnBell(kind, peak, start=fsnAudio.currentTime) {
  const bell=FSN_BELLS[kind] || FSN_BELLS['counter-bell'];
  for(const [frequency,offset] of bell.notes) {
    // Inharmonic partials and independently decaying overtones model struck metal,
    // rather than a sequence of plain notification beeps. Keep headroom when rings overlap.
    bell.partials.forEach((ratio,index)=>{
      const envelope=fsnAudio.createGain(), tone=trackFsnSource(fsnAudio.createOscillator(),envelope);
      const time=start+offset, duration=bell.decay/(1+index*.42), strength=peak*[.46,.23,.12,.06][index];
      tone.type='sine';tone.frequency.value=frequency*ratio;
      envelope.gain.setValueAtTime(.00001,time);
      envelope.gain.exponentialRampToValueAtTime(Math.max(.00002,strength),time+.004);
      envelope.gain.exponentialRampToValueAtTime(.00001,time+duration);
      tone.connect(envelope).connect(fsnAudio.destination);
      tone.start(time);tone.stop(time+duration+.02);
    });
  }
}

function playFsnSpeech(sound, percent, peak) {
  const synthesis=globalThis.speechSynthesis, Utterance=globalThis.SpeechSynthesisUtterance;
  // An audible bell remains available on devices without speech support.
  playFsnBell('counter-bell',peak*.7);
  if(!synthesis || !Utterance)return;
  const generation=fsnSoundGeneration;
  fsnSpeechTimer=setTimeout(()=>{
    fsnSpeechTimer=null;
    if(generation!==fsnSoundGeneration)return;
    const message=new Utterance(FSN_SPOKEN[sound]);
    message.lang='en-US';message.volume=percent/100;message.rate=.96;message.pitch=1;
    const voices=synthesis.getVoices?.() || [];
    const voice=voices.find(v=>v.localService && /^en[-_]US$/i.test(v.lang))
      || voices.find(v=>v.default && /^en\b/i.test(v.lang)) || voices.find(v=>/^en\b/i.test(v.lang));
    if(voice)message.voice=voice;
    fsnSpeech=message;
    const clear=()=>{if(fsnSpeech===message)fsnSpeech=null;};
    message.onend=clear;message.onerror=clear;
    try{synthesis.speak(message);}catch{clear();}
  },260);
}

function wireMoney(cents, currency) {
  if (cents == null) return "—";
  return currency ? new Intl.NumberFormat("en-US", {style: "currency", currency}).format(cents / 100)
    : (cents / 100).toFixed(2);
}

function playFsnTone(sound, alertVolume = "loud", purpose = "alert") {
  stopFsnSound();
  if (fsnAudio?.state !== "running") return;
  const percent=fsnVolumePercent(alertVolume);
  if(percent===0 || sound==='silent')return;
  fsnPlaybackPurpose=purpose;
  const peak = FSN_GAIN[alertVolume] ?? .8*percent/100;
  if(FSN_BELLS[sound]) {playFsnBell(sound,peak);return;}
  if(FSN_SPOKEN[sound]) {playFsnSpeech(sound,percent,peak);return;}
  const start = fsnAudio.currentTime;
  const shop = sound === "shop-bell" || sound === "shop-alarm";
  const step = shop ? .52 : .19, duration = shop ? .43 : .17;
  for (const [index, frequency] of (FSN_TONES[sound] ?? FSN_TONES.urgent).entries()) {
    const time = start + index * step;
    const volume = fsnAudio.createGain();
    const tone = trackFsnSource(fsnAudio.createOscillator(),volume);
    tone.frequency.value = frequency;
    tone.type = shop ? "square" : "sine";
    volume.gain.setValueAtTime(.001, time);
    volume.gain.exponentialRampToValueAtTime(peak, time + .02);
    if (shop) volume.gain.setValueAtTime(peak, time + duration - .07);
    volume.gain.exponentialRampToValueAtTime(.001, time + duration - .01);
    tone.connect(volume).connect(fsnAudio.destination);
    tone.start(time);
    tone.stop(time + duration);
  }
}

function playFsnAlert() {
  if (fsnAlertState?.alert_enabled !== false && fsnAlertState?.alerts.length
      && fsnAlertState.alert_sound!=='silent' && fsnVolumePercent(fsnAlertState.alert_volume)>0) {
    playFsnTone(fsnAlertState.alert_sound, fsnAlertState.alert_volume);
  }
}

function updateFsnSoundButtons() {
  const hide = fsnAudio?.state === "running" || fsnAlertState?.alert_enabled === false || fsnAlertState?.alert_sound === "silent" || fsnVolumePercent(fsnAlertState?.alert_volume)===0;
  for (const button of $$("#fsn-enable-sound, #fsn-inbox-sound")) button.hidden = hide;
}

async function enableFsnSound(quiet = false) {
  try {
    fsnAudio ||= new AudioContext();
    await fsnAudio.resume();
    updateFsnSoundButtons();
  } catch {
    if (!quiet) toast("The browser could not enable the FSN alert sound.", false);
  }
}

function armFsnSound() {
  if (fsnAlertState?.alert_enabled === false || fsnAlertState?.alert_sound === "silent" || fsnVolumePercent(fsnAlertState?.alert_volume)===0 || fsnAudio?.state === "running") return;
  void enableFsnSound(true);
}

async function previewFsnSound(sound, volume) {
  await enableFsnSound();
  playFsnTone(sound, volume, "preview");
}

function displayFsnAlerts(data) {
  const wasMuted = fsnAlertState?.alert_enabled === false || fsnAlertState?.alert_sound === "silent" || fsnVolumePercent(fsnAlertState?.alert_volume)===0;
  const changed = fsnAlertState && (fsnAlertState.alert_sound!==data.alert_sound || fsnAlertState.alert_volume!==data.alert_volume);
  const previous = new Set((fsnAlertState && fsnAlertState.environment === data.environment ? fsnAlertState.alerts : [])
    .map(row => row.order_id + ":" + row.revision));
  fsnAlertState = data;
  if(fsnPlaybackPurpose==='alert' && (!data.alerts.length || data.alert_enabled===false || data.alert_sound==='silent' || fsnVolumePercent(data.alert_volume)===0 || changed))stopFsnSound();
  if (globalThis.navigator?.userActivation?.hasBeenActive) armFsnSound();
  const banner = $("#fsn-order-alert");
  const menu = $("#nav-wire-services");
  menu.querySelector('[data-wire-provider="fsn"]').hidden = !data.enabled;
  menu.hidden = !menu.querySelector("[data-wire-provider]:not([hidden])");
  if (typeof syncSettingsNavigation === "function") syncSettingsNavigation();
  else if (menu.hidden) menu.open = false;
  updateFsnSoundButtons();
  banner.hidden = !data.alerts.length;
  const count = data.alerts.length;
  const message = count === 1 ? "1 FSN order is waiting for approval"
    : (count === 100 ? "100+" : count) + " FSN orders are waiting for approval";
  const heading = $("#fsn-order-alert-message");
  const label = data.environment === "development" ? "Test inbox · " + message : message;
  if (!banner.hidden && heading.textContent !== label) heading.textContent = label;
  if (!banner.hidden && (wasMuted || data.alerts.some(row => !previous.has(row.order_id + ":" + row.revision)))) playFsnAlert();
}

function fsnInboxPath(alertsOnly = false) {
  const query = new URLSearchParams();
  if (alertsOnly) query.set("alerts", "1");
  const pending = fsnReviewAfterAccept;
  if (pending && state.tab === "fsn-orders" && pending.target.isConnected && pending.location === activeStaff.location) {
    query.set("review_order", pending.orderId);
  } else if (pending) fsnReviewAfterAccept = null;
  const search = query.toString();
  return "/api/fsn/inbox" + (search ? "?" + search : "");
}

async function reviewAcceptedFsnOrder(target, data) {
  const pending = fsnReviewAfterAccept;
  if (!pending) return;
  if (pending.target !== target || !target.isConnected || state.tab !== "fsn-orders"
      || pending.location !== activeStaff.location || pending.environment !== data.environment || !data.enabled) {
    fsnReviewAfterAccept = null;
    return;
  }
  const row = data.review_order || data.rows.find(row => row.order_id === pending.orderId);
  if (!row) return;
  if (row.order_id !== pending.orderId || row.revision !== pending.revision
      || ["rejected", "unavailable", "review"].includes(row.state)) {
    fsnReviewAfterAccept = null;
    return;
  }
  if (row.state !== "accepted" || !Number.isSafeInteger(row.entity_id) || row.entity_id <= 0) return;
  // Only this browser's explicit acceptance opens the saved order, once FSN confirms it.
  fsnReviewAfterAccept = null;
  try { await openOrder(row.entity_id, () => show("fsn-orders"), null, {previewTicket: true}); }
  catch (error) { toast("FSN accepted the order, but its ticket could not be opened. Use Open POS order in the inbox. " + error.message, false); }
}

async function pollFsnAlerts(confirmationOnly = false) {
  if (fsnPollRunning) return;
  fsnPollRunning = true;
  try {
    const inbox = state.tab === "fsn-orders" ? $("#fsn-inbox-body") : null;
    const updateDetails = !confirmationOnly && inbox && !inbox.contains(document.activeElement) && !inbox.dataset.busy;
    const pending = fsnReviewAfterAccept;
    const data = await jget(fsnInboxPath(!updateDetails));
    displayFsnAlerts(data);
    if (updateDetails && state.tab === "fsn-orders" && inbox.isConnected
        && !inbox.contains(document.activeElement) && !inbox.dataset.busy) {
      showFsnRows(inbox, data);
    }
    // A focused inbox skips repainting, but the alerts response still includes review_order.
    if (pending && pending === fsnReviewAfterAccept && pending.target === inbox && !inbox.dataset.busy) {
      await reviewAcceptedFsnOrder(inbox, data);
    }
  } catch {
    // Keep an outstanding alert visible until the server confirms acknowledgment.
  } finally {
    fsnPollRunning = false;
    scheduleFsnConfirmation();
  }
}

function startFsnOrderAlerts() {
  if (!mayOpen("fsn-orders")) return;
  document.addEventListener("pointerdown", armFsnSound, {capture: true, passive: true});
  document.addEventListener("keydown", armFsnSound, {capture: true, passive: true});
  if (globalThis.navigator?.userActivation?.hasBeenActive) armFsnSound();
  $("#fsn-enable-sound").onclick = async () => { await enableFsnSound(); playFsnAlert(); };
  $("#fsn-acknowledge").onclick = async event => {
    const button = event.currentTarget;
    if (!fsnAlertState?.alerts.length) return;
    const {environment, alerts} = fsnAlertState;
    button.disabled = true;
    try {
      await jpost("/api/fsn/acknowledge", {environment, alerts});
      displayFsnAlerts(await jget("/api/fsn/inbox?alerts=1"));
    } catch (error) {
      toast(error.message, false);
    } finally {
      button.disabled = false;
    }
  };
  void pollFsnAlerts();
  setInterval(pollFsnAlerts, 5000);
  setInterval(playFsnAlert, 12000);
}

const FSN_ORDER_STATES = {
  phone_cancelled: "Cancelled by phone with FSN",
  pending: "Waiting for approval", accepting: "Accepting in FSN", rejecting: "Rejecting in FSN",
  accepted: "Accepted", rejected: "Rejected", unavailable: "Removed from FSN inbox", review: "Check in FSN",
};

function fsnContact(person) {
  return [person.name, person.attention, person.address, [person.city, person.state, person.zip].filter(Boolean).join(" "),
    person.phone, person.alternate_phone ? "Alternate phone: " + person.alternate_phone : ""].filter(Boolean).map(esc).join("<br>");
}

function showFsnRows(target, data) {
  const {rows, enabled, environment, error, last_check: lastCheck} = data;
  const contentKey = JSON.stringify([rows, enabled, environment, error]);
  const check = $("#fsn-inbox-check");
  check.textContent = lastCheck ? "Last checked " + new Date(lastCheck).toLocaleString() : "";
  if (target.fsnContent === contentKey) return;
  target.fsnContent = contentKey;
  const open = new Set([...target.querySelectorAll("details[open]")].map(entry => entry.dataset.fsnOrder));
  const location = activeStaff.locations.find(loc => loc.id === activeStaff.location);
  target.innerHTML = `
    ${enabled ? (environment === "development" ? '<p class="sub">Development test orders</p>' : "")
      : '<p>Enable Flower Shop Network in Administration → Wire Services.</p>'}
    ${error ? `<p class="notice" role="alert">${esc(error)}</p>` : ""}
    ${enabled && !rows.length ? "<p>No FSN orders in this inbox.</p>" : ""}
    ${rows.map(row => {
      const order = row.details;
      const summary = [FSN_ORDER_STATES[row.state], row.confirmed_at ? "Delivery confirmed in FSN" :
        row.delivered_day ? "Delivery confirmation pending" : null].filter(Boolean).join(" · ");
      const locationName = location?.name || "";
      const acceptBlocked = row.accept_blocked || (!locationName ? "Select a location to accept this order." : "");
      return `<details class="panel fsn-incoming-order" data-fsn-order="${esc(row.order_id)}"
          ${open.has(row.order_id) || (rows.length === 1 && row.state === "pending") ? "open" : ""}>
        <summary><strong>FSN #${esc(row.order_id)}</strong> · ${esc(order.recipient.name || order.sender.name)}
          · ${esc(order.delivery_date || "Date unavailable")} · ${esc(summary)}</summary>
        <div class="fsn-order-parties"><p><strong>Sender</strong><br>${fsnContact(order.sender)}</p>
          <p><strong>Recipient</strong><br>${fsnContact(order.recipient)}</p></div>
        <ul>${order.items.map(item => `<li><strong>${esc(item.name || item.description)}</strong>
          ${item.name && item.description ? `<div class="fsn-multiline">${esc(item.description)}</div>` : ""}
          ${item.price_cents == null ? "" : `<span class="sub">${esc(wireMoney(item.price_cents, order.currency))}</span>`}</li>`).join("")}</ul>
        ${fsnReferenceProducts(order.items, row.entity_id, order.currency)}
        <p>Fill value ${esc(wireMoney(order.fill_cents, order.currency))} · Expected payout ${esc(wireMoney(order.payout_cents, order.currency))}</p>
        ${[["Occasion", order.occasion], ["Card message", order.card], ["Instructions", order.instructions],
            ["FSN resend", order.resend], ["FSN contact", order.contact_message]].filter(([, value]) => value)
          .map(([label, value]) => `<p><strong>${label}</strong><br><span class="fsn-multiline">${esc(value)}</span></p>`).join("")}
        ${row.error ? `<p class="notice">${esc(row.error)}</p>` : ""}
        ${fsnReviewAfterAccept?.target === target && fsnReviewAfterAccept.orderId === row.order_id && row.state === "accepting"
          ? '<p class="sub" role="status">Waiting for FSN confirmation. The saved ticket will open here for review and printing.</p>' : ""}
        ${row.state === "pending" ? `
          ${acceptBlocked ? `<p class="notice">${esc(acceptBlocked)}</p>` : ""}
          <div class="bar"><button type="button" data-fsn-accept ${acceptBlocked ? "disabled" : ""}>
            ${locationName ? "Accept at " + esc(locationName) : "Accept"}</button>
            <button type="button" class="secondary" data-fsn-show-reject>Reject</button></div>
          <form class="fsn-rejection" hidden><label>Reason for rejection
            <textarea name="reason" maxlength="500" required></textarea></label>
            <button type="submit" class="danger">Send rejection to FSN</button></form>` : ""}
        ${activeStaff.admin && ["pending", "accepted", "review", "unavailable"].includes(row.state) ?
          '<button type="button" class="secondary" data-fsn-phone-cancel>Remove order cancelled with FSN</button>' : ""}
        ${row.reference ? `<button type="button" class="secondary" data-fsn-local="${row.entity_id}">Open POS order ${esc(row.reference)}</button>` : ""}
      </details>`;
    }).join("")}`;
  bindFsnReferenceImages(target);
  for (const section of target.querySelectorAll("[data-fsn-order]")) {
    const row = rows.find(item => item.order_id === section.dataset.fsnOrder);
    const link = section.querySelector("[data-fsn-local]");
    if (link) link.onclick = () => openOrder(row.entity_id);
    const remove = section.querySelector("[data-fsn-phone-cancel]");
    if (remove) remove.onclick = async () => {
      if (target.dataset.busy || !confirm("Confirm FSN already cancelled order #" + row.order_id +
        " by phone. Remove it from the inbox and mark any linked POS ticket cancelled?")) return;
      target.dataset.busy = "1";
      remove.disabled = true;
      try {
        await jpost("/api/fsn/inbox/" + encodeURIComponent(row.order_id) + "/phone-cancel",
          {environment, revision: row.revision, confirmed: true});
        if (target.isConnected && state.tab === "fsn-orders") await renderFsnOrders();
      } catch (error) {
        toast(error.message, false);
      } finally {
        delete target.dataset.busy;
        remove.disabled = false;
      }
    };
    if (row.state !== "pending") continue;
    const accept = section.querySelector("[data-fsn-accept]");
    const reveal = section.querySelector("[data-fsn-show-reject]");
    const form = section.querySelector("form");
    const submit = form.querySelector("button");
    reveal.onclick = () => { form.hidden = !form.hidden; if (!form.hidden) form.elements.reason.focus(); };
    const decide = async (action, reason) => {
      if (target.dataset.busy) return;
      target.dataset.busy = "1";
      accept.disabled = reveal.disabled = submit.disabled = true;
      try {
        await jpost("/api/fsn/inbox/" + encodeURIComponent(row.order_id) + "/decision",
          {environment, revision: row.revision, action, reason});
        if (!target.isConnected || state.tab !== "fsn-orders" || activeStaff.location !== location?.id) return;
        if (action === "accept") fsnReviewAfterAccept = {
          target, orderId: row.order_id, revision: row.revision, environment, location: location.id,
        };
        await renderFsnOrders();
      } catch (error) {
        toast(error.message, false);
      } finally {
        delete target.dataset.busy;
        scheduleFsnConfirmation();
        accept.disabled = Boolean(row.accept_blocked || !location);
        reveal.disabled = submit.disabled = false;
      }
    };
    accept.onclick = () => decide("accept");
    form.onsubmit = event => { event.preventDefault(); if (form.reportValidity()) void decide("reject", form.elements.reason.value); };
  }
}

async function renderFsnOrders() {
  const request = ++fsnInboxRequest;
  const previous = $("#fsn-inbox-body");
  const pending = previous?.isConnected && fsnReviewAfterAccept?.target === previous ? fsnReviewAfterAccept : null;
  const data = await jget(fsnInboxPath());
  if (state.tab !== "fsn-orders" || request !== fsnInboxRequest || previous && !previous.isConnected) return;
  displayFsnAlerts(data);
  $("#view").innerHTML = `${pageHeading("FSN orders")}
    <div class="bar"><button class="secondary" id="fsn-inbox-refresh">Refresh inbox</button>
      <button class="secondary" id="fsn-inbox-sound">Enable alert sound</button>
      <span class="sub" id="fsn-inbox-check"></span></div><div id="fsn-inbox-body"></div>`;
  $("#fsn-inbox-refresh").onclick = () => renderFsnOrders().catch(error => toast(error.message, false));
  $("#fsn-inbox-sound").onclick = async () => { await enableFsnSound(); playFsnAlert(); };
  updateFsnSoundButtons();
  const target = $("#fsn-inbox-body");
  if (pending && fsnReviewAfterAccept === pending) {
    if (pending.target === previous) pending.target = target;
    else fsnReviewAfterAccept = null;
  }
  showFsnRows(target, data);
  await reviewAcceptedFsnOrder(target, data);
}

async function renderWireLedger(environment = "production", page = 1) {
  const data = await jget("/api/accounting/wire-ledger?" + new URLSearchParams({provider: "fsn", environment, page}));
  if (state.tab !== "wire-ledger") return;
  const displays = (row, field) => esc(wireMoney(row[field], row.currency));
  const totalPages = Math.max(1, Math.ceil(Math.max(data.total, data.outbound_total) / data.page_size));
  $("#view").innerHTML = `${pageHeading("Wire Service ledger")}
    <section class="panel"><h2>${esc(data.label)}</h2>
      <div class="bar"><label>Environment <select id="wire-ledger-environment">
        <option value="production">Production</option><option value="development">Development</option>
      </select></label></div>
      ${data.balances.map(row => `<p><strong>${esc(row.currency || "Currency unavailable")}</strong>
        · Expected ${displays(row, "payout_cents")} · Received ${displays(row, "received_cents")}
        · Known outstanding ${displays(row, "remaining_known_cents")}
        ${row.unknown_payouts ? "· Payout unavailable on " + row.unknown_payouts + " order(s)" : ""}</p>`).join("")}
      <div class="table-scroll"><table class="grid">
        <thead><tr><th>FSN order</th><th>POS order</th><th>Fill value</th><th>Expected payout</th>
          <th>Received</th><th>Remaining</th><th>FSN reference</th><th>Settlements</th></tr></thead>
        <tbody>${data.rows.map(row => `<tr><td>${esc(row.order_id)}</td><td>${row.reference && mayOpen("orders")
              ? `<button type="button" class="text-button" data-wire-order="${row.entity_id}">${esc(row.reference)}</button>`
              : esc(row.reference || "—")}</td>
            <td>${displays(row, "fill_cents")}</td><td>${displays(row, "payout_cents")}</td>
            <td>${displays(row, "received_cents")}</td><td>${displays(row, "remaining_cents")}</td>
            <td>${row.split_percent != null ? 'Original split ' + esc(row.split_percent) + '%' : 'Split not supplied'}
              ${row.provider_reference?.checked_at ? `<details><summary>Latest provider reference</summary>
                <p>Split ${row.provider_reference.split_percent == null ? 'Not supplied' : esc(row.provider_reference.split_percent) + '%'} ·
                Expected payout ${esc(wireMoney(row.provider_reference.payout_cents, row.provider_reference.currency))} ·
                Provider charge ${esc(wireMoney(row.provider_reference.charge_cents, row.provider_reference.currency))}</p>
                <p class="sub">As of ${esc(new Date(row.provider_reference.checked_at).toLocaleString())}. Reference only; recorded balances are unchanged.</p></details>` : ''}</td>
            <td><details><summary>${row.payments.length} recorded</summary>
              ${row.payments.length ? `<ul>${row.payments.map(payment =>
                `<li>${esc(payment.received_on)} · ${esc(wireMoney(payment.cents, row.currency))} · ${esc(payment.reference)}</li>`).join("")}</ul>` : ""}
              ${activeStaff.admin && row.currency ? `<form class="wire-settlement-form" data-wire-settlement="${esc(row.order_id)}">
                <label>Amount received (${esc(row.currency)}) <input name="amount" type="number" step=".01" min=".01" required></label>
                <label>Date received <input name="received_on" type="date" required></label>
                <label>Deposit reference <input name="reference" maxlength="150" required></label>
                <button type="submit">Record settlement</button>
              </form>` : ""}
            </details></td></tr>`).join("") || '<tr><td colspan="8">No accepted orders for this environment.</td></tr>'}</tbody></table></div>
      <h3>Outbound provider charges</h3>
      ${data.outbound.length ? searchTable(["FSN order", "POS ticket", "Fill value", "Provider charge", "Status"], data.outbound.map(row =>
        `<tr><td>${esc(row.remote_id)}</td><td>${row.entity_id && mayOpen("orders")
          ? `<button type="button" class="text-button" data-wire-order="${row.entity_id}">${esc(row.pos_reference)}</button>`
          : esc(row.pos_reference)}</td><td>${displays(row, "fill_cents")}</td>
          <td>${displays(row, "charge_cents")}</td><td>${esc(row.remote_status || "Sent")}</td></tr>`).join(""))
        : "<p>No outbound provider charges on this page.</p>"}
      <div class="bar"><button id="wire-ledger-prev" ${page <= 1 ? "disabled" : ""}>Previous</button>
        <span>Page ${page} of ${totalPages}</span><button id="wire-ledger-next" ${page >= totalPages ? "disabled" : ""}>Next</button></div>
    </section>`;
  const refresh = (env, next) => renderWireLedger(env, next).catch(error => toast(error.message, false));
  $("#wire-ledger-environment").value = environment;
  $("#wire-ledger-environment").onchange = event => refresh(event.target.value, 1);
  $("#wire-ledger-prev").onclick = () => refresh(environment, page - 1);
  $("#wire-ledger-next").onclick = () => refresh(environment, page + 1);
  for (const link of $$("[data-wire-order]")) link.onclick = () => openOrder(Number(link.dataset.wireOrder));
  for (const form of $$("[data-wire-settlement]")) {
    const key = [...crypto.getRandomValues(new Uint8Array(16))].map(byte => byte.toString(16).padStart(2, "0")).join("");
    form.onsubmit = async event => {
      event.preventDefault();
      const button = form.querySelector("button");
      if (button.disabled || !form.reportValidity()) return;
      const values = Object.fromEntries(new FormData(form));
      button.disabled = true;
      try {
        await jpost("/api/accounting/wire-ledger/settlement", {...values, provider: "fsn", environment,
          order_id: form.dataset.wireSettlement, request_key: key});
        toast("Wire settlement recorded.");
        await renderWireLedger(environment, page);
      } catch (error) {
        toast(error.message, false);
      } finally {
        button.disabled = false;
      }
    };
  }
}

function renderFsnFlorists() {
  $("#view").innerHTML = `${pageHeading("Find FSN florists")}
    <section class="panel">
      <form id="fsn-florist-search" class="bar">
        <label>City <input name="city" maxlength="100" autocomplete="off"></label>
        <label>State or province <input name="state" maxlength="2" size="3" autocomplete="off"></label>
        <label>ZIP or postal code <input name="postal" maxlength="10" size="10" autocomplete="off"></label>
        <label>Order amount <input name="amount" type="number" min=".01" step=".01" inputmode="decimal"></label>
        <button type="submit">Search florists</button>
      </form>
      <p class="sub">Enter a city and state or a ZIP or postal code. An order amount filters for eligible florists.</p>
      <p id="fsn-florist-status" role="status"></p>
      <div id="fsn-florist-results"></div>
    </section>`;
  const form = $("#fsn-florist-search"), button = form.querySelector("button");
  const status = $("#fsn-florist-status"), results = $("#fsn-florist-results");
  form.onsubmit = async event => {
    event.preventDefault();
    if (button.disabled) return;
    const values = Object.fromEntries(new FormData(form));
    button.disabled = true;
    status.textContent = "Searching Flower Shop Network…";
    results.replaceChildren();
    try {
      const data = await jpost("/api/fsn/florists/search", values);
      if (!form.isConnected) return;
      const count = data.rows.length;
      status.textContent = count ? (data.truncated ? "Showing the first " : "Found ") + count
        + (count === 1 ? " florist." : " florists.") : "No florists matched.";
      if (!count) return;
      results.innerHTML = searchTable(["Florist", "Location", "Phone", "Network status"], data.rows.map(row => {
        const phone = row.phoneNumber.replace(/[^\d]/g, "");
        const place = [row.address, [row.city, row.state, row.zip].filter(Boolean).join(" ")].filter(Boolean);
        return `<tr><td><strong>${esc(row.name || "Florist")}</strong><br>
          <span class="sub">FSN #${esc(row.id)}${row.contact ? " · " + esc(row.contact) : ""}</span></td>
          <td>${place.map(esc).join("<br>")}</td><td>${phone.length === 10 || phone.length === 11
            ? `<a href="tel:${phone}">${esc(row.phoneNumber)}</a>` : esc(row.phoneNumber || "—")}</td>
          <td>${row.blocked ? "Blocked" : row.preferred ? "Preferred" : "—"}</td></tr>`;
      }).join(""));
    } catch (error) {
      if (form.isConnected) status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  };
}

async function renderFsnHistory(restore = {}) {
  $("#view").innerHTML = `${pageHeading("FSN order history")}
    <section class="panel"><form id="fsn-history-search" class="bar">
      <label>Find an order <input name="q" type="search" maxlength="120" placeholder="FSN #, POS ticket, sender or recipient"></label>
      <button type="submit">Search history</button></form>
      <p id="fsn-history-status" role="status"></p><div id="fsn-history-results"></div>
      <div class="bar" id="fsn-history-pages" hidden>
        <button type="button" id="fsn-history-prev">Previous</button><span id="fsn-history-page"></span>
        <button type="button" id="fsn-history-next">Next</button></div></section>`;
  const form = $("#fsn-history-search"), status = $("#fsn-history-status"), results = $("#fsn-history-results");
  const previous = $("#fsn-history-prev"), next = $("#fsn-history-next"), pages = $("#fsn-history-pages");
  let query = restore.query || "", page = restore.page || 1, request = 0;
  form.elements.q.value = query;

  async function load() {
    const revision = ++request;
    status.textContent = "Loading order history…";
    pages.hidden = true;
    previous.disabled = next.disabled = true;
    results.replaceChildren();
    try {
      const data = await jget("/api/fsn/history?" + new URLSearchParams({q: query, page}));
      if (!form.isConnected || revision !== request) return;
      status.textContent = data.environment === "development" ? "Development test orders" : "";
      if (!data.rows.length) {
        results.textContent = "No FSN orders matched.";
      } else {
        results.innerHTML = searchTable(["FSN order", "POS ticket", "Sender", "Recipient", "Delivery date", "Status"], data.rows.map(row => {
          const status = row.source === "outbound"
            ? ["Outbound", row.pos_status || ({ready: "Ready to send", sending: "Sending", uncertain: "Needs verification", sent: "Sent"})[row.state],
              row.confirmed_at ? "Completed " + row.confirmed_at : null].filter(Boolean).join(" · ")
            : [row.source === "integration" ? FSN_ORDER_STATES[row.state] : row.pos_status,
              row.confirmed_at ? "Delivery confirmed in FSN" : null].filter(Boolean).join(" · ");
          return `<tr><td>${esc(row.order_id || "—")}</td><td>${row.entity_id && row.reference
            ? `<button type="button" class="text-button" data-fsn-history-order="${row.entity_id}">${esc(row.reference)}</button>` : "—"}</td>
            <td>${esc(row.sender || "—")}</td><td>${esc(row.recipient || "—")}</td>
            <td>${esc(row.delivery_date || "—")}</td>${row.state === "rejected" ? `<td class="fsn-rejected-status"><strong>Rejected</strong>
              ${row.rejected_by ? `<div>Rejected by ${esc(row.rejected_by)}</div>` : ""}
              ${row.reason ? `<div class="fsn-multiline">${esc(row.reason)}</div>` : ""}</td>` : `<td>${esc(status || "—")}</td>`}</tr>`;
        }).join(""));
        for (const link of results.querySelectorAll("[data-fsn-history-order]")) {
          link.onclick = () => openOrder(Number(link.dataset.fsnHistoryOrder), () => {
            setWorkspace("fsn-history");
            return renderFsnHistory({query, page});
          })
            .catch(error => toast(error.message, false));
        }
        bindInvoiceHistoryRows(results, "[data-fsn-history-order]");
      }
      $("#fsn-history-page").textContent = "Page " + data.page;
      previous.disabled = data.page <= 1;
      next.disabled = !data.has_more;
      pages.hidden = previous.disabled && next.disabled;
    } catch (error) {
      if (form.isConnected && revision === request) status.textContent = error.message;
    }
  }
  form.onsubmit = event => {
    event.preventDefault();
    query = form.elements.q.value.trim();
    page = 1;
    void load();
  };
  previous.onclick = () => { page -= 1; void load(); };
  next.onclick = () => { page += 1; void load(); };
  await load();
}

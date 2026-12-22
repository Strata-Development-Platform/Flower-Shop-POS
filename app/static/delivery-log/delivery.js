"use strict";

const byId = id => document.getElementById(id);
const form = byId("sign-in");
const demoDelivery = document.body?.hasAttribute?.("data-live-demo");
const view = byId("driver-view");
const dialog = byId("proof");
const dayInput = byId("delivery-day");
const signature = byId("signature");
const ink = signature.getContext("2d");
let activeStop, proofMode, paperRequest, drawing, signed = false, stopRequest = 0;
let displayedDay = "", displayedStops = "", today = "", driverLocations = [];
let locationEnabled = false, watch, shareKey, latestPosition, heartbeat, locationVersion = 0, sendingLocation = false;
let checkedSharingOnOpen = false, locationStart = null;
let proofSubmitting = false, proofRevision = 0;
const positionOptions = {enableHighAccuracy: true, maximumAge: 0, timeout: 12000};

async function api(path, body, {keepalive = false} = {}) {
  const response = await fetch("/delivery-log/api/" + path, body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body), keepalive
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || data.detail || "The Delivery Log could not connect. Try again.");
    error.status = response.status;
    error.locationRequired = data.location_required === true;
    throw error;
  }
  return data;
}

function message(text = "", error = false) {
  const output = byId("message");
  output.textContent = text;
  output.classList.toggle("error", error);
}

function node(tag, text, cls) {
  const element = document.createElement(tag);
  element.textContent = text;
  if (cls) element.className = cls;
  return element;
}

function mapLink(address) {
  const link = node("a", "Directions", "link secondary");
  // Let Maps resolve the phone's location when the driver opens the link.
  link.href = "https://www.google.com/maps/dir/?api=1&travelmode=driving&destination=" +
    encodeURIComponent(address.replace(/\r?\n/g, ", "));
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

const dayLabel = new Intl.DateTimeFormat("en-US", {dateStyle: "full", timeZone: "UTC"});
const clockLabel = new Intl.DateTimeFormat("en-US", {timeStyle: "short", timeZone: "UTC"});

function routeButton(label, route, action, id) {
  const button = node("button", label, action === "release" || action === "attempt" ? "secondary" : "");
  button.type = "button";
  button.onclick = async () => {
    const body = {route: route.id, revision: route.revision, action, id};
    if (action === "attempt") {
      body.reason = prompt("Why could this order not be delivered? It will return to dispatch for follow-up.")?.trim();
      if (!body.reason) return;
    }
    if (action === "start" && !confirm("Are all listed orders loaded? Starting marks them Out for Delivery.")) return;
    button.disabled = true;
    try {
      if (action === "map") return await openRouteMap(() => api("routes", body),
        route.location+" · "+route.name, {fromCurrentLocation: true});
      await api("routes", body);
      message({claim:"Route reserved. Check the load before starting.", start:"Route started.",
        release:"Route released.", attempt:"Returned to dispatch.", ack:"Dispatch notified."}[action]);
    } catch (error) { message(error.message, true); }
    finally { await refreshStops({keepMessage:true}); button.disabled = false; }
  };
  return button;
}

function renderRoutes(routes, notices, otherDay) {
  const root = byId("route-lists");
  root.replaceChildren();
  const updates = byId("dispatch-updates");
  updates.replaceChildren();
  byId("route-tools").hidden = !routes.length && !otherDay;
  for (const notice of notices) {
    const card = node("article", "", "panel stop");
    card.append(node("h3", "Dispatch update"), node("p", notice.message),
      routeButton("Acknowledge", {}, "ack", notice.id));
    updates.append(card);
  }
  if (otherDay) {
    const jump = node("button", "Open my route for " + otherDay);
    jump.onclick = () => { dayInput.value = otherDay; refreshStops(); };
    root.append(jump);
  }
  const mine = routes.filter(r => r.state !== "available");
  for (const [title, group] of [["My route", mine], ["Available routes", routes.filter(r => r.state === "available")]]) {
    if (!group.length) continue;
    root.append(node("h2", title));
    for (const route of group) {
      const card = node("article", "", "panel stop");
      card.append(node("h3", route.name), node("p", route.location + " · " + route.tickets +
        " remaining · " + route.stops + " destinations"));
      if (route.areas?.length) card.append(node("p", "Delivery ZIP codes · " + route.areas.join(", ")));
      if (route.blocked) card.append(node("p", "Route actions are paused. Available stops are in the delivery list.", "status"));
      const actions = node("div", "", "toolbar");
      if (route.state === "available" && !route.blocked && !mine.length && !otherDay)
        actions.append(routeButton("Claim route", route, "claim"));
      if (route.state === "claimed") {
        if (!route.blocked) actions.append(routeButton("Start route", route, "start"));
        actions.append(routeButton("Release route", route, "release"));
      }
      if (route.state !== "available" && !route.blocked)
        actions.append(routeButton("Map route", route, "map"));
      if (route.state === "started") card.append(node("p", "Out for delivery", "status"));
      card.append(actions);
      root.append(card);
    }
  }
}

function proofSource(stop) {
  return stop.paper_id ? "paper/" + stop.paper_id : "order/" + stop.entity_id;
}

function stopCard(stop) {
  const card = node("article", "", "panel stop");
  const delivered = stop.outcome === "delivered";
  const clock = stop.scheduled_time && clockLabel.format(new Date("2000-01-01T" + stop.scheduled_time + ":00Z"));
  const order = stop.increment_id ? "Order #" + stop.increment_id : "";
  const ticket = stop.ticket_reference ? "Paper ticket " + stop.ticket_reference : "Paper ticket";
  const orderLabel = [order, stop.paper_id || stop.paper_stop_id ? ticket : "", clock, stop.location_name].filter(Boolean).join(" · ");
  const status = delivered ? ["Delivered", stop.delivered_by, stop.delivered_local].filter(Boolean).join(" · ")
    : stop.outcome === "attempted" ? "Delivery attempted" : "Pending delivery";
  card.append(node("p", orderLabel, "muted"),
    node("h3", stop.recipient || "Recipient unavailable"));
  if (stop.recipient_phone) {
    const [number, extension] = stop.recipient_phone.split(/(?:ext\.?|x|#)\s*/i);
    const dial = number.replace(/[ .()-]/g, "");
    if (/^\+?\d{7,15}$/.test(dial) && (!extension || /^\d+$/.test(extension))) {
      const call = node("a", "Call " + stop.recipient_phone, "link secondary");
      call.href = "tel:" + dial + (extension ? ";ext=" + extension : "");
      card.append(call);
    }
  }
  card.append(node("address", stop.address || "Address unavailable"),
    node("p", status, "status"));
  if (!delivered && (stop.ready || stop.out_for_delivery)) {
    card.append(node("p", stop.out_for_delivery ? "Out for delivery" : "Ready to go", "status"));
  }
  if (stop.route) {
    const timing = [stop.earliest && "After " + stop.earliest, stop.deadline && "Arrive by " + stop.deadline,
      stop.service + " min at stop"].filter(Boolean);
    card.append(node("p", timing.join(" · "), "instructions"));
  }
  if (stop.delivery_instructions) card.append(node("p", stop.delivery_instructions, "instructions"));
  if (delivered && stop.note) card.append(node("p", stop.note, "instructions"));
  if (delivered && stop.actual_miles != null) card.append(node("p", `${stop.actual_miles} mi reported`));
  const actions = node("div", "", "toolbar");
  if (delivered) {
    for (const kind of ["photo", "signature"]) {
      if (!stop["has_" + kind]) continue;
      const button = node("button", "View " + kind);
      button.type = "button";
      button.setAttribute("aria-haspopup", "dialog");
      button.onclick = () => openProofViewer(stop, orderLabel, kind);
      actions.append(button);
    }
  }
  if (stop.address) actions.append(mapLink(stop.address));
  if (!delivered) {
    const button = node("button", "Mark delivered");
    button.type = "button";
    button.onclick = () => openProof(stop);
    actions.prepend(button);
    if (stop.started) actions.append(routeButton("Unable to deliver",
      {id:stop.route, revision:stop.route_revision}, "attempt", stop.entity_id));
  } else if (stop.can_add_proof) {
    const button = node("button", "Add proof", "secondary");
    button.type = "button";
    button.onclick = () => openProof(stop, "add");
    actions.append(button);
  }
  card.append(actions);
  return card;
}

function loggedOut() {
  closeProofViewer();
  byId("delivered-group").open = false;
  checkedSharingOnOpen = false;
  scheduleRows = [];
  listSelect.replaceChildren(new Option("Master delivery list", ""));
  document.querySelector("dialog[data-route-map]")?.close();
  stopRequest++;
  locationEnabled = false;
  pauseLocation("Location sharing is off.");
  dialog.close();
  byId("route-lists").replaceChildren();
  byId("pending-stops").replaceChildren();
  byId("delivered-stops").replaceChildren();
  byId("day-label").textContent = "";
  dayInput.value = displayedDay = "";
  displayedStops = "";
  byId("driver-name").textContent = "";
  view.hidden = true;
  form.hidden = false;
}

function renderStops(id, stops, empty) {
  byId(id).replaceChildren(...(stops.length ? stops.map(stopCard) : [node("p", empty, "panel muted")]));
}

const listSelect = byId("driver-list");
let scheduleRows = [];
function showList() {
  const rows = listSelect.value ? scheduleRows.filter(stop => (stop.list_id || stop.route) === Number(listSelect.value)) : scheduleRows;
  renderStops("pending-stops", rows.filter(stop => stop.outcome !== "delivered"), "No pending deliveries in this list.");
  const delivered = rows.filter(stop => stop.outcome === "delivered");
  if (viewedProof && !delivered.some(stop =>
    stop["has_" + viewedProof.kind] && proofSource(stop) === viewedProof.source)) {
    closeProofViewer();
  }
  byId("delivered-title").textContent = "Delivered (" + delivered.length + ")";
  renderStops("delivered-stops", delivered, "No completed deliveries in this list.");
}
listSelect.onchange = showList;

const viewerDialog = byId("proof-viewer"), viewerFrame = byId("proof-viewer-frame");
const viewerStatus = byId("proof-viewer-status"), viewerZoom = byId("zoom-proof-viewer");
const viewerRetry = byId("retry-proof-viewer");
let viewedProof, viewerRequest;

function releaseDeliveryImage() {
  viewerRequest?.abort();
  viewerRequest = null;
  const image = viewerFrame.firstElementChild;
  if (image) URL.revokeObjectURL(image.src);
  viewerFrame.replaceChildren();
}
function clearProofViewer() {
  releaseDeliveryImage();
  viewedProof = null;
  byId("proof-viewer-stop").textContent = viewerStatus.textContent = "";
}
function closeProofViewer() {
  if (viewerDialog.open) viewerDialog.close();
  clearProofViewer();
}
async function loadProofImage() {
  const {source, kind} = viewedProof;
  releaseDeliveryImage();
  const request = new AbortController();
  viewerRequest = request;
  const current = () => viewerDialog.open && !request.signal.aborted;
  viewerFrame.classList.remove("zoomed");
  viewerFrame.hidden = viewerZoom.hidden = viewerRetry.hidden = true;
  viewerZoom.textContent = "Zoom in";
  viewerRetry.textContent = "Retry " + kind;
  viewerStatus.textContent = `Loading ${kind}…`;
  function failed() {
    if (!current()) return;
    releaseDeliveryImage();
    viewerStatus.textContent = `Couldn’t load this ${kind}. Check your connection and try again.`;
    viewerRetry.hidden = false;
  }
  try {
    // Recheck driver access every time, even if this device previously viewed the image.
    const response = await fetch(`/delivery-log/api/proof/${source}/${kind}`, {
      cache: "no-store", redirect: "error", signal: request.signal
    });
    if (!current()) return;
    if (response.status === 401) {
      loggedOut();
      message(`Enter your delivery code again to view this ${kind}.`, true);
      return;
    }
    if (response.status === 403 || response.status === 404) {
      closeProofViewer();
      message(`This delivery ${kind} is no longer available.`, true);
      void refreshStops({keepMessage: true});
      return;
    }
    if (!response.ok) return failed();
    const blob = await response.blob();
    if (!current()) return;
    if (!blob.type.startsWith("image/")) return failed();
    const image = new Image();
    image.alt = "Saved delivery " + kind;
    image.onload = () => {
      if (!current()) return;
      viewerStatus.textContent = "";
      viewerFrame.hidden = viewerZoom.hidden = false;
    };
    image.onerror = failed;
    image.src = URL.createObjectURL(blob);
    viewerFrame.append(image);
  } catch { failed(); }
}
function openProofViewer(stop, label, kind) {
  viewedProof = {source: proofSource(stop), kind};
  byId("proof-viewer-heading").textContent = "Delivery " + kind;
  byId("proof-viewer-stop").textContent = [label, stop.recipient].filter(Boolean).join(" · ");
  viewerDialog.showModal();
  loadProofImage();
}
viewerZoom.onclick = () => {
  const zoomed = viewerFrame.classList.toggle("zoomed");
  viewerZoom.textContent = zoomed ? "Fit " + viewedProof.kind : "Zoom in";
  viewerFrame.scrollTo(0, 0);
};
viewerRetry.onclick = loadProofImage;
byId("close-proof-viewer").onclick = closeProofViewer;
viewerDialog.addEventListener("close", () => { if (!viewerDialog.open) clearProofViewer(); });
window.addEventListener("pagehide", closeProofViewer);

async function refreshStops({keepMessage = false} = {}) {
  const request = ++stopRequest;
  const day = dayInput.value;
  if (day !== displayedDay) {
    byId("stops").hidden = true;
    byId("day-label").textContent = "";
    if (!keepMessage) message("Loading deliveries…");
  }
  try {
    const data = await api("stops" + (day ? "?date=" + encodeURIComponent(day) : ""));
    if (request !== stopRequest) return;
    form.hidden = true;
    view.hidden = false;
    if (!demoDelivery && !checkedSharingOnOpen && !document.hidden) {
      checkedSharingOnOpen = true;
      if (!window.sessionStorage?.getItem("driver-location-paused")) {
        locationEnabled = true;
        void startLocation();
      }
    }
    byId("driver-name").textContent = data.name;
    today = data.today;
    driverLocations = data.locations;
    const previousList = displayedDay === data.date ? listSelect.value : "";
    displayedDay = dayInput.value = data.date;
    const label = dayLabel.format(new Date(data.date + "T12:00:00Z"));
    const heading = data.date === data.today ? "Today · " + label : label;
    if (byId("day-label").textContent !== heading) byId("day-label").textContent = heading;
    const rows = JSON.stringify([data.date, data.lists, data.routes, data.rows, data.notices, data.other_route_day]);
    if (rows !== displayedStops) {
      displayedStops = rows;
      renderRoutes(data.routes || [], data.notices || [], data.other_route_day);
      scheduleRows = data.rows;
      const options = (data.lists || []).map(list =>
        new Option(data.locations.length > 1 ? list.location + " · " + list.name : list.name, list.id));
      listSelect.replaceChildren(new Option("Master delivery list", ""), ...options);
      listSelect.value = options.some(option => option.value === previousList) ? previousList : "";
      showList();
    }
    byId("stops").hidden = false;
    if (!keepMessage || day !== data.date) message();
  } catch (error) {
    if (request !== stopRequest) return;
    if (error.status === 401) {
      loggedOut();
      message();
    } else message(error.message, true);
  }
}

form.onsubmit = async event => {
  event.preventDefault();
  const submit = form.querySelector("button");
  submit.disabled = true;
  try {
    await api("session", {code: byId("code").value.trim()});
    window.sessionStorage?.removeItem("driver-location-paused");
    form.reset();
    await refreshStops();
  } catch (error) {
    message(error.message, true);
  } finally {
    submit.disabled = false;
  }
};
function moveDay(delta) {
  const date = dayInput.valueAsDate;
  if (date) {
    date.setUTCDate(date.getUTCDate() + delta);
    dayInput.valueAsDate = date;
  }
  refreshStops();
}

dayInput.onchange = () => refreshStops();
byId("previous-day").onclick = () => moveDay(-1);
byId("next-day").onclick = () => moveDay(1);
byId("today").onclick = () => {
  dayInput.value = "";
  refreshStops();
};
byId("refresh").onclick = () => refreshStops();
byId("sign-out").onclick = async () => {
  locationEnabled = false;
  pauseLocation("Location sharing is off.");
  try {
    await api("logout", {});
    loggedOut();
    message();
  } catch (error) { message(error.message, true); }
};

function clearSignature() {
  ink.fillStyle = "#ffffff";
  ink.fillRect(0, 0, signature.width, signature.height);
  ink.strokeStyle = "#173a30";
  ink.lineWidth = 4;
  ink.lineCap = "round";
  ink.lineJoin = "round";
  drawing = null;
  signed = false;
}

function point(event) {
  const box = signature.getBoundingClientRect();
  return [(event.clientX - box.left) * signature.width / box.width,
    (event.clientY - box.top) * signature.height / box.height];
}

signature.onpointerdown = event => {
  if (drawing != null) return;
  drawing = event.pointerId;
  signature.setPointerCapture(drawing);
  ink.beginPath();
  ink.moveTo(...point(event));
};
signature.onpointermove = event => {
  if (drawing !== event.pointerId) return;
  ink.lineTo(...point(event));
  ink.stroke();
  signed = true;
};
signature.onpointerup = signature.onpointercancel = signature.onlostpointercapture = event => {
  if (drawing === event.pointerId) drawing = null;
};
byId("clear-signature").onclick = clearSignature;

function openProof(stop, mode = "order") {
  proofRevision++;
  activeStop = stop;
  proofMode = mode;
  byId("complete").reset();
  const paper = mode === "paper";
  const add = mode === "add";
  byId("paper-fields").hidden = !paper;
  byId("paper-date").required = byId("paper-destination").required = paper;
  byId("proof-location").hidden = paper;
  byId("proof-details").hidden = paper || add;
  byId("proof-details").open = false;
  byId("proof-photo-fields").hidden = paper || demoDelivery || add && stop.has_photo;
  byId("signature-box").hidden = paper || demoDelivery || add && stop.has_signature;
  byId("proof-title").textContent = paper ? "Add a Paper Ticket Delivery" : add ? "Add delivery proof" : "Mark delivered";
  byId("save-proof").textContent = paper ? "Add to master list" : add ? "Save proof" : "Mark delivered";
  byId("proof-stop").textContent = stop ?
    [stop.increment_id && "Order #" + stop.increment_id, stop.ticket_reference, stop.recipient].filter(Boolean).join(" · ") :
    "Add this stop now. When you arrive, choose Mark delivered to add a photo and optional signature.";
  if (paper) {
    byId("paper-location").replaceChildren(...driverLocations.map(location => new Option(location.name, location.id)));
    byId("paper-date").value = displayedDay || today;
    paperRequest = deliveryRequestKey();
  }
  byId("proof-error").textContent = "";
  byId("signature-box").open = false;
  proofPhoto.reset();
  clearSignature();
  dialog.showModal();
  syncProofSave();
  if (paper) return;
  if (demoDelivery) {
    byId("proof-enable-location").hidden = true;
    byId("proof-location-status").textContent = "Sample stops use the destination pin, a demo photo and a simulated signature. Your location stays private.";
    return;
  }
  byId("proof-enable-location").hidden = false;
  byId("proof-enable-location").disabled = false;
  byId("proof-location-status").textContent = "Location is off. Enable sharing or save without a location.";
  if (locationEnabled) void checkProofLocation();
}
byId("log-paper").onclick = () => openProof(null, "paper");

const proofPhoto = bindDeliveryPhoto(byId, syncProofSave);
function syncProofSave() {
  byId("save-proof").disabled = proofSubmitting || proofPhoto.blocked;
}

dialog.addEventListener("close", () => {
  proofRevision++;
  proofPhoto.reset();
  if (!view.hidden) refreshStops({keepMessage: true});
});
dialog.addEventListener("cancel", event => {
  if (proofSubmitting) event.preventDefault();
});
byId("cancel-proof").onclick = () => dialog.close();

byId("complete").onsubmit = async event => {
  event.preventDefault();
  if (proofSubmitting || proofPhoto.blocked) return;
  const submit = byId("save-proof"), cancel = byId("cancel-proof");
  proofSubmitting = true;
  byId("proof-photo-fields").disabled = submit.disabled = cancel.disabled = true;
  byId("proof-error").textContent = "";
  try {
    if (proofMode === "paper") {
      const date = byId("paper-date").value;
      await api("paper-stops", {request_key: paperRequest, date,
        location_id: Number(byId("paper-location").value), destination: byId("paper-destination").value.trim(),
        time: byId("paper-time").value, address: byId("paper-address").value.trim(),
        ticket_reference: byId("paper-reference").value.trim()});
      dayInput.value = date;
      listSelect.value = "";
      displayedStops = "";
      dialog.close();
      message("Paper ticket added to the master delivery list.");
      return;
    }
    const photo = await proofPhoto.payload();
    const data = {date: activeStop?.delivery_date, recipient: byId("proof-name").value.trim(), note: byId("proof-note").value.trim(), photo,
      actual_miles: byId("proof-miles").value,
      signature: signed ? signature.toDataURL("image/png").split(",")[1] : null};
    let endpoint;
    if (proofMode === "add") {
      endpoint = "proof/" + proofSource(activeStop);
    } else if (activeStop.paper_stop_id) {
      endpoint = "paper-stops/" + activeStop.paper_stop_id + "/delivered";
    } else {
      data.route = activeStop.route;
      endpoint = "stops/" + activeStop.entity_id + "/delivered";
    }
    let result;
    if (demoDelivery) {
      result = await api(endpoint, data);
    } else if (byId("proof-enable-location").hidden) {
      try {
        const key = await requireDeliveryLocation();
        result = await api(endpoint, {...data, location_share_key: key});
      } catch (error) {
        // Only offer a second request after a definite location rejection.
        if (!error.locationRequired) throw error;
        byId("proof-enable-location").hidden = false;
        byId("proof-location-status").textContent = error.message;
      }
    }
    if (result === undefined) {
      const action = proofMode === "add" ? "Save proof" : "Record this delivery";
      if (!window.confirm(action + " without a current GPS location? Choose Cancel to try location again.")) return;
      result = await api(endpoint, {...data, without_location: true});
    }
    dialog.close();
    const saved = proofMode === "add" ? "Delivery proof saved." : "Delivery recorded.";
    const proof = demoDelivery ? "sample photo and signature" :
      [photo && "photo", data.signature && "signature"].filter(Boolean).join(" and ");
    if (proof && !result.already_delivered) byId("delivered-group").open = true;
    message(result.already_delivered ? "This stop was already marked delivered." :
      saved + (proof ? " View the " + proof + " under Delivered." : ""));
  } catch (error) {
    byId("proof-error").textContent = error.message;
  } finally {
    proofSubmitting = false;
    cancel.disabled = false;
    byId("proof-photo-fields").disabled = false;
    syncProofSave();
  }
};

function pauseLocation(text) {
  locationVersion++;
  locationStart = null;
  if (watch != null) navigator.geolocation.clearWatch(watch);
  watch = null;
  clearInterval(heartbeat);
  if (shareKey) api("location", {action:"stop", share_key:shareKey}, {keepalive:true}).catch(() => {});
  shareKey = null;
  latestPosition = null;
  byId("location-status").textContent = text;
  byId("share").textContent = locationEnabled ? "Stop sharing" : "Share location";
  if (dialog.open) {
    byId("proof-enable-location").hidden = false;
    byId("proof-location-status").textContent = text;
  }
}

async function requireDeliveryLocation() {
  try {
    if (!navigator.geolocation || !window.isSecureContext) {
      throw new Error("Location sharing requires HTTPS and a browser that supports location.");
    }
    if (!locationEnabled || !shareKey) {
      locationEnabled = true;
      await startLocation();
    }
    const key = shareKey;
    if (key) window.sessionStorage?.removeItem("driver-location-paused");
    if (!key) throw new Error(byId("location-status").textContent);
    // Permission may have changed since the last location-sharing update.
    const position = await new Promise((resolve, reject) =>
      navigator.geolocation.getCurrentPosition(resolve, reject, positionOptions));
    if (!locationEnabled || key !== shareKey || document.hidden) {
      throw new Error("Location sharing paused. Return to the Delivery Log and enable sharing again.");
    }
    const {latitude, longitude, accuracy} = position.coords;
    await api("location", {action: "update", share_key: key, latitude, longitude, accuracy});
    if (!locationEnabled || key !== shareKey || document.hidden) {
      throw new Error("Location sharing stopped. You can try again or save without a location.");
    }
    latestPosition = position;
    byId("location-status").textContent = "Sharing location with the shop.";
    return key;
  } catch (error) {
    if (error.status === 401 || error.status === 403) throw error;
    let message = error.message;
    if (error.code === 1) {
      message = "Allow location access in your browser and phone settings, then retry.";
      locationEnabled = false;
      pauseLocation(message);
    } else if (error.code === 2 || error.code === 3) {
      message = "Your location is unavailable. Turn on your phone’s location service and retry in a clear area.";
    }
    const failure = new Error(message);
    failure.locationRequired = true;
    throw failure;
  }
}

async function checkProofLocation() {
  const revision = proofRevision;
  const button = byId("proof-enable-location");
  button.disabled = true;
  byId("proof-location-status").textContent = "Waiting for your phone’s location…";
  try {
    await requireDeliveryLocation();
    if (revision !== proofRevision || !dialog.open) return;
    button.hidden = true;
    syncProofSave();
    byId("proof-location-status").textContent = "Location sharing enabled. Ready to submit delivery proof.";
  } catch (error) {
    if (revision === proofRevision && dialog.open) {
      button.hidden = false;
      byId("proof-location-status").textContent = error.message;
    }
  } finally {
    if (revision === proofRevision) button.disabled = false;
  }
}
byId("proof-enable-location").onclick = checkProofLocation;

async function sendLocation() {
  if (!shareKey || !latestPosition || document.hidden || sendingLocation) return;
  const key = shareKey;
  sendingLocation = true;
  try {
    if (Date.now() - latestPosition.timestamp > 30000) {
      const fix = await new Promise((resolve, reject) => navigator.geolocation.getCurrentPosition(resolve, reject, positionOptions));
      if (key !== shareKey || document.hidden) return;
      latestPosition = fix;
    }
    const {latitude, longitude, accuracy} = latestPosition.coords;
    await api("location", {action:"update", share_key:key, latitude, longitude, accuracy});
    if (key === shareKey) byId("location-status").textContent = "Sharing location with the shop.";
  } catch (error) {
    if (key === shareKey) {
      if (error.status === 409 || error.status === 401 || error.code === 1) {
        locationEnabled = false;
        pauseLocation(error.message);
      } else byId("location-status").textContent = "Location update failed. Retrying while this screen is open.";
    }
  } finally { sendingLocation = false; }
}

function startLocation() {
  if (document.hidden || shareKey) return;
  if (!locationStart) {
    const pending = beginLocation();
    locationStart = pending;
    pending.finally(() => { if (locationStart === pending) locationStart = null; });
  }
  return locationStart;
}

async function beginLocation() {
  if (!navigator.geolocation || !window.isSecureContext) {
    locationEnabled = false;
    pauseLocation("Location requires an HTTPS connection and a supported phone.");
    return;
  }
  const version = ++locationVersion;
  byId("share").textContent = "Stop sharing";
  byId("location-status").textContent = "Waiting for your phone’s location…";
  try {
    const data = await api("location", {action:"start"});
    if (version !== locationVersion) {
      api("location", {action:"stop", share_key:data.share_key}, {keepalive:true}).catch(() => {});
      return;
    }
    shareKey = data.share_key;
    watch = navigator.geolocation.watchPosition(position => {
      if (version !== locationVersion) return;
      const first = !latestPosition;
      latestPosition = position;
      if (first) sendLocation();
    }, error => {
      if (version !== locationVersion) return;
      latestPosition = null;
      if (error.code === 1) {
        locationEnabled = false;
        pauseLocation("Allow location in your phone’s browser settings to share it.");
      } else byId("location-status").textContent = "Waiting for a location fix. Try again in a clear area.";
    }, positionOptions);
    heartbeat = setInterval(sendLocation, 15000);
  } catch (error) {
    if (version !== locationVersion) return;
    locationEnabled = false;
    pauseLocation(error.message);
  }
}

byId("share").onclick = () => {
  locationEnabled = !locationEnabled;
  if (locationEnabled) {
    window.sessionStorage?.removeItem("driver-location-paused");
    startLocation();
  } else {
    window.sessionStorage?.setItem("driver-location-paused", "1");
    pauseLocation("Location sharing is off.");
  }
};
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !view.hidden && !dialog.open) refreshStops({keepMessage: true});
  if (!locationEnabled) return;
  if (document.hidden) pauseLocation("Location sharing paused while the app is in the background.");
  else startLocation();
});
window.addEventListener("pagehide", () => pauseLocation("Location sharing paused."));
window.addEventListener("pageshow", event => {
  if (event.persisted && !view.hidden && !dialog.open) refreshStops({keepMessage: true});
  if (event.persisted && locationEnabled && !document.hidden) startLocation();
});

let installPrompt;
window.addEventListener("beforeinstallprompt", event => {
  event.preventDefault();
  installPrompt = event;
  byId("install").hidden = false;
});
byId("install").onclick = async () => {
  if (!installPrompt) return;
  await installPrompt.prompt();
  installPrompt = null;
  byId("install").hidden = true;
};
window.addEventListener("appinstalled", () => {
  byId("install").hidden = byId("install-help").hidden = true;
});
if (window.matchMedia("(display-mode: standalone)").matches || navigator.standalone) byId("install-help").hidden = true;
setInterval(() => {
  if (!document.hidden && !view.hidden && !dialog.open) refreshStops({keepMessage: true});
}, 30000);
refreshStops();

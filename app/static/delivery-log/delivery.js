"use strict";

const byId = id => document.getElementById(id);
const form = byId("sign-in");
const view = byId("driver-view");
const dialog = byId("proof");
const signature = byId("signature");
const ink = signature.getContext("2d");
let activeStop, drawing, signed = false, previewURL, stopRequest = 0;
let locationEnabled = false, watch, shareKey, latestPosition, heartbeat, locationVersion = 0, sendingLocation = false;
const positionOptions = {enableHighAccuracy: true, maximumAge: 0, timeout: 12000};

async function api(path, body, {keepalive = false} = {}) {
  const response = await fetch("/delivery-log/api/" + path, body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body), keepalive
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || data.detail || "The Delivery Log could not connect. Try again.");
    error.status = response.status;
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
  link.href = "https://www.google.com/maps/dir/?api=1&destination=" + encodeURIComponent(address.replace(/\n/g, ", "));
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function stopCard(stop) {
  const card = node("article", "", "panel stop");
  const delivered = stop.outcome === "delivered";
  const date = stop.delivery_date && new Intl.DateTimeFormat("en-US", {dateStyle:"medium",timeZone:"UTC"})
    .format(new Date(stop.delivery_date + "T12:00:00Z"));
  card.append(node("p", "Order #" + stop.increment_id + (date ? " · " + date : ""), "muted"),
    node("h3", stop.recipient || "Recipient unavailable"),
    node("address", stop.address || "Address unavailable"),
    node("p", delivered ? "Delivered" : stop.outcome === "attempted" ? "Delivery attempted" : "Assigned", "status"));
  if (stop.delivery_instructions) card.append(node("p", stop.delivery_instructions, "instructions"));
  if (delivered && stop.note) card.append(node("p", stop.note, "instructions"));
  if (delivered && stop.actual_miles != null) card.append(node("p", `${stop.actual_miles} mi reported`));
  const actions = node("div", "", "toolbar");
  if (stop.address) actions.append(mapLink(stop.address));
  if (!delivered) {
    const button = node("button", "Mark delivered");
    button.type = "button";
    button.onclick = () => openProof(stop);
    actions.append(button);
  }
  card.append(actions);
  return card;
}

function loggedOut() {
  stopRequest++;
  locationEnabled = false;
  pauseLocation("Location sharing is off.");
  dialog.close();
  byId("stops").replaceChildren();
  byId("driver-name").textContent = "";
  view.hidden = true;
  form.hidden = false;
}

async function refreshStops() {
  const request = ++stopRequest;
  try {
    const data = await api("stops");
    if (request !== stopRequest) return;
    form.hidden = true;
    view.hidden = false;
    byId("driver-name").textContent = data.name;
    byId("stops").replaceChildren(...(data.rows.length ? data.rows.map(stopCard) :
      [node("p", "No stops assigned.", "panel muted")]));
    message();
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
    form.reset();
    await refreshStops();
  } catch (error) {
    message(error.message, true);
  } finally {
    submit.disabled = false;
  }
};
byId("refresh").onclick = refreshStops;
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

function openProof(stop) {
  activeStop = stop;
  byId("complete").reset();
  byId("proof-stop").textContent = "Order #" + stop.increment_id + " · " + (stop.recipient || "Recipient unavailable");
  byId("proof-error").textContent = "";
  byId("signature-box").open = false;
  byId("photo-preview").hidden = true;
  clearSignature();
  dialog.showModal();
}

function clearPreview() {
  if (previewURL) URL.revokeObjectURL(previewURL);
  previewURL = null;
  byId("photo-preview").removeAttribute("src");
  byId("photo-preview").hidden = true;
}

byId("proof-photo").onchange = () => {
  clearPreview();
  const file = byId("proof-photo").files[0];
  if (file) {
    previewURL = URL.createObjectURL(file);
    byId("photo-preview").src = previewURL;
    byId("photo-preview").hidden = false;
  }
};
byId("photo-preview").onerror = () => { byId("photo-preview").hidden = true; };
dialog.addEventListener("close", clearPreview);
dialog.addEventListener("cancel", event => {
  if (byId("save-proof").disabled) event.preventDefault();
});
byId("cancel-proof").onclick = () => dialog.close();

async function photoData(file) {
  if (!file) return null;
  if (file.size > 24 * 1024 * 1024) throw new Error("Choose a photo under 24 MB.");
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    await new Promise((resolve, reject) => {
      image.onload = resolve;
      image.onerror = () => reject(new Error("This phone could not read the photo. Try a JPEG or PNG."));
      image.src = url;
    });
    const scale = Math.min(1, 1600 / Math.max(image.width, image.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(image.width * scale));
    canvas.height = Math.max(1, Math.round(image.height * scale));
    const context = canvas.getContext("2d");
    context.fillStyle = "#fff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL("image/jpeg", .82).split(",")[1];
  } finally { URL.revokeObjectURL(url); }
}

byId("complete").onsubmit = async event => {
  event.preventDefault();
  const submit = byId("save-proof"), cancel = byId("cancel-proof");
  submit.disabled = cancel.disabled = true;
  byId("proof-error").textContent = "";
  try {
    const photo = await photoData(byId("proof-photo").files[0]);
    const data = {recipient: byId("proof-name").value.trim(), note: byId("proof-note").value.trim(), photo,
      actual_miles: byId("proof-miles").value,
      signature: signed ? signature.toDataURL("image/png").split(",")[1] : null};
    await api("stops/" + activeStop.entity_id + "/delivered", data);
    dialog.close();
    await refreshStops();
    message("Delivery recorded.");
  } catch (error) {
    byId("proof-error").textContent = error.message;
  } finally {
    submit.disabled = cancel.disabled = false;
  }
};

function pauseLocation(text) {
  locationVersion++;
  if (watch != null) navigator.geolocation.clearWatch(watch);
  watch = null;
  clearInterval(heartbeat);
  if (shareKey) api("location", {action:"stop", share_key:shareKey}, {keepalive:true}).catch(() => {});
  shareKey = null;
  latestPosition = null;
  byId("location-status").textContent = text;
  byId("share").textContent = locationEnabled ? "Stop sharing" : "Share location";
}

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

async function startLocation() {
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
  if (locationEnabled) startLocation();
  else pauseLocation("Location sharing is off.");
};
document.addEventListener("visibilitychange", () => {
  if (!locationEnabled) return;
  if (document.hidden) pauseLocation("Location sharing paused while the app is in the background.");
  else startLocation();
});
window.addEventListener("pagehide", () => pauseLocation("Location sharing paused."));
window.addEventListener("pageshow", event => {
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
refreshStops();

"use strict";

// A gallery selection may be backed by the phone's photo provider. Keep the
// picker alive through this read, and support browsers with only FileReader.
async function readPhotoBytes(blob) {
  if (blob.arrayBuffer) {
    try { return await blob.arrayBuffer(); } catch { /* Retry with FileReader below. */ }
  }
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reader.onabort = () => reject(new Error(
      "Download this photo to your phone first, then choose it again or tap Take photo."));
    reader.readAsArrayBuffer(blob);
  });
}

// Check dimensions before a phone allocates a full-resolution pixel buffer.
// Only read the header, even for a malformed or metadata-heavy file.
async function deliveryPhotoSize(file) {
  if (file.size > 24 * 1024 * 1024) throw new Error("Choose a photo under 24 MB.");
  const bytes = new DataView(await readPhotoBytes(file.slice(0, 512 * 1024)));
  let width, height, type;
  if (bytes.byteLength >= 24 && bytes.getUint32(0) === 0x89504e47 && bytes.getUint32(12) === 0x49484452) {
    type = "image/png";
    width = bytes.getUint32(16);
    height = bytes.getUint32(20);
  } else if (bytes.byteLength >= 30 && bytes.getUint32(0) === 0x52494646 && bytes.getUint32(8) === 0x57454250) {
    type = "image/webp";
    switch (bytes.getUint32(12)) {
      case 0x56503858: // VP8X
        width = (bytes.getUint32(24, true) & 0xffffff) + 1;
        height = (bytes.getUint32(26, true) >>> 8) + 1;
        break;
      case 0x5650384c: { // VP8L
        const bits = bytes.getUint32(21, true);
        width = (bits & 0x3fff) + 1;
        height = ((bits >>> 14) & 0x3fff) + 1;
        break;
      }
      case 0x56503820: // VP8
        width = bytes.getUint16(26, true) & 0x3fff;
        height = bytes.getUint16(28, true) & 0x3fff;
    }
  } else if (bytes.byteLength >= 2 && bytes.getUint16(0) === 0xffd8) {
    type = "image/jpeg";
    let pos = 2;
    while (pos + 9 <= bytes.byteLength && bytes.getUint8(pos++) === 0xff) {
      while (pos < bytes.byteLength && bytes.getUint8(pos) === 0xff) pos++;
      if (pos + 8 > bytes.byteLength) break;
      const marker = bytes.getUint8(pos++), length = bytes.getUint16(pos);
      if (length < 2 || marker === 0xda || marker === 0xd9) break;
      if (marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker)) {
        height = bytes.getUint16(pos + 3);
        width = bytes.getUint16(pos + 5);
        break;
      }
      pos += length;
    }
  }
  if (!width || !height) throw new Error("Choose a readable JPEG, PNG or WebP photo.");
  if (width * height > (type === "image/jpeg" ? 64000000 : 16000000) || Math.max(width, height) > 16384) {
    throw new Error("This photo is too large. Take a photo here or choose a smaller one.");
  }
  return {width, height, type};
}

function photoDimensions(width, height) {
  const scale = Math.min(1, 1280 / Math.max(width, height));
  return {width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale))};
}

async function deliveryJpeg(source, width, height, release) {
  const canvas = document.createElement("canvas");
  try {
    try {
      Object.assign(canvas, photoDimensions(width, height));
      const context = canvas.getContext("2d");
      if (!context) throw new Error("The phone is low on memory. Close other apps or choose a smaller photo.");
      context.fillStyle = "#fff";
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(source, 0, 0, canvas.width, canvas.height);
    } finally {
      release();
    }
    for (const quality of [0.78, 0.55]) {
      const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", quality));
      if (blob && blob.size && blob.size <= 768 * 1024) return blob;
    }
    throw new Error("Could not shrink this photo. Choose another one.");
  } finally {
    canvas.width = canvas.height = 0;
  }
}

async function prepareDeliveryPhoto(file) {
  const {width, height, type} = await deliveryPhotoSize(file);
  const {width: resizeWidth} = photoDimensions(width, height);
  let bitmap;
  if (typeof createImageBitmap === "function") {
    // One resize axis preserves the aspect ratio, including EXIF-rotated photos.
    try {
      bitmap = await createImageBitmap(file, {imageOrientation: "from-image", resizeWidth, resizeQuality: "medium"});
    } catch { /* Some phone browsers reject the resize options or a gallery-backed File. */ }
  }
  if (bitmap) return deliveryJpeg(bitmap, bitmap.width, bitmap.height, () => bitmap.close?.());

  // Use the detected format even if the gallery sent a blank or incorrect MIME type.
  // Don't fall back to a full-resolution decode for a very large image.
  const large = width * height > 12600000;
  if (large && typeof createImageBitmap !== "function") throw new Error("Choose a smaller photo for this browser.");
  const copy = new Blob([await readPhotoBytes(file)], {type});
  if (large) {
    try {
      bitmap = await createImageBitmap(copy, {resizeWidth});
    } catch {
      throw new Error("This phone couldn’t resize the photo. Choose a smaller copy or tap Take photo.");
    }
    return deliveryJpeg(bitmap, bitmap.width, bitmap.height, () => bitmap.close?.());
  }
  const url = URL.createObjectURL(copy), image = new Image();
  try {
    await new Promise((resolve, reject) => {
      image.onload = resolve;
      image.onerror = () => reject(new Error("This photo couldn’t be opened. Save a JPEG copy or tap Take photo."));
      image.src = url;
    });
    return await deliveryJpeg(image, image.naturalWidth, image.naturalHeight, () => image.removeAttribute("src"));
  } finally {
    URL.revokeObjectURL(url);
  }
}

function bindDeliveryPhoto(byId, onChange) {
  const preview = byId("photo-preview"), status = byId("photo-status"), video = byId("camera-view");
  const camera = byId("take-photo"), gallery = byId("choose-photo"), capture = byId("capture-photo");
  const native = byId("proof-photo"), picker = byId("gallery-photo"), remove = byId("remove-photo");
  let photo = null, url = null, revision = 0, busy = false, shooting = false, failed = false;
  let useNative = !navigator.mediaDevices?.getUserMedia;

  function update(message = "", error = false) {
    status.textContent = message;
    status.classList.toggle("error", error);
    camera.disabled = gallery.disabled = busy;
    byId("photo-sources").hidden = shooting;
    byId("camera-controls").hidden = !shooting;
    preview.hidden = !photo || shooting;
    remove.hidden = shooting || busy || (!photo && !failed);
    remove.textContent = failed ? "Discard failed photo" : "Remove photo";
    onChange();
  }
  function stopStream() {
    video.srcObject?.getTracks().forEach(track => track.stop());
    video.srcObject = null;
    capture.disabled = true;
    shooting = false;
  }
  function cancelCamera() {
    if (!shooting) return;
    revision++;
    stopStream();
    update();
  }
  function clearPhoto() {
    photo = null;
    preview.removeAttribute("src");
    if (url) URL.revokeObjectURL(url);
    url = null;
  }
  function reset() {
    revision++;
    stopStream();
    clearPhoto();
    native.value = picker.value = "";
    busy = failed = false;
    update();
  }
  async function prepare(makeBlob) {
    const current = ++revision;
    busy = true;
    failed = false;
    clearPhoto();
    update("Preparing photo…");
    try {
      const blob = await makeBlob();
      if (current !== revision) return;
      url = URL.createObjectURL(blob);
      photo = blob;
      preview.src = url;
      busy = false;
      update("Photo ready.");
    } catch (error) {
      if (current !== revision) return;
      busy = false;
      failed = true;
      update(error.name === "Error" ? error.message : "Save this photo to your phone, then choose it again or tap Take photo.", true);
    }
  }
  remove.onclick = reset;
  gallery.onclick = () => picker.click();
  for (const input of [native, picker]) {
    input.onchange = () => {
      const file = input.files[0];
      if (!file || busy || shooting) return;
      return prepare(() => prepareDeliveryPhoto(file)).finally(() => {
        if (input.files[0] === file) input.value = "";
      });
    };
  }
  camera.onclick = async () => {
    if (useNative) return native.click();
    const current = ++revision;
    shooting = true;
    update("Opening camera…");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: false, video: {facingMode: {ideal: "environment"},
          width: {ideal: 1280, max: 1280}, height: {ideal: 960, max: 1280}}
      });
      if (current !== revision) return stream.getTracks().forEach(track => track.stop());
      video.srcObject = stream;
      stream.getVideoTracks()[0].onended = () => {
        if (current === revision) cancelCamera();
      };
      await video.play();
      if (current !== revision) return;
      capture.disabled = false;
      update("Frame the delivery and tap Capture photo.");
    } catch {
      if (current !== revision) return;
      stopStream();
      useNative = true;
      camera.textContent = "Use phone camera";
      update("Camera preview unavailable. Use your phone camera or choose from the gallery.", true);
    }
  };
  capture.onclick = () => {
    if (!shooting || busy || !video.videoWidth || !video.videoHeight) return;
    return prepare(() => deliveryJpeg(video, video.videoWidth, video.videoHeight, stopStream));
  };
  byId("close-camera").onclick = cancelCamera;
  document.addEventListener("visibilitychange", () => { if (document.hidden) cancelCamera(); });
  window.addEventListener("pagehide", cancelCamera);
  return {
    reset,
    get blocked() { return busy || shooting || failed; },
    payload() {
      if (!photo) return null;
      return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(",")[1]);
        reader.onerror = () => reject(new Error("Could not attach photo. Please try again."));
        reader.readAsDataURL(photo);
      });
    }
  };
}

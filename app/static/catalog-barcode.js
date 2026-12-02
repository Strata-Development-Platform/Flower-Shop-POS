"use strict";

let catalogBarcodeReader;
function loadCatalogBarcodeReader() {
  if (!catalogBarcodeReader) {
    catalogBarcodeReader = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "/static/vendor/zxing-browser.min.js";
      script.onload = () => {
        const Reader = globalThis.ZXingBrowser?.BrowserMultiFormatOneDReader;
        script.remove();
        if (Reader) resolve(Reader);
        else reject(new Error("Barcode reader unavailable"));
      };
      script.onerror = () => {
        script.remove();
        reject(new Error("Could not load the barcode reader"));
      };
      document.head.append(script);
    }).catch(error => {
      catalogBarcodeReader = undefined;
      throw error;
    });
  }
  return catalogBarcodeReader;
}

function bindCatalogBarcodeScanner(view, editor, dialog) {
  const sku = editor.querySelector('[name="sku"]');
  const fieldStatus = editor.querySelector("#cat-sku-status");
  const button = editor.querySelector("#cat-scan-barcode");
  const video = dialog.querySelector("video");
  const status = dialog.querySelector("#cat-scan-status");
  let session;

  function stopStream(stream) {
    stream?.getTracks().forEach(track => track.stop());
  }

  function stop() {
    if (!session) return;
    const current = session;
    session = undefined;
    current.observer.disconnect();
    clearTimeout(current.timer);
    window.removeEventListener("pagehide", close);
    stopStream(current.stream);
    video.pause();
    video.srcObject = null;
    video.hidden = true;
  }

  function close() {
    stop();
    if (dialog.open) dialog.close();
  }

  function scan(current, reader, canvas, context) {
    if (session !== current) return;
    if (video.readyState >= 2 && video.videoWidth && video.videoHeight) {
      const scale = Math.min(1, 960 / Math.max(video.videoWidth, video.videoHeight));
      const width = Math.max(1, Math.round(video.videoWidth * scale));
      const height = Math.max(1, Math.round(video.videoHeight * scale));
      if (canvas.width !== width || canvas.height !== height) {
        canvas.width = width;
        canvas.height = height;
      }
      let result;
      try {
        context.drawImage(video, 0, 0, width, height);
        result = reader.decodeFromCanvas(canvas);
      } catch (error) {
        // Missing or incomplete barcodes are expected while the camera moves.
        if (!["NotFoundException", "ChecksumException", "FormatException"].includes(error.getKind?.())) {
          stop();
          status.textContent = "The camera scan stopped. Close the scanner and enter the SKU by hand.";
          return;
        }
      }
      if (result) {
        const value = result.getText().trim();
        if (value && value.length <= sku.maxLength && !/[\x00-\x1f\x7f]/.test(value)) {
          sku.value = value;
          fieldStatus.textContent = "Barcode scanned. Review the SKU before saving.";
          close();
          sku.focus();
          return;
        }
        status.textContent = "This barcode cannot be used as a SKU. Try another barcode or enter the SKU by hand.";
      }
    }
    current.timer = setTimeout(() => scan(current, reader, canvas, context), 180);
  }

  async function start() {
    if (dialog.open || !editor.open) return;
    fieldStatus.textContent = "";
    const camera = navigator.mediaDevices;
    if (!camera?.getUserMedia) {
      fieldStatus.textContent = "Camera scanning needs a supported browser and a secure connection. You can enter the SKU by hand.";
      return;
    }
    status.textContent = "Starting the barcode scanner…";
    dialog.showModal();
    const current = {observer: new MutationObserver(() => {
      if (!editor.open || !editor.isConnected || !dialog.open || !dialog.isConnected) close();
    })};
    session = current;
    current.observer.observe(view, {childList: true});
    current.observer.observe(editor, {attributes: true, attributeFilter: ["open"]});
    current.observer.observe(dialog, {attributes: true, attributeFilter: ["open"]});
    window.addEventListener("pagehide", close);
    try {
      const Reader = await loadCatalogBarcodeReader();
      if (session !== current) return;
      status.textContent = "Allow camera access if your browser asks.";
      const stream = await camera.getUserMedia({video: {facingMode: {ideal: "environment"}}, audio: false});
      if (session !== current) {
        stopStream(stream);
        return;
      }
      current.stream = stream;
      for (const track of stream.getVideoTracks()) {
        track.addEventListener("ended", () => {
          if (session !== current) return;
          stop();
          status.textContent = "The camera was disconnected. Close the scanner and enter the SKU by hand.";
        }, {once: true});
      }
      video.srcObject = stream;
      video.hidden = false;
      await video.play();
      if (session !== current) return;
      const canvas = document.createElement("canvas");
      const context = canvas.getContext("2d", {willReadFrequently: true});
      if (!context) throw new Error("Camera frames are unavailable");
      status.textContent = "Hold the barcode in view until it scans.";
      scan(current, new Reader(), canvas, context);
    } catch (error) {
      if (session !== current) return;
      stop();
      const messages = {
        NotAllowedError: "Camera access was blocked. Allow it in your browser or enter the SKU by hand.",
        NotFoundError: "No camera was found. You can enter the SKU by hand.",
        NotReadableError: "The camera is unavailable. Close other apps using it or enter the SKU by hand.",
      };
      status.textContent = messages[error.name] || "Could not start the scanner. Close it and enter the SKU by hand.";
    }
  }

  button.addEventListener("click", start);
  dialog.querySelector("#cat-scan-close").addEventListener("click", close);
  dialog.addEventListener("close", () => { if (!dialog.open) stop(); });
}

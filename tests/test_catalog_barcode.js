"use strict";

const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = (file) => readFileSync(join(__dirname, "../app/static", file), "utf8");

function setup({getCamera, readBarcode = () => "0012345"} = {}) {
  const sku = {value: "ORIGINAL", maxLength: 120, focus() { this.focused = true; }};
  const video = {hidden: true, readyState: 2, videoWidth: 1280, videoHeight: 720,
    async play() {}, pause() {}};
  const fieldStatus = {}, status = {}, button = new EventTarget(), cancel = new EventTarget();
  const editor = {
    open: true, isConnected: true,
    querySelector(selector) {
      return {'[name="sku"]': sku, "#cat-sku-status": fieldStatus, "#cat-scan-barcode": button}[selector];
    },
  };
  const dialog = new EventTarget();
  Object.assign(dialog, {
    open: false, isConnected: true,
    showModal() { this.open = true; },
    close() { this.open = false; this.dispatchEvent(new Event("close")); },
    querySelector(selector) {
      return {video, "#cat-scan-status": status, "#cat-scan-close": cancel}[selector];
    },
  });
  const track = new EventTarget();
  track.stop = () => { track.stopped = true; };
  const stream = {getTracks: () => [track], getVideoTracks: () => [track]};
  const timers = new Map();
  let timerCount = 0;
  const observers = [];
  const cameraRequests = [];
  const sandbox = {
    window: new EventTarget(),
    navigator: {mediaDevices: {getUserMedia(options) {
      cameraRequests.push(options);
      return getCamera ? getCamera(stream) : Promise.resolve(stream);
    }}},
    document: {
      createElement(tag) {
        if (tag === "canvas") return {getContext: () => ({drawImage() {}})};
        return {remove() {}};
      },
      head: {append(script) { script.onload(); }},
    },
    ZXingBrowser: {BrowserMultiFormatOneDReader: class {
      decodeFromCanvas() { const value = readBarcode(); return {getText: () => value}; }
    }},
    MutationObserver: class {
      constructor(callback) { observers.push(callback); }
      observe() {}
      disconnect() {}
    },
    setTimeout(callback) {
      timers.set(++timerCount, callback);
      return timerCount;
    },
    clearTimeout(id) { timers.delete(id); },
  };
  vm.runInNewContext(script("catalog-barcode.js"), sandbox);
  sandbox.bindCatalogBarcodeScanner({}, editor, dialog);

  return {sku, dialog, editor, fieldStatus, status, video, track, button, cancel, stream, cameraRequests,
    updateView: () => observers.at(-1)(),
    click: target => target.dispatchEvent(new Event("click")),
    tick() {
      const [id, callback] = timers.entries().next().value;
      timers.delete(id);
      callback();
    }};
}

const settle = () => new Promise(resolve => setImmediate(resolve));

test("camera scanning fills the SKU and stops the stream", async () => {
  const scan = setup();
  assert.equal(scan.cameraRequests.length, 0);
  scan.click(scan.button);
  await settle();
  assert.equal(scan.cameraRequests.length, 1);
  assert.equal(scan.cameraRequests[0].video.facingMode.ideal, "environment");
  assert.equal(scan.cameraRequests[0].audio, false);
  assert.equal(scan.sku.value, "0012345");
  assert.equal(scan.sku.focused, true);
  assert.match(scan.fieldStatus.textContent, /review the SKU before saving/i);
  assert.equal(scan.dialog.open, false);
  assert.equal(scan.track.stopped, true);
  assert.equal(scan.video.srcObject, null);
});

test("dismissal while waiting on permission releases a late stream", async () => {
  let allowCamera;
  const scan = setup({getCamera: stream => new Promise(resolve => {
    allowCamera = () => resolve(stream);
  })});
  scan.click(scan.button);
  await settle();
  scan.click(scan.cancel);
  allowCamera();
  await settle();
  assert.equal(scan.track.stopped, true);
  assert.equal(scan.sku.value, "ORIGINAL");
  assert.equal(scan.dialog.open, false);
  assert.equal(scan.video.srcObject, null);
});

test("permission denial leaves the SKU available for manual entry", async () => {
  const scan = setup({getCamera: async () => {
    throw Object.assign(new Error(), {name: "NotAllowedError"});
  }});
  scan.click(scan.button);
  await settle();
  assert.match(scan.status.textContent, /access was blocked/i);
  assert.equal(scan.sku.value, "ORIGINAL");
  scan.click(scan.cancel);
  assert.equal(scan.dialog.open, false);
  assert.equal(scan.editor.open, true);
});

test("reading continues through blank frames and rejects values too long for an SKU", async () => {
  const values = [null, "1".repeat(121), "PLT-12"];
  const scan = setup({readBarcode() {
    const value = values.shift();
    if (value === null) throw {getKind: () => "NotFoundException"};
    return value;
  }});
  scan.click(scan.button);
  await settle();
  assert.equal(scan.track.stopped, undefined);
  assert.equal(scan.sku.value, "ORIGINAL");
  scan.tick();
  assert.match(scan.status.textContent, /cannot be used as a SKU/);
  assert.equal(scan.sku.value, "ORIGINAL");
  scan.tick();
  assert.equal(scan.sku.value, "PLT-12");
  assert.equal(scan.track.stopped, true);
});

test("leaving the catalog releases the camera and clears the preview", async () => {
  const scan = setup({readBarcode() { throw {getKind: () => "NotFoundException"}; }});
  scan.click(scan.button);
  await settle();
  assert.equal(scan.video.srcObject, scan.stream);
  scan.editor.isConnected = false;
  scan.updateView();
  assert.equal(scan.track.stopped, true);
  assert.equal(scan.dialog.open, false);
  assert.equal(scan.video.srcObject, null);
});

test("the shipped barcode decoder reads a UPC-A with a leading zero", () => {
  const sandbox = {};
  sandbox.window = sandbox;
  vm.runInNewContext(script("vendor/zxing-browser.min.js"), sandbox);
  const reader = new sandbox.ZXingBrowser.BrowserMultiFormatOneDReader();

  const barcode = "036000291452";
  const digits = ["0001101", "0011001", "0010011", "0111101", "0100011",
    "0110001", "0101111", "0111011", "0110111", "0001011"];
  const left = Array.from(barcode.slice(0, 6), digit => digits[digit]).join("");
  const right = Array.from(barcode.slice(6), digit => digits[digit]).join("").replace(/[01]/g, bit => bit === "0" ? "1" : "0");
  const bars = "000000000000101" + left + "01010" + right + "101000000000000";
  const width = bars.length * 4;
  const height = 80;
  const data = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const offset = (y * width + x) * 4;
      data.fill(bars[Math.floor(x / 4)] === "1" ? 0 : 255, offset, offset + 3);
      data[offset + 3] = 255;
    }
  }
  const canvas = {width, height, getContext: () => ({getImageData: () => ({data})})};
  assert.equal(reader.decodeFromCanvas(canvas).getText(), barcode);
  data.fill(255);
  assert.throws(() => reader.decodeFromCanvas(canvas), error => error.getKind?.() === "NotFoundException");
});

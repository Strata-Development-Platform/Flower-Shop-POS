const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync(path.join(__dirname, "../app/static/delivery-log/photo.js"), "utf8");

function jpeg(width, height) {
  const header = Buffer.from([0xff, 0xd8, 0xff, 0xe0, 0, 2, 0xff, 0xc2, 0, 17, 8, 0, 0, 0, 0, 3]);
  header.writeUInt16BE(height, 11);
  header.writeUInt16BE(width, 13);
  return new Blob([header], {type: "image/jpeg"});
}

test("gallery requests a reduced decode, caps the canvas and releases pixels before encoding", async () => {
  const result = new Blob(["jpeg"]);
  let closed = false, attempts = 0;
  const canvas = {
    getContext: () => ({fillRect() {}, drawImage() {}}),
    toBlob(callback, type) {
      assert.equal(closed, true);
      assert.equal(type, "image/jpeg");
      assert.deepEqual([this.width, this.height], [960, 1280]);
      callback(++attempts === 1 ? {size: 900000} : result);
    },
  };
  const ctx = vm.createContext({
    document: {createElement: () => canvas},
    createImageBitmap: async (file, opts) => {
      assert.equal(opts.resizeWidth, 1280);
      assert.equal(opts.imageOrientation, "from-image");
      // A decoder may rotate the photo and ignore the resize hint.
      return {width: 6000, height: 8000, close() { closed = true; }};
    },
  });
  vm.runInContext(source, ctx);
  assert.equal(await ctx.prepareDeliveryPhoto(jpeg(8000, 6000)), result);
  assert.equal(attempts, 2);
  assert.equal(canvas.width, 0);
  assert.equal(canvas.height, 0);
  assert.equal(ctx.photoDimensions(320, 240).width, 320);
  await assert.rejects(ctx.prepareDeliveryPhoto(jpeg(16000, 12000)), /too large/);
  await assert.rejects(ctx.prepareDeliveryPhoto(new Blob(["bad"])), /readable/);
  await assert.rejects(ctx.prepareDeliveryPhoto({size: 250000000}), /24 MB/);
});

test("closing the dialog while camera permission is pending releases the late stream", async () => {
  const nodes = new Map();
  function get(id) {
    if (!nodes.has(id)) nodes.set(id, {classList: {toggle() {}}, removeAttribute() {}});
    return nodes.get(id);
  }
  let grant, stops = 0;
  const ctx = vm.createContext({
    document: {addEventListener() {}}, window: {addEventListener() {}},
    navigator: {mediaDevices: {getUserMedia(options) {
      assert.equal(options.audio, false);
      assert.equal(options.video.width.max, 1280);
      assert.equal(options.video.height.max, 1280);
      return new Promise(resolve => { grant = resolve; });
    }}},
  });
  vm.runInContext(source, ctx);
  const photo = ctx.bindDeliveryPhoto(get, () => {});
  const pending = get("take-photo").onclick();
  assert.equal(photo.blocked, true);
  photo.reset();
  grant({getTracks: () => [{stop() { stops++; }}]});
  await pending;
  assert.equal(stops, 1);
  assert.equal(photo.blocked, false);
  assert.equal(photo.payload(), null);
  assert.equal(get("camera-view").srcObject, null);
});

test("a large gallery JPEG is retried from its bytes without a full-resolution image fallback", async () => {
  const file = new Blob([jpeg(8000,6000)], {type:"application/octet-stream"});
  let attempts = 0, released = false;
  const ctx = vm.createContext({
    Blob,
    document: {createElement: () => ({
      getContext: () => ({fillRect() {}, drawImage() {}}),
      toBlob(callback) { callback(new Blob(["scaled"])); }
    })},
    createImageBitmap: async (input, options) => {
      if (++attempts === 1) throw new TypeError("Unsupported gallery file");
      assert.notEqual(input,file);
      assert.equal(input.type,"image/jpeg");
      assert.equal(options.resizeWidth,1280);
      assert.equal(options.resizeQuality,undefined);
      return {width:1280,height:960,close() {released=true;}};
    }
  });
  vm.runInContext(source,ctx);
  assert.equal((await ctx.prepareDeliveryPhoto(file)).size,6);
  assert.equal(released,true);
  assert.equal(attempts,2);
  ctx.createImageBitmap = async () => { throw new Error("Unsupported"); };
  await assert.rejects(ctx.prepareDeliveryPhoto(file), /smaller copy/);
});

test("a gallery provider rejecting arrayBuffer can still supply bytes through FileReader", async () => {
  const data = await jpeg(640,480).arrayBuffer();
  const provider = {arrayBuffer:async () => { throw new Error("Unavailable"); }};
  const ctx = vm.createContext({
    FileReader:class {
      readAsArrayBuffer(input) {
        assert.equal(input,provider);
        this.result=data;
        this.onload();
      }
    }
  });
  vm.runInContext(source,ctx);
  const info = await ctx.deliveryPhotoSize({size:data.byteLength,slice:() => provider});
  assert.deepEqual([info.width,info.height,info.type],[640,480,"image/jpeg"]);
});

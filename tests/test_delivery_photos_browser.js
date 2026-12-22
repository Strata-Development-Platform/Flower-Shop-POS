const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {chromium} = require("playwright");

async function driverPage(t) {
  const browser = await chromium.launch({executablePath:process.env.POS_TEST_CHROMIUM});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width:320,height:680},serviceWorkers:"block"});
  page.setDefaultTimeout(6000);
  const origin = "https://delivery.example.test", date = "2026-12-21";
  const order = {entity_id:41,increment_id:"500",outcome:"pending",recipient:"Alex",delivery_date:date};
  const paper = {paper_id:9,ticket_reference:"P-9",recipient:"Taylor",outcome:"delivered",has_photo:true,can_add_proof:true};
  const state = {order, paper, gets:[], status:200, date};
  await page.addInitScript(() => sessionStorage.setItem("driver-location-paused","1"));
  page.on("dialog", dialog => dialog.accept());
  await page.route("**/*", route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname;
    if (url.origin !== origin) return route.abort();
    if (path === "/delivery-log") return route.fulfill({path:"app/static/delivery-log/index.html"});
    if (/^\/static\/[a-z0-9/-]+\.(css|js)$/.test(path)) return route.fulfill({path:"app"+path});
    if (path === "/delivery-log/api/stops") {
      const selected = url.searchParams.get("date") || date;
      return route.fulfill({json:{name:"Sam",today:date,date:selected,locations:[{id:1,name:"Main"}],
        rows:selected === date ? [order,paper,state.added].filter(Boolean) : []}});
    }
    if (request.method() === "POST" && path === "/delivery-log/api/paper-stops") {
      state.entry = request.postDataJSON();
      const {request_key, destination, ticket_reference} = state.entry;
      state.added = {paper_stop_id:request_key,recipient:destination,ticket_reference,outcome:"pending",delivery_date:date};
      return route.fulfill({json:{ok:true,paper_stop_id:request_key}});
    }
    if (request.method() === "POST" && state.entry && path === "/delivery-log/api/paper-stops/"+state.entry.request_key+"/delivered") {
      const {photo,signature} = request.postDataJSON();
      state.upload = Buffer.from(photo,"base64");
      state.signature = Buffer.from(signature,"base64");
      state.added = {paper_id:10,recipient:state.entry.destination,ticket_reference:state.entry.ticket_reference,
        outcome:"delivered",has_photo:true,has_signature:true};
      return route.fulfill({json:{ok:true,id:10}});
    }
    if (request.method() === "POST" && ["/delivery-log/api/stops/41/delivered","/delivery-log/api/proof/paper/9"].includes(path)) {
      const {photo,signature} = request.postDataJSON();
      const stop = path.endsWith("/paper/9") ? paper : order;
      if (photo) state.upload = Buffer.from(photo,"base64");
      if (signature) state.signature = Buffer.from(signature,"base64");
      Object.assign(stop,{outcome:"delivered",has_photo:!!(stop.has_photo || photo),has_signature:!!signature,can_add_proof:false});
      return route.fulfill({json:{ok:true}});
    }
    if (path.startsWith("/delivery-log/api/proof/")) {
      state.gets.push(path);
      if (state.status !== 200) return route.fulfill({status:state.status, json:{error:"Unavailable"}});
      if (path.endsWith("/order/41/photo") || path.endsWith("/paper/10/photo")) return route.fulfill({body:state.upload,contentType:"image/jpeg"});
      if (path.endsWith("/paper/9/photo")) return route.fulfill({path:"src/demo-photos/doorstep.webp",contentType:"image/webp"});
      if (path.endsWith("/signature")) return route.fulfill({body:state.signature,contentType:"image/png"});
    }
    return route.fulfill({status:404,body:""});
  });
  await page.goto(origin+"/delivery-log");
  await page.locator("#driver-view").waitFor();
  return {page,state};
}

async function signAndSave(page) {
  await page.locator("#signature-box summary").click();
  const pad = page.locator("#signature");
  await pad.scrollIntoViewIfNeeded();
  const {x,y,width,height} = await pad.boundingBox();
  await page.mouse.move(x+10,y+height/2);
  await page.mouse.down();
  await page.mouse.move(x+width/2,y+10);
  await page.mouse.move(x+width-10,y+height/2);
  await page.mouse.up();
  await page.locator("#save-proof").click();
  await page.locator("#proof").waitFor({state:"hidden"});
}

test("a signature-only delivery reopens its saved signature in the app after reload", async t => {
  const {page,state} = await driverPage(t);
  await page.getByRole("button",{name:"Mark delivered"}).click();
  await signAndSave(page);
  const card = page.locator("#delivered-stops article").filter({hasText:"Alex"});
  const view = card.getByRole("button",{name:"View signature"});
  await view.waitFor();
  assert.equal(await card.getByRole("button",{name:"View photo"}).count(),0);
  assert.equal(state.signature.toString("ascii",1,4),"PNG");
  assert.deepEqual(state.gets,[]);
  for (const step of ["save","reload"]) {
    if (step === "reload") {
      await page.reload();
      await page.locator("#delivered-title").click();
    }
    await view.click();
    const dialog = page.getByRole("dialog",{name:"Delivery signature"});
    const image = dialog.getByRole("img",{name:"Saved delivery signature"});
    await image.waitFor();
    assert.equal(await image.evaluate(el=>el.naturalWidth),750);
    assert.equal(page.context().pages().length,1);
    await dialog.getByRole("button",{name:"Zoom in"}).click();
    await dialog.getByRole("button",{name:"Fit signature"}).click();
    await dialog.getByRole("button",{name:"Close"}).click();
    assert.equal(await page.locator("#proof-viewer-frame img").count(),0);
  }
  assert.deepEqual(state.gets,Array(2).fill("/delivery-log/api/proof/order/41/signature"));
});

test("adding a paper signature preserves its photo and each proof has its own access check", async t => {
  const {page,state} = await driverPage(t);
  await page.locator("#delivered-title").click();
  const view = page.getByRole("button",{name:"View signature"});
  assert.equal(await view.count(),0);
  await page.getByRole("button",{name:"Add proof"}).click();
  await signAndSave(page);
  await page.getByRole("button",{name:"View photo"}).click();
  await page.getByRole("img",{name:"Saved delivery photo"}).waitFor();
  await page.getByRole("button",{name:"Close",exact:true}).click();
  state.status = 503;
  await view.click();
  await page.getByText(/Couldn’t load this signature/).waitFor();
  assert.equal(await page.locator("#proof-viewer-frame img").count(),0);
  state.status = 200;
  await page.getByRole("button",{name:"Retry signature"}).click();
  await page.getByRole("img",{name:"Saved delivery signature"}).waitFor();
  assert.match(await page.locator("#proof-viewer-stop").innerText(),/P-9.*Taylor/);
  state.paper.has_signature = false;
  await page.evaluate(()=>refreshStops());
  assert.equal(await page.locator("#proof-viewer-frame img").count(),0);
  assert.equal(await view.count(),0);
  assert.ok(await page.getByRole("button",{name:"View photo"}).isVisible());
  assert.deepEqual(state.gets,["photo","signature","signature"].map(kind=>"/delivery-log/api/proof/paper/9/"+kind));
});

test("gallery fallback saves a bounded JPEG and drivers can inspect it again from Delivered", async t => {
  const {page,state} = await driverPage(t);
  await page.getByRole("button",{name:"Mark delivered"}).click();
  await page.evaluate(() => {
    window.createImageBitmap = async () => {
      window.fileStillSelected = document.getElementById("gallery-photo").files.length === 1;
      throw new DOMException("Unsupported decoder","InvalidStateError");
    };
  });
  const gallery = page.locator("#gallery-photo");
  await gallery.setInputFiles({name:"bad.jpg",mimeType:"image/jpeg",buffer:Buffer.from("corrupt")});
  await page.locator("#photo-status.error").waitFor();
  assert.ok(await page.locator("#save-proof").isDisabled());
  await gallery.setInputFiles({name:"provider.jpg",mimeType:"application/octet-stream",
    buffer:readFileSync("src/demo-photos/doorstep.webp")});
  await page.getByText("Photo ready.").waitFor();
  assert.equal(await page.evaluate(()=>window.fileStillSelected),true);
  assert.equal(await gallery.inputValue(),"");
  assert.equal(state.upload,undefined);
  await page.locator("#save-proof").click();
  const view = page.locator("#delivered-stops article").filter({hasText:"Alex"}).getByRole("button",{name:"View photo"});
  await view.waitFor();
  assert.equal(state.upload.readUInt16BE(0),0xffd8);
  assert.ok(state.upload.length<=768*1024);
  assert.deepEqual(state.gets,[]);
  const viewer = page.getByRole("dialog",{name:"Delivery photo"});
  const image = viewer.getByRole("img",{name:"Saved delivery photo"});
  for (const step of ["save","reload","change day"]) {
    if (step==="reload") {
      await page.reload();
      await page.locator("#delivered-title").click();
    }
    if (step==="change day") {
      await page.locator("#previous-day").click();
      await page.getByText("Delivered (0)").waitFor();
      await page.locator("#next-day").click();
    }
    await view.click();
    await image.waitFor();
    assert.ok(await image.evaluate(el=>el.naturalWidth>0 && Math.max(el.naturalWidth,el.naturalHeight)<=1280));
    assert.equal(page.context().pages().length,1);
    await viewer.getByRole("button",{name:"Zoom in"}).click();
    assert.ok(await page.locator("#proof-viewer-frame").evaluate(el=>el.scrollWidth>el.clientWidth));
    await viewer.getByRole("button",{name:"Fit photo"}).click();
    await viewer.getByRole("button",{name:"Close"}).click();
    assert.equal(await page.locator("#proof-viewer-frame img").count(),0);
  }
  assert.deepEqual(state.gets,Array(3).fill("/delivery-log/api/proof/order/41/photo"));
});

test("paper photos retry in the app and clear when a driver session expires", async t => {
  const {page,state} = await driverPage(t);
  await page.locator("#delivered-title").click();
  const view = page.getByRole("button",{name:"View photo"});
  state.status = 503;
  await view.click();
  await page.getByText(/Couldn’t load this photo/).waitFor();
  state.status = 200;
  await page.getByRole("button",{name:"Retry photo"}).click();
  await page.locator("#proof-viewer-frame img").waitFor();
  assert.match(await page.locator("#proof-viewer-stop").innerText(),/P-9.*Taylor/);
  await page.keyboard.press("Escape");
  await page.locator("#proof-viewer-frame img").waitFor({state:"detached"});
  state.status = 401;
  await view.click();
  await page.locator("#sign-in").waitFor();
  assert.ok(await page.locator("#proof-viewer").isHidden());
  assert.equal(await page.locator("#proof-viewer-frame img").count(),0);
  assert.deepEqual(state.gets,Array(3).fill("/delivery-log/api/proof/paper/9/photo"));
});

test("paper tickets stay pending until delivery and reopen both saved images after reload", async t => {
  const {page,state} = await driverPage(t);
  await page.getByRole("button",{name:"Add a Paper Ticket Delivery"}).click();
  assert.ok(await page.locator("#proof-photo-fields").isHidden());
  assert.ok(await page.locator("#signature-box").isHidden());
  await page.locator("#paper-destination").fill("Casey");
  await page.locator("#paper-reference").fill("P-10");
  await page.getByRole("button",{name:"Add to master list"}).click();
  const stop = page.locator("#pending-stops article").filter({hasText:"P-10"});
  await stop.waitFor();
  assert.equal(state.entry.location_id,1);
  assert.equal(state.entry.date,state.date);
  assert.equal(state.entry.photo,undefined);
  assert.equal(state.entry.signature,undefined);
  await page.reload();
  await stop.getByRole("button",{name:"Mark delivered"}).click();
  await page.locator("#gallery-photo").setInputFiles("src/demo-photos/doorstep.webp");
  await page.getByText("Photo ready.").waitFor();
  await signAndSave(page);
  const saved = page.locator("#delivered-stops article").filter({hasText:"P-10"});
  await saved.waitFor();
  assert.equal(await stop.count(),0);
  await page.reload();
  await page.locator("#delivered-title").click();
  for (const kind of ["photo","signature"]) {
    await saved.getByRole("button",{name:"View "+kind}).click();
    await page.getByRole("img",{name:"Saved delivery "+kind}).waitFor();
    await page.getByRole("button",{name:"Close",exact:true}).click();
  }
  assert.deepEqual(state.gets,["/delivery-log/api/proof/paper/10/photo","/delivery-log/api/proof/paper/10/signature"]);
});

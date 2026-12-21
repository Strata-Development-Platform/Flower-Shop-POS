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
  const paper = {paper_id:9,ticket_reference:"P-9",recipient:"Taylor",outcome:"delivered",has_photo:true};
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
      return route.fulfill({json:{name:"Sam",today:date,date:selected,locations:[],
        rows:selected === date ? [order,paper] : []}});
    }
    if (path === "/delivery-log/api/stops/41/delivered") {
      state.upload = Buffer.from(request.postDataJSON().photo,"base64");
      Object.assign(order,{outcome:"delivered",has_photo:true});
      return route.fulfill({json:{ok:true}});
    }
    if (path.startsWith("/delivery-log/api/proof/")) {
      state.gets.push(path);
      if (state.status !== 200) return route.fulfill({status:state.status, json:{error:"Unavailable"}});
      if (path.endsWith("/order/41/photo")) return route.fulfill({body:state.upload,contentType:"image/jpeg"});
      if (path.endsWith("/paper/9/photo")) return route.fulfill({path:"src/demo-photos/doorstep.webp",contentType:"image/webp"});
    }
    return route.fulfill({status:404,body:""});
  });
  await page.goto(origin+"/delivery-log");
  await page.locator("#driver-view").waitFor();
  return {page,state};
}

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
    assert.ok(await page.locator("#delivery-photo-frame").evaluate(el=>el.scrollWidth>el.clientWidth));
    await viewer.getByRole("button",{name:"Fit photo"}).click();
    await viewer.getByRole("button",{name:"Close"}).click();
    assert.equal(await page.locator("#delivery-photo-frame img").count(),0);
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
  await page.locator("#delivery-photo-frame img").waitFor();
  assert.match(await page.locator("#delivery-photo-stop").innerText(),/P-9.*Taylor/);
  await page.keyboard.press("Escape");
  await page.locator("#delivery-photo-frame img").waitFor({state:"detached"});
  state.status = 401;
  await view.click();
  await page.locator("#sign-in").waitFor();
  assert.ok(await page.locator("#delivery-photo").isHidden());
  assert.equal(await page.locator("#delivery-photo-frame img").count(),0);
  assert.deepEqual(state.gets,Array(3).fill("/delivery-log/api/proof/paper/9/photo"));
});

const test = require("node:test");
const assert = require("node:assert/strict");
const {chromium} = require("playwright");

test("day entry keeps the selected worker and date and only closes after a confirmed save", async t => {
  const browser = await chromium.launch({executablePath:process.env.POS_TEST_CHROMIUM});
  t.after(() => browser.close());
  const page = await browser.newPage();
  await page.setContent("<main></main>");
  await page.addScriptTag({content:`
    const esc = s => String(s ?? "");
    const appTimeZone = () => "America/New_York";
    const localTimestamp = ms => new Date(ms).toISOString();
    const toast = msg => document.querySelector("main").textContent = msg;
    let fail = true, payload;
    async function jpost(url, body) {
      if (url !== "/api/timeclock/manual") throw Error("Wrong endpoint");
      if (fail) throw Error("This entry overlaps recorded time.");
      payload = body;
      return {card:73};
    }
  `});
  await page.addScriptTag({path:"app/static/timeclock.js"});
  await page.evaluate(() => timeEntry({day:"2026-11-03", management:true, location:2,
    locations:[{id:2,name:"Shop",display_zone:"America/New_York"}],
    workerOptions:timeOptions([{worker:3,name:"Ann"},{worker:7,name:"Sam"}],7,"worker"),
    onSave:values => { document.body.dataset.savedDay = values.started_day; }}));
  assert.equal(await page.locator("[name=worker]").inputValue(),"7");
  assert.equal(await page.locator("[name=started_day]").inputValue(),"2026-11-03");
  await page.locator("[name=started]").fill("09:00");
  await page.locator("[name=ended]").fill("17:00");
  await page.locator("[name=reason]").fill("Missing shift from paper timesheet");
  await page.getByRole("button",{name:"Save shift"}).click();
  await page.getByText("This entry overlaps recorded time.").waitFor();
  await page.evaluate(()=>{fail=false;});
  await page.getByRole("button",{name:"Save shift"}).click();
  await page.getByText("Shift saved.",{exact:true}).waitFor();
  assert.deepEqual(await page.evaluate(()=>[payload.worker,payload.location,payload.started,payload.ended,
    document.body.dataset.savedDay,!!document.querySelector("dialog[open]")]),
    [7,2,"2026-11-03T09:00:00","2026-11-03T17:00:00","2026-11-03",false]);
});

test("demo login fits a phone and opens the standalone clock and driver apps", async t => {
  const {execFileSync} = require("node:child_process");
  const pages = JSON.parse(execFileSync("python", ["-c", `
from pathlib import Path
import json
from app import demo
print(json.dumps({
    "/login": demo.login_page(Path("app/templates/demo-login.html").read_text(), "/pos"),
    "/timeclock": demo.clock_page(Path("app/static/timeclock/index.html").read_text()),
    "/delivery-log": demo.driver_page(Path("app/static/delivery-log/index.html").read_text()),
}))
`]));
  const browser = await chromium.launch({executablePath:process.env.POS_TEST_CHROMIUM});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width:360,height:800},serviceWorkers:"block"});
  page.setDefaultTimeout(8000);
  const errors = [], submitted = {};
  let signedIn = false, delivered = false;
  // Redirect targets can bypass Playwright's route handler. Serve the real
  // redirect and destination documents on loopback, including in offline CI.
  const server = require("node:http").createServer((req,res)=>{
    const url = new URL(req.url, "http://localhost");
    if (url.pathname === "/demo/start" && req.method === "POST") {
      res.writeHead(303, {location:url.searchParams.get("role")==="clock" ? "/timeclock" : "/delivery-log"});
      return res.end();
    }
    if (!Object.hasOwn(pages,url.pathname)) return res.writeHead(404).end();
    res.writeHead(200, {"Content-Type":"text/html; charset=utf-8"});
    res.end(pages[url.pathname]);
  });
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  t.after(()=>server.close());
  const origin = "http://127.0.0.1:"+server.address().port;
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", route => {
    const request = route.request();
    const url = new URL(request.url()), path = url.pathname;
    if (url.origin !== origin) return route.abort();
    if (pages[path] || path === "/demo/start") return route.continue();
    if (/^\/static\/[a-z0-9/-]+\.(css|js)$/.test(path)) return route.fulfill({path:"app"+path});
    if (request.method() === "POST") submitted[path] = request.postDataJSON();
    if (path === "/timeclock/api/verify") return route.fulfill({json:{
      nonce:"temporary",expires_in:120,worker:"Jordan Sample",status:"off",sample:true,locations:[{id:2,name:"Studio",display_zone:"America/New_York"}],
      jobs:[],actions:["in"],relationship:"contractor",week:{days:[],paid:0}}});
    if (path === "/timeclock/api/punch") return route.fulfill({json:{action:"in",at:1790000000}});
    if (path === "/delivery-log/api/session") {
      signedIn = true;
      return route.fulfill({json:{name:"Jamie Sample"}});
    }
    if (path === "/delivery-log/api/stops/73/delivered") {
      delivered = true;
      return route.fulfill({json:{ok:true}});
    }
    if (path === "/delivery-log/api/stops") return signedIn ? route.fulfill({json:{
      name:"Jamie Sample",date:"2026-12-20",today:"2026-12-20",locations:[{id:1,name:"Bellflower"}],
      lists:[],routes:[],notices:[],rows:[{entity_id:73,recipient:"Demo recipient",delivery_date:"2026-12-20",
        outcome:delivered ? "delivered" : "assigned",has_photo:delivered,has_signature:delivered}]}})
      : route.fulfill({status:401,json:{error:"Sign in"}});
    return route.fulfill({status:404,body:""});
  });
  await page.goto(origin+"/login");
  assert.equal(await page.locator(".roles button:visible").count(),4);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
  await page.getByRole("button",{name:"Open Timeclock"}).click();
  await page.locator("#verify").click();
  await page.getByRole("button",{name:"Clock in",exact:true}).click();
  await page.getByText(/Clock in saved/).waitFor();
  assert.equal(submitted["/timeclock/api/verify"].username,"demo-clock");
  assert.equal(submitted["/timeclock/api/punch"].location,2);
  assert.equal(submitted["/timeclock/api/punch"].gps,undefined);
  await page.getByRole("link",{name:"Switch demo role"}).click();
  await page.getByRole("button",{name:"Open Delivery Log"}).click();
  await page.locator("#sign-in button").click();
  await page.getByRole("button",{name:"Mark delivered"}).click();
  assert.equal(submitted["/delivery-log/api/session"].code,"7104");
  assert.equal(await page.locator("#proof-photo-fields").isVisible(),false);
  assert.equal(await page.locator("#signature-box").isVisible(),false);
  await page.locator("#save-proof").click();
  await page.getByText("Delivered (1)",{exact:true}).click();
  await page.getByRole("link",{name:"Signature"}).waitFor();
  assert.ok(submitted["/delivery-log/api/stops/73/delivered"]);
  assert.equal(submitted["/delivery-log/api/location"],undefined);
  assert.deepEqual(errors,[]);
});

test("phone requires distinct fixes at clock-in and clock-out and retries the original reading", async t => {
  const browser = await chromium.launch({executablePath:process.env.POS_TEST_CHROMIUM});
  t.after(()=>browser.close());
  const point = {latitude:33.502351,longitude:-80.865769,accuracy:8};
  const context = await browser.newContext({geolocation:point,permissions:[],serviceWorkers:"block"});
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  const punches = [];
  const origin = "https://clock.example.test";
  await page.route("**/*",route=>{
    const url = new URL(route.request().url());
    if (url.origin!==origin) return route.abort();
    if (url.pathname==="/timeclock") return route.fulfill({path:"app/static/timeclock/index.html"});
    if (url.pathname==="/static/timeclock/clock.js") return route.fulfill({path:"app/static/timeclock/clock.js"});
    if (url.pathname==="/timeclock/api/verify") return route.fulfill({json:{
      nonce:"fixture",expires_in:90,worker:"Jamie",status:punches.length?"working":"off",
      locations:[{id:2,name:"Studio",display_zone:"America/New_York"}],
      actions:[punches.length?"out":"in"],jobs:[],relationship:"employee",week:{days:[],paid:0}}});
    if (url.pathname==="/timeclock/api/punch") {
      const entry = route.request().postDataJSON();
      punches.push(entry);
      if (punches.length===1) return route.abort();
      return route.fulfill({json:{action:entry.action,at:1794652200,address:entry.action==="in"?"12 Example St":"48 Example St"}});
    }
    return route.fulfill({status:404,body:""});
  });
  const signIn = async () => {
    await page.locator("#username").fill("clock-worker");
    await page.locator("#password").fill("clock example");
    await page.locator("#verify").click();
  };
  await page.goto(origin+"/timeclock");
  await signIn();
  await page.locator("#gps-notice").waitFor();
  await page.getByRole("button",{name:"Clock in",exact:true}).click();
  await page.getByText(/Location permission is required/).waitFor();
  assert.equal(punches.length,0);
  await context.grantPermissions(["geolocation"],{origin});
  await page.getByRole("button",{name:"Clock in",exact:true}).click();
  await page.getByRole("button",{name:"Retry same punch"}).click();
  await page.getByText(/Clock in saved.*12 Example St/).waitFor();
  assert.equal(punches.length,2);
  assert.deepEqual(punches[0],punches[1]);
  const {captured,...gps} = punches[0].gps;
  assert.deepEqual(gps,point);
  assert.ok(Math.abs(captured-Date.now()/1000)<60);
  await context.clearPermissions();
  await context.grantPermissions([],{origin});
  await page.reload();
  await signIn();
  await page.getByRole("button",{name:"Clock out",exact:true}).click();
  await page.getByText(/Location permission is required/).waitFor();
  assert.equal(punches.length,2);
  const endPoint = {...point,latitude:33.511,accuracy:12};
  await context.setGeolocation(endPoint);
  await context.grantPermissions(["geolocation"],{origin});
  await page.getByRole("button",{name:"Clock out",exact:true}).click();
  await page.getByText(/Clock out saved.*48 Example St/).waitFor();
  const {captured:endTime,...secondFix} = punches[2].gps;
  assert.deepEqual(secondFix,endPoint);
  assert.ok(endTime>=captured);
});

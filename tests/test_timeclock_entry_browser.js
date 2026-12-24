const test = require("node:test");
const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const {readFileSync} = require("node:fs");

const thisWeek = {start_day:"2027-01-04",end_day:"2027-01-10",current:"2027-01-04",
  previous:"2026-12-28",next:null,days:[],worked:0,paid:0};
const lastWeek = {start_day:"2026-12-28",end_day:"2027-01-03",current:thisWeek.current,
  previous:"2026-12-21",next:thisWeek.current,days:[{label:"Mon Dec 28",worked:31536,paid:32436}],
  worked:31536,paid:32436};

async function androidTimeclock(t, standalone=false) {
  const browser = await chromium.launch({executablePath:process.env.POS_TEST_CHROMIUM});
  t.after(() => browser.close());
  const context = await browser.newContext({viewport:{width:320,height:720}, serviceWorkers:"block",
    userAgent:"Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 Chrome/152.0 Mobile Safari/537.36"});
  await context.addInitScript(standalone => {
    Object.defineProperty(navigator,"install",{configurable:true,value:undefined});
    if (standalone) {
      const match = window.matchMedia;
      window.matchMedia = query => query === "(display-mode: standalone)" ? {matches:true} : match(query);
    }
  }, standalone);
  context.setDefaultTimeout(6000);
  const page = await context.newPage(), origin = "https://shop.example.test";
  const html = readFileSync("app/static/index.html","utf8");
  const dialog = html.match(/<dialog id="timeclock-dialog"[\s\S]*?<\/dialog>/)[0];
  const posts = [];
  await context.route("**/*", route => {
    const request = route.request(), url = new URL(request.url());
    if (request.method() === "POST") posts.push(request.url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname === "/pos") return route.fulfill({contentType:"text/html",body:
      '<link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/timeclock/chrome.css">'+
      '<button id="open-timeclock">Open</button>'+dialog});
    if (url.pathname === "/timeclock") return route.fulfill({path:"app/static/timeclock/index.html"});
    if (/^\/static\/[a-z0-9/-]+\.(css|js)$/.test(url.pathname)) return route.fulfill({path:"app"+url.pathname});
    return route.fulfill({status:404,body:""});
  });
  await page.goto(origin+"/pos?order=42#today");
  await page.addScriptTag({path:"app/static/timeclock/chrome.js"});
  await page.addScriptTag({path:"app/static/timeclock.js"});
  await page.evaluate(() => {
    window.$ = selector => document.querySelector(selector);
    bindTimeclockTerminal();
  });
  await page.locator("#open-timeclock").click();
  const install = page.getByRole("link",{name:"Install Timeclock App"});
  return {page,context,install,origin,posts};
}

test("shared sign-in opens Timeclock installation without submitting employee credentials", async t => {
  const {page,context,install,origin,posts} = await androidTimeclock(t);
  assert.ok(await install.isVisible());
  assert.ok(await install.evaluate(el => el.getBoundingClientRect().right <= innerWidth));
  await page.locator("[name=password]").fill("private fixture");
  const opened = context.waitForEvent("page");
  await install.click();
  const app = await opened;
  await app.locator("#android-steps").waitFor();
  assert.equal(app.url(),origin+"/timeclock");
  assert.ok(await app.locator("#login").isHidden());
  assert.ok(await app.locator("#install-now").isHidden());
  assert.match(await app.locator("#android-steps").innerText(),/Add to Home screen/);
  await app.getByText("No Chrome menu?").click();
  assert.ok(await app.getByRole("link",{name:/Open in Chrome/}).isVisible());
  await app.getByText("No Chrome menu?").click();
  assert.equal(await app.evaluate(()=>document.documentElement.scrollWidth <= innerWidth),true);
  assert.equal(await app.locator("link[rel=manifest]").getAttribute("href"),"/timeclock/manifest.webmanifest");
  assert.equal(await app.evaluate(()=>window.opener),null);
  assert.equal(await page.locator("[name=password]").inputValue(),"");
  assert.deepEqual(posts,[]);

  // A browser that supports installation can supply its prompt after the page opens.
  await app.evaluate(() => {
    const event = new Event("beforeinstallprompt", {cancelable:true});
    window.promptCount = 0;
    event.prompt = async () => { window.promptCount++; return {outcome:"dismissed"}; };
    window.dispatchEvent(event);
  });
  await app.locator("#install-now").click();
  assert.equal(await app.evaluate(()=>window.promptCount),1);
  assert.ok(await app.locator("#install-now").isHidden());
  assert.ok(await app.locator("#android-steps").isVisible());
  assert.match(await app.locator("#install-status").innerText(),/dismissed/);
  await app.evaluate(() => {
    const event = new Event("beforeinstallprompt", {cancelable:true});
    event.prompt = async () => ({outcome:"accepted"});
    window.dispatchEvent(event);
  });
  await app.locator("#install-now").click();
  assert.match(await app.locator("#install-status").innerText(),/requested/);
  await app.evaluate(() => window.dispatchEvent(new Event("appinstalled")));
  assert.ok(await app.locator("#installation").isHidden());
  assert.ok(await app.locator("#login").isVisible());

  // On browsers with cross-app installation, request the clock directly from the original tap.
  await page.evaluate(() => Object.defineProperty(navigator, "install", {value:async options => {
    window.installed = {options, activated:navigator.userActivation.isActive};
  }}));
  await page.locator("#open-timeclock").click();
  await install.click();
  assert.deepEqual(await page.evaluate(()=>window.installed), {activated:true, options:{
    manifest:origin+"/timeclock/manifest.webmanifest",manifestId:origin+"/timeclock"}});
  assert.equal(context.pages().length,2);
  assert.deepEqual(posts,[]);
});

test("installed Android POS hands off only the shop's Timeclock URL without browser controls", async t => {
  const {page,context,install,origin,posts} = await androidTimeclock(t,true);
  await page.evaluate(() => {
    Object.defineProperty(navigator,"install",{value:async () => { window.wrongInstall = true; }});
    Object.defineProperty(navigator,"clipboard",{value:{writeText:async text => { window.copied = text; }}});
  });
  await page.locator("[name=username]").fill("private worker");
  await page.locator("[name=password]").fill("private password");
  await install.click();
  const chrome = page.getByRole("link",{name:/Open in Chrome/});
  await chrome.waitFor();
  const href = await chrome.getAttribute("href");
  assert.equal(href, "intent://shop.example.test/timeclock?install=1#Intent;scheme=https;package=com.android.chrome;" +
    "S.browser_fallback_url=" + encodeURIComponent(origin+"/timeclock#installation") + ";end");
  assert.equal(await page.evaluate(()=>window.wrongInstall),undefined);
  assert.equal(context.pages().length,1);
  assert.equal(await page.locator("[name=username]").inputValue(),"");
  assert.equal(await page.locator("[name=password]").inputValue(),"");
  assert.ok(await page.locator("#timeclock-dialog").evaluate(el=>el.scrollWidth<=el.clientWidth));
  await page.getByRole("button",{name:"Copy Timeclock link"}).click();
  assert.equal(await page.evaluate(()=>window.copied),origin+"/timeclock");
  await page.locator("#close-timeclock").click();
  await page.locator("#open-timeclock").click();
  assert.ok(await page.locator("#timeclock-credentials").isVisible());
  assert.ok(await chrome.isHidden());

  // Older installations can still route the fallback into an app-like window.
  await page.goto(origin+"/timeclock#installation");
  await chrome.waitFor();
  assert.ok(await page.locator("#install-now").isHidden());
  assert.equal(await chrome.getAttribute("href"),href);
  await page.evaluate(()=>Object.defineProperty(navigator,"clipboard",{value:undefined}));
  await page.getByRole("button",{name:"Copy Timeclock link"}).click();
  await page.getByText(/Touch and hold/).waitFor();
  assert.equal(await page.evaluate(()=>String(getSelection())),origin+"/timeclock");
  await page.locator("#install-close").click();
  await page.getByRole("button",{name:"Missing the Timeclock icon?"}).click();
  assert.ok(await chrome.isVisible());
  assert.deepEqual(posts,[]);
});

test("opening the Chrome destination shows installation once and leaves a clean shortcut", async t => {
  const {page,origin,posts} = await androidTimeclock(t);
  await page.goto(origin+"/timeclock?install=1");
  await page.locator("#android-steps").waitFor();
  assert.equal(page.url(),origin+"/timeclock");
  await page.reload();
  assert.ok(await page.locator("#login").isVisible());
  assert.ok(await page.locator("#install-guide").isHidden());
  assert.deepEqual(posts,[]);
});

test("employee weekly totals pair decimal hours with minutes from recorded seconds", async t => {
  const browser = await chromium.launch({executablePath:process.env.POS_TEST_CHROMIUM});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width:390,height:800}});
  await page.setContent('<main id="view"></main>');
  await page.addStyleTag({path:"app/static/app.css"});
  await page.addScriptTag({path:"app/static/timeclock.js"});
  await page.evaluate(async week => {
    window.$ = selector => document.querySelector(selector);
    window.state = {tab:"timeclock-mine"};
    window.esc = window.dateLabel = String;
    window.pageHeading = () => "";
    window.metric = (label,value) => `<article class="workspace-metric"><span>${label}</span><strong>${value}</strong></article>`;
    window.jget = async () => ({week,range:week,view:"week",worker:"Taylor",status:"off",actions:["in"],
      cards:[],corrections:[],weekly_grid:"",comparison_html:""});
    await renderMyTimeclock();
  }, lastWeek);
  assert.deepEqual(await page.locator(".workspace-metric strong").allInnerTexts(),
    ["9.01 h\n(9h 01m)", "8.76 h\n(8h 46m)"]);
});

test("admins can review original mobile times and open each map separately on a narrow screen", async t => {
  const browser = await chromium.launch({executablePath:process.env.POS_TEST_CHROMIUM});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport:{width:320,height:640}});
  page.setDefaultTimeout(6000);
  await page.addStyleTag({path:"app/static/app.css"});
  await page.addScriptTag({path:"app/static/timeclock.js"});
  const requests = [];
  await page.route("**/*", route => { requests.push(route.request().url()); return route.abort(); });
  await page.evaluate(() => {
    window.esc = String;
    window.localTimestamp = ms => new Date(ms).toISOString();
    showClockLocations([{name:"Taylor",location_name:"Main shop",display_zone:"UTC",punch_locations:{
      in:{address:"12 Example Street",source:"shop",latitude:33.5,longitude:-80.8,
        accuracy:9,recorded:1794652200,captured:1794652199},
      out:{address:null,latitude:33.52,longitude:-80.81,off_site_meters:2410,
        accuracy:6,recorded:1794655800,captured:1794655799}
    }}]);
  });
  const dialog = page.getByRole("dialog",{name:"Punch locations"});
  const content = await dialog.innerText();
  assert.match(content,/Clock in · Nearby shop\s+12 Example Street/);
  assert.match(content,/Clock out · Off-site\s+Address pending/);
  assert.match(content,/±6 m/);
  assert.ok(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth));
  assert.equal(await dialog.locator("form,input").count(),0);
  const links = await dialog.getByRole("link").evaluateAll(nodes => nodes.map(node => node.href));
  assert.deepEqual(links.map(url => new URL(url).searchParams.get("query")),
    ["33.500000, -80.800000","33.520000, -80.810000"]);
  assert.ok(links.every(url => url.startsWith("https://www.google.com/maps/search/")));
  assert.deepEqual(requests,[]);
  await dialog.getByRole("button",{name:"Close"}).click();
  await dialog.waitFor({state:"detached"});
});

test("shared terminal never shows a late timesheet to the next worker", async t => {
  const browser = await chromium.launch({executablePath:process.env.POS_TEST_CHROMIUM});
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(6000);
  await page.setContent(`<button id="open-timeclock">Open</button><dialog id="timeclock-dialog">
    <form id="timeclock-credentials"><input name="username"><input name="password"><button>Verify</button></form>
    <div id="timeclock-actions"></div><p id="timeclock-feedback"></p><button id="close-timeclock">Close</button></dialog>`);
  await page.addScriptTag({path:"app/static/timeclock.js"});
  await page.evaluate(week => {
    window.$ = selector => document.querySelector(selector);
    window.esc = window.dateLabel = String;
    window.jpost = async (url, body) => {
      if (url.endsWith("/verify")) return {nonce:body.username,worker:body.username,location:"Shop",
        actions:["in"],jobs:[],week,weekly_grid:body.username+" hours",expires_in:90};
      if (url.endsWith("/week")) return new Promise(resolve => {
        window.requested = body;
        window.release = () => resolve({week,weekly_grid:"Private hours"});
      });
    };
    bindTimeclockTerminal();
  }, thisWeek);
  async function signIn(name) {
    await page.locator("#open-timeclock").click();
    await page.locator("[name=username]").fill(name);
    await page.locator("#timeclock-credentials button").click();
    await page.getByText(name+" hours",{exact:false}).last().waitFor();
  }
  await signIn("Taylor");
  await page.getByRole("button",{name:"Previous week"}).click();
  assert.deepEqual(await page.evaluate(()=>window.requested),{nonce:"Taylor",week:lastWeek.start_day});
  await page.locator("#close-timeclock").click();
  await page.locator("[data-terminal-sheet]").waitFor({state:"detached"});
  await signIn("Jordan");
  await page.evaluate(() => window.release());
  assert.match(await page.locator("[data-terminal-sheet]").innerText(),/Jordan hours/);
  assert.equal(await page.getByText("Private hours").count(),0);
});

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
      jobs:[],actions:["in"],relationship:"contractor",week:thisWeek}});
    if (path === "/timeclock/api/week") return route.fulfill({json:{
      week:submitted[path].week === thisWeek.previous ? lastWeek : thisWeek}});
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
  await page.evaluate(() => Object.defineProperty(navigator,"install",{value:async ()=>{throw Error("Unavailable");}}));
  await page.getByRole("button",{name:"Install Timeclock App",exact:true}).click();
  await page.locator("#install-guide").waitFor();
  await page.locator("#install-close").click();
  await page.locator("#verify").click();
  const previous = page.getByRole("button",{name:"Previous week"});
  const next = page.getByRole("button",{name:"Next week"});
  await previous.waitFor();
  assert.ok(await page.locator("#installation").isHidden());
  assert.ok(await next.isDisabled());
  await previous.click();
  await page.getByText("Mon Dec 28").waitFor();
  assert.equal(await page.locator("#total").innerText(),"Worked 8.76 h (8h 46m)\nPaid 9.01 h (9h 01m)");
  assert.deepEqual(await page.locator("#days td").allTextContents(), ["8.76 h\n(8h 46m)","9.01 h\n(9h 01m)"]);
  assert.deepEqual(submitted["/timeclock/api/week"], {nonce:"temporary",week:lastWeek.start_day});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
  await next.click();
  await page.getByText("Mon Dec 28").waitFor({state:"detached"});
  assert.equal(await page.locator("#total").innerText(),"Worked 0.00 h (0h 00m)\nPaid 0.00 h (0h 00m)");
  await previous.click();
  await page.getByRole("button",{name:"This week"}).click();
  await page.locator("#total",{hasText:"0h 00m"}).waitFor();
  assert.equal(submitted["/timeclock/api/punch"],undefined);
  await page.getByRole("button",{name:"Clock in",exact:true}).click();
  await page.getByText(/Clock in saved/).waitFor();
  assert.equal(await page.locator("#week-range").textContent(),"");
  assert.equal(await page.locator("#total").textContent(),"");
  assert.equal(await page.locator("#days").textContent(),"");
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
  await page.getByText("Delivered (1)",{exact:true}).waitFor();
  await page.getByRole("button",{name:"View photo"}).waitFor();
  await page.getByRole("button",{name:"View signature"}).waitFor();
  assert.equal(submitted["/delivery-log/api/stops/73/delivered"].photo,null);
  assert.equal(submitted["/delivery-log/api/stops/73/delivered"].signature,null);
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
      actions:[punches.length?"out":"in"],jobs:[],relationship:"employee",week:thisWeek}});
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
